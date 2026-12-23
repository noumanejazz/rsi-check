"""Read-only view of state.json. The alert run writes that file (atomically); the website never does."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import config


class StateReader:
    def __init__(self, path: Path = config.STATE_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._stamp: Optional[Tuple[float, int]] = None
        self._data: Dict[str, Any] = {}

    def read(self) -> Dict[str, Any]:
        """The parsed file, re-read only when it changed. A missing or unreadable file keeps the last good copy."""
        with self._lock:
            try:
                stat = self.path.stat()
                stamp = (stat.st_mtime, stat.st_size)
                if stamp != self._stamp:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    self._data = data if isinstance(data, dict) else {}
                    self._stamp = stamp
            except (OSError, ValueError):
                pass
            return self._data

    def last_check(self) -> Optional[float]:
        """When the alert run last checked a coin (epoch seconds), from the entries it saves."""
        newest: Optional[float] = None
        for key, entry in self.read().items():
            if key.startswith("__") or not isinstance(entry, dict):
                continue
            stamp = entry.get("checked_at")
            if not isinstance(stamp, str):
                continue
            try:
                moment = datetime.fromisoformat(stamp).timestamp()
            except ValueError:
                continue
            if newest is None or moment > newest:
                newest = moment
        return newest
