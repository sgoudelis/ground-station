# Nginx Reverse Proxy

The container runs a small Nginx proxy on port 7000 by default to serve its startup lobby.
With host networking, set `GS_HTTP_PORT` in `docker run` to change that public port;
the backend remains on `127.0.0.1:7001`. Adjust the upstream below if you change
the public port.

Container access logs use the backend's timestamp and severity layout with ANSI colors:
cyan client addresses, blue requests, magenta response sizes, and gray referrer/user-agent
metadata. HTTP status codes are bold green for 2xx, cyan for 1xx/3xx, yellow for 4xx,
and red for 5xx. Client errors use `WARNING` and server errors use `ERROR`; other
responses use `INFO`.

This example adds TLS in front of that public port. The Python backend listens only on
`127.0.0.1:7001` inside the container.

Sample production config:

- `deploy/nginx/ground-station.conf.example`

Before use:

1. Replace `server_name` and certificate paths.
2. Ensure Ground Station is reachable at `127.0.0.1:7000` (or adjust upstream).
3. Keep these forwarded headers:
   - `X-Forwarded-Proto`
   - `X-Forwarded-Host`
   - `X-Forwarded-For`
4. Keep websocket upgrade headers:
   - `Upgrade`
   - `Connection`
5. Keep proxy buffering disabled for large static asset stability:
   - `proxy_buffering off`
   - `proxy_max_temp_file_size 0`

Why these headers matter:

- Ground Station sets `Secure` auth cookies based on request scheme.
- Socket.IO requires websocket upgrade forwarding.
- Authenticated static data routes (`/recordings`, `/decoded`, `/audio`, `/transcriptions`) rely on session cookies reaching the backend.

## Trusted proxies

Ground Station limits sign-in attempts per client address, so it needs each browser's own
address. The container believes `X-Forwarded-For` only from a proxy on the same host
(`127.0.0.1` or `::1`). If yours connects from any other address, name it in `docker run`:

```sh
-e GS_TRUSTED_PROXIES="192.0.2.10"
```

Separate several IP addresses or CIDR ranges with commas. Host names are not accepted, and the
container refuses to start on an invalid value. Use the address the container sees: the access
log shows it as the client address while the proxy is not trusted. With bridge networking, a
proxy on the Docker host usually appears as the bridge gateway, for example `172.17.0.1`.

List only proxies you control, and make sure people cannot reach the container around them. A
trusted address can claim any client address, which would defeat the limits.

This setting belongs to the Docker image. In a source install, run the reverse proxy on the
same host as Ground Station.

## Backend connections

The container proxy deliberately opens a fresh backend connection for each ordinary
HTTP request. Keep its non-upgrade `Connection` value set to `close`, and do not add
an upstream `keepalive` pool. Forked workers previously retained idle backend sockets
after Uvicorn released them, so reusing one could leave a page's JavaScript request
waiting indefinitely. Backend fork cleanup now closes the workers' copies of server
sockets; avoiding connection reuse also protects installations during the transition.
WebSocket upgrades, SSE, and downloads keep their connection for the duration of the
request. Browser-facing HTTP keepalive and HTTP/2 continue to work normally.
