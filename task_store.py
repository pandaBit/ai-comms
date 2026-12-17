#!/usr/bin/env python3
"""SQLite-backed task state for Agent Team Hub.

This module is deliberately independent of the legacy signal/inbox pipeline.  All
public functions accept the ai-comms config dict first and return plain dicts.
Times are UTC ISO-8601 strings; writes use BEGIN IMMEDIATE and conditional UPDATE
so two schedulers cannot claim or approve the same task.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import api_usage_store as usage_store

ROOT_DIR = usage_store.ROOT_DIR
DEFAULT_TASK_DB_PATH = ROOT_DIR / "data" / "task_state.db"
TASK_STATUSES = (
    "pending", "queued", "running", "waiting_approval", "retry_wait",
    "paused", "succeeded", "failed", "cancelled",
)

_TASK_COLUMNS = {
    "title": "TEXT NOT NULL DEFAULT ''",
    "description": "TEXT NOT NULL DEFAULT ''",
    "role": "TEXT NOT NULL DEFAULT ''",
    "assignee": "TEXT NOT NULL DEFAULT ''",
    "priority": "INTEGER NOT NULL DEFAULT 0",
    "status": "TEXT NOT NULL DEFAULT 'pending'",
    "require_approval": "INTEGER NOT NULL DEFAULT 0",
    "max_attempts": "INTEGER NOT NULL DEFAULT 1",
    "attempt": "INTEGER NOT NULL DEFAULT 0",
    "payload_json": "TEXT NOT NULL DEFAULT '{}'",
    "result": "TEXT",
    "error": "TEXT",
    "lease_owner": "TEXT",
    "lease_until": "TEXT",
    "next_run_at": "TEXT",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "updated_at": "TEXT NOT NULL DEFAULT ''",
}
_TABLE_COLUMNS = {
    "tasks": _TASK_COLUMNS,
    "task_dependencies": {
        "task_id": "TEXT NOT NULL DEFAULT ''",
        "depends_on_task_id": "TEXT NOT NULL DEFAULT ''",
        "created_at": "TEXT NOT NULL DEFAULT ''",
    },
    "approvals": {
        "task_id": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'pending'",
        "note": "TEXT NOT NULL DEFAULT ''",
        "created_at": "TEXT NOT NULL DEFAULT ''",
        "decided_at": "TEXT",
    },
    "task_events": {
        "task_id": "TEXT NOT NULL DEFAULT ''",
        "event_type": "TEXT NOT NULL DEFAULT ''",
        "from_status": "TEXT",
        "to_status": "TEXT",
        "detail_json": "TEXT NOT NULL DEFAULT '{}'",
        "created_at": "TEXT NOT NULL DEFAULT ''",
    },
    "artifacts": {
        "task_id": "TEXT NOT NULL DEFAULT ''",
        "path": "TEXT NOT NULL DEFAULT ''",
        "kind": "TEXT NOT NULL DEFAULT 'result'",
        "created_at": "TEXT NOT NULL DEFAULT ''",
    },
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','queued','running','waiting_approval',
                         'retry_wait','paused','succeeded','failed','cancelled')),
    require_approval INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 1,
    attempt INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    result TEXT,
    error TEXT,
    lease_owner TEXT,
    lease_until TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id TEXT NOT NULL REFERENCES tasks(id),
    depends_on_task_id TEXT NOT NULL REFERENCES tasks(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY(task_id, depends_on_task_id)
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','approved','rejected')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    event_type TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    path TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'result',
    created_at TEXT NOT NULL
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def get_task_db_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    raw = ((cfg or {}).get("paths") or {}).get("task_db")
    return usage_store.resolve_root_path(raw, DEFAULT_TASK_DB_PATH)


@contextmanager
def _connect(cfg: Optional[Dict[str, Any]], *, readonly: bool = False,
             db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    path = Path(db_path) if db_path is not None else get_task_db_path(cfg)
    if readonly:
        # Do not create a database or run migrations while previewing a tick.
        if not path.exists():
            yield None
            return
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=15)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(_SCHEMA)
            _migrate_old_schema(conn)
            conn.commit()
        yield conn
    finally:
        conn.close()


def _migrate_old_schema(conn: sqlite3.Connection) -> None:
    for table, columns in _TABLE_COLUMNS.items():
        existing = {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}
        for name, declaration in columns.items():
            if name not in existing:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, declaration))
    indexes = (
        "CREATE INDEX IF NOT EXISTS idx_tasks_status_priority ON tasks(status, priority DESC, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_lease ON tasks(status, lease_until)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_next_run ON tasks(status, next_run_at)",
        "CREATE INDEX IF NOT EXISTS idx_deps_dependency ON task_dependencies(depends_on_task_id)",
        "CREATE INDEX IF NOT EXISTS idx_approvals_task ON approvals(task_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id, id)",
    )
    for statement in indexes:
        conn.execute(statement)


def _task_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    task = dict(row)
    task["require_approval"] = bool(task["require_approval"])
    try:
        task["payload"] = json.loads(task.pop("payload_json") or "{}")
    except (TypeError, ValueError):
        task["payload"] = {}
    return task


def _read_task(conn: sqlite3.Connection, task_id: str) -> Optional[Dict[str, Any]]:
    return _task_dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())


def _event(conn: sqlite3.Connection, task_id: str, event_type: str,
           from_status: Optional[str] = None, to_status: Optional[str] = None,
           detail: Optional[Dict[str, Any]] = None) -> None:
    conn.execute(
        "INSERT INTO task_events(task_id,event_type,from_status,to_status,detail_json,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (task_id, event_type, from_status, to_status,
         json.dumps(detail or {}, ensure_ascii=False), _utc_now()),
    )


def _transition(conn: sqlite3.Connection, task_id: str, expected: str, new: str,
                *, owner: Optional[str] = None, **fields: Any) -> Optional[Dict[str, Any]]:
    assignments = ["status=?", "updated_at=?"]
    values: List[Any] = [new, _utc_now()]
    for key, value in fields.items():
        if key not in _TASK_COLUMNS:
            raise KeyError(key)
        assignments.append("%s=?" % key)
        values.append(value)
    where = "id=? AND status=?"
    values.extend([task_id, expected])
    if owner is not None:
        where += " AND lease_owner=?"
        values.append(owner)
    cur = conn.execute(
        "UPDATE tasks SET %s WHERE %s" % (", ".join(assignments), where), values,
    )
    if cur.rowcount != 1:
        return None
    _event(conn, task_id, "status_changed", expected, new)
    return {"id": task_id, "status": new}


def _validate_id(task_id: str) -> str:
    value = str(task_id or "").strip()
    if not value or value in (".", "..") or any(c in value for c in ("/", "\\", "\x00")):
        raise ValueError("task_id must be a non-empty path-safe identifier")
    return value


def create_task(cfg: Dict[str, Any], title: str, description: str = "", *,
                role: str = "", assignee: str = "", priority: int = 0,
                require_approval: bool = False, max_attempts: int = 1,
                payload: Optional[Dict[str, Any]] = None,
                dependencies: Optional[List[str]] = None,
                task_id: Optional[str] = None) -> Dict[str, Any]:
    task_id = _validate_id(task_id or ("task_" + uuid.uuid4().hex))
    if int(max_attempts) < 1:
        raise ValueError("max_attempts must be at least 1")
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO tasks(id,title,description,role,assignee,priority,status,"
                "require_approval,max_attempts,payload_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'pending',?,?,?,?,?)",
                (task_id, str(title), str(description), str(role), str(assignee),
                 int(priority), int(bool(require_approval)), int(max_attempts),
                 json.dumps(payload or {}, ensure_ascii=False), now, now),
            )
            for dependency in dependencies or []:
                dep_id = _validate_id(dependency)
                if conn.execute("SELECT 1 FROM tasks WHERE id=?", (dep_id,)).fetchone() is None:
                    raise ValueError("dependency does not exist: %s" % dep_id)
                conn.execute(
                    "INSERT INTO task_dependencies(task_id,depends_on_task_id,created_at) VALUES(?,?,?)",
                    (task_id, dep_id, now),
                )
            _event(conn, task_id, "created", None, "pending", {"dependencies": list(dependencies or [])})
        return get_task(cfg, task_id)


def get_task(cfg: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            return None
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        task = _task_dict(row)
        if task:
            task["dependencies"] = [r[0] for r in conn.execute(
                "SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? ORDER BY depends_on_task_id",
                (task_id,),
            )]
            task["dependents"] = [r[0] for r in conn.execute(
                "SELECT task_id FROM task_dependencies WHERE depends_on_task_id=? ORDER BY task_id",
                (task_id,),
            )]
        return task


def list_tasks(cfg: Dict[str, Any], status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    if status is not None and status not in TASK_STATUSES:
        raise ValueError("invalid task status: %s" % status)
    sql = "SELECT * FROM tasks"
    args: List[Any] = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY priority DESC, created_at, id LIMIT ?"
    args.append(max(1, int(limit)))
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            return []
        tasks = [_task_dict(row) for row in conn.execute(sql, args)]
        if tasks:
            ids = [t["id"] for t in tasks]
            placeholders = ",".join("?" for _ in ids)
            deps_map: Dict[str, List[str]] = {tid: [] for tid in ids}
            children_map: Dict[str, List[str]] = {tid: [] for tid in ids}
            for r in conn.execute(
                f"SELECT task_id, depends_on_task_id FROM task_dependencies "
                f"WHERE task_id IN ({placeholders}) ORDER BY depends_on_task_id",
                ids,
            ):
                deps_map[r[0]].append(r[1])
            for r in conn.execute(
                f"SELECT depends_on_task_id, task_id FROM task_dependencies "
                f"WHERE depends_on_task_id IN ({placeholders}) ORDER BY task_id",
                ids,
            ):
                children_map[r[0]].append(r[1])
            for t in tasks:
                t["dependencies"] = deps_map[t["id"]]
                t["dependents"] = children_map[t["id"]]
        return tasks


def list_events(cfg: Dict[str, Any], task_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM task_events"
    args: List[Any] = []
    if task_id:
        sql += " WHERE task_id=?"
        args.append(task_id)
    sql += " ORDER BY id LIMIT ?"
    args.append(max(1, int(limit)))
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            return []
        rows = []
        for row in conn.execute(sql, args):
            item = dict(row)
            item["detail"] = json.loads(item.pop("detail_json") or "{}")
            rows.append(item)
        return rows


def list_artifacts(cfg: Dict[str, Any], task_id: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM artifacts"
    args: List[Any] = []
    if task_id:
        sql += " WHERE task_id=?"
        args.append(task_id)
    sql += " ORDER BY id"
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            return []
        return [dict(row) for row in conn.execute(sql, args)]


def record_artifact(cfg: Dict[str, Any], task_id: str, path: str, kind: str = "result") -> Dict[str, Any]:
    artifact_id = "artifact_" + uuid.uuid4().hex
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute(
                "INSERT INTO artifacts(id,task_id,path,kind,created_at) VALUES(?,?,?,?,?)",
                (artifact_id, task_id, str(path), str(kind), now),
            )
            _event(conn, task_id, "artifact_recorded", detail={"path": str(path), "kind": kind})
        return {"id": artifact_id, "task_id": task_id, "path": str(path), "kind": kind, "created_at": now}


def create_approval(cfg: Dict[str, Any], task_id: str, note: str = "") -> Dict[str, Any]:
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise ValueError("task does not exist: %s" % task_id)
            pending = conn.execute(
                "SELECT * FROM approvals WHERE task_id=? AND status='pending' ORDER BY created_at LIMIT 1",
                (task_id,),
            ).fetchone()
            if pending:
                return dict(pending)
            approval_id = "approval_" + uuid.uuid4().hex
            conn.execute(
                "INSERT INTO approvals(id,task_id,status,note,created_at) VALUES(?,?,'pending',?,?)",
                (approval_id, task_id, str(note), now),
            )
            _event(conn, task_id, "approval_requested", detail={"approval_id": approval_id})
            return dict(conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone())


def list_approvals(cfg: Dict[str, Any], task_id: Optional[str] = None,
                   status: str = "pending") -> List[Dict[str, Any]]:
    if status not in ("pending", "approved", "rejected", "all"):
        raise ValueError("invalid approval status")
    sql = "SELECT * FROM approvals"
    args: List[Any] = []
    clauses = []
    if task_id:
        clauses.append("task_id=?")
        args.append(task_id)
    if status != "all":
        clauses.append("status=?")
        args.append(status)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at, id"
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            return []
        return [dict(row) for row in conn.execute(sql, args)]


def decide_approval(cfg: Dict[str, Any], approval_id: str, decision: str,
                    note: str = "") -> Optional[Dict[str, Any]]:
    decision = str(decision).lower()
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be approved or rejected")
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            approval = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
            if approval is None or approval["status"] != "pending":
                return None
            now = _utc_now()
            conn.execute(
                "UPDATE approvals SET status=?,note=?,decided_at=? WHERE id=? AND status='pending'",
                (decision, str(note), now, approval_id),
            )
            task = conn.execute("SELECT status FROM tasks WHERE id=?", (approval["task_id"],)).fetchone()
            if task and task["status"] == "waiting_approval":
                target = "queued" if decision == "approved" else "failed"
                _transition(conn, approval["task_id"], "waiting_approval", target,
                            lease_owner=None, error=None if decision == "approved" else str(note or "approval rejected"))
            _event(conn, approval["task_id"], "approval_decided",
                   detail={"approval_id": approval_id, "decision": decision})
            return dict(conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone())


def _request_approval(conn: sqlite3.Connection, task_id: str, owner: Optional[str],
                      lease_until: Optional[str], note: str = "") -> Dict[str, Any]:
    approved = conn.execute(
        "SELECT 1 FROM approvals WHERE task_id=? AND status='approved' LIMIT 1", (task_id,)
    ).fetchone()
    if approved:
        return {"id": task_id, "status": "running"}
    pending = conn.execute(
        "SELECT * FROM approvals WHERE task_id=? AND status='pending' ORDER BY created_at LIMIT 1",
        (task_id,),
    ).fetchone()
    if pending is None:
        approval_id = "approval_" + uuid.uuid4().hex
        now = _utc_now()
        conn.execute(
            "INSERT INTO approvals(id,task_id,status,note,created_at) VALUES(?,?,'pending',?,?)",
            (approval_id, task_id, note, now),
        )
        _event(conn, task_id, "approval_requested", detail={"approval_id": approval_id})
    else:
        approval_id = pending["id"]
    changed = _transition(conn, task_id, "running", "waiting_approval", owner=owner,
                          lease_owner=None, lease_until=None)
    return changed or {"id": task_id, "status": "unchanged"}


def request_approval(cfg: Dict[str, Any], task_id: str, *, owner: Optional[str] = None,
                     note: str = "") -> Dict[str, Any]:
    """Atomically move a claimed running task to waiting_approval."""
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT status,lease_until FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise ValueError("task does not exist: %s" % task_id)
            return _request_approval(conn, task_id, owner, row["lease_until"], note)


def pause_task(cfg: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                return None
            if task["status"] not in ("succeeded", "failed", "cancelled", "paused"):
                _transition(conn, task_id, task["status"], "paused",
                            lease_owner=None, lease_until=None)
    return get_task(cfg, task_id)


def resume_task(cfg: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _transition(conn, task_id, "paused", "queued",
                        lease_owner=None, lease_until=None, next_run_at=None)
    return get_task(cfg, task_id)


def cancel_task(cfg: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            if row["status"] not in ("succeeded", "cancelled"):
                _transition(conn, task_id, row["status"], "cancelled",
                            lease_owner=None, lease_until=None, next_run_at=None)
                conn.execute(
                    "UPDATE approvals SET status='rejected', decided_at=?, "
                    "note=CASE WHEN note='' THEN 'task cancelled' ELSE note END "
                    "WHERE task_id=? AND status='pending'",
                    (_utc_now(), task_id),
                )
    return get_task(cfg, task_id)


def retry_task(cfg: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            if row["status"] in ("failed", "cancelled"):
                deps = conn.execute(
                    "SELECT d.depends_on_task_id, t.status FROM task_dependencies d "
                    "JOIN tasks t ON t.id=d.depends_on_task_id WHERE d.task_id=?",
                    (task_id,),
                ).fetchall()
                bad_deps = [d["depends_on_task_id"] for d in deps if d["status"] in ("failed", "cancelled")]
                if bad_deps:
                    raise ValueError("前置依赖尚未成功，请先重跑前置任务: %s" % ", ".join(bad_deps))
                target_status = "queued" if all(d["status"] == "succeeded" for d in deps) else "pending"
                new_max = max(int(row["max_attempts"]), int(row["attempt"]) + 1)
                now = _utc_now()
                cur = conn.execute(
                    "UPDATE tasks SET status=?, error=NULL, lease_owner=NULL, lease_until=NULL, "
                    "next_run_at=NULL, max_attempts=?, updated_at=? WHERE id=? AND status IN ('failed','cancelled')",
                    (target_status, new_max, now, task_id),
                )
                if cur.rowcount == 1:
                    _event(conn, task_id, "retried", row["status"], target_status, {"max_attempts": new_max})
    return get_task(cfg, task_id)


def claim_ready_task(cfg: Dict[str, Any], owner: str, lease_seconds: int = 300,
                     consume_attempt: bool = True, check_approval: bool = False) -> Optional[Dict[str, Any]]:
    if not owner:
        raise ValueError("owner is required")
    if int(lease_seconds) < 1:
        raise ValueError("lease_seconds must be positive")
    now = _utc_now()
    until = (datetime.now(timezone.utc) + timedelta(seconds=int(lease_seconds))).isoformat(timespec="microseconds")
    needs_approval = False
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM tasks WHERE status='queued' AND (next_run_at IS NULL OR next_run_at<=?) "
                "ORDER BY priority DESC, created_at, id LIMIT 1", (now,),
            ).fetchone()
            if row is None:
                return None
            if check_approval:
                approved = conn.execute(
                    "SELECT 1 FROM approvals WHERE task_id=? AND status='approved' LIMIT 1",
                    (row["id"],),
                ).fetchone()
                needs_approval = bool(row["require_approval"]) and approved is None
                effective_consume = not needs_approval
            else:
                effective_consume = consume_attempt
            attempt = int(row["attempt"]) + (1 if effective_consume else 0)
            cur = conn.execute(
                "UPDATE tasks SET status='running',lease_owner=?,lease_until=?,attempt=?,updated_at=? "
                "WHERE id=? AND status='queued'",
                (str(owner), until, attempt, now, row["id"]),
            )
            if cur.rowcount != 1:
                return None
            _event(conn, row["id"], "claimed", "queued", "running", {"owner": str(owner)})
    claimed = get_task(cfg, row["id"])
    if claimed is not None and check_approval:
        claimed["_needs_approval"] = needs_approval
    return claimed


def complete_task(cfg: Dict[str, Any], task_id: str, result: Any = None, *,
                  owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False)
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _transition(conn, task_id, "running", "succeeded", owner=owner,
                        result=result, error=None, lease_owner=None, lease_until=None,
                        next_run_at=None)
            return _read_task(conn, task_id)


def fail_task(cfg: Dict[str, Any], task_id: str, error: str, *,
              owner: Optional[str] = None, retry_delay_seconds: int = 0) -> Optional[Dict[str, Any]]:
    delay = max(0, int(retry_delay_seconds))
    next_run = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="microseconds")
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None or row["status"] != "running" or (owner is not None and row["lease_owner"] != owner):
                return _read_task(conn, task_id)
            exhausted = int(row["attempt"]) >= int(row["max_attempts"])
            _transition(
                conn, task_id, "running", "failed" if exhausted else "retry_wait", owner=owner,
                error=str(error), lease_owner=None, lease_until=None,
                next_run_at=None if exhausted else next_run,
            )
            return _read_task(conn, task_id)


def recover_expired_leases(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    recovered = []
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status='running' AND (lease_until IS NULL OR lease_until<=?)",
                (now,),
            ).fetchall()
            for row in rows:
                exhausted = int(row["attempt"]) >= int(row["max_attempts"])
                changed = _transition(
                    conn, row["id"], "running", "failed" if exhausted else "retry_wait",
                    owner=row["lease_owner"], error="lease expired",
                    lease_owner=None, lease_until=None, next_run_at=None if exhausted else now,
                )
                if changed:
                    recovered.append(changed)
    return recovered


def promote_ready_tasks(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Queue dependency-satisfied pending tasks, cascade-fail blocked ones, and queue due retries."""
    promoted = []
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            while True:
                cascaded_any = False
                rows = conn.execute("SELECT * FROM tasks WHERE status='pending' ORDER BY id").fetchall()
                for row in rows:
                    deps = conn.execute(
                        "SELECT d.depends_on_task_id, t.status FROM task_dependencies d "
                        "JOIN tasks t ON t.id=d.depends_on_task_id WHERE d.task_id=?", (row["id"],),
                    ).fetchall()
                    payload = json.loads(row["payload_json"] or "{}") if row["payload_json"] else {}
                    policy = str(payload.get("on_dependency_failure") or "fail").strip().lower()
                    failed_deps = [d["depends_on_task_id"] for d in deps if d["status"] in ("failed", "cancelled")]
                    if failed_deps and policy != "ignore":
                        err = "前置依赖任务失败或已取消: %s" % ", ".join(failed_deps)
                        changed = _transition(
                            conn, row["id"], "pending", "failed",
                            error=err, lease_owner=None, lease_until=None, next_run_at=None,
                        )
                        if changed:
                            _event(conn, row["id"], "dependency_failed", "pending", "failed", {"failed_deps": failed_deps})
                            cascaded_any = True
                if not cascaded_any:
                    break
            rows = conn.execute("SELECT * FROM tasks WHERE status='pending' ORDER BY id").fetchall()
            for row in rows:
                deps = conn.execute(
                    "SELECT t.status FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_task_id "
                    "WHERE d.task_id=?", (row["id"],),
                ).fetchall()
                payload = json.loads(row["payload_json"] or "{}") if row["payload_json"] else {}
                policy = str(payload.get("on_dependency_failure") or "fail").strip().lower()
                ready_statuses = ("succeeded", "failed", "cancelled") if policy == "ignore" else ("succeeded",)
                if all(dep["status"] in ready_statuses for dep in deps):
                    changed = _transition(conn, row["id"], "pending", "queued", next_run_at=None)
                    if changed:
                        promoted.append(changed)
            retries = conn.execute(
                "SELECT id FROM tasks WHERE status='retry_wait' AND (next_run_at IS NULL OR next_run_at<=?) ORDER BY id",
                (now,),
            ).fetchall()
            for row in retries:
                changed = _transition(conn, row["id"], "retry_wait", "queued", next_run_at=None)
                if changed:
                    promoted.append(changed)
    return promoted


def task_summary(cfg: Dict[str, Any]) -> Dict[str, Any]:
    with _connect(cfg, readonly=True) as conn:
        if conn is None:
            counts = {status: 0 for status in TASK_STATUSES}
            return {"total": 0, "by_status": counts, "pending_approvals": 0}
        counts = {status: 0 for status in TASK_STATUSES}
        for row in conn.execute("SELECT status,COUNT(*) FROM tasks GROUP BY status"):
            counts[row["status"]] = row["COUNT(*)"]
        pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE status='pending'").fetchone()[0]
        return {"total": sum(counts.values()), "by_status": counts, "pending_approvals": pending}


def cleanup_tasks(cfg: Dict[str, Any], *, older_than_days: int = 0) -> int:
    """Delete terminal tasks (succeeded/failed/cancelled) not referenced by active tasks."""
    days = max(0, int(older_than_days))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds") if days > 0 else None
    with _connect(cfg) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            sql = (
                "SELECT id FROM tasks WHERE status IN ('succeeded', 'failed', 'cancelled') "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM task_dependencies d JOIN tasks child ON child.id=d.task_id "
                "  WHERE d.depends_on_task_id=tasks.id AND child.status NOT IN ('succeeded','failed','cancelled')"
                ")"
            )
            params: Tuple[Any, ...] = ()
            if cutoff is not None:
                sql += " AND updated_at<=?"
                params = (cutoff,)
            rows = conn.execute(sql, params).fetchall()
            ids = [r["id"] for r in rows]
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM task_dependencies WHERE task_id IN ({placeholders}) OR depends_on_task_id IN ({placeholders})", ids + ids)
            conn.execute(f"DELETE FROM task_events WHERE task_id IN ({placeholders})", ids)
            conn.execute(f"DELETE FROM artifacts WHERE task_id IN ({placeholders})", ids)
            conn.execute(f"DELETE FROM approvals WHERE task_id IN ({placeholders})", ids)
            cur = conn.execute(f"DELETE FROM tasks WHERE id IN ({placeholders})", ids)
            return int(cur.rowcount or 0)
