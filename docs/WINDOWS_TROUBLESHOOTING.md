# Windows Troubleshooting

Use this guide if a step in the [Windows setup instructions](WINDOWS.md) does
not work. The initial setup and normal reception checks are in that guide.

## Docker does not start in Ubuntu

In the GroundStation Ubuntu terminal, check that systemd is running:

```bash
ps -p 1 -o comm=
```

The result should be `systemd`. If it is not, open `/etc/wsl.conf` inside Ubuntu
and merge in the following, preserving any other settings:

```ini
[boot]
systemd=true
```

Close WSL applications, quit Docker Desktop, and run `wsl --shutdown` in
PowerShell. Reopen the GroundStation distribution, then retry starting Docker:

```bash
sudo systemctl enable --now docker
```

## USB receiver does not appear

1. In PowerShell, run `usbipd list` and find the receiver.
2. If its state is **Not shared**, repeat the
   [sharing step](WINDOWS.md#share-the-intended-usb-receiver).
3. For the native WSL method, its state must be **Attached**. Repeat the
   [attachment step](WINDOWS.md#4-attach-your-usb-receiver-to-wsl) if necessary,
   then run `lsusb` inside Ubuntu to check that Linux sees it.
4. For Docker Desktop, complete Docker's
   [USB/IP procedure](https://docs.docker.com/desktop/features/usbip/) for its own
   VM. Attaching a receiver to Ubuntu does not replace that procedure.
5. Close other applications using the receiver, then reopen Ground Station's
   add/edit dialog and probe again.

Use a current Ground Station release with support for your receiver. For an
RTL-SDR Blog V4, choose **RTL-SDR USB → V4**, or use **SoapySDR USB**.

## Check mirrored networking and discovery

For the native WSL method, confirm that `.wslconfig` contains
`networkingMode=mirrored` under `[wsl2]` as described in the
[networking setup](WINDOWS.md#2-enable-mirrored-networking). Restart WSL after
changing that file.

Inside Ubuntu, inspect the network addresses and routes:

```bash
ip -brief address
ip route
```

The Windows LAN address should be visible in the mirrored interfaces. If WSL
still only has its private NAT address, check `.wslconfig` and restart WSL.
You can also enter a remote SoapySDR server's address manually in Ground Station.

## Remote receiver is detected but UDP does not stream

SoapyRemote uses TCP for control and negotiates separate UDP ports for sample
streaming. Its server expects the client to use the UDP port advertised through
that control connection. Docker Desktop can send the packets from a different
Windows-side source port, breaking the initial flow-control acknowledgement.

Desktop host networking still runs through Desktop's Linux environment and
forwarding layer. WSL mirrored networking by itself does not remove that inner
layer. A successful discovery or probe checks the control path; verify actual
reception in the waterfall too. Increasing buffers or changing only the
control-port firewall rule does not correct a translated UDP endpoint.

Select **TCP** in the receiver's **Stream transport** field when using Docker
Desktop if UDP receives no samples. For UDP and remote discovery, use the
[recommended WSL 2 method](WINDOWS.md#method-1-docker-engine-inside-wsl-2-recommended).

## Another computer cannot open Ground Station

First check that <http://localhost:7002> opens on the Windows machine, then use
its LAN IP address from the other computer. Apply the Windows firewall rule in
[the LAN access instructions](WINDOWS.md#open-ground-station-from-another-computer).

If Windows permits the port but Hyper-V policy still blocks the native WSL
method, add this matching rule in **administrator PowerShell**. Replace the
example subnet with your LAN subnet:

```powershell
$lanSubnet = "192.168.1.0/24"
New-NetFirewallHyperVRule -Name "GroundStation-WSL-LAN" -DisplayName "Ground Station WSL LAN" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 7002 -RemoteAddresses $lanSubnet -Action Allow
```

The web interface port is separate from the remote SoapySDR server's control
and sample-stream ports. A working web page does not confirm receiver streaming.

## Check startup status and logs

For the native WSL method, run these commands **inside Ubuntu**:

```bash
curl --fail http://127.0.0.1:7002/api/ready
sudo docker logs --tail 100 ground-station
```

For Docker Desktop, run these commands **in PowerShell**:

```powershell
Invoke-RestMethod http://localhost:7002/api/ready
docker logs --tail 100 ground-station
```

The readiness endpoint returns `ready: true` once the backend is available.
During startup, wait for the browser's loading page to open the application.
Use the container logs to investigate errors if startup does not complete.
