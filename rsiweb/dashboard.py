"""The coin table: one row per coin, built with the same rules as the alerts, kept in a shared store and
recomputed in the background."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import rsi_alert as ra

from . import config
from .quota import OK, SLOW, STOP, QuotaGuard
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

    def finish(self, symbols: Iterable[str], fear_greed: Optional[Dict[str, Any]], now: float) -> None:
        keep = set(symbols)
        with self._lock:
            self._rows = {s: r for s, r in self._rows.items() if s in keep}
            if fear_greed is not None:
                self._fear_greed = fear_greed
            self._updated_at, self._refreshing, self._error = now, False, None
            self._completed_started_at = self._started_at

    def set_error(self, message: str) -> None:
        with self._lock:
            self._error, self._refreshing = message, False

    def view(self) -> Dict[str, Any]:
        with self._lock:
            return {"rows": list(self._rows.values()), "fearGreed": self._fear_greed,
                    "updatedAt": self._updated_at, "refreshing": self._refreshing, "startedAt": self._started_at,
                    "lastPassStartedAt": self._completed_started_at, "progress": [self._done, self._total], "failed": self._failed, "error": self._error}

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
        "passStartedAt": view["startedAt"], "lastPassStartedAt": view["lastPassStartedAt"],
        "progress": view["progress"], "failed": view["failed"],
        "error": view["error"] or (f"settings: {settings_error}" if settings_error else None),
        "engineLastRun": last, "engineStale": last is None or now - last > config.ENGINE_STALE_S}
    if settings is not None:
        meta.update({"paused": settings.paused, "refreshMinutes": settings.web_refresh_minutes,
                     "alertLimit": settings.max_alerts_per_entry, "rangeAlert": settings.range_enabled,
                     "levelAlert": settings.level_enabled, "divergenceAlert": settings.divergence_enabled,
                     "level": settings.rsi_level, "tolerance": settings.rsi_level_tolerance,
                     "trendInterval": settings.trend_interval, "trendEma": settings.trend_ema,
                     "leadingInterval": settings.leading_rsi_interval})
    return {"meta": meta, "fearGreed": view["fearGreed"], "rows": rows}


# --------------------------------------------------------------------------- background refresher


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


class Refresher(threading.Thread):
    """Recomputes the whole table every `web.refresh_minutes`. Coins are read `workers` at a time (each row shows up as
    soon as it is done) with every request going through one RateGate, so 200 coins take about a minute instead of
    a quarter of an hour. It makes its own Binance calls, so the alert run is not touched. The top-coin ranking is
    kept in memory (and taken from state.json, read-only, when the alert run fetched it more recently)."""

    def __init__(self, store: DashboardStore, load_settings: Callable[[], Tuple[ra.Settings, frozenset]],
                 state: StateReader, stop: threading.Event, wake: threading.Event,
                 fetch: Callable[[ra.Watch, bool], List[float]] = ra.fetch_closes,
                 fetch_changes: Optional[Callable[[Sequence[str], str], Dict[str, float]]] = None,
                 fetch_fear_greed: Callable[[], ra.FearGreed] = ra.fetch_fear_greed,
                 fetch_top: Callable[[], List[str]] = ra.fetch_top_coins,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 cache_path: Optional[Path] = config.CACHE_PATH, workers: int = config.REFRESH_WORKERS,
                 request_gap_s: float = config.REFRESH_REQUEST_GAP_S, quota: Optional[QuotaGuard] = None) -> None:
        super().__init__(name="refresher", daemon=True)
        self.store, self.load_settings, self.state = store, load_settings, state
        self.stop_event, self.wake = stop, wake
        self.fetch, self.fetch_changes = fetch, fetch_changes
        self.fetch_fear_greed, self.fetch_top = fetch_fear_greed, fetch_top
        self.sleep, self.clock, self.cache_path = sleep, clock, cache_path
        self.workers = max(1, workers)
        self.gate = RateGate(request_gap_s, sleep=sleep, budget=config.REFRESH_WEIGHT_BUDGET)
        self.quota = quota if quota is not None else QuotaGuard()
        self.limited = threading.Event()   # Binance said 429 / 418: the pass is being wound down
        self.extra_wait = 0.0              # seconds the loop must still wait after a pass that backed off
        self.meta: Dict[str, Any] = {}
        self.minutes = 5

    def _ranking_meta(self) -> Dict[str, Any]:
        saved = self.state.read().get(ra.TOP_COINS_KEY)
        mine = self.meta.get(ra.TOP_COINS_KEY)
        if isinstance(saved, dict) and isinstance(saved.get("fetched_at"), (int, float)):
            if not isinstance(mine, dict) or saved["fetched_at"] > mine.get("fetched_at", 0):
                self.meta[ra.TOP_COINS_KEY] = saved
        return self.meta

    def _fetch(self, watch: ra.Watch, closed_only: bool) -> List[float]:
        """The candle fetch, plus: the first HTTP 429 / 418 from Binance stops everyone, not just this worker."""
        try:
            return self.fetch(watch, closed_only)
        except ra.FetchError as exc:
            text = str(exc)
            if "HTTP 418" in text or "HTTP 429" in text:
                seconds = config.BAN_PAUSE_S if "HTTP 418" in text else config.RATE_LIMIT_PAUSE_S
                if not self.limited.is_set():
                    log.error("website: Binance says slow down (%s); pausing every request for %d s", text[:80], seconds)
                self.limited.set()
                self.gate.cool_down(seconds)
                self.extra_wait = max(self.extra_wait, seconds)
            raise

    def _quota_ok(self, where: str) -> bool:
        """Looks at Binance's used-weight meter: pauses the workers when it is high, False when the pass must stop."""
        verdict, used = self.quota.check()
        if verdict == STOP:
            log.error("website: Binance weight %s of %d used (%s); ending this pass, waiting %d s", used,
                      self.quota.limit, where, config.QUOTA_STOP_PAUSE_S)
            self.extra_wait = max(self.extra_wait, config.QUOTA_STOP_PAUSE_S)
            return False
        if verdict == SLOW:
            log.warning("website: Binance weight %s of %d used (%s); pausing %d s", used, self.quota.limit, where,
                        config.QUOTA_SLOW_PAUSE_S)
            self.gate.cool_down(config.QUOTA_SLOW_PAUSE_S)
        return True

    def _paced(self, _seconds: float) -> None:
        """Stands in for `sleep` inside the shared fetch code (called before each candle request): wait for our turn
        in the gate instead of a fixed pause."""
        self.gate.wait(config.KLINES_WEIGHT)

    def _fear_greed(self) -> Optional[Dict[str, Any]]:
        try:
            return fear_greed_dict(self.fetch_fear_greed())
        except ra.FetchError as exc:
            log.warning("website: Fear & Greed unavailable: %s", exc)
        except Exception:
            log.exception("website: Fear & Greed failed")
        return None

    def _ticker(self, batch: Sequence[str], window: str) -> Dict[str, float]:
        self.gate.wait(min(200, 4 * len(batch)))   # Binance: 4 per symbol, capped at 200
        try:
            return self.fetch_changes(batch, window)
        except ra.FetchError as exc:
            log.warning("%s price change from the ticker unavailable for %d coins, using candles: %s", window, len(batch), exc)
        except Exception:
            log.exception("website: %s ticker call failed", window)
        return {}

    def _changes(self, pool: ThreadPoolExecutor, symbols: Sequence[str]) -> Dict[str, Dict[str, float]]:
        """{window: {symbol: %}} like ra.snapshot_changes, but every window and batch of 100 symbols at once."""
        out: Dict[str, Dict[str, float]] = {}
        if self.fetch_changes is None or not symbols:
            return out  # candle-based changes: free, and the quota stays for the candles themselves
        batches = [symbols[i:i + ra.TICKER_MAX_SYMBOLS] for i in range(0, len(symbols), ra.TICKER_MAX_SYMBOLS)]
        jobs = {pool.submit(self._ticker, batch, label): label
                for label, _ in ra.SNAPSHOT_CHANGE_WINDOWS for batch in batches}
        for job in as_completed(jobs):
            got = job.result()
            if got:
                out.setdefault(jobs[job], {}).update(got)
        return out

    def _row(self, watch: ra.Watch, settings: ra.Settings, source: str,
             changes: Dict[str, Dict[str, float]]) -> Optional[Dict[str, Any]]:
        """One coin's row on a worker thread; a failure is logged and means None, never an exception."""
        try:
            return compute_row(watch, settings, source, self._fetch, self._paced, changes, self.clock())
        except Exception:  # one coin must never stop the table
            log.exception("website: %s failed", watch.symbol)
            return None

    def run_pass(self) -> None:
        """One full pass over every coin."""
        try:
            settings, overridden = self.load_settings()
        except ra.ConfigError as exc:
            log.error("website: settings not usable, keeping the last table: %s", exc)
            self.store.set_error(f"settings: {exc}")
            return
        self.minutes = settings.web_refresh_minutes
        configured = {w.symbol for w in settings.watches}
        full, _ = ra.with_top_coins(settings, self._ranking_meta(), fetch=self.fetch_top)
        watches: List[ra.Watch] = []
        seen = set()
        for watch in full.watches:
            if watch.symbol not in seen:
                seen.add(watch.symbol)
                watches.append(watch)
        self.limited.clear()
        self.quota.reset()
        if not self._quota_ok("before the pass"):
            self.store.set_error(f"Binance weight is high ({self.quota.last} of {self.quota.limit} a minute); "
                                 f"waiting {config.QUOTA_STOP_PAUSE_S} s")
            return
        started = time.monotonic()
        self.store.begin(len(watches), self.clock())
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="coin") as pool:
            fear_job = pool.submit(self._fear_greed)   # alternative.me, not Binance: runs alongside the candles
            changes = self._changes(pool, [w.symbol for w in watches if w.market == "spot"])
            jobs = [pool.submit(self._row, w, full, "override" if w.symbol in overridden
                                else "coin" if w.symbol in configured else "top", changes) for w in watches]
            finished = 0
            for job in as_completed(jobs):
                halt = self.stop_event.is_set() or self.limited.is_set()
                finished += 1
                if not halt and finished % config.QUOTA_CHECK_EVERY == 0:
                    halt = not self._quota_ok(f"after {finished} of {len(watches)} coins")
                if halt:
                    for pending in jobs:
                        pending.cancel()
                    if not self.stop_event.is_set():
                        self.store.set_error("Binance asked us to slow down; the table continues after a pause")
                    return
                row = job.result()
                if row is None:
                    self.store.fail()
                else:
                    self.store.put(row)
        self.store.finish(seen, fear_job.result(), self.clock())
        if self.cache_path is not None:
            try:
                save_json(self.cache_path, self.store.export())
            except OSError as exc:
                log.warning("website: could not save %s: %s", self.cache_path.name, exc)
        self.quota.check()  # one last reading: the minute's total right after the pass is its peak
        view = self.store.view()
        log.info("website: table refreshed in %.0f s, %d coins, %d failed, Binance weight peak %d of %d (%d%%)",
                 time.monotonic() - started, len(view["rows"]), view["failed"], self.quota.peak, self.quota.limit,
                 100 * self.quota.peak // self.quota.limit)

    def run(self) -> None:
        while not self.stop_event.is_set():
            started = self.clock()
            try:
                self.run_pass()
            except Exception:
                log.exception("website: refresh pass crashed")
                self.store.set_error("refresh crashed, see web.log")
            wait = max(config.MIN_PASS_GAP_S, started + self.minutes * 60 - self.clock(), self.extra_wait)
            self.extra_wait = 0.0
            self.wake.wait(wait)
            self.wake.clear()
