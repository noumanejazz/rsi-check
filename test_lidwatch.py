"""Tests for lid-closed server mode (lidwatch.sh, server-mode.sh), trigger.sh, start.sh and stop.sh.

The shell scripts run against stub ioreg/osascript/shortcuts/pmset/sysadminctl/launchctl/sudo/sleep/visudo/install
commands placed first on PATH, so nothing touches the real system, sudoers, launchd or the network.
The sudo stub never elevates: it runs the command as you, mapping /usr/bin/pmset to the pmset stub.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
LIDWATCH = os.path.join(HERE, "lidwatch.sh")
SERVER_MODE = os.path.join(HERE, "server-mode.sh")
TRIGGER = os.path.join(HERE, "trigger.sh")
START = os.path.join(HERE, "start.sh")
MENUBAR = os.path.join(HERE, "menubar.sh")
STOP = os.path.join(HERE, "stop.sh")

PMSET_G = """\
System-wide power settings:
 SleepDisabled\t\t{sd}
Currently in use:
 standby              1
 lowpowermode         {lpac}
 sleep                {ac} (sleep prevented by powerd)
 displaysleep         20
"""

PMSET_G_CUSTOM = """\
Battery Power:
 Sleep On Power Button 1
 lowpowermode         {lpb}
 sleep                1
 displaysleep         2
AC Power:
 Sleep On Power Button 1
 lowpowermode         {lpac}
 standby              1
 sleep                {ac}
 displaysleep         20
"""

# Every stub appends "name args" to $STUB/calls. A file $STUB/fail_<name> makes it exit 1.
STUB_COMMON = textwrap.dedent("""\
    #!/bin/bash
    name="$(basename "$0")"
    echo "$name $*" >> "$STUB/calls"
    if [[ -f "$STUB/fail_$name" ]]; then echo "stub $name failure" >&2; exit 1; fi
""")

STUBS = {
    # Lid states are consumed one line per call from $STUB/lid_states; when that runs out, $STUB/lid_default.
    "ioreg": textwrap.dedent("""\
        state=""
        if [[ -s "$STUB/lid_states" ]]; then
          state="$(head -n 1 "$STUB/lid_states")"
          tail -n +2 "$STUB/lid_states" > "$STUB/lid_states.tmp"; mv "$STUB/lid_states.tmp" "$STUB/lid_states"
        elif [[ -f "$STUB/lid_default" ]]; then
          state="$(cat "$STUB/lid_default")"
        fi
        case "$state" in
          closed) echo '    "AppleClamshellState" = Yes' ;;
          open)   echo '    "AppleClamshellState" = No' ;;
          fail)   exit 1 ;;
        esac
    """),
    "osascript": "",
    # url_on_sleep: plays the website writing its tunnel address (start.sh polls for it with sleep 1)
    "sleep": 'if [[ -f "$STUB/url_on_sleep" && -n "${WEB_URL_FILE:-}" ]]; then cp "$STUB/url_on_sleep" "$WEB_URL_FILE"; fi',
    "shortcuts": textwrap.dedent("""\
        if [[ "$1" == "list" ]]; then cat "$STUB/shortcut_names" 2>/dev/null; fi
    """),
    "sysadminctl": textwrap.dedent("""\
        if [[ -f "$STUB/lock_delay_5s" ]]; then echo "screenLock delay is 5 seconds" >&2
        else echo "2026-12-19 21:41:47.876 sysadminctl[1:2] screenLock delay is immediate" >&2; fi
    """),
    # Power state lives in $STUB/{sd,ac,lpac,lpb}; -g / -g custom render the fixtures with those values.
    "pmset": textwrap.dedent("""\
        render() {
          sed -e "s/{sd}/$(cat "$STUB/sd")/" -e "s/{ac}/$(cat "$STUB/ac")/" \\
              -e "s/{lpac}/$(cat "$STUB/lpac")/" -e "s/{lpb}/$(cat "$STUB/lpb")/" "$1"
        }
        case "$1 $2" in
          "-g batt")            cat "$STUB/batt" ;;
          "-g custom")          render "$STUB/pmset_custom" ;;
          "-g ")                render "$STUB/pmset_g" ;;
          "-a disablesleep")    echo "$3" > "$STUB/sd" ;;
          "-c sleep")           echo "$3" > "$STUB/ac" ;;
          "-c lowpowermode")    echo "$3" > "$STUB/lpac" ;;
          "-b lowpowermode")    echo "$3" > "$STUB/lpb" ;;
          "-a lowpowermode")    echo "$3" > "$STUB/lpac"; echo "$3" > "$STUB/lpb" ;;
        esac
    """),
    "sudo": textwrap.dedent(r"""
        while [[ "${1:-}" == -* ]]; do
          case "$1" in
            -v|-k) exit 0 ;;
            -l) # `sudo -n -l`: list the rules. Like a real admin account: "(ALL) ALL" (needs a password) is always there;
                # the passwordless rule is whatever the sudoers file we "installed" says (unless no_sudo_rule is set).
                echo "User tester may run the following commands on host:"
                echo "    (ALL) ALL"
                if [[ ! -f "$STUB/no_sudo_rule" && -f "${SERVER_MODE_SUDOERS:-/nonexistent}" ]]; then
                  printf '    (root) NOPASSWD: '
                  grep -v '^#' "$SERVER_MODE_SUDOERS" | tr -d '\\\n' | sed 's/^.*NOPASSWD: *//'
                  echo
                fi
                exit 0 ;;
          esac
          shift   # -n etc.
        done
        if [[ "$1" == /usr/bin/pmset ]]; then shift; set -- pmset "$@"; fi
        exec "$@"
    """),
    "visudo": "",
    "fakepython": "",   # LIDWATCH_PYTHON: records the rsi_alert.py --battery-alert call
    # TRIGGER_PYTHON: real python3 for -c / plistlib heredocs; fakes rsi_alert.py --trigger-url / --snapshot-now.
    "fakepy3": textwrap.dedent("""\
        case "$1" in -c|-) exec python3 "$@" ;; esac
        case "$*" in
          *--trigger-url*)  [[ -f "$STUB/no_topic" ]] && { echo "config error: NTFY_TRIGGER_TOPIC is missing"; exit 2; }
                            echo "https://ntfy.sh/rsi-test-topic" ;;
          *--snapshot-now*) [[ -f "$STUB/snapshot_fails" ]] && exit 1; echo "snapshot sent" ;;
          *--check*)        [[ -f "$STUB/no_password" ]] && { echo "error: no website password yet: run ./start.sh" >&2; exit 2; }
                            [[ -f "$STUB/bad_config" ]] && { echo "error: config.json is not valid JSON" >&2; exit 2; }
                            echo "port 8765" ;;
          *--set-password*) [[ -f "$STUB/password_fails" ]] && exit 2; rm -f "$STUB/no_password"; echo "Password saved" ;;
        esac
    """),
    # install -m 0440 -o root -g wheel SRC DST -> plain copy (no root in tests).
    "install": textwrap.dedent("""\
        src="${@:$#-1:1}"; dst="${@:$#:1}"
        cp "$src" "$dst"
    """),
    "pkill": "exit 1",   # no process matched
    # `loaded` = the job being started/stopped is loaded (any label); `loaded.<label>` = only that label (legacy jobs).
    "swiftc": textwrap.dedent("""\
        out=""
        while [[ $# -gt 0 ]]; do [[ "$1" == "-o" ]] && out="$2"; shift; done
        [[ -n "$out" ]] && { mkdir -p "$(dirname "$out")"; echo built > "$out"; }
        exit 0
    """),
    "launchctl": textwrap.dedent("""\
        label="${2##*/}"
        case "$1" in
          print)     [[ -f "$STUB/loaded" || -f "$STUB/loaded.$label" ]] || exit 113
                     printf 'gui/501/x = {\\n\\tstate = running\\n\\tpid = 4242\\n}\\n' ;;
          bootstrap) touch "$STUB/loaded" ;;
          bootout)   if [[ -f "$STUB/loaded.$label" ]]; then rm -f "$STUB/loaded.$label"
                     elif [[ -f "$STUB/loaded" ]]; then rm -f "$STUB/loaded"
                     else exit 3; fi ;;
        esac
    """),
}


# Stub executables are written once per module: macOS scans each new executable on its first run
# (about 0.3 s each), so per-test copies would make the suite slow. Their state lives in $STUB per test.
_STUB_BIN: Optional[str] = None


ON_CHARGER = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining present: true\n"


def on_battery(pct: int, left: str = "0:41 remaining") -> str:
    return f"Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t{pct}%; discharging; {left} present: true\n"


def setUpModule() -> None:
    global _STUB_BIN
    _STUB_BIN = tempfile.mkdtemp(prefix="lidwatch-stubs-")
    for name, body in STUBS.items():
        path = os.path.join(_STUB_BIN, name)
        with open(path, "w") as f:
            f.write(STUB_COMMON + body)
        os.chmod(path, 0o755)


def tearDownModule() -> None:
    if _STUB_BIN:
        shutil.rmtree(_STUB_BIN, ignore_errors=True)


@unittest.skipUnless(sys.platform == "darwin", "lid scripts are macOS-only (BSD stat, launchd)")
class ShellHarness(unittest.TestCase):
    def setUp(self) -> None:
        assert _STUB_BIN is not None
        self.bin = _STUB_BIN
        self.tmp = tempfile.mkdtemp(prefix="lidwatch-test-")
        self.stub = os.path.join(self.tmp, "stub")
        self.home = os.path.join(self.tmp, "home")
        for d in (self.stub, self.home):
            os.makedirs(d)
        self.write("sd", "0\n")
        self.write("ac", "1\n")
        self.write("lpac", "0\n")
        self.write("lpb", "0\n")
        self.write("pmset_g", PMSET_G)
        self.write("pmset_custom", PMSET_G_CUSTOM)
        self.write("lid_default", "open\n")
        self.write("batt", ON_CHARGER)
        self.write("shortcut_names", "Todo\nRSI Pause Media\nRSI Brightness 0\nRSI Brightness 100\n")
        self.log = os.path.join(self.tmp, "lidwatch.log")
        self.plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.lidwatch.plist")
        self.backup = os.path.join(self.tmp, ".server-mode-backup")
        self.sudoers = os.path.join(self.tmp, "sudoers.d-rsi-lidwatch")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name: str, text: str) -> None:
        with open(os.path.join(self.stub, name), "w") as f:
            f.write(text)

    def read(self, name: str) -> str:
        path = os.path.join(self.stub, name)
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return f.read()

    def calls(self, prefix: str = "") -> List[str]:
        return [c for c in self.read("calls").splitlines() if c.startswith(prefix)]

    def env(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = {
            "PATH": self.bin + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.home,
            "STUB": self.stub,
            "LIDWATCH_LOG": self.log,
            "LIDWATCH_ERR_LOG": os.path.join(self.tmp, "lidwatch.err.log"),
            "SERVER_MODE_PLIST": self.plist,
            "SERVER_MODE_BACKUP": self.backup,
            "SERVER_MODE_SUDOERS": self.sudoers,
            "LIDWATCH_PYTHON": os.path.join(self.bin, "fakepython"),
        }
        env.update(extra or {})
        return env

    def run_script(self, args: List[str], extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/bash"] + args, env=self.env(extra), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)

    def logtext(self) -> str:
        if not os.path.exists(self.log):
            return ""
        with open(self.log) as f:
            return f.read()


class LidWatchTests(ShellHarness):
    def test_the_log_folder_is_created_when_missing(self):
        log = os.path.join(self.tmp, "newdir", "logs", "lidwatch.log")
        self.write("lid_states", "open\n")
        result = self.run_script([LIDWATCH], {"LIDWATCH_MAX_POLLS": "1", "LIDWATCH_LOG": log})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(os.path.isfile(log))

    def watch(self, states: List[str], extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        self.write("lid_states", "".join(s + "\n" for s in states))
        env = {"LIDWATCH_MAX_POLLS": str(len(states))}
        env.update(extra or {})
        result = self.run_script([LIDWATCH], env)
        self.assertEqual(result.returncode, 0, result.stdout + self.logtext())
        return result

    def action_calls(self) -> List[str]:
        return [c for c in self.calls()
                if c.split()[0] in ("osascript", "shortcuts", "pmset") and not c.startswith("pmset -g")]

    def test_first_reading_only_records_state(self):
        self.watch(["open", "open", "open"])
        self.assertEqual(self.action_calls(), [])
        self.assertIn("initial lid state: open (no action)", self.logtext())

    def test_starting_with_lid_closed_takes_no_action(self):
        self.watch(["closed", "closed"])
        self.assertEqual(self.action_calls(), [])

    def test_close_mutes_darkens_and_locks_once(self):
        self.watch(["open", "closed", "closed", "closed"])
        self.assertEqual(self.action_calls(), [
            "shortcuts run RSI Pause Media",
            "osascript -e set volume output muted true",
            "shortcuts run RSI Brightness 0",
            "pmset -c lowpowermode 1",
            "pmset -b lowpowermode 1",
            "pmset displaysleepnow",
        ])
        self.assertEqual(self.calls("sudo"), ["sudo -n /usr/bin/pmset -c lowpowermode 1",
                                              "sudo -n /usr/bin/pmset -b lowpowermode 1"])
        self.assertEqual((self.read("lpac").strip(), self.read("lpb").strip()), ("1", "1"))
        self.assertEqual(len(self.calls("sysadminctl -screenLock status")), 1)
        self.assertIn("closed: paused=ok mute=ok brightness0=ok lowpower=on lock=requested", self.logtext())

    def test_open_restores_brightness_and_volume_without_unlocking(self):
        self.watch(["closed", "open", "open"])
        self.assertEqual(self.action_calls(), [
            "pmset -c lowpowermode 0",
            "pmset -b lowpowermode 0",
            "shortcuts run RSI Brightness 100",
            "osascript -e set volume output volume 20 without output muted",
        ])
        self.assertIn("opened: lowpower=normal(AC=0,battery=0) brightness100=ok volume20=ok", self.logtext())
        self.assertEqual(self.calls("shortcuts run RSI Pause Media"), [])   # opening never resumes or pauses

    def test_close_pauses_media_but_never_starts_it(self):
        self.watch(["open", "closed", "open", "closed"])
        self.assertEqual(len(self.calls("shortcuts run RSI Pause Media")), 2)   # once per close only
        self.assertFalse([c for c in self.calls("osascript") if "play" in c.lower()])

    def test_open_restores_your_own_low_power_values(self):
        with open(self.backup, "w") as f:
            f.write("disablesleep=0\nac_sleep=1\nlowpower_ac=0\nlowpower_batt=1\n")
        self.watch(["open", "closed", "open"])
        self.assertEqual((self.read("lpac").strip(), self.read("lpb").strip()), ("0", "1"))

    def test_open_with_old_or_odd_backup_falls_back_to_normal_power(self):
        with open(self.backup, "w") as f:
            f.write("disablesleep=0\nac_sleep=1\nlowpower_batt=2\n")  # no AC key, battery not 0/1
        self.watch(["open", "closed", "open"])
        self.assertEqual((self.read("lpac").strip(), self.read("lpb").strip()), ("0", "0"))

    def test_low_power_failure_is_logged_and_the_rest_still_runs(self):
        self.write("fail_sudo", "")
        self.watch(["open", "closed", "open"])
        log = self.logtext()
        self.assertIn("failed: low power mode AC=1 (exit 1)", log)
        self.assertIn("closed: paused=ok mute=ok brightness0=ok lowpower=failed lock=requested", log)
        self.assertIn("opened: lowpower=failed brightness100=ok volume20=ok", log)

    def test_full_cycle_acts_on_every_change(self):
        self.watch(["open", "closed", "open", "closed"])
        self.assertEqual(len(self.calls("pmset displaysleepnow")), 2)
        self.assertEqual(len(self.calls("shortcuts run RSI Brightness 100")), 1)

    def test_failures_are_logged_retried_and_the_loop_keeps_going(self):
        self.write("fail_shortcuts", "")
        self.write("fail_osascript", "")
        self.watch(["closed", "open", "closed"])
        self.assertEqual(len(self.calls("shortcuts run RSI Brightness 100")), 3)  # retried
        self.assertEqual(len(self.calls("pmset displaysleepnow")), 1)            # next change still handled
        log = self.logtext()
        self.assertIn("failed: shortcut 'RSI Brightness 100' (try 3) (exit 1): stub shortcuts failure", log)
        self.assertIn("opened: lowpower=normal(AC=0,battery=0) brightness100=failed volume20=failed", log)
        self.assertIn("closed: paused=failed mute=failed brightness0=failed lowpower=on lock=requested", log)

    def test_unreadable_lid_keeps_last_state_and_logs_once(self):
        self.watch(["open", "fail", "fail", "fail", "closed"])
        self.assertEqual(self.logtext().count("could not read lid state"), 1)
        self.assertIn("lid state readable again", self.logtext())
        self.assertEqual(len(self.calls("pmset displaysleepnow")), 1)

    def test_warns_when_lock_delay_is_not_immediate(self):
        self.write("lock_delay_5s", "")
        self.watch(["open", "closed"])
        self.assertIn("delay is not immediate", self.logtext())
        self.assertEqual(len(self.calls("pmset displaysleepnow")), 1)

    def test_log_is_size_capped(self):
        with open(self.log, "w") as f:
            f.write("x" * 500)
        self.watch(["open", "open"], {"LIDWATCH_LOG_MAX_BYTES": "100"})
        self.assertTrue(os.path.exists(self.log + ".1"))
        self.assertLess(os.path.getsize(self.log), 500)

    def test_lid_state_parsing(self):
        self.write("lid_default", "closed\n")
        result = self.run_script(["-c", f'source "{LIDWATCH}" --functions-only; lid_state'])
        self.assertEqual(result.stdout.strip(), "closed")
        self.write("lid_default", "none\n")
        result = self.run_script(["-c", f'source "{LIDWATCH}" --functions-only; lid_state'])
        self.assertNotEqual(result.returncode, 0)


class BatteryAlertTests(ShellHarness):
    """Battery levels are fed one per poll; the battery is checked on every poll here (LIDWATCH_BATTERY_EVERY=1)."""

    def run_battery(self, readings: List[str], fail_send: bool = False) -> None:
        # One shell keeps the in-memory "already sent" state; before each check_battery call the next reading
        # (NUL-separated in batt_queue) becomes what the pmset stub prints for `pmset -g batt`.
        self.write("batt_queue", "".join(r + "\x00" for r in readings))
        if fail_send:
            self.write("fail_fakepython", "")
        script = (f'source "{LIDWATCH}" --functions-only\n'
                  'while IFS= read -r -d "" reading; do\n'
                  '  printf "%s" "$reading" > "$STUB/batt"; check_battery\n'
                  'done < "$STUB/batt_queue"\n')
        result = self.run_script(["-c", script])
        self.assertEqual(result.returncode, 0, result.stdout + self.logtext())

    def alerts(self) -> List[str]:
        return [c.split(" --battery-alert ", 1)[1] for c in self.calls("fakepython")]

    def test_parse_battery(self):
        cases = {on_battery(79, "2:56 remaining"): "battery 79 2:56", ON_CHARGER: "ac 100 -",
                 on_battery(9, "(no estimate)"): "battery 9 -"}
        for text, want in cases.items():
            self.write("batt", text)
            result = self.run_script(["-c", f'source "{LIDWATCH}" --functions-only; battery_status'])
            self.assertEqual(result.stdout.strip(), want, text)

    def test_20_then_10_each_sent_once(self):
        self.run_battery([on_battery(p) for p in (35, 21, 20, 19, 15, 11, 10, 9, 5)])
        self.assertEqual(self.alerts(), ["20 --battery-now 20 --battery-left 0:41",
                                         "10 --battery-now 10 --battery-left 0:41"])
        self.assertIn("sent the critical 20% alert", self.logtext())

    def test_starting_below_10_sends_only_the_10_alert(self):
        self.run_battery([on_battery(8, "(no estimate)"), on_battery(7)])
        self.assertEqual(self.alerts(), ["10 --battery-now 8"])

    def test_charger_rearms_and_charging_never_alerts(self):
        charging = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t15%; charging; 1:10 remaining\n"
        self.run_battery([on_battery(19), charging, ON_CHARGER, on_battery(18)])
        self.assertEqual(len(self.alerts()), 2)   # 19 % alert, nothing while charging, again at 18 %
        self.assertIn("battery alerts re-armed", self.logtext())

    def test_failed_send_is_retried_on_the_next_check(self):
        self.run_battery([on_battery(19), on_battery(19)], fail_send=True)
        self.assertEqual(len(self.alerts()), 2)
        self.assertIn("failed: battery alert 20%", self.logtext())
        self.assertNotIn("sent the critical", self.logtext())

    def test_unreadable_battery_is_logged_once(self):
        self.run_battery(["garbage", "garbage", on_battery(50)])
        self.assertEqual(self.logtext().count("could not read the battery"), 1)
        self.assertEqual(self.alerts(), [])

    def test_watcher_loop_checks_the_battery(self):
        self.write("batt", on_battery(9))
        self.write("lid_states", "open\nopen\nopen\n")
        result = self.run_script([LIDWATCH], {"LIDWATCH_MAX_POLLS": "3", "LIDWATCH_BATTERY_EVERY": "1"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(self.alerts()), 1)
        self.assertTrue(self.calls("fakepython")[0].endswith("rsi_alert.py --battery-alert 10 --battery-now 9 --battery-left 0:41"))


class ServerModeTests(ShellHarness):
    def server(self, *args: str) -> subprocess.CompletedProcess:
        return self.run_script([SERVER_MODE] + list(args))

    def backup_text(self) -> str:
        with open(self.backup) as f:
            return f.read()

    def test_parsers_read_real_pmset_layout(self):
        script = (f'source "{SERVER_MODE}" --functions-only; read_sleep_disabled; read_ac_sleep; '
                  'read_lowpower_ac; read_lowpower_batt; printf "x\\n" | parse_sleep_disabled')
        self.write("sd", "1\n")
        self.write("ac", "7\n")
        self.write("lpb", "1\n")
        result = self.run_script(["-c", script])
        self.assertEqual(result.stdout.split(), ["1", "7", "0", "1", "0"])  # missing SleepDisabled line -> 0

    def test_on_saves_originals_applies_pmset_and_installs_watcher(self):
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.backup_text(), "disablesleep=0\nac_sleep=1\nlowpower_ac=0\nlowpower_batt=0\n")
        self.assertEqual(self.read("sd").strip(), "1")
        self.assertEqual(self.read("ac").strip(), "0")
        # Low Power Mode is left alone while the lid is open; only the watcher switches it.
        self.assertEqual((self.read("lpac").strip(), self.read("lpb").strip()), ("0", "0"))
        with open(self.sudoers) as f:
            rule = f.read()
        user = subprocess.run(["id", "-un"], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
        self.assertIn(f"{user} ALL=(root) NOPASSWD: ", rule)
        for command in ("-a disablesleep 1", "-a disablesleep 0", "-c sleep 0", "-c sleep 1",   # 1 = the original AC sleep here
                        "-c lowpowermode 0", "-c lowpowermode 1", "-b lowpowermode 0", "-b lowpowermode 1"):
            self.assertIn(f"/usr/bin/pmset {command}", rule)
        self.assertNotIn("*", rule)                       # exact commands only, never a wildcard
        self.assertEqual(rule.count("/usr/bin/pmset"), 8)  # and nothing else listed
        self.assertEqual(len(self.calls("visudo -cf")), 1)
        self.assertEqual(len(self.calls("install -m 0440 -o root -g wheel")), 1)
        self.assertIn("sudo -k", self.calls("sudo"))   # rule proven without a cached password
        with open(self.plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], "com.chnoumanejaz.lidwatch")
        self.assertEqual(job["ProgramArguments"], ["/bin/bash", os.path.join(HERE, "lidwatch.sh")])
        self.assertTrue(job["KeepAlive"])
        self.assertEqual((job["StandardOutPath"], job["StandardErrorPath"]), (os.path.join(HERE, "logs", "lidwatch.err.log"),) * 2)
        self.assertTrue(os.path.isdir(os.path.join(HERE, "logs")))   # launchd would not start the job without the folder
        self.assertTrue(job["EnvironmentVariables"]["LIDWATCH_PYTHON"].endswith("python3"))
        self.assertEqual(job["ThrottleInterval"], 10)
        self.assertTrue(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertIn("Lid-closed server mode is ON", result.stdout)
        self.assertNotIn("WARNING", result.stdout)

    def test_on_twice_keeps_the_true_originals(self):
        self.assertEqual(self.server("on").returncode, 0)
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("kept, not overwritten", result.stdout)
        self.assertEqual(self.backup_text(), "disablesleep=0\nac_sleep=1\nlowpower_ac=0\nlowpower_batt=0\n")

    def test_on_adds_low_power_values_to_an_old_backup(self):
        with open(self.backup, "w") as f:
            f.write("disablesleep=0\nac_sleep=1\n")
        self.write("lpb", "1\n")
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.backup_text(), "disablesleep=0\nac_sleep=1\nlowpower_ac=0\nlowpower_batt=1\n")

    def test_on_stops_when_the_sudoers_rule_fails_visudo(self):
        self.write("fail_visudo", "")
        result = self.server("on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("NOT installed", result.stdout)
        self.assertFalse(os.path.exists(self.sudoers))
        self.assertFalse(os.path.exists(self.plist))
        off = self.server("off")   # the documented way out restores everything
        self.assertEqual(off.returncode, 0, off.stdout)
        self.assertEqual(self.read("sd").strip(), "0")

    def test_on_refuses_without_a_lid_and_changes_nothing(self):
        self.write("lid_default", "none\n")
        result = self.server("on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no lid found", result.stdout)
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))
        self.assertEqual(self.calls("pmset -a"), [])
        self.assertEqual(self.calls("sudo"), [])

    def test_on_warns_about_missing_shortcuts(self):
        self.write("shortcut_names", "Todo\nRSI Brightness 100\n")
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("- RSI Pause Media", result.stdout)
        self.assertIn("- RSI Brightness 0", result.stdout)
        self.assertNotIn("- RSI Brightness 100", result.stdout)
        self.assertIn("WARNING: these Shortcuts are missing", result.stdout)

    def test_on_stops_before_changes_when_sudo_fails(self):
        self.write("fail_sudo", "")
        result = self.server("on")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(os.path.exists(self.backup))
        self.assertEqual(self.read("sd").strip(), "0")

    def test_off_restores_originals_and_is_idempotent(self):
        self.write("ac", "5\n")
        self.assertEqual(self.server("on").returncode, 0)
        self.write("lpac", "1\n")   # as if the lid were closed (watcher turned Low Power Mode on)
        self.write("lpb", "1\n")
        result = self.server("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.read("sd").strip(), "0")
        self.assertEqual(self.read("ac").strip(), "5")
        self.assertEqual((self.read("lpac").strip(), self.read("lpb").strip()), ("0", "0"))
        self.assertFalse(os.path.exists(self.sudoers))
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))
        self.assertFalse(os.path.exists(os.path.join(self.stub, "loaded")))
        pmset_sets = len(self.calls("pmset -a")) + len(self.calls("pmset -c"))
        again = self.server("off")
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn("already off: nothing to undo", again.stdout)
        self.assertEqual(len(self.calls("pmset -a")) + len(self.calls("pmset -c")), pmset_sets)

    def test_off_after_partial_setup_restores_what_exists(self):
        # Backup written but the watcher never installed (e.g. `on` died after pmset).
        with open(self.backup, "w") as f:
            f.write("disablesleep=0\nac_sleep=1\n")
        self.write("sd", "1\n")
        self.write("ac", "0\n")
        result = self.server("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.read("sd").strip(), "0")
        self.assertEqual(self.read("ac").strip(), "1")
        self.assertEqual(self.calls("pmset -b"), [])   # old backup: Low Power Mode left as is

    def test_off_removes_a_leftover_sudoers_rule_without_backup(self):
        with open(self.sudoers, "w") as f:
            f.write("rule\n")
        result = self.server("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(os.path.exists(self.sudoers))

    def test_off_without_backup_leaves_pmset_alone(self):
        self.write("sd", "1\n")
        result = self.server("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.read("sd").strip(), "1")
        self.assertEqual(self.calls("pmset -a"), [])

    def test_off_rejects_a_damaged_backup(self):
        with open(self.backup, "w") as f:
            f.write("disablesleep=0; rm -rf /\nac_sleep=1\n")
        result = self.server("off")
        self.assertEqual(result.returncode, 1)
        self.assertIn("damaged", result.stdout)
        self.assertEqual(self.calls("pmset -a"), [])

    def test_status_reports_everything(self):
        self.assertEqual(self.server("on").returncode, 0)
        result = self.server("status")
        self.assertEqual(result.returncode, 0, result.stdout)
        out = result.stdout
        self.assertIn("SleepDisabled (disablesleep): 1", out)
        self.assertIn("Low Power Mode:               AC 0, battery 0", out)
        self.assertIn("Low Power Mode sudo rule:     installed", out)
        self.assertIn("Battery:                      100% on charger (critical push at 20% and 10%)", out)
        self.assertIn("running (pid 4242)", out)
        self.assertIn("Lid:                          open", out)
        self.assertIn("disablesleep=0, AC sleep=1, Low Power Mode AC=0 battery=0", out)
        self.assertIn("Shortcuts:                    present", out)

    # ----- the website's way in: one-time setup, then --no-password on / off, and a machine-readable status

    def test_setup_installs_the_exact_rule_and_changes_no_power_setting(self):
        self.write("ac", "7\n")
        result = self.server("setup")
        self.assertEqual(result.returncode, 0, result.stdout)
        with open(self.sudoers) as f:
            rule = f.read()
        self.assertIn("/usr/bin/pmset -c sleep 7", rule)                 # restores the CURRENT original
        self.assertIn("/usr/bin/pmset -a disablesleep 1", rule)
        self.assertEqual(self.calls("visudo -cf").__len__(), 1)
        self.assertIn("sudo -v", self.calls("sudo"))                      # the password is asked here, once
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("0", "7"))
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))                      # no watcher yet: setup is not "on"

    def test_setup_does_nothing_on_a_mac_without_a_lid(self):
        self.write("lid_default", "none\n")
        result = self.server("setup")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("No lid found", result.stdout)
        self.assertFalse(os.path.exists(self.sudoers))

    def test_setup_refuses_the_no_password_mode(self):
        result = self.server("setup", "--no-password")
        self.assertEqual(result.returncode, 1)
        self.assertIn("needs your Mac password", result.stdout)

    def test_on_without_a_password_prompt_for_the_website(self):
        self.assertEqual(self.server("setup").returncode, 0)
        self.stub_calls_reset()
        result = self.server("on", "--no-password")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("1", "0"))
        self.assertTrue(os.path.exists(self.plist))
        sudo_calls = self.calls("sudo ")
        self.assertTrue(sudo_calls and all(c.startswith("sudo -n") for c in sudo_calls), sudo_calls)
        self.assertNotIn("sudo -v", self.calls("sudo"))
        self.assertEqual(self.calls("install -m 0440"), [])               # the rule is NOT rewritten by the website

    def test_on_without_the_one_time_setup_refuses_and_changes_nothing(self):
        self.write("no_sudo_rule", "")
        result = self.server("on", "--no-password")
        self.assertEqual(result.returncode, 1)
        self.assertIn("one-time permission is missing", result.stdout)
        self.assertIn("./start.sh", result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("0", "1"))
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))
        self.assertEqual(self.calls("pmset -a"), [])

    def test_off_from_the_website_restores_everything_but_keeps_the_rule(self):
        self.write("ac", "5\n")
        self.assertEqual(self.server("on").returncode, 0)
        result = self.server("off", "--no-password")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("0", "5"))
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))
        self.assertTrue(os.path.exists(self.sudoers))                    # so the website can switch it on again
        self.assertIn("Keeping the sudoers rule", result.stdout)
        self.assertEqual(self.server("on", "--no-password").returncode, 0)   # and it can
        self.assertEqual(self.server("off").returncode, 0)                # the full off removes the rule
        self.assertFalse(os.path.exists(self.sudoers))

    def test_off_from_the_website_refuses_up_front_without_the_permission(self):
        self.assertEqual(self.server("on").returncode, 0)                 # turned on from a terminal (rule installed)
        self.write("no_sudo_rule", "")                                    # ...but the website cannot use it (e.g. an old rule)
        result = self.server("off", "--no-password")
        self.assertEqual(result.returncode, 1)
        self.assertIn("one-time permission is missing", result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("1", "0"))   # power settings untouched
        self.assertTrue(os.path.exists(self.plist))                       # the watcher is NOT stopped half way
        self.assertTrue(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertTrue(os.path.exists(self.backup))                      # and the saved originals are kept
        self.assertEqual(self.server("off").returncode, 0)                # a terminal off still restores everything

    def test_porcelain_status_for_the_website(self):
        def status():
            out = self.server("status", "--porcelain").stdout
            return dict(line.split("=", 1) for line in out.strip().splitlines())
        before = status()
        # "(ALL) ALL" (needs a password) does not count: until the one-time setup ran, the website cannot switch anything
        self.assertEqual((before["has_lid"], before["on"], before["ready"], before["lid"]), ("1", "0", "0", "open"))
        self.assertEqual(self.server("setup").returncode, 0)
        self.assertEqual(status()["ready"], "1")
        self.write("no_sudo_rule", "")
        self.assertEqual(status()["ready"], "0")                          # e.g. the rule file was removed behind our back
        os.remove(os.path.join(self.stub, "no_sudo_rule"))
        self.assertEqual(self.server("on").returncode, 0)
        after = status()
        self.assertEqual((after["on"], after["sleep_disabled"]), ("1", "1"))
        self.write("lid_default", "closed\n")
        self.assertEqual(status()["lid"], "closed")
        self.write("lid_default", "none\n")
        self.assertEqual(status()["has_lid"], "0")

    def stub_calls_reset(self):
        path = os.path.join(self.stub, "calls")
        if os.path.exists(path):
            os.remove(path)


    def test_usage_error(self):
        self.assertEqual(self.server("bogus").returncode, 2)


class TriggerTests(ShellHarness):
    def setUp(self) -> None:
        super().setUp()
        self.tr_plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.rsitrigger.plist")
        self.python = os.path.join(self.bin, "fakepy3")

    def trigger(self, *args: str) -> subprocess.CompletedProcess:
        return self.run_script([TRIGGER] + list(args), {"TRIGGER_PLIST": self.tr_plist, "TRIGGER_PYTHON": self.python})

    def test_on_tests_a_snapshot_and_starts_the_listener(self):
        result = self.trigger("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        script = os.path.join(HERE, "rsi_alert.py")
        self.assertEqual(self.calls("fakepy3 " + script), [f"fakepy3 {script} --trigger-url",
                                                           f"fakepy3 {script} --snapshot-now"])
        with open(self.tr_plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], "com.chnoumanejaz.rsitrigger")
        self.assertEqual(job["ProgramArguments"], [self.python, script, "--listen"])
        self.assertEqual(job["WorkingDirectory"], HERE)
        self.assertTrue(job["RunAtLoad"])
        self.assertIs(job["KeepAlive"], True)
        self.assertEqual(job["ThrottleInterval"], 10)
        self.assertEqual(job["StandardErrorPath"], os.path.join(HERE, "logs", "trigger.err.log"))
        self.assertTrue(os.path.isdir(os.path.join(HERE, "logs")))
        self.assertEqual(job["StandardOutPath"], "/dev/null")
        self.assertTrue(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertIn("https://ntfy.sh/rsi-test-topic/publish?message=notify", result.stdout)
        self.assertIn("iPhone trigger is ON", result.stdout)

    def test_on_twice_restarts_the_listener(self):
        self.assertEqual(self.trigger("on").returncode, 0)
        self.assertEqual(self.trigger("on").returncode, 0)
        self.assertEqual(len(self.calls("launchctl bootout")), 1)
        self.assertEqual(len(self.calls("launchctl bootstrap")), 2)

    def test_on_stops_without_a_topic_or_when_the_test_push_fails(self):
        self.write("no_topic", "")
        result = self.trigger("on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("set NTFY_TRIGGER_TOPIC in .env first", result.stdout)
        self.assertEqual(self.calls("fakepy3 " + os.path.join(HERE, "rsi_alert.py") + " --snapshot-now"), [])
        os.remove(os.path.join(self.stub, "no_topic"))
        self.write("snapshot_fails", "")
        result = self.trigger("on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("test snapshot failed", result.stdout)
        self.assertFalse(os.path.exists(self.tr_plist))
        self.assertEqual(self.calls("launchctl bootstrap"), [])

    def test_off_removes_it_and_is_idempotent(self):
        self.assertEqual(self.trigger("on").returncode, 0)
        result = self.trigger("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("iPhone trigger is OFF", result.stdout)
        self.assertFalse(os.path.exists(self.tr_plist))
        self.assertFalse(os.path.exists(os.path.join(self.stub, "loaded")))
        result = self.trigger("off")
        self.assertEqual(result.returncode, 0)
        self.assertIn("already off", result.stdout)

    def test_status(self):
        out = self.trigger("status").stdout
        self.assertIn("Listener:  not installed", out)
        self.assertIn("NTFY_TRIGGER_TOPIC is set", out)
        self.assertNotIn("rsi-test-topic", out)   # the topic is a secret: never printed by status
        self.assertEqual(self.trigger("on").returncode, 0)
        self.write("no_topic", "")
        out = self.trigger("status").stdout
        self.assertIn("Listener:  running", out)
        self.assertIn("missing or invalid", out)

    def test_usage_error(self):
        self.assertEqual(self.trigger("bogus").returncode, 2)


class MenubarTests(ShellHarness):
    """./menubar.sh: the one-click icon (menubar/RSIMenu.swift). swiftc and launchctl are stubs; plutil is the real one."""

    def setUp(self) -> None:
        super().setUp()
        self.app = os.path.join(self.tmp, "Applications", "RSI Alert.app")
        self.mb_plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.menubar.plist")

    def mb(self, *args: str, extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        env = {"MENUBAR_APP": self.app, "MENUBAR_PLIST": self.mb_plist}
        env.update(extra or {})
        return self.run_script([MENUBAR] + list(args), env)

    def info(self, key: str) -> str:
        return subprocess.run(["plutil", "-extract", key, "raw", "-o", "-", os.path.join(self.app, "Contents", "Info.plist")],
                              stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout.strip()

    def test_install_builds_the_app_and_starts_it_at_login(self):
        result = self.mb("install")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(self.calls("swiftc")), 1)
        self.assertTrue(os.path.exists(os.path.join(self.app, "Contents", "MacOS", "RSIMenu")))
        self.assertEqual(self.info("CFBundleIdentifier"), "com.chnoumanejaz.menubar")
        self.assertEqual(self.info("LSUIElement"), "true")                      # a menu bar icon only, no Dock icon
        self.assertEqual(self.info("RSIAlertDir"), HERE)                        # the folder whose start.sh / stop.sh it runs
        self.assertIn("/usr/bin", self.info("RSIAlertPath"))
        with open(self.mb_plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], "com.chnoumanejaz.menubar")
        self.assertEqual(job["ProgramArguments"], [os.path.join(self.app, "Contents", "MacOS", "RSIMenu")])
        self.assertTrue(job["RunAtLoad"])
        self.assertNotIn("KeepAlive", job)                                       # Quit stays quit until the next login
        self.assertEqual(len(self.calls("launchctl bootstrap")), 1)

    def test_install_again_changes_nothing(self):
        self.assertEqual(self.mb("install").returncode, 0)
        self.write("calls", "")
        result = self.mb("install")                                              # what every ./start.sh in a terminal does
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.calls("swiftc"), [])
        self.assertEqual(self.calls("launchctl bootstrap"), [])
        self.assertEqual(self.calls("launchctl bootout"), [])
        self.assertEqual(result.stdout.strip(), "")

    def test_a_different_python_or_folder_rebuilds_it(self):
        self.assertEqual(self.mb("install").returncode, 0)
        other = os.path.join(self.tmp, "otherpy")
        os.makedirs(other)
        py = os.path.join(other, "python3")
        with open(py, "w") as f:
            f.write("#!/bin/bash\nexit 0\n")
        os.chmod(py, 0o755)
        self.write("calls", "")
        result = self.mb("install", extra={"PATH": other + os.pathsep + self.bin + os.pathsep + "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(self.calls("swiftc")), 1)
        self.assertIn(other, self.info("RSIAlertPath"))                          # the scripts run with the python found now
        self.assertEqual((len(self.calls("launchctl bootout")), len(self.calls("launchctl bootstrap"))), (1, 1))

    def test_remove_deletes_the_app_and_the_login_item(self):
        self.assertEqual(self.mb("install").returncode, 0)
        result = self.mb("remove")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(os.path.exists(self.app))
        self.assertFalse(os.path.exists(self.mb_plist))
        self.assertEqual(len(self.calls("launchctl bootout")), 1)

    def test_it_never_replaces_or_deletes_an_app_that_is_not_its_own(self):
        os.makedirs(os.path.join(self.app, "Contents"))
        with open(os.path.join(self.app, "Contents", "Info.plist"), "w") as f:
            f.write('<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>com.other.app</string></dict></plist>')
        result = self.mb("install")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not this icon", result.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.app, "Contents", "Info.plist")))
        self.assertEqual(self.mb("remove").returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self.app, "Contents", "Info.plist")))   # left alone

    def test_a_failed_build_is_an_error_and_installs_nothing(self):
        self.write("fail_swiftc", "")
        result = self.mb("install")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("swiftc failed", result.stdout)
        self.assertFalse(os.path.exists(self.app))
        self.assertFalse(os.path.exists(self.mb_plist))
        self.assertEqual(self.calls("launchctl bootstrap"), [])

    def test_status_says_installed_and_running(self):
        self.assertIn("not installed", self.mb("status").stdout)
        self.assertEqual(self.mb("install").returncode, 0)
        out = self.mb("status").stdout
        self.assertIn("installed:", out)
        self.assertIn("running", out)

    def test_start_sh_without_a_terminal_never_installs_the_icon(self):
        # the icon itself runs ./start.sh with no terminal: it must not rebuild or restart itself
        web_plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.rsiweb.plist")
        env = {"WEB_PLIST": web_plist, "WEB_PYTHON": os.path.join(self.bin, "fakepy3"), "WEB_URL_FILE": os.path.join(self.tmp, "web.url"),
               "WEB_URL_WAIT_S": "1", "WEB_EXTRA_PATH": "", "MENUBAR_APP": self.app, "MENUBAR_PLIST": self.mb_plist}
        self.run_script([START], env)
        self.assertEqual(self.calls("swiftc"), [])
        self.assertFalse(os.path.exists(self.app))


class StartStopTests(ShellHarness):
    """./start.sh (website + server mode on) and ./stop.sh (website off + server mode off). No terminal in these runs,
    so the parts that ask for a password in a terminal are checked through their "no terminal" answers."""

    def setUp(self) -> None:
        super().setUp()
        self.web_plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.rsiweb.plist")
        self.url_file = os.path.join(self.tmp, "web.url")
        self.python = os.path.join(self.bin, "fakepy3")
        self.script = os.path.join(HERE, "webapp.py")

    def run_web(self, script: str, extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        env = {"WEB_PLIST": self.web_plist, "WEB_PYTHON": self.python, "WEB_URL_FILE": self.url_file,
               "WEB_URL_WAIT_S": "2", "WEB_EXTRA_PATH": ""}
        env.update(extra or {})
        return self.run_script([script], env)

    def start(self, extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        return self.run_web(START, extra)

    def stop(self, extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        return self.run_web(STOP, extra)

    def with_cloudflared(self) -> Dict[str, str]:
        """PATH with a stub cloudflared first."""
        path = os.path.join(self.tmp, "cfbin")
        os.makedirs(path, exist_ok=True)
        stub = os.path.join(path, "cloudflared")
        with open(stub, "w") as f:
            f.write("#!/bin/bash\nexit 0\n")
        os.chmod(stub, 0o755)
        return {"PATH": path + os.pathsep + self.bin + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")}

    def permission(self) -> None:
        """What the first ./start.sh does in a terminal: the one-time server mode permission."""
        self.assertEqual(self.run_script([SERVER_MODE, "setup"]).returncode, 0)
        calls = os.path.join(self.stub, "calls")                  # later asserts look at ./start.sh and ./stop.sh only
        if os.path.exists(calls):
            os.remove(calls)

    def backup_text(self) -> str:
        with open(self.backup) as f:
            return f.read()

    # ----- ./start.sh: the website

    def test_start_installs_and_starts_the_website(self):
        result = self.start(self.with_cloudflared())
        self.assertEqual(result.returncode, 0, result.stdout)
        with open(self.web_plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], "com.chnoumanejaz.rsiweb")
        self.assertEqual(job["ProgramArguments"], [self.python, self.script])
        self.assertEqual(job["WorkingDirectory"], HERE)
        self.assertTrue(job["RunAtLoad"])
        self.assertIs(job["KeepAlive"], True)
        self.assertEqual(job["ThrottleInterval"], 10)
        self.assertEqual(job["StandardOutPath"], "/dev/null")
        self.assertEqual(job["StandardErrorPath"], os.path.join(HERE, "logs", "web.err.log"))   # every log is in logs/
        self.assertTrue(os.path.isdir(os.path.join(HERE, "logs")))                              # launchd needs the folder to exist
        self.assertNotIn("ProcessType", job)                       # the Background class made a run 1.7x slower
        path = job["EnvironmentVariables"]["PATH"]
        self.assertIn("/opt/homebrew/bin", path)                   # cloudflared
        self.assertIn("/usr/sbin", path)                           # ioreg, for the lid check
        self.assertTrue(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertIn("Website started", result.stdout)
        self.assertIn("This Mac:       http://127.0.0.1:8765", result.stdout)
        self.assertIn("Everything else", result.stdout)
        self.assertIn("./stop.sh", result.stdout)

    def test_start_prints_the_tunnel_address_once_the_site_wrote_it(self):
        with open(self.url_file, "w") as f:                        # left over from an earlier tunnel
            f.write("https://quiet-lion-1.trycloudflare.com\n")
        self.write("url_on_sleep", "https://fresh-fox-2.trycloudflare.com\n")
        result = self.start(self.with_cloudflared())
        self.assertIn("From anywhere:  https://fresh-fox-2.trycloudflare.com", result.stdout)
        self.assertNotIn("quiet-lion-1", result.stdout)            # the old tunnel's address is dropped, never shown
        self.assertNotIn("not ready yet", result.stdout)

    def test_start_says_when_the_address_is_not_ready(self):
        result = self.start(self.with_cloudflared())
        self.assertIn("not ready yet", result.stdout)

    def test_start_without_cloudflared_says_it_is_local_only(self):
        result = self.start({"PATH": self.bin + os.pathsep + "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("cloudflared is not installed", result.stdout)
        self.assertNotIn("From anywhere", result.stdout)
        self.assertTrue(os.path.exists(self.web_plist))

    def test_start_twice_restarts_the_website(self):
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(len(self.calls("launchctl bootout")), 1)
        self.assertEqual(len(self.calls("launchctl bootstrap")), 2)

    def test_start_without_a_website_password_needs_a_terminal_and_changes_nothing(self):
        self.write("no_password", "")
        result = self.start()
        self.assertEqual(result.returncode, 1)
        self.assertIn("run ./start.sh in a terminal to choose one", result.stdout)
        self.assertFalse(os.path.exists(self.web_plist))
        self.assertEqual(self.calls("launchctl bootstrap"), [])
        self.assertEqual(self.calls("fakepy3 " + self.script + " --set-password"), [])

    def test_start_with_a_settings_error_stops_and_shows_it(self):
        self.write("bad_config", "")
        result = self.start()
        self.assertEqual(result.returncode, 1)
        self.assertIn("config.json is not valid JSON", result.stdout)
        self.assertIn("fix the settings error", result.stdout)
        self.assertFalse(os.path.exists(self.web_plist))

    # ----- ./start.sh: server mode

    def test_start_switches_server_mode_on_when_the_permission_exists(self):
        self.write("ac", "5\n")
        self.permission()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("1", "0"))   # the Mac stays awake
        self.assertIn("Lid-closed server mode is ON", result.stdout)
        self.assertTrue(os.path.exists(self.plist))                                       # the lid watcher runs
        self.assertIn("ac_sleep=5", self.backup_text())                             # originals saved for ./stop.sh
        sudo_calls = self.calls("sudo ")
        self.assertTrue(sudo_calls and all(c.startswith("sudo -n") for c in sudo_calls), sudo_calls)   # never prompts

    def test_start_without_the_permission_and_without_a_terminal_still_starts_the_website(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(os.path.exists(self.web_plist))
        self.assertIn("run ./start.sh in a terminal", result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("0", "1"))   # power settings untouched
        self.assertFalse(os.path.exists(self.sudoers))                                    # nothing installed without a terminal

    def test_start_on_a_mac_without_a_lid_has_nothing_to_switch_on(self):
        self.write("lid_default", "none\n")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("no lid, nothing to switch on", result.stdout)
        self.assertEqual(self.calls("pmset -a"), [])

    def test_start_keeps_the_true_original_power_settings_across_restarts(self):
        self.write("ac", "7\n")
        self.permission()
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.start().returncode, 0)                                      # a second ./start.sh
        self.assertIn("ac_sleep=7", self.backup_text())                             # still 7, not the changed 0

    # ----- ./stop.sh

    def test_stop_removes_the_website_and_is_idempotent(self):
        self.assertEqual(self.start().returncode, 0)
        with open(self.url_file, "w") as f:
            f.write("https://x-y.trycloudflare.com\n")
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Website stopped", result.stdout)
        self.assertFalse(os.path.exists(self.web_plist))
        self.assertFalse(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertFalse(os.path.exists(self.url_file))
        again = self.stop()
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn("already stopped", again.stdout)

    def test_stop_switches_server_mode_off_restores_the_power_settings_and_keeps_the_permission(self):
        self.write("ac", "5\n")
        self.permission()
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("1", "0"))
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.read("sd").strip(), self.read("ac").strip()), ("0", "5"))   # the Mac sleeps normally again
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(os.path.exists(self.plist))                                       # the lid watcher is stopped
        self.assertFalse(os.path.exists(self.web_plist))
        self.assertTrue(os.path.exists(self.sudoers))                                      # so ./start.sh needs no password
        self.assertEqual(self.start().returncode, 0)                                       # and starts again without one
        self.assertEqual(self.read("sd").strip(), "1")

    def test_stop_without_the_permission_and_without_a_terminal_warns_and_does_not_half_undo(self):
        self.assertEqual(self.run_script([SERVER_MODE, "on"]).returncode, 0)               # turned on some other way
        self.write("no_sudo_rule", "")                                                     # ...but not usable without a password
        self.assertEqual(self.start().returncode, 0)
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(os.path.exists(self.web_plist))                                   # the website IS stopped
        self.assertIn("could NOT be switched off", result.stdout)
        self.assertIn("./stop.sh in a terminal", result.stdout)
        self.assertEqual(self.read("sd").strip(), "1")                                     # nothing half-restored
        self.assertTrue(os.path.exists(self.plist))
        self.assertTrue(os.path.exists(self.backup))


if __name__ == "__main__":
    unittest.main()
