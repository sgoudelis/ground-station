#!/bin/sh
# Publish the exact images built by Drone, with isolated credentials per step.
set -eu

repository=${GS_DEV_IMAGE:-}
registry=${repository%%/*}
config_dir=""
smoke_container=""

cleanup() {
    # Only feature-build containers are owned by this script.
    if [ -n "$smoke_container" ]; then
        docker rm -f -v "$smoke_container" >/dev/null 2>&1 || true
    fi
    if [ -n "$config_dir" ]; then
        rm -rf "$config_dir"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() { echo "ERROR: $*" >&2; exit 1; }

push_with_retry() {
    attempt=1
    delay=${GS_CI_RETRY_DELAY:-5}
    case "$delay" in ''|*[!0-9]*) fail "Invalid push retry delay" ;; esac
    # A registry may finish committing a large blob after the client's response
    # timeout. Retrying reuses those layers instead of rebuilding the image.
    until "$@"; do
        [ "$attempt" -lt 3 ] || fail "Registry push failed after three attempts"
        sleep "$((attempt * delay))"
        attempt=$((attempt + 1))
    done
}

prepare() {
    [ "${DRONE_BUILD_EVENT:-}" = push ] || fail "Development images require a trusted push build"
    [ "${DRONE_REPO:-}" = sgoudelis/ground-station ] || fail "Unexpected source repository"
    case "${DRONE_BUILD_NUMBER:-}" in ''|*[!0-9]*) fail "Invalid Drone build number" ;; esac
    case "${DRONE_COMMIT_SHA:-}" in ''|*[!0-9a-f]*) fail "Invalid commit SHA" ;; esac
    [ "${#DRONE_COMMIT_SHA}" -eq 40 ] || fail "A full commit SHA is required"
    [ -n "$repository" ] || fail "GS_DEV_IMAGE must name the development image repository"
    [ "$registry" != "$repository" ] || fail "GS_DEV_IMAGE must include the registry hostname"
    case "$registry" in *.*|*:*|localhost) ;; *) fail "Registry hostname must be explicit" ;; esac
    case "${repository#*/}" in ''|*:*|*@*) fail "GS_DEV_IMAGE must not contain a tag or digest" ;; esac
    case "$repository" in *[[:space:]]*) fail "Invalid image repository" ;; esac
    [ -n "${REGISTRY_USERNAME:-}" ] || fail "Missing registry username"
    [ -n "${REGISTRY_TOKEN:-}" ] || fail "Missing registry token"

    short_sha=$(printf '%.12s' "$DRONE_COMMIT_SHA")
    build_suffix="build-$DRONE_BUILD_NUMBER-$short_sha"
    umask 077
    config_dir=$(mktemp -d)
    export DOCKER_CONFIG="$config_dir"
    if [ -n "${REGISTRY_CA:-}" ]; then
        printf '%s\n' "$REGISTRY_CA" > "$config_dir/ca.crt"
        # Custom trust is only needed for a private CA. Public registries use
        # the client's normal trust store. Builder daemons need trust as well.
        export SSL_CERT_FILE="$config_dir/ca.crt"
    fi
    printf '%s' "$REGISTRY_TOKEN" |
        docker login "$registry" --username "$REGISTRY_USERNAME" --password-stdin
}

wait_ready() {
    container=$1
    attempts=${GS_CI_READY_ATTEMPTS:-120}
    case "$attempts" in ''|*[!0-9]*) fail "Invalid readiness attempt count" ;; esac
    while [ "$attempts" -gt 0 ]; do
        if docker exec "$container" /app/venv/bin/python -c \
            'import urllib.request; urllib.request.urlopen("http://127.0.0.1:7000/api/ready", timeout=3).close()' \
            >/dev/null 2>&1; then
            echo "Readiness check passed: $container"
            return
        fi
        if [ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]; then
            docker logs --tail 60 "$container"
            fail "Container exited before becoming ready: $container"
        fi
        attempts=$((attempts - 1))
        sleep 5
    done
    docker logs --tail 60 "$container"
    fail "Container did not become ready: $container"
}

publish() {
    source_image=$1
    build_tag=$2
    alias_tag=$3
    docker tag "$source_image" "$repository:$build_tag"
    push_with_retry docker push "$repository:$build_tag"
    # Move the convenient alias only after the traceable build tag is available.
    docker tag "$source_image" "$repository:$alias_tag"
    push_with_retry docker push "$repository:$alias_tag"
    echo "Test this build: docker pull $repository:$build_tag"
    docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$repository:$build_tag"
}

action=${1:-}
architecture=${2:-}
case "$action:$architecture" in
    publish-main:amd64|publish-main:arm64|feature:amd64|manifest:) ;;
    *) fail "Usage: $0 publish-main amd64|arm64 | feature amd64 | manifest" ;;
esac

if [ "$action" = feature ]; then
    [ "${DRONE_COMMIT_BRANCH:-}" != main ] || fail "Feature builds must not deploy main"
else
    [ "${DRONE_COMMIT_BRANCH:-}" = main ] || fail "Main publishing requires the main branch"
fi
prepare

case "$action" in
    publish-main)
        # These are the existing main-push images; no second build is needed.
        source_image=${GS_CI_SOURCE_IMAGE:-}
        if [ -z "$source_image" ]; then
            version=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' backend/server/version.json)
            git_sha=$(git rev-parse --short HEAD)
            source_image="ground-station:$version-main-$git_sha"
        fi
        wait_ready ground-station-prod
        publish "$source_image" "main-$build_suffix-$architecture" "main-$architecture"
        ;;
    feature)
        # Include a branch hash so slashes, punctuation and truncation cannot
        # collapse distinct branch names onto the same registry alias.
        branch_slug=$(printf '%s' "$DRONE_COMMIT_BRANCH" | tr '[:upper:]' '[:lower:]' |
            sed 's/[^a-z0-9]/-/g; s/^-*//; s/-*$//' | cut -c1-32)
        branch_hash=$(printf '%s' "$DRONE_COMMIT_BRANCH" | sha256sum | cut -c1-8)
        branch_id="${branch_slug:-branch}-$branch_hash"
        source_image="ground-station:ci-$DRONE_BUILD_NUMBER-$short_sha-$architecture"
        docker build --platform "linux/$architecture" \
            --build-arg "GIT_COMMIT=$DRONE_COMMIT_SHA" \
            --build-arg "BUILD_DATE=$(date -u +%Y%m%d)" \
            --build-arg "BUILD_VERSION=dev-$branch_id-$build_suffix" \
            --build-arg GS_ENVIRONMENT=development \
            --label io.ground-station.ci=true \
            --label "org.opencontainers.image.revision=$DRONE_COMMIT_SHA" \
            -t "$source_image" .
        smoke_container="gs-ci-$DRONE_BUILD_NUMBER-$architecture"
        # Exercise Nginx and the backend with a disposable DB, no published
        # ports or hardware. Firmware downloads and hardware services are not
        # needed for this web/API readiness check.
        docker run -d --name "$smoke_container" --entrypoint /bin/sh "$source_image" -c \
            '/app/configure-nginx.sh && nginx && exec /app/venv/bin/python app.py --host=127.0.0.1 --port=7001'
        wait_ready "$smoke_container"
        publish "$source_image" "branch-$branch_id-$build_suffix-$architecture" "branch-$branch_id-$architecture"
        ;;
    manifest)
        # Buildx flattens OCI indexes emitted by containerd-backed builders as
        # well as classic Docker image manifests, preserving attestations.
        push_with_retry docker buildx imagetools create \
            --tag "$repository:main-$build_suffix" \
            "$repository:main-$build_suffix-amd64" "$repository:main-$build_suffix-arm64"
        push_with_retry docker buildx imagetools create \
            --tag "$repository:main" "$repository:main-$build_suffix"
        echo "Test this multi-architecture build: docker pull $repository:main-$build_suffix"
        ;;
esac
