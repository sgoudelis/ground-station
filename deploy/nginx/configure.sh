#!/bin/sh
# Render the image-owned Nginx template before the backend starts.

http_port="${GS_HTTP_PORT-7000}"

invalid_port() {
    echo "ERROR: GS_HTTP_PORT must be an integer from 1 to 65535 other than 7001"
    exit 1
}

case "$http_port" in
    ''|0*|*[!0-9]*) invalid_port ;;
esac
if [ "${#http_port}" -gt 5 ] || [ "$http_port" -gt 65535 ] ||
   [ "$http_port" -eq 7001 ]; then
    invalid_port
fi

# Reverse proxies on other hosts that may supply the client address, as IP addresses or
# CIDR ranges separated by commas or spaces. Empty keeps only the local proxy trusted.
invalid_proxies() {
    echo "ERROR: GS_TRUSTED_PROXIES must list IP addresses or CIDR ranges separated by commas"
    exit 1
}

trusted_proxies=""
# Allow only address characters, so a value can never add other Nginx directives.
case "${GS_TRUSTED_PROXIES-}" in
    *[!0-9A-Fa-f.:/,\ ]*) invalid_proxies ;;
esac
for proxy in $(printf '%s' "${GS_TRUSTED_PROXIES-}" | tr ',' ' '); do
    # Nginx looks up anything that is not an address as a host name, and a name can be made
    # of hex letters only ("bad.cafe"). So require IPv6 (two colons or more, which also rules
    # out "name:port") or four numbers separated by dots.
    case "$proxy" in
        *:*:*) ;;
        *[!0-9./]*|*.*.*.*.*) invalid_proxies ;;
        *.*.*.*) ;;
        *) invalid_proxies ;;
    esac
    trusted_proxies="$trusted_proxies set_real_ip_from $proxy;"
done

# Render ANSI escapes here because Nginx does not decode shell-style escape codes.
# Colors stay in literal log-format text so request variables keep their safe escaping.
log_escape="$(printf '\033')"

# All replacements are controlled values; no persistent config is needed in the data volume.
if ! sed -e "s/@GS_HTTP_PORT@/$http_port/g" -e "s/@GS_LOG_ESC@/$log_escape/g" \
    -e "s|@GS_TRUSTED_PROXIES@|${trusted_proxies# }|" \
    /app/ground-station.conf.template > /etc/nginx/conf.d/ground-station.conf; then
    echo "ERROR: Failed to render Nginx configuration"
    exit 1
fi

if ! nginx -t; then
    echo "ERROR: Nginx configuration is invalid"
    exit 1
fi
