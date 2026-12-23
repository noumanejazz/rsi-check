"""The Cloudflare quick tunnel: keeps `cloudflared tunnel --url` running and reports each new address."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Optional

import rsi_alert as ra

from . import config

log = ra.log


def find_cloudflared() -> Optional[str]:
    path = os.pathsep.join([os.environ.get("PATH", "")] + list(config.EXTRA_PATH))
    return shutil.which("cloudflared", path=path)


def announce_url(url: str, url_path: Path, notify: Callable[[str], None]) -> None:
    """Remembers the tunnel address in web.url and tells the phone when it changed."""
    try:
        previous = url_path.read_text(encoding="utf-8").strip()
    except OSError:
        previous = ""
    try:
        tmp = url_path.with_name(url_path.name + ".tmp")
        tmp.write_text(url + "\n", encoding="utf-8")
        os.replace(tmp, url_path)
    except OSError as exc:
        log.warning("website: could not save %s: %s", url_path.name, exc)
    log.info("website: tunnel address %s", url)
    if url != previous:
        notify(url)


def push_url(url: str) -> None:
    """The new address as a Bark push. Never raises: the site works without it."""
    try:
        notifier = ra.Notifier.from_settings(ra.load_settings(), ra.load_env())
        notifier.send("\U0001F310 RSI website", f"{url}\nLog in with your website password.",
                      group=ra.BARK_GROUP_WEB)
        log.info("website: address sent to the phone")
    except (ra.ConfigError, ra.NotifyError) as exc:
        log.warning("website: could not push the address: %s", exc)


class Tunnel(threading.Thread):
    def __init__(self, port: int, on_url: Callable[[str], None], stop: threading.Event,
                 popen: Callable[..., Any] = subprocess.Popen,
                 find: Callable[[], Optional[str]] = find_cloudflared) -> None:
        super().__init__(name="tunnel", daemon=True)
        self.port, self.on_url, self.stop_event, self.popen, self.find = port, on_url, stop, popen, find
        self.proc: Optional[Any] = None

    def run(self) -> None:
        backoff = config.TUNNEL_BACKOFF_MIN_S
        while not self.stop_event.is_set():
            exe = self.find()
            if exe is None:
                log.error("website: cloudflared not found (brew install cloudflared); the site is local only")
                self.stop_event.wait(config.TUNNEL_BACKOFF_MAX_S)
                continue
            try:
                self.proc = self.popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, text=True)
            except OSError as exc:
                log.error("website: could not start cloudflared: %s", exc)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, config.TUNNEL_BACKOFF_MAX_S)
                continue
            for line in self.proc.stderr:
                self._log_line(line)
                match = config.TUNNEL_URL_RE.search(line)
                if match and match.group(0) not in config.TUNNEL_NOT_A_SITE:
                    backoff = config.TUNNEL_BACKOFF_MIN_S
                    self.on_url(match.group(0))
            code = self.proc.wait()
            if self.stop_event.is_set():
                return
            log.warning("website: cloudflared exited (%s), restarting in %d s", code, backoff)
            self.stop_event.wait(backoff)
            backoff = min(backoff * 2, config.TUNNEL_BACKOFF_MAX_S)

    @staticmethod
    def _log_line(line: str) -> None:
        """cloudflared's own warnings, errors and "registered" lines go to web.log, so a tunnel that is up but
        not reachable can be diagnosed. Nothing in these lines is secret (addresses, connection ids)."""
        text = line.strip()
        if " ERR " in text or " WRN " in text:
            log.warning("cloudflared: %s", text[:300])
        elif "Registered tunnel connection" in text:
            log.info("cloudflared: %s", text[:300])

    def terminate(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
