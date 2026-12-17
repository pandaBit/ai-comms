#!/usr/bin/env python3
"""Shared macOS desktop UI automation primitives and cross-channel lock.

Used by both ``ai_relay.py`` (legacy signal/inbox) and ``task_engine.py``
(SQLite task channel) so desktop_ui jobs share one process-wide thread lock
and one cross-process file lock (``.desktop.lock``) without circular imports.
"""
from __future__ import annotations

import fcntl
import logging
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Optional

ROOT_DIR = Path(__file__).resolve().parent
DESKTOP_LOCK_PATH = ROOT_DIR / ".desktop.lock"

_DESKTOP_THREAD_LOCK = threading.Lock()
_log = logging.getLogger("aicomms.desktop")


def _emit(log_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if log_fn is not None:
        log_fn(msg)
    else:
        _log.info("%s", msg)


@contextmanager
def desktop_lock(lock_path: Path = DESKTOP_LOCK_PATH) -> Iterator[None]:
    """Serialize desktop UI focus/clipboard operations across threads & processes."""
    with _DESKTOP_THREAD_LOCK:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("w") as dlf:
            fcntl.flock(dlf.fileno(), fcntl.LOCK_EX)
            yield


def get_hid_idle_seconds() -> Optional[float]:
    try:
        out = subprocess.check_output(
            ["ioreg", "-c", "IOHIDSystem"], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
        if m:
            return int(m.group(1)) / 1_000_000_000.0
    except Exception:
        return None
    return None


def is_screen_locked() -> bool:
    try:
        out = subprocess.check_output(
            ["ioreg", "-n", "Root", "-d1"], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        if '"CGSSessionScreenIsLocked" = Yes' in out:
            return True
        if '"IOConsoleUsers"' in out or '"CGSSessionUserIDKey"' in out:
            return False
        return True
    except Exception:
        return True


def wait_for_user_idle(idle_needed: float, timeout_sec: float) -> bool:
    start = time.time()
    while time.time() - start < timeout_sec:
        if is_screen_locked():
            time.sleep(3)
            continue
        idle = get_hid_idle_seconds()
        if idle is None:
            time.sleep(3)
            continue
        if idle >= idle_needed:
            return True
        time.sleep(max(0.5, min(2.0, idle_needed - idle)))
    return False


def get_clipboard() -> bytes:
    try:
        env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
        return subprocess.check_output(["pbpaste"], env=env, timeout=5)
    except Exception:
        return b""


def set_clipboard(data: bytes) -> None:
    env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
    p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE, env=env)
    p.communicate(input=data, timeout=5)


def cg_left_click(x: float, y: float, log_fn: Optional[Callable[[str], None]] = None) -> bool:
    try:
        import ctypes

        class CGPoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

        cg = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CFRelease.argtypes = [ctypes.c_void_p]
        pt = CGPoint(float(x), float(y))
        for ev_type in (5, 1, 2):
            ev = cg.CGEventCreateMouseEvent(None, ev_type, pt, 0)
            if ev:
                cg.CGEventPost(0, ev)
                cg.CFRelease(ev)
            time.sleep(0.04)
        return True
    except Exception as e:
        _emit(log_fn, f"WARN: CoreGraphics click failed: {e}")
        return False


def cg_key_press(
    key_code: int, with_cmd: bool = False, log_fn: Optional[Callable[[str], None]] = None
) -> bool:
    """CGEventPost 合成按键（不经过 System Events，绕开 macOS 27.x 的「发送按键」门禁）。"""
    try:
        import ctypes

        cg = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_bool]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CFRelease.argtypes = [ctypes.c_void_p]
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cmd_flag = 1 << 20  # kCGEventFlagMaskCommand
        if with_cmd:
            cmd_dn = cg.CGEventCreateKeyboardEvent(None, 55, True)
            cg.CGEventPost(0, cmd_dn)
            cg.CFRelease(cmd_dn)
        for state in (True, False):
            ev = cg.CGEventCreateKeyboardEvent(None, key_code, state)
            if ev:
                if with_cmd:
                    cg.CGEventSetFlags(ev, cmd_flag)
                cg.CGEventPost(0, ev)
                cg.CFRelease(ev)
            time.sleep(0.04)
        if with_cmd:
            cmd_up = cg.CGEventCreateKeyboardEvent(None, 55, False)
            cg.CGEventPost(0, cmd_up)
            cg.CFRelease(cmd_up)
        return True
    except Exception as e:
        _emit(log_fn, f"WARN: CGEvent key press failed: {e}")
        return False


def cg_paste_and_send(
    send_key: str, paste_delay: float, log_fn: Optional[Callable[[str], None]] = None
) -> bool:
    """Cmd+V 粘贴 → 等待 → 回车发送，全部走 CGEvent。"""
    try:
        if not cg_key_press(9, with_cmd=True, log_fn=log_fn):  # key code 9 = V
            return False
        time.sleep(max(0.2, paste_delay))
        if send_key == "cmd+return":
            return cg_key_press(36, with_cmd=True, log_fn=log_fn)
        return cg_key_press(36, log_fn=log_fn)
    except Exception as e:
        _emit(log_fn, f"ERROR: CGEvent paste/send exception: {e}")
        return False


def send_via_applescript(
    app_name: str,
    prompt_text: str,
    send_key: str,
    guards: dict,
    dry_run: bool,
    log_fn: Optional[Callable[[str], None]] = None,
) -> bool:
    if dry_run:
        _emit(log_fn, f"[DRY-RUN] Desktop -> '{app_name}' ({len(prompt_text)} chars)")
        return True
    if not app_name:
        _emit(log_fn, "ERROR: desktop_ui node has empty app_name")
        return False
    if bool(guards.get("use_peekaboo", False)):
        try:
            pb_res = None
            if bool(guards.get("peekaboo_via_api", False)):
                import json
                import urllib.error
                import urllib.request

                api_port = int(guards.get("peekaboo_api_port", 8722))
                api_url = f"{'http'}://127.0.0.1:{api_port}/api/peekaboo/send"
                req_body = json.dumps(
                    {
                        "app_name": app_name,
                        "text": prompt_text,
                        "send_key": send_key,
                        "focus_x_ratio": float(guards.get("focus_x_ratio", 0.58)),
                        "focus_bottom_offset": int(guards.get("focus_bottom_offset", 80)),
                        "use_ax_first": True,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                req = urllib.request.Request(
                    api_url,
                    data=req_body,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        parsed_ok = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    if not isinstance(parsed_ok, dict):
                        _emit(log_fn, "WARN: Peekaboo API returned non-dict JSON, skipping local replay")
                        return False
                    pb_res = parsed_ok
                except urllib.error.HTTPError as he:
                    raw_err = he.read().decode("utf-8", errors="ignore")
                    try:
                        parsed = json.loads(raw_err)
                        if isinstance(parsed, dict) and ("stage" in parsed or "dispatched" in parsed):
                            pb_res = parsed
                    except Exception:
                        pb_res = None
                    if pb_res is None:
                        _emit(log_fn, f"WARN: Peekaboo API HTTP {he.code}, skipping replay to avoid duplicate send")
                        return False
                except (urllib.error.URLError, OSError) as ue:
                    reason = getattr(ue, "reason", ue)
                    if isinstance(reason, ConnectionRefusedError):
                        _emit(log_fn, f"WARN: Peekaboo API refused ({ue}), falling back to local peekaboo_bridge")
                        pb_res = None
                    else:
                        _emit(log_fn, f"WARN: Peekaboo API uncertain error ({ue}), skipping local replay to avoid duplicate send")
                        return False

            if pb_res is None:
                import peekaboo_bridge

                pb_res = peekaboo_bridge.send_text_to_app(
                    app_name=app_name,
                    text=prompt_text,
                    send_key=send_key,
                    focus_x_ratio=float(guards.get("focus_x_ratio", 0.58)),
                    focus_bottom_offset=int(guards.get("focus_bottom_offset", 80)),
                    use_ax_first=True,
                    verify_after=True,
                )
            if pb_res.get("ok"):
                status = pb_res.get("delivery_status")
                if status == "weak_visual_change":
                    _emit(
                        log_fn,
                        f"WARN: Peekaboo send weak-verified -> '{app_name}' "
                        f"({status}: {pb_res.get('verify_reason') or 'pixel_diff_only'})",
                    )
                else:
                    _emit(log_fn, f"Peekaboo send OK -> '{app_name}' ({status})")
                return True
            # Fail-closed anti-replay: only fall back to CGEvent when Peekaboo
            # explicitly failed BEFORE any input dispatch.
            can_fallback = (
                pb_res.get("dispatched") is False
                and pb_res.get("stage") in ("see", "activate", "click")
                and not pb_res.get("needs_human_confirm")
            )
            if not can_fallback:
                _emit(
                    log_fn,
                    f"WARN: Peekaboo send uncertain/stopped "
                    f"(stage={pb_res.get('stage')}, status={pb_res.get('delivery_status')}, "
                    f"err={pb_res.get('verify_reason') or pb_res.get('error')}), skipping CGEvent replay",
                )
                return False
            _emit(log_fn, f"WARN: Peekaboo pre-send failed ({pb_res.get('stage')}: {pb_res.get('error')}), falling back to CGEvent")
        except Exception as e:
            _emit(log_fn, f"WARN: Peekaboo exception ({e}), skipping CGEvent replay to avoid duplicate send")
            return False

    restore_cb = bool(guards.get("restore_clipboard", True))
    prev_cb = get_clipboard() if restore_cb else b""
    set_clipboard(prompt_text.encode("utf-8"))
    time.sleep(0.15)
    safe_app = app_name.replace("\\", "\\\\").replace('"', '\\"')
    act_delay = float(guards.get("activate_delay_seconds", 1.2))
    paste_delay = float(guards.get("paste_delay_seconds", 0.8))
    focus_click = bool(guards.get("focus_click_enabled", True))
    focus_x_ratio = float(guards.get("focus_x_ratio", 0.58))
    focus_bottom_offset = int(guards.get("focus_bottom_offset", 80))
    send_cmd = "key code 36 using command down" if send_key == "cmd+return" else "key code 36"
    act_script = f'''
tell application "{safe_app}"
    activate
end tell
delay {act_delay}
try
    tell application "System Events"
        set frontProc to first application process whose frontmost is true
        if (count of windows of frontProc) > 0 then
            set winPos to position of front window of frontProc
            set winSize to size of front window of frontProc
            return ((item 1 of winPos) as text) & "," & ((item 2 of winPos) as text) & "," & ((item 1 of winSize) as text) & "," & ((item 2 of winSize) as text)
        end if
    end tell
end try
return ""
'''
    try:
        res_act = subprocess.run(["osascript", "-e", act_script], capture_output=True, text=True, timeout=10)
        if res_act.returncode != 0:
            _emit(log_fn, f"ERROR: Activate AppleScript failed: {res_act.stderr.strip()}")
            return False
        frame_txt = (res_act.stdout or "").strip()
        if focus_click and frame_txt:
            parts = [p.strip() for p in frame_txt.split(",")]
            if len(parts) == 4:
                wx, wy, ww, wh = [float(p) for p in parts]
                cg_left_click(wx + ww * focus_x_ratio, wy + wh - focus_bottom_offset, log_fn=log_fn)
                time.sleep(0.35)
        if cg_paste_and_send(send_key, paste_delay, log_fn=log_fn):
            return True
        _emit(log_fn, "WARN: CGEvent paste/send path failed, falling back to System Events keystroke")
        paste_script = f'tell application "System Events"\nkey code 9 using command down\ndelay {paste_delay}\n{send_cmd}\nend tell'
        res = subprocess.run(["osascript", "-e", paste_script], capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            _emit(log_fn, f"ERROR: Paste AppleScript failed (rc={res.returncode}): {(res.stderr or '').strip()}")
        return res.returncode == 0
    except Exception as e:
        _emit(log_fn, f"ERROR: AppleScript exception: {e}")
        return False
    finally:
        if restore_cb:
            time.sleep(0.6)
            try:
                set_clipboard(prev_cb)
            except Exception:
                pass
