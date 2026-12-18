#!/usr/bin/env bash
# Installs a per-user launchd agent that runs rsi_alert.py every N seconds (default 1800 = 30 min).
# Usage: ./install.sh [interval_seconds]
set -euo pipefail

LABEL="com.chnoumanejaz.rsialert"
INTERVAL_SECONDS="${1:-1800}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

die() { echo "error: $*" >&2; exit 1; }

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "python3 not found. Run: xcode-select --install"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "Python 3.9+ required"

[[ "$INTERVAL_SECONDS" =~ ^[0-9]+$ ]] && (( INTERVAL_SECONDS >= 60 )) || die "interval must be an integer >= 60 seconds"

# macOS privacy (TCC) blocks background jobs from reading these folders.
case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*)
    die "move this folder out of Desktop/Documents/Downloads (e.g. to ~/rsi-alert), then rerun" ;;
esac

[[ -f "$DIR/config.json" ]] || die "config.json missing"
[[ -f "$DIR/.env" ]] && chmod 600 "$DIR/.env"

echo "Validating config with a dry run..."
"$PYTHON" "$DIR/rsi_alert.py" --dry-run || die "dry run failed; fix the errors above first"
echo "Sending a test notification..."
"$PYTHON" "$DIR/rsi_alert.py" --test-notify || die "test notification failed; check .env"

mkdir -p "$HOME/Library/LaunchAgents"
"$PYTHON" - "$PLIST" "$LABEL" "$PYTHON" "$DIR" "$INTERVAL_SECONDS" <<'PY'
import plistlib, sys
path, label, python, d, interval = sys.argv[1:]
with open(path, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [python, f"{d}/rsi_alert.py"],
        "WorkingDirectory": d,
        "StartInterval": int(interval),
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": f"{d}/launchd.out.log",
        "StandardErrorPath": f"{d}/launchd.err.log",
    }, f)
PY

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST" || die "launchctl bootstrap failed"

echo "Installed. Runs every $((INTERVAL_SECONDS / 60)) min. Log: $DIR/rsi_alert.log"
