#!/usr/bin/env bash
# Lid-closed server mode for a MacBook running the RSI launchd job.
# Usage: ./server-mode.sh on|off|status
#   on     keep the Mac awake with the lid closed (pmset) and start the lid watcher (lidwatch.sh)
#   off    stop the watcher and restore your original power settings (safe to run any number of times)
#   status show the sleep setting, the watcher, the lid and the helper shortcuts
# Turn it OFF before putting the laptop in a bag: an awake laptop in a closed bag can overheat.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LW_LABEL="com.chnoumanejaz.lidwatch"
RSI_LABEL="com.chnoumanejaz.rsialert"
LW_PLIST="${SERVER_MODE_PLIST:-$HOME/Library/LaunchAgents/$LW_LABEL.plist}"
RSI_PLIST="$HOME/Library/LaunchAgents/$RSI_LABEL.plist"
BACKUP="${SERVER_MODE_BACKUP:-$DIR/.server-mode-backup}"   # your original pmset values (gitignored)

# shellcheck source=lidwatch.sh
source "$DIR/lidwatch.sh" --functions-only   # lid_state, lock_delay_immediate, SHORTCUT_* names

die() { echo "error: $*" >&2; exit 1; }

is_macos() { [[ "$(uname -s)" == "Darwin" ]]; }

# A lid exists when the power-management root domain reports AppleClamshellState (MacBooks only).
has_lid() {
  local out
  is_macos || return 1
  out="$(ioreg -r -k AppleClamshellState -d 1 2>/dev/null || true)"
  [[ "$out" == *AppleClamshellState* ]]
}

# parse_sleep_disabled < `pmset -g` output -> SleepDisabled value (0 when the line is absent, its default).
parse_sleep_disabled() {
  awk 'BEGIN { v = "0" } $1 == "SleepDisabled" && !found { v = $2; found = 1 } END { print v }'
}

# parse_ac_sleep < `pmset -g custom` output -> the idle "sleep" minutes of the "AC Power:" section.
parse_ac_sleep() {
  awk '/^[^ \t]/ { ac = ($0 ~ /^AC Power:/) } ac && $1 == "sleep" && !found { print $2; found = 1 }'
}

read_sleep_disabled() { local out; out="$(pmset -g)" || return 1; printf '%s\n' "$out" | parse_sleep_disabled; }
read_ac_sleep()       { local out; out="$(pmset -g custom)" || return 1; printf '%s\n' "$out" | parse_ac_sleep; }

is_number() { [[ "$1" =~ ^[0-9]+$ ]]; }

# backup_value key -> value from the backup file (read as data, never sourced).
backup_value() { awk -F= -v k="$1" '$1 == k && !found { print $2; found = 1 }' "$BACKUP"; }

watcher_pid() {
  local out
  out="$(launchctl print "gui/$(id -u)/$LW_LABEL" 2>/dev/null)" || return 1
  printf '%s\n' "$out" | awk '$1 == "pid" && $2 == "=" && !found { print $3; found = 1 }'
}

watcher_loaded() { launchctl print "gui/$(id -u)/$LW_LABEL" >/dev/null 2>&1; }

missing_shortcuts() {
  local list name
  list="$(shortcuts list 2>/dev/null || true)"
  for name in "$SHORTCUT_DARK" "$SHORTCUT_BRIGHT"; do
    grep -Fxq "$name" <<<"$list" || echo "$name"
  done
}

save_originals() {
  local sd ac
  if [[ -f "$BACKUP" ]]; then
    echo "Original power settings already saved in $BACKUP (kept, not overwritten)."
    return 0
  fi
  sd="$(read_sleep_disabled)" || die "could not run 'pmset -g'"
  ac="$(read_ac_sleep)" || die "could not run 'pmset -g custom'"
  is_number "$sd" || die "could not read SleepDisabled from 'pmset -g' (got '$sd')"
  is_number "$ac" || die "could not read the AC Power 'sleep' value from 'pmset -g custom' (got '$ac')"
  printf 'disablesleep=%s\nac_sleep=%s\n' "$sd" "$ac" >"$BACKUP.tmp" || die "could not write $BACKUP.tmp"
  mv -f "$BACKUP.tmp" "$BACKUP" || die "could not write $BACKUP"
  echo "Saved original power settings (disablesleep=$sd, AC sleep=$ac) to $BACKUP"
}

install_watcher() {
  local python uid
  python="$(command -v python3 || true)"
  [[ -n "$python" ]] || die "python3 not found (needed to write the plist). Run ./server-mode.sh off to undo."
  [[ -f "$DIR/lidwatch.sh" ]] || die "lidwatch.sh missing from $DIR"
  mkdir -p "$(dirname "$LW_PLIST")" || die "could not create $(dirname "$LW_PLIST")"
  "$python" - "$LW_PLIST" "$LW_LABEL" "$DIR" <<'PY' || die "could not write the watcher plist. Run ./server-mode.sh off to undo."
import os, plistlib, sys
path, label, d = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": ["/bin/bash", f"{d}/lidwatch.sh"],
    "WorkingDirectory": d,
    "RunAtLoad": True,
    "KeepAlive": True,          # restart if it ever exits
    "ThrottleInterval": 10,     # ...but at most once per 10 s, so it can never crash-loop hot
    "StandardOutPath": f"{d}/lidwatch.err.log",
    "StandardErrorPath": f"{d}/lidwatch.err.log",
}
with open(path + ".tmp", "wb") as f:
    plistlib.dump(job, f)
os.replace(path + ".tmp", path)
PY
  uid="$(id -u)"
  launchctl bootout "gui/$uid/$LW_LABEL" 2>/dev/null || true
  if ! launchctl bootstrap "gui/$uid" "$LW_PLIST" 2>/dev/null; then
    sleep 1   # bootout can still be finishing; try once more
    launchctl bootstrap "gui/$uid" "$LW_PLIST" || die "launchctl bootstrap failed. Run ./server-mode.sh off to undo."
  fi
}

cmd_on() {
  local name missing
  is_macos || die "server mode is for macOS only"
  has_lid || die "no lid found ('ioreg -r -k AppleClamshellState' is empty): this looks like a desktop Mac," \
                 "and lid-closed server mode is for MacBooks only. Nothing changed."
  echo "Server mode changes power settings, so sudo will ask for your password (it is never stored)."
  sudo -v || die "sudo failed. Nothing changed."
  save_originals
  sudo pmset -a disablesleep 1 || die "'sudo pmset -a disablesleep 1' failed. Run ./server-mode.sh off to undo."
  sudo pmset -c sleep 0 || die "'sudo pmset -c sleep 0' failed. Run ./server-mode.sh off to undo."
  [[ "$(read_sleep_disabled)" == "1" ]] || die "SleepDisabled did not change to 1. Run ./server-mode.sh off to undo."
  [[ "$(read_ac_sleep)" == "0" ]] || die "AC idle sleep did not change to 0. Run ./server-mode.sh off to undo."
  install_watcher

  echo
  echo "Lid-closed server mode is ON:"
  echo "  - sleep disabled (pmset disablesleep 1, AC idle sleep 0); originals saved in $BACKUP"
  echo "  - lid watcher $LW_LABEL running; log: $DIR/lidwatch.log"
  echo "  - lid closed: mute, brightness 0, lock.  Lid opened: brightness 100, volume 20 %, stays locked."
  missing="$(missing_shortcuts)"
  if [[ -n "$missing" ]]; then
    echo "WARNING: these Shortcuts are missing, so brightness will not change until you create them"
    echo "         (Shortcuts app, one 'Set Brightness' action each; see README):"
    while IFS= read -r name; do echo "           - $name"; done <<<"$missing"
  fi
  if ! lock_delay_immediate; then
    echo "WARNING: 'Require password' is not set to immediately, so closing the lid may not lock the Mac."
    echo "         Set it in System Settings > Lock Screen."
  fi
  [[ -f "$RSI_PLIST" ]] || echo "NOTE: the RSI job ($RSI_LABEL) is not installed; run ./install.sh for alerts."
  echo "Run ./server-mode.sh off before putting the laptop in a bag: an awake laptop in a bag can overheat."
}

cmd_off() {
  local did=0 sd ac uid
  is_macos || { echo "Not macOS: nothing to undo."; return 0; }
  uid="$(id -u)"
  if watcher_loaded; then
    launchctl bootout "gui/$uid/$LW_LABEL" || die "could not stop $LW_LABEL"
    echo "Stopped lid watcher $LW_LABEL"
    did=1
  fi
  if [[ -f "$LW_PLIST" ]]; then
    rm -f "$LW_PLIST" || die "could not remove $LW_PLIST"
    echo "Removed $LW_PLIST"
    did=1
  fi
  if [[ -f "$BACKUP" ]]; then
    sd="$(backup_value disablesleep)"
    ac="$(backup_value ac_sleep)"
    if ! is_number "$sd" || ! is_number "$ac"; then
      die "$BACKUP is damaged (disablesleep='$sd', ac_sleep='$ac'); fix or delete it"
    fi
    echo "Restoring your original power settings (sudo may ask for your password)..."
    sudo pmset -a disablesleep "$sd" || die "'sudo pmset -a disablesleep $sd' failed; backup kept"
    sudo pmset -c sleep "$ac" || die "'sudo pmset -c sleep $ac' failed; backup kept"
    [[ "$(read_sleep_disabled)" == "$sd" ]] || die "SleepDisabled was not restored to $sd; backup kept"
    [[ "$(read_ac_sleep)" == "$ac" ]] || die "AC idle sleep was not restored to $ac; backup kept"
    rm -f "$BACKUP" || die "could not remove $BACKUP"
    echo "Restored: disablesleep=$sd, AC sleep=$ac"
    did=1
  fi
  if (( did )); then
    echo "Lid-closed server mode is OFF. The Mac sleeps normally again."
  else
    echo "Lid-closed server mode is already off: nothing to undo."
  fi
}

cmd_status() {
  local pid lid missing
  is_macos || { echo "Not macOS: server mode is not available."; return 0; }
  echo "SleepDisabled (disablesleep): $(read_sleep_disabled || echo '?')"
  echo "AC idle sleep (minutes):      $(read_ac_sleep || echo '?')"
  if watcher_loaded; then
    pid="$(watcher_pid || true)"
    if [[ -n "$pid" ]]; then echo "Lid watcher:                  running (pid $pid)"
    else echo "Lid watcher:                  loaded, not running right now (launchd restarts it)"; fi
  else
    echo "Lid watcher:                  not running"
  fi
  if has_lid; then
    lid="$(lid_state || echo unknown)"
    echo "Lid:                          $lid"
  else
    echo "Lid:                          none (desktop Mac)"
  fi
  if [[ -f "$BACKUP" ]]; then
    echo "Saved originals:              disablesleep=$(backup_value disablesleep), AC sleep=$(backup_value ac_sleep)"
  else
    echo "Saved originals:              none (server mode has not changed pmset)"
  fi
  missing="$(missing_shortcuts)"
  if [[ -z "$missing" ]]; then echo "Brightness shortcuts:         present"
  else echo "Brightness shortcuts:         missing: $(printf '%s' "$missing" | paste -sd ',' - | sed 's/,/, /g')"; fi
  if lock_delay_immediate; then echo "Require password:             immediately"
  else echo "Require password:             NOT immediately (closing the lid may not lock)"; fi
}

# Allow `source server-mode.sh --functions-only` for tests.
# shellcheck disable=SC2317  # `exit` runs when the file is executed rather than sourced
if [[ "${1:-}" == "--functions-only" ]]; then return 0 2>/dev/null || exit 0; fi

case "${1:-}" in
  on)     cmd_on ;;
  off)    cmd_off ;;
  status) cmd_status ;;
  *) echo "usage: $0 on|off|status" >&2; exit 2 ;;
esac
