"""Start Vinyl Finder: `python run.py` (add --demo to try it with made-up data)."""

import argparse
import os
import threading
import webbrowser
from pathlib import Path

parser = argparse.ArgumentParser(description="Vinyl Finder")
parser.add_argument("--port", type=int, default=8000)
parser.add_argument("--demo", action="store_true", help="use a separate database filled with sample listening data")
parser.add_argument("--no-browser", action="store_true")
args = parser.parse_args()

if args.demo:
    os.environ["VINYL_FINDER_DATA"] = str(Path(__file__).resolve().parent / "data-demo")

import uvicorn  # noqa: E402

from vinylfinder.app import create_app  # noqa: E402
from vinylfinder.service import Service  # noqa: E402

svc = Service()
if args.demo and not svc.db.one("SELECT COUNT(*) n FROM scrobbles")["n"]:
    from vinylfinder.demo import seed

    seed(svc.db)

url = f"http://localhost:{args.port}"
print(f"\n  Vinyl Finder running at {url}  (Ctrl+C to stop)\n")
if not args.no_browser:
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
uvicorn.run(create_app(svc), host="127.0.0.1", port=args.port, log_level="warning")
