#!/usr/bin/env python3
"""Standard-library CLI for the local ai-comms task API (Python 3.9+)."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Sequence

DEFAULT_URL = "http://127.0.0.1:8722"


def _add_task_fields(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--title")
    parser.add_argument("--description", default="")
    parser.add_argument("--role", default="")
    parser.add_argument("--assignee", default="")
    parser.add_argument("--priority", type=int, default=0)
    parser.add_argument("--require-approval", action="store_true")
    parser.add_argument("--max-attempts", type=int, default=1)
    parser.add_argument("--dependencies", nargs="*", default=[])
    parser.add_argument("--payload", default="{}", help="JSON object string")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help="API base URL")
    parser.add_argument("--port", type=int, help="override API port")
    commands = parser.add_subparsers(dest="command", required=True)

    task = commands.add_parser("task", help="task operations")
    task_commands = task.add_subparsers(dest="task_command", required=True)
    create = task_commands.add_parser("create", help="create a task")
    _add_task_fields(create)
    listing = task_commands.add_parser("list", help="list tasks")
    listing.add_argument("--status")
    listing.add_argument("--limit", type=int, default=100)
    get = task_commands.add_parser("get", help="get a task")
    get.add_argument("id")
    events = task_commands.add_parser("events", help="list task events")
    events.add_argument("id")
    events.add_argument("--limit", type=int, default=100)
    artifacts = task_commands.add_parser("artifacts", help="list task artifacts")
    artifacts.add_argument("id")
    for name in ("pause", "resume", "cancel"):
        operation = task_commands.add_parser(name)
        operation.add_argument("id")

    approval = commands.add_parser("approval", help="approval operations")
    approval_commands = approval.add_subparsers(dest="approval_command", required=True)
    approval_list = approval_commands.add_parser("list")
    approval_list.add_argument("--status", default="pending")
    approval_list.add_argument("--task-id")
    for name in ("approve", "reject"):
        decision = approval_commands.add_parser(name)
        decision.add_argument("id")
        decision.add_argument("--note", default="")

    commands.add_parser("summary", help="show task summary")
    run = commands.add_parser("run", help="create a task from a prompt or title")
    run.add_argument("prompt", nargs="?", help="prompt text")
    _add_task_fields(run)
    return parser


def _base_url(value: str, port: Optional[int]) -> str:
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("API URL 必须是完整的 http(s) 地址")
    if port is not None:
        if port < 1 or port > 65535:
            raise ValueError("port 必须在 1-65535 之间")
        host = parsed.hostname or ""
        if ":" in host:
            host = "[" + host + "]"
        parsed = parsed._replace(netloc=f"{host}:{port}")
    return urllib.parse.urlunsplit(parsed).rstrip("/")


def _request(method: str, path: str, args: argparse.Namespace,
             body: Optional[Dict[str, Any]] = None) -> int:
    url = _base_url(args.url, args.port) + path
    raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=raw, method=method,
        headers={"Content-Type": "application/json"} if raw is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as e:
        payload = e.read().decode("utf-8", errors="replace")
        status = e.code
    except (urllib.error.URLError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    try:
        result = json.loads(payload)
    except ValueError:
        result = {"ok": False, "error": payload or "empty response"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if 200 <= status < 300 else 1


def _task_body(args: argparse.Namespace) -> Dict[str, Any]:
    try:
        payload = json.loads(args.payload)
    except ValueError as e:
        raise ValueError(f"--payload 不是有效 JSON：{e}") from e
    if not isinstance(payload, dict):
        raise ValueError("--payload 必须是 JSON 对象")
    return {
        "title": args.title or "", "description": args.description,
        "role": args.role, "assignee": args.assignee, "priority": args.priority,
        "require_approval": args.require_approval, "max_attempts": args.max_attempts,
        "dependencies": args.dependencies, "payload": payload,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "summary":
            return _request("GET", "/api/tasks/summary", args)
        if args.command == "run":
            if not args.prompt and not args.title:
                parser.error("run 需要位置参数 prompt 或 --title")
            body = _task_body(args)
            if not body["title"]:
                body["title"] = args.prompt
            elif args.prompt:
                body["description"] = args.prompt
            return _request("POST", "/api/tasks/create", args, body)
        if args.command == "task":
            action = args.task_command
            if action == "create":
                return _request("POST", "/api/tasks/create", args, _task_body(args))
            if action == "list":
                query = urllib.parse.urlencode({"limit": args.limit, "status": args.status or ""})
                return _request("GET", "/api/tasks?" + query, args)
            task_path = "/api/tasks/" + urllib.parse.quote(args.id, safe="")
            if action == "get":
                return _request("GET", task_path, args)
            if action == "events":
                query = urllib.parse.urlencode({"limit": args.limit})
                return _request("GET", task_path + "/events?" + query, args)
            if action == "artifacts":
                return _request("GET", task_path + "/artifacts", args)
            return _request("POST", task_path + "/" + action, args, {})
        action = args.approval_command
        if action == "list":
            query = urllib.parse.urlencode(
                {"status": args.status, "task_id": args.task_id or ""}
            )
            return _request("GET", "/api/approvals?" + query, args)
        approval_path = "/api/approvals/" + urllib.parse.quote(args.id, safe="")
        endpoint = "approve" if action == "approve" else "reject"
        return _request("POST", approval_path + "/" + endpoint, args, {"note": args.note})
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
