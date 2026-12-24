"""Run: python3 -m unittest -v test_rsi_alert.py"""

import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        self.sent, self.groups, self.fail = [], [], fail

    def send(self, title, text, short=None, level=None, group=None):
        if self.fail:
            raise ra.NotifyError("boom")
        self.sent.append((title, text))
        self.groups.append(group)


class RsiTests(unittest.TestCase):
    def test_matches_stockcharts_reference(self):
        for offset, expected in enumerate(STOCKCHARTS_RSI):
            got = ra.wilder_rsi(STOCKCHARTS_CLOSES[: 15 + offset], 14)
            self.assertAlmostEqual(got, expected, delta=0.01, msg=f"index {14 + offset}")

    def test_series_matches_reference_and_latest_value(self):
        series = ra.rsi_series(STOCKCHARTS_CLOSES, 14)
        self.assertEqual(series[:14], [None] * 14)  # like TradingView's na before enough candles
        for got, expected in zip(series[14:], STOCKCHARTS_RSI):
            self.assertAlmostEqual(got, expected, delta=0.01)
        self.assertEqual(series[-1], ra.wilder_rsi(STOCKCHARTS_CLOSES, 14))

    def test_edges(self):
        self.assertEqual(ra.wilder_rsi([float(i) for i in range(30)], 14), 100.0)
        self.assertEqual(ra.wilder_rsi([float(30 - i) for i in range(30)], 14), 0.0)
        with self.assertRaises(ValueError):
            ra.wilder_rsi([1.0] * 14, 14)


class RsiPeriodTests(unittest.TestCase):
    """Every RSI the tool computes (range, level, leading 30m, trend list) uses rsi.period."""

    def test_every_rsi_uses_the_configured_period(self):
        config = {
            "coins": ["BTCUSDT", "ETHUSDT"],
            "alerts": {"range": True, "level": True, "daily_trend_list": True,
                       "notify": {"bark": True}},
            "rsi": {"market": "spot", "interval": "1h", "period": 18},
            "rsi_range": {"rsi_low": 0, "rsi_high": 100},  # every coin alerts, so the 30m RSI is fetched
            "rsi_level": {"level": 50, "tolerance": 10, "min_gain_7d": -100},
            "leading_rsi": {"interval": "30m"},
        }
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            s = ra.load_settings(path)
        self.assertEqual({w.period for w in s.watches}, {18})

        seen = []
        real = ra.rsi_series

        def spy(closes, period):
            seen.append(period)
            return real(closes, period)

        walk = [100.0 + (i % 7) - (i % 3) * 0.5 for i in range(300)]
        fetched = []

        def fetch(w, _closed):
            fetched.append(w.interval)
            return [float(i) for i in range(300)] if w.interval == "4h" else walk

        with mock.patch.object(ra, "rsi_series", spy):
            ra.run_check(s, FakeNotifier(), {}, fetch=fetch, sleep=NO_SLEEP)
            ra.collect_uptrend(s, fetch, NO_SLEEP)
        self.assertIn("30m", fetched)  # the leading RSI was really computed
        # range + level, leading 30m, then the trend list RSI per coin
        self.assertGreaterEqual(len(seen), 3 * len(s.watches))
        self.assertEqual(set(seen), {18})


def _fng_payload(values, label="Extreme Fear"):
    return json.dumps({"name": "Fear and Greed Index", "metadata": {"error": None},
                       "data": [{"value": str(v), "value_classification": label, "timestamp": "0"}
                                for v in values]}).encode()


FNG_PAYLOAD = _fng_payload([13, 12, 10, 8, 6, 5, 6, 9])


class FearGreedTests(unittest.TestCase):
    """Crypto Fear & Greed Index push: alternative.me, at fear_greed.times (Pakistan time) every N days."""

    def load(self, section=None, enabled=True):
        config = {"coins": ["BTCUSDT"], "interval": "1h", "rsi_low": 25, "rsi_high": 30,
                  "alerts": {"fear_greed": enabled, "notify": {"bark": True}}}
        if section is not None:
            config["fear_greed"] = section
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            return ra.load_settings(path)

    def settings(self, times=((23, 0),), every=1, start=(2026, 12, 20), enabled=True):
        from datetime import date
        return ra.Settings(watches=(watch(),), use_closed_candle=False, repeat_alerts=True, notify_bark=True,
                           notify_ntfy=False, notify_telegram=False, notify_macos=False,
                           fear_greed_enabled=enabled, fear_greed_times=tuple(times),
                           fear_greed_every_days=every, fear_greed_start=date(*start))

    def test_config_section(self):
        from datetime import date
        s = self.load({"times": ["23:00", "9:30", "23:00"], "every_days": 2, "start_date": "2026-12-20"})
        self.assertTrue(s.fear_greed_enabled)
        self.assertEqual(s.fear_greed_times, ((9, 30), (23, 0)))  # sorted, duplicates dropped
        self.assertEqual((s.fear_greed_every_days, s.fear_greed_start), (2, date(2026, 12, 20)))
        d = self.load(enabled=False)
        self.assertEqual((d.fear_greed_enabled, d.fear_greed_times, d.fear_greed_every_days), (False, ((23, 0),), 1))
        self.assertFalse(self.load(None, enabled=False).fear_greed_enabled)

    def test_config_errors_name_the_setting(self):
        bad = [({"times": []}, "fear_greed.times"), ({"times": "23:00"}, "fear_greed.times"),
               ({"times": ["25:00"]}, "fear_greed.times"), ({"every_days": 0}, "fear_greed.every_days"),
               ({"every_days": 8}, "fear_greed.every_days"), ({"every_days": True}, "fear_greed.every_days"),
               ({"every_days": "2"}, "fear_greed.every_days"), ({"every_days": 1.5}, "fear_greed.every_days"),
               ({"start_date": "20-12-2026"}, "fear_greed.start_date"),
               ({"start_date": "2026-02-30"}, "fear_greed.start_date"), ({"hour": 23}, "fear_greed.hour")]
        for section, name in bad:
            with self.subTest(section=section):
                with self.assertRaises(ra.ConfigError) as ctx:
                    self.load(section)
                self.assertIn(name, str(ctx.exception))

    def test_send_days_count_from_start_date(self):
        from datetime import date
        every2 = self.settings(every=2)
        self.assertEqual([ra.fear_greed_day(every2, date(2026, 12, d)) for d in range(19, 25)],
                         [False, True, False, True, False, True])  # before the start: never
        weekly = self.settings(every=7)
        self.assertTrue(ra.fear_greed_day(weekly, date(2026, 12, 27)))
        self.assertTrue(ra.fear_greed_day(weekly, date(2027, 1, 3)))  # across the month and year
        self.assertFalse(ra.fear_greed_day(weekly, date(2026, 12, 26)))
        self.assertTrue(all(ra.fear_greed_day(self.settings(), date(2026, 12, d)) for d in range(20, 32)))

    def test_due_this_hour_for_github(self):
        from datetime import datetime
        s = self.settings(times=((9, 0), (23, 30)), every=2)
        self.assertTrue(ra.fear_greed_due_this_hour(s, datetime(2026, 12, 20, 23, 4)))  # minutes ignored
        self.assertTrue(ra.fear_greed_due_this_hour(s, datetime(2026, 12, 20, 23, 59)))
        self.assertTrue(ra.fear_greed_due_this_hour(s, datetime(2026, 12, 22, 9, 15)))
        self.assertFalse(ra.fear_greed_due_this_hour(s, datetime(2026, 12, 20, 22, 59)))
        self.assertFalse(ra.fear_greed_due_this_hour(s, datetime(2026, 12, 21, 23, 4)))  # not a send day
        self.assertFalse(ra.fear_greed_due_this_hour(self.settings(enabled=False), datetime(2026, 12, 20, 23, 4)))

    def test_due_slot_on_the_mac(self):
        from datetime import datetime
        s = self.settings(times=((9, 0), (23, 0)), every=2)
        self.assertIsNone(ra.due_fear_greed_slot(s, {}, datetime(2026, 12, 20, 8, 59)))
        self.assertEqual(ra.due_fear_greed_slot(s, {}, datetime(2026, 12, 20, 9, 0)), "2026-12-20 09:00")
        sent = {ra.FEAR_GREED_KEY: {"last_slot": "2026-12-20 09:00"}}
        self.assertIsNone(ra.due_fear_greed_slot(s, sent, datetime(2026, 12, 20, 22, 0)))
        # missed 09:00 and 23:00 (Mac asleep): only the latest is sent, once
        self.assertEqual(ra.due_fear_greed_slot(s, {}, datetime(2026, 12, 20, 23, 50)), "2026-12-20 23:00")
        self.assertIsNone(ra.due_fear_greed_slot(s, {}, datetime(2026, 12, 21, 23, 50)))  # not a send day
        self.assertIsNone(ra.due_fear_greed_slot(self.settings(enabled=False), {}, datetime(2026, 12, 20, 23, 50)))

    def test_parse(self):
        fg = ra.parse_fear_greed(FNG_PAYLOAD)
        self.assertEqual(fg, ra.FearGreed(13, "Extreme Fear", 12, 9))
        self.assertEqual(ra.parse_fear_greed(_fng_payload([50], "Neutral")), ra.FearGreed(50, "Neutral", None, None))
        error = json.dumps({"data": [], "metadata": {"error": "limit too high"}}).encode()
        for payload in (b"not json", b"[]", b"{}", b'{"data": []}', error, _fng_payload([101]),
                        _fng_payload(["x"]), _fng_payload([10], label="")):
            with self.subTest(payload=payload):
                with self.assertRaises(ra.FetchError):
                    ra.parse_fear_greed(payload)

    def test_message(self):
        from datetime import datetime
        title, body, short = ra.build_fear_greed_message(ra.FearGreed(13, "Extreme Fear", 12, 9),
                                                         datetime(2026, 12, 20, 23, 0))
        self.assertEqual(title, "\U0001F631 Fear & Greed 13 · Extreme Fear")
        self.assertIn("Yesterday 12 │ Last week 9", body)
        self.assertIn("alternative.me", body)
        self.assertIn("11:00 PM", body)
        self.assertEqual(short, "Fear & Greed 13 Extreme Fear")
        self.assertTrue(all(len(line) <= 45 for line in body.splitlines()))
        icons = {label: ra.build_fear_greed_message(ra.FearGreed(50, label, None, None))[0][0]
                 for label in ("Fear", "Neutral", "Greed", "Extreme Greed", "Something New")}
        self.assertEqual(len(set(icons.values())), 5)
        _, body, _ = ra.build_fear_greed_message(ra.FearGreed(50, "Neutral", None, None))
        self.assertNotIn("Yesterday", body)

    def test_send(self):
        from datetime import datetime
        now = datetime(2026, 12, 20, 23, 0)
        n = FakeNotifier()
        self.assertTrue(ra.send_fear_greed(n, now, fetch=lambda: ra.parse_fear_greed(FNG_PAYLOAD)))
        self.assertEqual(n.groups, ["fear-greed"])

        def broken():
            raise ra.FetchError("down")
        self.assertFalse(ra.send_fear_greed(FakeNotifier(), now, fetch=broken))
        self.assertFalse(ra.send_fear_greed(FakeNotifier(fail=True), now,
                                            fetch=lambda: ra.parse_fear_greed(FNG_PAYLOAD)))

    def test_pk_now_is_utc_plus_5(self):
        from datetime import datetime, timedelta, timezone
        utc = datetime.now(timezone.utc).replace(tzinfo=None)
        self.assertLess(abs(ra.pk_now() - (utc + timedelta(hours=5))), timedelta(seconds=5))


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

    def test_carries_lows_and_forming_flag(self):
        rows = json.dumps([[0, "1", "1", "9.5", "10.5", "1", 1000, 0, 0, 0, 0, 0],
                           [0, "1", "1", "10.2", "11.0", "1", 5000, 0, 0, 0, 0, 0]]).encode()
        live = ra.parse_klines(rows, False, now_ms=2000)
        self.assertEqual((list(live), live.lows, live.forming), ([10.5, 11.0], [9.5, 10.2], True))
        closed = ra.parse_klines(rows, True, now_ms=2000)
        self.assertEqual((list(closed), closed.lows, closed.forming), ([10.5], [9.5], False))
        done = ra.parse_klines(rows, False, now_ms=9000)
        self.assertFalse(done.forming)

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

    def load_text(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(text)
            return ra.load_settings(p)

    def test_comments_are_stripped_but_not_inside_strings(self):
        text = ('{ // header comment\n'
                '  "interval": "1h", "rsi_low": 0, "rsi_high": 30,  // trailing comment\n'
                '  // "rsi_high": 99,\n'
                '  "coins": ["BTCUSDT"],\n'
                '  "trend_interval": "4h" // a "quoted" word in a comment\n'
                '}')
        s = self.load_text(text)
        self.assertEqual((s.watches[0].high, s.trend_interval), (30, "4h"))
        self.assertEqual(ra.strip_json_comments('{"url": "https://x.y/a//b", "q": "say \\"//\\" ok"} // c'),
                         '{"url": "https://x.y/a//b", "q": "say \\"//\\" ok"} ')
        with self.assertRaises(ra.ConfigError) as ctx:  # error line numbers still match the file
            self.load_text('{\n  // fine\n  "coins": [,]\n}')
        self.assertIn("line 3", str(ctx.exception))

    SECTIONED = {
        "coins": ["btcusdt", "ETHUSDT"],
        "alerts": {"range": False, "level": True, "daily_trend_list": True,
                   "notify": {"bark": True, "macos": False}},
        "rsi": {"market": "spot", "interval": "1h", "period": 18},
        "rsi_range": {"rsi_low": 22, "rsi_high": 31},
        "coin_overrides": {"ETHUSDT": {"rsi_high": 25}},
        "rsi_level": {"level": 55, "tolerance": 0.8, "min_gain_7d": 12.5},
        "trend": {"interval": "1d", "ema": 50, "daily_list_times": ["17:00", "21:20"]},
        "leading_rsi": {"interval": "15m"},
        "other": {"alert_once_per_entry": True, "use_closed_candle": True},
    }

    def test_sectioned_layout(self):
        s = self.load(self.SECTIONED)
        btc, eth = s.watches
        self.assertEqual((btc.symbol, btc.interval, btc.period, btc.low, btc.high), ("BTCUSDT", "1h", 18, 22, 31))
        self.assertEqual(eth.high, 25)
        self.assertEqual((s.range_enabled, s.level_enabled, s.daily_trend_enabled), (False, True, True))
        self.assertEqual((s.rsi_level, s.rsi_level_tolerance), (55, 0.8))
        self.assertEqual((s.leading_rsi_interval, s.rsi_level_min_gain_7d), ("15m", 12.5))
        self.assertEqual((s.trend_interval, s.trend_ema, s.daily_trend_times), ("1d", 50, ((17, 0), (21, 20))))
        self.assertEqual((s.repeat_alerts, s.use_closed_candle, s.notify_bark), (False, True, True))

    def test_sectioned_and_flat_layouts_give_the_same_settings(self):
        flat = {"coins": ["btcusdt", "ETHUSDT"], "range_alert": False, "level_alert": True,
                "daily_trend_alert": True, "notify": {"bark": True, "macos": False},
                "market": "spot", "interval": "1h", "period": 18, "rsi_low": 22, "rsi_high": 31,
                "coin_overrides": {"ETHUSDT": {"rsi_high": 25}}, "rsi_level": 55, "rsi_level_tolerance": 0.8,
                "trend_interval": "1d", "trend_ema": 50,
                "daily_trend_times": ["17:00", "21:20"], "alert_once_per_entry": True, "use_closed_candle": True,
                "leading_rsi_interval": "15m", "rsi_level_min_gain_7d": 12.5}
        self.assertEqual(self.load(flat), self.load(self.SECTIONED))

    def test_section_errors_name_the_section(self):
        cases = [
            ({"trend": {"emma": 200}}, "trend.emma: unknown setting"),
            ({"trend": {"ema": 200}, "trend_ema": 100}, "trend.ema is set twice"),
            ({"trend": "4h"}, "trend must be an object"),
            ({"trend": {"ema": 1}}, "trend.ema must be an integer"),
            ({"other": {"use_closed_candle": "false"}}, "other.use_closed_candle must be true or false"),
            ({"rsi_level": {"level": 150}}, "rsi_level.level must satisfy"),
            ({"leading_rsi": {"interval": "45m"}}, "leading_rsi.interval must be one of"),
            ({"leading_rsi": {"period": 14}}, "leading_rsi.period: unknown setting"),
            ({"rsi_level": {"min_gain_7d": "10"}}, "rsi_level.min_gain_7d must be a number"),
            ({"rsi_level": {"min_gain_7d": -101}}, "rsi_level.min_gain_7d must satisfy"),
            ({"trend": {"daily_list_times": []}}, "trend.daily_list_times must be a non-empty list"),
        ]
        for extra, message in cases:
            with self.assertRaises(ra.ConfigError, msg=extra) as ctx:
                self.load({**self.BASE, "coins": ["BTCUSDT"], **extra})
            self.assertIn(message, str(ctx.exception))

    def test_repo_config_file_loads(self):
        s = ra.load_settings(ra.CONFIG_PATH)
        self.assertTrue(s.watches)
        self.assertTrue(s.notify_bark)

    def test_the_removed_divergence_settings_are_ignored_not_an_error(self):
        base = {**self.BASE, "coins": ["BTCUSDT"]}
        old = self.load({**base, "alerts": {"range": True, "divergence": True}, "divergence": {"max_age": 7}})
        self.assertEqual(old, self.load({**base, "alerts": {"range": True}}))              # the old keys change nothing
        self.assertEqual(self.load({**base, "divergence_alert": True, "divergence_max_age": 8}), self.load(base))
        with self.assertRaisesRegex(ra.ConfigError, "alerts.nope: unknown setting"):      # other unknown keys are still refused
            self.load({**base, "alerts": {"nope": True}})

    def test_trend_settings(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "daily_trend_alert": True,
                       "daily_trend_times": ["12:00", "0:00", "12:00"],  # unsorted + duplicate
                       "trend_interval": "1d", "trend_ema": 50})
        self.assertEqual((s.daily_trend_enabled, s.daily_trend_times, s.trend_interval, s.trend_ema),
                         (True, ((0, 0), (12, 0)), "1d", 50))
        d = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((d.daily_trend_enabled, d.daily_trend_times, d.trend_interval, d.trend_ema),
                         (False, ((0, 0), (12, 0)), "4h", 200))

    def test_legacy_single_trend_time_still_works(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "daily_trend_time": "9:05"})
        self.assertEqual(s.daily_trend_times, ((9, 5),))

    def test_level_settings(self):
        d = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((d.level_enabled, d.rsi_level, d.rsi_level_tolerance), (False, 30.0, 0.5))
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "level_alert": True, "rsi_level": 27.5,
                       "rsi_level_tolerance": 1})
        self.assertEqual((s.level_enabled, s.rsi_level, s.rsi_level_tolerance), (True, 27.5, 1.0))
        self.assertEqual((d.leading_rsi_interval, d.rsi_level_min_gain_7d), ("30m", 10.0))  # defaults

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

    def test_every_log_lives_in_the_logs_folder_and_is_created_on_demand(self):
        for path in (ra.LOG_PATH, ra.TRIGGER_LOG_PATH):
            self.assertEqual(path.parent, ra.BASE_DIR / "logs")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "logs" / "x.log"
            before = list(ra.log.handlers)
            try:
                ra.setup_logging(to_file=True, path=target)
                ra.log.info("hello")
                self.assertTrue(target.exists())
            finally:
                for handler in list(ra.log.handlers):
                    if handler not in before:
                        ra.log.removeHandler(handler)
                        handler.close()

    def test_top_coins_total_goes_up_to_500_and_no_further(self):
        self.assertEqual(ra.TOP_COINS_MAX, 500)
        base = {**self.BASE, "coins": ["BTCUSDT"]}
        self.assertEqual(self.load({**base, "top_coins": {"enabled": True, "total": 500}}).top_coins_total, 500)
        for bad in (0, 501):
            with self.assertRaisesRegex(ra.ConfigError, "top_coins.total must be a whole number 1..500"):
                self.load({**base, "top_coins": {"enabled": True, "total": bad}})

    def test_top_coins_config(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((s.top_coins_enabled, s.top_coin_template), (False, None))
        cfg = {**self.BASE, "coins": ["BTCUSDT"], "period": 18,
               "top_coins": {"enabled": True, "total": 50, "exclude": ["pepeusdt"]},
               "coin_overrides": {"SOLUSDT": {"interval": "4h"}}}
        with self.assertLogs("rsi_alert", "INFO") as logs:
            s = self.load(cfg)
        self.assertEqual((s.top_coins_total, s.top_coins_exclude), (50, frozenset({"PEPEUSDT"})))
        self.assertEqual((s.top_coin_template.interval, s.top_coin_template.period, s.top_coin_template.high),
                         ("1h", 18, 30))
        self.assertEqual([(w.symbol, w.interval, w.period) for w in s.top_coin_overrides], [("SOLUSDT", "4h", 18)])
        self.assertTrue(any("applies only while top_coins adds SOLUSDT" in x for x in logs.output))
        for bad in ({"total": 0}, {"total": 501}, {"total": "100"}, {"enabled": "true"}, {"exclude": "PEPE"},
                    {"exclude": ["BTC/USDT"]}, {"nope": 1}):
            with self.assertRaises(ra.ConfigError, msg=bad) as cm:
                self.load({**self.BASE, "coins": ["BTCUSDT"], "top_coins": {"enabled": True, **bad}})
            self.assertIn("top_coins", str(cm.exception))
        with self.assertRaises(ra.ConfigError) as cm:
            self.load({**self.BASE, "coins": ["BTCUSDT"], "market": "futures", "top_coins": {"enabled": True}})
        self.assertIn('needs rsi.market "spot"', str(cm.exception))

    def load_with_overlay(self, base_text, overlay):
        """config.json text + config.web.json (dict, or None for no file) in one temp dir."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(base_text)
            if overlay is not None:
                (Path(d) / ra.OVERLAY_NAME).write_text(json.dumps(overlay) if isinstance(overlay, dict) else overlay)
            return ra.load_settings(p), p.read_text()

    def test_web_overlay_wins_over_config_json_and_leaves_its_comments_alone(self):
        text = ('{ // my notes\n'
                '  "coins": ["BTCUSDT", "ETHUSDT"], // keep\n'
                '  "rsi": {"interval": "1h"},\n'
                '  "rsi_range": {"rsi_low": 20, "rsi_high": 30},\n'
                '  "alerts": {"range": true, "level": false, "notify": {"bark": true}}\n'
                '}')
        plain, _ = self.load_with_overlay(text, None)
        self.assertEqual((plain.watches[0].low, plain.range_enabled, plain.level_enabled, plain.paused),
                         (20, True, False, False))
        overlay = {"rsi_range": {"rsi_low": 25}, "alerts": {"level": True, "paused": True},
                   "coins": ["SOLUSDT"], "coin_overrides": {"SOLUSDT": {"interval": "4h"}}}
        s, after = self.load_with_overlay(text, overlay)
        self.assertEqual([(w.symbol, w.low, w.high, w.interval) for w in s.watches], [("SOLUSDT", 25, 30, "4h")])
        self.assertEqual((s.range_enabled, s.level_enabled, s.paused, s.notify_bark), (True, True, True, True))
        self.assertEqual(after, text)  # config.json itself is never rewritten
        # an overlay that uses the flat names still lands on the same setting
        s, _ = self.load_with_overlay(text, {"level_alert": True})
        self.assertTrue(s.level_enabled)
        # explicit overlay path (the website validates a candidate this way); a missing file is no overlay
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(text)
            self.assertEqual(ra.load_settings(p, Path(d) / "nope.json").watches[0].symbol, "BTCUSDT")
            cand = Path(d) / "candidate.json"
            cand.write_text('{"rsi_range": {"rsi_high": 99}}')
            self.assertEqual(ra.load_settings(p, cand).watches[0].high, 99)

    def test_web_overlay_errors_name_the_setting_or_the_file(self):
        text = ('{"coins": ["BTCUSDT"], "rsi": {"interval": "1h"}, "rsi_range": {"rsi_low": 0, "rsi_high": 30}, '
                '"alerts": {"level": true}}')
        for overlay, expect in (({"rsi_range": {"nope": 1}}, "rsi_range.nope"),
                                ({"alerts": {"level": "yes"}}, "alerts.level"),
                                ({"web": {"port": 80}}, "web.port"),
                                ('{"alerts": ', "config.web.json is not valid JSON"),
                                ('[1]', "config.web.json must contain a JSON object")):
            with self.assertRaises(ra.ConfigError, msg=overlay) as cm:
                self.load_with_overlay(text, overlay)
            self.assertIn(expect, str(cm.exception))

    def test_paused_and_web_keys(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((s.paused, s.web_port, s.web_refresh_minutes), (False, 8765, 5))
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "alerts": {"paused": True},
                       "web": {"port": 9000, "refresh_minutes": 15}})
        self.assertEqual((s.paused, s.web_port, s.web_refresh_minutes), (True, 9000, 15))
        for bad in ({"port": 1023}, {"port": 65536}, {"port": "8765"}, {"port": True},
                    {"refresh_minutes": 0}, {"refresh_minutes": 61}, {"refresh_minutes": 2.5}, {"nope": 1}):
            with self.assertRaises(ra.ConfigError, msg=bad) as cm:
                self.load({**self.BASE, "coins": ["BTCUSDT"], "web": bad})
            self.assertIn("web", str(cm.exception))
        with self.assertRaises(ra.ConfigError):
            self.load({**self.BASE, "coins": ["BTCUSDT"], "alerts": {"paused": "true"}})

    def test_alerts_per_entry(self):
        s = self.load({**self.BASE, "coins": ["BTCUSDT"]})
        self.assertEqual((s.alerts_per_entry, s.max_alerts_per_entry), (3, 3))
        s = self.load({**self.BASE, "coins": ["BTCUSDT"], "other": {"alerts_per_entry": 0}})
        self.assertEqual(s.max_alerts_per_entry, 0)
        s = self.load({**self.BASE, "coins": ["BTCUSDT"],
                       "other": {"alerts_per_entry": 5, "alert_once_per_entry": True}})
        self.assertEqual(s.max_alerts_per_entry, 1)
        for bad in (-1, 101, 2.5, True, "3"):
            with self.assertRaises(ra.ConfigError) as cm:
                self.load({**self.BASE, "coins": ["BTCUSDT"], "other": {"alerts_per_entry": bad}})
            self.assertIn("other.alerts_per_entry", str(cm.exception))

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
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_times": []},
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_times": "12:00"},
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_times": ["00:00", "12pm"]},
            {**self.BASE, "coins": ["BTCUSDT"], "daily_trend_times": [12]},
            {**self.BASE, "coins": ["BTCUSDT"], "level_alert": "true"},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level": "30"},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level": True},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level": 101},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level": -1},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level_tolerance": 0},
            {**self.BASE, "coins": ["BTCUSDT"], "rsi_level_tolerance": 11},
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
        self.assertEqual(body["level"], "timeSensitive")  # RSI pushes are unchanged
        self.assertNotIn("volume", body)

    def test_critical_level_for_the_battery_alert(self):
        n = ra.Notifier(telegram=False, macos=False, bark=True, bark_key=self.KEY)
        n.send("\U0001FAAB Mac battery 10%", "MacBook at 9%", level=ra.BARK_LEVEL_CRITICAL)
        body = json.loads(self.calls[0].data)
        self.assertEqual((body["level"], body["volume"]), ("critical", 5))

    def test_long_body_is_split_between_blocks_with_numbered_titles(self):
        n = ra.Notifier(telegram=False, macos=False, bark=True, bark_key=self.KEY)
        blocks = [f"COIN{i}\n" + "x" * 40 for i in range(80)]
        n.send("\U0001F4CA Spot snapshot", "\n\n".join(blocks))
        bodies = [json.loads(r.data) for r in self.calls]
        self.assertEqual([b["title"] for b in bodies],
                         [f"\U0001F4CA Spot snapshot ({i}/{len(bodies)})" for i in range(1, len(bodies) + 1)])
        self.assertGreater(len(bodies), 1)
        self.assertEqual("\n\n".join(b["body"] for b in bodies), "\n\n".join(blocks))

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

    def test_three_pushes_per_entry_by_default(self):
        w = watch(low=0, high=30)
        s, n, state = self.settings(w), FakeNotifier(), {}
        self.assertEqual(s.max_alerts_per_entry, 3)
        for expected in (1, 2, 3, 3, 3):
            state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
            self.assertEqual(len(n.sent), expected)
        self.assertEqual(state[w.key]["alerts"], 3)
        state, _ = ra.run_check(s, n, state, fetch=lambda *_: RISING, sleep=NO_SLEEP)  # leaves the range
        self.assertEqual((state[w.key]["inside"], state[w.key]["alerts"]), (False, 0))
        for expected in (4, 5, 6, 6):  # back in: three more
            state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
            self.assertEqual(len(n.sent), expected)

    def test_limit_is_per_coin(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=30), watch(symbol="BBBUSDT", low=0, high=30)
        s = dataclasses.replace(self.settings(a, b), alerts_per_entry=2)
        n, state = FakeNotifier(), {}
        state, _ = ra.run_check(s, n, state, fetch=lambda w, _c: FALLING if w is a else RISING, sleep=NO_SLEEP)
        for _ in range(2):
            state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual([("AAAUSDT" in t, "BBBUSDT" in t) for _, t, *_ in n.sent],
                         [(True, False), (True, True), (False, True)])

    def test_no_limit_pushes_every_run(self):
        w = watch(low=0, high=30)
        s, n, state = dataclasses.replace(self.settings(w), alerts_per_entry=0), FakeNotifier(), {}
        for _ in range(6):
            state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 6)

    def test_once_mode_overrides_the_count(self):
        s = dataclasses.replace(self.settings(watch(), repeat=False), alerts_per_entry=5)
        self.assertEqual(s.max_alerts_per_entry, 1)

    def test_state_from_before_the_counter_counts_as_one_push(self):
        w = watch(low=0, high=30)
        n, state = FakeNotifier(), {w.key: {"inside": True, "rsi": 20.0}}
        for _ in range(4):
            state, _ = ra.run_check(self.settings(w), n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 2)

    def test_failed_push_is_not_counted(self):
        w = watch(low=0, high=30)
        s = self.settings(w)
        state, _ = ra.run_check(s, FakeNotifier(), {}, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        state, fails = ra.run_check(s, FakeNotifier(fail=True), state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual((fails, state[w.key]["inside"], state[w.key]["alerts"]), (1, True, 1))
        n = FakeNotifier()
        for _ in range(3):
            state, _ = ra.run_check(s, n, state, fetch=lambda *_: FALLING, sleep=NO_SLEEP)
        self.assertEqual(len(n.sent), 2)  # pushes 2 and 3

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
        ctx = ra.Context(trend=ra.UPTREND, trend_interval="4h", own_interval="1h", own_trend=ra.DOWNTREND,
                         leading_interval="30m", leading_rsi=25.123, change_7d_pct=-5.08)
        hits = [(watch(symbol="BTCUSDT", low=20, high=31), 27.41, 45547.82, ctx),
                (watch(symbol="POLUSDT", low=20, high=31), 22.08, 0.05966, ra.Context(trend=ra.DOWNTREND)),
                (watch(symbol="ETHUSDT", interval="4h", low=20, high=25), 24.0, 1495.88,
                 ra.Context(trend_interval="4h", own_interval="4h", leading_interval="30m",
                            change_7d_pct=12.34))]  # 4h trend, own trend and 30m RSI unknown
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
        # second timeframe and price context
        self.assertIn("     RSI 27.41 \u2502 30m 25.12   \U0001F4B5 $45,547.82\n"
                      "     1h \U0001F4C9 \u2502 4h \U0001F4C8 \u2502 7d -5.1%", body)
        self.assertIn("     RSI 24.00 \u2502 30m n/a   \U0001F4B5 $1,495.88\n"
                      "     4h \u2754 \u2502 4h \u2754 \u2502 7d +12.3%", body)
        self.assertNotIn("EMA", body)
        self.assertNotIn("24h", body)
        self.assertIn("     RSI 22.08   \U0001F4B5 $0.05966\n\n", body)  # no context known: no extra line

    def test_coin_lines_fit_a_phone_at_their_longest(self):
        ctx = ra.Context(trend=ra.UPTREND, trend_interval="12h", own_interval="12h", own_trend=None,
                         leading_interval="15m", leading_rsi=100.0, change_7d_pct=-1234.5)
        lines = ra._coin_lines(watch(symbol="1000SATSUSDT"), 100.0, 123456.78, ctx)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(len(line) <= 45 for line in lines), lines)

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

    def test_own_trend_uses_the_coins_candles_and_the_trend_ema(self):
        s = ra.Settings(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True,
                        notify_ntfy=False, notify_telegram=False, notify_macos=False, trend_ema=50)
        self.assertEqual(ra.own_trend([float(i) for i in range(60)], s), ra.UPTREND)
        self.assertEqual(ra.own_trend([float(60 - i) for i in range(60)], s), ra.DOWNTREND)
        self.assertIsNone(ra.own_trend([1.0] * 49, s))  # fewer candles than the EMA length

    def test_change_pct(self):
        hourly = [100.0] * 10 + [80.0] + [90.0] * 167 + [100.0]  # 7 days (168 candles) ago: 80
        self.assertAlmostEqual(ra.change_pct(hourly, "1h", 7), 25.0)
        self.assertAlmostEqual(ra.change_pct(hourly[-25:], "1h", 1), 100 / 90 * 100 - 100)  # 24h
        self.assertAlmostEqual(ra.change_pct([50.0] + [0.0] * 41 + [55.0], "4h", 7), 10.0)  # 42 x 4h
        self.assertAlmostEqual(ra.change_pct([40.0] + [1.0] * 6 + [30.0], "1d", 7), -25.0)
        self.assertIsNone(ra.change_pct(hourly[-168:], "1h", 7))  # not enough history
        self.assertIsNone(ra.change_pct([1.0] * 100, "1w", 7))   # longer than a day

    def settings(self, enabled=True, at=((0, 0), (12, 0))):
        return ra.Settings(watches=(watch(symbol="BTCUSDT"), watch(symbol="ETHUSDT")), use_closed_candle=False,
                           repeat_alerts=True, notify_bark=True, notify_ntfy=False, notify_telegram=False,
                           notify_macos=False, daily_trend_enabled=enabled, daily_trend_times=at)

    def test_trend_slots_twice_a_day(self):
        from datetime import datetime
        s = self.settings()
        slot = lambda state, *t: ra.due_trend_slot(s, state, datetime(2026, 12, *t))
        mark = lambda slot_id: {ra.DAILY_TREND_KEY: {"last_slot": slot_id}}

        self.assertEqual(slot({}, 19, 0, 0), "2026-12-19 00:00")          # midnight
        self.assertEqual(slot({}, 19, 0, 7), "2026-12-19 00:00")          # a few minutes late
        self.assertIsNone(slot(mark("2026-12-19 00:00"), 19, 0, 7))       # already sent
        self.assertIsNone(slot(mark("2026-12-19 00:00"), 19, 11, 59))     # nothing due before noon
        self.assertEqual(slot(mark("2026-12-19 00:00"), 19, 12, 0), "2026-12-19 12:00")
        self.assertIsNone(slot(mark("2026-12-19 12:00"), 19, 12, 5))
        self.assertIsNone(slot(mark("2026-12-19 12:00"), 19, 23, 59))
        self.assertEqual(slot(mark("2026-12-19 12:00"), 20, 0, 3), "2026-12-20 00:00")  # next midnight

    def test_trend_slot_catches_up_once_after_sleep(self):
        from datetime import datetime
        s = self.settings()
        # Mac asleep through midnight and wakes at 09:00: the missed 00:00 slot goes out, once
        self.assertEqual(ra.due_trend_slot(s, {}, datetime(2026, 12, 19, 9, 0)), "2026-12-19 00:00")
        sent = {ra.DAILY_TREND_KEY: {"last_slot": "2026-12-19 00:00"}}
        self.assertIsNone(ra.due_trend_slot(s, sent, datetime(2026, 12, 19, 9, 5)))
        # asleep through both slots and wakes at 14:00: only the latest slot is sent (one push, not two)
        self.assertEqual(ra.due_trend_slot(s, {}, datetime(2026, 12, 19, 14, 0)), "2026-12-19 12:00")

    def test_trend_slot_disabled_and_single_time(self):
        from datetime import datetime
        self.assertIsNone(ra.due_trend_slot(self.settings(enabled=False), {}, datetime(2026, 12, 19, 13, 0)))
        one = self.settings(at=((9, 5),))
        self.assertIsNone(ra.due_trend_slot(one, {}, datetime(2026, 12, 19, 9, 4)))
        self.assertEqual(ra.due_trend_slot(one, {}, datetime(2026, 12, 19, 9, 5)), "2026-12-19 09:05")
        # unsorted times are handled
        mixed = self.settings(at=((12, 0), (0, 0)))
        self.assertEqual(ra.due_trend_slot(mixed, {}, datetime(2026, 12, 19, 12, 1)), "2026-12-19 12:00")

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

    def test_too_new_coin_is_unknown_but_not_a_failure(self):
        def fetch(w, _closed):
            if w.symbol == "ETHUSDT":
                return [float(i) for i in range(50)]   # listed recently: fewer candles than trend_ema
            raise ra.FetchError("down")
        with self.assertLogs("rsi_alert", "INFO") as logs:
            uptrend, checked, failed = ra.collect_uptrend(self.settings(), fetch, NO_SLEEP)
        self.assertEqual((uptrend, checked, failed), ([], 2, 1))   # only BTC's failed fetch counts
        self.assertTrue(any("ETHUSDT trend unknown, too new" in x for x in logs.output))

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


SNAP_UP = [float(i + 1) for i in range(300)]       # RSI 100, above EMA 200


def _no_changes(symbols, window):
    raise ra.FetchError("ticker down")


class RunOnceTests(unittest.TestCase):
    """The run the CLI and the website share: prepare_run + run_once, the lock, and no network when `fetch` is a cache."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp, ignore_errors=True)
        self.state_path = self.tmp / "state.json"
        self.walk = [100.0 * (1 + 0.01 * ((i * 37) % 11 - 5) / 5) for i in range(300)]
        self.calls = []

    def settings(self, **kw):
        base = dict(watches=(watch(symbol="BTCUSDT", low=0, high=100), watch(symbol="ETHUSDT", low=0, high=100)),
                    use_closed_candle=False, repeat_alerts=True, notify_bark=True, notify_ntfy=False,
                    notify_telegram=False, notify_macos=False)
        base.update(kw)
        return ra.Settings(**base)

    def cache_fetch(self, w, closed):
        self.calls.append((w.symbol, w.interval))
        return ra.Closes(self.walk)

    def do_run(self, notifier, settings=None, **kw):
        plan = ra.prepare_run(settings or self.settings(), state_path=self.state_path)
        return ra.run_once(plan, notifier, fetch=self.cache_fetch, sleep=lambda s: None, state_path=self.state_path, **kw)

    def test_pushes_state_and_no_sleeping_with_a_cache_as_fetch(self):
        notifier = FakeNotifier()
        failures = self.do_run(notifier)
        self.assertEqual(failures, 0)
        self.assertEqual(len(notifier.sent), 1)                      # one combined range push for both coins
        saved = json.loads(self.state_path.read_text())
        self.assertTrue(all(v["inside"] for k, v in saved.items() if k.startswith("spot:")))
        self.assertEqual({sym for sym, _ in self.calls}, {"BTCUSDT", "ETHUSDT"})

    def test_a_dry_run_sends_and_saves_nothing(self):
        failures = self.do_run(None, save=False)
        self.assertEqual(failures, 0)
        self.assertFalse(self.state_path.exists())

    def test_paused_tracks_state_but_sends_nothing(self):
        notifier = FakeNotifier()
        self.do_run(notifier, settings=self.settings(paused=True))
        self.assertEqual(notifier.sent, [])
        self.assertTrue(self.state_path.exists())                    # the muted run still counts the pushes
        self.do_run(notifier, settings=self.settings(paused=False, repeat_alerts=False))
        self.assertEqual(notifier.sent, [])                          # once-per-entry: already counted while muted

    def test_a_failed_coin_counts_as_a_failure_and_keeps_its_state(self):
        def flaky(w, closed):
            if w.symbol == "ETHUSDT":
                raise ra.FetchError("down")
            return ra.Closes(self.walk)
        plan = ra.prepare_run(self.settings(), state_path=self.state_path)
        notifier = FakeNotifier()
        self.assertEqual(ra.run_once(plan, notifier, fetch=flaky, sleep=lambda s: None, state_path=self.state_path), 1)
        self.assertEqual(len(notifier.sent), 1)

    def test_the_lock_allows_one_run_at_a_time_and_is_released(self):
        lock = self.tmp / "lock"
        with ra.engine_lock(lock) as first:
            self.assertTrue(first)
            with ra.engine_lock(lock) as second:
                self.assertFalse(second)                             # a manual run during the website's run backs off
            with ra.engine_lock(lock, wait_s=0.3) as third:
                self.assertFalse(third)
        with ra.engine_lock(lock) as again:
            self.assertTrue(again)

    def test_the_lock_waits_for_a_run_that_finishes(self):
        import threading
        import time
        lock = self.tmp / "lock"
        started, release = threading.Event(), threading.Event()

        def holder():
            with ra.engine_lock(lock):
                started.set()
                release.wait(5)
        t = threading.Thread(target=holder)
        t.start()
        started.wait(5)
        threading.Timer(0.4, release.set).start()
        t0 = time.monotonic()
        with ra.engine_lock(lock, wait_s=5) as got:
            self.assertTrue(got)
            self.assertGreater(time.monotonic() - t0, 0.2)
        t.join()


class KlinesGzipTests(unittest.TestCase):
    ROWS = [[i, "0", str(100 + i + 1), str(100 + i - 1), str(100 + i), "1", 1000 + i, "0", 1, "0", "0", "0"] for i in range(30)]

    def fetch_with(self, payload):
        import gzip as gz
        seen = {}

        def fake(req, sleep=None):
            seen["accept"] = req.get_header("Accept-encoding")
            return payload
        with mock.patch.object(ra, "http_request", fake):
            closes = ra.fetch_closes(watch(), closed_only=False)
        return closes, seen

    def test_gzip_is_asked_for_and_unpacked(self):
        import gzip as gz
        raw = json.dumps(self.ROWS).encode()
        plain, seen = self.fetch_with(raw)
        packed, _ = self.fetch_with(gz.compress(raw))
        self.assertEqual(seen["accept"], "gzip")
        self.assertEqual(list(plain), list(packed))
        self.assertEqual(len(packed), 30)
        self.assertEqual(packed.lows[0], 99.0)

    def test_broken_gzip_is_a_fetch_error_not_a_crash(self):
        import gzip as gz
        packed = gz.compress(json.dumps(self.ROWS).encode())
        with self.assertRaises(ra.FetchError) as cm:
            self.fetch_with(packed[:40])
        self.assertIn("broken gzip", str(cm.exception))


class TickerBatchTests(unittest.TestCase):
    def test_calls_are_split_at_100_symbols_and_merged(self):
        symbols = [f"C{i}USDT" for i in range(250)]
        calls = []

        def fetch(batch, window):
            calls.append((window, len(batch)))
            return {s: 1.0 for s in batch}
        out = ra.snapshot_changes(symbols, fetch, lambda s: None)
        self.assertEqual([n for w, n in calls if w == "1h"], [100, 100, 50])
        self.assertEqual(sorted(out), ["1d", "1h", "4h", "7d"])
        self.assertTrue(all(len(v) == 250 for v in out.values()))
        calls.clear()
        ra.snapshot_changes(symbols[:31], fetch, lambda s: None)
        self.assertEqual(calls, [("1h", 31), ("4h", 31), ("1d", 31), ("7d", 31)])  # the phone snapshot: one call per window

    def test_a_failed_batch_only_costs_its_own_coins(self):
        symbols = [f"C{i}USDT" for i in range(150)]

        def fetch(batch, window):
            if "C0USDT" in batch:
                raise ra.FetchError("bad symbol")
            return {s: 2.0 for s in batch}
        with self.assertLogs("rsi_alert", "WARNING") as logs:
            out = ra.snapshot_changes(symbols, fetch, lambda s: None)
        self.assertEqual(sorted(out["1h"]), sorted(symbols[100:]))
        self.assertIn("for 100 coins", logs.output[0])

        def always_down(batch, window):
            raise ra.FetchError("down")
        with self.assertLogs("rsi_alert", "WARNING"):
            self.assertEqual(ra.snapshot_changes(symbols[:50], always_down, lambda s: None), {})  # candles for all


class SnapshotTests(unittest.TestCase):
    def settings(self, *symbols, ema=200):
        watches = tuple(watch(symbol=s) for s in (symbols or ("BTCUSDT", "ETHUSDT")))
        return ra.Settings(watches=watches, use_closed_candle=False, repeat_alerts=True, notify_bark=True,
                           notify_ntfy=False, notify_telegram=False, notify_macos=False, trend_ema=ema)

    def now(self):
        from datetime import datetime
        return datetime(2026, 12, 20, 15, 42)

    def test_rsi_and_trend_on_30m_1h_4h_match_the_indicators(self):
        series = {"30m": _walk(1, 400), "1h": _walk(3, 400), "4h": _walk(4, 400)}
        seen, ticker = [], []

        def fetch(w, _closed):
            seen.append((w.symbol, w.interval))
            return series[w.interval]

        def changes(symbols, window):
            ticker.append((tuple(symbols), window))
            return {"BTCUSDT": {"1h": 0.5, "4h": -1.25, "1d": 3.0, "7d": -12.0}[window]}
        s = self.settings("BTCUSDT", "ETHUSDT", "BTCUSDT")   # duplicate symbol is checked once
        rows, checked, failed = ra.collect_snapshot(s, fetch, NO_SLEEP, changes)
        self.assertEqual((checked, failed), (2, 0))
        self.assertEqual(seen, [("BTCUSDT", iv) for iv in ("30m", "1h", "4h")]
                         + [("ETHUSDT", iv) for iv in ("30m", "1h", "4h")])
        self.assertEqual(ticker, [(("BTCUSDT", "ETHUSDT"), w) for w in ("1h", "4h", "1d", "7d")])  # 4 calls total
        btc = rows[0]
        for (iv, rsi, trend), want in zip(btc.frames, ("30m", "1h", "4h")):
            self.assertEqual(iv, want)
            self.assertAlmostEqual(rsi, ra.wilder_rsi(series[want], 14))
            self.assertEqual(trend, ra.trend_from_closes(series[want], 200))
        self.assertEqual(btc.price, series["1h"][-1])
        self.assertAlmostEqual(btc.sort_rsi, ra.wilder_rsi(series["1h"], 14))
        self.assertEqual(btc.changes, (("1h", 0.5), ("4h", -1.25), ("1d", 3.0), ("7d", -12.0)))
        # ETH is missing from the ticker answer: its changes come from its 1h candles
        eth = rows[1]
        self.assertAlmostEqual(dict(eth.changes)["4h"], (series["1h"][-1] / series["1h"][-5] - 1) * 100)
        self.assertAlmostEqual(dict(eth.changes)["7d"], (series["1h"][-1] / series["1h"][-169] - 1) * 100)

    def test_candle_change_fallback(self):
        hourly = [100.0] * 200 + [80.0] + [90.0] * 23 + [100.0]
        self.assertAlmostEqual(ra.change_minutes(hourly, "1h", 60), 100 / 90 * 100 - 100)
        self.assertAlmostEqual(ra.change_minutes(hourly, "1h", 1440), 25.0)
        self.assertIsNone(ra.change_minutes(hourly, "4h", 60))       # window shorter than a candle
        self.assertIsNone(ra.change_minutes(hourly[:10], "1h", 1440))  # too little history
        self.assertIsNone(ra.change_minutes(hourly, "1w", 10080))

    def test_rolling_ticker_parsing(self):
        raw = json.dumps([{"symbol": "BTCUSDT", "openPrice": "100.0", "lastPrice": "103.0"},
                          {"symbol": "ZERO", "openPrice": "0", "lastPrice": "1"}]).encode()
        self.assertEqual(set(ra.parse_rolling_changes(raw)), {"BTCUSDT"})
        self.assertAlmostEqual(ra.parse_rolling_changes(raw)["BTCUSDT"], 3.0)
        for bad in (b'{"code":-1121,"msg":"Invalid symbol."}', b"nope", b'[{"symbol": "X"}]'):
            with self.assertRaises(ra.FetchError):
                ra.parse_rolling_changes(bad)

    def test_rolling_ticker_request(self):
        urls = []

        def fake(req, sleep=None):
            urls.append(req.full_url)
            return b'[{"symbol": "BTCUSDT", "openPrice": "50", "lastPrice": "51"}]'
        with mock.patch.object(ra, "http_request", fake):
            self.assertAlmostEqual(ra.fetch_rolling_changes(["BTCUSDT", "ETHUSDT"], "7d")["BTCUSDT"], 2.0)
        self.assertEqual(urls, ["https://api.binance.com/api/v3/ticker?symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D"
                                "&windowSize=7d&type=MINI"])

    def test_intervals_follow_the_settings_without_duplicates(self):
        s = self.settings()
        self.assertEqual(ra.snapshot_intervals(watch(interval="4h"), s), ["30m", "4h"])
        self.assertEqual(ra.snapshot_intervals(watch(interval="15m"), s), ["15m", "30m", "4h"])
        s = dataclasses.replace(s, leading_rsi_interval="5m", trend_interval="1d")
        self.assertEqual(ra.snapshot_intervals(watch(), s), ["5m", "1h", "1d"])

    def test_coin_override_period_is_used(self):
        s = dataclasses.replace(self.settings(), watches=(watch(symbol="SOLUSDT", period=18),))
        rows, _, _ = ra.collect_snapshot(s, lambda *_: _walk(5, 400), NO_SLEEP, _no_changes)
        self.assertAlmostEqual(rows[0].frames[1][1], ra.wilder_rsi(_walk(5, 400), 18))

    def test_failed_interval_shows_na_and_all_failed_counts_as_failed(self):
        def fetch(w, _closed):
            if w.symbol == "ETHUSDT" or w.interval == "4h":
                raise ra.FetchError("down")
            return SNAP_UP
        rows, checked, failed = ra.collect_snapshot(self.settings(), fetch, NO_SLEEP, _no_changes)
        self.assertEqual((checked, failed, len(rows)), (2, 1, 1))
        self.assertEqual(rows[0].frames[2], ("4h", None, None))
        body = ra.build_snapshot_message(rows, checked, failed, None, self.now())[1]
        self.assertIn("30m 100.00\U0001F4C8 │ 1h 100.00\U0001F4C8 │ 4h n/a❔", body)
        self.assertIn("❔ 1 coin(s) could not be checked", body)

    def test_own_interval_failure_keeps_the_coin_without_price(self):
        def fetch(w, _closed):
            if w.interval == "1h":
                raise ra.FetchError("down")
            return SNAP_UP
        rows, _, failed = ra.collect_snapshot(self.settings("BTCUSDT"), fetch, NO_SLEEP, _no_changes)
        self.assertEqual(failed, 0)
        self.assertEqual((rows[0].price, rows[0].sort_rsi), (None, None))
        self.assertEqual(rows[0].changes, (("1h", None), ("4h", None), ("1d", None), ("7d", None)))
        lines = ra.build_snapshot_message(rows, 1, 0)[1].split("\n\n")[0].splitlines()
        self.assertEqual(lines[0], "BTCUSDT")
        self.assertEqual(lines[2], "1h n/a │ 4h n/a │ 1d n/a │ 7d n/a")

    def test_message_layout(self):
        R = ra.SnapshotRow
        frames = lambda a, b, c: (("30m", a, ra.UPTREND), ("1h", b, ra.DOWNTREND), ("4h", c, None))
        changes = (("1h", 0.42), ("4h", -1.25), ("1d", 12.4), ("7d", None))
        rows = [R("ETHUSDT", 1565.74, frames(50.0, 45.02, 38.9), changes, sort_rsi=45.02),
                R("NEWUSDT", None, frames(None, None, 50.0), changes),
                R("BTCUSDT", 87650.123, frames(30.0, 28.4, 41.2), changes, sort_rsi=28.4)]
        fg = ra.FearGreed(25, "Fear", 30, 40)
        title, body, short = ra.build_snapshot_message(rows, 3, 0, fg, self.now())
        self.assertEqual(title, "\U0001F4CA Spot snapshot · 3 coins")
        self.assertEqual(body.split("\n\n"), [
            "\U0001F61F Market is in Fear (25)",
            "BTCUSDT - $87,650.12\n"
            "30m 30.00\U0001F4C8 │ 1h 28.40\U0001F4C9 │ 4h 41.20❔\n"
            "1h +0.4% │ 4h -1.2% │ 1d +12% │ 7d n/a",
            "ETHUSDT - $1,565.74\n"
            "30m 50.00\U0001F4C8 │ 1h 45.02\U0001F4C9 │ 4h 38.90❔\n"
            "1h +0.4% │ 4h -1.2% │ 1d +12% │ 7d n/a",
            "NEWUSDT\n"
            "30m n/a\U0001F4C8 │ 1h n/a\U0001F4C9 │ 4h 50.00❔\n"
            "1h +0.4% │ 4h -1.2% │ 1d +12% │ 7d n/a",
            "\U0001F552 3:42 PM"])
        self.assertEqual(short, "BTCUSDT 28.4, ETHUSDT 45.0, NEWUSDT n/a")
        # no Fear & Greed: no header block at all
        self.assertTrue(ra.build_snapshot_message(rows, 3, 0, None, self.now())[1].startswith("BTCUSDT - "))

    def test_every_line_fits_a_phone(self):
        R = ra.SnapshotRow
        real = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "SUIUSDT", "ADAUSDT", "LINKUSDT", "BNBUSDT", "XRPUSDT",
                "TRXUSDT", "HYPEUSDT", "XLMUSDT", "LTCUSDT", "AVAXUSDT", "HBARUSDT", "TAOUSDT", "ENAUSDT",
                "ONDOUSDT", "ICPUSDT", "WLDUSDT", "ARBUSDT", "POLUSDT", "RENDERUSDT", "INJUSDT", "VETUSDT",
                "SKYUSDT", "JSTUSDT", "DEXEUSDT", "DOTUSDT", "NEARUSDT", "ZECUSDT", "QNTUSDT"]
        worst = (("30m", 100.0, None), ("1h", 100.0, None), ("4h", 100.0, None))
        changes = (("1h", -9.99), ("4h", -9.99), ("1d", -999.0), ("7d", 1234.0))
        rows = [R(sym, 123456.78, worst, changes, sort_rsi=1.0) for sym in real]
        title, body, _ = ra.build_snapshot_message(rows, len(real), 0, ra.FearGreed(13, "Extreme Fear", 1, 1))
        for line in body.splitlines():
            self.assertLessEqual(len(line), 45, line)
        # too long for one Bark push: split between coins, never inside one
        chunks = ra._chunk_blocks(body, ra.BARK_MAX_CHARS)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), ra.BARK_MAX_CHARS)
            for block in chunk.split("\n\n"):
                self.assertTrue(block.startswith(("\U0001F631", "\U0001F552")) or block.split(" - ")[0] in real, block)
        self.assertEqual("\n\n".join(chunks), body)

    def test_send_snapshot(self):
        n = FakeNotifier()
        fg = lambda: ra.FearGreed(72, "Greed", 70, 60)
        self.assertTrue(ra.send_snapshot(self.settings(), n, self.now(), lambda *_: SNAP_UP, NO_SLEEP,
                                         _no_changes, fg))
        self.assertEqual(n.groups, ["rsi-snapshot"])
        self.assertIn("2 coins", n.sent[0][0])
        self.assertTrue(n.sent[0][1].startswith("\U0001F642 Market is in Greed (72)"))

    def test_send_snapshot_failures(self):
        def broken(*_):
            raise ra.FetchError("down")
        n = FakeNotifier()   # every coin failed and no Fear & Greed: still answers the phone, reports failure
        self.assertFalse(ra.send_snapshot(self.settings(), n, self.now(), broken, NO_SLEEP, broken, broken))
        self.assertTrue(n.sent[0][1].startswith("No coin could be checked"))
        self.assertFalse(ra.send_snapshot(self.settings(), FakeNotifier(fail=True), self.now(),
                                          lambda *_: SNAP_UP, NO_SLEEP, _no_changes, broken))


def _ntfy_line(msg_id, sent, text="notify", event="message"):
    return (json.dumps({"id": msg_id, "time": sent, "event": event, "topic": "t", "message": text}) + "\n").encode()


class _Stop(Exception):
    pass


class TriggerTests(unittest.TestCase):
    def test_topic_validation(self):
        topic = "rsi-0123456789abcdef"
        self.assertEqual(ra.trigger_topic({"NTFY_TRIGGER_TOPIC": topic}), ("https://ntfy.sh", topic))
        self.assertEqual(ra.trigger_topic({"NTFY_TRIGGER_TOPIC": topic, "NTFY_SERVER": "https://n.example/"}),
                         ("https://n.example", topic))
        for env in ({}, {"NTFY_TRIGGER_TOPIC": "bad/topic"},
                    {"NTFY_TRIGGER_TOPIC": topic, "NTFY_TOPIC": topic},
                    {"NTFY_TRIGGER_TOPIC": topic, "NTFY_SERVER": "http://ntfy.sh"}):
            with self.assertRaises(ra.ConfigError, msg=env):
                ra.trigger_topic(env)

    def test_parse_line_and_command(self):
        msg = ra.parse_trigger_line(_ntfy_line("abc", 1700000000, " Notify \n"))
        self.assertEqual(msg, ra.TriggerMsg("abc", 1700000000.0, " Notify \n"))
        self.assertEqual(ra.trigger_command(msg.text), "snapshot")
        self.assertIsNone(ra.trigger_command("hello"))
        for line in (_ntfy_line("a", 1, event="open"), _ntfy_line("a", 1, event="keepalive"),
                     b"not json\n", b"[]\n", b'{"event": "message", "id": 5, "time": 1}\n',
                     b'{"event": "message", "id": "x", "time": true}\n'):
            self.assertIsNone(ra.parse_trigger_line(line), line)

    def run_listen(self, streams, start=1000.0):
        """streams: per connection, a list of lines, or an exception to raise. Clock advances 1 s per line."""
        clock = [start]
        urls, sleeps, actions = [], [], []
        pending = list(streams)

        def open_stream(url):
            urls.append(url)
            if not pending:
                raise _Stop()
            item = pending.pop(0)
            if isinstance(item, Exception):
                raise item

            def gen():
                for line in item:
                    clock[0] += 1
                    yield line
            return gen()

        def sleep(seconds):
            sleeps.append(seconds)

        with self.assertRaises(_Stop), self.assertLogs("rsi_alert", "INFO"):
            ra.listen("https://ntfy.sh", "topic", actions.append, open_stream, sleep, lambda: clock[0])
        return urls, sleeps, actions

    def test_notify_runs_once_other_words_and_keepalives_do_not(self):
        urls, _, actions = self.run_listen([[
            _ntfy_line("o", 1000, event="open"), _ntfy_line("k", 1001, event="keepalive"),
            _ntfy_line("m1", 1001, "hello"), _ntfy_line("m2", 1002, "NOTIFY")]])
        self.assertEqual(actions, ["snapshot"])
        self.assertEqual(urls[0], "https://ntfy.sh/topic/json?since=1000")   # only new messages
        self.assertEqual(urls[1], "https://ntfy.sh/topic/json?since=m2")     # resumes after the last one

    def test_stale_and_too_frequent_requests_are_ignored(self):
        _, _, actions = self.run_listen([[
            _ntfy_line("old", 1000 - 500),            # sent while the Mac slept
            _ntfy_line("a", 1002), _ntfy_line("b", 1003),   # second one within 30 s
        ]])
        self.assertEqual(actions, ["snapshot"])
        _, _, actions = self.run_listen([[_ntfy_line("a", 1001)], [_ntfy_line("b", 1060)]], start=1000.0)
        self.assertEqual(actions, ["snapshot"])   # b comes 1 s after a (also across a reconnect): ignored
        keepalives = [_ntfy_line("k", 0, event="keepalive")] * 40   # 40 s pass
        _, _, actions = self.run_listen([[_ntfy_line("a", 1001), _ntfy_line("b", 1002)] + keepalives
                                         + [_ntfy_line("c", 1043)]])
        self.assertEqual(actions, ["snapshot", "snapshot"])   # a and c; b was inside the 30 s gap

    def test_failed_action_does_not_stop_the_listener(self):
        calls = []

        def boom(action):
            calls.append(action)
            raise RuntimeError("bark down")
        clock = [1000.0]
        lines = [_ntfy_line("a", 1000), _ntfy_line("k", 0, event="keepalive")]
        pending = [lines]

        def open_stream(url):
            if not pending:
                raise _Stop()
            return iter(pending.pop(0))
        with self.assertRaises(_Stop), self.assertLogs("rsi_alert", "INFO") as logs:
            ra.listen("https://ntfy.sh", "topic", boom, open_stream, lambda s: None, lambda: clock[0])
        self.assertEqual(calls, ["snapshot"])
        self.assertTrue(any("failed" in line for line in logs.output))

    def test_reconnect_backoff_grows_and_resets_and_hides_the_topic(self):
        err = OSError("timed out for topic")
        _, sleeps, _ = self.run_listen([err, err, err, err, err, [_ntfy_line("o", 0, event="open")], err])
        self.assertEqual(sleeps, [5, 10, 20, 40, 60, 5, 10])
        with self.assertRaises(_Stop), self.assertLogs("rsi_alert", "INFO") as logs:
            pending = [err]

            def open_stream(url):
                if not pending:
                    raise _Stop()
                raise pending.pop()
            ra.listen("https://ntfy.sh", "topic", lambda a: None, open_stream, lambda s: None, lambda: 1.0)
        self.assertTrue(any("timed out for ***" in line for line in logs.output))


    def test_code_change_restarts_before_handling_the_line(self):
        restarts, actions = [], []
        flags = iter([False, False, True])   # changes before the 3rd line
        lines = [_ntfy_line("o", 1000, event="open"), _ntfy_line("m1", 1000), _ntfy_line("m2", 1001)]
        ra.listen("https://ntfy.sh", "topic", actions.append, lambda url: iter(lines), lambda s: None,
                  lambda: 1001.0, since="start", code_changed=lambda: next(flags), restart=restarts.append)
        self.assertEqual(actions, ["snapshot"])   # m1 only: m2 is left for the restarted listener
        self.assertEqual(restarts, ["m1"])        # which resumes after m1, so it gets m2

    def test_code_change_is_also_checked_between_reconnects(self):
        restarts, urls = [], []

        def open_stream(url):
            urls.append(url)
            raise OSError("down")
        with self.assertLogs("rsi_alert", "INFO"):
            ra.listen("https://ntfy.sh", "topic", lambda a: None, open_stream, lambda s: None, lambda: 1.0,
                      since="m9", code_changed=lambda: True, restart=restarts.append)
        self.assertEqual((urls, restarts), (["https://ntfy.sh/topic/json?since=m9"], ["m9"]))

    def test_code_watcher(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rsi_alert.py"
            path.write_text("x = 1\n")
            w = ra.CodeWatcher(path)
            self.assertFalse(w.changed())
            path.write_text("x = 22\n")
            self.assertTrue(w.changed())
            self.assertFalse(w.changed())   # once per change
            path.write_text("def broken(:\n")
            with self.assertLogs("rsi_alert", "ERROR"):
                self.assertFalse(w.changed())   # half-saved or broken file: keep the running code
            path.unlink()
            self.assertFalse(w.changed())

    def test_failure_message_and_secrets(self):
        from datetime import datetime
        title, body, short = ra.build_trigger_error_message("snapshot", "x" * 500, datetime(2026, 12, 22, 2, 43))
        self.assertEqual(title, "\u26A0\uFE0F Spot snapshot failed")
        self.assertIn("x" * 299 + "\u2026", body)
        self.assertTrue(body.endswith("\U0001F552 2:43 AM"))
        sent = []

        class N:
            def send(self, title, body, short=None, group=None):
                sent.append(body)
        env = {"BARK_KEY": "abcdefKEY123", "NTFY_TRIGGER_TOPIC": "rsi-secret-topic"}
        with mock.patch.object(ra, "_failure_notifier", lambda e: N()), self.assertLogs("rsi_alert", "INFO"):
            ra.report_trigger_failure("snapshot", RuntimeError("bad abcdefKEY123 rsi-secret-topic"), env)
        self.assertIn("RuntimeError: bad *** ***", sent[0])
        with mock.patch.object(ra, "_failure_notifier", lambda e: None), self.assertLogs("rsi_alert", "ERROR"):
            ra.report_trigger_failure("snapshot", RuntimeError("x"), env)   # no notifier: logged only

    def test_failure_falls_back_to_plain_bark(self):
        with mock.patch.object(ra, "load_settings", side_effect=ra.ConfigError("bad")):
            n = ra._failure_notifier({"BARK_KEY": "https://api.day.app/abcdefKEY123/"})
            self.assertEqual((n.bark, n.bark_key, n.macos), (True, "abcdefKEY123", False))
            self.assertIsNone(ra._failure_notifier({}))


def _pair(symbol, base, quote="USDT", status="TRADING", groups=("SPOT",)):
    return {"symbol": symbol, "baseAsset": base, "quoteAsset": quote, "status": status,
            "isSpotTradingAllowed": True, "permissions": [], "permissionSets": [list(groups)]}


TOP_INFO = {"symbols": [
    _pair("BTCUSDT", "BTC"), _pair("ETHUSDT", "ETH"), _pair("SOLUSDT", "SOL"),
    _pair("BNBUSDT", "BNB", groups=("SPOT", "TRD_GRP_015")),       # ends in B but crypto
    _pair("NVDABUSDT", "NVDAB", groups=("SPOT", "TRD_GRP_261")),   # tokenized stock
    _pair("USDCUSDT", "USDC"), _pair("RLUSDUSDT", "RLUSD"), _pair("UUSDT", "U"),   # stablecoins
    _pair("PAXGUSDT", "PAXG"), _pair("WBTCUSDT", "WBTC"),         # gold, wrapped
    _pair("OLDUSDT", "OLD", status="BREAK"),                       # delisted
    _pair("SOLUSDC", "SOL", quote="USDC"), _pair("ETHBTC", "ETH", quote="BTC"),   # other quotes
    _pair("\u5e01\u5b89USDT", "\u5e01\u5b89"),                          # not A-Z0-9
    _pair("ZEROUSDT", "ZERO"), _pair("DOGEUSDT", "DOGE"),
]}
TOP_TICKERS = [{"symbol": sym, "quoteVolume": vol} for sym, vol in (
    ("USDCUSDT", "9e9"), ("BTCUSDT", "5e9"), ("ETHUSDT", "3e9"), ("NVDABUSDT", "2e9"), ("RLUSDUSDT", "1e9"),
    ("UUSDT", "1e9"), ("PAXGUSDT", "1e9"), ("WBTCUSDT", "1e9"), ("OLDUSDT", "1e9"), ("SOLUSDC", "1e9"),
    ("ETHBTC", "1e9"), ("\u5e01\u5b89USDT", "1e9"), ("SOLUSDT", "8e8"), ("BNBUSDT", "9e8"), ("ZEROUSDT", "0"),
    ("DOGEUSDT", "bad"))]


class TopCoinsTests(unittest.TestCase):
    def settings(self, *symbols, total=5, exclude=(), overrides=()):
        template = watch(symbol="TOPCOIN", low=20, high=30)
        return ra.Settings(watches=tuple(watch(symbol=x, low=20, high=30) for x in symbols), use_closed_candle=False,
                           repeat_alerts=True, notify_bark=True, notify_ntfy=False, notify_telegram=False,
                           notify_macos=False, top_coins_enabled=True, top_coins_total=total,
                           top_coins_exclude=frozenset(exclude), top_coin_template=template,
                           top_coin_overrides=tuple(overrides))

    def test_ranking_keeps_only_crypto_usdt_pairs_by_volume(self):
        self.assertEqual(ra.parse_top_coins(TOP_INFO, TOP_TICKERS), ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"])
        for info, tickers in (([], TOP_TICKERS), ({"symbols": None}, TOP_TICKERS), (TOP_INFO, {}),
                              ({"symbols": []}, TOP_TICKERS)):
            with self.assertRaises(ra.FetchError):
                ra.parse_top_coins(info, tickers)

    def test_fetch_asks_for_gzip_and_falls_back_to_the_mirror(self):
        import gzip
        seen = []

        def fake(req, sleep=None):
            seen.append((req.full_url.split("?")[0], req.get_header("Accept-encoding")))
            if "api.binance.com" in req.full_url:
                raise ra.FetchError("HTTP 451")
            body = TOP_INFO if "exchangeInfo" in req.full_url else TOP_TICKERS
            return gzip.compress(json.dumps(body).encode())
        with mock.patch.object(ra, "http_request", fake), mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}):
            self.assertEqual(ra.fetch_top_coins()[:2], ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(seen[0], ("https://api.binance.com/api/v3/exchangeInfo", "gzip"))
        self.assertEqual(seen[1][0], "https://data-api.binance.vision/api/v3/exchangeInfo")
        with mock.patch.object(ra, "http_request", lambda req, sleep=None: b"\x1f\x8bnot gzip"):
            with self.assertRaises(ra.FetchError) as cm:
                ra.fetch_top_coins()
        self.assertIn("bad response", str(cm.exception))

    def test_cached_list_is_used_for_an_hour_and_when_binance_fails(self):
        calls = []

        def fetch():
            calls.append(1)
            return ["NEWUSDT"]

        def broken():
            raise ra.FetchError("down")
        meta = {ra.TOP_COINS_KEY: {"symbols": ["OLDUSDT"], "fetched_at": 1000, "cap": ra.TOP_COINS_MAX}}
        self.assertEqual(ra.top_coin_symbols(meta, 1000 + 3599, fetch), (["OLDUSDT"], None, False))
        self.assertEqual(calls, [])
        self.assertEqual(ra.top_coin_symbols(meta, 1000 + 3600, fetch),
                         (["NEWUSDT"], {"symbols": ["NEWUSDT"], "fetched_at": 4600, "cap": ra.TOP_COINS_MAX}, False))
        # a list saved under another cap (before the cap went from 300 to 500) is re-fetched even while it is young
        for old in ({"symbols": ["OLDUSDT"], "fetched_at": 1000}, {"symbols": ["OLDUSDT"], "fetched_at": 1000, "cap": 300}):
            calls.clear()
            self.assertEqual(ra.top_coin_symbols({ra.TOP_COINS_KEY: old}, 1100, fetch)[0], ["NEWUSDT"])
            self.assertEqual(len(calls), 1)
        calls.clear()
        with self.assertLogs("rsi_alert", "WARNING"):
            self.assertEqual(ra.top_coin_symbols(meta, 9999, broken), (["OLDUSDT"], None, False))
        with self.assertLogs("rsi_alert", "ERROR"):
            self.assertEqual(ra.top_coin_symbols({}, 9999, broken), ([], None, True))
        for bad in ({"symbols": "x", "fetched_at": 1}, {"symbols": [1], "fetched_at": 1}, "junk"):
            self.assertEqual(ra.top_coin_symbols({ra.TOP_COINS_KEY: bad}, 2, fetch)[0], ["NEWUSDT"])

    def test_configured_coins_first_then_most_traded_up_to_the_total(self):
        sol = ra.Watch(symbol="SOLUSDT", market="spot", interval="4h", low=10, high=20)
        s = self.settings("ETHUSDT", "XRPUSDT", total=5, exclude=["DOGEUSDT"], overrides=[sol])
        with self.assertLogs("rsi_alert", "INFO"):
            e = ra.expand_watches(s, ["BTCUSDT", "ETHUSDT", "DOGEUSDT", "SOLUSDT", "BNBUSDT", "ADAUSDT"])
        self.assertEqual([w.symbol for w in e.watches], ["ETHUSDT", "XRPUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT"])
        self.assertEqual(e.watches[3], sol)                                   # its coin_overrides entry
        self.assertEqual((e.watches[2].interval, e.watches[2].low), ("1h", 20))  # rsi defaults
        with self.assertLogs("rsi_alert", "INFO"):
            self.assertEqual(len(ra.expand_watches(self.settings("A1", "A2", total=2), ["BTCUSDT"]).watches), 2)
        off = dataclasses.replace(s, top_coins_enabled=False)
        self.assertIs(ra.expand_watches(off, ["BTCUSDT"]), off)

    def test_with_top_coins_stores_the_ranking(self):
        meta = {}
        with self.assertLogs("rsi_alert", "INFO"):
            s, failed = ra.with_top_coins(self.settings("ETHUSDT"), meta, 50.0, lambda: ["BTCUSDT"])
        self.assertEqual(([w.symbol for w in s.watches], failed), (["ETHUSDT", "BTCUSDT"], 0))
        self.assertEqual(meta, {ra.TOP_COINS_KEY: {"symbols": ["BTCUSDT"], "fetched_at": 50, "cap": ra.TOP_COINS_MAX}})
        off = dataclasses.replace(self.settings("ETHUSDT"), top_coins_enabled=False)
        self.assertEqual(ra.with_top_coins(off, meta, 50.0, lambda: 1 / 0), (off, 0))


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


def _walk(seed, n=300, drift=0.0):
    import random
    rnd = random.Random(seed)
    closes = [100.0]
    for _ in range(n - 1):
        closes.append(closes[-1] * (1 + drift + rnd.gauss(0, 0.01)))
    return closes


WALK = _walk(3)                        # a 1h series whose RSI is somewhere in the middle
WALK_RSI = ra.wilder_rsi(WALK, 14)


def _with_7d_gain(closes, pct):
    """Same 1h series, but the close 7 days (168 candles) back makes the 7-day change exactly `pct`."""
    out = list(closes)
    out[-169] = out[-1] / (1 + pct / 100)
    return out


LEVEL_WALK = _with_7d_gain(WALK, 20.0)  # 1h series for the level alert: 7-day change +20 %
LEVEL_RSI = ra.wilder_rsi(LEVEL_WALK, 14)
LEAD_UP = RISING                         # leading (30m) series with RSI 100: always above the 1h RSI
UP_4H = [float(i) for i in range(300)]          # price above EMA 200 -> uptrend
DOWN_4H = [float(300 - i) for i in range(300)]  # price below EMA 200 -> downtrend


class LevelAlertTests(unittest.TestCase):
    """RSI level alert: RSI within level +/- tolerance AND uptrend on trend_interval AND leading (30m) RSI
    above the RSI AND 7-day gain above rsi_level_min_gain_7d."""

    def settings(self, *watches, repeat=True, level=None, tol=0.5, enabled=True, min_gain=10.0, lead="30m"):
        return ra.Settings(watches=watches, use_closed_candle=False, repeat_alerts=repeat, notify_bark=True,
                           notify_ntfy=False, notify_telegram=False, notify_macos=False, level_enabled=enabled,
                           rsi_level=LEVEL_RSI if level is None else level, rsi_level_tolerance=tol,
                           rsi_level_min_gain_7d=min_gain, leading_rsi_interval=lead)

    @staticmethod
    def fetcher(trend=UP_4H, rsi_closes=LEVEL_WALK, trend_calls=None, lead=LEAD_UP, lead_calls=None):
        def fetch(w, _closed):
            if w.interval == "4h":  # trend_interval
                if trend_calls is not None:
                    trend_calls.append(w.symbol)
                if isinstance(trend, Exception):
                    raise trend
                return trend
            if w.interval != "1h":  # leading RSI interval
                if lead_calls is not None:
                    lead_calls.append((w.symbol, w.interval))
                if isinstance(lead, Exception):
                    raise lead
                return lead
            return rsi_closes
        return fetch

    @staticmethod
    def kinds(notifier):
        return ["level" if t.startswith("\U0001F3AF") else "range" for t, _ in notifier.sent]

    def test_uptrend_at_level_sends_a_second_separate_push(self):
        w = watch(low=0, high=100)  # the range alert fires too
        n = FakeNotifier()
        state, fails = ra.run_check(self.settings(w), n, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(fails, 0)
        self.assertEqual(self.kinds(n), ["range", "level"])
        self.assertEqual(n.groups, ["rsi-range", "rsi-level"])
        title, body = n.sent[1]
        self.assertIn("Uptrend", title)
        self.assertIn("1 coin", title)
        self.assertIn("BTCUSDT", body)
        self.assertIn(f"RSI {LEVEL_RSI:.2f} \u2502 30m 100.00", body)
        self.assertIn("4h \U0001F4C8 \u2502 7d +20.0%", body)
        self.assertTrue(state[ra.level_state_key(w, self.settings(w))]["inside"])

    def assert_level_skipped(self, settings=None, **fetch_kw):
        w = watch(low=0, high=10)  # range never matches, so only the level alert is in play
        s = settings(w) if settings else self.settings(w)
        n = FakeNotifier()
        state, fails = ra.run_check(s, n, {}, fetch=self.fetcher(**fetch_kw), sleep=NO_SLEEP)
        self.assertEqual((fails, n.sent), (0, []))
        self.assertFalse(state[ra.level_state_key(w, s)]["inside"])

    def test_7d_gain_must_be_above_the_minimum(self):
        exact = ra.change_pct(LEVEL_WALK, "1h", 7)  # about +20 %
        self.assert_level_skipped(settings=lambda w: self.settings(w, min_gain=exact))  # equal is not above
        self.assert_level_skipped(rsi_closes=_with_7d_gain(WALK, 9.9))
        self.assert_level_skipped(settings=lambda w: self.settings(w, min_gain=20.5))  # +20 % < 20.5 %
        self.assert_level_skipped(rsi_closes=LEVEL_WALK[-150:])  # too little history for 7 days

    def test_leading_rsi_must_be_above_the_rsi(self):
        self.assert_level_skipped(lead=LEVEL_WALK)  # same series: equal RSI is not above
        self.assert_level_skipped(lead=FALLING)     # RSI 0
        self.assert_level_skipped(lead=ra.FetchError("down"))  # unknown: skipped, not a failure

    def test_leading_rsi_uses_the_configured_interval_and_is_fetched_once(self):
        w = watch(low=0, high=100)  # range and level both alert
        calls = []
        n = FakeNotifier()
        ra.run_check(self.settings(w, lead="15m"), n, {}, fetch=self.fetcher(lead_calls=calls), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range", "level"])
        self.assertEqual(calls, [("BTCUSDT", "15m")])
        self.assertTrue(all("\u2502 15m 100.00" in body for _, body in n.sent))
        self.assertIn("15m above RSI", n.sent[1][1])

    def test_failed_checks_stop_before_the_next_fetch(self):
        calls, trend_calls = [], []
        self.assert_level_skipped(rsi_closes=_with_7d_gain(WALK, 5.0), lead_calls=calls, trend_calls=trend_calls)
        self.assertEqual((calls, trend_calls), ([], []))  # 7d failed: no 30m or 4h fetch
        self.assert_level_skipped(lead=FALLING, lead_calls=calls, trend_calls=trend_calls)
        self.assertEqual((len(calls), trend_calls), (1, []))  # 30m failed: no 4h fetch

    def test_downtrend_is_ignored(self):
        w = watch(low=0, high=100)
        n = FakeNotifier()
        state, fails = ra.run_check(self.settings(w), n, {}, fetch=self.fetcher(trend=DOWN_4H), sleep=NO_SLEEP)
        self.assertEqual((fails, self.kinds(n)), (0, ["range"]))
        self.assertFalse(state[ra.level_state_key(w, self.settings(w))]["inside"])

    def test_unknown_trend_is_skipped_without_counting_a_failure(self):
        w = watch(low=0, high=100)
        n = FakeNotifier()
        _, fails = ra.run_check(self.settings(w), n, {}, fetch=self.fetcher(trend=ra.FetchError("down")),
                                sleep=NO_SLEEP)
        self.assertEqual((fails, self.kinds(n)), (0, ["range"]))
        self.assertIn("❔", n.sent[0][1])  # the range alert still goes out with the unknown-trend icon

    def test_rsi_outside_the_band_sends_no_level_push(self):
        w = watch(low=0, high=100)
        n = FakeNotifier()
        ra.run_check(self.settings(w, level=LEVEL_RSI + 5), n, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range"])

    def test_band_edges_are_inclusive(self):
        s = self.settings(level=30, tol=0.5)
        self.assertTrue(ra.at_level(30.0, s))
        self.assertTrue(ra.at_level(29.5, s))
        self.assertTrue(ra.at_level(30.5, s))
        self.assertFalse(ra.at_level(29.49, s))
        self.assertFalse(ra.at_level(30.51, s))

    def test_disabled_sends_nothing_extra_and_saves_no_level_state(self):
        w = watch(low=0, high=100)
        n = FakeNotifier()
        state, _ = ra.run_check(self.settings(w, enabled=False), n, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range"])
        self.assertEqual(list(state), [w.key])

    def test_level_alert_alone_when_range_does_not_match(self):
        w = watch(low=0, high=10)  # LEVEL_WALK is not this low
        n = FakeNotifier()
        ra.run_check(self.settings(w), n, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["level"])

    def test_repeats_three_runs_then_stops(self):
        w = watch(low=0, high=100)
        n, state = FakeNotifier(), {}
        for _ in range(5):
            state, _ = ra.run_check(self.settings(w), n, state, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range", "level"] * 3)
        self.assertEqual(state[ra.level_state_key(w, self.settings(w))]["alerts"], 3)

    def test_once_mode_alerts_on_entry_and_rearms(self):
        w = watch(low=0, high=90)
        s = self.settings(w, repeat=False)
        n, state = FakeNotifier(), {}
        state, _ = ra.run_check(s, n, state, fetch=self.fetcher(), sleep=NO_SLEEP)
        state, _ = ra.run_check(s, n, state, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range", "level"])  # second run is quiet
        state, _ = ra.run_check(s, n, state, fetch=self.fetcher(rsi_closes=RISING), sleep=NO_SLEEP)  # RSI 100
        ra.run_check(s, n, state, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["range", "level"] * 2)  # re-armed after leaving

    def test_once_mode_alerts_when_trend_turns_up_while_at_level(self):
        w = watch(low=0, high=10)  # range never matches, so only the level alert is in play
        s = self.settings(w, repeat=False)
        n, state = FakeNotifier(), {}
        for _ in range(2):  # at the level but in a downtrend: nothing
            state, _ = ra.run_check(s, n, state, fetch=self.fetcher(trend=DOWN_4H), sleep=NO_SLEEP)
        self.assertEqual(n.sent, [])
        state, _ = ra.run_check(s, n, state, fetch=self.fetcher(trend=UP_4H), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["level"])
        ra.run_check(s, n, state, fetch=self.fetcher(trend=UP_4H), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["level"])  # still quiet

    def test_failed_level_notify_is_retried_next_run(self):
        w = watch(low=0, high=10)
        s = self.settings(w, repeat=False)
        state, fails = ra.run_check(s, FakeNotifier(fail=True), {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(fails, 1)
        self.assertFalse(state[ra.level_state_key(w, s)]["inside"])
        n = FakeNotifier()
        ra.run_check(s, n, state, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(self.kinds(n), ["level"])

    def test_trend_is_fetched_once_per_coin_even_when_both_alerts_hit(self):
        w = watch(low=0, high=100)
        calls = []
        ra.run_check(self.settings(w), FakeNotifier(), {}, fetch=self.fetcher(trend_calls=calls), sleep=NO_SLEEP)
        self.assertEqual(calls, ["BTCUSDT"])

    def test_trend_is_only_fetched_for_coins_that_need_it(self):
        far = watch(symbol="AAAUSDT", low=0, high=10)
        calls, lead_calls = [], []
        ra.run_check(self.settings(far, level=LEVEL_RSI + 20), FakeNotifier(), {},
                     fetch=self.fetcher(trend_calls=calls, lead_calls=lead_calls), sleep=NO_SLEEP)
        self.assertEqual((calls, lead_calls), ([], []))

    def test_dry_run_sends_nothing_and_does_not_crash(self):
        w = watch(low=0, high=100)
        state, fails = ra.run_check(self.settings(w), None, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(fails, 0)
        self.assertIn(ra.level_state_key(w, self.settings(w)), state)

    def test_fetch_failure_keeps_last_level_state(self):
        w = watch(low=0, high=100)
        s = self.settings(w)
        key = ra.level_state_key(w, s)
        prior = {key: {"inside": True}}

        def broken(*_):
            raise ra.FetchError("down")
        state, fails = ra.run_check(s, FakeNotifier(), prior, fetch=broken, sleep=NO_SLEEP)
        self.assertEqual((fails, state[key]), (1, {"inside": True}))

    def test_changing_the_level_starts_from_a_clean_state(self):
        w = watch()
        self.assertNotEqual(ra.level_state_key(w, self.settings(level=30)), ra.level_state_key(w, self.settings(level=31)))
        self.assertNotEqual(ra.level_state_key(w, self.settings(level=30, tol=0.5)),
                            ra.level_state_key(w, self.settings(level=30, tol=1)))

    def test_message_format(self):
        from datetime import datetime
        s = self.settings(level=30)
        ctx = ra.Context(trend=ra.UPTREND, trend_interval="4h", own_interval="1h", own_trend=ra.DOWNTREND,
                         leading_interval="30m", leading_rsi=31.0, change_7d_pct=12.4)
        hits = [(watch(symbol="BTCUSDT"), 29.87, 45547.82, ctx),
                (watch(symbol="POLUSDT"), 29.5, 0.05966, ctx),
                (watch(symbol="ETHUSDT", interval="4h"), 30.4, 1495.88, ctx)]
        title, body, short = ra.build_level_message(hits, s, now=datetime(2026, 12, 19, 14, 36))
        self.assertIn("RSI 30", title)
        self.assertIn("3 coins", title)
        self.assertIn("Uptrend", title)
        self.assertEqual(body.count("RSI 30 ±0.5"), 2)  # one header per (market, interval) group
        self.assertIn("\U0001F4C8 4h uptrend · 30m above RSI · 7d > +10%", body)
        self.assertIn("$45,547.82", body)
        self.assertIn("$0.05966", body)
        self.assertIn("2:36 PM", body)
        self.assertLess(body.index("POLUSDT"), body.index("BTCUSDT"))  # lowest RSI first
        self.assertTrue(all(len(line) <= 45 for line in body.splitlines()))  # fits a phone
        self.assertNotIn("\U0001F4C9 BTCUSDT", body)  # the coin icon is never a downtrend
        self.assertIn("RSI 29.87 \u2502 30m 31.00", body)
        self.assertIn("1h \U0001F4C9 \u2502 4h \U0001F4C8 \u2502 7d +12.4%", body)  # 1h trend shown only
        self.assertEqual(short, "POLUSDT 29.5, BTCUSDT 29.9, ETHUSDT 30.4")
        t, _, _ = ra.build_level_message(hits[:1], s)
        self.assertIn("1 coin", t)
        self.assertNotIn("1 coins", t)


class MainFlowTests(unittest.TestCase):
    """Whole main() as launchd runs it on the Mac: a real config.json and state.json in a temp dir, a fake
    Binance and a fake Bark server behind http_request. Run after run, state persists on disk."""

    def setUp(self):
        import importlib.util
        import logging
        import os
        import shutil
        import sys
        from unittest import mock

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        shutil.copy(Path(ra.__file__), self.tmp / "rsi_alert.py")
        # default args bind module paths at import time, so import a copy that lives in the temp dir
        spec = importlib.util.spec_from_file_location("rsi_alert_flow", self.tmp / "rsi_alert.py")
        self.mod = importlib.util.module_from_spec(spec)
        sys.modules["rsi_alert_flow"] = self.mod
        self.addCleanup(sys.modules.pop, "rsi_alert_flow", None)
        spec.loader.exec_module(self.mod)
        self.mod.REQUEST_GAP_S = 0

        before = list(self.mod.log.handlers)

        def drop_handlers():
            for h in list(self.mod.log.handlers):
                if h not in before:
                    h.close()
                    self.mod.log.removeHandler(h)
        self.addCleanup(drop_handlers)

        env = mock.patch.dict(os.environ, {"BARK_KEY": "abcdefgh12345678"})
        env.start()
        self.addCleanup(env.stop)

        self.pushes = []
        patcher = mock.patch.object(self.mod, "http_request", self.fake_http)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.config = {"market": "spot", "interval": "1h", "rsi_low": 0, "rsi_high": 100,
                       "coins": ["BTCUSDT", "ETHUSDT"],
                       "trend_interval": "4h", "trend_ema": 200,
                       "daily_trend_alert": True, "daily_trend_times": ["00:00", "12:00"],
                       "level_alert": True, "rsi_level": LEVEL_RSI, "rsi_level_tolerance": 0.5,
                       "alert_once_per_entry": False, "alerts_per_entry": 0,  # every run: these tests are
                       "use_closed_candle": False,                             # about the schedule
                       "notify": {"bark": True, "ntfy": False, "telegram": False, "macos": False}}
        self.logging = logging

    def fake_http(self, req, sleep=None):
        import urllib.parse
        url = req.full_url
        if "/klines" in url:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            symbol, interval = q["symbol"][0], q["interval"][0]
            if interval == "4h":
                closes = UP_4H if symbol == "BTCUSDT" else DOWN_4H  # ETH is in a downtrend
            elif interval == "30m":
                closes = LEAD_UP
            else:
                closes = LEVEL_WALK
            return json.dumps([[i, "0", "0", "0", str(c), "0", 1, 0, 0, 0, 0, 0]
                               for i, c in enumerate(closes)]).encode()
        if url.endswith("/push"):
            self.pushes.append(json.loads(req.data))
            return b'{"code": 200, "message": "success"}'
        if "/api/v3/ticker?" in url:
            return json.dumps([{"symbol": "BTCUSDT", "openPrice": "100", "lastPrice": "101"},
                               {"symbol": "ETHUSDT", "openPrice": "100", "lastPrice": "98"}]).encode()
        if url == ra.FEAR_GREED_URL:
            return FNG_PAYLOAD
        if "/api/v3/exchangeInfo?" in url:
            self.top_fetches = getattr(self, "top_fetches", 0) + 1
            return json.dumps(TOP_INFO).encode()
        if "/api/v3/ticker/24hr?" in url:
            return json.dumps(TOP_TICKERS).encode()
        raise AssertionError(f"unexpected request: {url}")

    def run_main(self, y, mo, d, h, mi, *args, config=None):
        from datetime import datetime

        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                value = datetime(y, mo, d, h, mi)
                return value if tz is None else value.replace(tzinfo=tz)
        import contextlib
        import io
        (self.tmp / "config.json").write_text(json.dumps(config or self.config))
        self.mod.datetime = FixedDatetime
        self.pushes.clear()
        with contextlib.redirect_stdout(io.StringIO()):  # main() logs to stdout
            code = self.mod.main(list(args))
        return code, self.kinds()

    def kinds(self):
        out = []
        for p in self.pushes:
            t = p["title"]
            if "RSI Alert" in t:
                out.append("range")
            elif "Fear & Greed" in t:
                out.append("fear")
            elif t.startswith("\U0001F3AF"):
                out.append("level")
            else:
                out.append("trend")
        return out

    def state(self):
        return json.loads((self.tmp / "state.json").read_text())

    def test_each_run_sends_range_and_level_and_trend_list_goes_out_twice_a_day(self):
        # 00:03: first run of the day -> range + level + the 00:00 trend list
        code, kinds = self.run_main(2026, 12, 19, 0, 3)
        self.assertEqual((code, kinds), (0, ["range", "level", "trend"]))
        self.assertEqual(self.state()["__daily_trend__"], {"last_slot": "2026-12-19 00:00"})
        # the trend list lists BTC only (ETH is in a downtrend); the level push lists BTC only too
        trend = [p for p in self.pushes if p["title"].startswith("\U0001F4C8")][0]
        self.assertIn("BTCUSDT", trend["body"])
        self.assertNotIn("ETHUSDT", trend["body"])
        level = [p for p in self.pushes if p["title"].startswith("\U0001F3AF")][0]
        self.assertIn("BTCUSDT", level["body"])
        self.assertNotIn("ETHUSDT", level["body"])
        rng = [p for p in self.pushes if "RSI Alert" in p["title"]][0]
        self.assertIn("BTCUSDT", rng["body"])
        self.assertIn("ETHUSDT", rng["body"])  # the range alert lists both coins, trend or not
        self.assertEqual([(p["title"][:2], p["group"]) for p in self.pushes],
                         [(rng["title"][:2], "rsi-range"), (level["title"][:2], "rsi-level"),
                          (trend["title"][:2], "rsi-trend")])
        # 30m RSI from the 30m candles; 1h trend and 7-day change from the 1h candles already fetched
        own = self.mod.TREND_ICONS[self.mod.trend_from_closes(LEVEL_WALK, 200)]
        self.assertIn(f"RSI {LEVEL_RSI:.2f} \u2502 30m 100.00", level["body"])
        self.assertIn(f"1h {own} \u2502 4h \U0001F4C8 \u2502 7d +20.0%", level["body"])
        self.assertIn(f"1h {own} \u2502 4h \U0001F4C9 \u2502 7d +20.0%", rng["body"])  # ETH

        # the rest of the morning: only range + level, every run
        for h, mi in ((0, 8), (3, 30), (11, 55)):
            self.assertEqual(self.run_main(2026, 12, 19, h, mi), (0, ["range", "level"]))
        # noon: the second trend list
        self.assertEqual(self.run_main(2026, 12, 19, 12, 3), (0, ["range", "level", "trend"]))
        self.assertEqual(self.state()["__daily_trend__"], {"last_slot": "2026-12-19 12:00"})
        for h, mi in ((12, 8), (18, 0), (23, 58)):
            self.assertEqual(self.run_main(2026, 12, 19, h, mi), (0, ["range", "level"]))
        # next midnight: back to the first slot
        self.assertEqual(self.run_main(2026, 12, 20, 0, 2), (0, ["range", "level", "trend"]))

    def fng_config(self, **section):
        config = dict(self.config, fear_greed_alert=True, daily_trend_alert=False,
                      fear_greed_times=["23:00"], fear_greed_every_days=2, fear_greed_start_date="2026-12-20")
        config.update({f"fear_greed_{k}": v for k, v in section.items()})
        return config

    def test_fear_greed_on_the_mac_once_per_send_day(self):
        c = self.fng_config()
        self.assertEqual(self.run_main(2026, 12, 20, 22, 58, config=c), (0, ["range", "level"]))
        self.assertEqual(self.run_main(2026, 12, 20, 23, 3, config=c), (0, ["range", "level", "fear"]))
        fear = self.pushes[-1]
        self.assertEqual(fear["group"], "fear-greed")
        self.assertIn("Fear & Greed 13", fear["title"])
        self.assertEqual(self.state()["__fear_greed__"], {"last_slot": "2026-12-20 23:00"})
        self.assertEqual(self.run_main(2026, 12, 20, 23, 8, config=c), (0, ["range", "level"]))
        self.assertEqual(self.run_main(2026, 12, 21, 23, 3, config=c), (0, ["range", "level"]))  # every 2 days
        self.assertEqual(self.run_main(2026, 12, 22, 23, 3, config=c), (0, ["range", "level", "fear"]))

    def test_no_daily_never_sends_fear_greed(self):
        code, kinds = self.run_main(2026, 12, 20, 23, 3, "--no-daily", config=self.fng_config())
        self.assertEqual((code, kinds), (0, ["range", "level"]))
        self.assertNotIn("__fear_greed__", self.state())

    def test_fear_greed_due_for_github_hourly(self):
        c = self.fng_config()
        # in the hour of a send day: only the Fear & Greed push, no RSI check, no state file
        self.assertEqual(self.run_main(2026, 12, 20, 23, 4, "--fear-greed-due", config=c), (0, ["fear"]))
        self.assertEqual(self.run_main(2026, 12, 20, 22, 4, "--fear-greed-due", config=c), (0, []))
        self.assertEqual(self.run_main(2026, 12, 21, 23, 4, "--fear-greed-due", config=c), (0, []))
        self.assertEqual(self.run_main(2026, 12, 20, 23, 4, "--fear-greed-due",
                                       config=dict(c, fear_greed_alert=False)), (0, []))
        self.assertFalse((self.tmp / "state.json").exists())
        # the "Run workflow" button: sends now, whatever the time or the switch
        self.assertEqual(self.run_main(2026, 12, 21, 3, 0, "--fear-greed-now",
                                       config=dict(c, fear_greed_alert=False)), (0, ["fear"]))

    def test_paused_run_sends_nothing_but_keeps_tracking_and_skips_scheduled_lists(self):
        once = dict(self.config, alert_once_per_entry=True, fear_greed_alert=True, fear_greed_times=["00:00"],
                    fear_greed_every_days=1, fear_greed_start_date="2026-12-19")
        paused = dict(once, notifications_paused=True)
        code, kinds = self.run_main(2026, 12, 19, 0, 3, config=paused)
        self.assertEqual((code, kinds), (0, []))
        st = self.state()
        self.assertEqual(st["__daily_trend__"], {"last_slot": "2026-12-19 00:00"})  # done, not queued
        self.assertEqual(st["__fear_greed__"], {"last_slot": "2026-12-19 00:00"})
        btc = [v for k, v in st.items() if k.startswith("spot:BTCUSDT")][0]
        self.assertEqual((btc["inside"], btc["alerts"]), (True, 1))  # muted: counted as already alerted
        # resumed: the coins that are still in range stay quiet and no late list comes
        self.assertEqual(self.run_main(2026, 12, 19, 0, 8, config=once), (0, []))
        # explicit commands are not paused
        self.run_main(2026, 12, 19, 0, 9, "--trend-now", config=paused)
        self.assertEqual(len(self.pushes), 1)
        self.run_main(2026, 12, 19, 0, 9, "--test-notify", config=paused)
        self.assertEqual(len(self.pushes), 1)
        self.run_main(2026, 12, 19, 0, 9, "--fear-greed-now", config=paused)
        self.assertEqual(self.kinds(), ["fear"])

    def test_a_manual_run_backs_off_while_the_website_holds_the_lock(self):
        with self.mod.engine_lock() as held:
            self.assertTrue(held)
            code, kinds = self.run_main(2026, 12, 19, 0, 3)
        self.assertEqual((code, kinds), (1, []))                     # nothing pushed, nothing saved
        self.assertFalse((self.tmp / "state.json").exists())
        self.assertEqual(self.run_main(2026, 12, 19, 0, 3)[0], 0)    # and runs normally once the lock is free

    def test_paused_stops_the_hourly_fear_greed_command_too(self):
        c = dict(self.fng_config(), notifications_paused=True)
        self.assertEqual(self.run_main(2026, 12, 20, 23, 4, "--fear-greed-due", config=c), (0, []))

    def test_fear_greed_fetch_failure_is_retried_on_the_mac(self):
        from unittest import mock
        real = self.fake_http

        def down(req, sleep=None):
            if req.full_url == ra.FEAR_GREED_URL:
                raise self.mod.FetchError("down")
            return real(req, sleep)
        c = self.fng_config()
        with mock.patch.object(self.mod, "http_request", down):
            self.assertEqual(self.run_main(2026, 12, 20, 23, 3, config=c), (1, ["range", "level"]))
        self.assertNotIn("__fear_greed__", self.state())
        self.assertEqual(self.run_main(2026, 12, 20, 23, 8, config=c), (0, ["range", "level", "fear"]))

    def test_no_daily_flag_never_sends_the_trend_list(self):
        code, kinds = self.run_main(2026, 12, 19, 12, 3, "--no-daily")
        self.assertEqual((code, kinds), (0, ["range", "level"]))
        self.assertNotIn("__daily_trend__", self.state())

    def test_failed_trend_push_is_retried_on_the_next_run(self):
        from unittest import mock
        real = self.fake_http

        def flaky(req, sleep=None):
            if req.full_url.endswith("/push") and b"Uptrend" in req.data and b"of 2 coins" in req.data:
                raise self.mod.FetchError("bark down")
            return real(req, sleep)
        with mock.patch.object(self.mod, "http_request", flaky):
            code, _ = self.run_main(2026, 12, 19, 12, 3)
        self.assertEqual(code, 1)  # partial failure
        self.assertNotIn("__daily_trend__", self.state())
        self.assertEqual(self.run_main(2026, 12, 19, 12, 8), (0, ["range", "level", "trend"]))

    def test_once_mode_state_persists_between_runs(self):
        cfg = {**self.config, "alert_once_per_entry": True}
        self.assertEqual(self.run_main(2026, 12, 19, 5, 0, config=cfg), (0, ["range", "level", "trend"]))
        self.assertEqual(self.run_main(2026, 12, 19, 5, 1, config=cfg), (0, []))  # nothing new, nothing sent
        self.assertEqual(self.run_main(2026, 12, 19, 5, 2, config=cfg), (0, []))

    def test_changing_config_prunes_old_state_but_keeps_trend_marker(self):
        self.run_main(2026, 12, 19, 5, 0)
        self.assertTrue(any(k.startswith("level:") for k in self.state()))
        self.run_main(2026, 12, 19, 5, 5, config={**self.config, "level_alert": False})
        keys = list(self.state())
        self.assertFalse(any(k.startswith("level:") for k in keys))
        self.assertIn("__daily_trend__", keys)

    def test_level_off_means_no_level_push(self):
        code, kinds = self.run_main(2026, 12, 19, 5, 0, config={**self.config, "level_alert": False})
        self.assertEqual((code, kinds), (0, ["range", "trend"]))

    def test_dry_run_sends_and_saves_nothing(self):
        code, kinds = self.run_main(2026, 12, 19, 5, 0, "--dry-run")
        self.assertEqual((code, kinds), (0, []))
        self.assertFalse((self.tmp / "state.json").exists())

    def test_trend_now_sends_the_list(self):
        code, kinds = self.run_main(2026, 12, 19, 5, 0, "--trend-now")
        self.assertEqual((code, kinds), (0, ["trend"]))

    def test_snapshot_now_sends_every_coin_and_saves_nothing(self):
        code, _ = self.run_main(2026, 12, 19, 5, 0, "--snapshot-now")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushes), 1)
        push = self.pushes[0]
        self.assertEqual(push["group"], "rsi-snapshot")
        self.assertEqual(push["title"], "\U0001F4CA Spot snapshot \u00B7 2 coins")
        self.assertTrue(push["body"].startswith("\U0001F631 Market is in Extreme Fear (13)"))
        self.assertIn("1h +1.0% \u2502 4h +1.0% \u2502 1d +1.0% \u2502 7d +1.0%", push["body"])   # BTC, from the ticker
        self.assertIn("1h -2.0% \u2502 4h -2.0%", push["body"])                                       # ETH
        self.assertFalse((self.tmp / "state.json").exists())

    def test_top_coins_are_checked_and_ranked_once_an_hour_but_not_in_the_snapshot(self):
        cfg = {**self.config, "level_alert": False, "daily_trend_alert": False, "top_coins_enabled": True,
               "top_coins_total": 4}
        code, kinds = self.run_main(2026, 12, 19, 10, 0, config=cfg)
        self.assertEqual((code, kinds), (0, ["range"]))
        body = self.pushes[0]["body"]
        self.assertTrue(all(x in body for x in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT")))
        state = self.state()
        self.assertEqual(state[ra.TOP_COINS_KEY]["symbols"], ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"])
        self.assertTrue(any(k.startswith("spot:SOLUSDT:") for k in state))
        self.run_main(2026, 12, 19, 10, 5, config=cfg)
        self.assertEqual(self.top_fetches, 1)   # saved ranking reused within the hour
        self.run_main(2026, 12, 19, 10, 10, "--snapshot-now", config=cfg)
        self.assertIn("2 coins", self.pushes[0]["title"])   # the snapshot keeps to config.json's coins

    def test_trigger_url_and_listen_need_the_topic(self):
        import os
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"NTFY_TRIGGER_TOPIC": "rsi-0123456789abcdef"}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(self.mod.main(["--trigger-url"]), 0)
        self.assertEqual(out.getvalue().strip().splitlines()[-1], "https://ntfy.sh/rsi-0123456789abcdef")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(["--trigger-url"]), 2)
            self.assertEqual(self.mod.main(["--listen"]), 2)   # exits at once instead of running forever

    def test_listen_starts_the_listener_with_the_topic(self):
        import os
        (self.tmp / "config.json").write_text(json.dumps(self.config))
        seen = []
        with mock.patch.dict(os.environ, {"NTFY_TRIGGER_TOPIC": "rsi-0123456789abcdef"}), \
                mock.patch.object(self.mod, "listen", lambda *a, **k: seen.append(a[:3])), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(["--listen"]), 0)
        self.assertEqual(seen, [("https://ntfy.sh", "rsi-0123456789abcdef", self.mod.run_trigger_action)])
        self.assertTrue(any(getattr(h, "baseFilename", "").endswith("trigger.log") for h in self.mod.log.handlers))
        self.pushes.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            self.mod.run_trigger_action("snapshot")   # what each "notify" runs: fresh config, one push
        self.assertEqual([p["group"] for p in self.pushes], ["rsi-snapshot"])

    def test_listen_resumes_after_a_code_restart_and_survives_a_bad_config(self):
        import os
        (self.tmp / "config.json").write_text(json.dumps({**self.config, "other": {"no_such_key": 1}}))
        seen = []
        env = {"NTFY_TRIGGER_TOPIC": "rsi-0123456789abcdef", self.mod.TRIGGER_SINCE_ENV: "abcXYZ123"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(self.mod, "listen", lambda *a, **k: seen.append(k["since"])), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(["--listen"]), 0)   # keeps listening although config.json is bad
            self.assertNotIn(self.mod.TRIGGER_SINCE_ENV, os.environ)
            os.environ[self.mod.TRIGGER_SINCE_ENV] = "bad&id"
            self.mod.main(["--listen"])
        self.assertEqual(seen, ["abcXYZ123", None])

    def test_failed_request_is_pushed_to_the_phone(self):
        import os
        (self.tmp / "config.json").write_text(json.dumps({**self.config, "other": {"no_such_key": 1}}))
        self.pushes.clear()
        with mock.patch.dict(os.environ, {"BARK_KEY": "abcdefKEY123"}), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.mod.ConfigError):
            self.mod.run_trigger_action("snapshot")
        self.assertEqual(len(self.pushes), 1)
        push = self.pushes[0]
        self.assertEqual((push["title"], push["group"]), ("\u26A0\uFE0F Spot snapshot failed", "rsi-snapshot"))
        self.assertIn("other.no_such_key", push["body"])

    def test_old_state_format_does_not_break_the_new_code(self):
        # state.json written by the previous version: last_sent date, no level keys
        (self.tmp / "state.json").write_text(json.dumps({"__daily_trend__": {"last_sent": "2026-12-19"}}))
        code, kinds = self.run_main(2026, 12, 19, 13, 0)
        self.assertEqual(code, 0)
        self.assertEqual(kinds, ["range", "level", "trend"])  # one extra trend list at most, then new format
        self.assertEqual(self.state()["__daily_trend__"], {"last_slot": "2026-12-19 12:00"})

    def test_battery_alert_sends_one_critical_push_and_no_rsi_pushes(self):
        code, _ = self.run_main(2026, 12, 19, 22, 5, "--battery-alert", "10", "--battery-now", "9",
                                "--battery-left", "0:41")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushes), 1)
        push = self.pushes[0]
        self.assertEqual(push["group"], "mac-battery")
        self.assertEqual((push["title"], push["level"], push["volume"]), ("\U0001FAAB Mac battery 10%", "critical", 5))
        self.assertEqual(push["body"], "MacBook at 9%, on battery.\nAbout 0:41 left.\nPlug in the charger."
                                       "\n\n\U0001F552 10:05 PM")
        self.assertFalse((self.tmp / "state.json").exists())  # no RSI run, no state written

    def test_battery_alert_failure_and_bad_arguments(self):
        def failing_bark(req, sleep=None):
            raise self.mod.FetchError("network down")
        with mock.patch.object(self.mod, "http_request", failing_bark):
            code, _ = self.run_main(2026, 12, 19, 22, 5, "--battery-alert", "20")
        self.assertEqual(code, 1)
        for bad in (["--battery-alert", "0"], ["--battery-alert", "x"], ["--battery-now", "9"],
                    ["--battery-alert", "10", "--battery-left", "41m"]):
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
                self.run_main(2026, 12, 19, 22, 5, *bad)
            self.assertEqual(ctx.exception.code, 2, bad)


class BatteryMessageTests(unittest.TestCase):
    def test_message(self):
        from datetime import datetime
        title, body = ra.build_battery_message(20, 18, None, datetime(2026, 12, 19, 9, 7))
        self.assertEqual(title, "\U0001FAAB Mac battery 20%")
        self.assertEqual(body, "MacBook at 18%, on battery.\nPlug in the charger.\n\n\U0001F552 9:07 AM")
        _, body = ra.build_battery_message(10, None, "12:59")
        self.assertIn("MacBook at 10%", body)  # unknown current % falls back to the threshold
        self.assertTrue(all(len(line) <= 45 for line in body.splitlines()))  # fits a phone


# --------------------------------------------------------------------------- V1 Scalping strategy

def _ohlc(closes):
    """Candles around a close series: each opens at the previous close, with a small wick either side."""
    opens = [closes[0]] + list(closes[:-1])
    highs = [max(o, c) * 1.001 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.999 for o, c in zip(opens, closes)]
    return ra.Closes(closes, lows, False, opens, highs)


V1_1H = _walk(17)       # 1h: RSI 52.8 (inside 50-55), price above its EMA 200, 7d change +13.9 %
V1_1H_RSI = ra.wilder_rsi(V1_1H, 14)
V1_1H_RISING = _walk(206)  # 1h: RSI 50.1 -> 54.2 (inside 50-55 and RISING), uptrend, green smoothed candle: what a BUY needs
V1_1H_DOWNTREND = _walk(61)  # 1h: RSI 51.0 (inside 50-55) but price below its EMA 200
V1_1H_LOSING = _walk(53)  # 1h: RSI 51.8, uptrend, but the 7-day change is -9 %
V1_30M = RISING           # 30m: RSI 100, above any 1h RSI
V1_1D = UP_4H             # 1d: price above its EMA 200
V1_1D_DOWN = DOWN_4H


class V1ScalpingCheckTests(unittest.TestCase):
    """The rule on its own: 1h trend up, 1d trend up, 1h RSI in the band, 30m RSI above the 1h RSI."""

    def settings(self, **kw):
        base = dict(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True, notify_ntfy=False,
                    notify_telegram=False, notify_macos=False)
        base.update(kw)
        return ra.Settings(**base)

    def check(self, rsi_1h=52.0, trend_1h="up", rsi_30m=53.0, trend_1d="up", **settings_kw):
        return ra.v1_scalping_check(self.settings(**settings_kw), lambda: rsi_1h, lambda: trend_1h,
                                    lambda: rsi_30m, lambda: trend_1d)

    def test_everything_right_is_a_buy_signal(self):
        self.assertIsNone(self.check())

    def test_the_rsi_band_is_50_to_55_inclusive(self):
        for rsi in (50.0, 52.5, 55.0):
            self.assertIsNone(self.check(rsi_1h=rsi, rsi_30m=rsi + 1), rsi)
        for rsi in (49.99, 55.01, 30.0, 70.0):
            self.assertIn("not in 50-55", self.check(rsi_1h=rsi, rsi_30m=99), rsi)

    def test_the_band_follows_the_settings(self):
        self.assertIsNone(self.check(rsi_1h=60.0, rsi_30m=61.0, v1_scalping_rsi_low=58.0, v1_scalping_rsi_high=62.0))
        self.assertIn("not in 58-62", self.check(rsi_1h=52.0, v1_scalping_rsi_low=58.0, v1_scalping_rsi_high=62.0))

    def test_30m_rsi_must_be_strictly_above_the_1h_rsi(self):
        self.assertIsNone(self.check(rsi_1h=50.0, rsi_30m=50.5))   # any lead counts, it need not be big
        self.assertIsNone(self.check(rsi_1h=54.9, rsi_30m=70.0))   # and may leave the band
        self.assertIn("not above", self.check(rsi_1h=52.0, rsi_30m=52.0))  # equal is not leading
        self.assertIn("not above", self.check(rsi_1h=52.0, rsi_30m=51.9))

    def test_both_trends_must_be_up(self):
        self.assertEqual(self.check(trend_1h="down"), "1h trend down")
        self.assertEqual(self.check(trend_1d="down"), "1d trend down")
        self.assertEqual(self.check(trend_1h=None), "1h trend unknown")
        self.assertEqual(self.check(trend_1d=None), "1d trend unknown")

    def test_unknown_rsi_is_not_a_signal(self):
        self.assertEqual(self.check(rsi_1h=None), "1h RSI unknown")
        self.assertEqual(self.check(rsi_30m=None), "30m RSI unknown")

    def test_cheapest_rule_first_and_later_values_are_not_fetched_after_a_failure(self):
        calls = []

        def spy(name, value):
            def get():
                calls.append(name)
                return value
            return get
        s = self.settings()
        ra.v1_scalping_check(s, spy("rsi1h", 40.0), spy("t1h", "up"), spy("rsi30", 60.0), spy("t1d", "up"))
        self.assertEqual(calls, ["rsi1h"])          # band failed: nothing else asked
        del calls[:]
        ra.v1_scalping_check(s, spy("rsi1h", 52.0), spy("t1h", "down"), spy("rsi30", 60.0), spy("t1d", "up"))
        self.assertEqual(calls, ["rsi1h", "t1h"])
        del calls[:]
        ra.v1_scalping_check(s, spy("rsi1h", 52.0), spy("t1h", "up"), spy("rsi30", 50.0), spy("t1d", "up"))
        self.assertEqual(calls, ["rsi1h", "t1h", "rsi30"])  # 1d trend (a fetch for most coins) never asked

    def test_read_from_frames_gives_the_same_answer_and_the_values(self):
        s = self.settings()
        good = [("30m", 53.0, "up"), ("1h", 52.0, "up"), ("1d", 70.0, "up")]
        read = ra.v1_scalping_read(s, good)
        self.assertEqual((read.ok, read.reason, read.rsi_1h, read.rsi_30m, read.trend_1h, read.trend_1d),
                         (True, None, 52.0, 53.0, "up", "up"))
        bad = ra.v1_scalping_read(s, [("30m", 53.0, "up"), ("1h", 52.0, "up"), ("1d", 70.0, "down")])
        self.assertEqual((bad.ok, bad.reason), (False, "1d trend down"))
        self.assertFalse(ra.v1_scalping_read(s, [("1h", 52.0, "up")]).ok)  # 30m and 1d were not read
        self.assertFalse(ra.v1_scalping_read(s, []).ok)


class V1ScalpingConfigTests(unittest.TestCase):
    def load(self, **sections):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"coins": ["BTCUSDT"], "rsi": {"interval": "1h", "period": 14},
                                        "rsi_range": {"rsi_low": 25, "rsi_high": 30}, **sections}))
            return ra.load_settings(path, Path(d) / "none.json")

    def test_off_by_default_with_a_50_55_band(self):
        s = self.load()
        self.assertEqual((s.strategies_enabled, s.v1_scalping_enabled, s.v1_scalping_push), (False, False, False))
        self.assertEqual((s.v1_scalping_rsi_low, s.v1_scalping_rsi_high), (50.0, 55.0))

    def test_the_push_needs_both_switches(self):
        self.assertFalse(self.load(alerts={"strategies": True}).v1_scalping_push)
        self.assertFalse(self.load(alerts={"v1_scalping": True}).v1_scalping_push)  # sub-switch alone does nothing
        self.assertTrue(self.load(alerts={"strategies": True, "v1_scalping": True}).v1_scalping_push)

    def test_band_keys_are_read_and_validated(self):
        s = self.load(v1_scalping={"rsi_low": 45, "rsi_high": 58.5})
        self.assertEqual((s.v1_scalping_rsi_low, s.v1_scalping_rsi_high), (45.0, 58.5))
        for bad in ({"rsi_low": 55, "rsi_high": 50}, {"rsi_low": 50, "rsi_high": 50}, {"rsi_low": -1},
                    {"rsi_high": 101}, {"rsi_low": "50"}, {"rsi_low": True}):
            with self.assertRaises(ra.ConfigError, msg=bad):
                self.load(v1_scalping=bad)
        with self.assertRaisesRegex(ra.ConfigError, "v1_scalping.rsi_low must be below v1_scalping.rsi_high"):
            self.load(v1_scalping={"rsi_low": 60})
        with self.assertRaisesRegex(ra.ConfigError, "v1_scalping.nope: unknown setting"):
            self.load(v1_scalping={"nope": 1})

    def test_switches_must_be_real_booleans(self):
        with self.assertRaises(ra.ConfigError):
            self.load(alerts={"strategies": "false"})
        with self.assertRaises(ra.ConfigError):
            self.load(alerts={"v1_scalping": "yes"})


class V1ScalpingRunTests(unittest.TestCase):
    """run_check: one combined push for the coins that follow every rule, with the usual per-coin push limit."""

    def settings(self, *watches, on=True, master=True, repeat=True, **kw):
        return ra.Settings(watches=watches, use_closed_candle=False, repeat_alerts=repeat, notify_bark=True,
                           notify_ntfy=False, notify_telegram=False, notify_macos=False,
                           strategies_enabled=master, v1_scalping_enabled=on, **kw)

    @staticmethod
    def fetcher(one_h=V1_1H, thirty=V1_30M, one_d=V1_1D, calls=None, symbols=None):
        def fetch(w, _closed):
            if calls is not None:
                calls.append((w.symbol, w.interval))
            series = {"1h": one_h, "30m": thirty, "1d": one_d}.get(w.interval, one_h)
            if symbols and w.symbol in symbols:
                series = symbols[w.symbol].get(w.interval, series)
            if isinstance(series, Exception):
                raise series
            return series
        return fetch

    def go(self, s, state=None, notifier=None, **fetch_kw):
        n = notifier or FakeNotifier()
        new_state, fails = ra.run_check(s, n, state or {}, fetch=self.fetcher(**fetch_kw), sleep=NO_SLEEP)
        return n, new_state, fails

    def test_a_coin_following_every_rule_gets_one_push_in_its_own_group(self):
        w = watch(low=0, high=10)  # the range alert never matches, so this is the only push
        s = self.settings(w)
        n, state, fails = self.go(s)
        self.assertEqual((fails, len(n.sent), n.groups), (0, 1, ["rsi-strategy"]))
        title, body = n.sent[0]
        self.assertEqual(title, "\u23F3 V1 Scalping \u00B7 1 READY")     # plain candles: the Heiken Ashi status is unknown
        self.assertIn("BTCUSDT", body)
        self.assertIn(f"RSI {V1_1H_RSI:.2f} \u2502 30m 100.00", body)       # the 1h RSI, then the 30m RSI
        self.assertIn("1h \U0001F4C8 \u2502 1d \U0001F4C8 \u2502 7d +13.9%", body)  # both trends and the 7-day gain
        self.assertIn("\u23F3 READY", body)
        entry = state[ra.v1_scalping_state_key(w, s)]
        self.assertEqual((entry["inside"], entry["alerts"], entry["status"]), (True, 1, "ready"))

    def test_nothing_is_sent_or_fetched_when_the_strategy_is_off(self):
        w = watch(low=0, high=10)
        for kwargs in (dict(on=False, master=True), dict(on=True, master=False), dict(on=False, master=False)):
            calls = []
            n, state, fails = self.go(self.settings(w, **kwargs), calls=calls)
            self.assertEqual((fails, n.sent), (0, []), kwargs)
            self.assertEqual(calls, [("BTCUSDT", "1h")], kwargs)  # only the coin's own candles, no 30m / 1d
            self.assertFalse([k for k in state if k.startswith("strategy:")], kwargs)

    def test_each_rule_is_needed(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        cases = {
            "1h RSI below 50": dict(one_h=_walk(3)),                       # RSI in the middle of a walk, not 50-55
            "30m RSI not leading": dict(thirty=FALLING),
            "30m RSI equal": dict(thirty=V1_1H),                           # the same series: equal is not above
            "1d trend down": dict(one_d=V1_1D_DOWN),
            "1d unreadable": dict(one_d=ra.FetchError("down")),
            "30m unreadable": dict(thirty=ra.FetchError("down")),
        }
        for name, kw in cases.items():
            n, state, fails = self.go(s, **kw)
            self.assertEqual((fails, n.sent), (0, []), name)   # skipped, not a failure
            self.assertFalse(state[ra.v1_scalping_state_key(w, s)]["inside"], name)

    def test_1h_trend_down_is_not_a_signal_even_with_the_right_rsi(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        self.assertTrue(50 <= ra.wilder_rsi(V1_1H_DOWNTREND, 14) <= 55)
        calls = []
        n, state, fails = self.go(s, one_h=V1_1H_DOWNTREND, calls=calls)
        self.assertEqual((fails, n.sent), (0, []))
        self.assertFalse(state[ra.v1_scalping_state_key(w, s)]["inside"])
        self.assertEqual(calls, [("BTCUSDT", "1h")])  # stopped before reading the 30m or 1d candles

    def test_the_7_day_gain_is_shown_but_is_not_a_rule(self):
        w = watch(low=0, high=10)
        n, _, fails = self.go(self.settings(w), one_h=V1_1H_LOSING)
        self.assertEqual((fails, len(n.sent)), (0, 1))
        self.assertIn("7d -9.0%", n.sent[0][1])

    def test_one_combined_push_for_several_coins_lowest_rsi_first(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=10), watch(symbol="BBBUSDT", low=0, high=10)
        n, _, fails = self.go(self.settings(a, b), symbols={"AAAUSDT": {"1h": V1_1H_LOSING}})
        self.assertEqual((fails, len(n.sent)), (0, 1))
        title, body = n.sent[0]
        self.assertIn("2 READY", title)
        self.assertLess(body.index("AAAUSDT"), body.index("BBBUSDT"))   # 51.8 before 52.8

    BUY_1H = _ohlc(V1_1H_RISING)                         # candles with open / high / low: the Heiken Ashi status can be worked out; RSI rising
    BUY_30M = _ohlc([100.0 + i for i in range(100)])     # RSI 100 and a green smoothed candle
    RED_30M = _ohlc(_walk(187))                          # RSI 58.2 (above the 1h RSI) but a red smoothed candle

    def test_a_falling_1h_rsi_is_never_a_buy_even_with_green_candles(self):
        # the LTC case: the 1h RSI is in the band, both trends up, 30m above, both candles green, but the RSI is falling
        falling = _ohlc(V1_1H)
        self.assertIs(ra.rsi_rising(falling, 14), False)
        self.assertIs(ra.smoothed_ha_green(falling), True)
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, one_h=falling, thirty=self.BUY_30M)
        self.assertEqual((fails, len(n.sent)), (0, 1))                   # still listed and pushed ...
        self.assertEqual(n.sent[0][0], "\u23F3 V1 Scalping \u00B7 1 READY")   # ... but as READY
        self.assertEqual(state[ra.v1_scalping_state_key(w, s)]["status"], "ready")

    def test_rsi_rising_means_strictly_above_the_previous_candle(self):
        self.assertIs(ra.rsi_rising(V1_1H_RISING, 14), True)
        self.assertIs(ra.rsi_rising(V1_1H, 14), False)
        flat = [100.0 + i for i in range(40)]                          # RSI 100 on both candles: equal is not rising
        self.assertEqual(ra.rsi_last_two(flat, 14), (100.0, 100.0))
        self.assertIs(ra.rsi_rising(flat, 14), False)
        self.assertIsNone(ra.rsi_rising([1.0, 2.0, 3.0], 14))            # too few candles: unknown
        self.assertIsNone(ra.rsi_last_two([1.0] * 14, 14))

    def test_all_six_conditions_make_it_a_buy(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        self.assertIs(ra.smoothed_ha_green(self.BUY_1H), True)
        self.assertIs(ra.smoothed_ha_green(self.BUY_30M), True)
        n, state, fails = self.go(s, one_h=self.BUY_1H, thirty=self.BUY_30M)
        self.assertEqual((fails, len(n.sent), n.groups), (0, 1, ["rsi-strategy"]))
        title, body = n.sent[0]
        self.assertEqual(title, "\u2705 V1 Scalping \u00B7 1 BUY")
        self.assertIn("BTCUSDT  \u2705 BUY", body)
        self.assertEqual(state[ra.v1_scalping_state_key(w, s)]["status"], "buy")

    def test_a_red_30m_candle_keeps_it_ready_and_still_pushes(self):
        self.assertIs(ra.smoothed_ha_green(self.RED_30M), False)
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, one_h=self.BUY_1H, thirty=self.RED_30M)
        self.assertEqual((fails, len(n.sent)), (0, 1))
        self.assertEqual(n.sent[0][0], "\u23F3 V1 Scalping \u00B7 1 READY")
        self.assertEqual(state[ra.v1_scalping_state_key(w, s)]["status"], "ready")

    def test_the_heiken_ashi_candle_is_never_a_reason_to_skip_the_coin(self):
        w = watch(low=0, high=10)
        n, _, fails = self.go(self.settings(w), one_h=_ohlc(V1_1H), thirty=_ohlc(_walk(187)))
        self.assertEqual((fails, len(n.sent)), (0, 1))                  # red 30m candle: READY, not skipped

    def test_ready_turning_into_buy_is_a_new_entry_with_its_own_push_count(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3):                                    # READY: the usual limit of 3
            _, state, _ = self.go(s, state, n, one_h=self.BUY_1H, thirty=self.RED_30M)
            self.assertEqual(len(n.sent), expected)
        _, state, _ = self.go(s, state, n, one_h=self.BUY_1H, thirty=self.BUY_30M)   # the candle turns green: BUY
        self.assertEqual(len(n.sent), 4)
        self.assertEqual(n.sent[-1][0], "\u2705 V1 Scalping \u00B7 1 BUY")
        entry = state[ra.v1_scalping_state_key(w, s)]
        self.assertEqual((entry["status"], entry["alerts"]), ("buy", 1))
        _, state, _ = self.go(s, state, n, one_h=self.BUY_1H, thirty=self.BUY_30M)
        self.assertEqual(len(n.sent), 5)
        _, state, _ = self.go(s, state, n, one_h=self.BUY_1H, thirty=self.BUY_30M)
        self.assertEqual(len(n.sent), 6)
        _, state, _ = self.go(s, state, n, one_h=self.BUY_1H, thirty=self.BUY_30M)
        self.assertEqual(len(n.sent), 6)                                 # BUY has used its 3 too

    def test_a_buy_and_a_ready_coin_share_one_push_buy_first(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=10), watch(symbol="BBBUSDT", low=0, high=10)
        n, _, fails = self.go(self.settings(a, b), one_h=self.BUY_1H, thirty=self.BUY_30M,
                              symbols={"AAAUSDT": {"30m": self.RED_30M}})   # AAA's 30m candle is red
        self.assertEqual((fails, len(n.sent)), (0, 1))
        title, body = n.sent[0]
        self.assertEqual(title, "\u2705 V1 Scalping \u00B7 1 BUY \u00B7 1 READY")
        self.assertLess(body.index("BBBUSDT"), body.index("AAAUSDT"))    # the BUY coin comes first

    def test_the_30m_candles_of_the_coin_with_another_timeframe_are_read_once(self):
        w = watch(interval="4h", low=0, high=10)
        calls = []
        self.go(self.settings(w), calls=calls, one_h=self.BUY_1H, thirty=self.BUY_30M)
        self.assertEqual(sorted(i for _, i in calls), ["1d", "1h", "30m", "4h"])   # the candle status reuses the same reads

    def test_pushes_per_coin_follow_the_usual_limit_and_restart_after_it_ends(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3, 3):
            _, state, _ = self.go(s, state, n)
            self.assertEqual(len(n.sent), expected)
        key = ra.v1_scalping_state_key(w, s)
        self.assertEqual(state[key]["alerts"], 3)
        _, state, _ = self.go(s, state, n, one_d=V1_1D_DOWN)            # the signal ends ...
        self.assertEqual((state[key]["inside"], state[key]["alerts"]), (False, 0))
        _, state, _ = self.go(s, state, n)                              # ... and comes back: alerts again
        self.assertEqual(len(n.sent), 4)

    def test_once_mode_sends_a_single_push(self):
        s = self.settings(watch(low=0, high=10), repeat=False)
        n, state = FakeNotifier(), {}
        for _ in range(3):
            _, state, _ = self.go(s, state, n)
        self.assertEqual(len(n.sent), 1)

    def test_a_failed_push_is_not_counted_so_the_next_run_retries(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, notifier=FakeNotifier(fail=True))
        self.assertEqual(fails, 1)
        entry = state[ra.v1_scalping_state_key(w, s)]
        self.assertEqual((entry["alerts"], entry["inside"]), (0, False))
        n2, _, fails2 = self.go(s, state)
        self.assertEqual((fails2, len(n2.sent)), (0, 1))

    def test_a_coin_with_another_timeframe_is_judged_on_1h_30m_and_1d(self):
        w = watch(interval="4h", low=0, high=10)
        calls = []
        n, _, fails = self.go(self.settings(w), calls=calls)
        self.assertEqual((fails, len(n.sent)), (0, 1))
        self.assertEqual(sorted(i for _, i in calls), ["1d", "1h", "30m", "4h"])  # own 4h + the three the rule reads, each once
        self.assertIn(f"RSI {V1_1H_RSI:.2f}", n.sent[0][1])

    def test_a_30m_coin_uses_its_own_candles_for_the_30m_rsi(self):
        w = watch(interval="30m", low=0, high=10)
        calls = []
        self.go(self.settings(w), calls=calls, one_h=V1_1H)
        self.assertEqual(calls.count(("BTCUSDT", "30m")), 1)  # fetched once as its own candles, not again

    def test_it_is_a_separate_push_next_to_the_range_alert(self):
        w = watch(low=0, high=100)  # the range alert fires as well
        n, _, fails = self.go(self.settings(w))
        self.assertEqual((fails, n.groups), (0, ["rsi-range", "rsi-strategy"]))
        self.assertIn("V1 Scalping", n.sent[1][0])

    def test_paused_tracks_the_signal_but_sends_nothing(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        state, fails = ra.run_check(s, None, {}, fetch=self.fetcher(), sleep=NO_SLEEP)  # run_once passes None when paused
        self.assertEqual(fails, 0)
        self.assertTrue(state[ra.v1_scalping_state_key(w, s)]["inside"])

    def test_a_failed_read_of_the_coin_keeps_its_last_state(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        _, state, _ = self.go(s)
        n = FakeNotifier()
        new_state, fails = ra.run_check(s, n, state, fetch=lambda *_: (_ for _ in ()).throw(ra.FetchError("x")), sleep=NO_SLEEP)
        self.assertEqual(fails, 1)
        self.assertEqual(new_state[ra.v1_scalping_state_key(w, s)], state[ra.v1_scalping_state_key(w, s)])

    def test_prepare_run_keeps_strategy_state_only_while_the_strategy_is_on(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            _, state, _ = self.go(s)
            ra.save_state(state, path)
            kept = ra.prepare_run(s, path, fetch_top=lambda: []).state
            self.assertIn(ra.v1_scalping_state_key(w, s), kept)
            off = ra.prepare_run(self.settings(w, on=False), path, fetch_top=lambda: []).state
            self.assertNotIn(ra.v1_scalping_state_key(w, s), off)

    def test_changing_the_band_starts_from_a_clean_slate(self):
        w = watch(low=0, high=10)
        narrow = self.settings(w, v1_scalping_rsi_low=52.0, v1_scalping_rsi_high=53.0)
        self.assertNotEqual(ra.v1_scalping_state_key(w, narrow), ra.v1_scalping_state_key(w, self.settings(w)))


class V1ScalpingMessageTests(unittest.TestCase):
    def hit(self, symbol="SOLUSDT", rsi=52.3, price=120.5, gain=12.3, fast=54.1, buy=True):
        ctx = ra.Context(trend=ra.UPTREND, trend_interval="1d", own_interval="1h", own_trend=ra.UPTREND,
                         leading_interval="30m", leading_rsi=fast, change_7d_pct=gain)
        return (watch(symbol=symbol), rsi, price, ctx, buy)

    def settings(self):
        return ra.Settings(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True, notify_ntfy=False,
                           notify_telegram=False, notify_macos=False)

    def test_title_body_and_short_text_with_buy_and_ready_coins(self):
        hits = [self.hit("ETHUSDT", rsi=51.0, buy=False), self.hit(), self.hit("ADAUSDT", rsi=50.5, buy=False)]
        title, body, short = ra.build_v1_scalping_message(hits, self.settings(), now=ra.datetime(2026, 1, 1, 15, 5))
        self.assertEqual(title, "\u2705 V1 Scalping \u00B7 1 BUY \u00B7 2 READY")
        self.assertEqual(short, "SOLUSDT 52.3, ADAUSDT 50.5, ETHUSDT 51.0")     # BUY first, then the lowest 1h RSI
        self.assertIn("1h + 1d uptrend", body)
        self.assertIn("1h RSI 50-55 \u00B7 30m above 1h", body)
        self.assertIn("BUY = 1h RSI up + HA green 1h/30m", body)
        self.assertIn("SOLUSDT  \u2705 BUY", body)
        self.assertIn("ETHUSDT  \u23F3 READY", body)
        self.assertIn("RSI 52.30 \u2502 30m 54.10   \U0001F4B5 $120.50", body)
        self.assertIn("1h \U0001F4C8 \u2502 1d \U0001F4C8 \u2502 7d +12.3%", body)
        self.assertLess(body.index("SOLUSDT"), body.index("ADAUSDT"))
        self.assertTrue(body.endswith("Checked 3:05 PM"))

    def test_the_title_counts_only_what_is_there(self):
        only_ready = ra.build_v1_scalping_message([self.hit(buy=False)], self.settings())[0]
        only_buy = ra.build_v1_scalping_message([self.hit(), self.hit("ETHUSDT")], self.settings())[0]
        self.assertEqual(only_ready, "\u23F3 V1 Scalping \u00B7 1 READY")
        self.assertEqual(only_buy, "\u2705 V1 Scalping \u00B7 2 BUY")

    def test_lines_fit_a_phone(self):
        _, body, _ = ra.build_v1_scalping_message([self.hit(price=95432.12), self.hit("ETHUSDT", buy=False)], self.settings())
        for line in body.splitlines():
            self.assertLessEqual(len(line), 45, line)


# --------------------------------------------------------------------------- SMC strategy

def _wicky(closes, seed):
    """Candles with real-looking wicks (a low a random bit under the body), so one candle can make a clear new low and still
    close higher, like the owner's ZEC candle. _ohlc() has no such wicks."""
    import random
    rnd = random.Random(seed * 7919 + 1)
    opens = [closes[0]] + list(closes[:-1])
    highs = [max(o, c) * (1 + abs(rnd.gauss(0, 0.003))) for o, c in zip(opens, closes)]
    lows = [min(o, c) * (1 - abs(rnd.gauss(0, 0.004))) for o, c in zip(opens, closes)]
    return ra.Closes(closes, lows, False, opens, highs)


def _smc_series(seed):
    return _wicky(_walk(seed, 300, -0.003), seed)


SMC_OK = _smc_series(121)         # 1h: RSI 30.7, the latest candle is a clear lower low than the swing 17 candles back, RSI up
SMC_OK_2 = _smc_series(284)       # RSI 36.0, the swing is 12 candles back
SMC_RSI = ra.wilder_rsi(SMC_OK, 14)


def smc_settings(**kw):
    base = dict(watches=(), use_closed_candle=False, repeat_alerts=True, notify_bark=True, notify_ntfy=False,
                notify_telegram=False, notify_macos=False)
    base.update(kw)
    return ra.Settings(**base)


class SmcReadTests(unittest.TestCase):
    """SMC: 1h RSI in 30-40, the latest candle a real lower low than the previous RSI swing low AND the RSI higher than it was there =
    READY (all three are a MUST). The RSI also rising on this candle is NOT a rule (owner's choice): `rising` says so, and only a BUY needs it."""

    def test_a_lower_low_with_a_higher_rsi_inside_the_band_is_a_signal(self):
        read = ra.smc_read(smc_settings(), SMC_OK, 14)
        self.assertEqual((read.ok, read.reason), (True, None))
        series = ra.rsi_series(list(SMC_OK), 14)
        prev = len(SMC_OK) - 1 - read.prev_ago
        self.assertEqual((read.rsi, read.prev_rsi), (series[-1], series[prev]))      # the RSI now and at that swing
        self.assertEqual((read.low, read.prev_low), (SMC_OK.lows[-1], SMC_OK.lows[prev]))
        self.assertTrue(read.low < read.prev_low and read.rsi > read.prev_rsi)       # price down, RSI up
        self.assertTrue(30 <= read.rsi <= 40)
        self.assertEqual(read.prev_ago, 17)
        self.assertEqual(ra.smc_read(smc_settings(), SMC_OK_2, 14).prev_ago, 12)
        self.assertGreater(read.rsi, series[-2])                                     # and the RSI is moving up on this very candle
        self.assertTrue(read.rising)

    def test_the_rsi_band_is_inclusive_and_follows_the_settings(self):
        self.assertTrue(ra.smc_read(smc_settings(smc_rsi_low=SMC_RSI), SMC_OK, 14).ok)
        self.assertTrue(ra.smc_read(smc_settings(smc_rsi_high=SMC_RSI), SMC_OK, 14).ok)
        for kw in (dict(smc_rsi_low=SMC_RSI + 0.01), dict(smc_rsi_high=SMC_RSI - 0.01), dict(smc_rsi_low=40.0, smc_rsi_high=50.0)):
            read = ra.smc_read(smc_settings(**kw), SMC_OK, 14)
            self.assertFalse(read.ok, kw)
            self.assertIn("not in", read.reason)

    def test_each_failed_rule_says_why(self):
        cases = [  # (a series, the start of the reason)
            (_smc_series(1), "1h RSI 41.03 not in 30-40"),
            (_smc_series(23), "price is not below the previous swing low"),
            (_smc_series(19), "a candle since the swing went lower than this one"),
            (_smc_series(16), "RSI 34.06 is not above 39.14 at the previous low"),    # the owner's case: price down, RSI DOWN too
            (_smc_series(37), "the new low is only 0.29% under the lowest low since the swing (needs 0.3%)"),
        ]
        for candles, start in cases:
            read = ra.smc_read(smc_settings(), candles, 14)
            self.assertFalse(read.ok, start)
            self.assertTrue(read.reason.startswith(start), (start, read.reason))

    def test_the_new_low_must_be_a_real_one_and_the_margin_is_a_setting(self):
        near = _smc_series(37)                                                      # 0.29 % under: an equal low, not a lower low
        self.assertIn("the new low is only", ra.smc_read(smc_settings(), near, 14).reason)
        self.assertNotIn("the new low is only", ra.smc_read(smc_settings(smc_min_drop_pct=0.2), near, 14).reason or "")
        strict = ra.smc_read(smc_settings(smc_min_drop_pct=5.0), SMC_OK, 14)
        self.assertFalse(strict.ok)
        self.assertRegex(strict.reason, r"the new low is only \d\.\d\d% under the lowest low since the swing \(needs 5%\)")
        self.assertTrue(ra.smc_read(smc_settings(smc_min_drop_pct=0.0), SMC_OK, 14).ok)

    def test_the_rsi_must_be_higher_than_at_the_previous_low(self):
        """Owner (2026-12-24, with a screenshot of "RSI low 55.2 -> 40.3"): for SMC it is a MUST that the price is lower than the previous
        low AND the RSI is higher than at the previous low. A lower RSI is not listed, not even as READY."""
        lower = ra.smc_read(smc_settings(), _smc_series(16), 14)                    # RSI 34.06, but 39.14 at the old low
        self.assertEqual((lower.ok, lower.reason), (False, "RSI 34.06 is not above 39.14 at the previous low"))
        self.assertLess(lower.rsi, lower.prev_rsi)
        self.assertFalse(lower.rising)
        higher = ra.smc_read(smc_settings(), SMC_OK, 14)                            # RSI 30.68 against 27.33 at the old low
        self.assertEqual((higher.ok, higher.rsi > higher.prev_rsi), (True, True))   # higher: listed

    def test_the_rsi_rising_on_this_candle_is_optional_it_only_decides_buy(self):
        """Owner (2026-12-24): "rising on this candle" is not mandatory. Without it the coin is still a signal (READY); with it, and a 30m
        RSI above the 1h RSI, it is a BUY."""
        falling = ra.smc_read(smc_settings(), _smc_series(41), 14)                  # above the old low (27.08) but dropping now (36.78 to 33.79)
        self.assertEqual((falling.ok, falling.reason, falling.rising), (True, None, False))
        self.assertGreater(falling.rsi, falling.prev_rsi)
        series = ra.rsi_series(list(_smc_series(41)), 14)
        self.assertGreater(series[-2], series[-1])                                  # the RSI dropped on the latest candle
        both = ra.smc_read(smc_settings(), SMC_OK, 14)
        self.assertEqual((both.ok, both.rising), (True, True))

    def test_buy_needs_the_rsi_rising_and_a_30m_rsi_strictly_above_the_1h_rsi(self):
        yes = ra.smc_read(smc_settings(), SMC_OK, 14)
        not_rising = ra.smc_read(smc_settings(), _smc_series(41), 14)
        self.assertTrue(ra.smc_is_buy(yes, yes.rsi + 0.01))
        self.assertFalse(ra.smc_is_buy(yes, yes.rsi))                                # equal is not above
        self.assertFalse(ra.smc_is_buy(yes, yes.rsi - 5))
        self.assertFalse(ra.smc_is_buy(yes, None))                                   # an unreadable 30m is not above
        self.assertFalse(ra.smc_is_buy(not_rising, 99.0))                            # a strong 30m RSI alone is only READY
        self.assertFalse(ra.smc_is_buy(ra.smc_read(smc_settings(), _smc_series(16), 14), 99.0))   # RSI lower than at the old low: no signal at all
        self.assertFalse(ra.smc_is_buy(ra.smc_read(smc_settings(), _smc_series(19), 14), 99.0))   # not a signal at all

    def test_the_owners_zec_chart_has_exactly_one_signal_candle(self):
        """Real ZECUSDT 1h candles, 22 Dec 2026. The owner circled the candle that opens at 18:00 UTC (23:00 Pakistan time). From
        04:00 to 23:00 UTC the rule must flag that candle and no other: two candles are an equal low, one has the RSI dropping."""
        import smc_fixture_zec as zec
        settings = smc_settings(smc_rsi_low=27.0, smc_rsi_high=42.0)               # the owner's band
        first = ra.datetime.strptime(zec.FIRST_CANDLE_UTC, "%Y-%m-%d %H:%M")
        flagged, rising, reasons = [], [], {}
        for i in range(len(zec.CLOSES)):
            hour = first + ra.timedelta(hours=i)
            if not ra.datetime(2026, 12, 22, 4) <= hour <= ra.datetime(2026, 12, 22, 23):
                continue
            read = ra.smc_read(settings, ra.Closes(zec.CLOSES[:i + 1], zec.LOWS[:i + 1]), 14)
            reasons[hour.strftime("%H:%M")] = read.reason
            if read.ok:
                flagged.append(hour.strftime("%H:%M"))
                if read.rising:
                    rising.append(hour.strftime("%H:%M"))
        self.assertEqual(rising, ["18:00"])                                         # the candle the owner circled: the only BUY candidate
        self.assertEqual(flagged, ["17:00", "18:00"])                               # READY: a real lower low in the band with the RSI above its old-low value
        self.assertIn("the new low is only 0.07%", reasons["06:00"])                # the two equal lows are no signal at all
        self.assertIn("the new low is only 0.08%", reasons["08:00"])
        self.assertTrue(reasons["05:00"].startswith("RSI 27.06 is not above 40.53 at the previous low"))   # RSI lower than at the old low: not listed
        self.assertIsNone(reasons["17:00"])                                         # RSI above the old low (26.63) but dropping (38.00 to 33.53): READY, not a BUY
        i = len(zec.CLOSES) - 6                                                     # the 18:00 candle itself
        read = ra.smc_read(settings, ra.Closes(zec.CLOSES[:i + 1], zec.LOWS[:i + 1]), 14)
        self.assertEqual((round(read.low, 1), round(read.prev_low, 1)), (588.3, 595.9))
        self.assertGreater(read.rsi, read.prev_rsi)
        self.assertTrue(read.rising)

    def test_a_latest_low_above_the_swing_low_is_not_a_signal_even_when_the_rsi_is_higher(self):
        self.assertTrue(ra.smc_read(smc_settings(), ra.Closes(list(SMC_OK), [low * 1.2 for low in SMC_OK.lows]), 14).ok)  # same shape, higher
        lifted = SMC_OK.lows[:-1] + [SMC_OK.lows[-1] * 1.5]               # only the latest low lifted above the swing's
        read = ra.smc_read(smc_settings(), ra.Closes(list(SMC_OK), lifted), 14)
        self.assertEqual(read.reason, "price is not below the previous swing low")

    def test_a_later_candle_that_went_lower_means_this_one_is_not_the_new_low(self):
        lows = list(SMC_OK.lows)
        lows[-3] = lows[-1] * 0.99                                                 # a candle just before went lower than the latest
        read = ra.smc_read(smc_settings(), ra.Closes(list(SMC_OK), lows), 14)
        self.assertEqual(read.reason, "a candle since the swing went lower than this one")

    def test_no_earlier_swing_and_a_swing_too_far_back(self):
        wide = smc_settings(smc_rsi_low=0.0, smc_rsi_high=100.0)
        falling = [float(100 - i) for i in range(30)]
        self.assertEqual(ra.smc_read(wide, falling, 14).reason, "no earlier RSI swing low to compare with")
        climbing = _walk(3) + [_walk(3)[-1] * 1.004 ** i for i in range(1, 250)]    # a long steady climb: no new swing low
        self.assertEqual(ra.smc_read(wide, climbing, 14).reason, "the previous RSI swing low is more than 60 candles back")

    def test_too_few_candles_and_plain_lists(self):
        self.assertEqual(ra.smc_read(smc_settings(), [1.0, 2.0, 3.0], 14).reason, "1h RSI unknown")
        plain = list(SMC_OK)                                                        # no lows: the closes stand in for them
        read = ra.smc_read(smc_settings(smc_rsi_low=0.0, smc_rsi_high=100.0), plain, 14)
        self.assertIsInstance(read.ok, bool)

    def test_status_reads_the_1h_candles_and_the_7_day_gain(self):
        w = watch(interval="4h")
        seen = []

        def fetch(coin, closed):
            seen.append((coin.interval, closed))
            return SMC_OK
        read, gain = ra.smc_status(w, smc_settings(use_closed_candle=True), fetch)
        self.assertEqual((read.ok, seen), (True, [("1h", True)]))
        self.assertEqual(gain, ra.change_pct(SMC_OK, "1h", 7))
        read, gain = ra.smc_status(w, smc_settings(), lambda *_: (_ for _ in ()).throw(ra.FetchError("down")))
        self.assertEqual((read.ok, gain, read.reason), (False, None, "1h candles unavailable"))


class SmcConfigTests(unittest.TestCase):
    def load(self, **sections):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"coins": ["BTCUSDT"], "rsi": {"interval": "1h", "period": 14},
                                        "rsi_range": {"rsi_low": 25, "rsi_high": 30}, **sections}))
            return ra.load_settings(path, Path(d) / "none.json")

    def test_off_by_default_with_a_30_40_band_and_it_needs_both_switches(self):
        s = self.load()
        self.assertEqual((s.smc_enabled, s.smc_push, s.smc_rsi_low, s.smc_rsi_high, s.smc_min_drop_pct), (False, False, 30.0, 40.0, 0.3))
        self.assertFalse(self.load(alerts={"smc": True}).smc_push)
        self.assertFalse(self.load(alerts={"strategies": True}).smc_push)
        self.assertTrue(self.load(alerts={"strategies": True, "smc": True}).smc_push)

    def test_band_keys_are_read_and_validated(self):
        s = self.load(smc={"rsi_low": 25, "rsi_high": 41.5})
        self.assertEqual((s.smc_rsi_low, s.smc_rsi_high), (25.0, 41.5))
        self.assertEqual(self.load(smc={"min_drop_pct": 0}).smc_min_drop_pct, 0.0)
        for bad in ({"rsi_low": 40, "rsi_high": 30}, {"rsi_low": 30, "rsi_high": 30}, {"rsi_low": -1}, {"rsi_high": 101},
                    {"rsi_low": "30"}, {"rsi_high": True}, {"min_drop_pct": -0.1}, {"min_drop_pct": 11}, {"min_drop_pct": "1"}):
            with self.assertRaises(ra.ConfigError, msg=bad):
                self.load(smc=bad)
        with self.assertRaisesRegex(ra.ConfigError, "smc.rsi_low must be below smc.rsi_high"):
            self.load(smc={"rsi_low": 50})
        with self.assertRaisesRegex(ra.ConfigError, "smc.nope: unknown setting"):
            self.load(smc={"nope": 1})
        with self.assertRaises(ra.ConfigError):
            self.load(alerts={"smc": "true"})


class SmcRunTests(unittest.TestCase):
    """run_check: one combined SMC push, with the usual per-coin limit; V1 Scalping stays separate."""

    def settings(self, *watches, on=True, master=True, repeat=True, **kw):
        return smc_settings(watches=watches, strategies_enabled=master, smc_enabled=on, repeat_alerts=repeat, **kw)

    @staticmethod
    def fetcher(series=SMC_OK, per_symbol=None, calls=None, per_interval=None):
        """`per_symbol` maps a symbol, or a (symbol, interval) pair, to a series; `per_interval` an interval (not 1h) to one."""
        def fetch(w, _closed):
            if calls is not None:
                calls.append((w.symbol, w.interval))
            found = (per_symbol or {}).get((w.symbol, w.interval), (per_interval or {}).get(
                w.interval, (per_symbol or {}).get(w.symbol, series)))
            if isinstance(found, Exception):
                raise found
            return found
        return fetch

    def go(self, s, state=None, notifier=None, **fetch_kw):
        n = notifier or FakeNotifier()
        new_state, fails = ra.run_check(s, n, state or {}, fetch=self.fetcher(**fetch_kw), sleep=NO_SLEEP)
        return n, new_state, fails

    def test_a_coin_with_a_signal_gets_one_push_in_the_strategy_group(self):
        w = watch(low=0, high=10)                 # the range alert never matches
        s = self.settings(w)
        n, state, fails = self.go(s)
        self.assertEqual((fails, len(n.sent), n.groups), (0, 1, ["rsi-strategy"]))
        title, body = n.sent[0]
        self.assertEqual(title, "\u23F3 SMC \u00B7 1 READY")      # the 30m candles here are the same series: not above the 1h RSI
        self.assertIn("\u23F3 READY  BTCUSDT", body)
        self.assertIn(f"1h RSI {SMC_RSI:.2f} (was ", body)
        self.assertIn("Price low ", body)
        self.assertIn("Previous low 17 candles ago", body)
        entry = state[ra.smc_state_key(w, s)]
        self.assertEqual((entry["inside"], entry["alerts"], entry["status"]), (True, 1, "ready"))

    BUY_30M = _ohlc([100.0 + i for i in range(100)])                    # 30m RSI 100: above any 1h RSI

    def test_the_30m_rsi_above_the_1h_rsi_makes_it_a_buy_else_it_is_ready(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, per_interval={"30m": self.BUY_30M})
        self.assertEqual((fails, len(n.sent)), (0, 1))
        title, body = n.sent[0]
        self.assertEqual(title, "\u2705 SMC \u00B7 1 BUY")
        self.assertIn("\u2705 BUY  BTCUSDT", body)
        self.assertIn("\u2502 30m 100.0", body)
        self.assertIn("BUY = RSI rising + 30m above 1h", body)
        self.assertEqual(state[ra.smc_state_key(w, s)]["status"], "buy")
        n, state, _ = self.go(s, per_interval={"30m": _ohlc([200.0 - i for i in range(100)])})     # 30m RSI 0: below the 1h RSI
        self.assertEqual(n.sent[0][0], "\u23F3 SMC \u00B7 1 READY")
        self.assertEqual(state[ra.smc_state_key(w, s)]["status"], "ready")

    def test_a_rsi_not_rising_on_this_candle_is_ready_even_with_a_strong_30m_rsi(self):
        """"Rising on this candle" is optional (owner's choice): the coin is still listed and pushed, as READY; only a BUY needs it."""
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, series=_smc_series(41), per_interval={"30m": self.BUY_30M})   # RSI above its old-low value but dropping now
        self.assertEqual((fails, len(n.sent), n.sent[0][0]), (0, 1, "\u23F3 SMC \u00B7 1 READY"))
        self.assertIn("\u23F3 READY  BTCUSDT", n.sent[0][1])
        entry = state[ra.smc_state_key(w, s)]
        self.assertEqual((entry["inside"], entry["status"]), (True, "ready"))

    def test_a_rsi_lower_than_at_the_previous_low_is_not_listed_at_all(self):
        """The owner's screenshot ("RSI low 55.2 -> 40.3"): price down but the RSI down too is no SMC signal, not even READY."""
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, series=_smc_series(16), per_interval={"30m": self.BUY_30M})
        self.assertEqual((fails, n.sent), (0, []))
        self.assertFalse(state[ra.smc_state_key(w, s)]["inside"])
        self.assertIsNone(state[ra.smc_state_key(w, s)]["status"])

    def test_a_ready_coin_whose_rsi_starts_rising_is_a_new_buy_entry(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, _ = self.go(s, series=_smc_series(41), per_interval={"30m": self.BUY_30M})
        self.assertEqual(state[ra.smc_state_key(w, s)]["status"], "ready")
        n, state, _ = self.go(s, state, n, per_interval={"30m": self.BUY_30M})        # SMC_OK: the RSI is rising now
        self.assertEqual((len(n.sent), n.sent[-1][0]), (2, "\u2705 SMC \u00B7 1 BUY"))
        self.assertEqual((state[ra.smc_state_key(w, s)]["status"], state[ra.smc_state_key(w, s)]["alerts"]), ("buy", 1))

    def test_an_unreadable_30m_is_ready_not_a_failure(self):
        n, _, fails = self.go(self.settings(watch(low=0, high=10)), per_interval={"30m": ra.FetchError("down")})
        self.assertEqual((fails, n.sent[0][0]), (0, "\u23F3 SMC \u00B7 1 READY"))
        self.assertIn("30m n/a", n.sent[0][1])

    def test_ready_turning_into_buy_is_a_new_entry_with_its_own_push_count(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3):                                       # READY: the usual limit of 3
            _, state, _ = self.go(s, state, n)
            self.assertEqual(len(n.sent), expected)
        _, state, _ = self.go(s, state, n, per_interval={"30m": self.BUY_30M})
        self.assertEqual((len(n.sent), n.sent[-1][0]), (4, "\u2705 SMC \u00B7 1 BUY"))
        entry = state[ra.smc_state_key(w, s)]
        self.assertEqual((entry["status"], entry["alerts"]), ("buy", 1))

    def test_a_buy_and_a_ready_coin_share_one_push_buy_first(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=10), watch(symbol="BBBUSDT", low=0, high=10)
        n, _, fails = self.go(self.settings(a, b), per_interval={"30m": self.BUY_30M},
                              per_symbol={("AAAUSDT", "30m"): SMC_OK})            # AAA's 30m is not above its 1h RSI
        self.assertEqual((fails, len(n.sent)), (0, 1))
        title, body = n.sent[0]
        self.assertEqual(title, "\u2705 SMC \u00B7 1 BUY \u00B7 1 READY")
        self.assertLess(body.index("BBBUSDT"), body.index("AAAUSDT"))

    def test_nothing_is_sent_or_asked_for_when_it_is_off(self):
        w = watch(low=0, high=10)
        for kwargs in (dict(on=False, master=True), dict(on=True, master=False), dict(on=False, master=False)):
            calls = []
            n, state, fails = self.go(self.settings(w, **kwargs), calls=calls)
            self.assertEqual((fails, n.sent), (0, []), kwargs)
            self.assertEqual(calls, [("BTCUSDT", "1h")], kwargs)
            self.assertFalse([k for k in state if k.startswith("strategy:smc")], kwargs)

    def test_a_coin_without_a_signal_is_skipped_not_a_failure(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        for series in (_smc_series(19), _smc_series(23), _smc_series(1)):
            n, state, fails = self.go(s, series=series)
            self.assertEqual((fails, n.sent), (0, []))
            self.assertFalse(state[ra.smc_state_key(w, s)]["inside"])

    def test_two_coins_share_one_push_lowest_rsi_first(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=10), watch(symbol="BBBUSDT", low=0, high=10)
        n, _, fails = self.go(self.settings(a, b), per_symbol={"AAAUSDT": SMC_OK_2})      # RSI 37.7 vs 33.1
        self.assertEqual((fails, len(n.sent)), (0, 1))
        title, body = n.sent[0]
        self.assertIn("2 READY", title)
        self.assertLess(body.index("BBBUSDT"), body.index("AAAUSDT"))

    def test_the_usual_push_limit_and_a_failed_push_is_not_counted(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3):
            _, state, _ = self.go(s, state, n)
            self.assertEqual(len(n.sent), expected)
        bad = FakeNotifier(fail=True)
        _, state2, fails = self.go(s, None, bad)
        self.assertEqual(fails, 1)
        entry = state2[ra.smc_state_key(w, s)]
        self.assertEqual((entry["alerts"], entry["inside"]), (0, False))

    def test_a_coin_with_another_timeframe_is_judged_on_its_1h_candles(self):
        w = watch(interval="4h", low=0, high=10)
        calls = []
        n, _, fails = self.go(self.settings(w), calls=calls)
        self.assertEqual((fails, len(n.sent)), (0, 1))
        self.assertEqual(sorted(i for _, i in calls), ["1h", "30m", "4h"])      # its own 4h, the 1h candles, and the 30m for BUY

    def test_smc_and_v1_scalping_are_separate(self):
        w = watch(low=0, high=10)
        s = self.settings(w, v1_scalping_enabled=True)
        n, _, _ = self.go(s)
        self.assertEqual(len(n.sent), 1)                                            # V1 needs 1h RSI 50-55, so only SMC speaks
        self.assertIn("SMC", n.sent[0][0])

    def test_paused_tracks_it_but_sends_nothing_and_old_state_is_kept_on_a_failed_read(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        state, fails = ra.run_check(s, None, {}, fetch=self.fetcher(), sleep=NO_SLEEP)
        self.assertEqual(fails, 0)
        self.assertTrue(state[ra.smc_state_key(w, s)]["inside"])
        again, fails = ra.run_check(s, FakeNotifier(), state, fetch=self.fetcher(series=ra.FetchError("x")), sleep=NO_SLEEP)
        self.assertEqual(fails, 1)
        self.assertEqual(again[ra.smc_state_key(w, s)], state[ra.smc_state_key(w, s)])

    def test_prepare_run_keeps_the_state_only_while_the_push_is_on_and_a_new_band_is_a_clean_slate(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            _, state, _ = self.go(s)
            ra.save_state(state, path)
            self.assertIn(ra.smc_state_key(w, s), ra.prepare_run(s, path, fetch_top=lambda: []).state)
            self.assertNotIn(ra.smc_state_key(w, s), ra.prepare_run(self.settings(w, on=False), path, fetch_top=lambda: []).state)
        self.assertNotEqual(ra.smc_state_key(w, s), ra.smc_state_key(w, self.settings(w, smc_rsi_low=25.0)))


class SmcMessageTests(unittest.TestCase):
    def hit(self, symbol="SOLUSDT", rsi=34.2, prev_rsi=24.1, price=120.5, prev_low=121.4, low=118.9, ago=9, gain=-8.0,
            rsi_30m=36.0, buy=True):
        read = ra.SmcRead(True, None, rsi, prev_rsi, prev_low, low, ago, buy)
        return (watch(symbol=symbol), price, read, gain, rsi_30m, buy)

    def test_title_body_and_short_text_with_buy_and_ready_coins(self):
        hits = [self.hit("ETHUSDT", rsi=36.0, rsi_30m=35.0, buy=False), self.hit(), self.hit("ADAUSDT", rsi=31.0, buy=False)]
        title, body, short = ra.build_smc_message(hits, smc_settings(), now=ra.datetime(2026, 1, 1, 15, 5))
        self.assertEqual(title, "\u2705 SMC \u00B7 1 BUY \u00B7 2 READY")
        self.assertEqual(short, "SOLUSDT 34.2, ADAUSDT 31.0, ETHUSDT 36.0")        # BUY first, then the lowest 1h RSI
        self.assertIn("1h RSI 30-40", body)
        self.assertIn("lower low, RSI higher than at that low", body)
        self.assertIn("BUY = RSI rising + 30m above 1h", body)
        self.assertIn("\u2705 BUY  SOLUSDT   \U0001F4B5 $120.50", body)
        self.assertIn("\u23F3 READY  ETHUSDT", body)
        self.assertIn("1h RSI 34.20 (was 24.10) \u2502 30m 36.0", body)
        self.assertIn("Price low $121.40 \u2192 $118.90", body)
        self.assertIn("Previous low 9 candles ago \u2502 7d -8.0%", body)
        self.assertLess(body.index("SOLUSDT"), body.index("ADAUSDT"))
        self.assertTrue(body.endswith("Checked 3:05 PM"))

    def test_the_title_counts_only_what_is_there(self):
        self.assertEqual(ra.build_smc_message([self.hit(buy=False)], smc_settings())[0], "\u23F3 SMC \u00B7 1 READY")
        self.assertEqual(ra.build_smc_message([self.hit(), self.hit("ETHUSDT")], smc_settings())[0], "\u2705 SMC \u00B7 2 BUY")

    def test_no_gain_an_unknown_30m_and_lines_fit_a_phone(self):
        _, body, _ = ra.build_smc_message([self.hit(gain=None, price=95432.12, prev_low=95800.5, low=94980.0, rsi_30m=None, buy=False)],
                                          smc_settings())
        self.assertIn("\u2502 30m n/a", body)
        self.assertIn("Previous low 9 candles ago\n", body)
        for line in body.splitlines():
            self.assertLessEqual(len(line), 45, line)


# --------------------------------------------------------------------------- Order Block strategy

def _ob_chart(tail=None, gap=True, flat_after=0, upto=None):
    """A hand-made 1h chart with ONE strong bullish order block (o, h, l, c per candle):
       0..39  a calm zigzag around 100 (every high the same, so no swing high)
       41     the swing high (104)
       46     the block: the last red candle, its low the move's lowest low -> zone = its body, 97.30 - 98.00
       47..50 the move up: 50 closes at 105.2, above the swing high = the break of structure (+7.35 % above the zone);
              48's low (99.8) is above 46's high (98.3) = a gap
       51..56 the pull-back towards the zone (56's low 98.6 is still above it)
       57     the first touch: low 97.9 in the zone, a red candle -> READY
       58     the confirmation: green, low 97.95 in the zone, close 99.4, the RSI turning up -> BUY material
    `tail` replaces the candles from 57 on, `gap=False` gives the move overlapping wicks (no gap), `flat_after` puts that many flat
    candles right after the break, `upto` cuts the chart after that candle index."""
    rows = [(100.0, 100.3, 99.9, 100.2) if k % 2 == 0 else (100.2, 100.3, 99.9, 100.0) for k in range(40)]
    rows += [(100.0, 103.0, 99.9, 102.5), (102.5, 104.0, 102.0, 103.0), (103.0, 103.2, 101.0, 101.5),
             (101.5, 101.8, 100.0, 100.3), (100.3, 100.6, 98.5, 99.0), (99.0, 99.4, 97.6, 98.0), (98.0, 98.3, 97.0, 97.3),
             (97.3, 99.5, 97.2, 99.3), (99.3, 101.5, 99.8 if gap else 98.2, 101.3), (101.3, 103.5, 101.0 if gap else 99.4, 103.2),
             (103.2, 105.5, 103.0 if gap else 101.4, 105.2)]
    rows += [(105.2, 105.4, 105.0, 105.2)] * flat_after
    rows += [(105.2, 106.0, 104.8, 105.8), (105.8, 106.3, 105.0, 105.5), (105.5, 105.7, 103.5, 103.8),
             (103.8, 104.0, 101.5, 101.8), (101.8, 102.0, 99.5, 99.8), (99.8, 100.0, 98.6, 98.9)]
    rows += tail if tail is not None else [(98.9, 99.0, 97.9, 98.4), (98.4, 99.6, 97.95, 99.4)]
    if upto is not None:
        rows = rows[:upto + 1]
    return ra.Closes([r[3] for r in rows], [r[2] for r in rows], False, [r[0] for r in rows], [r[1] for r in rows])


OB_BUY = _ob_chart()                 # ends on the confirmation candle (58)
OB_READY = _ob_chart(upto=57)        # ends on the first touch (57)


def ob_settings(**kw):
    return smc_settings(**kw)


class OrderBlockReadTests(unittest.TestCase):
    """Order Block: price back in a fresh STRONG bullish order block (a 2 % move with a gap, the first retest, no close under the zone)
    = READY. BUY also needs the confirmation candle (green, in the zone, closing at or above its bottom), the RSI rising and the 30m RSI
    above the 1h RSI (owner's choices, 2026-12-24)."""

    def test_the_first_touch_is_ready_with_the_zone_and_the_move(self):
        read = ra.order_block_read(ob_settings(), OB_READY, 14)
        self.assertEqual((read.ok, read.reason), (True, None))
        self.assertEqual((read.top, read.bottom, read.block_ago, read.touch_ago), (98.0, 97.3, 11, 0))   # the body, no wicks
        self.assertAlmostEqual(read.move_pct, (105.2 / 98.0 - 1) * 100, places=2)
        self.assertEqual((read.reclaim, read.rising), (False, False))                 # a red candle with the RSI falling
        self.assertFalse(ra.order_block_is_buy(read, 99.0))
        self.assertAlmostEqual(read.rsi, ra.wilder_rsi(OB_READY, 14))

    def test_the_green_candle_back_in_the_zone_with_the_rsi_rising_is_the_buy_candle(self):
        read = ra.order_block_read(ob_settings(), OB_BUY, 14)
        self.assertEqual((read.ok, read.touch_ago, read.reclaim, read.rising), (True, 1, True, True))
        self.assertTrue(ra.order_block_is_buy(read, read.rsi + 0.01))
        self.assertFalse(ra.order_block_is_buy(read, read.rsi))                       # equal is not above
        self.assertFalse(ra.order_block_is_buy(read, None))                           # an unreadable 30m is not above
        no_signal = ra.order_block_read(ob_settings(), _ob_chart(upto=56), 14)
        self.assertFalse(ra.order_block_is_buy(no_signal, 99.0))

    def test_a_green_candle_above_the_zone_is_not_the_confirmation(self):
        """A late candle that never trades back in the zone is no entry (it was the SOL 20 Dec loss in the owner's charts)."""
        late = _ob_chart(tail=[(98.9, 99.0, 97.9, 98.4), (98.4, 99.9, 98.5, 99.8)])      # green, but its low 98.5 is above the zone
        read = ra.order_block_read(ob_settings(), late, 14)
        self.assertEqual((read.ok, read.reclaim, read.rising), (True, False, True))
        self.assertFalse(ra.order_block_is_buy(read, 99.0))

    def test_before_the_retest_it_waits_for_the_zone(self):
        read = ra.order_block_read(ob_settings(), _ob_chart(upto=56), 14)
        self.assertEqual((read.ok, read.reason), (False, "waiting for price to come back to 97.3-98"))
        self.assertEqual(ra.order_block_read(ob_settings(), _ob_chart(upto=50), 14).reason,
                         "the strong order block was just made: wait for price to come back")

    def test_a_close_under_the_zone_breaks_the_block(self):
        broken = _ob_chart(tail=[(98.9, 99.0, 97.9, 98.4), (98.4, 98.5, 96.5, 96.8)])
        self.assertEqual(ra.order_block_read(ob_settings(), broken, 14).reason, "the zone broke: a candle closed under 97.3")
        wick = _ob_chart(tail=[(98.9, 99.0, 97.9, 98.4), (98.4, 99.6, 96.5, 99.4)])      # a wick under the zone that closes back in it
        self.assertTrue(ra.order_block_read(ob_settings(), wick, 14).ok)

    def test_only_the_first_retest_counts_and_only_for_six_candles(self):
        stay = [(98.9, 99.0, 97.9, 98.4)] + [(98.4, 99.0, 98.2, 98.8)] * 7               # touch at 57, then 7 more candles
        self.assertEqual(ra.order_block_read(ob_settings(), _ob_chart(tail=stay[:7]), 14).touch_ago, 6)   # 6 candles after: listed
        read = ra.order_block_read(ob_settings(), _ob_chart(tail=stay), 14)
        self.assertEqual((read.ok, read.reason), (False, "the strong order block was already retested"))

    def test_a_block_without_a_retest_for_100_candles_expires(self):
        late = _ob_chart(flat_after=ra.OB_MAX_AGE)                                     # the retest comes 101+ candles after the break
        self.assertEqual(ra.order_block_read(ob_settings(), late, 14).reason,
                         "the strong order block expired (no retest within 100 candles)")
        self.assertTrue(ra.order_block_read(ob_settings(), _ob_chart(flat_after=ra.OB_MAX_AGE - 8), 14).ok)

    def test_a_weak_move_or_no_gap_is_not_a_strong_block(self):
        self.assertEqual(ra.order_block_read(ob_settings(ob_min_move_pct=7.4), OB_BUY, 14).reason, "no strong order block")
        self.assertTrue(ra.order_block_read(ob_settings(ob_min_move_pct=7.3), OB_BUY, 14).ok)
        no_gap = _ob_chart(gap=False)
        self.assertEqual(ra.order_block_read(ob_settings(), no_gap, 14).reason, "no strong order block")
        self.assertTrue(ra.order_block_read(ob_settings(ob_need_gap=False), no_gap, 14).ok)

    def test_too_few_candles_and_plain_lists(self):
        self.assertEqual(ra.order_block_read(ob_settings(), list(OB_BUY), 14).reason, "1h candles have no open / high / low")
        self.assertEqual(ra.order_block_read(ob_settings(), _ob_chart(upto=9), 14).reason, "1h RSI unknown")
        self.assertEqual(ra.order_block_read(ob_settings(), _ob_chart(upto=45), 14).reason, "no strong order block")

    def test_the_owners_icp_chart(self):
        """Real ICPUSDT 1h candles, 12 to 24 Dec 2026, the chart the owner checked block by block, with BODY zones (owner, 24 Dec).
        Strong blocks that price came back to: 19 Dec 17:00 (retested 20 Dec 03:00, closed under it the next candle), 18 Dec 11:00
        (retested 21 Dec 09:00, broken the next candle) and 22 Dec 17:00 (retested 23 Dec 14:00, the green confirmation at 15:00, +2 %
        after it). The 16 Dec bottom block, a big red candle, keeps only the top of its body and was never retested; the weak 19 Dec 07:00
        block (a 0.98 % move) is not listed."""
        import ob_fixture_icp as icp
        first = ra.datetime.strptime(icp.FIRST_CANDLE_UTC, "%Y-%m-%d %H:%M")
        listed, buys, reasons = {}, [], {}
        for i in range(len(icp.CLOSES)):
            hour = (first + ra.timedelta(hours=i)).strftime("%d %H:%M")
            candles = ra.Closes(icp.CLOSES[:i + 1], icp.LOWS[:i + 1], False, icp.OPENS[:i + 1], icp.HIGHS[:i + 1])
            read = ra.order_block_read(ob_settings(), candles, 14)
            reasons[hour] = read.reason
            if read.ok:
                listed[hour] = (read.bottom, read.top)
                if read.reclaim and read.rising:
                    buys.append(hour)
        self.assertEqual(sorted(set(listed.values())), [(1.411, 1.412), (1.434, 1.446), (1.527, 1.534)])
        self.assertEqual([h for h, zone in listed.items() if zone == (1.411, 1.412)],
                         ["23 14:00", "23 15:00", "23 16:00", "23 17:00", "23 18:00", "23 19:00", "23 20:00"])
        self.assertEqual([h for h, zone in listed.items() if zone == (1.434, 1.446)], ["21 09:00"])
        self.assertEqual([h for h, zone in listed.items() if zone == (1.527, 1.534)], ["20 03:00"])
        self.assertEqual(buys, ["23 15:00"])                                           # the green confirmation candle in the zone
        self.assertEqual(reasons["21 10:00"], "waiting for price to come back to 1.34115-1.352")   # the big 16 Dec candle: its top only
        self.assertEqual(reasons["24 15:00"], "the strong order block was already retested")   # 23 Dec 21:00 is weak (1.96 %, no gap)

    def test_the_zone_is_the_body_and_a_very_big_body_keeps_only_its_top(self):
        c = _ob_chart()
        self.assertEqual(ra.ob_body_zone(c.opens, list(c), 46), (98.0, 97.3))          # body 0.7, under 2x the average (0.54)
        opens, closes = list(c.opens), list(c)
        opens[46], closes[46] = 99.5, 97.3                                              # a 2.2 body: over 2x the average
        average = sum(abs(opens[k] - closes[k]) for k in range(26, 46)) / 20
        top, bottom = ra.ob_body_zone(opens, closes, 46)
        self.assertEqual(top, 99.5)
        self.assertAlmostEqual(bottom, 99.5 - average)                                  # one average body down from the open
        self.assertEqual(ra.ob_body_zone([1.0, 3.0], [0.5, 1.0], 1), (3.0, 1.0))        # under 5 candles before it: the whole body

    def test_status_reads_the_1h_candles(self):
        seen = []

        def fetch(coin, closed):
            seen.append((coin.interval, closed))
            return OB_BUY
        self.assertTrue(ra.order_block_status(watch(interval="4h"), ob_settings(use_closed_candle=True), fetch).ok)
        self.assertEqual(seen, [("1h", True)])
        down = ra.order_block_status(watch(), ob_settings(), lambda *_: (_ for _ in ()).throw(ra.FetchError("down")))
        self.assertEqual((down.ok, down.reason), (False, "1h candles unavailable"))


class OrderBlockConfigTests(unittest.TestCase):
    def load(self, **sections):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"coins": ["BTCUSDT"], "rsi": {"interval": "1h", "period": 14},
                                        "rsi_range": {"rsi_low": 25, "rsi_high": 30}, **sections}))
            return ra.load_settings(path, Path(d) / "none.json")

    def test_off_by_default_a_2_percent_move_with_a_gap_and_it_needs_both_switches(self):
        s = self.load()
        self.assertEqual((s.order_block_enabled, s.order_block_push, s.ob_min_move_pct, s.ob_need_gap), (False, False, 2.0, True))
        self.assertFalse(self.load(alerts={"order_block": True}).order_block_push)
        self.assertFalse(self.load(alerts={"strategies": True}).order_block_push)
        self.assertTrue(self.load(alerts={"strategies": True, "order_block": True}).order_block_push)

    def test_keys_are_read_and_validated(self):
        s = self.load(order_block={"min_move_pct": 3.5, "need_gap": False})
        self.assertEqual((s.ob_min_move_pct, s.ob_need_gap), (3.5, False))
        self.assertEqual(self.load(order_block={"min_move_pct": 0}).ob_min_move_pct, 0.0)
        for bad in ({"min_move_pct": -0.1}, {"min_move_pct": 51}, {"min_move_pct": "2"}, {"min_move_pct": True},
                    {"need_gap": "true"}, {"need_gap": 1}):
            with self.assertRaises(ra.ConfigError, msg=bad):
                self.load(order_block=bad)
        with self.assertRaisesRegex(ra.ConfigError, "order_block.nope: unknown setting"):
            self.load(order_block={"nope": 1})
        with self.assertRaises(ra.ConfigError):
            self.load(alerts={"order_block": "true"})


class OrderBlockRunTests(unittest.TestCase):
    """run_check: one combined Order Block push in the strategy group, with the usual per-coin limit."""

    BUY_30M = _ohlc([100.0 + i for i in range(100)])                    # 30m RSI 100: above any 1h RSI
    LOW_30M = _ohlc([200.0 - i for i in range(100)])                    # 30m RSI 0: below any 1h RSI

    def settings(self, *watches, on=True, master=True, **kw):
        return ob_settings(watches=watches, strategies_enabled=master, order_block_enabled=on, **kw)

    def go(self, s, state=None, notifier=None, series=OB_BUY, thirty=BUY_30M, calls=None, per_symbol=None):
        n = notifier or FakeNotifier()

        def fetch(w, _closed):
            if calls is not None:
                calls.append((w.symbol, w.interval))
            found = (per_symbol or {}).get(w.symbol, series) if w.interval != "30m" else thirty
            if isinstance(found, Exception):
                raise found
            return found
        new_state, fails = ra.run_check(s, n, state or {}, fetch=fetch, sleep=NO_SLEEP)
        return n, new_state, fails

    def test_a_buy_gets_one_push_in_the_strategy_group(self):
        w = watch(low=0, high=10)                 # the range alert never matches
        s = self.settings(w)
        n, state, fails = self.go(s)
        self.assertEqual((fails, len(n.sent), n.groups), (0, 1, ["rsi-strategy"]))
        title, body = n.sent[0]
        self.assertEqual(title, "✅ Order Block · 1 BUY")
        self.assertIn("✅ BUY  BTCUSDT   \U0001F4B5 $99.40", body)
        self.assertIn("Zone $97.30 - $98.00", body)
        self.assertIn("Stop under $97.30", body)
        self.assertIn("│ 30m 100.0", body)
        self.assertIn("Touched 1h ago │ move +7.3%", body)
        self.assertIn("1h block, move 2%+ + gap", body)
        entry = state[ra.order_block_state_key(w, s)]
        self.assertEqual((entry["inside"], entry["alerts"], entry["status"], entry["zone"]), (True, 1, "buy", "97.3-98"))

    def test_a_low_30m_rsi_or_a_red_touch_candle_is_ready(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, _ = self.go(s, thirty=self.LOW_30M)
        self.assertEqual(n.sent[0][0], "⏳ Order Block · 1 READY")
        n, state, _ = self.go(s, series=OB_READY)
        self.assertEqual(n.sent[0][0], "⏳ Order Block · 1 READY")
        self.assertIn("Touched now", n.sent[0][1])
        self.assertEqual(state[ra.order_block_state_key(w, s)]["status"], "ready")

    def test_ready_turning_buy_and_a_new_zone_are_new_entries(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3):                                       # READY: the usual limit of 3
            _, state, _ = self.go(s, state, n, series=OB_READY)
            self.assertEqual(len(n.sent), expected)
        _, state, _ = self.go(s, state, n)                                 # BUY now: a new entry
        self.assertEqual((len(n.sent), state[ra.order_block_state_key(w, s)]["alerts"]), (4, 1))
        state[ra.order_block_state_key(w, s)]["zone"] = "1-2"               # as if it were another block
        _, state, _ = self.go(s, state, n)
        self.assertEqual((len(n.sent), state[ra.order_block_state_key(w, s)]["alerts"]), (5, 1))

    def test_nothing_is_sent_or_asked_for_when_it_is_off(self):
        w = watch(low=0, high=10)
        for kwargs in (dict(on=False, master=True), dict(on=True, master=False)):
            calls = []
            n, state, fails = self.go(self.settings(w, **kwargs), calls=calls)
            self.assertEqual((fails, n.sent, calls), (0, [], [("BTCUSDT", "1h")]), kwargs)
            self.assertFalse([k for k in state if k.startswith("strategy:order_block")], kwargs)

    def test_no_signal_is_skipped_not_a_failure_and_a_failed_push_is_not_counted(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s, series=_ob_chart(upto=56))
        self.assertEqual((fails, n.sent), (0, []))
        self.assertFalse(state[ra.order_block_state_key(w, s)]["inside"])
        _, state, fails = self.go(s, notifier=FakeNotifier(fail=True))
        entry = state[ra.order_block_state_key(w, s)]
        self.assertEqual((fails, entry["alerts"], entry["inside"]), (1, 0, False))

    def test_two_coins_share_one_push_buy_first(self):
        a, b = watch(symbol="AAAUSDT", low=0, high=10), watch(symbol="BBBUSDT", low=0, high=10)
        n, _, fails = self.go(self.settings(a, b), per_symbol={"AAAUSDT": OB_READY})
        self.assertEqual((fails, len(n.sent), n.sent[0][0]), (0, 1, "✅ Order Block · 1 BUY · 1 READY"))
        self.assertLess(n.sent[0][1].index("BBBUSDT"), n.sent[0][1].index("AAAUSDT"))

    def test_a_coin_with_another_timeframe_is_judged_on_its_1h_candles(self):
        calls = []
        n, _, fails = self.go(self.settings(watch(interval="4h", low=0, high=10)), calls=calls)
        self.assertEqual((fails, len(n.sent)), (0, 1))
        self.assertEqual(sorted(i for _, i in calls), ["1h", "30m", "4h"])

    def test_prepare_run_keeps_the_state_only_while_the_push_is_on_and_new_rules_are_a_clean_slate(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            _, state, _ = self.go(s)
            ra.save_state(state, path)
            self.assertIn(ra.order_block_state_key(w, s), ra.prepare_run(s, path, fetch_top=lambda: []).state)
            self.assertNotIn(ra.order_block_state_key(w, s),
                             ra.prepare_run(self.settings(w, on=False), path, fetch_top=lambda: []).state)
        self.assertNotEqual(ra.order_block_state_key(w, s), ra.order_block_state_key(w, self.settings(w, ob_min_move_pct=3.0)))
        self.assertNotEqual(ra.order_block_state_key(w, s), ra.order_block_state_key(w, self.settings(w, ob_need_gap=False)))


class OrderBlockMessageTests(unittest.TestCase):
    def hit(self, symbol="SOLUSDT", price=57.1, top=57.46, bottom=56.29, rsi=38.4, rsi_30m=41.0, touch_ago=1, buy=True):
        read = ra.OrderBlockRead(True, None, rsi, top, bottom, 22, touch_ago, 6.47, buy, buy)
        return (watch(symbol=symbol), price, read, rsi_30m, buy)

    def test_title_body_and_short_text(self):
        hits = [self.hit("ETHUSDT", touch_ago=0, buy=False), self.hit(), self.hit("ICPUSDT", 1.41, 1.417, 1.407, touch_ago=3, buy=False)]
        title, body, short = ra.build_order_block_message(hits, ob_settings(), now=ra.datetime(2026, 1, 1, 15, 5))
        self.assertEqual(title, "✅ Order Block · 1 BUY · 2 READY")
        self.assertEqual(short, "SOLUSDT 56.29-57.46, ETHUSDT 56.29-57.46, ICPUSDT 1.407-1.417")   # BUY first, then the latest touch
        self.assertIn("✅ BUY  SOLUSDT   \U0001F4B5 $57.10", body)
        self.assertIn("Zone $1.407 - $1.417", body)                                   # zone prices are not rounded to 2 decimals
        self.assertIn("1h RSI 38.40 │ 30m 41.0", body)
        self.assertIn("Touched 3h ago │ move +6.5%", body)
        self.assertIn("BUY = green in zone + RSI up", body)
        self.assertTrue(body.endswith("Checked 3:05 PM"))
        self.assertEqual(ra.build_order_block_message([self.hit(buy=False)], ob_settings())[0], "⏳ Order Block · 1 READY")
        self.assertNotIn("gap", ra.build_order_block_message([self.hit()], ob_settings(ob_need_gap=False))[1].split("\n")[0])

    def test_lines_fit_a_phone(self):
        _, body, _ = ra.build_order_block_message([self.hit("BTCUSDT", 95432.12, 96800.55, 95010.0, rsi_30m=None, buy=False)],
                                                  ob_settings(ob_min_move_pct=12.5))
        self.assertIn("│ 30m n/a", body)
        for line in body.splitlines():
            self.assertLessEqual(len(line), 45, line)


# --------------------------------------------------------------------------- Price Action strategy

def _pa_fixture():
    import pa_fixture_bch as bch
    make = lambda p: ra.Closes(getattr(bch, p + "_CLOSES"), getattr(bch, p + "_LOWS"), False, getattr(bch, p + "_OPENS"),
                               getattr(bch, p + "_HIGHS"))
    return make("H1"), make("H4"), make("D1")


PA_1H, PA_4H, PA_1D = _pa_fixture()


def pa_settings(**kw):
    """The owner's trend EMA (20): the fixture has 150 daily candles, too few for the default EMA 200."""
    return smc_settings(**dict({"trend_ema": 20}, **kw))


def _pine_adx(highs, lows, closes, length=14):
    """A literal port of TradingView's ta.dmi(length, length) adx, bar by bar with na as None, written apart from rsi_alert.adx."""
    def rma(src):
        out, seen, total = [], 0, 0.0
        for x in src:
            if x is None:
                out.append(None); continue
            seen += 1
            if out and out[-1] is not None:
                out.append((out[-1] * (length - 1) + x) / length)
            else:
                total += x
                out.append(total / length if seen == length else None)
        return out
    up = [None] + [highs[i] - highs[i - 1] for i in range(1, len(highs))]
    down = [None] + [lows[i - 1] - lows[i] for i in range(1, len(lows))]
    plus_dm = [None if u is None else (u if u > d and u > 0 else 0.0) for u, d in zip(up, down)]
    minus_dm = [None if d is None else (d if d > u and d > 0 else 0.0) for u, d in zip(up, down)]
    tr = [None] + [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])) for i in range(1, len(closes))]
    trur, sp, sm = rma(tr), rma(plus_dm), rma(minus_dm)
    dx = []
    for t, p, m in zip(trur, sp, sm):
        if t is None or p is None or m is None:
            dx.append(None); continue
        plus, minus = 100 * p / t, 100 * m / t
        dx.append(abs(plus - minus) / ((plus + minus) or 1))
    return 100 * rma(dx)[-1]


class PriceActionPartsTests(unittest.TestCase):
    def test_adx_matches_an_independent_tradingview_port(self):
        for seed in (3, 8, 121):
            c = _smc_series(seed)
            self.assertAlmostEqual(ra.adx(c), _pine_adx(c.highs, c.lows, list(c)), places=9)
        self.assertAlmostEqual(ra.adx(PA_4H), _pine_adx(PA_4H.highs, PA_4H.lows, list(PA_4H)), places=9)
        self.assertIsNone(ra.adx(list(PA_4H)))                                         # no high / low
        self.assertIsNone(ra.adx(_ohlc([1.0, 2.0, 3.0])))                             # too few candles

    @staticmethod
    def candles(rows):
        return ra.Closes([r[3] for r in rows], [r[2] for r in rows], False, [r[0] for r in rows], [r[1] for r in rows])

    def test_engulfing_and_swing_supports_and_a_close_under_one_breaks_it(self):
        rows = [(5.0, 5.1, 4.9, 5.0), (5.0, 5.05, 4.5, 4.6), (4.6, 4.7, 4.2, 4.3),
                (4.3, 4.4, 3.8, 4.2),    # 3: a swing low (3.8, lower than the 3 candles each side), red
                (4.2, 4.6, 4.1, 4.5),    # 4: green, its body covers candle 3's body: a bullish engulfing candle
                (4.5, 4.9, 4.4, 4.8), (4.8, 5.2, 4.7, 5.1), (5.1, 5.3, 5.0, 5.2)]
        zones = ra.support_zones(self.candles(rows), 50)
        self.assertIn(ra.Zone(3.8, 4.2, "engulfing", 3), zones)                       # the two lows up to the engulfing open
        self.assertIn(ra.Zone(3.8, 4.2, "swing", 4), zones)                           # the low up to the bottom of its body
        self.assertEqual(ra.support_zones(self.candles(rows[:-1] + [(5.1, 5.2, 3.6, 3.7)]), 50), [])   # closed under: broken
        self.assertEqual(ra.support_zones(list(self.candles(rows)), 50), [])          # no open / high / low
        self.assertEqual(ra.support_zones(self.candles(rows), 4), [ra.Zone(3.8, 4.2, "engulfing", 3)])   # 4 back: not candle 3

    def test_resistance_is_above_price_and_unbroken(self):
        _, _, read = None, None, ra.price_action_read(pa_settings(), PA_1H, lambda: PA_4H, lambda: PA_1D, 14)
        zones = ra.resistance_zones(PA_1D, 120)
        self.assertTrue(zones)
        self.assertTrue(all(z.bottom > PA_1D[-1] for z in zones))
        self.assertEqual(read.resistance, min(zones, key=lambda z: (z.bottom, z.ago)))

    def test_levels_spread_is_the_distance_between_the_support_lows(self):
        a, b, c = ra.Zone(100.0, 103.0, "swing", 1), ra.Zone(100.5, 101.0, "swing", 1), ra.Zone(99.8, 100.2, "engulfing", 1)
        self.assertAlmostEqual(ra.levels_spread([a, b, c], 200.0), 0.35)              # (100.5 - 99.8) / 200
        self.assertIsNone(ra.levels_spread([a, None, c], 200.0))


class PriceActionReadTests(unittest.TestCase):
    """Price Action: at a 1d support (engulfing first) refined on 4h and 1h with the 1h RSI in its band = READY; the three support lows
    line up = BUY; the 4h ADX under the limit (sideways) = STRONG BUY. Liquidation is not checked (owner's choice, 2026-12-24)."""

    def read(self, settings=None, one=PA_1H, four=PA_4H, day=PA_1D):
        return ra.price_action_read(settings or pa_settings(), one, lambda: four, lambda: day, 14)

    def test_the_owners_bch_moment_is_a_strong_buy(self):
        """Real BCHUSDT candles as known at 21 Dec 2026 12:00 UTC: 1h RSI 23.6 with the 1h trend down (band 14-25), a 1d bullish
        engulfing support from 171.6, the same low on 4h and 1h, and a sideways 4h market (ADX 13.6). +2 % within 12 hours."""
        read = self.read()
        self.assertEqual((read.ok, read.status, read.aligned, read.consolidating), (True, "strong", True, True))
        self.assertAlmostEqual(read.rsi, 23.59, places=2)
        self.assertEqual(read.band, (14.0, 25.0))                                       # the 1h trend is down
        self.assertEqual([(iv, z.kind, z.bottom) for iv, z in read.zones],
                         [("1d", "engulfing", 171.6), ("4h", "swing", 171.6), ("1h", "swing", 171.6)])
        self.assertEqual((read.zone.bottom, read.zone.top), (171.6, 172.4))
        self.assertEqual(read.spread_pct, 0.0)
        self.assertAlmostEqual(read.adx, 13.58, places=2)
        self.assertEqual(dict(read.trends), {"1d": "down", "4h": "down", "1h": "down"})
        self.assertEqual((read.resistance.bottom, read.resistance.kind), (186.6, "engulfing"))
        self.assertEqual(read.price, PA_1H[-1])

    def test_a_trending_4h_market_is_a_buy_not_strong(self):
        self.assertEqual(self.read(pa_settings(pa_adx_max=13.0)).status, "buy")

    def test_a_missing_4h_level_makes_it_only_ready(self):
        rising = _ohlc([100.0 * 1.002 ** i for i in range(300)])                      # steady climb: no 4h support at all
        read = self.read(four=rising)
        self.assertEqual((read.ok, read.status, read.aligned, read.spread_pct), (True, "ready", False, None))
        self.assertIsNone(dict(read.zones)["4h"])
        apart = self.read(pa_settings(pa_align_pct=0.0))                              # 0 % still lines up: the lows are the same
        self.assertEqual(apart.status, "strong")

    def test_rsi_out_of_its_band_and_the_band_follows_the_1h_trend(self):
        read = self.read(pa_settings(pa_down_rsi_low=24.0, pa_down_rsi_high=25.0))
        self.assertEqual((read.ok, read.reason), (False, "1h RSI 23.59 not in 24-25 (1h trend down)"))
        self.assertTrue(self.read(pa_settings(pa_rsi_low=50.0, pa_rsi_high=60.0)).ok)   # the up band is not used: the 1h trend is down

    def test_4h_and_1d_are_read_only_when_the_rsi_is_in_its_band(self):
        asked = []
        ra.price_action_read(pa_settings(pa_down_rsi_low=50.0, pa_down_rsi_high=60.0), PA_1H,
                             lambda: asked.append("4h"), lambda: asked.append("1d"), 14)
        self.assertEqual(asked, [])

    def test_price_far_above_the_support_is_not_listed(self):
        lifted = ra.Closes(list(PA_1H[:-1]) + [190.0], PA_1H.lows[:-1] + [189.0], False, PA_1H.opens[:-1] + [189.5],
                           PA_1H.highs[:-1] + [190.5])
        read = self.read(pa_settings(pa_rsi_low=0.0, pa_rsi_high=100.0, pa_down_rsi_low=0.0, pa_down_rsi_high=100.0), one=lifted)
        self.assertFalse(read.ok)
        self.assertRegex(read.reason, r"^price is \d+\.\d% above the support ")

    def test_no_support_and_unreadable_candles(self):
        falling = _ohlc([200.0 * 0.995 ** i for i in range(150)])                    # every low is broken by a later close
        self.assertEqual(self.read(day=falling).reason, "no unbroken 1d support under price")
        self.assertEqual(self.read(day=None).reason, "1d candles unavailable")
        self.assertEqual(self.read(four=None).reason, "4h candles unavailable")
        self.assertEqual(self.read(one=list(PA_1H)).reason, "1h candles have no open / high / low")
        self.assertEqual(self.read(one=PA_1H[:5]).reason, "1h RSI unknown")

    def test_status_reads_through_fetch(self):
        asked = []

        def fetch(coin, closed):
            asked.append((coin.interval, closed))
            return {"1h": PA_1H, "4h": PA_4H, "1d": PA_1D}[coin.interval]
        self.assertEqual(ra.price_action_status(watch(interval="4h"), pa_settings(use_closed_candle=True), fetch).status, "strong")
        self.assertEqual(asked, [("1h", True), ("1d", True), ("4h", True)])
        down = ra.price_action_status(watch(), pa_settings(), lambda *_: (_ for _ in ()).throw(ra.FetchError("down")))
        self.assertEqual(down.reason, "1h candles unavailable")


class PriceActionConfigTests(unittest.TestCase):
    def load(self, **sections):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps({"coins": ["BTCUSDT"], "rsi": {"interval": "1h", "period": 14},
                                        "rsi_range": {"rsi_low": 25, "rsi_high": 30}, **sections}))
            return ra.load_settings(path, Path(d) / "none.json")

    def test_defaults_and_both_switches(self):
        s = self.load()
        self.assertEqual((s.price_action_enabled, s.price_action_push, s.pa_rsi_low, s.pa_rsi_high, s.pa_down_rsi_low,
                          s.pa_down_rsi_high, s.pa_align_pct, s.pa_adx_max), (False, False, 23.0, 31.0, 14.0, 25.0, 1.0, 20.0))
        self.assertFalse(self.load(alerts={"price_action": True}).price_action_push)
        self.assertTrue(self.load(alerts={"strategies": True, "price_action": True}).price_action_push)

    def test_keys_are_read_and_validated(self):
        s = self.load(price_action={"rsi_low": 20, "rsi_high": 30, "down_rsi_low": 10, "down_rsi_high": 20, "align_pct": 0.5,
                                    "adx_max": 25})
        self.assertEqual((s.pa_rsi_low, s.pa_rsi_high, s.pa_down_rsi_low, s.pa_down_rsi_high, s.pa_align_pct, s.pa_adx_max),
                         (20.0, 30.0, 10.0, 20.0, 0.5, 25.0))
        for bad in ({"rsi_low": 31}, {"down_rsi_high": 14}, {"rsi_high": 101}, {"align_pct": 11}, {"align_pct": -1},
                    {"adx_max": 0}, {"adx_max": "20"}, {"rsi_low": True}):
            with self.assertRaises(ra.ConfigError, msg=bad):
                self.load(price_action=bad)
        with self.assertRaisesRegex(ra.ConfigError, "price_action.rsi_low must be below price_action.rsi_high"):
            self.load(price_action={"rsi_low": 40})
        with self.assertRaisesRegex(ra.ConfigError, "price_action.nope: unknown setting"):
            self.load(price_action={"nope": 1})


class PriceActionRunTests(unittest.TestCase):
    """run_check: one combined Price Action push in the strategy group, with the usual per-coin limit."""

    def settings(self, *watches, on=True, master=True, **kw):
        return pa_settings(watches=watches, strategies_enabled=master, price_action_enabled=on, **kw)

    def go(self, s, state=None, notifier=None, frames=None, calls=None):
        n = notifier or FakeNotifier()
        frames = dict({"1h": PA_1H, "4h": PA_4H, "1d": PA_1D}, **(frames or {}))

        def fetch(w, _closed):
            if calls is not None:
                calls.append(w.interval)
            found = frames.get(w.interval, PA_1H)
            if isinstance(found, Exception):
                raise found
            return found
        new_state, fails = ra.run_check(s, n, state or {}, fetch=fetch, sleep=NO_SLEEP)
        return n, new_state, fails

    def test_a_strong_buy_gets_one_push_in_the_strategy_group(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state, fails = self.go(s)
        self.assertEqual((fails, len(n.sent), n.groups), (0, 1, ["rsi-strategy"]))
        title, body = n.sent[0]
        self.assertEqual(title, "\U0001F4AA Price Action · 1 STRONG BUY")
        self.assertIn("\U0001F4AA STRONG BUY  BTCUSDT   \U0001F4B5 $", body)
        self.assertIn("Support $171.60 - $172.40", body)
        self.assertIn("Levels line up (0.0%) │ ADX 14", body)
        self.assertIn("1h RSI 23.59 │ 1d\U0001F4C9 4h\U0001F4C9 1h\U0001F4C9", body)
        self.assertIn("Target $186.60 (+", body)
        entry = state[ra.price_action_state_key(w, s)]
        self.assertEqual((entry["inside"], entry["alerts"], entry["status"], entry["zone"]), (True, 1, "strong", "171.6-172.4"))

    def test_a_status_change_or_a_new_support_is_a_new_entry(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        n, state = FakeNotifier(), {}
        for expected in (1, 2, 3, 3):
            _, state, _ = self.go(s, state, n)
            self.assertEqual(len(n.sent), expected)
        _, state, _ = self.go(self.settings(w, pa_adx_max=13.0), state, n)            # now only a BUY: a new entry
        self.assertEqual((len(n.sent), n.sent[-1][0]), (4, "✅ Price Action · 1 BUY"))
        state[ra.price_action_state_key(w, s)]["zone"] = "1-2"
        _, state, _ = self.go(self.settings(w, pa_adx_max=13.0), state, n)
        self.assertEqual(len(n.sent), 5)

    def test_nothing_is_sent_or_read_when_it_is_off_and_4h_only_when_needed(self):
        w = watch(low=0, high=10)
        calls = []
        n, state, fails = self.go(self.settings(w, on=False), calls=calls)
        self.assertEqual((fails, n.sent, calls), (0, [], ["1h"]))
        self.assertFalse([k for k in state if k.startswith("strategy:price_action")])
        calls = []
        n, _, _ = self.go(self.settings(w, pa_down_rsi_low=50.0, pa_down_rsi_high=60.0), calls=calls)   # RSI out of its band
        self.assertEqual((n.sent, calls), ([], ["1h"]))

    def test_a_failed_push_is_not_counted_and_prepare_run_prunes_it(self):
        w = watch(low=0, high=10)
        s = self.settings(w)
        _, state, fails = self.go(s, notifier=FakeNotifier(fail=True))
        entry = state[ra.price_action_state_key(w, s)]
        self.assertEqual((fails, entry["alerts"], entry["inside"]), (1, 0, False))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            _, state, _ = self.go(s)
            ra.save_state(state, path)
            self.assertIn(ra.price_action_state_key(w, s), ra.prepare_run(s, path, fetch_top=lambda: []).state)
            self.assertNotIn(ra.price_action_state_key(w, s), ra.prepare_run(self.settings(w, on=False), path, fetch_top=lambda: []).state)
        self.assertNotEqual(ra.price_action_state_key(w, s), ra.price_action_state_key(w, self.settings(w, pa_rsi_low=20.0)))


class PriceActionMessageTests(unittest.TestCase):
    def hit(self, symbol="SOLUSDT", status="buy", rsi=24.0, price=57.1, bottom=56.29, top=56.9, aligned=True, spread=0.4,
            resistance=61.5):
        zone = ra.Zone(bottom, top, "engulfing", 3)
        read = ra.PriceActionRead(True, None, status, rsi, (14.0, 25.0), (("1d", "up"), ("4h", "down"), ("1h", "down")),
                                  (("1d", zone), ("4h", zone), ("1h", zone)), zone, spread, aligned, 17.4, status == "strong",
                                  None if resistance is None else ra.Zone(resistance, resistance * 1.01, "swing", 9), price)
        return (watch(symbol=symbol), read)

    def test_title_order_and_lines(self):
        hits = [self.hit("ETHUSDT", "ready", aligned=False, spread=None, resistance=None), self.hit(),
                self.hit("BTCUSDT", "strong", 22.0, 95432.12, 95010.0, 95300.55, resistance=101234.5)]
        title, body, short = ra.build_price_action_message(hits, pa_settings(), now=ra.datetime(2026, 1, 1, 15, 5))
        self.assertEqual(title, "\U0001F4AA Price Action · 1 STRONG BUY · 1 BUY · 1 READY")
        self.assertEqual(short, "BTCUSDT STRONG, SOLUSDT BUY, ETHUSDT READY")
        self.assertIn("Support $56.29 - $56.90", body)
        self.assertIn("Levels line up (0.4%) │ ADX 17", body)
        self.assertIn("Levels apart │ ADX 17", body)
        self.assertIn("Target $61.50 (+7.7%)", body)
        self.assertIn("1h RSI 23-31 (1h down: 14-25)", body)
        self.assertTrue(body.endswith("Checked 3:05 PM"))
        for line in body.splitlines():
            self.assertLessEqual(len(line), 45, line)
        self.assertEqual(ra.build_price_action_message([self.hit(status="ready")], pa_settings())[0], "⏳ Price Action · 1 READY")


# --------------------------------------------------------------------------- smoothed Heiken Ashi status

def _pine_smoothed_ha(opens, highs, lows, closes, len1=10, len2=10):
    """A literal port of the TradingView script "Smoothed Heiken Ashi Candles" (jackvmk), bar by bar with na as None:
    returns (o2, c2) of the last bar. Written independently of rsi_alert.smoothed_ha_green on purpose."""
    def pine_ema(src, length):
        out = []
        for i, x in enumerate(src):
            prev = out[i - 1] if i else None
            out.append(x if prev is None else (2.0 / (length + 1)) * x + (1 - 2.0 / (length + 1)) * prev)
        return out
    o, h, l, c = (pine_ema(x, len1) for x in (opens, highs, lows, closes))
    haclose = [(o[i] + h[i] + l[i] + c[i]) / 4 for i in range(len(c))]
    haopen = []
    for i in range(len(c)):
        prev = haopen[i - 1] if i else None                       # haopen[1]
        haopen.append((o[i] + c[i]) / 2 if prev is None else (prev + haclose[i - 1]) / 2)
    return pine_ema(haopen, len2)[-1], pine_ema(haclose, len2)[-1]


class SmoothedHeikenAshiTests(unittest.TestCase):
    def test_it_matches_a_bar_by_bar_port_of_the_pine_script(self):
        greens = reds = 0
        for seed in range(1, 61):
            candles = _ohlc(_walk(seed, 250))
            o2, c2 = _pine_smoothed_ha(candles.opens, candles.highs, candles.lows, list(candles))
            expected = not o2 > c2                                   # col = o2 > c2 ? red : lime
            self.assertEqual(ra.smoothed_ha_green(candles), expected, seed)
            greens, reds = greens + expected, reds + (not expected)
        self.assertGreater(min(greens, reds), 5, "the walks should give both colours")

    def test_a_rising_series_is_green_and_a_falling_one_is_red(self):
        rising = _ohlc([100 * 1.01 ** i for i in range(120)])
        falling = _ohlc([100 * 0.99 ** i for i in range(120)])
        self.assertIs(ra.smoothed_ha_green(rising), True)
        self.assertIs(ra.smoothed_ha_green(falling), False)

    def test_an_equal_open_and_close_is_lime_like_the_script(self):
        flat = ra.Closes([100.0] * 80, [100.0] * 80, False, [100.0] * 80, [100.0] * 80)
        self.assertIs(ra.smoothed_ha_green(flat), True)              # o2 > c2 is false, so lime

    def test_unknown_when_the_candles_are_too_few_or_have_no_open_and_high(self):
        self.assertIsNone(ra.smoothed_ha_green(_ohlc(_walk(5, ra.SHA_MIN_CANDLES - 1))))
        self.assertIsNotNone(ra.smoothed_ha_green(_ohlc(_walk(5, ra.SHA_MIN_CANDLES))))
        self.assertIsNone(ra.smoothed_ha_green(_walk(5, 200)))       # a plain list of closes
        self.assertIsNone(ra.smoothed_ha_green(ra.Closes(_walk(5, 200))))   # closes and lows only

    def test_open_and_high_must_match_the_closes(self):
        with self.assertRaises(ValueError):
            ra.Closes([1.0, 2.0], opens=[1.0])
        with self.assertRaises(ValueError):
            ra.Closes([1.0, 2.0], highs=[1.0, 2.0, 3.0])

    def test_klines_carry_open_and_high_and_drop_the_forming_candle_with_the_rest(self):
        rows = [[0, "10", "12", "9", "11", "5", 59_999, "0", 1, "0", "0", "0"],
                [60_000, "11", "14", "10", "13", "5", 119_999, "0", 1, "0", "0", "0"]]
        raw = json.dumps(rows).encode()
        full = ra.parse_klines(raw, False, now_ms=100_000)           # the second candle is still forming
        self.assertEqual((list(full), full.opens, full.highs, full.lows, full.forming),
                         ([11.0, 13.0], [10.0, 11.0], [12.0, 14.0], [9.0, 10.0], True))
        closed = ra.parse_klines(raw, True, now_ms=100_000)
        self.assertEqual((list(closed), closed.opens, closed.highs, closed.lows, closed.forming),
                         ([11.0], [10.0], [12.0], [9.0], False))

    def test_status_reads_1h_and_30m_and_a_failed_read_is_unknown(self):
        w = watch(interval="4h")
        s = ra.Settings(watches=(w,), use_closed_candle=True, repeat_alerts=True, notify_bark=True, notify_ntfy=False,
                        notify_telegram=False, notify_macos=False)
        seen = []

        def fetch(coin, closed):
            seen.append((coin.interval, closed))
            if coin.interval == "30m":
                raise ra.FetchError("down")
            return _ohlc([100 * 1.01 ** i for i in range(120)])
        self.assertEqual(ra.sha_status(w, s, fetch), {"1h": True, "30m": None})
        self.assertEqual(sorted(seen), [("1h", True), ("30m", True)])   # only those two, with the closed-candle setting


if __name__ == "__main__":
    unittest.main()
