FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      bluez bluez-alsa-utils dbus python3 python3-dbus python3-gi tini \
 && rm -rf /var/lib/apt/lists/*
COPY main.conf /etc/bluetooth/main.conf
COPY dbus.conf /etc/dbus-1/system-local.conf
COPY start.sh server.py announce.py index.html /app/
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/bin/sh", "/app/start.sh"]
