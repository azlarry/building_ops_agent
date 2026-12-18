"""Screenshots of the web pages for the README, without a browser.

Renders each page through the app (FastAPI's test client), inlines what HTMX
would load (the Building status fragment), points the stylesheet links at the
files on disk, and has macOS Quick Look (qlmanage, WebKit) draw each page to a
PNG. JavaScript does not run, so the Chat page is shown with a finished turn
rendered server-side.

    uv run python scripts/screenshots.py --db data/bops.db --out docs/screenshots
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from bops.agent import FakeModel
from bops.store import Store
from bops.web.app import create_app

STATIC = Path(__file__).resolve().parents[1] / "src" / "bops" / "web" / "static"


def localise(html: str) -> str:
    html = re.sub(r'<script[^>]*></script>', "", html)
    return html.replace('href="/static/', f'href="file://{STATIC}/')


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", default="docs/screenshots")
    ap.add_argument("--run", default=None, help="Run id for the run page (default: latest).")
    ap.add_argument("--width", type=int, default=1400)
    args = ap.parse_args()
    if shutil.which("qlmanage") is None:
        raise SystemExit("needs macOS qlmanage")
    store = Store(args.db)
    shown = FakeModel([])      # nothing is asked here; name the model the runs used
    shown.name = (store.query_one("SELECT model FROM runs ORDER BY started_at DESC LIMIT 1")
                  or {"model": "none"})["model"]
    app = create_app(store=store, model=shown, run_clock=False, run_jobs=False)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    run_id = args.run or (store.query_one(
        "SELECT id FROM runs WHERE parent_id IS NULL AND kind = 'interactive' "
        "ORDER BY started_at DESC LIMIT 1") or {"id": None})["id"]
    pages = {"building": "/building", "approvals": "/approvals", "memory": "/memory",
             "runs": "/runs"}
    if run_id:
        pages["run"] = f"/runs/{run_id}"
    work = Path(tempfile.mkdtemp(prefix="bops-shots-"))
    with TestClient(app) as c:
        for name, url in pages.items():
            html = c.get(url).text
            if name == "building":
                status = c.get("/building/status").text
                html = re.sub(r'(<div id="status"[^>]*>).*?(</div>)',
                              lambda m: m.group(1) + status + m.group(2), html, flags=re.S)
            page = work / f"{name}.html"
            page.write_text(localise(html))
            subprocess.run(["qlmanage", "-t", "-s", str(args.width), "-o", str(work),
                            str(page)], capture_output=True, check=True)
            png = work / f"{name}.html.png"
            shutil.copy(png, out / f"{name}.png")
            print(f"{out / (name + '.png')}")


if __name__ == "__main__":
    main()
