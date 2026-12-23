#!/usr/bin/env bash
# Stop everything. Run it in Terminal:  ./stop.sh
#
# It stops the website (so the alerts stop too) and switches lid-closed server mode off, putting your original power
# settings back. Start again with ./start.sh. Your settings, password and the one-time server mode permission are kept,
# so ./start.sh needs no password next time.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEB_LABEL="com.chnoumanejaz.rsiweb"
WEB_PLIST="${WEB_PLIST:-$HOME/Library/LaunchAgents/$WEB_LABEL.plist}"
WEB_URL_FILE="${WEB_URL_FILE:-$DIR/web.url}"

die() { echo "error: $*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || { echo "Not macOS: nothing to stop."; exit 0; }

did=0
if launchctl print "gui/$(id -u)/$WEB_LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/$WEB_LABEL" || die "could not stop $WEB_LABEL"
  did=1
fi
if [[ -f "$WEB_PLIST" ]]; then
  rm -f "$WEB_PLIST" || die "could not remove $WEB_PLIST"
  did=1
fi
rm -f "$WEB_URL_FILE"
if (( did )); then echo "Website stopped: the alerts are off too."; else echo "Website was already stopped."; fi

# Nothing runs the alerts any more, so the Mac must not stay awake in a bag. `--no-password` restores the saved power
# settings without asking; if the one-time permission is missing the script refuses before changing anything, and then
# (in a terminal) we fall back to the full `off`, which asks for your Mac password.
if [[ -f "$DIR/server-mode.sh" ]]; then
  if bash "$DIR/server-mode.sh" off --no-password; then
    :
  elif [[ -t 0 ]]; then
    echo "Switching server mode off with your Mac password instead..."
    bash "$DIR/server-mode.sh" off || echo "warning: server mode could NOT be switched off. Run ./server-mode.sh off, and do it before the laptop goes in a bag."
  else
    echo "warning: server mode could NOT be switched off from here. Run ./stop.sh in a terminal, and do it before the laptop goes in a bag." >&2
  fi
fi
