"""Paths and tunable limits of the website. Importing this module reads and writes nothing."""

from __future__ import annotations

import re
from pathlib import Path

import rsi_alert as ra

BASE_DIR = ra.BASE_DIR
STATIC_DIR = Path(__file__).resolve().parent / "static"
CONFIG_PATH = ra.CONFIG_PATH
OVERLAY_PATH = BASE_DIR / ra.OVERLAY_NAME  # the website's settings; they win over config.json
STATE_PATH = ra.STATE_PATH                  # read only
ENV_PATH = ra.ENV_PATH
CACHE_PATH = BASE_DIR / "web-cache.json"    # the last table, so a restart does not start empty
URL_PATH = BASE_DIR / "web.url"             # the current quick-tunnel address
LOG_PATH = ra.LOG_DIR / "web.log"           # in logs/, with every other log
ICON_DIR = BASE_DIR / "icons"               # coin icons downloaded from Binance (see icons.py); safe to delete
SESSIONS_PATH = BASE_DIR / "web-sessions.json"  # logged-in devices (hashed tokens), so a restart keeps them

# login
PASSWORD_ENV_KEY = "WEB_PASSWORD_HASH"
PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 12
SESSION_COOKIE = "rsi_session"
SESSION_TTL_S = 365 * 86400      # one login per device lasts a year
MAX_SESSIONS = 20                # devices logged in at once; the oldest login makes room
LOGIN_FREE_FAILURES = 5          # wrong passwords from one address before it is slowed down
LOGIN_GLOBAL_PER_HOUR = 60       # wrong passwords from everyone; then nobody can try until the hour has passed
LOGIN_TRACKED_ADDRESSES = 1000

# http
CSRF_HEADER = "X-RSI-Web"
MAX_BODY_BYTES = 64 * 1024
DRAIN_LIMIT_BYTES = 1024 * 1024  # an unwanted request body is read (and dropped) up to this much
HANDLER_TIMEOUT_S = 15
LISTEN_BACKLOG = 128             # connections that may wait to be accepted (macOS caps it at kern.ipc.somaxconn = 128). Python's
                                 # default is 5: a browser opens ~25 file requests at once, the surplus got "connection reset" and
                                 # a module that fails to load leaves the page on "Loading…" for good (measured: 39% of a 12-wide burst)
REFRESH_COOLDOWN_S = 30
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
CONTENT_TYPES = {  # the only file types the static server hands out
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
}

# table
REFRESH_WORKERS = 40             # requests in flight at once (each takes about 0.3 s, so 40 can keep ~130 a second going)
REFRESH_REQUEST_GAP_S = 0.010    # at most one request STARTS every 10 ms (100 a second): a pass of 900 calls (300 coins) takes about 9 s
KLINES_WEIGHT = 2                # Binance weight of one klines call (read from its used-weight header; same for limit 3 or 1000)
REFRESH_WEIGHT_BUDGET = 3000     # the website's own cap: half of Binance's limit in any rolling REFRESH_WEIGHT_WINDOW_S
REFRESH_WEIGHT_WINDOW_S = 60     # (300 coins = 900 calls = 1800 weight, so one pass fits and runs flat out; 500 coins = 3000)
# Binance allows 6000 request weight per minute per IP (checked on exchangeInfo.rateLimits); a klines call weighs 2.
# A pass of 200 coins is 600 calls = 1200 weight. The guard reads Binance's own used-weight header, which counts every
# program on this IP (the alert run, the phone snapshot), and keeps the website far below the limit.
BINANCE_WEIGHT_LIMIT = 6000
QUOTA_SLOW_FRACTION = 0.65       # at 65 % of the minute's weight (above our own 50 % cap): pause the workers for QUOTA_SLOW_PAUSE_S
QUOTA_STOP_FRACTION = 0.80       # at 80 %: end the pass and wait QUOTA_STOP_PAUSE_S
QUOTA_CHECK_EVERY = 25           # coins between checks (75 calls, 150 weight)
QUOTA_SLOW_PAUSE_S = 15
QUOTA_STOP_PAUSE_S = 60
RATE_LIMIT_PAUSE_S = 60          # Binance answered HTTP 429: everyone waits this long
BAN_PAUSE_S = 300                # HTTP 418 (IP banned for a while): back right off
QUOTA_PROBE_URL = "https://api.binance.com/api/v3/ping"   # weight 1; every weighted answer carries the used weight
MIN_PASS_GAP_S = 10              # a pass that takes longer than web.refresh_minutes still waits this long
ENGINE_STALE_S = 15 * 60         # "alerts last checked" older than this is shown as a warning

# tunnel
TUNNEL_BACKOFF_MIN_S = 5
TUNNEL_BACKOFF_MAX_S = 60
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
TUNNEL_NOT_A_SITE = frozenset({"https://api.trycloudflare.com"})  # cloudflared logs its own API address too
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")   # a LaunchAgent's PATH does not include Homebrew

# trade check: a chart screenshot analysed by the spot-day-trader skill through the local Claude Code CLI (tradecheck.py)
TRADE_DIR = BASE_DIR / "trade-checks"                          # one folder per check (gitignored; safe to delete)
TRADE_DOWNLOADS_DIR = Path.home() / "Downloads" / "RSI Trade Checks"   # every drawn chart is copied here (owner's choice)
TRADE_SKILL_DIR = Path.home() / ".claude" / "skills" / "spot-day-trader"
TRADE_MODEL = "claude-sonnet-5-5"   # owner's choice: Sonnet 5.5, high effort, auto permission mode
TRADE_EFFORT = "high"
TRADE_MAX_IMAGE_BYTES = 8 * 1024 * 1024
TRADE_MAX_BODY_BYTES = 12 * 1024 * 1024   # the image travels as base64 in JSON (4/3 of its size) plus the form answers
TRADE_TIMEOUT_S = 20 * 60          # a check that runs longer is stopped (one takes about 3 to 8 minutes)
TRADE_KEEP = 30                    # check folders kept in TRADE_DIR; older ones are removed (never the Downloads copies)
TRADE_MAX_STEPS = 80               # progress lines kept per check
