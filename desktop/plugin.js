import { Codicon, CopyButton, Dialog, DialogContent, DialogHeader, DialogTitle, ROUTES_AREA, STATUSBAR_AREAS, host } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useRef, useState } from 'react'

const ID = 'hermes-alert-panel'
const STYLE = '@keyframes hap-gentle{0%,100%{opacity:1}50%{opacity:.68}}.hap-alert{animation:hap-gentle 2.2s ease-in-out infinite}'
const UNAVAILABLE = 'Alert sources unavailable — urgent status is UNKNOWN, not zero.'

// ── shared state helpers ─────────────────────────────────────────────────────
// The backend always reports BOTH sources. A missing source key is an invalid
// envelope (unknown), never a calm zero from a partly-read board.
const REQUIRED_SOURCES = ['kanban', 'cron']

function validAlarm(item) {
  return Boolean(item) && typeof item === 'object' && !Array.isArray(item) &&
    typeof item.type === 'string' && typeof item.key === 'string' && typeof item.reason === 'string'
}

function parseAlarmList(value) {
  if (value === undefined || value === null) return []
  if (!Array.isArray(value) || value.some(v => !validAlarm(v))) return null
  return value
}

function parseAlerts(d) {
  // Fail closed: the badge may only assert numbers — least of all a calm
  // zero — from an envelope that is COMPLETE and INTERNALLY CONSISTENT.
  //   * items/count exist and agree (count === items.length, active only)
  //   * state is exactly 'ok', 'degraded' or 'unknown'
  //   * sources is a plain object containing ALL required sources
  //   * each source status is exactly 'ok', 'error' or 'unknown'; 'error'
  //     and 'unknown' require a non-empty string reason, 'ok' forbids one
  //   * no unexpected extra source keys
  //   * the declared state agrees with the per-source statuses
  //   * parked/ignored are arrays of well-formed alarms when present, and
  //     state_error is a string (or null)
  if (!d || typeof d !== 'object' || Array.isArray(d)) return null
  if (!Array.isArray(d.items) || typeof d.count !== 'number') return null
  if (d.count !== d.items.length) return null
  if (d.items.some(i => !validAlarm(i))) return null
  if (d.state !== 'ok' && d.state !== 'degraded' && d.state !== 'unknown') return null
  const src = d.sources
  if (!src || typeof src !== 'object' || Array.isArray(src)) return null
  for (const key of Object.keys(src)) {
    if (!REQUIRED_SOURCES.includes(key)) return null
  }
  const errors = []
  const unknowns = []
  const notes = []
  let anyError = false
  let anyUnknown = false
  for (const name of REQUIRED_SOURCES) {
    const s = src[name]
    if (!s || typeof s !== 'object' || Array.isArray(s)) return null
    if (s.status !== 'ok' && s.status !== 'error' && s.status !== 'unknown') return null
    const hasError = s.error !== undefined && s.error !== null &&
      (typeof s.error !== 'string' || s.error.trim() !== '')
    if (s.status === 'error' || s.status === 'unknown') {
      if (typeof s.error !== 'string' || !s.error.trim()) return null
      if (s.status === 'error') { anyError = true; errors.push(`${name}: ${s.error}`) }
      else { anyUnknown = true; unknowns.push(`${name}: ${s.error}`) }
    } else if (hasError) {
      return null
    }
    if (s.notes !== undefined && s.notes !== null) {
      if (!Array.isArray(s.notes) || s.notes.some(n => typeof n !== 'string')) return null
      for (const n of s.notes) notes.push(`${name}: ${n}`)
    }
  }
  const derived = anyError ? 'degraded' : anyUnknown ? 'unknown' : 'ok'
  if (d.state !== derived) return null
  const parked = parseAlarmList(d.parked)
  const ignored = parseAlarmList(d.ignored)
  if (parked === null || ignored === null) return null
  if (d.state_error !== undefined && d.state_error !== null && typeof d.state_error !== 'string') return null
  if (d.state_notice !== undefined && (!Array.isArray(d.state_notice) || d.state_notice.some(n => typeof n !== 'string'))) return null
  return {
    items: d.items, count: d.count, state: derived, errors, unknowns, notes,
    parked, ignored, stateError: d.state_error || '', stateNotice: d.state_notice || []
  }
}

function useAlerts(ctx) {
  const [data, setData] = useState(null)
  const [failed, setFailed] = useState(false)
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    let live = true
    const load = async () => {
      try {
        const parsed = parseAlerts(await ctx.rest('/alerts'))
        if (!live) return
        if (parsed) { setData(parsed); setFailed(false) } else { setData(null); setFailed(true) }
      } catch {
        if (live) { setData(null); setFailed(true) }
      }
    }
    load()
    const t = setInterval(load, 60000)
    const onFocus = () => load()
    window.addEventListener('focus', onFocus)
    return () => { live = false; clearInterval(t); window.removeEventListener('focus', onFocus) }
  }, [ctx, nonce])
  return { data, failed, reload: () => setNonce(n => n + 1) }
}

// Badge: red + gentle blink on ANY >=1 active alarm. A transport failure (the
// request failed or returned no data) clears the data and always shows an
// alert-styled '?'; no count is kept from earlier data. A valid DEGRADED
// response (a source is incomplete) is alert-styled too: 'N!' when its known
// count is >0, otherwise '?'. Unavailable data is never an invented urgent
// item, but the badge is not neutral. Only a per-source 'unknown' status (not
// produced by the backend, which reports 'error') gives a neutral '?'. Calm
// only when sources are known and zero ACTIVE alarms exist.
// Parked alarms are not counted red; their count is shown small and gray.
function badgeView(data, failed) {
  const parked = data ? data.parked.length : 0
  const parkedNote = parked > 0 ? ` · ${parked} parked (not counted)` : ''
  if (failed || !data) return { label: '?', alert: true, title: UNAVAILABLE, parked: 0 }
  if (data.state === 'degraded') {
    return {
      label: data.count > 0 ? `${data.count}!` : '?',
      alert: true,
      title: `Alerts: ${data.count} urgent; some sources unavailable — the total may be incomplete${parkedNote}`,
      parked
    }
  }
  if (data.count > 0) {
    return {
      label: String(data.count),
      alert: true,
      title: `${data.count} urgent alert(s)${data.state === 'unknown' ? '; some sources unknown — the total may be incomplete' : ''}${parkedNote}`,
      parked
    }
  }
  if (data.state === 'unknown') {
    return { label: '?', alert: false, title: `Some alert sources unavailable — urgent status is UNKNOWN, not zero.${parkedNote}`, parked }
  }
  return { label: '0', alert: false, title: `No urgent alerts (all sources readable)${parkedNote}`, parked }
}

// Route-page heading. Incomplete or unknown data never gets a confident count:
// a known urgent count is shown only as a minimum, never as "(0)".
function pageHeading(data, failed) {
  if (failed) return 'Alerts — status unknown'
  if (!data) return 'Alerts (…)'
  const parkedNote = data.parked.length ? ` · ${data.parked.length} parked` : ''
  if (data.state === 'ok') return `Alerts (${data.count})${parkedNote}`
  const known = data.count > 0 ? ` · ${data.count} known urgent` : ''
  return `Alerts — status incomplete${known}${parkedNote}`
}

function fmtWhen(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return d.toISOString().replace('T', ' ').slice(0, 16) + 'Z'
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function fmtDay(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}`
}

function jumpTo(item) {
  // Every jump is an in-app read-only route: the card page or the job incident page.
  host.navigate(String(item.jump || '/alert-panel'))
}

// The pre-drafted chat message: what the alarm is, since when, how many
// times, the plain reason, and the machine detail the owner would otherwise
// have to dig for. NEVER sent automatically.
function chatMessage(item) {
  const lines = [
    `I want to deal with this alert: ${item.title}`,
    `What it is: ${item.reason}`
  ]
  lines.push(`Since: ${item.first_seen ? fmtWhen(item.first_seen) : 'not recorded'}`)
  lines.push(`How many times: ${item.occurrences || 1}`)
  lines.push('', 'Machine detail:')
  const detail = Array.isArray(item.machine_detail) && item.machine_detail.length
    ? item.machine_detail
    : [`Type: ${item.type}`, `Id: ${item.id}`]
  for (const line of detail) lines.push(String(line))
  lines.push('', 'Please help me understand the cause and the safest next step. Do not change anything yet.')
  return lines.join('\n')
}

function chatSeamReady() {
  return Boolean(host && typeof host.newChat === 'function' && host.composer && typeof host.composer.setDraft === 'function')
}

function ActionButton({ label, onClick, title, tone, disabled }) {
  const base = 'shrink-0 text-xs underline underline-offset-2'
  const color = tone === 'muted' ? 'text-(--ui-text-tertiary)'
    : tone === 'accent' ? 'text-(--ui-accent) font-medium'
    : 'text-(--ui-accent)'
  return jsx('button', {
    type: 'button',
    className: `${base} ${color} disabled:opacity-40`,
    title: title || label,
    disabled: Boolean(disabled),
    onClick,
    children: label
  })
}

function formatParkedAt(value) {
  const timestamp = Number(value)
  if (!Number.isFinite(timestamp) || timestamp <= 0) return 'at an unknown time'
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - timestamp) / 60))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'} ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`
  const days = Math.floor(hours / 24)
  if (days < 7) return `${days} day${days === 1 ? '' : 's'} ago`
  return new Date(timestamp * 1000).toLocaleDateString()
}

function AlertRow({ ctx, item, onDone, onChanged, parked }) {
  const [parkOpen, setParkOpen] = useState(false)
  const noteRef = useRef(null)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [chat, setChat] = useState(null) // {mode, note}

  const act = async (path, body, okText) => {
    setBusy(true)
    setStatus('')
    try {
      const res = await ctx.rest(path, { method: 'POST', body })
      if (res && res.ok === false) throw new Error(res.error || 'The change was not saved.')
      setStatus(okText)
      setParkOpen(false)
      if (onChanged) onChanged()
    } catch (e) {
      setStatus(`Could not save: ${String((e && e.message) || e)}`)
    } finally {
      setBusy(false)
    }
  }

  const openChat = () => {
    // Never trust the host's "yes" alone. The host acks a paint, but the new
    // chat's draft slot is rotated after newChat() starts, which orphans a text
    // written too early. So: wait for newChat() to finish (bounded), write,
    // then READ THE BOX BACK and only say "Drafted" when the text is there.
    try {
      const message = chatMessage(item)
      const fallback = note => setChat({ mode: 'fallback', note })
      if (!chatSeamReady() || typeof host.composer.getDraft !== 'function') {
        fallback('This Hermes version cannot pre-fill a new chat. Copy the details below and paste them into a chat.')
        return
      }
      const norm = s => String(s == null ? '' : s).replace(/\s+/g, '').toLowerCase()
      const probe = norm(message).slice(0, 40)
      const pause = ms => new Promise(r => setTimeout(r, ms))
      const deliver = async attempt => {
        let acked = false
        let readBack = null
        try {
          acked = (await host.composer.setDraft('new', message)) === true
          await pause(300) // let the composer finish remounting onto the fresh draft
          readBack = await host.composer.getDraft('new')
        } catch (e) {
          acked = false
          readBack = null
        }
        if (acked && typeof readBack === 'string' && probe && norm(readBack).includes(probe)) {
          setChat({ mode: 'drafted', note: 'Drafted in a NEW chat — review it and press Enter to send. Nothing was sent automatically.' })
          return
        }
        if (attempt >= 3) {
          fallback('The new chat did not keep the draft, so it is not pre-filled — nothing was sent anywhere. Copy the details below and paste them into the chat.')
          return
        }
        setTimeout(() => { deliver(attempt + 1) }, 500)
      }
      setChat({ mode: 'pending', note: 'Opening a new chat…' })
      Promise.resolve()
        .then(() => Promise.race([Promise.resolve(host.newChat()), pause(4000)]))
        .then(() => pause(150))
        .then(() => deliver(1))
        .catch(() => setChat({ mode: 'fallback', note: 'The app refused to open a new chat — nothing was sent. Copy the details below instead.' }))
    } catch (e) {
      setChat({ mode: 'fallback', note: 'Could not open the chat from the panel — nothing was sent. Copy the details below instead.' })
    }
  }

  const actions = [
    jsx(ActionButton, { label: '💬 Open in chat', onClick: openChat, title: 'Open a new chat with these details pre-filled (you press Enter to send)' }, 'chat'),
    parked
      ? jsx(ActionButton, { label: '↩ Un-park', tone: 'muted', disabled: busy, onClick: () => act('/state/unpark', { key: item.key }, 'Moved back to active.') }, 'unpark')
      : jsx(ActionButton, { label: '🅿 Park', tone: 'muted', disabled: busy, onClick: () => setParkOpen(v => !v), title: 'Not now — move it to the parked shelf' }, 'park'),
    parked
      ? null
      : jsx(ActionButton, {
          label: '🙈 Ignore',
          tone: item.orphan ? 'accent' : 'muted',
          disabled: busy,
          title: item.orphan ? 'This alarm can never clear on its own — ignore it if you will not act on it' : "I won't act on this",
          onClick: () => act('/state/ignore', { key: item.key }, 'Ignored — undo it any time from the Ignored line.')
        }, 'ignore'),
    jsx(ActionButton, { label: '↗ Go there', onClick: () => { jumpTo(item); if (onDone) onDone() } }, 'jump')
  ]

  const parkMenu = parkOpen ? jsxs('div', {
    className: 'mt-1 flex flex-wrap items-center gap-1 rounded border border-(--ui-stroke-secondary) bg-(--ui-bg-secondary) p-1.5',
    'data-hap': 'park-menu',
    children: [
      jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', children: 'Remind me:' }),
      jsx(ActionButton, { label: 'Until I un-park', disabled: busy, onClick: () => act('/state/park', { key: item.key, remind: 'unpark', note: noteRef.current ? noteRef.current.value : '' }, 'Parked — find it on the parked shelf.') }, 'p0'),
      jsx(ActionButton, { label: 'Tomorrow', tone: 'muted', disabled: busy, onClick: () => act('/state/park', { key: item.key, remind: 'tomorrow', note: noteRef.current ? noteRef.current.value : '' }, 'Parked until tomorrow — it returns if it gets worse.') }, 'p1'),
      jsx(ActionButton, { label: 'Next week', tone: 'muted', disabled: busy, onClick: () => act('/state/park', { key: item.key, remind: 'week', note: noteRef.current ? noteRef.current.value : '' }, 'Parked until next week — it returns if it gets worse.') }, 'p2'),
      jsx('input', {
        className: 'min-w-0 flex-1 rounded border border-(--ui-stroke-secondary) bg-transparent px-1 text-xs',
        'data-hap': 'park-note',
        placeholder: 'Why parked (optional)',
        ref: noteRef,
        defaultValue: '',
        maxLength: 200
      }),
      jsx(ActionButton, { label: 'Cancel', tone: 'muted', onClick: () => setParkOpen(false) }, 'p3')
    ]
  }) : null

  return jsxs('div', {
    className: `border-b border-(--ui-stroke-secondary) py-1.5 ${parked ? 'text-(--ui-text-tertiary)' : ''}`,
    'data-hap': parked ? 'parked-row' : 'alarm-row',
    'data-key': item.key,
    children: [
      jsxs('div', {
        className: 'flex items-start gap-2',
        children: [
          jsx('span', { className: 'shrink-0', children: item.icon || '•' }),
          jsxs('div', {
            className: 'min-w-0 flex-1',
            children: [
              jsxs('div', {
                className: `flex flex-wrap items-baseline gap-2 ${parked ? '' : 'font-medium'}`,
                children: [
                  jsx('span', { children: item.title }),
                  item.first_seen && !/since /i.test(item.title)
                    ? jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'since', children: `since ${fmtDay(item.first_seen)}` })
                    : null,
                  item.orphan
                    ? jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'orphan-tag', children: '· deleted job' })
                    : null,
                  item.resurfaced
                    ? jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'resurfaced', children: item.resurfaced === 'worse' ? '· back: it got worse' : '· back: reminder due' })
                    : null,
                  parked && item.parked_at
                    ? jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'parked-time', children: `· Parked ${formatParkedAt(item.parked_at)}` })
                    : null,
                  parked && item.park_note
                    ? jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'park-note-line', children: `· “${item.park_note}”` })
                    : null
                ]
              }),
              jsx('div', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'reason', children: item.reason })
            ]
          })
        ]
      }),
      jsx('div', { className: 'mt-1 flex flex-wrap items-center gap-3 pl-5', children: actions }),
      parkMenu,
      status ? jsx('div', { className: 'mt-1 pl-5 text-(--ui-text-tertiary) text-xs', 'data-hap': 'action-status', children: status }) : null,
      chat
        ? jsxs('div', {
            className: 'mt-1 pl-5 text-xs',
            'data-hap': 'chat-result',
            'data-chat-mode': chat.mode,
            children: [
              jsx('div', {
                className: chat.mode === 'fallback' ? 'text-(--ui-warning)' : 'text-(--ui-text-tertiary)',
                children: chat.note
              }),
              chat.mode === 'fallback'
                ? jsx(CopyButton, { text: chatMessage(item), appearance: 'inline', label: 'Copy details' })
                : null
            ]
          })
        : null
    ]
  }, item.key)
}

function SourceNotes({ data }) {
  if (!data || (!data.errors.length && !data.unknowns.length && !data.stateError && !data.stateNotice.length)) return null
  return jsx('div', {
    className: 'rounded border border-(--ui-stroke-secondary) bg-(--ui-bg-secondary) p-2',
    'data-hap': 'source-notes',
    children: jsxs('div', {
      className: 'text-xs text-(--ui-text-secondary)',
      children: [
        data.errors.length
          ? jsx('div', { className: 'font-medium text-(--ui-warning)', children: 'Some alert sources could not be read' })
          : null,
        ...data.errors.map((e, i) => jsx('div', { children: e }, `e${i}`)),
        data.unknowns.length
          ? jsx('div', { 'data-hap': 'source-unknowns', className: 'font-medium', children: 'Some alert sources are unavailable — status unknown, not an alert' })
          : null,
        ...data.unknowns.map((u, i) => jsx('div', { children: u }, `u${i}`)),
        data.stateError
          ? jsx('div', { className: 'text-(--ui-warning)', 'data-hap': 'state-error', children: data.stateError })
          : null,
        ...data.stateNotice.map((n, i) => jsx('div', { className: 'text-(--ui-text-secondary)', 'data-hap': 'state-notice', children: n }, `sn${i}`))
      ]
    })
  })
}

function ParkedShelf({ ctx, data, onDone, onChanged }) {
  if (!data.parked.length) return null
  return jsxs('div', {
    className: 'flex flex-col gap-1 rounded border border-(--ui-stroke-secondary) bg-(--ui-bg-secondary) p-2',
    'data-hap': 'parked-shelf',
    children: [
      jsx('div', {
        className: 'text-(--ui-text-tertiary) text-xs font-medium',
        children: `🅿️ Parked (${data.parked.length}) — not counted as urgent`
      }),
      ...data.parked.map(item => jsx(AlertRow, { ctx, item, onDone, onChanged, parked: true }, `p:${item.key}`))
    ]
  })
}

function IgnoredLine({ ctx, data, onDone, onChanged }) {
  const [open, setOpen] = useState(false)
  if (!data.ignored.length) return null
  return jsxs('div', { className: 'flex flex-col gap-1', 'data-hap': 'ignored-line', children: [
    jsx('button', {
      type: 'button',
      className: 'self-start text-(--ui-text-tertiary) text-xs underline',
      'data-hap': 'ignored-toggle',
      onClick: () => setOpen(v => !v),
      children: `🙈 Ignored (${data.ignored.length}) — ${open ? 'hide' : 'show / undo'}`
    }),
    open
      ? jsx('div', {
          className: 'rounded border border-(--ui-stroke-secondary) p-2 text-(--ui-text-tertiary)',
          'data-hap': 'ignored-list',
          children: data.ignored.map(item => jsxs('div', {
            className: 'flex items-center gap-2 border-b border-(--ui-stroke-secondary) py-1 text-xs last:border-0',
            'data-key': item.key,
            children: [
              jsx('span', { children: item.icon || '•' }),
              jsx('span', { className: 'min-w-0 flex-1 truncate', children: item.title }),
              jsx(ActionButton, {
                label: 'Undo ignore',
                disabled: false,
                onClick: async () => {
                  try {
                    await ctx.rest('/state/unignore', { method: 'POST', body: { key: item.key } })
                    if (onChanged) onChanged()
                  } catch (e) {
                    /* surfaced by the next reload if the write failed */
                  }
                }
              })
            ]
          }, item.key))
        })
      : null
  ] })
}

function PanelBody({ ctx, data, failed, onDone, onChanged }) {
  if (failed) return jsx('div', { 'data-hap': 'unavailable', className: 'text-(--ui-warning)', children: UNAVAILABLE })
  if (!data) return jsx('div', { 'data-hap': 'loading', children: 'Loading alerts…' })
  const noneKnown = data.count === 0 && data.state === 'ok'
  return jsxs('div', {
    className: 'flex flex-col gap-2',
    children: [
      data.stateError
        ? jsx('div', { 'data-hap': 'state-error', className: 'text-(--ui-warning) text-xs', children: data.stateError })
        : null,
      ...data.stateNotice.map((n, i) => jsx('div', { 'data-hap': 'state-notice', className: 'text-(--ui-text-secondary) text-xs', children: n }, `panel-sn${i}`)),
      noneKnown
        ? jsx('p', { className: 'text-(--ui-text-tertiary)', children: 'No urgent items right now.' })
        : data.items.length
          ? jsx('div', { 'data-hap': 'active-list', children: data.items.map(item => jsx(AlertRow, { ctx, item, onDone, onChanged }, item.key)) })
          : null,
      jsx(ParkedShelf, { ctx, data, onDone, onChanged }),
      jsx(IgnoredLine, { ctx, data, onDone, onChanged }),
      jsx(SourceNotes, { data })
    ]
  })
}

function Panel({ ctx, data, failed, onClose, onChanged }) {
  const title = failed ? 'Alerts — status unknown'
    : data ? `Alerts (${data.count})${data.parked.length ? ` · ${data.parked.length} parked` : ''}${data.state === 'degraded' ? ' — sources incomplete' : data.state === 'unknown' ? ' — some sources unknown' : ''}`
    : 'Alerts'
  return jsx(Dialog, {
    open: true,
    onOpenChange: v => { if (!v) onClose() },
    children: jsx(DialogContent, {
      className: 'max-w-xl',
      children: jsxs('div', {
        className: 'flex flex-col gap-2',
        children: [
          jsx(DialogHeader, { children: jsx(DialogTitle, { children: title }) }),
          jsx(PanelBody, { ctx, data, failed, onDone: onClose, onChanged }),
          data && data.items.some(i => i.type === 'kanban')
            ? jsx('button', {
                type: 'button',
                'data-hap': 'open-board',
                className: 'self-start text-(--ui-text-tertiary) text-xs underline',
                onClick: () => { host.navigate('/kanban'); onClose() },
                children: 'Also open the Kanban board'
              })
            : null
        ]
      })
    })
  })
}

function Badge({ ctx }) {
  const { data, failed, reload } = useAlerts(ctx)
  const [open, setOpen] = useState(false)
  const v = badgeView(data, failed)
  return jsxs('span', {
    children: [
      jsx('button', {
        type: 'button',
        'data-hap': 'badge',
        className: `inline-flex h-full items-center gap-1 px-2 text-xs tabular-nums ${v.alert ? 'text-destructive hap-alert' : 'text-(--ui-text-tertiary)'}`,
        title: v.title,
        onClick: () => setOpen(true),
        children: jsxs('span', {
          className: 'inline-flex items-center gap-1',
          children: [
            jsx(Codicon, { name: 'bell', size: '0.75rem' }),
            v.label,
            v.parked > 0
              ? jsx('span', {
                  'data-hap': 'badge-parked',
                  className: 'text-(--ui-text-tertiary)',
                  style: { color: 'var(--ui-text-tertiary)' },
                  title: `${v.parked} parked — not counted as urgent`,
                  children: `· 🅿️${v.parked}`
                })
              : null
          ]
        })
      }),
      open ? jsx(Panel, { ctx, data, failed, onClose: () => setOpen(false), onChanged: reload }) : null
    ]
  })
}

// ── read-only route pages ───────────────────────────────────────────────────
function useHashParams() {
  const read = () => {
    const h = window.location.hash || ''
    const q = h.indexOf('?')
    return q >= 0 ? new URLSearchParams(h.slice(q + 1)) : new URLSearchParams()
  }
  const [params, setParams] = useState(read)
  useEffect(() => {
    const on = () => setParams(read())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return params
}

function useFetch(ctx, path) {
  const [state, setState] = useState({ loading: true, error: '', body: null })
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    if (!path) return
    let live = true
    setState({ loading: true, error: '', body: null })
    ctx.rest(path).then(d => { if (live) setState({ loading: false, error: '', body: d }) })
      .catch(e => { if (live) setState({ loading: false, error: String((e && e.message) || 'read failed'), body: null }) })
    return () => { live = false }
  }, [ctx, path, nonce])
  return { ...state, retry: () => setNonce(n => n + 1) }
}

function Field({ k, v }) {
  if (v === null || v === undefined || v === '') return null
  return jsxs('div', { className: 'flex gap-2 text-sm', children: [
    jsx('span', { className: 'w-32 shrink-0 text-(--ui-text-tertiary)', children: k }),
    jsx('span', { className: 'min-w-0', children: String(v) })
  ] })
}

function Pre({ text, name }) {
  if (!text) return null
  return jsx('pre', {
    className: 'whitespace-pre-wrap font-mono text-xs rounded border border-(--ui-stroke-secondary) p-2',
    'data-hap': name || 'pre',
    children: text
  })
}

function CardView({ ctx, taskId }) {
  const { loading, error, body, retry } = useFetch(ctx, `/card/${encodeURIComponent(taskId)}`)
  const fmt = ts => ts ? new Date(ts * 1000).toISOString().replace('T', ' ').slice(0, 16) + 'Z' : null
  return jsxs('div', {
    className: 'flex flex-col gap-3',
    children: [
      jsxs('div', { className: 'flex items-center gap-3', children: [
        jsx('h2', { className: 'text-base font-semibold', children: `Kanban card ${taskId}` }),
        jsx('button', { type: 'button', className: 'text-(--ui-accent) text-xs underline', onClick: () => host.navigate('/kanban'), children: 'Open board' })
      ] }),
      error
        ? jsxs('div', { className: 'text-(--ui-warning) text-sm', children: [
            `Could not read this card: ${error}`,
            jsx('button', { type: 'button', className: 'ml-2 text-(--ui-accent) text-xs underline', onClick: retry, children: 'Retry' })
          ] })
        : loading
          ? jsx('div', { className: 'text-sm text-(--ui-text-tertiary)', children: 'Reading card…' })
          : body && body.found === false
            ? jsx('div', { className: 'text-sm text-(--ui-text-tertiary)', children: `Card ${taskId} was not found on this board.` })
            : body && body.card
              ? jsxs('div', {
                  className: 'flex flex-col gap-2 rounded border border-(--ui-stroke-secondary) p-3',
                  'data-hap': 'card-detail',
                  children: [
                    jsx(Field, { k: 'Title', v: body.card.title }),
                    jsx(Field, { k: 'Status', v: body.card.status }),
                    jsx(Field, { k: 'Block kind', v: body.card.block_kind }),
                    jsx(Field, { k: 'Blocked on', v: body.card.block_reason }),
                    jsx(Field, { k: 'Reason from', v: body.card.reason_source }),
                    jsx(Field, { k: 'Assignee', v: body.card.assignee }),
                    jsx(Field, { k: 'Created', v: fmt(body.card.created_at) }),
                    jsx(Field, { k: 'Body', v: body.card.body_excerpt })
                  ]
                })
              : null
    ]
  })
}

function IncidentView({ ctx, jobId }) {
  const { loading, error, body, retry } = useFetch(ctx, `/incident/${encodeURIComponent(jobId)}`)
  return jsxs('div', {
    className: 'flex flex-col gap-3',
    'data-hap': 'incident-view',
    children: [
      jsxs('div', { className: 'flex flex-wrap items-center gap-3', children: [
        jsx('h2', { className: 'text-base font-semibold', children: body && body.job_name ? `Job: ${body.job_name}` : `Cron job ${jobId}` }),
        jsx('button', { type: 'button', className: 'text-(--ui-accent) text-xs underline', onClick: () => host.navigate('/alert-panel'), children: 'Back to alerts' })
      ] }),
      error
        ? jsxs('div', { className: 'text-(--ui-warning) text-sm', children: [
            `Could not read this job's records: ${error}`,
            jsx('button', { type: 'button', className: 'ml-2 text-(--ui-accent) text-xs underline', onClick: retry, children: 'Retry' })
          ] })
        : loading
          ? jsx('div', { className: 'text-sm text-(--ui-text-tertiary)', children: 'Reading job records…' })
          : body && body.found === false
            ? jsx('div', { className: 'text-sm text-(--ui-text-tertiary)', children: body.detail || 'This job could not be found.' })
            : body
              ? jsxs('div', {
                  className: 'flex flex-col gap-2 rounded border border-(--ui-stroke-secondary) p-3',
                  children: [
                    body.exists === false
                      ? jsx('div', { className: 'text-(--ui-warning) text-xs', 'data-hap': 'job-gone', children: 'This job no longer exists. Its open failure can never clear on its own — use Ignore on the alert row.' })
                      : body.job_metadata_unavailable
                        ? jsx('div', { className: 'text-(--ui-text-tertiary) text-xs', 'data-hap': 'job-unknown', children: 'Job details could not be read, so it is not known whether this job still exists.' })
                        : null,
                    jsx(Field, { k: 'Job id', v: body.job_id }),
                    jsx(Field, { k: 'Schedule', v: body.schedule }),
                    jsx(Field, { k: 'Enabled', v: body.enabled === null || body.enabled === undefined ? null : (body.enabled ? 'yes' : 'no') }),
                    jsx(Field, { k: 'Last run', v: fmtWhen(body.last_run_at) }),
                    jsx(Field, { k: 'Last status', v: body.last_status }),
                    body.last_error ? jsxs('div', { className: 'flex flex-col gap-1', children: [
                      jsx('span', { className: 'text-(--ui-text-tertiary) text-xs', children: 'Last error' }),
                      jsx(Pre, { text: body.last_error, name: 'job-last-error' })
                    ] }) : null,
                    body.incidents && body.incidents.length
                      ? jsxs('div', { className: 'flex flex-col gap-1', 'data-hap': 'incident-list', children: [
                          jsx('span', { className: 'text-(--ui-text-tertiary) text-xs font-medium', children: `Open/recorded failures (${body.incidents.length})` }),
                          ...body.incidents.map(inc => jsxs('div', {
                            className: 'border-t border-(--ui-stroke-secondary) pt-1 text-xs',
                            'data-key': inc.id,
                            children: [
                              jsx('div', { className: 'font-medium', children: `${inc.open ? 'Open' : 'Closed'} · ${inc.failure_type} · first seen ${fmtDay(inc.first_seen_at)}` }),
                              jsx('div', { className: 'text-(--ui-text-tertiary)', children: `last seen ${fmtWhen(inc.last_seen_at)}` }),
                              jsx(Pre, { text: inc.error_excerpt, name: 'incident-error' })
                            ]
                          }, inc.id))
                        ] })
                      : null,
                    body.runs && body.runs.length
                      ? jsxs('div', { className: 'flex flex-col gap-1', 'data-hap': 'run-list', children: [
                          jsx('span', { className: 'text-(--ui-text-tertiary) text-xs font-medium', children: `Last runs (${body.runs.length})` }),
                          ...body.runs.map((run, i) => jsx('div', {
                            className: 'border-t border-(--ui-stroke-secondary) pt-1 text-xs',
                            children: `${run.status} · started ${fmtWhen(run.claimed_at)} · finished ${fmtWhen(run.finished_at) || '—'}`
                          }, `run${i}`))
                        ] })
                      : null
                  ]
                })
              : null
    ]
  })
}

function Page({ ctx }) {
  const params = useHashParams()
  const taskId = params.get('task')
  const incident = params.get('incident')
  const { data, failed, reload } = useAlerts(ctx)
  return jsx('div', {
    className: 'mx-auto flex w-full max-w-2xl flex-col gap-4 p-4',
    children: taskId
      ? jsx(CardView, { ctx, taskId })
      : incident
        ? jsx(IncidentView, { ctx, jobId: incident })
        : jsxs('div', { className: 'flex flex-col gap-2', children: [
            jsx('h2', {
              className: 'text-base font-semibold',
              'data-hap': 'page-heading',
              children: pageHeading(data, failed)
            }),
            jsx(PanelBody, { ctx, data, failed, onChanged: reload })
          ] })
  })
}

export default {
  id: ID,
  name: 'Alert Panel',
  description: 'Actionable urgent-item badge: open an alarm in a new chat, park it, ignore it, or jump to the real page.',
  defaultEnabled: false,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = STYLE
    document.head.appendChild(style)
    ctx.onDispose(() => style.remove())
    ctx.registerMany([
      { id: 'badge', area: STATUSBAR_AREAS.right, order: 55, render: () => jsx(Badge, { ctx }) },
      { id: 'page', area: ROUTES_AREA, data: { path: '/alert-panel' }, render: () => jsx(Page, { ctx }) }
    ])
  }
}
