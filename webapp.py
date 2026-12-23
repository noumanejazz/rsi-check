#!/usr/bin/env python3
"""Website for the RSI alert tool (dashboard of every coin + settings page). The code is in the rsiweb/ package;
this file is only the command to run it.

Usage:
    python3 webapp.py --set-password   # ask for the website password, keep only its hash in .env
    python3 webapp.py                  # serve on 127.0.0.1:<web.port> and open the tunnel (./web.sh on does this)
    python3 webapp.py --no-tunnel      # local only, e.g. http://127.0.0.1:8765

Standard library only, Python 3.9+. Never writes state.json; settings made on the website go to config.web.json.
"""

import sys

from rsiweb.cli import main

if __name__ == "__main__":
    sys.exit(main())
