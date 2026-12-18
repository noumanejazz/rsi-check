# RSI Alert (Binance → iPhone push via Bark, runs on your Mac)

Checks RSI for your list of Binance coins every 30 min. Every check where any coin is inside your
RSI range, you get ONE phone notification listing all of them. It keeps alerting each check for as long
as RSI stays in range. No paid services, no pip installs.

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

## 3. Set your coins and range in `config.json`

```json
{
  "market": "spot",
  "interval": "1h",
  "rsi_low": 0,
  "rsi_high": 30,
  "period": 14,

  "coins": ["BTCUSDT", "ETHUSDT", "LTCUSDT"],

  "coin_overrides": {},

  "trend_interval": "4h",
  "trend_ema": 200,
  "daily_trend_alert": true,
  "daily_trend_time": "12:00",

  "alert_once_per_entry": false,
  "use_closed_candle": false,
  "notify": { "bark": true, "ntfy": false, "telegram": false, "macos": true }
}
```

| Setting | Meaning |
|---|---|
| `market` | `spot` (Binance spot) |
| `interval` | `1m 3m 5m 15m 30m 1h 2h 4h 6h 8h 12h 1d 3d 1w 1M` |
| `rsi_low` / `rsi_high` | RSI range, inclusive. `0`-`30` = "30 or below". Overbought: `70`-`100` |
| `period` | RSI length, default 14 |
| `coins` | Any number of symbols, any case |
| `coin_overrides` | Off when `{}`. Gives specific coins different settings (see below) |
| `alert_once_per_entry` | `false` (default): alert every check while RSI is in range. `true`: one alert when RSI enters, then quiet until it leaves and comes back |
| `trend_interval` / `trend_ema` | Trend = price vs EMA on this timeframe. Default `4h` / `200`. Above = 📈 uptrend, below = 📉 downtrend |
| `daily_trend_alert` | `true`: one push per day (Mac install only; on GitHub it is hourly, see the last section) listing only the coins in an uptrend, each with its current RSI (same interval and length as the alerts, lowest first, `RSI n/a` if it could not be fetched) |
| `daily_trend_time` | Mac install only. 24-hour `"HH:MM"`, your Mac's local time. `"12:00"` = noon, `"00:00"` = midnight. If the Mac was asleep, it sends at the next check that day |
| `use_closed_candle` | `false` (default): live candle, matches what TradingView shows now. `true`: closed candles only |
| `notify` | `bark` (iPhone), `macos` (Mac banner), `ntfy`, `telegram` (needs VPN in Pakistan). At least one on |

Booleans are `true` / `false` without quotes.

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
./install.sh                        # every 30 min; or ./install.sh 900 for 15 min
```

The installer runs a dry run and sends a test notification before scheduling.

## 5. Keep the Mac awake (locking the screen is fine; sleep is not)

- Keep it on the charger with the lid open (or closed only with an external display attached).
- System Settings → Battery → Options → turn on **Prevent automatic sleeping on power adapter when the display is off**.
  Or in Terminal: `sudo pmset -c sleep 0` (display can still turn off).
- Lock with Ctrl+Cmd+Q. The job keeps running.

If the Mac sleeps anyway, missed checks are skipped and one check runs on wake.

## Day to day

| Task | Command |
|---|---|
| See activity | `tail -f ~/rsi-alert/rsi_alert.log` |
| Change coins or range | edit `config.json` (takes effect next run, no reinstall) |
| Change interval | `./install.sh 600` |
| Stop | `./uninstall.sh` |
| Run tests | `python3 -m unittest -v test_rsi_alert.py` |
| Send the uptrend list now | `python3 rsi_alert.py --trend-now` |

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
| `.github/workflows/trend.yml` ("Hourly trend") | every hour at :03 (UTC) | `python3 rsi_alert.py --trend-now` |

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
4. Repo → Actions → **RSI check** → Run workflow. Then **Hourly trend** → Run workflow. Check your iPhone.
5. Stop the Mac copy so you don't get double alerts: `./uninstall.sh`.

Notes:
- To change coins or range: edit `config.json`, commit, push. Takes effect on the next run.
- To change when the uptrend list is sent: edit the cron in `trend.yml` (UTC; PKT = UTC+5). `daily_trend_time` in config is ignored here, and so is the once-a-day limit (the list goes out every hour).
- The crons run at :02 and :03 instead of :00 and :05 on purpose: GitHub delays or drops scheduled runs at the busy top-of-hour minutes. Changing a cron line and pushing re-registers the schedule.
- The 🕒 time shown in each push is UTC when sent from GitHub.
- GitHub can start scheduled runs 5-15 min late when busy.
- GitHub pauses schedules after 60 days without a commit in a public repo (it emails you first). Re-enable in the Actions tab or push any commit.
- `alert_once_per_entry: true` does not work here (each run starts fresh). Keep it `false`.
