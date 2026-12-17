#!/usr/bin/env python3
"""基于 APScheduler 的定时任务调度模块（持久化于 task_state.db）。"""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import task_store

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger
    APSCHEDULER_AVAILABLE = True
except ImportError:  # pragma: no cover - Python 3.9 fallback
    BackgroundScheduler = None  # type: ignore
    CronTrigger = None  # type: ignore
    IntervalTrigger = None  # type: ignore
    APSCHEDULER_AVAILABLE = False


SCHEDULES_SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    trigger_type TEXT NOT NULL,
    cron_expr TEXT NOT NULL DEFAULT '',
    interval_seconds INTEGER NOT NULL DEFAULT 0,
    task_title TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT '',
    workflow_template TEXT NOT NULL DEFAULT '',
    require_approval INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    next_run_at TEXT,
    last_task_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

ALLOWED_WORKFLOW_TEMPLATES = ("", "fanin_audit", "three_hop", "x_monitor_poll")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def _connect_schedules(cfg: Optional[Dict[str, Any]]):
    db_path = task_store.get_task_db_path(cfg)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEDULES_SCHEMA)
        existing = {row[1] for row in conn.execute("PRAGMA table_info(schedules)")}
        if "workflow_template" not in existing:
            conn.execute("ALTER TABLE schedules ADD COLUMN workflow_template TEXT NOT NULL DEFAULT ''")
        conn.commit()
        yield conn
    finally:
        conn.close()


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    d["require_approval"] = bool(d.get("require_approval"))
    d["enabled"] = bool(d.get("enabled"))
    d["interval_seconds"] = int(d.get("interval_seconds") or 0)
    d["workflow_template"] = str(d.get("workflow_template") or "")
    return d


def build_trigger(trigger_type: str, cron_expr: str = "", interval_seconds: int = 0):
    if not APSCHEDULER_AVAILABLE:
        raise RuntimeError("当前 Python 环境未安装 APScheduler，请使用 .venv/bin/python 运行")
    ttype = str(trigger_type or "").strip().lower()
    if ttype == "cron":
        expr = str(cron_expr or "").strip()
        if not expr:
            raise ValueError("Cron 表达式不能为空（例如：30 8 * * 1-5）")
        try:
            return CronTrigger.from_crontab(expr)
        except Exception as exc:
            raise ValueError("无效的 Cron 表达式（需 5 段，如 '30 8 * * 1-5'）: %s" % exc) from exc
    if ttype == "interval":
        sec = int(interval_seconds or 0)
        if sec < 10:
            raise ValueError("定时间隔不能小于 10 秒")
        return IntervalTrigger(seconds=sec)
    raise ValueError("trigger_type 必须是 cron 或 interval")


def create_schedule(
    cfg: Dict[str, Any],
    name: str,
    trigger_type: str,
    *,
    cron_expr: str = "",
    interval_seconds: int = 0,
    task_title: str = "",
    prompt: str = "",
    role: str = "",
    assignee: str = "",
    workflow_template: str = "",
    require_approval: bool = False,
) -> Dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("定时计划名称不能为空")
    clean_title = str(task_title or clean_name).strip()
    ttype = str(trigger_type or "").strip().lower()
    tmpl = str(workflow_template or "").strip()
    if tmpl not in ALLOWED_WORKFLOW_TEMPLATES:
        raise ValueError("不支持的工作流模板: %s" % tmpl)
    if APSCHEDULER_AVAILABLE:
        build_trigger(ttype, cron_expr=cron_expr, interval_seconds=interval_seconds)
    else:
        if ttype not in ("cron", "interval"):
            raise ValueError("trigger_type 必须是 cron 或 interval")
        if ttype == "interval" and int(interval_seconds or 0) < 10:
            raise ValueError("定时间隔不能小于 10 秒")
        if ttype == "cron" and len(str(cron_expr or "").split()) != 5:
            raise ValueError("无效的 Cron 表达式（需 5 段，如 '30 8 * * 1-5'）")

    sched_id = "sched_" + uuid.uuid4().hex[:12]
    now = _utc_now()
    with _connect_schedules(cfg) as conn:
        with conn:
            conn.execute(
                "INSERT INTO schedules (id,name,trigger_type,cron_expr,interval_seconds,"
                "task_title,prompt,role,assignee,workflow_template,require_approval,enabled,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (
                    sched_id,
                    clean_name,
                    ttype,
                    str(cron_expr or "").strip(),
                    int(interval_seconds or 0),
                    clean_title,
                    str(prompt or "").strip(),
                    str(role or "").strip(),
                    str(assignee or "").strip(),
                    tmpl,
                    1 if require_approval else 0,
                    now,
                    now,
                ),
            )
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (sched_id,)).fetchone()
        return _row_to_dict(row) or {}


def list_schedules(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    with _connect_schedules(cfg) as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC, id DESC").fetchall()
        return [_row_to_dict(r) for r in rows if r is not None]


def get_schedule(cfg: Dict[str, Any], sched_id: str) -> Optional[Dict[str, Any]]:
    with _connect_schedules(cfg) as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (sched_id,)).fetchone()
        return _row_to_dict(row)


def update_schedule(
    cfg: Dict[str, Any],
    sched_id: str,
    *,
    name: str,
    trigger_type: str,
    cron_expr: str = "",
    interval_seconds: int = 0,
    task_title: str = "",
    prompt: str = "",
    role: str = "",
    assignee: str = "",
    workflow_template: str = "",
    require_approval: bool = False,
) -> Optional[Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("计划名称不能为空")
    tmpl = str(workflow_template or "").strip()
    if tmpl not in ALLOWED_WORKFLOW_TEMPLATES:
        raise ValueError("workflow_template 仅支持: " + ", ".join(t or "单任务" for t in ALLOWED_WORKFLOW_TEMPLATES))
    clean_title = str(task_title or clean_name).strip()
    ttype = str(trigger_type or "").strip().lower()
    if ttype not in ("cron", "interval"):
        raise ValueError("trigger_type 仅支持 cron 或 interval")
    if ttype == "interval":
        if int(interval_seconds or 0) < 10:
            raise ValueError("间隔触发周期至少为 10 秒")
    else:
        parts = str(cron_expr or "").split()
        if len(parts) != 5:
            raise ValueError("无效的 Cron 表达式（需 5 段，如 '30 8 * * 1-5'）")
        if APSCHEDULER_AVAILABLE and CronTrigger is not None:
            try:
                CronTrigger.from_crontab(str(cron_expr or "").strip())
            except Exception as exc:
                raise ValueError(f"无效的 Cron 表达式: {exc}") from exc
    now = _utc_now()
    with _connect_schedules(cfg) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE schedules SET name=?, trigger_type=?, cron_expr=?, interval_seconds=?, "
                "task_title=?, prompt=?, role=?, assignee=?, workflow_template=?, require_approval=?, "
                "next_run_at=NULL, updated_at=? WHERE id=?",
                (
                    clean_name,
                    ttype,
                    str(cron_expr or "").strip(),
                    int(interval_seconds or 0),
                    clean_title,
                    str(prompt or "").strip(),
                    str(role or "").strip(),
                    str(assignee or "").strip(),
                    tmpl,
                    1 if require_approval else 0,
                    now,
                    sched_id,
                ),
            )
            if cur.rowcount == 0:
                return None
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (sched_id,)).fetchone()
        return _row_to_dict(row)


def toggle_schedule(cfg: Dict[str, Any], sched_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
    now = _utc_now()
    with _connect_schedules(cfg) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE schedules SET enabled=?, updated_at=?, next_run_at=CASE WHEN ?=0 THEN NULL ELSE next_run_at END WHERE id=?",
                (1 if enabled else 0, now, 1 if enabled else 0, sched_id),
            )
            if cur.rowcount == 0:
                return None
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (sched_id,)).fetchone()
        return _row_to_dict(row)


def delete_schedule(cfg: Dict[str, Any], sched_id: str) -> bool:
    with _connect_schedules(cfg) as conn:
        with conn:
            cur = conn.execute("DELETE FROM schedules WHERE id=?", (sched_id,))
            return cur.rowcount > 0


def _update_run_meta(
    cfg: Dict[str, Any],
    sched_id: str,
    *,
    last_run_at: Optional[str] = None,
    last_task_id: Optional[str] = None,
    next_run_at: Optional[str] = None,
) -> None:
    now = _utc_now()
    with _connect_schedules(cfg) as conn:
        with conn:
            if last_run_at is not None and last_task_id is not None:
                conn.execute(
                    "UPDATE schedules SET last_run_at=?, last_task_id=?, updated_at=? WHERE id=?",
                    (last_run_at, last_task_id, now, sched_id),
                )
            if next_run_at is not None:
                conn.execute(
                    "UPDATE schedules SET next_run_at=?, updated_at=? WHERE id=?",
                    (next_run_at, now, sched_id),
                )


def create_workflow_tasks(
    cfg: Dict[str, Any],
    template_id: str,
    topic: str,
    *,
    require_approval: bool = False,
    extra_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    tmpl = str(template_id or "").strip()
    clean_topic = str(topic or "").strip()
    extra = dict(extra_payload or {})
    if tmpl == "fanin_audit":
        p_a = f"请从工程实现、技术可行性与落地成本角度分析以下主题：\n\n{clean_topic}"
        p_b = f"请从整体架构、用户体验与风险控制角度分析以下主题：\n\n{clean_topic}"
        p_c = "请综合以上两路并行分析，对比共识与分歧，给出最终推荐结论与行动清单。"
        t_a = task_store.create_task(
            cfg,
            f"[并行A·研发视角] {clean_topic}",
            p_a,
            role="build_primary",
            payload={**extra, "prompt": p_a, "workflow_template": tmpl},
        )
        t_b = task_store.create_task(
            cfg,
            f"[并行B·方案视角] {clean_topic}",
            p_b,
            role="design_primary",
            payload={**extra, "prompt": p_b, "workflow_template": tmpl},
        )
        return task_store.create_task(
            cfg,
            f"[汇总结论] {clean_topic}",
            p_c,
            role="audit_primary",
            dependencies=[t_a["id"], t_b["id"]],
            require_approval=require_approval,
            payload={**extra, "prompt": p_c, "workflow_template": tmpl},
        )
    if tmpl == "three_hop":
        p_1 = f"请提炼以下主题的核心背景、关键约束与待解决问题，输出结构化要点：\n\n{clean_topic}"
        p_2 = f"请基于上游提炼的要点，给出完整可执行方案与具体步骤：\n\n主题：{clean_topic}"
        p_3 = "请复核上游方案的潜在风险、遗漏边界与可行性，并输出最终定稿建议。"
        t_1 = task_store.create_task(
            cfg,
            f"[1/3 预处理] {clean_topic}",
            p_1,
            role="preprocess_primary",
            payload={**extra, "prompt": p_1, "workflow_template": tmpl},
        )
        t_2 = task_store.create_task(
            cfg,
            f"[2/3 方案生成] {clean_topic}",
            p_2,
            role="build_primary",
            dependencies=[t_1["id"]],
            payload={**extra, "prompt": p_2, "workflow_template": tmpl},
        )
        return task_store.create_task(
            cfg,
            f"[3/3 复核定稿] {clean_topic}",
            p_3,
            role="audit_primary",
            dependencies=[t_2["id"]],
            require_approval=require_approval,
            payload={**extra, "prompt": p_3, "workflow_template": tmpl},
        )
    raise ValueError("不支持的工作流模板: %s" % tmpl)


def run_schedule_now(
    cfg: Dict[str, Any],
    sched_id: str,
    poke_fn: Optional[Callable[[], None]] = None,
) -> Optional[Dict[str, Any]]:
    sched = get_schedule(cfg, sched_id)
    if sched is None:
        return None
    prompt = sched["prompt"] or sched["task_title"]
    tmpl = str(sched.get("workflow_template") or "").strip()
    extra = {"schedule_id": sched_id, "schedule_name": sched["name"]}
    if tmpl == "x_monitor_poll":
        import x_monitor

        target = str(prompt or "").strip()
        if not target:
            raise ValueError("x_monitor_poll 计划需要将监控 ID 或 X URL 写入 prompt")
        monitor = x_monitor.get_monitor(cfg, target)
        if monitor is None:
            monitor = x_monitor.create_monitor(
                cfg, target,
                name=str(sched.get("name") or ""),
                interval_seconds=int(sched.get("interval_seconds") or 600),
            )
        result = x_monitor.poll_monitor(cfg, str(monitor["id"]))
        _update_run_meta(cfg, sched_id, last_run_at=_utc_now(), last_task_id=str(monitor["id"]))
        if poke_fn is not None:
            poke_fn()
        return {"id": str(monitor["id"]), "kind": "x_monitor", "result": result, **extra}
    if tmpl in ("fanin_audit", "three_hop"):
        task = create_workflow_tasks(
            cfg,
            tmpl,
            prompt,
            require_approval=sched["require_approval"],
            extra_payload=extra,
        )
    else:
        task = task_store.create_task(
            cfg,
            sched["task_title"],
            prompt,
            role=sched["role"],
            assignee=sched["assignee"],
            require_approval=sched["require_approval"],
            payload={**extra, "prompt": prompt},
        )
    _update_run_meta(cfg, sched_id, last_run_at=_utc_now(), last_task_id=task["id"])
    if poke_fn is not None:
        poke_fn()
    return task


class TaskScheduleManager:
    """管理 APScheduler BackgroundScheduler 与 SQLite schedules 表的同步。"""

    def __init__(
        self,
        cfg_loader: Callable[[], Dict[str, Any]],
        poke_fn: Optional[Callable[[], None]] = None,
    ) -> None:
        self.cfg_loader = cfg_loader
        self.poke_fn = poke_fn
        self.scheduler = BackgroundScheduler() if APSCHEDULER_AVAILABLE else None
        self._started = False

    def start(self) -> None:
        if not APSCHEDULER_AVAILABLE or self.scheduler is None or self._started:
            return
        self.scheduler.start()
        self._started = True
        cfg = self.cfg_loader()
        for sched in list_schedules(cfg):
            if sched.get("enabled"):
                self.sync_schedule(sched)
        self.scheduler.add_job(
            self._check_due_retries,
            trigger=IntervalTrigger(seconds=30),
            id="__retry_wait_watchdog__",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    def shutdown(self) -> None:
        if self.scheduler is not None and self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def _check_due_retries(self) -> None:
        try:
            cfg = self.cfg_loader()
            retries = task_store.list_tasks(cfg, status="retry_wait", limit=20)
            now = _utc_now()
            due = [t for t in retries if not t.get("next_run_at") or t["next_run_at"] <= now]
            if due and self.poke_fn is not None:
                self.poke_fn()
        except Exception:
            pass

    def _fire_schedule(self, sched_id: str) -> None:
        cfg = self.cfg_loader()
        sched = get_schedule(cfg, sched_id)
        if not sched or not sched.get("enabled"):
            return
        run_schedule_now(cfg, sched_id, poke_fn=self.poke_fn)
        if self.scheduler is not None:
            job = self.scheduler.get_job(sched_id)
            if job and job.next_run_time:
                _update_run_meta(cfg, sched_id, next_run_at=job.next_run_time.isoformat())

    def sync_schedule(self, sched: Dict[str, Any]) -> None:
        if not APSCHEDULER_AVAILABLE or self.scheduler is None or not self._started:
            return
        sched_id = sched["id"]
        if not sched.get("enabled"):
            self.remove_schedule(sched_id)
            return
        trigger = build_trigger(
            sched["trigger_type"],
            cron_expr=sched.get("cron_expr", ""),
            interval_seconds=int(sched.get("interval_seconds") or 0),
        )
        job = self.scheduler.add_job(
            self._fire_schedule,
            trigger=trigger,
            args=[sched_id],
            id=sched_id,
            replace_existing=True,
            coalesce=True,
            misfire_grace_time=300,
            max_instances=1,
        )
        if job and job.next_run_time:
            _update_run_meta(self.cfg_loader(), sched_id, next_run_at=job.next_run_time.isoformat())

    def remove_schedule(self, sched_id: str) -> None:
        if self.scheduler is None or not self._started:
            return
        try:
            self.scheduler.remove_job(sched_id)
        except Exception:
            pass
