#!/usr/bin/env python3
"""Profile-home check: cron and state paths follow the served profile, not the process env.

Loads dashboard/plugin_api.py by file path (as serve_plugin_api.py does) and checks the path
resolvers with a stand-in ``hermes_constants`` module, so no Hermes install is needed. The real
host API is exercised separately against a live Hermes (see BUILD notes). Only throwaway folders
created by this run are touched, and they are removed on success and on failure.

Usage:  profile_home_check.py <plugin_dir>
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

RESULTS = []


def check(name, ok):
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


def load(plugin_dir):
    path = Path(plugin_dir) / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hermes_dashboard_plugin_profile_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    plugin_dir = Path(sys.argv[1])
    owned = Path(tempfile.mkdtemp(prefix="alert-panel-profile-check-"))
    # Kanban pins from the caller's shell would move the board off the throwaway home.
    for pin in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_HOME"):
        os.environ.pop(pin, None)
    try:
        launch, served = owned / "launch", owned / "profile-b"
        os.environ["HERMES_HOME"] = str(launch)
        saved_module = sys.modules.pop("hermes_constants", None)
        try:
            # 1. No host API (standalone): the HERMES_HOME environment override still applies.
            sys.modules["hermes_constants"] = None  # import raises ImportError
            api = load(plugin_dir)
            check("standalone: state follows HERMES_HOME env",
                  api._state_path() == launch / "plugin-data/hermes-alert-panel/state.json")
            check("standalone: cron jobs follow HERMES_HOME env",
                  api._cron_jobs() == launch / "cron/jobs.json")
            check("standalone: cron db follows HERMES_HOME env",
                  api._cron_db() == launch / "cron/executions.db")

            # 2. Host API present and binding the served profile's home for this request.
            bound = {"home": served}
            stub = types.ModuleType("hermes_constants")
            stub.get_hermes_home = lambda: bound["home"]
            sys.modules["hermes_constants"] = stub
            check("host: state follows the bound profile home",
                  api._state_path() == served / "plugin-data/hermes-alert-panel/state.json")
            check("host: cron jobs follow the bound profile home",
                  api._cron_jobs() == served / "cron/jobs.json")
            check("host: cron db follows the bound profile home",
                  api._cron_db() == served / "cron/executions.db")
            check("host: kanban board stays on the shared launch root",
                  api._kanban_path() == launch / "kanban.db")

            # 3. Resolution happens at call time: a later request for another home is followed.
            bound["home"] = launch
            check("host: a later request for the launch home is followed",
                  api._state_path() == launch / "plugin-data/hermes-alert-panel/state.json")

            # 4. Explicit overrides still win over the profile home.
            os.environ["HERMES_ALERT_PANEL_STATE_DIR"] = str(owned / "explicit")
            check("explicit HERMES_ALERT_PANEL_STATE_DIR still wins",
                  api._state_path() == owned / "explicit" / "state.json")
            del os.environ["HERMES_ALERT_PANEL_STATE_DIR"]
        finally:
            sys.modules.pop("hermes_constants", None)
            if saved_module is not None:
                sys.modules["hermes_constants"] = saved_module
    finally:
        shutil.rmtree(owned, ignore_errors=True)

    passed = sum(1 for _, ok in RESULTS if ok)
    print(f"RESULT: {passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
