#!/usr/bin/env python3
"""Binance RSI alerts: RSI range, RSI level (uptrend coins only), the V1 Scalping, SMC, Order Block and Price
Action strategies, a twice-daily uptrend list and a scheduled crypto Fear & Greed Index push.

Runs ONE check per invocation; launchd schedules it (see install.sh: ./install.sh 5s|2m|1h|1d).
Standard library only, Python 3.9+.

Usage:
    python3 rsi_alert.py                 # normal check (used by launchd)
    python3 rsi_alert.py --dry-run       # print RSI values, send nothing, save nothing
    python3 rsi_alert.py --test-notify   # send a test notification
    python3 rsi_alert.py --trend-now     # send the uptrend list right now (for testing)
    python3 rsi_alert.py --no-daily      # RSI check only (GitHub Actions sends the scheduled pushes separately)
    python3 rsi_alert.py --fear-greed-now   # send the Fear & Greed Index push right now
    python3 rsi_alert.py --fear-greed-due   # send it if one of fear_greed.times is in this hour (GitHub, hourly)
    python3 rsi_alert.py --snapshot-now  # Fear & Greed + every coin's 30m/1h/4h RSI, trend, changes now
    python3 rsi_alert.py --listen        # wait for "notify" from the iPhone (ntfy topic; trigger.sh runs it)
    python3 rsi_alert.py --trigger-url   # print the ntfy URL the iPhone Shortcut posts "notify" to
    python3 rsi_alert.py --new-ntfy-topic  # generate a private ntfy topic name
    python3 rsi_alert.py --get-chat-id   # print Telegram chat ids that messaged your bot
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import gzip
import http.client
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
OVERLAY_NAME = "config.web.json"  # written by the website: its values win over config.json (same sections)
STATE_PATH = BASE_DIR / "state.json"
ENV_PATH = BASE_DIR / ".env"
LOG_DIR = BASE_DIR / "logs"           # every log of this tool lives here (gitignored)
LOG_PATH = LOG_DIR / "rsi_alert.log"
LOCK_PATH = BASE_DIR / ".engine.lock"  # held for the length of one run: only one program checks and pushes at a time

KLINE_ENDPOINTS: Dict[str, Tuple[str, ...]] = {
    "spot": (
        "https://api.binance.com/api/v3/klines",
        "https://data-api.binance.vision/api/v3/klines",  # public-data mirror, fallback
    ),
    "futures": ("https://fapi.binance.com/fapi/v1/klines",),  # USD-M perpetuals
}
VALID_INTERVALS = frozenset(
    {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"}
)
KLINE_LIMIT = 1000  # enough history for Wilder smoothing to converge to TradingView's value
HTTP_TIMEOUT_S = 15
MAX_ATTEMPTS = 3
MAX_BACKOFF_S = 30
REQUEST_GAP_S = 0.25
WEB_PORT_MIN, WEB_PORT_MAX = 1024, 65535  # web.port: unprivileged ports only
MAX_ALERTS_PER_ENTRY = 100  # other.alerts_per_entry upper bound (0 = no limit)
TOP_COINS_MAX = 500         # top_coins.total upper bound; also how many ranked pairs are kept (Binance has about 390 that qualify)
USER_AGENT = "rsi-alert/1.0"

# Crypto Fear & Greed Index (alternative.me, free, no key). Newest first; 8 days = today, yesterday, a week ago.
FEAR_GREED_URL = "https://api.alternative.me/fng/?limit=8"
PKT = timezone(timedelta(hours=5), "PKT")  # Pakistan time (no daylight saving): fear_greed.times use it

# RSI swing lows (the SMC strategy compares the latest candle with the previous one): the defaults of TradingView's
# built-in "RSI Divergence Indicator".
SWING_LEFT = 5        # an RSI swing low is lower than this many candles before it...
SWING_RIGHT = 5       # ...and this many candles after it
SWING_RANGE_MAX = 60  # the previous swing low is at most this many candles back

EXIT_OK = 0
EXIT_PARTIAL_FAILURE = 1
EXIT_CONFIG_ERROR = 2

log = logging.getLogger("rsi_alert")


class ConfigError(ValueError):
    """Invalid config.json or .env."""


class FetchError(RuntimeError):
    """Network or API failure."""


class NotifyError(RuntimeError):
    """Notification could not be delivered."""


# --------------------------------------------------------------------------- config


@dataclass(frozen=True)
class Watch:
    symbol: str
    market: str
    interval: str
    low: float
    high: float
    period: int = 14

    @property
    def key(self) -> str:
        return f"{self.market}:{self.symbol}:{self.interval}:p{self.period}:{self.low:g}-{self.high:g}"

    @property
    def label(self) -> str:
        return f"{self.symbol} ({self.market} {self.interval})"


@dataclass(frozen=True)
class Settings:
    watches: Tuple[Watch, ...]
    use_closed_candle: bool
    repeat_alerts: bool
    notify_bark: bool
    notify_ntfy: bool
    notify_telegram: bool
    notify_macos: bool
    trend_interval: str = "4h"
    trend_ema: int = 200
    daily_trend_enabled: bool = False
    daily_trend_times: Tuple[Tuple[int, int], ...] = ((0, 0), (12, 0))
    level_enabled: bool = False
    rsi_level: float = 30.0
    rsi_level_tolerance: float = 0.5
    range_enabled: bool = True
    leading_rsi_interval: str = "30m"  # second, faster RSI shown in every push
    rsi_level_min_gain_7d: float = 10.0  # level push needs a 7-day price change above this (%)
    fear_greed_enabled: bool = False
    fear_greed_times: Tuple[Tuple[int, int], ...] = ((23, 0),)  # Pakistan time
    fear_greed_every_days: int = 1  # 1 = every day ... 7 = once a week
    fear_greed_start: date = date(2026, 1, 1)  # first day; every_days counts from here
    alerts_per_entry: int = 3  # pushes per coin while a condition holds (0 = no limit); once mode = 1
    top_coins_enabled: bool = False  # add the most traded Binance USDT pairs up to top_coins_total
    top_coins_total: int = 100       # coins checked in all, the configured ones included
    top_coins_exclude: frozenset = frozenset()  # symbols never auto-added
    top_coin_template: Optional[Watch] = None   # rsi defaults for an auto-added coin (symbol replaced)
    top_coin_overrides: Tuple[Watch, ...] = ()  # coin_overrides for coins that are not in `coins`
    paused: bool = False             # alerts.paused: keep checking and tracking, send nothing
    web_port: int = 8765             # website (webapp.py) listens on 127.0.0.1:<port>
    web_refresh_minutes: int = 5     # how often the website recomputes its coin table
    strategies_enabled: bool = False   # alerts.strategies: master switch for the strategy pushes
    v1_scalping_enabled: bool = False  # alerts.v1_scalping: the V1 Scalping push (also needs strategies_enabled)
    v1_scalping_rsi_low: float = 50.0  # V1 Scalping: the 1h RSI must be inside [low, high] ...
    v1_scalping_rsi_high: float = 55.0
    smc_enabled: bool = False          # alerts.smc: the SMC push (also needs strategies_enabled)
    smc_rsi_low: float = 30.0          # SMC: the 1h RSI must be inside [low, high]
    smc_rsi_high: float = 40.0
    smc_min_drop_pct: float = 0.3      # SMC: the new low must undercut the lowest low since the previous swing by this many %
    order_block_enabled: bool = False  # alerts.order_block: the Order Block push (also needs strategies_enabled)
    ob_min_move_pct: float = 2.0       # Order Block: the move that broke structure must be at least this many % above the zone
    ob_need_gap: bool = True           # Order Block: ... and must have left a gap (a fair value gap)
    price_action_enabled: bool = False  # alerts.price_action: the Price Action push (also needs strategies_enabled)
    pa_rsi_low: float = 23.0           # Price Action: the 1h RSI band ...
    pa_rsi_high: float = 31.0
    pa_down_rsi_low: float = 14.0      # ... and the band when the 1h trend is down
    pa_down_rsi_high: float = 25.0
    pa_align_pct: float = 1.0          # Price Action: the 1d / 4h / 1h support lows "line up" when they are within this % of price
    pa_adx_max: float = 20.0           # Price Action: 4h ADX(14) under this = consolidation (sideways)

    @property
    def price_action_push(self) -> bool:
        """True when the Price Action push is on: the Strategy notifications switch AND its Price Action sub-switch."""
        return self.strategies_enabled and self.price_action_enabled

    @property
    def order_block_push(self) -> bool:
        """True when the Order Block push is on: the Strategy notifications switch AND its Order Block sub-switch."""
        return self.strategies_enabled and self.order_block_enabled

    @property
    def smc_push(self) -> bool:
        """True when the SMC push is on: the Strategy notifications switch AND its SMC sub-switch."""
        return self.strategies_enabled and self.smc_enabled

    @property
    def v1_scalping_push(self) -> bool:
        """True when the V1 Scalping push is on: the Strategy notifications switch AND its V1 Scalping sub-switch."""
        return self.strategies_enabled and self.v1_scalping_enabled

    @property
    def max_alerts_per_entry(self) -> int:
        """Pushes per coin and alert type until the condition ends: 1 in once mode, else alerts_per_entry."""
        return self.alerts_per_entry if self.repeat_alerts else 1


def _parse_watch(raw: Dict[str, Any], where: str) -> Watch:
    symbol = str(raw.get("symbol", "")).strip().upper()
    if not symbol.isalnum():
        raise ConfigError(f"{where}: symbol must look like BTCUSDT (got {raw.get('symbol')!r})")

    market = str(raw.get("market", "spot")).strip().lower()
    if market not in KLINE_ENDPOINTS:
        raise ConfigError(f"{where}: market must be one of {sorted(KLINE_ENDPOINTS)} (got {market!r})")

    interval = str(raw.get("interval", "")).strip()
    if interval not in VALID_INTERVALS:
        raise ConfigError(f"{where}: interval must be one of {sorted(VALID_INTERVALS)} (got {interval!r})")

    try:
        low = float(raw["rsi_low"])
        high = float(raw["rsi_high"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: needs numeric rsi_low and rsi_high") from exc
    if not 0 <= low < high <= 100:
        raise ConfigError(f"{where}: needs 0 <= rsi_low < rsi_high <= 100 (got {low:g}, {high:g})")

    period = raw.get("period", 14)
    if isinstance(period, bool) or not isinstance(period, int) or not 2 <= period <= 200:
        raise ConfigError(f"{where}: period must be an integer 2..200 (got {period!r})")

    return Watch(symbol=symbol, market=market, interval=interval, low=low, high=high, period=period)


_DEFAULT_KEYS = ("market", "interval", "rsi_low", "rsi_high", "period")
_OVERRIDE_KEYS = frozenset(_DEFAULT_KEYS)


def _get_bool(data: Dict[str, Any], key: str, default: bool, label: Optional[str] = None) -> bool:
    """Strict: "false" as a string must not silently become True. `label` is the name shown in errors."""
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{label or key} must be true or false without quotes (got {value!r})")
    return value


_TIME_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def _parse_time(value: Any, key: str) -> Tuple[int, int]:
    match = _TIME_RE.fullmatch(str(value).strip())
    if not match:
        raise ConfigError(f'{key} must be 24-hour "HH:MM", e.g. "12:00" for noon (got {value!r})')
    return int(match.group(1)), int(match.group(2))


def _parse_time_list(raw: Any, label: str) -> Tuple[Tuple[int, int], ...]:
    """A non-empty list of "HH:MM" -> sorted unique (hour, minute) pairs."""
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f'{label} must be a non-empty list, e.g. ["00:00", "12:00"]')
    return tuple(sorted({_parse_time(item, label) for item in raw}))


def _parse_times(data: Dict[str, Any], label: str = "daily_trend_times") -> Tuple[Tuple[int, int], ...]:
    """`daily_trend_times` is a list of "HH:MM". The old single `daily_trend_time` is still accepted."""
    if "daily_trend_times" in data:
        return _parse_time_list(data["daily_trend_times"], label)
    if "daily_trend_time" in data:
        return (_parse_time(data["daily_trend_time"], "daily_trend_time"),)
    return ((0, 0), (12, 0))


def _get_every_days(data: Dict[str, Any], label: str) -> int:
    value = data.get("fear_greed_every_days", 1)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 7:
        raise ConfigError(f"{label} must be a whole number of days 1..7 (1 = daily, 7 = weekly) (got {value!r})")
    return value


def _get_date(data: Dict[str, Any], key: str, default: date, label: str) -> date:
    if key not in data:
        return default
    try:
        return datetime.strptime(str(data[key]).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ConfigError(f'{label} must be a date "YYYY-MM-DD", e.g. "2026-12-20" (got {data[key]!r})') from None


def _get_number(data: Dict[str, Any], key: str, default: float, low: float, high: float,
                low_inclusive: bool = True, label: Optional[str] = None) -> float:
    name = label or key
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number (got {value!r})")
    if not (low <= value if low_inclusive else low < value) or value > high:
        bounds = f"{low:g} <= {name} <= {high:g}" if low_inclusive else f"{low:g} < {name} <= {high:g}"
        raise ConfigError(f"{name} must satisfy {bounds} (got {value!r})")
    return float(value)


def _get_int(data: Dict[str, Any], key: str, default: int, low: int, high: int, label: str) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{label} must be a whole number {low}..{high} (got {value!r})")
    return value


def _get_interval(data: Dict[str, Any], key: str, default: str, label: str) -> str:
    interval = str(data.get(key, default)).strip()
    if interval not in VALID_INTERVALS:
        raise ConfigError(f"{label} must be one of {sorted(VALID_INTERVALS)} (got {interval!r})")
    return interval


def strip_json_comments(text: str) -> str:
    """Removes // comments (to the end of the line) outside strings, so config.json can be commented
    (VS Code calls this "JSON with Comments"). Newlines are kept, so JSON error line numbers still match."""
    out: List[str] = []
    i, n, in_string = 0, len(text), False
    while i < n:
        char = text[i]
        if in_string:
            out.append(char)
            if char == "\\" and i + 1 < n:  # keep the escaped character, e.g. \"
                out.append(text[i + 1])
                i += 2
                continue
            if char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        else:
            out.append(char)
        i += 1
    return "".join(out)


# config.json sections -> the flat keys the rest of the code reads. A flat key at the top level (the old
# layout) still works; setting the same thing in both places is an error.
CONFIG_SECTIONS: Dict[str, Dict[str, str]] = {
    "alerts": {"range": "range_alert", "level": "level_alert",
               "daily_trend_list": "daily_trend_alert", "fear_greed": "fear_greed_alert", "notify": "notify",
               "paused": "notifications_paused", "strategies": "strategies_alert", "v1_scalping": "v1_scalping_alert",
               "smc": "smc_alert", "order_block": "order_block_alert", "price_action": "price_action_alert"},
    "rsi": {"market": "market", "interval": "interval", "period": "period"},
    "rsi_range": {"rsi_low": "rsi_low", "rsi_high": "rsi_high"},
    "rsi_level": {"level": "rsi_level", "tolerance": "rsi_level_tolerance", "min_gain_7d": "rsi_level_min_gain_7d"},
    "leading_rsi": {"interval": "leading_rsi_interval"},
    "v1_scalping": {"rsi_low": "v1_scalping_rsi_low", "rsi_high": "v1_scalping_rsi_high"},
    "smc": {"rsi_low": "smc_rsi_low", "rsi_high": "smc_rsi_high", "min_drop_pct": "smc_min_drop_pct"},
    "order_block": {"min_move_pct": "order_block_min_move_pct", "need_gap": "order_block_need_gap"},
    "price_action": {"rsi_low": "price_action_rsi_low", "rsi_high": "price_action_rsi_high",
                     "down_rsi_low": "price_action_down_rsi_low", "down_rsi_high": "price_action_down_rsi_high",
                     "align_pct": "price_action_align_pct", "adx_max": "price_action_adx_max"},
    "trend": {"interval": "trend_interval", "ema": "trend_ema", "daily_list_times": "daily_trend_times"},
    "fear_greed": {"times": "fear_greed_times", "every_days": "fear_greed_every_days",
                   "start_date": "fear_greed_start_date"},
    "top_coins": {"enabled": "top_coins_enabled", "total": "top_coins_total", "exclude": "top_coins_exclude"},
    "other": {"alert_once_per_entry": "alert_once_per_entry", "alerts_per_entry": "alerts_per_entry",
              "use_closed_candle": "use_closed_candle"},
    "web": {"port": "web_port", "refresh_minutes": "web_refresh_minutes"},
}


# Settings that no longer exist. An old config.json / config.web.json that still has one loads fine: the key is ignored.
REMOVED_SETTINGS: Dict[str, frozenset] = {"alerts": frozenset({"divergence"})}  # (a top-level "divergence" section is ignored too)


def flatten_config(data: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Returns (flat settings, {flat key: name to show in errors, e.g. "trend.ema"}).
    "rsi_level" is a section when it is an object and the old flat number otherwise."""
    flat: Dict[str, Any] = {}
    labels: Dict[str, str] = {}
    sections: Dict[str, Dict[str, Any]] = {}
    for key, value in data.items():
        if key in CONFIG_SECTIONS and (isinstance(value, dict) or key != "rsi_level"):
            if not isinstance(value, dict):
                raise ConfigError(f'{key} must be an object, e.g. "{key}": {{ ... }}')
            sections[key] = value
        else:
            flat[key] = value
    for section, values in sections.items():
        mapping = CONFIG_SECTIONS[section]
        for key, value in values.items():
            if key in REMOVED_SETTINGS.get(section, ()):
                continue
            if key not in mapping:
                raise ConfigError(f"{section}.{key}: unknown setting; allowed in {section}: {sorted(mapping)}")
            target = mapping[key]
            if target in flat:
                raise ConfigError(f"{section}.{key} is set twice (also as {labels.get(target, target)}); "
                                  "keep one")
            flat[target] = value
            labels[target] = f"{section}.{key}"
    return flat, labels


def _parse_overrides(raw: Any) -> Dict[str, Dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError('coin_overrides must be an object, e.g. {"ETHUSDT": {"rsi_high": 25}}')
    overrides: Dict[str, Dict[str, Any]] = {}
    for symbol, settings in raw.items():
        if not isinstance(settings, dict):
            raise ConfigError(f"coin_overrides.{symbol} must be an object")
        unknown = set(settings) - _OVERRIDE_KEYS
        if unknown:
            raise ConfigError(f"coin_overrides.{symbol}: unknown setting(s) {sorted(unknown)}; "
                              f"allowed: {sorted(_OVERRIDE_KEYS)}")
        overrides[str(symbol).strip().upper()] = settings
    return overrides


def read_config_file(path: Path, required: bool = True) -> Optional[Dict[str, Any]]:
    """The JSON object in config.json (or its web overlay); `//` comments are allowed.
    A missing file is a ConfigError when `required`, else None."""
    try:
        data = json.loads(strip_json_comments(path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        if not required:
            return None
        raise ConfigError(f"{path.name} not found next to rsi_alert.py") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path.name} is not valid JSON: line {exc.lineno}, col {exc.colno}: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must contain a JSON object")
    return data


def load_settings(path: Path = CONFIG_PATH, overlay_path: Optional[Path] = None) -> Settings:
    """Top-level market/interval/rsi_low/rsi_high/period apply to every coin in `coins`.
    `coin_overrides` changes any of those for specific coins.
    The website saves its changes to config.web.json next to `path` (or `overlay_path`); each key in it
    replaces the same key from config.json, so config.json keeps its comments. A missing overlay is fine."""
    data, labels = flatten_config(read_config_file(path) or {})
    overlay = read_config_file(path.with_name(OVERLAY_NAME) if overlay_path is None else overlay_path,
                               required=False)
    if overlay:
        web_data, web_labels = flatten_config(overlay)
        data, labels = {**data, **web_data}, {**labels, **web_labels}

    def name(key: str) -> str:
        return labels.get(key, key)

    defaults = {k: data[k] for k in _DEFAULT_KEYS if k in data}
    overrides = _parse_overrides(data.get("coin_overrides"))

    raw_coins = data.get("coins")
    if not isinstance(raw_coins, list) or not raw_coins:
        raise ConfigError('coins must be a non-empty list, e.g. ["BTCUSDT", "ETHUSDT"]')

    watches: List[Watch] = []
    seen_symbols = set()
    for i, coin in enumerate(raw_coins):
        if not isinstance(coin, str):
            raise ConfigError(f'coins[{i}] must be a symbol string like "BTCUSDT" (got {coin!r})')
        symbol = coin.strip().upper()
        if symbol in seen_symbols:
            log.warning("duplicate coin ignored: %s", symbol)
            continue
        seen_symbols.add(symbol)
        merged = {**defaults, **overrides.get(symbol, {}), "symbol": symbol}
        watches.append(_parse_watch(merged, f"coins[{i}] {symbol}"))

    top_enabled = _get_bool(data, "top_coins_enabled", False, name("top_coins_enabled"))
    top_total = data.get("top_coins_total", 100)
    if isinstance(top_total, bool) or not isinstance(top_total, int) or not 1 <= top_total <= TOP_COINS_MAX:
        raise ConfigError(f"{name('top_coins_total')} must be a whole number 1..{TOP_COINS_MAX} (got {top_total!r})")
    raw_exclude = data.get("top_coins_exclude", [])
    if not isinstance(raw_exclude, list) or not all(isinstance(x, str) and x.strip().isalnum() for x in raw_exclude):
        raise ConfigError(f'{name("top_coins_exclude")} must be a list of symbols, e.g. ["PEPEUSDT"] '
                          f"(got {raw_exclude!r})")
    template: Optional[Watch] = None
    top_overrides: List[Watch] = []
    extra = sorted(set(overrides) - seen_symbols)
    if top_enabled:
        template = _parse_watch({**defaults, "symbol": "TOPCOIN"}, "rsi defaults for top_coins")
        if template.market != "spot":
            raise ConfigError(f'{name("top_coins_enabled")} needs rsi.market "spot" (Binance spot volume ranking)')
        top_overrides = [_parse_watch({**defaults, **overrides[sym], "symbol": sym}, f"coin_overrides.{sym}")
                         for sym in extra]
    for symbol in extra:
        if top_enabled:
            log.info("coin_overrides.%s applies only while top_coins adds %s", symbol, symbol)
        else:
            log.warning("coin_overrides.%s ignored: %s is not in coins", symbol, symbol)

    notify = data.get("notify", {})
    if not isinstance(notify, dict):
        raise ConfigError(f"{name('notify')} must be an object")

    trend_interval = _get_interval(data, "trend_interval", "4h", name("trend_interval"))
    leading_interval = _get_interval(data, "leading_rsi_interval", "30m", name("leading_rsi_interval"))
    trend_ema = data.get("trend_ema", 200)
    if isinstance(trend_ema, bool) or not isinstance(trend_ema, int) or not 2 <= trend_ema <= KLINE_LIMIT // 2:
        raise ConfigError(f"{name('trend_ema')} must be an integer 2..{KLINE_LIMIT // 2} (got {trend_ema!r})")
    per_entry = data.get("alerts_per_entry", 3)
    if isinstance(per_entry, bool) or not isinstance(per_entry, int) or not 0 <= per_entry <= MAX_ALERTS_PER_ENTRY:
        raise ConfigError(f"{name('alerts_per_entry')} must be a whole number 0..{MAX_ALERTS_PER_ENTRY} "
                          f"(0 = no limit, got {per_entry!r})")

    v1_low = _get_number(data, "v1_scalping_rsi_low", 50.0, 0, 100, label=name("v1_scalping_rsi_low"))
    v1_high = _get_number(data, "v1_scalping_rsi_high", 55.0, 0, 100, label=name("v1_scalping_rsi_high"))
    if not v1_low < v1_high:
        raise ConfigError(f"{name('v1_scalping_rsi_low')} must be below {name('v1_scalping_rsi_high')} "
                          f"(got {v1_low:g} and {v1_high:g})")

    smc_low = _get_number(data, "smc_rsi_low", 30.0, 0, 100, label=name("smc_rsi_low"))
    smc_high = _get_number(data, "smc_rsi_high", 40.0, 0, 100, label=name("smc_rsi_high"))
    if not smc_low < smc_high:
        raise ConfigError(f"{name('smc_rsi_low')} must be below {name('smc_rsi_high')} (got {smc_low:g} and {smc_high:g})")

    smc_min_drop = _get_number(data, "smc_min_drop_pct", 0.3, 0, 10, label=name("smc_min_drop_pct"))

    pa_bands = []
    for low_key, high_key, low_default, high_default in (("price_action_rsi_low", "price_action_rsi_high", 23.0, 31.0),
                                                         ("price_action_down_rsi_low", "price_action_down_rsi_high", 14.0, 25.0)):
        band_low = _get_number(data, low_key, low_default, 0, 100, label=name(low_key))
        band_high = _get_number(data, high_key, high_default, 0, 100, label=name(high_key))
        if not band_low < band_high:
            raise ConfigError(f"{name(low_key)} must be below {name(high_key)} (got {band_low:g} and {band_high:g})")
        pa_bands.append((band_low, band_high))

    return Settings(
        watches=tuple(watches),
        use_closed_candle=_get_bool(data, "use_closed_candle", False, name("use_closed_candle")),
        repeat_alerts=not _get_bool(data, "alert_once_per_entry", False, name("alert_once_per_entry")),
        notify_bark=_get_bool(notify, "bark", False),
        notify_ntfy=_get_bool(notify, "ntfy", False),
        notify_telegram=_get_bool(notify, "telegram", False),
        notify_macos=_get_bool(notify, "macos", True),
        trend_interval=trend_interval,
        trend_ema=trend_ema,
        daily_trend_enabled=_get_bool(data, "daily_trend_alert", False, name("daily_trend_alert")),
        daily_trend_times=_parse_times(data, name("daily_trend_times")),
        level_enabled=_get_bool(data, "level_alert", False, name("level_alert")),
        rsi_level=_get_number(data, "rsi_level", 30.0, 0, 100, label=name("rsi_level")),
        rsi_level_tolerance=_get_number(data, "rsi_level_tolerance", 0.5, 0, 10, low_inclusive=False,
                                        label=name("rsi_level_tolerance")),
        range_enabled=_get_bool(data, "range_alert", True, name("range_alert")),
        leading_rsi_interval=leading_interval,
        rsi_level_min_gain_7d=_get_number(data, "rsi_level_min_gain_7d", 10.0, -100, 1000,
                                          label=name("rsi_level_min_gain_7d")),
        fear_greed_enabled=_get_bool(data, "fear_greed_alert", False, name("fear_greed_alert")),
        fear_greed_times=(_parse_time_list(data["fear_greed_times"], name("fear_greed_times"))
                          if "fear_greed_times" in data else ((23, 0),)),
        fear_greed_every_days=_get_every_days(data, name("fear_greed_every_days")),
        fear_greed_start=_get_date(data, "fear_greed_start_date", date(2026, 1, 1), name("fear_greed_start_date")),
        alerts_per_entry=per_entry,
        top_coins_enabled=top_enabled,
        top_coins_total=top_total,
        top_coins_exclude=frozenset(x.strip().upper() for x in raw_exclude),
        top_coin_template=template,
        top_coin_overrides=tuple(top_overrides),
        paused=_get_bool(data, "notifications_paused", False, name("notifications_paused")),
        web_port=_get_int(data, "web_port", 8765, WEB_PORT_MIN, WEB_PORT_MAX, name("web_port")),
        web_refresh_minutes=_get_int(data, "web_refresh_minutes", 5, 1, 60, name("web_refresh_minutes")),
        strategies_enabled=_get_bool(data, "strategies_alert", False, name("strategies_alert")),
        v1_scalping_enabled=_get_bool(data, "v1_scalping_alert", False, name("v1_scalping_alert")),
        v1_scalping_rsi_low=v1_low,
        v1_scalping_rsi_high=v1_high,
        smc_enabled=_get_bool(data, "smc_alert", False, name("smc_alert")),
        smc_rsi_low=smc_low,
        smc_rsi_high=smc_high,
        smc_min_drop_pct=smc_min_drop,
        order_block_enabled=_get_bool(data, "order_block_alert", False, name("order_block_alert")),
        ob_min_move_pct=_get_number(data, "order_block_min_move_pct", 2.0, 0, 50, label=name("order_block_min_move_pct")),
        ob_need_gap=_get_bool(data, "order_block_need_gap", True, name("order_block_need_gap")),
        price_action_enabled=_get_bool(data, "price_action_alert", False, name("price_action_alert")),
        pa_rsi_low=pa_bands[0][0],
        pa_rsi_high=pa_bands[0][1],
        pa_down_rsi_low=pa_bands[1][0],
        pa_down_rsi_high=pa_bands[1][1],
        pa_align_pct=_get_number(data, "price_action_align_pct", 1.0, 0, 10, label=name("price_action_align_pct")),
        pa_adx_max=_get_number(data, "price_action_adx_max", 20.0, 1, 100, label=name("price_action_adx_max")),
    )


def load_env(path: Path = ENV_PATH) -> Dict[str, str]:
    """Minimal KEY=VALUE parser. Real environment variables take precedence."""
    values: Dict[str, str] = {}
    if path.exists():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise ConfigError(f"{path.name} line {lineno}: expected KEY=VALUE")
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("BARK_KEY", "BARK_SERVER", "NTFY_SERVER", "NTFY_TOPIC", "NTFY_TRIGGER_TOPIC",
                "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


# --------------------------------------------------------------------------- http


def _retry_after_seconds(exc: urllib.error.HTTPError) -> Optional[float]:
    value = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def http_request(req: urllib.request.Request, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """Retries on network errors, 429/418 and 5xx. Fails fast on other 4xx (bad symbol, 451, etc.)."""
    last_error = "unknown error"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait: float = 2 ** attempt
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(300).decode("utf-8", "replace")
            except Exception:  # body is diagnostic only
                body = ""
            if exc.code in (418, 429) or exc.code >= 500:
                last_error = f"HTTP {exc.code} {body}".strip()
                wait = _retry_after_seconds(exc) or wait
            else:
                raise FetchError(f"HTTP {exc.code} {body}".strip()) from None
        except (OSError, http.client.HTTPException) as exc:  # URLError, timeouts, resets
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < MAX_ATTEMPTS:
            sleep(min(wait, MAX_BACKOFF_S))
    raise FetchError(f"gave up after {MAX_ATTEMPTS} attempts: {last_error}")


# --------------------------------------------------------------------------- market data


class Closes(list):
    """Close prices, oldest first. A plain list of floats to every caller, plus each candle's
    low (`lows`, same length) and whether the last candle is still forming.
    `opens` and `highs` (same length, None when not known) are for the smoothed Heiken Ashi status."""

    def __init__(self, closes: Sequence[float] = (), lows: Optional[Sequence[float]] = None,
                 forming: bool = False, opens: Optional[Sequence[float]] = None,
                 highs: Optional[Sequence[float]] = None) -> None:
        super().__init__(closes)
        self.lows: List[float] = list(self if lows is None else lows)
        if len(self.lows) != len(self):
            raise ValueError("closes and lows must have the same length")
        self.opens: Optional[List[float]] = None if opens is None else list(opens)
        self.highs: Optional[List[float]] = None if highs is None else list(highs)
        for name, part in (("opens", self.opens), ("highs", self.highs)):
            if part is not None and len(part) != len(self):
                raise ValueError(f"closes and {name} must have the same length")
        self.forming = forming


def parse_klines(raw: bytes, closed_only: bool, now_ms: int) -> Closes:
    try:
        rows = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise FetchError(f"invalid JSON from Binance: {exc}") from None
    if not isinstance(rows, list) or not rows:
        raise FetchError(f"unexpected kline payload: {str(rows)[:200]}")
    try:
        closes = [float(r[4]) for r in rows]
        lows = [float(r[3]) for r in rows]
        opens = [float(r[1]) for r in rows]
        highs = [float(r[2]) for r in rows]
        last_close_time = int(rows[-1][6])
    except (TypeError, ValueError, IndexError) as exc:
        raise FetchError(f"malformed kline row: {exc}") from None
    forming = last_close_time >= now_ms
    if closed_only and forming:
        closes.pop()  # drop the still-forming candle
        lows.pop()
        opens.pop()
        highs.pop()
        forming = False
    return Closes(closes, lows, forming, opens, highs)


def _gunzip_if_needed(raw: bytes) -> bytes:
    """Binance gzips a klines answer when asked (61 KB instead of 180 KB, about 30 % faster per call). urllib does not
    unpack it, so look for the gzip magic number; a plain answer passes through."""
    if raw[:2] != b"\x1f\x8b":
        return raw
    try:
        return gzip.decompress(raw)
    except (OSError, EOFError, ValueError) as exc:
        raise FetchError(f"broken gzip from Binance: {exc}") from None


def fetch_closes(watch: Watch, closed_only: bool) -> Closes:
    params = urllib.parse.urlencode({"symbol": watch.symbol, "interval": watch.interval, "limit": KLINE_LIMIT})
    errors = []
    endpoints = KLINE_ENDPOINTS[watch.market]
    if os.environ.get("GITHUB_ACTIONS") == "true":
        endpoints = endpoints[::-1]  # US runners get HTTP 451 from api.binance.com; use the mirror first
    for base in endpoints:
        req = urllib.request.Request(f"{base}?{params}", headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        try:
            return parse_klines(_gunzip_if_needed(http_request(req)), closed_only, int(time.time() * 1000))
        except FetchError as exc:
            errors.append(f"{urllib.parse.urlparse(base).netloc}: {exc}")
    raise FetchError("; ".join(errors))


EXCHANGE_INFO_ENDPOINTS = (
    "https://api.binance.com/api/v3/exchangeInfo",
    "https://data-api.binance.vision/api/v3/exchangeInfo",  # public-data mirror, fallback
)
TICKER_24H_ENDPOINTS = (
    "https://api.binance.com/api/v3/ticker/24hr",
    "https://data-api.binance.vision/api/v3/ticker/24hr",
)
TOP_COINS_KEY = "__top_coins__"   # state.json: {"symbols": [...], "fetched_at": unix seconds}
TOP_COINS_REFRESH_S = 3600        # the Mac re-ranks once an hour; GitHub (no state) on every run
# Never auto-added: they are not crypto worth an RSI alert (stablecoins are caught by "USD" in the name too).
NOT_CRYPTO_BASES = frozenset({
    "U", "DAI", "FRAX", "EUR", "EURI", "AEUR",   # stablecoins and fiat without "USD" in the name
    "XAUT", "PAXG",                              # gold
    "WBTC", "WBETH", "BETH", "BNSOL",            # wrapped / staked copies of BTC, ETH, SOL
})
# Binance's tokenized stocks and ETFs (NVDAB, TSLAB, QQQB ...) all end in "B" and share this trading group;
# no crypto pair is in it (checked 2026-12-23). top_coins.exclude catches anything that still slips through.
STOCK_TOKEN_GROUP = "TRD_GRP_261"
_TOP_SYMBOL_RE = re.compile(r"[A-Z0-9]+USDT")


def _binance_json(endpoints: Sequence[str], query: str) -> Any:
    """GET a Binance JSON endpoint (gzip asked for: exchangeInfo is 6 MB plain, ~120 KB gzipped)."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        endpoints = tuple(endpoints)[::-1]  # US runners get HTTP 451 from api.binance.com
    errors = []
    for base in endpoints:
        req = urllib.request.Request(f"{base}?{query}",
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        host = urllib.parse.urlparse(base).netloc
        try:
            raw = http_request(req)
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return json.loads(raw)
        except FetchError as exc:
            errors.append(f"{host}: {exc}")
        except (OSError, EOFError, ValueError) as exc:  # broken gzip or JSON
            errors.append(f"{host}: bad response: {exc}")
    raise FetchError("; ".join(errors))


def parse_top_coins(info: Any, tickers: Any) -> List[str]:
    """Binance spot USDT pairs trading now, most 24h quote volume first, without stablecoins, fiat, gold,
    wrapped or staked copies and tokenized stocks. Raises FetchError on an unexpected shape."""
    if not isinstance(info, dict) or not isinstance(info.get("symbols"), list) or not isinstance(tickers, list):
        raise FetchError("unexpected exchangeInfo / ticker response")
    allowed = set()
    for pair in info["symbols"]:
        if not isinstance(pair, dict):
            continue
        symbol, base = pair.get("symbol"), pair.get("baseAsset")
        if (pair.get("status") != "TRADING" or pair.get("quoteAsset") != "USDT" or not isinstance(symbol, str)
                or not isinstance(base, str) or symbol != base + "USDT" or not _TOP_SYMBOL_RE.fullmatch(symbol)
                or pair.get("isSpotTradingAllowed") is False):
            continue
        if "USD" in base or base in NOT_CRYPTO_BASES:
            continue
        groups = {g for perm in pair.get("permissionSets") or () if isinstance(perm, list) for g in perm}
        if base.endswith("B") and STOCK_TOKEN_GROUP in groups:
            continue
        allowed.add(symbol)
    ranked = []
    for ticker in tickers:
        if not isinstance(ticker, dict) or ticker.get("symbol") not in allowed:
            continue
        try:
            volume = float(ticker.get("quoteVolume"))
        except (TypeError, ValueError):
            continue
        if volume > 0:
            ranked.append((volume, ticker["symbol"]))
    if not ranked:
        raise FetchError("no USDT pair found in the Binance response")
    ranked.sort(key=lambda vs: (-vs[0], vs[1]))
    return [symbol for _, symbol in ranked[:TOP_COINS_MAX]]


def fetch_top_coins() -> List[str]:
    """Two calls (weight 20 + 80): which pairs trade, and every pair's 24h volume."""
    info = _binance_json(EXCHANGE_INFO_ENDPOINTS, "permissions=SPOT&symbolStatus=TRADING")
    tickers = _binance_json(TICKER_24H_ENDPOINTS, "type=MINI")
    return parse_top_coins(info, tickers)


def top_coin_symbols(meta: Dict[str, Any], now_ts: float, fetch: Callable[[], List[str]] = fetch_top_coins
                     ) -> Tuple[List[str], Optional[Dict[str, Any]], bool]:
    """Ranked symbols from state.json while under an hour old, else freshly fetched. The saved list is cut at
    TOP_COINS_MAX, so one saved under another cap (the entry's `cap`) is too short or too long and counts as old.
    Returns (symbols, new state entry or None, failed): on a failed fetch the saved list is used, and
    `failed` is True only when there is none (that run checks only the configured coins)."""
    cached = meta.get(TOP_COINS_KEY) or {}
    symbols = cached.get("symbols") if isinstance(cached, dict) else None
    fetched_at = cached.get("fetched_at") if isinstance(cached, dict) else None
    valid = isinstance(symbols, list) and all(isinstance(x, str) for x in symbols)
    same_cap = isinstance(cached, dict) and cached.get("cap") == TOP_COINS_MAX
    if valid and same_cap and isinstance(fetched_at, (int, float)) and 0 <= now_ts - fetched_at < TOP_COINS_REFRESH_S:
        return list(symbols), None, False
    try:
        fresh = fetch()
    except FetchError as exc:
        if valid:
            log.warning("top coins: %s; using the saved list", exc)
            return list(symbols), None, False
        log.error("top coins unavailable, checking only the coins in config.json: %s", exc)
        return [], None, True
    return fresh, {"symbols": fresh, "fetched_at": int(now_ts), "cap": TOP_COINS_MAX}, False


def expand_watches(settings: Settings, ranked: Sequence[str]) -> Settings:
    """The configured coins first, then the most traded pairs not yet in the list, up to top_coins.total.
    An auto-added coin uses the rsi defaults, or its coin_overrides entry."""
    if not settings.top_coins_enabled or settings.top_coin_template is None:
        return settings
    have = {w.symbol for w in settings.watches}
    overrides = {w.symbol: w for w in settings.top_coin_overrides}
    room = settings.top_coins_total - len(settings.watches)
    added: List[Watch] = []
    for symbol in ranked:
        if len(added) >= room:
            break
        if symbol in have or symbol in settings.top_coins_exclude:
            continue
        added.append(overrides.get(symbol) or replace(settings.top_coin_template, symbol=symbol))
        have.add(symbol)
    log.info("top coins: %d from config.json + %d most traded = %d", len(settings.watches), len(added),
             len(settings.watches) + len(added))
    return replace(settings, watches=settings.watches + tuple(added))


def with_top_coins(settings: Settings, meta: Dict[str, Any], now_ts: Optional[float] = None,
                   fetch: Callable[[], List[str]] = fetch_top_coins) -> Tuple[Settings, int]:
    """settings with the top coins added (when top_coins.enabled); stores a fresh ranking in `meta`.
    Returns (settings, failures)."""
    if not settings.top_coins_enabled:
        return settings, 0
    ranked, entry, failed = top_coin_symbols(meta, time.time() if now_ts is None else now_ts, fetch)
    if entry is not None:
        meta[TOP_COINS_KEY] = entry
    return expand_watches(settings, ranked), int(failed)


@dataclass(frozen=True)
class FearGreed:
    """Crypto Fear & Greed Index, 0 (extreme fear) .. 100 (extreme greed)."""
    value: int
    label: str                 # alternative.me's class, e.g. "Extreme Fear"
    yesterday: Optional[int]
    week_ago: Optional[int]


def parse_fear_greed(raw: bytes) -> FearGreed:
    """alternative.me /fng/ payload, newest day first."""
    try:
        payload = json.loads(raw)
        if payload.get("metadata", {}).get("error"):
            raise FetchError(f"alternative.me error: {payload['metadata']['error']}")
        rows = payload["data"]
        values = [int(row["value"]) for row in rows]
        label = str(rows[0]["value_classification"]).strip()
    except FetchError:
        raise
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, KeyError, IndexError, TypeError,
            ValueError) as exc:
        raise FetchError(f"unexpected Fear & Greed payload: {type(exc).__name__}: {exc}") from None
    if not label or not all(0 <= v <= 100 for v in values):
        raise FetchError(f"Fear & Greed value out of range: {values[:8]}")
    return FearGreed(values[0], label, values[1] if len(values) > 1 else None,
                     values[7] if len(values) > 7 else None)


def fetch_fear_greed() -> FearGreed:
    req = urllib.request.Request(FEAR_GREED_URL, headers={"User-Agent": USER_AGENT})
    return parse_fear_greed(http_request(req))


# --------------------------------------------------------------------------- indicator


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def rsi_series(closes: Sequence[float], period: int) -> List[Optional[float]]:
    """Wilder RSI (RMA seeded by SMA, like TradingView's ta.rsi) at every candle.
    The first `period` entries are None, like TradingView's na."""
    if period < 1:
        raise ValueError("period must be >= 1")
    if len(closes) < period + 1:
        raise ValueError(f"need at least {period + 1} candles, got {len(closes)}")

    gain_sum = loss_sum = 0.0
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        gain_sum += max(change, 0.0)
        loss_sum += max(-change, 0.0)
    avg_gain, avg_loss = gain_sum / period, loss_sum / period
    series: List[Optional[float]] = [None] * period
    series.append(_rsi_value(avg_gain, avg_loss))

    for i in range(period + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
        series.append(_rsi_value(avg_gain, avg_loss))
    return series


def wilder_rsi(closes: Sequence[float], period: int) -> float:
    """RSI with Wilder smoothing (RMA seeded by SMA), same as TradingView's ta.rsi. Latest value."""
    value = rsi_series(closes, period)[-1]
    assert value is not None  # rsi_series guarantees a value from index `period` on
    return value


def ema(closes: Sequence[float], length: int) -> float:
    """EMA seeded with the SMA of the first `length` closes, like TradingView's ta.ema."""
    if length < 1:
        raise ValueError("length must be >= 1")
    if len(closes) < length:
        raise ValueError(f"need at least {length} candles for EMA {length}, got {len(closes)}")
    alpha = 2.0 / (length + 1)
    value = sum(closes[:length]) / length
    for price in closes[length:]:
        value = alpha * price + (1 - alpha) * value
    return value


UPTREND, DOWNTREND = "up", "down"


def trend_from_closes(closes: Sequence[float], length: int) -> str:
    return UPTREND if closes[-1] > ema(closes, length) else DOWNTREND


def own_trend(closes: Sequence[float], settings: Settings) -> Optional[str]:
    """Price vs EMA trend_ema on the coin's own candles (its own interval, e.g. 1h). No extra call.
    None when there are too few candles for the EMA."""
    try:
        return trend_from_closes(closes, settings.trend_ema)
    except ValueError:
        return None


def get_trend(
    watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]], interval: Optional[str] = None
) -> Optional[str]:
    """Price vs EMA on the trend timeframe (or on `interval`). None if it can't be determined (logged, never fatal)."""
    return fetch_trend(watch, settings, fetch, interval)[0]


def fetch_trend(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]],
                interval: Optional[str] = None) -> Tuple[Optional[str], bool]:
    """(trend, failed). (None, False) is a coin too new for the EMA (fewer than trend_ema candles): unknown,
    but not an error, since top_coins often adds fresh listings. (None, True) is a failed fetch.
    The timeframe is settings.trend_interval unless `interval` is given."""
    trend_watch = replace(watch, interval=interval or settings.trend_interval)
    try:
        closes = fetch(trend_watch, settings.use_closed_candle)
    except FetchError as exc:
        log.warning("%s trend unavailable: %s", watch.symbol, exc)
        return None, True
    try:
        return trend_from_closes(closes, settings.trend_ema), False
    except ValueError as exc:  # newly listed coin with < trend_ema candles
        log.info("%s trend unknown, too new: %s", watch.symbol, exc)
        return None, False


_INTERVAL_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240,
                     "6h": 360, "8h": 480, "12h": 720, "1d": 1440}  # 3d, 1w, 1M: longer than a day


def change_pct(closes: Sequence[float], interval: str, days: int = 7) -> Optional[float]:
    """Price change over the last `days` days in %, from the candles already fetched: the last close
    (the live price when the forming candle is included) vs the close `days` days of candles earlier.
    None for intervals longer than a day or too little history."""
    minutes = _INTERVAL_MINUTES.get(interval)
    if minutes is None:
        return None
    back = days * 1440 // minutes
    if len(closes) <= back or not closes[-1 - back]:
        return None
    return (closes[-1] / closes[-1 - back] - 1.0) * 100.0


def get_rsi(
    watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]
) -> Optional[float]:
    """RSI on the coin's own interval/period (same value as in the alerts). None if it can't be
    determined (logged, never fatal)."""
    try:
        return wilder_rsi(fetch(watch, settings.use_closed_candle), watch.period)
    except (FetchError, ValueError) as exc:
        log.warning("%s RSI unavailable: %s", watch.symbol, exc)
        return None


def evaluate_band(rsi: float, low: float, high: float, was_inside: bool) -> Tuple[bool, bool]:
    """Returns (inside_now, entered). `entered` is True only on the run where RSI moves into [low, high]."""
    inside = low <= rsi <= high
    return inside, inside and not was_inside


def alerts_sent(prev: Dict[str, Any]) -> int:
    """Pushes already sent for the condition that held on the previous run (0 when it did not hold).
    State written before the counter existed has none: a coin inside then was already alerted once."""
    if not prev.get("inside", False):
        return 0
    sent = prev.get("alerts")
    if isinstance(sent, bool) or not isinstance(sent, int) or sent < 0:
        return 1
    return sent


def alert_due(active: bool, prev: Dict[str, Any], limit: int) -> bool:
    """True when the condition holds and fewer than `limit` pushes went out for it (0 = no limit).
    The count restarts once the condition ends, so leaving and coming back alerts again."""
    return active and (limit == 0 or alerts_sent(prev) < limit)


def condition_state(active: bool, prev: Dict[str, Any], alerted: bool, rsi: float, now_iso: str) -> Dict[str, Any]:
    """State for one alert type of one coin: whether it holds and how many pushes were sent for it."""
    sent = alerts_sent(prev) + (1 if alerted else 0) if active else 0
    return {"inside": active, "alerts": sent, "rsi": round(rsi, 2), "checked_at": now_iso}


def _unmark_alert(entry: Dict[str, Any]) -> None:
    """A push failed: take back its count so the next run sends it again."""
    entry["alerts"] = max(0, int(entry.get("alerts", 1)) - 1)
    if entry["alerts"] == 0:
        entry["inside"] = False  # also re-arms on older code reading this state


def evaluate(rsi: float, watch: Watch, was_inside: bool) -> Tuple[bool, bool]:
    """Returns (inside_now, should_alert). Alerts once on entry; re-arms after RSI leaves the range."""
    return evaluate_band(rsi, watch.low, watch.high, was_inside)


def at_level(rsi: float, settings: Settings) -> bool:
    """True when RSI is within rsi_level +/- rsi_level_tolerance (inclusive)."""
    return abs(rsi - settings.rsi_level) <= settings.rsi_level_tolerance


def level_skip_reason(settings: Settings, rsi: float, gain_7d: Optional[float],
                      leading: Callable[[], Optional[float]], trend: Callable[[], Optional[str]]) -> Optional[str]:
    """For a coin at the RSI level: None when every level rule holds, else why it is skipped.
    Cheapest first: the 7-day gain is already known; `leading` and `trend` may fetch, so each is called only
    when the rules before it passed (the run check passes lazy fetchers, the website passes known values)."""
    if gain_7d is None:
        return "7d change unknown"
    if not gain_7d > settings.rsi_level_min_gain_7d:
        return f"7d {gain_7d:+.1f}% not above {settings.rsi_level_min_gain_7d:+g}%"
    lead = leading()
    if lead is None:
        return f"{settings.leading_rsi_interval} RSI unknown"
    if not lead > rsi:
        return f"{settings.leading_rsi_interval} RSI {lead:.2f} not above {rsi:.2f}"
    trend_now = trend()
    if trend_now != UPTREND:
        return f"{settings.trend_interval} trend {'unknown' if trend_now is None else 'down'}"
    return None


def level_state_key(watch: Watch, settings: Settings) -> str:
    """State key for the level alert; changing the level or tolerance starts from a clean slate."""
    return f"level:{watch.key}:{settings.rsi_level:g}+-{settings.rsi_level_tolerance:g}"


def _is_rsi_swing_low(rsi: Sequence[Optional[float]], i: int) -> bool:
    centre = rsi[i]
    if centre is None:
        return False
    for j in range(i - SWING_LEFT, i + SWING_RIGHT + 1):
        other = rsi[j]
        if j != i and (other is None or other <= centre):
            return False
    return True


# --------------------------------------------------------------------------- strategies: V1 Scalping

V1_SCALPING = "v1_scalping"
V1_FAST, V1_MAIN, V1_HIGHER = "30m", "1h", "1d"
V1_INTERVALS = (V1_FAST, V1_MAIN, V1_HIGHER)  # the candles the rule reads, whatever the coin's own timeframe


def v1_scalping_check(settings: Settings, rsi_1h: Callable[[], Optional[float]],
                      trend_1h: Callable[[], Optional[str]], rsi_30m: Callable[[], Optional[float]],
                      trend_1d: Callable[[], Optional[str]]) -> Optional[str]:
    """V1 Scalping: None when every rule holds (a BUY signal), else why not. The rules, all of them:
      1h RSI inside [v1_scalping_rsi_low, v1_scalping_rsi_high] (inclusive); 1h trend up; 30m RSI strictly above
      the 1h RSI; 1d trend up. Trend = price above the EMA of length trend_ema, the same one for 1h and 1d.
    The 7-day gain is shown next to a signal but is never a rule. Cheapest first: each argument may fetch, so it is
    called only when the rules before it passed (the run check passes lazy fetchers, the website known values)."""
    rsi = rsi_1h()
    if rsi is None:
        return f"{V1_MAIN} RSI unknown"
    if not settings.v1_scalping_rsi_low <= rsi <= settings.v1_scalping_rsi_high:
        return f"{V1_MAIN} RSI {rsi:.2f} not in {settings.v1_scalping_rsi_low:g}-{settings.v1_scalping_rsi_high:g}"
    trend = trend_1h()
    if trend != UPTREND:
        return f"{V1_MAIN} trend {'unknown' if trend is None else 'down'}"
    fast = rsi_30m()
    if fast is None:
        return f"{V1_FAST} RSI unknown"
    if not fast > rsi:
        return f"{V1_FAST} RSI {fast:.2f} not above {V1_MAIN} RSI {rsi:.2f}"
    higher = trend_1d()
    if higher != UPTREND:
        return f"{V1_HIGHER} trend {'unknown' if higher is None else 'down'}"
    return None


@dataclass(frozen=True)
class V1Read:
    """One coin judged by V1 Scalping from candles already read (what the website shows)."""
    ok: bool
    reason: Optional[str]          # why not, when not ok
    rsi_1h: Optional[float]
    rsi_30m: Optional[float]
    trend_1h: Optional[str]
    trend_1d: Optional[str]


def v1_scalping_read(settings: Settings, frames: Sequence["Frame"]) -> V1Read:
    """The same rule as the push, on the frames (interval, RSI, trend) read for the table."""
    by_interval = {iv: (rsi, trend) for iv, rsi, trend in frames}

    def rsi_of(iv: str) -> Optional[float]:
        return by_interval.get(iv, (None, None))[0]

    def trend_of(iv: str) -> Optional[str]:
        return by_interval.get(iv, (None, None))[1]

    reason = v1_scalping_check(settings, lambda: rsi_of(V1_MAIN), lambda: trend_of(V1_MAIN),
                               lambda: rsi_of(V1_FAST), lambda: trend_of(V1_HIGHER))
    return V1Read(reason is None, reason, rsi_of(V1_MAIN), rsi_of(V1_FAST), trend_of(V1_MAIN), trend_of(V1_HIGHER))


def v1_scalping_state_key(watch: Watch, settings: Settings) -> str:
    """State key for the V1 Scalping push; changing the RSI band starts from a clean slate."""
    return f"strategy:{V1_SCALPING}:{watch.key}:{settings.v1_scalping_rsi_low:g}-{settings.v1_scalping_rsi_high:g}"


# --- the "Smoothed Heiken Ashi Candles" TradingView indicator (jackvmk): the fifth V1 Scalping condition. A coin that follows
# the four rules of v1_scalping_check() is listed as READY; when this candle is green on 1h AND 30m it is a BUY.
SHA_LEN = 10          # the indicator's two inputs, Len and Len2
SHA_LEN2 = 10
SHA_MIN_CANDLES = 60  # fewer and the smoothing has not settled: the status is unknown


def _pine_ema(values: Sequence[float], length: int) -> List[float]:
    """Pine's ema(): the first value seeds it, then alpha = 2 / (length + 1)."""
    alpha = 2.0 / (length + 1)
    out: List[float] = []
    for value in values:
        out.append(value if not out else alpha * value + (1 - alpha) * out[-1])
    return out


def smoothed_ha_green(candles: Sequence[float]) -> Optional[bool]:
    """The last candle of the indicator: True = green (lime), False = red, None = unknown (no open / high, or fewer than
    SHA_MIN_CANDLES candles). Same steps as the Pine script: EMA(open, close, high, low), a Heiken Ashi of those
    (haopen[i] = (haopen[i-1] + haclose[i-1]) / 2, seeded (o + c) / 2), each smoothed again with an EMA; the colour is red
    when the smoothed open is above the smoothed close and lime otherwise, so equal counts as green. The colour needs
    only the smoothed open and close, so the smoothed high and low are not computed."""
    opens, highs, lows = getattr(candles, "opens", None), getattr(candles, "highs", None), getattr(candles, "lows", None)
    n = len(candles)
    if opens is None or highs is None or lows is None or n < SHA_MIN_CANDLES or not len(opens) == len(highs) == len(lows) == n:
        return None
    o, h, l, c = (_pine_ema(series, SHA_LEN) for series in (opens, highs, lows, list(candles)))
    haclose = [(o[i] + h[i] + l[i] + c[i]) / 4 for i in range(n)]
    haopen: List[float] = []
    for i in range(n):
        haopen.append((o[0] + c[0]) / 2 if i == 0 else (haopen[-1] + haclose[i - 1]) / 2)
    smoothed_open, smoothed_close = _pine_ema(haopen, SHA_LEN2)[-1], _pine_ema(haclose, SHA_LEN2)[-1]
    return not smoothed_open > smoothed_close


# --------------------------------------------------------------------------- strategies: SMC

SMC = "smc"
SMC_INTERVAL = "1h"


@dataclass(frozen=True)
class SmcRead:
    """One coin judged by SMC from its 1h candles."""
    ok: bool
    reason: Optional[str]          # why not, when not ok
    rsi: Optional[float]           # the 1h RSI of the latest candle
    prev_rsi: Optional[float] = None   # the RSI at the previous swing low
    prev_low: Optional[float] = None   # the candle low at the previous swing low
    low: Optional[float] = None        # the latest candle's low
    prev_ago: Optional[int] = None     # the previous swing low was this many candles before the latest one
    rising: bool = False               # (optional, only a BUY needs it) the RSI is higher than on the candle before


def smc_read(settings: Settings, candles: Sequence[float], period: int) -> SmcRead:
    """SMC on the coin's 1h candles (the last one is "now": the live candle, or the last closed one when use_closed_candle).
    A coin is a signal (READY) when ALL of this holds, checked cheapest first:
      1. the 1h RSI of the latest candle is inside [smc_rsi_low, smc_rsi_high] (inclusive);
      2. the latest candle's low is LOWER than the candle low at the previous RSI swing low (an RSI swing low: RSI lower than the 5
         candles before and the 5 after it, found among candles that all came before this one, 5..60 candles back);
      3. the latest candle is a REAL new low: lower than every candle since that swing, by at least smc_min_drop_pct %
         (an equal low a few cents under the last one is not a lower low);
      4. the RSI of the latest candle is HIGHER than the RSI at that swing: price down, RSI up (a regular bullish divergence). A MUST
         (owner, 2026-12-24: "for SMC this is must: price lower than the previous low and RSI higher than the previous low"); a coin whose RSI
         is lower than at the old low is not listed.
    `rising` is NOT a rule (owner's choice, 2026-12-24: "rising on this candle" is optional): it says whether the RSI is also higher than the
    RSI of the candle before it. A signal without it stays READY; with it (and the 30m RSI above the 1h RSI, see smc_is_buy) it is a BUY.
    It does not wait for the 5 candles that would confirm the new low, so it speaks on the low candle itself, early, and cannot know
    that the low is the bottom."""
    try:
        series = rsi_series(list(candles), period)
    except ValueError:
        return SmcRead(False, f"{SMC_INTERVAL} RSI unknown", None)
    now = len(series) - 1
    rsi_now = series[now]
    if rsi_now is None:
        return SmcRead(False, f"{SMC_INTERVAL} RSI unknown", None)

    def no(reason: str, prev: Optional[int] = None) -> SmcRead:
        return SmcRead(False, reason, rsi_now, None if prev is None else series[prev])

    if not settings.smc_rsi_low <= rsi_now <= settings.smc_rsi_high:
        return no(f"{SMC_INTERVAL} RSI {rsi_now:.2f} not in {settings.smc_rsi_low:g}-{settings.smc_rsi_high:g}")
    lows = getattr(candles, "lows", None) or list(candles)  # a plain list: the closes stand in for the lows
    prev = next((i for i in range(now - 1 - SWING_RIGHT, SWING_LEFT - 1, -1) if _is_rsi_swing_low(series, i)), None)
    if prev is None:
        return no("no earlier RSI swing low to compare with")
    if now - prev - 1 > SWING_RANGE_MAX:
        return no(f"the previous RSI swing low is more than {SWING_RANGE_MAX} candles back")
    prev_rsi = series[prev]
    assert prev_rsi is not None
    if not lows[now] < lows[prev]:
        return no("price is not below the previous swing low", prev)
    since = min(lows[prev + 1:now])
    if lows[now] > since:
        return no("a candle since the swing went lower than this one", prev)
    drop = (1 - lows[now] / since) * 100 if since else 0.0
    if drop < settings.smc_min_drop_pct:
        return no(f"the new low is only {drop:.2f}% under the lowest low since the swing (needs {settings.smc_min_drop_pct:g}%)", prev)
    if not rsi_now > prev_rsi:
        return no(f"RSI {rsi_now:.2f} is not above {prev_rsi:.2f} at the previous low", prev)
    before = series[now - 1]  # never None: the swing before it has an RSI, and every candle after that has one too
    return SmcRead(True, None, rsi_now, prev_rsi, lows[prev], lows[now], now - prev, before is not None and rsi_now > before)


def smc_is_buy(read: SmcRead, rsi_30m: Optional[float]) -> bool:
    """BUY = a READY signal (smc_read ok: the RSI is already higher than at the previous low) whose 1h RSI is also rising on this candle
    AND whose 30m RSI is strictly above the 1h RSI. An unknown 30m RSI is not above. The phone and the website both ask this."""
    return bool(read.ok and read.rising and read.rsi is not None and rsi_30m is not None and rsi_30m > read.rsi)


def smc_status(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]
               ) -> Tuple[SmcRead, Optional[float]]:
    """(the SMC verdict, the 7-day gain) of a coin from its 1h candles read through `fetch` (on the website the cycle's cache,
    which already holds them: no Binance call). Unreadable candles are a plain "no"."""
    try:
        candles = fetch(replace(watch, interval=SMC_INTERVAL), settings.use_closed_candle)
    except FetchError:
        return SmcRead(False, f"{SMC_INTERVAL} candles unavailable", None), None
    return smc_read(settings, candles, watch.period), change_pct(candles, SMC_INTERVAL, 7)


def smc_state_key(watch: Watch, settings: Settings) -> str:
    """State key for the SMC push; changing the RSI band starts from a clean slate."""
    return f"strategy:{SMC}:{watch.key}:{settings.smc_rsi_low:g}-{settings.smc_rsi_high:g}"


# --------------------------------------------------------------------------- strategies: Order Block

ORDER_BLOCK = "order_block"
OB_INTERVAL = "1h"
OB_SWING = 5           # a swing high is higher than the 5 candles before it and the 5 after it (so it is known 5 candles later)
OB_MAX_AGE = 100       # a block that price has not come back to within this many candles after its break expires
OB_CONFIRM_MAX = 6     # a retested block stays listed for this many candles after the first touch, then it is used up
OB_LOOKBACK = 300      # only the latest candles are scanned (a block older than OB_MAX_AGE can never be listed anyway)
OB_AVG_BODY = 20       # a block candle's body is compared with the average body of the 20 candles before it ...
OB_BIG_BODY = 2.0      # ... and more than 2x that is "too big": the zone keeps only its top part, one average body down from the open


@dataclass(frozen=True)
class OrderBlockRead:
    """One coin judged by the Order Block strategy from its 1h candles."""
    ok: bool                            # a fresh strong block is being retested right now (READY)
    reason: Optional[str]               # why not, when not ok
    rsi: Optional[float] = None         # the 1h RSI of the latest candle
    top: Optional[float] = None         # the zone: the block candle's open (the top of its body) ...
    bottom: Optional[float] = None      # ... down to its close, or one average body when the body is too big (the stop: a low under it)
    block_ago: Optional[int] = None     # the block candle was this many candles before the latest one
    touch_ago: Optional[int] = None     # price first came back into the zone this many candles ago (0 = this candle)
    move_pct: Optional[float] = None    # the break-of-structure close, % above the zone top
    reclaim: bool = False               # (only a BUY needs it) this candle trades in the zone, is green and closes at or above the zone bottom
    rising: bool = False                # (only a BUY needs it) the RSI is higher than on the candle before


def _ob_swing_high(highs: Sequence[float], s: int) -> bool:
    return (s - OB_SWING >= 0 and s + OB_SWING < len(highs)
            and all(highs[s] > highs[k] for k in range(s - OB_SWING, s + OB_SWING + 1) if k != s))


def ob_body_zone(opens: Sequence[float], closes: Sequence[float], j: int) -> Tuple[float, float]:
    """(top, bottom) of the order block zone of red candle j: its BODY, open down to close, never the wicks (owner, 2026-12-24, with
    TradingView screenshots). A body more than OB_BIG_BODY times the average body of the OB_AVG_BODY candles before it is too big: the
    zone is then only its top part, from the open down by one average body (fewer than 5 candles before it: the whole body)."""
    top, bottom = opens[j], closes[j]
    bodies = [abs(opens[k] - closes[k]) for k in range(max(0, j - OB_AVG_BODY), j)]
    if len(bodies) >= 5:
        average = sum(bodies) / len(bodies)
        if average > 0 and top - bottom > OB_BIG_BODY * average:
            bottom = top - average
    return top, bottom


def _strong_blocks(settings: Settings, opens: Sequence[float], highs: Sequence[float], lows: Sequence[float],
                   closes: Sequence[float], start: int) -> List[Tuple[int, int, float, float, float]]:
    """Every strong bullish order block from candle `start` on, as (block index, break index, zone top, zone bottom, move %).
    A break of structure (BOS) is a candle that CLOSES above the latest swing high that is not broken yet and was already known
    (its 5 right-hand candles are all before the break). The block is the last red candle at or before the lowest low between that
    swing high and the break; the zone is its body (see ob_body_zone). Strong = the break closes at least
    ob_min_move_pct % above the zone top AND (when ob_need_gap) the move left a gap: a candle whose low is above the high two
    candles before it. One block per candle: the first break that points at it makes it."""
    blocks: List[Tuple[int, int, float, float, float]] = []
    seen = set()
    unbroken: List[int] = []      # known swing highs not broken yet, oldest first
    for i in range(start, len(closes)):
        s = i - OB_SWING - 1      # the newest swing high that is known when candle i closes
        if s >= start and _ob_swing_high(highs, s):
            unbroken.append(s)
        if not unbroken or not closes[i] > highs[unbroken[-1]]:
            continue
        sh = unbroken[-1]
        unbroken = [k for k in unbroken if highs[k] >= closes[i]]   # every swing high this close took out is broken
        lo = min(range(sh + 1, i + 1), key=lambda k: lows[k])
        j = next((k for k in range(lo, sh, -1) if closes[k] < opens[k]), None)
        if j is None or j in seen:
            continue
        seen.add(j)
        top, bottom = ob_body_zone(opens, closes, j)
        move = (closes[i] / top - 1) * 100 if top else 0.0
        gap = any(lows[k + 1] > highs[k - 1] for k in range(lo + 1, i))
        if move >= settings.ob_min_move_pct and (gap or not settings.ob_need_gap):
            blocks.append((j, i, top, bottom, move))
    return blocks


def order_block_read(settings: Settings, candles: Sequence[float], period: int) -> OrderBlockRead:
    """Order Block on the coin's 1h candles (the last one is "now": the live candle, or the last closed one when use_closed_candle).
    A coin is READY when price is back in a FRESH STRONG bullish order block (see _strong_blocks):
      1. price came back into the zone (a low at or under the zone top) for the first time since the break, within OB_MAX_AGE candles;
      2. that first touch was at most OB_CONFIRM_MAX candles ago (later the block counts as used);
      3. no candle since the touch closed under the zone bottom (that breaks the block).
    The latest such block is the one shown. A BUY (see order_block_is_buy) also needs this candle to be the confirmation: trading in the
    zone, green and closing at or above the zone bottom (`reclaim`), the 1h RSI rising, and the 30m RSI above the 1h RSI. Owner's choices
    (2026-12-24): only strong blocks (a 2 % move with a gap), the first retest only, a BUY only with the SMC-style RSI confirmation."""
    opens, highs, lows = (getattr(candles, name, None) for name in ("opens", "highs", "lows"))
    n = len(candles)
    if opens is None or highs is None or lows is None or not len(opens) == len(highs) == len(lows) == n:
        return OrderBlockRead(False, f"{OB_INTERVAL} candles have no open / high / low")
    try:
        series = rsi_series(list(candles), period)
    except ValueError:
        return OrderBlockRead(False, f"{OB_INTERVAL} RSI unknown")
    now = n - 1
    rsi_now, before = series[now], series[now - 1]
    closes = list(candles)
    blocks = _strong_blocks(settings, opens, highs, lows, closes, max(0, n - OB_LOOKBACK))
    if not blocks:
        return OrderBlockRead(False, "no strong order block", rsi_now)
    listed: List[Tuple[int, int, int, float, float, float]] = []   # (touch, break, block, top, bottom, move)
    waiting: Optional[Tuple[float, float]] = None
    why = "no strong order block"   # every block below replaces it (or sets `waiting`, or is listed)
    for j, bos, top, bottom, move in blocks:   # oldest first, so the reason left is the latest block's
        if bos >= now:
            why = "the strong order block was just made: wait for price to come back"
            continue
        touch = next((k for k in range(bos + 1, min(now, bos + OB_MAX_AGE) + 1) if lows[k] <= top), None)
        if touch is None:
            if now - bos <= OB_MAX_AGE:
                waiting = (bottom, top)   # the latest untouched block is the one to watch
            else:
                why = f"the strong order block expired (no retest within {OB_MAX_AGE} candles)"
            continue
        if now - touch > OB_CONFIRM_MAX:
            why = "the strong order block was already retested"
            continue
        if any(closes[k] < bottom for k in range(touch, now + 1)):
            why = f"the zone broke: a candle closed under {bottom:g}"
            continue
        listed.append((touch, bos, j, top, bottom, move))
    if not listed:
        if waiting is not None:
            return OrderBlockRead(False, f"waiting for price to come back to {waiting[0]:g}-{waiting[1]:g}", rsi_now)
        return OrderBlockRead(False, why, rsi_now)
    touch, _, j, top, bottom, move = max(listed)   # the latest retest (then the latest break) wins
    reclaim = lows[now] <= top and closes[now] > opens[now] and closes[now] >= bottom
    rising = rsi_now is not None and before is not None and rsi_now > before
    return OrderBlockRead(True, None, rsi_now, top, bottom, now - j, now - touch, round(move, 2), reclaim, rising)


def order_block_is_buy(read: OrderBlockRead, rsi_30m: Optional[float]) -> bool:
    """BUY = READY (a fresh strong block being retested) AND this candle is the confirmation (in the zone, green, closing at or above the
    zone bottom) AND the 1h RSI is rising AND the 30m RSI is strictly above the 1h RSI. An unknown 30m RSI is not above. The phone and the
    website both ask this."""
    return bool(read.ok and read.reclaim and read.rising and read.rsi is not None and rsi_30m is not None and rsi_30m > read.rsi)


def order_block_status(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]) -> OrderBlockRead:
    """The Order Block verdict of a coin from its 1h candles read through `fetch` (on the website the cycle's cache, which already holds
    them: no Binance call). Unreadable candles are a plain "no"."""
    try:
        candles = fetch(replace(watch, interval=OB_INTERVAL), settings.use_closed_candle)
    except FetchError:
        return OrderBlockRead(False, f"{OB_INTERVAL} candles unavailable")
    return order_block_read(settings, candles, watch.period)


def order_block_state_key(watch: Watch, settings: Settings) -> str:
    """State key for the Order Block push; changing what makes a block strong starts from a clean slate."""
    return f"strategy:{ORDER_BLOCK}:{watch.key}:{settings.ob_min_move_pct:g}-{'gap' if settings.ob_need_gap else 'nogap'}"


def order_block_zone_id(read: OrderBlockRead) -> Optional[str]:
    """Which block a READY / BUY is about (kept in the state, so a new block is a new entry with its own push count)."""
    return None if read.top is None or read.bottom is None else f"{read.bottom:g}-{read.top:g}"


# --------------------------------------------------------------------------- strategies: Price Action

PRICE_ACTION = "price_action"
PA_INTERVALS = ("1d", "4h", "1h")                  # the support is found on 1d, then refined on 4h and on 1h
PA_SWING = 3                                       # a swing low / high: lower / higher than the 3 candles on each side
PA_LOOKBACK = {"1d": 120, "4h": 180, "1h": 240}    # supports are looked for this many candles back (120 days, 30 days, 10 days)
PA_NEAR_PCT = 1.0                                  # "price at the support": the latest 1h low is at most this % above the zone top
PA_ADX_LENGTH = 14                                 # ADX(14) with smoothing 14 on 4h, TradingView's built-in "ADX" / "DMI"
PA_ADX_INTERVAL = "4h"
PA_STATUS_RANK = {"strong": 0, "buy": 1, "ready": 2}


@dataclass(frozen=True)
class Zone:
    """A support (or resistance) zone on one timeframe."""
    bottom: float
    top: float
    kind: str      # "engulfing" (a bullish / bearish engulfing candle) or "swing" (a swing low / high)
    ago: int       # the candle that made it was this many candles before the latest one


@dataclass(frozen=True)
class PriceActionRead:
    """One coin judged by the Price Action strategy."""
    ok: bool                                            # listed: READY, BUY or STRONG BUY
    reason: Optional[str]                               # why not, when not ok
    status: Optional[str] = None                        # "ready" | "buy" | "strong"
    rsi: Optional[float] = None                         # the 1h RSI of the latest candle
    band: Optional[Tuple[float, float]] = None          # the 1h RSI band used (the down band when the 1h trend is down)
    trends: Tuple[Tuple[str, Optional[str]], ...] = ()  # (interval, trend) for 1d, 4h and 1h
    zones: Tuple[Tuple[str, Optional[Zone]], ...] = ()  # the support found on 1d, then refined on 4h and 1h (None: none near it)
    zone: Optional[Zone] = None                         # the support price is at: the most refined one
    spread_pct: Optional[float] = None                  # how far apart the three support lows are, % of price
    aligned: bool = False                               # all three zones found and spread_pct <= pa_align_pct
    adx: Optional[float] = None                         # ADX(14) on 4h
    consolidating: bool = False                         # adx under pa_adx_max: the market moves sideways
    resistance: Optional[Zone] = None                   # the nearest 1d resistance above price (the target)
    price: Optional[float] = None                       # the latest 1h close


def _has_ohlc(candles: Sequence[float]) -> bool:
    parts = [getattr(candles, name, None) for name in ("opens", "highs", "lows")]
    return all(part is not None and len(part) == len(candles) for part in parts)


def _rma(values: Sequence[float], length: int) -> List[float]:
    """Pine's ta.rma (Wilder's moving average): seeded by the SMA of the first `length` values, then alpha = 1 / length. One value
    per input from index length - 1 on."""
    if len(values) < length:
        return []
    out = [sum(values[:length]) / length]
    for value in values[length:]:
        out.append((out[-1] * (length - 1) + value) / length)
    return out


def adx(candles: Sequence[float], length: int = PA_ADX_LENGTH) -> Optional[float]:
    """The latest ADX, like TradingView's ta.dmi(length, length): +DM / -DM / true range from the second candle on, each smoothed with
    ta.rma, DX = 100 * |+DI - -DI| / (+DI + -DI), ADX = ta.rma(DX). None without open / high / low or with too few candles."""
    if not _has_ohlc(candles):
        return None
    highs, lows, closes = candles.highs, candles.lows, list(candles)   # type: ignore[attr-defined]
    plus, minus, ranges = [], [], []
    for i in range(1, len(closes)):
        up, down = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        ranges.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    smooth_range, smooth_plus, smooth_minus = _rma(ranges, length), _rma(plus, length), _rma(minus, length)
    dx = []
    for r, p, m in zip(smooth_range, smooth_plus, smooth_minus):
        di_plus, di_minus = (100 * p / r, 100 * m / r) if r else (0.0, 0.0)
        total = di_plus + di_minus
        dx.append(abs(di_plus - di_minus) / (total if total else 1.0))
    smooth_dx = _rma(dx, length)
    return 100 * smooth_dx[-1] if smooth_dx else None


def _suffix(values: Sequence[float], pick: Callable[[float, float], float], empty: float) -> List[float]:
    """out[i] = pick over values[i + 1:] (`empty` for the last one): the lowest / highest close AFTER each candle."""
    out = [empty] * len(values)
    for i in range(len(values) - 2, -1, -1):
        out[i] = pick(values[i + 1], out[i + 1])
    return out


def support_zones(candles: Sequence[float], lookback: int) -> List[Zone]:
    """Unbroken support zones at or under the latest close, from the last `lookback` candles (the latest candle itself never counts):
      - a bullish engulfing candle: a green candle whose body covers the previous red candle's body (it opens at or under that close and
        closes at or above that open); zone = the lower low of the two candles up to the engulfing candle's open;
      - a swing low: a low under the PA_SWING candles on each side; zone = that low up to the bottom of its body.
    Unbroken = no candle after it closed under the zone bottom."""
    if not _has_ohlc(candles):
        return []
    opens, lows, closes = candles.opens, candles.lows, list(candles)   # type: ignore[attr-defined]
    n, now = len(closes), len(closes) - 1
    lowest_after = _suffix(closes, min, float("inf"))
    zones: List[Zone] = []
    for i in range(max(1, n - lookback), now):
        if (closes[i] > opens[i] and closes[i - 1] < opens[i - 1]
                and opens[i] <= closes[i - 1] and closes[i] >= opens[i - 1]):
            zones.append(Zone(min(lows[i - 1], lows[i]), opens[i], "engulfing", now - i))
        if (i >= PA_SWING and i + PA_SWING <= now
                and all(lows[i] < lows[k] for k in range(i - PA_SWING, i + PA_SWING + 1) if k != i)):
            zones.append(Zone(lows[i], min(opens[i], closes[i]), "swing", now - i))
    return [z for z in zones if lowest_after[now - z.ago] >= z.bottom and z.bottom <= closes[now]]


def resistance_zones(candles: Sequence[float], lookback: int) -> List[Zone]:
    """Unbroken resistance zones above the latest close: bearish engulfing candles (zone = the engulfing candle's open up to the higher
    high of the two) and swing highs (zone = the top of the body up to the high). Unbroken = no candle after it closed above the zone top."""
    if not _has_ohlc(candles):
        return []
    opens, highs, closes = candles.opens, candles.highs, list(candles)   # type: ignore[attr-defined]
    n, now = len(closes), len(closes) - 1
    highest_after = _suffix(closes, max, float("-inf"))
    zones: List[Zone] = []
    for i in range(max(1, n - lookback), now):
        if (closes[i] < opens[i] and closes[i - 1] > opens[i - 1]
                and opens[i] >= closes[i - 1] and closes[i] <= opens[i - 1]):
            zones.append(Zone(opens[i], max(highs[i - 1], highs[i]), "engulfing", now - i))
        if (i >= PA_SWING and i + PA_SWING <= now
                and all(highs[i] > highs[k] for k in range(i - PA_SWING, i + PA_SWING + 1) if k != i)):
            zones.append(Zone(max(opens[i], closes[i]), highs[i], "swing", now - i))
    return [z for z in zones if highest_after[now - z.ago] <= z.top and z.bottom > closes[now]]


def level_gap(a: Zone, b: Zone) -> float:
    """How far apart two supports are, in price: the distance between their lows (the support line a trader draws). Zone heights differ
    a lot between timeframes (one long wick makes a tall zone), so overlapping zones alone would line up far too easily."""
    return abs(a.bottom - b.bottom)


def _nearest_support(zones: Sequence[Zone]) -> Optional[Zone]:
    """The 1d support: the nearest bullish engulfing zone under price (the owner's priority), else the nearest swing low."""
    engulfing = [z for z in zones if z.kind == "engulfing"]
    pool = engulfing or list(zones)
    return max(pool, key=lambda z: (z.top, -z.ago)) if pool else None


def _closest_to(zones: Sequence[Zone], anchor: Zone) -> Optional[Zone]:
    """The zone of a lower timeframe that refines `anchor`: the one closest to it, an engulfing one first, then the nearest to price."""
    return min(zones, key=lambda z: (level_gap(z, anchor), z.kind != "engulfing", -z.top)) if zones else None


def levels_spread(zones: Sequence[Optional[Zone]], price: float) -> Optional[float]:
    """How far apart the support lows of the zones are (highest minus lowest), % of price; None when one is missing."""
    if not zones or any(z is None for z in zones) or not price:
        return None
    lows = [z.bottom for z in zones if z is not None]
    return (max(lows) - min(lows)) / price * 100


def price_action_read(settings: Settings, candles_1h: Sequence[float], get_4h: Callable[[], Optional[Sequence[float]]],
                      get_1d: Callable[[], Optional[Sequence[float]]], period: int) -> PriceActionRead:
    """Price Action (spot, buy signals only), the owner's rules of 2026-12-24, cheapest first (4h and 1d are read only when needed):
      1. the 1h RSI is inside pa_rsi_low..high, or pa_down_rsi_low..high when the 1h trend is down (price under the EMA trend_ema);
      2. the 1d support: the nearest unbroken bullish engulfing zone under price, else the nearest swing low (support_zones);
      3. refined on 4h: the 4h support whose low is closest to the 1d one; 4. refined on 1h: the same against the 4h support;
      price must be AT the most refined zone: the latest 1h low at most PA_NEAR_PCT % above its top.
    That is READY. BUY when the three support lows line up: within pa_align_pct % of price (5). STRONG BUY when the market is
    also consolidating: 4h ADX(14) under pa_adx_max (the owner: support and resistance work best in a sideways market). The trends of
    1d, 4h and 1h are shown; only the 1h one matters (it picks the RSI band). Liquidation is NOT checked (the owner checks it by hand)."""
    try:
        series = rsi_series(list(candles_1h), period)
    except ValueError:
        return PriceActionRead(False, "1h RSI unknown")
    rsi = series[-1]
    if rsi is None:
        return PriceActionRead(False, "1h RSI unknown")
    trend_1h = own_trend(candles_1h, settings)
    down = trend_1h == DOWNTREND
    band = (settings.pa_down_rsi_low, settings.pa_down_rsi_high) if down else (settings.pa_rsi_low, settings.pa_rsi_high)
    if not band[0] <= rsi <= band[1]:
        return PriceActionRead(False, f"1h RSI {rsi:.2f} not in {band[0]:g}-{band[1]:g}" + (" (1h trend down)" if down else ""),
                               rsi=rsi, band=band)
    if not _has_ohlc(candles_1h):
        return PriceActionRead(False, "1h candles have no open / high / low", rsi=rsi, band=band)
    candles_1d = get_1d()
    if candles_1d is None or not _has_ohlc(candles_1d):
        return PriceActionRead(False, "1d candles unavailable", rsi=rsi, band=band)
    d1 = _nearest_support(support_zones(candles_1d, PA_LOOKBACK["1d"]))
    if d1 is None:
        return PriceActionRead(False, "no unbroken 1d support under price", rsi=rsi, band=band)
    candles_4h = get_4h()
    if candles_4h is None or not _has_ohlc(candles_4h):
        return PriceActionRead(False, "4h candles unavailable", rsi=rsi, band=band)
    h4 = _closest_to(support_zones(candles_4h, PA_LOOKBACK["4h"]), d1)
    h1 = _closest_to(support_zones(candles_1h, PA_LOOKBACK["1h"]), h4 or d1)
    zone = h1 or h4 or d1
    price, low_now = candles_1h[-1], candles_1h.lows[-1]   # type: ignore[attr-defined]
    trends = (("1d", own_trend(candles_1d, settings)), ("4h", own_trend(candles_4h, settings)), ("1h", trend_1h))
    zones = (("1d", d1), ("4h", h4), ("1h", h1))
    if low_now > zone.top * (1 + PA_NEAR_PCT / 100):
        return PriceActionRead(False, f"price is {(low_now / zone.top - 1) * 100:.1f}% above the support {zone.bottom:g}-{zone.top:g}",
                               rsi=rsi, band=band, trends=trends, zones=zones, zone=zone, price=price)
    spread = levels_spread([d1, h4, h1], price)
    aligned = spread is not None and spread <= settings.pa_align_pct
    strength = adx(candles_4h)
    consolidating = strength is not None and strength < settings.pa_adx_max
    status = "strong" if aligned and consolidating else "buy" if aligned else "ready"
    above = resistance_zones(candles_1d, PA_LOOKBACK["1d"])
    resistance = min(above, key=lambda z: (z.bottom, z.ago)) if above else None
    return PriceActionRead(True, None, status, rsi, band, trends, zones, zone, spread, aligned, strength, consolidating, resistance, price)


def price_action_status(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]) -> PriceActionRead:
    """The Price Action verdict of a coin read through `fetch` (on the website the cycle's cache: the 1h and 1d candles are there
    already; the 4h ones are read only for a coin whose 1h RSI is in its band)."""
    def on(interval: str) -> Optional[Sequence[float]]:
        try:
            return fetch(replace(watch, interval=interval), settings.use_closed_candle)
        except FetchError:
            return None
    candles_1h = on("1h")
    if candles_1h is None:
        return PriceActionRead(False, "1h candles unavailable")
    return price_action_read(settings, candles_1h, lambda: on("4h"), lambda: on("1d"), watch.period)


def price_action_state_key(watch: Watch, settings: Settings) -> str:
    """State key for the Price Action push; changing an RSI band starts from a clean slate."""
    return (f"strategy:{PRICE_ACTION}:{watch.key}:{settings.pa_rsi_low:g}-{settings.pa_rsi_high:g}:"
            f"{settings.pa_down_rsi_low:g}-{settings.pa_down_rsi_high:g}")


def price_action_zone_id(read: PriceActionRead) -> Optional[str]:
    """Which support a signal is about (kept in the state, so a new support is a new entry with its own push count)."""
    return None if read.zone is None else f"{read.zone.bottom:g}-{read.zone.top:g}"


def rsi_last_two(candles: Sequence[float], period: int) -> Optional[Tuple[float, float]]:
    """(the previous candle's RSI, the latest RSI), or None with too few candles. On a live candle the latest still moves."""
    try:
        series = rsi_series(list(candles), period)
    except ValueError:
        return None
    if len(series) < 2 or series[-1] is None or series[-2] is None:
        return None
    return series[-2], series[-1]


def rsi_rising(candles: Sequence[float], period: int) -> Optional[bool]:
    """True when the latest RSI is strictly above the previous candle's RSI (equal or lower is False, unknown is None).
    V1 Scalping needs it on the 1h candles for a BUY: an RSI that is falling is not a buy, whatever its level."""
    pair = rsi_last_two(candles, period)
    return None if pair is None else pair[1] > pair[0]


def rsi_direction(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]) -> Dict[str, Any]:
    """{"rising": bool | None, "prev": the previous 1h candle's RSI | None} for a coin. On the website `fetch` is the cycle's
    candle cache, which already holds the 1h candles, so this costs no Binance call."""
    try:
        pair = rsi_last_two(fetch(replace(watch, interval=V1_MAIN), settings.use_closed_candle), watch.period)
    except FetchError:
        pair = None
    return {"rising": None if pair is None else pair[1] > pair[0], "prev": None if pair is None else pair[0]}


def sha_status(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]]) -> Dict[str, Optional[bool]]:
    """{"1h": green?, "30m": green?} for a coin (None = unknown). On the website `fetch` is the cycle's candle cache, which
    already holds both, so this costs no Binance call."""
    out: Dict[str, Optional[bool]] = {}
    for interval in (V1_MAIN, V1_FAST):
        try:
            out[interval] = smoothed_ha_green(fetch(replace(watch, interval=interval), settings.use_closed_candle))
        except FetchError:
            out[interval] = None
    return out


# --------------------------------------------------------------------------- notify


TELEGRAM_MAX_CHARS = 4000  # API limit is 4096
NTFY_MAX_BYTES = 3800  # ntfy turns bodies over 4096 bytes into attachments; our lines are ASCII
DEFAULT_NTFY_SERVER = "https://ntfy.sh"
NTFY_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
BARK_MAX_CHARS = 2500  # APNs payload limit is 4 KB including title and metadata
DEFAULT_BARK_SERVER = "https://api.day.app"
BARK_KEY_RE = re.compile(r"[A-Za-z0-9]{8,64}")
BARK_LEVEL_DEFAULT = "timeSensitive"  # shows through Focus modes if allowed in iOS settings
BARK_GROUP_DEFAULT = "rsi-alert"
BARK_GROUP_RANGE = "rsi-range"          # one Bark group (iOS notification stack) per push type
BARK_GROUP_LEVEL = "rsi-level"
BARK_GROUP_STRATEGY = "rsi-strategy"
BARK_GROUP_TREND = "rsi-trend"
BARK_GROUP_FEAR_GREED = "fear-greed"
BARK_GROUP_BATTERY = "mac-battery"
BARK_GROUP_SNAPSHOT = "rsi-snapshot"
BARK_GROUP_WEB = "rsi-web"              # the website's tunnel address
BARK_GROUP_TEST = "rsi-test"
BARK_LEVEL_CRITICAL = "critical"      # sounds even on silent / Focus (Bark asks once to allow Critical Alerts)
BARK_CRITICAL_VOLUME = 5              # 0..10


def parse_bark_key(value: str, server: str) -> Tuple[str, str]:
    """Accepts the bare key or the full URL the Bark app shows (https://api.day.app/KEY/...).
    Returns (server, key)."""
    value = value.strip()
    if value.startswith(("https://", "http://")):
        parsed = urllib.parse.urlparse(value)
        parts = [seg for seg in parsed.path.split("/") if seg]
        if not parts:
            raise ConfigError("BARK_KEY URL has no key in it")
        server, value = f"{parsed.scheme}://{parsed.netloc}", parts[0]
    if not BARK_KEY_RE.fullmatch(value):
        raise ConfigError("BARK_KEY should be the letters/digits after https://api.day.app/ in the Bark app")
    server = server.rstrip("/")
    if not server.startswith("https://"):
        raise ConfigError("Bark server must use https://")
    return server, value


def _chunk_lines(text: str, limit: int) -> List[str]:
    chunks: List[str] = []
    current = ""
    for line in text.splitlines():
        line = line[:limit]
        if current and len(current) + 1 + len(line) > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def _chunk_blocks(text: str, limit: int) -> List[str]:
    """Like _chunk_lines, but splits only between blank-line separated blocks (a coin never straddles two
    pushes); a block longer than `limit` is split by lines."""
    chunks: List[str] = []
    current = ""
    for block in text.split("\n\n"):
        parts = [block] if len(block) <= limit else _chunk_lines(block, limit)
        for part in parts:
            if current and len(current) + 2 + len(part) > limit:
                chunks.append(current)
                current = part
            else:
                current = f"{current}\n\n{part}" if current else part
    if current:
        chunks.append(current)
    return chunks


def _redact(text: str, secret: Optional[str]) -> str:
    return text.replace(secret, "***") if secret else text


@dataclass(frozen=True)
class Notifier:
    telegram: bool
    macos: bool
    telegram_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    ntfy: bool = False
    ntfy_server: str = DEFAULT_NTFY_SERVER
    ntfy_topic: Optional[str] = None
    bark: bool = False
    bark_server: str = DEFAULT_BARK_SERVER
    bark_key: Optional[str] = None

    @classmethod
    def from_settings(cls, settings: Settings, env: Dict[str, str]) -> "Notifier":
        if not (settings.notify_bark or settings.notify_ntfy or settings.notify_telegram or settings.notify_macos):
            raise ConfigError("enable at least one of notify.bark / notify.ntfy / notify.telegram / notify.macos")

        bark_server, bark_key = DEFAULT_BARK_SERVER, None
        if settings.notify_bark:
            raw_key = env.get("BARK_KEY")
            if not raw_key:
                raise ConfigError("Bark is enabled but BARK_KEY is missing in .env")
            bark_server, bark_key = parse_bark_key(raw_key, env.get("BARK_SERVER") or DEFAULT_BARK_SERVER)

        token = env.get("TELEGRAM_BOT_TOKEN") or None
        chat_id = env.get("TELEGRAM_CHAT_ID") or None
        if settings.notify_telegram and not (token and chat_id):
            raise ConfigError("Telegram is enabled but TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are missing in .env")

        topic = env.get("NTFY_TOPIC") or None
        server = (env.get("NTFY_SERVER") or DEFAULT_NTFY_SERVER).rstrip("/")
        if settings.notify_ntfy:
            if not topic:
                raise ConfigError("ntfy is enabled but NTFY_TOPIC is missing in .env "
                                  "(run: python3 rsi_alert.py --new-ntfy-topic)")
            if not NTFY_TOPIC_RE.fullmatch(topic):
                raise ConfigError("NTFY_TOPIC may only contain letters, digits, - and _ (max 64 chars)")
            if len(topic) < 16:
                log.warning("NTFY_TOPIC is short; anyone who guesses it can read your alerts")
            if not server.startswith("https://"):
                raise ConfigError("NTFY_SERVER must start with https://")

        return cls(telegram=settings.notify_telegram, macos=settings.notify_macos,
                   telegram_token=token, telegram_chat_id=chat_id,
                   ntfy=settings.notify_ntfy, ntfy_server=server, ntfy_topic=topic,
                   bark=settings.notify_bark, bark_server=bark_server, bark_key=bark_key)

    def send(self, title: str, text: str, short_text: Optional[str] = None,
             level: str = BARK_LEVEL_DEFAULT, group: str = BARK_GROUP_DEFAULT) -> None:
        """Succeeds if at least one channel delivers. `level` is Bark's interruption level
        (BARK_LEVEL_DEFAULT for RSI pushes, BARK_LEVEL_CRITICAL for the Mac battery alert).
        `group` is the Bark group: iOS stacks notifications per group (BARK_GROUP_*)."""
        delivered, errors = 0, []
        if self.bark:
            try:
                chunks = _chunk_blocks(text, BARK_MAX_CHARS)
                for i, chunk in enumerate(chunks, 1):
                    part = f"{title} ({i}/{len(chunks)})" if len(chunks) > 1 else title
                    self._send_bark(part, chunk, level, group)
                delivered += 1
            except NotifyError as exc:
                errors.append(f"bark: {exc}")
        if self.ntfy:
            try:
                for chunk in _chunk_lines(text, NTFY_MAX_BYTES):
                    self._send_ntfy(title, chunk)
                delivered += 1
            except NotifyError as exc:
                errors.append(f"ntfy: {exc}")
        if self.telegram:
            try:
                for chunk in _chunk_lines(f"{title}\n{text}", TELEGRAM_MAX_CHARS):
                    self._send_telegram(chunk)
                delivered += 1
            except NotifyError as exc:
                errors.append(f"telegram: {exc}")
        if self.macos:
            try:
                self._send_macos(title, (short_text or text)[:240])
                delivered += 1
            except NotifyError as exc:
                errors.append(f"macos: {exc}")
        if not delivered:
            raise NotifyError("; ".join(errors))
        for err in errors:
            log.warning("partial notification failure: %s", err)

    def _send_bark(self, title: str, text: str, level: str = BARK_LEVEL_DEFAULT,
                   group: str = BARK_GROUP_DEFAULT) -> None:
        payload = {
            "device_key": self.bark_key,
            "title": title,
            "body": text,
            "group": group,
            "level": level,
        }
        if level == BARK_LEVEL_CRITICAL:
            payload["volume"] = BARK_CRITICAL_VOLUME
        req = urllib.request.Request(
            f"{self.bark_server}/push",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json; charset=utf-8"},
        )
        try:
            resp = json.loads(http_request(req))
        except (FetchError, json.JSONDecodeError) as exc:
            raise NotifyError(_redact(str(exc), self.bark_key)) from None
        if not isinstance(resp, dict) or resp.get("code") != 200:
            raise NotifyError(_redact(f"Bark rejected the push: {str(resp)[:200]}", self.bark_key))

    def _send_ntfy(self, title: str, text: str) -> None:
        req = urllib.request.Request(
            f"{self.ntfy_server}/{self.ntfy_topic}",
            data=text.encode("utf-8"),
            method="POST",
            headers={
                "User-Agent": USER_AGENT,
                "Title": title.encode("ascii", "ignore").decode("ascii").strip(" \u00B7"),  # headers must be ASCII
                "Priority": "high",
                "Tags": "chart_with_downwards_trend",
            },
        )
        try:
            resp = json.loads(http_request(req))
        except (FetchError, json.JSONDecodeError) as exc:
            raise NotifyError(_redact(str(exc), self.ntfy_topic)) from None
        if not isinstance(resp, dict) or "id" not in resp:
            raise NotifyError(f"unexpected ntfy response: {str(resp)[:200]}")

    def _send_telegram(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
        body = urllib.parse.urlencode(
            {"chat_id": self.telegram_chat_id, "text": text, "disable_web_page_preview": "true"}
        ).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={"User-Agent": USER_AGENT})
        try:
            resp = json.loads(http_request(req))
        except (FetchError, json.JSONDecodeError) as exc:
            raise NotifyError(_redact(str(exc), self.telegram_token)) from None
        if not resp.get("ok"):
            raise NotifyError(_redact(str(resp.get("description", resp)), self.telegram_token))

    @staticmethod
    def _send_macos(title: str, text: str) -> None:
        if sys.platform != "darwin":
            raise NotifyError("not running on macOS")
        # Pass text as argv, never interpolate into AppleScript source.
        cmd = [
            "osascript",
            "-e", "on run argv",
            "-e", 'display notification (item 1 of argv) with title (item 2 of argv) sound name "Glass"',
            "-e", "end run",
            text, title,
        ]
        try:
            subprocess.run(cmd, check=True, timeout=10, capture_output=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise NotifyError(str(exc)) from None


# --------------------------------------------------------------------------- state


def load_state(path: Path = STATE_PATH) -> Dict[str, Dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state root is not an object")
        return data
    except (json.JSONDecodeError, ValueError, OSError) as exc:
        backup = path.with_suffix(".corrupt.json")
        log.warning("state file unreadable (%s); moved to %s and starting fresh", exc, backup.name)
        try:
            path.replace(backup)
        except OSError:
            pass
        return {}


def save_state(state: Dict[str, Dict[str, Any]], path: Path = STATE_PATH) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)  # atomic on the same filesystem


# --------------------------------------------------------------------------- run


_USD_QUOTES = ("USDT", "USDC", "FDUSD", "TUSD", "BUSD")


def _fmt_price(price: float, symbol: str = "") -> str:
    """$ for USD-quoted pairs; 2 decimals for prices >= 1, up to 8 significant decimals below."""
    text = f"{price:,.2f}" if price >= 1 else f"{price:,.8f}".rstrip("0").rstrip(".")
    return f"${text}" if symbol.endswith(_USD_QUOTES) else text


def _fmt_level(price: float, symbol: str = "") -> str:
    """A price level (an order block zone) with about 5 significant digits from 1 up, so a 1.407 - 1.417 zone is not shown as
    1.41 - 1.42; below 1 the same as _fmt_price."""
    if price < 1:
        return _fmt_price(price, symbol)
    whole, _, decimals = f"{price:,.{4 if price < 10 else 3 if price < 100 else 2}f}".partition(".")
    text = f"{whole}.{decimals.rstrip('0').ljust(2, '0')}"   # 97.00, 98.30, 1.407: no trailing zeros past two decimals
    return f"${text}" if symbol.endswith(_USD_QUOTES) else text


def _fmt_rsi(rsi: Optional[float], digits: int = 2) -> str:
    return "n/a" if rsi is None else f"{rsi:.{digits}f}"


TREND_ICONS = {UPTREND: "\U0001F4C8", DOWNTREND: "\U0001F4C9", None: "\u2754"}  # chart up / down / ?


def _group_header(w: Watch) -> str:
    return (f"\U0001F4CA {w.market.capitalize()}  \u00B7  \u23F1 {w.interval}  \u00B7  "
            f"\U0001F3AF RSI {w.low:g}-{w.high:g}")


@dataclass(frozen=True)
class Context:
    """Extra details for one coin in a push. Parts left as None are not shown."""
    trend: Optional[str] = None             # UPTREND / DOWNTREND on trend_interval (the coin's icon), None = ❔
    trend_interval: Optional[str] = None    # e.g. "4h"; None = no trend line
    own_interval: Optional[str] = None      # the coin's own interval, e.g. "1h"
    own_trend: Optional[str] = None         # trend on that interval (price vs the same EMA length)
    leading_interval: Optional[str] = None  # e.g. "30m"; None = leading RSI not shown
    leading_rsi: Optional[float] = None     # RSI on that interval (n/a when the fetch failed)
    change_7d_pct: Optional[float] = None   # price change over 7 days in %


def _coin_lines(w: Watch, rsi: float, price: float, ctx: Context) -> List[str]:
    """   📈 SOLUSDT
             RSI 24.10 │ 30m 21.70   💵 $120.50
             1h 📉 │ 4h 📈 │ 7d -5.1%"""
    rsi_text = f"RSI {rsi:.2f}"
    if ctx.leading_interval:
        rsi_text += f" \u2502 {ctx.leading_interval} {_fmt_rsi(ctx.leading_rsi)}"
    lines = [f"{TREND_ICONS[ctx.trend]} {w.symbol}",
             f"     {rsi_text}   \U0001F4B5 {_fmt_price(price, w.symbol)}"]
    extra = []
    if ctx.own_interval:
        extra.append(f"{ctx.own_interval} {TREND_ICONS[ctx.own_trend]}")
    if ctx.trend_interval:
        extra.append(f"{ctx.trend_interval} {TREND_ICONS[ctx.trend]}")
    if ctx.change_7d_pct is not None:
        extra.append(f"7d {ctx.change_7d_pct:+.1f}%")
    if extra:
        lines.append("     " + " \u2502 ".join(extra))
    return lines


Hit = Tuple[Watch, float, float, Context]  # watch, rsi, price, context


def build_message(hits: Sequence[Hit], now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text). One message for all coins in range,
    grouped by settings so the shared market/interval/range is shown once."""
    hits = sorted(hits, key=lambda h: h[1])  # lowest RSI first
    count = len(hits)
    title = f"\U0001F514 RSI Alert \u00B7 {count} coin{'s' if count != 1 else ''}"

    groups: Dict[Tuple[str, str, float, float, int], List[Hit]] = {}
    for hit in hits:
        w = hit[0]
        groups.setdefault((w.market, w.interval, w.low, w.high, w.period), []).append(hit)

    blocks: List[str] = []
    for group in groups.values():
        lines = [_group_header(group[0][0]), ""]
        for i, (w, rsi, price, ctx) in enumerate(group):
            if i:
                lines.append("")  # blank line between coins
            lines.extend(_coin_lines(w, rsi, price, ctx))
        blocks.append("\n".join(lines))

    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    body = "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {rsi:.1f}" for w, rsi, _, _ in hits)
    return title, body, short


LevelHit = Tuple[Watch, float, float, Context]  # watch, rsi, price, context (trend is always up)


def build_level_message(hits: Sequence[LevelHit], settings: Settings,
                        now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text) for coins at the RSI level that pass every level rule
    (uptrend, leading RSI above the RSI, 7-day gain)."""
    hits = sorted(hits, key=lambda h: h[1])  # lowest RSI first
    count = len(hits)
    level = f"{settings.rsi_level:g}"
    title = f"\U0001F3AF RSI {level} · Uptrend · {count} coin{'s' if count != 1 else ''}"

    groups: Dict[Tuple[str, str, int], List[LevelHit]] = {}
    for hit in hits:
        w = hit[0]
        groups.setdefault((w.market, w.interval, w.period), []).append(hit)

    blocks: List[str] = []
    for group in groups.values():
        w0 = group[0][0]
        lines = [f"\U0001F4CA {w0.market.capitalize()}  ·  ⏱ {w0.interval}  ·  "
                 f"\U0001F3AF RSI {level} ±{settings.rsi_level_tolerance:g}", ""]
        for i, (w, rsi, price, ctx) in enumerate(group):
            if i:
                lines.append("")  # blank line between coins
            lines.extend(_coin_lines(w, rsi, price, replace(ctx, trend=UPTREND)))
        blocks.append("\n".join(lines))

    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    trend_line = (f"{TREND_ICONS[UPTREND]} {settings.trend_interval} uptrend · "
                  f"{settings.leading_rsi_interval} above RSI · 7d > {settings.rsi_level_min_gain_7d:+g}%")
    body = trend_line + "\n\n" + "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {rsi:.1f}" for w, rsi, _, _ in hits)
    return title, body, short


UptrendCoin = Tuple[str, Optional[float]]  # symbol, current RSI (None = could not be fetched)


def build_trend_message(uptrend: Sequence[UptrendCoin], checked: int, failed: int,
                        now: Optional[datetime] = None) -> Tuple[str, str, str]:
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    uptrend = sorted(uptrend, key=lambda c: (c[1] is None, c[1] or 0.0))  # lowest RSI first, n/a last
    short = ", ".join(f"{sym} {_fmt_rsi(rsi, 1)}" for sym, rsi in uptrend) or "none"
    if uptrend:
        title = f"\U0001F4C8 Uptrend \u00B7 {len(uptrend)} of {checked} coins"
        body = "\n".join(f"\U0001F4C8 {sym}   RSI {_fmt_rsi(rsi)}" for sym, rsi in uptrend)
    else:
        title = f"\U0001F4C9 No coins in uptrend ({checked} checked)"
        body = "All coins are below their trend line."
    if failed:
        body += f"\n\n\u2754 {failed} coin(s) could not be checked"
    body += f"\n\n\U0001F552 {stamp}"
    return title, body, short


Frame = Tuple[str, Optional[float], Optional[str]]   # (interval, RSI, trend); None = n/a / ❔


@dataclass(frozen=True)
class SnapshotRow:
    """One coin in the on-demand snapshot."""
    symbol: str
    price: Optional[float]                            # last close on the coin's own interval
    frames: Tuple[Frame, ...]                         # e.g. 30m, 1h, 4h, fastest first
    changes: Tuple[Tuple[str, Optional[float]], ...]  # (window, % price change), e.g. ("1h", 0.4)
    sort_rsi: Optional[float] = None                  # RSI on the coin's own interval (sort key)


SmcHit = Tuple[Watch, float, SmcRead, Optional[float], Optional[float], bool]  # watch, price, verdict, 7d gain, 30m RSI, BUY?


def build_smc_message(hits: Sequence[SmcHit], settings: Settings,
                      now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text) for the coins with an SMC signal: 1h RSI in the band, and price at a real lower low
    than the previous swing low while the RSI is higher than it was there (READY). A BUY when the RSI is also rising on that candle
    and the 30m RSI is above the 1h RSI. BUY coins first, then the lowest 1h RSI."""
    hits = sorted(hits, key=lambda h: (not h[5], h[2].rsi or 0.0))
    buys = sum(1 for h in hits if h[5])
    parts = ([f"{buys} BUY"] if buys else []) + ([f"{len(hits) - buys} READY"] if len(hits) > buys else [])
    icon = "\u2705" if buys else "\u23F3"  # (no backslash inside an f-string: Python 3.9 to 3.11 reject it)
    title = f"{icon} SMC \u00B7 " + " \u00B7 ".join(parts)
    blocks: List[str] = []
    for w, price, read, gain, rsi_30m, buy in hits:
        mark = "\u2705 BUY" if buy else "\u23F3 READY"
        lines = [f"{mark}  {w.symbol}   \U0001F4B5 {_fmt_price(price, w.symbol)}",
                 f"     {SMC_INTERVAL} RSI {_fmt_rsi(read.rsi)} (was {_fmt_rsi(read.prev_rsi)}) \u2502 {V1_FAST} {_fmt_rsi(rsi_30m, 1)}",
                 f"     Price low {_fmt_price(read.prev_low or 0.0, w.symbol)} \u2192 {_fmt_price(read.low or 0.0, w.symbol)}"]
        tail = f"Previous low {read.prev_ago} candles ago"
        lines.append("     " + tail + (f" \u2502 7d {gain:+.1f}%" if gain is not None else ""))
        blocks.append("\n".join(lines))
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    rules = (f"\U0001F3AF {SMC_INTERVAL} RSI {settings.smc_rsi_low:g}-{settings.smc_rsi_high:g}\n"
             f"\U0001F4C9 lower low, RSI higher than at that low\n"
             f"\U0001F7E2 BUY = RSI rising + {V1_FAST} above {SMC_INTERVAL}")
    body = rules + "\n\n" + "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {read.rsi:.1f}" for w, _, read, _, _, _ in hits if read.rsi is not None)
    return title, body, short


ObHit = Tuple[Watch, float, OrderBlockRead, Optional[float], bool]  # watch, price, verdict, 30m RSI, BUY?


def build_order_block_message(hits: Sequence[ObHit], settings: Settings,
                              now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text) for the coins whose price is back in a fresh strong bullish order block (READY). A BUY when
    this candle is the confirmation (green, in the zone, closing at or above its bottom), the 1h RSI is rising and the 30m RSI is above
    the 1h RSI. BUY coins first, then the most recent retest."""
    hits = sorted(hits, key=lambda h: (not h[4], h[2].touch_ago or 0, h[0].symbol))
    buys = sum(1 for h in hits if h[4])
    parts = ([f"{buys} BUY"] if buys else []) + ([f"{len(hits) - buys} READY"] if len(hits) > buys else [])
    icon = "\u2705" if buys else "\u23F3"  # (no backslash inside an f-string: Python 3.9 to 3.11 reject it)
    title = f"{icon} Order Block \u00B7 " + " \u00B7 ".join(parts)
    blocks: List[str] = []
    for w, price, read, rsi_30m, buy in hits:
        mark = "\u2705 BUY" if buy else "\u23F3 READY"
        bottom, top = _fmt_level(read.bottom or 0.0, w.symbol), _fmt_level(read.top or 0.0, w.symbol)
        touched = "now" if not read.touch_ago else f"{read.touch_ago}h ago"
        blocks.append("\n".join([
            f"{mark}  {w.symbol}   \U0001F4B5 {_fmt_price(price, w.symbol)}",
            f"     Zone {bottom} - {top}",
            f"     Stop under {bottom}",
            f"     {OB_INTERVAL} RSI {_fmt_rsi(read.rsi)} \u2502 {V1_FAST} {_fmt_rsi(rsi_30m, 1)}",
            f"     Touched {touched} \u2502 move +{read.move_pct or 0.0:.1f}%"]))
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    gap = " + gap" if settings.ob_need_gap else ""
    rules = (f"\U0001F9F1 {OB_INTERVAL} block, move {settings.ob_min_move_pct:g}%+{gap}\n"
             f"\U0001F501 first return to the zone\n"
             f"\U0001F7E2 BUY = green in zone + RSI up\n"
             f"     + {V1_FAST} RSI above {OB_INTERVAL}")
    body = rules + "\n\n" + "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {_fmt_level(read.bottom or 0.0)}-{_fmt_level(read.top or 0.0)}"
                      for w, _, read, _, _ in hits)
    return title, body, short


PaHit = Tuple[Watch, PriceActionRead]
PA_MARKS = {"strong": "\U0001F4AA STRONG BUY", "buy": "\u2705 BUY", "ready": "\u23F3 READY"}


def build_price_action_message(hits: Sequence[PaHit], settings: Settings,
                               now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text) for the coins at a Price Action support: STRONG BUY first, then BUY, then READY, then the
    lowest 1h RSI. Each coin shows the support it is at, whether the 1d / 4h / 1h levels line up, the 4h ADX, the trends and the target."""
    hits = sorted(hits, key=lambda h: (PA_STATUS_RANK.get(h[1].status or "ready", 3), h[1].rsi or 0.0, h[0].symbol))
    counts = [(status, sum(1 for _, read in hits if read.status == status)) for status in ("strong", "buy", "ready")]
    parts = [f"{n} {PA_MARKS[status].split(' ', 1)[1]}" for status, n in counts if n]
    best = hits[0][1].status if hits else "ready"
    icon = PA_MARKS.get(best or "ready", PA_MARKS["ready"]).split(" ", 1)[0]
    title = f"{icon} Price Action \u00B7 " + " \u00B7 ".join(parts)
    blocks: List[str] = []
    for w, read in hits:
        zone = read.zone
        lines = [f"{PA_MARKS.get(read.status or 'ready')}  {w.symbol}   \U0001F4B5 {_fmt_level(read.price or 0.0, w.symbol)}"]
        if zone is not None:
            lines.append(f"     Support {_fmt_level(zone.bottom, w.symbol)} - {_fmt_level(zone.top, w.symbol)}")
        levels = (f"Levels line up ({read.spread_pct:.1f}%)" if read.aligned
                  else f"Levels apart ({read.spread_pct:.1f}%)" if read.spread_pct is not None else "Levels apart")
        lines.append(f"     {levels} \u2502 ADX {_fmt_rsi(read.adx, 0)}")
        trends = " ".join(f"{iv}{TREND_ICONS.get(trend, TREND_ICONS[None])}" for iv, trend in read.trends)
        lines.append(f"     {OB_INTERVAL} RSI {_fmt_rsi(read.rsi)} \u2502 {trends}")
        if read.resistance is not None and read.price:
            target = read.resistance.bottom
            lines.append(f"     Target {_fmt_level(target, w.symbol)} ({(target / read.price - 1) * 100:+.1f}%)")
        blocks.append("\n".join(lines))
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    rules = (f"\U0001F9ED 1d support (engulfing first) > 4h > 1h\n"
             f"\U0001F3AF 1h RSI {settings.pa_rsi_low:g}-{settings.pa_rsi_high:g}"
             f" (1h down: {settings.pa_down_rsi_low:g}-{settings.pa_down_rsi_high:g})\n"
             f"\u2705 BUY = levels within {settings.pa_align_pct:g}%\n"
             f"\U0001F4AA STRONG = + 4h ADX under {settings.pa_adx_max:g}")
    body = rules + "\n\n" + "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {(read.status or 'ready').upper()}" for w, read in hits)
    return title, body, short


V1Hit = Tuple[Watch, float, float, Context, bool]  # watch, 1h RSI, price, context (1d trend, 1h trend, 30m RSI, 7d gain), BUY?


def build_v1_scalping_message(hits: Sequence[V1Hit], settings: Settings,
                              now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """Returns (title, full_text, short_text) for the coins that follow the four V1 Scalping rules: BUY when the smoothed
    Heiken Ashi candle is also green on 1h and 30m, else READY. BUY coins first, then lowest 1h RSI first."""
    hits = sorted(hits, key=lambda h: (not h[4], h[1]))
    buys = sum(1 for h in hits if h[4])
    parts = ([f"{buys} BUY"] if buys else []) + ([f"{len(hits) - buys} READY"] if len(hits) > buys else [])
    icon = "\u2705" if buys else "\u23F3"  # (no backslash inside an f-string: Python 3.9 to 3.11 reject it)
    title = f"{icon} V1 Scalping \u00B7 " + " \u00B7 ".join(parts)
    blocks: List[str] = []
    for w, rsi, price, ctx, buy in hits:
        lines = _coin_lines(w, rsi, price, ctx)
        lines[0] += "  \u2705 BUY" if buy else "  \u23F3 READY"
        blocks.append("\n".join(lines))
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    rules = (f"{TREND_ICONS[UPTREND]} {V1_MAIN} + {V1_HIGHER} uptrend\n"
             f"\U0001F3AF {V1_MAIN} RSI {settings.v1_scalping_rsi_low:g}-{settings.v1_scalping_rsi_high:g}"
             f" \u00B7 {V1_FAST} above {V1_MAIN}\n"
             f"\U0001F7E2 BUY = {V1_MAIN} RSI up + HA green {V1_MAIN}/{V1_FAST}")
    body = rules + "\n\n" + "\n\n".join(blocks) + f"\n\n\U0001F552 Checked {stamp}"
    short = ", ".join(f"{w.symbol} {rsi:.1f}" for w, rsi, _, _, _ in hits)
    return title, body, short


def _fmt_change(pct: Optional[float]) -> str:
    if pct is None:
        return "n/a"
    return f"{pct:+.1f}%" if abs(pct) < 10 else f"{pct:+.0f}%"


def build_snapshot_message(rows: Sequence[SnapshotRow], checked: int, failed: int,
                           fear_greed: Optional[FearGreed] = None,
                           now: Optional[datetime] = None) -> Tuple[str, str, str]:
    """😟 Market is in Fear (25), then one block per coin, lowest RSI (own interval) first:
         BTCUSDT - $87,650.12
         30m 45.10📈 │ 1h 47.03📈 │ 4h 54.36📉
         1h +0.4% │ 4h -1.2% │ 1d +3.5% │ 7d -10%"""
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    rows = sorted(rows, key=lambda r: (r.sort_rsi is None, r.sort_rsi or 0.0, r.symbol))
    title = f"\U0001F4CA Spot snapshot \u00B7 {checked} coins"
    head: List[str] = []
    if fear_greed is not None:
        icon = FEAR_GREED_ICONS.get(fear_greed.label.lower(), "\U0001F9ED")
        head.append(f"{icon} Market is in {fear_greed.label} ({fear_greed.value})")
    blocks = ["\n".join(head)] if head else []
    for r in rows:
        name = r.symbol
        price = f" - {_fmt_price(r.price, r.symbol)}" if r.price is not None else ""
        rsi = " \u2502 ".join(f"{iv} {_fmt_rsi(v)}{TREND_ICONS[t]}" for iv, v, t in r.frames)
        change = " \u2502 ".join(f"{label} {_fmt_change(pct)}" for label, pct in r.changes)
        blocks.append("\n".join(line for line in (name + price, rsi, change) if line))
    if not rows:
        blocks.append("No coin could be checked (Binance unreachable?).")
    elif failed:
        blocks.append(f"\u2754 {failed} coin(s) could not be checked")
    blocks.append(f"\U0001F552 {stamp}")
    short = ", ".join(f"{r.symbol} {_fmt_rsi(r.sort_rsi, 1)}" for r in rows) or "none"
    return title, "\n\n".join(blocks), short


FEAR_GREED_ICONS = {"extreme fear": "\U0001F631", "fear": "\U0001F61F", "neutral": "\U0001F610",
                    "greed": "\U0001F642", "extreme greed": "\U0001F911"}  # scream / worried / neutral / smile / money


def build_fear_greed_message(fg: FearGreed, now: Optional[datetime] = None) -> Tuple[str, str, str]:
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    icon = FEAR_GREED_ICONS.get(fg.label.lower(), "\U0001F9ED")  # compass if the class is new
    title = f"{icon} Fear & Greed {fg.value} \u00B7 {fg.label}"
    past = [f"{name} {value}" for name, value in (("Yesterday", fg.yesterday), ("Last week", fg.week_ago))
            if value is not None]
    lines = [" \u2502 ".join(past)] if past else []
    lines.append("Crypto market, alternative.me")
    body = "\n".join(lines) + f"\n\n\U0001F552 {stamp}"
    return title, body, f"Fear & Greed {fg.value} {fg.label}"


def build_battery_message(threshold: int, percent: Optional[int], remaining: Optional[str],
                          now: Optional[datetime] = None) -> Tuple[str, str]:
    """Mac battery alert, sent by lidwatch.sh (server mode) when the battery drops to a threshold."""
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    title = f"\U0001FAAB Mac battery {threshold}%"
    lines = [f"MacBook at {percent if percent is not None else threshold}%, on battery."]
    if remaining:
        lines.append(f"About {remaining} left.")
    lines.append("Plug in the charger.")
    return title, "\n".join(lines) + f"\n\n\U0001F552 {stamp}"


def _int_in_range(text: str, low: int, high: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if not low <= value <= high:
        raise argparse.ArgumentTypeError(f"must be {low}..{high}, got {value}")
    return value


def _threshold_arg(text: str) -> int:
    return _int_in_range(text, 1, 100)


def _battery_now_arg(text: str) -> int:
    return _int_in_range(text, 0, 100)


def _remaining_arg(text: str) -> str:
    if not re.fullmatch(r"\d{1,2}:\d{2}", text):
        raise argparse.ArgumentTypeError(f"expected H:MM, got {text!r}")
    return text


def run_check(
    settings: Settings,
    notifier: Optional[Notifier],
    state: Dict[str, Dict[str, Any]],
    fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
    sleep: Callable[[float], None] = time.sleep,
) -> Tuple[Dict[str, Dict[str, Any]], int]:
    """Checks every coin, then sends up to SIX notifications (never one per coin):
      1. the RSI range alert: every coin whose RSI is inside its range;
      2. the RSI level alert (if enabled): every coin whose RSI is at rsi_level +/- tolerance AND in an uptrend
         AND whose leading RSI is above its RSI AND whose 7-day gain is above rsi_level_min_gain_7d;
      3. the V1 Scalping strategy (if alerts.strategies and alerts.v1_scalping are on): every coin whose 1h and
         1d trends are up, 1h RSI is inside v1_scalping_rsi_low..high and 30m RSI is above the 1h RSI;
      4. the SMC strategy (if alerts.strategies and alerts.smc are on): every coin whose 1h RSI is inside smc_rsi_low..high
         and whose latest 1h candle makes a real lower low than the previous swing low while its RSI is higher than it was there: READY.
         BUY when the RSI is also rising on that candle and the 30m RSI is above the 1h RSI;
      5. the Order Block strategy (if alerts.strategies and alerts.order_block are on): every coin whose price is back in a fresh strong
         bullish order block on 1h (READY); BUY when this candle is the green confirmation in the zone, the RSI is rising and the 30m RSI
         is above the 1h RSI. A new block, or READY turning BUY, is a new entry with its own push count;
      6. the Price Action strategy (if alerts.strategies and alerts.price_action are on): every coin at a 1d support refined on 4h and 1h
         with its 1h RSI in the band: READY, BUY when the three levels line up, STRONG BUY when the 4h ADX also says consolidation.
    A coin is pushed on up to settings.max_alerts_per_entry runs in a row while its condition holds (3 by
    default, 1 with alert_once_per_entry, 0 = every run), counted per alert type in its state ("alerts");
    the count restarts when the condition ends. A failed push is not counted.
    Returns (new_state, failure_count). notifier=None means dry run."""
    new_state: Dict[str, Dict[str, Any]] = {}
    hits: List[Hit] = []
    level_hits: List[LevelHit] = []
    v1_hits: List[V1Hit] = []
    smc_hits: List[SmcHit] = []
    ob_hits: List[ObHit] = []
    pa_hits: List[PaHit] = []
    failures = 0
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    trends: Dict[Tuple[str, str], Optional[str]] = {}  # one trend fetch per coin per run
    leading: Dict[Tuple[str, str, int], Optional[float]] = {}  # one leading-RSI fetch per coin per run
    limit = settings.max_alerts_per_entry

    def trend_of(w: Watch) -> Optional[str]:
        key = (w.market, w.symbol)
        if key not in trends:
            trends[key] = get_trend(w, settings, fetch)
        return trends[key]

    def leading_rsi_of(w: Watch) -> Optional[float]:
        key = (w.market, w.symbol, w.period)
        if key not in leading:
            leading[key] = get_rsi(replace(w, interval=settings.leading_rsi_interval), settings, fetch)
        return leading[key]

    def context_of(w: Watch, closes: Sequence[float]) -> Context:
        """Only called for coins that alert, so the extra fetches are made only for them."""
        return Context(trend=trend_of(w), trend_interval=settings.trend_interval,
                       own_interval=w.interval, own_trend=own_trend(closes, settings),
                       leading_interval=settings.leading_rsi_interval, leading_rsi=leading_rsi_of(w),
                       change_7d_pct=change_pct(closes, w.interval, 7))

    v1_candles: Dict[Tuple[str, str, str], Optional[Sequence[float]]] = {}  # one fetch per coin and interval

    def candles_on(w: Watch, interval: str) -> Optional[Sequence[float]]:
        """The coin's candles on `interval` for the V1 rule (RSI and trend both come from them), None when unreadable."""
        key = (w.market, w.symbol, interval)
        if key not in v1_candles:
            try:
                v1_candles[key] = fetch(replace(w, interval=interval), settings.use_closed_candle)
            except FetchError as exc:
                log.warning("%s %s candles unavailable: %s", w.symbol, interval, exc)
                v1_candles[key] = None
        return v1_candles[key]

    def rsi_on(w: Watch, interval: str, own_rsi: float) -> Optional[float]:
        """RSI on `interval`: the coin's own RSI when that is its timeframe (no fetch), else from that timeframe's candles."""
        if interval == w.interval:
            return own_rsi
        closes = candles_on(w, interval)
        return None if closes is None else _safe_rsi(closes, w.period)

    def trend_on(w: Watch, interval: str, own_closes: Sequence[float]) -> Optional[str]:
        """Price vs EMA trend_ema on `interval` (None: unreadable, or too few candles for the EMA)."""
        closes = own_closes if interval == w.interval else candles_on(w, interval)
        return None if closes is None else own_trend(closes, settings)

    def sha_on(w: Watch, interval: str, own_closes: Sequence[float]) -> Optional[bool]:
        """The smoothed Heiken Ashi candle on `interval`: True green, False red, None unknown."""
        candles = own_closes if interval == w.interval else candles_on(w, interval)
        return None if candles is None else smoothed_ha_green(candles)

    def rising_on(w: Watch, interval: str, own_closes: Sequence[float]) -> Optional[bool]:
        """Is the RSI on `interval` rising (latest above the previous candle's)? None: unknown."""
        candles = own_closes if interval == w.interval else candles_on(w, interval)
        return None if candles is None else rsi_rising(candles, w.period)

    def v1_skip(w: Watch, rsi: float, closes: Sequence[float]) -> Optional[str]:
        """None when every V1 Scalping rule holds, else why not."""
        return v1_scalping_check(settings, lambda: rsi_on(w, V1_MAIN, rsi), lambda: trend_on(w, V1_MAIN, closes),
                                 lambda: rsi_on(w, V1_FAST, rsi), lambda: trend_on(w, V1_HIGHER, closes))

    def level_skip(w: Watch, rsi: float, closes: Sequence[float]) -> Optional[str]:
        """For a coin at the RSI level: None when every level rule holds, else why it is skipped."""
        return level_skip_reason(settings, rsi, change_pct(closes, w.interval, 7),
                                 lambda: leading_rsi_of(w), lambda: trend_of(w))

    for i, watch in enumerate(settings.watches):
        if i:
            sleep(REQUEST_GAP_S)
        prev = state.get(watch.key, {})
        level_key = level_state_key(watch, settings)
        level_prev = state.get(level_key, {})
        v1_key = v1_scalping_state_key(watch, settings)
        v1_prev = state.get(v1_key, {})
        smc_key = smc_state_key(watch, settings)
        smc_prev = state.get(smc_key, {})
        ob_key = order_block_state_key(watch, settings)
        ob_prev = state.get(ob_key, {})
        pa_key = price_action_state_key(watch, settings)
        pa_prev = state.get(pa_key, {})
        try:
            closes = fetch(watch, settings.use_closed_candle)
            rsi = wilder_rsi(closes, watch.period)
        except (FetchError, ValueError) as exc:
            log.error("%s: %s", watch.label, exc)
            failures += 1
            if prev:
                new_state[watch.key] = prev  # keep last known state on transient failure
            if level_prev:
                new_state[level_key] = level_prev
            if v1_prev:
                new_state[v1_key] = v1_prev
            if smc_prev:
                new_state[smc_key] = smc_prev
            if ob_prev:
                new_state[ob_key] = ob_prev
            if pa_prev:
                new_state[pa_key] = pa_prev
            continue

        inside, _ = evaluate(rsi, watch, bool(prev.get("inside", False)))
        gain_7d = change_pct(closes, watch.interval, 7)
        log.info("%-28s RSI(%d)=%6.2f  7d %s  range %g-%g  %s", watch.label, watch.period, rsi,
                 "n/a" if gain_7d is None else f"{gain_7d:+.1f}%", watch.low, watch.high,
                 "INSIDE" if inside else "outside")
        inside = inside and settings.range_enabled  # range push off: never "inside", so it never alerts
        due = alert_due(inside, prev, limit)
        if due:
            hits.append((watch, rsi, closes[-1], context_of(watch, closes)))  # trend fetched only now
        elif inside:
            log.info("%-28s in range, already pushed %d time(s)", watch.label, alerts_sent(prev))
        new_state[watch.key] = condition_state(inside, prev, due, rsi, now_iso)

        if settings.level_enabled:
            active = False  # at the level AND every level rule holds
            if at_level(rsi, settings):
                skip = level_skip(watch, rsi, closes)
                active = skip is None
                log.info("%-28s at RSI level %g: %s", watch.label, settings.rsi_level,
                         "ALERT" if active else f"skip, {skip}")
            due = alert_due(active, level_prev, limit)
            if due:
                level_hits.append((watch, rsi, closes[-1], context_of(watch, closes)))
            new_state[level_key] = condition_state(active, level_prev, due, rsi, now_iso)

        if settings.v1_scalping_push:
            skip = v1_skip(watch, rsi, closes)
            active = skip is None  # the four V1 Scalping rules hold: READY; BUY when the 1h RSI is rising and the candle is green on 1h and 30m too
            buy = (active and rising_on(watch, V1_MAIN, closes) is True and sha_on(watch, V1_MAIN, closes) is True
                   and sha_on(watch, V1_FAST, closes) is True)
            status = None if not active else ("buy" if buy else "ready")
            log.info("%-28s V1 Scalping: %s", watch.label, status.upper() if status else f"skip, {skip}")
            # READY turning into BUY (or back) is a new entry with its own push count, so the BUY moment is never silent
            counted = v1_prev if v1_prev.get("status") == status else {}
            due = alert_due(active, counted, limit)
            if due:
                rsi_1h = rsi_on(watch, V1_MAIN, rsi)
                ctx = Context(trend=UPTREND, trend_interval=V1_HIGHER, own_interval=V1_MAIN, own_trend=UPTREND,
                              leading_interval=V1_FAST, leading_rsi=rsi_on(watch, V1_FAST, rsi),
                              change_7d_pct=change_pct(closes, watch.interval, 7))
                v1_hits.append((watch, rsi_1h, closes[-1], ctx, buy))  # passed, so every value above is known
            new_state[v1_key] = {**condition_state(active, counted, due, rsi, now_iso), "status": status}

        if settings.smc_push:
            candles_1h = closes if watch.interval == SMC_INTERVAL else candles_on(watch, SMC_INTERVAL)
            read = smc_read(settings, candles_1h, watch.period) if candles_1h is not None else SmcRead(
                False, f"{SMC_INTERVAL} candles unavailable", None)
            rsi_30m = rsi_on(watch, V1_FAST, rsi) if read.ok else None
            buy = smc_is_buy(read, rsi_30m)
            status = None if not read.ok else ("buy" if buy else "ready")
            log.info("%-28s SMC: %s", watch.label, status.upper() if status else f"skip, {read.reason}")
            counted = smc_prev if smc_prev.get("status") == status else {}  # READY turning BUY is a new entry with its own push count
            due = alert_due(read.ok, counted, limit)
            if due:
                smc_hits.append((watch, closes[-1], read, change_pct(candles_1h, SMC_INTERVAL, 7), rsi_30m, buy))
            new_state[smc_key] = {**condition_state(read.ok, counted, due, rsi, now_iso), "status": status}

        if settings.order_block_push:
            candles_1h = closes if watch.interval == OB_INTERVAL else candles_on(watch, OB_INTERVAL)
            ob = (order_block_read(settings, candles_1h, watch.period) if candles_1h is not None
                  else OrderBlockRead(False, f"{OB_INTERVAL} candles unavailable"))
            rsi_30m = rsi_on(watch, V1_FAST, rsi) if ob.ok else None
            buy = order_block_is_buy(ob, rsi_30m)
            status = None if not ob.ok else ("buy" if buy else "ready")
            zone = order_block_zone_id(ob)
            log.info("%-28s Order Block: %s", watch.label, f"{status.upper()} {zone}" if status else f"skip, {ob.reason}")
            # a new block, or READY turning BUY (or back), is a new entry with its own push count
            counted = ob_prev if ob_prev.get("status") == status and ob_prev.get("zone") == zone else {}
            due = alert_due(ob.ok, counted, limit)
            if due:
                ob_hits.append((watch, closes[-1], ob, rsi_30m, buy))
            new_state[ob_key] = {**condition_state(ob.ok, counted, due, rsi, now_iso), "status": status, "zone": zone}

        if settings.price_action_push:
            def frame(interval: str, w: Watch = watch, own: Sequence[float] = closes) -> Optional[Sequence[float]]:
                return own if w.interval == interval else candles_on(w, interval)
            candles_1h = frame("1h")
            pa = (price_action_read(settings, candles_1h, lambda: frame("4h"), lambda: frame("1d"), watch.period)
                  if candles_1h is not None else PriceActionRead(False, "1h candles unavailable"))
            status = pa.status if pa.ok else None
            zone = price_action_zone_id(pa) if pa.ok else None
            log.info("%-28s Price Action: %s", watch.label, f"{status.upper()} {zone}" if status else f"skip, {pa.reason}")
            # a new support, or a status change (READY / BUY / STRONG BUY), is a new entry with its own push count
            counted = pa_prev if pa_prev.get("status") == status and pa_prev.get("zone") == zone else {}
            due = alert_due(pa.ok, counted, limit)
            if due:
                pa_hits.append((watch, pa))
            new_state[pa_key] = {**condition_state(pa.ok, counted, due, rsi, now_iso), "status": status, "zone": zone}

    if hits and notifier is not None:
        title, text, short = build_message(hits)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_RANGE)
            log.info("notified %d coin(s): %s", len(hits), short)
        except NotifyError as exc:
            log.error("notification failed, will retry next run: %s", exc)
            failures += 1
            for watch, _, _, _ in hits:  # not counted, so the next run tries again
                _unmark_alert(new_state[watch.key])
    elif settings.range_enabled and not hits:
        log.info("no coins in range")

    if level_hits and notifier is not None:
        title, text, short = build_level_message(level_hits, settings)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_LEVEL)
            log.info("level alert sent for %d coin(s): %s", len(level_hits), short)
        except NotifyError as exc:
            log.error("level notification failed, will retry next run: %s", exc)
            failures += 1
            for watch, _, _, _ in level_hits:
                _unmark_alert(new_state[level_state_key(watch, settings)])
    elif settings.level_enabled and not level_hits:
        log.info("no coins at RSI level %g passing the level rules", settings.rsi_level)

    if v1_hits and notifier is not None:
        title, text, short = build_v1_scalping_message(v1_hits, settings)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_STRATEGY)
            log.info("V1 Scalping alert sent for %d coin(s): %s", len(v1_hits), short)
        except NotifyError as exc:
            log.error("V1 Scalping notification failed, will retry next run: %s", exc)
            failures += 1
            for hit in v1_hits:
                _unmark_alert(new_state[v1_scalping_state_key(hit[0], settings)])
    elif settings.v1_scalping_push and not v1_hits:
        log.info("no coin follows V1 Scalping")

    if smc_hits and notifier is not None:
        title, text, short = build_smc_message(smc_hits, settings)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_STRATEGY)
            log.info("SMC alert sent for %d coin(s): %s", len(smc_hits), short)
        except NotifyError as exc:
            log.error("SMC notification failed, will retry next run: %s", exc)
            failures += 1
            for hit in smc_hits:
                _unmark_alert(new_state[smc_state_key(hit[0], settings)])
    elif settings.smc_push and not smc_hits:
        log.info("no coin has an SMC signal")

    if ob_hits and notifier is not None:
        title, text, short = build_order_block_message(ob_hits, settings)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_STRATEGY)
            log.info("Order Block alert sent for %d coin(s): %s", len(ob_hits), short)
        except NotifyError as exc:
            log.error("Order Block notification failed, will retry next run: %s", exc)
            failures += 1
            for hit in ob_hits:
                _unmark_alert(new_state[order_block_state_key(hit[0], settings)])
    elif settings.order_block_push and not ob_hits:
        log.info("no coin is retesting a strong order block")

    if pa_hits and notifier is not None:
        title, text, short = build_price_action_message(pa_hits, settings)
        try:
            notifier.send(title, text, short, group=BARK_GROUP_STRATEGY)
            log.info("Price Action alert sent for %d coin(s): %s", len(pa_hits), short)
        except NotifyError as exc:
            log.error("Price Action notification failed, will retry next run: %s", exc)
            failures += 1
            for hit in pa_hits:
                _unmark_alert(new_state[price_action_state_key(hit[0], settings)])
    elif settings.price_action_push and not pa_hits:
        log.info("no coin is at a Price Action support")

    return new_state, failures


DAILY_TREND_KEY = "__daily_trend__"


def collect_uptrend(settings: Settings, fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
                    sleep: Callable[[float], None] = time.sleep) -> Tuple[List[UptrendCoin], int, int]:
    """Returns ([(symbol, rsi)] for coins in an uptrend, checked_count, failed_count).
    rsi is the coin's own RSI (interval/period from its watch), None if that fetch failed;
    an RSI failure does not count as a failed coin."""
    uptrend: List[UptrendCoin] = []
    failed = 0
    symbols_seen = set()
    for i, watch in enumerate(settings.watches):
        if watch.symbol in symbols_seen:
            continue
        symbols_seen.add(watch.symbol)
        if i:
            sleep(REQUEST_GAP_S)
        trend, fetch_failed = fetch_trend(watch, settings, fetch)
        log.info("%-12s trend (%s EMA %d): %s", watch.symbol, settings.trend_interval, settings.trend_ema,
                 {UPTREND: "UP", DOWNTREND: "down"}.get(trend, "unknown"))
        if fetch_failed:
            failed += 1
        elif trend == UPTREND:
            sleep(REQUEST_GAP_S)  # second klines call for this coin
            uptrend.append((watch.symbol, get_rsi(watch, settings, fetch)))
    return uptrend, len(symbols_seen), failed


def _due_slot(times: Sequence[Tuple[int, int]], last_slot: Optional[str], now: datetime) -> Optional[str]:
    """The latest of `times` that has already passed today, as "YYYY-MM-DD HH:MM", unless it is `last_slot`
    (already sent). It stays due until sent, so a run after a sleeping Mac catches up once, never twice."""
    passed = sorted(t for t in times if t <= (now.hour, now.minute))
    if not passed:
        return None
    hour, minute = passed[-1]
    slot = f"{now.date().isoformat()} {hour:02d}:{minute:02d}"
    return None if last_slot == slot else slot


def due_trend_slot(settings: Settings, state: Dict[str, Any], now: datetime) -> Optional[str]:
    """The trend list is sent once per configured local time (daily_trend_times, e.g. 00:00 and 12:00).
    Returns the slot id ("YYYY-MM-DD HH:MM") that is due now, or None. Only the latest slot that has
    already passed today counts, and it is due until it has been sent, so a Mac that was asleep at the
    exact minute catches up on the next run (a missed 00:00 never turns into two pushes)."""
    if not settings.daily_trend_enabled:
        return None
    return _due_slot(settings.daily_trend_times, state.get(DAILY_TREND_KEY, {}).get("last_slot"), now)


def send_daily_trend(settings: Settings, notifier: Notifier, now: datetime,
                     fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
                     sleep: Callable[[float], None] = time.sleep) -> bool:
    """Returns True if delivered."""
    uptrend, checked, failed = collect_uptrend(settings, fetch, sleep)
    if failed == checked:
        log.error("daily trend: no coin could be checked; will retry next run")
        return False
    title, body, short = build_trend_message(uptrend, checked, failed, now)
    try:
        notifier.send(title, body, short, group=BARK_GROUP_TREND)
    except NotifyError as exc:
        log.error("daily trend notification failed, will retry next run: %s", exc)
        return False
    log.info("daily trend sent: %s", short)
    return True


TICKER_MAX_SYMBOLS = 100  # Binance rejects a ticker call with more symbols than this
SNAPSHOT_CHANGE_WINDOWS = (("1h", 60), ("4h", 240), ("1d", 1440), ("7d", 10080))  # label, minutes
TICKER_ENDPOINTS = (
    "https://api.binance.com/api/v3/ticker",          # rolling-window price change (spot)
    "https://data-api.binance.vision/api/v3/ticker",  # public-data mirror, fallback
)
INTERVAL_ORDER = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M")


def parse_rolling_changes(raw: bytes) -> Dict[str, float]:
    """Binance /api/v3/ticker (type MINI) -> {symbol: % change from openPrice to lastPrice}."""
    try:
        rows = json.loads(raw)
        out = {}
        for row in rows:
            open_price, last = float(row["openPrice"]), float(row["lastPrice"])
            if open_price > 0:
                out[str(row["symbol"])] = (last / open_price - 1.0) * 100.0
        return out
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError, ValueError) as exc:
        raise FetchError(f"unexpected ticker payload: {type(exc).__name__}: {exc}") from None


def fetch_rolling_changes(symbols: Sequence[str], window: str) -> Dict[str, float]:
    """Price change over the last `window` (1h, 4h, 1d, 7d) for many spot symbols in one call, the same
    rolling figure the Binance app shows. One unknown symbol makes Binance reject the whole call."""
    params = urllib.parse.urlencode({"symbols": json.dumps(list(symbols), separators=(",", ":")),
                                     "windowSize": window, "type": "MINI"})
    errors = []
    for base in TICKER_ENDPOINTS:
        req = urllib.request.Request(f"{base}?{params}", headers={"User-Agent": USER_AGENT})
        try:
            return parse_rolling_changes(http_request(req))
        except FetchError as exc:
            errors.append(f"{urllib.parse.urlparse(base).netloc}: {exc}")
    raise FetchError("; ".join(errors))


def change_minutes(closes: Sequence[float], interval: str, minutes: int) -> Optional[float]:
    """Fallback price change from candles: last close vs the close `minutes` of candles earlier.
    None when the interval is longer than the window or there is too little history."""
    step = _INTERVAL_MINUTES.get(interval)
    if step is None or minutes < step:
        return None
    back = minutes // step
    if len(closes) <= back or not closes[-1 - back]:
        return None
    return (closes[-1] / closes[-1 - back] - 1.0) * 100.0


def snapshot_intervals(watch: Watch, settings: Settings, extra: Sequence[str] = ()) -> List[str]:
    """leading_rsi_interval, the coin's own interval and trend_interval (30m, 1h, 4h), plus any `extra` ones
    (the website adds V1_INTERVALS), fastest first."""
    wanted = {settings.leading_rsi_interval, watch.interval, settings.trend_interval, *extra}
    return sorted(wanted, key=INTERVAL_ORDER.index)


def snapshot_changes(symbols: Sequence[str], fetch_changes: Callable[[Sequence[str], str], Dict[str, float]],
                     sleep: Callable[[float], None]) -> Dict[str, Dict[str, float]]:
    """{window: {symbol: %}}, at most TICKER_MAX_SYMBOLS symbols per call. A failed call leaves its coins out
    of that window (they then use their candles)."""
    out: Dict[str, Dict[str, float]] = {}
    if not symbols:
        return out
    for i, (label, _) in enumerate(SNAPSHOT_CHANGE_WINDOWS):
        if i:
            sleep(REQUEST_GAP_S)
        merged: Dict[str, float] = {}
        for start in range(0, len(symbols), TICKER_MAX_SYMBOLS):
            if start:
                sleep(REQUEST_GAP_S)
            try:
                merged.update(fetch_changes(symbols[start:start + TICKER_MAX_SYMBOLS], label))
            except FetchError as exc:
                log.warning("%s price change from the ticker unavailable for %d coins, using candles: %s", label,
                            len(symbols[start:start + TICKER_MAX_SYMBOLS]), exc)
        if merged:
            out[label] = merged
    return out


def _safe_rsi(closes: Sequence[float], period: int) -> Optional[float]:
    try:
        return wilder_rsi(closes, period)
    except (ValueError, IndexError, AssertionError):  # too few candles
        return None


def snapshot_frames(watch: Watch, settings: Settings, fetch: Callable[[Watch, bool], List[float]],
                    sleep: Callable[[float], None], extra: Sequence[str] = ()
                    ) -> Tuple[List[Frame], Optional[Sequence[float]]]:
    """One coin: RSI + trend on each snapshot interval (one klines call each, `REQUEST_GAP_S` apart).
    Returns (frames, the coin's own-interval candles or None when that fetch failed)."""
    frames: List[Frame] = []
    own: Optional[Sequence[float]] = None
    for iv in snapshot_intervals(watch, settings, extra):
        sleep(REQUEST_GAP_S)
        try:
            closes = fetch(replace(watch, interval=iv), settings.use_closed_candle)
        except FetchError as exc:
            log.warning("%s %s candles unavailable: %s", watch.symbol, iv, exc)
            frames.append((iv, None, None))
            continue
        if iv == watch.interval:
            own = closes
        frames.append((iv, _safe_rsi(closes, watch.period), own_trend(closes, settings)))
    return frames, own


def collect_snapshot(settings: Settings, fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
                     sleep: Callable[[float], None] = time.sleep,
                     fetch_changes: Callable[[Sequence[str], str], Dict[str, float]] = fetch_rolling_changes,
                     ) -> Tuple[List[SnapshotRow], int, int]:
    """Every coin's RSI + trend on each snapshot interval (one klines call each), price, price changes
    (one ticker call per window for all spot coins).
    Returns (rows, checked_count, failed_count). A coin is failed (left out) only when no RSI could be computed."""
    watches: List[Watch] = []
    for watch in settings.watches:
        if watch.symbol not in {w.symbol for w in watches}:
            watches.append(watch)
    changes = snapshot_changes([w.symbol for w in watches if w.market == "spot"], fetch_changes, sleep)
    rows: List[SnapshotRow] = []
    failed = 0
    for watch in watches:
        frames, own = snapshot_frames(watch, settings, fetch, sleep)
        if all(rsi is None for _, rsi, _ in frames):
            failed += 1
            continue
        coin_changes = []
        for label, minutes in SNAPSHOT_CHANGE_WINDOWS:
            pct = changes.get(label, {}).get(watch.symbol) if watch.market == "spot" else None
            if pct is None and own:
                pct = change_minutes(own, watch.interval, minutes)
            coin_changes.append((label, pct))
        rows.append(SnapshotRow(
            symbol=watch.symbol,
            price=own[-1] if own else None,
            frames=tuple(frames),
            changes=tuple(coin_changes),
            sort_rsi=next((rsi for iv, rsi, _ in frames if iv == watch.interval), None)))
    return rows, len(watches), failed


def send_snapshot(settings: Settings, notifier: Notifier, now: datetime,
                  fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
                  sleep: Callable[[float], None] = time.sleep,
                  fetch_changes: Callable[[Sequence[str], str], Dict[str, float]] = fetch_rolling_changes,
                  fetch_fg: Callable[[], FearGreed] = fetch_fear_greed) -> bool:
    """On-demand push with the market mood and every coin. Sent even when every coin failed, so a request
    from the phone always gets an answer. Returns True if delivered and at least one coin was checked."""
    try:
        fg: Optional[FearGreed] = fetch_fg()
    except FetchError as exc:
        log.warning("Fear & Greed unavailable for the snapshot: %s", exc)
        fg = None
    rows, checked, failed = collect_snapshot(settings, fetch, sleep, fetch_changes)
    title, body, short = build_snapshot_message(rows, checked, failed, fg, now)
    try:
        notifier.send(title, body, short, group=BARK_GROUP_SNAPSHOT)
    except NotifyError as exc:
        log.error("snapshot notification failed: %s", exc)
        return False
    log.info("snapshot sent (%d of %d coins): %s", len(rows), checked, short)
    return bool(rows)


FEAR_GREED_KEY = "__fear_greed__"


def pk_now() -> datetime:
    """Current Pakistan time (naive), whatever the machine's time zone (a GitHub runner is UTC)."""
    return datetime.now(PKT).replace(tzinfo=None)


def fear_greed_day(settings: Settings, day: date) -> bool:
    """True on start_date and every `every_days` days after it (no saved state needed)."""
    offset = (day - settings.fear_greed_start).days
    return offset >= 0 and offset % settings.fear_greed_every_days == 0


def fear_greed_due_this_hour(settings: Settings, now: datetime) -> bool:
    """For an hourly scheduler without state (GitHub Actions): due when today is a send day and one of
    fear_greed_times is in this hour (minutes are ignored). `now` is Pakistan time."""
    return (settings.fear_greed_enabled and fear_greed_day(settings, now.date())
            and any(hour == now.hour for hour, _ in settings.fear_greed_times))


def due_fear_greed_slot(settings: Settings, state: Dict[str, Any], now: datetime) -> Optional[str]:
    """Mac (state.json): like due_trend_slot, on send days only. `now` is Pakistan time."""
    if not settings.fear_greed_enabled or not fear_greed_day(settings, now.date()):
        return None
    return _due_slot(settings.fear_greed_times, state.get(FEAR_GREED_KEY, {}).get("last_slot"), now)


def send_fear_greed(notifier: Notifier, now: datetime,
                    fetch: Callable[[], FearGreed] = fetch_fear_greed) -> bool:
    """Returns True if delivered."""
    try:
        fg = fetch()
    except FetchError as exc:
        log.error("Fear & Greed Index could not be fetched, will retry next run: %s", exc)
        return False
    title, body, short = build_fear_greed_message(fg, now)
    try:
        notifier.send(title, body, short, group=BARK_GROUP_FEAR_GREED)
    except NotifyError as exc:
        log.error("Fear & Greed notification failed, will retry next run: %s", exc)
        return False
    log.info("Fear & Greed sent: %s", short)
    return True


# --------------------------------------------------------------------------- one run (CLI and website share it)


@contextlib.contextmanager
def engine_lock(path: Optional[Path] = None, wait_s: float = 0.0) -> Iterator[bool]:
    """Holds an exclusive lock for one run (yields True), or yields False when another run holds it after `wait_s`.
    The website and a manual `python3 rsi_alert.py` therefore never check, push or write state.json at the same time."""
    handle = open(path or LOCK_PATH, "a+")
    got = False
    try:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.2)
        yield got
    finally:
        if got:
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


@dataclass
class RunPlan:
    """What one run works on: settings with the top coins added, the saved state (pruned to the coins in use) and
    the meta entries (`__...__` keys: top-coin ranking, last trend / Fear & Greed slots)."""
    settings: Settings
    state: Dict[str, Dict[str, Any]]
    meta: Dict[str, Any]
    top_failed: int


def prepare_run(settings: Settings, state_path: Optional[Path] = None,
                fetch_top: Callable[[], List[str]] = fetch_top_coins) -> RunPlan:
    state = load_state(state_path or STATE_PATH)
    meta = {k: v for k, v in state.items() if k.startswith("__")}
    settings, top_failed = with_top_coins(settings, meta, fetch=fetch_top)
    active_keys = {w.key for w in settings.watches}
    if settings.level_enabled:
        active_keys |= {level_state_key(w, settings) for w in settings.watches}
    if settings.v1_scalping_push:
        active_keys |= {v1_scalping_state_key(w, settings) for w in settings.watches}
    if settings.smc_push:
        active_keys |= {smc_state_key(w, settings) for w in settings.watches}
    if settings.order_block_push:
        active_keys |= {order_block_state_key(w, settings) for w in settings.watches}
    if settings.price_action_push:
        active_keys |= {price_action_state_key(w, settings) for w in settings.watches}
    state = {k: v for k, v in state.items() if k in active_keys}  # prune removed watches
    return RunPlan(settings, state, meta, top_failed)


def run_once(plan: RunPlan, notifier: Optional[Notifier], fetch: Callable[[Watch, bool], List[float]] = fetch_closes,
             sleep: Callable[[float], None] = time.sleep, no_daily: bool = False,
             state_path: Optional[Path] = None, save: bool = True) -> int:
    """One full run: the range / level / strategy pushes, the due trend list and Fear & Greed pushes, then the state is
    saved. `fetch` can be a cache the caller filled in parallel (the website does), so this does no network work of its own
    then. Returns the number of failures (0 = all fine). `notifier` None sends nothing; `save` False leaves state.json
    alone (a dry run)."""
    settings, meta = plan.settings, plan.meta
    if settings.paused:
        # Muted: coins are still checked and tracked (so nothing piles up to be sent on resume), but no push
        # goes out and each due scheduled push is recorded as done instead of sent late.
        log.info("notifications are paused (alerts.paused): checking and tracking, sending nothing")
    muted = settings.paused or notifier is None
    new_state, failures = run_check(settings, None if muted else notifier, plan.state, fetch, sleep)
    failures += plan.top_failed

    now = datetime.now()
    slot = None if no_daily else due_trend_slot(settings, meta, now)
    if slot:
        if muted or send_daily_trend(settings, notifier, now, fetch, sleep):
            meta[DAILY_TREND_KEY] = {"last_slot": slot}
        else:
            failures += 1
    pk = pk_now()
    fg_slot = None if no_daily else due_fear_greed_slot(settings, meta, pk)
    if fg_slot:
        if muted or send_fear_greed(notifier, pk):
            meta[FEAR_GREED_KEY] = {"last_slot": fg_slot}
        else:
            failures += 1
    new_state.update(meta)
    if save:
        try:
            save_state(new_state, state_path or STATE_PATH)
        except OSError as exc:
            log.error("could not save state (duplicate alerts possible next run): %s", exc)
            failures += 1
    return failures


# --------------------------------------------------------------------------- iPhone trigger (Mac only)
# The iPhone POSTs a word ("notify") to a secret ntfy topic; `--listen` (LaunchAgent, see trigger.sh)
# streams that topic and answers with a Bark push. ntfy only relays the word; replies go through Bark.

TRIGGER_COMMANDS = {"notify": "snapshot"}  # word sent from the phone (any case) -> action
TRIGGER_READ_TIMEOUT_S = 70   # ntfy sends a keepalive every 45 s; silence longer than this = dead stream
TRIGGER_MAX_AGE_S = 120       # older messages (e.g. sent while the Mac slept) are ignored
TRIGGER_MIN_GAP_S = 30        # at most one action per 30 s; extra requests in between are ignored
TRIGGER_BACKOFF_MIN_S = 5
TRIGGER_BACKOFF_MAX_S = 60
TRIGGER_LOG_PATH = LOG_DIR / "trigger.log"
TRIGGER_SINCE_ENV = "RSI_TRIGGER_SINCE"   # last message id, handed to the listener restarted with new code
TRIGGER_SINCE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
SCRIPT_PATH = Path(__file__).resolve()


def trigger_topic(env: Dict[str, str]) -> Tuple[str, str]:
    """(server, topic) the listener subscribes to, from NTFY_TRIGGER_TOPIC / NTFY_SERVER in .env."""
    topic = env.get("NTFY_TRIGGER_TOPIC") or ""
    server = (env.get("NTFY_SERVER") or DEFAULT_NTFY_SERVER).rstrip("/")
    if not topic:
        raise ConfigError("NTFY_TRIGGER_TOPIC is missing in .env "
                          "(run: python3 rsi_alert.py --new-ntfy-topic and use the name it prints)")
    if not NTFY_TOPIC_RE.fullmatch(topic):
        raise ConfigError("NTFY_TRIGGER_TOPIC may only contain letters, digits, - and _ (max 64 chars)")
    if topic == env.get("NTFY_TOPIC"):
        raise ConfigError("NTFY_TRIGGER_TOPIC must differ from NTFY_TOPIC (a reply must never trigger again)")
    if not server.startswith("https://"):
        raise ConfigError("NTFY_SERVER must start with https://")
    if len(topic) < 16:
        log.warning("NTFY_TRIGGER_TOPIC is short; anyone who guesses it can make the Mac send you pushes")
    return server, topic


@dataclass(frozen=True)
class TriggerMsg:
    id: str
    time: float   # unix seconds, set by the ntfy server
    text: str


def parse_trigger_line(line: bytes) -> Optional[TriggerMsg]:
    """One line of ntfy's JSON stream. Only "message" events count (not open / keepalive)."""
    try:
        event = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get("event") != "message":
        return None
    msg_id, sent, text = event.get("id"), event.get("time"), event.get("message")
    if not isinstance(msg_id, str) or not isinstance(sent, (int, float)) or isinstance(sent, bool):
        return None
    return TriggerMsg(msg_id, float(sent), text if isinstance(text, str) else "")


def trigger_command(text: str) -> Optional[str]:
    return TRIGGER_COMMANDS.get(text.strip().lower())


def _ntfy_stream(url: str) -> Iterator[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TRIGGER_READ_TIMEOUT_S) as resp:
        for line in resp:
            yield line


class CodeWatcher:
    """Tells the long-running listener when rsi_alert.py on disk was changed (and still compiles), so it can
    restart with the new code instead of answering requests with the old one."""

    def __init__(self, path: Path = SCRIPT_PATH) -> None:
        self.path = path
        self.seen = self._stamp()

    def _stamp(self) -> Optional[Tuple[int, int]]:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def changed(self) -> bool:
        stamp = self._stamp()
        if stamp is None or stamp == self.seen:
            return False
        self.seen = stamp
        try:
            compile(self.path.read_bytes(), str(self.path), "exec")
        except (OSError, SyntaxError, ValueError) as exc:
            log.error("%s changed but cannot be loaded (%s); keeping the running code", self.path.name, exc)
            return False
        return True


def restart_listener(since: str) -> None:
    """Replaces this process with a fresh `rsi_alert.py --listen` running the new code. Same PID, so launchd
    sees no exit; `since` makes the new one resume after the last message this one saw."""
    log.info("%s changed: restarting the listener with the new code", SCRIPT_PATH.name)
    logging.shutdown()
    os.execve(sys.executable, [sys.executable, str(SCRIPT_PATH), "--listen"],
              dict(os.environ, **{TRIGGER_SINCE_ENV: since}))


def listen(server: str, topic: str, on_command: Callable[[str], None],
           open_stream: Callable[[str], Iterable[bytes]] = _ntfy_stream,
           sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
           since: Optional[str] = None, code_changed: Callable[[], bool] = lambda: False,
           restart: Callable[[str], None] = restart_listener) -> None:
    """Runs forever: streams the trigger topic and calls on_command(action) for each recognised word.
    Reconnects with backoff, resuming after the last message seen so none is lost or handled twice.
    When code_changed() (checked on every line, so at least every keepalive) it calls restart(since) BEFORE
    handling that line: the restarted listener fetches it again and answers with the new code."""
    since = since or str(int(clock()))   # only messages from now on
    backoff = TRIGGER_BACKOFF_MIN_S
    last_action: Optional[float] = None
    while True:
        url = f"{server}/{topic}/json?since={urllib.parse.quote(since)}"
        try:
            log.info("listening for iPhone requests")
            for line in open_stream(url):
                backoff = TRIGGER_BACKOFF_MIN_S   # the server answered: the connection is good
                if code_changed():
                    restart(since)
                    return
                msg = parse_trigger_line(line)
                if msg is None:
                    continue
                since = msg.id
                action = trigger_command(msg.text)
                age = clock() - msg.time
                if action is None:
                    log.info("ignored request %r (known: %s)", msg.text[:40], ", ".join(TRIGGER_COMMANDS))
                elif age > TRIGGER_MAX_AGE_S:
                    log.info("ignored %r sent %d s ago (older than %d s)", msg.text.strip(), age, TRIGGER_MAX_AGE_S)
                elif last_action is not None and clock() - last_action < TRIGGER_MIN_GAP_S:
                    log.info("ignored %r: the last one was under %d s ago", msg.text.strip(), TRIGGER_MIN_GAP_S)
                else:
                    last_action = clock()
                    log.info("iPhone request %r -> %s", msg.text.strip(), action)
                    try:
                        on_command(action)
                    except Exception:  # one failed request must never stop the listener
                        log.exception("request %r failed", msg.text.strip())
            reason = "stream closed by the server"
        except (OSError, http.client.HTTPException, ValueError) as exc:  # URLError, timeouts, resets
            reason = _redact(f"{type(exc).__name__}: {exc}", topic)
        log.warning("trigger stream lost (%s); reconnecting in %d s", reason, backoff)
        sleep(backoff)
        backoff = min(backoff * 2, TRIGGER_BACKOFF_MAX_S)
        if code_changed():
            restart(since)
            return


TRIGGER_ACTION_NAMES = {"snapshot": "Spot snapshot"}
TRIGGER_ERROR_MAX_CHARS = 300


def _failure_notifier(env: Dict[str, str]) -> Optional[Notifier]:
    """The configured notifier, or plain Bark from BARK_KEY when config.json itself is what failed."""
    try:
        return Notifier.from_settings(load_settings(), env)
    except ConfigError:
        pass
    try:
        server, key = parse_bark_key(env.get("BARK_KEY") or "", env.get("BARK_SERVER") or DEFAULT_BARK_SERVER)
    except ConfigError:
        return None
    return Notifier(telegram=False, macos=False, bark=True, bark_server=server, bark_key=key)


def build_trigger_error_message(action: str, error: str, now: Optional[datetime] = None) -> Tuple[str, str, str]:
    name = TRIGGER_ACTION_NAMES.get(action, action)
    error = error if len(error) <= TRIGGER_ERROR_MAX_CHARS else error[:TRIGGER_ERROR_MAX_CHARS - 1] + "\u2026"
    stamp = (now or datetime.now()).strftime("%I:%M %p").lstrip("0")
    body = f"{error}\n\nDetails: trigger.log on the Mac\n\U0001F552 {stamp}"
    return f"\u26A0\uFE0F {name} failed", body, f"{name} failed: {error}"


def report_trigger_failure(action: str, exc: BaseException, env: Dict[str, str],
                           now: Optional[datetime] = None) -> None:
    """Tells the phone a request failed, so it never waits for an answer that is not coming."""
    error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, (ConfigError, FetchError)) else str(exc)
    for secret in (env.get("BARK_KEY"), env.get("NTFY_TRIGGER_TOPIC"), env.get("NTFY_TOPIC"),
                   env.get("TELEGRAM_BOT_TOKEN")):
        error = _redact(error, secret)
    notifier = _failure_notifier(env)
    if notifier is None:
        log.error("could not tell the phone: no working notifier (BARK_KEY missing or invalid)")
        return
    title, body, short = build_trigger_error_message(action, error, now)
    try:
        notifier.send(title, body, short, group=BARK_GROUP_SNAPSHOT)
        log.info("told the phone: %s", short)
    except NotifyError as exc2:
        log.error("could not tell the phone either: %s", exc2)


def run_trigger_action(action: str) -> None:
    """Reloads config.json and .env for every request, so edits apply without restarting the listener.
    Any failure is pushed to the phone (then re-raised for the log)."""
    try:
        settings = load_settings()
        notifier = Notifier.from_settings(settings, load_env())
        if action == "snapshot":
            send_snapshot(settings, notifier, datetime.now())
    except Exception as exc:
        try:
            report_trigger_failure(action, exc, load_env())
        except Exception:
            log.exception("could not report the failure to the phone")
        raise


def print_chat_ids(token: str) -> None:
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/getUpdates",
                                 headers={"User-Agent": USER_AGENT})
    try:
        data = json.loads(http_request(req))
    except (FetchError, json.JSONDecodeError) as exc:
        raise NotifyError(_redact(str(exc), token)) from None
    if not data.get("ok"):
        raise NotifyError(_redact(str(data.get("description", data)), token))
    chats: Dict[int, str] = {}
    for update in data.get("result", []):
        msg = update.get("message") or update.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name", "")
    if not chats:
        print("No messages found. Open your bot in Telegram, press Start or send it any message, then run again.")
    for chat_id, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}    ({name})")


def setup_logging(to_file: bool, path: Path = LOG_PATH) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    log.setLevel(logging.INFO)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    log.addHandler(console)
    if to_file:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(fmt)
        log.addHandler(file_handler)


def _preview_fear_greed(settings: Settings) -> int:
    """Dry run: log today's index and the schedule. Returns the number of failures (0 or 1)."""
    times = ", ".join(f"{h:02d}:{m:02d}" for h, m in settings.fear_greed_times)
    try:
        fg = fetch_fear_greed()
    except FetchError as exc:
        log.error("Fear & Greed preview failed: %s", exc)
        return 1
    log.info("Fear & Greed preview (sent at %s PKT every %d day(s) from %s): %s", times,
             settings.fear_greed_every_days, settings.fear_greed_start.isoformat(),
             build_fear_greed_message(fg)[2])
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Binance RSI range alerts")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="print RSI values; send and save nothing")
    group.add_argument("--test-notify", action="store_true", help="send a test notification")
    group.add_argument("--trend-now", action="store_true", help="send the uptrend list now (test)")
    group.add_argument("--fear-greed-now", action="store_true", help="send the Fear & Greed Index push now")
    group.add_argument("--fear-greed-due", action="store_true",
                       help="send the Fear & Greed push if a fear_greed time is in this hour (hourly GitHub workflow)")
    parser.add_argument("--no-daily", action="store_true",
                        help="skip the scheduled pushes, trend list and Fear & Greed (when another scheduler "
                             "sends them, e.g. GitHub Actions)")
    group.add_argument("--snapshot-now", action="store_true",
                       help="send Fear & Greed and every coin's 30m/1h/4h RSI + trend and price changes now")
    group.add_argument("--listen", action="store_true",
                       help="wait for \"notify\" on the NTFY_TRIGGER_TOPIC ntfy topic and answer with the snapshot "
                            "(runs forever; trigger.sh installs it as a LaunchAgent)")
    group.add_argument("--trigger-url", action="store_true",
                       help="print the ntfy URL the iPhone Shortcut posts \"notify\" to")
    group.add_argument("--new-ntfy-topic", action="store_true", help="print a new random private ntfy topic")
    group.add_argument("--get-chat-id", action="store_true", help="list Telegram chat ids that messaged your bot")
    group.add_argument("--battery-alert", type=_threshold_arg, metavar="THRESHOLD",
                       help="send the critical Mac battery push for THRESHOLD %% (used by lidwatch.sh)")
    parser.add_argument("--battery-now", type=_battery_now_arg, metavar="PERCENT", help="current battery %% (with --battery-alert)")
    parser.add_argument("--battery-left", type=_remaining_arg, metavar="H:MM", help="time left (with --battery-alert)")
    args = parser.parse_args(argv)
    if (args.battery_now is not None or args.battery_left) and args.battery_alert is None:
        parser.error("--battery-now / --battery-left need --battery-alert")

    if args.new_ntfy_topic:
        print(f"NTFY_TOPIC=rsi-{secrets.token_hex(12)}")
        return EXIT_OK

    if args.trigger_url:
        setup_logging(to_file=False)
        try:
            server, topic = trigger_topic(load_env())
        except ConfigError as exc:
            log.error("config error: %s", exc)
            return EXIT_CONFIG_ERROR
        print(f"{server}/{topic}")
        return EXIT_OK

    if args.listen:
        setup_logging(to_file=True, path=TRIGGER_LOG_PATH)  # own file: this process never exits
        try:
            server, topic = trigger_topic(load_env())
        except ConfigError as exc:
            log.error("config error: %s", exc)
            return EXIT_CONFIG_ERROR
        try:
            Notifier.from_settings(load_settings(), load_env())
        except ConfigError as exc:  # keep listening: every request then pushes this error to the phone
            log.error("config error (requests will report it to the phone until fixed): %s", exc)
        since = os.environ.pop(TRIGGER_SINCE_ENV, "") or None
        if since is not None and not TRIGGER_SINCE_RE.fullmatch(since):
            since = None
        listen(server, topic, run_trigger_action, since=since, code_changed=CodeWatcher().changed)
        return EXIT_OK  # not reached

    setup_logging(to_file=not (args.dry_run or args.get_chat_id))

    try:
        env = load_env()
        if args.get_chat_id:
            token = env.get("TELEGRAM_BOT_TOKEN")
            if not token:
                raise ConfigError("put TELEGRAM_BOT_TOKEN in .env first")
            print_chat_ids(token)
            return EXIT_OK

        settings = load_settings()
        if args.dry_run:
            try:
                Notifier.from_settings(settings, env)
            except ConfigError as exc:
                log.warning("notifications not ready (fine for a dry run): %s", exc)
            state = load_state()
            settings, failures = with_top_coins(settings, state)  # nothing saved in a dry run
            _, check_failures = run_check(settings, None, state)
            failures += check_failures
            if settings.daily_trend_enabled:
                uptrend, checked, failed = collect_uptrend(settings)
                times = ", ".join(f"{h:02d}:{m:02d}" for h, m in settings.daily_trend_times)
                log.info("trend list preview (sent at %s): %d/%d uptrend: %s", times,
                         len(uptrend), checked, build_trend_message(uptrend, checked, failed)[2])
                failures += failed
            if settings.fear_greed_enabled:
                failures += _preview_fear_greed(settings)
            return EXIT_PARTIAL_FAILURE if failures else EXIT_OK
        if args.fear_greed_due:
            if settings.paused:
                log.info("notifications are paused (alerts.paused): Fear & Greed push skipped")
                return EXIT_OK
            if not settings.fear_greed_enabled:
                log.info("Fear & Greed push is off (alerts.fear_greed)")
                return EXIT_OK
            if not fear_greed_due_this_hour(settings, pk_now()):
                log.info("Fear & Greed push not due this hour (Pakistan time %s)", pk_now().strftime("%Y-%m-%d %H:%M"))
                return EXIT_OK
        notifier = Notifier.from_settings(settings, env)
    except ConfigError as exc:
        log.error("config error: %s", exc)
        return EXIT_CONFIG_ERROR
    except NotifyError as exc:
        log.error("telegram error: %s", exc)
        return EXIT_PARTIAL_FAILURE

    if args.test_notify:
        try:
            notifier.send("RSI alert: test", "If you can read this, notifications work.", group=BARK_GROUP_TEST)
            log.info("test notification sent")
            return EXIT_OK
        except NotifyError as exc:
            log.error("test notification failed: %s", exc)
            return EXIT_PARTIAL_FAILURE

    if args.trend_now:
        settings, top_failed = with_top_coins(settings, load_state())
        sent = send_daily_trend(settings, notifier, datetime.now())
        return EXIT_OK if sent and not top_failed else EXIT_PARTIAL_FAILURE

    if args.snapshot_now:
        return EXIT_OK if send_snapshot(settings, notifier, datetime.now()) else EXIT_PARTIAL_FAILURE

    if args.fear_greed_now or args.fear_greed_due:
        return EXIT_OK if send_fear_greed(notifier, pk_now()) else EXIT_PARTIAL_FAILURE

    if args.battery_alert is not None:
        title, body = build_battery_message(args.battery_alert, args.battery_now, args.battery_left)
        try:
            notifier.send(title, body, level=BARK_LEVEL_CRITICAL, group=BARK_GROUP_BATTERY)
            log.info("battery alert sent: %s", title)
            return EXIT_OK
        except NotifyError as exc:
            log.error("battery alert failed: %s", exc)
            return EXIT_PARTIAL_FAILURE

    with engine_lock() as got:
        if not got:
            log.warning("another run (the website, or a manual run) is in progress: skipped")
            return EXIT_PARTIAL_FAILURE
        failures = run_once(prepare_run(settings), notifier, no_daily=args.no_daily)
    return EXIT_PARTIAL_FAILURE if failures else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
