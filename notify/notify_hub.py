#!/usr/bin/env python3
"""notify-hub · 用户通知中枢（独立常驻服务 v2.1）

所有 AI 通过本机 HTTP 接口投递需要用户处理的事项，服务负责：
去重 → 限额 → 排队 → 双通道（Bark + iMessage，自动带 AI 名前缀）推送 → 留痕
→ 双向回复路由（网页文字回复 + iMessage 回复 + @g/@d 动态默认切换 + 可选 CLI/脚本自动调用回传）。

核心接口（默认 http://127.0.0.1:8721）
    GET  /health                     健康、配额、iMessage 读取权限、路由状态与未读回复统计
    GET  /routing                    查看当前默认 AI、自动调用开关与各 Agent 状态
    POST /routing                    切换默认 AI 或开关自动调用
    POST /push                       投递一条通知（若来源为已注册 AI，自动将默认回复对象切换为它）
    GET  /messages?limit=20          最近消息（支持 ?source=gemini）
    POST /ack                        标记消息已处理 {"id": 12}
    GET  /todo                       待办清单（支持 ?status=pending&source=gemini）
    POST /todo                       新增/更新待办
    POST /todo/done                  完成待办 {"id": "..."}
    GET  /replies                    拉取用户回复（支持 ?source=gemini&unread=1&since_id=0&limit=20）
    POST /replies                    写入一条回复（支持 @g/@d 前缀与可选自动调用）
    POST /replies/ack                AI 标记回复已读 {"id": 5, "by": "gemini"} 或 {"source": "gemini", "all": true}
    GET  /boss?t=<token>             用户手机网页控制台
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from agent_dispatcher import (
    dispatch_reply_async,
    get_display_name,
    is_known_agent,
    parse_at_command,
    resolve_alias,
)
from web_ui import render_boss_page

BJT = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))
import imessage_steward  # noqa: E402

DB_LOCK = threading.RLock()
CONFIG: Dict[str, Any] = {}
START_TS = time.time()

IMESSAGE_READ_STATE: Dict[str, Any] = {
    "status": "disabled",   # disabled / ok / permission_denied / error
    "error": "",
    "last_check": "",
}


# ---------------------------------------------------------------- 基础

def now_bjt() -> datetime:
    return datetime.now(BJT)


def now_iso() -> str:
    return now_bjt().isoformat(timespec="seconds")


def stamp() -> str:
    return now_bjt().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    print(f"[{stamp()}] {msg}", flush=True)


def db_path() -> Path:
    p = Path(CONFIG.get("db_path") or "data/notify.db")
    return p if p.is_absolute() else BASE_DIR / p


def spool_path() -> Path:
    return BASE_DIR / "data" / "spool.jsonl"


def wait_queue_path() -> Path:
    return BASE_DIR / "data" / "wait_queue.json"


def wait_status_path() -> Path:
    return BASE_DIR / "data" / "wait_status.json"


def unread_replies_path() -> Path:
    return BASE_DIR / "data" / "unread_replies.json"


def _atomic_write_json(path: Path, data: Any) -> bool:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as e:
        log(f"写入 {path.name} 失败：{e}")
        return False
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    severity      TEXT NOT NULL DEFAULT 'info',
    kind          TEXT NOT NULL DEFAULT 'alert',
    dedup_key     TEXT,
    fingerprint   TEXT,
    status        TEXT NOT NULL DEFAULT 'queued',   -- queued/sent/partial/failed/deduped/capped/acked
    bark_ok       INTEGER DEFAULT 0,
    imessage_ok   INTEGER DEFAULT 0,
    detail        TEXT DEFAULT '',
    attempts      INTEGER DEFAULT 0,
    sent_at       TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_msg_created ON messages(created_at);
CREATE INDEX IF NOT EXISTS idx_msg_status ON messages(status);
CREATE INDEX IF NOT EXISTS idx_msg_source ON messages(source);
CREATE INDEX IF NOT EXISTS idx_msg_source_created ON messages(source, created_at);
CREATE INDEX IF NOT EXISTS idx_msg_quota ON messages(created_at, status);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    source       TEXT NOT NULL DEFAULT 'boss',
    target       TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending/running/done/failed
    result       TEXT DEFAULT '',
    claimed_by   TEXT DEFAULT '',
    updated_at   TEXT NOT NULL,
    lease_until  TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_target ON tasks(status, target);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at);

CREATE TABLE IF NOT EXISTS todos (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    detail      TEXT DEFAULT '',
    action      TEXT DEFAULT '',
    severity    TEXT DEFAULT 'warn',
    status      TEXT DEFAULT 'pending',   -- pending/done/parked
    due_at      TEXT DEFAULT '',
    source      TEXT DEFAULT 'system',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS replies (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_rowid        INTEGER UNIQUE,
    handle           TEXT NOT NULL,
    text             TEXT NOT NULL,
    sent_at          TEXT NOT NULL,
    seen_at          TEXT NOT NULL,
    handled          INTEGER DEFAULT 0,
    channel          TEXT NOT NULL DEFAULT 'imessage',
    target_source    TEXT DEFAULT '',
    reply_to_msg_id  INTEGER DEFAULT NULL,
    reply_to_todo_id TEXT DEFAULT '',
    acked_at         TEXT DEFAULT '',
    acked_by         TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS waits (
    id               TEXT PRIMARY KEY,
    source           TEXT NOT NULL,
    chat_title       TEXT DEFAULT '',
    title            TEXT NOT NULL,
    body             TEXT NOT NULL,
    severity         TEXT DEFAULT 'warn',
    nudge_after_sec  INTEGER DEFAULT 300,
    expire_after_sec INTEGER DEFAULT 14400,
    status           TEXT NOT NULL DEFAULT 'waiting',
    created_at       TEXT NOT NULL,
    nudged_at        TEXT DEFAULT '',
    resolved_at      TEXT DEFAULT '',
    msg_id           INTEGER DEFAULT NULL,
    reply_id         INTEGER DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS idx_waits_status ON waits(status);

CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init_db() -> None:
    with DB_LOCK, connect() as conn:
        conn.executescript(SCHEMA)
        _ensure_column(conn, "messages", "session_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "messages", "chat_title", "TEXT DEFAULT ''")
        _ensure_column(conn, "todos", "source", "TEXT DEFAULT 'system'")
        _ensure_column(conn, "replies", "channel", "TEXT NOT NULL DEFAULT 'imessage'")
        _ensure_column(conn, "replies", "target_source", "TEXT DEFAULT ''")
        _ensure_column(conn, "replies", "target_chat_title", "TEXT DEFAULT ''")
        _ensure_column(conn, "replies", "reply_to_msg_id", "INTEGER DEFAULT NULL")
        _ensure_column(conn, "replies", "reply_to_todo_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "replies", "acked_at", "TEXT DEFAULT ''")
        _ensure_column(conn, "replies", "acked_by", "TEXT DEFAULT ''")
        # 兼容尚未包含 tasks 表的旧库，并补齐后续新增的任务字段。
        _ensure_column(conn, "tasks", "created_at", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tasks", "source", "TEXT NOT NULL DEFAULT 'boss'")
        _ensure_column(conn, "tasks", "target", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tasks", "text", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tasks", "status", "TEXT NOT NULL DEFAULT 'pending'")
        _ensure_column(conn, "tasks", "result", "TEXT DEFAULT ''")
        _ensure_column(conn, "tasks", "claimed_by", "TEXT DEFAULT ''")
        _ensure_column(conn, "tasks", "updated_at", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "tasks", "lease_until", "TEXT DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status_target ON tasks(status, target)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_replies_target ON replies(target_source, handled)")
        # 兼容旧库已有 waits 表时补齐新字段
        _ensure_column(conn, "waits", "chat_title", "TEXT DEFAULT ''")
        _ensure_column(conn, "waits", "severity", "TEXT DEFAULT 'warn'")
        _ensure_column(conn, "waits", "nudge_after_sec", "INTEGER DEFAULT 300")
        _ensure_column(conn, "waits", "expire_after_sec", "INTEGER DEFAULT 14400")
        _ensure_column(conn, "waits", "nudged_at", "TEXT DEFAULT ''")
        _ensure_column(conn, "waits", "resolved_at", "TEXT DEFAULT ''")
        _ensure_column(conn, "waits", "msg_id", "INTEGER DEFAULT NULL")
        _ensure_column(conn, "waits", "reply_id", "INTEGER DEFAULT NULL")


def _kv_get(key: str) -> Optional[str]:
    with DB_LOCK, connect() as conn:
        row = conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return str(row["v"]) if row and row["v"] is not None else None


def _kv_set(key: str, val: str) -> None:
    with DB_LOCK, connect() as conn:
        conn.execute(
            "INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (key, val),
        )


# ---------------------------------------------------------------- 路由与可选自动调用状态

def get_active_default_agent() -> str:
    dcfg = CONFIG.get("dispatch") or {}
    cfg_default = resolve_alias(str(dcfg.get("default_agent") or "doubao"), CONFIG) or "doubao"
    saved = _kv_get("active_default_agent")
    if saved:
        return resolve_alias(saved, CONFIG) or cfg_default
    return cfg_default


def set_active_default_agent(agent: str, reason: str = "") -> str:
    canonical = resolve_alias(agent, CONFIG) or "doubao"
    prev = get_active_default_agent()
    _kv_set("active_default_agent", canonical)
    if canonical != prev or reason:
        log(f"默认 AI 切换：{prev} → {canonical}" + (f"（{reason}）" if reason else ""))
    return canonical


def get_active_chat_title(agent: str = "") -> str:
    if agent:
        canonical = resolve_alias(agent, CONFIG)
        return (_kv_get(f"active_chat_title::{canonical}") or "").strip()
    active = get_active_default_agent()
    return (_kv_get(f"active_chat_title::{active}") or _kv_get("active_chat_title") or "").strip()


def set_active_chat_title(agent: str, chat_title: str) -> str:
    clean = str(chat_title or "").strip()[:60]
    if not clean:
        return ""
    canonical = resolve_alias(agent, CONFIG)
    _kv_set("active_chat_title", clean)
    if canonical:
        _kv_set(f"active_chat_title::{canonical}", clean)
    return clean


def is_dispatch_enabled() -> bool:
    saved = _kv_get("dispatch_enabled")
    if saved in ("0", "1"):
        return saved == "1"
    return bool((CONFIG.get("dispatch") or {}).get("enabled", False))


def set_dispatch_enabled(enabled: bool) -> bool:
    _kv_set("dispatch_enabled", "1" if enabled else "0")
    log(f"自动调用总开关 → {'开启' if enabled else '关闭'}")
    return enabled


def get_agent_enabled_override(agent: str) -> Optional[bool]:
    saved = _kv_get(f"agent_enabled::{agent}")
    if saved in ("0", "1"):
        return saved == "1"
    return None


def set_agent_enabled_override(agent: str, enabled: bool) -> bool:
    canonical = resolve_alias(agent, CONFIG)
    _kv_set(f"agent_enabled::{canonical}", "1" if enabled else "0")
    log(f"Agent [{canonical}] 自动调用 → {'开启' if enabled else '关闭'}")
    return enabled


def get_routing_state() -> Dict[str, Any]:
    dcfg = CONFIG.get("dispatch") or {}
    agents_cfg = dcfg.get("agents") or {}
    agents_out: Dict[str, Any] = {}
    for name, acfg in agents_cfg.items():
        if not isinstance(acfg, dict):
            continue
        ov = get_agent_enabled_override(name)
        enabled = bool(acfg.get("enabled", False)) if ov is None else ov
        atype = str(acfg.get("type") or "command").strip().lower()
        if atype == "command":
            ready = bool(acfg.get("command") or [])
        elif atype == "queue_only":
            ready = False
        else:
            ready = True
        agents_out[name] = {
            "display_name": get_display_name(name, CONFIG),
            "enabled": enabled,
            "ready": ready,
            "type": atype,
            "chat_title": get_active_chat_title(name),
        }
    active = get_active_default_agent()
    return {
        "active_default_agent": active,
        "active_default_display": get_display_name(active, CONFIG),
        "active_chat_title": get_active_chat_title(active),
        "dispatch_enabled": is_dispatch_enabled(),
        "sticky_default": bool(dcfg.get("sticky_default", True)),
        "reply_channel": str(dcfg.get("reply_channel") or "imessage"),
        "agents": agents_out,
    }


# ---------------------------------------------------------------- 鉴权

def _is_localhost(addr: str) -> bool:
    return addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost")


def _extract_token(headers: Any, query: Dict[str, List[str]], body: Optional[Dict[str, Any]] = None) -> str:
    auth_hdr = str(headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    x_tok = str(headers.get("X-Notify-Token") or "").strip()
    if x_tok:
        return x_tok
    q_tok = (query.get("t") or [""])[0].strip()
    if q_tok:
        return q_tok
    if body and body.get("t"):
        return str(body.get("t")).strip()
    return ""


def check_auth(client_ip: str, headers: Any, query: Dict[str, List[str]],
               body: Optional[Dict[str, Any]] = None, force_token: bool = False) -> bool:
    token = str(CONFIG.get("token") or "").strip()
    if not token:
        return True
    auth_cfg = CONFIG.get("auth") or {}
    allow_local = bool(auth_cfg.get("allow_localhost_without_token", True))
    require_remote = bool(auth_cfg.get("require_token_for_remote", True))

    if not force_token and _is_localhost(client_ip) and allow_local:
        return True
    if not force_token and not require_remote:
        return True
    provided = _extract_token(headers, query, body)
    return bool(provided) and hmac.compare_digest(provided, token)


# ---------------------------------------------------------------- 推送通道

def _format_sender_label(source: str, chat_title: str = "") -> str:
    disp = get_display_name(source, CONFIG) if source else ""
    ct = str(chat_title or "").strip()
    if disp and ct:
        return f"{disp} {ct}"
    return disp or ct


def _prefix_with_name(source: str, text: str, chat_title: str = "") -> str:
    label = _format_sender_label(source, chat_title)
    if not label:
        return text
    if text.startswith(f"{label}：") or text.startswith(f"{label}:"):
        return text
    return f"{label}：{text}"


def _resolve_bark_key(cfg: Dict[str, Any]) -> str:
    sec_path = BASE_DIR.parent / ".secrets.json"
    if sec_path.exists():
        try:
            sec = json.loads(sec_path.read_text(encoding="utf-8"))
            if isinstance(sec, dict) and str(sec.get("bark_key") or "").strip():
                return str(sec["bark_key"]).strip()
        except Exception:
            pass
    return str(cfg.get("key") or "").strip()


def send_bark(title: str, body: str, msg_id: Optional[int] = None, source: str = "", chat_title: str = "") -> Tuple[bool, str]:
    cfg = CONFIG.get("bark") or {}
    if not cfg.get("enabled"):
        return False, "未开启"
    key = _resolve_bark_key(cfg)
    if not key:
        return False, "未配置 key"
    server = str(cfg.get("server") or "https://api.day.app").rstrip("/")
    url = f"{server}/{key}"
    full_title = _prefix_with_name(source, title, chat_title=chat_title) if (source or chat_title) else title
    payload: Dict[str, Any] = {
        "title": full_title[:120],
        "body": body[:1600],
        "group": str(cfg.get("group") or "用户待办"),
        "level": str(cfg.get("level") or "timeSensitive"),
        "isArchive": 1,
    }
    base_url = str(CONFIG.get("public_base_url") or "").rstrip("/")
    token = str(CONFIG.get("token") or "")
    if base_url:
        payload["url"] = f"{base_url}/boss?t={token}"
    sound = str(cfg.get("sound") or "")
    if sound and sound != "silence":
        payload["sound"] = sound
    if payload["level"] == "critical":
        payload["volume"] = 8
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", errors="ignore")
        try:
            result = json.loads(raw)
        except (TypeError, ValueError):
            return False, f"HTTP {status} 非 JSON 响应：{raw[:80]}"
        ok = isinstance(result, dict) and result.get("code") == 200
        return ok, f"HTTP {status} {raw[:80]}"
    except Exception as e:
        return False, str(e)[:160]


IMESSAGE_SCRIPT = (
    'on run argv\n'
    '  set targetHandle to item 1 of argv\n'
    '  set msgBody to item 2 of argv\n'
    '  tell application "Messages"\n'
    '    set targetService to 1st account whose service type = iMessage\n'
    '    set targetBuddy to participant targetHandle of targetService\n'
    '    send msgBody to targetBuddy\n'
    '  end tell\n'
    'end run\n'
)


def _send_imessage_raw(text: str, media_paths: Optional[List[str]] = None) -> Tuple[bool, str]:
    cfg = CONFIG.get("imessage") or {}
    if not cfg.get("enabled"):
        return False, "未开启"
    recipient = str(cfg.get("recipient") or "").strip()
    if not recipient:
        return False, "未配置接收人"
    if media_paths:
        ok, _, detail = imessage_steward.send_imessage_media(text, media_paths=media_paths, recipient=recipient, ncfg=CONFIG)
        return ok, detail
    try:
        res = subprocess.run(
            ["/usr/bin/osascript", "-", recipient, text],
            input=IMESSAGE_SCRIPT, text=True, capture_output=True, timeout=25,
        )
        if res.returncode == 0:
            return True, "已发送"
        return False, (res.stderr or res.stdout or "osascript error").strip()[:200]
    except Exception as e:
        return False, str(e)[:160]


def send_imessage(title: str, body: str, msg_id: Optional[int] = None, source: str = "", chat_title: str = "", media_paths: Optional[List[str]] = None) -> Tuple[bool, str]:
    scfg = imessage_steward.get_steward_config(CONFIG)
    if scfg.get("enabled") and scfg.get("proxy_forward_enabled") and str(source or "").strip() not in ("steward", "imessage_steward"):
        im_cfg = CONFIG.get("imessage") or {}
        if not im_cfg.get("enabled"):
            return False, "未开启"
        label = _format_sender_label(source, chat_title) or "系统"
        fwd = imessage_steward.record_proxy_forward(
            source=label,
            title=title,
            body=body,
            media_paths=media_paths,
            msg_id=msg_id,
            send_to_imessage=True,
            db_path=db_path(),
        )
        return bool(fwd.get("imessage_ok")), str(fwd.get("imessage_detail") or "代理转发")
    label = _format_sender_label(source, chat_title) or "系统"
    if title and title != body:
        text = f"{label}：{title}\n{body}".strip()
    else:
        text = f"{label}：{body}".strip()
    return _send_imessage_raw(text, media_paths=media_paths)


def send_imessage_chat(source: str, body: str, chat_title: str = "", media_paths: Optional[List[str]] = None) -> Tuple[bool, str]:
    """直接发一条带 AI 名与对话窗口前缀的 iMessage 对话回复（不占每日告警配额）。"""
    scfg = imessage_steward.get_steward_config(CONFIG)
    clean_body = str(body or "").strip()
    if scfg.get("enabled") and scfg.get("proxy_forward_enabled") and str(source or "").strip() not in ("steward", "imessage_steward", "system"):
        im_cfg = CONFIG.get("imessage") or {}
        if not im_cfg.get("enabled"):
            return False, "未开启"
        label = _format_sender_label(source, chat_title) or source
        fwd = imessage_steward.record_proxy_forward(
            source=label,
            title="",
            body=clean_body,
            media_paths=media_paths,
            send_to_imessage=True,
            db_path=db_path(),
        )
        return bool(fwd.get("imessage_ok")), str(fwd.get("imessage_detail") or "代理转发")
    return _send_imessage_raw(_prefix_with_name(source, clean_body, chat_title=chat_title), media_paths=media_paths)


def send_agent_reply_back(agent: str, reply_body: str, chat_title: str = "") -> None:
    channel = str((CONFIG.get("dispatch") or {}).get("reply_channel") or "imessage").strip().lower()
    if channel == "web":
        return
    if channel in ("imessage", "both"):
        send_imessage_chat(agent, reply_body, chat_title=chat_title)
    if channel == "both":
        send_bark("自动回复", reply_body, source=agent, chat_title=chat_title)


def dispatch(title: str, body: str, msg_id: Optional[int] = None, source: str = "", chat_title: str = "") -> Dict[str, Any]:
    bark_ok, bark_msg = send_bark(title, body, msg_id=msg_id, source=source, chat_title=chat_title)
    im_ok, im_msg = send_imessage(title, body, msg_id=msg_id, source=source, chat_title=chat_title)
    return {
        "bark": {"ok": bark_ok, "msg": bark_msg},
        "imessage": {"ok": im_ok, "msg": im_msg},
    }


# ---------------------------------------------------------------- 入库、限额与离线补发

QUOTA_STATUSES = ("queued", "sent", "partial", "acked", "failed")


def fingerprint(title: str, body: str) -> str:
    return hashlib.sha1(f"{title}|{body}".encode("utf-8")).hexdigest()[:12]


def today_str() -> str:
    return now_bjt().strftime("%Y-%m-%d")


def enqueue(source: str, title: str, body: str, severity: str = "info",
            dedup_key: Optional[str] = None, kind: str = "alert", session_id: str = "",
            chat_title: str = "") -> Dict[str, Any]:
    source = str(source or "unknown").strip() or "unknown"
    title, body = str(title).strip(), str(body).strip()
    session_id = str(session_id or "").strip()
    chat_title = str(chat_title or "").strip()[:60]
    if not title:
        return {"ok": False, "error": "title 不能为空"}
    if not body:
        body = title

    limits = CONFIG.get("limits") or {}
    daily_cap = int(limits.get("daily_cap") or 12)
    hourly_cap = int(limits.get("per_source_hourly") or 30)
    dedup_window = int(limits.get("dedup_window_sec") or 43200)
    fp = fingerprint(title, body)
    ts = now_iso()

    with DB_LOCK, connect() as conn:
        if dedup_key:
            row = conn.execute(
                "SELECT id, status, created_at FROM messages "
                "WHERE dedup_key=? AND fingerprint=? ORDER BY id DESC LIMIT 1",
                (dedup_key, fp),
            ).fetchone()
            if row and row["status"] not in ("capped", "deduped"):
                age = (now_bjt() - datetime.fromisoformat(row["created_at"])).total_seconds()
                if age < dedup_window:
                    return {"ok": True, "deduped": True, "id": row["id"], "window_left_sec": int(dedup_window - age)}

        placeholders = ",".join("?" for _ in QUOTA_STATUSES)
        sent_today = conn.execute(
            f"SELECT COUNT(*) c FROM messages WHERE substr(created_at,1,10)=? AND status IN ({placeholders})",
            (today_str(),) + QUOTA_STATUSES,
        ).fetchone()["c"]
        if sent_today >= daily_cap:
            cur = conn.execute(
                "INSERT INTO messages(created_at,source,title,body,severity,kind,dedup_key,fingerprint,status,detail,chat_title) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (ts, source, title, body, severity, kind, dedup_key, fp, "capped", f"日上限 {daily_cap} 已达", chat_title),
            )
            return {"ok": True, "id": cur.lastrowid, "suppressed": "daily_cap"}

        recent = conn.execute(
            f"SELECT COUNT(*) c FROM messages WHERE source=? AND created_at>=? AND status IN ({placeholders})",
            (source, (now_bjt() - timedelta(hours=1)).isoformat(timespec="seconds")) + QUOTA_STATUSES,
        ).fetchone()["c"]
        if recent >= hourly_cap:
            cur = conn.execute(
                "INSERT INTO messages(created_at,source,title,body,severity,kind,dedup_key,fingerprint,status,detail,chat_title) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (ts, source, title, body, severity, kind, dedup_key, fp, "capped", f"单来源小时上限 {hourly_cap} 已达", chat_title),
            )
            return {"ok": True, "id": cur.lastrowid, "suppressed": "source_hourly_cap"}

        cur = conn.execute(
            "INSERT INTO messages(created_at,source,title,body,severity,kind,dedup_key,fingerprint,status,session_id,chat_title) "
            "VALUES(?,?,?,?,?,?,?,?, 'queued', ?, ?)",
            (ts, source, title, body, severity, kind, dedup_key, fp, session_id, chat_title),
        )
        result = {"ok": True, "id": cur.lastrowid, "queued": True, "chat_title": chat_title}

    # 只有真正入队后才切换 sticky 默认；去重、限额抑制和失败均不能改变路由。
    dcfg = CONFIG.get("dispatch") or {}
    if dcfg.get("sticky_default", True):
        known = is_known_agent(source, CONFIG)
        if known:
            reason = f"收到 {get_display_name(known, CONFIG)} {chat_title} 推送".strip()
            set_active_default_agent(known, reason=reason)
            if chat_title:
                set_active_chat_title(known, chat_title)
    return result


def _sync_wait_status_file() -> None:
    with DB_LOCK, connect() as conn:
        rows = conn.execute(
            "SELECT * FROM waits WHERE status IN ('waiting','nudged') ORDER BY created_at DESC"
        ).fetchall()
    _atomic_write_json(wait_status_path(), {
        "updated_at": now_iso(),
        "active_count": len(rows),
        "items": [dict(r) for r in rows],
    })


def _sync_unread_replies_file() -> None:
    with DB_LOCK, connect() as conn:
        unread_count = int(conn.execute("SELECT COUNT(*) FROM replies WHERE handled=0").fetchone()[0])
        rows = conn.execute(
            "SELECT * FROM replies WHERE handled=0 ORDER BY id DESC LIMIT 50"
        ).fetchall()
    _atomic_write_json(unread_replies_path(), {
        "updated_at": now_iso(),
        "unread_count": unread_count,
        "items": [dict(r) for r in rows],
    })


def start_wait(
    source: str,
    title: str,
    body: str = "",
    chat_title: str = "",
    severity: str = "warn",
    nudge_after_sec: int = 300,
    expire_after_sec: int = 14400,
    wait_id: str = "",
) -> Dict[str, Any]:
    source = resolve_alias(str(source or "unknown").strip(), CONFIG) or "unknown"
    title = str(title or "").strip()
    body = str(body or "").strip() or title
    chat_title = str(chat_title or "").strip()[:60]
    if not title:
        return {"ok": False, "error": "title 不能为空"}
    nudge_sec = max(0, int(nudge_after_sec if nudge_after_sec is not None else 300))
    expire_sec = max(nudge_sec + 60, int(expire_after_sec if expire_after_sec is not None else 14400))
    wid = str(wait_id or "").strip() or f"w_{time.time_ns()}_{os.getpid()}_{threading.get_ident()}"
    ts = now_iso()
    with DB_LOCK, connect() as conn:
        conn.execute(
            "INSERT INTO waits(id,source,chat_title,title,body,severity,nudge_after_sec,expire_after_sec,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?, 'waiting', ?) "
            "ON CONFLICT(id) DO UPDATE SET source=excluded.source, chat_title=excluded.chat_title, "
            "title=excluded.title, body=excluded.body, severity=excluded.severity, "
            "nudge_after_sec=excluded.nudge_after_sec, expire_after_sec=excluded.expire_after_sec, "
            "status='waiting', created_at=excluded.created_at, nudged_at='', resolved_at='', msg_id=NULL, reply_id=NULL",
            (wid, source, chat_title, title, body, str(severity or "warn"), nudge_sec, expire_sec, ts),
        )
    _sync_wait_status_file()
    log(f"登记等待回复 {wid} [{source} {chat_title}] {nudge_sec}s 未回则推手机，最长守候 {expire_sec}s")
    return {"ok": True, "id": wid, "source": source, "chat_title": chat_title, "nudge_after_sec": nudge_sec, "expire_after_sec": expire_sec}


def cancel_wait(wait_id: str = "", source: str = "", chat_title: str = "") -> Dict[str, Any]:
    wid = str(wait_id or "").strip()
    src = resolve_alias(str(source or "").strip(), CONFIG)
    ct = str(chat_title or "").strip()
    ts = now_iso()
    with DB_LOCK, connect() as conn:
        if wid:
            cur = conn.execute(
                "UPDATE waits SET status='cancelled', resolved_at=? WHERE id=? AND status IN ('waiting','nudged')",
                (ts, wid),
            )
        elif src and ct:
            cur = conn.execute(
                "UPDATE waits SET status='cancelled', resolved_at=? WHERE source=? AND chat_title=? AND status IN ('waiting','nudged')",
                (ts, src, ct),
            )
        elif src:
            cur = conn.execute(
                "UPDATE waits SET status='cancelled', resolved_at=? WHERE source=? AND status IN ('waiting','nudged')",
                (ts, src),
            )
        else:
            return {"ok": False, "error": "需要 id 或 source"}
        changed = cur.rowcount
    _sync_wait_status_file()
    if changed:
        log(f"取消等待回复 {wid or src}（共 {changed} 条）")
    return {"ok": True, "cancelled": changed}


def drain_wait_queue_file() -> int:
    """消费文件化等待指令；先恢复未完成的 processing 文件，坏项单独保留。"""
    wp = wait_queue_path()
    proc = wp.with_suffix(".processing.json")
    rejected_path = wp.with_suffix(".rejected.json")
    count = 0
    # 一轮最多处理遗留 processing 文件和一份新队列，避免无限循环。
    for _ in range(2):
        if not proc.exists():
            if not wp.exists() or wp.stat().st_size == 0:
                break
            try:
                wp.rename(proc)
            except OSError:
                break
        try:
            raw = json.loads(proc.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                items = raw["items"]
            elif isinstance(raw, list):
                items = raw
            elif isinstance(raw, dict):
                items = [raw]
            else:
                raise ValueError("顶层必须是对象或数组")
        except Exception as e:
            # 整份 JSON 损坏时不能删除唯一副本，留待修复后恢复处理。
            log(f"解析 wait_queue.json 失败，已保留 {proc.name}：{e}")
            break

        rejected: List[Any] = []
        for item in items:
            try:
                if not isinstance(item, dict):
                    raise ValueError("指令必须是对象")
                action = str(item.get("action") or "start").strip().lower()
                if action == "cancel":
                    result = cancel_wait(
                        wait_id=str(item.get("id") or ""),
                        source=str(item.get("source") or ""),
                        chat_title=str(item.get("chat_title") or ""),
                    )
                else:
                    result = start_wait(
                        source=str(item.get("source") or "gemini"),
                        title=str(item.get("title") or ""),
                        body=str(item.get("body") or ""),
                        chat_title=str(item.get("chat_title") or ""),
                        severity=str(item.get("severity") or "warn"),
                        nudge_after_sec=int(item.get("nudge_after_sec", 300)),
                        expire_after_sec=int(item.get("expire_after_sec", 14400)),
                        wait_id=str(item.get("id") or ""),
                    )
                if not result.get("ok"):
                    raise ValueError(str(result.get("error") or "指令执行失败"))
                count += 1
            except Exception as e:
                log(f"wait_queue 单条指令失败，已保留到 {rejected_path.name}：{e}")
                rejected.append(item)
        if rejected:
            old_rejected: List[Any] = []
            try:
                old_raw = json.loads(rejected_path.read_text(encoding="utf-8"))
                if isinstance(old_raw, list):
                    old_rejected = old_raw
            except Exception:
                pass
            if not _atomic_write_json(rejected_path, old_rejected + rejected):
                break
        try:
            proc.unlink()
        except OSError as e:
            log(f"删除已处理 {proc.name} 失败：{e}")
            break
    return count


def process_waits_once() -> None:
    """巡检等待回复项：超时 5 分钟未回推手机，超过 4 小时未回转待办并关闭守候。"""
    now = now_bjt()
    changed = False
    with DB_LOCK, connect() as conn:
        rows = conn.execute(
            "SELECT * FROM waits WHERE status IN ('waiting','nudged') ORDER BY created_at ASC"
        ).fetchall()
    for r in rows:
        try:
            elapsed = (now - datetime.fromisoformat(str(r["created_at"]))).total_seconds()
        except Exception:
            continue
        wid = str(r["id"])
        nudge_sec = int(r["nudge_after_sec"] or 300)
        expire_sec = int(r["expire_after_sec"] or 14400)
        if elapsed >= expire_sec:
            ts = now_iso()
            detail = f"[{r['chat_title']}] {r['body']}" if r["chat_title"] else str(r["body"] or "")
            with DB_LOCK, connect() as conn:
                cur = conn.execute(
                    "UPDATE waits SET status='expired', resolved_at=? "
                    "WHERE id=? AND status IN ('waiting','nudged')",
                    (ts, wid),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO todos(id,title,detail,action,severity,status,due_at,source,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,'pending','',?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET title=excluded.title, detail=excluded.detail, updated_at=excluded.updated_at",
                        (f"wait_{wid}", str(r["title"]), detail, "4小时守候到期未回复，待你方便时处理", str(r["severity"] or "warn"), str(r["source"]), ts, ts),
                    )
                else:
                    continue
            log(f"等待回复 {wid} 已满 {expire_sec}s 守候上限，已转为待办 wait_{wid}")
            changed = True
        elif r["status"] == "waiting" and elapsed >= nudge_sec:
            res = enqueue(
                str(r["source"]),
                str(r["title"]),
                str(r["body"]),
                severity=str(r["severity"] or "warn"),
                dedup_key=f"wait::{wid}",
                kind="nudge",
                chat_title=str(r["chat_title"] or ""),
            )
            # 只有实际入队才能标记 nudged；dedup/capped 结果下轮仍应重新评估。
            if not res.get("queued"):
                continue
            with DB_LOCK, connect() as conn:
                cur = conn.execute(
                    "UPDATE waits SET status='nudged', nudged_at=?, msg_id=? "
                    "WHERE id=? AND status='waiting' AND created_at=?",
                    (now_iso(), res.get("id"), wid, r["created_at"]),
                )
            if cur.rowcount:
                log(f"等待回复 {wid} 超 {nudge_sec}s 未回复 → 已推送手机（msg_id={res.get('id')}）")
                changed = True
    if changed:
        _sync_wait_status_file()


def drain_spool() -> int:
    """将离线通知自动入库；恢复 processing 文件，并将坏行单独保留。"""
    sp = spool_path()
    proc = sp.with_suffix(".processing.jsonl")
    rejected_path = sp.with_suffix(".rejected.jsonl")
    count = 0
    for _ in range(2):
        if not proc.exists():
            if not sp.exists() or sp.stat().st_size == 0:
                break
            try:
                sp.rename(proc)
            except OSError:
                break
        try:
            lines = proc.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError as e:
            log(f"读取 {proc.name} 失败：{e}")
            break

        rejected: List[str] = []
        for line in lines:
            raw_line = line.strip()
            if not raw_line:
                continue
            try:
                item = json.loads(raw_line)
                if not isinstance(item, dict):
                    raise ValueError("通知必须是对象")
                result = enqueue(
                    str(item.get("source") or "spool"),
                    str(item.get("title") or ""),
                    str(item.get("body") or ""),
                    severity=str(item.get("severity") or "info"),
                    dedup_key=(str(item["dedup_key"]) if item.get("dedup_key") else None),
                    kind=str(item.get("kind") or "alert"),
                    session_id=str(item.get("session_id") or ""),
                    chat_title=str(item.get("chat_title") or ""),
                )
                if not result.get("ok"):
                    raise ValueError(str(result.get("error") or "通知入队失败"))
                count += 1
            except Exception as e:
                log(f"spool 单行失败，已保留到 {rejected_path.name}：{e}")
                rejected.append(raw_line)
        if rejected:
            try:
                rejected_path.parent.mkdir(parents=True, exist_ok=True)
                with rejected_path.open("a", encoding="utf-8") as f:
                    for raw_line in rejected:
                        f.write(raw_line + "\n")
            except OSError as e:
                log(f"保存坏行到 {rejected_path.name} 失败：{e}")
                break
        try:
            proc.unlink()
        except OSError as e:
            log(f"删除已处理 {proc.name} 失败：{e}")
            break
    if count:
        log(f"文件投递队列自动入库 {count} 条")
    return count


def worker_loop(stop: threading.Event) -> None:
    log("发送线程启动")
    last_file_scan = 0.0
    while not stop.is_set():
        now_t = time.time()
        if now_t - last_file_scan >= 3:
            last_file_scan = now_t
            try:
                drain_spool()
                drain_wait_queue_file()
                process_waits_once()
            except Exception as e:
                log(f"文件队列/守候巡检异常：{e}")
        stop.wait(1.0)
        try:
            with DB_LOCK, connect() as conn:
                row = conn.execute(
                    "SELECT * FROM messages WHERE status='queued' ORDER BY id LIMIT 1"
                ).fetchone()
            if not row:
                continue
            ctitle = str(row["chat_title"] or "")
            res = dispatch(row["title"], row["body"], msg_id=row["id"], source=row["source"], chat_title=ctitle)
            ok_any = res["bark"]["ok"] or res["imessage"]["ok"]
            status = "sent" if ok_any else "failed"
            if (res["bark"]["ok"] != res["imessage"]["ok"]) and ok_any:
                status = "partial"
            with DB_LOCK, connect() as conn:
                conn.execute(
                    "UPDATE messages SET status=?, bark_ok=?, imessage_ok=?, detail=?, attempts=attempts+1, sent_at=? WHERE id=?",
                    (status, int(res["bark"]["ok"]), int(res["imessage"]["ok"]),
                     json.dumps(res, ensure_ascii=False)[:900], now_iso(), row["id"]),
                )
            log(f"#{row['id']} [{row['source']} {ctitle}] {status} bark={res['bark']['ok']} imessage={res['imessage']['ok']}")
            if status == "failed":
                stop.wait(20)
        except Exception:
            log("worker 异常:\n" + traceback.format_exc()[:800])
            stop.wait(5)


# ---------------------------------------------------------------- 回复入库、路由与可选自动调用

def _ack_reply_internal(reply_id: int, by: str) -> None:
    with DB_LOCK, connect() as conn:
        conn.execute(
            "UPDATE replies SET handled=1, acked_at=?, acked_by=? WHERE id=?",
            (now_iso(), by, int(reply_id)),
        )
    _sync_unread_replies_file()


def record_reply(
    text: str,
    channel: str = "web",
    handle: str = "boss",
    target_source: str = "",
    target_chat_title: str = "",
    reply_to_msg_id: Optional[int] = None,
    reply_to_todo_id: str = "",
    mark_done: bool = False,
    msg_rowid: Optional[int] = None,
    sent_at: Optional[str] = None,
) -> Dict[str, Any]:
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "回复内容不能为空"}

    # 统一解析 @g / @d / @豆包 等前缀（iMessage 和网页端一致）
    at_agent, clean_text, is_switch_only = parse_at_command(text, CONFIG)
    if is_switch_only and at_agent:
        switched = set_active_default_agent(at_agent, reason=f"{channel} 手动切换")
        disp = get_display_name(switched, CONFIG)
        ct = get_active_chat_title(switched)
        label = f"{disp} {ct}".strip()
        if channel == "imessage":
            send_imessage_chat("system", f"已将默认回复目标切换为 {label}（后续直接回复即送给它，切换可用 @d / @g）")
        return {"ok": True, "switched_default": switched, "display_name": disp, "chat_title": ct}

    if at_agent:
        target_source = at_agent
        text = clean_text

    ts_now = now_iso()
    sent_ts = sent_at or ts_now
    target_source = resolve_alias(str(target_source or "").strip(), CONFIG)
    target_chat_title = str(target_chat_title or "").strip()[:60]
    reply_to_todo_id = str(reply_to_todo_id or "").strip()
    context_summary = ""
    session_id = ""

    with DB_LOCK, connect() as conn:
        # 1. 自动补全 target_source、target_chat_title 与 session_id（从关联消息或待办推断）
        if reply_to_msg_id is not None:
            mrow = conn.execute(
                "SELECT source, title, body, session_id, chat_title FROM messages WHERE id=?",
                (int(reply_to_msg_id),),
            ).fetchone()
            if mrow:
                if not target_source:
                    target_source = resolve_alias(str(mrow["source"] or ""), CONFIG)
                if not target_chat_title:
                    target_chat_title = str(mrow["chat_title"] or "").strip()
                session_id = str(mrow["session_id"] or "").strip()
                context_summary = f"[关联通知 #{reply_to_msg_id} · {mrow['title']}]\n{str(mrow['body'] or '')[:300]}"
        if reply_to_todo_id:
            trow = conn.execute("SELECT source, title, detail FROM todos WHERE id=?", (reply_to_todo_id,)).fetchone()
            if trow:
                if not target_source and trow["source"] and trow["source"] != "system":
                    target_source = resolve_alias(str(trow["source"]), CONFIG)
                if not context_summary:
                    context_summary = f"[关联待办 {reply_to_todo_id} · {trow['title']}]\n{str(trow['detail'] or '')[:300]}"

        # 2. 若未显式指定关联对象，仅接受显式 #待办ID，避免普通文本子串误完成待办。
        if not reply_to_todo_id:
            tids = [r["id"] for r in conn.execute("SELECT id FROM todos WHERE status='pending'").fetchall()]
            for tid in sorted(tids, key=len, reverse=True):
                if re.search(rf"(?<!\w)#{re.escape(tid)}(?!\w)", text, re.I):
                    reply_to_todo_id = tid
                    mark_done = True
                    if not target_source:
                        trow = conn.execute("SELECT source FROM todos WHERE id=?", (tid,)).fetchone()
                        if trow and trow["source"] and trow["source"] != "system":
                            target_source = resolve_alias(str(trow["source"]), CONFIG)
                    break

        # 3. 仍无目标来源时，使用当前动态默认 AI 与当前对话窗口
        if not target_source:
            target_source = get_active_default_agent()
        if not target_chat_title:
            target_chat_title = get_active_chat_title(target_source)

        cur = conn.execute(
            "INSERT OR IGNORE INTO replies("
            "msg_rowid, handle, text, sent_at, seen_at, handled, channel, target_source, target_chat_title, reply_to_msg_id, reply_to_todo_id"
            ") VALUES(?,?,?,?,?,0,?,?,?,?,?)",
            (msg_rowid, handle, text, sent_ts, ts_now, channel, target_source, target_chat_title, reply_to_msg_id, reply_to_todo_id),
        )
        if not cur.rowcount:
            return {"ok": True, "duplicate": True}
        rid = int(cur.lastrowid)

        if reply_to_msg_id is not None:
            conn.execute("UPDATE messages SET status='acked' WHERE id=?", (int(reply_to_msg_id),))
        if reply_to_todo_id and mark_done:
            conn.execute("UPDATE todos SET status='done', updated_at=? WHERE id=?", (ts_now, reply_to_todo_id))

        # 4. 只完结与回复存在显式关联的等待守候项。
        # source/chat_title 仅是路由上下文，不能据此批量关闭同来源的其他等待。
        if reply_to_msg_id is not None:
            conn.execute(
                "UPDATE waits SET status='replied', reply_id=?, resolved_at=? "
                "WHERE status IN ('waiting','nudged') AND msg_id=?",
                (rid, ts_now, int(reply_to_msg_id)),
            )
        if reply_to_todo_id.startswith("wait_"):
            conn.execute(
                "UPDATE waits SET status='replied', reply_id=?, resolved_at=? "
                "WHERE status IN ('waiting','nudged') AND id=?",
                (rid, ts_now, reply_to_todo_id[len("wait_"):]),
            )

    _sync_unread_replies_file()
    _sync_wait_status_file()
    log(f"收到回复 #{rid} [{channel} → {target_source or 'all'} {target_chat_title}] {text[:40]}")

    dispatched = dispatch_reply_async(
        agent=target_source,
        reply_id=rid,
        text=text,
        context_summary=context_summary,
        session_id=session_id,
        chat_title=target_chat_title,
        config=CONFIG,
        dispatch_enabled=is_dispatch_enabled(),
        agent_enabled_override=get_agent_enabled_override(target_source),
        base_dir=BASE_DIR,
        log_fn=log,
        ack_fn=_ack_reply_internal,
        send_back_fn=send_agent_reply_back,
        get_default_session_fn=lambda a: _kv_get(f"default_session::{a}") or "",
        save_default_session_fn=lambda a, sid: _kv_set(f"default_session::{a}", sid),
    )

    return {
        "ok": True,
        "id": rid,
        "channel": channel,
        "target_source": target_source,
        "target_chat_title": target_chat_title,
        "reply_to_msg_id": reply_to_msg_id,
        "reply_to_todo_id": reply_to_todo_id,
        "dispatched": dispatched,
    }


# ---------------------------------------------------------------- iMessage 回复接入

def imessage_db_path() -> Path:
    cfg = CONFIG.get("imessage") or {}
    raw = str(cfg.get("db_path") or "~/Library/Messages/chat.db")
    return Path(os.path.expanduser(raw))


def imessage_prefixes() -> List[str]:
    cfg = CONFIG.get("imessage") or {}
    raw = cfg.get("reply_prefixes")
    if isinstance(raw, list) and raw:
        return [str(x) for x in raw if str(x)]
    return ["#", "＃", "回:", "回：", "/r ", "@"]


def _extract_attributed_body(blob: Any) -> str:
    """解析 macOS Ventura/Sonoma/Sequoia+ chat.db 的 attributedBody 二进制正文。"""
    if not blob:
        return ""
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    if not isinstance(blob, (bytes, bytearray)):
        return ""
    marker = b"NSString"
    idx = blob.find(marker)
    if idx < 0:
        return ""
    data = blob[idx + len(marker):]
    plus = data.find(b"+")
    if plus < 0 or plus > 20:
        return ""
    pos = plus + 1
    if pos >= len(data):
        return ""
    first = data[pos]
    # NSKeyedArchiver 的 0x81/0x82/0x83 分别表示随后 1/2/4 字节长度。
    if first == 0x81 and pos + 2 <= len(data):
        length = data[pos + 1]
        start = pos + 2
    elif first == 0x82 and pos + 3 <= len(data):
        length = int.from_bytes(data[pos + 1:pos + 3], "little")
        start = pos + 3
    elif first == 0x83 and pos + 5 <= len(data):
        length = int.from_bytes(data[pos + 1:pos + 5], "little")
        start = pos + 5
    else:
        length = first
        start = pos + 1
    if length <= 0 or start + length > len(data):
        return ""
    return data[start:start + length].decode("utf-8", errors="ignore").strip()


def _row_text(r: Dict[str, Any]) -> str:
    t = str(r.get("t") or "").strip()
    if t:
        return t
    return _extract_attributed_body(r.get("ab"))


def _is_outbound_echo(s: str) -> bool:
    if s.startswith("【") and "】" in s:
        return True
    if re.match(r"^(豆包|GeminiCLI|Gemini|系统|系统核查|iMessage管家|管家|助手)(?:[\s·]+[^\n：:]{1,60})?[：:\n\s·]", s):
        return True
    return False


def _parse_imessage(text: str, prefixes: List[str], require_prefix: bool = True) -> Optional[Tuple[str, Optional[int], str]]:
    """解析 iMessage 文本；返回 (target_source, reply_to_msg_id, clean_text) 或 None。"""
    s = text.strip()
    if not s or _is_outbound_echo(s):
        return None

    # @g / @d / @豆包 等直接交给 record_reply 统一解析（含纯切换指令）
    if s[0] in ("@", "＠"):
        at_agent, _, _ = parse_at_command(s, CONFIG)
        if at_agent:
            return "", None, s

    matched_prefix = None
    for p in prefixes:
        if s.startswith(p):
            matched_prefix = p
            break

    if matched_prefix is None:
        if require_prefix:
            return None
        return "", None, s

    rest = s[len(matched_prefix):].strip()
    if not rest:
        return None

    if matched_prefix in ("#", "＃"):
        m_id = re.match(r"^(\d+)\s+(.+)$", rest, re.S)
        if m_id:
            return "", int(m_id.group(1)), m_id.group(2).strip()
        m_src = re.match(r"^([a-zA-Z][a-zA-Z0-9_-]{1,24})\s+(.+)$", rest, re.S)
        if m_src:
            return resolve_alias(m_src.group(1), CONFIG), None, m_src.group(2).strip()
        return "", None, rest

    if matched_prefix == "@":
        m_src = re.match(r"^([a-zA-Z][a-zA-Z0-9_-]{1,24})[\s:：]+(.+)$", rest, re.S)
        if m_src:
            return resolve_alias(m_src.group(1), CONFIG), None, m_src.group(2).strip()
        return "", None, rest

    m_id = re.match(r"^#?(\d+)\s+(.+)$", rest, re.S)
    if m_id:
        return "", int(m_id.group(1)), m_id.group(2).strip()
    return "", None, rest


def _query_chat_max_rowid(path: Path) -> int:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        row = conn.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()
        return int(row[0] or 0) if row else 0
    finally:
        conn.close()


def _query_replies_python(path: Path, cursor: int) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT m.ROWID rid, m.date d, m.text t, m.attributedBody ab, h.id hid, "
            "MAX(c.guid) AS chat_guid, MAX(c.style) AS chat_style, "
            "GROUP_CONCAT(a.filename, '\n') AS attachments "
            "FROM message m JOIN handle h ON m.handle_id = h.ROWID "
            "LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID "
            "LEFT JOIN chat c ON c.ROWID = cmj.chat_id "
            "LEFT JOIN message_attachment_join maj ON maj.message_id = m.ROWID "
            "LEFT JOIN attachment a ON a.ROWID = maj.attachment_id "
            "WHERE m.is_from_me = 0 AND (m.text IS NOT NULL OR m.attributedBody IS NOT NULL OR a.filename IS NOT NULL) AND m.ROWID > ? "
            "GROUP BY m.ROWID ORDER BY m.ROWID ASC LIMIT 200",
            (cursor,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _query_replies_cli(path: Path, cursor: int) -> List[Dict[str, Any]]:
    sql = (
        "SELECT m.ROWID AS rid, m.date AS d, m.text AS t, h.id AS hid "
        "FROM message m JOIN handle h ON m.handle_id = h.ROWID "
        "WHERE m.is_from_me = 0 AND m.text IS NOT NULL AND m.ROWID > %d "
        "ORDER BY m.ROWID ASC LIMIT 200;" % int(cursor)
    )
    res = subprocess.run(
        ["/usr/bin/sqlite3", "-json", f"file:{path}?mode=ro", sql],
        capture_output=True, text=True, timeout=20,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "sqlite3 失败").strip()[:160])
    out = (res.stdout or "").strip()
    return json.loads(out) if out.startswith("[") else []


def probe_readers() -> Dict[str, Any]:
    path = imessage_db_path()
    cfg = CONFIG.get("imessage") or {}
    handles = {str(h).strip().lower() for h in (cfg.get("reply_handles") or []) if str(h).strip()}
    out: Dict[str, Any] = {}
    try:
        max_id = _query_chat_max_rowid(path)
        out["python"] = "ok"
        out["chat_max_rowid"] = max_id
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            recent = conn.execute(
                "SELECT m.ROWID rid, h.id hid, (m.text IS NOT NULL AND m.text != '') has_text, "
                "(m.attributedBody IS NOT NULL) has_ab "
                "FROM message m LEFT JOIN handle h ON m.handle_id = h.ROWID "
                "WHERE m.is_from_me = 0 ORDER BY m.ROWID DESC LIMIT 5"
            ).fetchall()
            out["recent_incoming"] = [
                {
                    "rid": int(r["rid"]),
                    "hid": str(r["hid"] or ""),
                    "matched_handle": str(r["hid"] or "").lower() in handles,
                    "has_text": bool(r["has_text"]),
                    "has_ab": bool(r["has_ab"]),
                }
                for r in recent
            ]
        finally:
            conn.close()
    except Exception as e:
        out["python"] = str(e)[:100]
    try:
        _query_replies_cli(path, 999999999)
        out["sqlite3_cli"] = "ok"
    except Exception as e:
        out["sqlite3_cli"] = str(e)[:100]
    with DB_LOCK, connect() as conn:
        row = conn.execute("SELECT v FROM kv WHERE k='last_msg_rowid'").fetchone()
        out["cursor"] = int(row["v"] or 0) if row else 0
    out["reply_handles"] = sorted(handles)
    out["require_prefix"] = bool(cfg.get("require_prefix", True))
    return out


def read_imessage_replies_once() -> Dict[str, Any]:
    """从 chat.db 只读拉取用户回复；支持 attributedBody 解析与切换账号游标自愈。"""
    cfg = CONFIG.get("imessage") or {}
    if not cfg.get("read_enabled"):
        IMESSAGE_READ_STATE.update(status="disabled", error="", last_check=now_iso())
        return {"ok": False, "skipped": "read_enabled=false"}

    handles = {str(h).strip().lower() for h in (cfg.get("reply_handles") or []) if str(h).strip()}
    if not handles:
        IMESSAGE_READ_STATE.update(status="disabled", error="未配置 reply_handles", last_check=now_iso())
        return {"ok": False, "skipped": "未配置 reply_handles"}

    path = imessage_db_path()
    with DB_LOCK, connect() as conn:
        row = conn.execute("SELECT v FROM kv WHERE k='last_msg_rowid'").fetchone()
        last_rowid = int(row["v"] or 0) if row else 0

    try:
        max_id = _query_chat_max_rowid(path)
        if last_rowid <= 0 and cfg.get("ignore_history_before_start", True):
            _kv_set("last_msg_rowid", str(max_id))
            IMESSAGE_READ_STATE.update(status="ok", error="", last_check=now_iso())
            return {"ok": True, "initialized_cursor": max_id, "added": 0}

        if last_rowid > max_id:
            last_rowid = max(0, max_id - 20)
            log(f"检测到 chat.db 游标超界，自动重置游标为 {last_rowid}（当前最大 {max_id}）")

        try:
            rows = _query_replies_python(path, last_rowid)
        except Exception:
            rows = _query_replies_cli(path, last_rowid)
    except Exception as e:
        err = str(e)[:180]
        status = "permission_denied" if ("authorization denied" in err.lower() or "operation not permitted" in err.lower()) else "error"
        IMESSAGE_READ_STATE.update(status=status, error=err, last_check=now_iso())
        return {"ok": False, "status": status, "error": err}

    prefixes = imessage_prefixes()
    require_prefix = bool(cfg.get("require_prefix", True))
    scfg = imessage_steward.get_steward_config(CONFIG)
    steward_auto = bool(scfg.get("enabled") and scfg.get("auto_reply_enabled"))
    added = 0
    max_rid = last_rowid
    for r in rows:
        rid = int(r["rid"])
        max_rid = max(max_rid, rid)
        hid = str(r["hid"] or "").strip().lower()
        is_owner = hid in handles
        chat_guid = str(r.get("chat_guid") or "").strip()
        chat_style = int(r.get("chat_style") or 0)
        is_group = (chat_style == 43) or chat_guid.startswith("iMessage;+;")
        reply_chat_guid = chat_guid if is_group else ""
        if not is_owner and not steward_auto:
            continue
        raw_text = _row_text(r)
        raw_att = str(r.get("attachments") or "").strip()
        media_paths = imessage_steward.normalize_media_paths(
            [line.strip() for line in raw_att.splitlines() if line.strip()]
        ) if raw_att else []
        if _is_outbound_echo(raw_text):
            continue
        parsed = _parse_imessage(raw_text, prefixes, require_prefix=require_prefix) if is_owner else None
        sent_at = datetime.fromtimestamp(int(r["d"]) / 1e9 + 978307200, BJT).isoformat(timespec="seconds")
        if parsed and is_owner:
            target_src, reply_msg_id, clean_text = parsed
            res = record_reply(
                text=clean_text,
                channel="imessage",
                handle=hid,
                target_source=target_src,
                reply_to_msg_id=reply_msg_id,
                msg_rowid=rid,
                sent_at=sent_at,
            )
            if res.get("ok") and not res.get("duplicate"):
                added += 1
        elif steward_auto and (raw_text or media_paths):
            with DB_LOCK, connect() as conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO replies(msg_rowid, handle, text, sent_at, seen_at, handled, channel, target_source, media_paths) "
                    "VALUES(?,?,?,?,?,1,'imessage_steward','steward',?)",
                    (rid, hid, raw_text, sent_at, now_iso(), json.dumps(media_paths, ensure_ascii=False)),
                )
                is_new = bool(cur.rowcount)
            if is_new:
                threading.Thread(
                    target=imessage_steward.handle_steward_turn,
                    kwargs={
                        "text": raw_text,
                        "media_paths": media_paths,
                        "channel": "imessage",
                        "sync_to_imessage": True,
                        "db_path": db_path(),
                        "is_owner": is_owner,
                        "sender_handle": hid,
                        "reply_chat_guid": reply_chat_guid,
                    },
                    daemon=True,
                ).start()
                added += 1

    if max_rid != last_rowid:
        _kv_set("last_msg_rowid", str(max_rid))
    IMESSAGE_READ_STATE.update(status="ok", error="", last_check=now_iso())
    return {"ok": True, "added": added, "cursor": max_rid}


def inbox_loop(stop: threading.Event) -> None:
    cfg = CONFIG.get("imessage") or {}
    if not cfg.get("read_enabled"):
        log("iMessage 回复轮询未启用（仅使用网页文字回复）")
        return
    interval = int(cfg.get("poll_sec") or 20)
    log(f"iMessage 回复轮询启动，间隔 {interval}s，默认 AI={get_active_default_agent()}")
    last_logged_err = ""
    while not stop.is_set():
        try:
            res = read_imessage_replies_once()
            err = str(res.get("error") or "")
            if err and err != last_logged_err:
                log(f"iMessage 读取受限（网页回复仍可用）：{err}")
                last_logged_err = err
            elif res.get("ok") and last_logged_err:
                log("iMessage chat.db 读取已恢复正常")
                last_logged_err = ""
        except Exception:
            log("回复线程异常:\n" + traceback.format_exc()[:600])
        stop.wait(interval)


# ---------------------------------------------------------------- 定时核查（只读）

def _read_json(p: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _hours_ago(ts: float) -> float:
    return max(0.0, (time.time() - ts) / 3600.0)


def check_project_gate(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    docs = Path(os.path.expanduser(cfg.get("docs_root") or ""))
    gate = _read_json(docs / "stage_gate_state.json")
    if not gate:
        return []
    stage = str(gate.get("current_stage") or "?")
    status = str(gate.get("stage_status") or "?")
    track = ((gate.get("tracks") or {}).get("H_hardware_layer") or {}).get(stage) or {}
    wait_limit = float(cfg.get("audit_wait_hours") or 2)

    out: List[Dict[str, Any]] = []
    if status in ("awaiting_delivery_audit", "awaiting_design_review", "submitted"):
        try:
            ref = datetime.fromisoformat(str(track.get("last_updated") or gate.get("updated_at_bjt")))
            wait_h = _hours_ago(ref.timestamp())
        except Exception:
            wait_h = _hours_ago((docs / "stage_gate_state.json").stat().st_mtime)
        if wait_h >= wait_limit:
            rnd = track.get("delivery_audit_round") or track.get("design_review_round") or "?"
            out.append({
                "dedup_key": f"gate_wait::{stage}::{rnd}",
                "title": f"{stage} 提交后 {wait_h:.1f} 小时没人审",
                "body": f"第 {rnd} 轮，状态={status}。\n说一句「开审」我就开始。",
                "severity": "warn",
            })

    p0 = track.get("p0")
    p1 = track.get("p1")
    if isinstance(p0, int) and p0 > 0:
        out.append({
            "dedup_key": f"gate_p0::{stage}", "severity": "urgent",
            "title": f"{stage} 还有 {p0} 个 P0 没清",
            "body": "P0 是致命项，清完才能往下走。",
        })
    if isinstance(p1, int) and p1 > 0:
        out.append({
            "dedup_key": f"gate_p1::{stage}", "severity": "warn",
            "title": f"{stage} 还有 {p1} 个 P1 没清",
            "body": "P1 不清会在下一阶段返工。",
        })
    return out


def check_relay(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    rdir = Path(os.path.expanduser(cfg.get("docs_root") or "")) / "双AI评审记录" / "relay"
    state = _read_json(rdir / "state.json")
    if not state:
        return []
    ts = state.get("last_ts")
    if not isinstance(ts, (int, float)):
        return []
    idle = _hours_ago(float(ts))
    limit = float(cfg.get("relay_stale_hours") or 12)
    if idle < limit:
        return []
    tail = ""
    try:
        tail = "\n".join((rdir / "relay.log").read_text(encoding="utf-8", errors="ignore").splitlines()[-30:])
    except Exception:
        pass
    if "TERMINAL PASS" in tail:
        return []
    return [{
        "dedup_key": "relay_stalled",
        "title": f"接力已 {idle:.1f} 小时没动静",
        "body": "可能卡住了。要我查一下就说一声。",
        "severity": "warn",
    }]


def check_review(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    rdir = Path(os.path.expanduser(cfg.get("docs_root") or "")) / "双AI评审记录"
    try:
        files = [p for p in list(rdir.glob("*审计报告*.md")) + list(rdir.glob("*复核报告*.md")) if p.is_file()]
    except Exception:
        return []
    if not files:
        return []
    latest = max(files, key=lambda p: p.stat().st_mtime)
    if _hours_ago(latest.stat().st_mtime) > 24:
        return []
    try:
        head = "\n".join(latest.read_text(encoding="utf-8", errors="ignore").splitlines()[:60])
    except Exception:
        return []
    if not re.search(r"(?:最终结论|结论)[^\n]{0,12}[:：][^\n]{0,14}REVISE", head):
        return []
    m = re.search(r"(\d\.\d)\s*/\s*10", head)
    score = f"，{m.group(1)}/10" if m else ""
    return [{
        "dedup_key": f"review_revise::{latest.name}",
        "title": "最新复核结论是 REVISE",
        "body": f"{latest.stem[:90]}{score}\n等你决定是否回传返工。",
        "severity": "warn",
    }]


def check_git(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    root = Path(cfg.get("code_root") or "")
    if not root.exists():
        return []
    try:
        res = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                             capture_output=True, text=True, timeout=20)
    except Exception:
        return []
    if res.returncode != 0:
        return []
    dirty = [ln[3:].strip() for ln in res.stdout.splitlines() if ln.strip()]
    if not dirty:
        return []
    oldest = 0.0
    for rel in dirty:
        try:
            oldest = max(oldest, _hours_ago((root / rel).stat().st_mtime))
        except Exception:
            continue
    limit = float(cfg.get("git_dirty_hours") or 6)
    if oldest < limit:
        return []
    return [{
        "dedup_key": "git_dirty_long",
        "title": f"代码有 {len(dirty)} 个文件没提交",
        "body": f"最老改动挂了 {oldest:.1f} 小时，出问题不好回滚。",
        "severity": "warn",
    }]


def check_todos() -> List[Dict[str, Any]]:
    now = now_bjt()
    out: List[Dict[str, Any]] = []
    with DB_LOCK, connect() as conn:
        rows = conn.execute("SELECT * FROM todos WHERE status='pending'").fetchall()
    for r in rows:
        due = str(r["due_at"] or "")
        if due:
            try:
                if datetime.fromisoformat(due) > now:
                    continue
            except Exception:
                pass
        body = r["detail"] or ""
        if r["action"]:
            body += f"\n→ {r['action']}"
        out.append({
            "dedup_key": f"todo::{r['id']}",
            "title": r["title"],
            "body": body or r["title"],
            "severity": r["severity"] or "warn",
        })
    return out


def checker_loop(stop: threading.Event) -> None:
    cfg = CONFIG.get("checkers") or {}
    if not cfg.get("enabled", True):
        log("核查线程未启用")
        return
    interval = int(cfg.get("interval_sec") or 900)
    log(f"核查线程启动，间隔 {interval}s")
    stop.wait(8)
    while not stop.is_set():
        try:
            issues: List[Dict[str, Any]] = []
            for fn in (check_project_gate, check_relay, check_review, check_git):
                try:
                    issues.extend(fn(cfg))
                except Exception:
                    log(f"核查 {fn.__name__} 失败:\n" + traceback.format_exc()[:500])
            try:
                issues.extend(check_todos())
            except Exception:
                log("核查 todos 失败")

            if issues:
                issues.sort(key=lambda x: {"urgent": 0, "warn": 1, "info": 2}.get(x.get("severity", "info"), 3))
                batch = issues[:3]
                title = f"需要你处理：{len(batch)} 件事" if len(batch) > 1 else batch[0]["title"]
                body = "\n\n".join(f"{i}. {it['title']}\n{it['body']}" for i, it in enumerate(batch, 1))
                res = enqueue("checker", title, body, severity=batch[0].get("severity", "warn"),
                              dedup_key="|".join(it["dedup_key"] for it in batch), kind="check")
                log(f"核查命中 {len(issues)} 项 → {res}")
        except Exception:
            log("核查循环异常:\n" + traceback.format_exc()[:800])
        stop.wait(interval)


# ---------------------------------------------------------------- 健康统计

def get_health_snapshot() -> Dict[str, Any]:
    with DB_LOCK, connect() as conn:
        queued = conn.execute("SELECT COUNT(*) c FROM messages WHERE status='queued'").fetchone()["c"]
        placeholders = ",".join("?" for _ in QUOTA_STATUSES)
        sent_today = conn.execute(
            f"SELECT COUNT(*) c FROM messages WHERE substr(created_at,1,10)=? AND status IN ({placeholders})",
            (today_str(),) + QUOTA_STATUSES,
        ).fetchone()["c"]
        pending_todo = conn.execute("SELECT COUNT(*) c FROM todos WHERE status='pending'").fetchone()["c"]
        unread_replies = conn.execute("SELECT COUNT(*) c FROM replies WHERE handled=0").fetchone()["c"]
        active_waits = conn.execute(
            "SELECT COUNT(*) c FROM waits WHERE status IN ('waiting','nudged')"
        ).fetchone()["c"]
    return {
        "ok": True,
        "service": "notify-hub",
        "version": "2.2",
        "uptime_sec": int(time.time() - START_TS),
        "queue_depth": queued,
        "sent_today": sent_today,
        "daily_cap": (CONFIG.get("limits") or {}).get("daily_cap", 12),
        "pending_todos": pending_todo,
        "unread_replies": unread_replies,
        "active_waits": active_waits,
        "imessage_read_status": IMESSAGE_READ_STATE["status"],
        "imessage_read_error": IMESSAGE_READ_STATE["error"],
        "routing": get_routing_state(),
        "channels": {
            "bark": bool((CONFIG.get("bark") or {}).get("enabled")),
            "imessage": bool((CONFIG.get("imessage") or {}).get("enabled")),
            "imessage_reply": bool((CONFIG.get("imessage") or {}).get("read_enabled")),
            "web_reply": True,
        },
        "checkers": bool((CONFIG.get("checkers") or {}).get("enabled")),
    }


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    server_version = "notify-hub/2.2"
    _QUIET_PATHS = ("/health", "/todo?status=pending", "/replies?limit=5")

    def log_message(self, fmt: str, *args: Any) -> None:
        if (
            self.command == "GET"
            and self.path in self._QUIET_PATHS
            and len(args) >= 2
            and str(args[1]) == "200"
        ):
            return
        log(f"{self.address_string()} {fmt % args}")

    def _json(self, code: int, obj: Dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> Dict[str, Any]:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _require_auth(self, query: Dict[str, List[str]], body: Optional[Dict[str, Any]] = None,
                      force_token: bool = False) -> bool:
        ip = self.client_address[0] if self.client_address else ""
        if not check_auth(ip, self.headers, query, body, force_token=force_token):
            self._json(403, {"ok": False, "error": "token 校验失败（局域网/外部访问需提供有效 token）"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)

        if u.path == "/boss":
            if not self._require_auth(q, force_token=not _is_localhost(self.client_address[0])):
                return
            token = str(CONFIG.get("token") or "")
            with DB_LOCK, connect() as conn:
                todos = [dict(r) for r in conn.execute(
                    "SELECT * FROM todos WHERE status='pending' ORDER BY created_at DESC").fetchall()]
                msgs = [dict(r) for r in conn.execute(
                    "SELECT * FROM messages ORDER BY id DESC LIMIT 12").fetchall()]
                replies = [dict(r) for r in conn.execute(
                    "SELECT * FROM replies ORDER BY id DESC LIMIT 15").fetchall()]
            html_doc = render_boss_page(todos, msgs, replies, get_health_snapshot(), token, imessage_prefixes())
            raw = html_doc.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if not self._require_auth(q):
            return

        if u.path == "/health":
            return self._json(200, get_health_snapshot())

        if u.path == "/routing":
            return self._json(200, {"ok": True, **get_routing_state()})

        if u.path == "/messages":
            limit = max(1, min(int((q.get("limit") or ["20"])[0]), 200))
            source = (q.get("source") or [""])[0].strip()
            with DB_LOCK, connect() as conn:
                if source:
                    rows = conn.execute(
                        "SELECT * FROM messages WHERE source=? ORDER BY id DESC LIMIT ?", (source, limit)
                    ).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return self._json(200, {"ok": True, "items": [dict(r) for r in rows]})

        if u.path == "/task":
            win = (q.get("window") or [""])[0].strip()
            lease = (q.get("lease") or ["0"])[0] in ("1", "true")
            with DB_LOCK, connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status='pending' AND (target='' OR target=?) "
                    "ORDER BY id ASC LIMIT 1", (win,)
                ).fetchall()
                if rows and lease:
                    t = dict(rows[0])
                    conn.execute(
                        "UPDATE tasks SET status='running', claimed_by=?, updated_at=?, "
                        "lease_until=? WHERE id=?",
                        (win, now_iso(),
                         (now_bjt() + timedelta(minutes=30)).isoformat(timespec="seconds"),
                         t["id"])
                    )
                    return self._json(200, {"ok": True, "task": t})
            return self._json(200, {"ok": True, "task": (dict(rows[0]) if rows else None)})

        if u.path == "/wait":
            status = (q.get("status") or [""])[0].strip().lower()
            source = (q.get("source") or [""])[0].strip()
            clauses: List[str] = []
            params: List[Any] = []
            if status == "active":
                clauses.append("status IN ('waiting','nudged')")
            elif status:
                clauses.append("status=?")
                params.append(status)
            if source:
                clauses.append("source=?")
                params.append(resolve_alias(source, CONFIG))
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with DB_LOCK, connect() as conn:
                rows = conn.execute(f"SELECT * FROM waits {where} ORDER BY created_at DESC LIMIT 50", params).fetchall()
            return self._json(200, {"ok": True, "items": [dict(r) for r in rows]})

        if u.path == "/todo":
            status = (q.get("status") or [""])[0].strip()
            source = (q.get("source") or [""])[0].strip()
            clauses = []
            params = []
            if status:
                clauses.append("status=?")
                params.append(status)
            if source:
                clauses.append("source=?")
                params.append(source)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with DB_LOCK, connect() as conn:
                rows = conn.execute(f"SELECT * FROM todos {where} ORDER BY created_at DESC", params).fetchall()
            return self._json(200, {"ok": True, "items": [dict(r) for r in rows]})

        if u.path == "/diag/replies":
            return self._json(200, {
                "ok": True,
                "readers": probe_readers(),
                "state": IMESSAGE_READ_STATE,
                "routing": get_routing_state(),
                "prefixes": imessage_prefixes(),
                "db": str(imessage_db_path()),
            })

        if u.path == "/replies":
            limit = max(1, min(int((q.get("limit") or ["20"])[0]), 200))
            since_id = (q.get("since_id") or [""])[0].strip()
            source = (q.get("source") or [""])[0].strip()
            unread = (q.get("unread") or [""])[0].strip().lower() in ("1", "true", "yes")
            strict = (q.get("strict") or [""])[0].strip().lower() in ("1", "true", "yes")

            clauses = []
            params = []
            has_cursor = since_id.isdigit() and int(since_id) > 0
            if has_cursor:
                clauses.append("id > ?")
                params.append(int(since_id))
            if unread:
                clauses.append("handled = 0")
            if source:
                norm_src = resolve_alias(source, CONFIG)
                if strict:
                    clauses.append("target_source = ?")
                    params.append(norm_src)
                else:
                    clauses.append("(target_source = ? OR target_source = '')")
                    params.append(norm_src)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            order = "ASC" if has_cursor else "DESC"
            with DB_LOCK, connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM replies {where} ORDER BY id {order} LIMIT ?",
                    params + [limit],
                ).fetchall()
            return self._json(200, {"ok": True, "items": [dict(r) for r in rows]})

        if u.path == "/":
            return self._json(200, {
                "service": "notify-hub",
                "version": "2.2",
                "endpoints": [
                    "GET /health", "GET /routing", "POST /routing",
                    "POST /push", "GET /messages", "POST /ack",
                    "GET /wait", "POST /wait", "POST /wait/cancel",
                    "GET /todo", "POST /todo", "POST /todo/done",
                    "GET /replies", "POST /replies", "POST /replies/ack",
                    "GET /boss?t=<token>", "POST /drain",
                ],
            })
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        data = self._body()

        if not self._require_auth(q, data):
            return

        if u.path == "/routing":
            if data.get("default_agent"):
                set_active_default_agent(str(data["default_agent"]), reason="接口切换")
            if data.get("chat_title"):
                target_a = str(data.get("default_agent") or data.get("agent") or get_active_default_agent())
                set_active_chat_title(target_a, str(data["chat_title"]))
            if "dispatch_enabled" in data:
                set_dispatch_enabled(bool(data["dispatch_enabled"]))
            if data.get("agent") and "enabled" in data:
                set_agent_enabled_override(str(data["agent"]), bool(data["enabled"]))
            return self._json(200, {"ok": True, **get_routing_state()})

        if u.path == "/boss/act":
            tid = str(data.get("id") or "")
            act = str(data.get("act") or "done")
            if not tid:
                return self._json(400, {"ok": False, "error": "缺少 id"})
            status_map = {"done": "done", "park": "parked", "keep": "pending"}
            if act not in status_map:
                return self._json(400, {"ok": False, "error": "无效的待办操作"})
            status = status_map[act]
            with DB_LOCK, connect() as conn:
                conn.execute("UPDATE todos SET status=?, updated_at=? WHERE id=?", (status, now_iso(), tid))
            log(f"用户在网页上处理待办 {tid} → {status}")
            return self._json(200, {"ok": True, "id": tid, "status": status})

        if u.path in ("/boss/reply", "/replies"):
            mid = data.get("reply_to_msg_id")
            if mid is not None and str(mid).isdigit():
                mid = int(mid)
            else:
                mid = None
            res = record_reply(
                text=str(data.get("text") or ""),
                channel=str(data.get("channel") or ("web" if u.path == "/boss/reply" else "api")),
                handle=str(data.get("handle") or "boss"),
                target_source=str(data.get("target_source") or data.get("source") or ""),
                target_chat_title=str(data.get("target_chat_title") or data.get("chat_title") or ""),
                reply_to_msg_id=mid,
                reply_to_todo_id=str(data.get("reply_to_todo_id") or ""),
                mark_done=bool(data.get("mark_done", False)),
            )
            return self._json(200 if res.get("ok") else 400, res)

        if u.path == "/replies/ack":
            by = str(data.get("by") or data.get("source") or "ai").strip()
            ts = now_iso()
            ids: List[int] = []
            if data.get("id") is not None:
                ids.append(int(data["id"]))
            if isinstance(data.get("ids"), list):
                ids.extend(int(x) for x in data["ids"])
            with DB_LOCK, connect() as conn:
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    cur = conn.execute(
                        f"UPDATE replies SET handled=1, acked_at=?, acked_by=? WHERE id IN ({placeholders})",
                        [ts, by] + ids,
                    )
                    acked_n = cur.rowcount
                    _sync_unread_replies_file()
                    return self._json(200, {"ok": True, "acked": acked_n, "ids": ids})
                if data.get("all"):
                    src = resolve_alias(str(data.get("source") or "").strip(), CONFIG)
                    if src:
                        cur = conn.execute(
                            "UPDATE replies SET handled=1, acked_at=?, acked_by=? "
                            "WHERE handled=0 AND (target_source=? OR target_source='')",
                            (ts, by, src),
                        )
                    else:
                        cur = conn.execute(
                            "UPDATE replies SET handled=1, acked_at=?, acked_by=? WHERE handled=0",
                            (ts, by),
                        )
                    acked_n = cur.rowcount
                    _sync_unread_replies_file()
                    return self._json(200, {"ok": True, "acked": acked_n})
            return self._json(400, {"ok": False, "error": "需要 id、ids 或 all=true"})

        if u.path == "/push":
            res = enqueue(
                str(data.get("source") or "unknown"),
                str(data.get("title") or ""),
                str(data.get("body") or ""),
                severity=str(data.get("severity") or "info"),
                dedup_key=(str(data["dedup_key"]) if data.get("dedup_key") else None),
                kind=str(data.get("kind") or "alert"),
                session_id=str(data.get("session_id") or ""),
                chat_title=str(data.get("chat_title") or ""),
            )
            return self._json(200 if res.get("ok") else 400, res)

        if u.path == "/task/add":
            text = str(data.get("text") or "").strip()
            if not text:
                return self._json(400, {"ok": False, "error": "text 不能为空"})
            ts = now_iso()
            with DB_LOCK, connect() as conn:
                cur = conn.execute(
                    "INSERT INTO tasks(created_at,source,target,text,status,updated_at) "
                    "VALUES(?,?,?,?, 'pending', ?)",
                    (ts, str(data.get("source") or "boss"),
                     str(data.get("target") or "").strip(), text, ts),
                )
            log(f"新任务 #{cur.lastrowid} → {data.get('target') or '任一窗口'}：{text[:40]}")
            return self._json(200, {"ok": True, "id": cur.lastrowid})

        if u.path == "/task/done":
            tid = int(data.get("id") or 0)
            if not tid:
                return self._json(400, {"ok": False, "error": "需要 id"})
            with DB_LOCK, connect() as conn:
                conn.execute(
                    "UPDATE tasks SET status=?, result=?, updated_at=? WHERE id=?",
                    ("done" if not data.get("fail") else "failed",
                     str(data.get("result") or "")[:2000], now_iso(), tid),
                )
            return self._json(200, {"ok": True, "id": tid})

        if u.path == "/wait":
            res = start_wait(
                source=str(data.get("source") or "unknown"),
                title=str(data.get("title") or ""),
                body=str(data.get("body") or ""),
                chat_title=str(data.get("chat_title") or ""),
                severity=str(data.get("severity") or "warn"),
                nudge_after_sec=int(data.get("nudge_after_sec", 300)),
                expire_after_sec=int(data.get("expire_after_sec", 14400)),
                wait_id=str(data.get("id") or ""),
            )
            return self._json(200 if res.get("ok") else 400, res)

        if u.path == "/wait/cancel":
            res = cancel_wait(
                wait_id=str(data.get("id") or ""),
                source=str(data.get("source") or ""),
                chat_title=str(data.get("chat_title") or ""),
            )
            return self._json(200 if res.get("ok") else 400, res)

        if u.path == "/ack":
            mid = data.get("id")
            if mid is None:
                return self._json(400, {"ok": False, "error": "缺少 id"})
            with DB_LOCK, connect() as conn:
                conn.execute("UPDATE messages SET status='acked' WHERE id=?", (int(mid),))
            return self._json(200, {"ok": True, "id": mid, "status": "acked"})

        if u.path == "/todo":
            tid = str(data.get("id") or "").strip()
            if not tid or not data.get("title"):
                return self._json(400, {"ok": False, "error": "需要 id 与 title"})
            ts = now_iso()
            with DB_LOCK, connect() as conn:
                conn.execute(
                    "INSERT INTO todos(id,title,detail,action,severity,status,due_at,source,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET title=excluded.title, detail=excluded.detail, "
                    "action=excluded.action, severity=excluded.severity, status=excluded.status, "
                    "due_at=excluded.due_at, source=excluded.source, updated_at=excluded.updated_at",
                    (tid, str(data["title"]), str(data.get("detail") or ""), str(data.get("action") or ""),
                     str(data.get("severity") or "warn"), str(data.get("status") or "pending"),
                     str(data.get("due_at") or ""), str(data.get("source") or "system"), ts, ts),
                )
            return self._json(200, {"ok": True, "id": tid})

        if u.path == "/todo/done":
            tid = str(data.get("id") or "").strip()
            if not tid:
                return self._json(400, {"ok": False, "error": "缺少 id"})
            with DB_LOCK, connect() as conn:
                conn.execute("UPDATE todos SET status='done', updated_at=? WHERE id=?", (now_iso(), tid))
            return self._json(200, {"ok": True, "id": tid, "status": "done"})

        if u.path == "/drain":
            n = drain_spool()
            w = drain_wait_queue_file()
            return self._json(200, {"ok": True, "drained": n, "waits": w})

        return self._json(404, {"ok": False, "error": "not found"})


def serve(stop: threading.Event) -> None:
    host = str(CONFIG.get("bind_host") or "127.0.0.1")
    port = int(CONFIG.get("bind_port") or 8721)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    log(f"HTTP 服务监听 http://{host}:{port}（本机免 token，外部强制 token）")
    httpd.serve_forever()


def main() -> int:
    global CONFIG
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(BASE_DIR / "config.json"))
    ap.add_argument("--once", action="store_true", help="跑一次核查后退出（调试用）")
    args = ap.parse_args()

    CONFIG = json.loads(Path(args.config).read_text(encoding="utf-8"))
    init_db()

    if args.once:
        cfg = CONFIG.get("checkers") or {}
        issues: List[Dict[str, Any]] = []
        for fn in (check_project_gate, check_relay, check_review, check_git):
            issues.extend(fn(cfg))
        issues.extend(check_todos())
        print(json.dumps(issues, ensure_ascii=False, indent=2))
        return 0

    stop = threading.Event()
    threading.Thread(target=worker_loop, args=(stop,), daemon=True).start()
    threading.Thread(target=inbox_loop, args=(stop,), daemon=True).start()
    threading.Thread(target=checker_loop, args=(stop,), daemon=True).start()
    try:
        serve(stop)
    except KeyboardInterrupt:
        log("收到中断，退出")
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
