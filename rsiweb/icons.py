"""Coin icons. Each icon is downloaded once from Binance's own asset list, kept in a folder on the Mac and served by the
website itself: the page's security policy only allows images from the site, and nothing is loaded from outside in the
browser. A coin without an icon (yet) shows a coloured letter badge instead (see static/js/coin-icon.js).

Safety: only https://bin.bnbstatic.com/ addresses are fetched, every download is size-capped and must really be a PNG, JPEG
or WebP (never an SVG, which could carry script), and only a plain coin name (A-Z, 0-9) ever becomes a file name."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional, Tuple

import rsi_alert as ra

log = ra.log

ASSET_LIST_URL = "https://www.binance.com/bapi/asset/v2/public/asset/asset/get-all-asset"
ICON_HOST = "bin.bnbstatic.com"
MAX_ICON_BYTES = 300 * 1024
MAX_LIST_BYTES = 8 * 1024 * 1024
LIST_MAX_AGE_S = 24 * 3600       # the asset list is read again at most once a day
RETRY_MISSING_S = 24 * 3600      # a coin Binance lists no icon for is asked about again after a day
RETRY_ERROR_S = 3600             # a failed or invalid download is retried after an hour
DOWNLOAD_GAP_S = 0.25            # polite pause between two downloads
PASS_EVERY_S = 120               # how often the background thread looks for coins that still need an icon
NAME_RE = re.compile(r"^[A-Z0-9]{1,20}$")
KINDS = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def base_asset(symbol: str) -> Optional[str]:
    """BTCUSDT -> BTC. None for a name that is not a plain <coin>USDT pair."""
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    return base if NAME_RE.match(base) else None


def sniff(data: bytes) -> Optional[str]:
    """The extension ("png", "jpg" or "webp") when the bytes really are that kind of image, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def fetch_url(url: str, limit: int) -> bytes:
    """GET `url` (one attempt chain through the project's HTTP helper); FetchError when it fails or is bigger than `limit`."""
    data = ra.http_request(urllib.request.Request(url, headers={"User-Agent": ra.USER_AGENT}))
    if len(data) > limit:
        raise ra.FetchError(f"answer is {len(data)} bytes, over the {limit} limit")
    return data


def parse_asset_list(raw: bytes) -> Dict[str, str]:
    """Binance's answer -> {coin: icon address}, keeping only plain coin names with an address on Binance's image host."""
    try:
        items = json.loads(raw)["data"]
        out: Dict[str, str] = {}
        for item in items:
            code, url = item.get("assetCode"), item.get("logoUrl")
            if isinstance(code, str) and isinstance(url, str) and NAME_RE.match(code) and _allowed(url):
                out[code] = url
        return out
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ra.FetchError(f"unexpected asset list: {type(exc).__name__}: {exc}") from None


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlparse(url)
    return parts.scheme == "https" and parts.hostname == ICON_HOST


class IconStore:
    """The icons folder plus the background job that fills it. `symbols()` says which coins are on the page now."""

    def __init__(self, directory: Path, symbols: Callable[[], Iterable[str]],
                 fetch: Callable[[str, int], bytes] = fetch_url, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.dir = directory
        self._symbols, self._fetch, self._clock, self._sleep = symbols, fetch, clock, sleep
        self._assets: Optional[Dict[str, str]] = None
        self._assets_at = 0.0
        self._retry: Dict[str, float] = {}      # coin -> not before this time
        self._lock = threading.Lock()

    # ----- reading (the request handlers)

    def find(self, base: str) -> Optional[Path]:
        if not NAME_RE.match(base):
            return None
        for ext in KINDS:
            path = self.dir / f"{base}.{ext}"
            if path.is_file():
                return path
        return None

    def read(self, base: str) -> Optional[Tuple[bytes, str]]:
        """(bytes, content type) of a coin's icon, or None when it has none yet."""
        path = self.find(base)
        if path is None:
            return None
        try:
            return path.read_bytes(), KINDS[path.suffix.lstrip(".")]
        except OSError:
            return None

    # ----- filling the folder (the background thread)

    def _asset_list(self) -> Optional[Dict[str, str]]:
        """Binance's coin -> icon address list, read again once a day (kept in icons/assets.json across restarts)."""
        now = self._clock()
        if self._assets is None:
            try:
                saved = json.loads((self.dir / "assets.json").read_text(encoding="utf-8"))
                self._assets, self._assets_at = dict(saved["assets"]), float(saved["at"])
            except (OSError, ValueError, KeyError, TypeError):
                self._assets = None
        if self._assets is not None and now - self._assets_at < LIST_MAX_AGE_S:
            return self._assets
        try:
            fresh = parse_asset_list(self._fetch(ASSET_LIST_URL, MAX_LIST_BYTES))
        except ra.FetchError as exc:
            log.warning("website: coin icon list unavailable: %s", exc)
            return self._assets      # an old list still works; None means try again later
        self._assets, self._assets_at = fresh, now
        self._write("assets.json", json.dumps({"at": now, "assets": fresh}).encode("utf-8"))
        return fresh

    def _write(self, name: str, data: bytes) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{name}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, self.dir / name)

    def sync(self) -> int:
        """One pass: download the icon of every coin on the page that has none. Returns how many were saved."""
        bases = sorted({b for b in (base_asset(s) for s in self._symbols()) if b})
        now = self._clock()
        missing = [b for b in bases if self.find(b) is None and self._retry.get(b, 0.0) <= now]
        if not missing:
            return 0
        assets = self._asset_list()
        if assets is None:
            return 0
        saved = 0
        for base in missing:
            url = assets.get(base)
            if url is None:
                self._retry[base] = now + RETRY_MISSING_S
                continue
            self._sleep(DOWNLOAD_GAP_S)
            try:
                data = self._fetch(url, MAX_ICON_BYTES)
            except ra.FetchError as exc:
                log.warning("website: icon of %s not downloaded: %s", base, exc)
                self._retry[base] = now + RETRY_ERROR_S
                continue
            ext = sniff(data)
            if ext is None or len(data) > MAX_ICON_BYTES:
                log.warning("website: icon of %s refused: not a PNG, JPEG or WebP image of a sane size", base)
                self._retry[base] = now + RETRY_ERROR_S
                continue
            self._write(f"{base}.{ext}", data)
            saved += 1
        if saved:
            log.info("website: %d coin icon(s) saved", saved)
        return saved

    def run(self, stop: threading.Event) -> None:
        """The background loop: look for coins without an icon now and then, until `stop` is set."""
        while not stop.is_set():
            try:
                self.sync()
            except Exception:  # an icon problem must never take the website down
                log.exception("website: icon pass failed")
            stop.wait(PASS_EVERY_S)
