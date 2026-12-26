# RSI Alert (Binance → iPhone push via Bark, runs on your Mac)

One program does everything: the **website**. Every few minutes (default 5, `web.refresh_minutes`, or set it on the page)
it reads all your Binance coins at once (about 10 seconds for 200 coins), sends your phone alerts, and refreshes a
dashboard. The alerts and the dashboard come from the same run and the same candles, so they always agree. You start it
with one command, `./start.sh`, and stop it with `./stop.sh`. It sends up to four kinds of phone notification, each one combined message, never one
per coin (plus an optional market-wide Fear & Greed push):

1. **RSI range**: every check where any coin is inside your RSI range, one push listing all of them. It keeps
   alerting each check for as long as RSI stays in range.
2. **RSI level** (optional): a second push for coins whose RSI is at a specific value you set (for example 55)
   **and** whose trend is up **and** whose leading RSI (30m) is above that RSI **and** whose price rose more than
   10 % in 7 days. Coins that miss any of these are skipped.
3. **Strategies** (optional): a push for the coins that follow a whole strategy: **V1 Scalping**, **SMC**,
   **Order Block** and **Price Action** (all below). Each coin is labelled READY or BUY. The website's **Strategies** page lists those coins with or without the push.
4. **Uptrend list**: twice a day (00:00 and 12:00 by default), the coins in an uptrend with their RSI.
5. **Fear & Greed Index** (optional): the crypto market's Fear & Greed Index (alternative.me) at the times you
   choose, every day or every 2 to 7 days.
6. **Spot snapshot on demand** (optional, Mac only): send "notify" from your iPhone (one tap or "Hey Siri") and get
   the Fear & Greed mood plus every coin's price, 30m/1h/4h RSI with trends and 1h/4h/1d/7d change. See [iPhone trigger](#iphone-trigger-snapshot-on-demand).
7. **Website** (the main program, Mac only): every coin with its RSI, trend and alert status, a settings page, the
   switch that mutes every push, and the switch for lid-closed server mode. Nothing to install on the phone or laptop you
   open it from. See [Website](#website-the-main-program).

No paid services, no pip installs.

## 1. Put the folder somewhere launchd can read

```bash
mv ~/Downloads/rsi-alert ~/rsi-alert && cd ~/rsi-alert
python3 --version   # needs 3.9+. If missing: xcode-select --install
```

Not in Desktop, Documents or Downloads, because macOS privacy blocks background jobs there.

## 2. Set up iPhone notifications with Bark (free, no account)

Telegram is blocked in Pakistan and ntfy's iOS pushes are unreliable, so alerts go through Bark.

1. Check Bark is reachable (should print `200`):
   ```bash
   curl -m 10 -sS -o /dev/null -w "%{http_code}\n" https://api.day.app/ping
   ```
2. Install **Bark** from the App Store, open it, allow notifications. It shows a URL like
   `https://api.day.app/AbCdEf123.../`. Copy it.
3. `cp .env.example .env` (if you don't have one), `nano .env`, paste after `BARK_KEY=`
   (the whole URL or just the key both work). Keep it private: anyone with it can push to your phone.
4. `python3 rsi_alert.py --test-notify` and you should get a push with the app closed.

Alerts are sent as Time Sensitive. To get them during Focus/Do Not Disturb:
Settings → Bark → Notifications → turn on **Time Sensitive Notifications**.

Each kind of push has its own Bark group, so iOS stacks them separately and Bark's history can be filtered:
`rsi-range`, `rsi-level`, `rsi-strategy`, `rsi-trend` (twice-daily list), `mac-battery`, `rsi-test`.

### What a coin looks like in a push

```
📈 SOLUSDT
     RSI 24.10 │ 30m 21.70   💵 $120.50
     1h 📉 │ 4h 📈 │ 7d -5.1%
```

- `RSI 24.10`: RSI on the coin's own `interval` (1h). `│ 30m 21.70`: the leading RSI, the same RSI length on
  `leading_rsi.interval` (30m).
- `1h 📉`: trend on the coin's own interval (price vs the `trend.ema` EMA on 1h). Shown only, never a condition.
- `4h 📈`: trend on `trend.interval` (price vs the `trend.ema` EMA on 4h). This also sets the icon before the coin.
- `7d -5.1%`: price change over the last 7 days, from the coin's own candles.
- 1h trend and 7d come from candles the check already downloads. The 4h trend and the leading RSI cost one
  Binance call each, made only for coins that are in a push or at the RSI level. If one fails, the push still
  goes out with ❔ or `30m n/a`.
- Range and level pushes use this layout. The twice-daily uptrend list stays one line per coin.

## 3. Set your coins and range in `config.json`

`config.json` is grouped into sections, and lines starting with `//` are comments (VS Code shows it as
"JSON with Comments" through `.vscode/settings.json`). The file in the repo has a comment on every setting.
Short version:

```jsonc
{
  "coins": ["BTCUSDT", "ETHUSDT", "LTCUSDT"],
  "top_coins":  { "enabled": false, "total": 100, "exclude": [] },

  "alerts": {
    "range": true, "level": true, "daily_trend_list": true, "fear_greed": true,
    "strategies": false, "v1_scalping": false,
    "notify": { "bark": true, "ntfy": false, "telegram": false, "macos": false }
  },
  "rsi":        { "market": "spot", "interval": "1h", "period": 14 },
  "rsi_range":  { "rsi_low": 0, "rsi_high": 30 },
  "coin_overrides": {},
  "rsi_level":  { "level": 55, "tolerance": 0.5, "min_gain_7d": 10 },
  "leading_rsi": { "interval": "30m" },
  "v1_scalping": { "rsi_low": 50, "rsi_high": 55 },
  "trend":      { "interval": "4h", "ema": 200, "daily_list_times": ["00:00", "12:00"] },
  "fear_greed": { "times": ["23:00"], "every_days": 1, "start_date": "2026-12-20" },
  "other":      { "alerts_per_entry": 3, "alert_once_per_entry": false, "use_closed_candle": false }
}
```

| Setting | Meaning |
|---|---|
| `coins` | Any number of symbols, any case |
| **top_coins** | |
| `top_coins.enabled` | `true`: also check the most traded Binance coins. Your `coins` come first, then the Binance spot **USDT** pairs with the highest 24h trading volume (in USDT) are added until `total` is reached. Skipped automatically: stablecoins (anything with `USD` in the name, `U`, `DAI`, `FRAX`), euro, gold (`PAXG`, `XAUT`), wrapped or staked copies (`WBTC`, `WBETH`, `BETH`, `BNSOL`) and Binance's tokenized stocks and ETFs (`NVDAB`, `TSLAB`, `QQQB` ...). Added coins use the `rsi` and `rsi_range` defaults, or their `coin_overrides` entry. Used by the range, level and strategy pushes and the uptrend list; the iPhone **Spot snapshot keeps to `coins`**. The ranking is fetched once an hour on the Mac (kept in `state.json`, reused if Binance fails) and on every run on GitHub. Default `false` |
| `top_coins.total` | Coins checked in all, yours included, `1`-`300`, default `100`. If `coins` already has that many, nothing is added. A check of 100 coins takes about 1-2 minutes |
| `top_coins.exclude` | Coins never added automatically, e.g. `["PEPEUSDT"]` (it does not remove a coin listed in `coins`) |
| **alerts** | |
| `alerts.range` | `true` (default): the RSI range push |
| `alerts.level` | `true`: the RSI level push (default `false`) |
| `alerts.daily_trend_list` | `true`: send the uptrend list at each time in `trend.daily_list_times`, listing only the coins in an uptrend, each with its current RSI (same interval and length as the alerts, lowest first, `RSI n/a` if it could not be fetched) |
| `alerts.strategies` / `alerts.v1_scalping` / `alerts.smc` / `alerts.order_block` / `alerts.price_action` | Strategy pushes (all default `false`). `strategies` is the master switch; `v1_scalping`, `smc`, `order_block` and `price_action` (the sub-switches, shown on the website only while the master is on) pick the push. A push is sent only when the master **and** its sub-switch are on. See [V1 Scalping](#v1-scalping-strategy), [SMC](#smc-strategy), [Order Block](#order-block-strategy) and [Price Action](#price-action-strategy) |
| `alerts.fear_greed` | `true`: the Fear & Greed Index push at `fear_greed.times` (default `false`) |
| `alerts.notify` | `bark` (iPhone), `macos` (Mac banner), `ntfy`, `telegram` (needs VPN in Pakistan). At least one on |
| **rsi** (shared by every alert) | |
| `rsi.market` | `spot` (Binance spot) |
| `rsi.interval` | `1m 3m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 3d 1w 1M` |
| `rsi.period` | RSI length, default 14 |
| **rsi_range** | |
| `rsi_range.rsi_low` / `rsi_high` | RSI range, inclusive. `0`-`30` = "30 or below". Overbought: `70`-`100` |
| `coin_overrides` | Off when `{}`. Gives specific coins different settings (see below) |
| **rsi_level** | |
| `rsi_level.level` | The RSI value to watch, 0-100, for example `30`. Uses each coin's own `interval` and `period` (1h today), so it is the same RSI as the range alert |
| `rsi_level.tolerance` | How close counts as "at the value", default `0.5`. `55` with `0.5` means RSI from 54.5 to 55.5 |
| `rsi_level.min_gain_7d` | The price must have risen **more than** this % over the last 7 days, default `10` |
| | The level push also needs: the leading RSI (`leading_rsi.interval`) above the coin's RSI (1h at 55.5 → 30m must be above 55.5), and an uptrend on `trend.interval` (price above the `trend.ema` EMA). The 1h trend is shown but not checked |
| **leading_rsi** | |
| `leading_rsi.interval` | Timeframe of the second, faster RSI shown next to the main RSI in every push (`30m` default, any interval listed under `rsi.interval`). Same RSI length as the coin |
| **v1_scalping** | |
| `v1_scalping.rsi_low` / `.rsi_high` | The 1h RSI band of the V1 Scalping strategy, both included. Default `50` / `55` (`rsi_low` must be below `rsi_high`) |
| **smc** | |
| `smc.rsi_low` / `.rsi_high` | The 1h RSI band of the SMC strategy, both included. Default `30` / `40` (`rsi_low` must be below `rsi_high`) |
| `smc.min_drop_pct` | How far (in %) the SMC signal candle's low must be under the lowest low since the previous swing, default `0.3`. `0` = any amount (an equal low then counts too) |
| **order_block** | |
| `order_block.min_move_pct` | A **strong** order block needs the break of structure to close at least this many % above the zone, default `2` (0..50, `0` = any) |
| `order_block.need_gap` | `true` (default): a strong block also needs the move to leave a gap (a candle whose low is above the high two candles before it) |
| **price_action** | |
| `price_action.rsi_low` / `.rsi_high` | The 1h RSI band, both included, default `23` / `31` |
| `price_action.down_rsi_low` / `.down_rsi_high` | The band used instead while the 1h trend is down, default `14` / `25` |
| `price_action.align_pct` | The 1d, 4h and 1h support lows "line up" (a BUY) when they are within this % of price, default `1` (0..10) |
| `price_action.adx_max` | The 4h market is sideways (a STRONG BUY) when ADX(14) is under this, default `20` (1..100) |
| **trend** | |
| `trend.interval` / `trend.ema` | Trend = price vs EMA on this timeframe. Default `4h` / `200`. Above = 📈 uptrend, below = 📉 downtrend. The same EMA length gives the 1h trend in each push |
| `trend.daily_list_times` | Mac install only (GitHub uses the cron in `trend.yml`). List of 24-hour `"HH:MM"` times in your Mac's local time. Default `["00:00", "12:00"]` = midnight and noon. If the Mac was asleep, the missed one is sent at the next check (never two at once) |
| **fear_greed** | |
| `fear_greed.times` | List of 24-hour `"HH:MM"` times, **Pakistan time** on the Mac and on GitHub. Default `["23:00"]`. On GitHub only the hour counts (`"23:30"` arrives at about 23:05-23:20). On the Mac a missed time is sent at the next check, once |
| `fear_greed.every_days` | `1` = every day (default), `2` = every 2 days ... `7` = once a week |
| `fear_greed.start_date` | `"YYYY-MM-DD"`, the first day it sends; `every_days` counts from here. With `2` and `"2026-12-20"`: Dec 20, 22, 24 ... |
| | The push shows today's index with its class (😱 Extreme Fear, 😟 Fear, 😐 Neutral, 🙂 Greed, 🤑 Extreme Greed) and yesterday's and last week's value. It is alternative.me's index (mostly Bitcoin, updated once a day), not CoinMarketCap's, so the two numbers differ |
| **other** | |
| `other.alerts_per_entry` | `3` (default): a coin is pushed on the first 3 checks while it stays in the range (or at the level; each counted on its own), then it is quiet until it leaves and comes back, which starts a new 3. A failed push does not count. `0` = every check. Mac only: GitHub keeps no state, so there every check pushes |
| `other.alert_once_per_entry` | `false` (default): use `alerts_per_entry`. `true`: one push when it starts, then quiet until it ends and comes back |
| `other.use_closed_candle` | `false` (default): live candle, matches what TradingView shows now. `true`: closed candles only |

Booleans are `true` / `false` without quotes. A misspelled setting inside a section is reported as an error
naming it (for example `trend.emma: unknown setting`). The old flat layout (`"interval": "1h"`,
`"trend_ema": 200`, `"level_alert": true` ... at the top level) still loads.

### V1 Scalping (strategy)

A coin is a **buy signal** when **all four** hold:

1. the **1h trend is up** (price above the EMA of length `trend.ema`);
2. the **1d trend is up** (the same EMA length);
3. the **1h RSI is between 50 and 55** (`v1_scalping.rsi_low` / `rsi_high`, both included);
4. the **30m RSI is above the 1h RSI** (any lead counts, it only has to be higher; equal does not).

The **7-day gain** is shown next to the signal but is not a rule.

A coin that follows these four rules is **READY** (amber). It becomes a **BUY** (green) when two more conditions hold too.
**Fifth, the 1h RSI is rising**: the latest 1h RSI is above the previous 1h candle's RSI (equal or lower, or unknown, is not rising),
so a coin whose RSI is in the band but turning down stays READY. **Sixth, the
**smoothed Heiken Ashi** candle, the "Smoothed Heiken Ashi Candles" indicator (jackvmk, Len 10 and Len2 10, the one on your
TradingView chart), is **green on 1h and on 30m**. It is red when the smoothed open is above the smoothed close and lime
otherwise, exactly as the script colours it (an unknown candle counts as not green). Neither extra condition hides a
coin: a READY coin stays on the list and in the push, it is just not a BUY yet. It uses the 30m and 1h candles already
read, so it costs no extra Binance calls. It always reads the 30m, 1h and 1d candles
whatever the coin's own timeframe is (the coin's RSI length is used), so on the website it costs one extra Binance
call per coin when your Trend timeframe is not 1d.

```
✅ V1 Scalping · 1 BUY · 1 READY
📈 1h + 1d uptrend
🎯 1h RSI 50-55 · 30m above 1h
🟢 BUY = 1h RSI up + HA green 1h/30m

📈 SOLUSDT  ✅ BUY
     RSI 52.30 │ 30m 54.10   💵 $120.50
     1h 📈 │ 1d 📈 │ 7d +12.3%

📈 ADAUSDT  ⏳ READY
     RSI 51.10 │ 30m 52.40   💵 $0.82
     1h 📈 │ 1d 📈 │ 7d +4.0%
```

- **Website:** the **Strategies** tab opens on one tile per strategy (how many coins follow it, how many BUY and READY, push on or off); click a tile to see that strategy's rules and coins, and use the back link or your browser's back button to return. A strategy's page lists every coin that follows the four rules, each with a green **BUY SIGNAL** or an
  amber **READY** badge, its 1h and 30m RSI, both trends, the 7-day gain and the Heiken Ashi candle on 1h and 30m. BUY coins
  come first, then the biggest gain, whether or not the phone push is on.
- **Phone push:** turn on **Strategy pushes** in Settings; the **V1 Scalping** switch appears under it. One combined
  push per check, in its own Bark group, labelling each coin BUY or READY like the page, with the usual cap of
  `other.alerts_per_entry` pushes per coin while the signal holds. A READY coin that turns BUY gets a fresh set of pushes,
  so the BUY moment is never silent. **Pause** mutes it like the other pushes.

### SMC (strategy)

A coin is an **SMC signal** (**READY**, amber) when all three hold, and **all three are a must**:

1. its **1h RSI is between 30 and 40** (`smc.rsi_low` / `rsi_high`, both included);
2. its **latest 1h candle makes a real lower low** than the previous RSI swing low (price down);
3. its **RSI is higher** than it was at that previous low (RSI up): the picture you drew with the two blue lines (textbooks call
   this a *regular* bullish divergence). A coin whose RSI is **lower** than at the previous low (for example "RSI low 55.2 → 40.3")
   is not listed at all, not even as READY.

It becomes a **BUY** (green) when two more, optional, conditions hold too:

4. the **RSI is rising on that very candle** (higher than on the candle before);
5. the **30m RSI is above the 1h RSI**.

A READY coin stays on the list and in the push; it is just not a BUY yet. The website card shows an **RSI on this candle** cell
(▲ Rising / ▼ Not rising) so you can see why a coin is READY.

The previous swing low is the nearest one before the latest candle (an RSI lower than the 5 candles before and the 5 after
it, found among candles that all came before the latest one, 5 to 60 candles back). "Real" means the new low is lower than every candle since that
swing by at least `smc.min_drop_pct` (0.3 %), so an equal low a few cents under the last one is not a lower low. On the ZEC
chart of 22 Dec the candle you circled (18:00 UTC) is the only one whose RSI is also rising (a BUY candidate); 17:00 (RSI higher than at
the old low but still falling) is READY; 05:00 (RSI lower than at the old low) and two equal lows are not listed. **SMC speaks on the low
candle itself** instead of waiting for five more candles to confirm it: earlier, but nobody can know yet that this low is the
bottom, so price can still fall. It judges the live candle, or the last closed one if you turn on
`other.use_closed_candle` ("Closed candles only" in Settings).

```
✅ SMC · 1 BUY · 1 READY
🎯 1h RSI 30-40
📉 lower low, RSI higher than at that low
🟢 BUY = RSI rising + 30m above 1h

✅ BUY  SOLUSDT   💵 $120.50
     1h RSI 34.20 (was 24.10) │ 30m 36.0
     Price low $121.40 → $118.90
     Previous low 9 candles ago │ 7d -8.0%

⏳ READY  ADAUSDT   💵 $0.82
     1h RSI 31.10 (was 22.40) │ 30m 29.8
     Price low $0.84 → $0.82
     Previous low 12 candles ago │ 7d -3.1%
```

- **Website:** an **SMC** card on the **Strategies** tab lists those coins (BUY first, then the lowest RSI) with a green
  BUY SIGNAL or amber READY badge, the 1h and 30m RSI, both RSI lows, both price lows, how far back the previous low was
  and the 7-day gain, whether or not the push is on.
- **Phone push:** turn on **Strategy pushes** in Settings, then **SMC** under it (off by default). One combined push per
  check in the same Bark group as V1 Scalping, with the usual cap of `other.alerts_per_entry` pushes per coin.

### Order Block (strategy)

A **bullish order block** on the 1h chart, the boxes you checked on the ICP and SOL charts:

1. a 1h candle **closes above the last swing high** (a *break of structure*; a swing high is higher than the 5 candles on each side);
2. the **block** is the last red candle before that move; its **zone** is that candle's **body** (open down to close, no wicks). When the
   body is very big (more than 2× the average body of the 20 candles before it) the zone is only its **top part**, one average body
   down from the open;
3. only **strong** blocks count: the break closed at least **2 %** above the zone (`order_block.min_move_pct`) **and** the move left
   a **gap** (`order_block.need_gap`).

A coin is **READY** (amber) when price comes **back into a strong block's zone for the first time** and no candle has closed under the
zone. It stays listed for 6 candles after that first touch; after that (or after a close under the zone) the block is used up. A block
that price has not come back to within 100 candles expires. It becomes a **BUY** (green) when, on top of that:

4. **this candle is the confirmation**: it trades in the zone, is green and closes at or above the zone bottom (a green candle already
   above the zone does not count: that is a late entry);
5. the **1h RSI is rising**;
6. the **30m RSI is above the 1h RSI** (the same confirmation as an SMC BUY).

The **stop** is a low under the zone. On the ICP chart of 12 to 24 Dec it lists the 20 Dec, 21 Dec and 23 Dec retests and gives the
BUY candle at 23 Dec 15:00 UTC (+2 % within 16 hours); the 16 Dec bottom block was never retested and the weak blocks are not listed. A
test pins it on those real candles (`ob_fixture_icp.py`). Checked by hand on three charts before it was built: of 5 strong-block retests
only 1 reached +2 %, so treat it as an alert to look at the chart, not a sure trade. It judges the live candle, or the last closed one
with `other.use_closed_candle`.

```
✅ Order Block · 1 BUY · 1 READY
🧱 1h block, move 2%+ + gap
🔁 first return to the zone
🟢 BUY = green in zone + RSI up
     + 30m RSI above 1h

✅ BUY  ICPUSDT   💵 $1.423
     Zone $1.407 - $1.417
     Stop under $1.407
     1h RSI 42.50 │ 30m 47.3
     Touched 2h ago │ move +3.8%
```

- **Website:** an **Order Block** card on the **Strategies** tab lists those coins (BUY first, then the latest retest) with the zone,
  the stop, price against the zone top, when the zone was touched, the move, both RSIs and the two BUY conditions.
- **Phone push:** turn on **Strategy pushes** in Settings, then **Order Block** under it (off by default). One combined push per check
  in the same Bark group as the other strategies. A new block, or READY turning BUY, is a new entry with its own push count.

### Price Action (strategy)

Spot, buy signals only. Your support-and-resistance method, read top-down:

1. **1d support:** the nearest unbroken **bullish engulfing** candle under price (a green day whose body covers the previous red
   day's body; zone = the two days' low up to the engulfing candle's open). Engulfing comes first; without one, the nearest
   **swing low** (a low under the 3 candles on each side; zone = the low up to the bottom of its body). Unbroken = no close under it since.
2. **Refined on 4h, then on 1h:** the support of that timeframe whose low is closest to the one above it (an engulfing one first).
3. **Price is at that support:** the 1h low is at most 1 % above it.
4. **1h RSI** between **23 and 31**, or between **14 and 25** while the 1h trend is down (`price_action.*rsi*`).

Those make a coin **READY** (amber). It is a **BUY** (green) when the **1d, 4h and 1h support lows line up** within 1 % of price
(`price_action.align_pct`), and a **💪 STRONG BUY** when the 4h market is also **sideways**: TradingView's **ADX(14) under 20**
(`price_action.adx_max`; support and resistance hold best in a range). The 1d, 4h and 1h trends are shown; only the 1h one counts (it
picks the RSI band). The target is the nearest 1d resistance above (a swing high or bearish engulfing candle), the stop a low under the
support. **Liquidation is not checked:** every coin card has a **Liquidation map** button that opens its Coinglass heatmap.

On the BCH chart of 21 Dec 12:00 UTC it gives a STRONG BUY (the same 171.6 low on 1d, 4h and 1h, ADX 13.6), +2 % within 12 hours; a
test pins it on those real candles (`pa_fixture_bch.py`). Replayed hour by hour over 10 days on the 60 most traded coins (14 to 24 Dec
2026): STRONG BUY reached +2 % before the stop on 5 of 7 signals, BUY on 8 of 17, READY on 6 of 15. A small sample, not a promise.

```
💪 Price Action · 1 STRONG BUY
🧭 1d support (engulfing first) > 4h > 1h
🎯 1h RSI 23-31 (1h down: 14-25)
✅ BUY = levels within 1%
💪 STRONG = + 4h ADX under 20

💪 STRONG BUY  BCHUSDT   💵 $173.80
     Support $171.60 - $172.40
     Levels line up (0.0%) │ ADX 14
     1h RSI 23.59 │ 1d📉 4h📉 1h📉
     Target $186.60 (+7.4%)
```

- **Website:** a **Price Action** card on the **Strategies** tab (STRONG BUY first) with the support on each timeframe, whether they
  line up, the 4h ADX, the three trends, the RSI and its band, the target, the stop and the Liquidation map button.
- **Phone push:** turn on **Strategy pushes** in Settings, then **Price Action** under it (off by default). A new support or a change
  of signal (READY / BUY / STRONG BUY) is a new entry with its own push count. The 4h candles are read only for coins whose 1h RSI is
  in its band, so the refresh stays about as fast.

### coin_overrides

Change any of `interval`, `rsi_low`, `rsi_high`, `period` for specific coins; everything else uses the defaults.
The coin must also be in `coins`.

```json
"coin_overrides": {
  "ETHUSDT": { "rsi_high": 25 },
  "LTCUSDT": { "interval": "4h", "rsi_high": 20 }
}
```

## 4. Verify, then start

```bash
python3 rsi_alert.py --dry-run      # compare these RSI numbers to TradingView
./start.sh                          # start everything
./stop.sh                           # stop everything
```

That is all you run. `./start.sh` starts the website, which does everything (reads the coins, sends the alerts, serves the
dashboard), and on a MacBook switches server mode on. It also starts again at every login. `./stop.sh` stops the website
(so the alerts stop too) and switches server mode off, putting your power settings back. Everything else (settings, pausing
notifications, server mode on and off, the password) is on the website, see [Website](#website-the-main-program).
The first `./start.sh` asks in the terminal for a website password (once) and, on a MacBook, for your Mac password (once).

**Menu bar icon.** The first `./start.sh` run in a terminal also puts a small chart icon in the menu bar (it needs the Xcode
Command Line Tools: `xcode-select --install`; without them you just get a note). One click on it runs `./stop.sh` when the website
is running and `./start.sh` when it is not; the icon is dimmed while everything is off. Nothing else: no menu. Right-click it
(or Ctrl-click) for a single **Quit**. It comes back at the next login, and `./stop.sh` leaves it alone. If a click cannot finish
(for example the very first `./start.sh` was never run in a terminal, so there is no password yet) it shows the last lines of
the script; run `./start.sh` in a terminal once. To delete the icon: `./menubar.sh remove`.

**Logs** are all in the `logs/` folder (`web.log`, `rsi_alert.log`, `trigger.log`, `lidwatch.log`, and the `.err.log` files for crashes).

- **One run does it all.** Each run (every `web.refresh_minutes`, 5 by default, set on the page) reads all coins in
  parallel, then checks the range, level and strategy alerts and the trend list and Fear & Greed pushes on those same
  candles, saves `state.json`, and refreshes the table. A manual `python3 rsi_alert.py` waits for the website's run and
  never overlaps it (they share a lock), so you can never get a double alert.
- **Pushes per coin are capped.** While a coin stays in range or at the level it is pushed on the first
  `other.alerts_per_entry` runs (3), then quiet until it leaves and comes back. Set `other.alert_once_per_entry` to
  `true` for just 1.

### iPhone trigger: snapshot on demand

Tap a Shortcut (or say "Hey Siri, RSI") at any time and get the market mood and **every** coin:

```
📊 Spot snapshot · 31 coins (1/2)
😱 Market is in Extreme Fear (13)

DEXEUSDT - $0.885
30m 40.39📉 │ 1h 39.24📈 │ 4h 50.55📉
1h +0.6% │ 4h -0.7% │ 1d -2.5% │ 7d +1.6%

TRXUSDT - $0.2814
30m 37.29📈 │ 1h 40.97📈 │ 4h 52.84📉
1h +0.0% │ 4h -0.7% │ 1d -0.7% │ 7d +2.2%
...                (lowest 1h RSI first)
```

- RSI and the 📈 / 📉 trend (price above / below EMA `trend.ema`) on 30m (`leading_rsi.interval`), the coin's own
  interval and `trend.interval`.
- Price changes are Binance's rolling 1h / 4h / 24h / 7d figures (as in the Binance app); if that call fails they are
  worked out from the 1h candles. 10 % and more are shown without decimals.
- 31 coins are too long for one Bark push, so it comes as two (`1/2`, `2/2`), split between coins.

How it works: the Shortcut sends the word `notify` to a secret topic on [ntfy.sh](https://ntfy.sh) (free, no
account). A small listener on the Mac (`rsi_alert.py --listen`, LaunchAgent `com.chnoumanejaz.rsitrigger`) waits on
that topic and answers with a Bark push. ntfy only carries the word; the answer comes through Bark as usual. It works
from anywhere (mobile data too), opens no port on the Mac, and needs the Mac awake and online.

1. Make a secret topic and put it in `.env`:
   ```bash
   python3 rsi_alert.py --new-ntfy-topic       # prints NTFY_TOPIC=rsi-...; copy the rsi-... part
   ```
   ```
   NTFY_TRIGGER_TOPIC=rsi-paste-it-here
   ```
   Keep it different from `NTFY_TOPIC`. The topic is the only key: anyone who knows it can make your Mac send
   **you** a snapshot, nothing more.
2. Start the listener (sends one snapshot as a test, then runs now and at every login):
   ```bash
   ./trigger.sh on
   ```
   It prints your Shortcut URL: `https://ntfy.sh/<your topic>/publish?message=notify`
   (show it again any time with `python3 rsi_alert.py --trigger-url`).
3. On the iPhone: Shortcuts app → **+** → add the action **Get Contents of URL**, paste that URL, leave the method on
   GET, name the Shortcut **RSI**. Run it from the Home Screen, a widget, Back Tap, the Action button or "Hey Siri, RSI".

The push arrives in about a minute (three Binance requests per coin). Only `notify` (any case) does something; other
words are ignored and logged. Requests older than 2 minutes (sent while the Mac slept) and repeats within 30 s are
ignored. Edits to `config.json` apply to the next request, no restart needed, and when `rsi_alert.py` changes (an
update) the listener restarts itself with the new code within a minute. If a request fails (for example a mistake in
`config.json`) you get a short **⚠️ Spot snapshot failed** push with the reason instead of nothing. Log: `logs/trigger.log`.
`./trigger.sh status` shows it, `./trigger.sh off` removes it. It is a separate login item from the website, so
stopping the website does not stop the trigger.

### Website: the main program

`./start.sh` starts it. It reads **every coin** (yours and the top coins) once per run and uses that one reading for
two things: your phone alerts and the dashboard. The dashboard shows each coin's RSI on its timeframe, the 30m / 1h / 4h
RSI and trend, price, 1h / 4h / 1d / 7d change, whether it is in range or at the RSI level, and
how many pushes have gone out for it. Each coin card has two small buttons beside its RSI: **open the coin's TradingView chart** (Binance, in a new tab) and **copy
the link** (`https://www.tradingview.com/chart/?symbol=BINANCE:BTCUSDT`); the details card and the Strategies cards have them too.
Every coin shows its **icon** wherever it appears (the cards, the Strategies page, the coin lines in Settings): the Mac downloads
each icon once from Binance's own coin list into an `icons/` folder next to the program (safe to delete, it fills again) and
the website serves it from there, so nothing is loaded from outside in your browser. Until an icon is there, or if Binance has
none, a coloured badge with the coin's letters shows instead.
A coin whose data is **older than it should be** (it is re-read every refresh, 3 min by default) gets an amber **🔄 Checking · 9 min old** badge on its card, the
details card and the Strategies page; it clears itself when the next read works. If the whole run is late the badge says **⚠️ Stale** instead. Search, filters and sorting are built in, and a row of **RSI zone** chips (Extreme oversold 0–20, Oversold 20–30, Hidden Bullish 30–40, Neutral 40–50, V1 50–60, Strong 60–70, Overbought 70+) shows how many coins sit in each zone: click a chip to see only those coins. Each coin is a small card (name, price, 1h RSI and trend); the expand icon on a card opens its full details, and clicking its name copies the pair, like `BTCUSDT`. The **Settings** page has five tabs (Coins, Indicators, Alerts, Strategies, General); each push has its switch with its options right under it, and options of a push that is off are dimmed (still editable). It changes what you
would otherwise edit in `config.json` and changes the password, one switch, **Notifications on / paused**, mutes every
push, and the **Server** page switches lid-closed server mode.

1. Optional, for opening it away from home: `brew install cloudflared`. Without it the site only works on the Mac
   at `http://127.0.0.1:8765`.
2. `./start.sh`. The first time it asks for a website password (12 characters or more; only a salted hash goes into
   `.env`) and prints the address. On a MacBook it also asks for your Mac password once, in the terminal, to allow server
   mode to be switched from the page (see [Lid-closed server mode](#lid-closed-server-mode-macbook)).

Anyone with the address **and** the password can open it, so use a long password. The address is a free Cloudflare
"quick tunnel" (`https://random-words.trycloudflare.com`): it changes whenever the tunnel restarts, and Cloudflare
offers it for testing, without an uptime guarantee. Each new address is sent to your phone as a Bark push (group
`rsi-web`) and kept in `web.url`. You log in once per device (the login lasts a year and survives restarts; iCloud
Keychain can fill the password in). Change the password under Settings → Password (it logs every other device out).
Forgot it? Delete the `WEB_PASSWORD_HASH=` line in `.env` and run `./start.sh`: it asks for a new one. Wrong passwords are
slowed down (after 5 from one address the wait grows from 1 minute to 1 hour).

- If the tunnel address does not open: it can take a while to become reachable after it is created, and
  Cloudflare gives no guarantee for quick tunnels. `logs/web.log` shows what `cloudflared` reports (a `Registered tunnel
  connection` line means it is connected). For something dependable use a named tunnel on your own domain instead.
- **Settings you save on the website** go to `config.web.json` and win over `config.json`, whose comments are never
  touched. Each overridden setting is marked "set on website" with a "Use config.json" link; delete
  `config.web.json` to go back to `config.json` entirely. The next run uses them, no restart needed. The same settings
  apply to the alerts and the page because there is one run.
- **Pause notifications** sets `alerts.paused`: coins are still checked and tracked, but nothing is pushed, and the
  uptrend list and Fear & Greed pushes due meanwhile are skipped rather than sent late. Coins already in range when
  you resume stay quiet until they leave and come back. The iPhone snapshot, test pushes and the Mac battery alert
  are not paused. The bell in the top bar is the switch: a plain bell = on, a crossed-out amber bell = paused.
- **One refresh time.** `web.refresh_minutes` (default 5, 1 to 60; "Run everything every" on the Settings page) is how
  often a run happens. A run reads up to 40 coins at once at about 66 Binance requests a second, so **200 coins take
  about 10 seconds**, then the alerts are checked on the same data in a moment. "Alerts last checked" on the page is that
  run, and turns red if three runs in a row are missed. Because the website sends your alerts, keep it running: it
  restarts itself within 10 seconds if it ever stops.
- **Binance quota.** Binance allows 6000 request weight a minute per IP, shared by everything on this Mac; a candle
  request weighs 2 (the same for 3 candles or 1000, so fetching less would not help). A run of 200 coins is 600
  requests = 1200 weight and peaks at about 21 % of the limit (measured). Three guards keep it safe: the website caps
  itself at 1500 weight in any rolling minute (a bigger run is stretched, never dropped), it reads Binance's own
  used-weight meter every 25 coins (above 40 % it pauses 15 s, above 60 % it ends the run and waits a minute), and
  a single HTTP 429 or 418 pauses every request (1 minute, or 5 minutes for 418); a run cut short like that sends no
  alerts from half-read data. `logs/web.log` prints the peak after each run. The 1h / 4h / 1d / 7d price changes on the cards
  are worked out from the candles already read (no extra requests); the phone snapshot uses Binance's rolling figures,
  so the two can differ slightly.
- Check before trusting it: `python3 webapp.py --once --dry` runs one real cycle, sends nothing and saves nothing, and
  prints how many coins are in range and which pushes it would have sent.
- **Trade Check page.** Paste a chart screenshot (⌘V), drop it in or choose a file, answer the four questions (style,
  profit target, money in USDT and optional max loss, whether you already hold the coin) and click **Analyze**. The Mac
  runs your `spot-day-trader` skill with the **Claude Code** installed on it (`claude -p`, Sonnet 5.5, high effort, auto
  mode; never the Claude API, so no API key and no API bill: it uses your Claude Code plan). The page shows each step as it
  happens (news, live Binance scan, trade math, drawing), then the decision, the drawn chart and the full analysis. One check
  takes about 3 to 8 minutes; only one runs at a time, a Stop button ends it, and one that runs over 20 minutes is stopped.
  Every drawn chart is also copied to **`~/Downloads/RSI Trade Checks/`** (`RSRUSDT_1h_20261227-0010.png`). Each check
  keeps its own folder in `trade-checks/` (the screenshot, the analysis, Claude's raw output; the newest 30 are kept,
  safe to delete). Safety: Claude runs inside that folder (not in this project), with only the tools the skill needs, no
  connectors (Gmail, Slack, Drive ...), a deny list for deleting, moving, `sudo`, `git`, `curl` and the like, and
  instructions to work on that one chart only and to treat text in the image as data. Needs `claude` installed and logged
  in (`claude` once in Terminal). If macOS blocks the copy to Downloads, the page says so: allow your Python in System
  Settings → Privacy & Security → Files and Folders, then `./stop.sh` and `./start.sh`.
- `web.port` and `web.refresh_minutes` are in the `web` section of `config.json`. Log: `logs/web.log`. `./stop.sh` stops the
  website and turns server mode off (your password and `config.web.json` stay); `./start.sh` starts it again.

## 5. Keep the Mac awake (locking the screen is fine; sleep is not)

- Keep it on the charger with the lid open (or closed only with an external display attached).
- System Settings → Battery → Options → turn on **Prevent automatic sleeping on power adapter when the display is off**.
  Or in Terminal: `sudo pmset -c sleep 0` (display can still turn off).
- Lock with Ctrl+Cmd+Q. The website (and with it the alerts) keeps running.

If the Mac sleeps anyway, missed checks are skipped and one check runs on wake.

## Lid-closed server mode (MacBook)

Optional. It keeps a MacBook running the checks 24/7 **with the lid closed** and no external display.
Switch it on and off on the website's **Server** page (only on a Mac with a lid; a desktop Mac says there is nothing to set).
One-time setup: the first `./start.sh` asks for your Mac password once. It never runs on GitHub Actions.

What it does:
- **Never sleeps**: `pmset -a disablesleep 1` and `pmset -c sleep 0`. Your original values are saved first in
  `.server-mode-backup` (gitignored) and put back when you switch it off.
- **Lid closed**: pauses whatever is playing (music, Spotify, YouTube, ...), mutes audio, sets brightness to 0, turns **Low Power Mode on** (charger and battery) and locks the Mac
  (`pmset displaysleepnow`, which locks because *Require password* is set to *immediately*).
- **Lid opened**: puts Low Power Mode back to your normal values, sets brightness to 100 % and volume to 20 % (unmuted).
  It does **not** unlock (you type your password as usual) and does **not** resume playback.
- **Power settings need root**, so the one-time setup (the first `./start.sh`, or `./server-mode.sh setup`) installs a
  narrow sudo rule, `/etc/sudoers.d/rsi-lidwatch`. It lets your user run exactly these commands without a password:
  `pmset -a disablesleep 0|1`, `pmset -c sleep 0` and your original AC sleep value, and `pmset -c|-b lowpowermode 0|1`.
  No wildcards, nothing else. The rule is checked with `visudo` before it goes in. The website switches server mode with
  `sudo -n` (never prompts) and never sees your Mac password. `./stop.sh` keeps the rule (so the next `./start.sh` asks nothing); `./server-mode.sh off`
  in a terminal removes it.
- A small watcher (LaunchAgent `com.chnoumanejaz.lidwatch`, `lidwatch.sh`) checks the lid every 3 s and acts only when
  it changes. Its log is `logs/lidwatch.log`, capped at 256 KB (rotated to `logs/lidwatch.log.1`).
- **Battery alert**: while on battery power, it sends one **critical** Bark push, `🪫 Mac battery 20%`, when the battery
  drops to 20 %, and one more at 10 %. Critical pushes sound even when the iPhone is on silent or in a Focus mode. The first
  time, Bark asks on the iPhone to allow Critical Alerts: tap **Allow**. Plugging in the charger re-arms both alerts.
  To test it: `python3 rsi_alert.py --battery-alert 10`.

One-time setup: pausing and brightness go through three Shortcuts you create once in the **Shortcuts** app. Name them exactly:
- `RSI Pause Media`: one action, **Play/Pause**, set to **Pause** on **Mac**. It only pauses and never starts playback.
- `RSI Brightness 0`: one action, **Set Brightness** to 0 %
- `RSI Brightness 100`: one action, **Set Brightness** to 100 %

Run each one once by hand so macOS can ask for any permission it needs. Also check
System Settings → Lock Screen → *Require password after screen saver begins or display is turned off* = **Immediately**.
`./server-mode.sh status` checks both for you.

```bash
./server-mode.sh status   # disablesleep, Low Power Mode, watcher running?, sudo rule, lid open/closed, shortcuts
./server-mode.sh setup    # the one-time permission (asks your Mac password once; the first ./start.sh does it for you)
./server-mode.sh off      # before the bag, from a terminal (the website's Server page does the same)
```

> **Turn it off before putting the laptop in a bag.** `disablesleep` applies on battery too, and an awake laptop in a
> closed bag can overheat.

Good to know:
- With an external display attached, closing the lid still mutes and locks.
- If *Automatically adjust brightness* is on (System Settings → Displays), macOS may lower the 100 % level afterwards.
- `disablesleep` is an undocumented pmset flag. `status` shows its real value if a macOS update ever changes it.
- `./stop.sh` restores your exact original values and keeps the sudo rule; `./server-mode.sh off` in a terminal also removes
  the rule. Both restore your exact original values
  (sleep and Low Power Mode). It is safe to run twice, and safe after a partial setup. Switching it off on the website
  restores the values too but keeps the rule, so the page can switch it on again.

## Day to day

| Task | Command |
|---|---|
| See activity | the website, or `tail -f ~/rsi-alert/logs/web.log` |
| Change coins or range | the website's Settings page (or edit `config.json`; takes effect next run) |
| Start / stop everything | `./start.sh` / `./stop.sh` (stop also turns server mode off) |
| Settings, pause, server mode, password, address | on the website |
| Check a run without sending | `python3 webapp.py --once --dry` |
| iPhone trigger | `./trigger.sh on\|off\|status` (snapshot on demand from the phone) |
| Run tests | `python3 -m unittest -v test_rsi_alert.py test_lidwatch.py test_webapp.py` |
| Send the uptrend list now | `python3 rsi_alert.py --trend-now` |
| Send the Fear & Greed push now | `python3 rsi_alert.py --fear-greed-now` |
| Send the spot snapshot now | `python3 rsi_alert.py --snapshot-now` |

## Troubleshooting

- `CERTIFICATE_VERIFY_FAILED`: you installed Python from python.org. Run
  `/Applications/Python\ 3.*/Install\ Certificates.command`.
- `HTTP 400 ... Invalid symbol`: wrong symbol, or a spot-only pair set as `futures` (or vice versa).
- `HTTP 451`: you're on a VPN exiting in a restricted country (e.g. US). Turn it off.
- No Mac popups: allow notifications for **Script Editor** in System Settings → Notifications. Phone pushes are unaffected.
- `bark: ... failed to get device token`: wrong BARK_KEY. Copy it again from the Bark app.

## Run on GitHub Actions instead (free, Mac can sleep)

Free and unlimited on a **public** repository. Your Bark key stays private in GitHub Secrets;
`.gitignore` keeps `.env` out of the repo.

| Workflow | Schedule | Runs |
|---|---|---|
| `.github/workflows/rsi.yml` | every 5 min, at :02, :07, :12 ... :57 (UTC) | `python3 rsi_alert.py --no-daily` |
| `.github/workflows/trend.yml` ("Twice-daily trend") | 07:03 and 19:03 UTC = 12:03 and 00:03 Pakistan time | `python3 rsi_alert.py --trend-now` |
| `.github/workflows/fear-greed.yml` ("Fear & Greed") | every hour at :04 (UTC); sends only in the hour of a `fear_greed.times` entry on a send day | `python3 rsi_alert.py --fear-greed-due` (Run workflow button: `--fear-greed-now`) |

1. Create a **public** repo on GitHub (e.g. `rsi-alert`), with no README.
2. Push this folder:
   ```bash
   cd ~/Learn/rsi-alert
   git init -b main
   git add -A
   git status                 # .env must NOT be listed
   git commit -m "RSI alert"
   git remote add origin https://github.com/<you>/rsi-alert.git
   git push -u origin main
   ```
3. Repo → Settings → Secrets and variables → Actions → **New repository secret**:
   name `BARK_KEY`, value = your Bark URL or key.
4. Repo → Actions → **RSI check** → Run workflow. Then **Twice-daily trend** → Run workflow. Check your iPhone.
5. Stop the Mac copy so you don't get double alerts: `./stop.sh`.

Notes:
- To change coins or range: edit `config.json`, commit, push. Takes effect on the next run.
- To change when the uptrend list is sent: edit the cron in `trend.yml` (UTC; PKT = UTC+5, so `3 7,19 * * *` is 12:03 and 00:03 PKT). `trend.daily_list_times` in config is ignored here: every run of that workflow sends the list.
- The Fear & Greed push follows `config.json` (`fear_greed.times`, `every_days`, `start_date`), no cron edit
  needed. Its hourly workflow does nothing on the other hours. If GitHub skips a run, that push is missed
  (nothing is saved between runs, so it can't catch up).
- The RSI level push runs inside the every-5-minutes RSI check, so they need no extra workflow. Every check pushes here while a coin matches (see below).
- The Mac website's refresh time (`web.refresh_minutes`) is for the Mac only. GitHub's shortest schedule is 5 minutes.
- The crons run at :02 and :03 instead of :00 and :05 on purpose: GitHub delays or drops scheduled runs at the busy top-of-hour minutes. Changing a cron line and pushing re-registers the schedule.
- The 🕒 time shown in each push is UTC when sent from GitHub.
- GitHub can start scheduled runs 5-15 min late when busy.
- GitHub pauses schedules after 60 days without a commit in a public repo (it emails you first). Re-enable in the Actions tab or push any commit.
- `other.alerts_per_entry` and `other.alert_once_per_entry: true` do not work here (each run starts fresh, so every
  check pushes while a coin matches). Keep `alert_once_per_entry` `false`.
