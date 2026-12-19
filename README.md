# Alert Panel for Hermes

A calm alert badge for Hermes Desktop, so work waiting on **you** is
impossible to miss — and impossible to mistake for “all clear.”

![Sample Alerts page with one invented alert](packet/shots/page-alert.png)

Alert Panel watches two things that need you:

- a **Kanban card** blocked waiting for your answer, and
- a **scheduled (cron) job** whose failure is still open.

It shows them in one small badge in the Hermes status bar. Click it to see
the list and act — without hunting through chats, boards, or job pages.

## The badge

![Badge showing one alert](packet/shots/badge-alert.png)
![Badge when a source cannot be read](packet/shots/badge-unknown.png)
![Badge when everything is readable and clear](packet/shots/badge-clear.png)

| Badge | Meaning |
|---|---|
| Red count | Items need you now |
| `?` | A source could not be read and no urgent item is known — **unknown, never zero** |
| `N!` | A known count while another source is incomplete |
| Gray count | Parked items (shown, but not counted as urgent) |
| Gray `0` | Everything readable, nothing open |

That last rule is the point: Alert Panel will never show a calm zero for
data it could not read.

## What you can do with an item

- **Open in chat** — opens a new chat with the item’s details pre-filled.
  You read it and press Enter yourself. **Nothing is sent automatically.**
- **Park** — hide it for now: *Until I un-park*, *Tomorrow*, or *Next week*.
- **Ignore** — hide it from the count; un-ignore any time.
- **Go there** — jump straight to the card page or the job’s incident page
  inside Hermes.

![Sample page when data is incomplete — honest status, never a false zero](packet/shots/page-unknown.png)

## Features

- Status-bar badge with the four readable states above.
- Alerts page at `/alert-panel` — one row per problem; cron failures are
  grouped per job with an occurrence count.
- Read-only card page (`/alert-panel?task=<id>`) and cron incident page
  (`/alert-panel?incident=<job id>`).
- Park/Ignore choices stored in one plugin-owned state file, written
  atomically.

## Requirements

- Hermes Desktop with plugin support, Hermes **1.0.6 or newer** (`requires_hermes: ">=1.0.6"`). Older Hermes builds may not bind a request's profile home for plugin routes, so cron and state data would be read from the launch profile.
- **Linux or macOS only.** The Park/Ignore state file is guarded by a POSIX file lock (`fcntl`), which Windows does not provide. The catalog entry and `plugin.yaml` list `linux` and `macos` as the supported platforms.
- Hermes’ native Kanban board and native cron scheduler (read-only). The board is shared across profiles; cron and the Park/Ignore state follow the profile you are viewing.
- The Python environment Hermes already provides (FastAPI)

No accounts, API keys, or network services are needed.

## Install

1. Copy the plugin folder (`plugin.yaml`, `__init__.py`, `dashboard/`,
   `desktop/`) to `<HERMES_HOME>/plugins/hermes-alert-panel/`
   (`HERMES_HOME` defaults to `~/.hermes`).
2. Validate it:

   ```bash
   hermes plugins validate <path-to-plugin-folder>
   # should end with: Validation passed.
   ```

3. Enable it and reopen Hermes Desktop:

   ```bash
   hermes plugins enable hermes-alert-panel
   ```

The copy-and-run steps were tested in a throwaway Hermes home with
invented sample data (see Testing).

## Privacy and safety

- Reads only Hermes’ own data — Kanban (read-only) and cron records
  (query-only) — and writes nothing to either.
- Writes only its own Park/Ignore state, lock file, and short-lived
  temp files beside them.
- Never unblocks or edits a card, never edits or runs a cron job, never
  sends a message, never calls a paid service, never spends money.
- If a source cannot be read, the badge never shows a calm zero: it shows `?` when no urgent item is known, or the known count as `N!` when one is.

## Testing

Both checks use invented sample data only, in a throwaway Hermes home:

- `packet/fixtures/run_install_test.py` — 48 checks: sample scenarios,
  park/ignore round trips, and the regressions that must never show a
  calm zero (missing cron key, missing Kanban key, transport failure).
  Output: `packet/install-test.log`.
- `packet/fixtures/render_shots.py` — renders the badge and Alerts page
  for the alert / unknown / clear states (`packet/shots/`). Styling is
  approximate (headless Chrome + SDK stand-in).

## License

MIT — see [LICENSE](LICENSE).
Copyright (c) 2026 Leo Garza.

## Author

Leo Garza
