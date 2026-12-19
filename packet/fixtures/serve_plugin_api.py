#!/usr/bin/env python3
"""Serve a plugin's dashboard API the same way the Hermes plugin host loads it.

Mirrors hermes_cli/plugin_host_child.py::_import_asgi_app: import
<plugin>/dashboard/plugin_api.py by file path under the module name
hermes_dashboard_plugin_<plugin>, take its module-level `router`, mount it on a
fresh FastAPI app, and serve it over HTTP. HERMES_HOME (and HOME) must be set in
the environment; the plugin resolves every data path from them.

Usage:  serve_plugin_api.py <plugin_dir> <port>
"""
import importlib.util
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI

PLUGIN = "hermes-alert-panel"


def main() -> None:
    plugin_dir, port = Path(sys.argv[1]), int(sys.argv[2])
    api_path = plugin_dir / "dashboard" / "plugin_api.py"
    module_name = f"hermes_dashboard_plugin_{PLUGIN}"
    spec = importlib.util.spec_from_file_location(module_name, api_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load dashboard api {api_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    router = getattr(module, "router", None)
    if router is None:
        raise SystemExit("dashboard api has no 'router' (FastAPI missing at import?)")
    app = FastAPI()
    app.include_router(router)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
