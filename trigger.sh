#!/usr/bin/env bash
# iPhone trigger for the macOS launchd deployment: send "notify" from the iPhone, get a Bark "Spot snapshot":
# Fear & Greed, then every coin's price, 30m/1h/4h RSI + trend, 1h/4h/1d/7d change. The iPhone posts the word to a secret ntfy.sh topic (NTFY_TRIGGER_TOPIC in
# .env); the LaunchAgent com.chnoumanejaz.rsitrigger runs `rsi_alert.py --listen`, which waits on that topic.
# Usage: ./trigger.sh on|off|status
#   on     check .env, send one snapshot as a test, start the listener now and at every login
#   off    stop and remove the listener (the RSI job, server mode and menu bar icon are left alone).
#          Like the menu bar icon, it is independent of install.sh / uninstall.sh, so stopping and starting the
#          alerts from the menu bar keeps it.
#   status show whether the listener is installed and running
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TR_LABEL="com.chnoumanejaz.rsitrigger"
TR_PLIST="${TRIGGER_PLIST:-$HOME/Library/LaunchAgents/$TR_LABEL.plist}"

die() { echo "error: $*" >&2; exit 1; }

is_macos() { [[ "$(uname -s)" == "Darwin" ]]; }

agent_loaded() { launchctl print "gui/$(id -u)/$TR_LABEL" >/dev/null 2>&1; }

find_python() {
  local python="${TRIGGER_PYTHON:-}"
  [[ -n "$python" ]] || python="$(command -v python3 || true)"
  [[ -n "$python" ]] || die "python3 not found. Run: xcode-select --install"
  "$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "Python 3.9+ required"
  printf '%s\n' "$python"
}

write_agent() {
  local python=$1
  mkdir -p "$(dirname "$TR_PLIST")" || die "could not create $(dirname "$TR_PLIST")"
  "$python" - "$TR_PLIST" "$TR_LABEL" "$python" "$DIR" <<'PY' || die "could not write $TR_PLIST"
import os, plistlib, sys
path, label, python, d = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": [python, f"{d}/rsi_alert.py", "--listen"],
    "WorkingDirectory": d,
    "RunAtLoad": True,             # start now and at every login
    "KeepAlive": True,             # restart if it ever exits (also after a config error is fixed)
    "ThrottleInterval": 10,        # never restart more often than every 10 s
    "ProcessType": "Background",
    "StandardOutPath": "/dev/null",               # everything is logged to logs/trigger.log (rotated)
    "StandardErrorPath": f"{d}/logs/trigger.err.log",  # crashes only
}
os.makedirs(os.path.join(d, "logs"), exist_ok=True)   # launchd does not create the log folder
with open(path + ".tmp", "wb") as f:
    plistlib.dump(job, f)
os.replace(path + ".tmp", path)
PY
}

stop_agent() {
  if agent_loaded; then
    launchctl bootout "gui/$(id -u)/$TR_LABEL" || die "could not stop $TR_LABEL"
    echo "Stopped $TR_LABEL"
  fi
}

cmd_on() {
  local python url uid
  is_macos || die "the iPhone trigger is for the macOS launchd deployment only"
  # macOS privacy (TCC) blocks background jobs from reading these folders.
  case "$DIR" in
    "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*)
      die "move this folder out of Desktop/Documents/Downloads (e.g. to ~/rsi-alert), then rerun" ;;
  esac
  python="$(find_python)"
  url="$("$python" "$DIR/rsi_alert.py" --trigger-url | tail -n 1)" \
    || die "set NTFY_TRIGGER_TOPIC in .env first (make one with: python3 rsi_alert.py --new-ntfy-topic)"
  echo "Sending one snapshot as a test (about a minute for 31 coins)..."
  "$python" "$DIR/rsi_alert.py" --snapshot-now || die "the test snapshot failed; fix the errors above first"

  stop_agent
  write_agent "$python"
  uid="$(id -u)"
  if ! launchctl bootstrap "gui/$uid" "$TR_PLIST" 2>/dev/null; then
    sleep 1   # bootout can still be finishing; try once more
    launchctl bootstrap "gui/$uid" "$TR_PLIST" || die "launchctl bootstrap failed"
  fi
  echo
  echo "iPhone trigger is ON (also after every login). Log: $DIR/logs/trigger.log"
  echo
  echo "On the iPhone, make a Shortcut (Shortcuts app > +) named for example \"RSI\":"
  echo "  1. Add the action \"Get Contents of URL\" with this URL (keep it private, it is the only key):"
  echo "       $url/publish?message=notify"
  echo "  2. Leave the method on GET. Run it from the Home Screen, a widget, Back Tap, the Action button"
  echo "     or \"Hey Siri, RSI\"."
  echo "The push arrives in about a minute while this Mac is awake and online. Remove with ./trigger.sh off"
}

cmd_off() {
  local did=0
  is_macos || { echo "Not macOS: nothing to undo."; return 0; }
  if agent_loaded || [[ -f "$TR_PLIST" ]]; then did=1; fi
  stop_agent
  if [[ -f "$TR_PLIST" ]]; then
    rm -f "$TR_PLIST" || die "could not remove $TR_PLIST"
    echo "Removed $TR_PLIST"
  fi
  if (( did )); then
    echo "iPhone trigger is OFF."
  else
    echo "iPhone trigger is already off: nothing to undo."
  fi
}

cmd_status() {
  local python
  is_macos || { echo "Not macOS: the iPhone trigger is not available."; return 0; }
  if agent_loaded; then echo "Listener:  running ($TR_LABEL)"
  elif [[ -f "$TR_PLIST" ]]; then echo "Listener:  installed, not loaded"
  else echo "Listener:  not installed"; fi
  python="${TRIGGER_PYTHON:-$(command -v python3 || true)}"
  if [[ -n "$python" ]] && "$python" "$DIR/rsi_alert.py" --trigger-url >/dev/null 2>&1; then
    echo "Topic:     NTFY_TRIGGER_TOPIC is set (show the URL with: python3 rsi_alert.py --trigger-url)"
  else
    echo "Topic:     NTFY_TRIGGER_TOPIC missing or invalid in .env"
  fi
}

case "${1:-}" in
  on)     cmd_on ;;
  off)    cmd_off ;;
  status) cmd_status ;;
  *) echo "usage: $0 on|off|status" >&2; exit 2 ;;
esac
