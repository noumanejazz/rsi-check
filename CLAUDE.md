# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

A personal RSI alert tool for **Binance spot** crypto. Every few minutes it computes RSI for a list of
coins and pushes ONE iPhone notification (via Bark) listing every coin whose RSI is inside the
configured range. Each coin carries a trend icon (📈 / 📉) from price vs EMA on a higher timeframe.
It also pushes a list of coins in an uptrend, each with its current RSI: hourly on GitHub Actions,
once a day on the macOS launchd deployment.

The owner trades **spot only** on Binance and reads RSI on TradingView. Values must match
TradingView's RSI and EMA exactly (same length, source = close, chart timeframe).

## Hard constraints (do not change without asking)

- **Python standard library only.** No pip dependencies. Must run on **Python 3.9** (macOS system
  `python3`) and newer. Keep `from __future__ import annotations`; use `typing.Dict/List/Optional`,
  no `match`, no `X | Y` at runtime.
- **Spot market by default.** Futures support exists in code but the owner does not use it.
- **Notifications: Bark only.** Telegram is blocked in Pakistan (TLS interference). ntfy's iOS
  pushes only appear when the app is open. Keep those notifiers but leave them off.
- **Never commit secrets.** `.env` is gitignored. On GitHub the Bark key is the `BARK_KEY` repository
  secret, read from the environment by `load_env()`.
- **One combined message per run**, never one push per coin.
- RSI must stay **Wilder RSI** (RMA seeded by SMA) and EMA must stay **SMA-seeded**, matching
  TradingView's `ta.rsi` / `ta.ema`. Tests pin both against independent references.

## Where it runs

**Production: GitHub Actions** on the public repo `noumanejazz/rsi-check` (public = free unlimited
standard-runner minutes; private repos burn the free quota).

| Workflow | Cron (UTC) | Command |
|---|---|---|
| `.github/workflows/rsi.yml` | `2-59/5 * * * *` (every 5 min at :02, :07, ... :57) | `python3 rsi_alert.py --no-daily` |
| `.github/workflows/trend.yml` ("Hourly trend") | `3 * * * *` (every hour at :03) | `python3 rsi_alert.py --trend-now` |

Both crons avoid the busy top-of-hour minutes (:00, :05, ...), where GitHub delays or drops scheduled runs.
Changing a cron line and pushing re-registers the schedule.

Facts that shape the code:
- GitHub runners are in the US. `api.binance.com` returns **HTTP 451** there, so when
  `GITHUB_ACTIONS=true` `fetch_closes()` tries the public mirror `data-api.binance.vision` first.
  Futures (`fapi.binance.com`) has no mirror and will not work on GitHub.
- Runs start on a fresh machine: `state.json` is not persisted. Therefore
  `alert_once_per_entry: true` does not work on GitHub, and the hourly trend is a separate workflow
  rather than the in-process `daily_trend_due()` logic (which is once per day and macOS-only).
- The 🕒 time in each push comes from `datetime.now()`, which is UTC on a GitHub runner.
- GitHub may start scheduled runs 5 to 15 minutes late. 5 minutes is the minimum cron interval.
- Scheduled workflows pause after 60 days without a commit on a public repo.

**Alternative: macOS launchd** via `install.sh` / `uninstall.sh` (label `com.chnoumanejaz.rsialert`).
Here `state.json` persists and the trend list is sent once a day by `daily_trend_due()` using
`daily_trend_time` in local time (not hourly). Only one of the two deployments should be active at a time.

## Git / accounts

This repo is pushed over **HTTPS as `noumanejazz`** with a fine-grained token (Contents + Workflows
read/write, scoped to this repo only). The owner's main GitHub account (`chnoumanejaz`, SSH) must
**not** be used here. Repo-local git config holds `user.name`/`user.email` for `noumanejazz` and
`credential.useHttpPath true`. Never put a token in the remote URL or any file.

## Files

| File | Purpose |
|---|---|
| `rsi_alert.py` | The whole tool (single module, stdlib only) |
| `test_rsi_alert.py` | unittest suite (36 tests, no network) |
| `config.json` | Coins, RSI range, trend and notifier settings (no secrets) |
| `.env.example` | Template for local secrets (`BARK_KEY`, optional ntfy/Telegram) |
| `.github/workflows/*.yml` | GitHub Actions schedules |
| `install.sh` / `uninstall.sh` | macOS launchd install (writes plist via `plistlib`) |
| `README.md` | User-facing setup guide |

## rsi_alert.py layout

Top to bottom:
1. **Config**: `Watch` (one coin's settings, `key` used for state), `Settings`, `load_settings()`
   (top-level defaults + `coin_overrides`, strict validation, `_get_bool` rejects `"false"` strings),
   `load_env()` (`.env` then real env vars win).
2. **HTTP**: `http_request()` retries network errors, 418/429 (honours `Retry-After`) and 5xx with
   backoff; fails fast on other 4xx (400 bad symbol, 451 restricted).
3. **Market data**: `parse_klines()` (drops the forming candle when `use_closed_candle`),
   `fetch_closes()` (endpoint fallback list per market, 1000 candles).
4. **Indicators**: `wilder_rsi()`, `ema()`, `trend_from_closes()`, `get_trend()` (fetches the coin
   on `trend_interval`; returns `None` on any failure so the RSI alert still goes out with ❔),
   `get_rsi()` (RSI on the coin's own interval/period, `None` on failure; used by the daily list).
5. **Notify**: `Notifier.from_settings()` validates credentials per enabled channel;
   `send()` succeeds if at least one channel delivers. Bark (`/push`, JSON, `level: timeSensitive`),
   ntfy, Telegram, macOS (`osascript` with text passed as argv, never interpolated). Secrets are
   redacted from errors via `_redact()`. Long bodies are split by `_chunk_lines()`.
6. **State**: `load_state()` (corrupt file is moved aside), `save_state()` (atomic `os.replace`).
   Keys starting with `__` are metadata (e.g. `__daily_trend__`) and survive pruning.
7. **Messages**: `build_message()` groups coins by (market, interval, range, period), shows the shared
   header once, lowest RSI first, blank line between coins. `build_trend_message()` for the daily list: one
   `📈 SYM   RSI nn.nn` line per uptrend coin, lowest RSI first, `RSI n/a` last.
8. **Run**: `run_check()` (per-coin failures are isolated; on failed notify, alerted coins are not
   marked so the next run retries), `collect_uptrend()` (returns `(symbol, rsi)` pairs; one extra klines call per
   uptrend coin for the RSI, a failed RSI does not count as a failed coin), `daily_trend_due()`, `send_daily_trend()`,
   `main()`.

Exit codes: `0` ok, `1` partial failure (some coin or notification failed), `2` config error.
A red GitHub Actions run means exit code 1 or 2.

## Config reference (`config.json`)

Top-level defaults apply to every coin: `market` (`spot`), `interval`, `rsi_low`, `rsi_high`
(inclusive range), `period` (RSI length). `coins` is a list of symbol strings (case-insensitive,
duplicates ignored). `coin_overrides` maps a symbol to any of
`market/interval/rsi_low/rsi_high/period`; unknown keys are an error.

Trend: `trend_interval`, `trend_ema` (price above EMA = uptrend). Daily list: `daily_trend_alert`,
`daily_trend_time` (24h `HH:MM`, local time; launchd deployment only).

Behaviour: `alert_once_per_entry` (false = alert every run while in range), `use_closed_candle`
(false = live candle, matches what TradingView shows now). `notify` has `bark`, `ntfy`, `telegram`,
`macos` booleans; at least one must be true.

Owner's TradingView RSI setup for reference: RSI length 18, source close, chart timeframe 1h,
bands 20 / 30 / 70. Read `config.json` for the current values rather than assuming.

## Commands

```bash
python3 -m unittest -v test_rsi_alert.py   # run before every commit
python3 rsi_alert.py --dry-run             # live RSI + trend for every coin, sends and saves nothing
python3 rsi_alert.py --test-notify         # one test push
python3 rsi_alert.py --trend-now           # send the uptrend list now
python3 rsi_alert.py --no-daily            # normal run without the daily list (used by GitHub)
```

Locally, `--dry-run` / `--test-notify` need `BARK_KEY` in `.env` (dry run only warns if missing).

## Working rules for changes

- For anything non-trivial, give a short plan first (files affected, approach, risks) and wait
  for the owner's confirmation. Ask clarifying questions one at a time when unsure; don't guess.
- Keep the existing style: small single-purpose functions, explicit validation with clear
  `ConfigError` messages, injected `fetch` / `sleep` callables for testability, no global
  mutable state.
- Assume every network call can fail. Never let one coin or one channel break the whole run.
- Add or update tests for every behaviour change. Tests must not touch the network: pass a fake
  `fetch`, or monkeypatch `rsi_alert.http_request`. Note that default arguments bind module paths at
  import time; for full `main()` simulations copy `rsi_alert.py` to a temp dir and import it there.
- Run the suite on Python 3.9 as well when touching syntax or typing (e.g.
  `uv run --python 3.9 --no-project python -m unittest test_rsi_alert.py`).
- Keep notification lines short enough for a phone (the message test asserts <= 45 chars per line).
- After code changes, update `README.md` and this file if behaviour or config keys change.
- Binance spot weight budget: 6,000/minute per IP; one klines call costs about 2. Fine for dozens of
  coins every 5 minutes; keep `REQUEST_GAP_S` between calls.
