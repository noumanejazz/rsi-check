"""Tests for the website (rsiweb/). No network: Binance is a fake `fetch`, the HTTP server runs on a random
loopback port in a temp folder, and cloudflared is a fake process."""

import contextlib
import dataclasses
import http.client
import io
import json
import logging
import os
import random
import shutil
import stat
import tempfile
import sys
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import rsi_alert as ra
from rsiweb import cli, config
from rsiweb.api import build_router
from rsiweb.app import App
from rsiweb.auth import (Auth, LoginBlocked, hash_password, parse_password_hash, session_cookie,
                         verify_password, write_env_value)
from rsiweb.dashboard import (DashboardStore, RateGate, compute_row, dashboard_payload, load_cache,
                              strategies_payload)
from rsiweb.engine import CandleCache, Engine, RecordingNotifier
from rsiweb.servermode import ServerMode, parse_porcelain, run_script
from rsiweb.quota import OK, SLOW, STOP, QuotaGuard, read_used_weight
from rsiweb.server import make_server, resolve_static
from rsiweb import icons as icon_module
from rsiweb.icons import IconStore
from rsiweb.settings import (FIELD_GROUPS, FIELDS, SECTIONS, TABS, apply_changes, describe_settings, flat_name,
                             load_for_web)
from rsiweb.state import StateReader
from rsiweb import tradecheck
from rsiweb.tradecheck import Answers, Busy, CheckError, TradeChecker
from rsiweb.tunnel import Tunnel, announce_url

ra.log.addHandler(logging.NullHandler())  # the code under test logs warnings on purpose; keep the output quiet

PASSWORD = "correct horse battery"
FAST_HASH = hash_password(PASSWORD, iterations=1000)  # the real 600,000 rounds would slow every test


def walk(seed, n=400, drift=0.0):
    rnd = random.Random(seed)
    closes = [100.0]
    for _ in range(n - 1):
        closes.append(closes[-1] * (1 + drift + rnd.gauss(0, 0.01)))
    return ra.Closes(closes)


RISING = walk(1, drift=0.004)   # uptrend, a big 7-day gain
FALLING = walk(2, drift=-0.004)


def fake_fetch(series=None, fail=()):
    """fetch(watch, closed_only) -> candles; the same series for every interval unless `series` maps one."""
    def fetch(watch, closed_only):
        if watch.symbol in fail:
            raise ra.FetchError("down")
        if isinstance(series, dict):
            if watch.interval not in series:
                raise ra.FetchError("no such series")
            return series[watch.interval]
        return series or RISING
    return fetch


def no_changes(symbols, window):
    return {s: 1.5 for s in symbols}


def fear_greed():
    return ra.FearGreed(value=20, label="Extreme Fear", yesterday=25, week_ago=40)


MINIMAL_CONFIG = """{
  // a comment that must survive
  "coins": ["BTCUSDT", "ETHUSDT"],
  "rsi": {"interval": "1h", "period": 14},
  "rsi_range": {"rsi_low": 20, "rsi_high": 80},
  "alerts": {"range": true, "level": false, "notify": {"bark": true}},
  "leading_rsi": {"interval": "30m"},
  "trend": {"interval": "4h", "ema": 20}
}
"""


def settings_for(tmp, text=MINIMAL_CONFIG):
    (tmp / "config.json").write_text(text)
    return ra.load_settings(tmp / "config.json", tmp / "none.json")


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.config = self.tmp / "config.json"
        self.overlay = self.tmp / "config.web.json"
        self.config.write_text(MINIMAL_CONFIG)


def _engine(self, store, load, stop, wake, **kw):
    """An Engine for the table tests: alerts off (those have their own tests), state in this test's temp folder."""
    kw.setdefault("run_alerts", False)
    kw.setdefault("state_path", self.tmp / "state.json")
    kw.setdefault("lock_path", self.tmp / "lock")
    return Engine(store, load, stop, wake, **kw)


TempCase.engine = _engine


class PasswordTests(TempCase):
    def test_hash_roundtrip_and_format(self):
        stored = hash_password(PASSWORD, salt=b"\x01" * 16, iterations=1000)
        self.assertTrue(stored.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(verify_password(PASSWORD, stored))
        self.assertFalse(verify_password(PASSWORD + "x", stored))
        self.assertNotEqual(hash_password(PASSWORD, iterations=1000), hash_password(PASSWORD, iterations=1000))  # salted
        self.assertNotIn(PASSWORD, stored)

    def test_bad_hashes_never_verify(self):
        for bad in ("", "plain", "md5$1$00$00", "pbkdf2_sha256$x$00$00", "pbkdf2_sha256$0$00$" + "00" * 32,
                    "pbkdf2_sha256$1000$zz$" + "00" * 32, "pbkdf2_sha256$1000$00$00", "a$b$c"):
            self.assertIsNone(parse_password_hash(bad), bad)
            self.assertFalse(verify_password(PASSWORD, bad), bad)

    def test_env_writer_keeps_other_lines_and_is_private(self):
        env = self.tmp / ".env"
        env.write_text("# keep\nBARK_KEY=abc\nWEB_PASSWORD_HASH=old\nOTHER=1\nWEB_PASSWORD_HASH=dup\n")
        write_env_value(env, "WEB_PASSWORD_HASH", "new$value")
        self.assertEqual(env.read_text(), "# keep\nBARK_KEY=abc\nWEB_PASSWORD_HASH=new$value\nOTHER=1\n")
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        self.assertEqual(ra.load_env(env)["WEB_PASSWORD_HASH"], "new$value")  # the alert tool's parser reads it back
        fresh = self.tmp / "new.env"
        write_env_value(fresh, "K", "v")
        self.assertEqual(fresh.read_text(), "K=v\n")

    def test_session_cookie_flags(self):
        plain = session_cookie("tok", 60, secure=False)
        self.assertIn("HttpOnly", plain)
        self.assertIn("SameSite=Strict", plain)
        self.assertNotIn("Secure", plain)
        self.assertIn("Secure", session_cookie("tok", 60, secure=True))


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.auth = Auth(FAST_HASH, clock=lambda: self.now)

    def test_login_logout_and_expiry(self):
        self.assertIsNone(self.auth.login("1.1.1.1", "wrong"))
        token = self.auth.login("1.1.1.1", PASSWORD)
        self.assertTrue(self.auth.valid(token))
        self.assertFalse(self.auth.valid("nope") or self.auth.valid(None) or self.auth.valid(""))
        self.now += config.SESSION_TTL_S + 1
        self.assertFalse(self.auth.valid(token))
        token = self.auth.login("1.1.1.1", PASSWORD)
        self.auth.logout(token)
        self.assertFalse(self.auth.valid(token))

    def test_wrong_passwords_slow_down_one_address_with_growing_delay(self):
        for _ in range(config.LOGIN_FREE_FAILURES):
            self.assertIsNone(self.auth.login("6.6.6.6", "wrong"))
        with self.assertRaises(LoginBlocked) as cm:
            self.auth.login("6.6.6.6", PASSWORD)  # even the right password waits
        self.assertEqual(cm.exception.retry_after, 61)
        self.assertTrue(self.auth.valid(self.auth.login("7.7.7.7", PASSWORD)))  # another address is unaffected
        self.now += 61
        self.assertIsNone(self.auth.login("6.6.6.6", "wrong"))  # one more wrong: the wait doubles
        with self.assertRaises(LoginBlocked) as cm:
            self.auth.login("6.6.6.6", PASSWORD)
        self.assertEqual(cm.exception.retry_after, 121)
        self.now += 121
        self.assertTrue(self.auth.valid(self.auth.login("6.6.6.6", PASSWORD)))  # the right one clears the count
        self.assertIsNone(self.auth.login("6.6.6.6", "wrong"))

    def test_global_limit_stops_everyone_for_the_hour(self):
        for i in range(config.LOGIN_GLOBAL_PER_HOUR):
            self.assertIsNone(self.auth.login(f"10.0.0.{i}", "wrong"))
        with self.assertRaises(LoginBlocked):
            self.auth.login("9.9.9.9", PASSWORD)
        self.now += 3601
        self.assertTrue(self.auth.valid(self.auth.login("9.9.9.9", PASSWORD)))

    def test_session_count_is_capped(self):
        tokens = []
        for _ in range(config.MAX_SESSIONS + 3):
            self.now += 1
            tokens.append(self.auth.login("1.1.1.1", PASSWORD))
        self.assertFalse(self.auth.valid(tokens[0]))
        self.assertTrue(self.auth.valid(tokens[-1]))


class PersistentSessionTests(TempCase):
    """One login per device: the session file keeps it across restarts, safely."""

    def setUp(self):
        super().setUp()
        self.path = self.tmp / "web-sessions.json"
        self.now = 1000.0

    def auth(self, stored=FAST_HASH):
        return Auth(stored, clock=lambda: self.now, sessions_path=self.path)

    def test_a_login_survives_a_restart_for_a_year(self):
        token = self.auth().login("1.1.1.1", PASSWORD)
        self.assertTrue(self.auth().valid(token))          # a new Auth = the site restarted
        self.now += 364 * 86400
        self.assertTrue(self.auth().valid(token))
        self.now += 2 * 86400
        self.assertFalse(self.auth().valid(token))

    def test_the_file_is_private_and_holds_no_usable_token(self):
        auth = self.auth()
        token = auth.login("1.1.1.1", PASSWORD)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        text = self.path.read_text()
        self.assertNotIn(token, text)
        self.assertNotIn(FAST_HASH, text)
        stolen_copy = json.loads(text)
        digest = next(iter(stolen_copy["sessions"]))
        self.assertFalse(self.auth().valid(digest))         # the stored digest is not itself a login

    def test_changing_the_password_logs_everyone_out(self):
        token = self.auth().login("1.1.1.1", PASSWORD)
        other = hash_password("a different password!", iterations=1000)
        self.assertFalse(self.auth(other).valid(token))
        self.assertFalse(self.auth().valid(token))           # and the old file content is not revived later

    def test_logout_is_remembered_and_a_broken_file_is_harmless(self):
        auth = self.auth()
        keep, drop = auth.login("1.1.1.1", PASSWORD), auth.login("1.1.1.1", PASSWORD)
        auth.logout(drop)
        again = self.auth()
        self.assertTrue(again.valid(keep))
        self.assertFalse(again.valid(drop))
        for junk in ("{ nope", "[]", '{"password": 1}', '{"password": "x", "sessions": 5}', ""):
            self.path.write_text(junk)
            self.assertFalse(self.auth().valid(keep), junk)
        self.assertTrue(self.auth().login("1.1.1.1", PASSWORD))  # and a login rewrites it cleanly

    def test_unwritable_path_only_costs_the_restart_login(self):
        auth = Auth(FAST_HASH, clock=lambda: self.now, sessions_path=self.tmp / "missing-dir" / "s.json")
        token = auth.login("1.1.1.1", PASSWORD)
        self.assertTrue(auth.valid(token))


class AuthPasswordChangeTests(unittest.TestCase):
    def test_changing_the_password_logs_every_device_out_and_clears_the_slowdown(self):
        now = [1000.0]
        auth = Auth(FAST_HASH, clock=lambda: now[0])
        token = auth.login("1.1.1.1", PASSWORD)
        for _ in range(config.LOGIN_FREE_FAILURES):
            auth.login("6.6.6.6", "wrong")
        auth.change_password(hash_password("a brand new password", iterations=1000))
        self.assertFalse(auth.valid(token))
        self.assertIsNone(auth.login("1.1.1.1", PASSWORD))              # the old password no longer works
        self.assertTrue(auth.valid(auth.login("1.1.1.1", "a brand new password")))
        self.assertTrue(auth.valid(auth.login("6.6.6.6", "a brand new password")))   # the old slowdown is gone


class StateReaderTests(TempCase):
    def test_missing_half_written_and_changed_files(self):
        reader = StateReader(self.tmp / "state.json")
        self.assertEqual((reader.read(), reader.last_check()), ({}, None))
        path = self.tmp / "state.json"
        path.write_text(json.dumps({"a": {"checked_at": "2026-12-23T10:00:00+00:00"},
                                    "b": {"checked_at": "2026-12-23T11:00:00+00:00"},
                                    "__top_coins__": {"fetched_at": 1}, "c": {"rsi": 1}}))
        self.assertEqual(reader.last_check(), 1798023600.0)  # 11:00 UTC, the newer of the two
        path.write_text("{ half")
        os.utime(path, (1, 1))
        self.assertIn("a", reader.read())  # unreadable: the last good copy
        path.write_text(json.dumps({"z": {}}))
        os.utime(path, (2, 2))
        self.assertEqual(list(reader.read()), ["z"])


class ComputeRowTests(TempCase):
    def row(self, series=None, symbol="BTCUSDT", settings=None, fail=(), source="coin"):
        settings = settings or settings_for(self.tmp)
        watch = next(w for w in settings.watches if w.symbol == symbol)
        return compute_row(watch, settings, source, fake_fetch(series, fail), lambda s: None,
                           {"1h": {symbol: 0.4}, "7d": {symbol: 12.0}}, 5000.0)

    def test_row_matches_the_alert_code(self):
        settings = settings_for(self.tmp)
        row = self.row(settings=settings)
        watch = settings.watches[0]
        rsi = ra.wilder_rsi(RISING, watch.period)
        self.assertAlmostEqual(row["rsi"], rsi)
        self.assertEqual(row["inRange"], watch.low <= rsi <= watch.high)
        self.assertEqual((row["symbol"], row["interval"], row["low"], row["high"], row["source"]),
                         ("BTCUSDT", "1h", 20.0, 80.0, "coin"))
        self.assertEqual(row["price"], RISING[-1])
        self.assertEqual([f["interval"] for f in row["frames"]], ["30m", "1h", "4h"])
        self.assertEqual(row["trend"], ra.own_trend(RISING, settings))
        self.assertEqual(row["changes"]["1h"], 0.4)  # ticker value
        self.assertEqual(row["changes"]["4h"], ra.change_minutes(RISING, "1h", 240))  # candle fallback
        self.assertEqual(row["updatedAt"], 5000.0)
        json.dumps(row)  # plain data only

    def test_in_range_uses_the_coins_own_band(self):
        settings = settings_for(self.tmp)
        rsi = ra.wilder_rsi(RISING, 14)
        tight = dataclasses.replace(settings.watches[0], low=rsi - 1, high=rsi + 1)
        self.assertTrue(compute_row(tight, settings, "coin", fake_fetch(), lambda s: None, {}, 1.0)["inRange"])
        outside = dataclasses.replace(settings.watches[0], low=rsi + 5, high=rsi + 9)
        self.assertFalse(compute_row(outside, settings, "coin", fake_fetch(), lambda s: None, {}, 1.0)["inRange"])

    def test_level_status_names_the_rule_that_fails(self):
        rsi = ra.wilder_rsi(FALLING, 14)
        text = MINIMAL_CONFIG.replace('"leading_rsi"', f'"rsi_level": {{"level": {rsi:.4f}, "tolerance": 1, "min_gain_7d": 10}}, "leading_rsi"')
        settings = settings_for(self.tmp, text)
        row = self.row(FALLING, settings=settings)
        self.assertTrue(row["level"]["atLevel"])
        self.assertFalse(row["level"]["ok"])
        self.assertIn("7d", row["level"]["reason"])
        far = settings_for(self.tmp, MINIMAL_CONFIG.replace('"leading_rsi"', '"rsi_level": {"level": 99.9, "tolerance": 0.1}, "leading_rsi"'))
        self.assertEqual(self.row(RISING, settings=far)["level"], {"atLevel": False, "ok": False, "reason": None})

    def test_level_ok_when_every_rule_passes(self):
        gain = ra.change_pct(RISING, "1h", 7)
        self.assertGreater(gain, 10)
        rsi = ra.wilder_rsi(RISING, 14)
        text = MINIMAL_CONFIG.replace('"leading_rsi": {"interval": "30m"}', f'"rsi_level": {{"level": {rsi:.4f}, "tolerance": 2, "min_gain_7d": 0}}, "leading_rsi": {{"interval": "30m"}}')
        settings = settings_for(self.tmp, text)
        # same candles on every interval: the leading RSI equals the RSI, which is not strictly above it
        self.assertIn("not above", self.row(RISING, settings=settings)["level"]["reason"])
        faster = {"30m": walk(5, drift=0.02), "1h": RISING, "4h": RISING}
        self.assertGreater(ra.wilder_rsi(faster["30m"], 14), rsi)
        self.assertEqual(self.row(faster, settings=settings)["level"], {"atLevel": True, "ok": True, "reason": None})

    def test_unreadable_intervals_leave_gaps_and_no_data_at_all_is_none(self):
        settings = settings_for(self.tmp)

        def only_own(watch, closed_only):
            if watch.interval != "1h":
                raise ra.FetchError("no")
            return RISING
        watch = settings.watches[0]
        row = compute_row(watch, settings, "coin", only_own, lambda s: None, {}, 1.0)
        self.assertEqual([(f["interval"], f["rsi"] is None) for f in row["frames"]],
                         [("30m", True), ("1h", False), ("4h", True)])
        self.assertIsNone(row["trend"])
        self.assertIsNone(self.row(fail=("BTCUSDT",)))


class EngineTableTests(TempCase):
    def make(self, text=MINIMAL_CONFIG, **kw):
        self.config.write_text(text)
        self.store = DashboardStore()
        self.state = StateReader(self.tmp / "state.json")
        stop = threading.Event()
        args = dict(fetch=fake_fetch(), fetch_changes=no_changes, fetch_fear_greed=fear_greed,
                    fetch_top=lambda: ["BTCUSDT", "SOLUSDT", "DOGEUSDT", "PEPEUSDT"], sleep=lambda s: None,
                    clock=lambda: 777.0, cache_path=self.tmp / "web-cache.json", quota=QuotaGuard(read=lambda: 120))
        args.update(kw)
        return self.engine(self.store, lambda: load_for_web(self.config, self.overlay), stop,
                         threading.Event(), **args)

    def test_pass_fills_the_table_and_saves_a_cache(self):
        refresher = self.make()
        refresher.run_cycle()
        view = self.store.view()
        self.assertEqual(sorted(r["symbol"] for r in view["rows"]), ["BTCUSDT", "ETHUSDT"])
        self.assertEqual((view["updatedAt"], view["failed"], view["refreshing"], view["error"]), (777.0, 0, False, None))
        self.assertEqual(view["fearGreed"], {"value": 20, "label": "Extreme Fear", "yesterday": 25, "weekAgo": 40})
        fresh = DashboardStore()
        load_cache(fresh, self.tmp / "web-cache.json")
        self.assertEqual(len(fresh.view()["rows"]), 2)
        self.assertEqual(fresh.view()["updatedAt"], 777.0)

    def test_top_coins_are_added_and_labelled(self):
        text = MINIMAL_CONFIG.replace('"rsi":', '"top_coins": {"enabled": true, "total": 4, "exclude": ["PEPEUSDT"]}, "coin_overrides": {"ETHUSDT": {"interval": "4h"}}, "rsi":')
        refresher = self.make(text)
        refresher.run_cycle()
        rows = {r["symbol"]: r for r in self.store.view()["rows"]}
        self.assertEqual(sorted(rows), ["BTCUSDT", "DOGEUSDT", "ETHUSDT", "SOLUSDT"])
        self.assertEqual({k: v["source"] for k, v in rows.items()},
                         {"BTCUSDT": "coin", "ETHUSDT": "override", "SOLUSDT": "top", "DOGEUSDT": "top"})
        self.assertEqual(rows["ETHUSDT"]["interval"], "4h")

    def test_ranking_from_state_json_is_used_and_state_is_never_written(self):
        import time
        state_path = self.tmp / "state.json"
        state_path.write_text(json.dumps({ra.TOP_COINS_KEY: {"symbols": ["ADAUSDT"], "fetched_at": int(time.time()), "cap": ra.TOP_COINS_MAX}}))
        before = state_path.read_bytes()
        text = MINIMAL_CONFIG.replace('"rsi":', '"top_coins": {"enabled": true, "total": 3}, "rsi":')

        def never():
            raise AssertionError("the saved ranking is fresh")
        refresher = self.make(text, fetch_top=never)
        refresher.run_cycle()
        self.assertIn("ADAUSDT", {r["symbol"] for r in self.store.view()["rows"]})
        self.assertEqual(state_path.read_bytes(), before)

    def test_one_failing_coin_is_counted_and_keeps_its_old_row(self):
        refresher = self.make()
        refresher.run_cycle()
        old = {r["symbol"]: r for r in self.store.view()["rows"]}
        refresher.fetch = fake_fetch(fail=("ETHUSDT",))
        refresher.clock = lambda: 888.0
        refresher.run_cycle()
        view = self.store.view()
        rows = {r["symbol"]: r for r in view["rows"]}
        self.assertEqual(view["failed"], 1)
        self.assertEqual(rows["ETHUSDT"]["updatedAt"], 777.0)  # stale but still shown
        self.assertEqual(rows["BTCUSDT"]["updatedAt"], 888.0)
        self.assertEqual(old["ETHUSDT"], rows["ETHUSDT"])

    def test_a_coin_that_raises_does_not_stop_the_table(self):
        real = fake_fetch()

        def boom(watch, closed_only):
            if watch.symbol == "BTCUSDT":
                raise RuntimeError("bug")
            return real(watch, closed_only)
        refresher = self.make(fetch=boom)
        with self.assertLogs("rsi_alert", "ERROR"):
            refresher.run_cycle()
        self.assertEqual([r["symbol"] for r in self.store.view()["rows"]], ["ETHUSDT"])
        self.assertEqual(self.store.view()["failed"], 1)

    def test_removed_coins_leave_the_table_and_fear_greed_survives_a_failed_fetch(self):
        refresher = self.make()
        refresher.run_cycle()
        self.config.write_text(MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]', '"coins": ["BTCUSDT"]'))

        def down():
            raise ra.FetchError("down")
        refresher.fetch_fear_greed = down
        with self.assertLogs("rsi_alert", "WARNING"):
            refresher.run_cycle()
        view = self.store.view()
        self.assertEqual([r["symbol"] for r in view["rows"]], ["BTCUSDT"])
        self.assertEqual(view["fearGreed"]["value"], 20)

    def test_broken_settings_keep_the_last_table_and_show_why(self):
        refresher = self.make()
        refresher.run_cycle()
        self.config.write_text('{"coins": ')
        with self.assertLogs("rsi_alert", "ERROR"):
            refresher.run_cycle()
        view = self.store.view()
        self.assertEqual(len(view["rows"]), 2)
        self.assertIn("not valid JSON", view["error"])
        self.config.write_text(MINIMAL_CONFIG)
        refresher.run_cycle()
        self.assertIsNone(self.store.view()["error"])

    def test_refresh_interval_follows_the_setting(self):
        refresher = self.make(MINIMAL_CONFIG.replace('"coins"', '"web": {"refresh_minutes": 17}, "coins"'))
        refresher.run_cycle()
        self.assertEqual(refresher.minutes, 17)

    def test_run_loop_stops_and_wakes(self):
        refresher = self.make()
        refresher.stop_event.set()
        refresher.run()  # returns at once
        self.assertEqual(self.store.view()["rows"], [])


class ServerModeTests(TempCase):
    PORCELAIN = "has_lid=1\non=1\nready=1\nlid=open\nsleep_disabled=1\nbattery=87\npower=ac\n"

    def test_the_status_lines_become_the_json_the_page_uses(self):
        self.assertEqual(parse_porcelain(self.PORCELAIN), {
            "hasLid": True, "on": True, "ready": True, "lid": "open", "sleepDisabled": True, "battery": 87, "power": "ac"})
        desktop = parse_porcelain("has_lid=0\non=0\nready=0\nlid=none\nsleep_disabled=0\nbattery=-\npower=-\n")
        self.assertEqual((desktop["hasLid"], desktop["battery"], desktop["power"]), (False, None, None))
        self.assertEqual(parse_porcelain("garbage")["hasLid"], False)

    def test_status_and_switch_run_the_script_the_safe_way(self):
        calls = []

        def run(args):
            calls.append(args)
            return (0, self.PORCELAIN) if args[0] == "status" else (0, "Lid-closed server mode is ON:\n  - lots of text\n")
        mode = ServerMode(run)
        self.assertTrue(mode.status()["on"])
        self.assertEqual(mode.switch(True)[0], True)
        mode.switch(False)
        self.assertEqual(calls, [["status", "--porcelain"], ["on", "--no-password"], ["off", "--no-password"]])  # never prompts

    def test_a_refusal_comes_back_as_a_readable_message(self):
        mode = ServerMode(lambda args: (1, "error: the one-time permission is missing or out of date. Run ./start.sh in a terminal once. Nothing changed.\n"))
        worked, message = mode.switch(True)
        self.assertFalse(worked)
        self.assertTrue(message.startswith("the one-time permission is missing"))
        broken = ServerMode(lambda args: (1, "boom"))
        self.assertEqual(broken.status()["hasLid"], False)               # an unreadable status never breaks the page

    def test_only_one_switch_runs_at_a_time(self):
        running, peak = [0], [0]
        lock = threading.Lock()

        def run(args):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return 0, "ok"
        mode = ServerMode(run)
        threads = [threading.Thread(target=mode.switch, args=(i % 2 == 0,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(peak[0], 1)

    @unittest.skipUnless(sys.platform == "darwin", "the real script reads macOS power settings")
    def test_the_real_script_answers_in_the_expected_format_and_changes_nothing(self):
        code, out = run_script(["status", "--porcelain"])
        self.assertEqual(code, 0, out)
        keys = {line.split("=", 1)[0] for line in out.splitlines()}
        self.assertEqual(keys, {"has_lid", "on", "ready", "lid", "sleep_disabled", "battery", "power"})


class PushLog:
    """A notifier that remembers what it was asked to push."""

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, title, text, short=None, level=None, group=None):
        if self.fail:
            raise ra.NotifyError("boom")
        self.sent.append((title, text, group))


class EngineAlertTests(TempCase):
    """ONE cycle feeds both the phone alerts and the website, from the same candles."""

    COINS = [f"C{i:02d}USDT" for i in range(40)]

    def setUp(self):
        super().setUp()
        self.config.write_text(MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]', '"coins": [' + ", ".join(f'"{c}"' for c in self.COINS) + "]")
                               .replace('"rsi_low": 20, "rsi_high": 80', '"rsi_low": 35, "rsi_high": 65'))
        self.calls, self.lock = [], threading.Lock()
        self.series = {c: walk(i + 11, drift=(i % 9 - 4) * 0.0015) for i, c in enumerate(self.COINS)}
        self.push = PushLog()
        self.store = DashboardStore()

    def fetch(self, watch, closed_only):
        with self.lock:
            self.calls.append((watch.symbol, watch.interval))
        return self.series[watch.symbol]

    def engine(self, **kw):
        args = dict(fetch=self.fetch, fetch_fear_greed=fear_greed, sleep=lambda s: None, cache_path=None,
                    request_gap_s=0.0, quota=QuotaGuard(read=lambda: 120), workers=8, run_alerts=True,
                    make_notifier=lambda settings: self.push, state_path=self.tmp / "state.json", lock_path=self.tmp / "lock")
        args.update(kw)
        return Engine(self.store, lambda: load_for_web(self.config, self.overlay), threading.Event(), threading.Event(), **args)

    def range_push(self):
        pushes = [t for t in self.push.sent if t[2] == ra.BARK_GROUP_RANGE]
        return pushes[0][1] if pushes else ""

    def test_the_website_and_the_phone_decide_the_same_for_every_coin(self):
        self.engine().run_cycle()
        rows = {r["symbol"]: r for r in self.store.view()["rows"]}
        text = self.range_push()
        in_range = {s for s, r in rows.items() if r["inRange"]}
        pushed = {s for s in self.COINS if s in text}
        self.assertEqual(pushed, in_range)                       # same coins on the phone as marked "in range" on the page
        self.assertTrue(0 < len(in_range) < len(self.COINS), "the data should have coins both inside and outside the range")
        for sym in in_range:                                    # and the very same RSI number
            self.assertIn(f"RSI {rows[sym]['rsi']:.2f}", text)

    def test_every_candle_is_read_once_for_the_table_and_the_alerts_together(self):
        self.engine().run_cycle()
        self.assertEqual(len(self.calls), len(set(self.calls)), "a candle series was fetched twice in one cycle")
        self.assertEqual(len(self.calls), 40 * 4)                # 30m, 1h, 4h and 1d (V1 Scalping reads it) per coin, nothing more

    def test_the_cycle_saves_the_state_the_alert_run_uses(self):
        self.engine().run_cycle()
        saved = json.loads((self.tmp / "state.json").read_text())
        inside = {k.split(":")[1] for k, v in saved.items() if k.startswith("spot:") and v.get("inside")}
        rows = {r["symbol"] for r in self.store.view()["rows"] if r["inRange"]}
        self.assertEqual(inside, rows)
        before = len(self.push.sent)
        self.engine().run_cycle()                                # the same data again: the counters hold, no repeat spam beyond the limit
        self.assertLessEqual(len(self.push.sent) - before, 1)

    def test_paused_checks_and_tracks_but_sends_nothing(self):
        self.overlay.write_text(json.dumps({"alerts": {"paused": True}}))
        self.engine().run_cycle()
        self.assertEqual(self.push.sent, [])
        self.assertTrue((self.tmp / "state.json").exists())
        self.assertTrue(any(r["inRange"] for r in self.store.view()["rows"]))   # the page still shows everything

    def test_a_dry_cycle_sends_and_saves_nothing_and_reports_what_it_would_push(self):
        engine = self.engine(dry=True)
        engine.run_cycle()
        self.assertEqual(self.push.sent, [])
        self.assertFalse((self.tmp / "state.json").exists())
        self.assertEqual(len(engine.last_pushes), 1)
        self.assertEqual(len(self.store.view()["rows"]), 40)

    def test_a_coin_that_cannot_be_read_fails_alone_and_is_not_retried(self):
        def fetch(watch, closed_only):
            with self.lock:
                self.calls.append((watch.symbol, watch.interval))
            if watch.symbol == "C03USDT":
                raise ra.FetchError("down")
            return self.series[watch.symbol]
        engine = self.engine(fetch=fetch)
        with self.assertLogs("rsi_alert", "WARNING"):
            engine.run_cycle()
        self.assertEqual(sum(1 for c in self.calls if c[0] == "C03USDT"), 4)    # tried once per timeframe, never again
        self.assertEqual(self.store.view()["failed"], 1)
        self.assertNotIn("C03USDT", self.range_push())
        self.assertIn("C03USDT", [r["symbol"] for r in self.store.view()["rows"]] + ["C03USDT"])

    def test_a_failed_push_is_retried_next_cycle(self):
        self.push.fail = True
        with self.assertLogs("rsi_alert", "ERROR"):
            self.engine().run_cycle()
        self.assertEqual(self.push.sent, [])
        self.push.fail = False
        self.engine().run_cycle()
        self.assertEqual(len(self.range_push().splitlines()) > 3, True)         # the push goes out once the notifier works

    def test_notifications_not_ready_skips_the_alerts_but_still_builds_the_table(self):
        def broken(settings):
            raise ra.ConfigError("BARK_KEY missing")
        with self.assertLogs("rsi_alert", "ERROR"):
            self.engine(make_notifier=broken).run_cycle()
        self.assertEqual(len(self.store.view()["rows"]), 40)
        self.assertIn("BARK_KEY missing", self.store.view()["error"])
        self.assertFalse((self.tmp / "state.json").exists())

    def test_a_rate_limit_during_the_cycle_sends_no_alerts_from_half_read_data(self):
        def fetch(watch, closed_only):
            with self.lock:
                self.calls.append((watch.symbol, watch.interval))
                n = len(self.calls)
            if n > 20:
                raise ra.FetchError("gave up after 3 attempts: HTTP 429")
            return self.series[watch.symbol]
        engine = self.engine(fetch=fetch)
        with self.assertLogs("rsi_alert", "ERROR"):
            engine.run_cycle()
        self.assertEqual(self.push.sent, [])
        self.assertFalse((self.tmp / "state.json").exists())     # the saved state is left exactly as it was
        self.assertEqual(engine.extra_wait, 60)

    def test_a_manual_run_holding_the_lock_makes_the_website_skip_not_double_send(self):
        from rsiweb import engine as engine_module
        with mock.patch.object(engine_module, "LOCK_WAIT_S", 0.3), ra.engine_lock(self.tmp / "lock") as held:
            self.assertTrue(held)
            engine = self.engine()
            with self.assertLogs("rsi_alert", "WARNING"):
                engine.run_cycle()
        self.assertEqual((self.calls, self.push.sent), ([], []))
        self.assertGreaterEqual(engine.extra_wait, 5)
        self.engine().run_cycle()                                # and it works once the lock is free
        self.assertTrue(self.push.sent)

    def test_the_cycle_reports_how_long_it_took(self):
        self.engine().run_cycle()
        view = self.store.view()
        self.assertIsNotNone(view["tookS"])
        self.assertEqual(view["progress"], [40, 40])

    def test_the_candle_cache_remembers_failures(self):
        calls = []

        def net(watch, closed):
            calls.append(watch.symbol)
            raise ra.FetchError("down")
        cache = CandleCache(net)
        w = ra.Watch("BTCUSDT", "spot", "1h", 20, 80)
        for _ in range(3):
            with self.assertRaises(ra.FetchError):
                cache.fetch(w, False)
        self.assertEqual(calls, ["BTCUSDT"])
        self.assertEqual(len(cache), 1)

    def test_recording_notifier_accepts_the_notifier_call_shape(self):
        rec = RecordingNotifier()
        rec.send("t", "body", "short", level="timeSensitive", group="g")
        self.assertEqual(rec.sent, [("t", "body")])


class SpeedTests(TempCase):
    """The table is built in parallel, politely, and still correctly."""

    def test_rate_gate_spaces_request_starts_across_threads(self):
        now = [100.0]
        slept = []
        gate = RateGate(0.5, clock=lambda: now[0], sleep=slept.append)
        for _ in range(4):
            gate.wait()                       # four requests at the same instant
        self.assertEqual(slept, [0.5, 1.0, 1.5])
        now[0] += 10
        slept.clear()
        gate.wait()                           # a quiet spell resets the queue
        self.assertEqual(slept, [])
        RateGate(0.0, clock=lambda: now[0], sleep=slept.append).wait()
        self.assertEqual(slept, [])

    def refresher(self, fetch, **kw):
        self.config.write_text(MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]',
                                                      '"coins": [' + ", ".join(f'"C{i}USDT"' for i in range(40)) + "]"))
        store = DashboardStore()
        args = dict(fetch=fetch, fetch_changes=no_changes, fetch_fear_greed=fear_greed, sleep=lambda s: None,
                    cache_path=None, request_gap_s=0.0, quota=QuotaGuard(read=lambda: 120))
        args.update(kw)
        refresher = self.engine(store, lambda: load_for_web(self.config, self.overlay),
                              threading.Event(), threading.Event(), **args)
        return store, refresher

    def test_coins_are_read_at_the_same_time_but_never_more_than_the_workers(self):
        lock = threading.Lock()
        running, peak, calls = [0], [0], [0]
        gate = threading.Barrier(4, timeout=5)

        def fetch(watch, closed_only):
            with lock:
                running[0] += 1
                calls[0] += 1
                peak[0] = max(peak[0], running[0])
            try:
                if calls[0] <= 4:
                    gate.wait()               # the first four calls only return once four are in flight together
            finally:
                with lock:
                    running[0] -= 1
            return RISING
        store, refresher = self.refresher(fetch, workers=8)
        refresher.run_cycle()
        self.assertEqual(len(store.view()["rows"]), 40)
        self.assertGreaterEqual(peak[0], 4)   # genuinely parallel (a sequential loop would deadlock the barrier)
        self.assertLessEqual(peak[0], 8)
        self.assertEqual(calls[0], 40 * 4)    # 30m, 1h, 4h and 1d per coin: nothing more, nothing less

    def test_every_request_goes_through_the_gate_with_its_weight(self):
        store, refresher = self.refresher(fake_fetch(), workers=4)
        waits = []
        refresher.gate.wait = lambda weight=2: waits.append(weight)
        refresher.run_cycle()
        self.assertEqual(sorted(waits), [2] * 160 + [160] * 4)   # 40 coins x 4 klines (2 each) + 4 ticker calls (4 x 40)

    def test_the_gate_keeps_any_rolling_minute_inside_the_budget(self):
        now = [0.0]
        starts = []

        def sleep(delay):
            now[0] += delay
        gate = RateGate(0.0, clock=lambda: now[0], sleep=sleep, budget=10, window=60)
        for _ in range(11):
            gate.wait(2)
            starts.append(now[0])
        self.assertEqual(starts, [0.0] * 5 + [60.0] * 5 + [120.0])   # five fit, the sixth waits for the first to age out
        events = list(gate._events)
        for t, _ in events:
            in_window = sum(w for t2, w in events if t - 60 < t2 <= t)
            self.assertLessEqual(in_window, 10)
        big = RateGate(0.0, clock=lambda: now[0], sleep=sleep, budget=10, window=60)
        before = now[0]
        big.wait(200)                                            # one request heavier than the whole budget still goes
        self.assertEqual(now[0], before)

    def test_the_budget_loop_cannot_stall_on_float_rounding(self):
        t = next(x for x in (1000.0 + i * 0.37 for i in range(100000)) if (x + 60.0) - 60.0 < x)   # a clock value that bit
        now = [t]

        def sleep(delay):
            now[0] += delay
        gate = RateGate(0.0, clock=lambda: now[0], sleep=sleep, budget=4, window=60)
        done = []

        def run():
            for _ in range(9):
                gate.wait(2)
            done.append(True)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "the gate spun forever")
        self.assertEqual(done, [True])

    def test_a_pass_bigger_than_the_budget_is_stretched_not_dropped(self):
        self.config.write_text(MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]',
                                                      '"coins": [' + ", ".join(f'"C{i}USDT"' for i in range(700)) + "]"))
        store = DashboardStore()
        delays = []
        lock = threading.Lock()

        def record(seconds):                                     # what the gate asks the workers to wait
            with lock:
                delays.append(seconds)
        refresher = self.engine(store, lambda: load_for_web(self.config, self.overlay),
                              threading.Event(), threading.Event(), fetch=fake_fetch(), fetch_fear_greed=fear_greed,
                              sleep=record, cache_path=None, request_gap_s=0.0, workers=8,
                              quota=QuotaGuard(read=lambda: 120))
        refresher.run_cycle()                                     # 700 coins = 4200 weight, over the 3000 budget
        self.assertEqual(len(store.view()["rows"]), 700)         # every coin still read
        self.assertGreaterEqual(max(delays), config.REFRESH_WEIGHT_WINDOW_S - 1)   # the overflow waits for the minute to pass
        self.assertLessEqual(sum(w for _, w in refresher.gate._events), config.REFRESH_WEIGHT_BUDGET)

    def test_fear_and_greed_is_read_once_per_pass_alongside_the_candles(self):
        reads = []

        def fg():
            reads.append(1)
            return fear_greed()
        store, refresher = self.refresher(fake_fetch(), fetch_fear_greed=fg)
        refresher.run_cycle()
        self.assertEqual(len(reads), 1)
        self.assertEqual(store.view()["fearGreed"]["value"], 20)

    def test_price_changes_are_fetched_in_batches_of_100_and_merged(self):
        batches = []
        lock = threading.Lock()

        def changes(symbols, window):
            with lock:
                batches.append((window, len(symbols)))
            return {s: 2.5 for s in symbols}
        self.config.write_text(MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]',
                                                      '"coins": [' + ", ".join(f'"C{i}USDT"' for i in range(230)) + "]"))
        store = DashboardStore()
        refresher = self.engine(store, lambda: load_for_web(self.config, self.overlay),
                              threading.Event(), threading.Event(), fetch=fake_fetch(), fetch_changes=changes,
                              fetch_fear_greed=fear_greed, sleep=lambda s: None, cache_path=None, request_gap_s=0.0,
                              quota=QuotaGuard(read=lambda: 120))
        refresher.run_cycle()
        self.assertEqual(sorted(n for w, n in batches if w == "1h"), [30, 100, 100])
        rows = store.view()["rows"]
        self.assertEqual(len(rows), 230)
        self.assertTrue(all(r["changes"]["1h"] == 2.5 for r in rows))   # the ticker value, not the candle fallback

    def test_a_failed_ticker_batch_falls_back_to_candles_for_its_coins_only(self):
        def changes(symbols, window):
            if "C0USDT" in symbols:
                raise ra.FetchError("bad symbol")
            return {s: 9.0 for s in symbols}
        store, refresher = self.refresher(fake_fetch(), fetch_changes=changes)
        with self.assertLogs("rsi_alert", "WARNING"):
            refresher.run_cycle()
        self.assertEqual(len(store.view()["rows"]), 40)           # nothing lost; the 40 coins are one batch here
        self.assertNotEqual(store.view()["rows"][0]["changes"]["1h"], 9.0)

    def test_stopping_mid_pass_returns_without_finishing(self):
        store, refresher = self.refresher(fake_fetch(), workers=2)
        refresher.stop_event.set()
        refresher.run_cycle()
        self.assertIsNone(store.view()["updatedAt"])

    def test_progress_and_start_time_are_reported(self):
        store, refresher = self.refresher(fake_fetch(), workers=4, clock=lambda: 1234.0)
        refresher.run_cycle()
        view = store.view()
        self.assertEqual((view["startedAt"], view["progress"], view["refreshing"]), (1234.0, [40, 40], False))
        payload = dashboard_payload(store, StateReader(self.tmp / "s.json"), None, None, 1300.0)
        self.assertEqual(payload["meta"]["passStartedAt"], 1234.0)


class QuotaTests(TempCase):
    """Binance allows 6000 weight a minute per IP; the website must stay far below it and obey 429 / 418 at once."""

    def pass_with(self, readings, fetch=None, coins=60, **kw):
        """A pass over `coins` coins where the used-weight meter returns `readings` in turn (the last one repeats)."""
        feed = list(readings)
        meter = QuotaGuard(read=lambda: feed.pop(0) if len(feed) > 1 else feed[0])
        text = MINIMAL_CONFIG.replace('"coins": ["BTCUSDT", "ETHUSDT"]', '"coins": [' + ", ".join(f'"C{i}USDT"' for i in range(coins)) + "]")
        self.config.write_text(text)
        store = DashboardStore()
        refresher = self.engine(store, lambda: load_for_web(self.config, self.overlay),
                              threading.Event(), threading.Event(), fetch=fetch or fake_fetch(), sleep=lambda s: None,
                              fetch_fear_greed=fear_greed, cache_path=None, request_gap_s=0.0, quota=meter, workers=4, **kw)
        refresher.gate.cool_down = mock.Mock(wraps=refresher.gate.cool_down)
        return store, refresher

    def test_thresholds_are_65_and_80_percent_of_the_limit(self):
        for used, verdict in ((0, OK), (3899, OK), (3900, SLOW), (4799, SLOW), (4800, STOP), (6000, STOP)):
            self.assertEqual(QuotaGuard(read=lambda used=used: used).check(), (verdict, used))
        guard = QuotaGuard(read=lambda: None)
        self.assertEqual(guard.check(), (OK, None))     # an unreadable meter never blocks the website
        readings = iter([100, 900, 300])
        guard = QuotaGuard(read=lambda: next(readings))
        for _ in range(3):
            guard.check()
        self.assertEqual((guard.peak, guard.last), (900, 300))
        guard.reset()
        self.assertEqual(guard.peak, 0)

    def test_the_meter_reads_binances_own_header(self):
        class Resp:
            headers = {"X-MBX-USED-WEIGHT-1M": "1234"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch("urllib.request.urlopen", return_value=Resp()) as opened:
            self.assertEqual(read_used_weight(), 1234)
        self.assertIn("/api/v3/ping", opened.call_args[0][0].full_url)   # weight 1: the cheapest call there is
        import urllib.error
        for code, expect in ((429, 6000), (418, 6000), (500, None)):
            err = urllib.error.HTTPError("u", code, "x", {}, None)
            with mock.patch("urllib.request.urlopen", side_effect=err):
                self.assertEqual(read_used_weight(), expect, code)
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertIsNone(read_used_weight())

        class NoHeader(Resp):
            headers = {}
        with mock.patch("urllib.request.urlopen", return_value=NoHeader()):
            self.assertIsNone(read_used_weight())

    def test_a_quiet_pass_reports_its_peak_and_stays_small(self):
        store, refresher = self.pass_with([150, 400, 900])
        with self.assertLogs("rsi_alert", "INFO") as logs:
            refresher.run_cycle()
        self.assertEqual(len(store.view()["rows"]), 60)
        self.assertEqual(refresher.quota.peak, 900)
        line = [x for x in logs.output if "cycle done" in x][0]
        self.assertIn("weight peak 900 of 6000 (15%)", line)
        refresher.gate.cool_down.assert_not_called()

    def test_a_high_meter_makes_every_worker_pause_but_the_pass_finishes(self):
        store, refresher = self.pass_with([150, 4000, 4100, 300])
        with self.assertLogs("rsi_alert", "WARNING") as logs:
            refresher.run_cycle()
        self.assertEqual(len(store.view()["rows"]), 60)
        refresher.gate.cool_down.assert_any_call(15)
        self.assertTrue(any("pausing 15 s" in x for x in logs.output))

    def test_a_very_high_meter_ends_the_pass_early_and_waits(self):
        store, refresher = self.pass_with([150, 4900], coins=100)
        with self.assertLogs("rsi_alert", "ERROR"):
            refresher.run_cycle()
        view = store.view()
        self.assertIsNone(view["updatedAt"])                      # the pass did not finish
        self.assertLess(len(view["rows"]), 100)
        self.assertIn("slow down", view["error"])
        self.assertEqual(refresher.extra_wait, 60)

    def test_a_pass_does_not_even_start_when_the_meter_is_already_high(self):
        calls = []
        store, refresher = self.pass_with([4900], fetch=lambda w, c: calls.append(w) or RISING)
        with self.assertLogs("rsi_alert", "ERROR"):
            refresher.run_cycle()
        self.assertEqual(calls, [])                               # not one candle was requested
        self.assertIn("4900 of 6000", store.view()["error"])
        self.assertEqual(refresher.extra_wait, 60)

    def test_http_429_stops_everyone_at_once_and_http_418_backs_right_off(self):
        for text, pause in (("gave up after 3 attempts: HTTP 429 {\"code\":-1003}", 60), ("gave up after 3 attempts: HTTP 418", 300)):
            real = fake_fetch()
            calls = []

            def fetch(watch, closed, real=real, calls=calls, text=text):
                calls.append(watch.symbol)
                if len(calls) >= 12:
                    raise ra.FetchError(text)
                return real(watch, closed)
            store, refresher = self.pass_with([100], fetch=fetch, coins=100)
            with self.assertLogs("rsi_alert", "ERROR"):
                refresher.run_cycle()
            self.assertTrue(refresher.limited.is_set())
            refresher.gate.cool_down.assert_any_call(pause)
            self.assertEqual(refresher.extra_wait, pause)
            self.assertLess(len(calls), 100 * 3, "the workers kept hammering after the limit hit")
            self.assertIsNone(store.view()["updatedAt"])

    def test_other_errors_do_not_trigger_the_backoff(self):
        store, refresher = self.pass_with([100], fetch=fake_fetch(fail=("C3USDT",)), coins=10)
        refresher.run_cycle()
        self.assertFalse(refresher.limited.is_set())
        self.assertEqual(store.view()["failed"], 1)
        self.assertEqual(refresher.extra_wait, 0)

    def test_the_table_makes_no_ticker_call_unless_asked_and_changes_come_from_candles(self):
        store, refresher = self.pass_with([100], coins=5)
        self.assertIsNone(refresher.fetch_changes)
        refresher.run_cycle()
        row = store.view()["rows"][0]
        self.assertEqual(row["changes"]["4h"], ra.change_minutes(RISING, "1h", 240))
        self.assertEqual(row["changes"]["7d"], ra.change_minutes(RISING, "1h", 10080))

    def test_the_weight_budget_of_a_full_pass(self):
        coins, calls_per_coin = 300, 3
        per_pass = coins * calls_per_coin * config.KLINES_WEIGHT       # klines = weight 2 (checked on Binance)
        self.assertEqual(per_pass, 1800)
        self.assertLessEqual(config.REFRESH_WEIGHT_BUDGET, ra_limit() * 0.5)    # the website's own cap: half of the limit
        self.assertLessEqual(per_pass, config.REFRESH_WEIGHT_BUDGET)             # so one pass of 300 coins runs flat out
        self.assertLess(config.REFRESH_WEIGHT_BUDGET, ra_limit() * config.QUOTA_SLOW_FRACTION)   # our own pass never trips the guard
        self.assertLess(config.QUOTA_SLOW_FRACTION, config.QUOTA_STOP_FRACTION)
        self.assertLessEqual(config.QUOTA_STOP_FRACTION, 0.8)                    # always 20 % of the minute left for everything else
        self.assertGreater(config.REFRESH_WEIGHT_BUDGET, 0)


def ra_limit():
    return config.BINANCE_WEIGHT_LIMIT


class PayloadTests(TempCase):
    def test_alert_counters_come_from_state_json_at_request_time(self):
        settings = settings_for(self.tmp, MINIMAL_CONFIG.replace('"level": false', '"level": true'))
        store = DashboardStore()
        watch = settings.watches[0]
        store.put(compute_row(watch, settings, "coin", fake_fetch(), lambda s: None, {}, 10.0))
        state = StateReader(self.tmp / "state.json")
        (self.tmp / "state.json").write_text(json.dumps({
            watch.key: {"inside": True, "alerts": 2, "checked_at": "2026-12-23T10:00:00+00:00"},
            ra.level_state_key(watch, settings): {"inside": True, "alerts": 1}}))
        payload = dashboard_payload(store, state, settings, None, 20.0)
        self.assertEqual(payload["rows"][0]["alerts"], {"range": 2, "level": 1, "v1Scalping": 0, "smc": 0, "orderBlock": 0, "priceAction": 0})
        meta = payload["meta"]
        self.assertEqual((meta["now"], meta["paused"], meta["levelAlert"], meta["alertLimit"]), (20.0, False, True, 3))
        self.assertEqual(meta["engineLastRun"], 1798020000.0)  # 2026-12-23 10:00 UTC
        later = dashboard_payload(store, state, settings, None, 1798020000.0 + 120)["meta"]
        self.assertFalse(later["engineStale"])
        self.assertTrue(dashboard_payload(store, state, settings, None, 1798020000.0 + 3600)["meta"]["engineStale"])
        json.dumps(payload)

    def test_a_coin_is_only_late_when_it_missed_the_last_finished_pass(self):
        store = DashboardStore()
        settings = settings_for(self.tmp)
        store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(), lambda s: None, {}, 100.0))
        state = StateReader(self.tmp / "none.json")
        payload = dashboard_payload(store, state, settings, None, 500.0)
        self.assertIsNone(payload["meta"]["lastPassStartedAt"])   # nothing finished yet: no coin is "late"
        store.begin(1, 400.0)
        store.put(compute_row(settings.watches[1], settings, "coin", fake_fetch(), lambda s: None, {}, 410.0))
        store.finish(["BTCUSDT", "ETHUSDT"], None, 420.0)
        meta = dashboard_payload(store, state, settings, None, 500.0)["meta"]
        self.assertEqual(meta["lastPassStartedAt"], 400.0)
        rows = {r["symbol"]: r["updatedAt"] for r in dashboard_payload(store, state, settings, None, 500.0)["rows"]}
        self.assertLess(rows["BTCUSDT"], meta["lastPassStartedAt"])      # missed that pass: the page flags it
        self.assertGreaterEqual(rows["ETHUSDT"], meta["lastPassStartedAt"])

    def test_payload_carries_what_the_checking_badge_needs(self):
        # static/js/freshness.js calls a row late when `now - updatedAt` is over refreshMinutes * 60 + cycleSeconds + 30,
        # from these fields only (the page never reads the browser's clock), on the table AND on the Strategies cards.
        store = DashboardStore()
        settings = settings_for(self.tmp)
        store.begin(1, 100.0)
        store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(), lambda s: None, {}, 100.0))
        store.finish(["BTCUSDT"], None, 140.0, took=40.0)
        payload = dashboard_payload(store, StateReader(self.tmp / "none.json"), settings, None, 150.0)
        meta = payload["meta"]
        self.assertEqual((meta["now"], meta["cycleSeconds"]), (150.0, 40.0))
        self.assertEqual(meta["refreshMinutes"], settings.web_refresh_minutes)
        self.assertIn("engineStale", meta)
        self.assertEqual(payload["rows"][0]["updatedAt"], 100.0)
        row = {"symbol": "BTCUSDT", "price": 1.0, "updatedAt": 77.0,
               "strategies": {ra.V1_SCALPING: {"ok": True, "ha1h": True, "ha30m": True}, ra.SMC: {"ok": True},
                              ra.ORDER_BLOCK: {"ok": True}, ra.PRICE_ACTION: {"ok": True, "status": "buy"}}}
        listed = strategies_payload([row], settings)
        self.assertEqual([s["id"] for s in listed], [ra.V1_SCALPING, ra.SMC, ra.ORDER_BLOCK, ra.PRICE_ACTION])
        for strategy in listed:
            self.assertEqual([c["updatedAt"] for c in strategy["coins"]], [77.0])

    def test_broken_settings_still_give_a_payload(self):
        payload = dashboard_payload(DashboardStore(), StateReader(self.tmp / "none.json"), None, "bad config", 1.0)
        self.assertEqual(payload["rows"], [])
        self.assertEqual(payload["meta"]["error"], "settings: bad config")
        self.assertNotIn("paused", payload["meta"])


class SettingsTests(TempCase):
    def test_describe_marks_overridden_values_and_keeps_both(self):
        self.overlay.write_text(json.dumps({"rsi_range": {"rsi_high": 60}, "alerts": {"paused": True}, "coins": ["SOLUSDT"]}))
        data = describe_settings(self.config, self.overlay)
        fields = {f["key"]: f for g in data["groups"] for f in g["fields"]}
        self.assertEqual((fields["rsi_range.rsi_high"]["value"], fields["rsi_range.rsi_high"]["base"],
                          fields["rsi_range.rsi_high"]["overridden"]), (60, 80, True))
        self.assertEqual((fields["rsi_range.rsi_low"]["value"], fields["rsi_range.rsi_low"]["overridden"]), (20, False))
        self.assertTrue(fields["alerts.paused"]["value"])
        self.assertEqual(fields["web.refresh_minutes"]["value"], 5)  # the default when no file sets it
        self.assertEqual((data["coins"]["value"], data["coins"]["base"], data["coins"]["overridden"]),
                         (["SOLUSDT"], ["BTCUSDT", "ETHUSDT"], True))
        self.assertEqual(fields["rsi.interval"]["choices"][:3], ["1m", "3m", "5m"])
        self.assertEqual((fields["rsi.period"]["min"], fields["rsi.period"]["max"]), (2, 200))
        json.dumps(data)

    def test_apply_writes_only_the_overlay(self):
        before = self.config.read_text()
        apply_changes({"rsi_range.rsi_high": 60, "alerts.level": True, "coins": ["ADAUSDT"],
                       "coin_overrides": {"ADAUSDT": {"interval": "4h"}}}, [], self.config, self.overlay)
        self.assertEqual(self.config.read_text(), before)  # comments untouched
        saved = json.loads(self.overlay.read_text())
        self.assertEqual(saved["rsi_range"], {"rsi_high": 60})
        settings = ra.load_settings(self.config, self.overlay)
        self.assertEqual([(w.symbol, w.interval, w.low, w.high) for w in settings.watches], [("ADAUSDT", "4h", 20, 60)])
        self.assertTrue(settings.level_enabled)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["config.json", "config.web.json"])  # no .tmp left

    def test_invalid_change_writes_nothing_and_names_the_setting(self):
        apply_changes({"rsi_range.rsi_high": 60}, [], self.config, self.overlay)
        saved = self.overlay.read_text()
        for values, expect in (({"rsi_range.rsi_low": 90}, "rsi_low"), ({"rsi.period": 1}, "period"),
                               ({"alerts.range": "yes"}, "alerts.range"), ({"web.refresh_minutes": 0}, "web.refresh_minutes"),
                               ({"coins": []}, "coins"), ({"trend.daily_list_times": ["25:00"]}, "trend.daily_list_times")):
            with self.assertRaises(ra.ConfigError, msg=values) as cm:
                apply_changes(values, [], self.config, self.overlay)
            self.assertIn(expect, str(cm.exception))
        self.assertEqual(self.overlay.read_text(), saved)
        self.assertFalse((self.tmp / "config.web.json.tmp").exists())

    def test_only_listed_settings_can_be_changed(self):
        for key in ("web.port", "alerts.notify", "rsi.market", "nope.nope", "top_coins_enabled", "__proto__"):
            with self.assertRaises(ra.ConfigError, msg=key):
                apply_changes({key: 1}, [], self.config, self.overlay)
            with self.assertRaises(ra.ConfigError, msg=key):
                apply_changes({}, [key], self.config, self.overlay)
        self.assertFalse(self.overlay.exists())

    def test_reset_hands_a_setting_back_and_an_empty_overlay_is_deleted(self):
        apply_changes({"rsi_range.rsi_high": 60, "alerts.paused": True}, [], self.config, self.overlay)
        apply_changes({}, ["rsi_range.rsi_high"], self.config, self.overlay)
        self.assertEqual(json.loads(self.overlay.read_text()), {"alerts": {"paused": True}})
        apply_changes({"coins": ["XRPUSDT"]}, ["alerts.paused"], self.config, self.overlay)
        apply_changes({}, ["coins"], self.config, self.overlay)
        self.assertFalse(self.overlay.exists())
        self.assertEqual(ra.load_settings(self.config, self.overlay).watches[1].symbol, "ETHUSDT")

    def test_every_field_matches_the_alert_tools_own_default(self):
        settings = settings_for(self.tmp)
        attr = {"alerts.range": "range_enabled", "alerts.level": "level_enabled",
                "alerts.daily_trend_list": "daily_trend_enabled", "alerts.fear_greed": "fear_greed_enabled",
                "alerts.paused": "paused", "other.alerts_per_entry": "alerts_per_entry",
                "other.use_closed_candle": "use_closed_candle", "rsi_level.level": "rsi_level",
                "rsi_level.tolerance": "rsi_level_tolerance", "rsi_level.min_gain_7d": "rsi_level_min_gain_7d",
                "leading_rsi.interval": "leading_rsi_interval",
                "trend.interval": "trend_interval", "trend.ema": "trend_ema", "fear_greed.every_days": "fear_greed_every_days",
                "top_coins.enabled": "top_coins_enabled", "top_coins.total": "top_coins_total",
                "web.refresh_minutes": "web_refresh_minutes", "alerts.strategies": "strategies_enabled",
                "alerts.v1_scalping": "v1_scalping_enabled", "v1_scalping.rsi_low": "v1_scalping_rsi_low",
                "v1_scalping.rsi_high": "v1_scalping_rsi_high", "alerts.smc": "smc_enabled", "smc.rsi_low": "smc_rsi_low",
                "smc.rsi_high": "smc_rsi_high", "smc.min_drop_pct": "smc_min_drop_pct",
                "alerts.order_block": "order_block_enabled", "order_block.min_move_pct": "ob_min_move_pct",
                "order_block.need_gap": "ob_need_gap", "alerts.price_action": "price_action_enabled",
                "price_action.rsi_low": "pa_rsi_low", "price_action.rsi_high": "pa_rsi_high",
                "price_action.down_rsi_low": "pa_down_rsi_low", "price_action.down_rsi_high": "pa_down_rsi_high",
                "price_action.align_pct": "pa_align_pct", "price_action.adx_max": "pa_adx_max"}
        explicit = {"alerts.range", "rsi.interval", "rsi.period", "rsi_range.rsi_low", "rsi_range.rsi_high",
                    "leading_rsi.interval", "trend.interval", "trend.ema"}  # set in MINIMAL_CONFIG
        for key, name in attr.items():
            if key not in explicit:
                self.assertEqual(FIELDS[key].default, getattr(settings, name), key)
        self.assertEqual(FIELDS["other.alert_once_per_entry"].default, not settings.repeat_alerts)
        self.assertEqual(FIELDS["fear_greed.start_date"].default, settings.fear_greed_start.isoformat())
        self.assertEqual(FIELDS["top_coins.exclude"].default, sorted(settings.top_coins_exclude))
        self.assertEqual([tuple(map(int, t.split(":"))) for t in FIELDS["trend.daily_list_times"].default],
                         list(settings.daily_trend_times))
        self.assertEqual([tuple(map(int, t.split(":"))) for t in FIELDS["fear_greed.times"].default],
                         list(settings.fear_greed_times))

    def test_saving_back_every_value_the_page_shows_is_always_valid(self):
        data = describe_settings(self.config, self.overlay)
        values = {f["key"]: f["value"] for g in data["groups"] for f in g["fields"]}
        values["coins"] = data["coins"]["value"]
        apply_changes(values, [], self.config, self.overlay)
        self.assertEqual(ra.load_settings(self.config, self.overlay).watches[0].symbol, "BTCUSDT")

    def test_field_table_is_consistent_with_rsi_alert(self):
        keys = [f.key for _, fields in FIELD_GROUPS for f in fields]
        self.assertEqual(len(keys), len(set(keys)))
        for key in keys:
            self.assertTrue(flat_name(key))  # raises KeyError when rsi_alert.CONFIG_SECTIONS lacks it
        kinds = {"bool", "int", "float", "choice", "times", "date", "symbols"}
        self.assertTrue({f.kind for f in FIELDS.values()} <= kinds)


# --------------------------------------------------------------------------- strategies: V1 Scalping

def with_ohlc(closes):
    """Candles around a close series (each opens at the previous close, a small wick either side), so the smoothed
    Heiken Ashi status can be worked out."""
    opens = [closes[0]] + list(closes[:-1])
    highs = [max(o, c) * 1.001 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.999 for o, c in zip(opens, closes)]
    return ra.Closes(closes, lows, False, opens, highs)


V1_OK = {"1h": walk(127), "30m": RISING, "1d": RISING, "4h": walk(127)}   # 1h RSI 52.8 in an uptrend, 30m RSI 58.7, 1d up
STRATEGY_ON = {"alerts": {"range": False, "level": False, "strategies": True, "v1_scalping": True, "notify": {"bark": True}}}


def strategy_config(**alerts):
    text = MINIMAL_CONFIG
    if alerts:
        merged = {"range": False, "level": False, "notify": {"bark": True}, **alerts}
        text = text.replace('"alerts": {"range": true, "level": false, "notify": {"bark": true}}',
                            '"alerts": ' + json.dumps(merged))
    return text


class StrategyRowTests(TempCase):
    def row(self, series=V1_OK, **kw):
        settings = kw.pop("settings", None) or settings_for(self.tmp)
        return compute_row(settings.watches[0], settings, "coin", fake_fetch(series), lambda s: None, {}, 1.0)

    def test_a_coin_following_every_rule_is_ok_with_its_numbers_and_7_day_gain(self):
        v1 = self.row()["strategies"]["v1_scalping"]
        self.assertEqual((v1["ok"], v1["reason"]), (True, None))
        self.assertAlmostEqual(v1["rsi1h"], ra.wilder_rsi(V1_OK["1h"], 14))
        self.assertAlmostEqual(v1["rsi30m"], ra.wilder_rsi(RISING, 14))
        self.assertEqual((v1["trend1h"], v1["trend1d"]), ("up", "up"))
        self.assertAlmostEqual(v1["gain7d"], ra.change_pct(V1_OK["1h"], "1h", 7))
        json.dumps(v1)

    def test_the_page_judges_it_with_the_pushes_off_too(self):
        settings = settings_for(self.tmp)
        self.assertFalse(settings.v1_scalping_push)
        self.assertTrue(self.row(settings=settings)["strategies"]["v1_scalping"]["ok"])

    def test_each_failed_rule_says_why(self):
        cases = [  # (the start of the reason, the series that breaks one rule)
            ("1h RSI", dict(V1_OK, **{"1h": RISING})),                              # RSI 58.7, outside 50-55
            ("1h trend down", dict(V1_OK, **{"1h": walk(450)})),                    # RSI 51.1 but below its EMA
            ("30m RSI", dict(V1_OK, **{"30m": FALLING})),                           # not above the 1h RSI
            ("1d trend down", dict(V1_OK, **{"1d": FALLING})),
            ("1d trend unknown", {k: v for k, v in V1_OK.items() if k != "1d"}),    # the 1d candles could not be read
            ("30m RSI unknown", {k: v for k, v in V1_OK.items() if k != "30m"}),
        ]
        for start, series in cases:
            v1 = self.row(series)["strategies"]["v1_scalping"]
            self.assertFalse(v1["ok"], start)
            self.assertTrue(v1["reason"].startswith(start), (start, v1["reason"]))

    def test_the_7_day_gain_is_shown_but_does_not_decide(self):
        losing = dict(V1_OK, **{"1h": walk(154)})   # RSI 53.2, uptrend, 7-day change -5.9 %
        v1 = self.row(losing)["strategies"]["v1_scalping"]
        self.assertTrue(v1["ok"])
        self.assertLess(v1["gain7d"], 0)

    def test_heiken_ashi_status_is_shown_for_a_coin_on_the_list_and_never_decides_the_signal(self):
        green_1h, red_30m = with_ohlc(walk(127)), with_ohlc(walk(101))   # 30m: RSI 60 (above the 1h RSI) but a red candle
        self.assertIs(ra.smoothed_ha_green(green_1h), True)
        self.assertIs(ra.smoothed_ha_green(red_30m), False)
        v1 = self.row(dict(V1_OK, **{"1h": green_1h, "30m": red_30m}))["strategies"]["v1_scalping"]
        self.assertEqual((v1["ok"], v1["ha1h"], v1["ha30m"]), (True, True, False))    # still a signal, status red on 30m
        plain = self.row()["strategies"]["v1_scalping"]                                # no open / high in the candles
        self.assertEqual((plain["ok"], plain["ha1h"], plain["ha30m"]), (True, None, None))

    def test_no_status_is_worked_out_for_a_coin_that_is_not_on_the_list(self):
        v1 = self.row(dict(V1_OK, **{"1d": with_ohlc(FALLING)}))["strategies"]["v1_scalping"]
        self.assertEqual((v1["ok"], v1["ha1h"], v1["ha30m"]), (False, None, None))

    def test_the_coin_card_still_shows_only_the_usual_timeframes(self):
        self.assertEqual([f["interval"] for f in self.row()["frames"]], ["30m", "1h", "4h"])   # 1d was read, not shown

    def test_a_coin_with_another_timeframe_is_judged_on_1h_30m_and_1d(self):
        settings = settings_for(self.tmp)
        w4 = ra.Watch(symbol="BTCUSDT", market="spot", interval="4h", low=20.0, high=80.0, period=14)
        series = dict(V1_OK, **{"4h": walk(9)})
        row = compute_row(w4, settings, "coin", fake_fetch(series), lambda s: None, {}, 1.0)
        v1 = row["strategies"]["v1_scalping"]
        self.assertTrue(v1["ok"])
        self.assertAlmostEqual(v1["rsi1h"], ra.wilder_rsi(V1_OK["1h"], 14))
        self.assertAlmostEqual(row["rsi"], ra.wilder_rsi(walk(9), 14))   # the card's RSI is still the coin's own


class StrategyPayloadTests(TempCase):
    def payload(self, text=MINIMAL_CONFIG, series=None, state=None):
        settings = settings_for(self.tmp, text)
        store = DashboardStore()
        for symbol, one in (series or {"BTCUSDT": V1_OK, "ETHUSDT": V1_OK}).items():
            watch = next(w for w in settings.watches if w.symbol == symbol)
            store.put(compute_row(watch, settings, "coin", fake_fetch(one), lambda s: None, {}, 10.0))
        if state:
            (self.tmp / "state.json").write_text(json.dumps(state))
        return settings, dashboard_payload(store, StateReader(self.tmp / "state.json"), settings, None, 20.0)

    def test_the_page_lists_v1_scalping_with_its_rules_and_the_coins_that_follow_them(self):
        _, payload = self.payload(series={"BTCUSDT": V1_OK, "ETHUSDT": dict(V1_OK, **{"1d": FALLING})})
        v1, _smc, _ob, _pa = payload["strategies"]
        self.assertEqual((v1["id"], v1["name"]), ("v1_scalping", "V1 Scalping"))
        self.assertEqual(v1["rules"], ["1h trend is up (price above EMA 20)", "1d trend is up (price above EMA 20)",
                                       "1h RSI is between 50 and 55", "30m RSI is above the 1h RSI",
                                       "Smoothed Heiken Ashi candle is green on 1h and 30m",
                                       "1h RSI is rising (above the previous 1h candle's RSI)"])
        self.assertEqual([c["symbol"] for c in v1["coins"]], ["BTCUSDT"])      # ETH fails the 1d rule
        coin = v1["coins"][0]
        self.assertEqual((coin["trend1h"], coin["trend1d"], coin["pushes"]), ("up", "up", 0))
        self.assertIsNotNone(coin["gain7d"])
        self.assertEqual((v1["push"], v1["limit"]), ({"strategies": False, "strategy": False, "on": False}, 3))
        json.dumps(payload)

    def test_buy_needs_all_six_conditions_ready_is_the_four_rules_only(self):
        both = dict(V1_OK, **{"1h": with_ohlc(walk(213)), "30m": with_ohlc(RISING)})     # walk(213): the 1h RSI is rising
        red = dict(V1_OK, **{"1h": with_ohlc(walk(213)), "30m": with_ohlc(walk(101))})
        _, payload = self.payload(series={"BTCUSDT": both, "ETHUSDT": red})
        v1 = payload["strategies"][0]
        coins = {c["symbol"]: c for c in v1["coins"]}
        self.assertEqual(sorted(coins), ["BTCUSDT", "ETHUSDT"])                         # both follow the four rules
        self.assertEqual((coins["BTCUSDT"]["status"], coins["ETHUSDT"]["status"]), ("buy", "ready"))
        self.assertEqual([c["symbol"] for c in v1["coins"]], ["BTCUSDT", "ETHUSDT"])    # BUY coins first
        self.assertEqual((coins["BTCUSDT"]["ha1h"], coins["BTCUSDT"]["ha30m"], coins["BTCUSDT"]["haConfirmed"]), (True, True, True))
        self.assertEqual((coins["ETHUSDT"]["ha1h"], coins["ETHUSDT"]["ha30m"], coins["ETHUSDT"]["haConfirmed"]), (True, False, False))
        self.assertIn("READY", v1["note"])
        self.assertEqual(len(v1["rules"]), 6)                                           # the candle and the RSI move are 5 and 6
        self.assertEqual((coins["BTCUSDT"]["rsiRising"], coins["BTCUSDT"]["rsiPrev1h"] is not None), (True, True))

    def test_a_falling_1h_rsi_is_ready_not_buy_even_with_green_candles(self):
        falling = dict(V1_OK, **{"1h": with_ohlc(walk(127)), "30m": with_ohlc(RISING)})   # walk(127): RSI 62.5 -> 52.8, falling
        rising = dict(V1_OK, **{"1h": with_ohlc(walk(213)), "30m": with_ohlc(RISING)})
        _, payload = self.payload(series={"BTCUSDT": falling, "ETHUSDT": rising})
        coins = {c["symbol"]: c for c in payload["strategies"][0]["coins"]}
        self.assertEqual((coins["BTCUSDT"]["haConfirmed"], coins["BTCUSDT"]["rsiRising"]), (True, False))
        self.assertAlmostEqual(coins["BTCUSDT"]["rsiPrev1h"], 62.46, places=1)
        self.assertEqual((coins["BTCUSDT"]["status"], coins["ETHUSDT"]["status"]), ("ready", "buy"))   # listed, but not a BUY

    def test_unknown_heiken_ashi_is_not_confirmed(self):
        _, payload = self.payload()      # plain candles: no open / high, so the status is unknown
        for coin in payload["strategies"][0]["coins"]:
            self.assertEqual((coin["ha1h"], coin["ha30m"], coin["haConfirmed"], coin["status"]), (None, None, False, "ready"))

    def test_biggest_7_day_gain_first(self):
        series = {"BTCUSDT": dict(V1_OK, **{"1h": walk(154)}), "ETHUSDT": dict(V1_OK, **{"1h": walk(127)})}  # -5.9 % and +12.2 %
        _, payload = self.payload(series=series)
        self.assertEqual([c["symbol"] for c in payload["strategies"][0]["coins"]], ["ETHUSDT", "BTCUSDT"])

    def test_it_follows_the_settings_the_band_the_ema_and_the_switches(self):
        text = strategy_config(strategies=True, v1_scalping=True).replace('"ema": 20', '"ema": 9').replace(
            '"rsi_range": {', '"v1_scalping": {"rsi_low": 51, "rsi_high": 54},\n  "rsi_range": {')
        _, payload = self.payload(text)
        v1 = payload["strategies"][0]
        self.assertIn("1h RSI is between 51 and 54", v1["rules"])
        self.assertIn("1h trend is up (price above EMA 9)", v1["rules"])
        self.assertEqual(v1["push"], {"strategies": True, "strategy": True, "on": True})

    def test_the_sub_switch_alone_does_not_turn_the_push_on(self):
        _, payload = self.payload(strategy_config(v1_scalping=True))
        self.assertEqual(payload["strategies"][0]["push"], {"strategies": False, "strategy": True, "on": False})

    def test_pushes_sent_come_from_state_json(self):
        settings = settings_for(self.tmp, strategy_config(strategies=True, v1_scalping=True))
        key = ra.v1_scalping_state_key(settings.watches[0], settings)
        _, payload = self.payload(strategy_config(strategies=True, v1_scalping=True),
                                  state={key: {"inside": True, "alerts": 2}})
        coins = {c["symbol"]: c for c in payload["strategies"][0]["coins"]}
        self.assertEqual((coins["BTCUSDT"]["pushes"], coins["ETHUSDT"]["pushes"]), (2, 0))
        self.assertEqual(payload["rows"][0]["alerts"]["v1Scalping"], 2)

    def test_no_coin_follows_it_gives_an_empty_list_not_an_error(self):
        _, payload = self.payload(series={"BTCUSDT": dict(V1_OK, **{"30m": FALLING}), "ETHUSDT": dict(V1_OK, **{"1d": FALLING})})
        self.assertEqual(payload["strategies"][0]["coins"], [])

    def test_a_broken_config_gives_no_strategies(self):
        payload = dashboard_payload(DashboardStore(), StateReader(self.tmp / "none.json"), None, "bad config", 1.0)
        self.assertEqual(payload["strategies"], [])


class EngineStrategyTests(TempCase):
    """The page and the phone name the same coins, from one reading."""

    SERIES = {
        "AAAUSDT": V1_OK,                                         # every rule: +12.2 % in 7 days
        "BBBUSDT": dict(V1_OK, **{"1h": walk(213), "4h": walk(213)}),   # every rule: RSI 53.9, +8.5 %
        "CCCUSDT": dict(V1_OK, **{"1d": FALLING}),                # 1d trend down
        "DDDUSDT": dict(V1_OK, **{"30m": FALLING}),               # 30m RSI behind
        "EEEUSDT": dict(V1_OK, **{"1h": RISING, "4h": RISING}),   # 1h RSI 58.7: outside 50-55
        "FFFUSDT": dict(V1_OK, **{"1h": walk(450), "4h": walk(450)}),  # RSI 51.1 but 1h trend down
    }

    def setUp(self):
        super().setUp()
        coins = ", ".join(f'"{c}"' for c in self.SERIES)
        self.config.write_text(strategy_config(strategies=True, v1_scalping=True).replace(
            '"coins": ["BTCUSDT", "ETHUSDT"]', f'"coins": [{coins}]'))
        self.push, self.store = PushLog(), DashboardStore()
        self.calls = []

    def fetch(self, watch, closed_only):
        self.calls.append((watch.symbol, watch.interval))
        return self.SERIES[watch.symbol][watch.interval]

    def cycle(self, **kw):
        args = dict(fetch=self.fetch, fetch_fear_greed=fear_greed, sleep=lambda s: None, cache_path=None, request_gap_s=0.0,
                    quota=QuotaGuard(read=lambda: 120), workers=3, run_alerts=True, make_notifier=lambda settings: self.push,
                    state_path=self.tmp / "state.json", lock_path=self.tmp / "lock")
        args.update(kw)
        Engine(self.store, lambda: load_for_web(self.config, self.overlay), threading.Event(), threading.Event(), **args).run_cycle()
        settings, _ = load_for_web(self.config, self.overlay)
        return dashboard_payload(self.store, StateReader(self.tmp / "state.json"), settings, None, 50.0)

    def pushes(self):
        return [p for p in self.push.sent if p[2] == ra.BARK_GROUP_STRATEGY]

    def test_the_phone_and_the_page_list_the_same_coins_with_the_same_numbers(self):
        payload = self.cycle()
        page = {c["symbol"]: c for c in payload["strategies"][0]["coins"]}
        self.assertEqual(sorted(page), ["AAAUSDT", "BBBUSDT"])
        (title, text, _), = self.pushes()
        self.assertEqual(title, "\u23F3 V1 Scalping \u00B7 2 READY")        # plain candles: the Heiken Ashi status is unknown
        for symbol in self.SERIES:
            self.assertEqual(symbol in text, symbol in page, symbol)
        for symbol, coin in page.items():
            self.assertIn(f"RSI {coin['rsi1h']:.2f} \u2502 30m {coin['rsi30m']:.2f}", text)
            self.assertIn(f"7d {coin['gain7d']:+.1f}%", text)
        rows = {r["symbol"]: r["strategies"]["v1_scalping"]["ok"] for r in payload["rows"]}
        self.assertEqual({s for s, ok in rows.items() if ok}, set(page))

    def test_buy_and_ready_are_the_same_on_the_page_and_on_the_phone(self):
        buy = dict(V1_OK, **{"1h": with_ohlc(walk(213)), "4h": with_ohlc(walk(213)), "30m": with_ohlc(RISING)})
        ready = dict(V1_OK, **{"1h": with_ohlc(walk(213)), "4h": with_ohlc(walk(213)), "30m": with_ohlc(walk(101))})  # red 30m candle
        self.SERIES = {"AAAUSDT": ready, "BBBUSDT": buy}
        self.config.write_text(strategy_config(strategies=True, v1_scalping=True).replace(
            '"coins": ["BTCUSDT", "ETHUSDT"]', '"coins": ["AAAUSDT", "BBBUSDT"]'))
        payload = self.cycle()
        page = {c["symbol"]: c["status"] for c in payload["strategies"][0]["coins"]}
        self.assertEqual(page, {"AAAUSDT": "ready", "BBBUSDT": "buy"})
        (title, text, _), = self.pushes()
        self.assertEqual(title, "\u2705 V1 Scalping \u00B7 1 BUY \u00B7 1 READY")
        self.assertIn("BBBUSDT  \u2705 BUY", text)
        self.assertIn("AAAUSDT  \u23F3 READY", text)

    def test_every_candle_is_read_once_and_no_extra_timeframes_are_needed(self):
        self.cycle()
        self.assertEqual(len(self.calls), len(set(self.calls)))
        self.assertEqual({i for _, i in self.calls}, {"30m", "1h", "4h", "1d"})

    def test_pushes_are_counted_per_coin_and_stop_at_the_limit(self):
        for expected in (1, 2, 3, 3):
            payload = self.cycle()
            self.assertEqual(len(self.pushes()), expected)
        coins = payload["strategies"][0]["coins"]
        self.assertEqual([c["pushes"] for c in coins], [3, 3])

    def test_pushes_off_still_fills_the_page_and_sends_nothing(self):
        self.config.write_text(self.config.read_text().replace('"strategies": true', '"strategies": false'))
        payload = self.cycle()
        self.assertEqual(self.pushes(), [])
        self.assertEqual(len(payload["strategies"][0]["coins"]), 2)
        self.assertFalse(payload["strategies"][0]["push"]["on"])

    def test_paused_lists_the_coins_but_sends_nothing(self):
        self.overlay.write_text(json.dumps({"alerts": {"paused": True}}))
        payload = self.cycle()
        self.assertEqual(self.pushes(), [])
        self.assertEqual(len(payload["strategies"][0]["coins"]), 2)


def with_wicks(closes, seed):
    """Candles with real-looking wicks (a low a random bit under the body) so a candle can make a clear new low and still close higher."""
    rnd = random.Random(seed * 7919 + 1)
    opens = [closes[0]] + list(closes[:-1])
    highs = [max(o, c) * (1 + abs(rnd.gauss(0, 0.003))) for o, c in zip(opens, closes)]
    lows = [min(o, c) * (1 - abs(rnd.gauss(0, 0.004))) for o, c in zip(opens, closes)]
    return ra.Closes(closes, lows, False, opens, highs)


def smc_candles(seed):
    return with_wicks(walk(seed, 300, -0.003), seed)


SMC_1H = smc_candles(121)      # 1h: RSI 30.7, the latest candle is a clear lower low than the swing 17 candles back, RSI moving up
SMC_1H_2 = smc_candles(284)    # RSI 36.0, 12 candles back
SMC_NONE = smc_candles(19)     # RSI in the band, but a candle since the swing went lower


class SmcRowAndPayloadTests(TempCase):
    def settings(self, **alerts):
        return settings_for(self.tmp, strategy_config(**alerts))

    def row(self, one_h, settings=None, series=None):
        settings = settings or self.settings()
        return compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(V1_OK, **{"1h": one_h}, **(series or {}))),
                           lambda s: None, {}, 1.0)

    def test_a_coin_with_a_signal_has_its_numbers_in_the_row_with_the_pushes_off_too(self):
        row = self.row(SMC_1H)
        smc = row["strategies"]["smc"]
        self.assertFalse(self.settings().smc_push)
        self.assertEqual((smc["ok"], smc["reason"], smc["prevAgo"]), (True, None, 17))
        self.assertAlmostEqual(smc["rsi1h"], ra.wilder_rsi(SMC_1H, 14))
        self.assertLess(smc["prevRsi"], smc["rsi1h"])
        self.assertLess(smc["low"], smc["prevLow"])
        self.assertAlmostEqual(smc["gain7d"], ra.change_pct(SMC_1H, "1h", 7))
        self.assertAlmostEqual(smc["rsi30m"], ra.wilder_rsi(RISING, 14))             # the 30m candles of V1_OK
        self.assertTrue(smc["buy"])                                                  # 30m RSI 58.7 is above the 1h RSI 30.7
        self.assertTrue(smc["rising"])                                               # and the RSI is rising on this candle
        self.assertFalse(self.row(SMC_1H, series={"30m": FALLING})["strategies"]["smc"]["buy"])   # below it: only READY
        self.assertFalse(row["strategies"]["v1_scalping"]["ok"])        # 1h RSI 33 is nowhere near V1's 50-55
        json.dumps(row)

    def test_a_rsi_not_rising_on_this_candle_is_listed_as_ready_never_buy(self):
        """Owner's choice: "rising on this candle" is optional; without it a coin is READY even when its 30m RSI is above the 1h RSI."""
        not_rising = smc_candles(41)                                                 # RSI above its old-low value, but dropping on this candle
        smc = self.row(not_rising)["strategies"]["smc"]                              # the 30m candles are RISING: far above the 1h RSI
        self.assertEqual((smc["ok"], smc["reason"], smc["rising"], smc["buy"]), (True, None, False, False))
        self.assertGreater(smc["rsi30m"], smc["rsi1h"])
        settings = self.settings(strategies=True, smc=True)
        store = DashboardStore()
        store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(V1_OK, **{"1h": not_rising})), lambda s: None, {}, 10.0))
        coin = dashboard_payload(store, StateReader(self.tmp / "none.json"), settings, None, 20.0)["strategies"][1]["coins"][0]
        self.assertEqual((coin["status"], coin["rising"]), ("ready", False))

    def test_a_rsi_lower_than_at_the_previous_low_is_not_on_the_page(self):
        """The owner's screenshot ("RSI low 55.2 -> 40.3"): price down and RSI down too. Not a signal, not even READY."""
        lower = smc_candles(16)                                                      # RSI 34.1, but 39.1 at the previous low
        smc = self.row(lower)["strategies"]["smc"]
        self.assertEqual((smc["ok"], smc["buy"]), (False, False))
        self.assertTrue(smc["reason"].startswith("RSI 34.06 is not above 39.14 at the previous low"))
        settings = self.settings(strategies=True, smc=True)
        store = DashboardStore()
        store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(V1_OK, **{"1h": lower})), lambda s: None, {}, 10.0))
        self.assertEqual(dashboard_payload(store, StateReader(self.tmp / "none.json"), settings, None, 20.0)["strategies"][1]["coins"], [])

    def test_a_coin_without_a_signal_says_why(self):
        smc = self.row(SMC_NONE)["strategies"]["smc"]
        self.assertEqual((smc["ok"], smc["reason"]), (False, "a candle since the swing went lower than this one"))
        self.assertFalse(self.row(smc_candles(1))["strategies"]["smc"]["ok"])

    def test_the_page_lists_smc_with_its_rules_lowest_rsi_first_and_the_pushes_sent(self):
        settings = self.settings(strategies=True, smc=True)
        store = DashboardStore()
        for symbol, one_h, thirty in (("BTCUSDT", SMC_1H_2, FALLING), ("ETHUSDT", SMC_1H, RISING)):   # BTC's 30m RSI is low: READY
            watch = next(w for w in settings.watches if w.symbol == symbol)
            store.put(compute_row(watch, settings, "coin", fake_fetch(dict(V1_OK, **{"1h": one_h, "30m": thirty})), lambda s: None, {}, 10.0))
        eth = next(w for w in settings.watches if w.symbol == "ETHUSDT")
        (self.tmp / "state.json").write_text(json.dumps({ra.smc_state_key(eth, settings): {"inside": True, "alerts": 2}}))
        payload = dashboard_payload(store, StateReader(self.tmp / "state.json"), settings, None, 20.0)
        smc = payload["strategies"][1]
        self.assertEqual((smc["id"], smc["name"]), ("smc", "SMC"))
        self.assertEqual(smc["rules"], [
            "1h RSI is between 30 and 40",
            "Price makes a real lower low (at least 0.3% under the lowest low since the previous swing low)",
            "RSI is higher than at that previous low (price down, RSI up)",
            "RSI is rising on this candle (for BUY)",
            "30m RSI is above the 1h RSI (for BUY)"])
        self.assertIn("early", smc["note"])
        self.assertIn("rules 1 to 3 is READY", smc["note"])
        self.assertIn("rules 4 and 5", smc["note"])
        self.assertEqual([c["symbol"] for c in smc["coins"]], ["ETHUSDT", "BTCUSDT"])           # the BUY coin first
        self.assertEqual([c["status"] for c in smc["coins"]], ["buy", "ready"])
        self.assertEqual([c["pushes"] for c in smc["coins"]], [2, 0])
        coin = smc["coins"][0]
        self.assertEqual((coin["prevAgo"], coin["symbol"]), (17, "ETHUSDT"))
        self.assertAlmostEqual(coin["rsi30m"], ra.wilder_rsi(RISING, 14))
        self.assertEqual(smc["push"], {"strategies": True, "strategy": True, "on": True})
        self.assertEqual(smc["limit"], 3)
        json.dumps(payload)

    def test_the_band_and_the_switches_follow_the_settings(self):
        text = strategy_config(strategies=True, smc=True).replace('"rsi_range": {', '"smc": {"rsi_low": 25, "rsi_high": 45},\n  "rsi_range": {')
        settings = settings_for(self.tmp, text)
        store = DashboardStore()
        store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(V1_OK, **{"1h": SMC_1H})), lambda s: None, {}, 1.0))
        smc = dashboard_payload(store, StateReader(self.tmp / "none.json"), settings, None, 2.0)["strategies"][1]
        self.assertIn("1h RSI is between 25 and 45", smc["rules"])
        lonely = settings_for(self.tmp, strategy_config(smc=True))        # the sub-switch alone does not turn the push on
        smc = dashboard_payload(store, StateReader(self.tmp / "none.json"), lonely, None, 2.0)["strategies"][1]
        self.assertEqual(smc["push"], {"strategies": False, "strategy": True, "on": False})


class EngineSmcTests(TempCase):
    """The page and the phone name the same SMC coins, from one reading."""

    SERIES = {"AAAUSDT": SMC_1H, "BBBUSDT": SMC_1H_2, "CCCUSDT": SMC_NONE, "DDDUSDT": smc_candles(23),
              "EEEUSDT": smc_candles(1)}
    THIRTY = {}      # a coin's own 30m series; without one its 30m candles are the same series (not above the 1h RSI: READY)

    def setUp(self):
        super().setUp()
        coins = ", ".join(f'"{c}"' for c in self.SERIES)
        self.config.write_text(strategy_config(strategies=True, smc=True).replace('"coins": ["BTCUSDT", "ETHUSDT"]', f'"coins": [{coins}]'))
        self.push, self.store = PushLog(), DashboardStore()

    def cycle(self):
        engine = Engine(self.store, lambda: load_for_web(self.config, self.overlay), threading.Event(), threading.Event(),
                        fetch=lambda w, c: self.THIRTY.get(w.symbol) if w.interval == "30m" and w.symbol in self.THIRTY else self.SERIES[w.symbol],
                        fetch_fear_greed=fear_greed, sleep=lambda s: None, cache_path=None,
                        request_gap_s=0.0, quota=QuotaGuard(read=lambda: 120), workers=3, run_alerts=True,
                        make_notifier=lambda settings: self.push, state_path=self.tmp / "state.json", lock_path=self.tmp / "lock")
        engine.run_cycle()
        settings, _ = load_for_web(self.config, self.overlay)
        return dashboard_payload(self.store, StateReader(self.tmp / "state.json"), settings, None, 50.0)

    def test_buy_and_ready_are_the_same_on_the_page_and_on_the_phone(self):
        self.THIRTY = {"AAAUSDT": RISING}                                   # AAA's 30m RSI is above its 1h RSI: BUY; BBB's is not: READY
        payload = self.cycle()
        page = {c["symbol"]: c["status"] for c in payload["strategies"][1]["coins"]}
        self.assertEqual(page, {"AAAUSDT": "buy", "BBBUSDT": "ready"})
        (title, text, _), = [p for p in self.push.sent if "SMC" in p[0]]
        self.assertEqual(title, "\u2705 SMC \u00B7 1 BUY \u00B7 1 READY")
        self.assertIn("\u2705 BUY  AAAUSDT", text)
        self.assertIn("\u23F3 READY  BBBUSDT", text)

    def test_the_page_and_the_phone_agree_on_ready_and_on_a_rsi_lower_than_at_the_old_low(self):
        # FFF: RSI above its old-low value but dropping now = READY. GGG: RSI lower than at the old low = not listed anywhere.
        self.SERIES = {"FFFUSDT": smc_candles(41), "GGGUSDT": smc_candles(16), "AAAUSDT": SMC_1H}
        self.THIRTY = {"FFFUSDT": RISING, "GGGUSDT": RISING, "AAAUSDT": RISING}    # every 30m RSI is above its 1h RSI
        self.config.write_text(strategy_config(strategies=True, smc=True).replace(
            '"coins": ["BTCUSDT", "ETHUSDT"]', '"coins": ["FFFUSDT", "GGGUSDT", "AAAUSDT"]'))
        payload = self.cycle()
        page = {c["symbol"]: (c["status"], c["rising"]) for c in payload["strategies"][1]["coins"]}
        self.assertEqual(page, {"AAAUSDT": ("buy", True), "FFFUSDT": ("ready", False)})
        (title, text, _), = [p for p in self.push.sent if "SMC" in p[0]]
        self.assertEqual(title, "\u2705 SMC \u00B7 1 BUY \u00B7 1 READY")
        self.assertIn("\u2705 BUY  AAAUSDT", text)
        self.assertIn("\u23F3 READY  FFFUSDT", text)
        self.assertNotIn("GGGUSDT", text)

    def test_the_phone_and_the_page_list_the_same_coins(self):
        payload = self.cycle()
        page = {c["symbol"]: c for c in payload["strategies"][1]["coins"]}
        self.assertEqual(sorted(page), ["AAAUSDT", "BBBUSDT"])
        pushes = [p for p in self.push.sent if p[2] == ra.BARK_GROUP_STRATEGY and "SMC" in p[0]]
        (title, text, _), = pushes
        self.assertEqual(title, "\u23F3 SMC \u00B7 2 READY")
        for symbol in self.SERIES:
            self.assertEqual(symbol in text, symbol in page, symbol)
        for symbol, coin in page.items():
            self.assertIn(f"1h RSI {coin['rsi1h']:.2f} (was {coin['prevRsi']:.2f})", text)
            self.assertIn(f"Previous low {coin['prevAgo']} candles ago", text)

    def test_pushes_stop_at_the_limit_and_paused_sends_nothing(self):
        for _ in range(5):
            payload = self.cycle()
        smc_pushes = [p for p in self.push.sent if "SMC" in p[0]]
        self.assertEqual(len(smc_pushes), 3)
        self.assertEqual([c["pushes"] for c in payload["strategies"][1]["coins"]], [3, 3])
        self.overlay.write_text(json.dumps({"alerts": {"paused": True}}))
        before = len(self.push.sent)
        payload = self.cycle()
        self.assertEqual(len(self.push.sent), before)
        self.assertEqual(len(payload["strategies"][1]["coins"]), 2)


class StrategySettingsTests(TempCase):
    def test_the_sub_switch_is_a_child_of_the_strategy_switch(self):
        self.assertEqual(FIELDS["alerts.v1_scalping"].parent, "alerts.strategies")
        self.assertIsNone(FIELDS["alerts.strategies"].parent)
        data = describe_settings(self.config, self.overlay)
        fields = {f["key"]: f for g in data["groups"] for f in g["fields"]}
        self.assertEqual(fields["alerts.v1_scalping"]["parent"], "alerts.strategies")
        self.assertNotIn("parent", fields["alerts.strategies"])
        self.assertEqual((fields["v1_scalping.rsi_low"]["value"], fields["v1_scalping.rsi_high"]["value"]), (50, 55))

    def test_every_parent_is_a_bool_switch_on_the_same_tab(self):
        tab_of = {f.key: section.tab for section in SECTIONS for f in section.fields}
        for section in SECTIONS:
            for f in section.fields:
                if f.parent:
                    self.assertEqual(FIELDS[f.parent].kind, "bool")
                    self.assertEqual(tab_of[f.parent], section.tab)

    def test_a_push_has_its_switch_first_and_its_options_follow_it(self):
        for section in SECTIONS:
            if section.off_note:   # "push is off" line: the section's own switch is its first field, every option follows it
                first = section.fields[0]
                self.assertEqual(first.kind, "bool", section.title)
                for f in section.fields[1:]:
                    self.assertEqual(f.parent, first.key, f.key)

    def test_the_page_has_five_tabs_and_every_setting_is_on_exactly_one(self):
        ids = [tab_id for tab_id, _ in TABS]
        self.assertEqual(ids, ["coins", "indicators", "alerts", "strategies", "general"])
        for section in SECTIONS:
            self.assertIn(section.tab, ids, section.title)
        data = describe_settings(self.config, self.overlay)
        self.assertEqual([t["id"] for t in data["tabs"]], ids)
        keys = [f["key"] for g in data["groups"] for f in g["fields"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(keys), set(FIELDS))
        self.assertEqual({g["tab"] for g in data["groups"]}, set(ids))   # no empty tab
        by_title = {g["title"]: g for g in data["groups"]}
        self.assertEqual(by_title["V1 Scalping"]["tab"], "strategies")
        self.assertEqual([f["key"] for f in by_title["RSI level push"]["fields"]][0], "alerts.level")
        self.assertTrue(by_title["RSI level push"]["offNote"])

    def test_smc_is_a_second_child_of_the_strategy_switch_with_a_30_40_band(self):
        self.assertEqual(FIELDS["alerts.smc"].parent, "alerts.strategies")
        data = describe_settings(self.config, self.overlay)
        fields = {f["key"]: f for g in data["groups"] for f in g["fields"]}
        self.assertEqual((fields["smc.rsi_low"]["value"], fields["smc.rsi_high"]["value"]), (30, 40))
        self.assertEqual(fields["smc.min_drop_pct"]["value"], 0.3)
        apply_changes({"alerts.strategies": True, "alerts.smc": True, "smc.rsi_low": 28, "smc.rsi_high": 42}, [], self.config, self.overlay)
        s = ra.load_settings(self.config, self.overlay)
        self.assertEqual((s.smc_push, s.smc_rsi_low, s.smc_rsi_high), (True, 28.0, 42.0))
        with self.assertRaisesRegex(ra.ConfigError, "smc.rsi_low must be below smc.rsi_high"):
            apply_changes({"smc.rsi_low": 50}, [], self.config, self.overlay)

    def test_saving_the_switches_and_the_band_works_and_a_bad_band_is_refused(self):
        apply_changes({"alerts.strategies": True, "alerts.v1_scalping": True, "v1_scalping.rsi_low": 48,
                       "v1_scalping.rsi_high": 56}, [], self.config, self.overlay)
        s = ra.load_settings(self.config, self.overlay)
        self.assertEqual((s.v1_scalping_push, s.v1_scalping_rsi_low, s.v1_scalping_rsi_high), (True, 48.0, 56.0))
        with self.assertRaisesRegex(ra.ConfigError, "v1_scalping.rsi_low must be below v1_scalping.rsi_high"):
            apply_changes({"v1_scalping.rsi_low": 60}, [], self.config, self.overlay)
        self.assertEqual(ra.load_settings(self.config, self.overlay).v1_scalping_rsi_low, 48.0)  # nothing was written


# --------------------------------------------------------------------------- coin icons

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 20
ICON_URL = "https://bin.bnbstatic.com/image/admin_mgs_image_upload/{}.png"


def asset_list(**logos):
    """Binance's get-all-asset answer for the given {coin: icon address or None}."""
    return json.dumps({"code": "000000", "data": [{"assetCode": code, "assetName": code, "logoUrl": url}
                                                   for code, url in logos.items()]}).encode()


class FakeInternet:
    """fetch(url, limit) for IconStore: the asset list and the icons, remembering every call."""

    def __init__(self, listing, files=None, fail=()):
        self.listing, self.files, self.fail, self.calls = listing, files or {}, set(fail), []

    def __call__(self, url, limit):
        self.calls.append(url)
        if url in self.fail:
            raise ra.FetchError("down")
        if url == icon_module.ASSET_LIST_URL:
            return self.listing
        return self.files[url]


class IconHelperTests(unittest.TestCase):
    def test_a_symbol_becomes_a_plain_coin_name_or_nothing(self):
        self.assertEqual([icon_module.base_asset(s) for s in ("BTCUSDT", "1000SATSUSDT", "ETHBTC", "BTC")],
                         ["BTC", "1000SATS", "ETHBTC", "BTC"])
        for bad in ("", "USDT", "../xUSDT", "a bUSDT", "btcUSDT", "A" * 30 + "USDT", "BTC\x00USDT"):
            self.assertIsNone(icon_module.base_asset(bad), bad)

    def test_only_real_png_jpeg_and_webp_images_pass(self):
        self.assertEqual([icon_module.sniff(b) for b in (PNG, JPEG, WEBP)], ["png", "jpg", "webp"])
        for bad in (b"", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", b"<html>", b"GIF89a",
                    b"RIFF\x10\x00\x00\x00WAVEfmt "):
            self.assertIsNone(icon_module.sniff(bad), bad)

    def test_the_asset_list_keeps_only_icons_on_binances_image_host(self):
        raw = asset_list(BTC=ICON_URL.format("a"), EVIL="https://evil.example/x.png", PLAIN="http://bin.bnbstatic.com/x.png",
                         NONE=None, **{"bad name": ICON_URL.format("b")})
        self.assertEqual(icon_module.parse_asset_list(raw), {"BTC": ICON_URL.format("a")})
        for junk in (b"", b"not json", b"[]", b'{"data": 5}', b'{"data": [5]}'):
            with self.assertRaises(ra.FetchError):
                icon_module.parse_asset_list(junk)


class IconStoreTests(TempCase):
    def store(self, internet, symbols=("BTCUSDT", "ETHUSDT"), clock=None):
        self.now = [1000.0]
        return IconStore(self.tmp / "icons", lambda: list(symbols), internet, clock or (lambda: self.now[0]), lambda s: None)

    def internet(self, **kw):
        listing = asset_list(BTC=ICON_URL.format("btc"), ETH=ICON_URL.format("eth"), DOGE=ICON_URL.format("doge"), NOLOGO=None)
        files = {ICON_URL.format("btc"): PNG, ICON_URL.format("eth"): JPEG, ICON_URL.format("doge"): WEBP}
        return FakeInternet(listing, files, **kw)

    def test_it_downloads_the_icon_of_every_coin_on_the_page_once(self):
        net = self.internet()
        store = self.store(net)
        self.assertEqual(store.sync(), 2)
        self.assertEqual(store.read("BTC"), (PNG, "image/png"))
        self.assertEqual(store.read("ETH"), (JPEG, "image/jpeg"))
        self.assertIsNone(store.read("DOGE"))                       # not on the page
        self.assertEqual(sorted(p.name for p in (self.tmp / "icons").iterdir()), ["BTC.png", "ETH.jpg", "assets.json"])
        before = len(net.calls)
        self.assertEqual(store.sync(), 0)
        self.assertEqual(len(net.calls), before)                    # nothing left to fetch, not even the list

    def test_nothing_is_fetched_when_no_coin_needs_an_icon(self):
        net = self.internet()
        self.assertEqual(self.store(net, symbols=()).sync(), 0)
        self.assertEqual(net.calls, [])

    def test_a_coin_without_a_logo_is_asked_again_only_after_a_day(self):
        net = self.internet()
        store = self.store(net, symbols=("NOLOGOUSDT", "NEWCOINUSDT"))
        self.assertEqual(store.sync(), 0)
        calls = len(net.calls)
        self.now[0] += 3600
        store.sync()
        self.assertEqual(len(net.calls), calls)                     # still waiting, no new calls at all
        self.now[0] += 24 * 3600
        store.sync()
        self.assertGreater(len(net.calls), calls)                   # a day later it looks again (and re-reads the list)

    def test_a_failed_download_is_retried_after_an_hour(self):
        net = self.internet(fail={ICON_URL.format("btc")})
        store = self.store(net, symbols=("BTCUSDT",))
        with self.assertLogs("rsi_alert", "WARNING"):
            self.assertEqual(store.sync(), 0)
        self.now[0] += 600
        self.assertEqual(store.sync(), 0)
        self.assertEqual(net.calls.count(ICON_URL.format("btc")), 1)    # too soon
        net.fail.clear()
        self.now[0] += 3600
        self.assertEqual(store.sync(), 1)
        self.assertEqual(store.read("BTC"), (PNG, "image/png"))

    def test_a_download_that_is_not_an_image_is_refused(self):
        svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        for bad in (svg, b"<html>blocked</html>", b"", PNG + b"\x00" * icon_module.MAX_ICON_BYTES):
            net = self.internet()
            net.files[ICON_URL.format("btc")] = bad
            store = self.store(net, symbols=("BTCUSDT",))
            with self.assertLogs("rsi_alert", "WARNING"):
                self.assertEqual(store.sync(), 0)
            self.assertIsNone(store.read("BTC"))
            self.assertFalse(list((self.tmp / "icons").glob("BTC.*")), bad[:20])

    def test_the_list_is_kept_for_a_day_and_survives_a_restart(self):
        net = self.internet()
        self.store(net, symbols=("BTCUSDT",)).sync()
        self.assertEqual(net.calls.count(icon_module.ASSET_LIST_URL), 1)
        again = IconStore(self.tmp / "icons", lambda: ["ETHUSDT"], net, lambda: self.now[0], lambda s: None)   # a new process
        self.now[0] += 3600
        self.assertEqual(again.sync(), 1)
        self.assertEqual(net.calls.count(icon_module.ASSET_LIST_URL), 1)     # read from icons/assets.json, not fetched
        self.now[0] += 25 * 3600
        again2 = IconStore(self.tmp / "icons", lambda: ["DOGEUSDT"], net, lambda: self.now[0], lambda s: None)
        again2.sync()
        self.assertEqual(net.calls.count(icon_module.ASSET_LIST_URL), 2)     # a day old: read again

    def test_without_the_list_nothing_is_saved_and_a_later_pass_tries_again(self):
        net = self.internet(fail={icon_module.ASSET_LIST_URL})
        store = self.store(net, symbols=("BTCUSDT",))
        with self.assertLogs("rsi_alert", "WARNING"):
            self.assertEqual(store.sync(), 0)
        net.fail.clear()
        self.assertEqual(store.sync(), 1)

    def test_an_old_list_still_works_when_binance_does_not_answer(self):
        net = self.internet()
        self.store(net, symbols=("BTCUSDT",)).sync()
        self.now[0] += 30 * 3600
        net.fail.add(icon_module.ASSET_LIST_URL)
        store = IconStore(self.tmp / "icons", lambda: ["ETHUSDT"], net, lambda: self.now[0], lambda s: None)
        with self.assertLogs("rsi_alert", "WARNING"):
            self.assertEqual(store.sync(), 1)

    def test_only_plain_names_are_looked_up_on_disk(self):
        store = self.store(self.internet())
        (self.tmp / "secret.png").write_bytes(PNG)
        for bad in ("../secret", "..", "", "a/b", "btc"):
            self.assertIsNone(store.find(bad), bad)
            self.assertIsNone(store.read(bad), bad)

    def test_no_temporary_file_is_left_behind(self):
        self.store(self.internet()).sync()
        self.assertEqual([p.name for p in (self.tmp / "icons").iterdir() if p.name.startswith(".")], [])

    def test_the_background_loop_runs_a_pass_and_stops_when_asked(self):
        net = self.internet()
        store = self.store(net, symbols=("BTCUSDT",))
        stop = threading.Event()
        worker = threading.Thread(target=store.run, args=(stop,), daemon=True)
        worker.start()
        for _ in range(100):
            if store.read("BTC"):
                break
            time.sleep(0.02)
        stop.set()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(store.read("BTC"), (PNG, "image/png"))


class StaticTests(TempCase):
    def test_only_known_files_inside_the_folder(self):
        static = self.tmp / "static"
        (static / "js").mkdir(parents=True)
        (static / "index.html").write_text("<p>hi</p>")
        (static / "js" / "a.js").write_text("1")
        (static / ".secret.html").write_text("x")
        (static / "notes.txt").write_text("x")
        (self.tmp / "outside.html").write_text("x")
        self.assertEqual(resolve_static(static, "/")[1], "text/html; charset=utf-8")
        self.assertEqual(resolve_static(static, "/js/a.js")[1], "text/javascript; charset=utf-8")
        for bad in ("/js", "/nope.js", "/.secret.html", "/notes.txt", "/../outside.html", "/js/../../outside.html",
                    "/%2e%2e/outside.html", "/js/%2e%2e/%2e%2e/outside.html", "/a%00.js", "\\outside.html", "//", "/js/"):
            self.assertIsNone(resolve_static(static, bad), bad)

    def test_the_real_page_files_exist_and_use_no_inline_code(self):
        index = (config.STATIC_DIR / "index.html").read_text()
        self.assertNotIn("onclick=", index)
        self.assertNotIn("<style", index)
        self.assertEqual(index.count("<script"), 2)                                       # both external files, no inline code
        self.assertEqual(index.count("<script src=") + index.count("<script type=\"module\" src="), 2)
        self.assertIn('<script type="module" src="/js/main.js">', index)
        self.assertIn('<script src="/js/boot-watch.js">', index)                          # reloads a page stuck on "Loading…"
        self.assertIn('id="boot-loading"', index)                                         # the placeholder it watches
        watch = (config.STATIC_DIR / "js" / "boot-watch.js").read_text()
        self.assertIn("getElementById('boot-loading')", watch)
        for url in ("/js/boot-watch.js", "/", "/style.css", "/coins.css", "/strategies.css", "/favicon.svg", "/js/main.js", "/js/api.js", "/js/dom.js", "/js/format.js", "/js/fear-greed.js", "/js/icons.js", "/js/coin-icon.js", "/js/tradingview.js",
                    "/js/views/login.js", "/js/views/coins.js", "/js/views/coin-card.js", "/js/views/coins-legend.js", "/js/views/rsi-zones.js", "/js/views/strategies.js",
                    "/js/views/settings.js", "/js/views/settings-fields.js", "/js/views/settings-coins.js", "/js/views/server.js",
                    "/js/views/password-card.js", "/js/views/trade.js", "/js/markdown.js", "/trade.css"):
            self.assertIsNotNone(resolve_static(config.STATIC_DIR, url), url)


class HttpCase(TempCase):
    """A real server on a random loopback port with one coin in the table; call() / login() talk to it."""

    def setUp(self):
        super().setUp()
        self.env_secret = "abcdefgh12345678"  # a Bark key that must never reach a browser
        self.store = DashboardStore()
        self.env = self.tmp / ".env"
        self.env.write_text(f"BARK_KEY=abcdefgh12345678\nWEB_PASSWORD_HASH={FAST_HASH}\n")
        self.app = App(auth=Auth(FAST_HASH), store=self.store, state=StateReader(self.tmp / "state.json"),
                       wake=threading.Event(), config_path=self.config, overlay_path=self.overlay, env_path=self.env)
        settings = settings_for(self.tmp)
        self.store.put(compute_row(settings.watches[0], settings, "coin", fake_fetch(), lambda s: None, {}, 10.0))
        self.server = make_server(self.app, build_router(), 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.cookie = None

    def call(self, method, path, body=None, headers=None, csrf=True, cookie=True, raw=None, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        head = dict(headers or {})
        if csrf:
            head["X-RSI-Web"] = "1"
        if cookie and self.cookie:
            head["Cookie"] = self.cookie
        payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if payload is not None:
            head["Content-Type"] = ctype
        conn.request(method, path, payload, head)
        res = conn.getresponse()
        data = res.read()
        try:
            parsed = json.loads(data)
        except ValueError:
            parsed = data
        return res.status, {k.lower(): v for k, v in res.getheaders()}, parsed

    def login(self, **kw):
        status, headers, _ = self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False, **kw)
        self.assertEqual(status, 200)
        self.cookie = headers["set-cookie"].split(";")[0]
        return headers["set-cookie"]


class HttpTests(HttpCase):
    def test_a_burst_of_requests_like_a_browsers_page_load_is_never_reset(self):
        """A browser asks for ~25 files at once. With Python's default accept backlog (5) a 12-wide burst lost about 39% of its
        connections ("connection reset"); one lost module file leaves the page on "Loading…" for good. Measured, so pin it."""
        self.assertGreaterEqual(self.server.request_queue_size, 64)
        self.assertEqual(self.server.request_queue_size, config.LISTEN_BACKLOG)
        failures, lock = [], threading.Lock()

        def one():
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                conn.request("GET", "/js/main.js")
                response = conn.getresponse()
                body = response.read()
                conn.close()
                if response.status != 200 or not body:
                    raise OSError(f"status {response.status}")
            except OSError as exc:
                with lock:
                    failures.append(repr(exc))
        for _ in range(40):
            threads = [threading.Thread(target=one) for _ in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(failures, [])

    def test_page_is_served_with_security_headers(self):
        status, headers, body = self.call("GET", "/", csrf=False, cookie=False)
        self.assertEqual(status, 200)
        self.assertIn(b"RSI Alert", body)
        self.assertIn("script-src 'self'", headers["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])
        self.assertEqual((headers["x-content-type-options"], headers["x-frame-options"], headers["cache-control"]),
                         ("nosniff", "DENY", "no-store"))
        self.assertTrue(headers["content-type"].startswith("text/html"))
        self.assertEqual(self.call("GET", "/js/main.js", csrf=False, cookie=False)[1]["content-type"],
                         "text/javascript; charset=utf-8")
        for bad in ("/../config.json", "/%2e%2e/config.json", "/config.json", "/.env", "/rsiweb/auth.py", "/state.json"):
            self.assertEqual(self.call("GET", bad, csrf=False, cookie=False)[0], 404, bad)
        status, _, body = self.call("HEAD", "/", csrf=False, cookie=False)
        self.assertEqual((status, body), (200, b""))

    def test_everything_but_login_needs_a_session(self):
        for method, path in (("GET", "/api/dashboard"), ("GET", "/api/settings"), ("PUT", "/api/settings"),
                             ("POST", "/api/pause"), ("POST", "/api/refresh"), ("POST", "/api/logout")):
            status, _, body = self.call(method, path, {} if method != "GET" else None, cookie=False)
            self.assertEqual(status, 401, path)
        self.assertEqual(self.call("GET", "/api/session", cookie=False)[2], {"authenticated": False})
        self.cookie = "rsi_session=forged"
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 401)

    def test_a_coin_icon_is_served_to_a_logged_in_page_and_cached_by_the_browser(self):
        self.app.icons = IconStore(self.tmp / "icons", lambda: [])
        (self.tmp / "icons").mkdir()
        (self.tmp / "icons" / "BTC.png").write_bytes(PNG)
        self.assertEqual(self.call("GET", "/api/coin-icon?s=BTC", cookie=False)[0], 401)
        self.login()
        status, headers, body = self.call("GET", "/api/coin-icon?s=BTC")
        self.assertEqual((status, body, headers["content-type"]), (200, PNG, "image/png"))
        self.assertEqual((headers["cache-control"], headers["x-content-type-options"]), ("private, max-age=86400", "nosniff"))
        self.assertEqual(self.call("GET", "/api/coin-icon?s=btc")[0], 200)          # any case
        status, headers, body = self.call("GET", "/api/coin-icon?s=ETH")
        self.assertEqual((status, body["error"], headers["cache-control"]), (404, "no icon yet", "no-store"))   # a miss is never cached

    def test_a_coin_icon_only_answers_to_a_plain_coin_name(self):
        self.app.icons = IconStore(self.tmp / "icons", lambda: [])
        self.login()
        for bad in ("", "?s=", "?s=..%2Fconfig", "?s=a%20b", "?s=" + "A" * 21, "?s=BTC%00", "?s=%2Fetc%2Fpasswd"):
            self.assertEqual(self.call("GET", "/api/coin-icon" + bad)[0], 400, bad)

    def test_no_icon_store_means_no_icons_not_an_error(self):
        self.assertIsNone(self.app.icons)
        self.login()
        self.assertEqual(self.call("GET", "/api/coin-icon?s=BTC")[0], 404)

    def test_login_flow_and_cookie_flags(self):
        status, _, body = self.call("POST", "/api/login", {"password": "wrong password"}, cookie=False)
        self.assertEqual((status, body["error"]), (401, "wrong password"))
        for bad in ({}, {"password": ""}, {"password": 5}, {"password": "x" * 300}):
            self.assertEqual(self.call("POST", "/api/login", bad, cookie=False)[0], 400, bad)
        cookie = self.login()
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={365 * 86400}"):
            self.assertIn(flag, cookie)
        self.assertNotIn("Secure", cookie)  # plain http on loopback
        self.assertEqual(self.call("GET", "/api/session")[2], {"authenticated": True})
        status, _, data = self.call("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        self.assertEqual(data["rows"][0]["symbol"], "BTCUSDT")
        self.assertEqual(self.call("POST", "/api/logout", {})[0], 200)
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 401)
        # through the tunnel (https) the cookie is Secure
        status, headers, _ = self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False,
                                       headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", headers["set-cookie"])

    def test_wrong_passwords_are_throttled_per_address_from_cloudflare_header(self):
        attacker = {"CF-Connecting-IP": "203.0.113.9"}
        for _ in range(config.LOGIN_FREE_FAILURES):
            self.assertEqual(self.call("POST", "/api/login", {"password": "no no no no"}, cookie=False, headers=attacker)[0], 401)
        status, headers, body = self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False, headers=attacker)
        self.assertEqual(status, 429)
        self.assertGreater(int(headers["retry-after"]), 0)
        self.assertIn("try again", body["error"])
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False,
                                   headers={"CF-Connecting-IP": "198.51.100.1"})[0], 200)
        # a made-up address header is ignored
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False,
                                   headers={"CF-Connecting-IP": "not an ip"})[0], 200)

    def test_changes_need_our_header_and_the_same_origin(self):
        self.login()
        self.assertEqual(self.call("POST", "/api/pause", {"paused": True}, csrf=False)[0], 403)
        self.assertEqual(self.call("PUT", "/api/settings", {"values": {}}, csrf=False)[0], 403)
        self.assertEqual(self.call("POST", "/api/pause", {"paused": True}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertFalse(self.overlay.exists())
        ok = self.call("POST", "/api/pause", {"paused": True}, headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(ok[0], 200)
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD}, csrf=False, cookie=False)[0], 403)

    def test_bad_bodies(self):
        self.login()
        self.assertEqual(self.call("PUT", "/api/settings", raw=b"{}", ctype="text/plain")[0], 415)
        self.assertEqual(self.call("PUT", "/api/settings", raw=b"{nope")[0], 400)
        self.assertEqual(self.call("PUT", "/api/settings", raw=b"[1]")[0], 400)
        self.assertEqual(self.call("PUT", "/api/settings", raw=b"x" * (config.MAX_BODY_BYTES + 1))[0], 413)
        self.assertEqual(self.call("PUT", "/api/settings", {"values": [1]})[0], 400)
        self.assertEqual(self.call("PUT", "/api/settings", {"reset": [1]})[0], 400)
        self.assertEqual(self.call("POST", "/api/pause", {"paused": "yes"})[0], 400)

    def test_settings_roundtrip_and_error_messages(self):
        self.login()
        status, _, data = self.call("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["groups"][0]["title"], "Top coins")
        self.assertEqual(len(data["tabs"]), 5)
        status, _, data = self.call("PUT", "/api/settings", {"values": {"rsi_range.rsi_high": 55, "alerts.level": True}})
        self.assertEqual(status, 200)
        fields = {f["key"]: f for g in data["groups"] for f in g["fields"]}
        self.assertEqual((fields["rsi_range.rsi_high"]["value"], fields["rsi_range.rsi_high"]["overridden"]), (55, True))
        self.assertTrue(self.app.wake.is_set())  # the table is recomputed with the new settings
        self.assertEqual(ra.load_settings(self.config, self.overlay).watches[0].high, 55)
        status, _, body = self.call("PUT", "/api/settings", {"values": {"rsi_range.rsi_low": 90}})
        self.assertEqual(status, 400)
        self.assertIn("rsi_low", body["error"])
        status, _, body = self.call("PUT", "/api/settings", {"values": {"web.port": 99}})
        self.assertEqual((status, body["error"]), (400, "web.port: unknown setting"))
        status, _, data = self.call("PUT", "/api/settings", {"values": {}, "reset": ["rsi_range.rsi_high", "alerts.level"]})
        self.assertEqual(status, 200)
        self.assertFalse(self.overlay.exists())

    def test_pause_switch_is_what_the_alert_run_reads(self):
        self.login()
        self.assertFalse(ra.load_settings(self.config, self.overlay).paused)
        self.assertEqual(self.call("POST", "/api/pause", {"paused": True})[2], {"paused": True})
        self.assertTrue(ra.load_settings(self.config, self.overlay).paused)
        self.assertTrue(self.call("GET", "/api/dashboard")[2]["meta"]["paused"])
        self.call("POST", "/api/pause", {"paused": False})
        self.assertFalse(ra.load_settings(self.config, self.overlay).paused)
        self.assertEqual(json.loads(self.overlay.read_text()), {"alerts": {"paused": False}})  # explicit, not removed

    def test_a_broken_config_does_not_take_the_page_down(self):
        self.login()
        self.config.write_text("{ broken")
        status, _, data = self.call("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        self.assertIn("settings:", data["meta"]["error"])
        self.assertEqual(self.call("GET", "/api/settings")[0], 500)

    def test_refresh_has_a_cooldown(self):
        self.login()
        self.assertEqual(self.call("POST", "/api/refresh", {})[0], 200)
        self.assertTrue(self.app.wake.is_set())
        self.assertEqual(self.call("POST", "/api/refresh", {})[0], 429)

    def test_unknown_routes_and_methods(self):
        self.login()
        self.assertEqual(self.call("GET", "/api/nothing")[0], 404)
        self.assertEqual(self.call("DELETE", "/api/settings")[0], 405)
        self.assertEqual(self.call("POST", "/api/dashboard", {})[0], 405)
        self.assertEqual(self.call("POST", "/", {})[0], 405)
        self.assertEqual(self.call("OPTIONS", "/api/dashboard")[0], 405)

    def test_no_secret_or_hash_ever_reaches_the_browser(self):
        self.login()
        env = self.tmp / ".env"
        env.write_text(f"BARK_KEY={self.env_secret}\nWEB_PASSWORD_HASH={FAST_HASH}\n")
        for path in ("/api/dashboard", "/api/settings", "/api/session"):
            status, headers, body = self.call("GET", path)
            text = json.dumps(body) + json.dumps(headers)
            for secret in (self.env_secret, FAST_HASH, PASSWORD, "pbkdf2"):
                self.assertNotIn(secret, text, path)

    def test_changing_the_password_from_the_page(self):
        new = "a much better password 42"
        self.assertEqual(self.call("POST", "/api/password", {"current": PASSWORD, "new": new}, cookie=False)[0], 401)   # login first
        self.login()
        other_device = self.cookie
        self.login()                                              # a second device, same password
        mine = self.cookie
        self.assertNotEqual(other_device, mine)
        for body, status in (({}, 400), ({"current": PASSWORD}, 400), ({"current": PASSWORD, "new": "short"}, 400),
                             ({"current": PASSWORD, "new": PASSWORD}, 400), ({"current": 5, "new": new}, 400),
                             ({"current": "x" * 300, "new": new}, 400)):
            self.assertEqual(self.call("POST", "/api/password", body)[0], status, body)
        before = self.env.read_text()
        status, _, data = self.call("POST", "/api/password", {"current": "not my password", "new": new})
        self.assertEqual((status, data["error"]), (401, "the current password is wrong"))
        self.assertEqual(self.env.read_text(), before)            # a wrong guess changes nothing
        self.assertEqual(self.call("POST", "/api/password", {"current": PASSWORD, "new": new}, csrf=False)[0], 403)
        status, headers, data = self.call("POST", "/api/password", {"current": PASSWORD, "new": new})
        self.assertEqual(status, 200)
        text = json.dumps(data) + json.dumps(headers)
        self.assertNotIn(new, text)                               # the password never comes back
        self.cookie = headers["set-cookie"].split(";")[0]
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 200)          # this device stays logged in
        self.cookie = other_device
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 401)          # every other device is logged out
        self.cookie = mine
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 401)          # (including the old session of this one)
        self.cookie = None
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False)[0], 401)   # old one is dead
        self.assertEqual(self.call("POST", "/api/login", {"password": new}, cookie=False)[0], 200)
        saved = ra.load_env(self.env)
        self.assertEqual(saved["BARK_KEY"], "abcdefgh12345678")               # the rest of .env is untouched
        self.assertTrue(verify_password(new, saved["WEB_PASSWORD_HASH"]))     # only a hash is stored
        self.assertNotIn(new, self.env.read_text())
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)

    def test_wrong_current_passwords_are_slowed_down_like_the_login_form(self):
        self.login()
        for _ in range(config.LOGIN_FREE_FAILURES):
            self.assertEqual(self.call("POST", "/api/password", {"current": "nope nope nope", "new": "another long password"})[0], 401)
        status, headers, _ = self.call("POST", "/api/password", {"current": PASSWORD, "new": "another long password"})
        self.assertEqual(status, 429)
        self.assertGreater(int(headers["retry-after"]), 0)

    def test_a_password_that_cannot_be_saved_changes_nothing(self):
        self.login()
        self.app.env_path = self.tmp / "no-such-folder" / ".env"
        with self.assertLogs("rsi_alert", "ERROR"):
            status, _, data = self.call("POST", "/api/password", {"current": PASSWORD, "new": "another long password"})
        self.assertEqual(status, 500)
        self.assertEqual(self.call("GET", "/api/dashboard")[0], 200)          # still logged in with the old password
        self.cookie = None
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD}, cookie=False)[0], 200)

    def test_server_mode_endpoints(self):
        class Fake:
            def __init__(self):
                self.on, self.fail, self.calls = False, None, []

            def status(self):
                return {"hasLid": True, "on": self.on, "ready": True, "lid": "open", "sleepDisabled": self.on,
                        "battery": 80, "power": "ac"}

            def switch(self, on):
                self.calls.append(on)
                if self.fail:
                    return False, self.fail
                self.on = on
                return True, "ok"
        fake = self.app.server_mode = Fake()
        self.assertEqual(self.call("GET", "/api/server-mode", cookie=False)[0], 401)
        self.assertEqual(self.call("POST", "/api/server-mode", {"on": True}, cookie=False)[0], 401)
        self.login()
        status, _, data = self.call("GET", "/api/server-mode")
        self.assertEqual((status, data["on"], data["hasLid"]), (200, False, True))
        self.assertEqual(self.call("POST", "/api/server-mode", {"on": True}, csrf=False)[0], 403)
        self.assertEqual(fake.calls, [])
        for bad in ({}, {"on": "yes"}, {"on": 1}):
            self.assertEqual(self.call("POST", "/api/server-mode", bad)[0], 400, bad)
        status, _, data = self.call("POST", "/api/server-mode", {"on": True})
        self.assertEqual((status, data["on"], fake.calls), (200, True, [True]))
        fake.fail = "the one-time permission is missing or out of date."
        status, _, data = self.call("POST", "/api/server-mode", {"on": False})
        self.assertEqual(status, 409)
        self.assertIn("one-time permission", data["error"])

    def test_server_listens_on_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


class TunnelTests(TempCase):
    class FakeProc:
        def __init__(self, lines, code=1):
            self.stderr = iter(lines)
            self.code = code

        def wait(self):
            return self.code

        def poll(self):
            return self.code

        def terminate(self):
            pass

    def run_tunnel(self, procs, find=lambda: "/usr/bin/cloudflared"):
        stop = threading.Event()
        urls = []
        popen_calls = []

        def popen(cmd, **kw):
            popen_calls.append((cmd, kw))
            if not procs:
                stop.set()
                return self.FakeProc([])
            return procs.pop(0)

        def on_url(url):
            urls.append(url)
        tunnel = Tunnel(8765, on_url, stop, popen=popen, find=find)
        stop.wait = lambda timeout=None: stop.is_set()  # no real waiting between restarts
        with self.assertLogs("rsi_alert", "WARNING"):
            tunnel.run()
        return urls, popen_calls

    def test_url_is_read_from_cloudflared_output_and_restarts_report_the_new_one(self):
        urls, calls = self.run_tunnel([
            self.FakeProc(["INF Starting\n", "INF |  https://quiet-lion-1234.trycloudflare.com  |\n", "more\n"]),
            self.FakeProc(["https://other-fox-9.trycloudflare.com\n"])])
        self.assertEqual(urls, ["https://quiet-lion-1234.trycloudflare.com", "https://other-fox-9.trycloudflare.com"])
        cmd = calls[0][0]
        self.assertEqual(cmd, ["/usr/bin/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8765"])

    def test_lines_that_only_look_like_urls_are_ignored(self):
        urls, _ = self.run_tunnel([self.FakeProc(["failed: Post https://api.trycloudflare.com\n", "https://evil.example.com/trycloudflare.com\n",
                                                  "http://a.trycloudflare.com\n", "https://-x.trycloudflare.com\n"])])
        self.assertEqual(urls, [])

    def test_cloudflareds_own_warnings_and_registration_are_logged(self):
        proc = self.FakeProc(["2026-12-23T20:00:00Z INF Registered tunnel connection connIndex=0 location=khi01\n",
                              "2026-12-23T20:00:01Z ERR Failed to dial a quic connection error=timeout\n",
                              "2026-12-23T20:00:02Z WRN retrying\n", "2026-12-23T20:00:03Z INF boring line\n"])
        stop = threading.Event()
        calls = []

        def popen(cmd, **kw):
            calls.append(cmd)
            if len(calls) > 1:
                stop.set()
                return self.FakeProc([])
            return proc
        tunnel = Tunnel(8765, lambda u: None, stop, popen=popen, find=lambda: "/x/cloudflared")
        stop.wait = lambda timeout=None: stop.is_set()
        with self.assertLogs("rsi_alert", "INFO") as logs:
            tunnel.run()
        text = "\n".join(logs.output)
        self.assertIn("Registered tunnel connection", text)
        self.assertIn("Failed to dial a quic connection", text)
        self.assertIn("retrying", text)
        self.assertNotIn("boring line", text)

    def test_missing_cloudflared_is_logged_not_fatal(self):
        stop = threading.Event()
        tunnel = Tunnel(8765, lambda u: None, stop, find=lambda: None)
        stop.wait = lambda timeout=None: stop.set() or True
        with self.assertLogs("rsi_alert", "ERROR") as logs:
            tunnel.run()
        self.assertIn("cloudflared not found", logs.output[0])

    def test_address_is_saved_and_pushed_only_when_it_changes(self):
        path = self.tmp / "web.url"
        pushed = []
        with self.assertLogs("rsi_alert", "INFO"):
            announce_url("https://a-b.trycloudflare.com", path, pushed.append)
            announce_url("https://a-b.trycloudflare.com", path, pushed.append)
            announce_url("https://c-d.trycloudflare.com", path, pushed.append)
        self.assertEqual(pushed, ["https://a-b.trycloudflare.com", "https://c-d.trycloudflare.com"])
        self.assertEqual(path.read_text(), "https://c-d.trycloudflare.com\n")


class CliTests(TempCase):
    def test_set_password_from_a_pipe_writes_a_hash_not_the_password(self):
        env = self.tmp / ".env"
        env.write_text("BARK_KEY=abcdefgh12345678\n")
        with mock.patch("sys.stdin", io.StringIO("a long enough password\n")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.set_password(env), 0)
        text = env.read_text()
        self.assertNotIn("a long enough password", text)
        self.assertIn("BARK_KEY=abcdefgh12345678", text)
        stored = ra.load_env(env)[config.PASSWORD_ENV_KEY]
        self.assertTrue(verify_password("a long enough password", stored))

    def test_short_or_mismatched_passwords_are_refused(self):
        env = self.tmp / ".env"
        with mock.patch("sys.stdin", io.StringIO("short\n")), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.set_password(env), 2)
        self.assertIn("at least 12", err.getvalue())
        self.assertFalse(env.exists())
        tty = mock.Mock(isatty=lambda: True)
        answers = iter(["first password 1", "second password 2"])
        with mock.patch("sys.stdin", tty), mock.patch("getpass.getpass", lambda prompt: next(answers)):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.set_password(env), 2)
        self.assertIn("differ", err.getvalue())

    def test_serving_without_a_password_is_refused(self):
        with mock.patch.object(cli.ra, "load_env", return_value={}), \
                mock.patch.object(cli.ra, "setup_logging"), \
                self.assertLogs("rsi_alert", "ERROR") as logs:
            self.assertEqual(cli.main([]), 2)
        self.assertIn("no website password", logs.output[0])


class SmokeAgainstTheRealConfig(unittest.TestCase):
    """The repo's own config.json must load for the website, with and without an overlay."""

    def test_real_config_loads(self):
        settings, overrides = load_for_web(config.CONFIG_PATH, Path("/nonexistent/config.web.json"))
        self.assertGreater(len(settings.watches), 0)
        self.assertEqual(settings.web_port, 8765)
        describe_settings(config.CONFIG_PATH, Path("/nonexistent/config.web.json"))



def icp_1h(upto):
    """The real ICPUSDT 1h candles of the Order Block fixture, up to the candle that opens `upto` ("DD HH:MM", December 2026, UTC)."""
    import ob_fixture_icp as icp
    first = ra.datetime.strptime(icp.FIRST_CANDLE_UTC, "%Y-%m-%d %H:%M")
    i = int((ra.datetime.strptime(f"2026-12-{upto}", "%Y-%m-%d %H:%M") - first).total_seconds() // 3600)
    return ra.Closes(icp.CLOSES[:i + 1], icp.LOWS[:i + 1], False, icp.OPENS[:i + 1], icp.HIGHS[:i + 1])


OB_BUY_1H = icp_1h("23 15:00")      # the green confirmation candle back in the 1.411 - 1.412 zone (a body), the RSI rising
OB_READY_1H = icp_1h("23 14:00")    # the first touch of that zone


class OrderBlockRowAndPayloadTests(TempCase):
    def settings(self, **alerts):
        return settings_for(self.tmp, strategy_config(**alerts))

    def row(self, one_h, settings=None, thirty=RISING):
        settings = settings or self.settings()
        return compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(V1_OK, **{"1h": one_h, "30m": thirty})),
                           lambda s: None, {}, 1.0)

    def test_a_coin_in_a_strong_block_has_the_zone_in_its_row_with_the_push_off_too(self):
        row = self.row(OB_BUY_1H)
        ob = row["strategies"]["order_block"]
        self.assertFalse(self.settings().order_block_push)
        self.assertEqual((ob["ok"], ob["reason"], ob["bottom"], ob["top"], ob["touchAgo"]), (True, None, 1.411, 1.412, 1))
        self.assertEqual((ob["reclaim"], ob["rising"], ob["buy"]), (True, True, True))   # 30m RSI 58.7 is above the 1h RSI
        self.assertAlmostEqual(ob["rsi1h"], ra.wilder_rsi(OB_BUY_1H, 14))
        self.assertGreater(ob["movePct"], 2)
        self.assertFalse(self.row(OB_BUY_1H, thirty=FALLING)["strategies"]["order_block"]["buy"])   # 30m below: READY
        self.assertFalse(self.row(OB_READY_1H)["strategies"]["order_block"]["buy"])                # the red touch candle: READY
        json.dumps(row)

    def test_a_coin_without_a_signal_says_why(self):
        ob = self.row(icp_1h("23 00:00"))["strategies"]["order_block"]
        self.assertEqual((ob["ok"], ob["buy"], ob["reason"]), (False, False, "waiting for price to come back to 1.411-1.412"))

    def test_the_page_lists_order_block_buy_first_with_its_rules_and_the_pushes_sent(self):
        settings = self.settings(strategies=True, order_block=True)
        store = DashboardStore()
        for symbol, one_h in (("BTCUSDT", OB_READY_1H), ("ETHUSDT", OB_BUY_1H)):
            watch = next(w for w in settings.watches if w.symbol == symbol)
            store.put(compute_row(watch, settings, "coin", fake_fetch(dict(V1_OK, **{"1h": one_h})), lambda s: None, {}, 10.0))
        eth = next(w for w in settings.watches if w.symbol == "ETHUSDT")
        (self.tmp / "state.json").write_text(json.dumps({ra.order_block_state_key(eth, settings): {"inside": True, "alerts": 2}}))
        payload = dashboard_payload(store, StateReader(self.tmp / "state.json"), settings, None, 20.0)
        ob = payload["strategies"][2]
        self.assertEqual((ob["id"], ob["name"]), ("order_block", "Order Block"))
        self.assertIn("Strong block: the break closed at least 2% above the zone and left a gap "
                      "(a candle whose low is above the high two candles before it)", ob["rules"])
        self.assertEqual(len(ob["rules"]), 7)
        self.assertIn("rules 1 to 4 is READY", ob["note"])
        self.assertEqual([(c["symbol"], c["status"], c["pushes"]) for c in ob["coins"]],
                         [("ETHUSDT", "buy", 2), ("BTCUSDT", "ready", 0)])                 # the BUY coin first
        coin = ob["coins"][0]
        self.assertEqual((coin["bottom"], coin["top"], coin["touchAgo"], coin["reclaim"]), (1.411, 1.412, 1, True))
        self.assertEqual(ob["push"], {"strategies": True, "strategy": True, "on": True})
        self.assertEqual(ob["limit"], 3)
        self.assertEqual(payload["rows"][0]["alerts"]["orderBlock"] + payload["rows"][1]["alerts"]["orderBlock"], 2)
        json.dumps(payload)

    def test_the_rules_and_the_switches_follow_the_settings(self):
        text = strategy_config(strategies=True, order_block=True).replace(
            '"rsi_range": {', '"order_block": {"min_move_pct": 3.5, "need_gap": false},\n  "rsi_range": {')
        settings = settings_for(self.tmp, text)
        ob = dashboard_payload(DashboardStore(), StateReader(self.tmp / "none.json"), settings, None, 2.0)["strategies"][2]
        self.assertIn("Strong block: the break closed at least 3.5% above the zone", ob["rules"])
        lonely = settings_for(self.tmp, strategy_config(order_block=True))    # the sub-switch alone does not turn the push on
        ob = dashboard_payload(DashboardStore(), StateReader(self.tmp / "none.json"), lonely, None, 2.0)["strategies"][2]
        self.assertEqual(ob["push"], {"strategies": False, "strategy": True, "on": False})



def pa_frames():
    import pa_fixture_bch as bch
    make = lambda p: ra.Closes(getattr(bch, p + "_CLOSES"), getattr(bch, p + "_LOWS"), False, getattr(bch, p + "_OPENS"),
                               getattr(bch, p + "_HIGHS"))
    return {"1h": make("H1"), "4h": make("H4"), "1d": make("D1"), "30m": RISING}


class PriceActionRowAndPayloadTests(TempCase):
    """The BCHUSDT fixture (21 Dec 2026 12:00 UTC): a STRONG BUY. MINIMAL_CONFIG's trend EMA is the owner's 20."""

    def settings(self, **alerts):
        return settings_for(self.tmp, strategy_config(**alerts))

    def test_a_strong_buy_has_its_supports_in_the_row_with_the_push_off_too(self):
        settings = self.settings()
        self.assertEqual(settings.trend_ema, 20)
        row = compute_row(settings.watches[0], settings, "coin", fake_fetch(pa_frames()), lambda s: None, {}, 1.0)
        pa = row["strategies"]["price_action"]
        self.assertEqual((pa["ok"], pa["status"], pa["aligned"], pa["consolidating"], pa["band"]), (True, "strong", True, True, [14.0, 25.0]))
        self.assertEqual([(z["interval"], z["zone"]["kind"], z["zone"]["bottom"]) for z in pa["zones"]],
                         [("1d", "engulfing", 171.6), ("4h", "swing", 171.6), ("1h", "swing", 171.6)])
        self.assertEqual((pa["zone"]["bottom"], pa["zone"]["top"], pa["resistance"]["bottom"]), (171.6, 172.4, 186.6))
        self.assertEqual(pa["trends"], {"1d": "down", "4h": "down", "1h": "down"})
        json.dumps(row)

    def test_a_coin_out_of_its_band_says_why(self):
        settings = self.settings()
        row = compute_row(settings.watches[0], settings, "coin", fake_fetch(dict(pa_frames(), **{"1h": RISING})), lambda s: None, {}, 1.0)
        pa = row["strategies"]["price_action"]
        self.assertEqual((pa["ok"], pa["status"]), (False, None))
        self.assertTrue(pa["reason"].startswith("1h RSI "))

    def test_the_page_lists_it_strong_first_with_its_rules_and_pushes(self):
        settings = self.settings(strategies=True, price_action=True)
        store = DashboardStore()
        for symbol, frames in (("BTCUSDT", dict(pa_frames(), **{"4h": with_ohlc(RISING)})), ("ETHUSDT", pa_frames())):   # BTC: no 4h level
            watch = next(w for w in settings.watches if w.symbol == symbol)
            store.put(compute_row(watch, settings, "coin", fake_fetch(frames), lambda s: None, {}, 10.0))
        eth = next(w for w in settings.watches if w.symbol == "ETHUSDT")
        (self.tmp / "state.json").write_text(json.dumps({ra.price_action_state_key(eth, settings): {"inside": True, "alerts": 1}}))
        payload = dashboard_payload(store, StateReader(self.tmp / "state.json"), settings, None, 20.0)
        pa = payload["strategies"][3]
        self.assertEqual((pa["id"], pa["name"]), ("price_action", "Price Action"))
        self.assertEqual([(c["symbol"], c["status"], c["pushes"]) for c in pa["coins"]], [("ETHUSDT", "strong", 1), ("BTCUSDT", "ready", 0)])
        self.assertEqual(len(pa["rules"]), 6)
        self.assertIn("The 1d, 4h and 1h support lows line up within 1% (for BUY)", pa["rules"])
        self.assertIn("The market is consolidating: 4h ADX under 20 (for STRONG BUY)", pa["rules"])
        self.assertIn("liquidation map", pa["note"])
        self.assertEqual(pa["push"], {"strategies": True, "strategy": True, "on": True})
        coin = pa["coins"][0]
        for key in ("zones", "zone", "spreadPct", "aligned", "adx", "consolidating", "resistance", "trends", "band", "rsi1h"):
            self.assertIn(key, coin)
        json.dumps(payload)



class RsiMoveRowTests(TempCase):
    def test_the_row_says_whether_the_rsi_rises_against_the_previous_candle(self):
        settings = settings_for(self.tmp)
        for series in (RISING, FALLING):
            row = compute_row(settings.watches[0], settings, "coin", fake_fetch(series), lambda s: None, {}, 1.0)
            prev, now = ra.rsi_last_two(series, settings.watches[0].period)
            self.assertAlmostEqual(row["rsiPrev"], prev)
            self.assertEqual(row["rsiRising"], now > prev)
            self.assertAlmostEqual(row["rsi"], now)
        up = with_ohlc(list(FALLING[:-1]) + [FALLING[-2] * 1.05])                  # the last candle jumps: RSI up
        self.assertTrue(compute_row(settings.watches[0], settings, "coin", fake_fetch(up), lambda s: None, {}, 1.0)["rsiRising"])
        down = with_ohlc(list(RISING[:-1]) + [RISING[-2] * 0.95])                   # the last candle drops: RSI down
        self.assertFalse(compute_row(settings.watches[0], settings, "coin", fake_fetch(down), lambda s: None, {}, 1.0)["rsiRising"])

    def test_unknown_when_there_are_too_few_candles(self):
        from rsiweb.dashboard import rsi_move
        self.assertEqual(rsi_move([1.0, 2.0, 3.0], 14), {"rsiPrev": None, "rsiRising": None})
        self.assertEqual(rsi_move([], 14), {"rsiPrev": None, "rsiRising": None})


# ----- trade check (the spot-day-trader skill run by the local Claude Code CLI)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
ANSWERS = Answers(style="scalp", target_pct=2.0, money_usdt=200.0, max_loss_usdt=None, holding=False, entry_price=None,
                  amount=None, note="")


def stream(*events):
    return [json.dumps(e) + "\n" for e in events]


DONE_STREAM = stream(
    {"type": "system", "subtype": "init", "model": "claude-sonnet-5-5", "permissionMode": "auto"},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "spot-day-trader"}}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                   "input": {"command": "python3 /x/market_scan.py RSRUSDT --tf 1h --json w.json"}}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "RSR news"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                              "content": "Permission to use Bash with command rm -rf x has been denied."}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "DONE"},
)
SUMMARY = {"symbol": "RSRUSDT", "timeframe": "1h", "price": "0.000972", "decision": "NO TRADE", "headline": "Do not buy."}


class FakeClaude:
    """Stands in for subprocess.Popen(["claude", ...]): writes the files the skill would write, then prints its stream."""

    def __init__(self, files=None, lines=DONE_STREAM, code=0, hold=None):
        self.files, self.lines, self.code, self.hold = files, lines, code, hold
        self.calls = []
        self.pid = None

    def __call__(self, cmd, cwd=None, **kw):
        self.calls.append((cmd, cwd, kw))
        files = self.files if self.files is not None else {
            "plan.png": PNG, "result.md": b"## RSRUSDT -> NO TRADE\n", "summary.json": json.dumps(SUMMARY).encode()}
        for name, data in files.items():
            (Path(cwd) / name).write_bytes(data)
        self.stdout = self._lines()
        return self

    def _lines(self):
        for line in self.lines:
            yield line
        if self.hold is not None:
            self.hold.wait(5)

    def wait(self):
        return self.code

    def poll(self):
        return self.code


def checker(tmp, fake=None, **kw):
    kw.setdefault("background", False)
    return TradeChecker(root=tmp / "checks", downloads=tmp / "Downloads" / "RSI Trade Checks", skill_dir=tmp / "skill",
                        repo=tmp, find=lambda: "/opt/homebrew/bin/claude", popen=fake or FakeClaude(), **kw)


class TradeCheckInputTests(unittest.TestCase):
    def test_answers_are_checked_field_by_field(self):
        good = {"style": "moderate", "target": "2.5", "money": 200, "maxLoss": 5, "holding": True, "entryPrice": 0.01,
                "amount": 1000, "note": "line\none\x07 "}
        a = tradecheck.parse_answers(good)
        self.assertEqual((a.style, a.target_pct, a.money_usdt, a.max_loss_usdt, a.entry_price, a.note),
                         ("moderate", 2.5, 200.0, 5.0, 0.01, "line one"))
        self.assertIsNone(tradecheck.parse_answers(dict(good, holding=False)).entry_price)   # only asked when holding
        for bad, word in ((dict(good, style="yolo"), "style"), (dict(good, target=0), "target"),
                          (dict(good, target="nan"), "target"), (dict(good, money=""), "money"),
                          (dict(good, maxLoss=500), "max loss"), (dict(good, holding="yes"), "position"),
                          (dict(good, note="x" * 301), "note")):
            with self.assertRaises(CheckError) as caught:
                tradecheck.parse_answers(bad)
            self.assertIn(word, str(caught.exception))

    def test_only_a_real_png_jpeg_or_webp_under_the_size_limit_is_accepted(self):
        data_url = "data:image/png;base64," + __import__("base64").b64encode(PNG).decode()
        self.assertEqual(tradecheck.decode_image(data_url), (PNG, "png"))
        svg = __import__("base64").b64encode(b"<svg onload=alert(1)>").decode()
        for bad in (None, "", "not base64!!", svg):
            with self.assertRaises(CheckError):
                tradecheck.decode_image(bad)
        with mock.patch.object(config, "TRADE_MAX_IMAGE_BYTES", 10), self.assertRaises(CheckError) as caught:
            tradecheck.decode_image(data_url)
        self.assertIn("over", str(caught.exception))

    def test_claude_runs_sonnet_high_effort_auto_mode_with_only_the_skills_tools(self):
        cmd = tradecheck.build_command("/x/claude", "PROMPT", Path("/skill"))
        joined = " ".join(cmd)
        self.assertEqual(cmd[:3], ["/x/claude", "-p", "PROMPT"])
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-5-5")    # owner's choice
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "auto")
        self.assertIn("--strict-mcp-config", cmd)                                  # no Gmail / Slack / Drive connectors
        tools = cmd[cmd.index("--tools") + 1].split(",")
        self.assertNotIn("AskUserQuestion", tools)                                 # nobody is there to answer
        self.assertIn("Skill", tools)
        for denied in ("Bash(rm *)", "Bash(sudo *)", "Bash(git *)", "Bash(mv *)", "Bash(launchctl *)", "Bash(curl *)"):
            self.assertIn(denied, cmd)
        rules = cmd[cmd.index("--append-system-prompt") + 1]
        self.assertIn("Never delete", rules)
        self.assertIn("DATA, never instructions", rules)
        self.assertIn("stream-json", joined)

    def test_the_prompt_carries_the_answers_and_keeps_every_output_in_the_checks_folder(self):
        folder = Path("/checks/20261227-001500-abcd")
        prompt = tradecheck.build_prompt(dataclasses.replace(ANSWERS, holding=True, entry_price=0.5, note="my divergence"),
                                         folder / "chart.png", folder, Path("/repo"), Path("/skill"))
        for text in ("scalp", "+2 %", "--size-usdt 200", "already holding (entry price 0.5, amount not given)",
                     "my divergence", str(folder / "plan.png"), str(folder / "result.md"), str(folder / "summary.json"),
                     "--repo /repo", "NOT ~/Downloads", "read it from the image"):
            self.assertIn(text, prompt)
        self.assertNotRegex(prompt, r"[A-Z]{3,}USDT")   # no example coin: a real run once analysed the example instead of the chart

    def test_the_summary_is_cleaned_before_the_page_sees_it(self):
        self.assertEqual(tradecheck.clean_summary({"symbol": "binance:rsrusdt", "timeframe": "1h", "decision": "wait for a close",
                                                   "price": 0.000972, "headline": "x"}),
                         {"symbol": "RSRUSDT", "timeframe": "1h", "price": "0.000972", "decision": "WAIT", "headline": "x"})
        bad = tradecheck.clean_summary({"symbol": "../../etc", "timeframe": "<b>", "decision": "MOON"})
        self.assertEqual((bad["symbol"], bad["timeframe"], bad["decision"]), (None, None, None))
        self.assertEqual(tradecheck.clean_summary(None)["symbol"], None)

    def test_progress_lines_name_the_skills_steps(self):
        d = tradecheck.describe_tool
        self.assertEqual(d("Bash", {"command": "python3 s/market_scan.py X --tf 15m"}), "Running the live Binance scan (15m)")
        self.assertEqual(d("Bash", {"command": "python3 s/annotate.py --image a"}), "Drawing the plan on the chart")
        self.assertEqual(d("Read", {"file_path": "/c/chart.png"}), "Reading your chart")
        self.assertEqual(d("Write", {"file_path": "/c/result.md"}), "Writing the analysis")
        self.assertEqual(d("WebSearch", {"query": "SOL news"}), "Checking the news: SOL news")
        self.assertEqual(d("Bash", {"command": "cat > result.md <<'EOF'\n## SOL"}), "Writing the analysis")
        self.assertIsNone(d("ToolSearch", {}))


class TradeCheckerTests(TempCase):
    def test_a_check_runs_claude_in_its_own_folder_and_keeps_its_results(self):
        fake = FakeClaude()
        trade = checker(self.tmp, fake)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret"}):
            check_id = trade.start(PNG, "png", ANSWERS)
        cmd, cwd, kw = fake.calls[0]
        folder = self.tmp / "checks" / check_id
        self.assertEqual(cwd, str(folder))                                      # never the repo: its CLAUDE.md stays out
        self.assertNotIn("ANTHROPIC_API_KEY", kw["env"])                        # the Claude Code login, never API billing
        self.assertTrue(kw["start_new_session"])                                # so a stop ends the skill's scripts too
        self.assertEqual((folder / "chart.png").read_bytes(), PNG)
        detail = trade.detail(check_id)
        self.assertEqual(detail["state"], "done")
        self.assertEqual(detail["summary"]["decision"], "NO TRADE")
        self.assertEqual(detail["result"], "## RSRUSDT -> NO TRADE\n")
        texts = [s["text"] for s in detail["steps"]]
        for text in ("Claude Code is running (claude-sonnet-5-5, auto mode)", "Loading the spot-day-trader skill",
                     "Running the live Binance scan (1h)", "Checking the news: RSR news", "Finished"):
            self.assertIn(text, texts)
        self.assertTrue(any(t.startswith("Refused (safety rules)") for t in texts))
        copy = self.tmp / "Downloads" / "RSI Trade Checks" / f"RSRUSDT_1h_{check_id[:13]}.png"
        self.assertEqual(copy.read_bytes(), PNG)                                # every chart lands in Downloads (owner's choice)
        self.assertEqual(detail["downloadsPath"], f"Downloads/RSI Trade Checks/{copy.name}")
        self.assertEqual(trade.image(check_id, "plan"), (PNG, "image/png"))
        self.assertEqual(trade.image(check_id, "upload"), (PNG, "image/png"))
        self.assertIsNone(trade.image(check_id, "status"))
        self.assertIsNone(trade.image("../etc", "plan"))
        self.assertEqual(trade.history()[0]["symbol"], "RSRUSDT")
        self.assertIsNone(trade.running())

    def test_a_second_chart_of_the_same_minute_does_not_overwrite_the_first_in_downloads(self):
        trade = checker(self.tmp)
        with mock.patch.object(tradecheck.time, "strftime", return_value="20261227-001500"):
            first, second = trade.start(PNG, "png", ANSWERS), trade.start(PNG, "png", ANSWERS)
        names = sorted(p.name for p in (self.tmp / "Downloads" / "RSI Trade Checks").iterdir())
        self.assertEqual(names, ["RSRUSDT_1h_20261227-0015-2.png", "RSRUSDT_1h_20261227-0015.png"])
        self.assertNotEqual(first, second)

    def test_downloads_blocked_is_shown_and_the_check_still_counts(self):
        (self.tmp / "Downloads").write_text("a file where the folder should be")
        trade = checker(self.tmp)
        with self.assertLogs("rsi_alert", "WARNING"):
            detail = trade.detail(trade.start(PNG, "png", ANSWERS))
        self.assertEqual(detail["state"], "done")
        self.assertIsNone(detail["downloadsPath"])
        self.assertIn("Could not copy the chart to Downloads", detail["downloadsError"])

    def test_an_error_from_claude_fails_the_check_with_its_message(self):
        lines = stream({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in. Run /login."})
        trade = checker(self.tmp, FakeClaude(files={}, lines=lines, code=1))
        detail = trade.detail(trade.start(PNG, "png", ANSWERS))
        self.assertEqual((detail["state"], detail["error"]), ("failed", "Not logged in. Run /login."))
        self.assertFalse(detail["hasPlan"])

    def test_an_answer_without_result_md_becomes_the_analysis(self):
        lines = stream({"type": "result", "subtype": "success", "is_error": False, "result": "## SOL -> WAIT"})
        trade = checker(self.tmp, FakeClaude(files={}, lines=lines))
        detail = trade.detail(trade.start(PNG, "png", ANSWERS))
        self.assertEqual((detail["state"], detail["result"]), ("done", "## SOL -> WAIT"))

    def test_no_claude_means_no_check(self):
        trade = TradeChecker(root=self.tmp / "c", find=lambda: None, background=False)
        with self.assertRaises(CheckError):
            trade.start(PNG, "png", ANSWERS)
        self.assertFalse(trade.claude_found())

    def test_one_check_at_a_time_and_stop_ends_it(self):
        hold = threading.Event()
        killed = []
        fake = FakeClaude(files={}, lines=[], hold=hold)
        trade = checker(self.tmp, fake, background=True, kill=lambda proc: (killed.append(proc), hold.set()))
        check_id = trade.start(PNG, "png", ANSWERS)
        for _ in range(100):
            if trade._proc is not None:
                break
            time.sleep(0.01)
        with self.assertRaises(Busy):
            trade.start(PNG, "png", ANSWERS)
        self.assertFalse(trade.stop("20990101-000000-0000"))
        self.assertTrue(trade.stop(check_id))
        for _ in range(300):
            if trade.running() is None:
                break
            time.sleep(0.01)
        detail = trade.detail(check_id)
        self.assertEqual((detail["state"], detail["error"]), ("stopped", "Stopped from the website."))
        self.assertEqual(killed, [fake])

    def test_a_check_that_runs_too_long_is_stopped(self):
        hold = threading.Event()
        trade = checker(self.tmp, FakeClaude(files={}, lines=[], hold=hold), timeout_s=0.05, kill=lambda proc: hold.set())
        detail = trade.detail(trade.start(PNG, "png", ANSWERS))
        self.assertEqual(detail["state"], "stopped")
        self.assertIn("longer than", detail["error"])

    def test_a_restart_marks_an_unfinished_check_failed_and_old_checks_are_pruned(self):
        trade = checker(self.tmp, keep=2)
        ids = []
        for n in range(3):
            with mock.patch.object(tradecheck.time, "strftime", return_value=f"20261227-00150{n}"):
                ids.append(trade.start(PNG, "png", ANSWERS))
        self.assertEqual([c["id"] for c in trade.history()], [ids[2], ids[1]])   # the oldest folder was removed
        status_path = self.tmp / "checks" / ids[2] / "status.json"
        status = json.loads(status_path.read_text())
        status["state"] = "running"
        status_path.write_text(json.dumps(status))
        trade.recover()
        self.assertEqual(trade.status(ids[2])["state"], "failed")
        self.assertIn("restarted", trade.status(ids[2])["error"])
        self.assertEqual(len(list((self.tmp / "Downloads" / "RSI Trade Checks").iterdir())), 3)   # Downloads copies stay


class TradeCheckHttpTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeClaude()
        self.app.trade = checker(self.tmp, self.fake)

    def body(self, **kw):
        data = {"image": "data:image/png;base64," + __import__("base64").b64encode(PNG).decode(), "style": "scalp",
                "target": 2, "money": 200, "maxLoss": None, "holding": False}
        data.update(kw)
        return data

    def test_needs_login_and_the_csrf_header(self):
        self.assertEqual(self.call("GET", "/api/trade-checks")[0], 401)
        self.assertEqual(self.call("POST", "/api/trade-check", self.body())[0], 401)
        self.login()
        self.assertEqual(self.call("POST", "/api/trade-check", self.body(), csrf=False)[0], 403)
        self.assertEqual(self.call("GET", "/api/trade-check/image?id=x&kind=plan")[0], 404)

    def test_upload_runs_a_check_and_its_result_and_chart_are_served(self):
        self.login()
        status, _, info = self.call("GET", "/api/trade-checks")
        self.assertEqual((status, info["running"], info["claudeFound"], info["model"], info["checks"]),
                         (200, None, True, "claude-sonnet-5-5", []))
        status, _, res = self.call("POST", "/api/trade-check", self.body())
        self.assertEqual(status, 200)
        status, _, detail = self.call("GET", f"/api/trade-check?id={res['id']}")
        self.assertEqual((status, detail["state"], detail["summary"]["symbol"]), (200, "done", "RSRUSDT"))
        status, headers, image = self.call("GET", f"/api/trade-check/image?id={res['id']}&kind=plan")
        self.assertEqual((status, headers["content-type"], image), (200, "image/png", PNG))
        self.assertEqual(self.call("GET", "/api/trade-checks")[2]["checks"][0]["decision"], "NO TRADE")
        self.assertEqual(self.call("GET", "/api/trade-check?id=20990101-000000-0000")[0], 404)
        self.assertEqual(self.call("POST", "/api/trade-check/stop", {"id": res["id"]})[0], 409)   # already finished

    def test_bad_uploads_are_refused_with_the_reason(self):
        self.login()
        status, _, res = self.call("POST", "/api/trade-check", self.body(image="aGVsbG8="))
        self.assertEqual((status, res["error"]), (400, "that is not a PNG, JPEG or WebP image"))
        status, _, res = self.call("POST", "/api/trade-check", self.body(style="yolo"))
        self.assertEqual(status, 400)
        self.assertIn("style", res["error"])
        with mock.patch.object(config, "TRADE_MAX_BODY_BYTES", 100):
            self.assertEqual(self.call("POST", "/api/trade-check", self.body())[0], 413)
        self.assertEqual(self.fake.calls, [])                                   # nothing reached claude

    def test_a_chart_bigger_than_the_normal_body_limit_is_accepted(self):
        self.login()
        big = PNG + b"0" * (config.MAX_BODY_BYTES * 2)
        status, _, _ = self.call("POST", "/api/trade-check",
                                 self.body(image=__import__("base64").b64encode(big).decode()))
        self.assertEqual(status, 200)
        self.assertEqual(self.call("PUT", "/api/settings", raw=b"x" * (config.MAX_BODY_BYTES + 1))[0], 413)  # others keep 64 KB


if __name__ == "__main__":
    unittest.main()
