#!/usr/bin/env python3
"""根目录通用接力触发器 v3.0：投递独立任务信封至 signal/inbox/，支持多路并发且兼容旧 trigger.json。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

RELAY_DIR = Path(__file__).resolve().parent
CONFIG_PATH = RELAY_DIR / "relay_config.json"


def _resolve_path(raw: object, default_rel: str) -> Path:
    txt = str(raw or "").strip()
    p = Path(txt).expanduser() if txt else Path(default_rel)
    return p.resolve() if p.is_absolute() else (RELAY_DIR / p).resolve()


def _positive_round(value: str) -> int:
    try:
        number = int(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError("round 必须是正整数") from e
    if number < 1:
        raise argparse.ArgumentTypeError("round 必须是正整数")
    return number


def main() -> None:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    agents_map = cfg.get("agents") or cfg.get("apps") or {}
    agents = list(agents_map.keys())
    default_from = agents[0] if agents else "desktop_a"
    ap = argparse.ArgumentParser(description="向桌面节点或纯 API 节点发送接力信号（支持多路并发队列）")
    ap.add_argument("--to", required=True, choices=agents, help="目标节点标识")
    ap.add_argument("--from", dest="initiator", default=default_from, choices=agents, help="发起方节点标识（纯 API 回复后自动传回给谁）")
    ap.add_argument("--stage", required=True, help="当前阶段名")
    ap.add_argument("--phase", default="request", choices=["request", "reply", "fix"])
    ap.add_argument("--round", type=_positive_round, default=1)
    ap.add_argument("--status", default="ACTIVE", choices=["ACTIVE", "REVISE", "PASS", "ESCALATE", "DONE"])
    ap.add_argument("--doc", default="", help="关联文档绝对路径")
    ap.add_argument("--summary", default="", help="本轮摘要")
    ap.add_argument("--session", default="", help="可选并发会话/任务编号（用于隔离同阶段多路并发对话与结果文件）")
    ap.add_argument("--legacy-trigger", action="store_true", help="同时覆盖写入旧版 signal/trigger.json（默认仅投递 inbox 队列避免覆盖并发任务）")
    args = ap.parse_args()

    sig_path = _resolve_path((cfg.get("paths") or {}).get("signal_file"), "signal/trigger.json")
    sig_dir = sig_path.parent
    inbox_dir = sig_dir / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    doc_val = args.doc
    if doc_val:
        dp = Path(doc_val).expanduser()
        if not dp.is_absolute():
            dp = RELAY_DIR / dp
        doc_val = str(dp.resolve())

    now = datetime.now()
    uid = uuid.uuid4().hex[:6]
    event_id = f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{uid}"
    raw_sess = str(args.session or "").strip()
    if raw_sess:
        cleaned_sess = re.sub(r"[^\w-]+", "_", raw_sess)
        if len(cleaned_sess) <= 32 and cleaned_sess == raw_sess:
            session_id = cleaned_sess
        else:
            sh = hashlib.sha256(raw_sess.encode("utf-8")).hexdigest()[:6]
            session_id = f"{(cleaned_sess[:25].rstrip('_') or 'sess')}_{sh}"
    else:
        session_id = ""
    payload = {
        "event_id": event_id,
        "timestamp": now.isoformat(timespec="seconds"),
        "from": args.initiator,
        "target": args.to,
        "stage": args.stage,
        "phase": args.phase,
        "round": args.round,
        "status": args.status,
        "doc_path": doc_val,
        "summary": args.summary,
    }
    if session_id:
        payload["session_id"] = session_id

    # 1. 原子写入独立任务文件到 signal/inbox/（多路并发互不覆盖）
    safe_target = re.sub(r"[^\w-]+", "_", str(args.to))
    job_name = f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{uid}_{safe_target}.json"
    job_file = inbox_dir / job_name
    tmp_job = inbox_dir / f".{job_name}.{os.getpid()}.tmp"
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp_job.write_text(raw_json, encoding="utf-8")
        os.replace(tmp_job, job_file)
    finally:
        if tmp_job.exists():
            tmp_job.unlink(missing_ok=True)

    # 2. 兼容模式：如显式指定 --legacy-trigger 则同步写入旧版 trigger.json；同时原子更新 .wake 唤醒 launchd WatchPaths
    if args.legacy_trigger:
        tmp_sig = sig_path.with_name(f"{sig_path.name}.{os.getpid()}.tmp")
        try:
            tmp_sig.write_text(raw_json, encoding="utf-8")
            os.replace(tmp_sig, sig_path)
        finally:
            if tmp_sig.exists():
                tmp_sig.unlink(missing_ok=True)

    wake_file = sig_dir / ".wake"
    tmp_wake = sig_dir / f".wake.{os.getpid()}.{uid}.tmp"
    try:
        tmp_wake.write_text(f"{event_id}\n", encoding="utf-8")
        os.replace(tmp_wake, wake_file)
    finally:
        if tmp_wake.exists():
            tmp_wake.unlink(missing_ok=True)

    sess_hint = f" [session={session_id}]" if session_id else ""
    print(f"✅ 已入队接力：{args.initiator} -> {args.to} | {args.stage} R{args.round} ({args.status}){sess_hint} -> inbox/{job_name}")


if __name__ == "__main__":
    main()
