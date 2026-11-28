"""Portable development-image publishing and Drone event guards."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.unit


@pytest.fixture
def ci(tmp_path):
    commands = tmp_path / "commands.jsonl"
    executable = tmp_path / "docker"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['COMMAND_LOG'], 'a') as log:\n"
        "    log.write(json.dumps({'args': args, 'config': os.environ.get('DOCKER_CONFIG')})+'\\n')\n"
        "if args[0] == 'login':\n"
        "    sys.stdin.read()\n"
        "if args[0] == 'push' and os.environ.get('FAIL_PUSH'):\n"
        "    sys.exit(1)\n"
        "if args[0] == 'push' and os.environ.get('FAIL_FIRST_PUSH'):\n"
        "    pushes = [json.loads(line) for line in open(os.environ['COMMAND_LOG']) if json.loads(line)['args'][0] == 'push']\n"
        "    if len(pushes) == 1: sys.exit(1)\n"
        "if args[:3] == ['buildx', 'imagetools', 'create'] and os.environ.get('FAIL_MANIFEST'):\n"
        "    sys.exit(1)\n"
        "if args[0] == 'inspect':\n"
        "    print('true')\n"
    )
    executable.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "COMMAND_LOG": str(commands),
        "DRONE_BUILD_EVENT": "push",
        "DRONE_BUILD_NUMBER": "1234",
        "DRONE_REPO": "sgoudelis/ground-station",
        "DRONE_COMMIT_SHA": "a" * 40,
        "DRONE_COMMIT_BRANCH": "main",
        "GS_DEV_IMAGE": "registry.example/ci/ground-station-dev",
        "REGISTRY_USERNAME": "publisher",
        "REGISTRY_TOKEN": "do-not-log-this-token",
        "REGISTRY_CA": "test certificate",
        "GS_CI_RETRY_DELAY": "0",
    }

    def run(*arguments, **overrides):
        result = subprocess.run(
            ["sh", str(ROOT / "scripts/devimages.sh"), *arguments],
            cwd=ROOT,
            env={**environment, **overrides},
            capture_output=True,
            text=True,
            timeout=10,
        )
        entries = (
            [json.loads(line) for line in commands.read_text().splitlines()]
            if commands.exists()
            else []
        )
        assert "do-not-log-this-token" not in result.stdout + result.stderr
        assert all(not Path(entry["config"]).exists() for entry in entries if entry["config"])
        return result, [entry["args"] for entry in entries]

    return run


@pytest.mark.parametrize(
    "event,repo", [("pull_request", "sgoudelis/ground-station"), ("push", "fork/project")]
)
def test_untrusted_events_never_login_or_publish(ci, event, repo):
    result, commands = ci("publish-main", "amd64", DRONE_BUILD_EVENT=event, DRONE_REPO=repo)
    assert result.returncode != 0
    assert not commands


@pytest.mark.parametrize(
    "repository", ["", "team/ground-station-dev", "registry.example/image:latest"]
)
def test_registry_repository_must_be_explicit_and_untagged(ci, repository):
    result, commands = ci("publish-main", "amd64", GS_DEV_IMAGE=repository)
    assert result.returncode != 0
    assert not commands


def test_public_registry_can_use_system_certificate_trust(ci):
    result, commands = ci("publish-main", "amd64", REGISTRY_CA="")
    assert result.returncode == 0, result.stderr
    assert any(command[0] == "login" for command in commands)


def test_main_reuses_existing_image_and_checks_readiness_before_pushing(ci):
    result, commands = ci("publish-main", "amd64")
    assert result.returncode == 0, result.stderr
    assert not any(command[0] in {"build", "stop", "rm", "run"} for command in commands)
    assert next(i for i, command in enumerate(commands) if command[0] == "exec") < next(
        i for i, command in enumerate(commands) if command[0] == "push"
    )
    pushes = [command[1] for command in commands if command[0] == "push"]
    assert pushes[0].endswith(":main-build-1234-aaaaaaaaaaaa-amd64")
    assert pushes[1].endswith(":main-amd64")


def test_failed_build_tag_push_never_moves_latest_alias(ci):
    result, commands = ci("publish-main", "amd64", FAIL_PUSH="1")
    assert result.returncode != 0
    assert len([command for command in commands if command[0] == "push"]) == 3
    assert not any(command[-1].endswith(":main-amd64") for command in commands)


def test_unready_production_image_is_not_published(ci):
    result, commands = ci("publish-main", "amd64", GS_CI_READY_ATTEMPTS="0")
    assert result.returncode != 0
    assert not any(command[0] == "push" for command in commands)


def test_transient_push_failure_retries_before_moving_alias(ci):
    result, commands = ci("publish-main", "amd64", FAIL_FIRST_PUSH="1")
    assert result.returncode == 0, result.stderr
    pushes = [command for command in commands if command[0] == "push"]
    assert len(pushes) == 3
    assert pushes[0] == pushes[1]
    assert pushes[2][-1].endswith(":main-amd64")


def test_feature_uses_isolated_container_and_cleans_up(ci):
    result, commands = ci("feature", "amd64", DRONE_COMMIT_BRANCH="fix/soapy-remote")
    assert result.returncode == 0, result.stderr
    run = next(command for command in commands if command[0] == "run")
    assert run[run.index("--name") + 1] == "gs-ci-1234-amd64"
    assert not any(arg in run for arg in {"--privileged", "-p", "--device", "-v"})
    assert ["rm", "-f", "-v", "gs-ci-1234-amd64"] in commands
    assert not any("ground-station-prod" in command for command in commands)


def test_manifest_uses_both_architectures_of_the_same_build(ci):
    result, commands = ci("manifest")
    assert result.returncode == 0, result.stderr
    creates = [command for command in commands if command[:3] == ["buildx", "imagetools", "create"]]
    assert len(creates) == 2
    assert creates[0][-2].endswith("1234-aaaaaaaaaaaa-amd64")
    assert creates[0][-1].endswith("1234-aaaaaaaaaaaa-arm64")
    assert creates[1][-1].endswith(":main-build-1234-aaaaaaaaaaaa")


def test_failed_combined_build_push_never_moves_main_alias(ci):
    result, commands = ci("manifest", FAIL_MANIFEST="1")
    assert result.returncode != 0
    creates = [command for command in commands if command[:3] == ["buildx", "imagetools", "create"]]
    assert len(creates) == 3
    assert all(not command[command.index("--tag") + 1].endswith(":main") for command in creates)


def test_drone_publishing_is_push_only_and_release_auth_is_tag_only():
    pipeline = yaml.safe_load((ROOT / ".drone.yml").read_text())
    assert pipeline["concurrency"]["limit"] == 1
    steps = {step["name"]: step for step in pipeline["steps"]}
    for name in (
        "publish-dev-amd64",
        "publish-dev-arm64",
        "publish-dev-manifest",
        "publish-feature-amd64",
    ):
        assert steps[name]["when"]["event"] == ["push"]
    assert steps["publish-feature-amd64"]["when"]["branch"] == {"exclude": ["main"]}
    assert steps["ghcr-auth"]["when"]["event"] == ["tag"]


def test_deployment_endpoints_and_paths_are_external_configuration():
    pipeline = yaml.safe_load((ROOT / ".drone.yml").read_text())
    for step in pipeline["steps"]:
        environment = step.get("environment", {})
        if "DOCKER_HOST" in environment:
            assert set(environment["DOCKER_HOST"]) == {"from_secret"}
        if step["name"] in {"build-and-deploy-amd64", "build-and-deploy-rpi5"}:
            assert set(environment["GS_DATA_DIR"]) == {"from_secret"}
            assert "Missing builder or deployment configuration" in step["commands"][0]
        if step["name"].startswith(("publish-dev-", "publish-feature-")):
            for name in ("GS_DEV_IMAGE", "REGISTRY_USERNAME", "REGISTRY_TOKEN"):
                assert set(environment[name]) == {"from_secret"}
