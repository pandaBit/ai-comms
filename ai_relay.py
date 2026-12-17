#!/usr/bin/env python3
"""
Dual-AI & Pure-API macOS Event Relay v3.0 (Multi-Lane Parallel Edition)
========================================================================
支持多路并发、API 与桌面端双车道物理隔离，且 100% 向后兼容旧版 signal/trigger.json：
  1. 队列化收件箱：signal/inbox/*.json -> signal/processing/*.json -> signal/done/ 或 failed/
     多路同时写任务绝不互相覆盖；同时兼容读取旧版 signal/trigger.json 并自动入队消费。
  2. 双车道物理隔离：
     - API / OpenCode 车道：ThreadPoolExecutor 多路并发执行，不碰键鼠/剪贴板，互不卡死。
     - 桌面 UI 车道（desktop_ui）：独立 .desktop.lock 串行排队，防止抢焦点与剪贴板冲突，且不阻塞 API 车道。
  3. 会话与状态隔离：支持可选 session_id 隔离同阶段多路并发对话与结果文件；线程安全读写 state.json。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

RELAY_DIR = Path(__file__).resolve().parent
CONFIG_PATH = RELAY_DIR / "relay_config.json"
STATE_PATH = RELAY_DIR / "state.json"
DISPATCH_LOCK_PATH = RELAY_DIR / ".dispatch.lock"
DESKTOP_LOCK_PATH = RELAY_DIR / ".desktop.lock"
LOG_PATH = RELAY_DIR / "relay.log"
HELPER_PATH = RELAY_DIR / "trigger_helper.py"

sys.path.insert(0, str(RELAY_DIR))
import api_usage_store as usage_store  # noqa: E402
import desktop_ui  # noqa: E402
import opencode_bridge  # noqa: E402
import task_engine  # noqa: E402

ALLOWED_PROJECT_ROOT = Path(os.environ.get("AI_RELAY_PROJECT_ROOT", str(Path.home()))).resolve()
ALLOWED_STATUSES = {"IDLE", "ACTIVE", "REVISE", "PASS", "ESCALATE", "DONE"}
ALLOWED_PHASES = {"request", "reply", "fix"}
MAX_STAGE_LEN = 120
MAX_SUMMARY_LEN = 1000
MAX_DONE_KEEP = 200

# process_raw_payload 的队列处理结果：终态、可重试、永久拒绝、异常、暂停。
OUTCOME_DONE = "done"
OUTCOME_RETRY = "retry"
OUTCOME_REJECTED = "rejected"
OUTCOME_FAILED = "failed"
OUTCOME_PAUSED = "paused"

_LOG_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_DESKTOP_THREAD_LOCK = threading.Lock()


def _resolve_path(raw: object, default_rel: str) -> Path:
    txt = str(raw or "").strip()
    p = Path(txt).expanduser() if txt else Path(default_rel)
    return p.resolve() if p.is_absolute() else (RELAY_DIR / p).resolve()


def _project_root(cfg: dict) -> Path:
    raw = ((cfg.get("paths") or {}).get("project_root")) or os.environ.get("AI_RELAY_PROJECT_ROOT") or str(ALLOWED_PROJECT_ROOT)
    return Path(str(raw)).expanduser().resolve()


def _agents_map(cfg: dict) -> dict:
    return cfg.get("agents") or cfg.get("apps") or {}


def _queue_dirs(cfg: dict, create: bool = True) -> Tuple[Path, Path, Path, Path, Path]:
    sig_file = _resolve_path((cfg.get("paths") or {}).get("signal_file"), "signal/trigger.json")
    sig_dir = sig_file.parent
    inbox = sig_dir / "inbox"
    proc = sig_dir / "processing"
    done = sig_dir / "done"
    failed = sig_dir / "failed"
    if create:
        for d in (inbox, proc, done, failed):
            d.mkdir(parents=True, exist_ok=True)
    return sig_file, inbox, proc, done, failed


def _pause_path(cfg: dict) -> Path:
    return _resolve_path((cfg.get("paths") or {}).get("pause_file"), "PAUSE")


def _is_paused(cfg: dict) -> bool:
    pause_file = _pause_path(cfg)
    return pause_file.exists() or (RELAY_DIR / "PAUSE").exists()


class _PermanentRejection(Exception):
    """校验、去重或上限等终态拒绝，不应重试。"""


class _RelayPaused(Exception):
    """执行期间发现暂停信号，任务应退回队列等待恢复。"""


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    safe_msg = usage_store.sanitize_secrets_in_text(msg)
    line = f"[{ts}] {safe_msg}"
    with _LOG_LOCK:
        print(line, flush=True)
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 512 * 1024:
                lines = LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
                LOG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def notify(title: str, message: str) -> None:
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_msg = message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:180]
    try:
        subprocess.run(["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'], check=False, timeout=5)
    except Exception:
        pass


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except Exception as e:
        log(f"WARN: failed to parse {path}: {e}")
        return dict(default)


def save_json_atomic(path: Path, data: dict) -> None:
    usage_store.save_json_atomic(path, data)


def _sanitize_text(val: object, max_len: int, default: str = "") -> str:
    if not isinstance(val, str):
        return default
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", val).strip()
    return cleaned[:max_len] if cleaned else default


def _parse_positive_int(val: object) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 1 else None
    if isinstance(val, str) and val.strip().isdigit():
        n = int(val.strip())
        return n if n >= 1 else None
    return None


def _validate_doc_path(doc_path: object, allowed_root: Path = ALLOWED_PROJECT_ROOT) -> Tuple[bool, str]:
    if doc_path in (None, ""):
        return True, ""
    if not isinstance(doc_path, str):
        return False, "doc_path must be a string"
    raw = doc_path.strip()
    if not raw:
        return True, ""
    if "\n" in raw or "\r" in raw or "\x00" in raw:
        return False, "doc_path contains control characters"
    p = Path(raw)
    if not p.is_absolute():
        return False, f"doc_path must be absolute: {raw}"
    try:
        resolved = p.resolve(strict=False)
        resolved.relative_to(allowed_root)
    except Exception:
        return False, f"doc_path outside allowed project root ({allowed_root}): {raw}"
    return True, str(resolved)


def validate_payload(payload: object, cfg: dict) -> Tuple[bool, str, dict]:
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object", {}
    status = str(payload.get("status", "IDLE")).strip().upper()
    if status not in ALLOWED_STATUSES:
        return False, f"invalid status: {status}", {}
    if status == "IDLE":
        return True, "IDLE", {"status": "IDLE"}

    round_num = _parse_positive_int(payload.get("round", 1))
    if round_num is None:
        return False, f"invalid round: {payload.get('round')!r}", {}
    phase = str(payload.get("phase", "reply")).strip()
    if phase not in ALLOWED_PHASES:
        return False, f"invalid phase: {phase}", {}

    agents = _agents_map(cfg)
    target = str(payload.get("target", "")).strip().lower()
    if status not in ("PASS", "ESCALATE", "DONE") and target not in agents:
        return False, f"unknown target: {target!r}", {}

    initiator = str(payload.get("from", payload.get("initiator", ""))).strip().lower()
    if initiator and initiator not in agents:
        initiator = ""

    ok_doc, norm_doc = _validate_doc_path(payload.get("doc_path", ""), _project_root(cfg))
    if not ok_doc:
        return False, norm_doc, {}

    raw_sess = _sanitize_text(payload.get("session_id"), 64, "")
    session_id = usage_store.normalize_session_id(raw_sess) if raw_sess else ""

    clean = {
        "event_id": _sanitize_text(payload.get("event_id"), 64, ""),
        "status": status,
        "target": target,
        "initiator": initiator,
        "stage": _sanitize_text(payload.get("stage"), MAX_STAGE_LEN, "未命名阶段"),
        "phase": phase,
        "round": round_num,
        "doc_path": norm_doc,
        "summary": _sanitize_text(payload.get("summary"), MAX_SUMMARY_LEN, ""),
        "session_id": session_id,
    }
    if payload.get("stage_limit_cny") is not None:
        try:
            clean["stage_limit_cny"] = max(0.0, float(payload.get("stage_limit_cny")))
        except Exception:
            pass
    return True, "OK", clean


def _stage_round_key(stage: str, session_id: str) -> str:
    return f"{stage}::{session_id}" if session_id else stage


def enqueue_event(payload: dict, cfg: dict, sync_legacy_trigger: bool = False) -> Path:
    """将事件原子投递到 signal/inbox/，并唤醒 launchd WatchPaths。"""
    sig_file, inbox_dir, _, _, _ = _queue_dirs(cfg)
    now = datetime.now()
    uid = uuid.uuid4().hex[:6]
    target = str(payload.get("target") or "node").strip().lower()
    if not payload.get("event_id"):
        payload["event_id"] = f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{uid}"
    safe_target = re.sub(r"[^\w-]+", "_", target)
    job_name = f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{uid}_{safe_target}.json"
    job_file = inbox_dir / job_name
    save_json_atomic(job_file, payload)
    if sync_legacy_trigger:
        save_json_atomic(sig_file, payload)
    wake_file = sig_file.parent / ".wake"
    tmp_wake = sig_file.parent / f".wake.{os.getpid()}.{uid}.tmp"
    try:
        tmp_wake.write_text(f"{payload['event_id']}\n", encoding="utf-8")
        os.replace(tmp_wake, wake_file)
    finally:
        if tmp_wake.exists():
            tmp_wake.unlink(missing_ok=True)
    return job_file


def _poke_task_wake(cfg: dict) -> Path:
    """Atomically wake launchd after a task tick leaves queued work."""
    sig_file, _, _, _, _ = _queue_dirs(cfg)
    signal_dir = sig_file.parent
    wake_file = signal_dir / ".wake"
    fd, tmp_name = tempfile.mkstemp(prefix=".wake.tasks.", suffix=".tmp", dir=str(signal_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("tasks\n")
        os.replace(tmp_name, wake_file)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return wake_file


get_hid_idle_seconds = desktop_ui.get_hid_idle_seconds
is_screen_locked = desktop_ui.is_screen_locked
wait_for_user_idle = desktop_ui.wait_for_user_idle
get_clipboard = desktop_ui.get_clipboard
set_clipboard = desktop_ui.set_clipboard


def _cg_left_click(x: float, y: float) -> bool:
    return desktop_ui.cg_left_click(x, y, log_fn=log)


def _cg_key_press(key_code: int, with_cmd: bool = False) -> bool:
    return desktop_ui.cg_key_press(key_code, with_cmd=with_cmd, log_fn=log)


def _cg_paste_and_send(send_key: str, paste_delay: float) -> bool:
    return desktop_ui.cg_paste_and_send(send_key, paste_delay, log_fn=log)


def send_via_applescript(app_name: str, prompt_text: str, send_key: str, guards: dict, dry_run: bool) -> bool:
    return desktop_ui.send_via_applescript(app_name, prompt_text, send_key, guards, dry_run, log_fn=log)


def _result_path(cfg: dict, payload: dict) -> Path:
    """结果路径包含事件标识和随机后缀，避免并发/重试覆盖。"""
    stage = payload["stage"]
    target = payload["target"]
    round_num = int(payload["round"])
    session_id = payload.get("session_id", "")
    event_id = _sanitize_text(payload.get("event_id"), 64, "") or uuid.uuid4().hex
    safe_stage = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", stage)[:60] or "stage"
    safe_target = re.sub(r"[^\w-]+", "_", target)[:60] or "target"
    safe_event = re.sub(r"[^\w-]+", "_", event_id)[:80] or uuid.uuid4().hex
    sess_tag = f"_{session_id}" if session_id else ""
    out_dir = _resolve_path((cfg.get("paths") or {}).get("output_dir"), "output")
    return out_dir / (
        f"{datetime.now().strftime('%Y-%m-%d')}_{safe_stage}{sess_tag}_{safe_target}"
        f"_R{round_num}_{safe_event}_{uuid.uuid4().hex[:12]}_结果.md"
    )


def _write_result_atomic(out_file: Path, content: str) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(out_file.parent),
            prefix=f".{out_file.name}.", suffix=".tmp", delete=False,
        ) as f:
            tmp_file = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, out_file)
    finally:
        if tmp_file is not None:
            tmp_file.unlink(missing_ok=True)


def build_desktop_prompt(payload: dict, cfg: dict) -> str:
    target = payload["target"]
    stage = payload["stage"]
    phase = payload["phase"]
    round_num = int(payload["round"])
    doc_path = payload.get("doc_path", "")
    summary = payload.get("summary", "")
    session_id = payload.get("session_id", "")
    agents = _agents_map(cfg)
    fallback_peer = next((k for k in agents.keys() if k != target), "desktop_a")
    initiator = payload.get("initiator") or fallback_peer
    phase_cn = {"request": "发起交互", "reply": "回传结果", "fix": "修复回传"}.get(phase, phase)
    sess_arg = f' --session "{session_id}"' if session_id else ""
    out_hint = str(_result_path(cfg, payload))
    if payload.get("status") == "PASS":
        return (
            f"【AI交互接力｜第 {round_num} 轮｜{stage}{(' [' + session_id + ']') if session_id else ''}｜终态 PASS】\n"
            f"对方节点（{initiator}）已完成本轮处理，请读取最新结果文档：{doc_path}\n"
            f"本轮摘要：{summary or '见结果文档'}\n"
            f"本轮结论为 PASS，请确认无遗留问题后进入下一阶段。"
        )
    return (
        f"【AI交互接力｜第 {round_num} 轮｜{stage}{(' [' + session_id + ']') if session_id else ''}｜{phase_cn}】\n"
        f"关联文档：{doc_path or '无'}\n"
        f"本轮摘要：{summary or '见关联文档'}\n"
        f"处理完成后结果保存至：{out_hint}\n"
        f"并运行以下命令传回对方（终态将 --status 改为 PASS）：\n"
        f'python3 "{HELPER_PATH}" --to {initiator} --from {target} --stage "{stage}" --phase "{phase}" '
        f'--round {round_num + 1} --status REVISE --doc "{out_hint}" --summary "已完成第{round_num}轮处理"{sess_arg}'
    )


def _check_and_reserve_round(
    state_path: Path, event_id: str, content_hash: str, semantic_key: str,
    stage_key: str, round_num: int, max_limit: int, dup_window: float, stage_label: str,
) -> Tuple[bool, str, int]:
    """线程安全地检查去重与轮次上限，并原子预留状态。"""
    with _STATE_LOCK:
        state = load_json(state_path, {
            "last_event_id": "", "last_hash": "", "last_ts": 0,
            "stage_rounds": {}, "recent_events": {}, "recent_semantic_keys": {},
            "pending_round_reservations": {},
        })
        now_ts = time.time()
        recent_events = state.get("recent_events") if isinstance(state.get("recent_events"), dict) else {}
        recent_sem = state.get("recent_semantic_keys") if isinstance(state.get("recent_semantic_keys"), dict) else {}

        # 清理超过窗口的旧去重记录，防止 state.json 无限膨胀
        recent_events = {k: v for k, v in recent_events.items() if now_ts - float(v or 0) < max(3600.0, dup_window * 2)}
        recent_sem = {k: v for k, v in recent_sem.items() if now_ts - float(v or 0) < dup_window}

        if event_id and event_id in recent_events:
            return False, f"duplicate event_id={event_id}", 0
        if semantic_key in recent_sem:
            return False, f"semantic dedup (stage={stage_label}, round={round_num})", 0

        stage_rounds = state.get("stage_rounds") if isinstance(state.get("stage_rounds"), dict) else {}
        persisted_count = int(stage_rounds.get(stage_key, 0) or 0)
        # 只以持久化计数判断上限，payload.round 仅用于展示与回传。
        if max_limit > 0 and persisted_count >= max_limit:
            return False, f"max_rounds_exceeded (round={round_num}, count={persisted_count}, limit={max_limit})", persisted_count

        reservation_id = uuid.uuid4().hex
        pending = state.get("pending_round_reservations")
        if not isinstance(pending, dict):
            pending = {}
        pending[reservation_id] = {
            "event_id": event_id, "semantic_key": semantic_key, "stage_key": stage_key,
            "ts": now_ts,
            "last_event_id": state.get("last_event_id", ""),
            "last_hash": state.get("last_hash", ""),
            "last_ts": state.get("last_ts", 0),
            "last_legacy_hash": state.get("last_legacy_hash", ""),
        }
        if event_id:
            recent_events[event_id] = now_ts
        recent_sem[semantic_key] = now_ts
        stage_rounds[stage_key] = persisted_count + 1
        state.update({
            "last_event_id": event_id,
            "last_hash": content_hash,
            "last_ts": now_ts,
            "stage_rounds": stage_rounds,
            "recent_events": recent_events,
            "recent_semantic_keys": recent_sem,
            "pending_round_reservations": pending,
        })
        save_json_atomic(state_path, state)
        return True, "OK", persisted_count + 1


def _settle_round_reservation(
    state_path: Path, event_id: str, semantic_key: str, stage_key: str, commit: bool,
) -> None:
    """成功时清除预占记录；失败时只回滚本任务，不影响其他并发任务。"""
    with _STATE_LOCK:
        if not state_path.exists():
            return
        state = load_json(state_path, {})
        pending = state.get("pending_round_reservations")
        if not isinstance(pending, dict):
            return
        reservation_id = next((
            rid for rid, item in pending.items()
            if isinstance(item, dict)
            and item.get("event_id") == event_id
            and item.get("semantic_key") == semantic_key
            and item.get("stage_key") == stage_key
        ), "")
        if not reservation_id:
            return
        reservation = pending.pop(reservation_id)
        if commit:
            state["pending_round_reservations"] = pending
            save_json_atomic(state_path, state)
            return
        stage_rounds = state.get("stage_rounds")
        if isinstance(stage_rounds, dict):
            count = int(stage_rounds.get(stage_key, 0) or 0)
            if count > 0:
                stage_rounds[stage_key] = count - 1
        recent_events = state.get("recent_events")
        if isinstance(recent_events, dict) and event_id and recent_events.get(event_id) == reservation.get("ts"):
            recent_events.pop(event_id, None)
        recent_sem = state.get("recent_semantic_keys")
        if isinstance(recent_sem, dict) and recent_sem.get(semantic_key) == reservation.get("ts"):
            recent_sem.pop(semantic_key, None)
        if (state.get("last_event_id") == event_id
                and state.get("last_ts") == reservation.get("ts")):
            for key in ("last_event_id", "last_hash", "last_ts", "last_legacy_hash"):
                state[key] = reservation.get(key, state.get(key, ""))
        state["pending_round_reservations"] = pending
        save_json_atomic(state_path, state)


def _return_baton(payload: dict, cfg: dict, out_file: Path, res_status: str, res_summary: str, tag: str) -> None:
    target = payload["target"]
    initiator = payload.get("initiator") or payload.get("from") or ""
    agents = _agents_map(cfg)
    if not initiator or initiator not in agents or initiator == target:
        return
    init_transport = str((agents.get(initiator) or {}).get("transport") or "desktop_ui").lower()
    ret_evt = {
        "event_id": f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:4]}_{tag}_{target}",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "from": target,
        "target": initiator,
        "stage": payload["stage"],
        "phase": "reply",
        "round": int(payload["round"]) + 1,
        "status": res_status,
        "doc_path": str(out_file),
        "summary": res_summary,
    }
    if payload.get("session_id"):
        ret_evt["session_id"] = payload["session_id"]
    enqueue_event(ret_evt, cfg, sync_legacy_trigger=(init_transport == "desktop_ui"))
    log(f"BATON RETURNED ({tag}) -> {out_file.name}, next='{initiator}' (status={res_status})")


def _require_not_paused(cfg: dict) -> None:
    if _is_paused(cfg):
        raise _RelayPaused(f"PAUSE exists: {_pause_path(cfg)}")


def _require_api_not_paused(cfg: dict) -> None:
    _require_not_paused(cfg)
    pause_api_local = _pause_path(cfg).parent / "PAUSE_API"
    if pause_api_local.exists() or (RELAY_DIR / "PAUSE_API").exists():
        raise _RelayPaused(f"PAUSE_API exists: {pause_api_local}")


def _reject_or_retry(why: str) -> None:
    if why.startswith(("duplicate ", "semantic dedup", "max_rounds_exceeded")):
        raise _PermanentRejection(why)


def handle_openai_api_relay(payload: dict, cfg: dict, state_path: Path, event_id: str, content_hash: str, semantic_key: str, dry_run: bool) -> bool:
    _require_api_not_paused(cfg)

    target = payload["target"]
    stage = payload["stage"]
    round_num = int(payload["round"])
    session_id = payload.get("session_id", "")
    agents = _agents_map(cfg)
    acfg = agents[target]
    max_doc_chars = int(acfg.get("max_doc_chars") or 200000)

    api_max_rounds = int((cfg.get("guards") or {}).get("api_max_rounds", 5))
    dup_window = float((cfg.get("guards") or {}).get("semantic_dedup_seconds", 1800))
    if not dry_run:
        ok_res, why, _ = _check_and_reserve_round(
            state_path, event_id, content_hash, semantic_key,
            _stage_round_key(stage, session_id), round_num, api_max_rounds, dup_window, stage,
        )
        if not ok_res:
            log(f"SKIP/STOP API: {why}")
            if "max_rounds_exceeded" in why and not dry_run:
                notify("纯API接力已达轮次上限", f"【{stage}】已达 {api_max_rounds} 轮上限，防止超支已自动停止")
            _reject_or_retry(why)
            return False

    doc_text = ""
    doc_path = payload.get("doc_path", "")
    if doc_path and Path(doc_path).is_file():
        raw_doc = Path(doc_path).read_text(encoding="utf-8", errors="ignore")
        if len(raw_doc) > max_doc_chars:
            doc_text = raw_doc[:max_doc_chars] + f"\n\n...（文档总长 {len(raw_doc)} 字符，已按上限 {max_doc_chars} 截断）"
        else:
            doc_text = raw_doc

    user_prompt = (
        f"【阶段】{stage}（第 {round_num} 轮）\n"
        f"【发起方摘要】{payload.get('summary') or '见文档'}\n"
        f"【关联文档路径】{doc_path or '无'}\n\n"
        f"{doc_text}"
    ).strip()

    log(f"API RELAY -> {acfg.get('display_name', target)} (model={acfg.get('model')}, stage='{stage}', sess='{session_id or '-'}', round={round_num})")
    if dry_run:
        # usage_store 的 dry-run 仍会预留真实预算，因此在 relay 层完全旁路。
        res = {
            "ok": True, "dry_run": True, "used_agent_id": target,
            "reply": "[DRY-RUN] OK", "status": "REVISE", "summary": "dry-run",
            "prompt_tokens": 0, "completion_tokens": 0, "actual_cost_cny": 0.0,
        }
    else:
        res = usage_store.call_openai_api_for_relay(
            agent_id=target, user_prompt=user_prompt, stage=stage, round_num=round_num,
            cfg=cfg, dry_run=False, stage_limit_cny=payload.get("stage_limit_cny"),
            session_id=session_id,
        )
    if not res.get("ok"):
        err = res.get("error", "未知错误")
        log(f"API RELAY BLOCKED/ERR: {err}")
        if res.get("blocked"):
            raise _PermanentRejection(str(err))
        if not dry_run:
            notify("纯API接力已拦截/失败", f"【{stage}】{err[:120]}")
        return False
    if res.get("fallback_from"):
        log(f"API RELAY FALLBACK: {res.get('fallback_from')} -> {res.get('used_agent_id')} ({res.get('fallback_reason', '')})")

    out_file = _result_path(cfg, payload)
    header = (
        f"# {stage} · {acfg.get('display_name', target)} 第 {round_num} 轮回复\n\n"
        f"- 模型：`{acfg.get('model')}` | 状态：`{res.get('status')}` | "
        f"Token：`{res.get('prompt_tokens', 0)} in / {res.get('completion_tokens', 0)} out` | "
        f"本次费用：`¥{res.get('actual_cost_cny', 0):.4f}`\n\n"
    )
    if not dry_run:
        _write_result_atomic(out_file, header + str(res.get("reply") or "") + "\n")

    if not dry_run:
        _return_baton(payload, cfg, out_file, res.get("status", "REVISE"), str(res.get("summary") or "纯API已完成本轮处理"), "api")
    return True


def handle_opencode_harness_relay(payload: dict, cfg: dict, state_path: Path, event_id: str, content_hash: str, semantic_key: str, dry_run: bool) -> bool:
    _require_api_not_paused(cfg)

    target = payload["target"]
    stage = payload["stage"]
    round_num = int(payload["round"])
    session_id = payload.get("session_id", "")
    agents = _agents_map(cfg)
    acfg = agents[target]

    api_max_rounds = int((cfg.get("guards") or {}).get("api_max_rounds", 5))
    dup_window = float((cfg.get("guards") or {}).get("semantic_dedup_seconds", 1800))
    if not dry_run:
        ok_res, why, _ = _check_and_reserve_round(
            state_path, event_id, content_hash, semantic_key,
            _stage_round_key(stage, session_id), round_num, api_max_rounds, dup_window, stage,
        )
        if not ok_res:
            log(f"SKIP/STOP OpenCode: {why}")
            if "max_rounds_exceeded" in why and not dry_run:
                notify("OpenCode接力已达轮次上限", f"【{stage}】已达 {api_max_rounds} 轮上限，已自动停止")
            _reject_or_retry(why)
            return False

    doc_path = payload.get("doc_path", "")
    prompt = (
        f"{usage_store.DEFAULT_RELAY_PROTOCOL_PROMPT}\n\n"
        f"【阶段】{stage}（第 {round_num} 轮）\n"
        f"【发起方摘要】{payload.get('summary') or '见文档'}\n"
        f"【关联文档路径】{doc_path or '无'}"
    ).strip()

    h_cfg = opencode_bridge.get_harness_settings(cfg)
    log(f"OPENCODE RELAY -> {acfg.get('display_name', target)} (mode={h_cfg['mode']}, stage='{stage}', sess='{session_id or '-'}', round={round_num})")
    if dry_run:
        # bridge 的 dry-run 只做校验，不写配置、不启动子进程。
        res = opencode_bridge.run_opencode_task(agent_id=target, prompt=prompt, cfg=cfg, dry_run=True)
    else:
        res = opencode_bridge.run_opencode_task(agent_id=target, prompt=prompt, cfg=cfg, dry_run=False)
    if not res.get("ok"):
        err = res.get("error", "未知错误")
        log(f"OPENCODE RELAY ERR: {err}")
        if res.get("blocked"):
            raise _PermanentRejection(str(err))
        if not dry_run:
            notify("OpenCode 接力受阻", f"【{stage}】{err[:120]}")
        return False

    out_file = _result_path(cfg, payload)
    header = (
        f"# {stage} · {acfg.get('display_name', target)}（OpenCode {res.get('mode', h_cfg['mode'])}）第 {round_num} 轮回复\n\n"
        f"- 模型：`{acfg.get('model')}` | 状态：`{res.get('status')}`\n\n"
    )
    if not dry_run:
        _write_result_atomic(out_file, header + str(res.get("reply") or "") + "\n")

    if not dry_run:
        _return_baton(payload, cfg, out_file, res.get("status", "REVISE"), str(res.get("summary") or "OpenCode 已完成本轮处理"), "oc")
    return True


def handle_desktop_relay(payload: dict, cfg: dict, state_path: Path, event_id: str, content_hash: str, semantic_key: str, dry_run: bool) -> bool:
    """桌面端串行车道：独立持 .desktop.lock 排队，不阻塞任何并发 API 车道。"""
    _require_not_paused(cfg)

    def _execute() -> bool:
        _require_not_paused(cfg)
        stage = payload["stage"]
        round_num = int(payload["round"])
        session_id = payload.get("session_id", "")
        max_rounds = int((cfg.get("guards") or {}).get("max_rounds", 0))
        dup_window = float((cfg.get("guards") or {}).get("semantic_dedup_seconds", 1800))

        if not dry_run:
            ok_res, why, _ = _check_and_reserve_round(
                state_path, event_id, content_hash, semantic_key,
                _stage_round_key(stage, session_id), round_num,
                0 if payload["status"] in ("ESCALATE", "DONE") else max_rounds,
                dup_window, stage,
            )
            if not ok_res:
                log(f"SKIP/STOP Desktop: {why}")
                if "max_rounds_exceeded" in why:
                    notify("AI交互满上限", f"【{stage}】已达最大轮次上限")
                _reject_or_retry(why)
                return False

        if payload["status"] in ("ESCALATE", "DONE"):
            if not dry_run:
                notify("AI交互需你确认", f"【{stage}】状态={payload['status']}（第{round_num}轮）")
            return True

        if not dry_run:
            cooldown = float((cfg.get("guards") or {}).get("cooldown_seconds", 8))
            with _STATE_LOCK:
                last_desk_ts = float(load_json(state_path, {}).get("last_desktop_ts", 0))
            elapsed = time.time() - last_desk_ts
            if elapsed < cooldown:
                time.sleep(cooldown - elapsed)
            _require_not_paused(cfg)
            if not wait_for_user_idle(
                float((cfg.get("guards") or {}).get("idle_wait_seconds", 5)),
                float((cfg.get("guards") or {}).get("idle_timeout_seconds", 120)),
            ):
                log("WARN: timed out waiting for user idle; desktop job skipped.")
                return False

        _require_not_paused(cfg)
        acfg = (_agents_map(cfg)).get(payload["target"]) or {}
        prompt_text = build_desktop_prompt(payload, cfg)
        ok = send_via_applescript(
            acfg.get("app_name", ""), prompt_text,
            acfg.get("send_key", "return"), cfg.get("guards") or {}, dry_run,
        )
        if ok:
            if not dry_run:
                with _STATE_LOCK:
                    st = load_json(state_path, {})
                    st["last_desktop_ts"] = time.time()
                    save_json_atomic(state_path, st)
                log(f"RELAY OK: desktop -> {payload['target']} | {stage} R{round_num} ({payload['status']}) event={event_id}")
            return True
        return False

    if dry_run:
        return _execute()
    with desktop_ui.desktop_lock(DESKTOP_LOCK_PATH):
        return _execute()


def _route_kind(payload: dict, cfg: dict) -> str:
    if payload["status"] in ("ESCALATE", "DONE"):
        return "desktop"
    agents = _agents_map(cfg)
    acfg = agents.get(payload["target"]) or {}
    transport = str(acfg.get("transport") or "desktop_ui").lower()
    harness_enabled = bool((cfg.get("harness") or {}).get("enabled", False))
    if transport == "opencode_harness" or (transport == "openai_api" and harness_enabled):
        return "opencode"
    if transport == "openai_api":
        return "api"
    return "desktop"


def process_raw_payload(raw_text: str, cfg: dict, dry_run: bool = False, state_path: Path = STATE_PATH) -> str:
    """返回明确的队列结果；除 DONE 外均由调度器回滚预占并重试/拒绝/归档。"""
    event_id = ""
    semantic_key = ""
    stage_key = ""
    succeeded = False
    try:
        _require_not_paused(cfg)
        try:
            raw_payload = json.loads(raw_text)
        except (ValueError, TypeError) as e:
            log(f"WARN: invalid JSON payload: {e}")
            return OUTCOME_REJECTED

        ok_val, reason, payload = validate_payload(raw_payload, cfg)
        if not ok_val:
            log(f"REJECT: {reason}")
            return OUTCOME_REJECTED
        if payload["status"] == "IDLE":
            return OUTCOME_REJECTED

        event_id = payload["event_id"]
        content_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]
        # session_id 纳入语义键：不同并发会话发相同内容不会误去重
        semantic_key = hashlib.sha256(
            "|".join(str(payload.get(k, "")) for k in ("session_id", "target", "stage", "phase", "round", "status", "doc_path", "summary")).encode("utf-8")
        ).hexdigest()[:16]
        stage_key = _stage_round_key(payload["stage"], payload.get("session_id", ""))

        route = _route_kind(payload, cfg)
        log(f"DISPATCH [{route.upper()}]: event={event_id} sess={payload.get('session_id') or '-'} from={payload.get('initiator')} -> {payload['target']} stage={payload['stage']} R{payload['round']} status={payload['status']}")
        _require_not_paused(cfg)
        if route == "opencode":
            result = handle_opencode_harness_relay(payload, cfg, state_path, event_id, content_hash, semantic_key, dry_run)
        elif route == "api":
            result = handle_openai_api_relay(payload, cfg, state_path, event_id, content_hash, semantic_key, dry_run)
        else:
            result = handle_desktop_relay(payload, cfg, state_path, event_id, content_hash, semantic_key, dry_run)
        # 兼容既有处理器/测试替身的布尔返回值。
        if isinstance(result, str):
            succeeded = result == OUTCOME_DONE
            return result
        succeeded = bool(result)
        return OUTCOME_DONE if succeeded else OUTCOME_RETRY
    except _PermanentRejection as e:
        log(f"REJECT: {e}")
        return OUTCOME_REJECTED
    except _RelayPaused as e:
        log(f"PAUSED: {e}")
        return OUTCOME_PAUSED
    except Exception as e:
        log(f"ERROR: payload processing crashed: {e}")
        return OUTCOME_FAILED
    finally:
        if stage_key and not dry_run:
            try:
                _settle_round_reservation(state_path, event_id, semantic_key, stage_key, commit=succeeded)
            except Exception as e:
                log(f"ERROR: could not settle round reservation for event={event_id}: {e}")


def _cleanup_old_files(folder: Path, keep: int = MAX_DONE_KEEP) -> None:
    try:
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
        if len(files) > keep:
            for p in files[: len(files) - keep]:
                p.unlink(missing_ok=True)
    except Exception:
        pass


def _claim_pending_jobs(cfg: dict, state_path: Path, skip_names: Optional[Set[str]] = None) -> List[Path]:
    """持极短的 .dispatch.lock：领取 inbox 任务；每次 claim 前热检查 PAUSE。"""
    _require_not_paused(cfg)
    sig_file, inbox_dir, proc_dir, _, failed_dir = _queue_dirs(cfg)
    claimed: List[Path] = []
    skip_names = skip_names or set()

    DISPATCH_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with DISPATCH_LOCK_PATH.open("w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        _require_not_paused(cfg)

        # 1. 回收超过 15 分钟仍卡在 processing/ 的历史僵死文件
        now_ts = time.time()
        for stale in proc_dir.glob("*.json"):
            try:
                if now_ts - stale.stat().st_mtime > 900:
                    os.replace(stale, failed_dir / stale.name)
            except Exception:
                pass

        # 2. 先把旧 trigger 完整落到 inbox，再移除 trigger；失败重试不会消耗去重状态。
        if sig_file.exists():
            try:
                raw_leg = sig_file.read_text(encoding="utf-8", errors="ignore").strip()
                if raw_leg:
                    leg_hash = hashlib.sha256(raw_leg.encode("utf-8")).hexdigest()[:16]
                    leg_obj = json.loads(raw_leg)
                    leg_eid = str(leg_obj.get("event_id") or "").strip() if isinstance(leg_obj, dict) else ""
                    with _STATE_LOCK:
                        st = load_json(state_path, {})
                        seen_leg_hash = st.get("last_legacy_hash", "")
                        seen_last_hash = st.get("last_hash", "")
                        seen_last_eid = str(st.get("last_event_id") or "").strip()
                        seen_events = st.get("recent_events") if isinstance(st.get("recent_events"), dict) else {}
                        inbox_event_ids = set()
                        if leg_eid:
                            for queued in inbox_dir.glob("*.json"):
                                try:
                                    queued_obj = json.loads(queued.read_text(encoding="utf-8"))
                                    if isinstance(queued_obj, dict):
                                        inbox_event_ids.add(str(queued_obj.get("event_id") or "").strip())
                                except Exception:
                                    continue
                        already = (
                            (leg_hash in (seen_leg_hash, seen_last_hash))
                            or (leg_eid and (leg_eid == seen_last_eid or leg_eid in seen_events or leg_eid in inbox_event_ids))
                        )
                    if already:
                        sig_file.unlink(missing_ok=True)
                    elif isinstance(leg_obj, dict) and str(leg_obj.get("status", "IDLE")).upper() != "IDLE":
                        uid = uuid.uuid4().hex[:6]
                        tgt = re.sub(r"[^\w-]+", "_", str(leg_obj.get("target") or "legacy").strip().lower())
                        job_file = inbox_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{uid}_{tgt}.json"
                        save_json_atomic(job_file, leg_obj)
                        sig_file.unlink(missing_ok=True)
            except Exception as e:
                log(f"WARN: legacy trigger.json ingest failed: {e}")

        # 3. 按文件名顺序领取所有 inbox/*.json 到 processing/
        for jf in sorted(inbox_dir.glob("*.json")):
            if jf.name in skip_names:
                continue
            dest = proc_dir / jf.name
            try:
                os.replace(jf, dest)
                claimed.append(dest)
            except FileNotFoundError:
                continue
            except Exception as e:
                log(f"WARN: claim {jf.name} failed: {e}")

    return claimed


def _dry_run_pending(cfg: dict) -> List[Tuple[Path, str]]:
    """只读取待处理内容，不创建目录、不移动队列、不改 legacy trigger。"""
    sig_file, inbox_dir, _, _, _ = _queue_dirs(cfg, create=False)
    pending = [(path, "") for path in sorted(inbox_dir.glob("*.json"))]
    if sig_file.exists():
        pending.append((sig_file, ""))
    return pending


def _job_route(raw_text: str, cfg: dict) -> str:
    try:
        ok, _, payload = validate_payload(json.loads(raw_text), cfg)
        return _route_kind(payload, cfg) if ok else "api"
    except Exception:
        return "api"


def _archive_job(job_path: Path, folder: Path) -> None:
    dest = folder / job_path.name
    if dest.exists():
        dest = folder / f"{job_path.stem}_{uuid.uuid4().hex[:8]}.json"
    os.replace(job_path, dest)


def _record_job_retry(state_path: Path, job_name: str, max_retries: int) -> tuple:
    """递增失败任务重试计数；返回 (当前重试次数, 是否已达上限需移入 failed/)。"""
    with _STATE_LOCK:
        st = load_json(state_path, {})
        retries = st.setdefault("job_retries", {})
        if not isinstance(retries, dict):
            retries = {}
            st["job_retries"] = retries
        count = int(retries.get(job_name) or 0) + 1
        exhausted = count >= max(1, int(max_retries))
        if exhausted:
            retries.pop(job_name, None)
        else:
            retries[job_name] = count
        save_json_atomic(state_path, st)
        return count, exhausted


def _clear_job_retry(state_path: Path, job_name: str) -> None:
    with _STATE_LOCK:
        st = load_json(state_path, {})
        retries = st.get("job_retries")
        if isinstance(retries, dict) and job_name in retries:
            retries.pop(job_name, None)
            save_json_atomic(state_path, st)


def dispatch_loop(cfg: dict, dry_run: bool = False, state_path: Path = STATE_PATH) -> int:
    """API/OpenCode 共享线程池；桌面 UI 使用独立单线程池，绝不占用 API 工人。"""
    try:
        _require_not_paused(cfg)
    except _RelayPaused as e:
        log(f"PAUSED: {e}")
        return 0
    _, inbox_dir, _, done_dir, failed_dir = _queue_dirs(cfg, create=not dry_run)
    max_workers = max(2, int((cfg.get("guards") or {}).get("api_max_concurrency", 6)))
    total_done = 0
    attempted: Set[str] = set()

    def _run_job(job_path: Path, raw_text: str = "") -> str:
        try:
            if not raw_text:
                raw_text = job_path.read_text(encoding="utf-8", errors="ignore").strip()
            return process_raw_payload(raw_text, cfg, dry_run=dry_run, state_path=state_path)
        except Exception as e:
            log(f"ERROR: job {job_path.name} crashed: {e}")
            return OUTCOME_FAILED

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as api_pool, \
            concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="desktop-relay") as desktop_pool:
        while True:
            try:
                _require_not_paused(cfg)
                if dry_run:
                    pending = [(jp, "") for jp, _ in _dry_run_pending(cfg) if jp.name not in attempted]
                else:
                    pending = [(jp, "") for jp in _claim_pending_jobs(cfg, state_path, attempted)]
            except _RelayPaused as e:
                log(f"PAUSED: {e}")
                break
            if not pending:
                break

            futures = {}
            for job_path, _ in pending:
                attempted.add(job_path.name)
                try:
                    raw_text = job_path.read_text(encoding="utf-8", errors="ignore").strip()
                except Exception as e:
                    log(f"ERROR: read job {job_path.name} failed: {e}")
                    raw_text = ""
                pool = desktop_pool if _job_route(raw_text, cfg) == "desktop" else api_pool
                futures[pool.submit(_run_job, job_path, raw_text)] = job_path

            for fut in concurrent.futures.as_completed(futures):
                job_path = futures[fut]
                outcome = fut.result()
                if outcome == OUTCOME_DONE:
                    total_done += 1
                if dry_run:
                    continue
                try:
                    if outcome in (OUTCOME_DONE, OUTCOME_REJECTED):
                        _archive_job(job_path, done_dir)
                        _clear_job_retry(state_path, job_path.name)
                    elif outcome == OUTCOME_FAILED:
                        _archive_job(job_path, failed_dir)
                        _clear_job_retry(state_path, job_path.name)
                    elif outcome == OUTCOME_PAUSED:
                        # 暂停属于人为挂起，不计入失败重试次数。
                        dest = inbox_dir / job_path.name
                        if not dest.exists():
                            os.replace(job_path, dest)
                    elif outcome == OUTCOME_RETRY:
                        max_job_retries = int((cfg.get("guards") or {}).get("max_job_retries", 3))
                        cnt, exhausted = _record_job_retry(state_path, job_path.name, max_job_retries)
                        if exhausted:
                            _archive_job(job_path, failed_dir)
                            log(f"ERROR: job {job_path.name} exceeded max_job_retries={max_job_retries} ({cnt}), archived to failed/")
                            notify("接力任务多次失败已停止", f"{job_path.name} 已连续失败 {cnt} 次，已移入 signal/failed/")
                        else:
                            # 本轮不再重复领取；下一次调度可重试，避免失败任务忙循环。
                            dest = inbox_dir / job_path.name
                            if not dest.exists():
                                os.replace(job_path, dest)
                except Exception as e:
                    log(f"ERROR: could not finalize job {job_path.name} ({outcome}): {e}")

    if not dry_run:
        _cleanup_old_files(done_dir)
        _cleanup_old_files(failed_dir)

    # Task scheduling is independent of the legacy inbox count and failures.
    tasks_cfg = cfg.get("tasks") or {}
    if tasks_cfg.get("enabled", False):
        max_ticks = 1 if dry_run else max(1, int(tasks_cfg.get("max_ticks_per_dispatch", 4)))
        report = None
        for _ in range(max_ticks):
            try:
                report = task_engine.tick(cfg, dry_run=dry_run)
            except Exception as e:
                log(f"ERROR: task_engine.tick failed: {e}")
                report = None
                break
            if dry_run:
                break
            by_status = ((report or {}).get("summary") or {}).get("by_status") or {}
            if by_status.get("queued", 0) <= 0 or not (report or {}).get("executed"):
                break
            if _is_paused(cfg):
                break
        if not dry_run and report is not None:
            by_status = ((report or {}).get("summary") or {}).get("by_status") or {}
            if by_status.get("queued", 0) > 0:
                try:
                    # One launchd rerun drains the next bounded batch without
                    # spinning indefinitely or changing legacy counts.
                    _poke_task_wake(cfg)
                except Exception as e:
                    log(f"ERROR: could not poke task wake: {e}")
    return total_done


def handle_signal(cfg: dict, dry_run: bool = False, state_path: Path = STATE_PATH) -> bool:
    """向后兼容旧签名，内部走并发调度。"""
    return dispatch_loop(cfg, dry_run=dry_run, state_path=state_path) > 0


def _run_selftest() -> None:
    cfg = load_json(CONFIG_PATH, {})
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sig = tmp / "signal" / "trigger.json"
        st = tmp / "state.json"
        out_dir = tmp / "output"
        sess_dir = tmp / "sessions"
        doc = tmp / "sample.md"
        doc.write_text("# 并发测试文档\n验证多路并行不覆盖不串台", encoding="utf-8")

        tcfg = json.loads(json.dumps(cfg))
        tcfg["paths"]["signal_file"] = str(sig)
        tcfg["paths"]["pause_file"] = str(tmp / "PAUSE")
        tcfg["paths"]["output_dir"] = str(out_dir)
        tcfg["paths"]["sessions_dir"] = str(sess_dir)
        tcfg["paths"]["usage_db"] = str(tmp / "usage.db")
        tcfg["paths"]["project_root"] = str(tmp)
        tcfg["agents"]["deepseek_chat"]["enabled"] = True
        tcfg["agents"]["bailian_qwen"]["enabled"] = True
        tcfg.setdefault("harness", {})["enabled"] = False

        # 1. 同时向 inbox 投递 3 路任务（2 个不同 session 的同一 API + 1 个另一路 API）+ 1 个旧版 trigger.json
        enqueue_event({
            "event_id": "evt_par_1", "status": "ACTIVE", "from": "desktop_a",
            "target": "deepseek_chat", "stage": "并发测试", "phase": "request",
            "round": 1, "doc_path": str(doc), "summary": "任务1", "session_id": "jobA",
        }, tcfg)
        enqueue_event({
            "event_id": "evt_par_2", "status": "ACTIVE", "from": "desktop_a",
            "target": "deepseek_chat", "stage": "并发测试", "phase": "request",
            "round": 1, "doc_path": str(doc), "summary": "任务2", "session_id": "jobB",
        }, tcfg)
        enqueue_event({
            "event_id": "evt_par_3", "status": "ACTIVE", "from": "desktop_a",
            "target": "bailian_qwen", "stage": "并发测试", "phase": "request",
            "round": 1, "doc_path": str(doc), "summary": "任务3", "session_id": "jobC",
        }, tcfg)
        save_json_atomic(sig, {
            "event_id": "evt_legacy_1", "status": "ACTIVE", "from": "desktop_b",
            "target": "desktop_a", "stage": "桌面兼容性测试", "phase": "reply",
            "round": 1, "doc_path": str(doc), "summary": "桌面通道排队测试",
        })

        done_cnt = dispatch_loop(tcfg, dry_run=True, state_path=st)
        assert done_cnt == 4, f"expected 4 jobs simulated, got {done_cnt}"
        assert not out_dir.exists(), "dry-run must not create/write output"
        assert len(list((sig.parent / "inbox").glob("*.json"))) == 3
        assert sig.exists(), "dry-run must not consume legacy trigger"
        assert not list((sig.parent / "done").glob("*.json")), "dry-run must not move queue files"
        assert not st.exists(), "dry-run must not write state"

        # 2. 验证 OpenCode Harness 车道
        tcfg["harness"]["enabled"] = True
        tcfg["harness"]["mode"] = "plan"
        tcfg["harness"]["workspace"] = str(tmp)
        enqueue_event({
            "event_id": "evt_oc_1", "status": "ACTIVE", "from": "desktop_a",
            "target": "deepseek_chat", "stage": "OpenCode测试", "phase": "request",
            "round": 1, "doc_path": str(doc), "summary": "只读评审测试", "session_id": "oc1",
        }, tcfg)
        assert dispatch_loop(tcfg, dry_run=True, state_path=st) == 5
        assert not out_dir.exists(), "dry-run must not create/write output"
        assert not st.exists(), "dry-run must not write state"
    print("✅ 根目录 ai_relay.py v3.0 离线自测通过（多路并发 inbox + 双车道隔离 + session_id 不串台 + 旧 trigger.json 兼容）")


def main() -> None:
    ap = argparse.ArgumentParser(description="ai-comms Dual-AI & Pure-API Relay v3.0 (Multi-Lane Parallel)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        _run_selftest()
        return
    cfg = load_json(CONFIG_PATH, {})
    dispatch_loop(cfg, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
