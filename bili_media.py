#!/usr/bin/env python3
"""B 站公开内容轻量抓取（Python 3.9 标准库优先，ffmpeg 仅可选）。

合规边界：
- 仅处理公开可访问的内容；不绕过付费、大会员、风控、验证码或 DRM。
- Cookie 只来自用户本人配置（.secrets.json 或 cfg.paths.bili_cookie_file），
  绝不写入日志、异常信息或任何产物文件。
- 单链接单任务，不实现批量爬虫。

用法：
    python3 ./bili_media.py info|subtitles|audio|video|download <url> [options]
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "relay_config.json"
SECRETS_PATH = ROOT_DIR / ".secrets.json"
API_BASE = "https://api.bilibili.com"

BILI_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
BILI_REFERER = "https://www.bilibili.com/"

BV_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
AV_RE = re.compile(r"^av([0-9]+)$")

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

DEFAULT_ACTIONS = ["info", "subtitles", "audio", "video", "mux"]
_VALID_ACTIONS = set(DEFAULT_ACTIONS)


class BiliError(RuntimeError):
    """公开接口调用失败（错误信息中不含 Cookie）。"""


# ---------------------------------------------------------------- URL 解析

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止 urllib 自动跟随 302：交由调用方手动读取 Location。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _safe_url(url: str) -> str:
    """剥离 query/fragment，避免把 token 之类的敏感参数写进错误信息。"""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except (TypeError, ValueError):
        return ""


def _resolve_short_link(
    url: str,
    opener: Optional[urllib.request.OpenerDirector] = None,
    timeout: int = 10,
) -> str:
    """读取 b23.tv 短链的 Location，不跟随跳转。

    默认使用不自动重定向的 opener；测试可传入自定义 opener（仍属 mock urllib）。
    """
    op = opener or urllib.request.build_opener(_NoRedirectHandler())
    req = urllib.request.Request(url, headers=_base_headers(), method="GET")
    try:
        resp = op.open(req, timeout=timeout)
        location = resp.headers.get("Location") if resp.headers else None
        close = getattr(resp, "close", None)
        if close is not None:
            close()
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        exc.close()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BiliError("short link request failed for %s" % _safe_url(url)) from exc
    if not location:
        raise BiliError("short link has no Location: %s" % _safe_url(url))
    return urllib.parse.urljoin(url, location)


def parse_bili_url(
    url: str,
    opener: Optional[urllib.request.OpenerDirector] = None,
    _depth: int = 0,
    timeout: int = 10,
) -> Dict[str, Any]:
    """解析 B 站视频链接。

    支持 www/m.bilibili.com 的 BV、av 链接、?p= 分P，以及 b23.tv 短链
    （手动读取 Location，不跟随 302）。返回 bvid/aid/page/final_url。
    """
    if _depth > 5:
        raise ValueError("too many short-link redirects")
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("empty url")
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError("unsupported url: %s" % _safe_url(raw))
    host = parts.netloc.lower().split("@")[-1].split(":")[0]

    if host == "b23.tv" or host.endswith(".b23.tv"):
        target = _resolve_short_link(raw, opener=opener, timeout=timeout)
        resolved = parse_bili_url(target, opener=opener, _depth=_depth + 1, timeout=timeout)
        resolved["final_url"] = target
        return resolved

    if host not in ("bilibili.com", "www.bilibili.com", "m.bilibili.com"):
        raise ValueError("unsupported host: %s" % host)

    query = urllib.parse.parse_qs(parts.query)
    page = 1
    if "p" in query:
        raw_page = query["p"][0]
        if not re.fullmatch(r"[0-9]+", raw_page or ""):
            raise ValueError("invalid page: %s" % raw_page)
        page = int(raw_page)
        if page < 1:
            raise ValueError("invalid page: %s" % raw_page)

    segments = [s for s in parts.path.split("/") if s]
    if not segments or segments[0].lower() != "video" or len(segments) < 2:
        raise ValueError("not a video url: %s" % _safe_url(raw))
    ident = segments[1]

    bvid: Optional[str] = None
    aid: Optional[int] = None
    if BV_RE.fullmatch(ident):
        bvid = ident
    else:
        m = AV_RE.fullmatch(ident)
        if m:
            aid = int(m.group(1))
            if aid < 1:
                raise ValueError("invalid aid: %s" % ident)
        else:
            raise ValueError("invalid video id: %s" % ident)

    canonical = "https://www.bilibili.com/video/%s" % (bvid or ("av%d" % aid))
    if page != 1:
        canonical += "?p=%d" % page
    return {"bvid": bvid, "aid": aid, "page": page, "final_url": canonical}


# ---------------------------------------------------------------- 配置/Cookie

def load_config(path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """读取 relay_config.json；文件缺失时返回空字典。"""
    cfg_path = Path(path).expanduser() if path else CONFIG_PATH
    try:
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}


def _cookie_from_file(path: Union[str, Path]) -> str:
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def load_cookie(cfg: Optional[Dict[str, Any]] = None) -> str:
    """按 cfg.paths.bili_cookie_file -> .secrets.json 顺序读取用户 Cookie。"""
    cfg = cfg or {}
    paths = cfg.get("paths") or {}
    if isinstance(paths, dict) and paths.get("bili_cookie_file"):
        cookie = _cookie_from_file(paths["bili_cookie_file"])
        if cookie:
            return cookie
    try:
        secrets = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ""
    if not isinstance(secrets, dict):
        return ""
    for key in ("bili_cookie", "bilibili_cookie"):
        value = secrets.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def base_headers(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """统一 UA + Referer；Cookie 只在用户配置存在时加入，且绝不落盘。"""
    headers = {
        "User-Agent": BILI_UA,
        "Referer": BILI_REFERER,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    cookie = load_cookie(cfg)
    if cookie:
        headers["Cookie"] = cookie
    return headers


_base_headers = base_headers  # 内部兼容别名


# ---------------------------------------------------------------- HTTP 基础

def _build_url(url: str, params: Optional[Dict[str, Any]] = None) -> str:
    if not params:
        return url
    sep = "&" if urllib.parse.urlsplit(url).query else "?"
    return url + sep + urllib.parse.urlencode(params)


def _open_url(cfg: Optional[Dict[str, Any]], url: str, timeout: int = 12):
    req = urllib.request.Request(url, headers=base_headers(cfg), method="GET")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        message = "HTTP %s for %s" % (exc.code, _safe_url(url))
        exc.close()
        raise BiliError(message) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BiliError("network error for %s" % _safe_url(url)) from exc


def http_get_bytes(
    cfg: Optional[Dict[str, Any]],
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 12,
) -> bytes:
    full = _build_url(url, params)
    with _open_url(cfg, full, timeout=timeout) as resp:
        return resp.read(16 * 1024 * 1024)


def http_get_json(
    cfg: Optional[Dict[str, Any]],
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 12,
) -> Dict[str, Any]:
    raw = http_get_bytes(cfg, url, params=params, timeout=timeout)
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise BiliError("invalid JSON from %s" % _safe_url(url)) from exc
    if not isinstance(obj, dict):
        raise BiliError("unexpected JSON from %s" % _safe_url(url))
    code = obj.get("code")
    if code not in (0, None):
        raise BiliError("api code %s from %s: %s" % (code, _safe_url(url), obj.get("message", "")))
    data = obj.get("data")
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------- WBI 签名

def get_mixin_key(raw_key: str) -> str:
    if len(raw_key) < 64:
        raise BiliError("wbi key too short")
    return "".join(raw_key[i] for i in MIXIN_KEY_ENC_TAB)[:32]


def _key_from_url(url: str) -> str:
    return Path(urllib.parse.urlsplit(str(url or "")).path).stem


def get_wbi_keys(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    nav = http_get_json(cfg, API_BASE + "/x/web-interface/nav")
    wbi = nav.get("wbi_img") or {}
    img_url, sub_url = wbi.get("img_url"), wbi.get("sub_url")
    if not img_url or not sub_url:
        raise BiliError("nav response missing wbi_img keys")
    img_key, sub_key = _key_from_url(img_url), _key_from_url(sub_url)
    return {
        "img_key": img_key,
        "sub_key": sub_key,
        "mixin_key": get_mixin_key(img_key + sub_key),
    }


def sign_wbi(
    params: Dict[str, Any],
    mixin_key: str,
    wts: Optional[int] = None,
) -> Dict[str, Any]:
    signed = dict(params or {})
    signed["wts"] = int(wts) if wts is not None else int(time.time())
    query = urllib.parse.urlencode(sorted(signed.items()))
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def wbi_self_test() -> bool:
    """固定向量自测：不依赖网络。"""
    img_key = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b7004ee"
    mixin = get_mixin_key(img_key + sub_key)
    if mixin != "ea1db124af3c7062474693fa704f4ff8":
        return False
    signed = sign_wbi({"foo": "bar", "baz": "qux"}, mixin, wts=1700000000)
    return signed["w_rid"] == "34cf31f6a3f65b23d16b9a5b542f59a8"


# ---------------------------------------------------------------- 业务接口

def _video_ident(bvid_or_url: str) -> Tuple[Optional[str], Optional[int]]:
    text = str(bvid_or_url or "").strip()
    if text.lower().startswith(("http://", "https://")):
        parsed = parse_bili_url(text)
        return parsed["bvid"], parsed["aid"]
    if BV_RE.fullmatch(text):
        return text, None
    m = AV_RE.fullmatch(text)
    if m:
        return None, int(m.group(1))
    raise ValueError("invalid bvid or url: %s" % _safe_url(text))


def get_view(
    cfg: Optional[Dict[str, Any]],
    bvid_or_url: str,
    page: Optional[int] = None,
) -> Dict[str, Any]:
    """获取视频元数据、选中分P的 cid 与分P列表。"""
    bvid, aid = _video_ident(bvid_or_url)
    if isinstance(bvid_or_url, str) and bvid_or_url.lower().startswith(("http://", "https://")):
        parsed = parse_bili_url(bvid_or_url)
        if page is None:
            page = parsed["page"]
    wanted = int(page) if page else 1
    if wanted < 1:
        raise ValueError("invalid page: %s" % page)

    params = {"bvid": bvid} if bvid else {"aid": aid}
    data = http_get_json(cfg, API_BASE + "/x/web-interface/view", params=params)

    pages: List[Dict[str, Any]] = []
    for item in data.get("pages") or []:
        try:
            pages.append({
                "page": int(item.get("page", 0)),
                "cid": int(item.get("cid", 0)),
                "part": str(item.get("part", "")),
            })
        except (TypeError, ValueError):
            continue
    cid = None
    for p in pages:
        if p["page"] == wanted:
            cid = p["cid"]
            break
    if cid is None and pages:
        cid = pages[0]["cid"]
    if cid is None and data.get("cid") is not None:
        cid = int(data["cid"])
    if cid is None:
        raise BiliError("no playable page for %s" % (bvid or aid))

    owner = data.get("owner") or {}
    return {
        "bvid": data.get("bvid") or bvid,
        "aid": int(data.get("aid") or aid or 0),
        "title": str(data.get("title", "")),
        "desc": str(data.get("desc", "")),
        "pic": str(data.get("pic", "")),
        "pubdate": data.get("pubdate"),
        "duration": data.get("duration"),
        "owner": {
            "mid": owner.get("mid"),
            "name": owner.get("name", ""),
            "face": owner.get("face", ""),
        },
        "page": wanted,
        "cid": int(cid),
        "pages": pages,
    }


def _normalize_subtitle_url(url: str) -> str:
    text = str(url or "").strip()
    if text.startswith("//"):
        return "https:" + text
    return text


def _danmaku_to_track(xml_bytes: bytes) -> List[Dict[str, Any]]:
    import xml.etree.ElementTree as ET

    # stdlib ET 对 DTD/实体攻击无防护；这里显式拒绝 DOCTYPE/ENTITY（无需第三方依赖）。
    lowered = xml_bytes.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        return []
    try:
        root = ET.fromstring(xml_bytes)
    except (ET.ParseError, UnicodeError):
        return []
    body: List[Dict[str, Any]] = []
    for node in root.findall(".//d"):
        attr = (node.get("p") or "").split(",")
        if not attr:
            continue
        try:
            start = float(attr[0])
        except (TypeError, ValueError):
            continue
        text = str(node.text or "").strip()
        if not text:
            continue
        body.append({"from": start, "to": start + 5.0, "location": 2, "content": text})
    if not body:
        return []
    return [{"lan": "danmaku", "lan_doc": "弹幕", "subtitle_url": "", "body": body}]


def get_subtitles(
    cfg: Optional[Dict[str, Any]],
    bvid: str,
    cid: int,
) -> List[Dict[str, Any]]:
    """返回字幕轨道列表；player/v2 失败时用 /x/v2/dm/view 兜底。"""
    params_base: Dict[str, Any] = {"bvid": bvid, "cid": cid}
    tracks: List[Dict[str, Any]] = []
    for path, use_wbi in (("/x/player/v2", False), ("/x/player/wbi/v2", True)):
        try:
            params = dict(params_base)
            if use_wbi:
                params = sign_wbi(params, get_wbi_keys(cfg)["mixin_key"])
            data = http_get_json(cfg, API_BASE + path, params=params)
            subtitle = data.get("subtitle") or {}
            for item in subtitle.get("subtitles") or []:
                tracks.append({
                    "lan": str(item.get("lan", "")),
                    "lan_doc": str(item.get("lan_doc", "")),
                    "subtitle_url": _normalize_subtitle_url(item.get("subtitle_url", "")),
                    "body": list(item.get("body") or []),
                })
            if tracks:
                return tracks
        except BiliError:
            continue
    try:
        xml_bytes = http_get_bytes(cfg, API_BASE + "/x/v2/dm/view", params={"oid": cid, "type": 1})
    except BiliError:
        return []
    return _danmaku_to_track(xml_bytes)


get_subtitle = get_subtitles  # 兼容别名


def _srt_time(seconds: Any) -> str:
    try:
        sec = float(seconds)
    except (TypeError, ValueError):
        sec = 0.0
    total_ms = max(0, int(round(sec * 1000)))
    hours, rem = divmod(total_ms, 3600000)
    minutes, rem = divmod(rem, 60000)
    secs, millis = divmod(rem, 1000)
    return "%02d:%02d:%02d,%03d" % (hours, minutes, secs, millis)


def subtitle_body_to_srt(body: List[Dict[str, Any]]) -> str:
    chunks: List[str] = []
    for idx, item in enumerate(body or [], start=1):
        content = re.sub(r"<[^>]+>", "", str(item.get("content", "")))
        content = html.unescape(content).strip()
        chunks.append("%d\n%s --> %s\n%s\n" % (
            idx,
            _srt_time(item.get("from", 0)),
            _srt_time(item.get("to", 0)),
            content,
        ))
    return "\n".join(chunks)


def download_subtitle(
    cfg: Optional[Dict[str, Any]],
    subtitle_url: str,
    out_path: Union[str, Path],
    lang: Optional[str] = None,
    body: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """下载字幕 JSON 原文，并生成同名 .srt。out_path 可为目录或 .json 文件。"""
    base = Path(out_path)
    if base.suffix.lower() == ".json":
        json_path = base
        srt_path = base.with_suffix(".srt")
        json_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        base.mkdir(parents=True, exist_ok=True)
        stem = safe_filename(lang or "subtitle")
        json_path = base / (stem + ".json")
        srt_path = base / (stem + ".srt")

    if body is None:
        raw = http_get_bytes(cfg, subtitle_url)
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise BiliError("invalid subtitle JSON") from exc
        body = list((obj.get("body") if isinstance(obj, dict) else None) or [])
    json_path.write_text(
        json.dumps({"body": body}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    srt_path.write_text(subtitle_body_to_srt(body), encoding="utf-8")
    return {"json": str(json_path), "srt": str(srt_path), "count": len(body)}


def _pick_item_url(item: Dict[str, Any]) -> str:
    for key in ("url", "baseUrl", "base_url"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _pick_item_backups(item: Dict[str, Any]) -> List[str]:
    raw = item.get("backup_url") or item.get("backupUrl") or []
    return [str(u) for u in raw if u]


def _normalize_playurl(data: Dict[str, Any], mode: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "durl": [],
        "dash": {"duration": 0, "video": [], "audio": []},
    }
    for item in data.get("durl") or []:
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        result["durl"].append({
            "url": _pick_item_url(item),
            "backup_url": _pick_item_backups(item),
            "size": size,
        })
    dash = data.get("dash") or {}
    for kind in ("video", "audio"):
        for item in dash.get(kind) or []:
            result["dash"][kind].append({
                "id": item.get("id"),
                "url": _pick_item_url(item),
                "backup_url": _pick_item_backups(item),
                "bandwidth": item.get("bandwidth"),
                "width": item.get("width"),
                "height": item.get("height"),
            })
    try:
        result["dash"]["duration"] = float(dash.get("duration") or 0)
    except (TypeError, ValueError):
        result["dash"]["duration"] = 0.0
    if mode == "dash" and not (result["dash"]["video"] or result["dash"]["audio"]):
        raise BiliError("playurl response has no dash streams")
    if mode == "mp4" and not result["durl"]:
        raise BiliError("playurl response has no durl stream")
    return result


def get_playurl(
    cfg: Optional[Dict[str, Any]],
    bvid: str,
    cid: int,
    mode: str = "dash",
) -> Dict[str, Any]:
    """获取播放地址：dash 用 fnval=16，mp4 用 fnval=1/html5/high_quality。"""
    if mode not in ("dash", "mp4"):
        raise ValueError("invalid mode: %s" % mode)
    params: Dict[str, Any] = {
        "bvid": bvid,
        "cid": cid,
        "qn": 64,
        "fnval": 16 if mode == "dash" else 1,
        "fnver": 0,
        "fourk": 1,
    }
    if mode == "mp4":
        params.update({"platform": "html5", "high_quality": 1})
    try:
        data = http_get_json(cfg, API_BASE + "/x/player/playurl", params=params)
    except BiliError:
        signed = sign_wbi(params, get_wbi_keys(cfg)["mixin_key"])
        data = http_get_json(cfg, API_BASE + "/x/player/wbi/playurl", params=signed)
    return _normalize_playurl(data, mode)


def download_stream(
    cfg: Optional[Dict[str, Any]],
    url: str,
    out_path: Union[str, Path],
    backup_urls: Optional[List[str]] = None,
    timeout: int = 30,
    chunk_size: int = 64 * 1024,
) -> Dict[str, Any]:
    """流式下载单个媒体流；主 URL 失败时按 backup_url 顺序回退。"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    candidates = [url] + [u for u in (backup_urls or []) if u]
    last_error: Optional[BaseException] = None
    for candidate in candidates:
        if not candidate:
            continue
        try:
            with _open_url(cfg, candidate, timeout=timeout) as resp:
                with open(target, "wb") as handle:
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        handle.write(chunk)
            return {
                "path": str(target),
                "bytes": target.stat().st_size,
                "url": _safe_url(candidate),
            }
        except (BiliError, OSError) as exc:
            last_error = exc
            continue
    raise BiliError("download failed for %s" % _safe_url(url)) from last_error


# ---------------------------------------------------------------- 文件名 / mux

def safe_filename(name: Any, default: str = "item", max_len: int = 80) -> str:
    """文件名安全化：去除路径分隔符、控制字符、点号穿越与危险字符。"""
    text = str(name if name is not None else "")
    text = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", text)
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"\.{2,}", "_", text)
    text = text.strip("._ ")
    return text[:max_len] or default


def safe_join(root: Union[str, Path], name: Any) -> Path:
    base = Path(root).resolve()
    target = (base / safe_filename(name)).resolve()
    if target.parent != base:
        raise ValueError("unsafe path component")
    return target


def mux_streams(
    cfg: Optional[Dict[str, Any]],
    video_path: Union[str, Path],
    audio_path: Union[str, Path],
    out_path: Union[str, Path],
    subtitle_path: Optional[Union[str, Path]] = None,
    lang: Optional[str] = None,
) -> Dict[str, Any]:
    """可选 ffmpeg：DASH 音视频合流为 mp4；不传 shell=True。"""
    cfg = cfg or {}
    raw_ffmpeg = str(cfg.get("ffmpeg") or "").strip()
    ffmpeg_bin = raw_ffmpeg if (raw_ffmpeg and raw_ffmpeg.lower() not in ("true", "false")) else "ffmpeg"
    resolved_ffmpeg = shutil.which(ffmpeg_bin)
    if not resolved_ffmpeg and ffmpeg_bin == "ffmpeg":
        for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if Path(cand).is_file():
                resolved_ffmpeg = cand
                break
    if not resolved_ffmpeg:
        return {"ok": False, "reason": "ffmpeg_not_found"}
    ffmpeg_bin = resolved_ffmpeg
    cmd: List[str] = [
        ffmpeg_bin, "-y",
        "-i", str(video_path),
        "-i", str(audio_path),
    ]
    maps = ["0:v:0", "1:a:0"]
    if subtitle_path:
        cmd += ["-i", str(subtitle_path)]
        maps.append("2:s:0")
    cmd += ["-map", maps[0], "-map", maps[1]]
    if subtitle_path:
        cmd += ["-map", maps[2], "-c:s", "mov_text"]
        if lang:
            cmd += ["-metadata:s:s:0", "language=%s" % safe_filename(lang, max_len=16)]
    cmd += ["-c:v", "copy", "-c:a", "copy", "-f", "mp4", str(out_path)]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except OSError as exc:
        return {"ok": False, "reason": "ffmpeg_spawn_failed", "detail": str(exc)}
    if proc.returncode != 0:
        return {"ok": False, "reason": "ffmpeg_failed", "detail": (proc.stderr or "")[-500:]}
    return {"ok": True, "path": str(out_path)}


mux_video = mux_streams  # 兼容别名


# ---------------------------------------------------------------- 高层 run

def _coerce_cfg(cfg: Optional[Union[Dict[str, Any], str, Path]]) -> Dict[str, Any]:
    if cfg is None:
        return load_config()
    if isinstance(cfg, (str, Path)):
        return load_config(cfg)
    return dict(cfg)


def _pick_stream(streams: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    usable = [s for s in streams if s.get("url")]
    if not usable:
        return None
    return max(usable, key=lambda s: int(s.get("bandwidth") or s.get("id") or 0))


def run(
    cfg: Optional[Union[Dict[str, Any], str, Path]],
    url: str,
    actions: Optional[Iterable[str]] = None,
    out_dir: Optional[Union[str, Path]] = None,
    page: Optional[int] = None,
    lang: Optional[str] = None,
    mode: str = "dash",
    ffmpeg: bool = True,
) -> Dict[str, Any]:
    """单视频任务：按 actions 抓取信息/字幕/音视频并可选 mux。"""
    conf = _coerce_cfg(cfg)
    if mode not in ("dash", "mp4"):
        raise ValueError("invalid mode: %s" % mode)
    selected = list(actions) if actions is not None else list(DEFAULT_ACTIONS)
    unknown = [a for a in selected if a not in _VALID_ACTIONS]
    if unknown:
        raise ValueError("unknown actions: %s" % ",".join(unknown))
    selected_set = set(selected)

    parsed = parse_bili_url(url)
    target_page = int(page) if page else parsed["page"]
    if target_page < 1:
        raise ValueError("invalid page: %s" % page)
    bvid = parsed["bvid"]
    aid = parsed["aid"]

    paths = conf.get("paths") or {}
    root = Path(out_dir) if out_dir else Path((paths.get("output_dir") or "output")) / "bili"
    workdir = root / safe_filename(bvid or ("av%s" % aid))
    workdir.mkdir(parents=True, exist_ok=True)

    report: Dict[str, Any] = {
        "ok": True,
        "bvid": bvid,
        "aid": aid,
        "page": target_page,
        "mode": mode,
        "actions": selected,
        "out_dir": str(workdir),
        "files": {},
        "steps": {},
    }

    need_media = bool(selected_set & {"audio", "video", "mux"})
    need_view = "info" in selected_set or need_media or "subtitles" in selected_set
    metadata: Optional[Dict[str, Any]] = None
    if need_view:
        metadata = get_view(conf, bvid or ("av%s" % aid), page=target_page)
        bvid = metadata.get("bvid") or bvid
        aid = metadata.get("aid") or aid
        cid = metadata["cid"]
        if "info" in selected_set:
            meta_path = safe_join(workdir, "metadata.json")
            meta_path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            report["files"]["metadata"] = str(meta_path)
            report["steps"]["info"] = {"ok": True}
    else:
        cid = 0

    if "subtitles" in selected_set:
        tracks = get_subtitles(conf, bvid, cid) if metadata else []
        if lang:
            tracks = [t for t in tracks if t.get("lan") == lang] or tracks
        subdir = workdir / "subtitles"
        subdir.mkdir(parents=True, exist_ok=True)
        saved = []
        for track in tracks:
            stem = safe_filename(track.get("lan") or "subtitle")
            result = download_subtitle(
                conf,
                track.get("subtitle_url", ""),
                subdir / (stem + ".json"),
                lang=stem,
                body=track.get("body") if not track.get("subtitle_url") else None,
            )
            saved.append(result)
        report["files"]["subtitles"] = saved
        report["steps"]["subtitles"] = {"ok": True, "count": len(saved)}

    playurl: Optional[Dict[str, Any]] = None
    if need_media:
        playurl = get_playurl(conf, bvid, cid, mode=mode)

    if "audio" in selected_set or "video" in selected_set:
        if mode == "mp4":
            durl = (playurl or {}).get("durl") or []
            if not durl:
                raise BiliError("no mp4 stream available")
            stream = durl[0]
            dest = safe_join(workdir, "combined.mp4")
            saved = download_stream(
                conf, stream["url"], dest, backup_urls=stream.get("backup_url")
            )
            report["files"]["video"] = saved
            report["files"]["combined"] = saved
            report["steps"]["audio"] = {"ok": True, "embedded": True}
            report["steps"]["video"] = {"ok": True}
        else:
            dash = (playurl or {}).get("dash") or {}
            if "audio" in selected_set:
                audio = _pick_stream(dash.get("audio") or [])
                if audio:
                    report["files"]["audio"] = download_stream(
                        conf, audio["url"], safe_join(workdir, "audio.m4s"),
                        backup_urls=audio.get("backup_url"),
                    )
                    report["steps"]["audio"] = {"ok": True}
                else:
                    report["steps"]["audio"] = {"ok": False, "reason": "no_audio_stream"}
            if "video" in selected_set:
                video = _pick_stream(dash.get("video") or [])
                if video:
                    report["files"]["video"] = download_stream(
                        conf, video["url"], safe_join(workdir, "video.m4s"),
                        backup_urls=video.get("backup_url"),
                    )
                    report["steps"]["video"] = {"ok": True}
                else:
                    report["steps"]["video"] = {"ok": False, "reason": "no_video_stream"}

    if "mux" in selected_set:
        combined = safe_join(workdir, "combined.mp4")
        if mode == "mp4" and combined.exists():
            report["steps"]["mux"] = {"ok": True, "reason": "already_mp4"}
            report["files"]["combined"] = str(combined)
        elif not ffmpeg:
            report["steps"]["mux"] = {"ok": False, "reason": "disabled"}
        else:
            audio_file = report["files"].get("audio")
            video_file = report["files"].get("video")
            audio_path = audio_file["path"] if isinstance(audio_file, dict) else None
            video_path = video_file["path"] if isinstance(video_file, dict) else None
            if audio_path and video_path:
                sub_path = None
                subs = report["files"].get("subtitles") or []
                if subs and isinstance(subs[0], dict):
                    sub_path = subs[0].get("srt")
                result = mux_streams(
                    conf, video_path, audio_path, combined, subtitle_path=sub_path, lang=lang
                )
                report["steps"]["mux"] = result
                if result.get("ok"):
                    report["files"]["combined"] = result["path"]
            else:
                report["steps"]["mux"] = {"ok": False, "reason": "missing_streams"}

    report_path = safe_join(workdir, "download_report.json")
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report


# ---------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="B 站公开内容轻量抓取（标准库优先；ffmpeg 可选）"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    action_map = {
        "info": ["info"],
        "subtitles": ["subtitles"],
        "audio": ["audio"],
        "video": ["video"],
        "download": None,
    }
    for command in action_map:
        p = subparsers.add_parser(command)
        p.add_argument("url")
        p.add_argument("--page", type=int, default=None)
        p.add_argument("--lang", default=None)
        p.add_argument("--mode", choices=("dash", "mp4"), default="dash")
        p.add_argument("--no-mux", action="store_true")
        p.add_argument("--out", default=None)
        p.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    try:
        report = run(
            load_config(args.config),
            args.url,
            actions=action_map[args.command],
            out_dir=args.out,
            page=args.page,
            lang=args.lang,
            mode=args.mode,
            ffmpeg=not args.no_mux,
        )
    except (BiliError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
