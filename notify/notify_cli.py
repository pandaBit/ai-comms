#!/usr/bin/env python3
"""notify-hub 客户端：给任意 AI / 命令行 / 脚本用的一行式入口。

    notify push --source gemini --title "标题" --body "正文" [--severity warn] [--dedup-key k]
    notify health
    notify list [--source gemini] [--limit 10]
    notify ack --id 12
    notify todo --id gh701 --source gemini --title "..." --detail "..." --action "..." [--due 2026-12-12T09:00:00]
    notify todo-list [--status pending] [--source gemini]
    notify todo-done --id gh701
    notify replies [--source gemini] [--unread] [--strict] [--since-id 0] [--limit 10]
    notify reply --text "同意执行" [--source gemini] [--msg-id 12] [--todo-id gh701] [--done]
    notify reply-ack --id 5 --by gemini
    notify reply-ack --all --source gemini --by gemini
    notify drain

服务没起时 push 自动落到 data/spool.jsonl，服务恢复后 15 秒内自动补发。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_URL = "http://127.0.0.1:8721"
SPOOL = BASE_DIR / "data" / "spool.jsonl"


def call(url: str, path: str, payload: Optional[Dict[str, Any]] = None,
         token: str = "", timeout: float = 10.0) -> Dict[str, Any]:
    full = url.rstrip("/") + path
    data = None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["X-Notify-Token"] = token
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        full, data=data, headers=headers,
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def spool(payload: Dict[str, Any]) -> None:
    SPOOL.parent.mkdir(parents=True, exist_ok=True)
    with SPOOL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(prog="notify")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--token", default="", help="访问远端 notify-hub 时必填；本机 127.0.0.1 可留空")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("push")
    p.add_argument("--source", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--severity", default="info", choices=["info", "warn", "urgent"])
    p.add_argument("--dedup-key", default="")
    p.add_argument("--kind", default="alert")
    p.add_argument("--no-spool", action="store_true")

    sub.add_parser("health")

    l = sub.add_parser("list")
    l.add_argument("--limit", type=int, default=10)
    l.add_argument("--source", default="")

    a = sub.add_parser("ack")
    a.add_argument("--id", type=int, required=True)

    t = sub.add_parser("todo")
    t.add_argument("--id", required=True)
    t.add_argument("--title", required=True)
    t.add_argument("--source", default="system")
    t.add_argument("--detail", default="")
    t.add_argument("--action", default="")
    t.add_argument("--severity", default="warn", choices=["info", "warn", "urgent"])
    t.add_argument("--due", default="")
    t.add_argument("--park", action="store_true", help="登记为搁置，不推送")

    tl = sub.add_parser("todo-list")
    tl.add_argument("--status", default="")
    tl.add_argument("--source", default="")

    d = sub.add_parser("todo-done")
    d.add_argument("--id", required=True)

    r = sub.add_parser("replies")
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--since-id", type=int, default=0)
    r.add_argument("--source", default="")
    r.add_argument("--unread", action="store_true")
    r.add_argument("--strict", action="store_true")

    rp = sub.add_parser("reply")
    rp.add_argument("--text", required=True)
    rp.add_argument("--source", default="")
    rp.add_argument("--msg-id", type=int, default=None)
    rp.add_argument("--todo-id", default="")
    rp.add_argument("--done", action="store_true")

    ra = sub.add_parser("reply-ack")
    ra.add_argument("--id", type=int, default=None)
    ra.add_argument("--all", action="store_true")
    ra.add_argument("--source", default="")
    ra.add_argument("--by", default="ai")

    sub.add_parser("drain")

    args = ap.parse_args()

    try:
        if args.cmd == "push":
            payload: Dict[str, Any] = {
                "source": args.source, "title": args.title, "body": args.body,
                "severity": args.severity, "kind": args.kind,
            }
            if args.dedup_key:
                payload["dedup_key"] = args.dedup_key
            print(json.dumps(call(args.url, "/push", payload, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "health":
            print(json.dumps(call(args.url, "/health", token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "list":
            params = {"limit": str(args.limit)}
            if args.source:
                params["source"] = args.source
            print(json.dumps(call(args.url, "/messages?" + urllib.parse.urlencode(params), token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "ack":
            print(json.dumps(call(args.url, "/ack", {"id": args.id}, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "todo":
            payload = {
                "id": args.id, "title": args.title, "source": args.source,
                "detail": args.detail, "action": args.action,
                "severity": args.severity, "due_at": args.due,
            }
            if args.park:
                payload["status"] = "parked"
            print(json.dumps(call(args.url, "/todo", payload, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "todo-list":
            params = {}
            if args.status:
                params["status"] = args.status
            if args.source:
                params["source"] = args.source
            q = ("?" + urllib.parse.urlencode(params)) if params else ""
            print(json.dumps(call(args.url, "/todo" + q, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "todo-done":
            print(json.dumps(call(args.url, "/todo/done", {"id": args.id}, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "replies":
            params = {"limit": str(args.limit)}
            if args.since_id:
                params["since_id"] = str(args.since_id)
            if args.source:
                params["source"] = args.source
            if args.unread:
                params["unread"] = "1"
            if args.strict:
                params["strict"] = "1"
            print(json.dumps(call(args.url, "/replies?" + urllib.parse.urlencode(params), token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "reply":
            payload = {
                "text": args.text,
                "channel": "cli",
                "target_source": args.source,
                "reply_to_msg_id": args.msg_id,
                "reply_to_todo_id": args.todo_id,
                "mark_done": args.done,
            }
            print(json.dumps(call(args.url, "/replies", payload, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "reply-ack":
            payload = {"by": args.by}
            if args.id is not None:
                payload["id"] = args.id
            if args.all:
                payload["all"] = True
            if args.source:
                payload["source"] = args.source
            print(json.dumps(call(args.url, "/replies/ack", payload, token=args.token), ensure_ascii=False, indent=2))
        elif args.cmd == "drain":
            print(json.dumps(call(args.url, "/drain", {}, token=args.token), ensure_ascii=False, indent=2))
        return 0
    except urllib.error.HTTPError as e:
        # HTTPError 是 URLError 的子类，但代表服务已响应（如 403/500），不能误判为未运行。
        detail = e.read().decode("utf-8", errors="ignore")[:500]
        print(f"notify-hub 返回 HTTP {e.code}：{detail or e.reason}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        if args.cmd == "push" and not getattr(args, "no_spool", False):
            spool({
                "source": args.source, "title": args.title, "body": args.body,
                "severity": args.severity, "kind": args.kind,
                "dedup_key": args.dedup_key or None,
            })
            print(f"服务未运行（{e}），已暂存到 {SPOOL}，服务恢复后将自动补发。")
            return 0
        print(f"无法连接 notify-hub：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
