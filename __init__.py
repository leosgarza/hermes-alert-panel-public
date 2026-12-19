"""Alert Panel plugin package.

Behavior lives in dashboard/plugin_api.py (backend routes) and desktop/plugin.js
(desktop badge and panel). register() adds no host registrations of its own; it
exists so the host's capability probe can import the package and call it.
"""


def register(ctx):
    """No-op: routes mount from dashboard/plugin_api.py, the UI from desktop/plugin.js."""
    return None
