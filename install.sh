#!/usr/bin/env bash
# Installs a per-user launchd agent that runs rsi_alert.py on an interval you choose.
# Usage: ./install.sh [interval]
#   interval = a number plus a unit: s (seconds), m (minutes), h (hours) or d (days).
#              Examples: 5s  30s  2m  10m  1h  1d.  A bare number means seconds (1800 = 30 min).
#              Smallest 1s, largest 1d. Default 30m.
set -euo pipefail

LABEL="com.chnoumanejaz.rsialert"
INTERVAL_ARG="${1:-30m}"
MIN_SECONDS=1
MAX_SECONDS=86400  # 1 day
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

die() { echo "error: $*" >&2; exit 1; }

# parse_interval "5s" -> prints seconds. Returns 1 (prints nothing) for anything invalid or out of range.
# Written for macOS's bash 3.2: no ${var,,}, and 10# so that "08" is not read as octal.
parse_interval() {
  local text number unit seconds
  text="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  [[ "$text" =~ ^([0-9]{1,9})([smhd]?)$ ]] || return 1
  number="${BASH_REMATCH[1]}"
  unit="${BASH_REMATCH[2]}"
  case "$unit" in
    ""|s) seconds=$((10#$number)) ;;
    m)    seconds=$((10#$number * 60)) ;;
    h)    seconds=$((10#$number * 3600)) ;;
    d)    seconds=$((10#$number * 86400)) ;;
  esac
  (( seconds >= MIN_SECONDS && seconds <= MAX_SECONDS )) || return 1
  printf '%s\n' "$seconds"
}

# describe_interval 600 -> "10 min"
describe_interval() {
  local s=$1
  if   (( s == 86400 )); then echo "1 day"
  elif (( s % 3600  == 0 )); then echo "$((s / 3600)) h"
  elif (( s % 60    == 0 )); then echo "$((s / 60)) min"
  else echo "$s sec"
  fi
}

# Allow `source install.sh --functions-only` so the parser can be tested without installing anything.
# shellcheck disable=SC2317  # `exit` runs when the file is executed rather than sourced
if [[ "${1:-}" == "--functions-only" ]]; then return 0 2>/dev/null || exit 0; fi

INTERVAL_SECONDS="$(parse_interval "$INTERVAL_ARG")" \
  || die "bad interval '$INTERVAL_ARG'. Use a number plus s, m, h or d between 1s and 1d, e.g. 5s, 2m, 10m, 1h, 1d"

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "python3 not found. Run: xcode-select --install"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "Python 3.9+ required"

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

# launchd never spawns a job more than once per ThrottleInterval (default 10 s), which would silently
# stretch 5s to 10s. Lower it to the interval for anything shorter than that.
THROTTLE_SECONDS=0
(( INTERVAL_SECONDS < 10 )) && THROTTLE_SECONDS=$INTERVAL_SECONDS

mkdir -p "$HOME/Library/LaunchAgents"
"$PYTHON" - "$PLIST" "$LABEL" "$PYTHON" "$DIR" "$INTERVAL_SECONDS" "$THROTTLE_SECONDS" <<'PY'
import plistlib, sys
path, label, python, d, interval, throttle = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": [python, f"{d}/rsi_alert.py"],
    "WorkingDirectory": d,
    "StartInterval": int(interval),
    "RunAtLoad": True,
    "ProcessType": "Background",
    "StandardOutPath": f"{d}/launchd.out.log",
    "StandardErrorPath": f"{d}/launchd.err.log",
}
if int(throttle) > 0:
    job["ThrottleInterval"] = int(throttle)
with open(path, "wb") as f:
    plistlib.dump(job, f)
PY

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST" || die "launchctl bootstrap failed"

echo "Installed. Runs every $(describe_interval "$INTERVAL_SECONDS"). Log: $DIR/rsi_alert.log"
if (( INTERVAL_SECONDS < 60 )); then
  echo "Note: one run takes about 20 s for 31 coins, and launchd never overlaps runs; it waits the interval"
  echo "      after a run ends, so the real gap is about run time + interval. While a coin stays in range you get a"
  echo "      push every run; set other.alert_once_per_entry to true in config.json to be told only on entry."
fi
if (( INTERVAL_SECONDS > 1800 )); then
  echo "Note: the trend list (trend.daily_list_times) goes out on the first run after each listed time, so with"
  echo "      this interval it can arrive up to $(describe_interval "$INTERVAL_SECONDS") late. Use 30m or less to keep it on time."
fi

# Lid-closed server mode (MacBook only, opt-in): keeps the Mac awake with the lid closed. See server-mode.sh.
if [[ -z "$(ioreg -r -k AppleClamshellState -d 1 2>/dev/null || true)" ]]; then
  echo "No lid detected (desktop Mac): skipping lid-closed server mode."
elif [[ ! -t 0 ]]; then
  echo "Not an interactive terminal: skipping the lid-closed server mode question (run ./server-mode.sh on later)."
else
  read -r -p "Enable lid-closed server mode? [y/N] " ANSWER || ANSWER=""
  case "$ANSWER" in
    [yY]|[yY][eE][sS])
      "$DIR/server-mode.sh" on \
        || die "server mode setup failed (the RSI job itself is installed). Fix the error above and run ./server-mode.sh on, or ./server-mode.sh off to undo" ;;
    *) echo "Lid-closed server mode not enabled (turn it on any time with ./server-mode.sh on)." ;;
  esac
fi
