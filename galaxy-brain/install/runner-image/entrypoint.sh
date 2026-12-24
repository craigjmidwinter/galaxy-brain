#!/bin/sh
# A lane container's PID 1: it holds the lane open until its deadline and then exits, so a lane outlives
# neither its gb-expires label nor the host's reaper. Its only argument is that deadline, GB_EXPIRES
# (epoch seconds), passed by the provider after the image name; no variable, secret, login or clone is read.
set -eu
case "${1:-}" in
  ''|*[!0-9]*) echo "usage: entrypoint.sh <GB_EXPIRES epoch seconds>" >&2; exit 2 ;;
esac
GB_EXPIRES=$1
trap 'exit 0' TERM INT
while :; do
  NOW=$(date +%s)
  [ "$NOW" -ge "$GB_EXPIRES" ] && exit 0
  LEFT=$((GB_EXPIRES - NOW))
  [ "$LEFT" -gt 60 ] && LEFT=60
  sleep "$LEFT" &
  wait $! || true
done
