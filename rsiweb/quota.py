"""Keeps the website well inside Binance's request-weight limit.

Binance counts weight per IP per minute (6000) across every program on this Mac and reports the running total in the
X-MBX-USED-WEIGHT-1M header of each answer. QuotaGuard reads it (one weight-1 call) and says whether to carry on,
slow down or stop."""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from typing import Callable, Optional, Tuple

import rsi_alert as ra

from . import config

USED_HEADER = "X-MBX-USED-WEIGHT-1M"
OK, SLOW, STOP = "ok", "slow", "stop"


def read_used_weight(timeout: float = 5.0) -> Optional[int]:
    """Weight used by this IP in the last minute, or None when it cannot be read. HTTP 429 / 418 on the probe itself
    counts as "the whole limit is used"."""
    req = urllib.request.Request(config.QUOTA_PROBE_URL, headers={"User-Agent": ra.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            value = resp.headers.get(USED_HEADER)
            return int(value) if value else None
    except urllib.error.HTTPError as exc:
        return config.BINANCE_WEIGHT_LIMIT if exc.code in (418, 429) else None
    except (OSError, http.client.HTTPException, ValueError):
        return None


class QuotaGuard:
    def __init__(self, read: Callable[[], Optional[int]] = read_used_weight,
                 limit: int = config.BINANCE_WEIGHT_LIMIT) -> None:
        self.read, self.limit = read, limit
        self.peak = 0
        self.last: Optional[int] = None

    def reset(self) -> None:
        self.peak = 0

    def check(self) -> Tuple[str, Optional[int]]:
        """(OK | SLOW | STOP, used weight). An unreadable meter never blocks the website: the request rate cap
        (RateGate) already keeps its own use at about 1500 a minute."""
        used = self.read()
        if used is None:
            return OK, None
        self.last, self.peak = used, max(self.peak, used)
        if used >= self.limit * config.QUOTA_STOP_FRACTION:
            return STOP, used
        if used >= self.limit * config.QUOTA_SLOW_FRACTION:
            return SLOW, used
        return OK, used
