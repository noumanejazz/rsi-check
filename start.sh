#!/usr/bin/env bash
# Start everything. Run it in Terminal:  ./start.sh
#
# It starts the website (the one program that reads all coins, sends the phone alerts and serves the dashboard) and, on a
# MacBook, switches lid-closed server mode on. It also starts them again at every login. Everything else (settings,
# pausing notifications, server mode on and off, the password) is done on the website.
#
# The first time it asks for two things, in the terminal:
#   - a website password (12+ characters; only a salted hash is kept)
#   - on a MacBook, your Mac password ONCE, to allow the website to switch server mode (a narrow sudo rule that lists
#     exactly the power commands needed, see server-mode.sh)
# It also puts a small icon in the menu bar (once): a click on it runs ./stop.sh or ./start.sh for you.
# Stop everything with ./stop.sh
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
    # no "ProcessType": launchd's Background class slows the CPU, timers and network (a 200-coin run took 16 s
    # instead of 10 s), and this is the page you wait for
    # a LaunchAgent's PATH has no Homebrew (cloudflared) and no /usr/sbin (ioreg, for the lid check)
    "EnvironmentVariables": {"PATH": os.path.dirname(python) + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
    "StandardOutPath": "/dev/null",               # everything is logged to logs/web.log (rotated)
    "StandardErrorPath": f"{d}/logs/web.err.log", # crashes only
}
os.makedirs(os.path.join(d, "logs"), exist_ok=True)   # launchd does not create the log folder
with open(path + ".tmp", "wb") as f:
    plistlib.dump(job, f)
os.replace(path + ".tmp", path)
PY
}

stop_agent() {
  if agent_loaded; then
    launchctl bootout "gui/$(id -u)/$WEB_LABEL" || die "could not stop $WEB_LABEL"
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

wait_for_url() {
  local i
  for ((i = 0; i < URL_WAIT_S; i++)); do
    [[ -s "$WEB_URL_FILE" ]] && { head -n 1 "$WEB_URL_FILE"; return 0; }
    sleep 1
  done
  return 1
}

# The website password is typed here once (never passed as an argument, so it is not in `ps`).
ensure_password() {
  local python=$1 checked
  if checked="$("$python" "$DIR/webapp.py" --check 2>&1)"; then return 0; fi
  case "$checked" in
    *"no website password"*)
      [[ -t 0 ]] || die "no website password yet: run ./start.sh in a terminal to choose one"
      echo "Choose a password for the website (12 or more characters). You type it once per device."
      "$python" "$DIR/webapp.py" --set-password || die "the password was not saved" ;;
    *) echo "$checked" >&2; die "fix the settings error above first" ;;
  esac
}

# MacBook only: server mode on. The first time, the terminal asks for your Mac password once (server-mode.sh setup).
start_server_mode() {
  local status
  [[ -f "$DIR/server-mode.sh" ]] || return 0
  status="$(bash "$DIR/server-mode.sh" status --porcelain 2>/dev/null || true)"
  if [[ "$status" != *"has_lid=1"* ]]; then
    echo "Server mode: this Mac has no lid, nothing to switch on."
    return 0
  fi
  if [[ "$status" != *"ready=1"* ]]; then
    if [[ -t 0 ]]; then
      echo
      echo "Server mode needs a one-time permission."
      bash "$DIR/server-mode.sh" setup || { echo "warning: the permission was not installed, so server mode stays off. Run ./start.sh again to retry."; return 0; }
    else
      echo "note: server mode needs a one-time permission: run ./start.sh in a terminal (it asks for your Mac password once)."
      return 0
    fi
  fi
  bash "$DIR/server-mode.sh" on --no-password \
    || echo "warning: server mode could not be switched on; try the Server page on the website."
}

# The menu bar icon: one click runs ./start.sh or ./stop.sh. Installed only from a terminal run (the icon itself runs this script
# without a terminal, and must never replace itself while it is running); a build problem never stops the website.
ensure_menubar() {
  [[ -t 0 && -f "$DIR/menubar.sh" ]] || return 0
  bash "$DIR/menubar.sh" install || echo "note: the menu bar icon could not be installed (it needs: xcode-select --install); everything else works."
}

is_macos || die "this is for the Mac (launchd) deployment only"
# macOS privacy (TCC) blocks background jobs from reading these folders.
case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*)
    die "move this folder out of Desktop/Documents/Downloads (e.g. to ~/rsi-alert), then rerun" ;;
esac
python="$(find_python)"
ensure_password "$python"
port="$("$python" "$DIR/webapp.py" --check 2>/dev/null | awk '/^port /{print $2}')"
[[ -n "$port" ]] || die "could not read the website port from config.json"
have_cloudflared || echo "note: cloudflared is not installed (brew install cloudflared), so the website will only work on this Mac."

stop_agent                 # a second ./start.sh simply restarts it
rm -f "$WEB_URL_FILE"      # so the address printed below is the new tunnel's
write_agent "$python"
start_agent
echo
echo "Website started (also after every login). Log: $DIR/logs/web.log"
echo "  This Mac:       http://127.0.0.1:$port"
if have_cloudflared; then
  echo "Opening the tunnel (up to ${URL_WAIT_S} s)..."
  if url="$(wait_for_url)"; then
    echo "  From anywhere:  $url"
    echo "  (the address changes whenever the tunnel restarts; the new one is pushed to your phone)"
  else
    echo "  The tunnel address is not ready yet; it is pushed to your phone, or read it in logs/web.log."
  fi
fi
start_server_mode
ensure_menubar
echo
echo "Everything else (settings, pause, server mode, password) is on the website. Stop everything with ./stop.sh"
