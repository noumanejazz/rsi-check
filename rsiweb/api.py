"""The /api/* endpoints. Each one is `def name(app, req) -> Response`; build_router() lists them.
To add an endpoint: write the function here and add one line in build_router()."""

from __future__ import annotations

import rsi_alert as ra

from . import config, icons, tradecheck
from .app import App
from .auth import LoginBlocked, hash_password, session_cookie, write_env_value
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


def change_password(app: App, req: Request) -> Response:
    """Changes the website password: needs the current one (checked and throttled like the login form), keeps this device
    logged in, logs every other device out."""
    body = req.json()
    current, new = body.get("current"), body.get("new")
    if (not isinstance(current, str) or not isinstance(new, str) or not current or not new
            or len(current) > 256 or len(new) > 256):
        raise HttpError(400, "enter your current password and a new one")
    if len(new) < config.MIN_PASSWORD_LENGTH:
        raise HttpError(400, f"the new password needs at least {config.MIN_PASSWORD_LENGTH} characters")
    if new == current:
        raise HttpError(400, "choose a password different from the current one")
    try:
        proof = app.auth.login(req.address, current)
    except LoginBlocked as exc:
        raise HttpError(429, f"too many wrong passwords, try again in {exc.retry_after} s",
                        {"Retry-After": str(exc.retry_after)})
    if proof is None:
        log.warning("website: password change refused (wrong current password) from %s", req.address)
        raise HttpError(401, "the current password is wrong")
    new_hash = hash_password(new)
    try:
        write_env_value(app.env_path, config.PASSWORD_ENV_KEY, new_hash)   # saved first: a failure changes nothing
    except OSError as exc:
        log.error("website: could not save the new password: %s", exc)
        raise HttpError(500, "could not save the new password (see web.log)")
    app.auth.change_password(new_hash)
    token = app.auth.login(req.address, new)
    log.info("website: password changed; every other device was logged out")
    return ok(headers={"Set-Cookie": session_cookie(token or "", config.SESSION_TTL_S, req.secure)})


# ----- the table


def dashboard(app: App, req: Request) -> Response:
    settings, error = app.settings_or_error()
    return ok(dashboard_payload(app.store, app.state, settings, error, app.clock()))


def coin_icon(app: App, req: Request) -> Response:
    """A coin's icon from the folder the icon job fills; 404 until it has one (the page then shows a letter badge)."""
    base = (req.query.get("s") or "").upper()
    if not icons.NAME_RE.match(base):
        raise HttpError(400, "give a coin name, like ?s=BTC")
    found = app.icons.read(base) if app.icons is not None else None
    if found is None:
        raise HttpError(404, "no icon yet")
    body, content_type = found
    return Response(200, body=body, content_type=content_type, headers={"Cache-Control": "private, max-age=86400"})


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


# ----- server mode


def get_server_mode(app: App, req: Request) -> Response:
    return ok(app.server_mode.status())


def post_server_mode(app: App, req: Request) -> Response:
    on = req.json().get("on")
    if not isinstance(on, bool):
        raise HttpError(400, '"on" must be true or false')
    worked, message = app.server_mode.switch(on)
    if not worked:
        log.warning("website: server mode %s failed: %s", "on" if on else "off", message)
        raise HttpError(409, message or "server mode could not be switched")
    log.info("website: server mode %s", "ON" if on else "off")
    return ok(app.server_mode.status())


# ----- trade check (a chart analysed by the spot-day-trader skill through the local Claude Code CLI)


def _trade(app: App):
    if app.trade is None:
        raise HttpError(503, "trade checks are not available")
    return app.trade


def trade_checks(app: App, req: Request) -> Response:
    trade = _trade(app)
    return ok({"running": trade.running(), "claudeFound": trade.claude_found(), "checks": trade.history(),
               "model": config.TRADE_MODEL, "effort": config.TRADE_EFFORT,
               "downloadsFolder": f"Downloads/{config.TRADE_DOWNLOADS_DIR.name}",
               "maxImageMB": config.TRADE_MAX_IMAGE_BYTES // (1024 * 1024)})


def trade_check(app: App, req: Request) -> Response:
    found = _trade(app).detail(req.query.get("id") or "")
    if found is None:
        raise HttpError(404, "no such check")
    return ok(found)


def start_trade_check(app: App, req: Request) -> Response:
    trade = _trade(app)
    body = req.json(limit=config.TRADE_MAX_BODY_BYTES)
    try:
        image, kind = tradecheck.decode_image(body.get("image"))
        answers = tradecheck.parse_answers(body)
        check_id = trade.start(image, kind, answers)
    except tradecheck.Busy as exc:
        raise HttpError(409, str(exc))
    except tradecheck.CheckError as exc:
        raise HttpError(400, str(exc))
    except OSError as exc:
        log.error("trade check: could not save the upload: %s", exc)
        raise HttpError(500, "could not save the chart (see web.log)")
    return ok({"id": check_id})


def stop_trade_check(app: App, req: Request) -> Response:
    check_id = req.json().get("id")
    if not isinstance(check_id, str) or not _trade(app).stop(check_id):
        raise HttpError(409, "that check is not running")
    return ok()


def trade_check_image(app: App, req: Request) -> Response:
    found = _trade(app).image(req.query.get("id") or "", req.query.get("kind") or "")
    if found is None:
        raise HttpError(404, "no image")
    body, content_type = found
    return Response(200, body=body, content_type=content_type, headers={"Cache-Control": "private, max-age=3600"})


def build_router() -> Router:
    router = Router()
    router.add("GET", "/api/session", session, auth=False)
    router.add("POST", "/api/login", login, auth=False)
    router.add("POST", "/api/logout", logout)
    router.add("POST", "/api/password", change_password)
    router.add("GET", "/api/dashboard", dashboard)
    router.add("GET", "/api/coin-icon", coin_icon)
    router.add("POST", "/api/refresh", refresh)
    router.add("GET", "/api/settings", get_settings)
    router.add("PUT", "/api/settings", put_settings)
    router.add("POST", "/api/pause", pause)
    router.add("GET", "/api/server-mode", get_server_mode)
    router.add("POST", "/api/server-mode", post_server_mode)
    router.add("GET", "/api/trade-checks", trade_checks)
    router.add("GET", "/api/trade-check", trade_check)
    router.add("POST", "/api/trade-check", start_trade_check)
    router.add("POST", "/api/trade-check/stop", stop_trade_check)
    router.add("GET", "/api/trade-check/image", trade_check_image)
    return router
