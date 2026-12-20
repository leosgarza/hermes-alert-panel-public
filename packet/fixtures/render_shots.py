#!/usr/bin/env python3
"""Render the Alert Panel plugin against SAMPLE data only, into packet/shots/.

What is rendered
  * The plugin's own desktop/plugin.js, loaded from the plugin folder (not copied).
  * Its /alerts answers come from the live dashboard API (serve_plugin_api.py) running
    on an invented sample home. Three states are captured from that API:
      alert   one blocked card                         -> badge "1"
      clear   card done, cron healthy                  -> badge "0"
      unknown cron store missing, card done (degraded) -> badge "?" (no urgent item known)
  * Harness only: a stand-in for the Hermes Desktop SDK (render/sdk-stub.js), React 19
    and generic CSS. It is NOT a capture of the Hermes Desktop app's theme or chat host.

Screenshots: headless Google Chrome with a throwaway profile in TMPDIR (never the
user's browser profile). No live data is read beyond the sample home.

Usage:
  render_shots.py --python <python with fastapi+uvicorn> --render-tools <dir with node_modules>
  (render-tools must contain react@19, react-dom@19 and esbuild in node_modules/.)
"""
import sys

sys.dont_write_bytecode = True  # no __pycache__ in the shipped tree

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import sqlite3  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from pathlib import Path  # noqa: E402

HERE = Path(__file__).resolve().parent  # packet/fixtures
PLUGIN_ROOT = HERE.parents[1]  # ship tree root == the plugin folder
SHOTS = HERE.parent / "shots"
CHROME_DEFAULT = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
TMP = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())  # set TMPDIR to a large drive if needed
CARD = "t_sample01"

CSS = """
body{margin:0;font-family:-apple-system,system-ui,Helvetica,Arial,sans-serif;background:#fff;color:#1d1d1f}
.shot-badge{background:#f4f4f5;height:80px;display:flex;align-items:center;justify-content:flex-end;padding:0 16px;border-bottom:1px solid #ddd}
.shot-page{padding:0}
.text-destructive{color:#c62828}
[class*="ui-text-tertiary"]{color:#777}
.inline-flex{display:inline-flex}.items-center{align-items:center}.gap-1{gap:4px}
.px-2{padding-left:8px;padding-right:8px}.text-xs{font-size:12px}.h-full{height:100%}
.tabular-nums{font-variant-numeric:tabular-nums}.font-medium{font-weight:500}.font-semibold{font-weight:600}
.text-base{font-size:16px}.underline{text-decoration:underline}.flex{display:flex}.flex-col{flex-direction:column}
.gap-2{gap:8px}.gap-4{gap:16px}.p-4{padding:16px}.mx-auto{margin-left:auto;margin-right:auto}
.w-full{width:100%}.max-w-2xl{max-width:672px}
button{font:inherit;background:#fff;border:1px solid #ccc;border-radius:6px;padding:2px 8px;cursor:pointer}
"""

# (view, state, window width, window height)
SHOT_PLAN = [
    ("badge", "alert", 420, 80),
    ("badge", "unknown", 420, 80),
    ("badge", "clear", 420, 80),
    ("page", "alert", 900, 640),
    ("page", "unknown", 900, 640),
    ("page", "clear", 900, 420),
]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def get_alerts(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/alerts", timeout=15) as resp:
        return json.loads(resp.read())


def db(path: Path, sql: str, args=()) -> None:
    con = sqlite3.connect(path)
    con.execute(sql, args)
    con.commit()
    con.close()


def build_bundle(args, work: Path) -> Path:
    esbuild = Path(args.render_tools) / "node_modules" / ".bin" / "esbuild"
    out = work / "bundle.js"
    env = dict(os.environ, NODE_PATH=str(Path(args.render_tools) / "node_modules"))
    cmd = [
        str(esbuild), str(HERE / "render" / "entry.js"), "--bundle", "--format=iife",
        f"--alias:@hermes/plugin-sdk={HERE / 'render' / 'sdk-stub.js'}",
        "--define:process.env.NODE_ENV=\"production\"",
        f"--outfile={out}", "--log-level=warning",
    ]
    proc = subprocess.run(cmd, cwd=str(HERE / "render"), env=env, capture_output=True, text=True)
    if proc.returncode != 0 or not out.exists():
        raise SystemExit("esbuild failed: " + proc.stderr[:800])
    return out


def html_for(bundle_js: str, view: str, state: str, states: dict) -> str:
    cfg = json.dumps({"view": view, "state": state, "states": states})
    safe_bundle = bundle_js.replace("</script", "<\\/script")
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\"><style>" + CSS + "</style></head>"
        "<body><div id=\"root\"></div>"
        f"<script>window.__HAP = {cfg};</script>"
        f"<script>{safe_bundle}</script></body></html>"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--render-tools", default=str(TMP / "render-tools"))
    ap.add_argument("--chrome", default=CHROME_DEFAULT)
    args = ap.parse_args()
    # This run's own folder (unique name). No fixed path is ever removed.
    TMP.mkdir(parents=True, exist_ok=True)
    work = None  # set as soon as this invocation creates its own folder
    try:
        work = Path(tempfile.mkdtemp(prefix="alert-panel-shots-", dir=TMP))
        return render(args, work)
    finally:
        # Remove only the folder this invocation created, on success and on failure.
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)


def render(args, work: Path) -> int:
    log_lines = []

    def log(msg: str = "") -> None:
        print(msg, flush=True)
        log_lines.append(msg)

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(TMP),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(TMP),
        "LANG": "en_US.UTF-8",
    }
    home = work / "home"
    subprocess.run([args.python, str(HERE / "make_sample_home.py"), str(home)], check=True, env=env,
                   capture_output=True)
    env["HERMES_HOME"] = str(home)

    # 1. States from the live sample-home API.
    port = free_port()
    server = subprocess.Popen([args.python, str(HERE / "serve_plugin_api.py"), str(PLUGIN_ROOT), str(port)],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    states = {}
    try:
        for _ in range(100):
            try:
                get_alerts(port)
                break
            except OSError:
                time.sleep(0.2)
        log("states captured from the sample-home API (serving dashboard/plugin_api.py of the plugin folder):")
        states["alert"] = get_alerts(port)
        db(home / "kanban.db", "UPDATE tasks SET status='done', block_kind=NULL WHERE id=?", (CARD,))
        states["clear"] = get_alerts(port)
        (home / "cron" / "executions.db").rename(home / "cron" / "executions.db.moved")
        states["unknown"] = get_alerts(port)
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
    for name, body in states.items():
        log(f"  {name:8s} count={body['count']} state={body['state']} "
            f"sources={ {k: v['status'] for k, v in body['sources'].items()} }")
    SHOTS.mkdir(parents=True, exist_ok=True)
    (SHOTS / "states.json").write_text(json.dumps(states, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # 2. Bundle the plugin's real desktop/plugin.js with the harness.
    bundle = build_bundle(args, work)
    bundle_js = bundle.read_text(encoding="utf-8")
    log(f"harness bundle built with esbuild ({len(bundle_js)} bytes), react/react-dom from render-tools")

    # 3. Headless Chrome captures, one per view/state.
    if not Path(args.chrome).exists():
        raise SystemExit(f"Chrome not found at {args.chrome}")
    failures = 0
    for view, state, w, h in SHOT_PLAN:
        html = work / f"{view}-{state}.html"
        html.write_text(html_for(bundle_js, view, state, states), encoding="utf-8")
        png = work / f"{view}-{state}.png"
        cmd = [
            args.chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            "--no-default-browser-check", f"--user-data-dir={work / 'chrome-profile'}",
            f"--window-size={w},{h}", "--virtual-time-budget=8000", f"--screenshot={png}",
            html.as_uri(),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        ok = proc.returncode == 0 and png.exists() and png.stat().st_size > 0
        failures += 0 if ok else 1
        size = png.stat().st_size if png.exists() else 0
        log(f"capture {view}-{state}.png  {w}x{h}  chrome_rc={proc.returncode}  bytes={size}  "
            f"{'OK' if ok else 'FAILED'}")
        if ok:
            shutil.copyfile(png, SHOTS / f"{view}-{state}.png")

    (SHOTS / "capture.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    shutil.rmtree(work)
    log(f"cleaned scratch work folder; PNG files in packet/shots/: {failures == 0 and 'all 6' or 'see FAILED lines'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
