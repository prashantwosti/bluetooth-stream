#!/bin/sh
# Private D-Bus + panel first, then BlueZ + BlueALSA once the host is ready.
# If any part dies the container exits and Docker restarts it (Bluetooth off).
set -eu
mkdir -p /run/dbus
rm -f /run/dbus/pid /run/setup-error
dbus-daemon --system --nofork --nopidfile &
for _ in $(seq 50); do [ -S /run/dbus/system_bus_socket ] && break; sleep 0.1; done
python3 -u /app/server.py &
web=$!
python3 -u /app/announce.py &  # optional extra: the container keeps running without it

# Two Bluetooth services cannot share one radio. We use the host's network
# namespace, so L2CAP sockets that exist before ours belong to the host. The
# kernel (rfcomm) keeps one itself; bluetoothd opens several.
host_bluetooth() { [ "$(tail -n +2 /proc/net/l2cap 2>/dev/null | wc -l)" -gt 1 ]; }
while host_bluetooth; do
  if [ ! -e /run/setup-error ]; then
    echo "This computer's own Bluetooth service is using the radio. On it, run: sudo systemctl disable --now bluetooth" | tee /run/setup-error >&2
  fi
  kill -0 $web 2>/dev/null || exit 1
  sleep 3
done
rm -f /run/setup-error

/usr/libexec/bluetooth/bluetoothd --nodetach &
bt=$!
sleep 1
"$(command -v bluealsad || command -v bluealsa)" -p a2dp-sink &
ba=$!

while kill -0 $bt 2>/dev/null && kill -0 $ba 2>/dev/null && kill -0 $web 2>/dev/null; do
  sleep 2
done
echo "a service exited, stopping container" >&2
exit 1
