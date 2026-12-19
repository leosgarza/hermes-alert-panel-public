#!/usr/bin/env python3
"""Profile-home check: cron and state follow the served profile; the Kanban board is shared.

Loads dashboard/plugin_api.py by file path (as serve_plugin_api.py does) and runs the path resolvers
against a Hermes home tree built in a throwaway folder. All data is invented sample data.

Two host modes:
  * stand-in (default, no Hermes install needed): a ``hermes_constants`` stand-in that models the
    host's two rules: the request-scoped profile binding (``get_hermes_home``) and the process root
    (``get_default_hermes_root``, read from the process HERMES_HOME).
  * real host: pass a hermes-agent checkout as the 2nd argument (or set HERMES_AGENT_SRC). The REAL
    ``hermes_constants`` is imported, and when its dependencies load, the real
    ``hermes_cli.kanban_db.kanban_home`` is cross-checked. This is the evidence against the host.

The Kanban board is SHARED BY DESIGN. hermes-agent ``hermes_cli/kanban_db.py:401-410``
(``kanban_home()``): ``HERMES_KANBAN_HOME`` else ``get_default_hermes_root()``. It must never resolve
through the active profile's HERMES_HOME, because a per-profile board would fork the board and break
the dispatcher/worker handoff. Two cases follow, and both are checked here:
  * a process launched AS a named profile (HERMES_HOME=<root>/profiles/<name>) still finds the board
    at <root>/kanban.db;
  * a request served for a secondary profile (?profile=) does not move the board.

Usage:  profile_home_check.py <plugin_dir> [hermes_agent_src]
Only throwaway folders created by this run are touched; they are removed on success and on failure.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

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

    return bind, unbind, None


def real_host(src):
    """The real hermes_constants module from a hermes-agent checkout.

    The shared root is compared with the host's ``get_default_hermes_root()``. ``kanban_home()``
    (hermes_cli/kanban_db.py:401-410) returns exactly that when HERMES_KANBAN_HOME is unset. The plugin
    ships no private ``hermes_cli`` imports; the direct ``kanban_home()`` comparison is run separately.
    """
    src_path = Path(src).resolve()
    sys.path.insert(0, str(src_path))
    import hermes_constants as real  # noqa: E402

    if not Path(real.__file__).resolve().is_relative_to(src_path):
        raise SystemExit(f"hermes_constants imported from {real.__file__}, not from {src_path}")

    def bind(home):
        return real.set_hermes_home_override(str(home))

    def unbind(token):
        real.reset_hermes_home_override(token)

    return bind, unbind, real.get_default_hermes_root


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
            bind, unbind, host_kanban_home = real_host(src)
            print(f"  host: real hermes-agent at {Path(src).resolve()}")
        else:
            bind, unbind, host_kanban_home = stand_in_host()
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
        os.environ["HERMES_KANBAN_BOARD"] = "ops"
        check("HERMES_KANBAN_BOARD slug still selects its board under the shared root",
              api._kanban_path() == root / "kanban" / "boards" / "ops" / "kanban.db")
        del os.environ["HERMES_KANBAN_BOARD"]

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
            if host_kanban_home is not None:
                check("real host: board root matches the host's shared root (get_default_hermes_root)",
                      Path(path).parent == Path(host_kanban_home()).expanduser())
            else:
                note("shared-root cross-check needs a real host (run with a hermes-agent checkout)")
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
