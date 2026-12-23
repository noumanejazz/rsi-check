# RSI Alert (Binance → iPhone push via Bark, runs on your Mac)

Checks RSI for your list of Binance coins on an interval you choose when you install (`./install.sh 5s`,
`2m`, `10m`, `1h`, up to `1d`; default 30 min). It sends up to four kinds of phone notification, each one
combined message, never one per coin (plus an optional market-wide Fear & Greed push):

1. **RSI range**: every check where any coin is inside your RSI range, one push listing all of them. It keeps
   alerting each check for as long as RSI stays in range.
2. **RSI level** (optional): a second push for coins whose RSI is at a specific value you set (for example 55)
   **and** whose trend is up **and** whose leading RSI (30m) is above that RSI **and** whose price rose more than
   10 % in 7 days. Coins that miss any of these are skipped.
3. **Bullish divergence** (optional): a third push for coins where price made a lower low but RSI made a higher
   low, a sign the selling is weakening (a possible buy, not a guarantee). Any trend; each coin shows 📈 / 📉.
4. **Uptrend list**: twice a day (00:00 and 12:00 by default), the coins in an uptrend with their RSI.
5. **Fear & Greed Index** (optional): the crypto market's Fear & Greed Index (alternative.me) at the times you
   choose, every day or every 2 to 7 days.
6. **Spot snapshot on demand** (optional, Mac only): send "notify" from your iPhone (one tap or "Hey Siri") and get
   the Fear & Greed mood plus every coin's price, 30m/1h/4h RSI with trends, 1h/4h/1d/7d change and a 🟢 on coins with
   a bullish divergence. See [iPhone trigger](#iphone-trigger-snapshot-on-demand).
7. **Website** (optional, Mac only): every coin with its RSI, trend and alert status, and a settings page, in any
   browser with nothing to install, plus one switch that mutes every push. See [Website](#website-every-coin-and-your-settings-in-any-browser).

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
`rsi-range`, `rsi-level`, `rsi-divergence`, `rsi-trend` (twice-daily list), `mac-battery`, `rsi-test`.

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
- Range, level and divergence pushes all use this layout. The twice-daily uptrend list stays one line per coin.

## 3. Set your coins and range in `config.json`

`config.json` is grouped into sections, and lines starting with `//` are comments (VS Code shows it as
"JSON with Comments" through `.vscode/settings.json`). The file in the repo has a comment on every setting.
Short version:

```jsonc
{
  "coins": ["BTCUSDT", "ETHUSDT", "LTCUSDT"],
  "top_coins":  { "enabled": false, "total": 100, "exclude": [] },

  "alerts": {
    "range": true, "level": true, "divergence": true, "daily_trend_list": true, "fear_greed": true,
    "notify": { "bark": true, "ntfy": false, "telegram": false, "macos": false }
  },
  "rsi":        { "market": "spot", "interval": "1h", "period": 14 },
  "rsi_range":  { "rsi_low": 0, "rsi_high": 30 },
  "coin_overrides": {},
  "rsi_level":  { "level": 55, "tolerance": 0.5, "min_gain_7d": 10 },
  "leading_rsi": { "interval": "30m" },
  "divergence": { "max_age": 5 },
  "trend":      { "interval": "4h", "ema": 200, "daily_list_times": ["00:00", "12:00"] },
  "fear_greed": { "times": ["23:00"], "every_days": 1, "start_date": "2026-12-20" },
  "other":      { "alerts_per_entry": 3, "alert_once_per_entry": false, "use_closed_candle": false }
}
```

| Setting | Meaning |
|---|---|
| `coins` | Any number of symbols, any case |
| **top_coins** | |
| `top_coins.enabled` | `true`: also check the most traded Binance coins. Your `coins` come first, then the Binance spot **USDT** pairs with the highest 24h trading volume (in USDT) are added until `total` is reached. Skipped automatically: stablecoins (anything with `USD` in the name, `U`, `DAI`, `FRAX`), euro, gold (`PAXG`, `XAUT`), wrapped or staked copies (`WBTC`, `WBETH`, `BETH`, `BNSOL`) and Binance's tokenized stocks and ETFs (`NVDAB`, `TSLAB`, `QQQB` ...). Added coins use the `rsi` and `rsi_range` defaults, or their `coin_overrides` entry. Used by the range, level and divergence pushes and the uptrend list; the iPhone **Spot snapshot keeps to `coins`**. The ranking is fetched once an hour on the Mac (kept in `state.json`, reused if Binance fails) and on every run on GitHub. Default `false` |
| `top_coins.total` | Coins checked in all, yours included, `1`-`300`, default `100`. If `coins` already has that many, nothing is added. A check of 100 coins takes about 1-2 minutes |
| `top_coins.exclude` | Coins never added automatically, e.g. `["PEPEUSDT"]` (it does not remove a coin listed in `coins`) |
| **alerts** | |
| `alerts.range` | `true` (default): the RSI range push |
| `alerts.level` | `true`: the RSI level push (default `false`) |
| `alerts.divergence` | `true`: the bullish divergence push (default `false`). Same rules as TradingView's built-in **RSI Divergence Indicator** with its default settings (pivot lookback 5 left / 5 right, swing lows 5-60 candles apart), on each coin's own `interval` and `period`. Add that indicator to your chart to see the same 🟢 Bull marks |
| `alerts.daily_trend_list` | `true`: send the uptrend list at each time in `trend.daily_list_times`, listing only the coins in an uptrend, each with its current RSI (same interval and length as the alerts, lowest first, `RSI n/a` if it could not be fetched) |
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
| **divergence** | |
| `divergence.max_age` | How many candles a divergence keeps alerting after it is confirmed, default `5` (5 hours on 1h). It drops off sooner if price trades below the divergence low |
| **trend** | |
| `trend.interval` / `trend.ema` | Trend = price vs EMA on this timeframe. Default `4h` / `200`. Above = 📈 uptrend, below = 📉 downtrend. The same EMA length gives the 1h trend in each push |
| `trend.daily_list_times` | Mac install only (GitHub uses the cron in `trend.yml`). List of 24-hour `"HH:MM"` times in your Mac's local time. Default `["00:00", "12:00"]` = midnight and noon. If the Mac was asleep, the missed one is sent at the next check (never two at once) |
| **fear_greed** | |
| `fear_greed.times` | List of 24-hour `"HH:MM"` times, **Pakistan time** on the Mac and on GitHub. Default `["23:00"]`. On GitHub only the hour counts (`"23:30"` arrives at about 23:05-23:20). On the Mac a missed time is sent at the next check, once |
| `fear_greed.every_days` | `1` = every day (default), `2` = every 2 days ... `7` = once a week |
| `fear_greed.start_date` | `"YYYY-MM-DD"`, the first day it sends; `every_days` counts from here. With `2` and `"2026-12-20"`: Dec 20, 22, 24 ... |
| | The push shows today's index with its class (😱 Extreme Fear, 😟 Fear, 😐 Neutral, 🙂 Greed, 🤑 Extreme Greed) and yesterday's and last week's value. It is alternative.me's index (mostly Bitcoin, updated once a day), not CoinMarketCap's, so the two numbers differ |
| **other** | |
| `other.alerts_per_entry` | `3` (default): a coin is pushed on the first 3 checks while it stays in the range (or at the level, or in a divergence; each counted on its own), then it is quiet until it leaves and comes back, which starts a new 3. A failed push does not count. `0` = every check. Mac only: GitHub keeps no state, so there every check pushes |
| `other.alert_once_per_entry` | `false` (default): use `alerts_per_entry`. `true`: one push when it starts, then quiet until it ends and comes back |
| `other.use_closed_candle` | `false` (default): live candle, matches what TradingView shows now. `true`: closed candles only |

Booleans are `true` / `false` without quotes. A misspelled setting inside a section is reported as an error
naming it (for example `trend.emma: unknown setting`). The old flat layout (`"interval": "1h"`,
`"trend_ema": 200`, `"level_alert": true` ... at the top level) still loads.

### Bullish divergence

```
🔀 Bullish divergence · 1 coin
📊 Spot  ·  ⏱ 1h  ·  RSI length 18

📉 SOLUSDT
     RSI 34.20 │ 30m 28.40   💵 $120.50
     1h 📉 │ 4h 📉 │ 7d -8.0%
     RSI low 24.10 → 29.83
     Price low $121.40 → $118.90
     Swing low 7 candles ago
```

- A **swing low** is a candle whose RSI is lower than the 5 candles before it and the 5 closed candles after it.
  The newest swing low is compared with the one before it: price lower, RSI higher = bullish divergence.
- Because 5 candles must close after the low, **the push comes 5 candles after the bottom** (5 hours on 1h).
  That is the same delay as TradingView's indicator.
- It repeats every check for `divergence.max_age` candles, then stops. It stops sooner if any later candle
  (the live one too) trades below the divergence low, because then that low was not the bottom.
- Only closed candles form swing lows, whatever `other.use_closed_candle` says. The `RSI`, 💵, trend and 7d values are the current ones.
- It uses the candles the range check already downloads, so it costs no extra Binance calls.

### coin_overrides

Change any of `interval`, `rsi_low`, `rsi_high`, `period` for specific coins; everything else uses the defaults.
The coin must also be in `coins`.

```json
"coin_overrides": {
  "ETHUSDT": { "rsi_high": 25 },
  "LTCUSDT": { "interval": "4h", "rsi_high": 20 }
}
```

## 4. Verify, then install

```bash
python3 rsi_alert.py --dry-run      # compare these RSI numbers to TradingView
./install.sh                        # every 30 min (default)
./install.sh 5m                     # or any interval: 5s  30s  2m  10m  1h  1d  (a bare number = seconds)
```

The interval is a number plus `s`, `m`, `h` or `d`, from `1s` to `1d` (1 day is the maximum). At each run you
get the RSI range push and, if turned on, the RSI level push and the divergence push. The uptrend list goes out at the
times in `trend.daily_list_times`.

The installer runs a dry run and sends a test notification before scheduling.

Good to know about the interval:
- **The real gap is run time + interval.** One run takes about 20 s for 31 coins. launchd never overlaps runs and
  waits the interval after a run ends, so `5s` is a new run about every 25 s.
  (The installer also lowers launchd's own 10 s minimum when you pick under 10 s, otherwise `5s` would run every 10 s.)
- **Pushes per coin are capped.** While a coin stays in range, at the level or in a divergence it is pushed on the first
  `other.alerts_per_entry` checks (3), then quiet until it leaves and comes back. Set `other.alert_once_per_entry` to
  `true` for just 1 (this works on the Mac because `state.json` is kept).
- **Long intervals delay the trend list.** It is sent on the first run after 00:00 and 12:00, so with `1h` it can be
  up to an hour late. Use `30m` or less to keep it on time.

### Menu bar icon (optional): start and stop with a click

```bash
./menubar.sh on       # once: builds "RSI Alert.app" into ~/Applications and starts it at every login
```

It needs `swiftc` from the Xcode Command Line Tools (`xcode-select --install`). Nothing else is installed.

- **Left click** shows the status and has: Start/Stop, **Interval** (1 min to 1 h; remembered and used for every
  start; picking one while running restarts with it), **Turn Server Mode On/Off** (MacBooks only), the logs and Quit.
- **Right click** (or Control-click) starts the alerts (runs `./install.sh` with the chosen interval, **5 min** until you
  pick one, so you get the dry run and the test push) or stops everything (`./uninstall.sh`: the alerts **and**
  server mode). While a script runs the icon is an hourglass.
- Icon: dimmed chart = stopped, chart = running, chart in a circle = running with server mode on.
- Server mode needs your Mac password, also when a right click stops it: a password dialog appears (sudo's
  `SUDO_ASKPASS`; it is never stored).
- If a start fails (bad config, no network), an alert shows the last lines of the output.
- The icon follows what launchd really runs, so `./install.sh` / `./uninstall.sh` from Terminal also show up.
- Quit hides it until the next login. `./menubar.sh off` removes it for good (the alerts keep their state),
  `./menubar.sh status` shows it. Log: `menubar.log`. After moving the repo folder, run `./menubar.sh on` again.

### iPhone trigger: snapshot on demand

Tap a Shortcut (or say "Hey Siri, RSI") at any time and get the market mood and **every** coin:

```
📊 Spot snapshot · 31 coins (1/2)
😱 Market is in Extreme Fear (13)
🟢 = bullish divergence

🟢 DEXEUSDT - $0.885
30m 40.39📉 │ 1h 39.24📈 │ 4h 50.55📉
1h +0.6% │ 4h -0.7% │ 1d -2.5% │ 7d +1.6%

TRXUSDT - $0.2814
30m 37.29📈 │ 1h 40.97📈 │ 4h 52.84📉
1h +0.0% │ 4h -0.7% │ 1d -0.7% │ 7d +2.2%
...                (lowest 1h RSI first)
```

- 🟢 before a coin: a bullish divergence on 1h right now, the same rule as the divergence push (a possible buy
  signal, not a guarantee). No 🟢 = none.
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
`config.json`) you get a short **⚠️ Spot snapshot failed** push with the reason instead of nothing. Log: `trigger.log`.
`./trigger.sh status` shows it, `./trigger.sh off` removes it. It is independent of `install.sh` / `uninstall.sh`
(like the menu bar icon), so stopping the alerts does not stop the trigger.

### Website: every coin and your settings in any browser

`./web.sh on` starts a small website on the Mac, next to the alerts. Nothing to install on the phone or laptop you
open it from. It shows **every coin** (yours and the top coins) with its RSI on its timeframe, the 30m / 1h / 4h RSI
and trend, price, 1h / 4h / 1d / 7d change, whether it is in range, at the RSI level or in a bullish divergence, and
how many pushes have gone out for it. Search, filters and sorting are built in. A settings page changes what you
would otherwise edit in `config.json`, and one switch, **Notifications on / paused**, mutes every push while the
website keeps working.

1. Optional, for opening it away from home: `brew install cloudflared`. Without it the site only works on the Mac
   at `http://127.0.0.1:8765`.
2. `./web.sh on`. The first time it asks for a password (12 characters or more; only a salted hash goes into
   `.env`) and prints the address.

Anyone with the address **and** the password can open it, so use a long password. The address is a free Cloudflare
"quick tunnel" (`https://random-words.trycloudflare.com`): it changes whenever the tunnel restarts, and Cloudflare
offers it for testing, without an uptime guarantee. Each new address is sent to your phone as a Bark push (group
`rsi-web`) and kept in `web.url`; `./web.sh status` shows it. You log in once per device (the login lasts a year and
survives restarts; iCloud Keychain can fill the password in); changing the password with `./web.sh password` logs every
device out. Wrong passwords are slowed down (after 5 from one
address the wait grows from 1 minute to 1 hour).

- If the tunnel address does not open: it can take a while to become reachable after it is created, and
  Cloudflare gives no guarantee for quick tunnels. `web.log` shows what `cloudflared` reports (a `Registered tunnel
  connection` line means it is connected). For something dependable use a named tunnel on your own domain instead.
- **Settings you save on the website** go to `config.web.json` and win over `config.json`, whose comments are never
  touched. Each overridden setting is marked "set on website" with a "Use config.json" link; delete
  `config.web.json` to go back to `config.json` entirely. The alert run and the iPhone trigger read both files on
  their next run, so a change needs no restart.
- **Pause notifications** sets `alerts.paused`: coins are still checked and tracked, but nothing is pushed, and the
  uptrend list and Fear & Greed pushes due meanwhile are skipped rather than sent late. Coins already in range when
  you resume stay quiet until they leave and come back. The iPhone snapshot, test pushes and the Mac battery alert
  are not paused.
- The table is recomputed by the website itself every `web.refresh_minutes` (default 5). It reads up to 40 coins at once
  at about 66 Binance requests a second, so **200 coins take about 10 seconds** (10 to 11 s measured), and each row
  appears as soon as its coin is done. It never writes `state.json`.
- **Binance quota.** Binance allows 6000 request weight a minute per IP, shared by everything on this Mac; a candle
  request weighs 2 (the same for 3 candles or 1000, so fetching less would not help). A pass of 200 coins is 600
  requests = 1200 weight and peaks at about 21 % of the limit (measured). Three guards keep it safe: the website caps
  itself at 1500 weight in any rolling minute (a bigger pass is stretched, never dropped), it reads Binance's own
  used-weight meter every 25 coins (above 40 % it pauses 15 s, above 60 % it ends the pass and waits a minute), and
  a single HTTP 429 or 418 pauses every request (1 minute, or 5 minutes for 418). `web.log` prints the peak after each
  pass. The 1h / 4h / 1d / 7d price changes on the cards are worked out from the candles already read (no extra
  requests); the phone snapshot uses Binance's rolling figures, so the two can differ slightly. With
  `web.refresh_minutes` at 1 the website uses about a fifth of the limit for 10 s out of every minute.
- `web.port` and `web.refresh_minutes` are in the `web` section of `config.json`. Log: `web.log`.
  `./web.sh password` changes the password, `./web.sh off` removes the site (your password and `config.web.json`
  stay). Like the menu bar icon, it is independent of `install.sh` / `uninstall.sh`.

## 5. Keep the Mac awake (locking the screen is fine; sleep is not)

- Keep it on the charger with the lid open (or closed only with an external display attached).
- System Settings → Battery → Options → turn on **Prevent automatic sleeping on power adapter when the display is off**.
  Or in Terminal: `sudo pmset -c sleep 0` (display can still turn off).
- Lock with Ctrl+Cmd+Q. The job keeps running.

If the Mac sleeps anyway, missed checks are skipped and one check runs on wake.

## Lid-closed server mode (MacBook)

Optional. It keeps a MacBook running the checks 24/7 **with the lid closed** and no external display.
`./install.sh` asks `Enable lid-closed server mode? [y/N]` after installing, but only on a Mac with a lid.
On a desktop Mac it says so and skips the question. It never runs on GitHub Actions.

What it does:
- **Never sleeps**: `sudo pmset -a disablesleep 1` and `sudo pmset -c sleep 0` (sudo asks for your password,
  which is never stored). Your original values are saved first in `.server-mode-backup` (gitignored).
- **Lid closed**: pauses whatever is playing (music, Spotify, YouTube, ...), mutes audio, sets brightness to 0, turns **Low Power Mode on** (charger and battery) and locks the Mac
  (`pmset displaysleepnow`, which locks because *Require password* is set to *immediately*).
- **Lid opened**: puts Low Power Mode back to your normal values, sets brightness to 100 % and volume to 20 % (unmuted).
  It does **not** unlock (you type your password as usual) and does **not** resume playback.
- **Low Power Mode needs root**, so `on` installs a narrow sudo rule, `/etc/sudoers.d/rsi-lidwatch`. It lets your user run
  exactly `/usr/bin/pmset -c|-b lowpowermode 0|1` without a password, and nothing else. The rule is checked with
  `visudo` before it goes in, and `off` removes it.
- A small watcher (LaunchAgent `com.chnoumanejaz.lidwatch`, `lidwatch.sh`) checks the lid every 3 s and acts only when
  it changes. Its log is `lidwatch.log`, capped at 256 KB (rotated to `lidwatch.log.1`).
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
./server-mode.sh off      # before the bag: normal sleep restored, watcher stopped
./server-mode.sh on       # back at home
```

> **Turn it off before putting the laptop in a bag.** `disablesleep` applies on battery too, and an awake laptop in a
> closed bag can overheat.

Good to know:
- With an external display attached, closing the lid still mutes and locks.
- If *Automatically adjust brightness* is on (System Settings → Displays), macOS may lower the 100 % level afterwards.
- `disablesleep` is an undocumented pmset flag. `status` shows its real value if a macOS update ever changes it.
- `./uninstall.sh` (or `./server-mode.sh off`) removes the sudo rule and restores your exact original values
  (sleep and Low Power Mode). It is safe to run twice, and safe after a
  partial setup.

## Day to day

| Task | Command |
|---|---|
| See activity | `tail -f ~/rsi-alert/rsi_alert.log` |
| Change coins or range | edit `config.json` (takes effect next run, no reinstall) |
| Change interval | `./install.sh 10m` (reinstalls with the new interval) |
| Stop | `./uninstall.sh` (also turns off lid-closed server mode) |
| Lid-closed server mode | `./server-mode.sh on\|off\|status` |
| Menu bar icon | `./menubar.sh on\|off\|status` (then click instead of typing) |
| iPhone trigger | `./trigger.sh on\|off\|status` (snapshot on demand from the phone) |
| Website | `./web.sh on\|off\|status\|password` (dashboard and settings in any browser) |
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
5. Stop the Mac copy so you don't get double alerts: `./uninstall.sh`.

Notes:
- To change coins or range: edit `config.json`, commit, push. Takes effect on the next run.
- To change when the uptrend list is sent: edit the cron in `trend.yml` (UTC; PKT = UTC+5, so `3 7,19 * * *` is 12:03 and 00:03 PKT). `trend.daily_list_times` in config is ignored here: every run of that workflow sends the list.
- The Fear & Greed push follows `config.json` (`fear_greed.times`, `every_days`, `start_date`), no cron edit
  needed. Its hourly workflow does nothing on the other hours. If GitHub skips a run, that push is missed
  (nothing is saved between runs, so it can't catch up).
- The RSI level and divergence pushes run inside the every-5-minutes RSI check, so they need no extra workflow. Every check pushes here while a coin matches (see below).
- `install.sh` and its interval (`5s`, `10m`, `1d`) are for the Mac install only. GitHub's shortest schedule is 5 minutes.
- The crons run at :02 and :03 instead of :00 and :05 on purpose: GitHub delays or drops scheduled runs at the busy top-of-hour minutes. Changing a cron line and pushing re-registers the schedule.
- The 🕒 time shown in each push is UTC when sent from GitHub.
- GitHub can start scheduled runs 5-15 min late when busy.
- GitHub pauses schedules after 60 days without a commit in a public repo (it emails you first). Re-enable in the Actions tab or push any commit.
- `other.alerts_per_entry` and `other.alert_once_per_entry: true` do not work here (each run starts fresh, so every
  check pushes while a coin matches). Keep `alert_once_per_entry` `false`.
