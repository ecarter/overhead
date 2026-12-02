#!/bin/bash
# Starts the bridge and opens the display full screen; closing the browser or Ctrl-C stops both.
#
#   ./run.sh              full screen (kiosk)
#   ./run.sh --window     in an ordinary app window
#   ./run.sh --no-browser just the bridge
#
# PYTHON=<python>       to use another Python, such as the one meshtastic is installed for
# BROWSER=<program>     to use another Chromium or Chrome
set -euo pipefail
cd "$(dirname "$0")"
mode=--kiosk
case "${1:-}" in
  ""|--kiosk) ;;
  --window) mode= ;;
  --no-browser) mode=none ;;
  *) sed -n '2,9s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
python=${PYTHON:-python3}
[[ $mode == none ]] && exec "$python" bridge.py

browser=${BROWSER:-}
if [[ -z $browser ]]; then
  for b in chromium chromium-browser google-chrome google-chrome-stable \
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
           "/Applications/Chromium.app/Contents/MacOS/Chromium"; do
    if command -v "$b" >/dev/null 2>&1; then browser=$b; break; fi
  done
fi
[[ -n $browser ]] || { echo "run.sh: no Chromium or Chrome found; set BROWSER, or use --no-browser" >&2; exit 1; }

log=$(mktemp)
bridge=
cleanup() { [[ -z $bridge ]] || kill "$bridge" 2>/dev/null || true; rm -f "$log"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"$python" bridge.py >"$log" &
bridge=$!
url=
for _ in $(seq 50); do
  url=$(sed -n 's/^overhead: \(http.*\)$/\1/p' "$log")
  [[ -n $url ]] && break
  kill -0 "$bridge" 2>/dev/null || { echo "run.sh: the bridge stopped" >&2; exit 1; }
  sleep 0.1
done
[[ -n $url ]] || { echo "run.sh: the bridge didn't start" >&2; exit 1; }
url=${url/0.0.0.0/127.0.0.1}
echo "overhead: $url"
# Its own profile, so it doesn't join a browser that's already open.
"$browser" --user-data-dir="${XDG_STATE_HOME:-$HOME/.local/state}/overhead-browser" \
  --no-first-run --noerrdialogs --password-store=basic $mode --app="$url"
