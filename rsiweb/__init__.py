"""The RSI alert website: a dashboard of every coin and a settings page, served from the Mac.

Layout (one concern per module; the alert tool itself stays in ../rsi_alert.py and is only imported):

    config.py     paths and every tunable limit
    auth.py       password hashing, login throttling, sessions, .env writer
    state.py      read-only view of state.json (the alert run owns that file)
    dashboard.py  the coin table: row maths, shared store, background refresher, JSON payload
    settings.py   which settings the website may change, and saving them to config.web.json
    app.py        App: the services the request handlers share
    server.py     HTTP glue: Request / Response / Router, static files, CSRF, auth check
    api.py        the /api/* endpoints and the route table
    tunnel.py     cloudflared supervisor and the "new address" push
    tradecheck.py the Trade Check page's runner: a chart analysed by the spot-day-trader skill via the local `claude -p`
    cli.py        command line (serve, --set-password)
    static/       the browser app (index.html, style.css, js/ ES modules)

Adding to it:
    * an API endpoint: write `def my_endpoint(app, req) -> Response` in api.py and register it in `build_router()`
    * a setting the page can change: add a `Field` in settings.py (and the key in rsi_alert.CONFIG_SECTIONS)
    * a page: add js/views/<name>.js and list it in js/main.js
    * a background job: a thread started in cli.py next to the Refresher, sharing data through App
"""
