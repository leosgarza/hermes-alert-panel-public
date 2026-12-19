// Badge check: runs the plugin's REAL parseAlerts() and badgeView() from
// desktop/plugin.js on a /alerts JSON body read from stdin.
//
// Usage:  node badge_check.mjs <path/to/desktop/plugin.js> < alerts.json
// Output: one JSON line {envelope_valid, label, alert, title, parked, heading}
//
// The plugin imports the Hermes Desktop SDK and React at the top; those imports
// are only used by UI code, so they are stripped here and the three pure
// functions are exported for this check. Nothing else in the file is changed.
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const pluginPath = process.argv[2]
if (!pluginPath) {
  console.error('usage: node badge_check.mjs <plugin.js>')
  process.exit(2)
}
const source = readFileSync(pluginPath, 'utf8')
const body = source.replace(/^import .*$/gm, '') + '\nexport { parseAlerts, badgeView, pageHeading }\n'
const dir = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'badge-check-'))
const file = join(dir, 'plugin-logic.mjs')
writeFileSync(file, body)
try {
  const { parseAlerts, badgeView, pageHeading } = await import(pathToFileURL(file).href)
  const chunks = []
  for await (const chunk of process.stdin) chunks.push(chunk)
  const raw = JSON.parse(Buffer.concat(chunks).toString('utf8'))
  const parsed = parseAlerts(raw)
  // Same calls the Badge and Page components make: a rejected envelope is 'failed' (unknown).
  const view = badgeView(parsed, parsed === null)
  console.log(JSON.stringify({
    envelope_valid: parsed !== null,
    label: view.label,
    alert: view.alert,
    title: view.title,
    parked: view.parked,
    heading: pageHeading(parsed, parsed === null),
  }))
} finally {
  rmSync(dir, { recursive: true, force: true })
}
