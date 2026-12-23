#!/usr/bin/env bash
# The website for the macOS launchd deployment: a dashboard of every coin and a settings page, in any browser,
# nothing to install on the viewer's side. The LaunchAgent com.chnoumanejaz.rsiweb runs `webapp.py`, which serves
# 127.0.0.1:<web.port> and opens a Cloudflare quick tunnel (the `cloudflared` binary, optional) so the page is
# reachable from anywhere. The tunnel address changes whenever the tunnel restarts; it is saved in web.url and
# pushed to your phone through Bark each time. The password is asked once and only its hash is kept in .env.
# Usage: ./web.sh on|off|status|password
#   on        ask for a password if there is none, start the website now and at every login, show the address
#   off       stop and remove the website (alerts, server mode, menu bar icon and trigger are left alone)
#   status    show whether the website is running, the port and the current address
#   password  change the password and restart the website
# Like the menu bar icon and the iPhone trigger, it is independent of install.sh / uninstall.sh.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEB_LABEL="com.chnoumanejaz.rsiweb"
WEB_PLIST="${WEB_PLIST:-$HOME/Library/LaunchAgents/$WEB_LABEL.plist}"
WEB_URL_FILE="${WEB_URL_FILE:-$DIR/web.url}"
URL_WAIT_S="${WEB_URL_WAIT_S:-25}"

die() { echo "error: $*" >&2; exit 1; }

is_macos() { [[ "$(uname -s)" == "Darwin" ]]; }

agent_loaded() { launchctl print "gui/$(id -u)/$WEB_LABEL" >/dev/null 2>&1; }

find_python() {
  local python="${WEB_PYTHON:-}"
  [[ -n "$python" ]] || python="$(command -v python3 || true)"
  [[ -n "$python" ]] || die "python3 not found. Run: xcode-select --install"
  "$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "Python 3.9+ required"
  printf '%s\n' "$python"
}

have_cloudflared() {
  PATH="$PATH:${WEB_EXTRA_PATH-/opt/homebrew/bin:/usr/local/bin}" command -v cloudflared >/dev/null 2>&1
}

write_agent() {
  local python=$1
  mkdir -p "$(dirname "$WEB_PLIST")" || die "could not create $(dirname "$WEB_PLIST")"
  "$python" - "$WEB_PLIST" "$WEB_LABEL" "$python" "$DIR" <<'PY' || die "could not write $WEB_PLIST"
import os, plistlib, sys
path, label, python, d = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": [python, f"{d}/webapp.py"],
    "WorkingDirectory": d,
    "RunAtLoad": True,             # start now and at every login
    "KeepAlive": True,             # restart if it ever exits
    "ThrottleInterval": 10,        # never restart more often than every 10 s
    # no "ProcessType": launchd's Background class slows the CPU, timers and network (a 200-coin refresh took 16 s
    # instead of 10 s), and this is the page you wait for
    # a LaunchAgent's PATH has no Homebrew, where cloudflared lives
    "EnvironmentVariables": {"PATH": os.path.dirname(python) + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
    "StandardOutPath": "/dev/null",               # everything is logged to web.log (rotated)
    "StandardErrorPath": f"{d}/web.err.log",      # crashes only
}
with open(path + ".tmp", "wb") as f:
    plistlib.dump(job, f)
os.replace(path + ".tmp", path)
PY
}

stop_agent() {
  if agent_loaded; then
    launchctl bootout "gui/$(id -u)/$WEB_LABEL" || die "could not stop $WEB_LABEL"
    echo "Stopped $WEB_LABEL"
  fi
}

start_agent() {
  local uid
  uid="$(id -u)"
  if ! launchctl bootstrap "gui/$uid" "$WEB_PLIST" 2>/dev/null; then
    sleep 1   # bootout can still be finishing; try once more
    launchctl bootstrap "gui/$uid" "$WEB_PLIST" || die "launchctl bootstrap failed"
  fi
}

# The password is typed on a terminal (never passed as an argument, so it is not in `ps`).
set_password() {
  local python=$1
  [[ -t 0 ]] || die "no password yet: run ./web.sh $2 in a terminal to choose one"
  "$python" "$DIR/webapp.py" --set-password || die "the password was not saved"
}

port_of() {
  "$1" "$DIR/webapp.py" --check 2>/dev/null | awk '/^port /{print $2}'
}

wait_for_url() {
  local i
  for ((i = 0; i < URL_WAIT_S; i++)); do
    [[ -s "$WEB_URL_FILE" ]] && { head -n 1 "$WEB_URL_FILE"; return 0; }
    sleep 1
  done
  return 1
}

cmd_on() {
  local python port url checked
  is_macos || die "the website is for the macOS launchd deployment only"
  # macOS privacy (TCC) blocks background jobs from reading these folders.
  case "$DIR" in
    "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*)
      die "move this folder out of Desktop/Documents/Downloads (e.g. to ~/rsi-alert), then rerun" ;;
  esac
  python="$(find_python)"
  if ! checked="$("$python" "$DIR/webapp.py" --check 2>&1)"; then
    case "$checked" in
      *"no website password"*) set_password "$python" on ;;   # the one thing this command can fix itself
      *) echo "$checked" >&2; die "fix the settings error above first" ;;
    esac
  fi
  port="$(port_of "$python")"
  [[ -n "$port" ]] || die "could not read the website port from config.json"
  have_cloudflared || echo "note: cloudflared is not installed (brew install cloudflared), so the website will only work on this Mac: http://127.0.0.1:$port"

  stop_agent
  rm -f "$WEB_URL_FILE"   # so the address printed below is the new tunnel's
  write_agent "$python"
  start_agent
  echo
  echo "Website is ON (also after every login). Log: $DIR/web.log"
  echo "  This Mac:       http://127.0.0.1:$port"
  if have_cloudflared; then
    echo "Opening the tunnel (up to ${URL_WAIT_S} s)..."
    if url="$(wait_for_url)"; then
      echo "  From anywhere:  $url"
      echo "The address changes whenever the tunnel restarts; the new one is pushed to your phone and kept in web.url."
    else
      echo "The tunnel address is not ready yet. See it with: ./web.sh status (or in web.log)"
    fi
  fi
  echo "Log in with the password you chose. Remove with ./web.sh off"
}

cmd_off() {
  local did=0
  is_macos || { echo "Not macOS: nothing to undo."; return 0; }
  if agent_loaded || [[ -f "$WEB_PLIST" ]]; then did=1; fi
  stop_agent
  if [[ -f "$WEB_PLIST" ]]; then
    rm -f "$WEB_PLIST" || die "could not remove $WEB_PLIST"
    echo "Removed $WEB_PLIST"
  fi
  rm -f "$WEB_URL_FILE"
  if (( did )); then
    echo "Website is OFF. Your password (a hash in .env) and config.web.json are kept."
  else
    echo "Website is already off: nothing to undo."
  fi
}

cmd_status() {
  local python port
  is_macos || { echo "Not macOS: the website is not available."; return 0; }
  if agent_loaded; then echo "Website:   running ($WEB_LABEL)"
  elif [[ -f "$WEB_PLIST" ]]; then echo "Website:   installed, not loaded"
  else echo "Website:   not installed"; fi
  python="${WEB_PYTHON:-$(command -v python3 || true)}"
  if [[ -n "$python" ]] && port="$(port_of "$python")" && [[ -n "$port" ]]; then
    echo "Password:  set; port $port (http://127.0.0.1:$port on this Mac)"
  else
    echo "Password:  not set, or config.json has an error (run: python3 webapp.py --check)"
  fi
  if [[ -s "$WEB_URL_FILE" ]]; then echo "Address:   $(head -n 1 "$WEB_URL_FILE")"
  else echo "Address:   none (the tunnel is not open)"; fi
}

cmd_password() {
  local python
  is_macos || die "the website is for the macOS launchd deployment only"
  python="$(find_python)"
  set_password "$python" password
  if agent_loaded; then
    stop_agent
    start_agent
    echo "Website restarted with the new password."
  fi
}

case "${1:-}" in
  on)       cmd_on ;;
  off)      cmd_off ;;
  status)   cmd_status ;;
  password) cmd_password ;;
  *) echo "usage: $0 on|off|status|password" >&2; exit 2 ;;
esac
