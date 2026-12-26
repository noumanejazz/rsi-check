"""HTTP glue: turns a socket request into a Request, checks CSRF and login, calls the endpoint registered in the
Router, and sends the Response. Endpoints themselves live in api.py and know nothing about sockets."""

from __future__ import annotations

import http.cookies
import http.server
import ipaddress
import json
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

import rsi_alert as ra

from . import config
from .app import App

log = ra.log

SAFE_METHODS = ("GET", "HEAD")


class HttpError(Exception):
    """Raised by an endpoint (or the glue) to answer with an error: {"error": message}."""

    def __init__(self, status: int, message: str, headers: Optional[Dict[str, str]] = None) -> None:
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


@dataclass
class Request:
    method: str
    path: str
    headers: Mapping[str, str]
    address: str                        # who is calling (Cloudflare's header when present, else the socket)
    secure: bool                        # the page was loaded over https (through the tunnel)
    token: Optional[str]                # the session cookie, if any
    read_body: Callable[[int], bytes]
    consumed: bool = False              # the body was read (json() was called)
    query: Mapping[str, str] = field(default_factory=dict)   # ?name=value pairs of the URL

    def json(self, limit: int = config.MAX_BODY_BYTES) -> Dict[str, Any]:
        """The JSON object in the body; HttpError for anything else. `limit` is raised only by the chart upload."""
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            raise HttpError(415, "send JSON")
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            raise HttpError(411, "Content-Length required")
        if not 0 <= length <= limit:
            raise HttpError(413, "request too large")
        self.consumed = True
        try:
            data = json.loads(self.read_body(length).decode("utf-8") or "null")
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "not valid JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "expected a JSON object")
        return data


@dataclass
class Response:
    status: int = 200
    data: Any = None                    # JSON body, unless `body` is set
    body: Optional[bytes] = None
    content_type: str = "application/json"
    headers: Dict[str, str] = field(default_factory=dict)


Endpoint = Callable[[App, Request], Response]


@dataclass(frozen=True)
class Route:
    handler: Endpoint
    auth: bool = True                   # False only for the login page's own calls


class Router:
    def __init__(self) -> None:
        self._routes: Dict[Tuple[str, str], Route] = {}

    def add(self, method: str, path: str, handler: Endpoint, auth: bool = True) -> None:
        self._routes[(method, path)] = Route(handler, auth)

    def find(self, method: str, path: str) -> Optional[Route]:
        return self._routes.get((method, path))

    def knows(self, path: str) -> bool:
        return any(p == path for _, p in self._routes)


def resolve_static(static_dir: Path, url_path: str) -> Optional[Tuple[Path, str]]:
    """(file, content type) for a URL under static/, or None. Only known file types, nothing outside the folder,
    no hidden files."""
    rel = "index.html" if url_path == "/" else urllib.parse.unquote(url_path).lstrip("/")
    if not rel or "\x00" in rel or "\\" in rel:
        return None
    root = static_dir.resolve()
    try:
        target = (root / rel).resolve()
    except (OSError, ValueError):
        return None
    if root not in target.parents or not target.is_file():
        return None
    if any(part.startswith(".") for part in target.relative_to(root).parts):
        return None
    content_type = config.CONTENT_TYPES.get(target.suffix.lower())
    return (target, content_type) if content_type else None


class Handler(http.server.BaseHTTPRequestHandler):
    app: App = None  # type: ignore[assignment]        # bound by make_server
    router: Router = None  # type: ignore[assignment]
    server_version = "rsi-web"
    sys_version = ""
    timeout = config.HANDLER_TIMEOUT_S

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class signature
        pass  # the 15 s polls would flood the log; events that matter are logged where they happen

    # ----- request details

    def _token(self) -> Optional[str]:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            cookie = http.cookies.SimpleCookie(raw)
        except http.cookies.CookieError:
            return None
        morsel = cookie.get(config.SESSION_COOKIE)
        return morsel.value if morsel else None

    def _address(self) -> str:
        forwarded = (self.headers.get("CF-Connecting-IP") or "").strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return self.client_address[0]

    def _same_origin(self) -> bool:
        """A state-changing call needs our header (a page on another site cannot add it) and, when the browser
        says where the call comes from, that origin must be this site."""
        if self.headers.get(config.CSRF_HEADER) != "1":
            return False
        origin = self.headers.get("Origin")
        return not origin or urllib.parse.urlparse(origin).netloc == (self.headers.get("Host") or "")

    def _discard_body(self) -> None:
        """Reads (a bounded amount of) a body the endpoint never looked at, so the client can still read our error
        instead of getting a connection reset."""
        try:
            remaining = min(max(int(self.headers.get("Content-Length") or 0), 0), config.DRAIN_LIMIT_BYTES)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (ValueError, OSError):
            pass
        self.close_connection = True

    # ----- sending

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (extra or {}):
            self.send_header("Cache-Control", "no-store")
        for name, value in config.SECURITY_HEADERS.items():
            self.send_header(name, value)
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _respond(self, response: Response) -> None:
        body = response.body if response.body is not None else json.dumps(response.data).encode("utf-8")
        self._send(response.status, body, response.content_type, response.headers)

    def _error(self, status: int, message: str, extra: Optional[Dict[str, str]] = None) -> None:
        self._respond(Response(status, {"error": message}, headers=extra or {}))

    # ----- routing

    def do_GET(self) -> None:
        self._route("GET")

    def do_HEAD(self) -> None:
        self._route("HEAD")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_DELETE(self) -> None:
        self._route("DELETE")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    def do_OPTIONS(self) -> None:
        self._error(405, "method not allowed")

    def _route(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if not path.startswith("/api/"):
                self._static(method, path)
                return
            route = self.router.find(method, path)
            if route is None:
                self._error(405 if self.router.knows(path) else 404, "not found")
                return
            request = Request(method, path, self.headers, self._address(),
                              (self.headers.get("X-Forwarded-Proto") or "").lower() == "https",
                              self._token(), self.rfile.read,
                              query=dict(urllib.parse.parse_qsl(parsed.query[:512])))
            try:
                if method not in SAFE_METHODS and not self._same_origin():
                    raise HttpError(403, "cross-site request refused")
                if route.auth and not self.app.auth.valid(request.token):
                    raise HttpError(401, "log in first")
                self._respond(route.handler(self.app, request))
            except HttpError as exc:
                if not request.consumed:
                    self._discard_body()
                self._error(exc.status, exc.message, exc.headers)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("website: request failed: %s %s", method, self.path.split("?")[0])
            try:
                self._error(500, "internal error")
            except OSError:
                pass

    def _static(self, method: str, path: str) -> None:
        if method not in SAFE_METHODS:
            self._error(405, "method not allowed")
            return
        found = resolve_static(self.app.static_dir, path)
        if found is None:
            self._error(404, "not found")
            return
        file, content_type = found
        try:
            body = file.read_bytes()
        except OSError:
            self._error(404, "not found")
            return
        self._send(200, body, content_type)


class WebServer(http.server.ThreadingHTTPServer):
    """One thread per request, with a real accept backlog: the default of 5 reset the surplus of a browser's burst of ~25 requests."""
    daemon_threads = True
    request_queue_size = config.LISTEN_BACKLOG


def make_server(app: App, router: Router, port: int, host: str = "127.0.0.1") -> http.server.ThreadingHTTPServer:
    """The HTTP server, bound to loopback by default (the tunnel connects from the same machine)."""
    handler = type("BoundHandler", (Handler,), {"app": app, "router": router})
    return WebServer((host, port), handler)
