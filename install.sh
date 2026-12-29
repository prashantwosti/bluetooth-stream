#!/bin/bash
# Installs Bluetooth Stream on this Linux computer. Safe to run again.
set -eu
cd "$(dirname "$0")"
fail() { echo "Stopped: $*" >&2; exit 1; }
root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }

[ "$(uname -s)" = Linux ] || fail "this needs Linux. On a Mac or PC, install it on a Raspberry Pi and use play.sh here."
command -v docker >/dev/null || fail "Docker is missing. See https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing. See https://docs.docker.com/compose/install/linux/"
if docker info >/dev/null 2>&1; then dc() { docker compose "$@"; }; else dc() { root docker compose "$@"; }; fi
ls /sys/class/bluetooth/hci* >/dev/null 2>&1 || fail "no Bluetooth adapter found. Plug one in and try again."
[ -e /dev/rfkill ] || fail "/dev/rfkill is missing. Try: sudo modprobe rfkill"

if systemctl is-active --quiet bluetooth 2>/dev/null || systemctl is-enabled --quiet bluetooth 2>/dev/null; then
  echo "This computer's own Bluetooth service has to be turned off, because only one"
  echo "program can use the radio. Bluetooth keyboards, mice and headphones connected"
  echo "to THIS computer will stop working. Undo: sudo systemctl enable --now bluetooth"
  read -r -p "Turn it off? [y/N] " answer </dev/tty || answer=
  case $answer in [Yy]*) root systemctl disable --now bluetooth ;; *) fail "nothing was changed." ;; esac
fi

if [ ! -e .env ]; then
  password=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')
  sed "s/^PASSWORD=.*/PASSWORD=$password/" .env.example > .env
  chmod 600 .env
fi
dc up -d --build

value() { sed -n "s/^$1=//p" .env | tail -1; }
port=$(value PORT); port=${port:-8095}
ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
echo
if grep -q '^MDNS_NAME=' .env; then name=$(value MDNS_NAME); else name=bluetooth-stream; fi
if [ -n "$name" ]; then
  echo "Ready: http://$name.local:$port"
  echo "   or: http://${ip:-<server address>}:$port"
else
  echo "Ready: http://${ip:-<server address>}:$port"
fi
[ -z "$(value PASSWORD)" ] || echo "Password: $(value PASSWORD)   (any user name; change it in .env)"
if command -v ufw >/dev/null && root ufw status 2>/dev/null | grep -q '^Status: active'; then
  net=$(ip -4 route show scope link 2>/dev/null | awk -v ip="$ip" 'index($0, "src " ip) {print $1; exit}')
  echo
  echo "The ufw firewall is on. If the page does not open, allow it from your network:"
  echo "  sudo ufw allow from ${net:-192.168.1.0/24} to any port $port proto tcp"
fi
