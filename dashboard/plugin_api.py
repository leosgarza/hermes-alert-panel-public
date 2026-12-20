"""Alert Panel aggregation API — actionable alarms.

Read-only aggregation of kanban blocks and cron job incidents, plus a
plugin-OWNED Park / Ignore state file. The plugin never acts on the system
it watches: it reads its sources read-only and writes only its own state
file. It cannot unblock a card or edit a cron job.

* One row per problem: cron incidents are grouped by ``job_id`` with an
  occurrence count derived from failed executions since the first open
  incident. Kanban is one row per card.
* Stable identity + fingerprint per alarm, used by the Park / Ignore store:
    - kanban:   key ``kanban:<card>``     fingerprint kind + reason hash
    - cron:     key ``cron:<job_id>``     fingerprint occurrences + type
* Orphan cron incidents (job no longer in ``cron/jobs.json``) are labelled
  and carry ``orphan: true`` so the UI can offer Ignore prominently.
* ``GET /alerts`` reports ``parked``, ``ignored`` and ``state_error`` in
  addition to the active ``items``/``count``. ``count`` is ALWAYS the number
  of active items (``count === len(items)`` remains the desktop contract).
* ``POST /state/park|unpark|ignore|unignore`` writes the state file with an
  atomic temp-file + rename, schema-versioned. A missing file is empty state;
  a corrupt file is reported (``state_error``) and treated as empty — alarms
  are never hidden because the state file could not be read.
* ``GET /incident/<job_id>`` is the read-only cron incident detail page
  target (job name, schedule, last runs, error text).

Unavailable data is UNKNOWN, never zero: a source that cannot be read stays
visible and degrades the badge.
"""
from __future__ import annotations

import errno
import hashlib
import fcntl
import json
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

def _launch_home() -> Path:
    """The launch HERMES_HOME setting when present, else ~/.hermes. Not the Kanban root: see _kanban_root()."""
    return Path(os.environ.get("HERMES_HOME", "").strip() or str(Path.home() / ".hermes")).expanduser()


def _profile_home() -> Path:
    """Hermes home of the request being served, resolved at call time.

    The dashboard host binds a request's ``?profile=`` home (``hermes_constants.get_hermes_home``), so cron
    and the plugin's state follow the profile the user is looking at. Without that host API (standalone
    fixtures) this is the launch home, so the HERMES_HOME environment override still applies.
    """
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        return _launch_home()
    return Path(get_hermes_home()).expanduser()


def _cron_db() -> Path:
    return _profile_home() / "cron/executions.db"


def _cron_jobs() -> Path:
    return _profile_home() / "cron/jobs.json"


def _state_dir() -> Path:
    """Plugin-owned Park/Ignore shelf of the served profile. Nothing else is ever written."""
    return _profile_home() / "plugin-data/hermes-alert-panel"


STATE_SCHEMA = 1

# A resurface remains visible in this process until its invalidation is saved.
_PENDING_RESURFACED = set()
_PENDING_RESURFACED_LOCK = threading.Lock()
_STATE_TRANSACTION_LOCK = threading.Lock()

# Owner-needed block kinds: these cannot auto-release; 'dependency' blocks
# clear themselves when the parent finishes and are deliberately excluded.
OWNER_BLOCK_KINDS = ("needs_input", "capability")
# Reason texts written by the store itself rather than a human/worker.
SYNTHETIC_REASONS = {"initial_status", "blocked", "reblocked"}

MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Worst first.
TYPE_SEVERITY = {"kanban": 3, "cron": 3}
TYPE_ICON = {"kanban": "⚑", "cron": "⏱"}


def _now_aware(now=None) -> datetime:
    """Aware instant; a naive test input is interpreted as UTC."""
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(now, tz=timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def _sanitize(text, limit: int = 280) -> str:
    """One plain-language line: collapse whitespace, cap length, never None."""
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(collapsed) > limit:
        collapsed = collapsed[: limit - 1].rstrip() + "…"
    return collapsed


def _iso(value):
    """Epoch seconds (or ISO text) -> aware datetime, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso_str(value):
    """Epoch seconds / ISO text -> ISO string, or None."""
    dt = _iso(value)
    return dt.isoformat() if dt else None


def _short_date(value) -> str:
    dt = _iso(value)
    if dt is None:
        return ""
    return f"{MONTH_ABBR[dt.month - 1]} {dt.day}"


def _hash(text, n: int = 16) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:n]


def _first_lines(text, count: int = 5, limit: int = 600) -> str:
    """First ``count`` non-empty lines of machine text, bounded length."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    out = "\n".join(lines[:count])
    if len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


# ── kanban ──────────────────────────────────────────────────────────────────
def _kanban_root() -> Path:
    """The shared root that holds the Kanban board: the host's ``kanban_home()``.

    hermes-agent ``hermes_cli/kanban_db.py:401-410``: ``HERMES_KANBAN_HOME`` if set, else
    ``hermes_constants.get_default_hermes_root()``. The board is shared across profiles BY DESIGN, so this
    is the process root and never the request's ``?profile=`` home. A process launched AS a named profile
    (HERMES_HOME=<root>/profiles/<name>) resolves to <root>, where the board lives. Standalone (no host),
    the same profile-layout rule is applied to the launch home.
    """
    override = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    try:
        from hermes_constants import get_default_hermes_root
    except ImportError:  # no host API (standalone fixtures) or a host without get_default_hermes_root
        return _shared_root_of(_launch_home())
    return Path(get_default_hermes_root()).expanduser()


def _shared_root_of(home: Path) -> Path:
    """Standalone stand-in for the host's profile-layout rule: <root>/profiles/<name> -> <root>."""
    return home.parent.parent if home.parent.name == "profiles" else home


# Board selection mirrors the host's get_current_board() and kanban_db_path() for a caller with no
# scoped --board context (this plugin never sets one). Host cites are to hermes_cli/kanban_db.py
# (and kanban_db_boards.py where marked). Rules, in host order:
#   1. HERMES_KANBAN_DB pins the file: _board_path, kanban_db.py:554-555.
#   2. HERMES_KANBAN_BOARD, normalized (_normalize_board_slug, 377-388); it is used only if the board
#      exists (board.json, not a bare DB file: _dir_holds_board, kanban_db_boards.py:19-27, and
#      board_exists, 493-498) and is not archived (_existing, 439-440). "default" is a normal
#      candidate here, so an explicit default wins over the current file (get_current_board 427-449).
#   3. <root>/kanban/current, normalized, used only if its board exists (current-file branch,
#      451-462). The host applies NO archived check on this branch and keeps a readable archived board
#      selected. The plugin keeps it selected too, and probes the archive record only for readability.
#      remove_board clears the file when it archives the active board (kanban_db_boards.py:178-179), so an
#      archived current file is stale.
#   4. Otherwise "default" (464), whose DB is <root>/kanban.db (kanban_db_path, 556-559). A named
#      board's DB is boards/<slug>/kanban.db (560).
# Malformed or stale input falls through to the next rule; nothing here raises.
# FAIL-CLOSED DIVERGENCE, access errors only: a probe that fails for an access reason (PermissionError, or any
# OSError other than a missing path) is UNKNOWN, not absent. Checked on Python 3.14.7 against the hermes-agent
# fork host (development probe, not shipped). The host treats an inaccessible candidate as absent and tries
# the NEXT selection rule, so it can select a valid current board or the default board. The tested default
# layout had no usable remaining candidate, so the default board was the host's answer there.
#   - unsearchable board folder (env or current file names it): the host's Path.exists() returns False for a
#     PermissionError (Python 3.9.6 raises), so the host treats that candidate as absent and tries the next
#     rule. Env=ops (folder unsearchable) with a valid current file naming another board: the host returned
#     that other board. This plugin keeps the named board selected, unverified.
#   - unreadable current-board file: the host's read fails and it returns the default board (the last rule).
#     This plugin reads the default board too, but reports the Kanban source as an error.
#   - unreadable archive record (env or current file names the board): the host's read_board_metadata() catches
#     the error and treats the board as not archived, so it keeps the named board. The current-file branch does
#     not read the record at all on the host. This plugin keeps the board selected and reports the Kanban
#     source as an error.
# In every case the Kanban source reads as an error, never as the default board's zero. Missing and archived
# boards still follow the host exactly.
# The root is _kanban_root(), mirroring kanban_home() (kanban_db.py:401-410). Plugin code never imports hermes_cli.
_BOARD_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9\-_]{0,63}")  # kanban_db.py:374, applied after strip+lower


def _board_slug(raw):
    """Host _normalize_board_slug (kanban_db.py:377-388): strip, lowercase, validate. None if empty/invalid."""
    s = str(raw or "").strip().lower()
    return s if _BOARD_SLUG_RE.fullmatch(s) else None


def _board_dir_of(root: Path, slug: str) -> Path:
    return root / "kanban" / "boards" / slug


_ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR)  # a missing path (ENOTDIR: a parent is a file); nothing else is absent


def _probe_exists(path: Path):
    """(state, reason): 'present', 'absent' or 'unknown' for one path.

    Uses os.stat() and reads the errno on every interpreter. Path.exists() is not used: on Python 3.14 it
    returns False for a PermissionError, which would read an unreadable board as absent. Only a missing
    path is absent; PermissionError and any other OSError are unknown.
    """
    try:
        os.stat(path)
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS:
            return "absent", ""
        return "unknown", exc.strerror or type(exc).__name__
    return "present", ""


def _board_state(root: Path, slug: str):
    """Host board_exists (kanban_db.py:493-498): default always exists; a named board needs board.json."""
    if slug == "default":
        return "present", ""
    return _probe_exists(_board_dir_of(root, slug) / "board.json")


def _board_archived(root: Path, slug: str):
    """Host read_board_metadata(...).get("archived") (kanban_db_boards.py:38-68). Missing or malformed
    board.json keeps the host defaults (archived False); only a dict with a truthy "archived" counts.
    An unreadable board.json is 'unknown' and is never read as not-archived. Returns (state, reason),
    state one of 'yes', 'no', 'unknown'."""
    try:
        raw = json.loads((_board_dir_of(root, slug) / "board.json").read_text(encoding="utf-8-sig"))
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS:
            return "no", ""
        return "unknown", exc.strerror or type(exc).__name__
    except ValueError:
        return "no", ""
    return ("yes" if isinstance(raw, dict) and bool(raw.get("archived")) else "no"), ""


def _active_board(root: Path):
    """Host get_current_board() (kanban_db.py:423-464) with no scoped context override.

    Returns (slug, unverified). unverified is "" when every probe that decided the answer was readable.
    Otherwise it names the probe that failed. The slug returned is the one this plugin reads, and the
    Kanban source is then reported as unknown, never as the default board's calm zero.
    """
    env_slug = _board_slug(os.environ.get("HERMES_KANBAN_BOARD", ""))  # kanban_db.py:_existing, 427-441
    if env_slug:
        state, reason = _board_state(root, env_slug)
        if state == "unknown":
            return env_slug, f"Kanban board '{env_slug}' could not be checked ({reason})"
        if state == "present":
            archived, reason = _board_archived(root, env_slug)  # 436-440
            if archived == "unknown":
                return env_slug, f"Kanban board '{env_slug}' archive status could not be read ({reason})"
            if archived == "no":
                return env_slug, ""
    try:  # kanban_db.py:451-462: existence-only check on the current file (no archived check on this branch)
        current = _board_slug((root / "kanban" / "current").read_text(encoding="utf-8-sig"))
    except OSError as exc:
        if exc.errno not in _ABSENT_ERRNOS:
            return "default", f"Kanban current board could not be read ({exc.strerror or type(exc).__name__})"
        current = None
    except ValueError:
        current = None
    if current:
        state, reason = _board_state(root, current)
        if state == "present":
            # The host keeps a readable archived current board selected, so this only confirms the archive
            # record can be read. An unreadable record is unknown, never read as not-archived. Still selected.
            archived, reason = _board_archived(root, current)
            if archived == "unknown":
                return current, f"Kanban board '{current}' archive status could not be read ({reason})"
            return current, ""
        if state == "unknown":
            return current, f"Kanban board '{current}' could not be checked ({reason})"
    return "default", ""  # kanban_db.py:464


def _selected_board():
    """(board database path, unverified reason or ""): the Kanban database this request reads."""
    pin = os.environ.get("HERMES_KANBAN_DB", "").strip()  # kanban_db.py:554-555: the pin wins with no explicit board
    if pin:
        return Path(pin).expanduser(), ""
    root = _kanban_root()
    slug, unverified = _active_board(root)
    if slug == "default":
        return root / "kanban.db", unverified  # kanban_db.py:558-559
    return _board_dir_of(root, slug) / "kanban.db", unverified  # kanban_db.py:560


def _kanban_path() -> Path:
    return _selected_board()[0]


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


def _optional_rows(db, sql, params=()):
    """Supplementary detail rows; a board variant without a table yields []."""
    try:
        return list(db.execute(sql, params))
    except sqlite3.Error:
        return []


def _card_reason(conn, tid: str, body: str) -> tuple[str, str]:
    """The ACTUAL recorded block question for a blocked card.

    Prefer the newest of the latest 'blocked' event reason and the latest
    comment — comment wins ties. Machine-written event reasons fall back to
    the comment, then the body, then a generic per-kind line.
    Returns (reason_text, reason_source).
    """
    candidates = []  # (at, text, source)
    try:
        for cbody, _, cat in conn.execute(
            "SELECT body, author, created_at FROM task_comments "
            "WHERE task_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (tid,),
        ):
            if cbody:
                candidates.append((cat or 0, str(cbody), "comment"))
    except sqlite3.Error:
        pass
    try:
        for payload, eat in conn.execute(
            "SELECT payload, created_at FROM task_events "
            "WHERE task_id = ? AND kind = 'blocked' ORDER BY id DESC LIMIT 1",
            (tid,),
        ):
            try:
                reason = (json.loads(payload or "{}") or {}).get("reason")
            except (ValueError, AttributeError):
                reason = None
            if reason and str(reason).strip().lower() not in SYNTHETIC_REASONS:
                candidates.append((eat or 0, str(reason), "block_reason"))
    except sqlite3.Error:
        pass
    if candidates:
        best = max(candidates, key=lambda c: (c[0], c[1] == "comment"))
        return best[1], best[2]
    if body and str(body).strip():
        return str(body), "body"
    return "", "none"


def kanban_alerts(db_path=None):
    """Blocked cards that need the owner, one row per card.

    Returns (items, error). error is non-None whenever the board could not be
    read at all — an unavailable board is UNKNOWN (never zero).
    """
    if db_path is None:
        path, unverified = _selected_board()
        if unverified:  # the board could not be confirmed: unknown, never the default board's zero
            return [], f"{unverified} — blocked cards are unknown"
    else:
        path = Path(db_path)
    try:
        present = path.is_file()
    except OSError as exc:
        return [], f"Kanban board database could not be checked ({exc}) — blocked cards are unknown"
    if not present:
        return [], "Kanban board database is not present — blocked cards are unknown"
    out = []
    try:
        db = _connect_ro(path)
        try:
            rows = db.execute(
                "SELECT id, title, body, block_kind, created_at, started_at FROM tasks "
                "WHERE status = 'blocked' AND block_kind IN ('needs_input','capability') "
                "ORDER BY COALESCE(started_at, created_at) DESC"
            ).fetchall()
            for tid, title, body, kind, created_at, started_at in rows:
                reason, source = _card_reason(db, str(tid), body)
                if not reason:
                    reason = "Owner attention needed (no reason recorded)"
                prefix = "Waiting on your input" if kind == "needs_input" else "Capability blocker"
                since = started_at or created_at
                clean_reason = _sanitize(f"{prefix} — {reason}")
                out.append({
                    "type": "kanban",
                    "icon": TYPE_ICON["kanban"],
                    "id": str(tid),
                    "key": f"kanban:{tid}",
                    "fingerprint": f"kanban:{kind}:{_hash(reason)}",
                    "occurrences": 1,
                    "first_seen": _iso_str(since),
                    "last_seen": _iso_str(since),
                    "title": _sanitize(title or tid, 100),
                    "reason": clean_reason,
                    "kind": kind,
                    "reason_source": source,
                    "machine_detail": [
                        f"Kanban card id: {tid}",
                        f"Block kind: {kind}",
                        f"Blocked on: {_sanitize(reason, 240)}",
                        f"Reason from: {source}",
                    ],
                    "jump": f"/alert-panel?task={quote(str(tid), safe='')}",
                })
        finally:
            db.close()
    except sqlite3.Error as exc:
        return [], f"Kanban board unreadable ({exc})"
    return out, None


def card_detail(task_id: str, db_path=None):
    """Read-only detail view of ONE card (the card-specific jump target)."""
    if db_path is None:
        path, unverified = _selected_board()
        if unverified:
            raise sqlite3.Error(unverified)
    else:
        path = Path(db_path)
    if not path.is_file():
        raise sqlite3.Error("board database not present")
    db = _connect_ro(path)
    try:
        row = db.execute(
            "SELECT id, title, body, status, block_kind, assignee, created_at, "
            "started_at FROM tasks WHERE id = ?",
            (str(task_id),),
        ).fetchone()
        if row is None:
            return None
        tid, title, body, status, kind, assignee, created_at, started_at = row
        reason, source = _card_reason(db, str(tid), body)
        comments = [
            {"author": _sanitize(a, 60), "body": _sanitize(b, 400), "at": c}
            for b, a, c in _optional_rows(db,
                "SELECT body, author, created_at FROM task_comments WHERE task_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 5",
                (tid,))
        ]
        events = [
            {"kind": k, "at": at}
            for k, at in _optional_rows(db,
                "SELECT kind, created_at FROM task_events WHERE task_id = ? "
                "ORDER BY id DESC LIMIT 8",
                (tid,))
        ]
        parents = [str(p) for (p,) in _optional_rows(db,
            "SELECT parent_id FROM task_links WHERE child_id = ?", (tid,))]
        children = [str(c) for (c,) in _optional_rows(db,
            "SELECT child_id FROM task_links WHERE parent_id = ?", (tid,))]
        return {
            "id": str(tid),
            "title": _sanitize(title or tid, 200),
            "status": status,
            "block_kind": kind,
            "block_reason": _sanitize(reason) or None,
            "reason_source": source,
            "assignee": assignee,
            "created_at": created_at,
            "started_at": started_at,
            "body_excerpt": _sanitize(body, 1200),
            "recent_comments": comments,
            "recent_events": events,
            "parents": parents,
            "children": children,
        }
    finally:
        db.close()


# ── cron incidents (grouped by job) ─────────────────────────────────────────
def _job_meta(jobs_path=None):
    """(job_id metadata, valid): validity distinguishes proven absence from read failure."""
    path = Path(jobs_path or _cron_jobs())
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}, False
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, (list, dict)):
        return {}, False
    out = {}
    if isinstance(jobs, list):
        rows = jobs
    elif isinstance(jobs, dict):
        rows = list(jobs.values())
    else:
        rows = []
    for j in rows:
        if not isinstance(j, dict) or not j.get("id"):
            continue
        jid = str(j["id"])
        sched = j.get("schedule") or {}
        if not isinstance(sched, dict):
            sched = {}
        out[jid] = {
            "name": str(j.get("name") or jid),
            "schedule": sched.get("display") or sched.get("expr") or sched.get("kind"),
            "enabled": j.get("enabled"),
            "last_run_at": j.get("last_run_at"),
            "last_status": j.get("last_status"),
            "last_error": j.get("last_error"),
        }
    return out, True


def _job_names(jobs_path=None):
    """job_id -> human job name (kept for older callers/tests)."""
    return {jid: meta["name"] for jid, meta in _job_meta(jobs_path)[0].items()}


def _failed_runs_since(db, job_id: str, since) -> int:
    """Count failed executions for a job at/after ``since`` (best effort)."""
    since_dt = _iso(since)
    try:
        rows = db.execute(
            "SELECT claimed_at FROM executions WHERE job_id = ? AND status = 'failed'",
            (str(job_id),),
        ).fetchall()
    except sqlite3.Error:
        return 0
    count = 0
    for (claimed,) in rows:
        claimed_dt = _iso(claimed)
        if since_dt is None or claimed_dt is None or claimed_dt >= since_dt:
            count += 1
    return count


def cron_alerts(db_path=None, jobs_path=None):
    """Open cron incidents, ONE row per job (grouped by job_id).

    Returns (items, error). A missing/unreadable incidents DB is UNKNOWN
    (source status 'error' -> badge degraded), never a silent calm zero.
    """
    path = Path(db_path or _cron_db())
    if not path.is_file():
        return [], "Job incidents database is not present — failed jobs are unknown"
    meta, metadata_valid = _job_meta(jobs_path)
    groups = {}
    error = None
    try:
        # exec.db may be WAL: a mode=ro URI cannot open a WAL db without the
        # shared-memory file, so use a normal connection pinned read-only.
        db = sqlite3.connect(str(path), timeout=1)
        try:
            db.execute("PRAGMA query_only=ON")
            rows = db.execute(
                "SELECT id, job_id, failure_type, first_seen_at, last_seen_at, error "
                "FROM cron_incidents WHERE closed_at IS NULL "
                "ORDER BY last_seen_at DESC"
            ).fetchall()
            for iid, job_id, ftype, first_seen, last_seen, err in rows:
                job_id = str(job_id)
                group = groups.setdefault(job_id, {
                    "incident_ids": [], "failure_type": str(ftype),
                    "first_seen": first_seen, "last_seen": last_seen,
                    "last_error": err or "", "last_error_at": None,
                })
                group["incident_ids"].append(str(iid))
                fs_dt, ls_dt = _iso(first_seen), _iso(last_seen)
                cur_fs, cur_ls = _iso(group["first_seen"]), _iso(group["last_seen"])
                if fs_dt and (cur_fs is None or fs_dt < cur_fs):
                    group["first_seen"] = first_seen
                if ls_dt and (cur_ls is None or ls_dt > cur_ls):
                    group["last_seen"] = last_seen
                le_at = _iso(group["last_error_at"])
                if ls_dt and (le_at is None or ls_dt >= le_at):
                    group["last_error"] = err or group["last_error"]
                    group["last_error_at"] = last_seen
                    group["failure_type"] = str(ftype)
            out = []
            for job_id, group in groups.items():
                info = meta.get(job_id)
                orphan = info is None if metadata_valid else None
                unavailable = not metadata_valid
                occurrences = _failed_runs_since(db, job_id, group["first_seen"])
                occurrences = max(occurrences, len(group["incident_ids"]))
                since = _short_date(group["first_seen"])
                if orphan:
                    title = "This job no longer exists"
                    reason = (
                        f"An open failure belongs to a deleted job — it can never clear on its own. "
                        f"Last error: {_sanitize(_first_lines(group['last_error'], 1, 150), 150)}"
                    )
                elif unavailable:
                    title = "Job details unavailable"
                    reason = f"Could not confirm whether this job still exists. Last error: {_sanitize(_first_lines(group['last_error'], 1, 150), 150)}"
                else:
                    name = info.get("name") or job_id
                    times = f"{occurrences} times" if occurrences > 1 else "once"
                    title = f"Failed {times} — since {since}" if since else f"Failed {times}"
                    first_line = (_first_lines(group["last_error"], 1, 180)
                                  or f"{group['failure_type']} failure")
                    reason = f"{name}: {_sanitize(first_line, 160)}"
                machine = [
                    f"Cron job: {info.get('name') if info else ('unknown' if unavailable else 'deleted job')} ({job_id})",
                    f"Schedule: {info.get('schedule') if info and info.get('schedule') else 'unknown'}",
                    f"Failed: {occurrences} time(s)" + (f" since {since}" if since else ""),
                    f"Failure type: {group['failure_type']}",
                    "Last error (first lines):\n" + (_first_lines(group["last_error"], 5) or "(no error text recorded)"),
                ]
                if orphan:
                    machine.insert(0, "This cron job no longer exists — the open failure is an orphan.")
                elif unavailable:
                    machine.insert(0, "Job metadata could not be read; whether the job still exists is unknown.")
                out.append({
                    "type": "cron",
                    "icon": TYPE_ICON["cron"],
                    "id": job_id,
                    "key": f"cron:{job_id}",
                    "fingerprint": f"cron:{occurrences}:{group['failure_type']}",
                    "occurrences": occurrences,
                    "first_seen": _iso_str(group["first_seen"]),
                    "last_seen": _iso_str(group["last_seen"]),
                    "title": _sanitize(title, 100),
                    "reason": _sanitize(reason, 200),
                    "failure_type": group["failure_type"],
                    "orphan": orphan,
                    "job_metadata_unavailable": unavailable,
                    "job_id": job_id,
                    "incident_ids": group["incident_ids"],
                    "machine_detail": machine,
                    "jump": f"/alert-panel?incident={quote(job_id, safe='')}",
                })
        finally:
            db.close()
    except sqlite3.Error as exc:
        return [], f"Job incidents unreadable ({exc})"
    return out, error


def incident_detail(job_id: str, db_path=None, jobs_path=None):
    """Read-only detail for one cron job: schedule, last runs, error text."""
    job_id = str(job_id)
    meta, metadata_valid = _job_meta(jobs_path)
    info = meta.get(job_id)
    path = Path(db_path or _cron_db())
    result = {
        "found": True,
        "job_id": job_id,
        "exists": info is not None if metadata_valid else None,
        "job_metadata_unavailable": not metadata_valid,
        "job_name": info.get("name") if info else None,
        "schedule": info.get("schedule") if info else None,
        "enabled": info.get("enabled") if info else None,
        "last_run_at": info.get("last_run_at") if info else None,
        "last_status": info.get("last_status") if info else None,
        "last_error": _first_lines(info.get("last_error"), 12, 1500) if info and info.get("last_error") else None,
        "incidents": [],
        "runs": [],
    }
    if not path.is_file():
        result["found"] = False
        result["detail"] = "The job records are not present on this machine."
        return result
    try:
        db = sqlite3.connect(str(path), timeout=1)
        try:
            db.execute("PRAGMA query_only=ON")
            for iid, ftype, state, first_seen, last_seen, closed_at, err in db.execute(
                "SELECT id, failure_type, state, first_seen_at, last_seen_at, closed_at, error "
                "FROM cron_incidents WHERE job_id = ? ORDER BY last_seen_at DESC LIMIT 20",
                (job_id,),
            ):
                result["incidents"].append({
                    "id": str(iid),
                    "failure_type": str(ftype),
                    "state": str(state),
                    "first_seen_at": first_seen,
                    "last_seen_at": last_seen,
                    "closed_at": closed_at,
                    "open": closed_at is None,
                    "error_excerpt": _first_lines(err, 8, 900),
                })
            for status, claimed_at, finished_at, err in db.execute(
                "SELECT status, claimed_at, finished_at, error FROM executions "
                "WHERE job_id = ? ORDER BY claimed_at DESC LIMIT 8",
                (job_id,),
            ):
                result["runs"].append({
                    "status": str(status),
                    "claimed_at": claimed_at,
                    "finished_at": finished_at,
                    "error_excerpt": _first_lines(err, 4, 500),
                })
        finally:
            db.close()
    except sqlite3.Error as exc:
        result["found"] = False
        result["detail"] = f"The job records could not be read ({exc})."
    return result


# ── Park / Ignore state (plugin-owned JSON, atomic write) ───────────────────
def _state_path(state_path=None) -> Path:
    if state_path:
        return Path(state_path)
    override = os.environ.get("HERMES_ALERT_PANEL_STATE_DIR", "").strip()
    return (Path(override).expanduser() if override else _state_dir()) / "state.json"


def _empty_state():
    return {"schema": STATE_SCHEMA, "alarms": {}}


class LockTimeout(OSError):
    """State lock could not be acquired within the bounded wait."""


LOCK_WAIT_S = 2.0


@contextmanager
def _state_transaction(state_path=None, wait=LOCK_WAIT_S):
    """Serialize complete state read/modify/write cycles across processes."""
    deadline = time.monotonic() + wait
    acquired = _STATE_TRANSACTION_LOCK.acquire(timeout=max(0.0, deadline - time.monotonic()))
    if not acquired:
        raise LockTimeout("in-process state lock wait timed out")
    try:
        path = _state_path(state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path) + ".lock", "a+b") as lock_file:
            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LockTimeout("state lock wait timed out")
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        _STATE_TRANSACTION_LOCK.release()


def load_state(state_path=None):
    """Return (state, status, error); missing is writable, corrupt reads are not."""
    path = _state_path(state_path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty_state(), "missing", None
    except OSError as exc:
        return _empty_state(), "unreadable", (
            f"Saved park/ignore state could not be read ({exc}); every alarm is shown as active.")
    except UnicodeError:
        return _empty_state(), "damaged", (
            "Saved park/ignore state file is damaged; every alarm is shown as active (nothing was hidden).")
    try:
        data = json.loads(raw)
    except ValueError:
        return _empty_state(), "damaged", (
            "Saved park/ignore state file is damaged; every alarm is shown as active (nothing was hidden).")
    if (not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA
            or not isinstance(data.get("alarms"), dict)):
        return _empty_state(), "damaged", (
            "Saved park/ignore state has an unknown format; every alarm is shown as active.")
    alarms = {}
    for key, entry in data["alarms"].items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        if entry.get("status") not in ("parked", "ignored") and not entry.get("resurfaced"):
            continue
        clean = {"status": entry.get("status")}
        if entry.get("resurfaced") is True:
            clean["resurfaced"] = True
        if isinstance(entry.get("at"), (int, float)):
            clean["at"] = entry["at"]
        if isinstance(entry.get("until"), (int, float)):
            clean["until"] = entry["until"]
        if isinstance(entry.get("fingerprint"), str):
            clean["fingerprint"] = entry["fingerprint"]
        if isinstance(entry.get("saved_at"), (int, float)):
            clean["saved_at"] = entry["saved_at"]
        if isinstance(entry.get("note"), str):
            clean["note"] = _sanitize(entry["note"], 200)
        if entry.get("resurfaced") is True:
            clean["resurfaced"] = True
        alarms[key] = clean
    set_aside = []
    if isinstance(data.get("set_aside"), list):
        for record in data["set_aside"][-5:]:
            if (isinstance(record, dict) and isinstance(record.get("file"), str)
                    and isinstance(record.get("at"), (int, float))):
                set_aside.append({"file": record["file"], "at": record["at"]})
    return {"schema": STATE_SCHEMA, "alarms": alarms, "set_aside": set_aside}, "ok", None


def _writable(status):
    return status in ("ok", "missing", "quarantined")


def save_state(state, state_path=None):
    """Atomic, schema-versioned write: temp file in the same dir + rename."""
    path = _state_path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema": STATE_SCHEMA, "alarms": dict(state.get("alarms") or {}),
               "set_aside": list(state.get("set_aside") or [])[-5:]}
    fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return str(path)


def _remind_until(remind, now_ts: float):
    """None = until un-parked; 'tomorrow' / 'week' = epoch reminder instant."""
    if remind == "tomorrow":
        return now_ts + 24 * 60 * 60
    if remind in ("week", "next-week", "next week"):
        return now_ts + 7 * 24 * 60 * 60
    return None


def classify(items, state, now_ts: float, snapshot_started_at=None):
    """Split raw items into (active, parked, ignored) using saved state."""
    entries = (state or {}).get("alarms") or {}
    active, parked, ignored = [], [], []
    present = {item.get("key") for item in items}
    for item in items:
        alarm_key = item.get("key")
        entry = entries.get(alarm_key)
        with _PENDING_RESURFACED_LOCK:
            pending_resurface = alarm_key in _PENDING_RESURFACED
        if pending_resurface:
            entry = dict(entry or {})
            entry.pop("status", None)
            entry["resurfaced"] = True
            entries[alarm_key] = entry
            active.append({**item, "resurfaced": item.get("resurfaced") or "worse"})
            continue
        if entry and entry.get("status") == "ignored":
            ignored.append({**item, "ignored_at": entry.get("at")})
            continue
        if entry and entry.get("resurfaced") is True:
            active.append(item)
            continue
        if entry and entry.get("status") == "parked":
            until = entry.get("until")
            expired = isinstance(until, (int, float)) and now_ts >= until
            worse = (bool(entry.get("fingerprint"))
                     and item.get("fingerprint") != entry.get("fingerprint")
                     and (snapshot_started_at is None or not isinstance(entry.get("saved_at"), (int, float))
                          or snapshot_started_at > entry["saved_at"]))
            if not expired and not worse:
                parked.append({
                    **item,
                    "parked_at": entry.get("at"),
                    "park_until": until if isinstance(until, (int, float)) else None,
                    "park_note": entry.get("note"),
                })
                continue
            item = {**item, "resurfaced": "worse" if worse else "reminder"}
            # Persist invalidation so a recovered/reverted fingerprint cannot silently re-park.
            entry.pop("status", None)
            entry["resurfaced"] = True
            with _PENDING_RESURFACED_LOCK:
                _PENDING_RESURFACED.add(alarm_key)
        active.append(item)
    for key, entry in entries.items():
        if entry.get("status") == "ignored" and key not in present:
            ignored.append({"type": "saved", "key": key, "title": key, "icon": "🙈", "reason": "Source alarm is not currently present", "ignored_at": entry.get("at")})
    return active, parked, ignored


def _sort_items(items):
    def key(item):
        severity = TYPE_SEVERITY.get(item.get("type"), 0)
        when = _iso(item.get("last_seen")) or _iso(item.get("first_seen"))
        stamp = when.timestamp() if when else 0
        return (-severity, 1, -stamp)
    return sorted(items, key=key)


def collect_alerts(kanban_db=None, cron_db=None, jobs_path=None):
    """Aggregate raw alarm rows plus their source status (unclassified)."""
    k, ke = kanban_alerts(kanban_db)
    c, ce = cron_alerts(cron_db, jobs_path)
    items = k + c
    sources = {
        "kanban": {"status": "error" if ke else "ok", "error": ke},
        "cron": {"status": "error" if ce else "ok", "error": ce},
    }
    degraded = bool(ke or ce)
    return items, sources, degraded


def _get_alerts_transaction(now=None, state_path=None, collected=None, snapshot_started_at=None):
    """Aggregate actionable alarms, split into active / parked / ignored."""
    aware_now = _now_aware(now)
    items, sources, degraded = collected
    state, load_status, state_error = load_state(state_path)
    if load_status not in ("ok", "missing"):
        return {"items": _sort_items(list(items)), "count": len(items),
                "state": "degraded" if degraded else "ok", "sources": sources,
                "parked": [], "ignored": [], "state_error": state_error,
                "generated_at": time.time()}
    active, parked, ignored = classify(items, state, aware_now.timestamp(), snapshot_started_at)
    with _PENDING_RESURFACED_LOCK:
        pending = set(_PENDING_RESURFACED)
    for key in pending:
        entry = state.setdefault("alarms", {}).setdefault(key, {})
        entry.pop("status", None)
        entry["resurfaced"] = True
    if pending:
        try:
            if _writable(load_status):
                save_state(state, state_path)
            else:
                raise OSError("saved choices could not be read; refusing to overwrite them")
            with _PENDING_RESURFACED_LOCK:
                _PENDING_RESURFACED.difference_update(pending)
        except Exception as exc:
            state_error = f"Couldn't save alert state changes; resurfaced alarms are shown as active: {exc}"
    active = _sort_items(active)
    parked = _sort_items(parked)
    ignored = _sort_items(ignored)
    notices = []
    for record in state.get("set_aside", []):
        age = aware_now.timestamp() - record["at"]
        if 0 <= age < 24 * 60 * 60:
            when = datetime.fromtimestamp(record["at"], timezone.utc).astimezone().strftime("%b %d, %I:%M %p")
            notices.append(f"Your saved Park/Ignore choices file was damaged on {when}; it was set aside as {record['file']} and a fresh one started.")
    return {
        "items": active, "count": len(active),
        "state": "degraded" if degraded else "ok", "sources": sources,
        "parked": parked,
        "ignored": ignored,
        "state_error": state_error,
        "state_notice": notices,
        "generated_at": time.time(),
    }


def get_alerts(kanban_db=None, now=None, cron_db=None, jobs_path=None,
               state_path=None):
    snapshot_started_at = time.time()
    collected = collect_alerts(kanban_db, cron_db, jobs_path)
    items, sources, degraded = collected
    try:
        with _state_transaction(state_path):
            return _get_alerts_transaction(now, state_path, collected, snapshot_started_at)
    except (OSError, LockTimeout):
        active = _sort_items(list(items))
        return {
            "items": active, "count": len(active),
            "state": "degraded" if degraded else "ok", "sources": sources,
            "parked": [], "ignored": [],
            "state_error": "Couldn't open your saved Park/Ignore choices — showing every alarm as active for now.",
            "state_notice": [],
            "generated_at": time.time(),
        }


def _set_alarm_state_transaction(key: str, action: str, remind=None, note=None, now=None,
                    state_path=None, items=None):
    """Park / un-park / ignore / un-ignore ONE alarm. Returns a result dict.

    Only the plugin's own state file is modified. An unknown alarm key is a
    refusal, never a silent park of nothing.
    """
    if action not in ("park", "unpark", "ignore", "unignore"):
        return {"ok": False, "error": "Unknown action."}
    key = str(key or "").strip()
    if not key or len(key) > 300:
        return {"ok": False, "error": "That alarm has no usable identity."}
    now_ts = _now_aware(now).timestamp()
    state, load_status, state_error = load_state(state_path)
    if load_status == "unreadable":
        return {"ok": False, "error": "Couldn't read your saved choices — nothing changed. Try again."}
    if action in ("park", "ignore"):
        if items is None:
            return {"ok": False, "error": "Couldn't read that alarm's source — nothing changed."}
        match = next((item for item in items if item.get("key") == key), None)
        if match is None:
            return {"ok": False, "error": "That alarm is no longer present, so there is nothing to save."}
    else:
        match = None
    if load_status == "damaged":
        path = _state_path(state_path)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        damaged_path = path.with_name(path.name + ".damaged-" + stamp)
        suffix = 1
        while damaged_path.exists():
            damaged_path = path.with_name(path.name + ".damaged-" + stamp + f"-{suffix}")
            suffix += 1
        os.replace(path, damaged_path)
        state = _empty_state()
        state["set_aside"] = [{"file": damaged_path.name, "at": time.time()}]
        load_status = "quarantined"
        state_error = "Your saved choices file was damaged; it was set aside and a fresh one started."
    if action in ("unpark", "unignore"):
        state["alarms"].pop(key, None)
        if not _writable(load_status):
            return {"ok": False, "error": "Couldn't save your choice — nothing changed. Try again."}
        save_state(state, state_path)
        with _PENDING_RESURFACED_LOCK:
            _PENDING_RESURFACED.discard(key)
        return {"ok": True, "state_error": state_error}
    if action == "ignore":
        state["alarms"][key] = {
            "status": "ignored", "at": now_ts,
            "fingerprint": match.get("fingerprint"),
            "saved_at": time.time(),
        }
    else:
        clean_note = _sanitize(note, 200) if note else None
        state["alarms"][key] = {
            "status": "parked", "at": now_ts,
            "until": _remind_until(remind, now_ts),
            "fingerprint": match.get("fingerprint"),
            "note": clean_note,
            "saved_at": time.time(),
        }
    if not _writable(load_status):
        return {"ok": False, "error": "Couldn't save your choice — nothing changed. Try again."}
    save_state(state, state_path)
    with _PENDING_RESURFACED_LOCK:
        _PENDING_RESURFACED.discard(key)
    return {"ok": True, "state_error": state_error}


def set_alarm_state(key: str, action: str, remind=None, note=None, now=None,
                    state_path=None, items=None):
    try:
        if action in ("park", "ignore") and items is None:
            items, _sources, _degraded = collect_alerts()
    except Exception:
        return {"ok": False, "error": "Couldn't read that alarm's source — nothing changed."}
    try:
        with _state_transaction(state_path):
            result = _set_alarm_state_transaction(key, action, remind, note, now,
                                                  state_path, items)
        return result
    except (OSError, LockTimeout):
        return {"ok": False, "error": "Couldn't save your choice — nothing changed. Try again."}


# ── backend routes ──────────────────────────────────────────────────────────
try:  # Backend routes only exist when FastAPI is present (gateway mount).
    from fastapi import APIRouter, HTTPException

    router = APIRouter()

    @router.get("/alerts")
    def alerts():
        return get_alerts()

    @router.get("/card/{task_id}")
    def card(task_id: str):
        try:
            detail = card_detail(task_id)
        except sqlite3.Error as exc:
            raise HTTPException(status_code=503, detail=f"Kanban board unreadable ({exc})")
        if detail is None:
            return {"found": False, "id": task_id}
        return {"found": True, "card": detail}

    @router.get("/incident/{job_id}")
    def incident_route(job_id: str):
        return incident_detail(job_id)

    def _body_field(body, name):
        return body.get(name) if isinstance(body, dict) else None

    @router.post("/state/park")
    def park_route(body: dict):
        result = set_alarm_state(
            str(_body_field(body, "key") or ""), "park",
            remind=_body_field(body, "remind"), note=_body_field(body, "note"))
        if not result.get("ok"):
            message = result.get("error") or "Could not save that choice."
            raise HTTPException(status_code=503 if message.startswith("Couldn't save your choice") else 400, detail=message)
        return result

    @router.post("/state/unpark")
    def unpark_route(body: dict):
        result = set_alarm_state(str(_body_field(body, "key") or ""), "unpark")
        if not result.get("ok"):
            message = result.get("error") or "Could not save that choice."
            raise HTTPException(status_code=503 if message.startswith("Couldn't save your choice") else 400, detail=message)
        return result

    @router.post("/state/ignore")
    def ignore_route(body: dict):
        result = set_alarm_state(str(_body_field(body, "key") or ""), "ignore")
        if not result.get("ok"):
            message = result.get("error") or "Could not save that choice."
            raise HTTPException(status_code=503 if message.startswith("Couldn't save your choice") else 400, detail=message)
        return result

    @router.post("/state/unignore")
    def unignore_route(body: dict):
        result = set_alarm_state(str(_body_field(body, "key") or ""), "unignore")
        if not result.get("ok"):
            message = result.get("error") or "Could not save that choice."
            raise HTTPException(status_code=503 if message.startswith("Couldn't save your choice") else 400, detail=message)
        return result
except ImportError:  # pragma: no cover - pure-aggregation tests run without FastAPI
    router = None
