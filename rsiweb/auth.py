"""The website password (hashed in .env), login throttling and sessions."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import config


def hash_password(password: str, salt: Optional[bytes] = None, iterations: int = config.PBKDF2_ITERATIONS) -> str:
    """`pbkdf2_sha256$iterations$salt$hash` (hex), the form kept in .env as WEB_PASSWORD_HASH."""
    salt = secrets.token_bytes(16) if salt is None else salt
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def parse_password_hash(stored: str) -> Optional[Tuple[int, bytes, bytes]]:
    """(iterations, salt, digest) of a hash made by hash_password, or None when it is not one."""
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        number = int(iterations)
        salt, digest = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
    except ValueError:
        return None
    if scheme != "pbkdf2_sha256" or not 1 <= number <= 10_000_000 or not salt or len(digest) != 32:
        return None
    return number, salt, digest


def verify_password(password: str, stored: str) -> bool:
    parsed = parse_password_hash(stored)
    if parsed is None:
        return False
    iterations, salt, expected = parsed
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def write_env_value(path: Path, key: str, value: str) -> None:
    """Sets `key=value` in .env (every other line untouched), atomically, readable by the owner only."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pattern = re.compile(rf"\s*{re.escape(key)}\s*=")
    out: List[str] = []
    done = False
    for line in lines:
        if pattern.match(line):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue  # a repeated key is dropped
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(out) + "\n")
    os.replace(tmp, path)


def session_cookie(token: str, max_age: int, secure: bool) -> str:
    """The Set-Cookie value for the session (max_age 0 deletes it). `secure` only when the page came over https."""
    parts = [f"{config.SESSION_COOKIE}={token}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


class LoginBlocked(Exception):
    """Too many wrong passwords: try again in `retry_after` seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"try again in {retry_after} s")
        self.retry_after = retry_after


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Auth:
    """One password, session tokens, and a delay that grows with wrong passwords.

    With `sessions_path` the logged-in devices survive a restart: the file holds only a SHA-256 of each token (a
    copy of the file cannot log anyone in), is private to the owner, and is discarded when the password changes."""

    def __init__(self, password_hash: str, clock: Callable[[], float] = time.time,
                 sessions_path: Optional[Path] = None) -> None:
        self._hash = password_hash
        self._clock = clock
        self._path = sessions_path
        self._lock = threading.Lock()
        self._sessions: Dict[str, float] = {}                 # token digest -> expires at
        self._failures: Dict[str, Tuple[int, float]] = {}     # address -> (wrong in a row, last wrong at)
        self._failure_times: List[float] = []                 # every address, last hour
        self._load()

    def _password_id(self) -> str:
        return hashlib.sha256(self._hash.encode("utf-8")).hexdigest()[:16]

    def _load(self) -> None:
        if self._path is None:
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("password") != self._password_id():
                self._save()  # made under another password: nobody stays logged in, and it is forgotten for good
                return
            now = self._clock()
            self._sessions = {k: float(v) for k, v in data["sessions"].items() if float(v) > now}
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            self._sessions = {}

    def _save(self) -> None:
        """Writes the session file (caller holds the lock). A failure only means a restart logs you out."""
        if self._path is None:
            return
        try:
            tmp = self._path.with_name(self._path.name + ".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"password": self._password_id(), "sessions": self._sessions}, handle)
            os.replace(tmp, self._path)
        except OSError:
            pass

    def _retry_after(self, address: str, now: float) -> int:
        self._failure_times = [t for t in self._failure_times if now - t < 3600]
        if len(self._failure_times) >= config.LOGIN_GLOBAL_PER_HOUR:
            return int(3600 - (now - self._failure_times[0])) + 1
        count, last = self._failures.get(address, (0, 0.0))
        if count >= config.LOGIN_FREE_FAILURES:
            wait = min(60 * 2 ** (count - config.LOGIN_FREE_FAILURES), 3600)
            if last + wait > now:
                return int(last + wait - now) + 1
        return 0

    def login(self, address: str, password: str) -> Optional[str]:
        """A new session token, or None for a wrong password. Raises LoginBlocked while the address (or
        everyone) is being slowed down; a blocked attempt is not even checked."""
        now = self._clock()
        with self._lock:
            wait = self._retry_after(address, now)
        if wait:
            raise LoginBlocked(wait)
        ok = verify_password(password, self._hash)  # slow on purpose; outside the lock
        with self._lock:
            if not ok:
                count, _ = self._failures.get(address, (0, 0.0))
                self._failures[address] = (count + 1, now)
                self._failure_times.append(now)
                if len(self._failures) > config.LOGIN_TRACKED_ADDRESSES:
                    oldest = sorted(self._failures, key=lambda a: self._failures[a][1])
                    for stale in oldest[:len(self._failures) - config.LOGIN_TRACKED_ADDRESSES]:
                        del self._failures[stale]
                return None
            self._failures.pop(address, None)
            self._sessions = {t: e for t, e in self._sessions.items() if e > now}
            while len(self._sessions) >= config.MAX_SESSIONS:  # the oldest login makes room
                del self._sessions[min(self._sessions, key=lambda t: self._sessions[t])]
            token = secrets.token_urlsafe(32)
            self._sessions[_digest(token)] = now + config.SESSION_TTL_S
            self._save()
            return token

    def valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        with self._lock:
            expires = self._sessions.get(_digest(token))
            return expires is not None and expires > self._clock()

    def change_password(self, new_hash: str) -> None:
        """Switches to a new password hash. Every device is logged out: its login was made under the old password."""
        with self._lock:
            self._hash = new_hash
            self._sessions = {}
            self._failures = {}
            self._save()

    def logout(self, token: Optional[str]) -> None:
        with self._lock:
            if self._sessions.pop(_digest(token or ""), None) is not None:
                self._save()
