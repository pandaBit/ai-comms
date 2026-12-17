#!/usr/bin/env python3
"""Official Peekaboo v4.9.12 CLI bridge for ai-comms.

Strictly invokes the official Homebrew/system `peekaboo` binary
(`/opt/homebrew/bin/peekaboo` by default, backed by `/Applications/Peekaboo.app`
Peekaboo Bridge). Does not install or fall back to npm/npx copies.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BUSY_LABELS = (
    "停止回答",
    "停止生成",
    "正在深入思考",
    "子智能体正在运行",
    "生成回答中",
    "stop generating",
    "stop response",
)

# Per-window AX baseline cache for incremental diffing (inspired by GCU getState()).
_AX_CACHE_LOCK = threading.Lock()
_AX_CACHE_MAX_KEYS = 64
_LAST_AX_BY_KEY: Dict[str, List[Dict[str, Any]]] = {}

OFFICIAL_PEEKABOO_BIN = "/opt/homebrew/bin/peekaboo"
_NATIVE_CANDIDATES = (
    OFFICIAL_PEEKABOO_BIN,
    "/usr/local/bin/peekaboo",
)


def find_peekaboo_cmd() -> Tuple[Optional[List[str]], str]:
    """Locate the official native `peekaboo` CLI binary."""
    for cand in _NATIVE_CANDIDATES:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return [cand], "native"
    which_pb = shutil.which("peekaboo")
    if which_pb and os.access(which_pb, os.X_OK):
        return [which_pb], "native"
    return None, "missing"


_NO_REMOTE_SUBCOMMANDS = (
    "see", "click", "type", "paste", "press", "scroll", "app", "window", "permissions",
)
_RELAY_CFG_PATH = Path(__file__).resolve().parent / "relay_config.json"


def _no_remote_enabled() -> bool:
    """When enabled, pass --no-remote so peekaboo uses the caller's own TCC permissions (e.g. AIComms.app)."""
    env_val = os.environ.get("AICOMMS_PEEKABOO_NO_REMOTE")
    if env_val is not None:
        return env_val.strip().lower() in ("1", "true", "yes", "on")
    if _RELAY_CFG_PATH.is_file():
        try:
            cfg = json.loads(_RELAY_CFG_PATH.read_text(encoding="utf-8"))
            return bool((cfg.get("guards") or {}).get("peekaboo_no_remote", False))
        except Exception:
            return False
    return False


def _run_pb(args: List[str], timeout: int = 20) -> Tuple[int, str, str]:
    cmd, _ = find_peekaboo_cmd()
    if not cmd:
        return 127, "", "未检测到官方 /opt/homebrew/bin/peekaboo（请先确认已通过 Homebrew 安装）"
    run_args = list(args)
    if (
        _no_remote_enabled()
        and run_args
        and run_args[0] in _NO_REMOTE_SUBCOMMANDS
        and "--no-remote" not in run_args
    ):
        run_args.append("--no-remote")
    env = dict(os.environ)
    path_parts = env.get("PATH", "").split(":")
    for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
        if extra not in path_parts:
            path_parts.insert(0, extra)
    env["PATH"] = ":".join(p for p in path_parts if p)
    try:
        res = subprocess.run(
            cmd + run_args,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return int(res.returncode), (res.stdout or "").strip(), (res.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"peekaboo 执行超时 ({timeout}s)"
    except Exception as e:
        return 1, "", str(e)[:200]


def _parse_json_maybe(text: str) -> Any:
    s = str(text or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    for start_ch, end_ch in (("{", "}"), ("[", "]")):
        i = s.find(start_ch)
        j = s.rfind(end_ch)
        if i != -1 and j > i:
            try:
                return json.loads(s[i : j + 1])
            except Exception:
                pass
    return None


def _extract_error(rc: int, stderr: str, parsed: Any) -> str:
    if rc == 0:
        return ""
    if stderr:
        return stderr[:240]
    if isinstance(parsed, dict):
        p_err = parsed.get("error")
        if isinstance(p_err, dict):
            return str(p_err.get("message") or p_err.get("code") or "")[:240]
        if p_err:
            return str(p_err)[:240]
    return ""


def _extract_bounds(parsed: Any, elements: List[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    if isinstance(parsed, dict):
        data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        obs = data_obj.get("observation") if isinstance(data_obj.get("observation"), dict) else {}
        tgt = obs.get("target") if isinstance(obs.get("target"), dict) else {}
        raw_b = tgt.get("bounds")
        if isinstance(raw_b, list) and len(raw_b) == 2:
            p, sz = raw_b
            if isinstance(p, list) and isinstance(sz, list) and len(p) == 2 and len(sz) == 2:
                return {"x": float(p[0]), "y": float(p[1]), "width": float(sz[0]), "height": float(sz[1])}
    for el in elements:
        if el.get("ax_role") == "AXWindow" and isinstance(el.get("bounds"), dict):
            b = el["bounds"]
            return {
                "x": float(b.get("x") or 0),
                "y": float(b.get("y") or 0),
                "width": float(b.get("width") or 0),
                "height": float(b.get("height") or 0),
            }
    return None


def get_status() -> Dict[str, Any]:
    cmd, mode = find_peekaboo_cmd()
    if not cmd:
        return {
            "available": False,
            "mode": "missing",
            "cmd": [],
            "version": "",
            "permissions": {},
            "install_hint": "brew install openclaw/tap/peekaboo",
        }

    version = ""
    rc_v, out_v, _ = _run_pb(["--version"], timeout=8)
    if rc_v == 0:
        version = out_v.splitlines()[0].strip() if out_v else ""

    perms: Dict[str, Any] = {}
    rc_p, out_p, err_p = _run_pb(["permissions", "status", "--json"], timeout=8)
    parsed = _parse_json_maybe(out_p)
    if isinstance(parsed, dict):
        perms = parsed
    elif rc_p == 0 and out_p:
        perms = {"raw": out_p}
    elif err_p:
        perms = {"error": err_p[:160]}

    return {
        "available": True,
        "mode": mode,
        "cmd": cmd,
        "version": version,
        "permissions": perms,
    }


def list_apps(timeout: int = 10) -> Dict[str, Any]:
    rc, stdout, stderr = _run_pb(["app", "list", "--json"], timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    apps: List[Any] = []
    if isinstance(parsed, dict):
        data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        raw_apps = data_obj.get("applications") or data_obj.get("apps") or parsed.get("apps") or []
        if isinstance(raw_apps, list):
            apps = raw_apps
    return {
        "ok": rc == 0,
        "rc": rc,
        "apps": apps,
        "error": _extract_error(rc, stderr, parsed),
    }


def list_windows(app_name: str = "", timeout: int = 10) -> Dict[str, Any]:
    args = ["window", "list", "--json"]
    if app_name:
        args.extend(["--app", app_name])
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    windows: List[Any] = []
    if isinstance(parsed, dict):
        data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        raw_ws = data_obj.get("windows") or parsed.get("windows") or []
        if isinstance(raw_ws, list):
            windows = raw_ws
    return {
        "ok": rc == 0,
        "rc": rc,
        "windows": windows,
        "error": _extract_error(rc, stderr, parsed),
    }


def see(
    app_name: str = "",
    mode: str = "window",
    window_id: Optional[int] = None,
    path: Optional[str] = None,
    annotate: bool = False,
    no_elements: bool = False,
    ocr: bool = False,
    fresh: bool = False,
    timeout: int = 20,
) -> Dict[str, Any]:
    """Capture screen/window and extract Peekaboo v4.9.12 UI elements and snapshot_id."""
    out_path = path
    if not out_path:
        out_dir = Path(tempfile.gettempdir()) / "aicomms_peekaboo"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = str(out_dir / "peekaboo_see.png")

    args = ["see", "--json", "--path", out_path]
    if window_id is not None:
        args.extend(["--window-id", str(int(window_id))])
    elif app_name:
        args.extend(["--app", app_name])
    elif mode in ("screen", "window", "frontmost"):
        args.extend(["--mode", mode])
    if annotate:
        args.append("--annotate")
    if no_elements:
        args.append("--no-elements")
    if ocr:
        args.append("--ocr")
    if fresh:
        args.append("--fresh")

    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    elements: List[Dict[str, Any]] = []
    snapshot_id = ""
    resolved_window_id: Optional[int] = window_id
    if isinstance(parsed, dict):
        data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        raw_els = (
            data_obj.get("ui_elements")
            or data_obj.get("elements")
            or parsed.get("ui_elements")
            or parsed.get("elements")
            or []
        )
        if isinstance(raw_els, list):
            elements = [e for e in raw_els if isinstance(e, dict)]
        snapshot_id = str(data_obj.get("snapshot_id") or "")
        obs = data_obj.get("observation") if isinstance(data_obj.get("observation"), dict) else {}
        tgt = obs.get("target") if isinstance(obs.get("target"), dict) else {}
        if tgt.get("window_id") is not None:
            try:
                resolved_window_id = int(tgt["window_id"])
            except Exception:
                pass
    elif isinstance(parsed, list):
        elements = [e for e in parsed if isinstance(e, dict)]

    img_exists = os.path.isfile(out_path)
    return {
        "ok": rc == 0,
        "rc": rc,
        "app_name": app_name,
        "window_id": resolved_window_id,
        "snapshot_id": snapshot_id,
        "window_bounds": _extract_bounds(parsed, elements),
        "image_path": out_path if img_exists else "",
        "elements": elements,
        "raw": parsed if parsed is not None else stdout[:500],
        "error": _extract_error(rc, stderr, parsed),
    }


def _element_key(el: Dict[str, Any], fallback_idx: int) -> str:
    eid = str(el.get("id") or el.get("element_id") or "").strip()
    if eid:
        return eid
    return f"idx:{fallback_idx}:{el.get('ax_role') or el.get('role') or ''}"


def _element_sig(el: Dict[str, Any]) -> Tuple[Any, ...]:
    b = el.get("bounds") if isinstance(el.get("bounds"), dict) else {}
    return (
        str(el.get("ax_role") or el.get("role") or ""),
        str(el.get("label") or ""),
        str(el.get("title") or ""),
        str(el.get("value") if el.get("value") is not None else el.get("text") or ""),
        bool(el.get("enabled", True)),
        int(round(float(b.get("x") or 0))),
        int(round(float(b.get("y") or 0))),
        int(round(float(b.get("width") or 0))),
        int(round(float(b.get("height") or 0))),
    )


def diff_ax_elements(
    prev_elements: List[Dict[str, Any]],
    curr_elements: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compute minimal AX diff (added / removed / changed) between two observations."""
    prev_map = {_element_key(e, i): (e, _element_sig(e)) for i, e in enumerate(prev_elements or [])}
    curr_map = {_element_key(e, i): (e, _element_sig(e)) for i, e in enumerate(curr_elements or [])}

    added: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    changed: List[Dict[str, Any]] = []
    unchanged = 0

    for k, (el, sig) in curr_map.items():
        if k not in prev_map:
            added.append(el)
        elif prev_map[k][1] != sig:
            changed.append({"id": k, "before": prev_map[k][0], "after": el})
        else:
            unchanged += 1

    for k, (el, _sig) in prev_map.items():
        if k not in curr_map:
            removed.append(el)

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged,
    }


def see_diff(
    app_name: str = "",
    mode: str = "window",
    window_id: Optional[int] = None,
    disable_diffing: bool = False,
    reset_baseline: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Observe window with incremental AX diffing to cut token cost across polls."""
    res = see(app_name=app_name, mode=mode, window_id=window_id, **kwargs)
    if not res.get("ok"):
        return res

    resolved_wid = res.get("window_id")
    cache_key = f"{app_name}:{resolved_wid if resolved_wid is not None else mode}"
    curr_els = res.get("elements") or []
    with _AX_CACHE_LOCK:
        prev_els = None if (reset_baseline or disable_diffing) else _LAST_AX_BY_KEY.get(cache_key)
        if cache_key in _LAST_AX_BY_KEY:
            del _LAST_AX_BY_KEY[cache_key]
        _LAST_AX_BY_KEY[cache_key] = curr_els
        while len(_LAST_AX_BY_KEY) > _AX_CACHE_MAX_KEYS:
            oldest_key = next(iter(_LAST_AX_BY_KEY))
            del _LAST_AX_BY_KEY[oldest_key]

    if prev_els is None:
        return {
            **res,
            "is_baseline": True,
            "diff": None,
            "element_count": len(curr_els),
        }

    diff = diff_ax_elements(prev_els, curr_els)
    return {
        **res,
        "is_baseline": False,
        "elements": [],
        "element_count": len(curr_els),
        "diff": diff,
    }


def click(
    element_id: str = "",
    query: str = "",
    app_name: str = "",
    window_id: Optional[int] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    snapshot_id: str = "",
    foreground: bool = False,
    global_coords: bool = False,
    double: bool = False,
    right: bool = False,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Click UI element or coordinates using exact Peekaboo v4.9.12 flags."""
    args = ["click"]
    if element_id:
        args.extend(["--on", str(element_id)])
    elif query:
        args.append(str(query))
    elif x is not None and y is not None:
        args.extend(["--at", f"{int(round(x))},{int(round(y))}"])
        if global_coords:
            args.append("--global")
    else:
        return {"ok": False, "error": "缺少点击目标 (element_id / query / x,y)"}

    if snapshot_id:
        args.extend(["--snapshot", str(snapshot_id)])
    if window_id is not None:
        args.extend(["--window-id", str(int(window_id))])
    elif app_name:
        args.extend(["--app", app_name])
    if foreground:
        args.append("--foreground")
    if double:
        args.append("--double")
    if right:
        args.append("--right")

    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    return {
        "ok": rc == 0,
        "rc": rc,
        "output": stdout[:300],
        "error": _extract_error(rc, stderr, parsed),
    }


def type_text(
    text: str,
    app_name: str = "",
    window_id: Optional[int] = None,
    snapshot_id: str = "",
    clear: bool = False,
    foreground: bool = False,
    accept_dispatched: bool = True,
    timeout: int = 15,
) -> Dict[str, Any]:
    args = ["type", str(text or "")]
    if snapshot_id:
        args.extend(["--snapshot", str(snapshot_id)])
    if window_id is not None:
        args.extend(["--window-id", str(int(window_id))])
    elif app_name:
        args.extend(["--app", app_name])
    if clear:
        args.append("--clear")
    if foreground:
        args.append("--foreground")
    if accept_dispatched:
        args.append("--accept-dispatched")
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    return {
        "ok": rc == 0,
        "rc": rc,
        "output": stdout[:300],
        "error": _extract_error(rc, stderr, parsed),
    }


def activate_app(
    app_name: str = "",
    window_id: Optional[int] = None,
    timeout: int = 8,
) -> Dict[str, Any]:
    """Bring target window or application to the foreground via Peekaboo."""
    if window_id is not None:
        args = ["window", "focus", "--window-id", str(int(window_id))]
    elif app_name:
        args = ["app", "focus", "--app", str(app_name)]
    else:
        return {"ok": False, "error": "缺少目标 app_name 或 window_id"}
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    return {
        "ok": rc == 0,
        "rc": rc,
        "output": stdout[:300],
        "error": _extract_error(rc, stderr, parsed),
    }


def paste_text(
    text: str,
    app_name: str = "",
    window_id: Optional[int] = None,
    foreground: bool = True,
    accept_dispatched: bool = True,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Set clipboard, paste text into target app, and restore prior clipboard."""
    # Use --text=<value> so payloads starting with '-' are never parsed as flags.
    args = ["paste", f"--text={str(text or '')}"]
    if window_id is not None:
        args.extend(["--window-id", str(int(window_id))])
    elif app_name:
        args.extend(["--app", app_name])
    if foreground:
        args.append("--foreground")
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    err_msg = _extract_error(rc, stderr, parsed)
    combined = f"{stdout} {stderr} {err_msg}".lower()
    dispatched = rc != 0 and accept_dispatched and (
        "dispatched" in combined
        or "may-have-pasted" in combined
        or "not verified" in combined
        or "indeterminate" in combined
        or "did not return a confirmed outcome" in combined
    )
    raw_err = (err_msg or stderr or stdout)[:240] if rc != 0 else ""
    return {
        "ok": (rc == 0) or dispatched,
        "rc": rc,
        "dispatched": dispatched,
        "verified": rc == 0,
        "output": stdout[:300],
        "error": raw_err,
    }


def press_keys(
    chords: List[str] | str,
    app_name: str = "",
    window_id: Optional[int] = None,
    foreground: bool = True,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Press keyboard chords (replaces removed v3 `hotkey` command)."""
    chord_list = [c.strip() for c in (chords.split() if isinstance(chords, str) else chords) if str(c).strip()]
    if not chord_list:
        return {"ok": False, "error": "缺少按键名称"}
    args = ["press"] + chord_list
    if window_id is not None:
        args.extend(["--window-id", str(int(window_id))])
    elif app_name:
        args.extend(["--app", app_name])
    if foreground:
        args.append("--foreground")
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    return {
        "ok": rc == 0,
        "rc": rc,
        "output": stdout[:300],
        "error": _extract_error(rc, stderr, parsed),
    }


def scroll(
    direction: str = "down",
    amount: int = 5,
    app_name: str = "",
    element_id: str = "",
    snapshot_id: str = "",
    x: Optional[float] = None,
    y: Optional[float] = None,
    foreground: bool = False,
    timeout: int = 15,
) -> Dict[str, Any]:
    d = str(direction or "down").strip().lower()
    if d not in ("up", "down", "left", "right"):
        d = "down"
    args = ["scroll", "--direction", d, "--amount", str(max(1, int(amount or 5)))]
    if element_id:
        args.extend(["--on", str(element_id)])
    elif x is not None and y is not None:
        args.extend(["--at", f"{int(round(x))},{int(round(y))}"])
    if snapshot_id:
        args.extend(["--snapshot", str(snapshot_id)])
    if app_name and not element_id:
        args.extend(["--app", app_name])
    if foreground:
        args.append("--foreground")
    rc, stdout, stderr = _run_pb(args, timeout=timeout)
    parsed = _parse_json_maybe(stdout)
    return {
        "ok": rc == 0,
        "rc": rc,
        "output": stdout[:300],
        "error": _extract_error(rc, stderr, parsed),
    }


def _pick_input_element(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for el in elements:
        role = str(el.get("ax_role") or el.get("role") or el.get("type") or "").lower()
        if any(k in role for k in ("textarea", "textfield", "text_field", "text_area", "input")):
            candidates.append(el)
    if not candidates:
        return None

    def _y_pos(item: Dict[str, Any]) -> float:
        frame = item.get("bounds") or item.get("frame") or {}
        if isinstance(frame, dict):
            return float(frame.get("y") or 0.0)
        return 0.0

    return max(candidates, key=_y_pos)


def _file_sha256(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _verify_post_send(
    app_name: str,
    window_id: Optional[int],
    text: str,
    before_image: str,
    after_path: str,
) -> Dict[str, Any]:
    """Re-observe target window after sending to prevent blind replay."""
    time.sleep(0.4)
    after_obs = see(
        app_name=app_name,
        window_id=window_id,
        mode="window",
        path=after_path,
        fresh=True,
        timeout=10,
    )
    if not after_obs.get("ok"):
        return {
            "delivery_status": "uncertain",
            "reason": f"post_see_failed: {after_obs.get('error') or 'unknown'}",
            "after_image": "",
        }

    after_img = after_obs.get("image_path") or ""
    target = _pick_input_element(after_obs.get("elements") or [])
    if target is not None:
        raw_val = target.get("value")
        if raw_val is None:
            raw_val = target.get("text")
        if raw_val is not None:
            val_str = str(raw_val).strip()
            if not val_str:
                return {
                    "delivery_status": "confirmed",
                    "reason": "input_cleared",
                    "after_image": after_img,
                }
            if text.strip() and text.strip() in val_str:
                return {
                    "delivery_status": "not_sent",
                    "reason": "text_still_in_input",
                    "after_image": after_img,
                }

    b_hash = _file_sha256(before_image)
    a_hash = _file_sha256(after_img)
    if b_hash and a_hash:
        if b_hash != a_hash:
            return {
                "delivery_status": "weak_visual_change",
                "reason": "screenshot_changed",
                "after_image": after_img,
            }
        return {
            "delivery_status": "uncertain",
            "reason": "screen_unchanged",
            "after_image": after_img,
        }

    return {
        "delivery_status": "uncertain",
        "reason": "missing_screenshot_for_diff",
        "after_image": after_img,
    }


def detect_app_busy(
    app_name: str = "Gemini",
    window_id: Optional[int] = None,
    busy_labels: Tuple[str, ...] = DEFAULT_BUSY_LABELS,
) -> Dict[str, Any]:
    """Check current AX button/indicator controls (never chat text) for busy state."""
    obs = see(app_name=app_name, window_id=window_id, mode="window", fresh=True, timeout=10)
    if not obs.get("ok"):
        return {
            "ok": False,
            "state": "unknown",
            "busy": None,
            "matched": [],
            "window_id": window_id,
            "error": obs.get("error") or "无法读取目标窗口",
        }

    needles = tuple(k.lower() for k in busy_labels if k)
    stop_button_only = ("停止回答", "停止生成", "stop generating", "stop response")
    matched: List[str] = []
    for el in obs.get("elements") or []:
        role = str(el.get("ax_role") or el.get("role") or "").lower()
        for field in ("label", "title", "description"):
            val = str(el.get(field) or "").strip()
            if not val or len(val) > 40:
                continue
            low = val.lower()
            for n in needles:
                if n in low:
                    if n in stop_button_only and "button" not in role:
                        continue
                    tag = f"{role}:{val}" if role else val
                    if tag not in matched:
                        matched.append(tag)

    is_busy = bool(matched)
    return {
        "ok": True,
        "state": "busy" if is_busy else "idle",
        "busy": is_busy,
        "matched": matched,
        "window_id": obs.get("window_id"),
        "snapshot_id": obs.get("snapshot_id") or "",
        "image_path": obs.get("image_path") or "",
    }


def _resolve_app_selector(app_name: str) -> Optional[str]:
    """Disambiguate Electron apps like 'Doubao' with multiple Helper/Updater processes."""
    apps_res = list_apps(timeout=8)
    if not apps_res.get("ok"):
        return None
    needle = app_name.strip().lower()
    noise = (
        "helper",
        "renderer",
        "gpu",
        "plugin",
        "utility",
        "crashpad",
        "updater",
        "shipit",
        "squirrel",
        "watchdog",
        "agent",
    )
    candidates: List[Tuple[int, int, Dict[str, Any]]] = []
    for a in apps_res.get("apps") or []:
        if not isinstance(a, dict):
            continue
        raw_pid = a.get("pid")
        if isinstance(raw_pid, bool):
            continue
        try:
            pid_val = int(raw_pid) if raw_pid is not None else 0
        except (TypeError, ValueError):
            pid_val = 0
        if pid_val <= 0:
            continue
        name = str(a.get("name") or a.get("displayName") or a.get("localizedName") or "").strip()
        bundle = str(a.get("bundle_id") or a.get("bundleId") or "").strip()
        combined = f"{name} {bundle}".lower()
        if any(tok in combined for tok in noise):
            continue
        is_doubao_alias = needle == "doubao" and ("豆包" in name or "doubao" in combined)
        if needle not in combined and not is_doubao_alias:
            continue
        nm_low = name.lower()
        exact = 0 if (nm_low == needle or (needle == "doubao" and nm_low == "豆包")) else 1
        candidates.append((exact, pid_val, a))
    if not candidates:
        return None
    _exact, best_pid, _best = min(candidates, key=lambda row: (row[0], row[1]))
    return f"PID:{best_pid}"


def _cleanup_old_snapshots(audit_dir: Path, max_files: int = 40, max_age_seconds: int = 86400) -> int:
    """Prune stale peekaboo_before_/after_ PNGs to avoid unbounded disk growth."""
    removed = 0
    now = time.time()
    candidates: List[Tuple[float, Path]] = []
    try:
        for pattern in ("peekaboo_before_*.png", "peekaboo_paste_*.png", "peekaboo_after_*.png"):
            for p in audit_dir.glob(pattern):
                if not p.is_file():
                    continue
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if max_age_seconds > 0 and (now - mtime) > max_age_seconds:
                    try:
                        p.unlink()
                        removed += 1
                    except OSError:
                        pass
                else:
                    candidates.append((mtime, p))
        if max_files >= 0 and len(candidates) > max_files:
            candidates.sort(key=lambda row: row[0], reverse=True)
            for _mtime, old_p in candidates[max_files:]:
                try:
                    old_p.unlink()
                    removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def _confirm_paste_landed(
    app_name: str,
    window_id: Optional[int],
    text: str,
    before_image: str,
    paste_path: str,
) -> Dict[str, Any]:
    """Observe target window after an indeterminate Peekaboo paste before pressing Return."""
    time.sleep(0.25)
    obs = see(
        app_name=app_name,
        window_id=window_id,
        mode="window",
        path=paste_path,
        fresh=True,
        timeout=10,
    )
    if not obs.get("ok"):
        return {
            "confirmed": False,
            "reason": f"paste_see_failed: {obs.get('error') or 'unknown'}",
            "paste_image": "",
        }

    paste_img = obs.get("image_path") or ""
    snippet = text.strip()[:20]
    target = _pick_input_element(obs.get("elements") or [])
    if target is not None and snippet:
        raw_val = target.get("value")
        if raw_val is None:
            raw_val = target.get("text")
        if raw_val is not None and snippet in str(raw_val):
            return {
                "confirmed": True,
                "reason": "input_contains_text",
                "paste_image": paste_img,
            }

    b_hash = _file_sha256(before_image)
    p_hash = _file_sha256(paste_img)
    if b_hash and p_hash and b_hash != p_hash:
        return {
            "confirmed": True,
            "reason": "screenshot_changed",
            "paste_image": paste_img,
        }

    return {
        "confirmed": False,
        "reason": "paste_not_observed",
        "paste_image": paste_img,
    }


def send_text_to_app(
    app_name: str,
    text: str,
    send_key: str = "return",
    focus_x_ratio: float = 0.58,
    focus_bottom_offset: int = 80,
    use_ax_first: bool = True,
    verify_after: bool = True,
) -> Dict[str, Any]:
    """Send text straight to a desktop app via Peekaboo Bridge (zero extra API key).

    Includes unique pre/post snapshots and fail-closed anti-replay:
    never blindly presses Return or replays on unconfirmed paste; when macOS
    reports an indeterminate paste, re-observes the target window before sending.
    """
    clean_app = str(app_name or "").strip()
    clean_text = str(text or "")
    if not clean_app or not clean_text.strip():
        return {"ok": False, "stage": "validate", "dispatched": False, "error": "app_name 和 text 不能为空"}

    audit_dir = Path(tempfile.gettempdir()) / "aicomms_peekaboo"
    audit_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_old_snapshots(audit_dir)
    run_id = uuid.uuid4().hex[:12]
    before_path = str(audit_dir / f"peekaboo_before_{run_id}.png")
    paste_path = str(audit_dir / f"peekaboo_paste_{run_id}.png")
    after_path = str(audit_dir / f"peekaboo_after_{run_id}.png")

    target_app = clean_app
    obs = see(app_name=target_app, mode="window", path=before_path, timeout=12)
    if not obs.get("ok") and "multiple apps match" in str(obs.get("error") or "").lower():
        resolved = _resolve_app_selector(clean_app)
        if resolved:
            target_app = resolved
            obs = see(app_name=target_app, mode="window", path=before_path, timeout=12)
    if not obs.get("ok"):
        return {
            "ok": False,
            "stage": "see",
            "dispatched": False,
            "needs_human_confirm": False,
            "error": obs.get("error") or "无法读取目标窗口",
        }

    win_id = obs.get("window_id")
    snap_id = obs.get("snapshot_id") or ""
    bounds = obs.get("window_bounds")
    before_image = obs.get("image_path") or ""

    # Always bring the target app/window to the foreground first so global
    # fallback clicks never land on an overlapping window (e.g. Gemini over Doubao).
    activate_app(app_name=target_app, window_id=win_id, timeout=8)
    time.sleep(0.3)

    clicked = False
    click_mode = ""

    if use_ax_first:
        target = _pick_input_element(obs.get("elements") or [])
        if target:
            eid = str(target.get("id") or target.get("element_id") or "").strip()
            if eid:
                c_res = click(
                    element_id=eid,
                    app_name=target_app,
                    window_id=win_id,
                    snapshot_id=snap_id,
                    foreground=True,
                    timeout=8,
                )
                clicked = bool(c_res.get("ok"))
                click_mode = f"ax:{eid}"

    if not clicked and bounds and bounds.get("width", 0) > 0 and bounds.get("height", 0) > 0:
        cx = bounds["x"] + bounds["width"] * float(focus_x_ratio)
        cy = bounds["y"] + bounds["height"] - float(focus_bottom_offset)
        # Omit --window-id on --global coordinate clicks to avoid Peekaboo v4.9.12 8s timeout;
        # the target window is already activated in foreground above.
        c_res = click(
            x=cx,
            y=cy,
            app_name=target_app,
            foreground=True,
            global_coords=True,
            timeout=8,
        )
        clicked = bool(c_res.get("ok"))
        click_mode = f"coords:{int(round(cx))},{int(round(cy))}"
        if not clicked:
            return {
                "ok": False,
                "stage": "click",
                "click_mode": click_mode,
                "dispatched": False,
                "needs_human_confirm": False,
                "before_image": before_image,
                "error": c_res.get("error") or "点击输入框失败",
            }
    elif not clicked:
        return {
            "ok": False,
            "stage": "click",
            "dispatched": False,
            "needs_human_confirm": False,
            "before_image": before_image,
            "error": "未能定位输入框元素或窗口坐标",
        }

    time.sleep(0.25)
    p_res = paste_text(
        clean_text,
        app_name=target_app,
        window_id=win_id,
        foreground=True,
        accept_dispatched=True,
        timeout=12,
    )
    if not p_res.get("ok"):
        return {
            "ok": False,
            "stage": "paste",
            "click_mode": click_mode,
            "dispatched": False,
            "paste_verified": False,
            "delivery_status": "not_sent",
            "needs_human_confirm": True,
            "before_image": before_image,
            "error": p_res.get("error") or "粘贴失败",
        }

    verify_base_image = before_image
    paste_confirm_reason = ""
    if not p_res.get("verified", True):
        # macOS/Electron often returns indeterminate even after a successful paste;
        # observe the target window before deciding whether to press Return.
        pc_res = _confirm_paste_landed(target_app, win_id, clean_text, before_image, paste_path)
        paste_confirm_reason = pc_res.get("reason") or ""
        if not pc_res.get("confirmed"):
            return {
                "ok": False,
                "stage": "paste",
                "click_mode": click_mode,
                "dispatched": True,
                "paste_verified": False,
                "paste_confirm_reason": paste_confirm_reason,
                "delivery_status": "uncertain",
                "needs_human_confirm": True,
                "before_image": before_image,
                "error": p_res.get("error") or f"粘贴结果不确定 ({paste_confirm_reason})，已停止回车与重放",
            }
        verify_base_image = pc_res.get("paste_image") or before_image

    time.sleep(0.2)
    chord = "cmd+return" if str(send_key).lower() == "cmd+return" else "return"
    k_res = press_keys(chord, app_name=target_app, window_id=win_id, foreground=True, timeout=10)
    if not k_res.get("ok"):
        return {
            "ok": False,
            "stage": "press",
            "click_mode": click_mode,
            "dispatched": True,
            "delivery_status": "uncertain",
            "needs_human_confirm": True,
            "before_image": before_image,
            "error": k_res.get("error") or "发送按键失败",
        }

    delivery_status = "unverified"
    verify_reason = "verification_disabled"
    after_image = ""
    if verify_after:
        v_res = _verify_post_send(target_app, win_id, clean_text, verify_base_image, after_path)
        delivery_status = v_res["delivery_status"]
        verify_reason = v_res["reason"]
        after_image = v_res.get("after_image") or ""

    needs_confirm = delivery_status in ("uncertain", "not_sent")
    ok = (delivery_status in ("confirmed", "weak_visual_change", "confirmed_visual_change")) if verify_after else True

    return {
        "ok": ok,
        "app_name": clean_app,
        "resolved_app": target_app,
        "window_id": win_id,
        "click_mode": click_mode,
        "send_key": chord,
        "dispatched": True,
        "paste_dispatched": bool(p_res.get("dispatched")),
        "paste_verified": bool(p_res.get("verified", True)),
        "paste_confirm_reason": paste_confirm_reason,
        "delivery_status": delivery_status,
        "verify_reason": verify_reason,
        "needs_human_confirm": needs_confirm,
        "before_image": before_image,
        "after_image": after_image,
        "chars": len(clean_text),
    }



