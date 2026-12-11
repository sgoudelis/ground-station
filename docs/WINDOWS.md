# Running Ground Station on Windows 11

Run Ground Station on Windows 11 using one of these methods. Both include
USB receiver setup and use the same Linux application image.

| Method | Local USB SDRs | Remote SoapySDR receivers |
| --- | --- | --- |
| [Docker Engine inside WSL 2 (recommended)](#method-1-docker-engine-inside-wsl-2-recommended) | Forward receivers with usbipd-win | UDP, TCP, and discovery with mirrored networking |
| [Docker Desktop](#method-2-docker-desktop) | Requires Docker Desktop's USB/IP setup | Enter the server address; use TCP if UDP fails |

**USB SDR reception through Docker Desktop has not been verified by this
project. Use Method 1 for the recommended USB setup.** Docker Compose is not
required.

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

Use usbipd-win **5.0 or newer**. In administrator PowerShell, install it with
Windows Package Manager:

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
check `usbipd --version`.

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

Repeat sharing and attachment for each USB receiver you add.

Continue with one method below to attach the shared receiver. While attached,
the receiver is available to Ground Station instead of Windows SDR applications.

## Method 1: Docker Engine inside WSL 2 (recommended)

This method runs Docker and your USB receivers inside a dedicated Ubuntu 24.04
WSL distribution. Mirrored networking supports remote receiver discovery and
UDP streaming.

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

Run the remaining Linux commands **inside Ubuntu**. Commands labelled
PowerShell run in a separate Windows PowerShell window.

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

If Docker cannot start because systemd is unavailable, follow
[the systemd troubleshooting steps](WINDOWS_TROUBLESHOOTING.md#docker-does-not-start-in-ubuntu).

On an existing Docker installation, follow [Docker's installation instructions](https://docs.docker.com/engine/install/ubuntu/)
for package conflicts and repository updates before replacing any configuration.

Confirm that Docker uses the Ubuntu engine:

```bash
sudo docker info --format '{{.OperatingSystem}}'
```

The operating system should identify Ubuntu, not Docker Desktop. If it reports
Desktop, check WSL integration and the selected Docker context before continuing.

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

Inside Ubuntu, replace `<version>` with the image version shown on the
[latest release page](https://github.com/sgoudelis/ground-station/releases/latest).

If moving an existing Docker Desktop installation, follow the
[migration guide](WINDOWS_MIGRATION.md) before starting the new container.

```bash
GS_IMAGE="ghcr.io/sgoudelis/ground-station:<version>-amd64"
sudo docker pull "$GS_IMAGE"
sudo docker volume create ground-station-data
sudo install -d -m 0755 /dev/bus/usb
sudo docker run -d \
  --name ground-station \
  --restart unless-stopped \
  --shm-size=256m \
  --network host \
  -e GS_HTTP_PORT=7002 \
  --mount type=volume,source=ground-station-data,target=/app/backend/data \
  --volume /dev/bus/usb:/dev/bus/usb \
  --device-cgroup-rule='c 189:* rwm' \
  --log-opt max-size=10m \
  --log-opt max-file=3 \
  "$GS_IMAGE"
```

The USB options allow the container to access receivers attached to WSL,
including after reconnection.

Do not add `-p` in host mode; `GS_HTTP_PORT=7002` sets the web interface port.

Open <http://localhost:7002> on Windows and wait for Ground Station to load.
Continue with [Add your receivers and verify reception](#add-your-receivers-and-verify-reception).

## Method 2: Docker Desktop

Complete the common [Windows and USB preparation](#usb-sdrs) first.

### 1. Install Docker Desktop

Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/),
select **Linux containers**, and use its **WSL 2 backend**. Start Docker Desktop
before continuing.

### 2. Attach the receiver to Docker Desktop's VM

Follow Docker's [USB/IP setup instructions](https://docs.docker.com/desktop/features/usbip/)
to attach your shared receiver to **Docker Desktop's Linux VM**. Confirm that
the receiver is available there before continuing. This procedure uses a
privileged helper container; the Ground Station container itself does not need
`--privileged`.

### 3. Pull the image and run Ground Station with USB access

In PowerShell, replace `<version>` with the image version shown on the
[latest release page](https://github.com/sgoudelis/ground-station/releases/latest):

```powershell
$image = "ghcr.io/sgoudelis/ground-station:<version>-amd64"
docker pull $image
docker volume create ground-station-data
docker run -d --name ground-station --restart unless-stopped --shm-size=256m -p 7002:7000 --mount type=volume,source=ground-station-data,target=/app/backend/data --volume /dev/bus/usb:/dev/bus/usb --device-cgroup-rule "c 189:* rwm" $image
```

Open <http://localhost:7002> and wait for Ground Station to load. Continue with
[Add your receivers and verify reception](#add-your-receivers-and-verify-reception).

### 4. Enable remote server discovery (optional)

Docker Desktop **4.34 or newer** offers host networking under **Settings →
Resources → Network**. To use it, enable the setting and recreate the container:
remove `-p 7002:7000` and add `--network host -e GS_HTTP_PORT=7002` to the launch
command. Keep the USB options and data volume.

For remote SoapySDR receivers, enter the server address manually if discovery
is unavailable. Select **TCP** if UDP does not stream.

## Add your receivers and verify reception

Open <http://localhost:7002> and add your receiver:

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

To add a remote receiver, choose **Soapy Remote**, discover or enter the server
address and port, and save it. UDP is the default transport. With Docker
Desktop, select **TCP** in **Stream transport** if UDP receives no samples.
The transport selection is saved per receiver.

Start reception on the **Waterfall** page and check that the spectrum and
waterfall update.

## Open Ground Station from another computer

Open `http://<WINDOWS-LAN-IP>:7002` from another computer on your LAN.

Keep Windows and Hyper-V firewalls enabled. If another LAN machine cannot reach
the UI, allow TCP 7002 from your LAN subnet. For example, in **administrator
PowerShell**, replacing the example subnet with your own:

```powershell
$lanSubnet = "192.168.1.0/24"
New-NetFirewallRule -Name "GroundStation-LAN" -DisplayName "Ground Station LAN" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 7002 -RemoteAddress $lanSubnet -Profile Any
```

If access still fails, follow the
[LAN access troubleshooting steps](WINDOWS_TROUBLESHOOTING.md#another-computer-cannot-open-ground-station).

## Reconnecting USB receivers and returning them to Windows

The shared/bound configuration persists, but attachment is not a permanent boot
configuration. After a Windows restart, WSL shutdown, or unplugging the dongle:

1. Check `usbipd list` and wait for Windows to enumerate the receiver again.
   Recheck its BUSID if it was moved or reconnected, and set `$busId` again in
   any new PowerShell window.
2. For **Method 1**, repeat `usbipd attach --wsl --busid $busId` with the current
   BUSID. For **Method 2**, repeat the USB/IP attachment into Desktop's VM.
3. Restart an interrupted receiver stream in Ground Station and confirm that
   the waterfall updates again.

To release a receiver attached to WSL, stop its stream and run in PowerShell:

```powershell
usbipd detach --busid $busId
```

To remove its persistent shared configuration as well, run
`usbipd unbind --busid $busId` in administrator PowerShell. Desktop users should
also release the USB/IP attachment using Docker's procedure before returning
the device to Windows.

## Updates

Stop Ground Station and back up its data before updating. Pull the new release
image, remove the old container, and repeat your method's launch command using
the **same data volume**. Open the application and check reception afterward.
Keep the data volume when replacing the container.

## Start automatically at Windows login

For **Docker Desktop**, enable startup at login in Docker Desktop settings.

For **Docker Engine inside WSL 2**, follow the steps below to start Docker and
Ground Station after you log in to Windows. Keep WSL running so the container
can continue serving the application.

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
login.

After a reboot, [reattach your USB receiver](#reconnecting-usb-receivers-and-returning-them-to-windows)
before using it. The login task starts Ground Station; USB attachment is a
separate step.

## More help

- [Windows troubleshooting](WINDOWS_TROUBLESHOOTING.md)
- [Move an existing Docker Desktop installation to WSL 2](WINDOWS_MIGRATION.md)

## References

- [Microsoft WSL networking and mirrored mode](https://learn.microsoft.com/windows/wsl/networking#mirrored-mode-networking)
- [Docker Engine installation on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Desktop host-networking limitations](https://docs.docker.com/engine/network/drivers/host/#docker-desktop)
- [Microsoft USB devices in WSL](https://learn.microsoft.com/windows/wsl/connect-usb)
- [Docker Desktop USB/IP setup](https://docs.docker.com/desktop/features/usbip/)
