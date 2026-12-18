#!/usr/bin/env python3
"""Binance spot coin screener: ranks USDT pairs by age, liquidity and how "clean" the daily chart is
(no sudden dumps). Shows the numbers so YOU decide. Not investment advice.

Usage:
    python3 screener.py                              # top 10, excludes coins in config.json
    python3 screener.py --top 20 --min-age-days 475 --min-volume 20
    python3 screener.py --exclude BTCUSDT,ETHUSDT    # extra symbols to skip
    python3 screener.py --csv screener.csv           # also save every candidate to CSV
Meme coins, stablecoins, gold tokens and wrapped coins are excluded (see MEME_BASES / EXCLUDED_BASES).

Standard library only. Reuses http_request / ema from rsi_alert.py.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import rsi_alert as ra

BASES = ("https://api.binance.com", "https://data-api.binance.vision")
DAY_MS = 86_400_000
CRASH_DAY_PCT = -15.0
LOOKBACK_DAYS = 365

# Not "coins" in the trading sense: stablecoins, fiat, gold, wrapped / staked copies.
EXCLUDED_BASES = frozenset({
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1", "BFUSD", "RLUSD", "PYUSD", "XUSD",
    "EUR", "EURI", "AEUR", "GBP", "TRY", "BRL", "ARS", "MXN", "JPY", "PLN", "ZAR", "UAH", "RON", "IDRT",
    "PAXG", "XAUT", "WBTC", "WBETH", "BETH", "BNSOL", "STETH", "WSTETH",
})
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

# Meme coins. Binance's public API has no "meme" tag, so this list is hand-maintained (base assets as
# listed on Binance spot). Unlisted names are harmless. Add new ones here or pass --exclude.
MEME_BASES = frozenset({
    "DOGE", "SHIB", "PEPE", "FLOKI", "BONK", "WIF", "BOME", "MEME", "PEOPLE", "TURBO", "NEIRO",
    "1000SATS", "1000CAT", "1000CHEEMS", "CHEEMS", "1MBABYDOGE", "BABYDOGE", "PNUT", "ACT", "DOGS",
    "NOT", "PENGU", "TRUMP", "MUBARAK", "BROCCOLI714", "TST", "BANANAS31", "MOODENG", "POPCAT",
    "BRETT", "GOAT", "SPX", "FARTCOIN", "PUMP", "MEW", "MYRO", "SLERF", "BOOK", "PONKE", "GIGA",
    "MOG", "COQ", "LADYS", "ELON", "AIDOGE", "BABY", "PUP", "HIPPO", "CHILLGUY", "SUNDOG",
})


class ScreenError(RuntimeError):
    pass


def get_json(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    bases = BASES[::-1] if os.environ.get("GITHUB_ACTIONS") == "true" else BASES
    errors = []
    for base in bases:
        req = urllib.request.Request(f"{base}{path}{query}", headers={"User-Agent": ra.USER_AGENT})
        try:
            return json.loads(ra.http_request(req))
        except (ra.FetchError, json.JSONDecodeError) as exc:
            errors.append(f"{urllib.parse.urlparse(base).netloc}: {exc}")
    raise ScreenError("; ".join(errors))


# --------------------------------------------------------------------------- universe


def is_candidate(sym: Dict[str, Any], excluded: frozenset, allow_memes: bool = False) -> bool:
    base = str(sym.get("baseAsset", ""))
    return (
        sym.get("status") == "TRADING"
        and sym.get("quoteAsset") == "USDT"
        and sym.get("isSpotTradingAllowed", True)
        and base not in EXCLUDED_BASES
        and (allow_memes or base not in MEME_BASES)
        and not base.endswith(LEVERAGED_SUFFIXES)
        and sym.get("symbol") not in excluded
    )


def liquid_symbols(exchange_info: Dict[str, Any], tickers: Sequence[Dict[str, Any]],
                   excluded: frozenset, min_volume_usd: float, allow_memes: bool = False) -> Dict[str, float]:
    """Returns {symbol: 24h quote volume} for tradable USDT pairs above the volume floor."""
    candidates = {s["symbol"] for s in exchange_info.get("symbols", [])
                  if is_candidate(s, excluded, allow_memes)}
    volumes: Dict[str, float] = {}
    for t in tickers:
        sym = t.get("symbol")
        if sym in candidates:
            try:
                vol = float(t.get("quoteVolume", 0))
            except (TypeError, ValueError):
                continue
            if vol >= min_volume_usd:
                volumes[sym] = vol
    return volumes


# --------------------------------------------------------------------------- metrics


@dataclass(frozen=True)
class Metrics:
    symbol: str
    age_days: int
    age_capped: bool          # True when history >= fetch limit (real age is older)
    volume_musd: float
    max_drawdown_pct: float   # deepest peak-to-trough fall in the lookback, negative
    worst_day_pct: float      # worst close-to-close day, negative
    crash_days: int           # days falling CRASH_DAY_PCT or more
    volatility_pct: float     # annualised stdev of daily log returns
    return_1y_pct: float
    above_ema200: Optional[bool]


def parse_daily(raw: Any, now_ms: int) -> Tuple[List[float], int]:
    """Closed daily closes and the first candle's open time."""
    if not isinstance(raw, list) or not raw:
        raise ScreenError("no candles")
    try:
        rows = [r for r in raw if int(r[6]) < now_ms]  # closed candles only
        closes = [float(r[4]) for r in rows]
        first_open = int(raw[0][0])
    except (TypeError, ValueError, IndexError) as exc:
        raise ScreenError(f"malformed candle: {exc}") from None
    if any(c <= 0 for c in closes):
        raise ScreenError("non-positive price")
    return closes, first_open


def max_drawdown_pct(closes: Sequence[float]) -> float:
    peak, worst = closes[0], 0.0
    for c in closes:
        peak = max(peak, c)
        worst = min(worst, (c / peak - 1) * 100)
    return worst


def daily_changes_pct(closes: Sequence[float]) -> List[float]:
    return [(b / a - 1) * 100 for a, b in zip(closes, closes[1:])]


def annual_volatility_pct(closes: Sequence[float]) -> float:
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(365) * 100


def compute_metrics(symbol: str, closes: Sequence[float], first_open_ms: int, now_ms: int,
                    volume_usd: float, fetched: int) -> Metrics:
    if len(closes) < LOOKBACK_DAYS + 1:
        raise ScreenError(f"only {len(closes)} daily candles")
    window = list(closes[-(LOOKBACK_DAYS + 1):])
    changes = daily_changes_pct(window)
    try:
        above = closes[-1] > ra.ema(closes, 200)
    except ValueError:
        above = None
    return Metrics(
        symbol=symbol,
        age_days=int((now_ms - first_open_ms) // DAY_MS),
        age_capped=fetched >= ra.KLINE_LIMIT,
        volume_musd=round(volume_usd / 1e6, 1),
        max_drawdown_pct=round(max_drawdown_pct(window), 1),
        worst_day_pct=round(min(changes), 1),
        crash_days=sum(1 for c in changes if c <= CRASH_DAY_PCT),
        volatility_pct=round(annual_volatility_pct(window), 1),
        return_1y_pct=round((window[-1] / window[0] - 1) * 100, 1),
        above_ema200=above,
    )


def rank(metrics: Sequence[Metrics]) -> List[Tuple[float, Metrics]]:
    """Lower score = cleaner chart. Average rank across four 'no dumps' measures (equal weight).
    Return and trend are shown but NOT scored."""
    if not metrics:
        return []
    keys = {
        "dd": lambda m: -m.max_drawdown_pct,   # smaller fall is better
        "worst": lambda m: -m.worst_day_pct,
        "crash": lambda m: m.crash_days,
        "vol": lambda m: m.volatility_pct,
    }
    ranks: Dict[str, Dict[str, int]] = {}
    for name, key in keys.items():
        ordered = sorted(metrics, key=key)
        ranks[name] = {m.symbol: i for i, m in enumerate(ordered)}
    scored = [(sum(ranks[k][m.symbol] for k in keys) / len(keys), m) for m in metrics]
    return sorted(scored, key=lambda x: (x[0], x[1].symbol))


# --------------------------------------------------------------------------- output


def render(rows: Sequence[Tuple[float, Metrics]], top: int) -> str:
    header = (f"{'#':>2}  {'SYMBOL':<12}{'AGE d':>7}{'VOL $M':>9}{'MAX DD%':>9}{'WORST DAY%':>12}"
              f"{'CRASH DAYS':>12}{'VOLAT%':>8}{'1Y %':>8}  {'>EMA200 1d':<10}")
    lines = [header, "-" * len(header)]
    for i, (_, m) in enumerate(rows[:top], 1):
        age = f"{m.age_days}+" if m.age_capped else str(m.age_days)
        ema_txt = {True: "yes", False: "no", None: "n/a"}[m.above_ema200]
        lines.append(f"{i:>2}  {m.symbol:<12}{age:>7}{m.volume_musd:>9.1f}{m.max_drawdown_pct:>9.1f}"
                     f"{m.worst_day_pct:>12.1f}{m.crash_days:>12}{m.volatility_pct:>8.1f}"
                     f"{m.return_1y_pct:>8.1f}  {ema_txt:<10}")
    return "\n".join(lines)


def write_csv(path: str, rows: Sequence[Tuple[float, Metrics]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        fields = list(asdict(rows[0][1]).keys()) if rows else []
        writer.writerow(["rank", "score"] + fields)
        for i, (score, m) in enumerate(rows, 1):
            writer.writerow([i, round(score, 2)] + list(asdict(m).values()))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Screen Binance spot USDT pairs for clean daily charts")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--min-age-days", type=int, default=475, help="default 475 = about 1.3 years")
    parser.add_argument("--min-volume", type=float, default=20.0, help="min 24h volume in million USD")
    parser.add_argument("--exclude", default="", help="comma-separated symbols to skip")
    parser.add_argument("--no-config-exclude", action="store_true", help="don't skip coins in config.json")
    parser.add_argument("--csv", help="also write all ranked candidates to this CSV file")
    parser.add_argument("--allow-memes", action="store_true", help="include meme coins (excluded by default)")
    args = parser.parse_args(argv)

    excluded = {s.strip().upper() for s in args.exclude.split(",") if s.strip()}
    if not args.no_config_exclude:
        try:
            excluded |= {w.symbol for w in ra.load_settings().watches}
        except ra.ConfigError as exc:
            print(f"note: could not read config.json coins ({exc}); not excluding them", file=sys.stderr)

    try:
        info = get_json("/api/v3/exchangeInfo", {"permissions": "SPOT"})
        tickers = get_json("/api/v3/ticker/24hr")
    except ScreenError as exc:
        print(f"error: could not load Binance market list: {exc}", file=sys.stderr)
        return 1

    volumes = liquid_symbols(info, tickers, frozenset(excluded), args.min_volume * 1e6, args.allow_memes)
    print(f"{len(volumes)} liquid USDT pairs to check (excluded {len(excluded)} of yours)...", file=sys.stderr)

    now_ms = int(time.time() * 1000)
    results: List[Metrics] = []
    skipped = {"young": 0, "error": 0}
    for i, sym in enumerate(sorted(volumes)):
        if i:
            time.sleep(ra.REQUEST_GAP_S)
        try:
            raw = get_json("/api/v3/klines", {"symbol": sym, "interval": "1d", "limit": ra.KLINE_LIMIT})
            closes, first_open = parse_daily(raw, now_ms)
            if (now_ms - first_open) // DAY_MS < args.min_age_days:
                skipped["young"] += 1
                continue
            results.append(compute_metrics(sym, closes, first_open, now_ms, volumes[sym], len(raw)))
        except ScreenError as exc:
            skipped["error"] += 1
            print(f"  skip {sym}: {exc}", file=sys.stderr)

    ranked = rank(results)
    print(f"\nPassed age >= {args.min_age_days}d and volume >= ${args.min_volume:g}M: {len(ranked)} "
          f"(too young: {skipped['young']}, errors: {skipped['error']})\n")
    print(render(ranked, args.top))
    print("\nRanked by fewest/smallest dumps over the last 365 days (max drawdown, worst day, "
          f"days <= {CRASH_DAY_PCT:g}%, volatility).\n1Y % and >EMA200 are shown for context, not scored. "
          "Past chart behaviour is not a prediction.")
    if args.csv and ranked:
        write_csv(args.csv, ranked)
        print(f"\nSaved {len(ranked)} rows to {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
