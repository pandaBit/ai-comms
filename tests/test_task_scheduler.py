#!/usr/bin/env python3
"""Offline tests for task_scheduler (APScheduler integration & SQLite persistence)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import task_scheduler
import task_store


class TaskSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {
            "paths": {
                "task_db": str(self.root / "task_state.db"),
                "tasks_output_dir": str(self.root / "output" / "tasks"),
            },
            "agents": {
                "zhipu_glm": {"transport": "openai_api", "model": "glm-4-flash"},
            },
            "roles": {"preprocess_primary": ["zhipu_glm"]},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_schedule_crud_and_run_now(self):
        with self.assertRaises(ValueError):
            task_scheduler.create_schedule(self.cfg, "bad", "cron", cron_expr="invalid")
        with self.assertRaises(ValueError):
            task_scheduler.create_schedule(self.cfg, "bad2", "interval", interval_seconds=3)

        sched = task_scheduler.create_schedule(
            self.cfg,
            "Morning Summary",
            "cron",
            cron_expr="30 8 * * 1-5",
            task_title="Daily Briefing",
            prompt="Summarize morning market",
            role="preprocess_primary",
        )
        self.assertTrue(sched["enabled"])
        self.assertEqual(len(task_scheduler.list_schedules(self.cfg)), 1)

        poked = []
        task = task_scheduler.run_schedule_now(self.cfg, sched["id"], poke_fn=lambda: poked.append(1))
        self.assertIsNotNone(task)
        self.assertEqual(task["title"], "Daily Briefing")
        self.assertEqual(poked, [1])

        updated = task_scheduler.get_schedule(self.cfg, sched["id"])
        self.assertEqual(updated["last_task_id"], task["id"])

        paused = task_scheduler.toggle_schedule(self.cfg, sched["id"], False)
        self.assertFalse(paused["enabled"])

        self.assertTrue(task_scheduler.delete_schedule(self.cfg, sched["id"]))
        self.assertEqual(task_scheduler.list_schedules(self.cfg), [])

    @unittest.skipUnless(task_scheduler.APSCHEDULER_AVAILABLE, "APScheduler not installed in this Python")
    def test_manager_registers_job_and_retry_watchdog(self):
        sched = task_scheduler.create_schedule(
            self.cfg,
            "Every 5m",
            "interval",
            interval_seconds=300,
            prompt="Ping",
            role="preprocess_primary",
        )
        poked = []
        mgr = task_scheduler.TaskScheduleManager(lambda: self.cfg, poke_fn=lambda: poked.append("poke"))
        mgr.start()
        try:
            job = mgr.scheduler.get_job(sched["id"])
            self.assertIsNotNone(job)
            refreshed = task_scheduler.get_schedule(self.cfg, sched["id"])
            self.assertIsNotNone(refreshed.get("next_run_at"))

            # Verify _check_due_retries pokes wake when a retry_wait task is due
            t = task_store.create_task(self.cfg, "Retryable", role="preprocess_primary", max_attempts=2)
            task_store.promote_ready_tasks(self.cfg)
            claimed = task_store.claim_ready_task(self.cfg, owner="w1")
            task_store.fail_task(self.cfg, claimed["id"], "temp", owner="w1", retry_delay_seconds=0)
            mgr._check_due_retries()
            self.assertEqual(poked, ["poke"])
        finally:
            mgr.shutdown()

    def test_scheduled_workflow_templates_and_migration(self):
        import sqlite3
        db_path = Path(self.cfg["paths"]["task_db"])
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "CREATE TABLE schedules ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, trigger_type TEXT NOT NULL, "
                "cron_expr TEXT NOT NULL DEFAULT '', interval_seconds INTEGER NOT NULL DEFAULT 0, "
                "task_title TEXT NOT NULL, prompt TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '', "
                "assignee TEXT NOT NULL DEFAULT '', require_approval INTEGER NOT NULL DEFAULT 0, "
                "enabled INTEGER NOT NULL DEFAULT 1, last_run_at TEXT, next_run_at TEXT, "
                "last_task_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.commit()

        with self.assertRaises(ValueError):
            task_scheduler.create_schedule(
                self.cfg, "bad_tmpl", "interval", interval_seconds=60, workflow_template="unknown"
            )

        sched_fanin = task_scheduler.create_schedule(
            self.cfg,
            "Daily Fanin Audit",
            "cron",
            cron_expr="0 9 * * 1-5",
            prompt="Check portfolio risk",
            workflow_template="fanin_audit",
            require_approval=True,
        )
        self.assertEqual(sched_fanin["workflow_template"], "fanin_audit")
        self.assertTrue(sched_fanin["require_approval"])

        final_task = task_scheduler.run_schedule_now(self.cfg, sched_fanin["id"])
        self.assertIsNotNone(final_task)
        self.assertTrue(final_task["title"].startswith("[汇总结论]"))
        self.assertEqual(len(final_task["dependencies"]), 2)
        self.assertTrue(final_task["require_approval"])

        all_tasks = task_store.list_tasks(self.cfg)
        self.assertEqual(len(all_tasks), 3)
        by_id = {t["id"]: t for t in all_tasks}
        for dep_id in final_task["dependencies"]:
            self.assertEqual(by_id[dep_id]["dependents"], [final_task["id"]])

        sched_3hop = task_scheduler.create_schedule(
            self.cfg,
            "Hourly 3-Hop",
            "interval",
            interval_seconds=3600,
            prompt="Analyze logs",
            workflow_template="three_hop",
        )
        step3 = task_scheduler.run_schedule_now(self.cfg, sched_3hop["id"])
        self.assertIsNotNone(step3)
        self.assertTrue(step3["title"].startswith("[3/3 复核定稿]"))
        self.assertEqual(len(step3["dependencies"]), 1)


if __name__ == "__main__":
    unittest.main()
