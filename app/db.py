"""SQLite persistence layer.

Deliberately dependency-free (stdlib sqlite3). Connections are opened per call
which is cheap for local SQLite and keeps things safe under the webhook model
where requests may run on different threads / cold-started workers.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from .config import get_config

try:
    import libsql  # Cloud SQLite (Turso / libSQL). Optional: only imported so
    # production can persist without a disk. Local dev uses stdlib sqlite3.
except ImportError:  # pragma: no cover - absent in pure-local installs
    libsql = None

# Canonical status values. Anything not "Completed" counts as "ongoing".
STATUSES = ["Not Started", "In Progress", "Blocked", "On Hold", "Completed"]
ONGOING_STATUSES = [s for s in STATUSES if s != "Completed"]

# Accept loose user input and map it onto a canonical status.
STATUS_ALIASES = {
    "not started": "Not Started",
    "notstarted": "Not Started",
    "todo": "Not Started",
    "new": "Not Started",
    "in progress": "In Progress",
    "inprogress": "In Progress",
    "progress": "In Progress",
    "wip": "In Progress",
    "doing": "In Progress",
    "active": "In Progress",
    "blocked": "Blocked",
    "block": "Blocked",
    "stuck": "Blocked",
    "on hold": "On Hold",
    "onhold": "On Hold",
    "hold": "On Hold",
    "paused": "On Hold",
    "completed": "Completed",
    "complete": "Completed",
    "done": "Completed",
    "finished": "Completed",
}


def normalize_status(raw: str) -> Optional[str]:
    if not raw:
        return None
    return STATUS_ALIASES.get(raw.strip().lower())


def _now() -> int:
    return int(time.time())


# --------------------------------------------------------------------------
# Connection layer
#
# Two backends, one interface. Locally we use stdlib sqlite3 (a file). In
# production we use Turso / libSQL (cloud SQLite) so data survives restarts
# without a persistent disk. The SQL is identical for both; the only quirk is
# that libSQL returns plain tuples, so the adapters below re-expose rows as
# dicts to match sqlite3.Row (row["col"] and dict(row)) used across this module.
# --------------------------------------------------------------------------


class _DictCursor:
    """Wrap a libSQL cursor so fetches return dict rows keyed by column name."""

    def __init__(self, cur: Any) -> None:
        self._cur = cur

    @property
    def lastrowid(self) -> Any:
        return self._cur.lastrowid

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def _columns(self) -> list[str]:
        return [d[0] for d in (self._cur.description or [])]

    def fetchone(self) -> Optional[dict[str, Any]]:
        row = self._cur.fetchone()
        if row is None:
            return None
        return dict(zip(self._columns(), row))

    def fetchall(self) -> list[dict[str, Any]]:
        cols = self._columns()
        return [dict(zip(cols, row)) for row in self._cur.fetchall()]


class _LibsqlConn:
    """Minimal sqlite3-compatible facade over a libSQL connection."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: tuple = ()) -> _DictCursor:
        return _DictCursor(self._conn.execute(sql, params))

    def executescript(self, script: str) -> None:
        self._conn.executescript(script)

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def _connect() -> Iterator[Any]:
    cfg = get_config()
    if cfg.use_turso:
        if libsql is None:
            raise RuntimeError(
                "TURSO_DATABASE_URL is set but the 'libsql' package is not "
                "installed; add it to requirements.txt"
            )
        raw = libsql.connect(
            database=cfg.TURSO_DATABASE_URL,
            auth_token=cfg.TURSO_AUTH_TOKEN,
        )
        conn = _LibsqlConn(raw)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
        return

    # Local development / fallback: a plain SQLite file.
    path = cfg.DATABASE_PATH
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                name         TEXT    NOT NULL,
                description  TEXT    NOT NULL DEFAULT '',
                owner        TEXT    NOT NULL DEFAULT '',
                status       TEXT    NOT NULL DEFAULT 'Not Started',
                priority     TEXT    NOT NULL DEFAULT '',
                due_date     TEXT    NOT NULL DEFAULT '',
                created_by   INTEGER NOT NULL,
                created_by_name TEXT NOT NULL DEFAULT '',
                created_at   INTEGER NOT NULL,
                updated_at   INTEGER NOT NULL,
                completed_at INTEGER
            );

            CREATE TABLE IF NOT EXISTS status_history (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                old_status  TEXT,
                new_status  TEXT    NOT NULL,
                note        TEXT    NOT NULL DEFAULT '',
                changed_by  INTEGER NOT NULL,
                changed_by_name TEXT NOT NULL DEFAULT '',
                changed_at  INTEGER NOT NULL
            );

            -- Per-user conversation state for multi-step flows (DM only).
            CREATE TABLE IF NOT EXISTS user_state (
                chat_id    INTEGER NOT NULL,
                user_id    INTEGER NOT NULL,
                flow       TEXT    NOT NULL,
                step       TEXT    NOT NULL,
                data       TEXT    NOT NULL DEFAULT '{}',
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);
            """
        )


# --------------------------------------------------------------------------
# Projects
# --------------------------------------------------------------------------

def create_project(
    *,
    name: str,
    description: str,
    owner: str,
    priority: str,
    due_date: str,
    created_by: int,
    created_by_name: str,
) -> int:
    ts = _now()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO projects
                (name, description, owner, status, priority, due_date,
                 created_by, created_by_name, created_at, updated_at)
            VALUES (?, ?, ?, 'Not Started', ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                description,
                owner,
                priority,
                due_date,
                created_by,
                created_by_name,
                ts,
                ts,
            ),
        )
        project_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO status_history
                (project_id, old_status, new_status, note, changed_by,
                 changed_by_name, changed_at)
            VALUES (?, NULL, 'Not Started', 'created', ?, ?, ?)
            """,
            (project_id, created_by, created_by_name, ts),
        )
    return project_id


def get_project(project_id: int) -> Optional[dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT p.*, {_LATEST_NOTE_SUBQUERY} FROM projects p WHERE p.id = ?",
            (project_id,),
        ).fetchone()
    return dict(row) if row else None


# Most recent *update* note for a project: the newest status_history entry that
# came from a status change (old_status IS NOT NULL, so the 'created' placeholder
# is excluded) and actually carried a note. NULL when the project has none yet.
_LATEST_NOTE_SUBQUERY = """
    (SELECT sh.note
       FROM status_history sh
      WHERE sh.project_id = p.id
        AND sh.old_status IS NOT NULL
        AND sh.note != ''
      ORDER BY sh.changed_at DESC, sh.id DESC
      LIMIT 1) AS latest_note
"""


def list_projects(include_completed: bool = False) -> list[dict[str, Any]]:
    with _connect() as conn:
        if include_completed:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY status, id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM projects WHERE status != 'Completed' "
                "ORDER BY status, id"
            ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# User-facing project numbers (positions)
#
# The number shown to users is a *position*: the 1-based rank of an ongoing
# project ordered by id ascending. Numbers are contiguous (1, 2, 3…) and shift
# up when an earlier project is completed. All three helpers below share the
# same ordering, so a number shown in a view resolves to the same project when
# typed into a command.
# --------------------------------------------------------------------------

def ongoing_ordered() -> list[dict[str, Any]]:
    """Ongoing projects in position order (by id ascending). Each row's 1-based
    index is its user-facing number."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM projects WHERE status != 'Completed' ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def resolve_position(position: Optional[int]) -> Optional[int]:
    """Map a 1-based user-facing number to a real project id (ongoing only).
    Returns None if the number is out of range."""
    if not position or position < 1:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT id FROM projects WHERE status != 'Completed' "
            "ORDER BY id LIMIT 1 OFFSET ?",
            (position - 1,),
        ).fetchone()
    return int(row["id"]) if row else None


def position_of(project_id: int) -> Optional[int]:
    """User-facing number of an ongoing project, or None if it isn't ongoing."""
    with _connect() as conn:
        ongoing = conn.execute(
            "SELECT 1 FROM projects WHERE id = ? AND status != 'Completed'",
            (project_id,),
        ).fetchone()
        if not ongoing:
            return None
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM projects "
            "WHERE status != 'Completed' AND id <= ?",
            (project_id,),
        ).fetchone()
    return int(row["n"])


def update_status(
    *,
    project_id: int,
    new_status: str,
    note: str,
    changed_by: int,
    changed_by_name: str,
) -> Optional[dict[str, Any]]:
    """Apply a status change. Returns the updated project row, or None if the
    project does not exist."""
    ts = _now()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if row is None:
            return None
        old_status = row["status"]
        completed_at = ts if new_status == "Completed" else row["completed_at"]
        if new_status != "Completed":
            completed_at = None
        conn.execute(
            "UPDATE projects SET status = ?, updated_at = ?, completed_at = ? "
            "WHERE id = ?",
            (new_status, ts, completed_at, project_id),
        )
        conn.execute(
            """
            INSERT INTO status_history
                (project_id, old_status, new_status, note, changed_by,
                 changed_by_name, changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (project_id, old_status, new_status, note, changed_by,
             changed_by_name, ts),
        )
        updated = conn.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
    return dict(updated)


def edit_field(project_id: int, field: str, value: str) -> bool:
    if field not in {"name", "description", "owner", "priority", "due_date"}:
        raise ValueError(f"field not editable: {field}")
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE projects SET {field} = ?, updated_at = ? WHERE id = ?",
            (value, _now(), project_id),
        )
        return cur.rowcount > 0


# --------------------------------------------------------------------------
# Conversation state
# --------------------------------------------------------------------------

def get_state(chat_id: int, user_id: int) -> Optional[dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM user_state WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ).fetchone()
    if not row:
        return None
    state = dict(row)
    state["data"] = json.loads(state["data"] or "{}")
    return state


def set_state(
    chat_id: int, user_id: int, flow: str, step: str, data: dict[str, Any]
) -> None:
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO user_state (chat_id, user_id, flow, step, data, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                flow = excluded.flow,
                step = excluded.step,
                data = excluded.data,
                updated_at = excluded.updated_at
            """,
            (chat_id, user_id, flow, step, json.dumps(data), _now()),
        )


def clear_state(chat_id: int, user_id: int) -> None:
    with _connect() as conn:
        conn.execute(
            "DELETE FROM user_state WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
