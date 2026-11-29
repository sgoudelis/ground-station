# Building Ground Station

The multi-stage Docker build produces the application image with its frontend,
backend, and SDR libraries. Docker must be installed and configured to build
Linux containers. Run the commands below from the repository root.

For native development setup, dependencies, and testing, see the
[development guide](../DEVELOPMENT.md). For deployment, use the
[installation guide](INSTALLATION.md) or the [Windows 11 guide](WINDOWS.md).

## Building from Source

The repository includes a multi-stage `Dockerfile` that builds the React frontend and a Python environment with SDR libraries.

```bash
docker build -t ground-station .

# Option 1: Standard bridge mode (works for local SDRs)
docker run --rm -p 7000:7000 --device /dev/bus/usb ground-station

# Option 2: Host networking (required for SoapySDR remote server discovery via mDNS)
docker run --rm --network host --device /dev/bus/usb ground-station
```

### SDRplay build dependency

The image includes the legacy SDRplay RSP API v3.15 required by
`SoapySDRPlay3`; it does not use SDRplay's current SDRconnect installer, which
has a different API/installation layout. The Dockerfile downloads a pinned
archive commit and verifies its SHA-256 before installation. The archive
contains the v3.15 API's `amd64` and `arm64` libraries, so both Docker target
architectures remain supported.

The API is proprietary SDRplay software. Review and accept its included EULA
before building or distributing an image that contains it. To update the
archive deliberately, provide matching values for both arguments; never update
only the commit or only the checksum:

```bash
docker build \
  --build-arg SDRPLAY_API_ARCHIVE_COMMIT=<immutable-commit> \
  --build-arg SDRPLAY_API_ARCHIVE_SHA256=<sha256-of-the-codeload-tarball> \
  -t ground-station .
```

The quick run examples above create temporary containers. For persistent data,
networking options, and runtime configuration, follow the
[installation guide](INSTALLATION.md) and replace the published image reference
with `ground-station` to use your local build.

For CI publishing and test image tags, see [Development images](DEVELOPMENT_IMAGES.md).
