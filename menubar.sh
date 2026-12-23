#!/usr/bin/env bash
# The menu bar icon (menubar/RSIMenu.swift): one click runs ./stop.sh when the website is running, ./start.sh when it is not.
# You never need to run this: ./start.sh calls it (from a terminal) and it does nothing when the icon is already installed.
#   ./menubar.sh install   build "RSI Alert.app" with swiftc (Xcode Command Line Tools) into ~/Applications and start it now
#                          and at every login (LaunchAgent com.chnoumanejaz.menubar). Rebuilds only when the app, this
#                          folder or the python3 changed.
#   ./menubar.sh remove    stop it and delete the app and the LaunchAgent (the website is left as it is)
#   ./menubar.sh status    installed? running?
# ./stop.sh leaves the icon alone, so it can start everything again.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MB_LABEL="com.chnoumanejaz.menubar"
APP="${MENUBAR_APP:-$HOME/Applications/RSI Alert.app}"
MB_PLIST="${MENUBAR_PLIST:-$HOME/Library/LaunchAgents/$MB_LABEL.plist}"
SRC="$DIR/menubar/RSIMenu.swift"
EXE_NAME="RSIMenu"
BUILD=""   # temporary build folder, removed on exit

die() { echo "error: $*" >&2; exit 1; }

cleanup() { [[ -z "$BUILD" ]] || rm -rf "$BUILD"; }
trap cleanup EXIT

agent_loaded() { launchctl print "gui/$(id -u)/$MB_LABEL" >/dev/null 2>&1; }

# True when $APP is the app this script built (never delete or replace somebody else's app).
app_is_ours() {
  [[ -f "$APP/Contents/Info.plist" ]] || return 1
  [[ "$(plutil -extract CFBundleIdentifier raw -o - "$APP/Contents/Info.plist" 2>/dev/null)" == "$MB_LABEL" ]]
}

app_stamp() { plutil -extract RSIAlertStamp raw -o - "$APP/Contents/Info.plist" 2>/dev/null || true; }

# The PATH the scripts get when the icon runs them: the python3 found now (a launchd job's own PATH has only the system one).
child_path() {
  local python
  python="$(command -v python3 || true)"
  printf '%s\n' "${python:+$(dirname "$python"):}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
}

# Changes whenever the icon has to be rebuilt: its source, the folder it controls, the PATH it hands the scripts.
want_stamp() { printf '%s\n%s\n%s\n' "$(cat "$SRC")" "$DIR" "$(child_path)" | cksum | awk '{print $1 "-" $2}'; }

xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

stop_agent() {
  if agent_loaded; then
    launchctl bootout "gui/$(id -u)/$MB_LABEL" || die "could not stop $MB_LABEL"
  fi
  pkill -f "$APP/Contents/MacOS/$EXE_NAME" 2>/dev/null || true   # a copy opened by hand from Finder
}

# build_app DEST STAMP: the bundle at DEST (a fresh path).
build_app() {
  local dest=$1 stamp=$2
  mkdir -p "$dest/Contents/MacOS" "$dest/Contents/Resources" || die "could not create $dest"
  echo "Building the menu bar icon (the first build can take a minute)..."
  swiftc -O -swift-version 5 -o "$dest/Contents/MacOS/$EXE_NAME" "$SRC" || die "swiftc failed to build $SRC"
  cat >"$dest/Contents/Info.plist" <<PLIST || die "could not write Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>$MB_LABEL</string>
  <key>CFBundleName</key><string>RSI Alert</string>
  <key>CFBundleExecutable</key><string>$EXE_NAME</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSUIElement</key><true/>
  <key>RSIAlertDir</key><string>$(xml "$DIR")</string>
  <key>RSIAlertPath</key><string>$(xml "$(child_path)")</string>
  <key>RSIAlertStamp</key><string>$stamp</string>
</dict></plist>
PLIST
}

write_agent() {
  mkdir -p "$(dirname "$MB_PLIST")" || die "could not create $(dirname "$MB_PLIST")"
  cat >"$MB_PLIST.tmp" <<PLIST || die "could not write $MB_PLIST"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$MB_LABEL</string>
  <key>ProgramArguments</key><array><string>$(xml "$APP/Contents/MacOS/$EXE_NAME")</string></array>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>/dev/null</string>
</dict></plist>
PLIST
  mv "$MB_PLIST.tmp" "$MB_PLIST" || die "could not write $MB_PLIST"
}

install() {
  [[ "$(uname -s)" == "Darwin" ]] || die "the menu bar icon is for macOS only"
  [[ -f "$SRC" ]] || die "missing $SRC"
  local stamp
  stamp="$(want_stamp)"
  # Already installed, current and running: nothing to do (so ./start.sh run again never restarts the icon).
  if app_is_ours && [[ "$(app_stamp)" == "$stamp" ]] && [[ -f "$MB_PLIST" ]] && agent_loaded; then
    return 0
  fi
  command -v swiftc >/dev/null 2>&1 || die "swiftc not found. Run: xcode-select --install"
  if [[ -e "$APP" ]] && ! app_is_ours; then die "$APP exists and is not this icon; move it away first"; fi
  BUILD="$(mktemp -d)" || die "could not create a temporary folder"
  build_app "$BUILD/RSI Alert.app" "$stamp"
  stop_agent
  mkdir -p "$(dirname "$APP")" || die "could not create $(dirname "$APP")"
  rm -rf "$APP"
  mv "$BUILD/RSI Alert.app" "$APP" || die "could not move the app to $APP"
  write_agent
  launchctl bootstrap "gui/$(id -u)" "$MB_PLIST" || die "launchctl bootstrap failed"
  echo "Menu bar icon installed: click it to start or stop everything (also after every login)."
}

remove() {
  stop_agent
  rm -f "$MB_PLIST"
  if app_is_ours; then rm -rf "$APP"; fi
  echo "Menu bar icon removed."
}

status() {
  if app_is_ours; then echo "installed: $APP"; else echo "not installed"; fi
  if agent_loaded; then echo "running"; else echo "not running"; fi
}

case "${1:-}" in
  install) install ;;
  remove) remove ;;
  status) status ;;
  *) die "usage: ./menubar.sh install|remove|status" ;;
esac
