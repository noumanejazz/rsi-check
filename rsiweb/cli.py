"""Command line: serve the website, or save its password."""

from __future__ import annotations

import argparse
import getpass
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Tuple

import rsi_alert as ra

from . import config
from .api import build_router
from .app import App
from .auth import Auth, hash_password, parse_password_hash, write_env_value
from .dashboard import DashboardStore, Refresher, load_cache
from .server import make_server
from .settings import load_for_web
from .state import StateReader
from .tunnel import Tunnel, announce_url, push_url

log = ra.log


def read_password(prompt: Optional[Callable[[str], str]] = None) -> str:
    prompt = prompt or getpass.getpass
    if sys.stdin.isatty():
        first = prompt("New website password: ")
        if prompt("Again: ") != first:
            raise ra.ConfigError("the two passwords differ")
        return first
    return sys.stdin.readline().rstrip("\r\n")  # web.sh pipes it in, so it never shows up in `ps`


def set_password(env_path: Path = config.ENV_PATH) -> int:
    try:
        password = read_password()
        if len(password) < config.MIN_PASSWORD_LENGTH:
            raise ra.ConfigError(f"use at least {config.MIN_PASSWORD_LENGTH} characters")
    except ra.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return ra.EXIT_CONFIG_ERROR
    write_env_value(env_path, config.PASSWORD_ENV_KEY, hash_password(password))
    print(f"Password saved ({config.PASSWORD_ENV_KEY} in {env_path.name}). Restart the website to use it.")
    return ra.EXIT_OK


def preflight() -> Tuple[str, ra.Settings]:
    """(password hash, settings) when the site can start; ConfigError saying what is missing otherwise."""
    password_hash = ra.load_env().get(config.PASSWORD_ENV_KEY, "")
    if parse_password_hash(password_hash) is None:
        raise ra.ConfigError("no website password yet: run ./web.sh on (or python3 webapp.py --set-password)")
    settings, _ = load_for_web()
    return password_hash, settings


def check() -> int:
    """For web.sh: exit 0 and print the port when a password is set and the settings load."""
    try:
        _, settings = preflight()
    except ra.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return ra.EXIT_CONFIG_ERROR
    print(f"port {settings.web_port}")
    return ra.EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="RSI alert website")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--set-password", action="store_true", help="save the website password (hashed) in .env")
    group.add_argument("--check", action="store_true", help="exit 0 (and print the port) if the site can start")
    parser.add_argument("--no-tunnel", action="store_true", help="serve on 127.0.0.1 only, no cloudflared")
    args = parser.parse_args(argv)
    if args.set_password:
        return set_password()
    if args.check:
        return check()

    ra.setup_logging(to_file=True, path=config.LOG_PATH)
    try:
        password_hash, settings = preflight()
    except ra.ConfigError as exc:
        log.error("config error: %s", exc)
        return ra.EXIT_CONFIG_ERROR

    stop, wake = threading.Event(), threading.Event()
    state, store = StateReader(), DashboardStore()
    load_cache(store)
    app = App(auth=Auth(password_hash, sessions_path=config.SESSIONS_PATH), store=store, state=state, wake=wake)
    try:
        server = make_server(app, build_router(), settings.web_port)
    except OSError as exc:
        log.error("could not listen on 127.0.0.1:%d: %s", settings.web_port, exc)
        return ra.EXIT_PARTIAL_FAILURE
    Refresher(store, load_for_web, state, stop, wake).start()
    tunnel: Optional[Tunnel] = None
    if not args.no_tunnel:
        tunnel = Tunnel(settings.web_port, lambda url: announce_url(url, config.URL_PATH, push_url), stop)
        tunnel.start()

    def shutdown(_signum: int, _frame: Any) -> None:
        stop.set()
        wake.set()
        if tunnel is not None:
            tunnel.terminate()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log.info("website: listening on http://127.0.0.1:%d (%s)", settings.web_port,
             "local only" if args.no_tunnel else "with tunnel")
    server.serve_forever()
    server.server_close()
    return ra.EXIT_OK
