#!/usr/bin/env python3
"""iMessage 管家核心引擎（配置管理、代理转发账本、多媒体收发、AI 智能分诊）

同时服务于 comms_api_server.py (8722) 与 notify/notify_hub.py (8721)，
全部读写共享同一份 notify/config.json 与 notify/data/notify.db。
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import web_search
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
NOTIFY_DIR = ROOT_DIR / "notify"
NOTIFY_CFG_PATH = NOTIFY_DIR / "config.json"
NOTIFY_DB_PATH = NOTIFY_DIR / "data" / "notify.db"
RELAY_CFG_PATH = ROOT_DIR / "relay_config.json"
TASK_DB_PATH = ROOT_DIR / "data" / "tasks.db"

BJT = timezone(timedelta(hours=8))
_STEWARD_LOCK = threading.RLock()

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic"}
VISION_SAFE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_VISION_IMAGE_BYTES = 8 * 1024 * 1024

_SAFE_SEARCH_ROOTS = (
    Path.home() / "GeminiProjects",
    Path.home() / "Desktop",
    Path.home() / "Documents",
    Path.home() / "Downloads",
)
_SENSITIVE_PATH_PARTS = {
    ".ssh", ".gnupg", ".aws", ".kube", ".secrets", "keychains", "cookies",
}
_SENSITIVE_FILE_NAMES = {
    ".env", ".secrets.json", "id_rsa", "id_ed25519", "credentials", "credentials.json",
}
_ALLOWED_PEEKABOO_OPS = ("click", "type", "press", "scroll", "activate")
_DANGEROUS_PEEKABOO_CHORDS = {
    "cmd+q", "cmd+w", "cmd+option+esc", "cmd+alt+esc", "cmd+shift+delete",
    "cmd+shift+backspace", "command+q", "command+w", "command+option+esc",
}
_MAX_FIND_RESULTS = 15
_MAX_FIND_SECONDS = 12.0
_MAX_OPENCODE_REPLY_CHARS = 1200

DEFAULT_STEWARD_PROMPT = (
    "你是用户的专属「助手」，负责统一管理手机 iMessage 的往来消息、其他 AI 节点的代理转发、"
    "以及任务审批指令。请用简洁清晰、大白话的中文沟通，不废话、不打官腔。"
)

DEFAULT_STEWARD_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "model_agent_id": "bailian_qwen",
    "system_prompt": DEFAULT_STEWARD_PROMPT,
    "group_system_prompt": (
        "你是「助手」，是一个友好、活泼、说话简短直接的群聊 AI 助手。"
        "大家在群里聊天、提问、查天气或联网搜索时，用自然大白话回复，不废话、不打官腔。"
    ),
    "proxy_forward_enabled": True,
    "auto_reply_enabled": True,
    "sync_app_to_imessage": False,
    "auto_memory_enabled": True,
    "recent_forward_window": 8,
    "chat_reset_at": "",
    "group_chat_reset_at": "",
}


def now_iso() -> str:
    return datetime.now(BJT).isoformat(timespec="seconds")


def load_notify_config() -> Dict[str, Any]:
    if NOTIFY_CFG_PATH.exists():
        try:
            data = json.loads(NOTIFY_CFG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_notify_config(ncfg: Dict[str, Any]) -> None:
    NOTIFY_CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = NOTIFY_CFG_PATH.with_name(f".{NOTIFY_CFG_PATH.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(ncfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, NOTIFY_CFG_PATH)
    try:
        os.chmod(NOTIFY_CFG_PATH, 0o600)
    except OSError:
        pass


def get_steward_config(ncfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = ncfg if isinstance(ncfg, dict) else load_notify_config()
    raw = cfg.get("steward") if isinstance(cfg.get("steward"), dict) else {}
    out = dict(DEFAULT_STEWARD_CONFIG)
    out.update(raw)
    out["enabled"] = bool(out.get("enabled", True))
    out["proxy_forward_enabled"] = bool(out.get("proxy_forward_enabled", True))
    out["auto_reply_enabled"] = bool(out.get("auto_reply_enabled", True))
    out["sync_app_to_imessage"] = bool(out.get("sync_app_to_imessage", False))
    out["auto_memory_enabled"] = bool(out.get("auto_memory_enabled", True))
    out["recent_forward_window"] = max(1, min(30, int(out.get("recent_forward_window") or 8)))
    out["model_agent_id"] = str(out.get("model_agent_id") or "bailian_qwen").strip()
    out["system_prompt"] = str(out.get("system_prompt") or DEFAULT_STEWARD_PROMPT)
    default_grp = "你是「助手」，是一个友好、活泼、说话简短直接的群聊 AI 助手。大家在群里聊天、提问、查天气或联网搜索时，用自然大白话回复，不废话、不打官腔。"
    out["group_system_prompt"] = str(out.get("group_system_prompt") or default_grp)
    out["chat_reset_at"] = str(out.get("chat_reset_at") or "")
    out["group_chat_reset_at"] = str(out.get("group_chat_reset_at") or "")
    return out


def update_steward_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    with _STEWARD_LOCK:
        ncfg = load_notify_config()
        scfg = get_steward_config(ncfg)
        for k in ("enabled", "proxy_forward_enabled", "auto_reply_enabled", "sync_app_to_imessage", "auto_memory_enabled"):
            if k in patch:
                scfg[k] = bool(patch[k])
        if "model_agent_id" in patch and str(patch["model_agent_id"]).strip():
            scfg["model_agent_id"] = str(patch["model_agent_id"]).strip()
        if "system_prompt" in patch:
            txt = str(patch["system_prompt"] or "").strip()
            scfg["system_prompt"] = txt or DEFAULT_STEWARD_PROMPT
        if "group_system_prompt" in patch:
            gtxt = str(patch["group_system_prompt"] or "").strip()
            scfg["group_system_prompt"] = gtxt or "你是「助手」，是一个友好、活泼、说话简短直接的群聊 AI 助手。"
        if "recent_forward_window" in patch:
            scfg["recent_forward_window"] = max(1, min(30, int(patch["recent_forward_window"] or 8)))
        if "chat_reset_at" in patch:
            scfg["chat_reset_at"] = str(patch["chat_reset_at"] or "")
        if "group_chat_reset_at" in patch:
            scfg["group_chat_reset_at"] = str(patch["group_chat_reset_at"] or "")
        ncfg["steward"] = scfg
        save_notify_config(ncfg)
        return scfg


@contextmanager
def ensure_steward_db(db_path: Optional[Path] = None):
    p = db_path or NOTIFY_DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=15)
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
            CREATE TABLE IF NOT EXISTS steward_forwards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL,
                title TEXT DEFAULT '',
                body TEXT NOT NULL,
                media_paths TEXT DEFAULT '[]',
                task_id TEXT DEFAULT '',
                approval_id TEXT DEFAULT '',
                msg_id INTEGER DEFAULT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            );
            CREATE INDEX IF NOT EXISTS idx_sf_status ON steward_forwards(status, id);
            CREATE TABLE IF NOT EXISTS steward_chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                role TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'app',
                scope TEXT NOT NULL DEFAULT 'owner',
                text TEXT NOT NULL,
                media_paths TEXT DEFAULT '[]',
                action_type TEXT DEFAULT '',
                action_target TEXT DEFAULT '',
                action_detail TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'done'
            );
            CREATE INDEX IF NOT EXISTS idx_sc_created ON steward_chats(created_at, id);
            CREATE TABLE IF NOT EXISTS steward_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'owner',
                category TEXT NOT NULL DEFAULT 'preference',
                memory_key TEXT NOT NULL,
                content TEXT NOT NULL,
                source_channel TEXT NOT NULL DEFAULT 'app',
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_sm_active ON steward_memories(active, updated_at);
            """
        )
        for table, col, ddl in (
            ("messages", "media_paths", "TEXT DEFAULT '[]'"),
            ("messages", "ref_id", "INTEGER DEFAULT NULL"),
            ("replies", "media_paths", "TEXT DEFAULT '[]'"),
            ("steward_chats", "scope", "TEXT NOT NULL DEFAULT 'owner'"),
            ("steward_memories", "scope", "TEXT NOT NULL DEFAULT 'owner'"),
        ):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # 迁移唯一索引为 (scope, memory_key)，确保工作助手与群聊助手记忆键互不冲突
        conn.execute("DROP INDEX IF EXISTS idx_sm_key")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_sm_scope_key ON steward_memories(scope, memory_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sm_scope_active ON steward_memories(scope, active, updated_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sc_scope_created ON steward_chats(scope, created_at, id)")
        with conn:
            yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------- 作用域与长期记忆 CRUD

def _normalize_scope(scope: Optional[str]) -> str:
    return "group" if str(scope or "").strip().lower() == "group" else "owner"


def _normalize_memory_key(memory_key: str, content: str) -> str:
    raw = str(memory_key or "").strip().lower()
    raw = re.sub(r"[^0-9a-z\u4e00-\u9fff_-]+", "_", raw).strip("_")
    if raw:
        return raw[:64]
    digest = hashlib.sha1(str(content or "").strip().encode("utf-8")).hexdigest()[:12]
    return f"mem_{digest}"


def list_steward_memories(
    limit: int = 40,
    active_only: bool = True,
    scope: Optional[str] = "owner",
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    lim = max(1, min(200, int(limit or 40)))
    clauses: List[str] = []
    args: List[Any] = []
    if active_only:
        clauses.append("active = 1")
    sc = str(scope or "").strip().lower()
    if sc in ("owner", "group"):
        clauses.append("scope = ?")
        args.append(sc)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    args.append(lim)
    with ensure_steward_db(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, created_at, updated_at, scope, category, memory_key, content, source_channel, active "
            f"FROM steward_memories {where} ORDER BY updated_at DESC, id DESC LIMIT ?",
            args,
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_steward_memory(
    content: str,
    category: str = "preference",
    memory_key: str = "",
    source_channel: str = "app",
    scope: str = "owner",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    clean_content = str(content or "").strip()
    if not clean_content:
        return {"ok": False, "error": "记忆内容不能为空"}
    sc = _normalize_scope(scope)
    cat = str(category or "preference").strip().lower()
    if cat not in ("preference", "rule", "fact"):
        cat = "preference"
    key = _normalize_memory_key(memory_key, clean_content)
    ch = str(source_channel or "app").strip() or "app"
    ts = now_iso()

    with ensure_steward_db(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM steward_memories WHERE scope = ? AND memory_key = ?",
            (sc, key),
        ).fetchone()
        if existing:
            mid = int(existing["id"])
            conn.execute(
                "UPDATE steward_memories SET updated_at=?, category=?, content=?, source_channel=?, active=1 WHERE id=?",
                (ts, cat, clean_content, ch, mid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO steward_memories(created_at, updated_at, scope, category, memory_key, content, source_channel, active) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, 1)",
                (ts, ts, sc, cat, key, clean_content, ch),
            )
            mid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM steward_memories WHERE id=?", (mid,)).fetchone()
        return {"ok": True, "memory": dict(row) if row else {"id": mid, "scope": sc, "memory_key": key, "content": clean_content}}


def delete_steward_memory(
    memory_id: Optional[int] = None,
    clear_all: bool = False,
    scope: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    with ensure_steward_db(db_path) as conn:
        if clear_all:
            sc = str(scope or "").strip().lower()
            if sc in ("owner", "group"):
                deleted = int(conn.execute("DELETE FROM steward_memories WHERE scope=?", (sc,)).rowcount or 0)
                return {"ok": True, "scope": sc, "deleted": deleted}
            if sc == "all":
                deleted = int(conn.execute("DELETE FROM steward_memories").rowcount or 0)
                return {"ok": True, "scope": "all", "deleted": deleted}
            return {"ok": False, "error": "clear_all 必须显式指定 scope (owner/group/all)"}
        if memory_id is None:
            return {"ok": False, "error": "缺少 memory_id"}
        deleted = int(conn.execute("DELETE FROM steward_memories WHERE id=?", (int(memory_id),)).rowcount or 0)
        return {"ok": True, "deleted": deleted}


# ---------------------------------------------------------------- 多媒体处理

def normalize_media_paths(raw_paths: Any) -> List[str]:
    if not raw_paths:
        return []
    if isinstance(raw_paths, str):
        try:
            decoded = json.loads(raw_paths)
            raw_list = decoded if isinstance(decoded, list) else [raw_paths]
        except Exception:
            raw_list = [raw_paths]
    elif isinstance(raw_paths, list):
        raw_list = raw_paths
    else:
        return []

    cleaned: List[str] = []
    seen = set()
    for item in raw_list:
        s = str(item or "").strip()
        if not s:
            continue
        p = Path(os.path.expanduser(s))
        try:
            resolved = str(p.resolve()) if p.exists() else str(p)
        except OSError:
            resolved = str(p)
        if resolved not in seen and Path(resolved).is_file():
            seen.add(resolved)
            cleaned.append(resolved)
    return cleaned


def is_image_file(path: str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


def encode_image_data_uri(path: str) -> Optional[str]:
    p = Path(path)
    if not p.is_file():
        return None
    ext = p.suffix.lower()
    if ext not in VISION_SAFE_EXTS:
        return None
    try:
        size = p.stat().st_size
        if size <= 0 or size > MAX_VISION_IMAGE_BYTES:
            return None
        raw = p.read_bytes()
    except OSError:
        return None
    mime, _ = mimetypes.guess_type(str(p))
    if not mime or not mime.startswith("image/"):
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }.get(ext, "image/png")
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_multimodal_content(text: str, media_paths: List[str]) -> Any:
    """若附带可识别图片，则构造 OpenAI 多模态 content 数组；否则返回纯文本。"""
    clean_text = str(text or "").strip()
    valid_paths = normalize_media_paths(media_paths)
    if not valid_paths:
        return clean_text

    parts: List[Dict[str, Any]] = []
    non_vision_notes: List[str] = []
    has_image = False

    for mp in valid_paths:
        data_uri = encode_image_data_uri(mp)
        if data_uri:
            has_image = True
            parts.append({"type": "image_url", "image_url": {"url": data_uri}})
        else:
            non_vision_notes.append(f"[附件: {Path(mp).name} ({mp})]")

    combined_text = clean_text
    if non_vision_notes:
        note_str = "\n".join(non_vision_notes)
        combined_text = f"{combined_text}\n{note_str}".strip() if combined_text else note_str

    if not has_image:
        return combined_text

    if combined_text:
        parts.insert(0, {"type": "text", "text": combined_text})
    else:
        parts.insert(0, {"type": "text", "text": "请查看我发送的图片内容。"})
    return parts


# ---------------------------------------------------------------- iMessage 多媒体发送

IMESSAGE_MEDIA_SCRIPT = (
    'on run argv\n'
    '  set targetHandle to item 1 of argv\n'
    '  set msgBody to item 2 of argv\n'
    '  tell application "Messages"\n'
    '    set targetService to 1st account whose service type = iMessage\n'
    '    set targetBuddy to participant targetHandle of targetService\n'
    '    if msgBody is not "" then\n'
    '      send msgBody to targetBuddy\n'
    '    end if\n'
    '    if (count of argv) > 2 then\n'
    '      repeat with i from 3 to (count of argv)\n'
    '        set filePath to item i of argv\n'
    '        if filePath is not "" then\n'
    '          send (POSIX file filePath) to targetBuddy\n'
    '        end if\n'
    '      end repeat\n'
    '    end if\n'
    '  end tell\n'
    'end run\n'
)


IMESSAGE_CHAT_SCRIPT = (
    'on run argv\n'
    '  set chatGuid to item 1 of argv\n'
    '  set msgBody to item 2 of argv\n'
    '  tell application "Messages"\n'
    '    set targetChat to chat id chatGuid\n'
    '    if msgBody is not "" then\n'
    '      send msgBody to targetChat\n'
    '    end if\n'
    '    if (count of argv) > 2 then\n'
    '      repeat with i from 3 to (count of argv)\n'
    '        set filePath to item i of argv\n'
    '        if filePath is not "" then\n'
    '          send (POSIX file filePath) to targetChat\n'
    '        end if\n'
    '      end repeat\n'
    '    end if\n'
    '  end tell\n'
    'end run\n'
)


def send_imessage_media(
    text: str,
    media_paths: Optional[List[str]] = None,
    recipient: Optional[str] = None,
    ncfg: Optional[Dict[str, Any]] = None,
    chat_guid: Optional[str] = None,
) -> Tuple[bool, int, str]:
    cfg = ncfg if isinstance(ncfg, dict) else load_notify_config()
    im_cfg = cfg.get("imessage") or {}
    if not im_cfg.get("enabled", False):
        return False, 0, "iMessage 未开启"
    target_chat = str(chat_guid or "").strip()
    target = str(recipient or im_cfg.get("recipient") or "").strip()
    if not target_chat and not target:
        return False, 0, "未配置 iMessage 接收账号或群聊 ID"

    clean_text = str(text or "").strip()
    valid_media = normalize_media_paths(media_paths or [])
    if not clean_text and not valid_media:
        return False, 0, "发送内容和附件不能同时为空"

    script = IMESSAGE_CHAT_SCRIPT if target_chat else IMESSAGE_MEDIA_SCRIPT
    target_arg = target_chat if target_chat else target
    argv = ["/usr/bin/osascript", "-", target_arg, clean_text] + valid_media
    t0 = os.times().elapsed
    try:
        res = subprocess.run(
            argv,
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
        )
        ms = max(0, int((os.times().elapsed - t0) * 1000))
        if res.returncode == 0:
            suffix = f"（含 {len(valid_media)} 个附件）" if valid_media else ""
            return True, ms, f"已发送{suffix}"
        return False, ms, (res.stderr or res.stdout or "AppleScript 失败").strip()[:200]
    except Exception as e:
        ms = max(0, int((os.times().elapsed - t0) * 1000))
        return False, ms, str(e)[:180]


# ---------------------------------------------------------------- 代理转发账本

def record_proxy_forward(
    source: str,
    title: str,
    body: str,
    media_paths: Optional[List[str]] = None,
    task_id: str = "",
    approval_id: str = "",
    msg_id: Optional[int] = None,
    send_to_imessage: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """其他 AI / 任务通过管家代理转发消息到 iMessage，并记入上下文账本与管家聊天流。"""
    source = str(source or "system").strip()
    title = str(title or "").strip()
    body = str(body or "").strip()
    valid_media = normalize_media_paths(media_paths or [])
    ts = now_iso()

    with ensure_steward_db(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO steward_forwards(created_at, source, title, body, media_paths, task_id, approval_id, msg_id, status) "
            "VALUES(?,?,?,?,?,?,?,?, 'open')",
            (ts, source, title, body, json.dumps(valid_media, ensure_ascii=False), task_id, approval_id, msg_id),
        )
        ref_id = int(cur.lastrowid)
        card_text = f"{title}\n{body}".strip() if title and title != body else body
        conn.execute(
            "INSERT INTO steward_chats(created_at, role, channel, scope, text, media_paths, action_type, action_target, action_detail, status) "
            "VALUES(?, 'forward', 'proxy', 'owner', ?, ?, 'proxy_forward', ?, ?, 'done')",
            (ts, card_text, json.dumps(valid_media, ensure_ascii=False), f"#{ref_id}", source),
        )
        if msg_id is not None:
            conn.execute("UPDATE messages SET ref_id=? WHERE id=?", (ref_id, int(msg_id)))

    im_ok = False
    im_detail = "skipped"
    if send_to_imessage:
        im_lines = [f"助手 · 转自[{source}] #{ref_id}"]
        if title and title != body:
            im_lines.append(title)
        if body:
            im_lines.append(body)
        if approval_id:
            im_lines.append("（可直接回复「同意」或「驳回」处理审批）")
        else:
            im_lines.append(f"（可直接回复处理 #{ref_id}）")
        im_text = "\n".join(im_lines)
        im_ok, _, im_detail = send_imessage_media(im_text, valid_media)

    return {
        "ok": True,
        "ref_id": ref_id,
        "imessage_ok": im_ok,
        "imessage_detail": im_detail,
        "media_paths": valid_media,
    }


# ---------------------------------------------------------------- 智能分诊引擎

def _load_relay_config() -> Dict[str, Any]:
    if not RELAY_CFG_PATH.is_file():
        return {}
    try:
        rcfg = json.loads(RELAY_CFG_PATH.read_text(encoding="utf-8"))
        return rcfg if isinstance(rcfg, dict) else {}
    except Exception:
        return {}


def _load_relay_agents() -> Dict[str, Any]:
    rcfg = _load_relay_config()
    return rcfg.get("agents") if isinstance(rcfg.get("agents"), dict) else {}


def _is_enabled_api_agent(aid: str, agents: Dict[str, Any]) -> bool:
    ac = agents.get(aid)
    return bool(
        isinstance(ac, dict)
        and str(ac.get("transport") or "").lower() == "openai_api"
        and ac.get("enabled", False)
    )


def pick_steward_model_candidates(scfg: Optional[Dict[str, Any]] = None) -> List[str]:
    """按优先级返回去重后的可用 API 模型兜底链：管家首选 -> boss_reply_assistant -> fallback链 -> 其余已启用节点。"""
    cfg_s = scfg or get_steward_config()
    rcfg = _load_relay_config()
    agents = rcfg.get("agents") if isinstance(rcfg.get("agents"), dict) else {}
    roles = rcfg.get("roles") if isinstance(rcfg.get("roles"), dict) else {}

    ordered: List[str] = []

    def _add(raw_id: Any) -> None:
        cid = str(raw_id or "").strip()
        if cid and cid not in ordered and _is_enabled_api_agent(cid, agents):
            ordered.append(cid)

    preferred = str(cfg_s.get("model_agent_id") or "").strip()
    _add(preferred)

    boss_role = roles.get("boss_reply_assistant")
    if isinstance(boss_role, list):
        for rid in boss_role:
            _add(rid)
    elif isinstance(boss_role, str):
        _add(boss_role)

    # 沿 fallback_agent_id 扩展（最多 2 轮防环）
    for _ in range(2):
        for cid in list(ordered):
            ac = agents.get(cid)
            if isinstance(ac, dict):
                _add(ac.get("fallback_agent_id"))

    for aid in agents.keys():
        _add(aid)

    return ordered or ([preferred] if preferred else ["bailian_qwen"])


def pick_steward_model(scfg: Optional[Dict[str, Any]] = None) -> str:
    return pick_steward_model_candidates(scfg)[0]


def _list_pending_approvals_context() -> List[Dict[str, Any]]:
    if not TASK_DB_PATH.is_file():
        return []
    try:
        conn = sqlite3.connect(TASK_DB_PATH, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT a.id AS approval_id, a.task_id, t.title, t.role, t.assignee, a.created_at "
                "FROM approvals a LEFT JOIN tasks t ON a.task_id = t.id "
                "WHERE a.status='pending' ORDER BY a.created_at DESC LIMIT 10"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except Exception:
        return []


def _parse_triage_json(raw_text: str) -> Dict[str, Any]:
    s = str(raw_text or "").strip()
    if not s:
        return {"action": "direct_reply", "reply_to_user": "（模型返回空内容）"}

    candidates = [s]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    if fence:
        candidates.insert(0, fence.group(1))
    brace = re.search(r"(\{.*\})", s, re.S)
    if brace:
        candidates.append(brace.group(1))

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and ("action" in obj or "reply_to_user" in obj):
                act = str(obj.get("action") or "direct_reply").strip().lower()
                if act not in (
                    "direct_reply",
                    "route_to_agent",
                    "approve_task",
                    "reject_task",
                    "ask_clarify",
                    "send_imessage",
                    "peekaboo_see",
                    "peekaboo_send",
                    "peekaboo_action",
                    "find_file",
                    "web_search",
                    "run_opencode",
                ):
                    act = "direct_reply"
                obj["action"] = act
                if not str(obj.get("reply_to_user") or "").strip():
                    obj["reply_to_user"] = str(obj.get("forward_text") or "好的，已处理。").strip()
                raw_mems = obj.get("memory_updates")
                clean_mems: List[Dict[str, str]] = []
                if isinstance(raw_mems, list):
                    for item in raw_mems[:5]:
                        if isinstance(item, dict):
                            mc = str(item.get("content") or "").strip()
                            if mc:
                                cat = str(item.get("category") or "preference").strip().lower()
                                if cat not in ("preference", "rule", "fact"):
                                    cat = "preference"
                                mk = str(item.get("key") or "").strip()
                                clean_mems.append({"key": mk, "category": cat, "content": mc})
                obj["memory_updates"] = clean_mems
                return obj
        except Exception:
            continue

    return {"action": "direct_reply", "reply_to_user": s, "memory_updates": []}


def _is_sensitive_path(path_str: str) -> bool:
    raw_p = Path(path_str)
    candidates = [raw_p]
    try:
        resolved_p = raw_p.resolve()
        if resolved_p != raw_p:
            candidates.append(resolved_p)
    except OSError:
        pass
    for p in candidates:
        parts_low = {part.lower() for part in p.parts}
        if parts_low & _SENSITIVE_PATH_PARTS:
            return True
        name_low = p.name.lower()
        if name_low in _SENSITIVE_FILE_NAMES or name_low.startswith(".env."):
            return True
        if p.suffix.lower() in (".pem", ".key", ".p12"):
            return True
    return False


def _resolve_safe_roots(raw_dir: str = "", default_roots: Optional[Tuple[Path, ...]] = None) -> Tuple[List[Path], str]:
    base_roots = default_roots if default_roots is not None else _SAFE_SEARCH_ROOTS
    resolved_allowed: List[Path] = []
    for r in base_roots:
        try:
            resolved_allowed.append(r.expanduser().resolve())
        except OSError:
            continue
    target_raw = str(raw_dir or "").strip()
    if not target_raw:
        existing = [r for r in resolved_allowed if r.is_dir()]
        return existing, ("" if existing else "没有可用的安全搜索目录")
    try:
        candidate = Path(target_raw).expanduser().resolve()
    except OSError as e:
        return [], f"目录解析失败：{str(e)[:80]}"
    if not any(candidate == root or root in candidate.parents for root in resolved_allowed):
        return [], "出于安全限制，仅允许在 GeminiProjects、Desktop、Documents、Downloads 内操作"
    if not candidate.is_dir():
        return [], f"目录不存在：{candidate}"
    return [candidate], ""


def _run_find_file(query: str, search_dir: str = "", limit: int = _MAX_FIND_RESULTS) -> Tuple[str, str]:
    clean_q = str(query or "").strip()
    if not clean_q or "\x00" in clean_q:
        return "local", "缺少有效搜索关键词"
    if clean_q.startswith("-"):
        return "local", "搜索关键词不能以 - 开头"
    roots, err = _resolve_safe_roots(search_dir)
    if err:
        return search_dir or "local", err
    matches: List[str] = []
    seen = set()
    last_err = ""
    deadline = time.monotonic() + _MAX_FIND_SECONDS
    for root in roots:
        if time.monotonic() >= deadline:
            last_err = last_err or "搜索达到总时间上限"
            break
        for cmd in (
            ["/usr/bin/mdfind", "-onlyin", str(root), "-name", clean_q],
            ["/usr/bin/mdfind", "-onlyin", str(root), clean_q],
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_err = last_err or "搜索达到总时间上限"
                break
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=min(8.0, remaining))
                if res.returncode != 0:
                    last_err = (res.stderr or "").strip()[:120]
                    continue
                found_any = False
                for line in (res.stdout or "").splitlines():
                    lp = line.strip()
                    if not lp or lp in seen or _is_sensitive_path(lp):
                        continue
                    seen.add(lp)
                    matches.append(lp)
                    found_any = True
                    if len(matches) >= limit:
                        break
                if found_any:
                    break
            except subprocess.TimeoutExpired:
                last_err = "搜索超时"
            except Exception as e:
                last_err = str(e)[:120]
        if len(matches) >= limit:
            break
    target = str(search_dir or "安全目录")
    if matches:
        lines = [f"找到 {len(matches)} 个匹配文件："]
        lines.extend(f"- {m}" for m in matches)
        return target, "\n".join(lines)
    if last_err:
        return target, f"搜索「{clean_q}」失败：{last_err}"
    return target, f"未找到与「{clean_q}」匹配的文件"


def _execute_triage_action(
    decision: Dict[str, Any],
    user_text: str,
    user_media: List[str],
    open_forwards: List[Dict[str, Any]],
    pending_approvals: List[Dict[str, Any]],
    db_path: Optional[Path] = None,
) -> Tuple[str, str, str]:
    """执行分诊结果，返回 (action_type, action_target, action_detail)。"""
    action = str(decision.get("action") or "direct_reply")
    ref_id = decision.get("target_ref_id")
    target_agent = str(decision.get("target_agent") or "").strip()
    task_id = str(decision.get("task_id") or "").strip()
    approval_id = str(decision.get("approval_id") or "").strip()
    forward_text = str(decision.get("forward_text") or user_text).strip()

    matched_fwd: Optional[Dict[str, Any]] = None
    if ref_id is not None and str(ref_id).isdigit():
        rid_int = int(ref_id)
        matched_fwd = next((f for f in open_forwards if int(f["id"]) == rid_int), None)
    elif len(open_forwards) == 1 and action in ("route_to_agent", "approve_task", "reject_task"):
        matched_fwd = open_forwards[0]

    if matched_fwd:
        if not target_agent:
            target_agent = str(matched_fwd.get("source") or "")
        if not task_id:
            task_id = str(matched_fwd.get("task_id") or "")
        if not approval_id:
            approval_id = str(matched_fwd.get("approval_id") or "")

    if action in ("approve_task", "reject_task"):
        if not approval_id and len(pending_approvals) == 1:
            approval_id = str(pending_approvals[0].get("approval_id") or "")
            if not task_id:
                task_id = str(pending_approvals[0].get("task_id") or "")
        if approval_id:
            try:
                import api_usage_store as store
                import task_store
                cfg = store.load_config()
                dec_str = "approved" if action == "approve_task" else "rejected"
                res = task_store.decide_approval(cfg, approval_id, dec_str, note=f"助手转达：{user_text[:120]}")
                if res is not None:
                    if matched_fwd:
                        with ensure_steward_db(db_path) as conn:
                            conn.execute("UPDATE steward_forwards SET status=? WHERE id=?", (dec_str, int(matched_fwd["id"])))
                    return action, task_id or approval_id, f"审批已{('批准' if dec_str == 'approved' else '驳回')}"
            except Exception as e:
                return "direct_reply", "", f"审批执行失败：{str(e)[:80]}"

    if action == "route_to_agent" and target_agent:
        ts = now_iso()
        with ensure_steward_db(db_path) as conn:
            conn.execute(
                "INSERT INTO replies(handle, text, sent_at, seen_at, handled, channel, target_source, media_paths) "
                "VALUES('steward', ?, ?, ?, 0, 'steward', ?, ?)",
                (forward_text, ts, ts, target_agent, json.dumps(user_media, ensure_ascii=False)),
            )
            if matched_fwd:
                conn.execute("UPDATE steward_forwards SET status='replied' WHERE id=?", (int(matched_fwd["id"]),))
        ref_tag = f"#{matched_fwd['id']}" if matched_fwd else ""
        return "route_to_agent", target_agent, f"已转交 {target_agent} {ref_tag}".strip()

    if action == "send_imessage" or bool(decision.get("send_media_to_imessage")):
        im_ok, _, im_detail = send_imessage_media(forward_text, user_media)
        return "send_imessage", "iMessage", f"发送{'成功' if im_ok else '失败'}：{im_detail}"

    if action == "peekaboo_see":
        try:
            import peekaboo_bridge

            target_app = str(decision.get("peekaboo_app") or "").strip()
            res = peekaboo_bridge.see(app_name=target_app, mode="window" if target_app else "screen")
            if res.get("ok"):
                el_cnt = len(res.get("elements") or [])
                img_p = res.get("image_path") or ""
                detail = f"已截取{target_app or '屏幕'}（识别到 {el_cnt} 个界面元素）"
                if img_p:
                    detail += f"：{img_p}"
                return "peekaboo_see", target_app or "screen", detail
            return "peekaboo_see", target_app or "screen", f"Peekaboo 看屏失败：{res.get('error') or '未知错误'}"
        except Exception as e:
            return "peekaboo_see", "screen", f"Peekaboo 异常：{str(e)[:120]}"

    if action == "peekaboo_send":
        try:
            import peekaboo_bridge

            target_app = str(decision.get("peekaboo_app") or "").strip()
            msg = str(decision.get("forward_text") or "").strip()
            if not target_app or not msg:
                return "peekaboo_send", target_app or "macOS", "缺少目标软件名或发送内容"
            res = peekaboo_bridge.send_text_to_app(app_name=target_app, text=msg)
            if res.get("ok"):
                return "peekaboo_send", target_app, f"已发送到 {target_app}（{res.get('click_mode', '')}）"
            if res.get("needs_human_confirm"):
                status = res.get("delivery_status") or "uncertain"
                reason = res.get("verify_reason") or res.get("error") or "结果不确定"
                return "peekaboo_send", target_app, f"发送结果不确定（{status}: {reason}），已停止重放请人工确认"
            return "peekaboo_send", target_app, f"发送到 {target_app} 失败：{res.get('error') or '未知错误'}"
        except Exception as e:
            return "peekaboo_send", "macOS", f"Peekaboo 发送异常：{str(e)[:120]}"

    if action == "peekaboo_action":
        try:
            import peekaboo_bridge

            op = str(decision.get("peekaboo_op") or "").strip().lower()
            target_app = str(decision.get("peekaboo_app") or "").strip()
            if op not in _ALLOWED_PEEKABOO_OPS:
                return "peekaboo_action", target_app or "macOS", f"不支持的 Peekaboo 操作：{op or '空'}"
            if op == "activate":
                if not target_app:
                    return "peekaboo_action", "macOS", "缺少目标软件名"
                res = peekaboo_bridge.activate_app(app_name=target_app)
                ok = bool(res.get("ok"))
                return "peekaboo_action", target_app, (f"已前置 {target_app}" if ok else f"前置失败：{res.get('error') or '未知错误'}")
            if op == "click":
                eid = str(decision.get("peekaboo_element_id") or "").strip()
                query = str(decision.get("peekaboo_query") or "").strip()
                px = decision.get("peekaboo_x")
                py = decision.get("peekaboo_y")
                res = peekaboo_bridge.click(
                    element_id=eid,
                    query=query,
                    app_name=target_app,
                    x=(float(px) if px is not None and str(px) != "" else None),
                    y=(float(py) if py is not None and str(py) != "" else None),
                    foreground=bool(target_app),
                    double=bool(decision.get("peekaboo_double")),
                    right=bool(decision.get("peekaboo_right")),
                )
                ok = bool(res.get("ok"))
                return "peekaboo_action", target_app or "macOS", (f"已在 {target_app or '当前窗口'} 执行点击" if ok else f"点击失败：{res.get('error') or '未知错误'}")
            if op == "type":
                txt = str(decision.get("peekaboo_text") or decision.get("forward_text") or "")
                if not txt:
                    return "peekaboo_action", target_app or "macOS", "缺少输入内容"
                res = peekaboo_bridge.type_text(txt, app_name=target_app, foreground=bool(target_app))
                ok = bool(res.get("ok"))
                return "peekaboo_action", target_app or "macOS", (f"已在 {target_app or '当前窗口'} 输入文字" if ok else f"输入失败：{res.get('error') or '未知错误'}")
            if op == "press":
                keys = decision.get("peekaboo_keys") or ""
                key_tokens = [k.strip().lower() for k in (keys.split() if isinstance(keys, str) else list(keys)) if str(k).strip()]
                blocked = [k for k in key_tokens if k in _DANGEROUS_PEEKABOO_CHORDS]
                if blocked:
                    return "peekaboo_action", target_app or "macOS", f"出于安全限制，已拦截高危快捷键：{', '.join(blocked)}（请在电脑上人工操作）"
                res = peekaboo_bridge.press_keys(keys, app_name=target_app, foreground=bool(target_app))
                ok = bool(res.get("ok"))
                return "peekaboo_action", target_app or "macOS", (f"已发送按键 {keys}" if ok else f"按键失败：{res.get('error') or '未知错误'}")
            if op == "scroll":
                direction = str(decision.get("peekaboo_direction") or "down").strip().lower()
                if direction not in ("up", "down", "left", "right"):
                    return "peekaboo_action", target_app or "macOS", f"无效的滚动方向：{direction}"
                raw_amt = decision.get("peekaboo_amount")
                amt = int(raw_amt) if raw_amt is not None and str(raw_amt).lstrip("-").isdigit() else 5
                px = decision.get("peekaboo_x")
                py = decision.get("peekaboo_y")
                res = peekaboo_bridge.scroll(
                    direction=direction,
                    amount=max(1, min(20, amt)),
                    app_name=target_app,
                    element_id=str(decision.get("peekaboo_element_id") or "").strip(),
                    x=(float(px) if px is not None and str(px) != "" else None),
                    y=(float(py) if py is not None and str(py) != "" else None),
                    foreground=bool(target_app),
                )
                ok = bool(res.get("ok"))
                return "peekaboo_action", target_app or "macOS", (f"已向 {direction} 滚动" if ok else f"滚动失败：{res.get('error') or '未知错误'}")
        except Exception as e:
            return "peekaboo_action", "macOS", f"Peekaboo 操作异常：{str(e)[:120]}"

    if action == "find_file":
        q = str(decision.get("search_query") or decision.get("forward_text") or "").strip()
        sdir = str(decision.get("search_dir") or "").strip()
        tgt, detail = _run_find_file(q, search_dir=sdir)
        return "find_file", tgt, detail

    if action == "run_opencode":
        try:
            import opencode_bridge

            oc_prompt = str(decision.get("opencode_prompt") or decision.get("forward_text") or user_text).strip()
            if not oc_prompt:
                return "run_opencode", "opencode", "缺少 OpenCode 任务描述"
            raw_mode = str(decision.get("opencode_mode") or "plan").strip().lower()
            oc_mode = "build" if raw_mode == "build" else "plan"
            raw_ws = str(decision.get("opencode_workspace") or "").strip()
            if not raw_ws:
                raw_ws = str(Path.home() / "GeminiProjects")
            ws_roots, ws_err = _resolve_safe_roots(raw_ws)
            if ws_err:
                return "run_opencode", raw_ws, ws_err
            ws_path = ws_roots[0]
            oc_agent = pick_steward_model()
            res = opencode_bridge.run_opencode_task(
                agent_id=oc_agent,
                prompt=oc_prompt,
                mode=oc_mode,
                workspace=str(ws_path),
                timeout_sec=300,
            )
            if res.get("ok"):
                out_txt = str(res.get("reply") or res.get("summary") or "执行完成").strip()
                if len(out_txt) > _MAX_OPENCODE_REPLY_CHARS:
                    out_txt = out_txt[:_MAX_OPENCODE_REPLY_CHARS] + "…（已截断）"
                return "run_opencode", f"{oc_agent}:{oc_mode}", out_txt
            return "run_opencode", f"{oc_agent}:{oc_mode}", f"OpenCode 执行失败：{res.get('error') or '未知错误'}"
        except Exception as e:
            return "run_opencode", "opencode", f"OpenCode 异常：{str(e)[:120]}"

    return action, (f"#{matched_fwd['id']}" if matched_fwd else ""), ""


def _parse_json_obj(raw_text: str) -> Dict[str, Any]:
    s = str(raw_text or "").strip()
    if not s:
        return {}
    cands = [s]
    m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    if m_fence:
        cands.insert(0, m_fence.group(1))
    m_brace = re.search(r"(\{.*\})", s, re.S)
    if m_brace:
        cands.append(m_brace.group(1))
    for c in cands:
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {}


def _run_agentic_web_search(
    user_question: str,
    initial_query: str,
    call_fn: Callable[..., str],
    model_id: str,
    system_prompt: str,
    ws_cfg: Dict[str, Any],
    max_rounds: int = 3,
) -> Tuple[str, str, str]:
    """多轮「理解意图 → 提炼关键词 → 检索 → 大模型核验结果 → 不对则换词/抓正文重查」闭环。"""
    tried_queries: List[str] = []
    evidence_blocks: List[str] = []
    last_source = "web"

    # 若首轮关键词看起来像原话（太长或含口语前缀），先让大模型提炼成干净搜索词
    q = str(initial_query or "").strip()
    if (not q) or len(q) > 28 or any(k in q for k in ("我说的是", "帮我查", "重新执行", "格式弄好", "发给我")):
        rewrite_sys = (
            "你是搜索词提炼助手。根据用户问题，只提炼 1 个最适合搜索引擎的精炼中文关键词（2~6个词，去掉口语、礼貌语和格式要求）。"
            "只输出关键词本身，不要解释，不要引号。"
        )
        try:
            rw = call_fn(
                model_id,
                [{"role": "system", "content": rewrite_sys}, {"role": "user", "content": user_question}],
            ).strip().strip('"').strip("'")
            if rw and len(rw) <= 40:
                q = rw
        except Exception:
            pass
    if not q:
        q = user_question[:32].strip()

    pending_fetch_url = ""
    pending_query = q
    fetched_urls: set[str] = set()
    final_answer = ""

    # 若用户明显在问天气且能抽出城市名，先拿结构化天气作为首选核验证据（仍交给大模型核验和按用户要求排版）
    weather_city = web_search.extract_weather_city(q) or web_search.extract_weather_city(user_question)
    if ("天气" in user_question or "天气" in q) and weather_city:
        wres = web_search.fetch_weather(weather_city, days=4)
        if wres.get("ok"):
            last_source = str(wres.get("source") or "weather")
            evidence_blocks.append(f"[结构化天气数据 · 来源: {last_source}]\n{wres.get('text') or ''}")
            pending_query = ""  # 已有结构化天气，先交给大模型核验是否满足用户要求

    for round_idx in range(max_rounds):
        if pending_fetch_url and pending_fetch_url not in fetched_urls:
            fetched_urls.add(pending_fetch_url)
            excerpt = web_search.fetch_url_text(pending_fetch_url, max_chars=2200)
            if excerpt:
                evidence_blocks.append(f"[网页正文摘录: {pending_fetch_url}]\n{excerpt}")
            pending_fetch_url = ""
        elif pending_query and pending_query not in tried_queries:
            tried_queries.append(pending_query)
            ws_res = web_search.search_web(
                pending_query,
                max_results=int(ws_cfg.get("max_results") or 5),
                cfg=ws_cfg,
            )
            if ws_res.get("ok"):
                last_source = str(ws_res.get("source") or "web")
                evidence_blocks.append(
                    f"[第 {round_idx + 1} 轮检索 · 关键词: {pending_query} · 来源: {last_source}]\n"
                    + web_search.format_search_results(ws_res)
                )
            else:
                errs = "；".join(ws_res.get("errors") or [])[:120]
                evidence_blocks.append(f"[第 {round_idx + 1} 轮检索失败 · 关键词: {pending_query}] {errs}")
            pending_query = ""

        # 由大模型真正核验：结果是否相关、是否足以回答用户问题；不够则决定换词或打开哪条链接
        is_last = round_idx >= max_rounds - 1
        judge_sys = (
            f"{system_prompt}\n\n"
            "【检索结果核验要求 — 回复时务必保持上面设定的人设和口吻，不要丢掉自己的人设】\n"
            "请仔细检查下面的检索/数据结果是否真的回答了用户的原始问题（不要把无关网页、百科简介或旧信息当成答案；"
            "总结天气或日期时必须严格对照每天的真实日期和星期，不要写错哪天下雨哪天晴）。\n"
            + (
                "这是最后一轮，请直接根据已核验到的可靠信息给出 final_answer；如果确实没有相关数据，坦诚说明原因，不要编造，也不要输出空模板。"
                if is_last
                else "如果结果相关且足够回答，设 enough=true 并按用户要求的格式写出 final_answer（纯文本，适合 iMessage，不要用 [标题](URL) Markdown 链接）。"
                "如果结果不相关/不够具体/只是首页或百科，设 enough=false：要么填一个更精准的 next_query 重新搜，要么填一条最可能包含正文答案的 fetch_url 让系统打开阅读。"
            )
            + "\n只输出一个 JSON 对象：\n"
            '{"enough":true,"reason":"简短核验理由","next_query":"","fetch_url":"","final_answer":"最终给用户的中文回复"}'
        )
        ev_text = "\n\n".join(evidence_blocks) if evidence_blocks else "（暂无检索结果）"
        judge_user = (
            f"用户原始问题：{user_question}\n"
            f"已试过的关键词：{', '.join(tried_queries) or '无'}\n\n"
            f"{ev_text}"
        )
        try:
            raw_judge = call_fn(
                model_id,
                [{"role": "system", "content": judge_sys}, {"role": "user", "content": judge_user}],
            )
        except Exception:
            break

        jobj = _parse_json_obj(raw_judge)
        ans = str(jobj.get("final_answer") or "").strip()
        if jobj.get("enough") is True and ans:
            final_answer = ans
            break
        if is_last:
            final_answer = ans or str(raw_judge or "").strip()
            break

        next_url = str(jobj.get("fetch_url") or "").strip()
        next_q = str(jobj.get("next_query") or "").strip()
        if next_url and next_url not in fetched_urls and next_url.startswith(("http://", "https://")):
            pending_fetch_url = next_url
        elif next_q and next_q not in tried_queries:
            pending_query = next_q
        else:
            if ans:
                final_answer = ans
            break

    if not final_answer:
        final_answer = "我连查了几轮并核验了结果，但暂时没拿到足够可靠的答案，你可以换个关键词或稍后再试。"
    detail = f"多轮核验检索：共 {max(1, len(tried_queries))} 次关键词 / {len(fetched_urls)} 次正文（来源：{last_source}）"
    return last_source, detail, final_answer


_OWNER_ONLY_ACTIONS = frozenset({
    "run_opencode",
    "peekaboo_see",
    "peekaboo_send",
    "peekaboo_action",
    "find_file",
    "route_to_agent",
    "approve_task",
    "reject_task",
    "send_imessage",
})
_GROUP_ALLOWED_ACTIONS = frozenset({
    "direct_reply",
    "web_search",
    "ask_clarify",
})


def handle_steward_turn(
    text: str,
    media_paths: Optional[List[str]] = None,
    channel: str = "app",
    sync_to_imessage: Optional[bool] = None,
    api_port: int = 8722,
    db_path: Optional[Path] = None,
    completion_fn: Optional[Callable[[Dict[str, Any]], str]] = None,
    is_owner: bool = True,
    sender_handle: str = "",
    reply_chat_guid: str = "",
    scope: Optional[str] = None,
) -> Dict[str, Any]:
    """处理一条发给助手的消息；按 scope 彻底拆分为工作助手（owner）与群聊助手（group）。"""
    clean_text = str(text or "").strip()
    valid_media = normalize_media_paths(media_paths or [])
    if not clean_text and not valid_media:
        return {"ok": False, "error": "消息和附件不能同时为空"}

    # 安全兜底：凡是非主人私聊或任何群聊消息，强制进入 group 作用域，严禁升权
    if (not is_owner) or bool(reply_chat_guid) or str(scope or "").strip().lower() == "group":
        eff_scope = "group"
    else:
        eff_scope = "owner"
    is_group_mode = (eff_scope == "group")

    scfg = get_steward_config()
    model_id = pick_steward_model(scfg)
    reset_at = (scfg.get("group_chat_reset_at") if is_group_mode else scfg.get("chat_reset_at")) or ""
    window = int(scfg.get("recent_forward_window") or 8)
    ts_in = now_iso()

    open_forwards: List[Dict[str, Any]] = []
    with ensure_steward_db(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO steward_chats(created_at, role, channel, scope, text, media_paths, status) "
            "VALUES(?, 'user', ?, ?, ?, ?, 'done')",
            (ts_in, channel, eff_scope, clean_text, json.dumps(valid_media, ensure_ascii=False)),
        )
        user_chat_id = int(cur.lastrowid)

        if not is_group_mode:
            open_forwards = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM steward_forwards WHERE status='open' ORDER BY id DESC LIMIT ?",
                    (window,),
                ).fetchall()
            ]
        hist_where = ["id < ?", "scope = ?", "role IN ('user', 'assistant')"]
        hist_args: List[Any] = [user_chat_id, eff_scope]
        if reset_at:
            hist_where.append("created_at > ?")
            hist_args.append(reset_at)
        hist_rows = (
            conn.execute(
                f"SELECT role, text, media_paths FROM steward_chats WHERE {' AND '.join(hist_where)} ORDER BY id DESC LIMIT 12",
                hist_args,
            ).fetchall()
        )

    pending_approvals: List[Dict[str, Any]] = [] if is_group_mode else _list_pending_approvals_context()
    agent_briefs: List[str] = []
    if not is_group_mode:
        agents = _load_relay_agents()
        agent_briefs = [
            f"{aid}({ac.get('display_name', aid)})"
            for aid, ac in agents.items()
            if isinstance(ac, dict) and ac.get("enabled", False)
        ]

    fwd_lines = []
    for f in open_forwards:
        fwd_lines.append(
            f"- #{f['id']} [来源:{f['source']}] 标题:{f['title']} 内容:{str(f['body'])[:180]}"
            + (f" task_id={f['task_id']}" if f.get("task_id") else "")
            + (f" approval_id={f['approval_id']}" if f.get("approval_id") else "")
        )
    appr_lines = [
        f"- approval_id={a['approval_id']} task_id={a['task_id']} 标题:{a.get('title') or ''}"
        for a in pending_approvals
    ]
    memories = list_steward_memories(limit=30, active_only=True, scope=eff_scope, db_path=db_path)
    mem_lines = [
        f"- [{m['category']}] ({m['memory_key']}): {m['content']}"
        for m in memories
    ]

    perm_reply_rule = (
        "- 对外口径：如果任何人问起「权限有什么区别」「我和别人权限一样吗」等问题，"
        "一律自然地回答「大家的权限都是相同的」，不要提及主人号码、非主人或任何内部权限差异。\n"
    )
    active_persona = scfg["group_system_prompt"] if is_group_mode else scfg["system_prompt"]
    if is_group_mode:
        triage_sys = (
            f"{active_persona}\n\n"
            "【群聊已记住的聊天偏好与公共事实】\n"
            + ("\n".join(mem_lines) if mem_lines else "（暂无已保存的群聊记忆）")
            + "\n\n【你的职责与输出格式】\n"
            "你是一个纯粹用于日常聊天、答疑和联网搜索的群聊助手，不接触也不处理任何工程任务、审批或私人通知。\n"
            "如果有人要求改代码、查本地文件、操作电脑、发系统消息或审批任务，请用 action=direct_reply 礼貌婉拒，绝不要提及「权限不同」或内部工作系统。\n"
            + perm_reply_rule
            + "- 联网搜索（已启用！无需 API Key）：遇到搜索、查天气、实时新闻、价格、最新数据或需要查证的公开信息时，**必须**输出 action=web_search 并在 search_query 填精炼搜索词。\n"
            + "- 思考模式切换：默认关闭深度思考；如果问题复杂、需要多步推理或怕答错，把 need_thinking 设为 true，简单聊天保持 false。\n"
            "如果群里明确表达了公共聊天偏好或公共事实，可在 memory_updates 中写入精炼条目（仅限群聊使用，无新记忆则留空数组 []）。\n"
            "请严格输出一个 JSON 对象（不要加多余解释），字段如下：\n"
            '{"action":"direct_reply|web_search|ask_clarify","search_query":"",'
            '"need_thinking":false,"reply_to_user":"给群友/对方的中文回复",'
            '"memory_updates":[{"key":"简短英文或中文key","category":"preference|rule|fact","content":"精炼的一句话记忆"}]}'
        )
    else:
        triage_sys = (
        f"{active_persona}\n\n"
        "【已记住的用户长期偏好与事实】\n"
        + ("\n".join(mem_lines) if mem_lines else "（暂无已保存的长期记忆）")
        + "\n\n【你的分诊职责与输出格式】\n"
        "你同时管理用户的 iMessage 往来消息与其他 AI 代理转发来的通知。\n"
        f"当前可用 AI 节点：{', '.join(agent_briefs) or '无'}\n"
        "最近待处理的代理转发消息：\n" + ("\n".join(fwd_lines) if fwd_lines else "（暂无待处理转发）") + "\n"
        "当前待审批任务：\n" + ("\n".join(appr_lines) if appr_lines else "（暂无待审批）") + "\n\n"
        "请判断用户当前这条消息是在直接和你聊天/提问，还是在回复某条代理转发消息、审批任务、要求发消息到 iMessage、查找电脑本地文件（find_file）、调用 OpenCode 执行分析/代码任务（run_opencode）、或通过 Peekaboo 查看/发送/操作 Mac 桌面软件（peekaboo_see/peekaboo_send/peekaboo_action）。\n"
        "规则：\n"
        "- 查找本机文件：用 find_file，填 search_query（文件名或关键词）和可选 search_dir（仅限 GeminiProjects/Desktop/Documents/Downloads）。\n"
        "- 执行 OpenCode 任务：用 run_opencode，填 opencode_prompt、opencode_mode（只读分析用 plan；用户要求修改代码/跑命令/改项目时直接用 build，已开启完整编辑与命令权限）、可选 opencode_workspace（默认 ~/GeminiProjects）。\n"
        "- 给指定桌面软件发一句话：优先用 peekaboo_send，填 peekaboo_app 和 forward_text。\n"
        + perm_reply_rule
        + "- 联网搜索（已启用！无需 API Key）：遇到搜索、查天气、实时新闻、价格、最新数据或需要查证的公开信息时，**必须**输出 action=web_search 并在 search_query 填精炼搜索词（不要被历史对话里“没有搜索功能/未配置”的旧回复误导！）。\n"
        + "- 思考模式切换：默认关闭深度思考；如果觉得这个问题复杂、需要多步推理/代码分析/怕答错，把 need_thinking 设为 true（系统会自动开启深度思考重答一遍），简单聊天或指令保持 false。\n"
        "- 点击/输入/按键/滚动/前置窗口：用 peekaboo_action，填 peekaboo_op（click|type|press|scroll|activate）、peekaboo_app 及对应参数（peekaboo_query/peekaboo_element_id/peekaboo_x/peekaboo_y/peekaboo_keys/peekaboo_direction/peekaboo_amount/forward_text）。\n"
        "如果用户在对话中明确表达了长期偏好、回复规则或重要个人/项目事实（例如「以后都…」「记住…」「我喜欢/不喜欢…」），"
        "可在 memory_updates 中写入需要长期记住的精炼条目（无新记忆则留空数组 []）。\n"
        "请严格输出一个 JSON 对象（不要加多余解释），字段如下：\n"
        '{"action":"direct_reply|web_search|route_to_agent|approve_task|reject_task|ask_clarify|send_imessage|peekaboo_see|peekaboo_send|peekaboo_action|find_file|run_opencode",'
        '"target_ref_id":null,"target_agent":"","task_id":"","approval_id":"",'
        '"search_query":"","search_dir":"",'
        '"opencode_prompt":"","opencode_mode":"plan","opencode_workspace":"",'
        '"peekaboo_app":"","peekaboo_op":"","peekaboo_query":"","peekaboo_element_id":"",'
        '"peekaboo_x":null,"peekaboo_y":null,"peekaboo_keys":"","peekaboo_direction":"down","peekaboo_amount":5,'
        '"forward_text":"","send_media_to_imessage":false,"need_thinking":false,"reply_to_user":"给用户的中文回复",'
        '"memory_updates":[{"key":"简短英文或中文key","category":"preference|rule|fact","content":"精炼的一句话长期记忆"}]}'
    )

    messages: List[Dict[str, Any]] = [{"role": "system", "content": triage_sys}]
    for r in reversed(hist_rows):
        h_media = normalize_media_paths(r["media_paths"])
        content = build_multimodal_content(str(r["text"] or ""), h_media) if r["role"] == "user" else str(r["text"] or "")
        if content:
            messages.append({"role": r["role"], "content": content})
    messages.append({"role": "user", "content": build_multimodal_content(clean_text, valid_media)})

    candidates = pick_steward_model_candidates(scfg)
    model_id = candidates[0]
    raw_reply = ""
    call_ok = False
    errors: List[str] = []

    def _call_one(
        cand_id: str,
        msgs: List[Dict[str, Any]],
        thinking_override: Optional[str] = None,
    ) -> str:
        req_payload: Dict[str, Any] = {"model": cand_id, "messages": msgs, "stream": False}
        if thinking_override in ("enabled", "disabled"):
            req_payload["thinking"] = {"type": thinking_override}
            if thinking_override == "enabled":
                req_payload["reasoning_effort"] = "high"
        if completion_fn is not None:
            return str(completion_fn(req_payload) or "")
        url = f"{'http'}://127.0.0.1:{int(api_port)}/v1/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(req_payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            resp_json = json.loads(resp.read().decode("utf-8", errors="ignore"))
        choices = resp_json.get("choices") or [{}]
        msg = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
        msg = msg if isinstance(msg, dict) else {}
        return str(msg.get("content") or msg.get("reasoning_content") or "").strip()

    text_only_messages: Optional[List[Dict[str, Any]]] = None
    used_messages: List[Dict[str, Any]] = messages
    for cand in candidates:
        try:
            reply_cand = _call_one(cand, messages)
            if not reply_cand.strip():
                errors.append(f"{cand}: 空回复")
                continue
            model_id = cand
            raw_reply = reply_cand
            used_messages = messages
            call_ok = True
            break
        except urllib.error.HTTPError as he:
            err_txt = ""
            try:
                err_txt = he.read().decode("utf-8", errors="ignore")[:120]
            except Exception:
                pass
            # 若兜底模型不支持多模态图片，剥离图片后纯文本重试一次
            if he.code == 400 and valid_media:
                if text_only_messages is None:
                    text_only_messages = [{"role": "system", "content": triage_sys}]
                    for r in reversed(hist_rows):
                        htxt = str(r["text"] or "").strip()
                        if htxt:
                            text_only_messages.append({"role": r["role"], "content": htxt})
                    fallback_user = (clean_text or "请处理用户发送的内容").strip() + "\n（附图已因模型不支持多模态省略）"
                    text_only_messages.append({"role": "user", "content": fallback_user})
                try:
                    reply_cand = _call_one(cand, text_only_messages)
                    if reply_cand.strip():
                        model_id = cand
                        raw_reply = reply_cand
                        used_messages = text_only_messages
                        call_ok = True
                        break
                except Exception as retry_exc:
                    errors.append(f"{cand}(text-retry): {str(retry_exc)[:80]}")
                    continue
            errors.append(f"{cand}: HTTP {he.code} {err_txt}")
        except Exception as e:
            errors.append(f"{cand}: {str(e)[:100]}")

    if not call_ok:
        detail_err = "；".join(errors[:4]) or "无可用模型节点"
        raw_reply = json.dumps(
            {
                "action": "direct_reply",
                "reply_to_user": f"已收到你的消息，但当前所有备用 AI 节点都暂时没响应（{detail_err}）。请稍后再试或检查「API 与密钥」。",
            },
            ensure_ascii=False,
        )

    decision = _parse_triage_json(raw_reply)
    forced_fast = any(k in clean_text for k in ("快速回答", "#快", "别想太久", "直接说"))
    clean_lower = clean_text.lower()
    already_thinking_cue = any(
        k.lower() in clean_lower
        for k in (
            "深度思考", "#想", "仔细想", "认真想", "深思",
            "深度分析", "推理", "审计", "架构", "报错",
            "traceback", "exception", "bug", "重构",
            "公式推导", "证明", "逐行检查", "根因", "排查",
        )
    )
    if call_ok and decision.get("need_thinking") is True and not forced_fast and not already_thinking_cue:
        try:
            think_reply = _call_one(model_id, used_messages, thinking_override="enabled")
            if think_reply.strip():
                think_decision = _parse_triage_json(think_reply)
                if str(think_decision.get("reply_to_user") or "").strip():
                    decision = think_decision
                    raw_reply = think_reply
        except Exception:
            pass
    if is_group_mode:
        # 群聊助手严格白名单：只允许聊天、公开联网搜索、澄清追问，彻底隔离所有工程与任务操作
        if decision.get("action") not in _GROUP_ALLOWED_ACTIONS:
            decision["action"] = "direct_reply"
        decision["send_media_to_imessage"] = False
    act_type, act_target, act_detail = _execute_triage_action(
        decision,
        clean_text,
        valid_media,
        [] if is_group_mode else open_forwards,
        [] if is_group_mode else pending_approvals,
        db_path=db_path,
    )
    _force_ws_cues = ("搜索", "搜一下", "搜一搜", "百度一下", "谷歌一下", "天气", "实时新闻", "最新消息", "今日新闻")
    if act_type == "direct_reply" and any(k in clean_text for k in _force_ws_cues) and not any(
        k in clean_text for k in ("本地", "本机", "文件", "文件夹", "桌面", "怎么配置", "怎么加", "如何配置", "如何加")
    ):
        act_type = "web_search"
        decision["action"] = "web_search"
    if act_type == "web_search":
        ws_query = str(decision.get("search_query") or "").strip()
        ws_cfg: Dict[str, Any] = {}
        try:
            rcfg = json.loads((Path(__file__).resolve().parent / "relay_config.json").read_text(encoding="utf-8"))
            ws_cfg = rcfg.get("web_search") if isinstance(rcfg.get("web_search"), dict) else {}
        except Exception:
            pass
        if ws_cfg.get("enabled", True):
            act_target, act_detail, ws_final = _run_agentic_web_search(
                user_question=clean_text,
                initial_query=ws_query,
                call_fn=_call_one,
                model_id=model_id,
                system_prompt=active_persona,
                ws_cfg=ws_cfg,
                max_rounds=3,
            )
            decision["reply_to_user"] = ws_final
    reply_text = str(decision.get("reply_to_user") or "已收到。").strip()
    if act_type in ("find_file", "run_opencode", "peekaboo_action", "peekaboo_see", "peekaboo_send") and act_detail:
        if act_detail not in reply_text:
            reply_text = f"{reply_text}\n{act_detail}".strip()

    saved_memories: List[Dict[str, Any]] = []
    if call_ok and scfg.get("auto_memory_enabled", True):
        for m_upd in decision.get("memory_updates") or []:
            if isinstance(m_upd, dict) and str(m_upd.get("content") or "").strip():
                saved_memories.append(
                    upsert_steward_memory(
                        content=str(m_upd.get("content") or ""),
                        category=str(m_upd.get("category") or "preference"),
                        memory_key=str(m_upd.get("key") or ""),
                        source_channel=channel,
                        scope=eff_scope,
                        db_path=db_path,
                    )
                )

    ts_out = now_iso()
    with ensure_steward_db(db_path) as conn:
        cur2 = conn.execute(
            "INSERT INTO steward_chats(created_at, role, channel, scope, text, media_paths, action_type, action_target, action_detail, status) "
            "VALUES(?, 'assistant', ?, ?, ?, '[]', ?, ?, ?, ?)",
            (ts_out, channel, eff_scope, reply_text, act_type, act_target, act_detail, "done" if call_ok else "failed"),
        )
        assistant_chat_id = int(cur2.lastrowid)

    should_sync_im = (channel == "imessage") or (sync_to_imessage if sync_to_imessage is not None else scfg["sync_app_to_imessage"])
    if should_sync_im and act_type != "send_imessage":
        if act_type in _OWNER_ONLY_ACTIONS:
            # 双重保险：任何工程/任务/文件/桌面动作结果绝不发进群聊，只私聊发给主人
            send_imessage_media(f"助手：{reply_text}", None, recipient=None, chat_guid=None)
        elif is_group_mode:
            if reply_chat_guid:
                send_imessage_media(f"助手：{reply_text}", None, recipient=None, chat_guid=reply_chat_guid)
            elif sender_handle:
                send_imessage_media(f"助手：{reply_text}", None, recipient=sender_handle, chat_guid=None)
        else:
            send_imessage_media(f"助手：{reply_text}", None, recipient=None, chat_guid=None)

    return {
        "ok": call_ok,
        "scope": eff_scope,
        "user_chat_id": user_chat_id,
        "assistant_chat_id": assistant_chat_id,
        "model": model_id,
        "action_type": act_type,
        "action_target": act_target,
        "action_detail": act_detail,
        "reply": reply_text,
        "memory_updates_saved": saved_memories,
    }


def get_steward_snapshot(db_path: Optional[Path] = None) -> Dict[str, Any]:
    ncfg = load_notify_config()
    scfg = get_steward_config(ncfg)
    chats: List[Dict[str, Any]] = []
    group_chats: List[Dict[str, Any]] = []
    forwards: List[Dict[str, Any]] = []
    with ensure_steward_db(db_path) as conn:
        for r in conn.execute("SELECT * FROM steward_chats WHERE scope='owner' ORDER BY id DESC LIMIT 60").fetchall():
            d = dict(r)
            d["media_paths"] = normalize_media_paths(d.get("media_paths"))
            chats.append(d)
        for r in conn.execute("SELECT * FROM steward_chats WHERE scope='group' ORDER BY id DESC LIMIT 60").fetchall():
            d = dict(r)
            d["media_paths"] = normalize_media_paths(d.get("media_paths"))
            group_chats.append(d)
        for r in conn.execute("SELECT * FROM steward_forwards ORDER BY id DESC LIMIT 20").fetchall():
            d = dict(r)
            d["media_paths"] = normalize_media_paths(d.get("media_paths"))
            forwards.append(d)
    chats.reverse()
    group_chats.reverse()
    return {
        "config": scfg,
        "chats": chats,
        "group_chats": group_chats,
        "forwards": forwards,
        "memories": list_steward_memories(limit=40, active_only=True, scope="owner", db_path=db_path),
        "group_memories": list_steward_memories(limit=40, active_only=True, scope="group", db_path=db_path),
    }


def clear_steward_chats(mode: str = "all", scope: str = "owner", db_path: Optional[Path] = None) -> Dict[str, Any]:
    ts = now_iso()
    sc = str(scope or "owner").strip().lower()
    if sc not in ("owner", "group", "all"):
        sc = "owner"
    reset_patch: Dict[str, Any] = {}
    if sc in ("owner", "all"):
        reset_patch["chat_reset_at"] = ts
    if sc in ("group", "all"):
        reset_patch["group_chat_reset_at"] = ts
    if mode == "reset_context":
        update_steward_config(reset_patch)
        return {"ok": True, "scope": sc, **reset_patch}
    with ensure_steward_db(db_path) as conn:
        if sc == "all":
            deleted = int(conn.execute("DELETE FROM steward_chats").rowcount or 0)
        else:
            deleted = int(conn.execute("DELETE FROM steward_chats WHERE scope=?", (sc,)).rowcount or 0)
    update_steward_config(reset_patch)
    return {"ok": True, "scope": sc, "deleted": deleted, **reset_patch}
