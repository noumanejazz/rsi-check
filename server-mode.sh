#!/usr/bin/env bash
# Lid-closed server mode for a MacBook running the RSI launchd job.
# Usage: ./server-mode.sh on|off|status
#   on     keep the Mac awake with the lid closed (pmset), allow the watcher to toggle Low Power Mode
#          (narrow sudoers rule) and start the lid watcher (lidwatch.sh)
#   off    stop the watcher, remove the sudoers rule, restore your original power settings
#          (safe to run any number of times)
#   status show the sleep setting, Low Power Mode, the watcher, the lid and the helper shortcuts
# Turn it OFF before putting the laptop in a bag: an awake laptop in a closed bag can overheat.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LW_LABEL="com.chnoumanejaz.lidwatch"
RSI_LABEL="com.chnoumanejaz.rsialert"
LW_PLIST="${SERVER_MODE_PLIST:-$HOME/Library/LaunchAgents/$LW_LABEL.plist}"
RSI_PLIST="$HOME/Library/LaunchAgents/$RSI_LABEL.plist"
SUDOERS="${SERVER_MODE_SUDOERS:-/etc/sudoers.d/rsi-lidwatch}"

# shellcheck source=lidwatch.sh
source "$DIR/lidwatch.sh" --functions-only   # BACKUP, backup_value, lid_state, lock_delay_immediate, SHORTCUT_*

die() { echo "error: $*" >&2; exit 1; }

# Run from the menu bar icon there is no terminal: the app sets SUDO_ASKPASS to its password dialog, and
# sudo only uses that with -A. From Terminal, sudo asks in the terminal as usual.
sudo() {
  if [[ -n "${SUDO_ASKPASS:-}" && ! -t 0 ]]; then command sudo -A "$@"; else command sudo "$@"; fi
}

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

# parse_custom "AC Power"|"Battery Power" key < `pmset -g custom` output -> that section's value for key.
parse_custom() {
  awk -v section="$1:" -v key="$2" '
    /^[^ \t]/ { in_section = ($0 == section) }
    in_section && $1 == key && !found { print $2; found = 1 }'
}

read_sleep_disabled() { local out; out="$(pmset -g)" || return 1; printf '%s\n' "$out" | parse_sleep_disabled; }
read_custom()         { local out; out="$(pmset -g custom)" || return 1; printf '%s\n' "$out" | parse_custom "$1" "$2"; }
read_ac_sleep()       { read_custom "AC Power" sleep; }
read_lowpower_ac()    { read_custom "AC Power" lowpowermode; }
read_lowpower_batt()  { read_custom "Battery Power" lowpowermode; }

is_number() { [[ "$1" =~ ^[0-9]+$ ]]; }

watcher_pid() {
  local out
  out="$(launchctl print "gui/$(id -u)/$LW_LABEL" 2>/dev/null)" || return 1
  printf '%s\n' "$out" | awk '$1 == "pid" && $2 == "=" && !found { print $3; found = 1 }'
}

watcher_loaded() { launchctl print "gui/$(id -u)/$LW_LABEL" >/dev/null 2>&1; }

missing_shortcuts() {
  local list name
  list="$(shortcuts list 2>/dev/null || true)"
  for name in "$SHORTCUT_PAUSE" "$SHORTCUT_DARK" "$SHORTCUT_BRIGHT"; do
    grep -Fxq "$name" <<<"$list" || echo "$name"
  done
}

# Saves the original values before anything changes. An existing backup is never overwritten; a backup from
# before Low Power Mode support only gets the missing lowpower_* keys added (those were never changed by us).
save_originals() {
  local sd ac lp_ac lp_batt
  lp_ac="$(read_lowpower_ac)" || die "could not run 'pmset -g custom'"
  lp_batt="$(read_lowpower_batt)" || die "could not run 'pmset -g custom'"
  is_number "$lp_ac" || die "this Mac reports no Low Power Mode on the charger ('pmset -g custom' AC lowpowermode='$lp_ac')"
  is_number "$lp_batt" || die "this Mac reports no Low Power Mode on battery ('pmset -g custom' Battery lowpowermode='$lp_batt')"
  if [[ -f "$BACKUP" ]]; then
    echo "Original power settings already saved in $BACKUP (kept, not overwritten)."
    if [[ -z "$(backup_value lowpower_ac)" || -z "$(backup_value lowpower_batt)" ]]; then
      printf 'lowpower_ac=%s\nlowpower_batt=%s\n' "$lp_ac" "$lp_batt" >>"$BACKUP" || die "could not update $BACKUP"
      echo "Added your Low Power Mode values (AC=$lp_ac, battery=$lp_batt) to it."
    fi
    return 0
  fi
  sd="$(read_sleep_disabled)" || die "could not run 'pmset -g'"
  ac="$(read_ac_sleep)" || die "could not run 'pmset -g custom'"
  is_number "$sd" || die "could not read SleepDisabled from 'pmset -g' (got '$sd')"
  is_number "$ac" || die "could not read the AC Power 'sleep' value from 'pmset -g custom' (got '$ac')"
  printf 'disablesleep=%s\nac_sleep=%s\nlowpower_ac=%s\nlowpower_batt=%s\n' "$sd" "$ac" "$lp_ac" "$lp_batt" \
    >"$BACKUP.tmp" || die "could not write $BACKUP.tmp"
  mv -f "$BACKUP.tmp" "$BACKUP" || die "could not write $BACKUP"
  echo "Saved original power settings (disablesleep=$sd, AC sleep=$ac, Low Power Mode AC=$lp_ac battery=$lp_batt)"
  echo "  to $BACKUP"
}

# Lets the watcher toggle Low Power Mode without a password: exactly these four commands, nothing else.
install_sudoers_rule() {
  local user tmp current
  user="$(id -un)"
  [[ "$user" =~ ^[A-Za-z0-9._-]+$ ]] || die "unexpected user name '$user'. Run ./server-mode.sh off to undo."
  tmp="$(mktemp -t rsi-lidwatch)" || die "mktemp failed. Run ./server-mode.sh off to undo."
  {
    echo "# Installed by rsi-alert server-mode.sh (removed by ./server-mode.sh off)."
    echo "# Lets the lid watcher switch Low Power Mode on lid close/open. Nothing else."
    echo "$user ALL=(root) NOPASSWD: /usr/bin/pmset -c lowpowermode 0, /usr/bin/pmset -c lowpowermode 1, \\"
    echo "    /usr/bin/pmset -b lowpowermode 0, /usr/bin/pmset -b lowpowermode 1"
  } >"$tmp" || { rm -f "$tmp"; die "could not write $tmp. Run ./server-mode.sh off to undo."; }
  if ! visudo -cf "$tmp" >/dev/null; then
    rm -f "$tmp"
    die "the sudoers rule failed 'visudo -c' and was NOT installed. Run ./server-mode.sh off to undo."
  fi
  if ! sudo install -m 0440 -o root -g wheel "$tmp" "$SUDOERS"; then
    rm -f "$tmp"
    die "could not install $SUDOERS. Run ./server-mode.sh off to undo."
  fi
  rm -f "$tmp"
  # Prove it works without a cached password: re-apply the current AC value (no actual change).
  current="$(read_lowpower_ac)"
  sudo -k
  sudo -n /usr/bin/pmset -c lowpowermode "$current" \
    || die "the sudoers rule $SUDOERS does not work (sudo -n refused). Run ./server-mode.sh off to undo."
}

install_watcher() {
  local python uid
  python="$(command -v python3 || true)"
  [[ -n "$python" ]] || die "python3 not found (needed to write the plist). Run ./server-mode.sh off to undo."
  [[ -f "$DIR/lidwatch.sh" ]] || die "lidwatch.sh missing from $DIR"
  mkdir -p "$(dirname "$LW_PLIST")" || die "could not create $(dirname "$LW_PLIST")"
  "$python" - "$LW_PLIST" "$LW_LABEL" "$DIR" "$python" <<'PY' || die "could not write the watcher plist. Run ./server-mode.sh off to undo."
import os, plistlib, sys
path, label, d, python = sys.argv[1:]
job = {
    "Label": label,
    "ProgramArguments": ["/bin/bash", f"{d}/lidwatch.sh"],
    "WorkingDirectory": d,
    "RunAtLoad": True,
    "KeepAlive": True,          # restart if it ever exits
    "ThrottleInterval": 10,     # ...but at most once per 10 s, so it can never crash-loop hot
    "StandardOutPath": f"{d}/lidwatch.err.log",
    "StandardErrorPath": f"{d}/lidwatch.err.log",
    "EnvironmentVariables": {"LIDWATCH_PYTHON": python},  # same python3 as the RSI job, for the battery alert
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
  install_sudoers_rule
  install_watcher

  echo
  echo "Lid-closed server mode is ON:"
  echo "  - sleep disabled (pmset disablesleep 1, AC idle sleep 0); originals saved in $BACKUP"
  echo "  - lid watcher $LW_LABEL running; log: $DIR/lidwatch.log"
  echo "  - $SUDOERS lets it switch Low Power Mode (only 'pmset -c|-b lowpowermode 0|1')"
  echo "  - lid closed: pause media, mute, brightness 0, Low Power Mode on (charger + battery), lock."
  echo "  - lid opened: Low Power Mode back to normal, brightness 100, volume 20 %, stays locked, media stays paused."
  echo "  - on battery: one critical Bark push at 20 % and one at 10 % (re-armed when the charger is connected)."
  missing="$(missing_shortcuts)"
  if [[ -n "$missing" ]]; then
    echo "WARNING: these Shortcuts are missing, so media pause / brightness will not work until you create them"
    echo "         (Shortcuts app, one action each; see README):"
    while IFS= read -r name; do echo "           - $name"; done <<<"$missing"
  fi
  if ! lock_delay_immediate; then
    echo "WARNING: 'Require password' is not set to immediately, so closing the lid may not lock the Mac."
    echo "         Set it in System Settings > Lock Screen."
  fi
  [[ -f "$RSI_PLIST" ]] || echo "NOTE: the RSI job ($RSI_LABEL) is not installed; run ./install.sh for alerts."
  echo "Run ./server-mode.sh off before putting the laptop in a bag: an awake laptop in a bag can overheat."
}

# restore_pmset -a|-c|-b setting backup_key reader: sets `pmset <flag> <setting>` back to the backup's value,
# then verifies it with the reader function. Skips keys the backup does not have.
restore_pmset() {
  local flag=$1 setting=$2 key=$3 reader=$4 value
  value="$(backup_value "$key")"
  [[ -n "$value" ]] || return 0   # e.g. Low Power Mode in a backup from before that was supported
  sudo pmset "$flag" "$setting" "$value" || die "'sudo pmset $flag $setting $value' failed; backup kept"
  [[ "$("$reader")" == "$value" ]] || die "$setting ($flag) was not restored to $value; backup kept"
  echo "Restored $setting ($flag) = $value"
}

cmd_off() {
  local did=0 key value uid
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
  if [[ -f "$SUDOERS" ]]; then
    echo "Removing the Low Power Mode sudoers rule (sudo may ask for your password)..."
    sudo rm -f "$SUDOERS" || die "could not remove $SUDOERS"
    echo "Removed $SUDOERS"
    did=1
  fi
  if [[ -f "$BACKUP" ]]; then
    for key in disablesleep ac_sleep lowpower_ac lowpower_batt; do
      value="$(backup_value "$key")"
      case "$key" in disablesleep|ac_sleep) [[ -n "$value" ]] || value="missing" ;; esac
      if [[ -n "$value" ]] && ! is_number "$value"; then
        die "$BACKUP is damaged ($key='$value'); fix or delete it"
      fi
    done
    echo "Restoring your original power settings (sudo may ask for your password)..."
    restore_pmset -a disablesleep disablesleep read_sleep_disabled
    restore_pmset -c sleep ac_sleep read_ac_sleep
    restore_pmset -c lowpowermode lowpower_ac read_lowpower_ac
    restore_pmset -b lowpowermode lowpower_batt read_lowpower_batt
    rm -f "$BACKUP" || die "could not remove $BACKUP"
    did=1
  fi
  if (( did )); then
    echo "Lid-closed server mode is OFF. The Mac sleeps normally again."
  else
    echo "Lid-closed server mode is already off: nothing to undo."
  fi
}

cmd_status() {
  local pid lid missing saved batt src pct left
  is_macos || { echo "Not macOS: server mode is not available."; return 0; }
  echo "SleepDisabled (disablesleep): $(read_sleep_disabled || echo '?')"
  echo "AC idle sleep (minutes):      $(read_ac_sleep || echo '?')"
  echo "Low Power Mode:               AC $(read_lowpower_ac || echo '?'), battery $(read_lowpower_batt || echo '?')"
  if batt="$(battery_status)"; then
    read -r src pct left <<<"$batt"
    if [[ "$src" == battery ]]; then src="on battery"; else src="on charger"; fi
    [[ "$left" == "-" ]] && left="" || left=", $left left"
    echo "Battery:                      $pct% $src$left (critical push at ${BATTERY_LEVELS// /% and }%)"
  else
    echo "Battery:                      unknown"
  fi
  if watcher_loaded; then
    pid="$(watcher_pid || true)"
    if [[ -n "$pid" ]]; then echo "Lid watcher:                  running (pid $pid)"
    else echo "Lid watcher:                  loaded, not running right now (launchd restarts it)"; fi
  else
    echo "Lid watcher:                  not running"
  fi
  if [[ -f "$SUDOERS" ]]; then echo "Low Power Mode sudo rule:     installed ($SUDOERS)"
  else echo "Low Power Mode sudo rule:     not installed"; fi
  if has_lid; then
    lid="$(lid_state || echo unknown)"
    echo "Lid:                          $lid"
  else
    echo "Lid:                          none (desktop Mac)"
  fi
  if [[ -f "$BACKUP" ]]; then
    saved="disablesleep=$(backup_value disablesleep), AC sleep=$(backup_value ac_sleep)"
    saved="$saved, Low Power Mode AC=$(backup_value lowpower_ac) battery=$(backup_value lowpower_batt)"
    echo "Saved originals:              $saved"
  else
    echo "Saved originals:              none (server mode has not changed pmset)"
  fi
  missing="$(missing_shortcuts)"
  if [[ -z "$missing" ]]; then echo "Shortcuts:                    present (pause media, brightness 0/100)"
  else echo "Shortcuts:                    missing: $(printf '%s' "$missing" | paste -sd ',' - | sed 's/,/, /g')"; fi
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
