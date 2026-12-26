"""App: the services every request handler shares. Built once in cli.main() (and by the tests)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

import rsi_alert as ra

from . import config
from .auth import Auth
from .dashboard import DashboardStore
from .servermode import ServerMode
from .settings import load_for_web
from .state import StateReader


@dataclass
class App:
    auth: Auth
    store: DashboardStore
    state: StateReader
    wake: threading.Event                       # set = recompute the table now
    config_path: Path = config.CONFIG_PATH
    overlay_path: Path = config.OVERLAY_PATH
    env_path: Path = config.ENV_PATH                 # the password hash is saved here
    static_dir: Path = config.STATIC_DIR
    clock: Callable[[], float] = time.time
    settings_lock: Any = field(default_factory=threading.Lock)  # one settings change at a time
    server_mode: Any = field(default_factory=ServerMode)         # lid-closed server mode (server-mode.sh)
    icons: Any = None                                            # IconStore (coin icons), None = none served
    trade: Any = None                                            # TradeChecker (chart checks by Claude Code), None = off
    last_refresh: float = 0.0

    def load_settings(self) -> Tuple[ra.Settings, frozenset]:
        return load_for_web(self.config_path, self.overlay_path)

    def settings_or_error(self) -> Tuple[Optional[ra.Settings], Optional[str]]:
        """Settings for display, or (None, why not): a broken config must not take the page down."""
        try:
            return self.load_settings()[0], None
        except ra.ConfigError as exc:
            return None, str(exc)
