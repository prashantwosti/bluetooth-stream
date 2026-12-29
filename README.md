# Bluetooth Stream

Turns a Linux computer with Bluetooth, such as a Raspberry Pi, into a Bluetooth
speaker that you listen to in a web browser.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/overview-dark.svg">
  <img src="docs/overview-light.svg" alt="Any Bluetooth device sends sound over Bluetooth to a Raspberry Pi, which sends it over the home network to any browser" width="680">
</picture>

It is handy when the sound is on a Bluetooth transmitter but you want to hear it
on a computer. Macs, for example, cannot receive Bluetooth audio.

- One web page: Bluetooth on/off, pairing, connect, forget, name, listen.
- Bluetooth is **off until you turn it on**, also after a reboot, so your
  transmitter does not grab it when you don't want it to.
- While on, it calls your paired device every 15 seconds until it connects.
- Runs in one container with its own Bluetooth software.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.svg">
  <img src="docs/how-it-works-light.svg" alt="The sound is sent as small Bluetooth packets, unpacked into plain audio on the Raspberry Pi, and played in the browser" width="680">
</picture>

1. Your phone, TV or console sees the Pi as Bluetooth headphones and sends it
   compressed sound.
2. On the Pi, BlueZ receives it and BlueALSA unpacks it into plain audio.
3. `server.py` sends a copy to everyone who is listening. If a listener falls
   behind, it skips old sound instead of adding more and more delay.
4. The browser keeps a small buffer (about 60 ms) to smooth out the network, then
   plays the sound.

The buttons on the page work the other way: `server.py` tells BlueZ to turn on,
pair or connect.

## You need

- Linux with Docker and the Compose plugin
- A Bluetooth adapter, built in or USB
- Not Docker Desktop on Mac or Windows: it cannot reach the Bluetooth radio

Tested on a Raspberry Pi 3B (64-bit Debian 13) with a UGREEN BT501
transmitter and a PlayStation 5 connected directly.
Reports from other hardware are welcome.

## Install

On the Linux computer:

```bash
git clone https://github.com/prashantwosti/bluetooth-stream.git
cd bluetooth-stream
./install.sh
```

It checks your system, asks before turning off the computer's own Bluetooth
service and creates a password. Then open this on any device in your home network:

**http://bluetooth-stream.local:8095**

If that does not open (some older Android phones and guest networks do not support
`.local` names), use the IP address that the installer prints.

> **Bluetooth keyboards, mice and headphones connected to that same computer
> will stop working**, because only one program can use the radio. A second USB
> adapter does not help: the computer's own service claims every adapter.

## Use

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.jpg">
  <img src="docs/dashboard-light.jpg" alt="The web page with the Bluetooth name, on/off, listen and pairing controls, and two paired devices" width="420">
</picture>

1. Turn off nearby Bluetooth headphones and speakers, so your transmitter does
   not pick those.
2. Click **Start pairing**, then put your transmitter in pairing mode.
3. When it shows as connected, start some sound and click **Listen**.
4. Click **Turn off** when you are done. Closing the page leaves Bluetooth on.

To play without a browser on macOS or Linux (needs `ffmpeg`), use
`./play.sh http://bluetooth-stream.local:8095`. It turns Bluetooth on, and off again when you
press Ctrl+C.

## Settings

Edit `.env`, then run `docker compose up -d`. The Bluetooth name is set on the page.

| Setting | Default | |
|---|---|---|
| `PORT` | `8095` | Port of the page |
| `MDNS_NAME` | `bluetooth-stream` | The name before `.local`. Change it if you run two. Empty = no name |
| `PASSWORD` | created by `install.sh` | Any user name works. Empty = no password |
| `BIND` | `0.0.0.0` | `127.0.0.1` = only this computer, e.g. behind a proxy |
| `ADAPTER` | `hci0` | Which Bluetooth adapter to use |
| `ALLOWED_HOSTS` | | Extra host names, if you use your own domain |

## Good to know

- **Delay:** Bluetooth always adds some. Fine for music and most TV, not for
  competitive games.
- **Security:** the page uses plain HTTP, so use it on your home network only. For
  access from elsewhere put it behind a VPN or an HTTPS proxy.
- **Pairing has no PIN.** It is open for 3 minutes at most and closes when the
  first device has paired.
- **Sound quality:** standard Bluetooth SBC, sent on uncompressed (about 1.5 Mbit/s
  per listener).

## Problems

| | |
|---|---|
| Page does not open | Try the IP address instead of the `.local` name; the name does not work over a VPN. A firewall may block the port. `install.sh` prints the `ufw` command. |
| "Own Bluetooth service is using the radio" | `sudo systemctl disable --now bluetooth` |
| Transmitter never pairs | Move it closer, turn off other speakers and headphones, restart its pairing mode. |
| Paired but not connecting | Unplug the transmitter and plug it in again, or **Forget** and pair again. |
| Clicks or gaps | Move the devices closer. On a Raspberry Pi, check the power supply. |
| Anything else | `docker compose logs` |

## Remove

```bash
docker compose down -v
sudo systemctl enable --now bluetooth
```

The first command also deletes saved pairings.

## License

[MIT](LICENSE)
