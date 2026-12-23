"""Lid-closed server mode, switched from the website.

All the work is done by ../server-mode.sh (the one implementation, also used by the lid watcher): this module only runs it
with --no-password and reads its --porcelain status. The website never sees a Mac password: the one-time setup run by `./start.sh` in a
terminal installs a narrow sudoers rule, after which the script runs `sudo -n` for exactly those power commands."""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import config

SCRIPT = config.BASE_DIR / "server-mode.sh"
TIMEOUT_S = 90
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"   # ioreg lives in /usr/sbin, which a LaunchAgent's PATH does not have

Runner = Callable[[List[str]], Tuple[int, str]]


def run_script(args: List[str], script: Path = SCRIPT) -> Tuple[int, str]:
    """(exit code, stdout + stderr) of `bash server-mode.sh <args>`. Never prompts: stdin is closed."""
    env = dict(os.environ)
    env["PATH"] = env.get("PATH", "") + os.pathsep + SYSTEM_PATH
    try:
        done = subprocess.run(["/bin/bash", str(script)] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=TIMEOUT_S, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"could not run server-mode.sh: {exc}"
    return done.returncode, done.stdout


def parse_porcelain(text: str) -> Dict[str, Any]:
    """The key=value lines of `server-mode.sh status --porcelain` as the JSON the page uses."""
    raw = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def flag(key: str) -> bool:
        return raw.get(key) == "1"
    battery = raw.get("battery", "-")
    return {"hasLid": flag("has_lid"), "on": flag("on"), "ready": flag("ready"), "lid": raw.get("lid", "none"),
            "sleepDisabled": raw.get("sleep_disabled") == "1",
            "battery": int(battery) if battery.isdigit() else None,
            "power": raw.get("power") if raw.get("power") in ("battery", "ac", "charger") else None}


class ServerMode:
    def __init__(self, run: Runner = run_script) -> None:
        self._run = run
        self._lock = threading.Lock()   # one switch at a time

    def status(self) -> Dict[str, Any]:
        code, out = self._run(["status", "--porcelain"])
        if code != 0:
            return {"hasLid": False, "on": False, "ready": False, "lid": "none", "sleepDisabled": False,
                    "battery": None, "power": None}
        return parse_porcelain(out)

    def switch(self, on: bool) -> Tuple[bool, str]:
        """(worked, what the script said). Changes nothing when the one-time permission is missing."""
        with self._lock:
            code, out = self._run(["on" if on else "off", "--no-password"])
        lines = [x.strip() for x in out.splitlines() if x.strip()]
        message = next((x for x in reversed(lines) if x.startswith("error:")), lines[-1] if lines else "")
        return code == 0, message.replace("error: ", "", 1)
