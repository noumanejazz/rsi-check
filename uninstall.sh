#!/usr/bin/env bash
# Removes the RSI launchd job and turns off lid-closed server mode (also what the menu bar icon's stop runs).
set -euo pipefail
LABEL="com.chnoumanejaz.rsialert"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Uninstalled $LABEL"

# Lid-closed server mode: stop the lid watcher and restore the original pmset values.
# Safe when it was never enabled, only partly set up, or already removed.
if [[ -f "$DIR/server-mode.sh" ]]; then
  bash "$DIR/server-mode.sh" off
fi
