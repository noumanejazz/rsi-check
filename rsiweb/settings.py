"""Which settings the website may change, how they are described to the page, and how a change is saved.

The website never edits config.json (it is hand-commented). Changes go to config.web.json, a file with the same
sections whose keys replace the same keys of config.json when rsi_alert.load_settings() reads both."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import rsi_alert as ra

from . import config


@dataclass(frozen=True)
class Field:
    key: str            # "section.key" exactly as in config.json
    kind: str           # bool | int | float | choice | times | date | symbols
    label: str
    help: str
    default: Any        # what the page shows when neither file sets it (rsi_alert's own default)
    low: Optional[float] = None
    high: Optional[float] = None
    parent: Optional[str] = None  # a bool field the page shows only while this other bool field is on


INTERVAL_CHOICES = tuple(sorted(ra.VALID_INTERVALS, key=ra.INTERVAL_ORDER.index))

# The page shows these groups in this order. To let the page change one more setting: add it here (its key must
# exist in rsi_alert.CONFIG_SECTIONS). Not listed on purpose: notify channels, rsi.market and web.port.
FIELD_GROUPS: Tuple[Tuple[str, Tuple[Field, ...]], ...] = (
    ("Notifications", (
        Field("alerts.paused", "bool", "Pause all notifications",
              "Coins are still checked and shown here, but nothing is pushed to your phone.", False),
        Field("alerts.range", "bool", "RSI range push", "Coins whose RSI is inside their range.", True),
        Field("alerts.level", "bool", "RSI level push", "Coins at the RSI level in an uptrend.", False),
        Field("alerts.daily_trend_list", "bool", "Uptrend list", "The list of uptrend coins at the times below.", False),
        Field("alerts.fear_greed", "bool", "Fear & Greed push", "The crypto Fear & Greed Index.", False),
        Field("other.alerts_per_entry", "int", "Pushes per coin",
              "While a coin stays in a condition. 0 = every run.", 3, 0, ra.MAX_ALERTS_PER_ENTRY),
        Field("other.alert_once_per_entry", "bool", "Only one push per coin", "Overrides the number above.", False),
    )),
    ("Strategy notifications", (
        Field("alerts.strategies", "bool", "Strategy pushes",
              "A push when a coin follows one of the strategies. Turn it on to choose which ones.", False),
        Field("alerts.smc", "bool", "SMC",
              "1h RSI inside the SMC range below, and the latest 1h candle makes a real lower low while its RSI is higher than at the previous low and rising. BUY when the 30m RSI is above the 1h RSI, else READY.",
              False, parent="alerts.strategies"),
        Field("alerts.v1_scalping", "bool", "V1 Scalping",
              "1h and 1d uptrend (the Trend EMA length), 1h RSI inside the range below, 30m RSI above the 1h RSI.",
              False, parent="alerts.strategies"),
    )),
    ("SMC", (
        Field("smc.rsi_low", "float", "1h RSI from", "Inclusive. The coin's 1h RSI must be inside this range to be a signal.", 30, 0, 100),
        Field("smc.rsi_high", "float", "1h RSI to", "Inclusive.", 40, 0, 100),
        Field("smc.min_drop_pct", "float", "Lower low by at least (%)",
              "The new low must be this far under the lowest low since the previous swing, so an equal low does not count. 0 = any.", 0.3, 0, 10),
    )),
    ("V1 Scalping", (
        Field("v1_scalping.rsi_low", "float", "1h RSI from", "Inclusive. Shown on the Strategies page even with pushes off.", 50, 0, 100),
        Field("v1_scalping.rsi_high", "float", "1h RSI to", "Inclusive.", 55, 0, 100),
    )),
    ("RSI", (
        Field("rsi.interval", "choice", "Chart timeframe", "For every coin without its own override.", "1h"),
        Field("rsi.period", "int", "RSI length", "Same as TradingView.", 14, 2, 200),
        Field("other.use_closed_candle", "bool", "Closed candles only",
              "Off = the live candle, as TradingView shows it now.", False),
    )),
    ("RSI range", (
        Field("rsi_range.rsi_low", "float", "RSI from", "Inclusive.", 30, 0, 100),
        Field("rsi_range.rsi_high", "float", "RSI to", "Inclusive.", 70, 0, 100),
    )),
    ("RSI level", (
        Field("rsi_level.level", "float", "Level", "RSI value to look for.", 30, 0, 100),
        Field("rsi_level.tolerance", "float", "Tolerance", "Level plus or minus this (above 0, up to 10).", 0.5, 0, 10),
        Field("rsi_level.min_gain_7d", "float", "Minimum 7-day gain (%)", "Strictly above this.", 10, -100, 1000),
        Field("leading_rsi.interval", "choice", "Leading RSI timeframe",
              "The level push needs this RSI above the main one.", "30m"),
    )),
    ("Trend", (
        Field("trend.interval", "choice", "Trend timeframe", "Price above the EMA = uptrend.", "4h"),
        Field("trend.ema", "int", "EMA length", "", 200, 2, ra.KLINE_LIMIT // 2),
        Field("trend.daily_list_times", "times", "Uptrend list times",
              "Mac local time, 24 h, e.g. 00:00, 12:00.", ["00:00", "12:00"]),
    )),
    ("Fear & Greed", (
        Field("fear_greed.times", "times", "Times", "Pakistan time, 24 h.", ["23:00"]),
        Field("fear_greed.every_days", "int", "Every N days", "1 = every day.", 1, 1, 7),
        Field("fear_greed.start_date", "date", "First day", "Days are counted from here.", "2026-01-01"),
    )),
    ("Top coins", (
        Field("top_coins.enabled", "bool", "Also check the most traded coins",
              "Binance spot USDT pairs by 24 h volume.", False),
        Field("top_coins.total", "int", "Coins in all", "Yours included.", 100, 1, ra.TOP_COINS_MAX),
        Field("top_coins.exclude", "symbols", "Never add", "Symbols such as PEPEUSDT.", []),
    )),
    ("Schedule", (
        Field("web.refresh_minutes", "int", "Run everything every (minutes)",
              "One run reads all coins, sends the alerts and refreshes this page. A run takes about 10 seconds.", 5, 1, 60),
    )),
)
FIELDS: Dict[str, Field] = {f.key: f for _, fields in FIELD_GROUPS for f in fields}
COIN_KEYS = ("coins", "coin_overrides")  # whole-list settings that live at the top of the file, not in a section


def _split_key(key: str) -> Tuple[str, str]:
    section, _, name = key.partition(".")
    return section, name


def flat_name(key: str) -> str:
    """"alerts.range" -> "range_alert", the key rsi_alert's loader reads."""
    section, name = _split_key(key)
    return ra.CONFIG_SECTIONS[section][name]


def read_effective(config_path: Path = config.CONFIG_PATH, overlay_path: Path = config.OVERLAY_PATH
                   ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """(config.json alone, the website's overlay, both merged), each as flat settings."""
    base, _ = ra.flatten_config(ra.read_config_file(config_path) or {})
    raw = ra.read_config_file(overlay_path, required=False)
    over, _ = ra.flatten_config(raw) if raw else ({}, {})
    return base, over, {**base, **over}


def load_for_web(config_path: Path = config.CONFIG_PATH, overlay_path: Path = config.OVERLAY_PATH
                 ) -> Tuple[ra.Settings, frozenset]:
    """Validated settings (config.json + overlay) and the symbols that have a coin_overrides entry."""
    settings = ra.load_settings(config_path, overlay_path)
    _, _, merged = read_effective(config_path, overlay_path)
    overrides = merged.get("coin_overrides")
    symbols = frozenset(str(k).strip().upper() for k in overrides) if isinstance(overrides, dict) else frozenset()
    return settings, symbols


def describe_settings(config_path: Path = config.CONFIG_PATH, overlay_path: Path = config.OVERLAY_PATH) -> Dict[str, Any]:
    """Everything the settings page needs: each field with its current value, the value in config.json, and
    whether the website overrides it."""
    base, over, merged = read_effective(config_path, overlay_path)
    groups = []
    for title, fields in FIELD_GROUPS:
        items = []
        for f in fields:
            flat = flat_name(f.key)
            item: Dict[str, Any] = {"key": f.key, "kind": f.kind, "label": f.label, "help": f.help,
                                    "value": merged.get(flat, f.default), "base": base.get(flat, f.default),
                                    "overridden": flat in over}
            if f.low is not None:
                item["min"], item["max"] = f.low, f.high
            if f.parent:
                item["parent"] = f.parent
            if f.kind == "choice":
                item["choices"] = list(INTERVAL_CHOICES)
            items.append(item)
        groups.append({"title": title, "fields": items})
    return {
        "groups": groups,
        "coins": {"value": merged.get("coins", []), "base": base.get("coins", []), "overridden": "coins" in over},
        "overrides": {"value": merged.get("coin_overrides", {}), "base": base.get("coin_overrides", {}),
                      "overridden": "coin_overrides" in over},
        "intervals": list(INTERVAL_CHOICES),
    }


def apply_changes(values: Dict[str, Any], reset: Sequence[str], config_path: Path = config.CONFIG_PATH,
                  overlay_path: Path = config.OVERLAY_PATH) -> None:
    """Saves `values` ({"alerts.range": false, "coins": [...]}) to the overlay and drops the `reset` keys from
    it (back to config.json). The result must load as valid settings or nothing is written (ConfigError)."""
    for key in list(values) + list(reset):
        if key not in FIELDS and key not in COIN_KEYS:
            raise ra.ConfigError(f"{key}: unknown setting")
    overlay = ra.read_config_file(overlay_path, required=False) or {}
    for key in reset:
        if key in COIN_KEYS:
            overlay.pop(key, None)
        else:
            section, name = _split_key(key)
            overlay.get(section, {}).pop(name, None)
    for key, value in values.items():
        if key in COIN_KEYS:
            overlay[key] = value
        else:
            section, name = _split_key(key)
            overlay.setdefault(section, {})[name] = value
    overlay = {k: v for k, v in overlay.items() if v != {}}
    tmp = overlay_path.with_name(overlay_path.name + ".tmp")
    tmp.write_text(json.dumps(overlay, indent=2), encoding="utf-8")
    try:
        ra.load_settings(config_path, tmp)  # the candidate must be valid before it replaces the real overlay
    except Exception:
        tmp.unlink()
        raise
    if overlay:
        os.replace(tmp, overlay_path)
    else:  # nothing left to override: config.json alone applies
        tmp.unlink()
        try:
            overlay_path.unlink()
        except FileNotFoundError:
            pass
