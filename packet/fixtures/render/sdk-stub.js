// Screenshot harness only: a stand-in for the Hermes Desktop plugin SDK
// ('@hermes/plugin-sdk'). It supplies the names plugin.js imports so the
// plugin's real component code can render in a plain browser page. It is NOT
// the Hermes Desktop UI: there is no theme, no Tailwind, and no real chat host.
import { createElement as h } from 'react'

export const ROUTES_AREA = 'routes'
export const STATUSBAR_AREAS = { right: 'statusbar-right' }

export function Codicon({ name }) {
  return h('span', { 'data-codicon': name }, '\u{1F514}')
}

export function CopyButton({ label }) {
  return h('button', { type: 'button' }, label || 'Copy')
}

export function Dialog({ children }) {
  return h('div', { className: 'hap-dialog' }, children)
}

export function DialogContent({ children, className }) {
  return h('div', { className: 'hap-dialog-content ' + (className || '') }, children)
}

export function DialogHeader({ children }) {
  return h('div', { className: 'hap-dialog-header' }, children)
}

export function DialogTitle({ children }) {
  return h('h3', null, children)
}

// Navigation and chat calls are recorded, never performed.
export const host = {
  navigate(path) {
    window.__navigated = (window.__navigated || []).concat([path])
  },
  newChat() {},
  composer: {
    setDraft: async () => false,
    getDraft: async () => '',
  },
}
