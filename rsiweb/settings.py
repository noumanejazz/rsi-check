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
    parent: Optional[str] = None  # a bool switch this field follows: a bool child is shown only while it is on, others are dimmed


INTERVAL_CHOICES = tuple(sorted(ra.VALID_INTERVALS, key=ra.INTERVAL_ORDER.index))

@dataclass(frozen=True)
class Section:
    title: str
    tab: str                      # id from TABS
    info: str                     # one plain sentence under the title
    fields: Tuple[Field, ...]     # for a push: its switch first, then its options (each with parent=<the switch>)
    off_note: str = ""            # shown under the switch while the push is off (its options still count elsewhere)


# The page's tabs, in order. Coins and Password are cards the page adds itself to "coins" and "general".
TABS: Tuple[Tuple[str, str], ...] = (
    ("coins", "Coins"), ("indicators", "Indicators"), ("alerts", "Alerts"), ("strategies", "Strategies"), ("general", "General"))

# Sections in tab order. To let the page change one more setting: add it here (its key must exist in
# rsi_alert.CONFIG_SECTIONS). Not listed on purpose: notify channels, rsi.market and web.port.
# A field with a `parent` (a bool) follows that switch: a bool child is hidden while the switch is off, any other child is
# dimmed (still editable). Only the page cares; the keys and the files are unchanged.
SECTIONS: Tuple[Section, ...] = (
    Section("Top coins", "coins", "Also watch the most traded Binance coins, after your own list.", (
        Field("top_coins.enabled", "bool", "Also check the most traded coins",
              "Binance spot USDT pairs by 24 h volume.", False),
        Field("top_coins.total", "int", "Coins in all", "Yours included.", 100, 1, ra.TOP_COINS_MAX),
        Field("top_coins.exclude", "symbols", "Never add", "Symbols such as PEPEUSDT.", []),
    )),
    Section("Chart RSI", "indicators", "How each coin's RSI is read. Used by the cards and every push.", (
        Field("rsi.interval", "choice", "Chart timeframe", "For every coin without its own override.", "1h"),
        Field("rsi.period", "int", "RSI length", "Same as TradingView.", 14, 2, 200),
        Field("other.use_closed_candle", "bool", "Closed candles only",
              "Off = the live candle, as TradingView shows it now.", False),
    )),
    Section("Trend", "indicators", "Price above the EMA = uptrend. Used by the level push, the uptrend list and V1 Scalping.", (
        Field("trend.interval", "choice", "Trend timeframe", "The chart the EMA is read on.", "4h"),
        Field("trend.ema", "int", "EMA length", "", 200, 2, ra.KLINE_LIMIT // 2),
    )),
    Section("Pause", "alerts", "Coins are still checked and shown here, but nothing is pushed to your phone.", (
        Field("alerts.paused", "bool", "Pause all notifications", "The bell at the top of the page does the same.", False),
    )),
    Section("RSI range push", "alerts", "One push listing every coin whose RSI is inside its range.", (
        Field("alerts.range", "bool", "Send this push", "", True),
        Field("rsi_range.rsi_low", "float", "RSI from", "Inclusive.", 30, 0, 100, parent="alerts.range"),
        Field("rsi_range.rsi_high", "float", "RSI to", "Inclusive.", 70, 0, 100, parent="alerts.range"),
    ), "Push is off. The range still colours coins blue on the Coins page."),
    Section("RSI level push", "alerts", "One push listing coins at the RSI level, in an uptrend, with a big enough 7-day gain.", (
        Field("alerts.level", "bool", "Send this push", "", False),
        Field("rsi_level.level", "float", "Level", "RSI value to look for.", 30, 0, 100, parent="alerts.level"),
        Field("rsi_level.tolerance", "float", "Tolerance", "Level plus or minus this (above 0, up to 10).", 0.5, 0, 10,
              parent="alerts.level"),
        Field("rsi_level.min_gain_7d", "float", "Minimum 7-day gain (%)", "Strictly above this.", 10, -100, 1000,
              parent="alerts.level"),
        Field("leading_rsi.interval", "choice", "Leading RSI timeframe",
              "This RSI must be above the main one.", "30m", parent="alerts.level"),
    ), "Push is off. The level still marks coins orange on the Coins page."),
    Section("Uptrend list", "alerts", "A list of the coins in an uptrend, each with its RSI, at the times below.", (
        Field("alerts.daily_trend_list", "bool", "Send this list", "", False),
        Field("trend.daily_list_times", "times", "Times", "Mac local time, 24 h, e.g. 00:00, 12:00.", ["00:00", "12:00"],
              parent="alerts.daily_trend_list"),
    ), "List is off. These times are not used."),
    Section("Fear & Greed", "alerts", "The crypto Fear & Greed Index, at the times below.", (
        Field("alerts.fear_greed", "bool", "Send this push", "", False),
        Field("fear_greed.times", "times", "Times", "Pakistan time, 24 h.", ["23:00"], parent="alerts.fear_greed"),
        Field("fear_greed.every_days", "int", "Every N days", "1 = every day.", 1, 1, 7, parent="alerts.fear_greed"),
        Field("fear_greed.start_date", "date", "First day", "Days are counted from here.", "2026-01-01",
              parent="alerts.fear_greed"),
    ), "Push is off. These are not used."),
    Section("Pushes per coin", "alerts", "How often one coin may push while it stays in a condition (range, level, strategies).", (
        Field("other.alerts_per_entry", "int", "Pushes per coin", "0 = every run.", 3, 0, ra.MAX_ALERTS_PER_ENTRY),
        Field("other.alert_once_per_entry", "bool", "Only one push per coin", "Overrides the number above.", False),
    )),
    Section("Strategy pushes", "strategies",
            "Master switch for the strategy pushes below. The Strategies page lists the coins either way.", (
        Field("alerts.strategies", "bool", "Send strategy pushes", "Turn it on, then choose the strategies below.", False),
    )),
    Section("V1 Scalping", "strategies",
            "1h and 1d uptrend (the Trend EMA length), 1h RSI inside the band, 30m RSI above the 1h RSI. BUY when the 1h RSI is rising and the Heiken Ashi candle is green too, else READY.", (
        Field("alerts.v1_scalping", "bool", "Send this push", "", False, parent="alerts.strategies"),
        Field("v1_scalping.rsi_low", "float", "1h RSI from", "Inclusive.", 50, 0, 100, parent="alerts.v1_scalping"),
        Field("v1_scalping.rsi_high", "float", "1h RSI to", "Inclusive.", 55, 0, 100, parent="alerts.v1_scalping"),
    ), "Push is off. The band still decides which coins the Strategies page lists."),
    Section("SMC", "strategies",
            "1h RSI inside the band, and the latest 1h candle makes a real lower low while its RSI is higher than at the previous low and rising. BUY when the 30m RSI is above the 1h RSI, else READY.", (
        Field("alerts.smc", "bool", "Send this push", "", False, parent="alerts.strategies"),
        Field("smc.rsi_low", "float", "1h RSI from", "Inclusive.", 30, 0, 100, parent="alerts.smc"),
        Field("smc.rsi_high", "float", "1h RSI to", "Inclusive.", 40, 0, 100, parent="alerts.smc"),
        Field("smc.min_drop_pct", "float", "Lower low by at least (%)",
              "The new low must be this far under the lowest low since the previous swing, so an equal low does not count. 0 = any.",
              0.3, 0, 10, parent="alerts.smc"),
    ), "Push is off. These still decide which coins the Strategies page lists."),
    Section("Order Block", "strategies",
            "Price back in a fresh strong 1h order block: the last red candle before a move that broke the last swing high. BUY when this candle is green in the zone, the 1h RSI is rising and the 30m RSI is above the 1h RSI, else READY.", (
        Field("alerts.order_block", "bool", "Send this push", "", False, parent="alerts.strategies"),
        Field("order_block.min_move_pct", "float", "Strong move of at least (%)",
              "How far above the zone the break of structure must close. 0 = any.", 2, 0, 50, parent="alerts.order_block"),
        Field("order_block.need_gap", "bool", "The move must leave a gap",
              "A candle whose low is above the high two candles before it (a fair value gap).", True, parent="alerts.order_block"),
    ), "Push is off. These still decide which coins the Strategies page lists."),
    Section("Price Action", "strategies",
            "Price at a 1d support (a bullish engulfing candle first) refined on 4h and 1h, with the 1h RSI in its band: READY. BUY when the 1d, 4h and 1h support lows line up, STRONG BUY when the 4h market is also sideways (ADX).", (
        Field("alerts.price_action", "bool", "Send this push", "", False, parent="alerts.strategies"),
        Field("price_action.rsi_low", "float", "1h RSI from", "Inclusive.", 23, 0, 100, parent="alerts.price_action"),
        Field("price_action.rsi_high", "float", "1h RSI to", "Inclusive.", 31, 0, 100, parent="alerts.price_action"),
        Field("price_action.down_rsi_low", "float", "1h RSI from, 1h trend down", "Used instead while the 1h trend is down.",
              14, 0, 100, parent="alerts.price_action"),
        Field("price_action.down_rsi_high", "float", "1h RSI to, 1h trend down", "Inclusive.", 25, 0, 100, parent="alerts.price_action"),
        Field("price_action.align_pct", "float", "Levels line up within (%)",
              "How close the 1d, 4h and 1h support lows must be for a BUY.", 1, 0, 10, parent="alerts.price_action"),
        Field("price_action.adx_max", "float", "Sideways when 4h ADX is under",
              "Consolidation, for a STRONG BUY. TradingView's ADX(14).", 20, 1, 100, parent="alerts.price_action"),
    ), "Push is off. These still decide which coins the Strategies page lists."),
    Section("Refresh", "general", "How often everything is read again.", (
        Field("web.refresh_minutes", "int", "Run everything every (minutes)",
              "One run reads all coins, sends the alerts and refreshes this page.", 5, 1, 60),
    )),
)
FIELD_GROUPS: Tuple[Tuple[str, Tuple[Field, ...]], ...] = tuple((s.title, s.fields) for s in SECTIONS)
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
    for section in SECTIONS:
        items = []
        for f in section.fields:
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
        groups.append({"title": section.title, "tab": section.tab, "info": section.info, "offNote": section.off_note,
                       "fields": items})
    return {
        "tabs": [{"id": tab_id, "label": label} for tab_id, label in TABS],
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
