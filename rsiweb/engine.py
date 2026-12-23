"""The one run behind both the phone alerts and the website.

Every `web.refresh_minutes` the Engine does one cycle:
  1. reads the settings (config.json + config.web.json) and the top-coin ranking
  2. reads every coin's candles IN PARALLEL into one CandleCache (rate-gated, quota-guarded) and builds each coin's table row
  3. runs the alerts (rsi_alert.run_once: range / level / strategy pushes, trend list, Fear & Greed, state.json) on that
     SAME cache, so no second network read and no chance of a different answer
So what the page shows is exactly what the alerts decided on, from the same candles at the same moment."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import rsi_alert as ra

from . import config
from .dashboard import DashboardStore, RateGate, compute_row, fear_greed_dict, save_json
from .quota import OK, SLOW, STOP, QuotaGuard

log = ra.log

LOCK_WAIT_S = 20   # a manual `python3 rsi_alert.py` holds the run lock for a few seconds at most


class CandleCache:
    """Candles read once per cycle and shared by the table and the alerts. A failed read is remembered too, so nothing
    retries it later on the network (the alerts then count that coin as failed, like before)."""

    def __init__(self, fetch: Callable[[ra.Watch, bool], List[float]]) -> None:
        self._fetch = fetch
        self._lock = threading.Lock()
        self._items: Dict[Tuple[str, str, str], Any] = {}

    def fetch(self, watch: ra.Watch, closed_only: bool) -> List[float]:
        key = (watch.market, watch.symbol, watch.interval)
        with self._lock:
            hit = self._items.get(key)
        if hit is None:
            try:
                hit = self._fetch(watch, closed_only)
            except ra.FetchError as exc:
                hit = exc
            with self._lock:
                self._items[key] = hit
        if isinstance(hit, Exception):
            raise hit
        return hit

    def __len__(self) -> int:
        return len(self._items)


class RecordingNotifier:
    """Stands in for the Bark notifier in a dry run: remembers what would have been pushed."""

    def __init__(self) -> None:
        self.sent: List[Tuple[str, str]] = []

    def send(self, title: str, text: str, short: Optional[str] = None, level: str = "", group: str = "") -> None:
        self.sent.append((title, text))


def default_notifier(settings: ra.Settings) -> ra.Notifier:
    return ra.Notifier.from_settings(settings, ra.load_env())


class Engine(threading.Thread):
    def __init__(self, store: DashboardStore, load_settings: Callable[[], Tuple[ra.Settings, frozenset]],
                 stop: threading.Event, wake: threading.Event,
                 fetch: Callable[[ra.Watch, bool], List[float]] = ra.fetch_closes,
                 fetch_changes: Optional[Callable[[Sequence[str], str], Dict[str, float]]] = None,
                 fetch_fear_greed: Callable[[], ra.FearGreed] = ra.fetch_fear_greed,
                 fetch_top: Callable[[], List[str]] = ra.fetch_top_coins,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 cache_path: Optional[Path] = config.CACHE_PATH, workers: int = config.REFRESH_WORKERS,
                 request_gap_s: float = config.REFRESH_REQUEST_GAP_S, quota: Optional[QuotaGuard] = None,
                 make_notifier: Callable[[ra.Settings], Any] = default_notifier,
                 state_path: Path = config.STATE_PATH, lock_path: Optional[Path] = None,
                 run_alerts: bool = True, dry: bool = False) -> None:
        super().__init__(name="engine", daemon=True)
        self.store, self.load_settings = store, load_settings
        self.stop_event, self.wake = stop, wake
        self.fetch, self.fetch_changes = fetch, fetch_changes
        self.fetch_fear_greed, self.fetch_top = fetch_fear_greed, fetch_top
        self.sleep, self.clock, self.cache_path = sleep, clock, cache_path
        self.workers = max(1, workers)
        self.gate = RateGate(request_gap_s, sleep=sleep, budget=config.REFRESH_WEIGHT_BUDGET)
        self.quota = quota if quota is not None else QuotaGuard()
        self.make_notifier, self.state_path, self.lock_path = make_notifier, state_path, lock_path
        self.run_alerts, self.dry = run_alerts, dry
        self.limited = threading.Event()   # Binance said 429 / 418: the cycle is being wound down
        self.extra_wait = 0.0              # seconds the loop must still wait after a cycle that backed off
        self.minutes = 5
        self.last_pushes: List[Tuple[str, str]] = []   # a dry run's would-be pushes (for --once --dry)
        self.alert_problem: Optional[str] = None       # why the alerts could not run this cycle (shown on the page)
        self.cache: Optional[CandleCache] = None

    # ----- reading the candles

    def _fetch(self, watch: ra.Watch, closed_only: bool) -> List[float]:
        """The network read, plus: the first HTTP 429 / 418 from Binance stops everyone, not just this worker."""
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
        """Looks at Binance's used-weight meter: pauses the workers when it is high, False when the cycle must stop."""
        verdict, used = self.quota.check()
        if verdict == STOP:
            log.error("website: Binance weight %s of %d used (%s); ending this cycle, waiting %d s", used,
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
            return self.fetch_changes(batch, window)  # type: ignore[misc]
        except ra.FetchError as exc:
            log.warning("%s price change from the ticker unavailable for %d coins, using candles: %s", window, len(batch), exc)
        except Exception:
            log.exception("website: %s ticker call failed", window)
        return {}

    def _changes(self, pool: ThreadPoolExecutor, symbols: Sequence[str]) -> Dict[str, Dict[str, float]]:
        """{window: {symbol: %}} from the Binance ticker, only when one was given (the table normally uses candles)."""
        out: Dict[str, Dict[str, float]] = {}
        if self.fetch_changes is None or not symbols:
            return out
        batches = [symbols[i:i + ra.TICKER_MAX_SYMBOLS] for i in range(0, len(symbols), ra.TICKER_MAX_SYMBOLS)]
        jobs = {pool.submit(self._ticker, batch, label): label
                for label, _ in ra.SNAPSHOT_CHANGE_WINDOWS for batch in batches}
        for job in as_completed(jobs):
            got = job.result()
            if got:
                out.setdefault(jobs[job], {}).update(got)
        return out

    def _row(self, cache: CandleCache, watch: ra.Watch, settings: ra.Settings, source: str,
             changes: Dict[str, Dict[str, float]]) -> Optional[Dict[str, Any]]:
        """One coin on a worker thread: its candles go into the cache, then its table row is built. A failure is logged
        and means None, never an exception."""
        try:
            return compute_row(watch, settings, source, cache.fetch, self._paced, changes, self.clock())
        except Exception:  # one coin must never stop the cycle
            log.exception("website: %s failed", watch.symbol)
            return None

    # ----- the alerts

    def _alerts(self, plan: ra.RunPlan, cache: CandleCache) -> int:
        """The phone alerts on the cycle's cache. Returns the number of failures; -1 when they could not run."""
        settings = plan.settings
        if self.dry:
            notifier: Any = RecordingNotifier()
        else:
            try:
                notifier = self.make_notifier(settings)
            except ra.ConfigError as exc:
                if not settings.paused:
                    log.error("website: alerts not run, notifications not ready: %s", exc)
                    self.alert_problem = f"Alerts not run: {exc}"
                    return -1
                notifier = None  # paused: nothing is sent anyway
        failures = ra.run_once(plan, notifier, fetch=cache.fetch, sleep=lambda _s: None,
                               state_path=self.state_path, save=not self.dry)
        if self.dry:
            self.last_pushes = list(notifier.sent)
        return failures

    # ----- one cycle

    def run_cycle(self) -> None:
        """Read everything, alert, build the table. Never raises for a bad coin or a failed push."""
        try:
            settings, overridden = self.load_settings()
        except ra.ConfigError as exc:
            log.error("website: settings not usable, keeping the last table: %s", exc)
            self.store.set_error(f"settings: {exc}")
            return
        self.minutes = settings.web_refresh_minutes
        with ra.engine_lock(self.lock_path, wait_s=LOCK_WAIT_S) as got:
            if not got:
                log.warning("website: another run holds the lock; skipping this cycle")
                self.extra_wait = max(self.extra_wait, 5.0)
                return
            self._cycle(settings, overridden)

    def _cycle(self, settings: ra.Settings, overridden: frozenset) -> None:
        configured = {w.symbol for w in settings.watches}
        plan = ra.prepare_run(settings, self.state_path, fetch_top=self.fetch_top)
        watches: List[ra.Watch] = []
        seen = set()
        for watch in plan.settings.watches:
            if watch.symbol not in seen:
                seen.add(watch.symbol)
                watches.append(watch)
        self.limited.clear()
        self.quota.reset()
        if not self._quota_ok("before the cycle"):
            self.store.set_error(f"Binance weight is high ({self.quota.last} of {self.quota.limit} a minute); "
                                 f"waiting {config.QUOTA_STOP_PAUSE_S} s")
            return
        started = time.monotonic()
        cache = CandleCache(self._fetch)
        self.cache = cache
        self.store.begin(len(watches), self.clock())
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="coin") as pool:
            fear_job = pool.submit(self._fear_greed)   # alternative.me, not Binance: runs alongside the candles
            changes = self._changes(pool, [w.symbol for w in watches if w.market == "spot"])
            jobs = [pool.submit(self._row, cache, w, plan.settings, "override" if w.symbol in overridden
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
                        self.store.set_error("Binance asked us to slow down; the next cycle continues after a pause")
                    return   # half-read candles: no alerts this time, the old state stays as it was
                row = job.result()
                if row is None:
                    self.store.fail()
                else:
                    self.store.put(row)
        self.alert_problem = None
        alert_failures = self._alerts(plan, cache) if self.run_alerts else 0
        took = time.monotonic() - started
        self.store.finish(seen, fear_job.result(), self.clock(), took)
        if self.alert_problem:
            self.store.set_error(self.alert_problem)   # after finish(), which clears errors of the previous cycle
        if self.cache_path is not None:
            try:
                save_json(self.cache_path, self.store.export())
            except OSError as exc:
                log.warning("website: could not save %s: %s", self.cache_path.name, exc)
        self.quota.check()  # one last reading: the minute's total right after the cycle is its peak
        view = self.store.view()
        log.info("website: cycle done in %.0f s, %d coins, %d failed, alerts %s, Binance weight peak %d of %d (%d%%)",
                 took, len(view["rows"]), view["failed"],
                 "off" if not self.run_alerts else "not run" if alert_failures < 0 else
                 "dry" if self.dry else f"checked ({alert_failures} failed)",
                 self.quota.peak, self.quota.limit, 100 * self.quota.peak // self.quota.limit)

    def run(self) -> None:
        while not self.stop_event.is_set():
            started = self.clock()
            try:
                self.run_cycle()
            except Exception:
                log.exception("website: cycle crashed")
                self.store.set_error("the run crashed, see logs/web.log")
            wait = max(config.MIN_PASS_GAP_S, started + self.minutes * 60 - self.clock(), self.extra_wait)
            self.extra_wait = 0.0
            self.wake.wait(wait)
            self.wake.clear()
