#!/usr/bin/env python3
"""Profile-home check: cron and state follow the served profile; the Kanban board is shared.

Loads dashboard/plugin_api.py by file path (as serve_plugin_api.py does) and runs the path resolvers
against a Hermes home tree built in a throwaway folder. All data is invented sample data.

Two host modes:
  * stand-in (default, no Hermes install needed): a ``hermes_constants`` stand-in that models the
    host's two rules: the request-scoped profile binding (``get_hermes_home``) and the process root
    (``get_default_hermes_root``, read from the process HERMES_HOME). Board selection is checked against
    answers recorded from the real host (BOARD_CASES below).
  * real hermes_constants: pass a hermes-agent checkout as the 2nd argument (or set HERMES_AGENT_SRC).
    The REAL ``hermes_constants`` is imported, so the profile binding and the shared root come from the
    host. The recorded answers are still checked. This shipped check does not import ``hermes_cli``
    (a private core module the catalog validator flags); the live comparison against the host's
    ``kanban_home()``, ``get_current_board()`` and ``kanban_db_path()`` is a development probe, not shipped.

Unreadable boards (access errors, not missing ones) must read as unknown, never as the default board's
calm zero. That is an intentional fail-closed divergence from the host. On Python 3.14, the host's
Path.exists() returns False for a PermissionError (3.9 raises). The host treats that inaccessible candidate
as absent and tries the NEXT selection rule, so it can select a valid current board or the default board
(the tested default layout had no usable remaining candidate). An unreadable current-board file makes the host
return the default board. An unreadable archive record instead keeps the named board (the host reads it as
not archived). The plugin keeps the candidate it could not confirm and reports unknown for all of these.
See PACKET.md for the three cases.

The Kanban board is SHARED BY DESIGN. hermes-agent ``hermes_cli/kanban_db.py:401-410``
(``kanban_home()``): ``HERMES_KANBAN_HOME`` else ``get_default_hermes_root()``. It must never resolve
through the active profile's HERMES_HOME, because a per-profile board would fork the board and break
the dispatcher/worker handoff. Two cases follow, and both are checked here:
  * a process launched AS a named profile (HERMES_HOME=<root>/profiles/<name>) still finds the board
    at <root>/kanban.db;
  * a request served for a secondary profile (?profile=) does not move the board.
Which named board is active follows the host's get_current_board() (kanban_db.py:423-464); BOARD_CASES
pins that rule, and the false-zero check shows a wrong board selection would otherwise read as a calm 0.

Usage:  profile_home_check.py <plugin_dir> [hermes_agent_src]
Only throwaway folders created by this run are touched; they are removed on success and on failure.
"""
import contextlib
import importlib.util
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import types
from pathlib import Path

sys.dont_write_bytecode = True  # no __pycache__ in the plugin tree (load() executes plugin_api.py)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_sample_home as sample  # noqa: E402  (invented sample schemas and healthy cron history)

RESULTS = []
PINS = ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_HOME", "HERMES_ALERT_PANEL_STATE_DIR")


def check(name, ok):
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


def note(msg):
    print(f"  [NOTE] {msg}")


def load(plugin_dir):
    path = Path(plugin_dir) / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hermes_dashboard_plugin_profile_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stand_in_host():
    """Model of the host rules, used only when no hermes-agent checkout is supplied."""
    state = {"home": None}

    def process_home():
        return Path(os.environ.get("HERMES_HOME", "").strip() or (Path.home() / ".hermes"))

    def process_root():  # host get_default_hermes_root(): process HERMES_HOME, profile layout -> root
        home = process_home()
        return home.parent.parent if home.parent.name == "profiles" else home

    stub = types.ModuleType("hermes_constants")
    stub.get_hermes_home = lambda: state["home"] or process_home()
    stub.get_default_hermes_root = process_root
    sys.modules["hermes_constants"] = stub

    def bind(home):  # returns a token for unbind
        previous = state["home"]
        state["home"] = Path(home)
        return previous

    def unbind(token):
        state["home"] = token

    return bind, unbind


def real_host(src):
    """The real hermes_constants module from a hermes-agent checkout: the request-scoped profile binding
    and the process root (kanban_home() 401-410 is built on get_default_hermes_root). Only hermes_constants
    is imported; it is on the published plugin API, so the catalog validator raises no warning for it."""
    src_path = Path(src).resolve()
    sys.path.insert(0, str(src_path))
    import hermes_constants as real  # noqa: E402

    if not Path(real.__file__).resolve().is_relative_to(src_path):
        raise SystemExit(f"hermes_constants imported from {real.__file__}, not from {src_path}")

    def bind(home):
        return real.set_hermes_home_override(str(home))

    def unbind(token):
        real.reset_hermes_home_override(token)

    return bind, unbind


def badge_view(envelope, plugin_dir):
    """The installed plugin's real parseAlerts/badgeView/pageHeading on one answer (badge_check.mjs)."""
    if shutil.which("node") is None:
        note("node not found: badge check cannot run")
        return None
    proc = subprocess.run(
        ["node", str(HERE / "badge_check.mjs"), str(Path(plugin_dir) / "desktop" / "plugin.js")],
        input=json.dumps(envelope).encode(), capture_output=True, timeout=60)
    if proc.returncode != 0:
        note(f"badge_check failed: {proc.stderr.decode()[:300]}")
        return None
    return json.loads(proc.stdout)


# --- board layouts for the selection cases (invented boards, real on-disk shape) -------------------

def make_db(path):
    """A valid, empty board database (the host schema, no cards)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(sample.KANBAN_DDL)
    con.commit()
    con.close()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def board(slug, meta="valid", db=True):
    """A named board under <root>/kanban/boards/<slug>/. meta: 'valid' (board.json, not archived),
    'archived' (tombstone board.json), None (no board.json: a bare DB stub), or raw board.json text."""
    def step(root):
        d = root / "kanban" / "boards" / slug
        if meta == "valid":
            write(d / "board.json", json.dumps({"slug": slug, "archived": False}))
        elif meta == "archived":
            write(d / "board.json", json.dumps({"slug": slug, "archived": True}))
        elif meta is not None:
            write(d / "board.json", meta)
        if db:
            make_db(d / "kanban.db")
    return step


def current(data):
    """<root>/kanban/current (the file `boards switch` writes). bytes allowed for BOM cases."""
    def step(root):
        write(root / "kanban" / "current", data)
    return step


def default_db(root):
    make_db(root / "kanban.db")


def default_meta_archived(root):
    write(root / "kanban" / "boards" / "default" / "board.json", json.dumps({"archived": True}))


def layout(*steps):
    def build(root):
        for step in steps:
            step(root)
    return build


# Recorded answers of the REAL host: hermes_cli/kanban_db.py get_current_board() and kanban_db_path(),
# hermes-agent commit a4c1df0fc3, probed 2026-12-19 on the same layouts. Columns: key, title, build,
# HERMES_KANBAN_BOARD value (None = unset), host slug, host DB path relative to the root.
BOARD_CASES = [
    ("a", "false-zero repro: env=default beats a current file naming ops",
     layout(default_db, board("ops"), current("ops\n")), "default", "default", "kanban.db"),
    ("b", "uppercase OPS env, no current file",
     layout(board("ops")), "OPS", "ops", "kanban/boards/ops/kanban.db"),
    ("c", "archived named board via env falls through to default",
     layout(board("ops", "archived")), "ops", "default", "kanban.db"),
    ("d", "archived named board via current file (host returns it; no archived check on this branch)",
     layout(board("ops", "archived"), current("ops\n")), None, "ops", "kanban/boards/ops/kanban.db"),
    ("e", "valid lowercase named board via env still selects",
     layout(board("ops")), "ops", "ops", "kanban/boards/ops/kanban.db"),
    ("f", "stale current file (board missing) falls to default",
     layout(current("ghost\n")), None, "default", "kanban.db"),
    ("g", "bare DB stub without board.json is not a board (env falls through)",
     layout(board("ops", None)), "ops", "default", "kanban.db"),
    ("h", "invalid env slug falls through to a valid current file",
     layout(board("ops"), current("ops\n")), "bad/slug!", "ops", "kanban/boards/ops/kanban.db"),
    ("i", "malformed board.json still counts as a board (host keeps defaults)",
     layout(board("ops", "{not json")), "ops", "ops", "kanban/boards/ops/kanban.db"),
    ("j", "current file with UTF-8 BOM, uppercase slug and newline",
     layout(board("ops"), current("\ufeffOPS\n".encode("utf-8"))), None, "ops", "kanban/boards/ops/kanban.db"),
    ("k", "archived env board falls through to a valid current file",
     layout(board("ops", "archived"), board("b2"), current("b2\n")), "ops", "b2", "kanban/boards/b2/kanban.db"),
    ("l", "padded mixed-case env slug normalizes",
     layout(board("ops")), "  Ops  ", "ops", "kanban/boards/ops/kanban.db"),
    ("m", "empty env value: current file decides",
     layout(board("ops"), current("ops\n")), "", "ops", "kanban/boards/ops/kanban.db"),
    ("n", "archived default board.json: env=default falls through to a valid current file",
     layout(default_meta_archived, board("ops"), current("ops\n")), "default", "ops", "kanban/boards/ops/kanban.db"),
    ("o", "env names a valid board and current names default: env wins",
     layout(board("ops"), current("default\n")), "ops", "ops", "kanban/boards/ops/kanban.db"),
    ("p", "current file DEFAULT (uppercase) with no env resolves to default",
     layout(current("DEFAULT\n")), None, "default", "kanban.db"),
]


@contextlib.contextmanager
def board_env(home, board_value):
    """Process env for one board case: pins removed, HERMES_HOME set to the throwaway home."""
    saved = {k: os.environ.get(k) for k in PINS + ("HERMES_HOME",)}
    try:
        for k in PINS:
            os.environ.pop(k, None)
        os.environ["HERMES_HOME"] = str(home)
        if board_value is not None:
            os.environ["HERMES_KANBAN_BOARD"] = board_value
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def same_path(a, b):
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


def board_cases(plugin_dir, api, owned):
    print("  board selection (plugin vs the recorded host answers):")
    for key, title, build, value, slug, rel in BOARD_CASES:
        root = owned / f"board-{key}" / ".hermes"
        root.mkdir(parents=True)
        build(root)
        with board_env(root, value):
            got = api._kanban_path()
            check(f"board {key}: {title} -> {rel}", same_path(got, root / rel))


def false_zero_check(plugin_dir, bind, unbind, owned):
    """Case (a) end to end: a blocked card on the default board must surface when the environment names
    default and a current file names an empty ops board. The old selection read ops and showed 0."""
    root = owned / "false-zero" / ".hermes"
    as_profile = root / "profiles" / "worker"
    served = root / "profiles" / "B"
    root.mkdir(parents=True)
    sample.build_kanban(root / "kanban.db")  # default board: one blocked needs_input card
    board("ops")(root)
    current("ops\n")(root)
    sample.build_cron(served / "cron")  # B's cron history: healthy, readable
    with board_env(as_profile, "default"):
        token = bind(served)
        try:
            api = load(plugin_dir)
            envelope = api.get_alerts()
            items, sources, _ = api.collect_alerts()
            view = badge_view(envelope, plugin_dir)
        finally:
            unbind(token)
    check("false zero: envelope count 1 with the blocked card (never a calm 0)",
          envelope["count"] == 1 and [i["key"] for i in envelope["items"]] == ["kanban:t_sample01"])
    check("false zero: sources kanban and cron both read ok",
          sources["kanban"]["status"] == "ok" and sources["cron"]["status"] == "ok")
    check("false zero: badge label '1' in alert colour, heading 'Alerts (1)'",
          bool(view) and view["label"] == "1" and view["alert"] is True and view["heading"] == "Alerts (1)")


@contextlib.contextmanager
def chmod_during(path, mode):
    """Set path to mode for the block, then restore the path's own saved mode on any outcome."""
    saved = stat.S_IMODE(os.stat(path).st_mode)
    os.chmod(path, mode)
    try:
        yield
    finally:
        os.chmod(path, saved)


def unreadable_case(plugin_dir, owned, key, title, value, build, locks, expect):
    """One access-error case. The default board is clean and cron is healthy; the named board (or the
    current-file read) is made unreadable with chmod. Expected: the plugin stays on the board it could not
    confirm, the Kanban source reads error with no items, and the badge is '?', never a calm '0'. These
    layouts have no open cron incident, so no urgent count is known; with a known count the badge is 'N!'.
    locks: (path-of-root, mode) pairs; expect: path-of-root of the database the plugin must keep.
    Returns the envelope so a case can also check the recorded reason."""
    root = owned / f"unreadable-{key}" / ".hermes"
    make_db(root / "kanban.db")          # default: clean
    sample.build_cron(root / "cron")     # cron: healthy and readable
    build(root)
    with board_env(root, value):
        api = load(plugin_dir)
        with contextlib.ExitStack() as stack:
            for path_of, mode in locks:
                stack.enter_context(chmod_during(path_of(root), mode))
            chosen = api._kanban_path()
            envelope = api.get_alerts()
            view = badge_view(envelope, plugin_dir)
    sources = envelope["sources"]
    check(f"unreadable {key}: {title} -> stays on the unconfirmed board",
          same_path(chosen, expect(root)))
    check(f"unreadable {key}: kanban source reads error, no items, never ok with zero",
          sources["kanban"]["status"] == "error" and envelope["count"] == 0 and envelope["items"] == [])
    check(f"unreadable {key}: cron source still ok (the failure is the board's alone)",
          sources["cron"]["status"] == "ok")
    check(f"unreadable {key}: badge is '?' (unknown), never a calm '0'",
          bool(view) and view["label"] == "?")
    return envelope


def unreadable_board_check(plugin_dir, owned):
    """Access errors must read as unknown, never as the default board's calm zero. For an unsearchable board
    folder, Python 3.14's Path.exists() returns False for a PermissionError. The host then treats that
    candidate as absent and tries the NEXT selection rule, which may select a valid current board or the
    default board. This fixture's layouts have no remaining usable candidate, so the host selects the
    default board here; the plugin must still not present that default zero as a confirmed answer.
    These cases pin the fail-closed selection on every probe in the path: the named
    board's folder, its archive record (the host keeps the named board there), the HERMES_KANBAN_BOARD env,
    the current-board file, and the archive record of a board selected by the current-board file."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        note("unreadable board checks skipped: running as root (file permissions do not apply)")
        return
    def ops_dir(root):
        return root / "kanban" / "boards" / "ops"

    def ops_board(root):  # a valid ops board with one blocked card
        board("ops", "valid", db=False)(root)
        sample.build_kanban(ops_dir(root) / "kanban.db")

    unreadable_case(plugin_dir, owned, "1", "named board via the current file (folder unreadable)",
                    None, layout(ops_board, current("ops\n")),
                    [(ops_dir, 0)], lambda r: ops_dir(r) / "kanban.db")
    unreadable_case(plugin_dir, owned, "2", "named board via HERMES_KANBAN_BOARD (folder unreadable)",
                    "ops", ops_board,
                    [(ops_dir, 0)], lambda r: ops_dir(r) / "kanban.db")
    unreadable_case(plugin_dir, owned, "3", "named board via env, archive record unreadable",
                    "ops", ops_board,
                    [(lambda r: ops_dir(r) / "board.json", 0)], lambda r: ops_dir(r) / "kanban.db")
    unreadable_case(plugin_dir, owned, "4", "current-board file unreadable (default board is clean)",
                    None, layout(ops_board, current("ops\n")),
                    [(lambda r: r / "kanban" / "current", 0)], lambda r: r / "kanban.db")
    # Current-file selection with an unreadable archive record. The host keeps the board (no archived check on
    # this branch); the plugin keeps it too, but its kanban error names the unreadable record, not a generic failure.
    env5 = unreadable_case(plugin_dir, owned, "5", "current-board file names ops, archive record unreadable",
                           None, layout(ops_board, current("ops\n")),
                           [(lambda r: ops_dir(r) / "board.json", 0)], lambda r: ops_dir(r) / "kanban.db")
    check("unreadable 5: kanban error names the archive record that could not be read",
          "archive status could not be read" in (env5["sources"]["kanban"].get("error") or ""))


def main():
    plugin_dir = Path(sys.argv[1])
    src = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("HERMES_AGENT_SRC", "")).strip()
    for pin in PINS:  # pins from the caller's shell would move the board or state off the throwaway home
        os.environ.pop(pin, None)
    owned = Path(tempfile.mkdtemp(prefix="alert-panel-profile-check-"))
    saved_module = sys.modules.pop("hermes_constants", None)
    try:
        root = owned / ".hermes"                    # shared root: the Kanban board lives here
        launch = root                               # the process launched with the default root
        as_profile = root / "profiles" / "worker"   # the process launched AS a named profile
        served = root / "profiles" / "B"            # a secondary profile served by the same host
        os.environ["HERMES_HOME"] = str(launch)     # set before any host import
        if src:
            bind, unbind = real_host(src)
            print(f"  host: real hermes_constants from {Path(src).resolve()}")
        else:
            bind, unbind = stand_in_host()
            print("  host: stand-in model of the host rules (no hermes-agent checkout given)")
        host_module = sys.modules["hermes_constants"]

        # 1. No host API (standalone): the HERMES_HOME environment override still applies.
        sys.modules["hermes_constants"] = None  # import raises ImportError
        api = load(plugin_dir)
        check("standalone: state follows HERMES_HOME env",
              api._state_path() == launch / "plugin-data/hermes-alert-panel/state.json")
        check("standalone: cron jobs follow HERMES_HOME env",
              api._cron_jobs() == launch / "cron/jobs.json")
        check("standalone: cron db follows HERMES_HOME env",
              api._cron_db() == launch / "cron/executions.db")
        os.environ["HERMES_HOME"] = str(as_profile)
        check("standalone: launched as a named profile, board stays on the shared root",
              load(plugin_dir)._kanban_path() == root / "kanban.db")
        os.environ["HERMES_HOME"] = str(launch)
        sys.modules["hermes_constants"] = host_module

        # 2. Host API present and binding the served profile's home for this request.
        api = load(plugin_dir)
        token = bind(served)
        check("host: state follows the bound profile home",
              api._state_path() == served / "plugin-data/hermes-alert-panel/state.json")
        check("host: cron jobs follow the bound profile home", api._cron_jobs() == served / "cron/jobs.json")
        check("host: cron db follows the bound profile home", api._cron_db() == served / "cron/executions.db")
        check("host: kanban board stays on the shared launch root", api._kanban_path() == root / "kanban.db")
        unbind(token)

        # 3. Resolution happens at call time: a later request for another home is followed.
        token = bind(launch)
        check("host: a later request for the launch home is followed",
              api._state_path() == launch / "plugin-data/hermes-alert-panel/state.json")
        unbind(token)

        # 4. Explicit overrides still win over the profile home.
        os.environ["HERMES_ALERT_PANEL_STATE_DIR"] = str(owned / "explicit")
        check("explicit HERMES_ALERT_PANEL_STATE_DIR still wins",
              api._state_path() == owned / "explicit" / "state.json")
        del os.environ["HERMES_ALERT_PANEL_STATE_DIR"]

        # 5. Board resolution guards: explicit pin, host-root override, and board slug are unchanged.
        os.environ["HERMES_KANBAN_DB"] = str(owned / "pinned.db")
        check("HERMES_KANBAN_DB pin still wins", api._kanban_path() == owned / "pinned.db")
        del os.environ["HERMES_KANBAN_DB"]
        os.environ["HERMES_KANBAN_HOME"] = str(owned / "custom")
        check("HERMES_KANBAN_HOME still overrides the shared root",
              api._kanban_path() == owned / "custom" / "kanban.db")
        del os.environ["HERMES_KANBAN_HOME"]
        (root / "kanban" / "boards" / "ops").mkdir(parents=True)
        (root / "kanban" / "boards" / "ops" / "kanban.db").write_bytes(b"")
        (root / "kanban" / "boards" / "ops" / "board.json").write_text('{"slug": "ops", "archived": false}')
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        check("HERMES_KANBAN_BOARD slug still selects its board under the shared root",
              api._kanban_path() == root / "kanban" / "boards" / "ops" / "kanban.db")
        del os.environ["HERMES_KANBAN_BOARD"]

        # 5b. Board selection against the recorded host answers (BOARD_CASES).
        board_cases(plugin_dir, api, owned)

        # 5c. The false-zero reproduction, end to end: envelope, badge and heading.
        false_zero_check(plugin_dir, bind, unbind, owned)
        unreadable_board_check(plugin_dir, owned)

        # 6. Hosted secondary profile. The process is launched AS a named profile and serves B.
        #    The blocked needs_input card on the shared board must surface, and B's cron and state must
        #    be the ones used.
        os.environ["HERMES_HOME"] = str(as_profile)
        sample.build_kanban(root / "kanban.db")   # shared board: one blocked needs_input card
        sample.build_cron(served / "cron")        # B's cron history: healthy, readable
        token = bind(served)
        try:
            api = load(plugin_dir)
            path = api._kanban_path()
            check("launched as profile + hosted B: board resolves to the shared root",
                  path == root / "kanban.db")
            note("the live kanban_home() / get_current_board() comparison is a development probe, not shipped")
            envelope = api.get_alerts()
            items, sources, _ = api.collect_alerts()
            check("collect_alerts: the blocked needs_input card surfaces (envelope count 1)",
                  envelope["count"] == 1 and [i["key"] for i in envelope["items"]] == ["kanban:t_sample01"])
            check("sources: shared board and B's cron both read ok",
                  sources["kanban"]["status"] == "ok" and sources["cron"]["status"] == "ok")
            card = next((i for i in items if i["key"] == "kanban:t_sample01"), {})
            check("title: card title and 'Waiting on your input' reason",
                  card.get("title") == "Sample: draft the weekly summary"
                  and card.get("reason", "").startswith("Waiting on your input"))
            view = badge_view(envelope, plugin_dir)
            check("badge: label '1' in alert colour, heading 'Alerts (1)'",
                  bool(view) and view["label"] == "1" and view["alert"] is True
                  and view["heading"] == "Alerts (1)")
            check("state written under the served profile B, not the launch profile",
                  (served / "plugin-data" / "hermes-alert-panel").is_dir()
                  and not (as_profile / "plugin-data").exists())
        finally:
            unbind(token)
    finally:
        sys.modules.pop("hermes_constants", None)
        if saved_module is not None:
            sys.modules["hermes_constants"] = saved_module
        shutil.rmtree(owned, ignore_errors=True)

    passed = sum(1 for _, ok in RESULTS if ok)
    print(f"RESULT: {passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
