#!/usr/bin/env python3
"""Dependency-aware dual-lane scheduler adapter for the ai-comms task store.

``tick(cfg)`` never imports or invokes the legacy signal/inbox runtime.  A runner
has the simple signature ``runner(cfg, task) -> dict`` and may return ``ok`` plus
``reply``/``result``/``artifacts``.  The default runner delegates to the existing
OpenCode bridge, API relay call, or shared desktop UI transport according to the
selected node's transport (with automatic role-to-agent routing via ``cfg["roles"]``).

Execution uses two isolated lanes:
  - API / OpenCode lane: ThreadPoolExecutor (bounded by ``tasks.max_workers``)
    for concurrent non-UI execution.
  - Desktop UI lane: dedicated single-worker ThreadPoolExecutor backed by the
    shared ``desktop_ui.desktop_lock`` so desktop tasks never collide on focus
    or clipboard and never block concurrent API tasks.

Additional capabilities:
  - Role auto-routing: resolves ``task["role"]`` through ``cfg["roles"]`` when
    ``assignee`` / ``payload.agent_id`` is omitted.
  - Upstream artifact propagation: reads completed upstream dependency artifacts
    (with safe truncation) and injects them into downstream task prompts.
  - Best-effort ``notify_hub`` alerts: pushes approval requests (plus ``/todo``),
    terminal failures, and optional completion alerts without blocking execution.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import tempfile
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import api_usage_store as usage_store
import desktop_ui
import opencode_bridge
import task_store

Runner = Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]
DEFAULT_MAX_DEPENDENCY_CHARS = 60000


def _expand_role_targets(raw: Any) -> List[str]:
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    val = str(raw or "").strip()
    return [val] if val else []


def _resolve_agent_candidates(cfg: Optional[Dict[str, Any]], task: Dict[str, Any]) -> List[str]:
    """Resolve ordered agent candidates (primary + role fallbacks), filtering disabled nodes."""
    payload = task.get("payload") or {}
    agents = (cfg or {}).get("agents") or {}
    roles = (cfg or {}).get("roles") or {}

    def _filter_enabled(items: List[str]) -> List[str]:
        dedup: List[str] = []
        for item in items:
            if item and item not in dedup:
                dedup.append(item)
        enabled = [a for a in dedup if (agents.get(a) or {}).get("enabled", True) is not False]
        return enabled or dedup

    explicit = str(payload.get("agent_id") or task.get("assignee") or "").strip()
    if explicit:
        if explicit in agents:
            return [explicit]
        mapped = _expand_role_targets(roles.get(explicit))
        return _filter_enabled(mapped) if mapped else [explicit]

    role = str(task.get("role") or "").strip()
    if role:
        if role in agents:
            return [role]
        candidates = _expand_role_targets(roles.get(role))
        fallback = _expand_role_targets(roles.get("emergency_fallback"))
        if candidates or fallback:
            return _filter_enabled(candidates + fallback)
        return [role]
    return []


def _resolve_agent_id(cfg: Optional[Dict[str, Any]], task: Dict[str, Any]) -> str:
    """Resolve the primary target agent id, falling back to ``cfg['roles']`` mapping."""
    candidates = _resolve_agent_candidates(cfg, task)
    return candidates[0] if candidates else ""


def _node_id(task: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> str:
    return _resolve_agent_id(cfg, task)


def _node_transport(cfg: Dict[str, Any], task: Dict[str, Any]) -> str:
    agent_id = _resolve_agent_id(cfg, task)
    if not agent_id:
        return ""
    node = (cfg.get("agents") or {}).get(agent_id) or {}
    return str(node.get("transport") or "").strip().lower()


def _task_lane(cfg: Dict[str, Any], task: Dict[str, Any]) -> str:
    return "desktop" if _node_transport(cfg, task) == "desktop_ui" else "api"


def _read_dependency_output(cfg: Dict[str, Any], dep_id: str, max_chars: int) -> Tuple[str, str]:
    """Return ``(label, text)`` for a completed upstream dependency task."""
    dep_task = task_store.get_task(cfg, dep_id) or {}
    title = str(dep_task.get("title") or dep_id).strip()
    label = f"{title} ({dep_id})" if title != dep_id else dep_id

    text = ""
    artifacts = task_store.list_artifacts(cfg, dep_id)
    preferred = [a for a in artifacts if a.get("kind") == "result"] or artifacts
    if preferred:
        art_path = Path(str(preferred[-1].get("path") or ""))
        if art_path.is_file():
            try:
                text = art_path.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                text = ""

    if not text and dep_task.get("result"):
        raw = dep_task["result"]
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                text = _result_text(parsed).strip()
            except (TypeError, ValueError):
                text = raw.strip()
        else:
            text = _result_text(raw).strip()

    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n...(已截断)"
    return label, text


def _collect_dependency_context(cfg: Optional[Dict[str, Any]], task: Dict[str, Any]) -> str:
    if not cfg:
        return ""
    payload = task.get("payload") or {}
    if payload.get("inject_dependencies") is False:
        return ""
    deps = task.get("dependencies") or []
    if not deps:
        return ""
    settings = (cfg.get("tasks") or {}) if isinstance(cfg.get("tasks"), dict) else {}
    max_chars = int(
        payload.get("max_dependency_chars")
        or settings.get("max_dependency_chars")
        or DEFAULT_MAX_DEPENDENCY_CHARS
    )
    sections: List[str] = []
    for dep_id in deps:
        label, text = _read_dependency_output(cfg, str(dep_id), max_chars)
        if text:
            sections.append(f"### {label}\n{text}")
    if not sections:
        return ""
    return "[上游依赖产出]\n" + "\n\n".join(sections) + "\n\n[当前任务]\n"


def _prompt(task: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> str:
    payload = task.get("payload") or {}
    instruction = str(payload.get("prompt") or "").strip()
    if not instruction:
        instruction = (
            "任务：%s\n\n描述：%s\n\n任务 ID：%s\n上下文：%s"
            % (task.get("title", ""), task.get("description", ""), task["id"],
               json.dumps(payload, ensure_ascii=False))
        ).strip()
    prefix = _collect_dependency_context(cfg, task)
    return (prefix + instruction).strip()


def _notify_hub_post(cfg: Dict[str, Any], endpoint: str, body: Dict[str, Any], timeout: float = 2.0) -> bool:
    """Best-effort local HTTP POST to notify_hub; never raises into the scheduler."""
    settings = (cfg.get("tasks") or {}) if isinstance(cfg.get("tasks"), dict) else {}
    if settings.get("notify_enabled") is False:
        return False
    gb = (cfg.get("global_budget") or {}) if isinstance(cfg.get("global_budget"), dict) else {}
    port = int(gb.get("notify_hub_port") or 8721)
    url = f"{'http'}://127.0.0.1:{port}{endpoint}"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except Exception:
        return False


def _notify_task_event(
    cfg: Dict[str, Any],
    event: str,
    task: Dict[str, Any],
    detail: str = "",
) -> None:
    """Emit best-effort push/todo alerts for key task lifecycle transitions."""
    title = str(task.get("title") or task.get("id") or "未命名任务")
    tid = str(task.get("id") or "")
    target = _resolve_agent_id(cfg, task) or str(task.get("role") or "-")

    if event == "waiting_approval":
        body = f"任务「{title}」（ID: {tid}，节点: {target}）需要人工审批后才能继续执行。"
        _notify_hub_post(cfg, "/push", {
            "source": "task_engine",
            "title": f"任务待审批：{title}",
            "body": body,
            "severity": "warn",
            "dedup_key": f"task_approval:{tid}",
        })
        _notify_hub_post(cfg, "/todo", {
            "id": f"task_approval_{tid}",
            "source": "task_engine",
            "title": f"审批任务：{title}",
            "detail": body,
            "action": "approve_or_reject",
        })
    elif event == "failed":
        err = (detail or str(task.get("error") or "未知错误"))[:240]
        _notify_hub_post(cfg, "/push", {
            "source": "task_engine",
            "title": f"任务执行失败：{title}",
            "body": f"任务「{title}」（ID: {tid}，节点: {target}）执行失败：{err}",
            "severity": "warn",
            "dedup_key": f"task_failed:{tid}",
        })
    elif event == "succeeded":
        summary = (detail or "已完成")[:240]
        _notify_hub_post(cfg, "/push", {
            "source": "task_engine",
            "title": f"任务已完成：{title}",
            "body": f"任务「{title}」（ID: {tid}，节点: {target}）已完成：{summary}",
            "severity": "info",
            "dedup_key": f"task_succeeded:{tid}",
        })


def run_desktop_task(cfg: Dict[str, Any], task: Dict[str, Any], node: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch a SQLite task to a local desktop_ui application under shared lock."""
    agent_id = _resolve_agent_id(cfg, task)
    if not node.get("enabled", True):
        return {"ok": False, "error": "desktop_ui node is disabled: %s" % agent_id}
    app_name = str(node.get("app_name") or "").strip()
    if not app_name:
        return {"ok": False, "error": "desktop_ui node has empty app_name: %s" % agent_id}
    send_key = str(node.get("send_key") or "return").strip()
    guards = (cfg.get("guards") or {}) if isinstance(cfg.get("guards"), dict) else {}
    payload = task.get("payload") or {}
    prompt = _prompt(task, cfg)
    skip_idle = bool(payload.get("skip_idle_wait", False))

    with desktop_ui.desktop_lock():
        if not skip_idle:
            idle_needed = float(guards.get("idle_wait_seconds", 5))
            idle_timeout = float(guards.get("idle_timeout_seconds", 120))
            if idle_needed > 0 and not desktop_ui.wait_for_user_idle(idle_needed, idle_timeout):
                return {"ok": False, "error": "timed out waiting for user idle before desktop dispatch"}
        ok = desktop_ui.send_via_applescript(app_name, prompt, send_key, guards, dry_run=False)
    if not ok:
        return {"ok": False, "error": "desktop_ui dispatch failed for %s (%s)" % (agent_id, app_name)}
    return {
        "ok": True,
        "transport": "desktop_ui",
        "used_agent_id": agent_id,
        "app_name": app_name,
        "reply": "已通过桌面通道投递至 %s（%d 字符）" % (app_name, len(prompt)),
    }


def _run_single_agent(cfg: Dict[str, Any], task: Dict[str, Any], agent_id: str, prompt: str) -> Dict[str, Any]:
    agents = cfg.get("agents") or {}
    node = agents.get(agent_id) or {}
    transport = str(node.get("transport") or "").strip().lower()
    if transport == "opencode_harness":
        payload = task.get("payload") or {}
        return opencode_bridge.run_opencode_task(
            agent_id=agent_id,
            prompt=prompt,
            mode=payload.get("mode"),
            workspace=payload.get("workspace"),
            cfg=cfg,
            dry_run=False,
        )
    if transport == "openai_api":
        return usage_store.call_openai_api_for_relay(
            agent_id=agent_id,
            user_prompt=prompt,
            stage="task::%s" % task["id"],
            round_num=1,
            session_id=task["id"],
            cfg=cfg,
            secrets_path=usage_store.SECRETS_PATH,
            db_path=usage_store.get_db_path(cfg),
            dry_run=False,
        )
    if transport == "desktop_ui":
        return run_desktop_task(cfg, task, node)
    return {"ok": False, "error": "unsupported or missing transport for node: %s" % agent_id}


def _run_local_script(task: Dict[str, Any]) -> Dict[str, Any]:
    """Run an allowlisted local Python script inside GeminiProjects headlessly."""
    import shlex
    import subprocess
    import sys

    payload = task.get("payload") or {}
    script_raw = str(payload.get("script_path") or payload.get("prompt") or "").strip()
    if not script_raw:
        return {"ok": False, "error": "local_script task missing script path"}
    try:
        parts = shlex.split(script_raw)
    except ValueError as exc:
        return {"ok": False, "error": f"local_script invalid args: {exc}"}
    if not parts:
        return {"ok": False, "error": "local_script task missing script path"}
    script_path = Path(parts[0]).expanduser().resolve()
    extra_args = parts[1:]
    allowed_root = Path(
        os.environ.get("AICOMMS_ALLOWED_ROOT") or str(Path(__file__).resolve().parent.parent)
    ).resolve()
    try:
        script_path.relative_to(allowed_root)
    except ValueError:
        return {"ok": False, "error": f"local_script outside allowed root: {script_path}"}
    if not script_path.is_file() or script_path.suffix != ".py":
        return {"ok": False, "error": f"local_script not found or not .py: {script_path}"}
    py_bin = sys.executable
    try:
        proc = subprocess.run(
            [py_bin, str(script_path), *extra_args],
            capture_output=True,
            text=True,
            timeout=600,
            cwd=str(script_path.parent),
        )
    except Exception as exc:
        return {"ok": False, "error": f"local_script exec error: {exc}"}
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return {"ok": False, "error": f"local_script exit {proc.returncode}: {(err or out)[:300]}"}
    return {
        "ok": True,
        "transport": "local_script",
        "used_agent_id": "local_script",
        "reply": out or "脚本已执行完成（无标准输出）",
    }


def _default_runner(cfg: Dict[str, Any], task: Dict[str, Any]) -> Dict[str, Any]:
    payload = task.get("payload") or {}
    if str(task.get("assignee") or "").strip() == "local_script" or str(payload.get("agent_id") or "").strip() == "local_script":
        return _run_local_script(task)
    candidates = _resolve_agent_candidates(cfg, task)
    if not candidates:
        return {"ok": False, "error": "task has no assignee/role/payload.agent_id"}
    agents = cfg.get("agents") or {}
    prompt = _prompt(task, cfg)
    errors: List[str] = []
    primary = candidates[0]
    for idx, agent_id in enumerate(candidates):
        transport = str((agents.get(agent_id) or {}).get("transport") or "").strip().lower()
        if idx > 0 and transport == "desktop_ui":
            continue
        try:
            res = _run_single_agent(cfg, task, agent_id, prompt)
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        if isinstance(res, dict) and res.get("ok"):
            if idx > 0:
                res = dict(res)
                res.setdefault("used_agent_id", agent_id)
                res["fallback_from"] = primary
            return res
        err = str((res or {}).get("error") if isinstance(res, dict) else "unknown error")
        errors.append(f"{agent_id}: {err}")
        if transport == "desktop_ui":
            break
    return {"ok": False, "error": " | ".join(errors) if errors else "all candidates failed"}


def _task_output_dir(cfg: Dict[str, Any], task_id: str) -> Path:
    raw = ((cfg or {}).get("paths") or {}).get("tasks_output_dir")
    base = usage_store.resolve_root_path(raw, usage_store.ROOT_DIR / "output" / "tasks")
    task_store._validate_id(task_id)
    return base / task_id


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".task-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, str(path))
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _result_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("reply", "result", "content", "text", "output"):
            value = result.get(key)
            if value is not None:
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return json.dumps(result, ensure_ascii=False, indent=2)


def _run_and_finish(cfg: Dict[str, Any], task: Dict[str, Any], runner: Runner) -> Dict[str, Any]:
    """Execute outside the claim transaction; lease guards protect final writes."""
    settings = (cfg.get("tasks") or {}) if isinstance(cfg.get("tasks"), dict) else {}
    try:
        raw_result = runner(cfg, task)
        if isinstance(raw_result, str):
            raw_result = {"ok": True, "reply": raw_result}
        if not isinstance(raw_result, dict):
            raise TypeError("runner must return a dict or string")
        if not raw_result.get("ok"):
            raise RuntimeError(str(raw_result.get("error") or "runner reported failure"))
        result = raw_result.get("result", raw_result)
        output_dir = _task_output_dir(cfg, task["id"])
        result_path = output_dir / "result.md"
        result_text = _result_text(result)
        _write_atomic(result_path, result_text + "\n")
        artifact = task_store.record_artifact(cfg, task["id"], str(result_path), "result")
        task_store.complete_task(cfg, task["id"], result, owner=task.get("lease_owner"))
        # A cancelled/paused/recovered task must not be resurrected by its runner.
        current = task_store.get_task(cfg, task["id"])
        if current and current.get("status") == "succeeded":
            payload = task.get("payload") or {}
            if bool(payload.get("notify_on_success")) or bool(settings.get("notify_on_success", False)):
                _notify_task_event(cfg, "succeeded", current, detail=result_text)
            return {"task_id": task["id"], "status": "succeeded", "artifact": artifact}
        return {"task_id": task["id"], "status": (current or {}).get("status", "unknown"),
                "error": "task lease was lost before completion"}
    except Exception as exc:
        failed = task_store.fail_task(
            cfg, task["id"], str(exc), owner=task.get("lease_owner"),
            retry_delay_seconds=int(settings.get("retry_delay_seconds", 0)),
        )
        current = task_store.get_task(cfg, task["id"])
        final_status = (current or failed or {}).get("status", "failed")
        if final_status == "failed":
            _notify_task_event(cfg, "failed", current or task, detail=str(exc))
        return {"task_id": task["id"], "status": final_status, "error": str(exc)}


def _execute_batch(
    cfg: Dict[str, Any],
    tasks_to_run: List[Dict[str, Any]],
    runner: Runner,
    max_workers: int,
    on_task_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> List[Dict[str, Any]]:
    """Run claimed tasks with dual-lane isolation (concurrent API + serial desktop)."""
    if not tasks_to_run:
        return []
    if len(tasks_to_run) == 1:
        res = _run_and_finish(cfg, tasks_to_run[0], runner)
        if on_task_done is not None:
            on_task_done(res)
        return [res]

    api_workers = max(1, min(int(max_workers), len(tasks_to_run)))
    ordered: Dict[int, Dict[str, Any]] = {}
    futures: Dict[concurrent.futures.Future, int] = {}

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=api_workers, thread_name_prefix="task-api"
    ) as api_pool, concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="task-desktop"
    ) as desktop_pool:
        for idx, task in enumerate(tasks_to_run):
            pool = desktop_pool if _task_lane(cfg, task) == "desktop" else api_pool
            futures[pool.submit(_run_and_finish, cfg, task, runner)] = idx
        for fut in concurrent.futures.as_completed(futures):
            idx = futures[fut]
            res = fut.result()
            ordered[idx] = res
            if on_task_done is not None:
                on_task_done(res)

    return [ordered[idx] for idx in range(len(tasks_to_run))]


def tick(cfg: Dict[str, Any], dry_run: bool = False, runner: Optional[Runner] = None) -> Dict[str, Any]:
    """Advance the scheduler once.

    dry_run uses a read-only connection and neither migrates the schema nor writes
    artifacts/events, and never invokes the runner or notify_hub.  The returned
    ``would_claim`` and ``waiting_approval`` counts are previews, not mutations.
    """
    settings = (cfg.get("tasks") or {}) if isinstance(cfg.get("tasks"), dict) else {}
    limit = max(0, int(settings.get("max_tasks_per_tick", 10)))
    max_workers = max(1, int(settings.get("max_workers", limit or 4)))
    if dry_run:
        candidates = [t for t in task_store.list_tasks(cfg, "queued", limit=max(1, limit))
                      if not t.get("next_run_at") or t["next_run_at"] <= task_store._utc_now()]
        pending = task_store.list_tasks(cfg, "pending", limit=1000)
        ready = []
        for pending_task in pending:
            task = task_store.get_task(cfg, pending_task["id"])
            deps = [task_store.get_task(cfg, dep) for dep in task.get("dependencies", [])]
            if all(dep and dep["status"] == "succeeded" for dep in deps):
                ready.append(task["id"])
        candidates.extend(task_store.get_task(cfg, task_id) for task_id in ready)
        candidates.sort(key=lambda task: (-task["priority"], task["created_at"], task["id"]))
        approvals = sum(1 for task in candidates if task["require_approval"] and not task_store.list_approvals(
            cfg, task["id"], "approved"))
        return {"dry_run": True, "would_promote": len(ready), "would_claim": len(candidates),
                "would_request_approval": approvals, "would_execute": len(candidates) - approvals,
                "summary": task_store.task_summary(cfg)}

    report: Dict[str, Any] = {
        "dry_run": False,
        "recovered": task_store.recover_expired_leases(cfg),
        "promoted": task_store.promote_ready_tasks(cfg),
        "claimed": [], "executed": [], "waiting_approval": [],
    }
    execute_runner = runner or _default_runner
    to_run: List[Dict[str, Any]] = []
    tick_tag = "tick-%s-%s" % (id(cfg), uuid.uuid4().hex[:6])

    for seq in range(limit):
        task = task_store.claim_ready_task(
            cfg, owner="%s-%d" % (tick_tag, seq), check_approval=True
        )
        if task is None:
            break
        needs_approval = bool(task.pop("_needs_approval", False))
        report["claimed"].append(task["id"])
        if needs_approval:
            task_store.request_approval(cfg, task["id"], owner=task["lease_owner"])
            _notify_task_event(cfg, "waiting_approval", task)
            report["waiting_approval"].append(task["id"])
            continue
        to_run.append(task)

    def _on_task_done(_res: Dict[str, Any]) -> None:
        newly = task_store.promote_ready_tasks(cfg)
        if newly:
            report["promoted"].extend(newly)

    report["executed"] = _execute_batch(
        cfg, to_run, execute_runner, max_workers=max_workers, on_task_done=_on_task_done
    )
    report["summary"] = task_store.task_summary(cfg)
    return report
