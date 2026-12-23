"""The coin table: one row per coin, built with the same rules as the alerts, kept in a shared store and
recomputed in the background."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import rsi_alert as ra

from . import config
from .state import StateReader

log = ra.log


# --------------------------------------------------------------------------- one row


def _frame(frames: Sequence[ra.Frame], interval: str) -> Tuple[Optional[float], Optional[str]]:
    """(RSI, trend) of one interval from the coin's frames."""
    for iv, rsi, trend in frames:
        if iv == interval:
            return rsi, trend
    return None, None


def compute_row(watch: ra.Watch, settings: ra.Settings, source: str,
                fetch: Callable[[ra.Watch, bool], List[float]], sleep: Callable[[float], None],
                changes: Dict[str, Dict[str, float]], now: float) -> Optional[Dict[str, Any]]:
    """One coin's row, from the same RSI, trend, level and divergence code the alerts use.
    `source` is "coin" (in config), "override" (has coin_overrides) or "top" (auto-added).
    None when no RSI could be computed at all (the coin then keeps its previous row)."""
    frames, own = ra.snapshot_frames(watch, settings, fetch, sleep)
    if all(rsi is None for _, rsi, _ in frames):
        return None
    rsi, _ = _frame(frames, watch.interval)
    candles: Sequence[float] = own or []
    in_range = None if rsi is None else ra.evaluate_band(rsi, watch.low, watch.high, False)[0]

    level: Optional[Dict[str, Any]] = None
    if rsi is not None:
        at = ra.at_level(rsi, settings)
        reason = None
        if at:
            lead, _ = _frame(frames, settings.leading_rsi_interval)
            _, trend = _frame(frames, settings.trend_interval)
            reason = ra.level_skip_reason(settings, rsi, ra.change_pct(candles, watch.interval, 7),
                                          lambda: lead, lambda: trend)
        level = {"atLevel": at, "ok": at and reason is None, "reason": reason}

    div = ra.divergence_of(candles, watch, settings) if candles else None
    divergence = None if div is None else {
        "prevRsi": div.prev_rsi, "rsi": div.rsi, "prevLow": div.prev_low, "low": div.low,
        "candlesAgo": div.candles_ago}

    moves: Dict[str, Optional[float]] = {}
    for label, minutes in ra.SNAPSHOT_CHANGE_WINDOWS:
        pct = changes.get(label, {}).get(watch.symbol) if watch.market == "spot" else None
        if pct is None and candles:
            pct = ra.change_minutes(candles, watch.interval, minutes)
        moves[label] = pct

    return {
        "symbol": watch.symbol, "market": watch.market, "source": source,
        "interval": watch.interval, "period": watch.period, "low": watch.low, "high": watch.high,
        "price": candles[-1] if candles else None,
        "rsi": rsi,
        "trend": _frame(frames, settings.trend_interval)[1],
        "frames": [{"interval": iv, "rsi": r, "trend": t} for iv, r, t in frames],
        "changes": moves,
        "inRange": in_range,
        "level": level,
        "divergence": divergence,
        "updatedAt": now,
    }


# --------------------------------------------------------------------------- shared store


class DashboardStore:
    """The table shared by the refresher (writes) and the HTTP handlers (read). Rows are replaced, never
    edited, so a copy of the dict is a consistent view."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._fear_greed: Optional[Dict[str, Any]] = None
        self._updated_at: Optional[float] = None
        self._refreshing = False
        self._started_at: Optional[float] = None
        self._took: Optional[float] = None
        self._completed_started_at: Optional[float] = None  # when the last pass that finished began
        self._done = 0
        self._total = 0
        self._failed = 0
        self._error: Optional[str] = None

    def begin(self, total: int, now: float) -> None:
        with self._lock:
            self._refreshing, self._done, self._total, self._failed = True, 0, total, 0
            self._started_at = now

    def put(self, row: Dict[str, Any]) -> None:
        with self._lock:
            self._rows[row["symbol"]] = row
            self._done += 1

    def fail(self) -> None:
        with self._lock:
            self._done += 1
            self._failed += 1

    def finish(self, symbols: Iterable[str], fear_greed: Optional[Dict[str, Any]], now: float,
               took: Optional[float] = None) -> None:
        keep = set(symbols)
        with self._lock:
            self._rows = {s: r for s, r in self._rows.items() if s in keep}
            if fear_greed is not None:
                self._fear_greed = fear_greed
            self._updated_at, self._refreshing, self._error = now, False, None
            self._completed_started_at = self._started_at
            self._took = took

    def set_error(self, message: str) -> None:
        with self._lock:
            self._error, self._refreshing = message, False

    def view(self) -> Dict[str, Any]:
        with self._lock:
            return {"rows": list(self._rows.values()), "fearGreed": self._fear_greed,
                    "updatedAt": self._updated_at, "refreshing": self._refreshing, "startedAt": self._started_at,
                    "lastPassStartedAt": self._completed_started_at, "tookS": self._took, "progress": [self._done, self._total], "failed": self._failed, "error": self._error}

    def export(self) -> Dict[str, Any]:
        with self._lock:
            return {"rows": list(self._rows.values()), "fearGreed": self._fear_greed,
                    "updatedAt": self._updated_at}

    def restore(self, data: Dict[str, Any]) -> None:
        rows = data.get("rows")
        if not isinstance(rows, list):
            return
        with self._lock:
            self._rows = {r["symbol"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("symbol"), str)}
            fear = data.get("fearGreed")
            self._fear_greed = fear if isinstance(fear, dict) else None
            updated = data.get("updatedAt")
            self._updated_at = updated if isinstance(updated, (int, float)) else None


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def load_cache(store: DashboardStore, path: Path = config.CACHE_PATH) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        store.restore(data)


def fear_greed_dict(fg: ra.FearGreed) -> Dict[str, Any]:
    return {"value": fg.value, "label": fg.label, "yesterday": fg.yesterday, "weekAgo": fg.week_ago}


# --------------------------------------------------------------------------- the JSON the page polls


def dashboard_payload(store: DashboardStore, state: StateReader, settings: Optional[ra.Settings],
                      settings_error: Optional[str], now: float) -> Dict[str, Any]:
    """{meta, fearGreed, rows}. Each row also gets how many pushes the alert run has sent for it (read from
    state.json at request time, so the counters are fresher than the table)."""
    view = store.view()
    data = state.read()
    rows = []
    for row in view["rows"]:
        row = dict(row)
        if settings is not None:
            watch = ra.Watch(symbol=row["symbol"], market=row["market"], interval=row["interval"],
                             low=row["low"], high=row["high"], period=row["period"])
            row["alerts"] = {
                "range": ra.alerts_sent(data.get(watch.key, {})),
                "level": ra.alerts_sent(data.get(ra.level_state_key(watch, settings), {})),
                "divergence": ra.alerts_sent(data.get(ra.divergence_state_key(watch), {}))}
        rows.append(row)
    last = state.last_check()
    meta: Dict[str, Any] = {
        "now": now, "updatedAt": view["updatedAt"], "refreshing": view["refreshing"],
        "passStartedAt": view["startedAt"], "lastPassStartedAt": view["lastPassStartedAt"], "cycleSeconds": view["tookS"],
        "progress": view["progress"], "failed": view["failed"],
        "error": view["error"] or (f"settings: {settings_error}" if settings_error else None),
        "engineLastRun": last,
        "engineStale": last is None or now - last > (3 * 60 * settings.web_refresh_minutes + 60 if settings is not None
                                                     else config.ENGINE_STALE_S)}   # three missed runs
    if settings is not None:
        meta.update({"paused": settings.paused, "refreshMinutes": settings.web_refresh_minutes,
                     "alertLimit": settings.max_alerts_per_entry, "rangeAlert": settings.range_enabled,
                     "levelAlert": settings.level_enabled, "divergenceAlert": settings.divergence_enabled,
                     "level": settings.rsi_level, "tolerance": settings.rsi_level_tolerance,
                     "trendInterval": settings.trend_interval, "trendEma": settings.trend_ema,
                     "leadingInterval": settings.leading_rsi_interval})
    return {"meta": meta, "fearGreed": view["fearGreed"], "rows": rows}


# --------------------------------------------------------------------------- pacing


class RateGate:
    """Decides when each Binance request may start, across all threads: at least `gap` seconds between starts, and never
    more than `budget` weight inside any rolling `window` seconds. So a pass runs flat out while it fits in the budget
    and is slowed down (never refused) when it would not."""

    def __init__(self, gap: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, budget: Optional[int] = None,
                 window: float = config.REFRESH_WEIGHT_WINDOW_S) -> None:
        self.gap, self.budget, self.window = gap, budget, window
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next = 0.0
        self._events: "deque[Tuple[float, int]]" = deque()   # (when it stops counting, weight), oldest first
        self._weight = 0

    def wait(self, weight: int = config.KLINES_WEIGHT) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            if self.budget is not None:
                weight = min(weight, self.budget)
                while True:
                    while self._events and self._events[0][0] <= start:     # aged out (compare, never subtract: float
                        self._weight -= self._events.popleft()[1]            # rounding could leave it a hair short)
                    if self._weight + weight <= self.budget or not self._events:
                        break
                    start = max(start, self._events[0][0])                  # wait for the oldest request to age out
                self._events.append((start + self.window, weight))
                self._weight += weight
            self._next = start + self.gap
        if start > now:
            self._sleep(start - now)

    def cool_down(self, seconds: float) -> None:
        """Nobody starts a request for the next `seconds` (Binance said slow down)."""
        with self._lock:
            self._next = max(self._next, self._clock() + seconds)

    def remaining(self) -> float:
        with self._lock:
            return max(0.0, self._next - self._clock())
