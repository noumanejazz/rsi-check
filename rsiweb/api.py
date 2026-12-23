"""The /api/* endpoints. Each one is `def name(app, req) -> Response`; build_router() lists them.
To add an endpoint: write the function here and add one line in build_router()."""

from __future__ import annotations

import rsi_alert as ra

from . import config
from .app import App
from .auth import LoginBlocked, session_cookie
from .dashboard import dashboard_payload
from .server import HttpError, Request, Response, Router
from .settings import apply_changes, describe_settings

log = ra.log


def ok(data=None, status: int = 200, headers=None) -> Response:
    return Response(status, {"ok": True} if data is None else data, headers=headers or {})


# ----- session


def session(app: App, req: Request) -> Response:
    return ok({"authenticated": app.auth.valid(req.token)})


def login(app: App, req: Request) -> Response:
    password = req.json().get("password")
    if not isinstance(password, str) or not password or len(password) > 256:
        raise HttpError(400, "enter the password")
    try:
        token = app.auth.login(req.address, password)
    except LoginBlocked as exc:
        log.warning("website: login from %s blocked for %d s", req.address, exc.retry_after)
        raise HttpError(429, f"too many wrong passwords, try again in {exc.retry_after} s",
                        {"Retry-After": str(exc.retry_after)})
    if token is None:
        log.warning("website: wrong password from %s", req.address)
        raise HttpError(401, "wrong password")
    log.info("website: login from %s", req.address)
    return ok(headers={"Set-Cookie": session_cookie(token, config.SESSION_TTL_S, req.secure)})


def logout(app: App, req: Request) -> Response:
    app.auth.logout(req.token)
    return ok(headers={"Set-Cookie": session_cookie("", 0, req.secure)})


# ----- the table


def dashboard(app: App, req: Request) -> Response:
    settings, error = app.settings_or_error()
    return ok(dashboard_payload(app.store, app.state, settings, error, app.clock()))


def refresh(app: App, req: Request) -> Response:
    now = app.clock()
    if now - app.last_refresh < config.REFRESH_COOLDOWN_S:
        raise HttpError(429, f"wait {config.REFRESH_COOLDOWN_S} s between refreshes")
    app.last_refresh = now
    app.wake.set()
    return ok()


# ----- settings


def _save(app: App, values, reset) -> None:
    """Applies a settings change (one at a time); HttpError 400 with the reason when it is not valid."""
    with app.settings_lock:
        try:
            apply_changes(values, reset, app.config_path, app.overlay_path)
        except ra.ConfigError as exc:
            raise HttpError(400, str(exc))
        except OSError as exc:
            log.error("website: could not save settings: %s", exc)
            raise HttpError(500, "could not save the settings (see web.log)")
    log.info("website: settings saved: %s%s", ", ".join(sorted(values)) or "-",
             f"; back to config.json: {', '.join(reset)}" if reset else "")
    app.wake.set()  # the table follows the new settings now


def get_settings(app: App, req: Request) -> Response:
    try:
        return ok(describe_settings(app.config_path, app.overlay_path))
    except ra.ConfigError as exc:
        raise HttpError(500, f"config.json or config.web.json is broken: {exc}")


def put_settings(app: App, req: Request) -> Response:
    body = req.json()
    values, reset = body.get("values", {}), body.get("reset", [])
    if not isinstance(values, dict) or not isinstance(reset, list) or not all(isinstance(k, str) for k in reset):
        raise HttpError(400, 'expected {"values": {...}, "reset": [...]}')
    _save(app, values, reset)
    return get_settings(app, req)


def pause(app: App, req: Request) -> Response:
    paused = req.json().get("paused")
    if not isinstance(paused, bool):
        raise HttpError(400, '"paused" must be true or false')
    _save(app, {"alerts.paused": paused}, [])
    log.info("website: notifications %s", "PAUSED" if paused else "resumed")
    return ok({"paused": paused})


def build_router() -> Router:
    router = Router()
    router.add("GET", "/api/session", session, auth=False)
    router.add("POST", "/api/login", login, auth=False)
    router.add("POST", "/api/logout", logout)
    router.add("GET", "/api/dashboard", dashboard)
    router.add("POST", "/api/refresh", refresh)
    router.add("GET", "/api/settings", get_settings)
    router.add("PUT", "/api/settings", put_settings)
    router.add("POST", "/api/pause", pause)
    return router
