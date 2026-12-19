#!/usr/bin/env bash
# Menu bar icon for the macOS launchd deployment (see menubar/RSIMenu.swift).
# Usage: ./menubar.sh on|off|status
#   on     build "RSI Alert.app" with swiftc (Xcode Command Line Tools) into ~/Applications and start it now
#          and at every login (LaunchAgent com.chnoumanejaz.menubar). Run it again after moving this folder.
#   off    stop it and remove the app and the LaunchAgent (the RSI job and server mode are left as they are)
#   status show whether it is installed and running
# Left click opens the menu (interval, server mode on/off, logs, quit); right click starts the RSI alerts
# (chosen interval, 5 min by default) or stops everything (./uninstall.sh).
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MB_LABEL="com.chnoumanejaz.menubar"
APP="${MENUBAR_APP:-$HOME/Applications/RSI Alert.app}"
MB_PLIST="${MENUBAR_PLIST:-$HOME/Library/LaunchAgents/$MB_LABEL.plist}"
SRC="$DIR/menubar/RSIMenu.swift"
EXE_NAME="RSIMenu"
BUILD=""   # temporary build folder, removed on exit

die() { echo "error: $*" >&2; exit 1; }

is_macos() { [[ "$(uname -s)" == "Darwin" ]]; }

agent_loaded() { launchctl print "gui/$(id -u)/$MB_LABEL" >/dev/null 2>&1; }

# True when $APP is the app this script built (never delete or replace somebody else's app).
app_is_ours() {
  [[ -f "$APP/Contents/Info.plist" ]] || return 1
  [[ "$(plutil -extract CFBundleIdentifier raw -o - "$APP/Contents/Info.plist" 2>/dev/null)" == "$MB_LABEL" ]]
}

stop_agent() {
  if agent_loaded; then
    launchctl bootout "gui/$(id -u)/$MB_LABEL" || die "could not stop $MB_LABEL"
    echo "Stopped $MB_LABEL"
  fi
  # A copy opened by hand from Finder is not a launchd job; stop that too.
  pkill -f "$APP/Contents/MacOS/$EXE_NAME" 2>/dev/null || true
}

# build_app DEST PYTHON -> builds the bundle at DEST (a fresh path).
build_app() {
  local dest=$1 python=$2 child_path
  mkdir -p "$dest/Contents/MacOS" "$dest/Contents/Resources" || die "could not create $dest"
  echo "Building the menu bar app (the first build can take a minute)..."
  swiftc -O -swift-version 5 -o "$dest/Contents/MacOS/$EXE_NAME" "$SRC" || die "swiftc failed to build $SRC"
  # sudo runs this (SUDO_ASKPASS) when server mode is switched from the menu: the app shows a password dialog.
  printf '%s\n' '#!/bin/bash' \
    "exec \"\$(cd \"\$(dirname \"\$0\")/../MacOS\" && pwd)/$EXE_NAME\" --askpass \"\$@\"" \
    >"$dest/Contents/Resources/askpass" || die "could not write the askpass helper"
  chmod 755 "$dest/Contents/Resources/askpass" || die "could not chmod the askpass helper"
  # The scripts run with the python3 found now (launchd's own PATH has only the system python3).
  child_path="$(dirname "$python"):/usr/bin:/bin:/usr/sbin:/sbin"
  "$python" - "$dest/Contents/Info.plist" "$MB_LABEL" "$EXE_NAME" "$DIR" "$child_path" <<'PY' \
    || die "could not write Info.plist"
import plistlib, sys
path, bundle_id, exe, d, child_path = sys.argv[1:]
info = {
    "CFBundleIdentifier": bundle_id,
    "CFBundleName": "RSI Alert",
    "CFBundleDisplayName": "RSI Alert",
    "CFBundleExecutable": exe,
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "1.0",
    "CFBundleVersion": "1",
    "LSMinimumSystemVersion": "11.0",
    "LSUIElement": True,        # menu bar only: no Dock icon, no app menu
    "RSIAlertDir": d,
    "RSIAlertPath": child_path,
}
with open(path, "wb") as f:
    plistlib.dump(info, f)
PY
  codesign --force --sign - "$dest" >/dev/null 2>&1 || echo "WARNING: ad-hoc code signing failed; the app usually still runs."
}

write_agent() {
  local python=$1
  mkdir -p "$(dirname "$MB_PLIST")" || die "could not create $(dirname "$MB_PLIST")"
  "$python" - "$MB_PLIST" "$MB_LABEL" "$APP/Contents/MacOS/$EXE_NAME" "$DIR" <<'PY' \
    || die "could not write $MB_PLIST"
import os, plistlib, sys
path, label, exe, d = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": [exe],
    "RunAtLoad": True,                       # start at every login
    "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, but "Quit" stays quit until the next login
    "LimitLoadToSessionType": "Aqua",
    "ProcessType": "Interactive",
    "StandardOutPath": f"{d}/menubar.log",
    "StandardErrorPath": f"{d}/menubar.log",
}
with open(path + ".tmp", "wb") as f:
    plistlib.dump(job, f)
os.replace(path + ".tmp", path)
PY
}

cmd_on() {
  local python uid
  is_macos || die "the menu bar icon is for macOS only"
  [[ -f "$SRC" ]] || die "$SRC missing"
  command -v swiftc >/dev/null 2>&1 || die "swiftc not found. Install the Xcode Command Line Tools: xcode-select --install"
  python="$(command -v python3 || true)"
  [[ -n "$python" ]] || die "python3 not found. Run: xcode-select --install"
  if [[ -e "$APP" ]] && ! app_is_ours; then
    die "$APP exists and was not made by this script; move it away first"
  fi

  BUILD="$(mktemp -d -t rsi-menubar)" || die "mktemp failed"
  trap 'rm -rf "$BUILD"' EXIT
  build_app "$BUILD/RSI Alert.app" "$python"

  stop_agent
  rm -rf "$APP"
  mkdir -p "$(dirname "$APP")" || die "could not create $(dirname "$APP")"
  mv "$BUILD/RSI Alert.app" "$APP" || die "could not move the app to $APP"
  write_agent "$python"

  uid="$(id -u)"
  if ! launchctl bootstrap "gui/$uid" "$MB_PLIST" 2>/dev/null; then
    sleep 1   # bootout can still be finishing; try once more
    launchctl bootstrap "gui/$uid" "$MB_PLIST" || die "launchctl bootstrap failed"
  fi
  echo
  echo "Menu bar icon is ON (also after every login): $APP"
  echo "  - left click: status, interval, server mode on/off, logs, quit"
  echo "  - right click: start (./install.sh, the chosen interval, 5 min until you pick one)"
  echo "                 or stop everything (./uninstall.sh: the RSI alerts and server mode)"
  echo "  - dimmed chart = alerts stopped, chart = running, chart in a circle = running + server mode on"
  echo "  - log: $DIR/menubar.log. Remove with ./menubar.sh off"
}

cmd_off() {
  local did=0
  is_macos || { echo "Not macOS: nothing to undo."; return 0; }
  if agent_loaded || [[ -f "$MB_PLIST" ]] || app_is_ours; then did=1; fi
  stop_agent
  if [[ -f "$MB_PLIST" ]]; then
    rm -f "$MB_PLIST" || die "could not remove $MB_PLIST"
    echo "Removed $MB_PLIST"
  fi
  if app_is_ours; then
    rm -rf "$APP" || die "could not remove $APP"
    echo "Removed $APP"
  elif [[ -e "$APP" ]]; then
    echo "Left $APP alone (not made by this script)."
  fi
  if (( did )); then
    echo "Menu bar icon is OFF. The RSI job and server mode are unchanged (./uninstall.sh stops them)."
  else
    echo "Menu bar icon is already off: nothing to undo."
  fi
}

cmd_status() {
  is_macos || { echo "Not macOS: the menu bar icon is not available."; return 0; }
  if app_is_ours; then echo "App:          installed ($APP)"; else echo "App:          not installed"; fi
  if agent_loaded; then echo "Login agent:  loaded ($MB_LABEL)"
  elif [[ -f "$MB_PLIST" ]]; then echo "Login agent:  installed, not loaded (quit from the menu; back at next login)"
  else echo "Login agent:  not installed"; fi
}

case "${1:-}" in
  on)     cmd_on ;;
  off)    cmd_off ;;
  status) cmd_status ;;
  *) echo "usage: $0 on|off|status" >&2; exit 2 ;;
esac
