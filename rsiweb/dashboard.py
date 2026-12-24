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
    """One coin's row, from the same RSI, trend and level code the alerts use.
    `source` is "coin" (in config), "override" (has coin_overrides) or "top" (auto-added).
    None when no RSI could be computed at all (the coin then keeps its previous row)."""
    # The strategies read 30m / 1h / 1d whatever the coin's own timeframe is, so those are read too; the coin card
    # keeps showing only the usual timeframes (the coin's own, the leading RSI's and the trend's).
    frames, own = ra.snapshot_frames(watch, settings, fetch, sleep, extra=ra.V1_INTERVALS)
    if all(rsi is None for _, rsi, _ in frames):
        return None
    shown = set(ra.snapshot_intervals(watch, settings))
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

    v1 = ra.v1_scalping_read(settings, frames)
    strategies = {ra.V1_SCALPING: {
        "ok": v1.ok, "reason": v1.reason, "rsi1h": v1.rsi_1h, "rsi30m": v1.rsi_30m,
        "trend1h": v1.trend_1h, "trend1d": v1.trend_1d,
        "gain7d": ra.change_pct(candles, watch.interval, 7) if candles else None}}   # shown beside a signal, never a rule
    sha = ra.sha_status(watch, settings, fetch) if v1.ok else {}   # the Heiken Ashi status, only for a coin on the list
    move = ra.rsi_direction(watch, settings, fetch) if v1.ok else {}   # is the 1h RSI rising (needed for BUY)
    strategies[ra.V1_SCALPING].update({"ha1h": sha.get(ra.V1_MAIN), "ha30m": sha.get(ra.V1_FAST),
                                       "rsiRising": move.get("rising"), "rsiPrev1h": move.get("prev")})
    smc, smc_gain = ra.smc_status(watch, settings, fetch)   # SMC reads the coin's 1h candles (in the cycle's cache already)
    rsi_30m = _frame(frames, ra.V1_FAST)[0]
    strategies[ra.SMC] = {"ok": smc.ok, "reason": smc.reason, "rsi1h": smc.rsi, "rsi30m": rsi_30m, "prevRsi": smc.prev_rsi,
                          "prevLow": smc.prev_low, "low": smc.low, "prevAgo": smc.prev_ago, "gain7d": smc_gain,
                          "rising": smc.rising, "buy": ra.smc_is_buy(smc, rsi_30m)}
    ob = ra.order_block_status(watch, settings, fetch)   # Order Block reads the same 1h candles (in the cycle's cache already)
    strategies[ra.ORDER_BLOCK] = {"ok": ob.ok, "reason": ob.reason, "rsi1h": ob.rsi, "rsi30m": rsi_30m, "top": ob.top,
                                  "bottom": ob.bottom, "blockAgo": ob.block_ago, "touchAgo": ob.touch_ago, "movePct": ob.move_pct,
                                  "reclaim": ob.reclaim, "rising": ob.rising, "buy": ra.order_block_is_buy(ob, rsi_30m)}
    strategies[ra.PRICE_ACTION] = price_action_dict(ra.price_action_status(watch, settings, fetch))   # 4h read only when the 1h RSI is in its band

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
        **rsi_move(candles, watch.period),
        "trend": _frame(frames, settings.trend_interval)[1],
        "frames": [{"interval": iv, "rsi": r, "trend": t} for iv, r, t in frames if iv in shown],
        "strategies": strategies,
        "changes": moves,
        "inRange": in_range,
        "level": level,
        "updatedAt": now,
    }


def rsi_move(candles: Sequence[float], period: int) -> Dict[str, Any]:
    """{"rsiPrev": the previous candle's RSI, "rsiRising": latest above it (equal is not rising)} on the coin's own candles, which the
    row already has (no Binance call). Both None when unknown."""
    pair = ra.rsi_last_two(candles, period) if candles else None
    return {"rsiPrev": None if pair is None else pair[0], "rsiRising": None if pair is None else pair[1] > pair[0]}


def _zone_dict(zone: Optional[ra.Zone]) -> Optional[Dict[str, Any]]:
    return None if zone is None else {"bottom": zone.bottom, "top": zone.top, "kind": zone.kind, "ago": zone.ago}


def price_action_dict(pa: ra.PriceActionRead) -> Dict[str, Any]:
    """A Price Action verdict as the page reads it."""
    return {"ok": pa.ok, "reason": pa.reason, "status": pa.status, "rsi1h": pa.rsi, "band": list(pa.band) if pa.band else None,
            "trends": {iv: trend for iv, trend in pa.trends}, "zones": [{"interval": iv, "zone": _zone_dict(z)} for iv, z in pa.zones],
            "zone": _zone_dict(pa.zone), "spreadPct": pa.spread_pct, "aligned": pa.aligned, "adx": pa.adx,
            "consolidating": pa.consolidating, "resistance": _zone_dict(pa.resistance)}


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


def strategies_payload(rows: Sequence[Dict[str, Any]], settings: ra.Settings) -> List[Dict[str, Any]]:
    """The Strategies page: each strategy, its rules in words (with the current numbers) and the coins that follow
    the first four rules right now, BUY ones (the Heiken Ashi candle green on 1h and 30m too) first, then the biggest 7-day
    gain. The verdict is the one `compute_row` took from the alert's own rule function, so this page and the phone push
    can never disagree."""
    coins = []
    for row in rows:
        v1 = (row.get("strategies") or {}).get(ra.V1_SCALPING) or {}
        if v1.get("ok"):
            coins.append({"symbol": row["symbol"], "price": row.get("price"), "rsi1h": v1.get("rsi1h"),
                          "rsi30m": v1.get("rsi30m"), "trend1h": v1.get("trend1h"), "trend1d": v1.get("trend1d"),
                          "gain7d": v1.get("gain7d"), "pushes": (row.get("alerts") or {}).get("v1Scalping", 0),
                          "ha1h": v1.get("ha1h"), "ha30m": v1.get("ha30m"),
                          "haConfirmed": v1.get("ha1h") is True and v1.get("ha30m") is True,
                          "rsiRising": v1.get("rsiRising"), "rsiPrev1h": v1.get("rsiPrev1h"),
                          "updatedAt": row.get("updatedAt")})
    for coin in coins:   # BUY = all six conditions, READY = the four rules without a rising 1h RSI and a green candle on both timeframes
        coin["status"] = "buy" if coin["haConfirmed"] and coin["rsiRising"] is True else "ready"
    coins.sort(key=lambda c: (c["status"] != "buy", c["gain7d"] is None, -(c["gain7d"] or 0), c["symbol"]))   # BUY first
    ema = settings.trend_ema
    return [{
        "id": ra.V1_SCALPING, "name": "V1 Scalping",

        "rules": [f"{ra.V1_MAIN} trend is up (price above EMA {ema})",
                  f"{ra.V1_HIGHER} trend is up (price above EMA {ema})",
                  f"{ra.V1_MAIN} RSI is between {settings.v1_scalping_rsi_low:g} and {settings.v1_scalping_rsi_high:g}",
                  f"{ra.V1_FAST} RSI is above the {ra.V1_MAIN} RSI",
                  f"Smoothed Heiken Ashi candle is green on {ra.V1_MAIN} and {ra.V1_FAST}",
                  f"{ra.V1_MAIN} RSI is rising (above the previous {ra.V1_MAIN} candle's RSI)"],
        "note": "A coin that follows rules 1 to 4 is READY. When rules 5 and 6 hold too it is a BUY.",
        "push": {"strategies": settings.strategies_enabled, "strategy": settings.v1_scalping_enabled,
                 "on": settings.v1_scalping_push},
        "limit": settings.max_alerts_per_entry,
        "coins": coins,
    }, smc_strategy(rows, settings), order_block_strategy(rows, settings), price_action_strategy(rows, settings)]


def smc_strategy(rows: Sequence[Dict[str, Any]], settings: ra.Settings) -> Dict[str, Any]:
    """The SMC entry of the Strategies page: the coins whose 1h RSI is in the band and whose latest 1h candle makes a real lower low
    than the previous swing low while the RSI is higher than it was there (READY), BUY ones (the RSI also rising on that candle, and
    the 30m RSI above the 1h RSI) first, then the lowest 1h RSI."""
    coins = []
    for row in rows:
        smc = (row.get("strategies") or {}).get(ra.SMC) or {}
        if smc.get("ok"):
            coins.append({"symbol": row["symbol"], "price": row.get("price"), "rsi1h": smc.get("rsi1h"),
                          "rsi30m": smc.get("rsi30m"), "status": "buy" if smc.get("buy") else "ready",
                          "prevRsi": smc.get("prevRsi"), "prevLow": smc.get("prevLow"), "low": smc.get("low"),
                          "prevAgo": smc.get("prevAgo"), "gain7d": smc.get("gain7d"), "rising": bool(smc.get("rising")),
                          "pushes": (row.get("alerts") or {}).get("smc", 0), "updatedAt": row.get("updatedAt")})
    coins.sort(key=lambda c: (c["status"] != "buy", c["rsi1h"] is None, c["rsi1h"] or 0, c["symbol"]))   # BUY first
    return {
        "id": ra.SMC, "name": "SMC",
        "rules": [f"{ra.SMC_INTERVAL} RSI is between {settings.smc_rsi_low:g} and {settings.smc_rsi_high:g}",
                  f"Price makes a real lower low (at least {settings.smc_min_drop_pct:g}% under the lowest low since the previous swing low)",
                  "RSI is higher than at that previous low (price down, RSI up)",
                  "RSI is rising on this candle (for BUY)",
                  f"{ra.V1_FAST} RSI is above the {ra.SMC_INTERVAL} RSI (for BUY)"],
        "note": ("A coin that follows rules 1 to 3 is READY. When rules 4 and 5 hold too it is a BUY. A signal shows on the candle "
                 "that makes the lower low, not 5 candles later, so it is early: price can still fall further. "
                 "It follows your \"closed candles only\" setting."),
        "push": {"strategies": settings.strategies_enabled, "strategy": settings.smc_enabled, "on": settings.smc_push},
        "limit": settings.max_alerts_per_entry,
        "coins": coins,
    }


def order_block_strategy(rows: Sequence[Dict[str, Any]], settings: ra.Settings) -> Dict[str, Any]:
    """The Order Block entry of the Strategies page: the coins whose price is back in a fresh strong 1h bullish order block (READY), BUY
    ones (this candle the green confirmation in the zone, the RSI rising, the 30m RSI above the 1h RSI) first, then the latest retest."""
    coins = []
    for row in rows:
        ob = (row.get("strategies") or {}).get(ra.ORDER_BLOCK) or {}
        if ob.get("ok"):
            coins.append({"symbol": row["symbol"], "price": row.get("price"), "rsi1h": ob.get("rsi1h"), "rsi30m": ob.get("rsi30m"),
                          "status": "buy" if ob.get("buy") else "ready", "top": ob.get("top"), "bottom": ob.get("bottom"),
                          "blockAgo": ob.get("blockAgo"), "touchAgo": ob.get("touchAgo"), "movePct": ob.get("movePct"),
                          "reclaim": bool(ob.get("reclaim")), "rising": bool(ob.get("rising")),
                          "pushes": (row.get("alerts") or {}).get("orderBlock", 0), "updatedAt": row.get("updatedAt")})
    coins.sort(key=lambda c: (c["status"] != "buy", c["touchAgo"] is None, c["touchAgo"] or 0, c["symbol"]))   # BUY first
    gap = " and left a gap (a candle whose low is above the high two candles before it)" if settings.ob_need_gap else ""
    return {
        "id": ra.ORDER_BLOCK, "name": "Order Block",
        "rules": [f"A {ra.OB_INTERVAL} candle closed above the last swing high (a break of structure)",
                  f"The block is the last red candle before that move; its zone is that candle's body (only the top part, one average body, "
                  f"when the body is more than {ra.OB_BIG_BODY:g}x the average of the {ra.OB_AVG_BODY} candles before it)",
                  f"Strong block: the break closed at least {settings.ob_min_move_pct:g}% above the zone{gap}",
                  f"Price is back in the zone for the first time (listed for {ra.OB_CONFIRM_MAX} candles after that touch) and no candle "
                  "has closed under it",
                  "This candle trades in the zone, is green and closes at or above the zone bottom (for BUY)",
                  f"{ra.OB_INTERVAL} RSI is rising on this candle (for BUY)",
                  f"{ra.V1_FAST} RSI is above the {ra.OB_INTERVAL} RSI (for BUY)"],
        "note": ("A coin that follows rules 1 to 4 is READY. When rules 5 to 7 hold too it is a BUY. The stop is a low under the zone. "
                 f"A block is used once, and expires when price has not come back within {ra.OB_MAX_AGE} candles. "
                 "It follows your \"closed candles only\" setting."),
        "push": {"strategies": settings.strategies_enabled, "strategy": settings.order_block_enabled,
                 "on": settings.order_block_push},
        "limit": settings.max_alerts_per_entry,
        "coins": coins,
    }


def price_action_strategy(rows: Sequence[Dict[str, Any]], settings: ra.Settings) -> Dict[str, Any]:
    """The Price Action entry of the Strategies page: the coins at a 1d support refined on 4h and 1h with the 1h RSI in its band,
    STRONG BUY first, then BUY, then READY, then the lowest 1h RSI."""
    coins = []
    for row in rows:
        pa = (row.get("strategies") or {}).get(ra.PRICE_ACTION) or {}
        if pa.get("ok"):
            coins.append({"symbol": row["symbol"], "price": row.get("price"), "status": pa.get("status") or "ready",
                          **{key: pa.get(key) for key in ("rsi1h", "band", "trends", "zones", "zone", "spreadPct", "aligned", "adx",
                                                          "consolidating", "resistance")},
                          "pushes": (row.get("alerts") or {}).get("priceAction", 0), "updatedAt": row.get("updatedAt")})
    coins.sort(key=lambda c: (ra.PA_STATUS_RANK.get(c["status"], 3), c["rsi1h"] is None, c["rsi1h"] or 0, c["symbol"]))
    return {
        "id": ra.PRICE_ACTION, "name": "Price Action",
        "rules": [f"1h RSI is between {settings.pa_rsi_low:g} and {settings.pa_rsi_high:g} (between {settings.pa_down_rsi_low:g} and "
                  f"{settings.pa_down_rsi_high:g} when the 1h trend is down)",
                  "1d support: the nearest unbroken bullish engulfing candle under price (else the nearest swing low)",
                  "Refined on 4h, then on 1h: the support of that timeframe closest to the one above it",
                  f"Price is at that support (the 1h low at most {ra.PA_NEAR_PCT:g}% above it)",
                  f"The 1d, 4h and 1h support lows line up within {settings.pa_align_pct:g}% (for BUY)",
                  f"The market is consolidating: 4h ADX under {settings.pa_adx_max:g} (for STRONG BUY)"],
        "note": ("Rules 1 to 4 make a coin READY, rule 5 makes it a BUY, rule 6 a STRONG BUY. The trends of 1d, 4h and 1h are shown; "
                 "only the 1h one counts (it picks the RSI band). Liquidation is not checked: each card has a link to the liquidation "
                 "map. The stop is a low under the support. It follows your \"closed candles only\" setting."),
        "push": {"strategies": settings.strategies_enabled, "strategy": settings.price_action_enabled,
                 "on": settings.price_action_push},
        "limit": settings.max_alerts_per_entry,
        "coins": coins,
    }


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
                "v1Scalping": ra.alerts_sent(data.get(ra.v1_scalping_state_key(watch, settings), {})),
                "smc": ra.alerts_sent(data.get(ra.smc_state_key(watch, settings), {})),
                "orderBlock": ra.alerts_sent(data.get(ra.order_block_state_key(watch, settings), {})),
                "priceAction": ra.alerts_sent(data.get(ra.price_action_state_key(watch, settings), {}))}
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
                     "levelAlert": settings.level_enabled,
                     "level": settings.rsi_level, "tolerance": settings.rsi_level_tolerance,
                     "trendInterval": settings.trend_interval, "trendEma": settings.trend_ema,
                     "leadingInterval": settings.leading_rsi_interval})
    return {"meta": meta, "fearGreed": view["fearGreed"], "rows": rows,
            "strategies": strategies_payload(rows, settings) if settings is not None else []}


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
