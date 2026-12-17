#!/usr/bin/env python3
"""X monitor for ai-comms.

Lightweight, standard-library-only monitor for public X/Twitter posts.
It supports RSSHub and official X API v2 through one normalized interface.
All acquired posts are deduplicated by post_id and stored in a separate SQLite DB.
"""
from __future__ import annotations

import argparse
import codecs
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import api_usage_store as store

ROOT_DIR = store.ROOT_DIR
DEFAULT_X_DB_PATH = ROOT_DIR / "data" / "x_monitor.db"
DEFAULT_X_OUTPUT_DIR = ROOT_DIR / "output" / "x_monitor"
DEFAULT_RSSHUB_BASE = "http://127.0.0.1:1200"
USER_AGENT = "ai-comms-x-monitor/1.0"

SCHEMA = """
CREATE TABLE IF NOT EXISTS x_monitors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    kind TEXT NOT NULL,
    identifier TEXT NOT NULL DEFAULT '',
    provider_policy TEXT NOT NULL DEFAULT 'rsshub_first',
    interval_seconds INTEGER NOT NULL DEFAULT 600,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_seen_id TEXT NOT NULL DEFAULT '',
    last_poll_at TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS x_posts (
    post_id TEXT PRIMARY KEY,
    monitor_id TEXT NOT NULL,
    author_handle TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '{}',
    seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_x_posts_monitor ON x_posts(monitor_id, seen_at);
CREATE TABLE IF NOT EXISTS x_poll_runs (
    id TEXT PRIMARY KEY,
    monitor_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 0,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    provider TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_x_runs_monitor ON x_poll_runs(monitor_id, started_at);
"""

_MONITOR_COLUMNS = {
    "name": "TEXT NOT NULL DEFAULT ''",
    "url": "TEXT NOT NULL DEFAULT ''",
    "kind": "TEXT NOT NULL DEFAULT ''",
    "identifier": "TEXT NOT NULL DEFAULT ''",
    "provider_policy": "TEXT NOT NULL DEFAULT 'rsshub_first'",
    "interval_seconds": "INTEGER NOT NULL DEFAULT 600",
    "enabled": "INTEGER NOT NULL DEFAULT 1",
    "last_seen_id": "TEXT NOT NULL DEFAULT ''",
    "last_poll_at": "TEXT",
    "status": "TEXT NOT NULL DEFAULT 'idle'",
    "error": "TEXT NOT NULL DEFAULT ''",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "updated_at": "TEXT NOT NULL DEFAULT ''",
}

_POST_ID_RE = re.compile(r"/status/(\d+)")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip())[:80]
    return cleaned or ("xm_" + uuid.uuid4().hex[:12])


def get_db_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    raw = ((cfg or {}).get("paths") or {}).get("x_monitor_db")
    return store.resolve_root_path(raw, DEFAULT_X_DB_PATH)


def get_output_base(cfg: Optional[Dict[str, Any]] = None) -> Path:
    raw = ((cfg or {}).get("paths") or {}).get("x_monitor_output_dir")
    return store.resolve_root_path(raw, DEFAULT_X_OUTPUT_DIR)


@contextmanager
def _connect(cfg: Optional[Dict[str, Any]] = None) -> Iterator[sqlite3.Connection]:
    path = get_db_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.executescript(SCHEMA)
        existing = {row[1] for row in conn.execute("PRAGMA table_info(x_monitors)")}
        for name, ddl in _MONITOR_COLUMNS.items():
            if name not in existing:
                conn.execute("ALTER TABLE x_monitors ADD COLUMN %s %s" % (name, ddl))
        conn.commit()
        yield conn
    finally:
        conn.close()


def _monitor_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    item["interval_seconds"] = int(item.get("interval_seconds") or 600)
    return item


def _require_numeric_id(value: str, label: str) -> str:
    """B10: list/status identifiers coming from URLs must be decimal IDs."""
    ident = str(value or "").strip()
    if not ident.isdecimal():
        raise ValueError("%s ID 必须为数字: %s" % (label, ident[:80]))
    return ident


def parse_x_url(url: str) -> Dict[str, str]:
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("X URL 不能为空")
    if raw.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{1,15}", raw):
        return {"kind": "user_timeline", "identifier": raw[1:]}
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in ("x.com", "twitter.com", "mobile.twitter.com"):
        raise ValueError("仅支持 x.com / twitter.com 链接")
    parts = [p for p in parsed.path.split("/") if p]
    query = urllib.parse.parse_qs(parsed.query)
    if len(parts) >= 3 and parts[-2] == "lists":
        return {"kind": "list", "identifier": _require_numeric_id(parts[-1], "列表")}
    if len(parts) >= 2 and parts[-1].startswith("lists"):
        return {"kind": "list", "identifier": _require_numeric_id(parts[-1][5:], "列表")}
    if len(parts) >= 2 and parts[-2] == "status":
        return {"kind": "status", "identifier": _require_numeric_id(parts[-1], "帖子")}
    for idx, part in enumerate(parts):
        if part == "status" and idx > 0 and idx + 1 < len(parts):
            return {"kind": "status", "identifier": _require_numeric_id(parts[idx + 1], "帖子")}
    if parts and parts[0] == "search":
        term = str((query.get("q") or [""])[0] or "").strip()
        if not term:
            raise ValueError("搜索链接缺少 q 参数")
        return {"kind": "search", "identifier": term}
    if parts and parts[0] not in ("i", "home", "explore", "messages", "notifications", "settings"):
        username = parts[0]
        if re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
            return {"kind": "user_timeline", "identifier": username}
    raise ValueError("无法识别的 X 链接类型")


def _normalize_dt(value: Any) -> str:
    if not value:
        return _utc_now()
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        try:
            dt = parsedate_to_datetime(raw)
        except Exception:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except Exception:
                return _utc_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: List[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", html.unescape(" ".join(self.parts))).strip()


def _strip_html(value: str) -> str:
    parser = _HTMLTextExtractor()
    try:
        parser.feed(str(value or ""))
        return parser.text()
    except Exception:
        return re.sub(r"<[^>]+>", "", html.unescape(str(value or ""))).strip()


def _local_name(tag: Any) -> str:
    return str(tag or "").split("}")[-1].lower()


def _entry_link(entry: ET.Element) -> str:
    for child in entry:
        if _local_name(child.tag) == "link":
            href = str(child.attrib.get("href") or "").strip()
            if href:
                return href
            text = str(child.text or "").strip()
            if text:
                return text
    return ""


def _entry_field(entry: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in entry.iter():
        if _local_name(child.tag) in wanted and str(child.text or "").strip():
            return str(child.text or "").strip()
    return ""


def _post_hash(post: Dict[str, Any]) -> str:
    payload = json.dumps({
        "text": post.get("text", ""),
        "url": post.get("url", ""),
        "created_at": post.get("created_at", ""),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def normalize_post(post: Dict[str, Any], source: str, monitor_id: str = "") -> Dict[str, Any]:
    url = str(post.get("url") or "").strip()
    raw_id = str(post.get("post_id") or "").strip()
    match = _POST_ID_RE.search(url)
    if not match:
        match = _POST_ID_RE.search(raw_id)
    # B6: RSS 条目常给出跨监控重复的 guid/无数字 ID；合成 ID 混入 monitor_id 避免跨监控主键碰撞。
    scope = str(monitor_id or "").strip()

    def _synthetic_id(seed: str) -> str:
        payload = (scope + "|" + seed) if scope else seed
        return "rss_" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:20]

    if match:
        post_id = match.group(1)
    elif raw_id.isdecimal():
        post_id = raw_id
    elif raw_id:
        post_id = _synthetic_id(raw_id)
    elif url:
        post_id = _synthetic_id(url)
    else:
        post_id = _synthetic_id(uuid.uuid4().hex)
    normalized = {
        "post_id": post_id,
        "author_handle": str(post.get("author_handle") or "").strip().lstrip("@"),
        "author_name": str(post.get("author_name") or "").strip(),
        "text": str(post.get("text") or "").strip(),
        "url": url,
        "created_at": _normalize_dt(post.get("created_at")),
        "source": source,
        "raw_json": post.get("raw_json") if isinstance(post.get("raw_json"), (dict, list)) else {},
    }
    normalized["content_hash"] = _post_hash(normalized)
    return normalized


def _x_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    value = (cfg or {}).get("x_monitor")
    return dict(value) if isinstance(value, dict) else {}


def _http_get(url: str, timeout: int = 15, headers: Optional[Dict[str, str]] = None,
              token: str = "") -> Tuple[int, bytes, Dict[str, str]]:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    if token:
        req_headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            meta = {k.lower(): str(v) for k, v in resp.headers.items()}
            return int(getattr(resp, "status", 200) or 200), body, meta
    except urllib.error.HTTPError as exc:
        body = exc.read()
        meta = {k.lower(): str(v) for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), body, meta


def rsshub_feed_url(cfg: Dict[str, Any], monitor: Dict[str, Any]) -> str:
    base = str(_x_settings(cfg).get("rsshub_base") or DEFAULT_RSSHUB_BASE).strip().rstrip("/")
    kind = str(monitor.get("kind") or "")
    ident = str(monitor.get("identifier") or "")
    if kind == "user_timeline":
        return "%s/twitter/user/%s" % (base, urllib.parse.quote(ident, safe=""))
    if kind == "list":
        return "%s/twitter/list/%s" % (base, urllib.parse.quote(ident, safe=""))
    if kind == "search":
        return "%s/twitter/keyword/%s" % (base, urllib.parse.quote(ident, safe=""))
    if kind == "status":
        return "%s/twitter/status/%s" % (base, urllib.parse.quote(ident, safe=""))
    raise ValueError("RSSHub 不支持的监控类型: %s" % kind)


_XML_DTD_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.I)
_XML_DECL_ENCODING_RE = re.compile(
    r"<\?xml[^>]*?\bencoding\s*=\s*['\"]([^'\"]+)['\"]", re.I
)


def _xml_inspection_texts(body: bytes) -> List[str]:
    """B3: 按 BOM/XML 声明编码解码后再检查 DTD，兼容 UTF-16/UTF-32 与非 UTF-8 声明。"""
    candidates: List[str] = []
    if body.startswith(codecs.BOM_UTF8):
        candidates.append("utf-8-sig")
    elif body.startswith(codecs.BOM_UTF32_LE) or body.startswith(codecs.BOM_UTF32_BE):
        candidates.append("utf-32")
    elif body.startswith(codecs.BOM_UTF16_LE) or body.startswith(codecs.BOM_UTF16_BE):
        candidates.append("utf-16")
    # 声明可能在 UTF-16 字节流里（字节间夹杂 \x00）；去掉 NUL 后尝试提取 encoding。
    head = body[:1024].decode("latin-1", "ignore").replace("\x00", "")
    match = _XML_DECL_ENCODING_RE.search(head)
    if match:
        candidates.append(match.group(1))
    candidates.extend(["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
    texts: List[str] = []
    for encoding in candidates:
        if not encoding:
            continue
        try:
            decoded = body.decode(encoding, errors="replace").replace("\x00", "")
        except (LookupError, UnicodeError):
            continue
        if decoded:
            texts.append(decoded)
    return texts


def fetch_from_rsshub(cfg: Dict[str, Any], monitor: Dict[str, Any]) -> List[Dict[str, Any]]:
    url = rsshub_feed_url(cfg, monitor)
    timeout = int(_x_settings(cfg).get("timeout_seconds") or 15)
    status, body, _ = _http_get(url, timeout=timeout)
    if status < 200 or status >= 300:
        raise RuntimeError("RSSHub 返回 HTTP %s: %s" % (status, body[:160].decode("utf-8", "ignore")))
    if len(body) > 2 * 1024 * 1024:
        raise RuntimeError("RSSHub 返回 XML 超过 2MB，已拒绝解析")
    for decoded in _xml_inspection_texts(body):
        if _XML_DTD_RE.search(decoded):
            raise RuntimeError("RSSHub 返回 XML 含 DTD/ENTITY，已拒绝解析")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise RuntimeError("RSSHub 返回内容不是有效 XML: %s" % exc) from exc
    # 防御纵深：解析后再按节点文本校验一次，避免非标准编码绕过前置检查。
    for text in _xml_inspection_texts(ET.tostring(root, encoding="utf-8")):
        if _XML_DTD_RE.search(text):
            raise RuntimeError("RSSHub 返回 XML 含 DTD/ENTITY，已拒绝解析")
    posts: List[Dict[str, Any]] = []
    for entry in root.iter():
        if _local_name(entry.tag) not in ("item", "entry"):
            continue
        link = _entry_link(entry)
        guid = _entry_field(entry, "guid", "id")
        title = _entry_field(entry, "title")
        description = _entry_field(entry, "description", "summary", "content")
        published = _entry_field(entry, "pubdate", "published", "updated", "date")
        text = _strip_html(description or title)
        author = _entry_field(entry, "author", "creator")
        posts.append(normalize_post({
            "post_id": guid,
            "url": link,
            "text": text or title,
            "created_at": published,
            "author_handle": author or monitor.get("identifier", ""),
            "author_name": author,
            "raw_json": {"title": title, "description": description, "guid": guid, "link": link},
        }, "rsshub", monitor_id=str(monitor.get("id") or "")))
    # B16: 空 feed（没有任何 item/entry）视为可接受的“无新帖”，返回空列表而非错误。
    return posts


def _bearer_token(cfg: Dict[str, Any]) -> str:
    secrets = store.load_secrets()
    for key in ("x_bearer_token", "twitter_bearer_token"):
        value = str(secrets.get(key) or "").strip()
        if value:
            return value
    return ""


def _api_get_json(cfg: Dict[str, Any], endpoint: str, params: Dict[str, Any], token: str) -> Dict[str, Any]:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    url = "https://api.x.com/2/" + endpoint.lstrip("/") + ("?" + query if query else "")
    timeout = int(_x_settings(cfg).get("timeout_seconds") or 15)
    status, body, headers = _http_get(url, timeout=timeout, token=token)
    if status == 429:
        reset = headers.get("x-rate-limit-reset", "unknown")
        raise RuntimeError("X API 触发速率限制，重置时间=%s" % reset)
    if status < 200 or status >= 300:
        raise RuntimeError("X API HTTP %s: %s" % (status, body[:240].decode("utf-8", "ignore")))
    try:
        data = json.loads(body.decode("utf-8", "ignore"))
    except ValueError as exc:
        raise RuntimeError("X API 响应不是有效 JSON: %s" % exc) from exc
    if not isinstance(data, dict):
        raise RuntimeError("X API 响应格式无效")
    return data


def _users_map(data: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    result: Dict[str, Dict[str, str]] = {}
    includes = data.get("includes") if isinstance(data.get("includes"), dict) else {}
    for user in includes.get("users") or []:
        if isinstance(user, dict) and user.get("id"):
            result[str(user["id"])] = {
                "username": str(user.get("username") or ""),
                "name": str(user.get("name") or ""),
            }
    return result


def _tweets_to_posts(data: Dict[str, Any], source: str = "official_api") -> List[Dict[str, Any]]:
    users = _users_map(data)
    posts: List[Dict[str, Any]] = []
    tweets = data.get("data") or []
    # B1: 单帖查询 (/2/tweets/:id) 的 data 是一个对象，列表接口才返回数组。
    if isinstance(tweets, dict):
        tweets = [tweets]
    elif not isinstance(tweets, list):
        tweets = []
    for tweet in tweets:
        if not isinstance(tweet, dict) or not tweet.get("id"):
            continue
        author_id = str(tweet.get("author_id") or "")
        author = users.get(author_id, {})
        posts.append(normalize_post({
            "post_id": str(tweet["id"]),
            "url": "https://x.com/%s/status/%s" % (author.get("username") or "i", tweet["id"]),
            "text": str(tweet.get("text") or ""),
            "created_at": str(tweet.get("created_at") or ""),
            "author_handle": author.get("username", ""),
            "author_name": author.get("name", ""),
            "raw_json": tweet,
        }, source))
    return posts


_TWEET_FIELDS = "created_at,author_id,conversation_id,public_metrics,attachments"
_EXPANSIONS = "author_id,attachments.media_keys"
_USER_FIELDS = "username,name"
def _max_results(cfg: Dict[str, Any], kind: str = "") -> int:
    # B9: X recent search 端点要求 max_results >= 10，其他端点仍可低至 5。
    floor = 10 if str(kind or "") == "search" else 5
    try:
        return max(floor, min(100, int(_x_settings(cfg).get("max_results_per_poll") or 20)))
    except (TypeError, ValueError):
        return max(floor, 20)


def fetch_from_official_api(cfg: Dict[str, Any], monitor: Dict[str, Any]) -> List[Dict[str, Any]]:
    token = _bearer_token(cfg)
    if not token:
        raise RuntimeError("缺少 x_bearer_token（请写入 .secrets.json）")
    kind = str(monitor.get("kind") or "")
    ident = str(monitor.get("identifier") or "")
    since_id = str(monitor.get("last_seen_id") or "").strip()
    common = {
        "tweet.fields": _TWEET_FIELDS,
        "expansions": _EXPANSIONS,
        "user.fields": _USER_FIELDS,
        "max_results": _max_results(cfg, kind),
        "since_id": since_id,
    }
    if kind == "user_timeline":
        resolved = _api_get_json(cfg, "users/by/username/" + urllib.parse.quote(ident, safe=""), {}, token)
        resolved_data = resolved.get("data")
        if isinstance(resolved_data, list):
            resolved_data = next((item for item in resolved_data if isinstance(item, dict)), {})
        if not isinstance(resolved_data, dict):
            resolved_data = {}
        user_id = str(resolved_data.get("id") or "")
        if not user_id:
            raise RuntimeError("无法解析 X 用户: %s" % ident)
        data = _api_get_json(cfg, "users/%s/tweets" % user_id, common, token)
    elif kind == "list":
        data = _api_get_json(cfg, "lists/%s/tweets" % urllib.parse.quote(ident, safe=""), common, token)
    elif kind == "search":
        params = dict(common)
        params["query"] = ident
        data = _api_get_json(cfg, "tweets/search/recent", params, token)
    elif kind == "status":
        data = _api_get_json(cfg, "tweets/" + urllib.parse.quote(ident, safe=""), {
            "tweet.fields": _TWEET_FIELDS,
            "expansions": _EXPANSIONS,
            "user.fields": _USER_FIELDS,
        }, token)
    else:
        raise RuntimeError("官方 X API 不支持的监控类型: %s" % kind)
    # B16: user/list/search 返回空 data 是合法的“无新帖”，_tweets_to_posts 返回 []，不视为故障。
    return _tweets_to_posts(data)


def _provider_order(cfg: Dict[str, Any], monitor: Dict[str, Any]) -> List[str]:
    policy = str(monitor.get("provider_policy") or _x_settings(cfg).get("provider_policy") or "rsshub_first")
    if policy == "rss_only":
        return ["rsshub"]
    if policy == "official_only":
        return ["official_api"]
    if policy == "official_first":
        return ["official_api", "rsshub"]
    return ["rsshub", "official_api"]


def fetch_posts(cfg: Dict[str, Any], monitor: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    errors: List[str] = []
    for provider in _provider_order(cfg, monitor):
        try:
            posts = fetch_from_rsshub(cfg, monitor) if provider == "rsshub" else fetch_from_official_api(cfg, monitor)
            return posts, provider
        except Exception as exc:
            errors.append("%s: %s" % (provider, str(exc)[:200]))
    raise RuntimeError("所有 provider 均失败 | " + " | ".join(errors))


def create_monitor(cfg: Dict[str, Any], url: str, *, name: str = "", interval_seconds: int = 600,
                   provider_policy: str = "rsshub_first", monitor_id: str = "") -> Dict[str, Any]:
    parsed = parse_x_url(url)
    explicit_id = bool(str(monitor_id or "").strip())
    mid = _safe_id(monitor_id) if explicit_id else _safe_id("xm_" + uuid.uuid4().hex[:12])
    interval_seconds = max(10, int(interval_seconds or 600))
    clean_url = str(url).strip()
    clean_name = str(name or "").strip()
    policy = str(provider_policy or "rsshub_first")
    now = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            existing = conn.execute("SELECT * FROM x_monitors WHERE id=?", (mid,)).fetchone()
            # B5: 未显式指定 monitor_id 且 URL 已存在时返回原监控，避免重复创建。
            if not explicit_id:
                by_url = conn.execute(
                    "SELECT * FROM x_monitors WHERE url=? ORDER BY created_at ASC LIMIT 1", (clean_url,)
                ).fetchone()
                if by_url is not None:
                    row = by_url
                else:
                    conn.execute(
                        "INSERT INTO x_monitors(id,name,url,kind,identifier,provider_policy,"
                        "interval_seconds,enabled,last_seen_id,status,error,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,1,'','idle','',?,?)",
                        (mid, clean_name or clean_url, clean_url, parsed["kind"], parsed["identifier"],
                         policy, interval_seconds, now, now),
                    )
                    row = conn.execute("SELECT * FROM x_monitors WHERE id=?", (mid,)).fetchone()
            elif existing is not None:
                # B5: 已存在 monitor_id 时只更新配置字段；游标/轮询时间/状态/创建时间原样保留。
                conn.execute(
                    "UPDATE x_monitors SET name=?,url=?,kind=?,identifier=?,provider_policy=?,"
                    "interval_seconds=?,updated_at=? WHERE id=?",
                    (clean_name or str(existing["name"] or "") or clean_url, clean_url, parsed["kind"],
                     parsed["identifier"], policy, interval_seconds, now, mid),
                )
                row = conn.execute("SELECT * FROM x_monitors WHERE id=?", (mid,)).fetchone()
            else:
                conn.execute(
                    "INSERT INTO x_monitors(id,name,url,kind,identifier,provider_policy,"
                    "interval_seconds,enabled,last_seen_id,status,error,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,1,'','idle','',?,?)",
                    (mid, clean_name or clean_url, clean_url, parsed["kind"], parsed["identifier"],
                     policy, interval_seconds, now, now),
                )
                row = conn.execute("SELECT * FROM x_monitors WHERE id=?", (mid,)).fetchone()
        result = _monitor_dict(row) or {}
    return result


def get_monitor(cfg: Dict[str, Any], monitor_id: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        row = conn.execute("SELECT * FROM x_monitors WHERE id=?", (str(monitor_id),)).fetchone()
    return _monitor_dict(row)


def list_monitors(cfg: Dict[str, Any], enabled_only: bool = False) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM x_monitors"
    if enabled_only:
        sql += " WHERE enabled=1"
    sql += " ORDER BY created_at ASC"
    with _connect(cfg) as conn:
        rows = conn.execute(sql).fetchall()
    return [_monitor_dict(row) for row in rows if row is not None]


def find_monitor_by_url(cfg: Dict[str, Any], url: str) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        row = conn.execute("SELECT * FROM x_monitors WHERE url=? ORDER BY created_at ASC LIMIT 1", (str(url).strip(),)).fetchone()
    return _monitor_dict(row)


def set_monitor_enabled(cfg: Dict[str, Any], monitor_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("UPDATE x_monitors SET enabled=?,updated_at=? WHERE id=?",
                         (1 if enabled else 0, _utc_now(), str(monitor_id)))
        row = conn.execute("SELECT * FROM x_monitors WHERE id=?", (str(monitor_id),)).fetchone()
    return _monitor_dict(row)


def delete_monitor(cfg: Dict[str, Any], monitor_id: str) -> bool:
    with _connect(cfg) as conn:
        with conn:
            conn.execute("DELETE FROM x_posts WHERE monitor_id=?", (str(monitor_id),))
            conn.execute("DELETE FROM x_poll_runs WHERE monitor_id=?", (str(monitor_id),))
            cur = conn.execute("DELETE FROM x_monitors WHERE id=?", (str(monitor_id),))
    return cur.rowcount > 0


def list_posts(cfg: Dict[str, Any], monitor_id: str = "", limit: int = 100) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM x_posts"
    args: List[Any] = []
    if monitor_id:
        sql += " WHERE monitor_id=?"
        args.append(str(monitor_id))
    sql += " ORDER BY created_at DESC, seen_at DESC LIMIT ?"
    args.append(max(1, min(int(limit or 100), 500)))
    with _connect(cfg) as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(row) for row in rows]


def save_posts(cfg: Dict[str, Any], monitor_id: str, posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    new_posts: List[Dict[str, Any]] = []
    seen_at = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            for post in posts:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO x_posts(post_id,monitor_id,author_handle,author_name,text,url,"
                    "created_at,source,content_hash,raw_json,seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (post["post_id"], monitor_id, post.get("author_handle", ""), post.get("author_name", ""),
                     post.get("text", ""), post.get("url", ""), post.get("created_at", ""),
                     post.get("source", ""), post.get("content_hash", ""),
                     json.dumps(post.get("raw_json") or {}, ensure_ascii=False), seen_at),
                )
                if cur.rowcount > 0:
                    new_posts.append(post)
    return new_posts


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.%s.tmp" % (path.name, uuid.uuid4().hex[:8]))
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_artifacts(cfg: Dict[str, Any], monitor: Dict[str, Any], new_posts: List[Dict[str, Any]],
                    run: Dict[str, Any]) -> Dict[str, str]:
    base = get_output_base(cfg) / _safe_id(monitor["id"])
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    run_path = base / "runs" / (stamp + ".json")
    latest_json = base / "latest.json"
    latest_md = base / "latest.md"
    _write_text_atomic(run_path, json.dumps({
        "monitor": monitor, "run": run,
        "new_posts": new_posts,
    }, ensure_ascii=False, indent=2) + "\n")
    recent = list_posts(cfg, str(monitor["id"]), limit=100)
    _write_text_atomic(latest_json, json.dumps({
        "monitor": monitor, "last_poll_at": run.get("finished_at", ""),
        "posts": recent,
    }, ensure_ascii=False, indent=2) + "\n")
    lines = ["# X 监控：%s" % monitor.get("name", monitor.get("url", "")),
             "", "- 链接：%s" % monitor.get("url", ""),
             "- 类型：%s" % monitor.get("kind", ""),
             "- 本次新增：%d" % len(new_posts),
             "- 最近轮询：%s" % run.get("finished_at", ""),
             ""]
    for post in recent[:30]:
        lines.extend([
            "## %s" % (post.get("author_handle") or post.get("author_name") or "未知作者"),
            "",
            "- 时间：%s" % post.get("created_at", ""),
            "- 链接：%s" % post.get("url", ""),
            "",
            str(post.get("text") or "").strip(),
            "",
        ])
    _write_text_atomic(latest_md, "\n".join(lines).rstrip() + "\n")
    return {"run": str(run_path), "latest_json": str(latest_json), "latest_md": str(latest_md)}


def _notify(cfg: Dict[str, Any], monitor: Dict[str, Any], new_posts: List[Dict[str, Any]],
            artifacts: Dict[str, str]) -> bool:
    settings = _x_settings(cfg)
    if settings.get("notify_on_new_post") is False:
        return False
    if not new_posts:
        return False
    gb = (cfg or {}).get("global_budget") if isinstance((cfg or {}).get("global_budget"), dict) else {}
    port = int(gb.get("notify_hub_port") or 8721)
    latest = new_posts[-1]
    count = len(new_posts)
    title = "[X监控] %s 新增 %d 条帖子" % (monitor.get("name") or monitor.get("identifier") or "X", count)
    # B13: 通知正文不暴露本机绝对路径，统一使用相对仓库的输出路径。
    latest_md_rel = "output/x_monitor/%s/latest.md" % _safe_id(str(monitor.get("id") or ""))
    body = "最新：%s\n查看：%s" % (
        str(latest.get("text") or "")[:120],
        latest_md_rel,
    )
    payload = {
        "source": "x_monitor",
        "title": title,
        "body": body,
        "severity": "info",
        "dedup_key": "x_monitor:%s:%s" % (monitor.get("id", ""), latest.get("post_id", "")),
    }
    req = urllib.request.Request(
        "http://127.0.0.1:%d/push" % port,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except Exception:
        return False


def _update_cursor(cfg: Dict[str, Any], monitor_id: str, posts: List[Dict[str, Any]]) -> None:
    """B2/B11: 游标取本轮全部抓取帖子的最大数字 ID，且只在更大时前移。"""
    ids: List[int] = []
    for post in posts:
        raw = str(post.get("post_id") or "").strip()
        if not raw.isdecimal():
            continue
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not ids:
        return
    newest = max(ids)
    with _connect(cfg) as conn:
        with conn:
            conn.execute(
                "UPDATE x_monitors SET last_seen_id=?,updated_at=? WHERE id=? "
                "AND (last_seen_id='' OR CAST(last_seen_id AS INTEGER) < ?)",
                (str(newest), _utc_now(), str(monitor_id), newest),
            )


def poll_monitor(cfg: Dict[str, Any], monitor_id: str) -> Dict[str, Any]:
    monitor = get_monitor(cfg, monitor_id)
    if monitor is None:
        raise ValueError("监控不存在: %s" % monitor_id)
    run_id = "xrun_" + uuid.uuid4().hex[:12]
    started = _utc_now()
    with _connect(cfg) as conn:
        with conn:
            conn.execute(
                "INSERT INTO x_poll_runs(id,monitor_id,started_at,ok,fetched_count,new_count,provider,error) "
                "VALUES(?,?,?,0,0,0,'','')", (run_id, monitor_id, started),
            )
    try:
        posts, provider = fetch_posts(cfg, monitor)
        new_posts = save_posts(cfg, monitor_id, posts)
        # B2: 用全部已抓取 posts 推进游标，并放在产物写入之前：
        # 即使 write_artifacts 失败，下一轮也不会重复抓同一批帖子。
        _update_cursor(cfg, monitor_id, posts)
        run = {"id": run_id, "started_at": started, "finished_at": _utc_now(),
               "ok": True, "fetched_count": len(posts), "new_count": len(new_posts),
               "provider": provider, "error": ""}
        artifacts = write_artifacts(cfg, monitor, new_posts, run)
        notified = _notify(cfg, monitor, new_posts, artifacts)
        with _connect(cfg) as conn:
            with conn:
                conn.execute(
                    "UPDATE x_poll_runs SET finished_at=?,ok=1,fetched_count=?,new_count=?,provider=?,error='' WHERE id=?",
                    (run["finished_at"], len(posts), len(new_posts), provider, run_id),
                )
                conn.execute(
                    "UPDATE x_monitors SET last_poll_at=?,status='ok',error='',updated_at=? WHERE id=?",
                    (run["finished_at"], run["finished_at"], monitor_id),
                )
        return {"ok": True, "monitor_id": monitor_id, "fetched": len(posts),
                "new": len(new_posts), "provider": provider,
                "notified": notified, "artifacts": artifacts}
    except Exception as exc:
        error = str(exc)[:400]
        finished = _utc_now()
        with _connect(cfg) as conn:
            with conn:
                conn.execute(
                    "UPDATE x_poll_runs SET finished_at=?,ok=0,error=? WHERE id=?",
                    (finished, error, run_id),
                )
                conn.execute(
                    "UPDATE x_monitors SET last_poll_at=?,status='error',error=?,updated_at=? WHERE id=?",
                    (finished, error, finished, monitor_id),
                )
        return {"ok": False, "monitor_id": monitor_id, "error": error}


def poll_due_monitors(cfg: Dict[str, Any], limit: int = 20) -> List[Dict[str, Any]]:
    settings = _x_settings(cfg)
    if settings.get("enabled", True) is False:
        return []
    now = datetime.now(timezone.utc)
    max_total = max(1, int(limit or 20))
    due_ids: List[str] = []
    for monitor in list_monitors(cfg, enabled_only=True):
        if len(due_ids) >= max_total:
            break
        last_raw = str(monitor.get("last_poll_at") or "").strip()
        due = True
        if last_raw:
            try:
                last = datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                due = (now - last).total_seconds() >= int(monitor.get("interval_seconds") or 600)
            except Exception:
                due = True
        if due:
            due_ids.append(str(monitor["id"]))
    if not due_ids:
        return []
    # B8: 并发轮询但不能无限制开线程；上限由配置和本轮总量共同约束。
    try:
        workers = int(settings.get("poll_max_workers") or 4)
    except (TypeError, ValueError):
        workers = 4
    workers = max(1, min(8, max_total, len(due_ids), workers))
    if workers == 1:
        return [poll_monitor(cfg, monitor_id) for monitor_id in due_ids]
    results: List[Optional[Dict[str, Any]]] = [None] * len(due_ids)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="x-monitor-poll") as executor:
        futures = {executor.submit(poll_monitor, cfg, monitor_id): idx
                   for idx, monitor_id in enumerate(due_ids)}
        for future in as_completed(futures):
            idx = futures[future]
            try:
                results[idx] = future.result()
            except Exception as exc:  # 单个监控失败不影响其他并发任务
                results[idx] = {"ok": False, "monitor_id": due_ids[idx], "error": str(exc)[:400]}
    return [result for result in results if result is not None]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ai-comms X monitor")
    parser.add_argument("--config", default="")
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add")
    add.add_argument("url")
    add.add_argument("--name", default="")
    add.add_argument("--interval", type=int, default=600)
    add.add_argument("--provider-policy", default="rsshub_first")

    sub.add_parser("list")
    for name in ("pause", "resume", "remove", "poll-now"):
        cmd = sub.add_parser(name)
        cmd.add_argument("monitor_id")
    posts = sub.add_parser("posts")
    posts.add_argument("--monitor-id", default="")
    posts.add_argument("--limit", type=int, default=50)
    sub.add_parser("poll-due")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = store.load_config(Path(args.config)) if args.config else store.load_config()
    try:
        if args.cmd == "add":
            result = create_monitor(cfg, args.url, name=args.name,
                                    interval_seconds=args.interval,
                                    provider_policy=args.provider_policy)
        elif args.cmd == "list":
            result = {"items": list_monitors(cfg)}
        elif args.cmd == "pause":
            result = set_monitor_enabled(cfg, args.monitor_id, False) or {}
        elif args.cmd == "resume":
            result = set_monitor_enabled(cfg, args.monitor_id, True) or {}
        elif args.cmd == "remove":
            result = {"deleted": delete_monitor(cfg, args.monitor_id)}
        elif args.cmd == "poll-now":
            result = poll_monitor(cfg, args.monitor_id)
        elif args.cmd == "posts":
            result = {"items": list_posts(cfg, args.monitor_id, args.limit)}
        elif args.cmd == "poll-due":
            result = {"items": poll_due_monitors(cfg)}
        else:
            raise ValueError("未知命令: %s" % args.cmd)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
