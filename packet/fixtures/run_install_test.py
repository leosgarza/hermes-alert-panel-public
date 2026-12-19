#!/usr/bin/env python3
"""Fresh-home install test for the Alert Panel plugin (INVENTED sample data only).

Steps
  1. Create a throwaway Hermes home in a scratch folder under TMPDIR (never inside the repo,
     never a live home).
  2. Build the sample home (make_sample_home.py): invented cards and jobs.
  3. "Install" = copy the plugin files (plugin.yaml, __init__.py, dashboard/, desktop/)
     into <home>/plugins/hermes-alert-panel.
  4. Start the plugin's dashboard API the way the Hermes plugin host loads it
     (serve_plugin_api.py) with HERMES_HOME/HOME pointing only at the throwaway home and
     every live pin (HERMES_KANBAN_DB, HERMES_KANBAN_BOARD, ...) left out of the environment.
  5. Walk the sample scenarios over HTTP. At each step the badge and the route-page heading
     are derived by running the plugin's real parseAlerts(), badgeView() and pageHeading()
     from desktop/plugin.js (badge_check.mjs).
  6. Regression checks on envelopes that must never show a calm zero: omitted cron key,
     omitted kanban key, transport failure, plus healthy zero and degraded count.
  7. Stop the server, confirm the plugin source tree was not modified, remove the scratch home.

Usage:  run_install_test.py --python <python with fastapi+uvicorn>
Exit code 0 only if every check passes.
"""
import sys

sys.dont_write_bytecode = True  # no __pycache__ in the shipped tree

import argparse  # noqa: E402
import copy  # noqa: E402
import hashlib  # noqa: E402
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
ROOT = HERE.parents[1]  # ship tree root == the plugin folder
PLUGIN_FILES = ("plugin.yaml", "__init__.py", "dashboard", "desktop")
SCRATCH = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())  # large drive via TMPDIR
# Set per run in main(): each run gets its own uniquely named folder under SCRATCH, outside the repo.
WORK = HOME = PLUGIN_DIR = KANBAN_DB = CRON_DB = None
CARD = "t_sample01"
INSTALL_EXCLUDE = shutil.ignore_patterns("__pycache__", "*.pyc")
sys.path.insert(0, str(HERE))
from make_sample_home import iso as sample_ts  # noqa: E402  (invented sample data helper)

results = []


def log(msg: str = "") -> None:
    print(msg, flush=True)


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    log(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))


def plugin_digest() -> str:
    """Digest of the shipped plugin files only (packet/ and docs are not the plugin)."""
    h = hashlib.sha256()
    for name in PLUGIN_FILES:
        top = ROOT / name
        files = [top] if top.is_file() else sorted(p for p in top.rglob("*") if p.is_file())
        for p in files:
            if "__pycache__" in p.parts:
                continue
            h.update(str(p.relative_to(ROOT)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(method: str, port: int, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def badge(env: dict, body) -> dict:
    """Run the installed plugin's real parseAlerts/badgeView/pageHeading on one answer."""
    proc = subprocess.run(
        ["node", str(HERE / "badge_check.mjs"), str(PLUGIN_DIR / "desktop" / "plugin.js")],
        input=json.dumps(body).encode(), capture_output=True, env=env, timeout=60)
    if proc.returncode != 0:
        raise SystemExit(f"badge_check failed: {proc.stderr.decode()[:500]}")
    return json.loads(proc.stdout)


def summarize(body: dict) -> dict:
    return {
        "count": body["count"],
        "state": body["state"],
        "sources": {k: v["status"] for k, v in body["sources"].items()},
        "items": [f"{i['key']} ({i['type']}) {i['title']}" for i in body["items"]],
        "parked": len(body["parked"]),
        "ignored": len(body["ignored"]),
    }


def fetch(env, port, label):
    status, body = http("GET", port, "/alerts")
    log(f"GET /alerts [{label}] -> HTTP {status}")
    if status != 200:
        return status, None, None
    summary = summarize(body)
    view = badge(env, body)
    log("  " + json.dumps(summary, sort_keys=True))
    log("  badge " + json.dumps(view, sort_keys=True))
    return status, body, view


def db(path: Path, sql: str, args=()) -> None:
    con = sqlite3.connect(path)
    con.execute(sql, args)
    con.commit()
    con.close()


def set_card(status: str, block_kind):
    db(KANBAN_DB, "UPDATE tasks SET status=?, block_kind=? WHERE id=?", (status, block_kind, CARD))


def park_away(path: Path) -> Path:
    moved = path.with_name(path.name + ".moved-by-test")
    path.rename(moved)
    return moved


def main() -> int:
    global WORK, HOME, PLUGIN_DIR, KANBAN_DB, CRON_DB
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable, help="python with fastapi + uvicorn")
    args = ap.parse_args()

    # Cleanup owns each folder from the moment it is created: every folder is appended to `owned`
    # right after its mkdtemp succeeds, and the one finally removes every folder appended so far.
    SCRATCH.mkdir(parents=True, exist_ok=True)
    owned = []
    try:
        # This run's own folder (unique name). No fixed path is ever removed.
        WORK = Path(tempfile.mkdtemp(prefix="alert-panel-install-test-", dir=SCRATCH))
        owned.append(WORK)
        HOME = WORK / "home"  # throwaway HERMES_HOME
        PLUGIN_DIR = HOME / "plugins" / "hermes-alert-panel"
        KANBAN_DB = HOME / "kanban.db"
        CRON_DB = HOME / "cron" / "executions.db"
        # Regression fixture: a pre-existing, similarly named folder that this run must never touch.
        sentinel = Path(tempfile.mkdtemp(prefix="alert-panel-install-test-", dir=SCRATCH))
        owned.append(sentinel)
        (sentinel / "marker.txt").write_text("pre-existing folder, must survive\n", encoding="utf-8")
        return run(args, sentinel)
    finally:
        # Remove only the folders this invocation created, on success and on failure.
        for folder in owned:
            shutil.rmtree(folder, ignore_errors=True)


def run(args, sentinel: Path) -> int:
    log("Alert Panel -- fresh-home install test (invented sample data only)")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(HOME),
        "HERMES_HOME": str(HOME),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(SCRATCH),
        "LANG": "en_US.UTF-8",
    }
    SCRATCH.mkdir(parents=True, exist_ok=True)
    versions = subprocess.run(
        [args.python, "-c", "import sys, fastapi, uvicorn; print(sys.version.split()[0], "
         "'fastapi', fastapi.__version__, 'uvicorn', uvicorn.__version__)"],
        capture_output=True, text=True, env=env).stdout.strip()
    node_v = subprocess.run(["node", "--version"], capture_output=True, text=True, env=env).stdout.strip()
    log(f"runtime: python {versions}; node {node_v}")
    log("environment pins removed: HERMES_KANBAN_DB, HERMES_KANBAN_BOARD, HERMES_KANBAN_HOME "
        "(not passed); HERMES_HOME=<throwaway home>")
    source_before = plugin_digest()
    log(f"plugin source digest before: {source_before[:16]}")

    # 1-2. Fresh throwaway home with invented sample data, inside this run's own folder.
    HOME.mkdir(parents=True)
    subprocess.run([args.python, str(HERE / "make_sample_home.py"), str(HOME)], check=True, env=env)

    # 3. Install = copy the plugin files.
    PLUGIN_DIR.mkdir(parents=True)
    for name in PLUGIN_FILES:
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, PLUGIN_DIR / name, ignore=INSTALL_EXCLUDE)
        else:
            shutil.copy2(src, PLUGIN_DIR / name)
    installed = sorted(str(p.relative_to(PLUGIN_DIR)) for p in PLUGIN_DIR.rglob("*") if p.is_file())
    log(f"installed plugin files ({len(installed)}): " + ", ".join(installed))

    # 4. Start the dashboard API the way the host loads it.
    port = free_port()
    server = subprocess.Popen(
        [args.python, str(HERE / "serve_plugin_api.py"), str(PLUGIN_DIR), str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert server.stdout is not None
    bodies = {}
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise SystemExit("server exited early: " + server.stdout.read().decode()[:800])
            try:
                if http("GET", port, "/alerts")[0] == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise SystemExit("server did not become ready")
        log(f"dashboard API serving on 127.0.0.1:{port} (ephemeral)")
        log("")

        # S1: base sample -- one blocked card, one done, one running, cron healthy.
        log("S1 base: one blocked needs_input card, cron healthy")
        status, body, view = fetch(env, port, "S1")
        bodies["S1"] = body
        check("HTTP 200", status == 200)
        check("count is 1", body and body["count"] == 1)
        check("only item is the blocked card", body and [i["id"] for i in body["items"]] == [CARD])
        check("item kind is needs_input", body and body["items"][0]["kind"] == "needs_input")
        check("both sources ok, state ok", body and body["state"] == "ok" and
              all(v["status"] == "ok" for v in body["sources"].values()))
        check("badge label '1', alert colour", view and view["label"] == "1" and view["alert"] is True)
        check("plugin.js accepts the envelope", view and view["envelope_valid"])
        check("heading 'Alerts (1)'", view and view["heading"] == "Alerts (1)")
        log("")

        # S2: a second source (cron) contributes one open incident; then close it again.
        log("S2 cron source: open incident for an invented job")
        ts = sample_ts
        db(CRON_DB, "INSERT INTO cron_incidents (id, job_id, error_sig, state, failure_type, "
           "first_seen_at, last_seen_at, error, closed_at) VALUES (?,?,?,?,?,?,?,?,NULL)",
           ("inc_sample_01", "job_sample_digest", "sample-sig", "open", "timeout",
            ts(3 * 3600), ts(3 * 3600), "Sample error: digest ran past its time limit."))
        db(CRON_DB, "INSERT INTO executions (id, job_id, source, process_id, pid, status, claimed_at, "
           "started_at, finished_at, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
           ("exec_sample_fail1", "job_sample_digest", "scheduler", "proc-sample-fail", 4100, "failed",
            ts(4 * 3600), ts(4 * 3600), ts(4 * 3600 + 30), "Sample error: time limit reached"))
        status, body, view = fetch(env, port, "S2")
        check("count is 2 (card + cron incident)", body and body["count"] == 2)
        check("item types are kanban and cron",
              body and sorted(i["type"] for i in body["items"]) == ["cron", "kanban"])
        check("cron row jumps to the incident page",
              body and any(i["jump"] == "/alert-panel?incident=job_sample_digest" for i in body["items"]))
        check("badge label '2'", view and view["label"] == "2" and view["alert"] is True)
        db(CRON_DB, "UPDATE cron_incidents SET closed_at=?, state='closed' WHERE id=?",
           (ts(5 * 3600), "inc_sample_01"))
        status, body, view = fetch(env, port, "S2 after close")
        check("count back to 1 after the incident is closed", body and body["count"] == 1)
        log("")

        # S3: park and ignore round trips (plugin-owned state file only).
        log("S3 park / ignore round trips on the blocked card")
        st, _ = http("POST", port, "/state/park", {"key": f"kanban:{CARD}"})
        check("POST /state/park -> 200", st == 200, f"HTTP {st}")
        status, body, view = fetch(env, port, "S3 parked")
        check("parked: count 0, parked list has the card", body and body["count"] == 0 and body["parked"])
        check("parked badge is '0' (not alarming), note shows parked",
              view and view["label"] == "0" and view["alert"] is False and "parked" in view["title"])
        st, _ = http("POST", port, "/state/unpark", {"key": f"kanban:{CARD}"})
        check("POST /state/unpark -> 200", st == 200, f"HTTP {st}")
        status, body, view = fetch(env, port, "S3 unparked")
        check("unparked: count back to 1", body and body["count"] == 1)
        st, _ = http("POST", port, "/state/ignore", {"key": f"kanban:{CARD}"})
        check("POST /state/ignore -> 200", st == 200, f"HTTP {st}")
        status, body, view = fetch(env, port, "S3 ignored")
        check("ignored: count 0, ignored list has the card", body and body["count"] == 0 and body["ignored"])
        st, _ = http("POST", port, "/state/unignore", {"key": f"kanban:{CARD}"})
        check("POST /state/unignore -> 200", st == 200, f"HTTP {st}")
        status, body, view = fetch(env, port, "S3 unignored")
        check("unignored: count back to 1", body and body["count"] == 1)
        state_files = list((HOME / "plugin-data" / "hermes-alert-panel").glob("*"))
        check("plugin state file written only under the throwaway home", len(state_files) >= 1,
              ", ".join(p.name for p in state_files))
        log("")

        # S4: all clear -- the card is done, both sources readable.
        log("S4 all clear: card done, both sources readable")
        set_card("done", None)
        status, body, view = fetch(env, port, "S4")
        bodies["S4"] = body
        check("count is 0", body and body["count"] == 0)
        check("state ok", body and body["state"] == "ok")
        check("badge label '0', not alert colour", view and view["label"] == "0" and view["alert"] is False)
        check("heading 'Alerts (0)' (clean zero, sources readable)",
              view and view["heading"] == "Alerts (0)")
        log("")

        # S5: cron source missing -> unknown, never zero.
        log("S5 cron source missing (no blocked cards left)")
        moved = park_away(CRON_DB)
        status, body, view = fetch(env, port, "S5")
        bodies["S5"] = body
        check("state degraded, cron source error", body and body["state"] == "degraded" and
              body["sources"]["cron"]["status"] == "error")
        check("count 0 but badge is '?' (unknown), not '0'", view and view["label"] == "?" and view["label"] != "0")
        check("badge stays alert colour while a source is missing", view and view["alert"] is True)
        check("heading says status incomplete, never '(0)'",
              view and view["heading"] == "Alerts — status incomplete")
        log("")

        # S6: cron missing AND the card blocked again -> visible count, flagged incomplete.
        log("S6 cron source missing + blocked card")
        set_card("blocked", "needs_input")
        status, body, view = fetch(env, port, "S6")
        bodies["S6"] = body
        check("count 1 still shown, state degraded", body and body["count"] == 1 and body["state"] == "degraded")
        check("badge label '1!' (count with incomplete marker)", view and view["label"] == "1!")
        check("heading 'Alerts — status incomplete · 1 known urgent'",
              view and view["heading"] == "Alerts — status incomplete · 1 known urgent")
        moved.rename(CRON_DB)
        log("")

        # S7: kanban board missing -> unknown, never zero.
        log("S7 kanban board missing (cron restored)")
        moved_k = park_away(KANBAN_DB)
        status, body, view = fetch(env, port, "S7")
        bodies["S7"] = body
        check("state degraded, kanban source error", body and body["state"] == "degraded" and
              body["sources"]["kanban"]["status"] == "error")
        check("count 0 but badge '?' (unknown), not '0'", view and view["label"] == "?")
        check("heading says status incomplete, never '(0)'",
              view and view["heading"] == "Alerts — status incomplete")
        moved_k.rename(KANBAN_DB)
        log("")

        # S8: everything restored.
        log("S8 everything restored")
        status, body, view = fetch(env, port, "S8")
        check("state ok, count 1, badge '1'", body and body["state"] == "ok" and body["count"] == 1
              and view and view["label"] == "1")
        log("")

        # R: regression checks on envelopes the badge must never show as a calm zero.
        # Each envelope is run through the installed plugin's real parser, not a copy.
        log("R regression: envelopes that must never show a calm zero")
        healthy = bodies["S4"]
        view = badge(env, healthy)
        check("R1 healthy zero (both sources ok, count 0) -> badge '0', no alert, heading 'Alerts (0)'",
              view["envelope_valid"] and view["label"] == "0" and view["alert"] is False
              and view["heading"] == "Alerts (0)", json.dumps(view, sort_keys=True))
        no_cron = copy.deepcopy(healthy)
        del no_cron["sources"]["cron"]
        view = badge(env, no_cron)
        check("R2 omitted cron key (zero count, kanban only) -> envelope rejected, badge '?' UNKNOWN, alert",
              view["envelope_valid"] is False and view["label"] == "?" and view["alert"] is True
              and view["label"] != "0" and view["heading"] == "Alerts — status unknown",
              json.dumps(view, sort_keys=True))
        no_kanban = copy.deepcopy(healthy)
        del no_kanban["sources"]["kanban"]
        view = badge(env, no_kanban)
        check("R3 omitted kanban key (zero count, cron only) -> envelope rejected, badge '?' UNKNOWN, alert",
              view["envelope_valid"] is False and view["label"] == "?" and view["alert"] is True
              and view["label"] != "0" and view["heading"] == "Alerts — status unknown",
              json.dumps(view, sort_keys=True))
        view = badge(env, None)
        check("R4 transport failure (no answer) -> badge '?' UNKNOWN, alert, heading 'status unknown'",
              view["envelope_valid"] is False and view["label"] == "?" and view["alert"] is True
              and view["heading"] == "Alerts — status unknown", json.dumps(view, sort_keys=True))
        view = badge(env, bodies["S6"])
        check("R5 degraded known count (1 urgent, cron error) -> badge '1!' kept, heading shows the count as a minimum",
              view["envelope_valid"] and view["label"] == "1!" and view["alert"] is True
              and view["heading"] == "Alerts — status incomplete · 1 known urgent",
              json.dumps(view, sort_keys=True))
        log("")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        tail = server.stdout.read().decode(errors="replace").strip()
        log("server output (should be empty apart from shutdown): " + (tail or "<none>"))

    source_after = plugin_digest()
    check("plugin source tree unchanged by the test", source_before == source_after)
    pyc = [p for p in ROOT.rglob("__pycache__") if ".git" not in p.parts]
    check("no __pycache__ written into the shipped tree", not pyc)
    shutil.rmtree(WORK, ignore_errors=True)
    check("throwaway home removed", not WORK.exists())
    check("R6 pre-existing similarly named folder and its marker survived this run",
          (sentinel / "marker.txt").is_file())
    check("R7 this run used its own folder, not the pre-existing one", WORK != sentinel)
    passed = sum(1 for _, ok in results if ok)
    log("")
    log(f"RESULT: {passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
