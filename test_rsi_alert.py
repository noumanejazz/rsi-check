"""Run: python3 -m unittest -v test_rsi_alert.py"""

import json
import tempfile
import unittest
from pathlib import Path

import rsi_alert as ra

# StockCharts' Wilder RSI(14) example data. Their table shows 70.53, 66.32, ... because they round
# the intermediate averages; these are the unrounded values (verified against a pandas ta.rma port).
STOCKCHARTS_CLOSES = [
    44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
    45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64,
]
STOCKCHARTS_RSI = [70.46, 66.25, 66.48, 69.35, 66.29, 57.92]  # at closes[14..19]


def watch(**kw):
    base = dict(symbol="BTCUSDT", market="spot", interval="1h", low=25.0, high=30.0)
    base.update(kw)
    return ra.Watch(**base)


class FakeNotifier:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, title, text, short=None):
        if self.fail:
            raise ra.NotifyError("boom")
        self.sent.append((title, text))


class RsiTests(unittest.TestCase):
    def test_matches_stockcharts_reference(self):
        for offset, expected in enumerate(STOCKCHARTS_RSI):
            got = ra.wilder_rsi(STOCKCHARTS_CLOSES[: 15 + offset], 14)
            self.assertAlmostEqual(got, expected, delta=0.01, msg=f"index {14 + offset}")

    def test_edges(self):
        self.assertEqual(ra.wilder_rsi([float(i) for i in range(30)]), 100.0)
        self.assertEqual(ra.wilder_rsi([float(30 - i) for i in range(30)]), 0.0)
        with self.assertRaises(ValueError):
            ra.wilder_rsi([1.0] * 14, 14)


class EvaluateTests(unittest.TestCase):
    def test_alerts_once_then_rearms(self):
        w = watch()
        self.assertEqual(ra.evaluate(27, w, False), (True, True))
        self.assertEqual(ra.evaluate(28, w, True), (True, False))
        self.assertEqual(ra.evaluate(35, w, True), (False, False))
        self.assertEqual(ra.evaluate(30, w, False), (True, True))  # boundary inclusive


class KlineTests(unittest.TestCase):
    def rows(self, last_close_time):
        return json.dumps([[0, "1", "1", "1", "10.5", "1", 1000, 0, 0, 0, 0, 0],
                           [0, "1", "1", "1", "11.0", "1", last_close_time, 0, 0, 0, 0, 0]]).encode()

    def test_drops_forming_candle_when_closed_only(self):
        self.assertEqual(ra.parse_klines(self.rows(5000), True, now_ms=2000), [10.5])
        self.assertEqual(ra.parse_klines(self.rows(5000), False, now_ms=2000), [10.5, 11.0])
        self.assertEqual(ra.parse_klines(self.rows(1500), True, now_ms=2000), [10.5, 11.0])

    def test_rejects_garbage(self):
        for payload in (b"not json", b"[]", b'{"code":-1121}', b"[[1,2]]"):
            with self.assertRaises(ra.FetchError):
                ra.parse_klines(payload, False, 0)


class ConfigTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(json.dumps(data))
            return ra.load_settings(p)

    BASE = {"interval": "1h", "rsi_low": 0, "rsi_high": 30}

    def test_plain_list_uses_defaults(self):
        s = self.load({**self.BASE, "coins": ["btcusdt", "ETHUSDT", "Ltcusdt"]})
        self.assertEqual([w.symbol for w in s.watches], ["BTCUSDT", "ETHUSDT", "LTCUSDT"])
        self.assertTrue(all(w.market == "spot" and w.high == 30 for w in s.watches))
        self.assertTrue(s.repeat_alerts)

    def test_trend_settings(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "daily_trend_alert": True, "daily_trend_time": "9:05",
                       "trend_interval": "1d", "trend_ema": 50})
        self.assertEqual((s.daily_trend_enabled, s.daily_trend_time, s.trend_interval, s.trend_ema),
                         (True, (9, 5), "1d", 50))
        d = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((d.daily_trend_enabled, d.daily_trend_time, d.trend_interval, d.trend_ema),
                         (False, (12, 0), "4h", 200))

    def test_coin_overrides(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT", "ethusdt"],
                       "coin_overrides": {"ETHUSDT": {"rsi_high": 25, "interval": "4h"}}})
        btc, eth = s.watches
        self.assertEqual((btc.high, btc.interval), (30.0, "1h"))
        self.assertEqual((eth.high, eth.interval, eth.market), (25.0, "4h", "spot"))

    def test_empty_overrides_and_defaults_off(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "coin_overrides": {}, "alert_once_per_entry": False})
        self.assertTrue(s.repeat_alerts)
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "alert_once_per_entry": True})
        self.assertFalse(s.repeat_alerts)

    def test_duplicates_ignored(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT", "btcusdt"]})
        self.assertEqual(len(s.watches), 1)

    def test_invalid(self):
        bad = [
            {**self.BASE, "coins": []},
            {**self.BASE, "coins": ["BTC/USDT"]},
            {**self.BASE, "coins": [123]},
            {**self.BASE, "coins": [{"symbol": "BTCUSDT"}]},
            {**self.BASE, "interval": "7m", "coins": ["BTCUSDT"]},
            {**self.BASE, "rsi_low": 40, "coins": ["BTCUSDT"]},
            {**self.BASE, "market": "margin", "coins": ["BTCUSDT"]},
            {**self.BASE, "period": True, "coins": ["BTCUSDT"]},
            {**self.BASE, "alert_once_per_entry": "false", "coins": ["BTCUSDT"]},
            {**self.BASE, "coins": ["BTCUSDT"], "coin_overrides": {"BTCUSDT": {"rsi_hihg": 20}}},
            {**self.BASE, "coins": ["BTCUSDT"], "coin_overrides": {"BTCUSDT": {"rsi_high": 120}}},
            {**self.BASE, "coins": ["BTCUSDT"], "coin_overrides": []},
            {"interval": "1h", "coins": ["BTCUSDT"]},  # no range
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_time": "12pm"},
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_time": "24:00"},
            {**self.BASE, "coins": ["BTCUSDT"], "trend_interval": "5h"},
            {**self.BASE, "coins": ["BTCUSDT"], "trend_ema": 600},
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_alert": "true"},
        ]
        for data in bad:
            with self.assertRaises(ra.ConfigError, msg=str(data)):
                self.load(data)

    def test_notify_defaults_and_credentials(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "notify": {"ntfy": True}})
        self.assertEqual((s.notify_ntfy, s.notify_telegram, s.notify_macos), (True, False, True))
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(s, {})  # no topic
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(s, {"NTFY_TOPIC": "bad topic!"})
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(s, {"NTFY_TOPIC": "rsi-abcdef0123456789", "NTFY_SERVER": "http://x"})
        n = ra.Notifier.from_settings(s, {"NTFY_TOPIC": "rsi-abcdef0123456789"})
        self.assertEqual((n.ntfy_server, n.ntfy_topic), ("https://ntfy.sh", "rsi-abcdef0123456789"))
        tg = self.load({**self.BASE, "coins": ["BTCUSDT"], "notify": {"telegram": True}})
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(tg, {})
        off = self.load({**self.BASE, "coins": ["BTCUSDT"], "notify": {"macos": False}})
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(off, {})


class BarkTests(unittest.TestCase):
    KEY = "AbCdEf1234567890xyZ12"

    def setUp(self):
        self.calls = []
        self._orig = ra.http_request

        def fake(req, sleep=None):
            self.calls.append(req)
            return b'{"code":200,"message":"success","timestamp":1}'
        ra.http_request = fake

    def tearDown(self):
        ra.http_request = self._orig

    def test_key_parsing(self):
        self.assertEqual(ra.parse_bark_key(self.KEY, "https://api.day.app"), ("https://api.day.app", self.KEY))
        self.assertEqual(ra.parse_bark_key(f"https://api.day.app/{self.KEY}/Title/Body", "x"),
                         ("https://api.day.app", self.KEY))
        for bad in ("", "short", "has space key 123", "https://api.day.app/"):
            with self.assertRaises(ra.ConfigError, msg=bad):
                ra.parse_bark_key(bad, "https://api.day.app")

    def test_from_settings(self):
        settings = ra.Settings(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True,
                               notify_ntfy=False, notify_telegram=False, notify_macos=True)
        with self.assertRaises(ra.ConfigError):
            ra.Notifier.from_settings(settings, {})
        n = ra.Notifier.from_settings(settings, {"BARK_KEY": f"https://api.day.app/{self.KEY}/"})
        self.assertEqual((n.bark, n.bark_key), (True, self.KEY))

    def test_request_shape(self):
        n = ra.Notifier(telegram=False, macos=False, bark=True, bark_key=self.KEY)
        n.send("RSI alert: 1 coin in range", "BTCUSDT RSI 25")
        req = self.calls[0]
        body = json.loads(req.data)
        self.assertEqual(req.full_url, "https://api.day.app/push")
        self.assertEqual((body["device_key"], body["title"], body["body"]),
                         (self.KEY, "RSI alert: 1 coin in range", "BTCUSDT RSI 25"))

    def test_rejected_push_raises_without_leaking_key(self):
        ra.http_request = lambda req, sleep=None: (
            '{"code":400,"message":"failed to get device token for ' + self.KEY + '"}').encode()
        n = ra.Notifier(telegram=False, macos=False, bark=True, bark_key=self.KEY)
        with self.assertRaises(ra.NotifyError) as ctx:
            n.send("t", "x")
        self.assertNotIn(self.KEY, str(ctx.exception))


class NtfyTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self._orig = ra.http_request

        def fake(req, sleep=None):
            self.calls.append(req)
            return b'{"id":"abc","event":"message"}'
        ra.http_request = fake

    def tearDown(self):
        ra.http_request = self._orig

    def test_request_shape(self):
        n = ra.Notifier(telegram=False, macos=False, ntfy=True, ntfy_topic="rsi-abcdef0123456789")
        n.send("RSI alert: 2 coins in range", "BTCUSDT RSI 25\nETHUSDT RSI 28")
        req = self.calls[0]
        self.assertEqual(req.full_url, "https://ntfy.sh/rsi-abcdef0123456789")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.data, b"BTCUSDT RSI 25\nETHUSDT RSI 28")
        self.assertEqual(req.get_header("Title"), "RSI alert: 2 coins in range")

    def test_bad_response_raises(self):
        ra.http_request = lambda req, sleep=None: b'{"error":"nope"}'
        n = ra.Notifier(telegram=False, macos=False, ntfy=True, ntfy_topic="rsi-abcdef0123456789")
        with self.assertRaises(ra.NotifyError):
            n.send("t", "x")


FALLING = [float(100 - i) for i in range(50)]  # RSI 0
RISING = [float(i) for i in range(50)]         # RSI 100
NO_SLEEP = lambda _: None


class RunCheckTests(unittest.TestCase):
    def settings(self, *watches, repeat=True):
        return ra.Settings(watches=watches, use_closed_candle=False, repeat_alerts=repeat,
                           notify_bark=True, notify_ntfy=False, notify_telegram=False, notify_macos=False)

    def test_repeat_alerts_every_run_while_in_range(self):
        w = watch(low=0, high=30)
        s, n, state = self.settings(w), FakeNotifier(), {}
        for _ in range(3):
            state, fails = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
            self.assertEqual(fails, 0)
        self.assertEqual(len(n.sent), 3)
        ra.run_check(s, n, state, fetch=lambda *_: RISING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 3)  # out of range, no alert

    def test_one_message_for_many_coins(self):
        ws = [watch(symbol=f"C{i}USDT", low=0, high=30) for i in range(40)]
        n = FakeNotifier()
        ra.run_check(self.settings(*ws), n, {}, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 1)
        self.assertIn("40 coins", n.sent[0][0])
        self.assertTrue(all(f"C{i}USDT" in n.sent[0][1] for i in range(40)))
        self.assertEqual(n.sent[0][1].count("RSI 0-30"), 1)  # shared header shown once

    def test_once_mode_alerts_on_entry_only(self):
        w = watch(low=0, high=30)
        s, n = self.settings(w, repeat=False), FakeNotifier()
        state, _ = ra.run_check(s, n, {}, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 1)
        state, _ = ra.run_check(s, n, state, fetch=lambda *_: RISING, sleep=NO_SLEEP)
        ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 2)  # re-armed

    def test_failed_notify_retries_next_run(self):
        w = watch(low=0, high=30)
        state, fails = ra.run_check(self.settings(w, repeat=False), FakeNotifier(fail=True), {},
                                    fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(fails, 1)
        self.assertFalse(state[w.key]["inside"])

    def test_bad_coin_does_not_block_others(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=30), watch(symbol="BBBUSDT", low=0, high=30)

        def fetch(w, _closed):
            if w.symbol == "AAAUSDT":
                raise ra.FetchError("HTTP 400 invalid symbol")
            return FALLING

        prior = {a.key: {"inside": True}}
        n = FakeNotifier()
        state, fails = ra.run_check(self.settings(a, b), n, prior, fetch=fetch, sleep=NO_SLEEP)
        self.assertEqual(fails, 1)
        self.assertEqual(state[a.key], {"inside": True})
        self.assertEqual(len(n.sent), 1)
        self.assertIn("BBBUSDT", n.sent[0][1])


class MessageTests(unittest.TestCase):
    def test_format(self):
        from datetime import datetime
        hits = [(watch(symbol="BTCUSDT", low=20, high=31), 27.41, 45547.82, ra.UPTREND),
                (watch(symbol="POLUSDT", low=20, high=31), 22.08, 0.05966, ra.DOWNTREND),
                (watch(symbol="ETHUSDT", interval="4h", low=20, high=25), 24.0, 1495.88, None)]
        title, body, short = ra.build_message(hits, now=datetime(2026, 12, 19, 14, 36))
        self.assertIn("3 coins", title)
        self.assertIn("$45,547.82", body)
        self.assertIn("$0.05966", body)
        self.assertIn("1h", body)
        self.assertIn("4h", body)
        self.assertIn("2:36 PM", body)
        self.assertLess(body.index("POLUSDT"), body.index("BTCUSDT"))  # lowest RSI first
        self.assertTrue(all(len(line) <= 45 for line in body.splitlines()))  # fits a phone
        self.assertEqual(short, "POLUSDT 22.1, ETHUSDT 24.0, BTCUSDT 27.4")
        self.assertIn("\U0001F4C8 BTCUSDT", body)
        self.assertIn("\U0001F4C9 POLUSDT", body)
        self.assertIn("\u2754 ETHUSDT", body)

    def test_trend_message(self):
        from datetime import datetime
        coins = [("BTCUSDT", 61.234), ("SOLUSDT", 48.5), ("ETHUSDT", None)]
        t, b, short = ra.build_trend_message(coins, 15, 1, datetime(2026, 12, 19, 12, 0))
        self.assertIn("3 of 15", t)
        self.assertIn("\U0001F4C8 SOLUSDT   RSI 48.50", b)
        self.assertIn("\U0001F4C8 BTCUSDT   RSI 61.23", b)
        self.assertIn("\U0001F4C8 ETHUSDT   RSI n/a", b)
        self.assertLess(b.index("SOLUSDT"), b.index("BTCUSDT"))  # lowest RSI first
        self.assertLess(b.index("BTCUSDT"), b.index("ETHUSDT"))  # n/a last
        self.assertTrue(all(len(line) <= 45 for line in b.splitlines()))  # fits a phone
        self.assertEqual(short, "SOLUSDT 48.5, BTCUSDT 61.2, ETHUSDT n/a")
        self.assertIn("1 coin(s) could not be checked", b)
        self.assertIn("12:00 PM", b)
        t, b, short = ra.build_trend_message([], 15, 0)
        self.assertIn("No coins in uptrend", t)
        self.assertEqual(short, "none")


class TrendTests(unittest.TestCase):
    def test_ema_matches_tradingview_definition(self):
        import random
        random.seed(7)
        closes = [100.0]
        for _ in range(999):
            closes.append(closes[-1] * (1 + random.gauss(0, 0.01)))
        # independent reference: SMA seed, then alpha = 2/(n+1)
        n, alpha = 200, 2 / 201
        ref = sum(closes[:n]) / n
        for c in closes[n:]:
            ref = alpha * c + (1 - alpha) * ref
        self.assertAlmostEqual(ra.ema(closes, 200), ref, places=9)
        self.assertAlmostEqual(ra.ema([1.0, 2.0, 3.0], 3), 2.0)
        with self.assertRaises(ValueError):
            ra.ema([1.0] * 199, 200)

    def test_trend_direction(self):
        self.assertEqual(ra.trend_from_closes([float(i) for i in range(300)], 200), ra.UPTREND)
        self.assertEqual(ra.trend_from_closes([float(300 - i) for i in range(300)], 200), ra.DOWNTREND)

    def test_trend_uses_trend_interval_and_survives_errors(self):
        seen = []

        def fetch(w, _closed):
            seen.append(w.interval)
            return [float(i) for i in range(300)]
        s = ra.Settings(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True,
                        notify_ntfy=False, notify_telegram=False, notify_macos=False)
        self.assertEqual(ra.get_trend(watch(), s, fetch), ra.UPTREND)
        self.assertEqual(seen, ["4h"])
        self.assertIsNone(ra.get_trend(watch(), s, lambda *_: [1.0] * 50))  # too few candles

    def settings(self, enabled=True, at=(12, 0)):
        return ra.Settings(watches=(watch(symbol="BTCUSDT"), watch(symbol="ETHUSDT")), use_closed_candle=False,
                           repeat_alerts=True, notify_bark=True, notify_ntfy=False, notify_telegram=False,
                           notify_macos=False, daily_trend_enabled=enabled, daily_trend_time=at)

    def test_daily_due(self):
        from datetime import datetime
        s = self.settings()
        self.assertFalse(ra.daily_trend_due(s, {}, datetime(2026, 12, 19, 11, 59)))
        self.assertTrue(ra.daily_trend_due(s, {}, datetime(2026, 12, 19, 12, 0)))
        self.assertTrue(ra.daily_trend_due(s, {}, datetime(2026, 12, 19, 18, 30)))  # catch-up after sleep
        sent = {ra.DAILY_TREND_KEY: {"last_sent": "2026-12-19"}}
        self.assertFalse(ra.daily_trend_due(s, sent, datetime(2026, 12, 19, 18, 30)))
        self.assertTrue(ra.daily_trend_due(s, sent, datetime(2026, 12, 20, 12, 5)))
        self.assertFalse(ra.daily_trend_due(self.settings(enabled=False), {}, datetime(2026, 12, 19, 13, 0)))

    def test_send_daily_trend_lists_only_uptrend(self):
        from datetime import datetime

        def fetch(w, _closed):
            return [float(i) for i in range(300)] if w.symbol == "BTCUSDT" else [float(300 - i) for i in range(300)]
        n = FakeNotifier()
        self.assertTrue(ra.send_daily_trend(self.settings(), n, datetime(2026, 12, 19, 12, 0), fetch, NO_SLEEP))
        title, body = n.sent[0][0], n.sent[0][1]
        self.assertIn("1 of 2", title)
        self.assertIn("BTCUSDT   RSI 100.00", body)  # steadily rising closes
        self.assertNotIn("ETHUSDT", body)

    def test_daily_trend_rsi_uses_the_coins_own_interval_and_period(self):
        seen = []

        def fetch(w, _closed):
            seen.append(w.interval)
            return [float(i) for i in range(300)]
        s = self.settings()
        uptrend, checked, failed = ra.collect_uptrend(s, fetch, NO_SLEEP)
        self.assertEqual((checked, failed), (2, 0))
        self.assertEqual([sym for sym, _ in uptrend], ["BTCUSDT", "ETHUSDT"])
        # per coin: trend call on trend_interval, then RSI call on the watch interval
        self.assertEqual(seen, ["4h", s.watches[0].interval, "4h", s.watches[1].interval])

    def test_daily_trend_rsi_failure_keeps_coin(self):
        from datetime import datetime

        def fetch(w, _closed):
            if w.interval == "4h":
                return [float(i) for i in range(300)]
            raise ra.FetchError("rsi down")
        n = FakeNotifier()
        self.assertTrue(ra.send_daily_trend(self.settings(), n, datetime(2026, 12, 19, 12, 0), fetch, NO_SLEEP))
        self.assertIn("BTCUSDT   RSI n/a", n.sent[0][1])
        self.assertNotIn("could not be checked", n.sent[0][1])

    def test_send_daily_trend_failures(self):
        from datetime import datetime
        now = datetime(2026, 12, 19, 12, 0)

        def broken(*_):
            raise ra.FetchError("down")
        self.assertFalse(ra.send_daily_trend(self.settings(), FakeNotifier(), now, broken, NO_SLEEP))
        ok = lambda *_: [float(i) for i in range(300)]
        self.assertFalse(ra.send_daily_trend(self.settings(), FakeNotifier(fail=True), now, ok, NO_SLEEP))


class ChunkTests(unittest.TestCase):
    def test_chunks_respect_limit_and_keep_lines(self):
        text = "\n".join(f"line {i:03d} " + "x" * 90 for i in range(100))
        chunks = ra._chunk_lines(text, 4000)
        self.assertTrue(all(len(c) <= 4000 for c in chunks))
        self.assertEqual("\n".join(chunks), text)


class StateTests(unittest.TestCase):
    def test_roundtrip_and_corrupt_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            ra.save_state({"k": {"inside": True}}, p)
            self.assertEqual(ra.load_state(p), {"k": {"inside": True}})
            p.write_text("{broken")
            self.assertEqual(ra.load_state(p), {})
            self.assertTrue((Path(d) / "state.corrupt.json").exists())


class RedactTests(unittest.TestCase):
    def test_token_redacted(self):
        self.assertEqual(ra._redact("bad bot123:abc url", "123:abc"), "bad bot*** url")


if __name__ == "__main__":
    unittest.main()
