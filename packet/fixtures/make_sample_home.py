#!/usr/bin/env python3
"""Build a throwaway Hermes home with INVENTED sample data for the Alert Panel tests.

Creates, inside a NEW empty directory you name (never a real Hermes home):

  <home>/kanban.db             one blocked needs_input card, one done card, one running card
  <home>/cron/executions.db    cron_incidents + executions tables (DDL copied from the live
                               cron store's schema; no rows from any real job)
  <home>/cron/jobs.json        two invented jobs

Every card title, job name, id and reason text below is invented for this test.

Usage:  python3 make_sample_home.py <new-empty-dir>
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

# Fixed epoch base so the fixture is deterministic (2026-12-16 00:00 UTC).
BASE = 1797370000

KANBAN_DDL = """
CREATE TABLE tasks (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    body          TEXT,
    assignee      TEXT,
    status        TEXT NOT NULL,
    created_by    TEXT,
    created_at    INTEGER NOT NULL,
    started_at    INTEGER,
    completed_at  INTEGER,
    block_kind    TEXT
);
CREATE TABLE task_comments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    author     TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE task_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    run_id     INTEGER,
    kind       TEXT NOT NULL,
    payload    TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE task_links (
    parent_id TEXT NOT NULL,
    child_id  TEXT NOT NULL
);
"""

# Verbatim table DDL from the live cron store (schema only).
CRON_DDL = """
CREATE TABLE cron_incidents (
             id            TEXT PRIMARY KEY,
             job_id        TEXT NOT NULL,
             error_sig     TEXT NOT NULL,
             state         TEXT NOT NULL,
             failure_type  TEXT NOT NULL DEFAULT 'unknown',
             first_seen_at TEXT NOT NULL,
             last_seen_at  TEXT NOT NULL,
             acked_at      TEXT,
             alerted_at    TEXT,
             closed_at     TEXT,
             error         TEXT NOT NULL,
             output_file   TEXT
           );
CREATE TABLE executions (
             id TEXT PRIMARY KEY,
             job_id TEXT NOT NULL,
             source TEXT NOT NULL,
             process_id TEXT NOT NULL,
             pid INTEGER NOT NULL,
             process_started_at INTEGER,
             status TEXT NOT NULL CHECK(status IN
               ('claimed','running','completed','failed','unknown','cancelled','missed')),
             handoff_pending INTEGER NOT NULL DEFAULT 0,
             handoff_started_at REAL,
             claimed_at TEXT NOT NULL,
             started_at TEXT,
             finished_at TEXT,
             error TEXT
           , delivery_outcome TEXT, scheduled_instant TEXT, progress_at TEXT);
"""

SAMPLE_JOBS = [
    {"id": "job_sample_digest", "name": "Sample Nightly Digest",
     "schedule": {"display": "every day 07:00"}, "enabled": True},
    {"id": "job_sample_backup", "name": "Sample Backup Check",
     "schedule": {"display": "every 6 hours"}, "enabled": True},
]


def iso(epoch_offset_s: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(BASE + epoch_offset_s, tz=timezone.utc).isoformat()


def build_kanban(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(KANBAN_DDL)
    con.executemany(
        "INSERT INTO tasks (id, title, body, assignee, status, created_by, created_at, "
        "started_at, completed_at, block_kind) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            ("t_sample01", "Sample: draft the weekly summary", "Sample body text, invented.",
             "sample-writer", "blocked", "sample-planner", BASE, BASE + 3600, None, "needs_input"),
            ("t_sample02", "Sample: collect the test inputs", "Sample body text, invented.",
             "sample-runner", "done", "sample-planner", BASE, BASE + 600, BASE + 1800, None),
            ("t_sample03", "Sample: prepare the demo page", "Sample body text, invented.",
             "sample-builder", "running", "sample-planner", BASE, BASE + 7200, None, None),
        ],
    )
    con.execute(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
        ("t_sample01", None, "blocked",
         json.dumps({"reason": "Which headline should the sample report use?"}), BASE + 3600),
    )
    con.commit()
    con.close()


def build_cron(cron_dir: Path) -> None:
    cron_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(cron_dir / "executions.db")
    con.executescript(CRON_DDL)
    # Healthy history only: two completed runs per job, no open incidents.
    rows = []
    for n, job in enumerate(SAMPLE_JOBS):
        for k in range(2):
            t = BASE + n * 100 + k * 3600
            rows.append((f"exec_sample_{n}{k}", job["id"], "scheduler", f"proc-sample-{n}{k}",
                         4000 + n * 10 + k, BASE, "completed", 0,
                         iso(t), iso(t + 5), iso(t + 45), None))
    con.executemany(
        "INSERT INTO executions (id, job_id, source, process_id, pid, process_started_at, status, "
        "handoff_pending, claimed_at, started_at, finished_at, error) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    (cron_dir / "jobs.json").write_text(
        json.dumps({"jobs": SAMPLE_JOBS, "updated_at": iso(0)}, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    home = Path(sys.argv[1]).resolve()
    if home.exists() and any(home.iterdir()):
        print(f"refusing: {home} exists and is not empty")
        return 1
    home.mkdir(parents=True, exist_ok=True)
    build_kanban(home / "kanban.db")
    build_cron(home / "cron")
    print(f"sample home ready: {home.name} (kanban.db: 3 cards; cron: 2 invented jobs, 0 open incidents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
