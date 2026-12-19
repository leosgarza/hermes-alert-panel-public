// Screenshot harness entry. Loads the plugin's REAL desktop/plugin.js (not a copy),
// registers it against a minimal ctx, and renders either the status-bar badge or the
// /alert-panel route page. /alerts answers come from window.__HAP.states, which the
// driver filled from the live sample-home API (render_shots.py).
import { createElement as h } from 'react'
import { createRoot } from 'react-dom/client'
import plugin from '../../../desktop/plugin.js'

const cfg = window.__HAP
const registered = []
const ctx = {
  rest: async (path) => {
    if (path === '/alerts') return cfg.states[cfg.state]
    return { ok: true }
  },
  registerMany(list) { registered.push(...list) },
  onDispose() {},
}

plugin.register(ctx)
const wanted = cfg.view === 'badge' ? 'badge' : 'page'
const entry = registered.find((e) => e.id === wanted)
const root = createRoot(document.getElementById('root'))
root.render(h('div', { className: 'shot shot-' + cfg.view }, entry.render()))
