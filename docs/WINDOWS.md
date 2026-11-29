# Running Ground Station on Windows 11

Ground Station runs its Linux container image on Windows. Both setup paths
below include USB receiver preparation and container access from the start.

| Method | Local USB SDRs | Remote SoapySDR receivers |
| --- | --- | --- |
| [Docker Engine inside WSL 2 (recommended)](#method-1-docker-engine-inside-wsl-2-recommended) | Blog V4 reception and logical reattachment verified | UDP, TCP and mDNS discovery verified with mirrored networking |
| [Docker Desktop with its WSL 2 backend](#method-2-docker-desktop) | Requires USB/IP setup in Desktop's own VM; SDR reception on this path is not yet verified here | Use TCP if UDP times out; enter the server manually or try Desktop host networking |

Use the native WSL method for the USB and remote-radio setup verified by this
project. Docker Desktop remains an alternative, with an additional USB/IP setup
step described in its method below. Both use the same application image and
persistent data layout. Docker Compose is not required.

## USB SDRs

Complete this common Windows preparation before following either method.
Windows sharing is common to both; each method then explains where to attach
the receiver and how its container gains access.

### Prepare Windows and WSL

Use Windows 11 22H2 or newer and an up-to-date WSL installation. If WSL is not
installed yet, run `wsl --install --no-distribution` in administrator PowerShell
and restart Windows if prompted. Then run:

```powershell
wsl --update
wsl --list --verbose
```

Each method below uses WSL 2. Keep any existing distributions intact.

### Install or update usbipd-win

Use usbipd-win **5.0 or newer**; these steps were verified with **5.3.0**. In
administrator PowerShell, install it with Windows Package Manager:

```powershell
winget install --interactive --exact --id dorssel.usbipd-win
```

For an existing installation, use:

```powershell
winget upgrade --interactive --exact --id dorssel.usbipd-win
```

Alternatively, use the signed installer from the
[official usbipd-win releases](https://github.com/dorssel/usbipd-win/releases).
Complete any Windows restart requested by the installer. Reopen PowerShell and
check `usbipd --version`. Older 3.x releases use different commands and should
be upgraded before following this procedure.

### Share the intended USB receiver

Plug in the SDR and close Windows applications using it. In administrator
PowerShell, find its BUSID and share it:

```powershell
usbipd list
$busId = "4-4" # Replace with the BUSID of your SDR from the list.
usbipd bind --busid $busId
usbipd list
```

Check the device description and VID:PID before binding. For example,
`0bda:2838` is a common RTL-SDR USB ID; the description can identify a Blog V4.
Share only the receiver, leaving unrelated USB devices alone. Its state should
change from **Not shared** to **Shared**. Binding requires administrator rights.

Repeat sharing and attachment for each USB receiver you add. Sharing one SDR
does not forward other SDRs, and an existing container's USB mount does not
attach a newly connected receiver to Linux.

Continue with one method below to attach the shared receiver. While attached,
the receiver is used by Linux rather than Windows SDR applications. Use a recent
Ground Station image with support for your receiver; a Blog V4 needs a
V4-capable Linux driver in the image.

## Method 1: Docker Engine inside WSL 2 (recommended)

This setup was verified on Windows 11, WSL 2.7.12, Ubuntu 24.04 LTS, Docker
Engine 29.10.1 and usbipd-win 5.3.0. It combines mirrored networking, a native
Docker Engine, host networking, and USB forwarding into the same WSL environment.

An RTL-SDR Blog V4 delivered 262,144 valid samples at 2.048 MS/s and 100 MHz, including
another read after logical detach/reattach changed its Linux USB device number.
A remote Airspy delivered 262,144 samples over UDP at 2.5 MS/s; TCP and mDNS
also worked. These are bounded reception checks, not sustained-throughput
benchmarks. Physical unplugging and a full Windows reboot were not part of the
USB verification.

### 1. Prepare a dedicated WSL distribution

After completing the common Windows and USB preparation above, create the
Linux distribution that will run both Docker and your USB receivers.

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
sudo apt install -y ca-certificates curl usbutils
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

### 4. Attach your USB receiver to WSL

Keep the Ubuntu terminal open. In a separate PowerShell window, find your
receiver again and attach the device shared during the common preparation:

```powershell
usbipd list
$busId = "4-4" # Replace with your SDR's current BUSID.
usbipd attach --wsl --busid $busId
usbipd list
```

The receiver should show **Attached**. Back in the Ubuntu terminal, check:

```bash
lsusb
```

Look for your receiver's VID:PID. A Blog V4 can appear as
`Realtek Semiconductor Corp. RTL2838 DVB-T`, with USB ID `0bda:2838`.
Ground Station's driver identifies the model from its USB strings. If it is
missing from this list, check the Windows attachment before continuing.

### 5. Pull the image and run Ground Station

Inside Ubuntu, choose a published image tag. If migrating an existing
installation, restore its data as described under
[Moving existing Docker Desktop data](#moving-existing-docker-desktop-data)
before starting this container, and use that restored volume's name below.

```bash
GS_IMAGE="ghcr.io/sgoudelis/ground-station:<version>-amd64"
sudo docker pull "$GS_IMAGE"
sudo docker volume create ground-station-data
sudo install -d -m 0755 /dev/bus/usb
sudo docker run -d \
  --name ground-station \
  --restart unless-stopped \
  --network host \
  -e GS_HTTP_PORT=7002 \
  --mount type=volume,source=ground-station-data,target=/app/backend/data \
  --volume /dev/bus/usb:/dev/bus/usb \
  --device-cgroup-rule='c 189:* rwm' \
  --log-opt max-size=10m \
  --log-opt max-file=3 \
  "$GS_IMAGE"
```

The USB bus mount and device rule are included from the first launch. They
allow newly attached USB devices to appear without recreating the container;
a fixed mapping to a numbered device can become stale after reconnection.
This grants access to USB devices attached to WSL. Share only the receivers you
intend to expose. Ground Station itself does not need `--privileged`.

Do not add `-p` in host mode. Open <http://localhost:7002> on Windows, or
`http://<WINDOWS-LAN-IP>:7002` from another LAN machine after allowing that port
through the firewall. The backend's internal port 7001 should remain on loopback.

For a private development registry, use its image reference and authenticate
inside Ubuntu. `sudo docker login` authenticates the root-run client used here.
A Windows Docker Desktop login and Windows certificate trust do not automatically
configure this separate Linux engine. Install a private registry's CA in Ubuntu
and its Docker registry trust directory when needed; keep TLS verification enabled.
See [Docker's CA certificate guidance](https://docs.docker.com/engine/network/ca-certs/).

### 6. Add your receivers and verify reception

Inside Ubuntu:

```bash
curl --fail http://127.0.0.1:7002/api/ready
sudo docker logs --tail 100 ground-station
```

Readiness should return `{"ready":true}`. Open <http://localhost:7002> on Windows.

You can check reception entirely in Ground Station:

1. Open **Hardware → SDRs → Add**.
2. Choose **RTL-SDR USB**. For a Blog V4, select **V4**.
3. Wait for the receiver list to load, select your dongle, and save it.
4. Open the **Waterfall** page, select the receiver you just saved, and press
   **Play**.
5. Check that the waterfall scrolls, the spectrum updates, and **FFTs/s** shows
   a value above zero. These indicate that Ground Station is receiving samples.

If the dongle does not appear, revisit the USB attachment and container setup
steps above. For a Blog V4, use a recent Ground Station image with V4 support.
Other supported USB receivers can use their matching USB option or
**SoapySDR USB**.

To add a remote receiver as well, choose **Soapy Remote**, discover or enter the
server, and select **UDP** or **TCP**. Start reception in the waterfall and check
that it updates. For UDP, the worker log should report
`Remote SoapySDR stream transport: udp`.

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

### 7. Start WSL and Docker after Windows login

A container restart policy applies after its Docker daemon starts. It does not
start a stopped WSL distribution. Systemd services alone do not keep WSL alive.

For automatic startup after login, create this small script inside Ubuntu:

```bash
sudo tee /usr/local/sbin/groundstation-start > /dev/null <<'EOF_START'
#!/bin/sh
set -eu
# Keep the USB mount available before Windows attaches a receiver.
install -d -m 0755 /dev/bus/usb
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

After a reboot or WSL shutdown, repeat step 4 to attach the USB receiver before
using it. The login task starts Ground Station; it does not attach USB devices.

## Method 2: Docker Desktop

Complete the common [Windows and USB preparation](#usb-sdrs) first. This method
runs Ground Station on Docker Desktop's engine, which has its own Linux VM and
USB/IP setup. It is not the native Ubuntu engine used in Method 1.

### 1. Install Docker Desktop

Install Docker Desktop, select **Linux containers**, and use its **WSL 2 backend**.
Do not start a second Ground Station instance on the same ports. If moving an
existing installation, follow [Moving existing Docker Desktop data](#moving-existing-docker-desktop-data)
and keep the current data safe before switching engines.

### 2. Attach the receiver to Docker Desktop's VM

Docker Desktop does not provide direct USB passthrough. Follow Docker's
[USB/IP setup instructions](https://docs.docker.com/desktop/features/usbip/)
to make the shared Windows receiver available inside **Desktop's own VM** before
starting Ground Station. This setup uses a privileged helper container to reach
the VM's USB/IP tools; that helper is separate from the Ground Station container.

The `usbipd attach --wsl` command used in Method 1 is not a substitute for checking
USB access in Desktop's VM. Likewise, adding a device flag alone cannot forward
a receiver that Desktop's VM cannot see. Confirm that the receiver's Linux USB
node is available there before continuing with the container command below.

This project's USB reception and reattachment checks cover Method 1. Docker's
USB/IP instructions describe the Desktop mechanism, but this guide does not yet
establish SDR compatibility or reception performance through that separate path.
For the verified USB setup, use Method 1.

### 3. Pull the image and run Ground Station with USB access

In PowerShell, replace `<version>` with a release tag:

```powershell
$image = "ghcr.io/sgoudelis/ground-station:<version>-amd64"
docker pull $image
docker volume create ground-station-data
docker run -d --name ground-station --restart unless-stopped -p 7002:7000 --mount type=volume,source=ground-station-data,target=/app/backend/data --volume /dev/bus/usb:/dev/bus/usb --device-cgroup-rule "c 189:* rwm" $image
```

The USB bus mount and device rule are part of this initial launch too. They grant
access to the USB devices already forwarded into Desktop's VM and allow new
Linux USB nodes to become visible after reattachment. The Ground Station
container does not need `--privileged`; Desktop's USB/IP setup helper does.

Open <http://localhost:7002>. In Docker Desktop settings, enable startup at login
if you want its engine to start automatically; the container restart policy
applies once that engine starts. USB/IP attachment may need repeating afterward.

### 4. Add your receivers and verify reception

You can check reception entirely in Ground Station:

1. Open **Hardware → SDRs → Add**.
2. Choose **RTL-SDR USB**. For a Blog V4, select **V4**.
3. Wait for the receiver list to load, select your dongle, and save it.
4. Open the **Waterfall** page, select the receiver you just saved, and press
   **Play**.
5. Check that the waterfall scrolls, the spectrum updates, and **FFTs/s** shows
   a value above zero. These indicate that Ground Station is receiving samples.

If the dongle does not appear, revisit the USB attachment and container setup
steps above. For a Blog V4, use a recent Ground Station image with V4 support.
Other supported USB receivers can use their matching USB option or
**SoapySDR USB**.

For remote receivers, choose **Soapy Remote**, enter the server address and port,
and choose **TCP** in **Stream transport** if UDP receives no samples. Use a
recent image that includes this selector; [development images](DEVELOPMENT_IMAGES.md)
can be used when testing unreleased changes. The selection is saved per SDR;
UDP remains the application's default.

Docker Desktop 4.34 and later can enable host networking under **Settings →
Resources → Network**. When using `--network host`, remove `-p` and set
`-e GS_HTTP_PORT=7002` to keep that HTTP port. Retain the USB mount and device
rule. Host networking can improve discovery but does not establish USB access
or guarantee that SoapyRemote UDP will work.

### Why discovery can work while UDP streaming fails

SoapyRemote uses TCP for control and negotiates separate UDP ports for sample
streaming. Its server expects the client to use the UDP port advertised through
that control connection. Docker Desktop can send the packets from a different
Windows-side source port, breaking the initial flow-control acknowledgement.

Desktop host networking still runs through Desktop's Linux environment and
forwarding layer. WSL mirrored networking by itself does not remove that inner
layer. A successful discovery or probe checks the control path; verify actual
reception in the waterfall too. Increasing buffers or changing only the
control-port firewall rule does not correct a translated UDP endpoint.

TCP is the simpler remote-receiver transport when keeping Docker Desktop.
Method 1 provides the verified USB and remote-UDP combination.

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

To switch methods, stop the current app instance and release its USB attachment
before attaching the receiver through the other method. Preserve any newer
application data before restarting an older Desktop copy. If undoing the
mirrored-networking setup, restore the previous `.wslconfig`, or remove only the
file created for this setup if none existed before, and restart WSL. Keep
unrelated WSL settings intact.
Use TCP for remote SDR streaming on the Desktop path when UDP ports are translated.
Do not unregister distributions or delete volumes merely to switch backends.

## Reconnecting USB receivers and returning them to Windows

The shared/bound configuration persists, but attachment is not a permanent boot
configuration. After a Windows restart, WSL shutdown, or unplugging the dongle:

1. Check `usbipd list` and wait for Windows to enumerate the receiver again.
   Recheck its BUSID if it was moved or reconnected.
2. For **Method 1**, repeat `usbipd attach --wsl --busid $busId` with the current
   BUSID. For **Method 2**, repeat the USB/IP attachment into Desktop's VM.
3. Restart an interrupted receiver stream in Ground Station and confirm that
   the waterfall updates again.

The directory mount and device rule in both launch commands permit newly
created Linux USB nodes without container recreation, once forwarding into the
correct engine's Linux environment is working. These instructions do not
install automatic USB attachment.

To release a receiver attached to WSL, stop its stream and run in PowerShell:

```powershell
usbipd detach --busid $busId
```

To remove its persistent shared configuration as well, run
`usbipd unbind --busid $busId` in administrator PowerShell. Desktop users should
also release the USB/IP attachment using Docker's procedure before returning
the device to Windows.

## References

- [Microsoft WSL networking and mirrored mode](https://learn.microsoft.com/windows/wsl/networking#mirrored-mode-networking)
- [Docker Engine installation on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Desktop host-networking limitations](https://docs.docker.com/engine/network/drivers/host/#docker-desktop)
- [Microsoft USB devices in WSL](https://learn.microsoft.com/windows/wsl/connect-usb)
- [Docker Desktop USB/IP setup](https://docs.docker.com/desktop/features/usbip/)
