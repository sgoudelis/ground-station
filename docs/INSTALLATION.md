# Installing and Running Ground Station

This guide covers release images, Linux Docker deployment, and application
configuration. Docker is required for the container commands below; Docker Compose
is not required. On Windows 11, follow the [Windows setup guide](WINDOWS.md),
which includes WSL 2, Docker, USB SDR access, and remote receiver networking.

To build your own image, see [Building Ground Station](BUILDING.md). For a native
development environment, see the [development guide](../DEVELOPMENT.md).

## Using Pre-built Docker Images

Pre-built multi-architecture Docker images are available for each release. For detailed instructions on using a specific release, see the [Releases page](https://github.com/sgoudelis/ground-station/releases).

Maintainers can publish test images to a configured container registry. See [Development images](DEVELOPMENT_IMAGES.md) for CI configuration, build tags, and Windows setup.

## Pull the image

Replace `<version>` with the release tag you want to run.

```bash
# Latest release tag (recommended)
docker pull ghcr.io/sgoudelis/ground-station:<version>

# Or pull architecture-specific tags directly
docker pull ghcr.io/sgoudelis/ground-station:<version>-amd64
docker pull ghcr.io/sgoudelis/ground-station:<version>-arm64
```

## Run the container

For Windows 11, see the [Windows setup guide](WINDOWS.md) for Docker Desktop
with TCP streaming or a WSL 2 Docker Engine setup with verified UDP streaming.
The examples below use Linux Docker host networking.

**Option 1: With SoapySDR Remote Server Discovery (Recommended)**

Uses host networking to enable mDNS discovery of SoapySDR remote servers:

```bash
# AMD64
docker run -d \
  --platform linux/amd64 \
  --network host \
  -e GS_HTTP_PORT=7000 \
  --name ground-station \
  --restart unless-stopped \
  --shm-size=256m \
  --device=/dev/bus/usb \
  --privileged \
  -v /path/to/data:/app/backend/data \
  ghcr.io/sgoudelis/ground-station:<version>

# ARM64 (Raspberry Pi, etc)
docker run -d \
  --platform linux/arm64 \
  --network host \
  -e GS_HTTP_PORT=7000 \
  --name ground-station \
  --restart unless-stopped \
  --shm-size=256m \
  -v /dev:/dev \
  --privileged \
  -v /path/to/data:/app/backend/data \
  ghcr.io/sgoudelis/ground-station:<version>
```

**Option 2: Standard Bridge Mode (No SoapySDR Remote Discovery)**

Uses standard bridge networking with port mapping:

```bash
# AMD64
docker run -d \
  --platform linux/amd64 \
  -p 7000:7000 \
  --name ground-station \
  --restart unless-stopped \
  --shm-size=256m \
  --device=/dev/bus/usb \
  --privileged \
  -v /path/to/data:/app/backend/data \
  ghcr.io/sgoudelis/ground-station:<version>

# ARM64 (Raspberry Pi, etc)
docker run -d \
  --platform linux/arm64 \
  -p 7000:7000 \
  --name ground-station \
  --restart unless-stopped \
  --shm-size=256m \
  -v /dev:/dev \
  --privileged \
  -v /path/to/data:/app/backend/data \
  ghcr.io/sgoudelis/ground-station:<version>
```

**Important Notes:**

- Replace `/path/to/data` with your desired data directory path
- With host networking, change `GS_HTTP_PORT=7000` to choose the HTTP port (for example, `GS_HTTP_PORT=8080`). Docker ignores `-p` in this mode.
- With bridge networking, change the host side of `-p 7000:7000` (for example, `-p 8080:7000`). Leave the container port at 7000.
- The backend stays on `127.0.0.1:7001` inside the container; its port is controlled by the image startup command.
- Option 1 (host networking) is required for discovery of SoapySDR remote servers via mDNS
- Option 2 works for local SDRs and all other features
- For Raspberry Pi hardware, only the Raspberry Pi 5 is recommended
- For ARM64, using `-v /dev:/dev` ensures all USB devices are accessible
- `--shm-size=256m` gives the SDR workers room to pass samples to the FFT and the demodulators through shared memory. Docker's default of 64 MB fits two SDRs at 2.4 MS/s. Without enough room, an SDR passes its samples the slower way, which uses more CPU, and the log says so.
- Access the web interface at `http://<YOUR_HOST>:7000`, or at the host port selected above.
- While the backend initializes, a lobby page appears and opens the app automatically when it is ready.
- For readiness checks, use `GET http://<YOUR_HOST>:<HTTP_PORT>/api/ready`; it returns HTTP 200 only after the backend is serving requests.
- For TLS reverse-proxy deployments, see [deploy/nginx/README.md](../deploy/nginx/README.md)

## Private DNS and HTTPS services in Docker

Docker chooses DNS servers when a container starts; the image does not contain a fixed
resolver. If your Docker daemon uses public DNS, containers cannot resolve names served
only by your LAN or VPN DNS. Configure the Docker host's `/etc/docker/daemon.json` with
`"dns": ["<LAN-DNS-IP>"]`, then restart Docker and verify the containers' resolver settings.
For a single container using `--network host` on a Linux host with `systemd-resolved`,
`--dns 127.0.0.53` can instead use the host's DNS stub and its split-DNS routing. With
bridge networking, use a reachable LAN DNS address: `127.0.0.53` would point at the
container itself. Recreate the container after changing per-container DNS options.

If a local HTTPS service uses a private certificate authority, DNS alone is not enough.
Trust that CA inside the container as well. On an Ubuntu host where the CA has been
installed with `update-ca-certificates`, one option for this Ubuntu-based image is to add
`-v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro` to
`docker run`, so the container uses the host's trusted CA bundle.

## Application Configuration

Ground Station backend runtime options are stored in `backend/data/configs/app_config.json` and are editable in the UI at `Settings -> Settings`.

Configuration precedence is:

1. CLI flags (highest priority)
2. `app_config.json`
3. built-in defaults (lowest priority)

The UI also exposes when a value is currently CLI-overridden and whether a change is hot-applied or restart-required.

The Parakeet transcription endpoint is the `parakeet_url` backend setting. It is empty by
default; set it to the base URL of your Parakeet service in
`Settings -> Settings -> Transcription` or in `app_config.json`. UI changes apply to new
transcription workers without a backend restart; direct file edits require a restart. Active
workers keep their current endpoint until they are stopped and started again. Parakeet
transcription cannot start until a URL is configured.

For Deepgram and Parakeet transcripts, choose No translation, Google Translate, or
LibreTranslate in the waterfall transcription options or in a scheduled transcription task.
New VFOs and tasks default to No translation; existing saved Google selections remain in
place. Selecting No translation clears the target language and skips translation requests.
The `libretranslate_url` backend setting is empty by default; set it to your LibreTranslate
base URL in the same Transcription settings group. The backend queries `/languages` to show
supported target languages and sends transcript text to `/translate` when LibreTranslate is
selected. Gemini continues to translate through Gemini. If local translation fails, the
original transcript is shown; it is never sent to Google as a fallback.

When the transcription source language is Auto, the backend identifies the language from
recent original transcript text before any Deepgram or Parakeet translation. Gemini text
is identified only when translation is off. The detected language appears in the
waterfall subtitle title bar when there is enough text for a confident result; otherwise
it remains Auto.

`/settings/preferences` is kept as a compatibility route and is now rendered as a tab inside the unified Settings page.
