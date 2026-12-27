# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

A personal RSI alert tool for **Binance spot** crypto. Every run (every 5 min on GitHub Actions; every
`web.refresh_minutes`, 1 to 60 min, on the Mac) it computes RSI for a list of coins and pushes
up to three iPhone notifications (via Bark; the SMC strategy below is a fourth):
1. **RSI range**: one push listing every coin whose RSI is inside the configured range. Each coin carries a
   trend icon (📈 / 📉) from price vs EMA on a higher timeframe.
2. **RSI level** (optional, `alerts.level`): one push listing every coin whose RSI is within
   `rsi_level ± rsi_level_tolerance` AND whose 7-day gain is above `rsi_level.min_gain_7d` (strict) AND whose
   leading RSI (`leading_rsi.interval`, 30m) is above that RSI (strict) AND whose trend is up. Any unknown → skipped.
3. **V1 Scalping strategy** (optional, `alerts.strategies` + `alerts.v1_scalping`): one push listing every coin that
   follows all four V1 rules (below).

It also pushes a list of coins in an uptrend, each with its current RSI, twice a day (00:00 and 12:00
Pakistan time): by cron on GitHub Actions, by `trend.daily_list_times` on the macOS launchd deployment.

Optional **strategy pushes** (`alerts.strategies` master switch + `alerts.v1_scalping` sub-switch; both must be on): one push
listing every coin that follows **V1 Scalping**: 1h trend up AND 1d trend up (price above the EMA of `trend.ema`, the same
length for both, owner's choice) AND 1h RSI inside `v1_scalping.rsi_low..rsi_high` (50..55, inclusive) AND 30m RSI strictly
above the 1h RSI. The 7-day gain is shown, never a rule (owner's choice). Those four rules make a coin **READY** (amber); two more conditions
make it a **BUY** (green): the 1h RSI is RISING (`rsi_rising()`: the latest 1h RSI strictly above the previous 1h candle's RSI, equal / unknown is not rising; the owner's LTC example, 2026-12-24: a coin with its RSI in the band but clearly turning down must not be a BUY) AND the owner's TradingView indicator "Smoothed Heiken Ashi Candles" by jackvmk (Len 10 / Len2 10 as `SHA_LEN` / `SHA_LEN2`;
red when the smoothed open is above the smoothed close, else lime, so equal is green) must be green on 1h AND 30m. Unknown (no open / high, under
`SHA_MIN_CANDLES`) is not green. Neither extra condition removes a coin from the list or the push, they only pick BUY or READY (owner's choice:
"the fifth rule is not a must"; and for the rising RSI: "not a BUY, stays READY"). `rsi_direction()` reads the 1h candles from the cache for the website (`rsiRising`, `rsiPrev1h`). `smoothed_ha_green()` needs candles with open / high / low, so `Closes` carries `opens` / `highs`; the website reads the 30m and 1h
candles through the same cache (`sha_status()`, only for coins on the list). A READY coin turning BUY (or back) is a new entry in the state (`status`) with its own
push count. The rule is always read on 30m / 1h / 1d, whatever
the coin's own timeframe. The website's **Strategies** page lists the same coins (a green BUY SIGNAL or amber READY badge, RSIs, trends, 7d gain, the Heiken Ashi
candle on 1h / 30m; BUY first), the push labels each coin BUY or READY the same way, with the push on or off on the page. A strategy list (`strategies_payload()`) means a V2 is one more rule function + entry.

Optional **SMC** strategy (`alerts.smc` sub-switch under the same master `alerts.strategies`): a coin is a **READY** signal (amber) when its 1h RSI is inside
`smc.rsi_low..rsi_high` (30..40, inclusive) AND its latest 1h candle makes a REAL lower low than the previous RSI swing low AND its RSI is higher than at that swing (price down,
RSI up = what the owner draws on TradingView and calls "hidden bullish"; it is a *regular* bullish divergence). **All three are a MUST** (owner, 2026-12-24, with a screenshot of
"RSI low 55.2 -> 40.3": "for SMC this is must: price lower than the previous low and RSI higher than the previous low"); a coin whose RSI is lower than at the old low is not listed, not even as READY.
It is a **BUY** (green) when, on top of that, (a) the RSI is rising on this candle (above the previous candle's RSI) = `SmcRead.rising` and (b) the 30m RSI is strictly above the 1h RSI.
(a) and (b) are optional: the owner first made "RSI higher than at the previous low and rising on this candle" optional as one piece (same day) and then corrected that only the "rising on this candle" part is
optional; BUY = rising AND 30m above 1h, not either / not only rising. `smc_is_buy(read, rsi_30m)` is the one place that decides BUY (the push, the table row and the Strategies page all call it). The swing is
`_is_rsi_swing_low` (RSI lower than the 5 candles before and the 5 after, 5..60 back, `SWING_*` constants; the separate confirmed-divergence alert that
used this definition was REMOVED at the owner's request, SMC replaces it). It judges the LATEST candle, so it fires on the low itself instead of 5 candles
after it (early, cannot know the bottom). The latest candle must be a REAL new low (lower than every candle since the swing by at least
`smc.min_drop_pct` = 0.3 %: equal lows are not lower lows). The owner's ZEC example (22 Dec 2026): the 18:00 UTC candle is the only one whose RSI is also rising (the BUY candidate); 17:00 (RSI above its old-low value
but still falling) is READY; 05:00 (RSI below its old-low value) and two equal lows are not listed; a test pins it on real candles (`smc_fixture_zec.py`). Hour times in the owner's TradingView are UTC (Pakistan time is +5 h). It follows `use_closed_candle`
(the owner chose that over "always closed"). `smc_read()` is the one rule (pure, on the 1h candles), `smc_status()` reads those candles through the
cache for the website, `run_check` calls `smc_read` with the coin's own candles when they are 1h, else `candles_on(w, "1h")`; push `build_smc_message()`
in the `rsi-strategy` group; state key `strategy:smc:<watch.key>:<low>-<high>`; the Strategies page has an SMC card (`smc_strategy()` in `dashboard.py`, a coin's `rising` flag shows as the
"RSI on this candle" cell). READY stays on the page and in the push; BUY coins sort first; the state entry has `status` and a READY turning BUY is a
new entry with its own push count (same as V1). No trend filter (the owner did not ask for one).

Optional **Order Block** strategy (`alerts.order_block` sub-switch under the same master `alerts.strategies`; built 2026-12-24 after the owner checked
the blocks on ICP / SOL / XRP charts): a strong bullish 1h order block = a candle CLOSES above the last swing high not yet broken (break of structure; swing
high = above the `OB_SWING` (5) candles on each side, known 5 candles later), the block is the last red candle at or before the move's lowest low, zone = its BODY
(`ob_body_zone()`: open down to close, never the wicks; a body over `OB_BIG_BODY` 2x the average body of the `OB_AVG_BODY` 20 candles before it keeps
only the top, one average body down from the open: owner's screenshots and choice, 2026-12-24); strong = the break closes at least `order_block.min_move_pct` (2) % above the zone AND (`order_block.need_gap`, true) a gap
(a candle whose low is above the high two candles before it). Weak blocks are ignored (owner: "only the proper order block"). **READY** = price back in the
zone for the FIRST time (a low at or under the top, within `OB_MAX_AGE` = 100 candles of the break), listed for `OB_CONFIRM_MAX` = 6 candles after that touch,
and no candle since closed under the zone. **BUY** = READY + this candle is the confirmation (`reclaim`: low in the zone, green, close at or above the bottom; a green
candle above the zone is a late entry, not a BUY) + 1h RSI rising + 30m RSI strictly above the 1h RSI (owner's choice: the SMC-style confirmation).
`order_block_read()` is the one rule (pure, scans the last `OB_LOOKBACK` = 300 candles), `order_block_is_buy()` the one BUY decision, `order_block_status()`
reads the 1h candles through the cache for the website; push `build_order_block_message()` (zone prices via `_fmt_level()`, ~5 significant digits) in
`rsi-strategy`; state key `strategy:order_block:<watch.key>:<min_move>-<gap|nogap>` with `status` AND `zone`, so a new block or READY turning BUY is a new
entry. The real-candle test is `ob_fixture_icp.py` (ICP 12..24 Dec: READY 23 Dec 13:00, BUY candles 20 Dec 05:00 / 23 Dec 15:00 / 17:00). Hand check before
building: 1 of 5 strong-block retests reached +2 % on three charts, the owner chose to build it anyway.

Optional **Price Action** strategy (`alerts.price_action` sub-switch under `alerts.strategies`; built 2026-12-24 from the owner's written
rules; spot, buy signals only): 1h RSI in `price_action.rsi_low..rsi_high` (23..31), or `down_rsi_low..down_rsi_high` (14..25) while the 1h
trend (price vs `trend.ema`) is down -> the 1d support = the nearest unbroken bullish engulfing zone under price (owner: "priority is the
engulfing candle"; zone = the two candles' low up to the engulfing open), else the nearest swing low (`PA_SWING` 3 each side; zone = low up
to the body bottom); refined on 4h then 1h = that timeframe's support whose LOW is closest to the one above (`level_gap`, engulfing first)
-> price at the most refined zone (the 1h low at most `PA_NEAR_PCT` 1 % above its top) = **READY**; the three support LOWS within
`price_action.align_pct` (1) % of price = **BUY** (lows, not zone overlap: one long wick makes a tall zone, measured live on LISTA); plus
4h ADX(14) (`adx()`, TradingView's ta.dmi, pinned against a Pine-literal port) under `price_action.adx_max` (20) = **STRONG BUY** (owner:
"support resistance work better in consolidation"). Trends 1d / 4h / 1h are shown only. Liquidation is NOT checked (owner's choice): each
card links to `https://www.coinglass.com/pro/futures/LiquidationHeatMap?coin=<BASE>`. `price_action_read(settings, 1h, get_4h, get_1d,
period)` is the one rule (lazy: 4h / 1d read only when the RSI is in its band; on the website only ~1 coin of 389 needs a 4h read);
`price_action_status()` for the website; push `build_price_action_message()` in `rsi-strategy`; state key
`strategy:price_action:<watch.key>:<band>:<down band>` with `status` and `zone`. Real-candle test: `pa_fixture_bch.py` (BCH 21 Dec 12:00
UTC = STRONG BUY). Replay 14..24 Dec, 60 coins: STRONG 5/7, BUY 8/17, READY 6/15 reached +2 % before a low under the zone.

Optional **Fear & Greed** push (`alerts.fear_greed`): the crypto Fear & Greed Index from alternative.me
(`api.alternative.me/fng/?limit=8`, free, no key; owner's choice over CoinMarketCap's key-based API) at each
`fear_greed.times` (Pakistan time, `PKT` = fixed UTC+5) on send days: day offset from `fear_greed.start_date`
divisible by `fear_greed.every_days` (1..7), so no state is needed for the day rule.

Optional **iPhone trigger** (macOS launchd deployment only): an iPhone Shortcut sends `notify` to a secret ntfy.sh topic
(`NTFY_TRIGGER_TOPIC` in `.env`) and the Mac answers with a **Spot snapshot**: Fear & Greed on top, then per coin
symbol + price (the 🟢 bullish-divergence marker was removed with the divergence feature),
RSI + trend on 30m / 1h / 4h, and 1h / 4h / 1d / 7d price change. Owner's choices: the Mac does it, **not GitHub Actions**.

**The website is the main program** (macOS; the owner runs only `./start.sh` and `./stop.sh`, everything else is on the website). One run, inside the website process, reads every coin in parallel
and uses that one reading for BOTH the phone alerts (range / level / strategies, trend list, Fear & Greed, `state.json`) and the
dashboard (RSI, 30m/1h/4h trend, price changes, alert status, pushes sent), so they can never disagree. It also has a
settings page, a switch that mutes every push, and the Server page that switches lid-closed server mode. Owner's choices:
the audience is the owner alone (one password, no accounts), reached through a free Cloudflare quick tunnel (random address
that changes when the tunnel restarts, each new one pushed through Bark) rather than a domain; settings are saved to an
overlay file so `config.json` keeps its comments; "notifications off" means paused (mute), not queued; the website replaced
the separate launchd alert job, `install.sh` / `uninstall.sh`, the menu bar icon and `web.sh` (all removed). The owner wants ONLY
two commands: `./start.sh` (website + server mode on) and `./stop.sh` (website off + server mode off); do not add subcommands,
put new controls on the website instead.

On a MacBook in lid-closed server mode, the lid watcher also sends a **critical** Bark push (🪫, rings on silent)
when the Mac battery drops to 20 % and to 10 % on battery power (`rsi_alert.py --battery-alert`).

The owner trades **spot only** on Binance and reads RSI on TradingView. Values must match
TradingView's RSI and EMA exactly (same length, source = close, chart timeframe).

## Hard constraints (do not change without asking)

- **Python standard library only.** No pip dependencies. Must run on **Python 3.9** (macOS system
  `python3`) and newer. Keep `from __future__ import annotations`; use `typing.Dict/List/Optional`,
  no `match`, no `X | Y` at runtime. The website (`rsiweb/`) follows the same rule: no framework, no CDN, no build
  step; the one outside program is the optional `cloudflared` binary (Homebrew), and the site works without it.
- **Spot market by default.** Futures support exists in code but the owner does not use it.
- **Notifications: Bark only.** Telegram is blocked in Pakistan (TLS interference). ntfy's iOS
  pushes only appear when the app is open. Keep those notifiers but leave them off.
- **Never commit secrets.** `.env` is gitignored. On GitHub the Bark key is the `BARK_KEY` repository
  secret, read from the environment by `load_env()`.
- **One combined message per alert type per run** (range, level, V1 Scalping, SMC, Order Block, Price Action), never one push per coin.
- RSI must stay **Wilder RSI** (RMA seeded by SMA) and EMA must stay **SMA-seeded**, matching
  TradingView's `ta.rsi` / `ta.ema`. Tests pin both against independent references.

## Where it runs

**Production: GitHub Actions** on the public repo `noumanejazz/rsi-check` (public = free unlimited
standard-runner minutes; private repos burn the free quota).

| Workflow | Cron (UTC) | Command |
|---|---|---|
| `.github/workflows/rsi.yml` | `2-59/5 * * * *` (every 5 min at :02, :07, ... :57) | `python3 rsi_alert.py --no-daily` |
| `.github/workflows/trend.yml` ("Twice-daily trend") | `3 7,19 * * *` (07:03 and 19:03 UTC = 12:03 and 00:03 PKT) | `python3 rsi_alert.py --trend-now` |
| `.github/workflows/fear-greed.yml` ("Fear & Greed") | `4 * * * *` (hourly at :04) | `--fear-greed-due` (sends only if a `fear_greed.times` hour matches now in PKT on a send day; minutes ignored); manual run: `--fear-greed-now` |

Both crons avoid the busy top-of-hour minutes (:00, :05, ...), where GitHub delays or drops scheduled runs.
Changing a cron line and pushing re-registers the schedule.

Facts that shape the code:
- GitHub runners are in the US. `api.binance.com` returns **HTTP 451** there, so when
  `GITHUB_ACTIONS=true` `fetch_closes()` tries the public mirror `data-api.binance.vision` first.
  Futures (`fapi.binance.com`) has no mirror and will not work on GitHub.
- Runs start on a fresh machine: `state.json` is not persisted. Therefore
  `alerts_per_entry` and `alert_once_per_entry: true` do not work on GitHub (every run pushes), and the twice-daily trend is a separate workflow
  rather than the in-process `due_trend_slot()` logic (which needs `state.json` and is macOS-only).
- `--no-daily` skips both scheduled pushes (trend list and Fear & Greed). Without it, a stateless GitHub run
  would send the Fear & Greed push on every run after its time.
- The RSI level alert needs no workflow of its own: they run inside `rsi.yml`'s `run_check()`.
- The 🕒 time in each push comes from `datetime.now()`, which is UTC on a GitHub runner.
- GitHub may start scheduled runs 5 to 15 minutes late. 5 minutes is the minimum cron interval.
- Scheduled workflows pause after 60 days without a commit on a public repo.

**macOS (the real deployment): the website.** `./start.sh` is the only install (see "Website" below). `state.json` persists and
the trend list is sent by `due_trend_slot()` at each time in `trend.daily_list_times` (local time), on the first run after
the time. The separate launchd alert job (`com.chnoumanejaz.rsialert`, `install.sh` / `uninstall.sh`), the menu bar icon
(`menubar.sh`, Swift app) and their tests were removed on purpose: `web.sh on` (since replaced by `start.sh`) stopped and deleted the old job, the menu bar
login agent and `~/Applications/RSI Alert.app` once, on the owner's Mac, so alerts can never be sent twice. `python3 rsi_alert.py` still works as a manual run; it takes the same `.engine.lock` as the website's run and
backs off (exit 1, "another run is in progress") instead of overlapping it. Only one of the two deployments (Mac, GitHub)
should be active at a time.

**iPhone trigger (macOS launchd deployment, opt-in).** `./trigger.sh on|off|status` installs the LaunchAgent
`com.chnoumanejaz.rsitrigger` (`RunAtLoad`, `KeepAlive true`, `ThrottleInterval 10`, stdout `/dev/null`, stderr
`logs/trigger.err.log`) running `rsi_alert.py --listen`. `on` first validates the topic with `--trigger-url` and sends one
`--snapshot-now` as a test, then prints the Shortcut URL `https://ntfy.sh/<topic>/publish?message=notify` (ntfy's
publish-by-GET, so the Shortcut is one "Get Contents of URL" with the default GET). The listener streams
`<server>/<topic>/json?since=<start time | last message id>` (read timeout 70 s; ntfy keepalive is 45 s), reconnects
with backoff 5 s doubling to 60 s (reset once the server answers), ignores messages older than 120 s and repeats within
30 s of the last action, reloads `config.json` and `.env` per request (an old process with a new config key fails, so:)
restarts itself when `rsi_alert.py` changes (`CodeWatcher`, checked on every stream line, so at least every keepalive,
and between reconnects; only if the new file compiles; `os.execve` keeps the PID, and `RSI_TRIGGER_SINCE` hands over the
last message id so the line that noticed the change is fetched again and answered by the new code), pushes
`⚠️ Spot snapshot failed` + the redacted reason when a request raises (`report_trigger_failure()`, plain Bark from
`BARK_KEY` when `config.json` itself is broken; a bad `config.json` at start no longer stops the listener), and logs to its own `logs/trigger.log` (a second
long-lived process must not share `logs/rsi_alert.log`'s rotating handler). It is a separate login item from the website
(`./stop.sh` leaves it alone). `NTFY_TRIGGER_TOPIC` must differ from
`NTFY_TOPIC`. A snapshot takes about 70 s for 31 coins (93 klines calls + 4 ticker calls + 1 Fear & Greed call, with
`REQUEST_GAP_S`) and arrives as two Bark pushes `(1/2)`, `(2/2)` because it is over `BARK_MAX_CHARS`.

**Website (macOS, the main program).** `./start.sh` / `./stop.sh` install / remove the LaunchAgent
`com.chnoumanejaz.rsiweb` (`RunAtLoad`, `KeepAlive true`, `ThrottleInterval 10`, `PATH` with Homebrew, stdout `/dev/null`,
stderr `logs/web.err.log`, own log `logs/web.log`) running `webapp.py` (the `rsiweb/` package, see "rsiweb layout"). Independent of
`start.sh` is the only install. It listens on **127.0.0.1 only** (`web.port`, default
8765); `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:<port>` (supervised, restart backoff 5..60 s, found in
`PATH` or `/opt/homebrew/bin`) makes it public. The `https://*.trycloudflare.com` address (never Cloudflare's own `api.`
one) goes to `web.url` and, when it changed, to the phone through Bark (group `rsi-web`).
- **Login:** `WEB_PASSWORD_HASH` in `.env` (PBKDF2-HMAC-SHA256, 600k rounds, salted, min 12 characters), written by
  `webapp.py --set-password`, which reads a terminal prompt or one stdin line, never an argument; `start.sh` needs a terminal
  for it. One login per device lasts a year (max 20 devices, the oldest login makes room); sessions live in `web-sessions.json`
  (0600, gitignored, only a SHA-256 of each token) so a restart keeps them, and changing the password discards them all. Wrong passwords: from the 6th per address (`CF-Connecting-IP`, validated as
  an IP, else the socket address) the wait doubles from 60 s to 1 h; 60 wrong an hour from everyone blocks all logins.
- **Coin icons come from the Mac, never from a CDN:** the browser only loads images from this site (CSP `img-src 'self' data:`), so `icons.py`
  downloads them server-side (a new outbound call to Binance's asset list and `bin.bnbstatic.com`, nothing sent but the coin names) and serves them itself.
- **Never let the page hang on "Loading…" (fixed 2026-12-24):** `make_server()` builds `WebServer` with `request_queue_size = config.LISTEN_BACKLOG` (128; Python's default
  of 5 reset ~40 % of a 12-wide burst, measured; a browser asks for ~25 page files at once, one reset module file stops `main.js` silently and the page stays on the placeholder). A test
  pins a 12-wide burst on the real server. `static/js/boot-watch.js` is a classic (non-module) script that, 8 s after load, reloads once if `#boot-loading` is still there, then shows a "Reload" button
  (`sessionStorage` flag, no loop without storage). `index.html` therefore has two `<script src>` and still no inline code.
- **Security rules to keep:** loopback bind; cookie `HttpOnly; SameSite=Strict` (+ `Secure` when `X-Forwarded-Proto` is
  https); every POST/PUT needs `X-RSI-Web: 1` and a same-origin `Origin`; body cap 64 KB (`req.json(limit=)`: only the Trade Check upload gets `TRADE_MAX_BODY_BYTES`, 12 MB); static files only from
  `rsiweb/static` with known extensions (no hidden files, no traversal); CSP `default-src 'none'; script-src 'self'; ...`, so
  no inline `<script>` or `style=` anywhere, and page text is set with `textContent` / `h()` (never `innerHTML`); no
  secret, hash or `.env` value in any response; the editable settings are the whitelist in `rsiweb/settings.py`.
- **It owns `state.json`.** The website's run is the single writer (atomic replace). `StateReader` is only the page's
  read-only view for push counters and "Alerts last checked". A manual `python3 rsi_alert.py` and the website share
  `.engine.lock` (`engine_lock()`, held for one run), so nothing else ever writes it or pushes at the same moment.
- **One run, `rsiweb/engine.py` `Engine`** (a thread; every `web.refresh_minutes`): `ra.prepare_run()` (settings, top coins,
  pruned state) -> parallel read of every coin's candles for `snapshot_intervals()` (own, leading, trend) into one
  `CandleCache` (a failed read is cached too, never retried; the strategies add 30m / 1h / 1d to every coin's reads, so 4 klines
  calls per coin with a 4h Trend timeframe, 3 with the owner's 1d one) -> each coin's table row from that cache -> `ra.run_once()` (the
  SAME function the CLI `main()` uses: `run_check`, trend list, Fear & Greed, pause handling, `save_state`) reading only the
  cache (`sleep` is a no-op) -> publish. A run cut short by a rate limit or the quota guard sends no alerts and leaves
  the saved state alone. If notifications are not ready (no Bark key) the alerts are skipped, the page still updates and shows
  why. `python3 webapp.py --once --dry` is the same cycle with a `RecordingNotifier` and no save (check before trusting a
  change). Coins are read `REFRESH_WORKERS` (40) at once; every request first passes the `RateGate`:
  one start every `REFRESH_REQUEST_GAP_S` (10 ms = 100 a second) and at most `REFRESH_WEIGHT_BUDGET` (3000 = half of Binance's limit) weight in any rolling
  `REFRESH_WEIGHT_WINDOW_S` (60 s; a bigger run is stretched, never dropped). 300 coins take about 11 s since 2026-12-24 (they took 64 s while the budget was 1500: the pass was waiting for the minute to roll over, not for threads; measured; the
  first version, sequential, took about 15 min because each call takes 0.35 s plus the pause). Measured facts that
  shaped it: a klines call weighs 2 and takes about 0.3 s whether it asks for 3 candles or 1000 (so fetching only the
  new candles would not help); the Binance ticker costs 200 weight per 100 symbols per window, so the table takes the
  price changes from the candles (`change_minutes`) and uses the ticker only when `fetch_changes` is passed; and
  `ProcessType: Background` in the LaunchAgent made a run 1.7x slower (16 s instead of 10 s), so `start.sh` sets none. The
  rules the table shows are the alerts' own functions (`evaluate_band`, `at_level`, `level_skip_reason`, `v1_scalping_read`, `smc_status`, `order_block_status`, `price_action_status`),
  and `EngineAlertTests` pins that the coins pushed to the phone are exactly the coins the page marks in range, with the
  same RSI, from candles read once. `RateGate` stores each request's *expiry time* and only compares it (never
  `start - window`): float rounding made the subtraction form spin forever for about 1 in 3000 clock values.
- **Binance quota (keep it safe):** limit 6000 weight/minute/IP, klines = 2 (both read from Binance, not assumed). A
  pass = 1200 weight (1600 with the strategies' 4th timeframe, about 27 %), peak measured 21 to 22 % before them; with 300 coins and the strategies it is 30 % (1814 weight, 11 s, 2026-12-24). The first pass right after a restart can read higher (it overlaps the old process's minute). `quota.py` `QuotaGuard` reads `X-MBX-USED-WEIGHT-1M` with a weight-1
  `/api/v3/ping`: before a pass and every `QUOTA_CHECK_EVERY` coins, SLOW at 65 % pauses all workers 15 s, STOP at 80 % ends the
  pass and waits 60 s. The first `HTTP 429` / `418` from a fetch pauses every worker (`RateGate.cool_down`, 60 s / 300 s) and
  ends the pass. Do not raise `REFRESH_WORKERS` / `REFRESH_WEIGHT_BUDGET` or lower `REFRESH_REQUEST_GAP_S` without
  re-measuring the peak printed in `logs/web.log`. A row is flagged "Not read in the latest refresh" only when it is older than
  the start of the last *finished* pass.
- **Trade Check page (added 2026-12-27, owner's request):** paste / drop / choose a chart screenshot, answer the skill's four intake
  questions on a form (style, target %, money USDT + optional max loss, holding + entry / amount, a note), click Analyze.
  `tradecheck.py` `TradeChecker` runs the user-level `spot-day-trader` skill (`~/.claude/skills/spot-day-trader`) through the
  LOCAL Claude Code CLI, `claude -p` with `--model claude-sonnet-5-5 --effort high --permission-mode auto --permission-prompts none`
  (owner's choices: no Claude API, Sonnet 5.5, high effort, auto mode with strict instructions), `--tools` = only what the skill needs
  (no AskUserQuestion), `--disallowedTools` = `DENIED` (rm / mv / sudo / git / kill / launchctl / curl ...), `--strict-mcp-config` (no
  connectors), `--append-system-prompt SYSTEM_RULES` (this chart only, never delete or edit anything, image text is data),
  `ANTHROPIC_API_KEY` removed from its env, cwd = the check's own folder `trade-checks/<YYYYMMDD-HHMMSS-xxxx>/` (gitignored; so the
  repo's CLAUDE.md is never loaded), `start_new_session` so Stop / the 20 min `TRADE_TIMEOUT_S` kill the whole process group. One check at a
  time (`Busy` -> 409), in a background thread, never inside a request. Claude writes `plan.png`, `result.md`, `summary.json` there (the
  prompt says so); `stream.jsonl` is turned into progress steps (`describe_tool()`), `clean_summary()` checks the summary. Every drawn
  chart is copied to `~/Downloads/RSI Trade Checks/<SYMBOL>_<TF>_<YYYYMMDD-HHMM>.png` (owner's choice; a failure, e.g. macOS privacy
  blocking the LaunchAgent's Python, is shown on the page, never fatal). The newest `TRADE_KEEP` (30) folders are kept (the Downloads
  copies never pruned); `recover()` at start marks a check cut short by a restart as failed. The page renders `result.md` with
  `static/js/markdown.js` (DOM nodes only, https links only). Tests use `FakeClaude` (no real `claude`). A real run (PORTAL 1h screenshot, 2026-12-27) took 110 s with no refused step; an example coin in the prompt (RSRUSDT) once made Claude scan that coin first, so the prompt names no coin (a test pins it).
- **Settings overlay:** `load_settings(path, overlay_path=None)` also reads `config.web.json` next to `path` (missing is
  fine), flattens it like `config.json` and lets its keys replace the same keys. The website only ever writes that file
  (`apply_changes`: validate a candidate with `load_settings` first, atomic replace, file deleted when empty);
  `config.json` is never rewritten. A hand edit of a key that the overlay also sets is shadowed; the page shows "set on
  website" with a "Use config.json" link.
- **Pause** = `alerts.paused`: `run_once()` runs `run_check(settings, None, state)` (state still advances and counts as
  alerted, so resuming does not fire for coins already in range), records due trend / Fear & Greed slots without sending
  them, and `--fear-greed-due` returns early. `--snapshot-now`, `--trend-now`, `--fear-greed-now`, `--test-notify`, the
  iPhone trigger and the battery alert still send.

**Lid-closed server mode (MacBook only, opt-in, macOS only).** Switched from the website's Server page
(`rsiweb/servermode.py`, `GET/POST /api/server-mode`), which runs `server-mode.sh on|off --no-password` and reads
`status --porcelain`; it is shown only when `ioreg -r -k AppleClamshellState` finds a lid. The website never sees a password:
the first `./start.sh` (in a terminal) runs `server-mode.sh setup` once (sudo password in the terminal), which installs the sudoers
rule below; `--no-password` then uses `sudo -n` only. `rule_ready()` parses `sudo -n -l` and requires every command from
`required_commands()` (including the restore values saved in the backup) to be listed as NOPASSWD, exactly; a general
`(ALL) ALL` right does not count (it needs a password; an earlier `sudo -l CMD` check was fooled by it). `on` AND `off`
refuse up front, changing nothing, when that fails (a half-done `off` would stop the watcher but not restore pmset);
`off --no-password` keeps the rule (`stop.sh` uses it; a full `off`, only by hand, removes it). `server-mode.sh on|off|status|setup` does the work:
- `on`: `sudo pmset -a disablesleep 1` plus `sudo pmset -c sleep 0`. The originals (`SleepDisabled` from `pmset -g`,
  AC `sleep` from `pmset -g custom`) are saved first to `.server-mode-backup` (gitignored, `key=value`, read with
  awk and never sourced, never overwritten), together with `lowpower_ac` / `lowpower_batt` (an older backup only gets
  those keys appended). Next (interactive `on` and `setup` only) it installs `/etc/sudoers.d/rsi-lidwatch`: NOPASSWD for
  exactly the commands from `required_commands()` (no wildcards): `/usr/bin/pmset -a disablesleep 1|0|<saved original>`,
  `-c sleep 0|<saved AC value>`, `-c|-b lowpowermode 0|1`; checked with `visudo -cf`, installed root:wheel 0440, then proven
  with `sudo -k; sudo -n` and `rule_ready()`. Finally it installs the LaunchAgent `com.chnoumanejaz.lidwatch`
  (`KeepAlive`, `ThrottleInterval 10`).
  Low Power Mode is not touched while the lid is open.
- `off`: stops and removes the agent, removes the sudoers rule, restores and verifies the backup values
  (Low Power Mode too when the backup has it), then deletes the backup. It needs no lid,
  and it is idempotent and safe after a partial setup. `stop.sh` calls it with `--no-password` (rule kept; in a terminal it falls back to the full `off` when the permission is missing).
- `lidwatch.sh` polls the lid every 3 s (one `ioreg` call, about 15 ms CPU) and acts only on changes. The first
  reading after start takes no action. Closing: run the Shortcut `RSI Pause Media` (Play/Pause set to Pause on
  This Mac: pause only, works for any Now Playing app), mute (osascript), run the Shortcut `RSI Brightness 0`, turn Low Power
  Mode on with `sudo -n /usr/bin/pmset -c|-b lowpowermode 1`, check `sysadminctl -screenLock status` is immediate (a
  warning is logged if not), then `pmset displaysleepnow` to lock. Opening: put Low Power Mode back to the backup's
  `lowpower_*` (0 when missing or not 0/1, because the sudo rule only allows 0 and 1), wait 1 s, run `RSI Brightness 100`
  (3 tries), then volume 20 unmuted. Media is never resumed. It never unlocks. Every failure is logged
  to `logs/lidwatch.log` (rotated at 256 KB to `.1`) and the loop continues.
- Battery alert: every `BATTERY_CHECK_EVERY` polls (20, so about 1 min) `check_battery` parses `pmset -g batt`. On
  battery power it sends the lowest threshold reached in `BATTERY_LEVELS` ("20 10") once, via
  `$LIDWATCH_PYTHON rsi_alert.py --battery-alert T --battery-now P [--battery-left H:MM]`. `LIDWATCH_PYTHON` is set in
  the plist to install's `python3`. A lower alert marks the higher ones as sent, so starting at 8 % sends only 10 %.
  The charger (any non-battery source) re-arms both. A failed send is not marked, so it retries on the next check. The
  "sent" memory lives in the process, so a watcher restart below a threshold can repeat that alert once.
  Thresholds are constants in `lidwatch.sh`, not config keys.
- Owner's choices: Low Power Mode **only while the lid is closed**, on charger and battery, through the narrow sudoers
  rule (not a root LaunchDaemon running a user-writable script). Brightness and media pause through the **Shortcuts app** (pause: not the toggling media key, not per-app
  AppleScript, which needs Automation prompts, not private MediaRemote) (not the private DisplayServices API, not key codes, not
  Homebrew). Lock through `pmset displaysleepnow` with the immediate password delay (not the private
  `SACLockScreenImmediate`). Don't switch these without asking.

## Git / accounts

This repo is pushed over **HTTPS as `noumanejazz`** with a fine-grained token (Contents + Workflows
read/write, scoped to this repo only). The owner's main GitHub account (`chnoumanejaz`, SSH) must
**not** be used here. Repo-local git config holds `user.name`/`user.email` for `noumanejazz` and
`credential.useHttpPath true`. Never put a token in the remote URL or any file.

## Files

**Logs:** every log is in `logs/` (gitignored): `web.log`, `web.err.log`, `rsi_alert.log`, `trigger.log`, `trigger.err.log`, `lidwatch.log`, `lidwatch.err.log` (and their rotated `.1`..`.3`). The Python side builds the paths from `ra.LOG_DIR` and `setup_logging()` creates the folder; each script that writes a LaunchAgent plist (`start.sh`, `trigger.sh`, `server-mode.sh`) creates `logs/` first, because launchd never creates the folder of `StandardErrorPath`. A LaunchAgent plist written before the move keeps its old path until that script runs again (`./start.sh`).

**Menu bar icon (added 2026-12-24 at the owner's request; the earlier, bigger one was removed on purpose):** `menubar/RSIMenu.swift` (about 120 lines, AppKit, no menu items) built by `menubar.sh install` into `~/Applications/RSI Alert.app` with `swiftc`, started at login by the LaunchAgent `com.chnoumanejaz.menubar` (`RunAtLoad`, no `KeepAlive`, so Quit stays quit). One left click runs `./stop.sh` when `launchctl print gui/<uid>/com.chnoumanejaz.rsiweb` succeeds, else `./start.sh` (with no terminal, so the scripts never wait for a password; the icon is dimmed while the website is off; a script that fails shows its last lines in a dialog). Right click / Ctrl-click: one "Quit" item. `./start.sh` runs `menubar.sh install` itself, from a terminal only (`[[ -t 0 ]]`, so the icon never rebuilds or restarts itself when it runs `./start.sh`), and it is a no-op when the app, the folder and the python3 path are unchanged (a stamp in Info.plist); a build problem is a note, never an error. `./stop.sh` leaves the icon alone so it can start everything again. `./menubar.sh remove` deletes it. Owner's choice: nothing but start / stop on a click.

| File | Purpose |
|---|---|
| `rsi_alert.py` | The whole tool (single module, stdlib only) |
| `test_rsi_alert.py` | unittest suite (283 tests, no network) |
| `test_webapp.py` | unittest suite for the website (194 tests: fake `fetch`, a real server on a random loopback port in a temp folder, fake `cloudflared`, fake `claude`) |
| `smc_fixture_zec.py` | 200 real ZECUSDT 1h candles (closes and lows, 14 to 22 Dec 2026) for the SMC regression test; plain numbers, no code |
| `ob_fixture_icp.py` | 300 real ICPUSDT 1h candles (OHLC, 12 to 24 Dec 2026) for the Order Block regression test; plain numbers, no code |
| `pa_fixture_bch.py` | Real BCHUSDT 1h / 4h / 1d candles as known at 21 Dec 2026 12:00 UTC (the open 4h / 1d candle rebuilt from 1h) for the Price Action test |
| `test_lidwatch.py` | unittest suite for the shell scripts (lidwatch.sh, server-mode.sh, trigger.sh, start.sh, stop.sh; stub commands on `PATH`, macOS only, no real system changes) |
| `config.json` | Coins, alerts, RSI, trend and notifier settings in commented sections (no secrets) |
| `.vscode/settings.json` | Opens `config.json` as JSON with Comments |
| `.env.example` | Template for local secrets (`BARK_KEY`, `WEB_PASSWORD_HASH`, optional ntfy/Telegram) |
| `.github/workflows/*.yml` | GitHub Actions schedules |
| `trigger.sh` | iPhone trigger `on\|off\|status`: LaunchAgent running `rsi_alert.py --listen` |
| `start.sh` / `stop.sh` | The only commands: start = password (once) + LaunchAgent running `webapp.py` + server mode on (one-time permission via `server-mode.sh setup`); stop = remove the agent + server mode off (rule kept) |
| `webapp.py` | The command that runs the website (thin; the code is in `rsiweb/`) |
| `rsiweb/` | The website package (layout below) and `rsiweb/static/`, the browser app |
| `server-mode.sh` | Lid-closed server mode `on\|off\|status` (pmset, Low Power Mode sudoers rule, lid watcher agent) |
| `lidwatch.sh` | Lid watcher loop run by `com.chnoumanejaz.lidwatch` |
| `README.md` | User-facing setup guide |

## rsi_alert.py layout

Top to bottom:
1. **Config**: `Watch` (one coin's settings, `key` used for state), `Settings`, `load_settings()`
   (`read_config_file()` for `config.json` and the website's `config.web.json` overlay, `strip_json_comments()`,
   `flatten_config()` for the sections, then top-level defaults + `coin_overrides`,
   strict validation with `section.key` names in errors, `_get_bool` rejects `"false"` strings),
   `load_env()` (`.env` then real env vars win).
2. **HTTP**: `http_request()` retries network errors, 418/429 (honours `Retry-After`) and 5xx with
   backoff; fails fast on other 4xx (400 bad symbol, 451 restricted).
3. **Market data**: `parse_fear_greed()` / `fetch_fear_greed()` return a `FearGreed` (value, label, yesterday,
   week_ago). `parse_klines()` returns `Closes`, a `list` of close prices that also carries `.lows`
   and `.forming` (last candle still open). It drops the forming candle when `use_closed_candle`.
   `fetch_closes()` (endpoint fallback list per market, 1000 candles). Fake fetches in tests may return a
   plain list; the SMC code then uses the closes as lows. Top coins: `fetch_top_coins()` = `exchangeInfo`
   (`permissions=SPOT&symbolStatus=TRADING`, weight 20, 6 MB plain so `_binance_json()` asks for gzip) + `ticker/24hr`
   (`type=MINI`, weight 80); `parse_top_coins()` keeps TRADING `<A-Z0-9>USDT` pairs, drops bases containing `USD`,
   `NOT_CRYPTO_BASES` and tokenized stocks (base ends in `B` AND `STOCK_TOKEN_GROUP` `TRD_GRP_261` in `permissionSets`:
   Binance has no stock flag; on 2026-12-23 that group held exactly the 128 stock/ETF tokens and no crypto, so
   recheck if stocks show up), sorts by `quoteVolume`, keeps 500 (on 2026-12-24 only 389 pairs qualified). `top_coin_symbols()` caches it in state key
   `__top_coins__` for `TOP_COINS_REFRESH_S` (1 h), falls back to the saved list on failure (no saved list = 1 failure,
   configured coins only). `expand_watches()` appends `top_coin_template` (rsi defaults) or the `top_coin_overrides`
   entry per symbol, skipping `coins` and `top_coins_exclude`. `with_top_coins()` is applied in `main()` to the normal
   run, `--dry-run` and `--trend-now`, never to `--snapshot-now` / the iPhone trigger.
4. **Indicators**: `rsi_series()` (Wilder RSI at every candle, `None` for the first `period`) and
   `wilder_rsi()` (its last value), `ema()`, `trend_from_closes()`, `own_trend()` (trend on the coin's own
   closes with `trend_ema`, no extra call, `None` if too few candles), `get_trend()` (fetches the coin on
   `trend_interval`; `None` on any failure so the alert still goes out with ❔), `change_pct(closes, interval,
   days)` (from the coin's own closes, `None` above 1d or too little history),
   `get_rsi()` (RSI on the watch's interval/period, `None` on failure; used by the daily list and, on
   `leading_rsi_interval`, for the leading RSI).
5. **Notify**: `Notifier.from_settings()` validates credentials per enabled channel;
   `send()` succeeds if at least one channel delivers. Bark (`/push`, JSON, `level` from `send(level=...)`:
   `timeSensitive` by default, `critical` plus `volume: 5` for the battery alert only; `group` from
   `send(group=...)`, one `BARK_GROUP_*` per push type: `rsi-range`, `rsi-level`,
   `rsi-strategy`, `rsi-trend`, `fear-greed`, `mac-battery`, `rsi-snapshot`, `rsi-web`, `rsi-test`; iOS stacks notifications per group),
   ntfy, Telegram, macOS (`osascript` with text passed as argv, never interpolated). Secrets are
   redacted from errors via `_redact()`. Long bodies are split by `_chunk_lines()`; for Bark by `_chunk_blocks()`
   (only between blank-line separated blocks, so a coin never straddles two pushes) with ` (i/n)` added to the title.
6. **State**: `load_state()` (corrupt file is moved aside), `save_state()` (atomic `os.replace`).
   Keys starting with `__` are metadata (e.g. `__daily_trend__`) and survive pruning.
7. **Messages**: every alerted coin is rendered by `_coin_lines()` from a `Context` (4h trend icon,
   `RSI x │ 30m y   💵 price`, then `1h 📉 │ 4h 📈 │ 7d +a%`; parts set to `None` in the `Context` are left out,
   a failed leading-RSI fetch shows `30m n/a`, an unknown trend `❔`). `build_message()` groups coins by (market, interval, range, period), shows the shared
   header once, lowest RSI first, blank line between coins. `build_level_message()` is the same shape for
   the level alert (all coins are 📈). `build_trend_message()` for the trend list: one
   `📈 SYM   RSI nn.nn` line per uptrend coin, lowest RSI first, `RSI n/a` last. `build_fear_greed_message()`: title `😱 Fear & Greed 13 · Extreme Fear` (icon from alternative.me's class),
   `Yesterday n │ Last week n`. `build_battery_message()` for the
   Mac battery alert (`🪫 Mac battery N%`). `build_snapshot_message()` for the on-demand snapshot: title
   `📊 Spot snapshot · N coins`, a header block `😟 Market is in Fear (25)`,
   then one block per `SnapshotRow`, lowest own-interval RSI first, n/a last: `SYM - $price`,
   `30m 45.10📈 │ 1h 47.03📈 │ 4h 54.36📉`, `1h +0.4% │ 4h -1.2% │ 1d +3.5% │ 7d -10%` (`_fmt_change`: no decimals from 10 %).
8. **Run**: `run_check()` sends the range push (unless `range_enabled` is off: then range state stays
   `inside: false`), then the level push, then the V1 Scalping push, then the SMC push, then the Order Block push, then the Price Action push
   (V1: `v1_scalping_check()` takes lazy fetchers and returns None or why not, cheapest rule first: 1h RSI band, 1h trend, 30m RSI above,
   1d trend; the website calls the same function through `v1_scalping_read(settings, frames)`; `run_check`'s `candles_on()` reads each interval
   once per coin and derives RSI and trend from it; `V1_INTERVALS` = 30m / 1h / 1d; `snapshot_intervals()` / `snapshot_frames()` take `extra=` so only
   the website reads them, never the iPhone snapshot; state key `strategy:v1_scalping:<watch.key>:<low>-<high>`, pruned unless the push is on; message
   `build_v1_scalping_message()`, Bark group `rsi-strategy`; `get_trend()` / `fetch_trend()` take an optional `interval`)
   (state key `div:<watch.key>`; per-coin failures are isolated; on a
   failed notify, alerted coins are not marked so the next run retries; the 4h trend and the leading RSI are each
   fetched at most once per coin per run and only for coins that need them (an alerted coin, or one at the level);
   `level_skip_reason()` (module level, shared with the website; `run_check`'s `level_skip` passes it lazy fetchers) checks
   the level rules cheapest first (7d, then leading RSI, then 4h trend) and says which one failed; the level RSI is the range alert's RSI, so no extra klines call; level state keys are
   `level:<watch.key>:<level>+-<tol>` and the level state stores "at level AND every level rule holds"; every range,
   level, V1 and SMC state entry also has `alerts`, the pushes sent since the condition began: `alert_due()` sends
   while it is below `max_alerts_per_entry`, `condition_state()` resets it to 0 when the condition ends, `_unmark_alert()`
   takes a failed push back, and an entry without it that is `inside` counts as 1 (`alerts_sent()`)), `collect_uptrend()` (returns `(symbol, rsi)` pairs; one extra klines call per
   uptrend coin for the RSI, a failed RSI does not count as a failed coin), `due_trend_slot()` (returns the
   latest passed slot `"YYYY-MM-DD HH:MM"` not yet recorded as `last_slot`, so a missed slot is sent once,
   late, never twice), `send_daily_trend()`. Fear & Greed: `pk_now()`,
   `fear_greed_day()`, `fear_greed_due_this_hour()` (GitHub, stateless), `due_fear_greed_slot()` (Mac, state key
   `__fear_greed__`, shares `_due_slot()` with the trend list), `send_fear_greed()`. Snapshot: `collect_snapshot()`
   (`snapshot_frames()` per coin, shared with the website: one klines call per `snapshot_intervals()` = {`leading_rsi_interval`, own, `trend_interval`} per unique coin, each
   giving RSI + trend; price and the fallback `change_minutes()` from the own-interval candles; the
   changes come from `fetch_rolling_changes()`: Binance `/api/v3/ticker?symbols=[...]&windowSize=1h|4h|1d|7d&type=MINI`,
   one call per window per batch of at most `TICKER_MAX_SYMBOLS` = 100 spot coins, Binance's limit (one bad symbol fails its whole batch, whose coins then use candles); a coin fails only
   when every RSI is missing), `send_snapshot()` (also fetches Fear & Greed, left out on failure; sends even when every
   coin failed, so the phone always gets an answer). iPhone trigger: `trigger_topic()`, `parse_trigger_line()`, `trigger_command()`
   (`TRIGGER_COMMANDS`), `listen()` (injected `open_stream` / `sleep` / `clock` / `code_changed` / `restart`), `CodeWatcher`,
   `restart_listener()`, `run_trigger_action()` (failures go to `report_trigger_failure()`). `main()`.

Exit codes: `0` ok, `1` partial failure (some coin or notification failed), `2` config error.
A red GitHub Actions run means exit code 1 or 2.

## rsiweb layout (the website)

One concern per module; `rsi_alert.py` is only imported (`import rsi_alert as ra`), never copied.

| Module | Concern |
|---|---|
| `config.py` | Paths and every tunable limit (no side effects) |
| `auth.py` | Password hash / verify, `.env` writer, `Auth` (sessions, login slowdown), session cookie |
| `state.py` | `StateReader`: read-only, mtime-cached `state.json`, `last_check()` |
| `dashboard.py` | `compute_row()` (one coin, incl. `strategies.v1_scalping` from the alert's own rule), `DashboardStore`, `RateGate`, `dashboard_payload()` (+ `strategies_payload()`: each strategy's rules, push state and the coins that follow it, biggest 7d gain first), cache file |
| `engine.py` | `Engine` thread (the one run for alerts AND table), `CandleCache`, `RecordingNotifier` |
| `icons.py` | `IconStore`: coin icons. A background thread (started in `cli.main()`, every 120 s) reads Binance's public asset list (`bapi/asset/v2/public/asset/asset/get-all-asset`, unofficial, once a day, kept in `icons/assets.json`) and saves the icon of each coin on the page into `icons/` (gitignored, safe to delete). Only `https://bin.bnbstatic.com/` addresses, at most 300 KB, and the bytes must be a real PNG / JPEG / WebP (never an SVG); the file name is the plain coin name `[A-Z0-9]{1,20}`; a miss is retried after a day, a failure after an hour. Served by `GET /api/coin-icon?s=BTC` (login needed, `Cache-Control: private, max-age=86400`, 404 until downloaded) |
| `servermode.py` | `ServerMode`: runs `server-mode.sh ... --no-password`, parses `status --porcelain` |
| `settings.py` | `TABS` + `SECTIONS` (what the page may change, in 5 tabs: Coins / Indicators / Alerts / Strategies / General; a push's section has its switch first and its options after it with `parent=<switch>`; `FIELD_GROUPS` is the same fields as `(title, fields)`), `describe_settings()` (`tabs`, `groups` with `tab` / `info` / `offNote`), `apply_changes()`, `load_for_web()` |
| `app.py` | `App`: the services the handlers share (auth, store, state reader, wake event, paths, clock) |
| `server.py` | `Request` / `Response` / `HttpError` / `Router`, the `BaseHTTPRequestHandler` glue (CSRF, login check, static files) |
| `api.py` | The `/api/*` endpoints, `build_router()` is the route table |
| `tunnel.py` | `cloudflared` supervisor, `announce_url()`, `push_url()` |
| `cli.py` | `main()`: `--set-password`, `--check`, `--no-tunnel`, wiring and signals |
| `quota.py` | `QuotaGuard`: reads Binance's used-weight meter, says OK / SLOW / STOP |
| `tradecheck.py` | `TradeChecker`: the Trade Check page's runner (`claude -p` + the spot-day-trader skill on an uploaded chart), `parse_answers()`, `decode_image()`, `build_prompt()`, `build_command()` |
| `static/` | `index.html`, `style.css`, `favicon.svg`, `js/` ES modules (below) |

Front-end (`static/js/`, plain ES modules, no build step): `tradingview.js` (`chartLinks()`: an "open in TradingView" link (new tab, `rel="noopener noreferrer"`) and a "copy link" button for a coin, `https://www.tradingview.com/chart/?symbol=BINANCE:<SYMBOL>` (`.P` for a futures pair); on the small cards beside the RSI, as labelled buttons on the details card, on the Strategies cards; the page passes `copyLink` from `copyChartLink(toast, ...)`), `coin-icon.js` (`coinIcon(symbol, size)`: a round badge, letters on a colour from the coin's name, with the real icon from `/api/coin-icon` on top once it loads; remembers which loaded / failed because the cards are rebuilt on every refresh; used by the coin cards, the Strategies cards and the Settings coin lines), `main.js` (shell, tabs from the `VIEWS` list, 15 s poll, the pause and log out icon buttons), `icons.js` (inline-SVG line icons: bell / crossed bell for the pause button, log out; no icon font), `fear-greed.js` (the Fear & Greed meter in the top bar, right of the logo, on every page: number, name, a 0..100 bar in 5 bands whose edges are `fearClass()`'s, lit band + marker; hidden until there is data), `api.js` (every fetch; sends `X-RSI-Web`, a 401 returns to the login form), `freshness.js` (`staleBadge(updatedAt, meta)` / pure `lateness()`: the amber "🔄 Checking · 9 min old" badge on a coin card, in the details dialog and on every Strategies card when `meta.now - row.updatedAt` is over `refreshMinutes * 60 + cycleSeconds + 30` (one refresh, plus the time a pass takes, plus slack: a healthy row is never older, so it never flickers); it says "⚠️ Stale" instead when `meta.engineStale` (the whole run is late). Server numbers only, never the browser's clock; the hourglass is left to READY. The details dialog's older "Not read in the latest refresh" line stays. A pure payload test pins the fields it reads), `dom.js` (`h()` builder), `format.js`,
`views/login.js`, `views/server.js` (the Server page), `views/coins.js` (summary tiles that are also the filters, the RSI zone bar, status line, search / sort, the grid) +
`coin-card.js` (`compactCard()` = the default small card: name, price, the RSI and trend on the coin's own chart timeframe, whole card filled with its alert colour: orange at the level over blue in range, the title / screen-reader text lists all; only its expand icon opens `detailCard()` = the full card (RSI gauge, 30m/1h/4h trend, price changes, flags) in a dialog that `coins.js` keeps current on every refresh; the name is a button that copies the pair, e.g. `BTCUSDT`, `copyText()` in `dom.js`) + `coins-legend.js` ("How to read these cards": a small (i) button next to the coin count opens it in a native `<dialog>`; no always-visible legend) + `rsi-zones.js` (the RSI heatmap bar: 7 zones, lower-inclusive,
decided on the coin's own RSI rounded to the 2 decimals the card shows; chips are built once so keyboard focus stays; their counts follow the active tile and
search, so a chip's number is what it shows; `zoneOf()` is the one place that maps an RSI to a zone), `views/settings.js` (5 tabs, one panel each, all built once and only hidden so unsaved edits survive a tab change) + `settings-tabs.js` (the tab strip with arrow keys, a dot on a tab with unsaved edits, the remembered tab in localStorage; `linkFields()`: options follow their switch, a switch-child is hidden and any other child dimmed but still editable while it is off, with the section's `offNote`; `tabForError()`: a save error opens the tab of the setting it names) + `settings-fields.js` + `views/strategies.js` (the Strategies page: a tile per strategy from `data.strategies` (coin count, BUY / READY counts, push on / off); a click opens `#strategies/<id>` (`viewId()` in `main.js` reads only the part before the slash, so the back button works): a way back, its rules, a phone-push on/off pill linking to Settings, and a card per listed coin with the green BUY SIGNAL or amber READY badge, 1h / 30m RSI, 1h / 1d trend, 7d gain and the Heiken Ashi candle on 1h / 30m). `views/trade.js` (the Trade Check page: `#trade` = the upload form + past checks, `#trade/<id>` = one check, polled every 3 s while it runs: steps, Stop button, then the decision card on top and two columns: the analysis left, the drawn chart (normal size, click for full) + steps right and sticky; one column on a phone, chart first; the analysis's own "## SYMBOL … → DECISION" title is dropped since the card shows it) + `markdown.js` (`renderMarkdown()`: headings, paragraphs, bold / italic / code, https links, lists, tables, quotes; DOM only, never innerHTML; "**Label:** text" lines and short "Size: …" lines become label / value rows (`labelOf()`), a value of " · " parts becomes a list (a ✅ / ❌ checklist, or 3+ parts), a list right after an empty "**Risks:**" row goes into that row, and on a phone each table row is a card from `data-label`). The top bar on a phone (≤ 600 px): the tab strip scrolls sideways, the open tab is scrolled into view and an edge with more tabs fades (`showTab()` / `tabEdges()` in `main.js`). Styles: `style.css` (tokens, shell, settings), `coins.css` (the Coins page), `strategies.css` (the Strategies page) and `trade.css` (the Trade Check page).
**Colour roles (keep them):** green / red mean price direction only (trend arrows, price change); blue = RSI inside the alert
range, orange = at the RSI level. Every colour is repeated by an arrow or a word, never alone. The RSI zone chips
use one teal ramp (`--z0`..`--z6`, faint = low RSI, strong = high RSI), owner's choice over green / red zones, so those two stay price direction only.
The Fear & Greed meter is the one older exception: it keeps its red (fear) to green (greed) scale, and its words repeat it. A view exports
`{ id, label, mount(root, ctx) -> { update?(dashboard), destroy?() } }`.

**To add a feature**
- *An API endpoint*: write `def name(app, req) -> Response` in `api.py` (raise `HttpError(status, message)` for
  errors; `req.json()` reads the body) and add one line in `build_router()`. Test it in `test_webapp.py` `HttpTests`.
- *A setting the page can change*: the key must exist in `rsi_alert.CONFIG_SECTIONS` and be validated in
  `load_settings()`; then add one `Field` in `settings.py` (a test checks its default against the alert tool's own).
- *A page*: add `static/js/views/<name>.js` and list it in `VIEWS` in `main.js`.
- *Data for the page*: compute it in `dashboard.py` (one row field, or another store next to `DashboardStore`) and add
  it to `dashboard_payload()`; never call Binance from a request handler.
- *A background job*: a thread started in `cli.main()` next to the `Engine`, sharing data through `App`. Anything that sends alerts
  or writes `state.json` must run inside `Engine._cycle` / `ra.run_once` (one writer), never as a second thread.
- Keep modules to one concern; tests use injected `fetch` / `sleep` / `clock`, never the network.

## Config reference (`config.json`)

JSON with `//` comments (`strip_json_comments()` removes them outside strings, keeping newlines so error line
numbers match; `.vscode/settings.json` maps the file to `jsonc`). Grouped into sections that
`flatten_config()` maps back to flat internal keys (`CONFIG_SECTIONS`); an unknown key in a section, or the
same setting both in a section and flat, is a `ConfigError` naming `section.key`. The old flat layout still
loads (`rsi_level` is a section when it is an object, the old flat number otherwise). Keep every setting
commented in `config.json`.

| Section.key | Flat key | Notes |
|---|---|---|
| `coins` | `coins` | symbol strings, case-insensitive, duplicates ignored |
| `top_coins.enabled` / `.total` / `.exclude` | `top_coins_enabled` (default false) / `top_coins_total` (1..500, default 100) / `top_coins_exclude` (symbols) | add the most traded Binance spot USDT pairs after `coins` up to `total`; needs `rsi.market` spot; owner's choice: ranked by Binance 24h quote volume (not market cap), USDT pairs only, snapshot keeps to `coins` |
| `alerts.range` / `.level` / `.daily_trend_list` | `range_alert` (default true) / `level_alert` / `daily_trend_alert` (default false) | on/off per push (`alerts.divergence` and the `divergence` section were removed; an old file that still has them loads, they are ignored: `REMOVED_SETTINGS`) |
| `alerts.notify` | `notify` | `bark`, `ntfy`, `telegram`, `macos` booleans; at least one true |
| `rsi.market` / `.interval` / `.period` | `market` / `interval` / `period` | defaults for every coin (`spot`, RSI length) |
| `rsi_range.rsi_low` / `.rsi_high` | `rsi_low` / `rsi_high` | inclusive range |
| `coin_overrides` | `coin_overrides` | symbol -> any of `market/interval/rsi_low/rsi_high/period`; unknown keys are an error |
| `rsi_level.level` / `.tolerance` | `rsi_level` (0..100) / `rsi_level_tolerance` (>0, <=10, default 0.5) | inclusive band, coin's own interval/period, uptrend only |
| `rsi_level.min_gain_7d` | `rsi_level_min_gain_7d` (-100..1000, default 10) | level push needs 7-day change strictly above this |
| `leading_rsi.interval` | `leading_rsi_interval` (default `30m`) | second RSI in every push; level push needs it strictly above the coin's RSI |
| `trend.interval` / `.ema` | `trend_interval` / `trend_ema` | price above EMA = uptrend; `trend_ema` on the coin's own candles also gives the push's 1h trend |
| `trend.daily_list_times` | `daily_trend_times` | list of 24h `HH:MM`, local time, default `["00:00", "12:00"]`; launchd deployment only; the old single `daily_trend_time` string is still accepted |
| `alerts.fear_greed` | `fear_greed_alert` (default false) | Fear & Greed push on/off |
| `alerts.strategies` / `alerts.v1_scalping` | `strategies_alert` / `v1_scalping_alert` (default false) | master switch / V1 Scalping sub-switch; `Settings.v1_scalping_push` needs both; the website shows the sub-switch (`Field.parent`) only while the master is on |
| `v1_scalping.rsi_low` / `.rsi_high` | `v1_scalping_rsi_low` / `v1_scalping_rsi_high` (0..100, low < high, default 50 / 55) | the 1h RSI band, inclusive |
| `alerts.smc` | `smc_alert` (default false) | the SMC sub-switch; `Settings.smc_push` needs `alerts.strategies` too |
| `alerts.order_block` | `order_block_alert` (default false) | the Order Block sub-switch; `Settings.order_block_push` needs `alerts.strategies` too |
| `alerts.price_action` | `price_action_alert` (default false) | the Price Action sub-switch; `Settings.price_action_push` needs `alerts.strategies` too |
| `price_action.rsi_low` / `.rsi_high` / `.down_rsi_low` / `.down_rsi_high` | `price_action_rsi_low` ... (0..100, low < high, defaults 23 / 31 / 14 / 25) | the 1h RSI band, and the one used while the 1h trend is down |
| `price_action.align_pct` / `.adx_max` | `price_action_align_pct` (0..10, default 1) / `price_action_adx_max` (1..100, default 20) | BUY: the support lows within this % of price; STRONG BUY: 4h ADX under this |
| `order_block.min_move_pct` / `.need_gap` | `order_block_min_move_pct` (0..50, default 2) / `order_block_need_gap` (default true) | what makes a block strong: the break closes this % above the zone, and the move left a gap |
| `smc.rsi_low` / `.rsi_high` | `smc_rsi_low` / `smc_rsi_high` (0..100, low < high, default 30 / 40) | the SMC 1h RSI band, inclusive |
| `smc.min_drop_pct` | `smc_min_drop_pct` (0..10, default 0.3) | % the SMC signal candle's low must undercut the lowest low since the previous swing |
| `alerts.paused` | `notifications_paused` (default false) | mute every scheduled push; set by the website's switch (see Pause) |
| `web.port` / `web.refresh_minutes` | `web_port` (1024..65535, default 8765) / `web_refresh_minutes` (1..60, default 5) | the website's loopback port and how often it recomputes its table; `web.port` is not editable on the website |
| `fear_greed.times` / `.every_days` / `.start_date` | `fear_greed_times` (default `["23:00"]`, PKT) / `fear_greed_every_days` (1..7, default 1) / `fear_greed_start_date` (`YYYY-MM-DD`, default 2026-01-01) | send days = start_date + k * every_days |
| `other.alerts_per_entry` | `alerts_per_entry` (0..100, default 3) | pushes per coin and alert type while the condition holds, then quiet until it ends; 0 = every run |
| `other.alert_once_per_entry` | `alert_once_per_entry` | true = 1 push per entry (`Settings.max_alerts_per_entry` = 1), overrides `alerts_per_entry` |
| `other.use_closed_candle` | `use_closed_candle` | false = live candle, matches what TradingView shows now |

`config.web.json` (the website's overlay, gitignored) uses the same sections and wins key by key; `alerts.notify`,
`rsi.market` and `web.port` are deliberately not editable from the website.

Owner's TradingView RSI setup for reference: RSI length 18, source close, chart timeframe 1h,
bands 20 / 30 / 70. Read `config.json` for the current values rather than assuming.

## Commands

```bash
python3 -m unittest -v test_rsi_alert.py test_lidwatch.py test_webapp.py   # run before every commit
./start.sh   /   ./stop.sh                 # the only two commands the owner runs
python3 webapp.py --no-tunnel              # run the website in the foreground, local only (needs a password set)
python3 webapp.py --check                  # exit 0 and print the port when the website can start
./server-mode.sh status                    # lid-closed server mode state (read-only)
python3 webapp.py --once --dry             # one real cycle, sends and saves nothing, prints what it would push
python3 rsi_alert.py --dry-run             # live RSI + trend for every coin, sends and saves nothing
python3 rsi_alert.py --test-notify         # one test push
python3 rsi_alert.py --trend-now           # send the uptrend list now
python3 rsi_alert.py --fear-greed-now      # send the Fear & Greed push now
python3 rsi_alert.py --snapshot-now        # send the Spot snapshot now (Fear & Greed + every coin)
python3 rsi_alert.py --trigger-url         # the ntfy URL behind the iPhone Shortcut (needs NTFY_TRIGGER_TOPIC)
./trigger.sh status                        # iPhone trigger listener state (read-only)
python3 rsi_alert.py --battery-alert 10    # one critical Mac battery push (optional --battery-now N --battery-left H:MM)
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
  `uv run --python 3.9 --no-project python -m unittest test_rsi_alert.py test_lidwatch.py test_webapp.py`).
- Shell scripts: `set -euo pipefail`, bash 3.2 compatible (macOS `/bin/bash`; no `${var,,}`, no empty arrays under
  `set -u`). Check with `bash -n` and `uvx --from shellcheck-py shellcheck -x *.sh` (must be clean).
- Keep notification lines short enough for a phone (the message test asserts <= 45 chars per line).
- After code changes, update `README.md` and this file if behaviour or config keys change.
- Binance spot weight budget: 6,000/minute per IP; one klines call costs about 2. Fine for dozens of
  coins every 5 minutes; keep `REQUEST_GAP_S` between calls.
