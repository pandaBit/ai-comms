#!/usr/bin/env python3
"""
ai-comms v2.4 本地控制面 HTTP 服务（127.0.0.1:8722）
统一接管：纯 API 额度/密钥/预设/7日趋势 + OpenAI 兼容本地计费代理 + OpenCode Harness +
接力状态 + Bark/iMessage 消息通知与双向记录。全相对路径，支持目录任意迁移。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

ROOT_DIR = Path(__file__).resolve().parent
NOTIFY_DIR = ROOT_DIR / "notify"
NOTIFY_CFG_PATH = NOTIFY_DIR / "config.json"
NOTIFY_DB_PATH = NOTIFY_DIR / "data" / "notify.db"

sys.path.insert(0, str(ROOT_DIR))
import api_usage_store as store  # noqa: E402
import opencode_bridge  # noqa: E402
import log_util  # noqa: E402
import task_scheduler  # noqa: E402
import task_store  # noqa: E402
import imessage_steward  # noqa: E402
import x_monitor  # noqa: E402
import bili_media  # noqa: E402
import urllib.error

logger = log_util.get_logger("api")
_SCHEDULE_MANAGER: Optional[task_scheduler.TaskScheduleManager] = None


_CONFIG_LOCK = threading.RLock()
_NOTIFY_CONFIG_LOCK = threading.RLock()

DEFAULT_ROUTING: Dict[str, Any] = {
    "info_channel": "record",
    "warn_channel": "bark",
    "urgent_channel": "bark+imessage",
    "quiet_enabled": True,
    "quiet_start": "23:00",
    "quiet_end": "08:00",
    "merge_window_min": 5,
    "daily_cap": 40,
}


def _active_relay_dir() -> Path:
    legacy = ROOT_DIR / "relay"
    root_sig = ROOT_DIR / "signal" / "trigger.json"
    legacy_sig = legacy / "signal" / "trigger.json"
    if not root_sig.exists() and legacy_sig.exists():
        return legacy
    return ROOT_DIR


def _poke_relay_wake() -> None:
    """Notify the existing launchd WatchPaths watcher without starting a worker."""
    tmp_path = None
    try:
        signal_dir = _active_relay_dir() / "signal"
        signal_dir.mkdir(parents=True, exist_ok=True)
        wake_path = signal_dir / ".wake"
        tmp_path = wake_path.with_name(
            f".wake.{os.getpid()}.{time.time_ns()}.tmp"
        )
        tmp_path.write_text(store.now_iso() + "\n", encoding="utf-8")
        os.replace(tmp_path, wake_path)
    except Exception:
        logger.exception("写入接力唤醒信号失败")


def _query_limit(query: Dict[str, List[str]], default: int = 100) -> int:
    values = query.get("limit")
    if not values:
        return default
    try:
        return max(1, int(values[0]))
    except (TypeError, ValueError) as e:
        raise ValueError("limit 必须是正整数") from e


def _task_error(exc: Exception) -> Tuple[int, Dict[str, Any]]:
    if isinstance(exc, (TypeError, ValueError)):
        return 400, {"ok": False, "error": str(exc)}
    logger.exception("任务 API 处理失败")
    return 500, {"ok": False, "error": "任务 API 内部错误"}


def _dispatch_task_get(handler: "ApiHandler", path: str, query: Dict[str, List[str]]) -> None:
    self = handler
    try:
        cfg = store.load_config()
        if path == "/api/tasks":
            status_values = query.get("status")
            status = status_values[0] if status_values else None
            tasks = task_store.list_tasks(cfg, status=status or None,
                                          limit=_query_limit(query))
            return self._send_json(200, {"ok": True, "tasks": tasks})
        if path == "/api/tasks/summary":
            return self._send_json(200, {"ok": True, "summary": task_store.task_summary(cfg)})

        match = re.fullmatch(r"/api/tasks/([^/]+)(?:/(events|artifacts))?", path)
        if match:
            task_id = unquote(match.group(1))
            action = match.group(2)
            if action is None:
                task = task_store.get_task(cfg, task_id)
                if task is None:
                    return self._send_json(404, {"ok": False, "error": "task not found"})
                return self._send_json(200, {"ok": True, "task": task})
            if not task_store.get_task(cfg, task_id):
                return self._send_json(404, {"ok": False, "error": "task not found"})
            if action == "events":
                events = task_store.list_events(cfg, task_id, limit=_query_limit(query))
                return self._send_json(200, {"ok": True, "events": events})
            artifacts = task_store.list_artifacts(cfg, task_id)
            return self._send_json(200, {"ok": True, "artifacts": artifacts})

        if path == "/api/approvals":
            status_values = query.get("status")
            task_values = query.get("task_id")
            approvals = task_store.list_approvals(
                cfg,
                task_id=(task_values[0] if task_values else None),
                status=(status_values[0] if status_values else "pending"),
            )
            return self._send_json(200, {"ok": True, "approvals": approvals})
        if path == "/api/schedules":
            schedules = task_scheduler.list_schedules(cfg)
            return self._send_json(200, {
                "ok": True,
                "available": task_scheduler.APSCHEDULER_AVAILABLE,
                "schedules": schedules,
            })
        return self._send_json(404, {"ok": False, "error": "not found"})
    except Exception as e:
        code, response = _task_error(e)
        return self._send_json(code, response)


def _dispatch_task_post(handler: "ApiHandler", path: str, data: Dict[str, Any]) -> None:
    self = handler
    try:
        cfg = store.load_config()
        if path == "/api/tasks/create":
            title = str(data.get("title") or "").strip()
            if not title:
                raise ValueError("title 不能为空")
            priority = int(data.get("priority", 0))
            max_attempts = int(data.get("max_attempts", 1))
            if max_attempts < 1:
                raise ValueError("max_attempts 必须是正整数")
            dependencies = data.get("dependencies", [])
            if dependencies is None:
                dependencies = []
            payload = data.get("payload", {})
            if payload is None:
                payload = {}
            if not isinstance(dependencies, list) or not all(
                    isinstance(item, str) for item in dependencies):
                raise ValueError("dependencies 必须是任务 ID 数组")
            if not isinstance(payload, dict):
                raise ValueError("payload 必须是 JSON 对象")
            task = task_store.create_task(
                cfg, title, str(data.get("description") or ""),
                role=str(data.get("role") or ""),
                assignee=str(data.get("assignee") or ""),
                priority=priority, require_approval=bool(data.get("require_approval", False)),
                max_attempts=max_attempts, dependencies=dependencies, payload=payload,
            )
            _poke_relay_wake()
            return self._send_json(200, {"ok": True, "task": task})

        if path == "/api/tasks/cleanup":
            days = int(data.get("days", 0) or 0)
            deleted = task_store.cleanup_tasks(cfg, older_than_days=days)
            return self._send_json(200, {"ok": True, "deleted": deleted})

        match = re.fullmatch(r"/api/tasks/([^/]+)/(pause|resume|cancel|retry)", path)
        if match:
            task_id = unquote(match.group(1))
            action = match.group(2)
            operation = {
                "pause": task_store.pause_task,
                "resume": task_store.resume_task,
                "cancel": task_store.cancel_task,
                "retry": task_store.retry_task,
            }[action]
            task = operation(cfg, task_id)
            if task is None:
                return self._send_json(404, {"ok": False, "error": "task not found"})
            _poke_relay_wake()
            return self._send_json(200, {"ok": True, "task": task})

        match = re.fullmatch(r"/api/approvals/([^/]+)/(approve|reject)", path)
        if match:
            approval_id = unquote(match.group(1))
            decision = "approved" if match.group(2) == "approve" else "rejected"
            approval = task_store.decide_approval(
                cfg, approval_id, decision, note=str(data.get("note") or ""),
            )
            if approval is None:
                return self._send_json(409, {"ok": False, "error": "approval not found or already decided"})
            _poke_relay_wake()
            return self._send_json(200, {"ok": True, "approval": approval})
        if path == "/api/schedules/create":
            sched = task_scheduler.create_schedule(
                cfg,
                str(data.get("name") or ""),
                str(data.get("trigger_type") or "cron"),
                cron_expr=str(data.get("cron_expr") or ""),
                interval_seconds=int(data.get("interval_seconds") or 0),
                task_title=str(data.get("task_title") or ""),
                prompt=str(data.get("prompt") or ""),
                role=str(data.get("role") or ""),
                assignee=str(data.get("assignee") or ""),
                workflow_template=str(data.get("workflow_template") or ""),
                require_approval=bool(data.get("require_approval", False)),
            )
            if _SCHEDULE_MANAGER is not None:
                _SCHEDULE_MANAGER.sync_schedule(sched)
            return self._send_json(200, {"ok": True, "schedule": task_scheduler.get_schedule(cfg, sched["id"]) or sched})
        sched_match = re.fullmatch(r"/api/schedules/([^/]+)/(toggle|run|delete|update)", path)
        if sched_match:
            sched_id = unquote(sched_match.group(1))
            action = sched_match.group(2)
            if action == "update":
                sched = task_scheduler.update_schedule(
                    cfg,
                    sched_id,
                    name=str(data.get("name") or ""),
                    trigger_type=str(data.get("trigger_type") or "cron"),
                    cron_expr=str(data.get("cron_expr") or ""),
                    interval_seconds=int(data.get("interval_seconds") or 0),
                    task_title=str(data.get("task_title") or ""),
                    prompt=str(data.get("prompt") or ""),
                    role=str(data.get("role") or ""),
                    assignee=str(data.get("assignee") or ""),
                    workflow_template=str(data.get("workflow_template") or ""),
                    require_approval=bool(data.get("require_approval", False)),
                )
                if sched is None:
                    return self._send_json(404, {"ok": False, "error": "schedule not found"})
                if _SCHEDULE_MANAGER is not None:
                    _SCHEDULE_MANAGER.sync_schedule(sched)
                return self._send_json(200, {"ok": True, "schedule": task_scheduler.get_schedule(cfg, sched_id) or sched})
            if action == "toggle":
                enabled = bool(data.get("enabled", True))
                sched = task_scheduler.toggle_schedule(cfg, sched_id, enabled)
                if sched is None:
                    return self._send_json(404, {"ok": False, "error": "schedule not found"})
                if _SCHEDULE_MANAGER is not None:
                    _SCHEDULE_MANAGER.sync_schedule(sched)
                return self._send_json(200, {"ok": True, "schedule": task_scheduler.get_schedule(cfg, sched_id) or sched})
            if action == "run":
                task = task_scheduler.run_schedule_now(cfg, sched_id, poke_fn=_poke_relay_wake)
                if task is None:
                    return self._send_json(404, {"ok": False, "error": "schedule not found"})
                return self._send_json(200, {"ok": True, "task": task})
            if action == "delete":
                ok = task_scheduler.delete_schedule(cfg, sched_id)
                if not ok:
                    return self._send_json(404, {"ok": False, "error": "schedule not found"})
                if _SCHEDULE_MANAGER is not None:
                    _SCHEDULE_MANAGER.remove_schedule(sched_id)
                return self._send_json(200, {"ok": True})
        return self._send_json(404, {"ok": False, "error": "not found"})
    except Exception as e:
        code, response = _task_error(e)
        return self._send_json(code, response)


def _read_notify_hub_health(port: int) -> Dict[str, Any]:
    try:
        url = f"{'http'}://127.0.0.1:{port}/health"
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return {"ok": False}


def _relay_mode(active_dir: Path) -> str:
    if (active_dir / "PAUSE").exists():
        return "pause_all"
    if (active_dir / "PAUSE_API").exists() or (ROOT_DIR / "PAUSE_API").exists():
        return "pause_api"
    return "active"


# ---------------------------------------------------------------- Notify Center

def _load_notify_config() -> Dict[str, Any]:
    if NOTIFY_CFG_PATH.exists():
        try:
            data = json.loads(NOTIFY_CFG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "bind_host": "127.0.0.1",
        "bind_port": 8721,
        "db_path": "data/notify.db",
        "bark": {"enabled": False, "key": "", "server": f"{'https'}://api.day.app", "group": "AIComms", "level": "timeSensitive", "sound": "alarm"},
        "imessage": {"enabled": False, "recipient": "", "reply_handles": [], "read_enabled": False},
        "limits": {"daily_cap": 40},
        "routing_rules": dict(DEFAULT_ROUTING),
    }


def _save_notify_config(ncfg: Dict[str, Any]) -> None:
    store.save_json_atomic(NOTIFY_CFG_PATH, ncfg, mode=0o600)


def _resolve_bark_key(ncfg: Dict[str, Any]) -> str:
    sec = store.load_secrets()
    if sec.get("bark_key", "").strip():
        return sec["bark_key"].strip()
    return str((ncfg.get("bark") or {}).get("key") or "").strip()


def _check_imessage_fda() -> bool:
    chat_db = Path(os.path.expanduser("~/Library/Messages/chat.db"))
    if not chat_db.exists():
        return False
    try:
        with closing(sqlite3.connect(f"file:{chat_db}?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("SELECT 1 FROM message LIMIT 1").fetchone()
        return True
    except Exception:
        return False


@contextmanager
def _ensure_notify_db():
    NOTIFY_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(NOTIFY_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                kind TEXT NOT NULL DEFAULT 'alert',
                dedup_key TEXT,
                fingerprint TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                bark_ok INTEGER DEFAULT 0,
                imessage_ok INTEGER DEFAULT 0,
                detail TEXT DEFAULT '',
                attempts INTEGER DEFAULT 0,
                sent_at TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_rowid INTEGER UNIQUE,
                handle TEXT NOT NULL,
                text TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                seen_at TEXT NOT NULL,
                handled INTEGER DEFAULT 0,
                channel TEXT NOT NULL DEFAULT 'app',
                target_source TEXT DEFAULT '',
                reply_to_msg_id INTEGER DEFAULT NULL,
                reply_to_todo_id TEXT DEFAULT '',
                acked_at TEXT DEFAULT '',
                acked_by TEXT DEFAULT ''
            );
            """
        )
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(replies)")}
        for col_name, col_def in (
            ("channel", "TEXT NOT NULL DEFAULT 'app'"),
            ("target_source", "TEXT DEFAULT ''"),
            ("reply_to_msg_id", "INTEGER DEFAULT NULL"),
            ("reply_to_todo_id", "TEXT DEFAULT ''"),
            ("acked_at", "TEXT DEFAULT ''"),
            ("acked_by", "TEXT DEFAULT ''"),
        ):
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE replies ADD COLUMN {col_name} {col_def}")
        with conn:
            yield conn
    finally:
        conn.close()


def _build_notify_snapshot() -> Dict[str, Any]:
    ncfg = _load_notify_config()
    bark_cfg = ncfg.get("bark") or {}
    im_cfg = ncfg.get("imessage") or {}
    rr = dict(DEFAULT_ROUTING)
    rr.update(ncfg.get("routing_rules") or {})
    if (ncfg.get("limits") or {}).get("daily_cap"):
        rr["daily_cap"] = int(ncfg["limits"]["daily_cap"])

    bark_key = _resolve_bark_key(ncfg)
    fda_ok = _check_imessage_fda()

    timeline: List[Dict[str, Any]] = []
    pending_count = 0
    try:
        with _ensure_notify_db() as conn:
            msgs = conn.execute(
                "SELECT id, created_at, source, title, body, severity, kind, status, bark_ok, imessage_ok "
                "FROM messages ORDER BY id DESC LIMIT 35"
            ).fetchall()
            for r in msgs:
                st = str(r["status"] or "")
                ch_parts = []
                if r["bark_ok"]:
                    ch_parts.append("Bark")
                if r["imessage_ok"]:
                    ch_parts.append("iMessage")
                ch = " + ".join(ch_parts) if ch_parts else "仅记录"
                is_pending = (st in ("queued", "sent", "partial") and str(r["severity"]) in ("warn", "urgent"))
                if is_pending:
                    pending_count += 1
                st_label = {
                    "sent": "已送达", "partial": "部分送达", "acked": "已处理",
                    "queued": "排队中", "failed": "发送失败", "capped": "已限流", "deduped": "已去重",
                }.get(st, st)
                timeline.append({
                    "uid": f"m_{r['id']}",
                    "raw_id": int(r["id"]),
                    "direction": "in",
                    "peer": str(r["source"] or "system"),
                    "channel": ch,
                    "severity": str(r["severity"] or "info"),
                    "kind": str(r["kind"] or "alert"),
                    "title": str(r["title"] or ""),
                    "body": str(r["body"] or ""),
                    "created_at": str(r["created_at"] or ""),
                    "status_label": st_label,
                    "pending": is_pending,
                })

            reps = conn.execute(
                "SELECT id, sent_at, text, channel, target_source, handled "
                "FROM replies ORDER BY id DESC LIMIT 35"
            ).fetchall()
            for r in reps:
                ch_raw = str(r["channel"] or "app")
                ch = {"app": "App内", "web": "网页端", "imessage": "iMessage", "api": "接口"}.get(ch_raw, ch_raw)
                handled = bool(r["handled"])
                timeline.append({
                    "uid": f"r_{r['id']}",
                    "raw_id": int(r["id"]),
                    "direction": "out",
                    "peer": str(r["target_source"] or "广播"),
                    "channel": ch,
                    "severity": "info",
                    "kind": "app_chat" if ch_raw == "app" else ch_raw,
                    "title": "",
                    "body": str(r["text"] or ""),
                    "created_at": str(r["sent_at"] or ""),
                    "status_label": "对方已读" if handled else "已发出",
                    "pending": False,
                })
    except Exception:
        pass

    timeline.sort(key=lambda x: x["created_at"], reverse=True)
    return {
        "bark": {
            "enabled": bool(bark_cfg.get("enabled", False)),
            "server": str(bark_cfg.get("server") or f"{'https'}://api.day.app"),
            "has_key": bool(bark_key),
            "masked_key": store.mask_secret(bark_key),
            "group": str(bark_cfg.get("group") or "AIComms"),
            "sound": str(bark_cfg.get("sound") or "alarm"),
            "level": str(bark_cfg.get("level") or "timeSensitive"),
        },
        "imessage": {
            "enabled": bool(im_cfg.get("enabled", False)),
            "recipient": str(im_cfg.get("recipient") or ""),
            "read_enabled": bool(im_cfg.get("read_enabled", False)),
            "permission_ok": fda_ok,
        },
        "routing": rr,
        "pending_count": pending_count,
        "timeline": timeline[:50],
    }


def _send_bark_live(title: str, body: str) -> Tuple[bool, int, str]:
    ncfg = _load_notify_config()
    bcfg = ncfg.get("bark") or {}
    key = _resolve_bark_key(ncfg)
    if not key:
        return False, 0, "未配置 Bark Key"
    server = str(bcfg.get("server") or f"{'https'}://api.day.app").rstrip("/")
    t0 = time.time()
    payload = {
        "title": title[:120],
        "body": body[:1000],
        "group": str(bcfg.get("group") or "AIComms"),
        "level": str(bcfg.get("level") or "timeSensitive"),
        "sound": str(bcfg.get("sound") or "alarm"),
    }
    req = urllib.request.Request(
        f"{server}/{key}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        ms = int((time.time() - t0) * 1000)
        ok = resp.status == 200 and ('"code":200' in raw or "success" in raw.lower())
        return ok, ms, ("已送达" if ok else raw[:120])
    except Exception as e:
        return False, int((time.time() - t0) * 1000), str(e)[:160]


def _send_imessage_live(text: str, media_paths: Optional[List[str]] = None) -> Tuple[bool, int, str]:
    return imessage_steward.send_imessage_media(text, media_paths=media_paths)


# ---------------------------------------------------------------- Main Snapshot

def _pick_app_reply_agent(target: str, cfg: Dict[str, Any]) -> str:
    agents = cfg.get("agents") or {}
    clean = str(target or "").strip()
    if clean in agents and isinstance(agents[clean], dict):
        ac = agents[clean]
        if str(ac.get("transport") or "").lower() == "openai_api" and ac.get("enabled", False):
            return clean
    roles = cfg.get("roles") or {}
    boss_role = roles.get("boss_reply_assistant")
    candidates = boss_role if isinstance(boss_role, list) else ([boss_role] if isinstance(boss_role, str) else [])
    for cid in candidates:
        c = str(cid or "").strip()
        ac = agents.get(c)
        if isinstance(ac, dict) and str(ac.get("transport") or "").lower() == "openai_api" and ac.get("enabled", False):
            return c
    for aid, ac in agents.items():
        if isinstance(ac, dict) and str(ac.get("transport") or "").lower() == "openai_api" and ac.get("enabled", False):
            return str(aid)
    return ""


def _build_app_chat_history(
    before_reply_id: int,
    target: str = "",
    aid: str = "",
    reset_at: str = "",
    max_pairs: int = 8,
) -> List[Dict[str, str]]:
    turns: List[tuple] = []
    rep_where = ["channel='app'", "handled=1", "id < ?"]
    rep_args: List[Any] = [int(before_reply_id)]
    if target:
        rep_where.append("target_source=?")
        rep_args.append(target)
    if reset_at:
        rep_where.append("sent_at > ?")
        rep_args.append(reset_at)
    msg_where = ["kind='reply'", "status='sent'"]
    msg_args: List[Any] = []
    if aid:
        msg_where.append("source=?")
        msg_args.append(aid)
    if reset_at:
        msg_where.append("created_at > ?")
        msg_args.append(reset_at)
    with _ensure_notify_db() as conn:
        reps = conn.execute(
            f"SELECT sent_at, text FROM replies WHERE {' AND '.join(rep_where)} ORDER BY id DESC LIMIT ?",
            (*rep_args, max_pairs),
        ).fetchall()
        msgs = conn.execute(
            f"SELECT created_at, body FROM messages WHERE {' AND '.join(msg_where)} ORDER BY id DESC LIMIT ?",
            (*msg_args, max_pairs * 2),
        ).fetchall()
    for r in reps:
        t = str(r["text"] or "").strip()
        if t:
            turns.append((str(r["sent_at"] or ""), 0, "user", t))
    for m in msgs:
        b = str(m["body"] or "").strip()
        if b:
            turns.append((str(m["created_at"] or ""), 1, "assistant", b))
    turns.sort(key=lambda x: (x[0], x[1]))
    clean: List[Dict[str, str]] = []
    for _, _, role, content in turns:
        if not clean:
            if role == "user":
                clean.append({"role": role, "content": content})
        elif clean[-1]["role"] == role:
            clean[-1] = {"role": role, "content": content}
        else:
            clean.append({"role": role, "content": content})
    if clean and clean[-1]["role"] == "user":
        clean.pop()
    if len(clean) > max_pairs * 2:
        clean = clean[-(max_pairs * 2):]
        if clean and clean[0]["role"] == "assistant":
            clean = clean[1:]
    return clean


def _dispatch_app_message_async(reply_id: int, target: str, text: str, port: int) -> None:
    try:
        cfg = store.load_config()
        ncfg = _load_notify_config()
        reset_at = str(ncfg.get("chat_reset_at") or "")
        aid = _pick_app_reply_agent(target, cfg)
        if not aid:
            ts = store.now_iso()
            with _ensure_notify_db() as conn:
                conn.execute(
                    "INSERT INTO messages(created_at,source,title,body,severity,kind,status,bark_ok,imessage_ok,detail,attempts,sent_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ts, target or "system", "无法回复",
                     "当前没有可用的在线 API 模型节点，请先在「API 与密钥」中启用一个节点。",
                     "warn", "reply", "failed", 0, 0, "no_enabled_api_agent", 1, ts),
                )
            return
        history = _build_app_chat_history(reply_id, target=target, aid=aid, reset_at=reset_at, max_pairs=8)
        url = f"{'http'}://127.0.0.1:{int(port)}/v1/chat/completions"
        payload = {
            "model": aid,
            "messages": [
                {"role": "system", "content": "你是 AIComms 的智能助手，请用简洁清晰、大白话的中文直接回复用户的消息。"},
                *history,
                {"role": "user", "content": text},
            ],
            "stream": False,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        ok = False
        reply_body = ""
        detail = ""
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = json.loads(resp.read().decode("utf-8", errors="ignore"))
            choices = raw.get("choices") or [{}]
            msg = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
            msg = msg if isinstance(msg, dict) else {}
            reply_body = str(msg.get("content") or msg.get("reasoning_content") or "").strip() or "（模型返回空内容）"
            ok = True
            detail = "app_reply"
        except urllib.error.HTTPError as he:
            err_raw = ""
            try:
                err_raw = he.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            detail = store.sanitize_secrets_in_text(f"HTTP {he.code}: {err_raw[:200]}")
            reply_body = f"调用 {aid} 失败：{detail}"
        except Exception as exc:
            detail = store.sanitize_secrets_in_text(str(exc)[:200])
            reply_body = f"调用 {aid} 异常：{detail}"

        ts = store.now_iso()
        with _ensure_notify_db() as conn:
            conn.execute(
                "INSERT INTO messages(created_at,source,title,body,severity,kind,status,bark_ok,imessage_ok,detail,attempts,sent_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, aid, "", reply_body, "info" if ok else "warn", "reply",
                 "sent" if ok else "failed", 0, 0, detail, 1, ts),
            )
            if ok:
                conn.execute(
                    "UPDATE replies SET handled=1, acked_at=?, acked_by=? WHERE id=?",
                    (ts, aid, reply_id),
                )
    except Exception:
        logger.exception("异步处理 App 消息回复失败 reply_id=%s", reply_id)


def _build_state_snapshot() -> Dict[str, Any]:
    cfg = store.load_config()
    db_path = store.get_db_path(cfg)
    usage = store.get_usage_summary(db_path)
    gb = cfg.get("global_budget") or {}
    hub_port = int(gb.get("notify_hub_port") or 8721)
    hub_health = _read_notify_hub_health(hub_port)

    default_model_limit = float(gb.get("default_model_limit_cny") or 50.0)
    agents_out: List[Dict[str, Any]] = []
    for aid, acfg in (cfg.get("agents") or {}).items():
        if not isinstance(acfg, dict):
            continue
        key = store.resolve_api_key(aid, acfg) if acfg.get("transport") == "openai_api" else ""
        a_use = usage["by_agent"].get(aid) or {
            "daily_cost_cny": 0.0, "daily_calls": 0,
            "daily_prompt_tokens": 0, "daily_completion_tokens": 0,
            "monthly_cost_cny": 0.0, "monthly_calls": 0,
            "total_cost_cny": 0.0, "total_calls": 0,
            "avg_cost_cny": 0.0, "avg_latency_ms": 0, "success_rate_pct": 100.0,
        }
        custom_lim = float(acfg.get("usage_limit_cny") or 0.0)
        eff_lim = custom_lim if custom_lim > 0 else default_model_limit
        agents_out.append({
            "id": aid,
            "display_name": str(acfg.get("display_name") or aid),
            "provider": str(acfg.get("provider") or "custom"),
            "transport": str(acfg.get("transport") or "desktop_ui"),
            "enabled": bool(acfg.get("enabled", False)),
            "base_url": store.build_base_url(acfg) if acfg.get("transport") == "openai_api" else "",
            "model": str(acfg.get("model") or ""),
            "api_key_env": str(acfg.get("api_key_env") or ""),
            "has_key": bool(key),
            "masked_key": store.mask_secret(key),
            "price_in_per_1m_cny": float(acfg.get("price_in_per_1m_cny") or 0.0),
            "price_out_per_1m_cny": float(acfg.get("price_out_per_1m_cny") or 0.0),
            "usage_limit_cny": custom_lim,
            "effective_limit_cny": eff_lim,
            "daily_limit_cny": float(acfg.get("daily_limit_cny") or 0.0),
            "monthly_limit_cny": float(acfg.get("monthly_limit_cny") or 0.0),
            "warn_pct": int(acfg.get("warn_pct") or 80),
            "hard_stop": bool(acfg.get("hard_stop", True)),
            "fallback_agent_id": str(acfg.get("fallback_agent_id") or ""),
            "max_tokens": int(acfg.get("max_tokens") or 32768),
            "timeout_sec": int(acfg.get("timeout_sec") or 600),
            "system_prompt": str(acfg.get("system_prompt") or ""),
            "app_name": str(acfg.get("app_name") or ""),
            "usage": a_use,
        })

    active_dir = _active_relay_dir()
    sig_file = active_dir / "signal" / "trigger.json"
    trigger_data: Dict[str, Any] = {}
    if sig_file.exists():
        try:
            trigger_data = json.loads(sig_file.read_text(encoding="utf-8"))
        except Exception:
            trigger_data = {}

    out_dir = active_dir / "output"
    recent_docs: List[Dict[str, Any]] = []
    if out_dir.exists():
        files = sorted([p for p in out_dir.glob("*.md") if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)[:20]
        for p in files:
            recent_docs.append({"name": p.name, "path": str(p), "size_kb": round(p.stat().st_size / 1024.0, 1)})

    cur_stage = str(trigger_data.get("stage") or "")
    stage_spent = store.get_stage_spent_cny(cur_stage, db_path) if cur_stage else 0.0

    presets_out = []
    for pr in store.PROVIDER_PRESETS:
        burl = store.build_base_url(pr) if pr.get("api_host") else ""
        presets_out.append({
            "id": pr["id"],
            "name": pr["name"],
            "base_url": burl,
            "models": pr["models"],
        })

    mode = _relay_mode(active_dir)
    return {
        "ok": True,
        "global_budget": {
            "daily_limit_cny": float(gb.get("daily_limit_cny") or 0.0),
            "monthly_limit_cny": float(gb.get("monthly_limit_cny") or 0.0),
            "default_model_limit_cny": default_model_limit,
            "default_stage_limit_cny": float(gb.get("default_stage_limit_cny") or 0.0),
            "warn_pct": int(gb.get("warn_pct") or 80),
            "hard_stop_on_limit": bool(gb.get("hard_stop_on_limit", True)),
            "notify_hub_port": hub_port,
        },
        "usage": usage,
        "agents": agents_out,
        "presets": presets_out,
        "relay": {
            "active_dir": str(active_dir),
            "is_legacy_dir": active_dir != ROOT_DIR,
            "paused": mode != "active",
            "mode": mode,
            "stage_spent_cny": round(stage_spent, 4),
            "trigger": trigger_data,
            "recent_docs": recent_docs,
        },
        "harness": opencode_bridge.get_harness_settings(cfg),
        "notify_hub": {
            "online": bool(hub_health.get("ok")),
            "pending_todos": int(hub_health.get("pending_todos") or 0),
            "unread_replies": int(hub_health.get("unread_replies") or 0),
            "sent_today": int(hub_health.get("sent_today") or 0),
        },
        "notify": _build_notify_snapshot(),
        "steward": imessage_steward.get_steward_snapshot(),
    }


_THINKING_FORCE_FAST_CUES = ("快速回答", "#快", "别想太久", "直接说")
_THINKING_FORCE_ON_CUES = ("深度思考", "#想", "仔细想", "认真想", "深思")
_THINKING_AUTO_COMPLEX_CUES = (
    "深度分析", "推理", "审计", "架构", "报错",
    "Traceback", "traceback", "Exception",
    "bug", "Bug", "重构", "公式推导", "证明",
    "逐行检查", "根因", "排查",
)


def _extract_last_user_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    for msg in reversed(messages):
        if isinstance(msg, dict) and str(msg.get("role") or "").lower() == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = []
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        parts.append(str(item.get("text") or ""))
                return "\n".join(parts)
            return str(content or "")
    return ""


def _apply_thinking_config(fwd: Dict[str, Any], body: Dict[str, Any], acfg: Dict[str, Any]) -> None:
    """代理层：委托 store.apply_thinking_defaults，与 relay 链路共用同一套判定。"""
    store.apply_thinking_defaults(fwd, acfg, _extract_last_user_text(body.get("messages")))


def _x_error(exc: Exception) -> Tuple[int, Dict[str, Any]]:
    if isinstance(exc, (TypeError, ValueError)):
        return 400, {"ok": False, "error": str(exc)}
    logger.exception("X 监控 API 处理失败")
    return 500, {"ok": False, "error": "X 监控 API 内部错误"}


def _dispatch_x_get(handler: "ApiHandler", path: str, query: Dict[str, List[str]]) -> None:
    self = handler
    try:
        cfg = store.load_config()
        if path == "/api/x/monitors":
            return self._send_json(200, {"ok": True, "monitors": x_monitor.list_monitors(cfg)})
        if path == "/api/x/posts":
            monitor_id = (query.get("monitor_id") or [""])[0].strip()
            limit = _query_limit(query)
            return self._send_json(200, {"ok": True, "posts": x_monitor.list_posts(cfg, monitor_id, limit)})
        match = re.fullmatch(r"/api/x/monitors/([^/]+)", path)
        if match:
            monitor = x_monitor.get_monitor(cfg, unquote(match.group(1)))
            if monitor is None:
                return self._send_json(404, {"ok": False, "error": "monitor not found"})
            return self._send_json(200, {"ok": True, "monitor": monitor})
        return self._send_json(404, {"ok": False, "error": "not found"})
    except Exception as exc:
        code, response = _x_error(exc)
        return self._send_json(code, response)


def _dispatch_x_post(handler: "ApiHandler", path: str, data: Dict[str, Any]) -> None:
    self = handler
    try:
        cfg = store.load_config()
        if path == "/api/x/monitors/create":
            url = str(data.get("url") or "").strip()
            if not url:
                raise ValueError("url 不能为空")
            # B12: API 侧限制轮询间隔上限，避免异常配置把调度顶到不可用的值。
            interval_seconds = max(10, min(86400, int(data.get("interval_seconds", 600) or 600)))
            monitor = x_monitor.create_monitor(
                cfg,
                url,
                name=str(data.get("name") or ""),
                interval_seconds=interval_seconds,
                provider_policy=str(data.get("provider_policy") or "rsshub_first"),
                monitor_id=str(data.get("monitor_id") or ""),
            )
            return self._send_json(200, {"ok": True, "monitor": monitor})
        if path == "/api/x/poll-due":
            limit = int(data.get("limit", 20) or 20)
            return self._send_json(200, {"ok": True, "results": x_monitor.poll_due_monitors(cfg, limit)})
        match = re.fullmatch(r"/api/x/monitors/([^/]+)/(pause|resume|remove|poll_now)", path)
        if match:
            monitor_id = unquote(match.group(1))
            action = match.group(2)
            if action == "pause":
                result = x_monitor.set_monitor_enabled(cfg, monitor_id, False)
                # B4: monitor 不存在时返回 404，而不是让 None.get 抛 AttributeError 变成 500。
                if result is None:
                    return self._send_json(404, {"ok": False, "error": "monitor not found"})
            elif action == "resume":
                result = x_monitor.set_monitor_enabled(cfg, monitor_id, True)
                if result is None:
                    return self._send_json(404, {"ok": False, "error": "monitor not found"})
            elif action == "remove":
                result = {"deleted": x_monitor.delete_monitor(cfg, monitor_id)}
            else:
                result = x_monitor.poll_monitor(cfg, monitor_id)
            return self._send_json(200 if result.get("ok", True) else 500,
                                   {"ok": bool(result.get("ok", True)), "result": result})
        return self._send_json(404, {"ok": False, "error": "not found"})
    except Exception as exc:
        code, response = _x_error(exc)
        return self._send_json(code, response)


def _bili_error(exc: Exception) -> Tuple[int, Dict[str, Any]]:
    if isinstance(exc, (ValueError, TypeError, bili_media.BiliError)):
        return 400, {"ok": False, "error": str(exc)}
    logger.exception("B 站抓取 API 处理失败")
    return 500, {"ok": False, "error": "B 站抓取 API 内部错误"}


def _dispatch_bili_get(handler: "ApiHandler", path: str, query: Dict[str, List[str]]) -> None:
    self = handler
    try:
        if path == "/api/bili/status":
            return self._send_json(200, {
                "ok": True,
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "wbi_selftest": bili_media.wbi_self_test(),
            })
        if path == "/api/bili/parse":
            url = (query.get("url") or [""])[0].strip()
            if not url:
                raise ValueError("url 不能为空")
            return self._send_json(200, {"ok": True, "parsed": bili_media.parse_bili_url(url)})
        return self._send_json(404, {"ok": False, "error": "not found"})
    except Exception as exc:
        code, response = _bili_error(exc)
        return self._send_json(code, response)


def _dispatch_bili_post(handler: "ApiHandler", path: str, data: Dict[str, Any]) -> None:
    self = handler
    try:
        cfg = store.load_config()
        bcfg = cfg.get("bili") if isinstance(cfg.get("bili"), dict) else {}
        if bcfg.get("enabled", True) is False:
            return self._send_json(403, {"ok": False, "error": "B 站抓取功能已在配置中关闭"})

        if path not in ("/api/bili/run", "/api/bili/info", "/api/bili/subtitles",
                        "/api/bili/audio", "/api/bili/video", "/api/bili/download"):
            return self._send_json(404, {"ok": False, "error": "not found"})

        url = str(data.get("url") or "").strip()
        if not url:
            raise ValueError("url 不能为空")
        action_map = {
            "/api/bili/info": ["info"],
            "/api/bili/subtitles": ["subtitles"],
            "/api/bili/audio": ["audio"],
            "/api/bili/video": ["video"],
            "/api/bili/download": None,
        }
        actions = action_map.get(path, data.get("actions"))
        if actions is not None and not isinstance(actions, list):
            raise ValueError("actions 必须是字符串数组")
        mode = str(data.get("mode") or bcfg.get("default_mode") or "dash").strip()
        ffmpeg = bool(data.get("ffmpeg", bcfg.get("ffmpeg", True)))
        report = bili_media.run(
            cfg,
            url,
            actions=actions,
            out_dir=(str(data.get("out_dir") or "").strip() or None),
            page=(int(data["page"]) if data.get("page") is not None else None),
            lang=(str(data.get("lang") or "").strip() or None),
            mode=mode,
            ffmpeg=ffmpeg,
        )
        return self._send_json(200, {"ok": True, "report": report})
    except Exception as exc:
        code, response = _bili_error(exc)
        return self._send_json(code, response)


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "ai-comms-api/2.4"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def send_response(self, code: int, message: Optional[str] = None) -> None:
        if getattr(self, "_response_started", False):
            raise RuntimeError("HTTP 响应已开始，不能重复发送状态行")
        self._response_started = True
        super().send_response(code, message)

    def _send_json(self, code: int, obj: Dict[str, Any]) -> None:
        if getattr(self, "_response_started", False):
            logger.error("HTTP 响应已开始，忽略重复 JSON 响应")
            return
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            raise ValueError("请求体不能为空")
        if n > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        data = json.loads(self.rfile.read(n).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _send_openai_error(self, code: int, message: str, err_type: str = "invalid_request_error", err_code: str = "aicomms_error") -> None:
        self._send_json(code, {"error": {"message": message, "type": err_type, "code": err_code}})

    def _resolve_proxy_agent(self, req_model: str, cfg: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        agents = cfg.get("agents") or {}
        clean = str(req_model or "").strip()
        if clean.startswith("aicomms/"):
            clean = clean[len("aicomms/"):]
        if clean in agents and isinstance(agents[clean], dict):
            return clean, agents[clean]
        for aid, acfg in agents.items():
            if not isinstance(acfg, dict) or acfg.get("enabled", True) is False:
                continue
            transport = str(acfg.get("transport") or "openai_api").lower()
            if transport not in ("openai_api", "opencode_harness"):
                continue
            if str(acfg.get("model") or "").strip() == clean:
                return aid, acfg
        return "", {}

    def _handle_v1_models(self) -> None:
        cfg = store.load_config()
        items: List[Dict[str, Any]] = []
        for aid, acfg in (cfg.get("agents") or {}).items():
            if not isinstance(acfg, dict):
                continue
            tr = str(acfg.get("transport") or "").lower()
            if tr not in ("openai_api", "opencode_harness"):
                continue
            if acfg.get("hidden_from_registry"):
                continue
            items.append({
                "id": aid,
                "object": "model",
                "owned_by": str(acfg.get("provider") or "aicomms"),
                "display_name": str(acfg.get("display_name") or aid),
                "upstream_model": str(acfg.get("model") or ""),
                "enabled": bool(acfg.get("enabled", False)),
            })
        self._send_json(200, {"object": "list", "data": items})

    def _handle_v1_chat_completions(self, body: Dict[str, Any]) -> None:
        if not isinstance(body, dict):
            return self._send_openai_error(400, "请求体必须是 JSON 对象")
        cfg = store.load_config()
        active_dir = _active_relay_dir()
        mode = _relay_mode(active_dir)
        if mode != "active":
            return self._send_openai_error(429, f"AIComms 当前已暂停 API 接力（mode={mode}）", "rate_limit_error", "relay_paused")

        req_model = str(body.get("model") or "").strip()
        if not req_model:
            return self._send_openai_error(400, "model 不能为空", "invalid_request_error", "invalid_model")
        aid, acfg = self._resolve_proxy_agent(req_model, cfg)
        if not aid:
            return self._send_openai_error(404, f"未在 AIComms 中找到模型节点：{req_model}", "invalid_request_error", "model_not_found")
        if not acfg.get("enabled", False):
            return self._send_openai_error(403, f"模型节点 {aid} 当前未启用", "permission_error", "agent_disabled")

        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            return self._send_openai_error(400, "messages 必须是非空数组", "invalid_request_error", "invalid_messages")
        allowed_roles = {"system", "user", "assistant", "tool", "developer"}
        for msg in msgs:
            if not isinstance(msg, dict) or msg.get("role") not in allowed_roles or "content" not in msg:
                return self._send_openai_error(400, "messages 包含非法消息", "invalid_request_error", "invalid_messages")
            content = msg.get("content")
            if not isinstance(content, (str, list)) and not (content is None and msg.get("role") == "assistant"):
                return self._send_openai_error(400, "messages 包含非法 content", "invalid_request_error", "invalid_messages")
        # 预算按实际转发体估算，覆盖 tools、functions、多模态 content 等额外输入。
        prompt_str = json.dumps(body, ensure_ascii=False)

        use_completion_tokens = (
            body.get("max_tokens") is None
            and body.get("max_completion_tokens") is not None
        )
        raw_max_toks = body.get("max_completion_tokens") if use_completion_tokens else body.get("max_tokens")
        if raw_max_toks is None:
            raw_max_toks = acfg.get("max_tokens", 32768)
        if isinstance(raw_max_toks, bool) or not isinstance(raw_max_toks, int) or raw_max_toks <= 0:
            tok_field = "max_completion_tokens" if use_completion_tokens else "max_tokens"
            return self._send_openai_error(400, f"{tok_field} 必须是正整数", "invalid_request_error", "invalid_max_tokens")
        max_toks = raw_max_toks
        n = body.get("n", 1)
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
            return self._send_openai_error(400, "n 必须是正整数", "invalid_request_error", "invalid_n")
        if "stream" in body and not isinstance(body["stream"], bool):
            return self._send_openai_error(400, "stream 必须是布尔值", "invalid_request_error", "invalid_stream")

        api_key = store.resolve_api_key(aid, acfg)
        if not api_key:
            return self._send_openai_error(401, f"模型节点 {aid} 未配置 API Key", "authentication_error", "missing_api_key")
        try:
            base_url = store.validate_base_url(store.build_base_url(acfg))
        except ValueError as e:
            return self._send_openai_error(400, str(e), "invalid_request_error", "invalid_base_url")
        upstream_model = str(acfg.get("model") or "").strip()
        if not upstream_model:
            return self._send_openai_error(400, f"模型节点 {aid} 缺少 model", "invalid_request_error", "invalid_model")
        timeout_sec = acfg.get("timeout_sec", 600)
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, int) or timeout_sec <= 0:
            return self._send_openai_error(400, "timeout_sec 必须是正整数", "invalid_request_error", "invalid_timeout")
        try:
            est = store.estimate_request_cost(acfg, prompt_str, "", max_tokens_override=max_toks)
            est["single_worst_cny"] = round(est["single_worst_cny"] * n, 6)
        except ValueError as e:
            return self._send_openai_error(400, str(e), "invalid_request_error", "invalid_price")
        p_in = est["price_in_per_1m_cny"]
        p_out = est["price_out_per_1m_cny"]

        fwd = dict(body)
        fwd["model"] = upstream_model
        if use_completion_tokens:
            fwd.pop("max_tokens", None)
            fwd["max_completion_tokens"] = max_toks
        else:
            fwd.pop("max_completion_tokens", None)
            fwd["max_tokens"] = max_toks
        _apply_thinking_config(fwd, body, acfg)
        is_stream = bool(fwd.get("stream", False))
        if is_stream and "stream_options" not in fwd:
            fwd["stream_options"] = {"include_usage": True}
        try:
            payload = json.dumps(fwd, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as e:
            return self._send_openai_error(400, f"请求参数无效：{e}", "invalid_request_error", "invalid_request")

        db_path = store.get_db_path(cfg)
        try:
            allowed, reason, _, res_id = store.reserve_budget_for_call(
                aid, est["single_worst_cny"], cfg, db_path=db_path, emit_alerts=True, stage="",
            )
        except ValueError as e:
            return self._send_openai_error(400, str(e), "invalid_request_error", "invalid_budget_config")
        if not allowed:
            return self._send_openai_error(429, reason, "budget_exceeded", "budget_exceeded")

        def _open_upstream() -> Any:
            req = urllib.request.Request(
                f"{base_url}/chat/completions",
                data=payload,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "ai-comms-proxy/2.4",
                },
                method="POST",
            )
            return urllib.request.urlopen(req, timeout=timeout_sec)

        def _record_error(note: str, latency_ms: int) -> None:
            try:
                store.record_usage(
                    agent_id=aid, model=upstream_model, stage="opencode_proxy", round_num=1,
                    est_cost_cny=est["single_worst_cny"], actual_cost_cny=0.0,
                    status="error", latency_ms=latency_ms, note=note, db_path=db_path,
                )
            except Exception:
                logger.exception("记录代理失败用量失败 agent=%s", aid)

        def _send_http_error(he: urllib.error.HTTPError, err_body: str) -> None:
            ms = int((time.time() - t0) * 1000)
            clean_err = store.sanitize_secrets_in_text(f"HTTP {he.code}: {err_body[:240]}")
            _record_error(clean_err, ms)
            self._send_openai_error(he.code, clean_err, "upstream_error", "upstream_http_error")

        t0 = time.time()
        try:
            try:
                resp = _open_upstream()
            except urllib.error.HTTPError as he:
                try:
                    err_body = he.read().decode("utf-8", errors="ignore")
                except Exception:
                    err_body = ""
                if is_stream and he.code == 400 and "stream_options" in err_body:
                    fwd.pop("stream_options", None)
                    payload = json.dumps(fwd, ensure_ascii=False).encode("utf-8")
                    try:
                        resp = _open_upstream()
                    except urllib.error.HTTPError as retry_he:
                        try:
                            retry_body = retry_he.read().decode("utf-8", errors="ignore")
                        except Exception:
                            retry_body = ""
                        return _send_http_error(retry_he, retry_body)
                    except Exception as e:
                        clean_err = store.sanitize_secrets_in_text(str(e)[:260])
                        _record_error(clean_err, int((time.time() - t0) * 1000))
                        return self._send_openai_error(502, clean_err, "upstream_error", "proxy_exception")
                else:
                    return _send_http_error(he, err_body)
            except Exception as e:
                clean_err = store.sanitize_secrets_in_text(str(e)[:260])
                _record_error(clean_err, int((time.time() - t0) * 1000))
                return self._send_openai_error(502, clean_err, "upstream_error", "proxy_exception")

            with resp:
                if not is_stream:
                    try:
                        raw_bytes = resp.read()
                        parsed = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                        if not isinstance(parsed, dict):
                            raise ValueError("上游响应不是有效 JSON 对象")
                    except Exception as e:
                        clean_err = store.sanitize_secrets_in_text(str(e)[:260])
                        _record_error(clean_err, int((time.time() - t0) * 1000))
                        return self._send_openai_error(502, clean_err, "upstream_error", "invalid_upstream_response")

                    ms = int((time.time() - t0) * 1000)
                    usage = parsed.get("usage") or {}
                    usage = usage if isinstance(usage, dict) else {}
                    try:
                        pt = int(usage.get("prompt_tokens") or 0)
                        ct = int(usage.get("completion_tokens") or 0)
                        if pt < 0 or ct < 0:
                            raise ValueError("上游 usage 不能为负数")
                        prompt_missing = pt == 0
                        completion_missing = ct == 0
                        if prompt_missing or completion_missing:
                            choices = parsed.get("choices") or [{}]
                            message = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
                            message = message if isinstance(message, dict) else {}
                            parts = [message.get("content"), message.get("reasoning_content")]
                            if message.get("tool_calls"):
                                parts.append(json.dumps(message["tool_calls"], ensure_ascii=False))
                            reply_txt = "\n".join(str(part) for part in parts if part)
                            if prompt_missing:
                                pt = est["est_prompt_tokens"]
                            if completion_missing:
                                ct = store.estimate_tokens(reply_txt)
                        is_est = prompt_missing or completion_missing
                        actual_cny = store.compute_cost_cny(pt, ct, p_in, p_out)
                        store.record_usage(
                            agent_id=aid, model=upstream_model, stage="opencode_proxy", round_num=1,
                            prompt_tokens=pt, completion_tokens=ct, est_cost_cny=est["single_worst_cny"],
                            actual_cost_cny=actual_cny, is_estimated=is_est, status="ok",
                            latency_ms=ms, note="proxy", db_path=db_path,
                        )
                        store.check_budget_before_call(aid, 0.0, cfg, db_path=db_path, emit_alerts=True, stage="")
                    except Exception:
                        logger.exception("代理本地记账或后处理失败 agent=%s", aid)
                    self.send_response(resp.status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw_bytes)))
                    self.end_headers()
                    self.wfile.write(raw_bytes)
                    return

                # SSE 流式透传并统计用量；EOF 不代表上游成功。
                pt = 0
                ct = 0
                stream_chars = 0
                saw_done = False
                stream_error = ""
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        self.wfile.write(line)
                        self.wfile.flush()
                        dec = line.decode("utf-8", errors="ignore").strip()
                        if dec.startswith("data:"):
                            payload_str = dec[5:].strip()
                            if payload_str == "[DONE]":
                                saw_done = True
                            elif payload_str:
                                try:
                                    chunk = json.loads(payload_str)
                                    if isinstance(chunk, dict):
                                        u = chunk.get("usage")
                                        if isinstance(u, dict):
                                            pt = int(u.get("prompt_tokens") or pt)
                                            ct = int(u.get("completion_tokens") or ct)
                                        for ch in (chunk.get("choices") or []):
                                            if isinstance(ch, dict):
                                                delta = ch.get("delta") or {}
                                                if isinstance(delta, dict):
                                                    stream_chars += len(str(delta.get("content") or ""))
                                                    stream_chars += len(str(delta.get("reasoning_content") or ""))
                                                    if delta.get("tool_calls"):
                                                        stream_chars += len(json.dumps(delta["tool_calls"], ensure_ascii=False))
                                except Exception:
                                    pass
                except Exception as e:
                    stream_error = store.sanitize_secrets_in_text(str(e)[:260])

                ms = int((time.time() - t0) * 1000)
                if stream_error or not saw_done:
                    note = stream_error or "SSE 流在 [DONE] 前结束"
                    _record_error(note, ms)
                    if not stream_error:
                        try:
                            self.wfile.write(b'data: {"error":{"message":"upstream stream ended before [DONE]"}}\n\n')
                            self.wfile.flush()
                        except Exception:
                            pass
                    return

                try:
                    prompt_missing = pt == 0
                    completion_missing = ct == 0
                    if prompt_missing:
                        pt = est["est_prompt_tokens"]
                    if completion_missing:
                        ct = max(1, int(stream_chars / 2.2)) if stream_chars > 0 else 1
                    is_est = prompt_missing or completion_missing
                    actual_cny = store.compute_cost_cny(pt, ct, p_in, p_out)
                    store.record_usage(
                        agent_id=aid, model=upstream_model, stage="opencode_proxy", round_num=1,
                        prompt_tokens=pt, completion_tokens=ct, est_cost_cny=est["single_worst_cny"],
                        actual_cost_cny=actual_cny, is_estimated=is_est, status="ok",
                        latency_ms=ms, note="proxy_stream", db_path=db_path,
                    )
                    store.check_budget_before_call(aid, 0.0, cfg, db_path=db_path, emit_alerts=True, stage="opencode_proxy")
                except Exception:
                    logger.exception("代理流式记账或后处理失败 agent=%s", aid)
        finally:
            store.release_budget_reservation(res_id)

    def _handle_task_get(self, path: str, query: Dict[str, List[str]]) -> None:
        return _dispatch_task_get(self, path, query)

    def _handle_task_post(self, path: str, data: Dict[str, Any]) -> None:
        return _dispatch_task_post(self, path, data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            return self._send_json(200, {
                "ok": True,
                "service": "ai-comms-api",
                "version": "2.4",
                "notify_clear": True,
                "schedules": True,
                "steward": True,
                "x_monitor": True,
            })
        if path == "/api/state":
            return self._send_json(200, _build_state_snapshot())
        if path == "/api/steward":
            return self._send_json(200, {"ok": True, **imessage_steward.get_steward_snapshot()})
        if path == "/api/peekaboo/status":
            import peekaboo_bridge

            return self._send_json(200, {"ok": True, **peekaboo_bridge.get_status()})
        if path == "/api/peekaboo/apps":
            import peekaboo_bridge

            res = peekaboo_bridge.list_apps()
            return self._send_json(200 if res.get("ok") else 500, res)
        if path == "/api/peekaboo/windows":
            import peekaboo_bridge

            query = parse_qs(parsed.query, keep_blank_values=True)
            app_name = (query.get("app_name") or [""])[0].strip()
            res = peekaboo_bridge.list_windows(app_name=app_name)
            return self._send_json(200 if res.get("ok") else 500, res)
        if path == "/api/media":
            query = parse_qs(parsed.query, keep_blank_values=True)
            raw_path = (query.get("path") or [""])[0]
            if not raw_path:
                return self._send_json(400, {"ok": False, "error": "missing path"})
            try:
                p = Path(os.path.expanduser(raw_path)).resolve()
            except Exception:
                return self._send_json(400, {"ok": False, "error": "invalid path"})
            if p.suffix.lower() not in imessage_steward.IMAGE_EXTS:
                return self._send_json(403, {"ok": False, "error": "unsupported media type"})
            if not p.is_file():
                return self._send_json(404, {"ok": False, "error": "media not found"})
            raw_bytes = p.read_bytes()
            ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw_bytes)))
            self.end_headers()
            self.wfile.write(raw_bytes)
            return
        if path == "/v1/models":
            return self._handle_v1_models()
        if path == "/api/x/monitors" or path.startswith("/api/x/monitors/") or path == "/api/x/posts":
            query = parse_qs(parsed.query, keep_blank_values=True)
            return _dispatch_x_get(self, path, query)
        if path == "/api/bili/status" or path == "/api/bili/parse":
            query = parse_qs(parsed.query, keep_blank_values=True)
            return _dispatch_bili_get(self, path, query)
        if (path == "/api/tasks" or path.startswith("/api/tasks/") or path == "/api/approvals"
                or path == "/api/schedules" or path.startswith("/api/schedules/")):
            query = parse_qs(parsed.query, keep_blank_values=True)
            return self._handle_task_get(path, query)
        return self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            data = self._read_json()
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as e:
            return self._send_json(400, {"ok": False, "error": f"无效 JSON 请求体：{e}"})
        if path == "/v1/chat/completions":
            return self._handle_v1_chat_completions(data)

        if path == "/api/x/monitors/create" or path == "/api/x/poll-due" or path.startswith("/api/x/monitors/"):
            return _dispatch_x_post(self, path, data)
        if path.startswith("/api/bili/"):
            return _dispatch_bili_post(self, path, data)

        if (path == "/api/tasks/create" or path.startswith("/api/tasks/")
                or path.startswith("/api/approvals/")
                or path == "/api/schedules/create" or path.startswith("/api/schedules/")):
            return self._handle_task_post(path, data)

        if path == "/api/budget/global":
            with _CONFIG_LOCK:
                cfg = store.load_config()
                gb = cfg.setdefault("global_budget", {})
                try:
                    gb["daily_limit_cny"] = store.validate_nonnegative_float(data.get("daily_limit_cny", gb.get("daily_limit_cny", 20.0)), "daily_limit_cny")
                    gb["monthly_limit_cny"] = store.validate_nonnegative_float(data.get("monthly_limit_cny", gb.get("monthly_limit_cny", 300.0)), "monthly_limit_cny")
                    gb["default_model_limit_cny"] = max(1.0, store.validate_nonnegative_float(data.get("default_model_limit_cny", gb.get("default_model_limit_cny", 50.0)), "default_model_limit_cny"))
                    gb["default_stage_limit_cny"] = store.validate_nonnegative_float(data.get("default_stage_limit_cny", gb.get("default_stage_limit_cny", 5.0)), "default_stage_limit_cny")
                    gb["warn_pct"] = max(10, min(99, int(data.get("warn_pct", gb.get("warn_pct", 80)))))
                except (TypeError, ValueError) as e:
                    return self._send_json(400, {"ok": False, "error": str(e)})
                gb["hard_stop_on_limit"] = bool(data.get("hard_stop_on_limit", gb.get("hard_stop_on_limit", True)))
                store.save_config(cfg)
            return self._send_json(200, {"ok": True})

        if path == "/api/agent/save":
            aid = str(data.get("id") or "").strip().lower()
            if not aid:
                return self._send_json(400, {"ok": False, "error": "缺少 API 标识 id"})
            with _CONFIG_LOCK:
                cfg = store.load_config()
                agents = cfg.setdefault("agents", {})
                cur = dict(agents.get(aid) or {})
                cur["display_name"] = str(data.get("display_name") or cur.get("display_name") or aid).strip()
                cur["provider"] = str(data.get("provider") or cur.get("provider") or "custom").strip()
                cur["transport"] = str(data.get("transport") or cur.get("transport") or "openai_api").strip()
                cur["enabled"] = bool(data.get("enabled", cur.get("enabled", True)))
                if cur["transport"] == "openai_api":
                    try:
                        price_in = store.validate_nonnegative_float(data.get("price_in_per_1m_cny", cur.get("price_in_per_1m_cny", 2.0)), "price_in_per_1m_cny")
                        price_out = store.validate_nonnegative_float(data.get("price_out_per_1m_cny", cur.get("price_out_per_1m_cny", 8.0)), "price_out_per_1m_cny")
                        raw_max_tokens = data.get("max_tokens", cur.get("max_tokens", 32768))
                        if isinstance(raw_max_tokens, bool) or not isinstance(raw_max_tokens, int) or raw_max_tokens <= 0:
                            raise ValueError("max_tokens 必须是正整数")
                    except ValueError as e:
                        return self._send_json(400, {"ok": False, "error": str(e)})
                    if data.get("base_url") is not None:
                        cur["base_url"] = str(data.get("base_url") or "").strip().rstrip("/")
                    cur["model"] = str(data.get("model") or cur.get("model") or "").strip()
                    cur["price_in_per_1m_cny"] = price_in
                    cur["price_out_per_1m_cny"] = price_out
                    if "usage_limit_cny" in data:
                        cur["usage_limit_cny"] = max(0.0, float(data.get("usage_limit_cny") or 0.0))
                    cur["daily_limit_cny"] = max(0.0, float(data.get("daily_limit_cny", cur.get("daily_limit_cny", 10.0))))
                    cur["monthly_limit_cny"] = max(0.0, float(data.get("monthly_limit_cny", cur.get("monthly_limit_cny", cur["daily_limit_cny"] * 15.0))))
                    cur["warn_pct"] = max(10, min(99, int(data.get("warn_pct", cur.get("warn_pct", 80)))))
                    cur["hard_stop"] = bool(data.get("hard_stop", cur.get("hard_stop", True)))
                    if "fallback_agent_id" in data:
                        cur["fallback_agent_id"] = str(data.get("fallback_agent_id") or "").strip()
                    cur["max_tokens"] = raw_max_tokens
                    cur["timeout_sec"] = max(15, int(data.get("timeout_sec", cur.get("timeout_sec", 600))))
                    if "system_prompt" in data:
                        cur["system_prompt"] = str(data.get("system_prompt") or "")
                    new_key = str(data.get("api_key") or "").strip()
                    if new_key:
                        store.set_agent_secret(aid, new_key)
                agents[aid] = cur
                store.save_config(cfg)
                return self._send_json(200, {"ok": True, "id": aid})

        if path == "/api/agent/delete":
            aid = str(data.get("id") or "").strip().lower()
            with _CONFIG_LOCK:
                cfg = store.load_config()
                if aid in (cfg.get("agents") or {}):
                    del cfg["agents"][aid]
                    store.save_config(cfg)
                    store.set_agent_secret(aid, "")
            return self._send_json(200, {"ok": True})

        if path == "/api/agent/test":
            aid = str(data.get("id") or "").strip().lower()
            return self._send_json(200, store.test_api_connection(aid))

        if path == "/api/agent/test_inline":
            aid = str(data.get("id") or "inline_test").strip().lower()
            cfg = store.load_config()
            api_key = str(data.get("api_key") or "").strip()
            try:
                base_url = store.validate_base_url(data.get("base_url"))
                if not api_key and aid in (cfg.get("agents") or {}):
                    acfg = cfg["agents"][aid]
                    # 已存密钥只能发往该节点配置的地址，不能借助测试接口外发到任意 URL。
                    if base_url != store.validate_base_url(store.build_base_url(acfg)):
                        return self._send_json(400, {"ok": False, "error": "使用已存密钥时，测试地址必须与节点配置地址一致"})
                    api_key = store.resolve_api_key(aid, acfg)
                price_in = float(data.get("price_in_per_1m_cny") or 0.0)
                price_out = float(data.get("price_out_per_1m_cny") or 0.0)
            except (TypeError, ValueError) as e:
                return self._send_json(400, {"ok": False, "error": str(e)})
            res = store.test_inline_connection(
                base_url=base_url,
                model=str(data.get("model") or ""),
                api_key=api_key,
                price_in=price_in,
                price_out=price_out,
                agent_id=aid,
                cfg=cfg,
            )
            return self._send_json(200, res)

        if path == "/api/estimate":
            aid = str(data.get("id") or "").strip().lower()
            cfg = store.load_config()
            acfg = (cfg.get("agents") or {}).get(aid)
            if not isinstance(acfg, dict):
                return self._send_json(400, {"ok": False, "error": "未找到该 API"})
            doc_path = str(data.get("doc_path") or "").strip()
            sample_chars = int(data.get("chars") or 0)
            rounds = max(1, int(data.get("rounds") or 1))
            if doc_path and Path(doc_path).is_file():
                text = Path(doc_path).read_text(encoding="utf-8", errors="ignore")
            else:
                text = "中文" * max(1, sample_chars // 2)
            est = store.estimate_request_cost(acfg, text, str(acfg.get("system_prompt") or ""), rounds=rounds)
            return self._send_json(200, {"ok": True, "estimate": est})

        if path == "/api/relay/mode":
            mode = str(data.get("mode") or "active").strip().lower()
            if mode not in ("active", "pause_api", "pause_all"):
                return self._send_json(400, {"ok": False, "error": "无效的运行模式"})
            active_dir = _active_relay_dir()
            p_all = active_dir / "PAUSE"
            p_api = active_dir / "PAUSE_API"
            p_root_api = ROOT_DIR / "PAUSE_API"
            if mode == "pause_all":
                p_all.write_text(f"paused_at={store.now_iso()}\n", encoding="utf-8")
            elif mode == "pause_api":
                if p_all.exists():
                    p_all.unlink()
                p_api.write_text(f"paused_api_at={store.now_iso()}\n", encoding="utf-8")
                p_root_api.write_text(f"paused_api_at={store.now_iso()}\n", encoding="utf-8")
            else:
                for p in (p_all, p_api, p_root_api):
                    if p.exists():
                        p.unlink()
            return self._send_json(200, {"ok": True, "mode": _relay_mode(active_dir)})

        if path == "/api/notify/config":
            with _NOTIFY_CONFIG_LOCK:
                ncfg = _load_notify_config()
                bcfg = ncfg.setdefault("bark", {})
                icfg = ncfg.setdefault("imessage", {})
                rr = ncfg.setdefault("routing_rules", dict(DEFAULT_ROUTING))
                limits = ncfg.setdefault("limits", {})

                if "bark_enabled" in data:
                    bcfg["enabled"] = bool(data["bark_enabled"])
                if "bark_server" in data and str(data["bark_server"]).strip():
                    bcfg["server"] = str(data["bark_server"]).strip().rstrip("/")
                if "bark_group" in data:
                    bcfg["group"] = str(data["bark_group"]).strip() or "AIComms"
                if "bark_sound" in data:
                    bcfg["sound"] = str(data["bark_sound"]).strip() or "alarm"
                new_bkey = str(data.get("bark_key") or "").strip()
                if new_bkey:
                    store.set_agent_secret("bark_key", new_bkey)
                    bcfg["key"] = ""

                if "imessage_enabled" in data:
                    icfg["enabled"] = bool(data["imessage_enabled"])
                if "imessage_recipient" in data:
                    icfg["recipient"] = str(data["imessage_recipient"]).strip()
                if "imessage_read_enabled" in data:
                    icfg["read_enabled"] = bool(data["imessage_read_enabled"])

                for k in ("info_channel", "warn_channel", "urgent_channel", "quiet_start", "quiet_end"):
                    if k in data:
                        rr[k] = str(data[k]).strip()
                if "quiet_enabled" in data:
                    rr["quiet_enabled"] = bool(data["quiet_enabled"])
                if "merge_window_min" in data:
                    rr["merge_window_min"] = max(0, int(data["merge_window_min"]))
                if "daily_cap" in data:
                    cap = max(1, int(data["daily_cap"]))
                    rr["daily_cap"] = cap
                    limits["daily_cap"] = cap

                _save_notify_config(ncfg)
                return self._send_json(200, {"ok": True})

        if path == "/api/notify/test":
            channel = str(data.get("channel") or "bark").strip().lower()
            ts = store.now_iso()
            if channel == "imessage":
                ok, ms, detail = _send_imessage_live("AIComms 测试：iMessage 通知通道已连通。")
                with _ensure_notify_db() as conn:
                    conn.execute(
                        "INSERT INTO messages(created_at,source,title,body,severity,kind,status,bark_ok,imessage_ok,detail,attempts,sent_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (ts, "system", "iMessage 通道测试", f"结果：{detail}（{ms}ms）", "info", "test",
                         "sent" if ok else "failed", 0, 1 if ok else 0, detail, 1, ts),
                    )
                return self._send_json(200, {"ok": ok, "latency_ms": ms, "detail": detail})
            else:
                ok, ms, detail = _send_bark_live("AIComms 通道测试", "Bark 推送已连通，后续预警和待拍板消息将按规则送达。")
                with _ensure_notify_db() as conn:
                    conn.execute(
                        "INSERT INTO messages(created_at,source,title,body,severity,kind,status,bark_ok,imessage_ok,detail,attempts,sent_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (ts, "system", "Bark 通道测试", f"结果：{detail}（{ms}ms）", "info", "test",
                         "sent" if ok else "failed", 1 if ok else 0, 0, detail, 1, ts),
                    )
                return self._send_json(200, {"ok": ok, "latency_ms": ms, "detail": detail})

        if path == "/api/notify/send":
            target = str(data.get("target") or "").strip()
            text = str(data.get("text") or "").strip()
            if not text:
                return self._send_json(400, {"ok": False, "error": "消息内容不能为空"})
            ts = store.now_iso()
            with _ensure_notify_db() as conn:
                cur = conn.execute(
                    "INSERT INTO replies(handle, text, sent_at, seen_at, handled, channel, target_source) "
                    "VALUES('user', ?, ?, ?, 0, 'app', ?)",
                    (text, ts, ts, target),
                )
                rid = int(cur.lastrowid)
            port = int(getattr(self.server, "server_port", 8722) or 8722)
            threading.Thread(
                target=_dispatch_app_message_async,
                args=(rid, target, text, port),
                daemon=True,
            ).start()
            return self._send_json(200, {"ok": True, "id": rid, "target": target})

        if path == "/api/harness":
            with _CONFIG_LOCK:
                cfg = store.load_config()
                h = cfg.setdefault("harness", {"type": "opencode", "enabled": False, "mode": "plan", "workspace": "~", "proxy_port": 8722})
                if "enabled" in data:
                    h["enabled"] = bool(data["enabled"])
                if "mode" in data:
                    m = str(data["mode"] or "plan").strip().lower()
                    h["mode"] = m if m in opencode_bridge.ALLOWED_MODES else "plan"
                if "workspace" in data:
                    ws = str(data["workspace"] or "~").strip() or "~"
                    h["workspace"] = ws
                store.save_config(cfg)
                oc_path = opencode_bridge.write_opencode_config(cfg)
                hs = opencode_bridge.get_harness_settings(cfg)
            return self._send_json(200, {"ok": True, "harness": hs, "opencode_config": str(oc_path)})

        if path == "/api/harness/sync":
            cfg = store.load_config()
            oc_path = opencode_bridge.write_opencode_config(cfg)
            return self._send_json(200, {"ok": True, "harness": opencode_bridge.get_harness_settings(cfg), "opencode_config": str(oc_path)})

        if path == "/api/notify/ack":
            mid = int(data.get("id") or 0)
            if mid > 0:
                with _ensure_notify_db() as conn:
                    conn.execute("UPDATE messages SET status='acked' WHERE id=?", (mid,))
            return self._send_json(200, {"ok": True})

        if path == "/api/notify/delete":
            uid = str(data.get("uid") or "").strip()
            direction = str(data.get("direction") or "").strip().lower()
            raw_id = int(data.get("raw_id") or data.get("id") or 0)
            table = ""
            if uid.startswith("m_"):
                table = "messages"
                try:
                    raw_id = int(uid[2:])
                except Exception:
                    raw_id = 0
            elif uid.startswith("r_"):
                table = "replies"
                try:
                    raw_id = int(uid[2:])
                except Exception:
                    raw_id = 0
            elif direction == "in":
                table = "messages"
            elif direction == "out":
                table = "replies"

            if not table or raw_id <= 0:
                return self._send_json(400, {"ok": False, "error": "缺少有效的消息 ID"})

            with _ensure_notify_db() as conn:
                cur = conn.execute(f"DELETE FROM {table} WHERE id=?", (raw_id,))
                deleted = int(cur.rowcount or 0)
            return self._send_json(200, {"ok": True, "deleted": deleted})

        if path == "/api/notify/reset_chat":
            ts = store.now_iso()
            with _NOTIFY_CONFIG_LOCK:
                ncfg = _load_notify_config()
                ncfg["chat_reset_at"] = ts
                _save_notify_config(ncfg)
            return self._send_json(200, {"ok": True, "chat_reset_at": ts})

        if path == "/api/notify/clear":
            flt = str(data.get("filter") or "all").strip().lower()
            deleted = 0
            with _ensure_notify_db() as conn:
                if flt == "in":
                    deleted += int(conn.execute("DELETE FROM messages").rowcount or 0)
                elif flt == "out":
                    deleted += int(conn.execute("DELETE FROM replies").rowcount or 0)
                elif flt == "ai_chat":
                    deleted += int(conn.execute("DELETE FROM messages WHERE kind='reply'").rowcount or 0)
                    deleted += int(conn.execute("DELETE FROM replies WHERE channel='app'").rowcount or 0)
                elif flt == "pending":
                    deleted += int(
                        conn.execute(
                            "DELETE FROM messages WHERE status IN ('queued', 'sent', 'partial') "
                            "AND severity IN ('warn', 'urgent')"
                        ).rowcount or 0
                    )
                else:
                    deleted += int(conn.execute("DELETE FROM messages").rowcount or 0)
                    deleted += int(conn.execute("DELETE FROM replies").rowcount or 0)
            return self._send_json(200, {"ok": True, "filter": flt, "deleted": deleted})

        if path == "/api/steward/config":
            scfg = imessage_steward.update_steward_config(data)
            return self._send_json(200, {"ok": True, "config": scfg})

        if path == "/api/steward/send":
            text = str(data.get("text") or "").strip()
            media_paths = imessage_steward.normalize_media_paths(data.get("media_paths"))
            if not text and not media_paths:
                return self._send_json(400, {"ok": False, "error": "消息内容和图片不能同时为空"})
            port = int(getattr(self.server, "server_port", 8722) or 8722)
            sync_im = data.get("sync_to_imessage")
            if sync_im is not None:
                sync_im = bool(sync_im)
            req_scope = str(data.get("scope") or "owner").strip().lower()
            if req_scope not in ("owner", "group"):
                req_scope = "owner"
            if bool(data.get("sync", False)):
                res = imessage_steward.handle_steward_turn(
                    text,
                    media_paths=media_paths,
                    channel="app",
                    sync_to_imessage=sync_im,
                    api_port=port,
                    scope=req_scope,
                )
                return self._send_json(200, {"ok": True, "result": res})
            threading.Thread(
                target=imessage_steward.handle_steward_turn,
                kwargs={
                    "text": text,
                    "media_paths": media_paths,
                    "channel": "app",
                    "sync_to_imessage": sync_im,
                    "api_port": port,
                    "scope": req_scope,
                },
                daemon=True,
            ).start()
            return self._send_json(200, {"ok": True, "queued": True})

        if path == "/api/steward/clear":
            res = imessage_steward.clear_steward_chats(
                mode=str(data.get("mode") or "all").strip().lower(),
                scope=str(data.get("scope") or "owner").strip().lower(),
            )
            return self._send_json(200, {"ok": True, **res})

        if path == "/api/steward/memory/save":
            content = str(data.get("content") or "").strip()
            if not content:
                return self._send_json(400, {"ok": False, "error": "记忆内容不能为空"})
            mem = imessage_steward.upsert_steward_memory(
                content=content,
                category=str(data.get("category") or "preference"),
                memory_key=str(data.get("memory_key") or ""),
                source_channel=str(data.get("source_channel") or "app"),
                scope=str(data.get("scope") or "owner").strip().lower(),
            )
            return self._send_json(200, {"ok": True, "memory": mem})

        if path == "/api/steward/memory/delete":
            clear_all = bool(data.get("clear_all", False))
            raw_id = data.get("id")
            mem_id = int(raw_id) if raw_id is not None and str(raw_id).isdigit() else None
            raw_scope = data.get("scope")
            del_scope = str(raw_scope).strip().lower() if raw_scope is not None else ("owner" if clear_all else None)
            res = imessage_steward.delete_steward_memory(memory_id=mem_id, clear_all=clear_all, scope=del_scope)
            code = 200 if res.get("ok") else 400
            return self._send_json(code, res)

        if path == "/api/peekaboo/see":
            import peekaboo_bridge

            raw_wid = data.get("window_id")
            wid = int(raw_wid) if raw_wid is not None and str(raw_wid).isdigit() else None
            res = peekaboo_bridge.see(
                app_name=str(data.get("app_name") or "").strip(),
                mode=str(data.get("mode") or "window").strip(),
                window_id=wid,
                annotate=bool(data.get("annotate", False)),
                no_elements=bool(data.get("no_elements", False)),
                ocr=bool(data.get("ocr", False)),
                fresh=bool(data.get("fresh", False)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/click":
            import peekaboo_bridge

            raw_wid = data.get("window_id")
            wid = int(raw_wid) if raw_wid is not None and str(raw_wid).isdigit() else None
            res = peekaboo_bridge.click(
                element_id=str(data.get("element_id") or "").strip(),
                query=str(data.get("query") or "").strip(),
                app_name=str(data.get("app_name") or "").strip(),
                window_id=wid,
                x=float(data["x"]) if data.get("x") is not None else None,
                y=float(data["y"]) if data.get("y") is not None else None,
                snapshot_id=str(data.get("snapshot_id") or "").strip(),
                foreground=bool(data.get("foreground", False)),
                global_coords=bool(data.get("global_coords", False)),
                double=bool(data.get("double", False)),
                right=bool(data.get("right", False)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/type":
            import peekaboo_bridge

            raw_wid = data.get("window_id")
            wid = int(raw_wid) if raw_wid is not None and str(raw_wid).isdigit() else None
            res = peekaboo_bridge.type_text(
                text=str(data.get("text") or ""),
                app_name=str(data.get("app_name") or "").strip(),
                window_id=wid,
                snapshot_id=str(data.get("snapshot_id") or "").strip(),
                clear=bool(data.get("clear", False)),
                foreground=bool(data.get("foreground", False)),
                accept_dispatched=bool(data.get("accept_dispatched", True)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/paste":
            import peekaboo_bridge

            raw_wid = data.get("window_id")
            wid = int(raw_wid) if raw_wid is not None and str(raw_wid).isdigit() else None
            res = peekaboo_bridge.paste_text(
                text=str(data.get("text") or ""),
                app_name=str(data.get("app_name") or "").strip(),
                window_id=wid,
                foreground=bool(data.get("foreground", True)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/press":
            import peekaboo_bridge

            raw_wid = data.get("window_id")
            wid = int(raw_wid) if raw_wid is not None and str(raw_wid).isdigit() else None
            chords = data.get("chords") or data.get("key") or []
            res = peekaboo_bridge.press_keys(
                chords=chords,
                app_name=str(data.get("app_name") or "").strip(),
                window_id=wid,
                foreground=bool(data.get("foreground", True)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/scroll":
            import peekaboo_bridge

            res = peekaboo_bridge.scroll(
                direction=str(data.get("direction") or "down"),
                amount=int(data.get("amount") or 5),
                app_name=str(data.get("app_name") or "").strip(),
                element_id=str(data.get("element_id") or "").strip(),
                snapshot_id=str(data.get("snapshot_id") or "").strip(),
                x=float(data["x"]) if data.get("x") is not None else None,
                y=float(data["y"]) if data.get("y") is not None else None,
                foreground=bool(data.get("foreground", False)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        if path == "/api/peekaboo/send":
            import peekaboo_bridge

            res = peekaboo_bridge.send_text_to_app(
                app_name=str(data.get("app_name") or "").strip(),
                text=str(data.get("text") or ""),
                send_key=str(data.get("send_key") or "return").strip(),
                focus_x_ratio=float(data.get("focus_x_ratio", 0.58)),
                focus_bottom_offset=int(data.get("focus_bottom_offset", 80)),
                use_ax_first=bool(data.get("use_ax_first", True)),
            )
            return self._send_json(200 if res.get("ok") else 500, res)

        return self._send_json(404, {"ok": False, "error": "not found"})


class _RobustThreadingHTTPServer(ThreadingHTTPServer):
    """请求处理线程内未捕获异常的统一兜底：完整堆栈进轮转日志。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        logger.exception("请求处理未捕获异常 client=%s", client_address)
        super().handle_error(request, client_address)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8722)
    args = ap.parse_args()
    global _SCHEDULE_MANAGER
    _SCHEDULE_MANAGER = task_scheduler.TaskScheduleManager(store.load_config, _poke_relay_wake)
    _SCHEDULE_MANAGER.start()
    if not task_scheduler.APSCHEDULER_AVAILABLE:
        # B15: APScheduler 缺失时不能静默——定时调度与 X 监控自动轮询均已禁用。
        logger.warning("APScheduler 不可用：定时调度与 X 监控自动轮询已禁用，仅保留手动触发接口")
    if task_scheduler.APSCHEDULER_AVAILABLE and _SCHEDULE_MANAGER.scheduler is not None:
        try:
            xcfg = (store.load_config().get("x_monitor") or {})
            if xcfg.get("enabled", True) is not False:
                interval = max(60, int(xcfg.get("poll_interval_seconds") or 600))
                _SCHEDULE_MANAGER.scheduler.add_job(
                    lambda: x_monitor.poll_due_monitors(store.load_config(), 20),
                    trigger=task_scheduler.IntervalTrigger(seconds=interval),
                    id="__x_monitor_due_poll__",
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                )
        except Exception:
            logger.exception("无法启动 X 监控轮询任务")
    httpd = _RobustThreadingHTTPServer(("127.0.0.1", args.port), ApiHandler)
    logger.info("ai-comms-api v2.4 listening on 127.0.0.1:%s (apscheduler=%s)", args.port, task_scheduler.APSCHEDULER_AVAILABLE)
    print(f"ai-comms-api v2.4 listening on 127.0.0.1:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("收到中断信号，关闭 HTTP 服务")
    finally:
        if _SCHEDULE_MANAGER is not None:
            _SCHEDULE_MANAGER.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()
