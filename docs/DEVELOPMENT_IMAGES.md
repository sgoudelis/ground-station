# Development images

The Drone pipeline can publish successful push builds to a container registry
chosen by the maintainer. Builder endpoints, credentials, the image repository
and deployment directories are supplied through Drone secrets. Public release
images follow the existing release workflow.

Main builds reuse AMD64 and ARM64 images after the deployed app passes
`/api/ready`. Feature-branch pushes build AMD64 images and check Nginx/backend
readiness in a disposable container with its own data volume, no published
ports and no SDR access. That check skips firmware downloads and hardware
services. Feature builds do not deploy production. Pull-request events do not
publish or receive publishing secrets.

## CI configuration

Configure these repository secrets in Drone with pull-request access disabled:

| Secret | Purpose |
| --- | --- |
| `docker_host_amd64` | Docker endpoint for AMD64 builds and deployment |
| `docker_host_arm64` | Docker endpoint for ARM64 main builds and deployment |
| `docker_host_release_arm64` | Docker endpoint for ARM64 release builds |
| `ground_station_data_amd64` | Absolute data directory on the AMD64 deployment host |
| `ground_station_data_arm64` | Absolute data directory on the ARM64 deployment host |
| `dev_image` | Untagged image repository, such as `registry.example/team/ground-station-dev` |
| `dev_registry_username` | Registry publishing username |
| `dev_registry_token` | Registry publishing credential |
| `dev_registry_ca` | Optional PEM certificate for a registry using a private CA |

The publishing helper removes its temporary Docker configuration directory
when the step finishes. Custom CA trust applies to client-side manifest
operations; builder daemons must also trust the registry certificate. Keep
site-specific instructions and maintenance tooling in your infrastructure repo.

## Build tags

| Tag | Meaning |
| --- | --- |
| `main-amd64`, `main-arm64` | Latest ready main build for that architecture |
| `main` | Latest main build published for both architectures |
| `main-build-1234-0123456789ab-amd64` | Specific Drone build and commit |
| `main-build-1234-0123456789ab` | Combined image for that build |
| `branch-fix-a1b2c3d4-amd64` | Latest ready build of one feature branch |

Branch tags include a shortened name and hash to avoid collisions. Drone prints
the pull command and digest. Use a build tag or digest to reproduce an issue.
Pipelines run serially per repository to keep moving tags and deployments
ordered; architecture steps within a pipeline remain parallel.

## Windows Docker Desktop

See the [Windows setup guide](WINDOWS.md) for complete installations including
USB access. It recommends Docker Engine directly inside WSL 2 for the verified
USB and remote-UDP setup; Docker Desktop needs its own VM's USB/IP setup.
Both use the same application image, and Compose is not required. The commands
below show the registry pull and a basic web/API container; use the full Windows
guide when setting up receivers.

Use Linux containers with the WSL 2 backend. Obtain the image repository and
registry access from your maintainer. For a private CA, import its certificate
into **Local Computer → Trusted Root Certification Authorities**, then restart
Docker Desktop.

Replace the example registry and image repository below:

```powershell
$testImage = "registry.example/team/ground-station-dev:main-amd64"
docker login registry.example
docker pull $testImage
docker run -d --name ground-station-dev -p 7002:7000 --mount type=volume,source=ground-station-dev-data,target=/app/backend/data $testImage
```

Open <http://localhost:7002>. To update, pull again, recreate the test container
and reuse its named data volume. Give concurrent containers separate volumes.
Enter network SDR addresses explicitly; USB forwarding and multicast discovery
require additional Windows/WSL setup.

For remote SoapySDR receivers, edit the SDR definition and select **TCP** in
**Stream transport**, next to the port, if UDP streaming fails under
Docker Desktop, NAT, or a firewall. UDP remains the default for new and existing
definitions. The choice is saved per receiver, included in database backups,
and applies when streaming next starts, including scheduled observations.
Retuning and sample-rate changes retain that stream's selected transport.

Device discovery and control can succeed while UDP samples time out if the
network translates the UDP ports negotiated by SoapyRemote. TCP opens an
outbound connection to the server's data port and avoids that port mismatch.
The `tcp://` server address selects the control connection and does not by
itself enable TCP IQ streaming. Servers behind a firewall must also allow
the dynamically allocated TCP data connection.

Docker Desktop's host-networking option can enable discovery while UDP streaming
still fails: its forwarding layer may translate the negotiated source ports.
Enabling WSL mirrored networking alone does not remove that inner Desktop layer.
The Windows guide documents the tested combination of mirrored WSL networking,
Docker Engine installed directly in a Linux distribution, and `--network host`.

USB receivers attached to Windows are not automatically available to Linux
containers. The [Windows guide](WINDOWS.md#usb-sdrs) includes shared USB
prerequisites and USB setup within both installation methods. The native WSL
path covers sharing only the intended SDR, container permissions and reattachment.
A Blog V4 passed sample reads
before and after logical reattachment without recreating the container.
Docker Desktop's separate engine was not validated for this USB path.
