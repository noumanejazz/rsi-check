"""Tests for lid-closed server mode: lidwatch.sh and server-mode.sh.

The shell scripts run against stub ioreg/osascript/shortcuts/pmset/sysadminctl/launchctl/sudo/sleep
commands placed first on PATH, so nothing touches the real system, launchd or the network.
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

PMSET_G = """\
System-wide power settings:
 SleepDisabled\t\t{sd}
Currently in use:
 standby              1
 sleep                {ac} (sleep prevented by powerd)
 displaysleep         20
"""

PMSET_G_CUSTOM = """\
Battery Power:
 Sleep On Power Button 1
 sleep                1
 displaysleep         2
AC Power:
 Sleep On Power Button 1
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
    "sleep": "",
    "shortcuts": textwrap.dedent("""\
        if [[ "$1" == "list" ]]; then cat "$STUB/shortcut_names" 2>/dev/null; fi
    """),
    "sysadminctl": textwrap.dedent("""\
        if [[ -f "$STUB/lock_delay_5s" ]]; then echo "screenLock delay is 5 seconds" >&2
        else echo "2026-12-19 21:41:47.876 sysadminctl[1:2] screenLock delay is immediate" >&2; fi
    """),
    "pmset": textwrap.dedent("""\
        sd="$(cat "$STUB/sd")"; ac="$(cat "$STUB/ac")"
        if [[ "$1 $2" == "-g custom" ]]; then printf "$(cat "$STUB/pmset_custom_fmt")" "$ac"
        elif [[ "$1" == "-g" ]]; then printf "$(cat "$STUB/pmset_g_fmt")" "$sd" "$ac"
        elif [[ "$1 $2" == "-a disablesleep" ]]; then echo "$3" > "$STUB/sd"
        elif [[ "$1 $2" == "-c sleep" ]]; then echo "$3" > "$STUB/ac"
        fi
    """),
    "sudo": textwrap.dedent("""\
        if [[ "$1" == "-v" ]]; then exit 0; fi
        exec "$@"
    """),
    "launchctl": textwrap.dedent("""\
        case "$1" in
          print)     [[ -f "$STUB/loaded" ]] || exit 113; printf 'gui/501/x = {\\n\\tstate = running\\n\\tpid = 4242\\n}\\n' ;;
          bootstrap) touch "$STUB/loaded" ;;
          bootout)   [[ -f "$STUB/loaded" ]] || exit 3; rm -f "$STUB/loaded" ;;
        esac
    """),
}


def _pmset_fmt(template: str) -> str:
    # Turn the fixture into a printf format for the pmset stub ({sd}/{ac} -> %s, tabs/newlines escaped).
    return (template.replace("%", "%%").replace("{sd}", "%s").replace("{ac}", "%s")
            .replace("\t", "\\t").replace("\n", "\\n"))


# Stub executables are written once per module: macOS scans each new executable on its first run
# (about 0.3 s each), so per-test copies would make the suite slow. Their state lives in $STUB per test.
_STUB_BIN: Optional[str] = None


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
        self.write("pmset_g_fmt", _pmset_fmt(PMSET_G))
        self.write("pmset_custom_fmt", _pmset_fmt(PMSET_G_CUSTOM))
        self.write("lid_default", "open\n")
        self.write("shortcut_names", "Todo\nRSI Brightness 0\nRSI Brightness 100\n")
        self.log = os.path.join(self.tmp, "lidwatch.log")
        self.plist = os.path.join(self.home, "Library", "LaunchAgents", "com.chnoumanejaz.lidwatch.plist")
        self.backup = os.path.join(self.tmp, ".server-mode-backup")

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
        }
        env.update(extra or {})
        return env

    def run_script(self, args: List[str], extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/bash"] + args, env=self.env(extra), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)

    def logtext(self) -> str:
        if not os.path.exists(self.log):
            return ""
        with open(self.log) as f:
            return f.read()


class LidWatchTests(ShellHarness):
    def watch(self, states: List[str], extra: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        self.write("lid_states", "".join(s + "\n" for s in states))
        env = {"LIDWATCH_MAX_POLLS": str(len(states))}
        env.update(extra or {})
        result = self.run_script([LIDWATCH], env)
        self.assertEqual(result.returncode, 0, result.stdout + self.logtext())
        return result

    def action_calls(self) -> List[str]:
        return [c for c in self.calls() if c.split()[0] in ("osascript", "shortcuts", "pmset")]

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
            "osascript -e set volume output muted true",
            "shortcuts run RSI Brightness 0",
            "pmset displaysleepnow",
        ])
        self.assertEqual(len(self.calls("sysadminctl -screenLock status")), 1)
        self.assertIn("closed: mute=ok brightness0=ok lock=requested", self.logtext())

    def test_open_restores_brightness_and_volume_without_unlocking(self):
        self.watch(["closed", "open", "open"])
        self.assertEqual(self.action_calls(), [
            "shortcuts run RSI Brightness 100",
            "osascript -e set volume output volume 20 without output muted",
        ])
        self.assertIn("opened: brightness100=ok volume20=ok", self.logtext())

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
        self.assertIn("opened: brightness100=failed volume20=failed", log)
        self.assertIn("closed: mute=failed brightness0=failed lock=requested", log)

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


class ServerModeTests(ShellHarness):
    def server(self, *args: str) -> subprocess.CompletedProcess:
        return self.run_script([SERVER_MODE] + list(args))

    def backup_text(self) -> str:
        with open(self.backup) as f:
            return f.read()

    def test_parsers_read_real_pmset_layout(self):
        script = (f'source "{SERVER_MODE}" --functions-only; '
                  'read_sleep_disabled; read_ac_sleep; printf "x\\n" | parse_sleep_disabled')
        self.write("sd", "1\n")
        self.write("ac", "7\n")
        result = self.run_script(["-c", script])
        self.assertEqual(result.stdout.split(), ["1", "7", "0"])  # missing SleepDisabled line -> 0

    def test_on_saves_originals_applies_pmset_and_installs_watcher(self):
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.backup_text(), "disablesleep=0\nac_sleep=1\n")
        self.assertEqual(self.read("sd").strip(), "1")
        self.assertEqual(self.read("ac").strip(), "0")
        with open(self.plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], "com.chnoumanejaz.lidwatch")
        self.assertEqual(job["ProgramArguments"], ["/bin/bash", os.path.join(HERE, "lidwatch.sh")])
        self.assertTrue(job["KeepAlive"])
        self.assertEqual(job["ThrottleInterval"], 10)
        self.assertTrue(os.path.exists(os.path.join(self.stub, "loaded")))
        self.assertIn("Lid-closed server mode is ON", result.stdout)
        self.assertNotIn("WARNING", result.stdout)

    def test_on_twice_keeps_the_true_originals(self):
        self.assertEqual(self.server("on").returncode, 0)
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("kept, not overwritten", result.stdout)
        self.assertEqual(self.backup_text(), "disablesleep=0\nac_sleep=1\n")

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
        self.write("shortcut_names", "Todo\n")
        result = self.server("on")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("RSI Brightness 0", result.stdout)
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
        result = self.server("off")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.read("sd").strip(), "0")
        self.assertEqual(self.read("ac").strip(), "5")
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
        self.assertIn("running (pid 4242)", out)
        self.assertIn("Lid:                          open", out)
        self.assertIn("disablesleep=0, AC sleep=1", out)
        self.assertIn("Brightness shortcuts:         present", out)

    def test_usage_error(self):
        self.assertEqual(self.server("bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
