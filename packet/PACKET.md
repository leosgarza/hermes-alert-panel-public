# Alert Panel — release packet

This packet describes the shipped contents of the Alert Panel plugin and how to check them.

## Layout

The repository root is the plugin folder. Copy the root into a Hermes home as `plugins/hermes-alert-panel/`.

| Path | What it is |
|---|---|
| `plugin.yaml` | Plugin manifest: name, description, MIT license, author. |
| `__init__.py` | Package entry. `register()` is a no-op so the host's capability probe can import the package. |
| `dashboard/plugin_api.py` | Backend. Reads the Kanban board and the cron job records without writing to them, aggregates the alarms, and writes only plugin-owned state files: the Park/Ignore state file, a lock file beside it, and short-lived temporary files used for atomic saves. |
| `dashboard/manifest.json` | Dashboard API metadata (the tab is hidden). |
| `desktop/plugin.js` | Desktop UI: the status-bar badge, the Alerts panel, and the read-only card and job pages. |
| `packet/README.md` | User-facing description, install steps, and test summary. |
| `packet/LICENSE` | MIT license text. |
| `packet/PACKET.md` | This file. |
| `packet/fixtures/` | Test scripts. They build a throwaway Hermes home with invented sample data and run the plugin against it. |
| `packet/install-test.log` | Output of the last run of `run_install_test.py`. |
| `packet/shots/` | Six sample screenshots (badge and page in alert, unknown and clear states), `states.json` (the answers they were drawn from), and `capture.log`. |

## Unknown is never zero

The backend always reports two sources: `kanban` and `cron`. The desktop accepts an answer only when both are present, the envelope is internally consistent, and the state matches the per-source statuses. Anything else is treated as unknown, shown as `?`, and the page heading reads "status unknown".

- Healthy zero: both sources readable and nothing urgent. Badge `0`, heading `Alerts (0)`.
- Degraded with a known count: one or more sources failed. Badge `N!`, heading `Alerts — status incomplete · N known urgent`. The page never shows a clean `(0)` while data is incomplete.
- Degraded with zero known: badge `?`, heading `Alerts — status incomplete`.
- Missing source key, unreadable answer, or failed request: badge `?`, heading `Alerts — status unknown`.
- Kanban board that cannot be confirmed: its folder, its archive record, or the current-board file cannot be read (a permission error, not a missing file). The Kanban source reads as an error, and the plugin never presents the default board's zero as a confirmed answer. The badge is `?` only when no urgent item is known. When another source has known urgent items, the badge is `N!` with that count (for example `1!` for one open cron incident while the board is unreadable). See the fail-closed note in `dashboard/plugin_api.py` (`_active_board`).

## Verify

One command runs the fresh-home install test. Use a Python that has `fastapi` and `uvicorn` installed:

```
python3 packet/fixtures/run_install_test.py --python <python with fastapi and uvicorn>
```

It exits 0 and prints `RESULT: 48/48 checks passed` when every check passes. The test uses invented sample data only and never reads a real Hermes home. Each run creates its own uniquely named folder under `TMPDIR`, removes only that folder (on success or failure), and leaves any pre-existing folders alone, so runs may be repeated or run at the same time.

The validator checks the manifest, the capability probe, the security scan, and the SDK surface:

```
hermes plugins validate <path-to-the-plugin-folder>
```

It should end with `Validation passed.` and show no warning lines.

To regenerate the screenshots (needs headless Google Chrome and a folder with `react@19.3.1`, `react-dom@19.3.1` and `esbuild@0.28.2` in `node_modules/`):

```
python3 packet/fixtures/render_shots.py --python <python with fastapi and uvicorn> --render-tools <that folder>
```

## What is and is not tested

Tested:
- The backend under the same loading path the Hermes plugin host uses, serving sample data over HTTP.
- Profile homes and Kanban board selection (`packet/fixtures/profile_home_check.py`): cron and state follow the served profile. The Kanban board stays on the shared root, even when the process is launched as a named profile or a secondary profile is served. Which named board is active follows the host's `get_current_board()` rules, checked on 16 layouts recorded from the host at hermes-agent commit `a4c1df0fc3`, including the false-zero reproduction (a blocked card on the default board still reads as 1, never 0).
- Unreadable Kanban boards (`profile_home_check.py`, five access-error cases): a named board whose folder is unreadable, selected by the current-board file or by `HERMES_KANBAN_BOARD`; a named board whose archive record is unreadable, selected by `HERMES_KANBAN_BOARD` or by the current-board file; and an unreadable current-board file. Each must read as unknown (the Kanban source reads as an error), never as the default board's calm zero. The host differs in these cases, in three ways:
  - An inaccessible candidate (an unsearchable board folder, on Python 3.14) is treated by the host as absent. The host then tries the NEXT selection rule, so it can select a valid current board or the default board. A live probe on Python 3.14.9 against the hermes-agent fork host (not shipped) showed this: with `HERMES_KANBAN_BOARD` naming an unsearchable board and the current-board file naming another valid board, the host returned that other board. The tested default layout had no usable remaining candidate, so the host returned the default board.
  - An unreadable current-board file makes the host return the default board.
  - An unreadable archive record does not make the host drop the board. The host reads it as not archived and keeps it. On the current-board branch the host does not read the record at all. The plugin keeps the candidate it could not confirm, reports unknown, and on the current-board branch probes the archive record for readability.

  The badge is `?` when no urgent item is known. The mixed case (an unreadable board plus a known cron count, badge `N!`) was checked with a development probe, not by the shipped check. Missing and archived boards still follow the host exactly.
- Pass a hermes-agent checkout as the check's second argument (run it with that checkout's Python, 3.10 or newer) to use the real `hermes_constants` for the profile binding and the shared root.
- The shipped check does not import `hermes_cli`. A direct import of that private module is a catalog validator warning (rule 9). The live comparison with the host's `kanban_home()`, `get_current_board()` and `kanban_db_path()` was run from a development probe that is not part of the shipped tree. Its evidence: 35 of 35 live checks passed on Python 3.14.7 against the hermes-agent fork checkout and against hermes-agent commit `a4c1df0fc3`. A second development probe covers the access-error and archive cases above (current-board archive probe, the inaccessible-candidate fall-through, and the readable archived current board): 14 of 14 live checks passed on Python 3.14.9 against the fork checkout.
- The desktop's real parsing, badge and heading functions, evaluated on each answer.
- Park, un-park, ignore and un-ignore round trips, which write only the plugin's own state file.

Not tested by these scripts:
- A full Hermes Desktop installation. The screenshots use a stand-in for the Desktop SDK, so their styling is approximate.
- `hermes plugins enable hermes-alert-panel`. The README gives it as the enable step; this test did not run it.
- The "Open in chat" pre-fill against a live Desktop host.
- Compatibility of the direct reads of the Kanban and cron stores with future Hermes storage changes.
- Board selection under hermes-agent releases other than the recorded commit `a4c1df0fc3`. The stand-in check uses the answers recorded at that commit; the real-host run checks whichever checkout you pass.
