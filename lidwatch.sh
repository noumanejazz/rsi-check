#!/usr/bin/env bash
# Lid watcher for lid-closed server mode (MacBook only). Run by the LaunchAgent com.chnoumanejaz.lidwatch,
# which server-mode.sh installs. macOS has no lid event, so this polls the lid every few seconds and acts
# only when the state CHANGES:
#   open -> closed: pause media (Shortcuts, pause only), mute, brightness 0 (Shortcuts), Low Power Mode on (charger + battery),
#                   lock (pmset displaysleepnow + "require password immediately")
#   closed -> open: Low Power Mode back to your normal values, brightness 100 (Shortcuts), volume 20 % unmuted.
#                   Never unlocks, never resumes media.
# Low Power Mode needs root: server-mode.sh installs a sudoers rule that allows exactly
# `/usr/bin/pmset -c|-b lowpowermode 0|1` without a password, and nothing else.
# Battery: about once a minute, while on battery power, sends one critical Bark push when the battery drops to
# 20 % and one at 10 % (via `rsi_alert.py --battery-alert`). Plugging in the charger re-arms both.
# Every failure is logged to a size-capped log and the loop keeps going.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="${LIDWATCH_LOG:-$DIR/logs/lidwatch.log}"
ERR_LOG="${LIDWATCH_ERR_LOG:-$DIR/logs/lidwatch.err.log}"   # launchd's stdout/stderr for this job
LOG_MAX_BYTES="${LIDWATCH_LOG_MAX_BYTES:-262144}"       # 256 KB, then rotate to .1 (one backup)
POLL_SECONDS="${LIDWATCH_POLL_SECONDS:-3}"
MAX_POLLS="${LIDWATCH_MAX_POLLS:-0}"                    # 0 = run forever (tests set a limit)
BACKUP="${SERVER_MODE_BACKUP:-$DIR/.server-mode-backup}"   # original pmset values, written by server-mode.sh
OPEN_SETTLE_SECONDS=1   # give the panel a moment to come back online before setting brightness
BRIGHTNESS_TRIES=3
OPEN_VOLUME=20
SHORTCUT_DARK="RSI Brightness 0"
SHORTCUT_BRIGHT="RSI Brightness 100"
SHORTCUT_PAUSE="RSI Pause Media"   # Play/Pause action set to Pause on This Mac (never starts playback)
BATTERY_LEVELS="20 10"                                   # alert thresholds in %, highest first
BATTERY_CHECK_EVERY="${LIDWATCH_BATTERY_EVERY:-20}"      # polls between checks (20 x 3 s = 1 min)
PYTHON="${LIDWATCH_PYTHON:-python3}"                     # server-mode.sh passes install's python3 path

rotate_log() {
  local size
  [[ -f "$LOG" ]] || return 0
  size="$(stat -f %z "$LOG" 2>/dev/null)" || return 0
  if (( size > LOG_MAX_BYTES )); then mv -f "$LOG" "$LOG.1" 2>/dev/null || true; fi
}

log() {
  mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
  rotate_log
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG" 2>/dev/null || true
}

# launchd appends to ERR_LOG forever; empty it at startup once it passes the cap.
cap_err_log() {
  local size
  [[ -f "$ERR_LOG" ]] || return 0
  size="$(stat -f %z "$ERR_LOG" 2>/dev/null)" || return 0
  if (( size > LOG_MAX_BYTES )); then : >"$ERR_LOG" 2>/dev/null || true; fi
}

# lid_state -> prints "closed" or "open". Returns 1 (prints nothing) when the state cannot be read.
lid_state() {
  local out
  out="$(ioreg -r -k AppleClamshellState -d 1 2>/dev/null)" || return 1
  case "$out" in
    *'"AppleClamshellState" = Yes'*) echo closed ;;
    *'"AppleClamshellState" = No'*)  echo open ;;
    *) return 1 ;;
  esac
}

# run_step "what" cmd args...: runs the command, logs its output on failure. Returns the command's status.
run_step() {
  local what=$1 out status=0
  shift
  out="$("$@" 2>&1)" || status=$?
  if (( status != 0 )); then
    log "  failed: $what (exit $status)${out:+: $out}"
  fi
  return "$status"
}

# backup_value key -> value from the backup file (read as data, never sourced). Empty when absent.
backup_value() {
  [[ -f "$BACKUP" ]] || return 0
  awk -F= -v k="$1" '$1 == k && !found { print $2; found = 1 }' "$BACKUP"
}

# normal_low_power lowpower_ac|lowpower_batt -> your original 0/1 value, or 0 when unknown.
normal_low_power() {
  local v
  v="$(backup_value "$1" 2>/dev/null || true)"
  if [[ "$v" == 0 || "$v" == 1 ]]; then echo "$v"; else echo 0; fi
}

# set_low_power AC BATTERY (each 0 or 1): returns 1 if either change failed (already logged).
set_low_power() {
  local status=0
  run_step "low power mode AC=$1" sudo -n /usr/bin/pmset -c lowpowermode "$1" || status=1
  run_step "low power mode battery=$2" sudo -n /usr/bin/pmset -b lowpowermode "$2" || status=1
  return "$status"
}

# parse_battery < `pmset -g batt` output -> "battery|ac PERCENT H:MM|-". Returns 1 when no percentage is found.
#   Now drawing from 'Battery Power'
#    -InternalBattery-0 (id=23527523)	79%; discharging; 2:56 remaining present: true
parse_battery() {
  awk '
    /Now drawing from/ { src = ($0 ~ /Battery Power/) ? "battery" : "ac" }
    match($0, /[0-9]+%/) && pct == "" { pct = substr($0, RSTART, RLENGTH - 1)
      if (match($0, /[0-9]+:[0-9][0-9] remaining/)) left = substr($0, RSTART, RLENGTH - 10) }
    END {
      if (pct == "" || src == "") exit 1
      if (left == "" || left == "0:00") left = "-"
      print src, pct, left
    }'
}

battery_status() { local out; out="$(pmset -g batt 2>/dev/null)" || return 1; printf '%s\n' "$out" | parse_battery; }

# Thresholds already alerted on since the charger was last connected (e.g. " 20 10"). Kept in memory only.
BATTERY_SENT=""
BATTERY_UNREADABLE=0

# check_battery: on battery power, send the alert for the lowest threshold reached, once. On the charger, re-arm.
check_battery() {
  local out src pct left level target=""
  if ! out="$(battery_status)"; then
    if (( ! BATTERY_UNREADABLE )); then log "could not read the battery ('pmset -g batt')"; BATTERY_UNREADABLE=1; fi
    return 0
  fi
  BATTERY_UNREADABLE=0
  read -r src pct left <<<"$out"
  if [[ "$src" != battery ]]; then
    if [[ -n "$BATTERY_SENT" ]]; then log "charger connected ($pct%): battery alerts re-armed"; BATTERY_SENT=""; fi
    return 0
  fi
  for level in $BATTERY_LEVELS; do
    if (( pct <= level )); then target=$level; fi
  done
  [[ -n "$target" ]] || return 0
  [[ " $BATTERY_SENT " == *" $target "* ]] && return 0
  if [[ "$left" == "-" ]]; then
    run_step "battery alert $target%" "$PYTHON" "$DIR/rsi_alert.py" --battery-alert "$target" --battery-now "$pct" \
      || return 0   # not marked as sent: retried on the next check
  else
    run_step "battery alert $target%" "$PYTHON" "$DIR/rsi_alert.py" --battery-alert "$target" --battery-now "$pct" \
      --battery-left "$left" || return 0
  fi
  for level in $BATTERY_LEVELS; do   # a lower alert covers the higher ones (e.g. starting at 8 %)
    if (( level >= target )); then BATTERY_SENT="$BATTERY_SENT $level"; fi
  done
  log "battery $pct% on battery power: sent the critical $target% alert"
  return 0
}

lock_delay_immediate() {
  local out
  out="$(sysadminctl -screenLock status 2>&1)" || return 1
  [[ "$out" == *"immediate"* ]]
}

on_lid_closed() {
  local paused=failed mute=failed dark=failed lowpower=failed lock=failed
  log "lid closed"
  # Pause whatever is in Now Playing. With nothing playing this is a no-op or a harmless logged failure.
  if run_step "shortcut '$SHORTCUT_PAUSE'" shortcuts run "$SHORTCUT_PAUSE"; then paused=ok; fi
  if run_step "mute" osascript -e 'set volume output muted true'; then mute=ok; fi
  # The panel is usually already off here, so this can fail harmlessly.
  if run_step "shortcut '$SHORTCUT_DARK'" shortcuts run "$SHORTCUT_DARK"; then dark=ok; fi
  if set_low_power 1 1; then lowpower=on; fi
  if ! lock_delay_immediate; then
    log "  warning: 'require password' delay is not immediate, so display sleep may not lock the Mac." \
        "Set it in System Settings > Lock Screen."
  fi
  if run_step "lock (pmset displaysleepnow)" pmset displaysleepnow; then lock=requested; fi
  log "  closed: paused=$paused mute=$mute brightness0=$dark lowpower=$lowpower lock=$lock"
  return 0
}

on_lid_open() {
  local bright=failed volume=failed lowpower=failed tries=0 lp_ac lp_batt
  log "lid opened"
  lp_ac="$(normal_low_power lowpower_ac)"
  lp_batt="$(normal_low_power lowpower_batt)"
  if set_low_power "$lp_ac" "$lp_batt"; then lowpower="normal(AC=$lp_ac,battery=$lp_batt)"; fi
  sleep "$OPEN_SETTLE_SECONDS" || true
  while (( tries < BRIGHTNESS_TRIES )); do
    tries=$((tries + 1))
    if run_step "shortcut '$SHORTCUT_BRIGHT' (try $tries)" shortcuts run "$SHORTCUT_BRIGHT"; then
      bright=ok
      break
    fi
    sleep 1 || true
  done
  if run_step "volume $OPEN_VOLUME" osascript -e "set volume output volume $OPEN_VOLUME without output muted"; then
    volume=ok
  fi
  log "  opened: lowpower=$lowpower brightness100=$bright volume$OPEN_VOLUME=$volume (screen stays locked)"
  return 0
}

main() {
  local last="" now polls=0 unreadable=0
  trap 'log "watcher exiting (status $?)"' EXIT
  cap_err_log
  log "watcher started (pid $$, polling every ${POLL_SECONDS}s)"
  while :; do
    if now="$(lid_state)"; then
      if (( unreadable )); then log "lid state readable again"; unreadable=0; fi
      if [[ -z "$last" ]]; then
        log "initial lid state: $now (no action)"
      elif [[ "$now" != "$last" ]]; then
        if [[ "$now" == closed ]]; then on_lid_closed; else on_lid_open; fi
      fi
      last="$now"
    elif (( ! unreadable )); then
      # Logged once per streak so a persistent failure cannot flood the log.
      log "could not read lid state; keeping last known state '${last:-unknown}'"
      unreadable=1
    fi
    if (( polls % BATTERY_CHECK_EVERY == 0 )); then check_battery; fi
    polls=$((polls + 1))
    if (( MAX_POLLS > 0 && polls >= MAX_POLLS )); then break; fi
    sleep "$POLL_SECONDS" || true
  done
}

# Allow `source lidwatch.sh --functions-only` (server-mode.sh reuses lid_state; tests drive the functions).
# shellcheck disable=SC2317  # `exit` runs when the file is executed rather than sourced
if [[ "${1:-}" == "--functions-only" ]]; then return 0 2>/dev/null || exit 0; fi

main
