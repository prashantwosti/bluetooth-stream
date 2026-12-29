#!/bin/bash
# Play the stream on this computer (macOS or Linux): switches Bluetooth on at
# the server, plays until Ctrl+C, then switches it off again.
#
#   ./play.sh http://bluetooth-stream.local:8095
#
# The address and password can also be saved in play.conf next to this script:
#   URL=http://bluetooth-stream.local:8095
#   PASSWORD=secret
set -u
URL=; PASSWORD=
conf=$(dirname "$0")/play.conf
[ -f "$conf" ] && . "$conf"
URL=${1:-$URL}; URL=${URL%/}
[ -n "$URL" ] || { echo "Usage: $0 http://<server address>:8095"; exit 1; }
command -v ffplay >/dev/null || { echo "ffplay is missing. Install ffmpeg (macOS: brew install ffmpeg)."; exit 1; }

# The password goes in through a pipe, so it does not show up in process lists.
get() { curl -fsS -K <([ -z "$PASSWORD" ] || printf 'user = "me:%s"\n' "$PASSWORD") "$@"; }
post() { get -m 30 -X POST -H 'X-Bluetooth-Stream: 1' -d '{}' "$URL/api/$1" >/dev/null; }
finish() { trap - EXIT INT TERM; echo; post off && echo "Bluetooth off."; exit; }

post on || { echo "Cannot switch on Bluetooth at $URL"; exit 1; }
trap finish EXIT INT TERM
echo "Bluetooth on. Waiting for sound. Ctrl+C stops. Panel: $URL"
while :; do
  rate=$(get -m 10 "$URL/api/state" | sed -nE 's/.*"rate": ([0-9]+).*/\1/p')
  if [ "${rate:-0}" -gt 0 ]; then
    echo "Playing (${rate} Hz)."
    get -N "$URL/stream" | ffplay -hide_banner -loglevel error -nodisp -autoexit \
      -fflags nobuffer -flags low_delay -probesize 32 -analyzeduration 0 \
      -f s16le -ar "$rate" -ch_layout stereo -i -
    echo "Stream ended. Waiting."
  fi
  sleep 1
done
