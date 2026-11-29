# Running Ground Station on Windows 11

Ground Station uses its Linux container image on Windows. Choose the networking
setup according to your remote SDR transport:

| Setup | SoapyRemote transport | Discovery |
| --- | --- | --- |
| Docker Desktop with its WSL 2 backend | Use TCP if UDP times out | Enter the server address manually, or try Desktop host networking |
| Docker Engine installed directly in a WSL 2 Linux distribution, with mirrored networking and `--network host` | UDP and TCP verified | mDNS discovery verified |

Both setups use the same application image and persistent data layout. Docker
Compose is optional and is not required by these instructions. Remote SDRs do not
need USB mappings or a privileged container.

## Docker Desktop

Install Docker Desktop, select Linux containers with the WSL 2 backend, and pull a
published Ground Station image. Replace `<version>` with a release tag:

```powershell
$image = "ghcr.io/sgoudelis/ground-station:<version>-amd64"
docker pull $image
docker volume create ground-station-data
docker run -d --name ground-station --restart unless-stopped -p 7002:7000 --mount type=volume,source=ground-station-data,target=/app/backend/data $image
```

Open <http://localhost:7002>. In the SDR definition, choose **Soapy Remote**, enter
the server address and port, and choose **TCP** in **Stream transport** if UDP
receives no samples. Use a recent image that includes this transport selector;
[development images](DEVELOPMENT_IMAGES.md) can be used when testing unreleased
changes. The selection is saved per SDR; UDP remains the application's default.

Docker Desktop 4.34 and later can enable host networking under **Settings →
Resources → Network**. When using `--network host`, remove `-p` and set
`-e GS_HTTP_PORT=7002` to keep that HTTP port. This can improve discovery, but is
not a guarantee that SoapyRemote UDP will work.

### Why discovery can work while UDP streaming fails

SoapyRemote uses TCP for control and negotiates separate UDP ports for sample
streaming. Its server expects the client to use the UDP port advertised through
that control connection. Docker Desktop can send the packets from a different
Windows-side source port, breaking the initial flow-control acknowledgement.

Desktop host networking still runs through Desktop's Linux environment and
forwarding layer. WSL mirrored networking by itself does not remove that inner
layer. A successful discovery or probe checks the control path; verify actual
reception in the waterfall as well. Increasing buffers or changing only the
control-port firewall rule does not correct a translated UDP endpoint.

TCP is the simpler option when keeping Docker Desktop. The following setup
provides a tested UDP alternative while keeping Windows as the host OS.

## UDP with Docker Engine directly inside WSL 2

This setup was verified on Windows 11, WSL 2.7.12, Ubuntu 24.04 LTS, and Docker
Engine 29.10.1. A remote Airspy delivered 262,144 samples over UDP at 2.5 MS/s;
TCP and mDNS discovery also worked. This was a bounded reception check, not a
sustained-throughput benchmark. Other hardware and network policies can require
additional validation.

The three relevant parts are:

1. Mirrored networking for WSL 2.
2. Docker Engine running directly inside the Linux distribution.
3. The Ground Station container using `--network host` on that engine.

### 1. Prepare a dedicated WSL distribution

Use Windows 11 22H2 or newer and an up-to-date WSL installation. In PowerShell:

If WSL is not installed yet, first run `wsl --install --no-distribution` in an
administrator PowerShell window and restart Windows if prompted. Then update
WSL and list the installed distributions:

```powershell
wsl --update
wsl --list --verbose
```

A dedicated Ubuntu 24.04 distribution keeps this setup separate from existing
Linux environments. With a current WSL version:

```powershell
wsl --install --distribution Ubuntu-24.04 --name GroundStation
```

Complete Ubuntu's initial user setup. Verify that `GroundStation` appears as
version **2** in `wsl --list --verbose`. Keep existing distributions intact.

If Docker Desktop is installed, disable its WSL integration for `GroundStation`.
The Docker Engine installed below must own this distribution's Docker socket.
Desktop can remain installed for other work, but keep any previous GS container
stopped so the two engines do not compete for application ports.

### 2. Enable mirrored networking

Mirrored networking changes networking for all WSL 2 distributions under this
Windows account. Stop Ground Station cleanly, close other WSL work, and quit
Docker Desktop before restarting WSL.

Back up an existing WSL configuration from PowerShell:

```powershell
$wslConfig = Join-Path $env:USERPROFILE ".wslconfig"
if (Test-Path $wslConfig) {
    Copy-Item $wslConfig "$wslConfig.bak.$(Get-Date -Format yyyyMMdd-HHmmss)"
}
notepad.exe $wslConfig
```

Merge this setting into the file, preserving unrelated settings. Add the section
only if it does not already exist:

```ini
[wsl2]
networkingMode=mirrored
```

Apply it and open the new distribution:

```powershell
wsl --shutdown
wsl --distribution GroundStation
```

The remaining Linux commands run **inside Ubuntu**, not in PowerShell. Check:

```bash
ip -brief address
ip route
ps -p 1 -o comm=
```

The distribution should have the Windows machine's LAN address, rather than only
a private WSL NAT address. PID 1 should be `systemd`. If systemd is not enabled,
merge `[boot]` / `systemd=true` into `/etc/wsl.conf`, preserving other entries,
then shut down and reopen WSL again.

### 3. Install Docker Engine inside Ubuntu

Use Docker's official Ubuntu repository. These commands install the engine and
client needed to run prebuilt images:

```bash
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

sudo tee /etc/apt/sources.list.d/docker.sources > /dev/null <<EOF_REPO
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF_REPO

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io
sudo systemctl enable --now docker
```

On an existing Docker installation, follow [Docker's installation instructions](https://docs.docker.com/engine/install/ubuntu/)
for package conflicts and repository updates before replacing any configuration.

Confirm that these commands reach the native Ubuntu engine:

```bash
command -v docker
sudo docker version
sudo docker info --format '{{.OperatingSystem}}'
```

The operating system should identify Ubuntu, not Docker Desktop. If it reports
Desktop, check WSL integration and the selected Docker context before continuing.
The commands here use the rootful engine with `sudo`; adding a separate rootless
networking layer is outside this verified UDP setup.

### 4. Pull the image and run Ground Station

Inside Ubuntu, choose a published image tag:

If migrating an existing installation, restore its data as described under
[Moving existing Docker Desktop data](#moving-existing-docker-desktop-data)
before starting this container, and use that restored volume's name below.

```bash
GS_IMAGE="ghcr.io/sgoudelis/ground-station:<version>-amd64"
sudo docker pull "$GS_IMAGE"
sudo docker volume create ground-station-data
sudo docker run -d \
  --name ground-station \
  --restart unless-stopped \
  --network host \
  -e GS_HTTP_PORT=7002 \
  --mount type=volume,source=ground-station-data,target=/app/backend/data \
  --log-opt max-size=10m \
  --log-opt max-file=3 \
  "$GS_IMAGE"
```

Do not add `-p` in host mode. Open <http://localhost:7002> on Windows, or
`http://<WINDOWS-LAN-IP>:7002` from another LAN machine after allowing that port
through the firewall. The backend's internal port 7001 should remain on loopback.

For a private development registry, use its image reference and authenticate
inside Ubuntu. `sudo docker login` authenticates the root-run client used here.
A Windows Docker Desktop login and Windows certificate trust do not automatically
configure this separate Linux engine. Install a private registry's CA in Ubuntu
and its Docker registry trust directory when needed; keep TLS verification enabled.
See [Docker's CA certificate guidance](https://docs.docker.com/engine/network/ca-certs/).

### 5. Verify reception and LAN access

Inside Ubuntu:

```bash
curl --fail http://127.0.0.1:7002/api/ready
sudo docker logs --tail 100 ground-station
```

Readiness should return `{"ready":true}`. In Ground Station, discover or enter the
remote SoapySDR server, save the SDR with **UDP**, and start reception in the
waterfall. Confirm live sample data, rather than just a successful probe. The
worker log should report `Remote SoapySDR stream transport: udp`.

Keep Windows and Hyper-V firewalls enabled. If another LAN machine cannot reach
the UI, allow TCP 7002 from your LAN subnet. For example, in **administrator
PowerShell**, replacing the example subnet with your own:

```powershell
$lanSubnet = "192.168.1.0/24"
New-NetFirewallRule -Name "GroundStation-LAN" -DisplayName "Ground Station LAN" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 7002 -RemoteAddress $lanSubnet -Profile Any
```

On the verified machine, its existing Windows port rule was sufficient with WSL
host-policy merging. If a separate Hyper-V rule is required by your machine's
policy, add a rule for that same port and source subnet:

```powershell
New-NetFirewallHyperVRule -Name "GroundStation-WSL-LAN" -DisplayName "Ground Station WSL LAN" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 7002 -RemoteAddresses $lanSubnet -Action Allow
```

The UI port is separate from the remote server's control and dynamically chosen
sample ports. Test readiness from another LAN machine and test an actual receiver
stream before considering the setup complete.

### 6. Start WSL and Docker after Windows login

A container restart policy applies after its Docker daemon starts. It does not
start a stopped WSL distribution. Systemd services alone do not keep WSL alive.

For automatic startup after login, create this small script inside Ubuntu:

```bash
sudo tee /usr/local/sbin/groundstation-start > /dev/null <<'EOF_START'
#!/bin/sh
set -eu
systemctl start docker
exec /usr/bin/sleep infinity
EOF_START
sudo chmod 0755 /usr/local/sbin/groundstation-start
```

In PowerShell under the Windows account that owns the distribution, register a
login task:

```powershell
$taskName = "GroundStation-WSL"
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\wsl.exe" -Argument '--distribution GroundStation --user root --exec /usr/local/sbin/groundstation-start'
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Trigger $trigger -Settings $settings
Start-ScheduledTask -TaskName $taskName
```

Use a new task name or inspect an existing task before replacing it. The task
stays **Running** intentionally to keep the distribution alive. This starts the
application after that Windows user logs in; it is not a service running before
login. This task was verified running during setup; a full Windows reboot/login
cycle was not exercised in the validation above.

## Moving existing Docker Desktop data

Docker Desktop and the direct WSL engine have separate image stores and volumes.
A volume with the same name in both engines does not share its contents.

Before switching engines:

1. Stop the old Ground Station container and archive its entire
   `/app/backend/data` volume while stopped. Keep that container and volume.
2. Pull the same image tag or digest into the new engine.
3. Restore the archive into a new empty volume there. An image helper can populate
   a volume before startup; use `volume-nocopy` during restoration so image
   defaults do not mix with the archive.
4. Check the restored database and SDR definitions before starting the new app.
5. Keep only one instance serving the chosen application port. Give concurrently
   running test instances separate data volumes.

If the archive is stored on the Windows filesystem, access it from Ubuntu through
its `/mnt/c/...` path. Keep application databases in the Docker volume on the
Linux filesystem. An archive can contain private application data; store it with
appropriate Windows and Linux permissions, outside a source checkout.

For example, for the container and volume names used in this guide, archive the
stopped Desktop volume from PowerShell:

```powershell
$backupDirectory = Join-Path $env:USERPROFILE "GroundStationBackups"
New-Item -ItemType Directory -Force -Path $backupDirectory | Out-Null
if (Test-Path (Join-Path $backupDirectory "gs-data.tar.gz")) { throw "Choose a new backup filename before continuing" }
$oldImage = docker --context desktop-linux inspect --format '{{.Config.Image}}' ground-station
if ($LASTEXITCODE -ne 0) { throw "Could not inspect the old container" }
docker --context desktop-linux stop ground-station
if ($LASTEXITCODE -ne 0) { throw "Could not stop the old container" }
docker --context desktop-linux run --rm --network none --mount type=volume,source=ground-station-data,target=/app/backend/data,readonly --mount "type=bind,source=$backupDirectory,target=/backup" --entrypoint tar $oldImage -czf /backup/gs-data.tar.gz -C /app/backend/data .
if ($LASTEXITCODE -ne 0) { throw "Data backup failed" }
Get-FileHash (Join-Path $backupDirectory "gs-data.tar.gz") -Algorithm SHA256
```

Use a new archive filename for each backup so a previous archive is retained.
Pull the same fixed image tag or digest in the direct WSL engine. In Ubuntu,
replace the Windows username in the path below and choose a new volume name:

```bash
GS_BACKUP="/mnt/c/Users/<WINDOWS_USER>/GroundStationBackups/gs-data.tar.gz"
GS_TARGET_VOLUME="ground-station-data-migrated"
GS_IMAGE="ghcr.io/sgoudelis/ground-station:<version>-amd64"
sudo docker pull "$GS_IMAGE"
sha256sum "$GS_BACKUP"

if sudo docker volume inspect "$GS_TARGET_VOLUME" >/dev/null 2>&1; then
  echo "Target volume already exists; choose a new empty volume."
else
  sudo docker volume create "$GS_TARGET_VOLUME" &&
  sudo docker run --rm --network none \
    --mount "type=volume,source=$GS_TARGET_VOLUME,target=/app/backend/data,volume-nocopy" \
    --mount "type=bind,source=$(dirname "$GS_BACKUP"),target=/backup,readonly" \
    --entrypoint tar "$GS_IMAGE" -xzf /backup/gs-data.tar.gz -C /app/backend/data
fi
```

Confirm that the checksum matches the PowerShell result and that extraction
succeeded. Check the restored database before starting GS:

```bash
sudo docker run --rm -i --network none \
  --mount "type=volume,source=$GS_TARGET_VOLUME,target=/app/backend/data,readonly" \
  --entrypoint python "$GS_IMAGE" - <<'PY_CHECK'
import sqlite3

with sqlite3.connect("file:/app/backend/data/db/gs.db?mode=ro", uri=True) as db:
    result = db.execute("PRAGMA quick_check").fetchone()[0]
    assert result == "ok", result
    print("Database integrity:", result)
    print("Saved SDRs:", db.execute("SELECT count(*) FROM sdrs").fetchone()[0])
PY_CHECK
```

Create the new app container using `source=ground-station-data-migrated` in its
data mount, then verify its SDR settings and reception. These helper containers
override the image entrypoint and do not start a second app against the data.

## Updates and rollback

To update, stop the application and back up its data first. Pull the desired
image, recreate the container with the same named volume, and verify readiness
and reception. Pin a tag or digest when reproducing a problem. Do not remove the
volume as part of replacing the container.

To return to Docker Desktop, stop the direct WSL instance first. Preserve any
newer application data before restarting an older Desktop copy. Restore the
previous `.wslconfig`, or remove only the configuration file created for this
setup if none existed before, and restart WSL. Keep unrelated WSL settings intact.
Use TCP for remote SDR streaming on the Desktop path when UDP ports are translated.
Do not unregister distributions or delete volumes merely to switch backends.

## USB SDRs

Host networking does not forward USB hardware from Windows into Linux. USB
receivers require [usbipd-win forwarding into WSL](https://learn.microsoft.com/windows/wsl/connect-usb)
and suitable Linux device mappings for the container. This UDP networking setup
was validated with remote SDRs; it does not establish USB passthrough support.

## References

- [Microsoft WSL networking and mirrored mode](https://learn.microsoft.com/windows/wsl/networking#mirrored-mode-networking)
- [Docker Engine installation on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Desktop host-networking limitations](https://docs.docker.com/engine/network/drivers/host/#docker-desktop)
