# Alert Panel for Hermes

Alert Panel adds a small alert badge to the Hermes Desktop status bar. The badge counts the items that need you: a Kanban card that is waiting for your answer, or a scheduled (cron) job whose failure is still open. Click it to see the list and act on an item without leaving Hermes.

```
status bar:   [ 🔔 2 ]          red count = items that need you
              [ 🔔 ? ]          "?" = a source could not be read and no urgent item is known (unknown, never zero)
              [ 🔔 0 ]          gray 0 = everything readable and nothing open
```

## What you can do with an item

- **Open in chat**: opens a new chat with the item's details pre-filled. You read it and press Enter yourself. Nothing is sent automatically.
- **Park**: hide an item for now. Choose "Until I un-park", "Tomorrow" or "Next week". Parked items are shown in gray and are not counted as urgent.
- **Ignore**: hide an item you do not want counted. Un-ignore at any time.
- **Go there**: jumps to the card page, or to the job's incident page, inside Hermes.

## Features

- Status-bar badge with four readable states: red count, "?" for unknown, "N!" for a count shown while a source is incomplete, and a gray count of parked items.
- Alerts page at `/alert-panel`, one row per problem. Cron failures are grouped per job, with an occurrence count.
- Read-only card page (`/alert-panel?task=<id>`) and cron incident page (`/alert-panel?incident=<job id>`).
- Park and Ignore choices are stored in one plugin-owned state file, written atomically (with a lock file beside it).

## Requirements

- Hermes Desktop with plugin support.
- Hermes' native Kanban board and native cron scheduler. The plugin only reads their data.
- The Python environment Hermes already provides (the dashboard API uses FastAPI).

No accounts, API keys or network services are needed.

## Install on a clean Hermes

1. Get the plugin folder. It contains `plugin.yaml`, `__init__.py`, `dashboard/` and `desktop/`.
2. Copy it into your Hermes home so the path is `<HERMES_HOME>/plugins/hermes-alert-panel/`. `HERMES_HOME` defaults to `~/.hermes`.
3. Check the folder: `hermes plugins validate <path-to-plugin-folder>` should end with `Validation passed.`
4. Enable it: `hermes plugins enable hermes-alert-panel`, then reopen Hermes Desktop.

The copy-and-run steps were tested in a throwaway Hermes home with invented sample data (see Testing). Step 4 is a standard Hermes command but was not exercised by that test.

## Privacy and safety

- Reads only Hermes' own data: the Kanban board database (opened read-only) and the cron job records (opened in query-only mode), and writes nothing to either.
- Writes only its own state: its Park and Ignore choices, plus a lock file and short-lived temporary files beside them, in `<HERMES_HOME>/plugin-data/hermes-alert-panel/`.
- Never unblocks or edits a card, never edits or runs a cron job, never sends a message, never calls a paid service, never spends money.
- If a data source cannot be read, the badge shows "?" (unknown) when no urgent item is known, or the known count as "N!" when one is. It never shows a calm zero for data it could not read.

## Testing

Both checks use invented sample data only and build a throwaway Hermes home:

- `packet/fixtures/run_install_test.py` copies the plugin into a fresh home, starts the dashboard API the way Hermes loads it, and runs 48 checks: eight sample scenarios (count, badge, page heading, park and ignore, unknown when a source is missing), regression checks for envelopes that must never show a calm zero (omitted cron key, omitted kanban key, transport failure, healthy zero, degraded count), and a check that a pre-existing similarly named folder survives the run. Each run uses its own folder under `TMPDIR`. Output: `packet/install-test.log`.
- `packet/fixtures/render_shots.py` renders the status-bar badge and the Alerts page for the alert, unknown and clear states. Output: `packet/shots/`. It uses headless Chrome and a simplified stand-in for the Hermes Desktop SDK, so the styling is approximate.

## License

MIT. See [LICENSE](LICENSE).

## Author

Leo Garza
