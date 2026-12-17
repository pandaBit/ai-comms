#!/usr/bin/env python3
"""Offline tests for the task store/scheduler; only temporary SQLite/files used."""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import api_usage_store as usage_store  # noqa: E402
import task_engine  # noqa: E402
import task_store  # noqa: E402


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {
            "paths": {
                "task_db": str(self.root / "db" / "tasks.db"),
                "tasks_output_dir": str(self.root / "output" / "tasks"),
            },
            "tasks": {"retry_delay_seconds": 0, "max_tasks_per_tick": 10},
            "agents": {
                "api": {"transport": "openai_api", "enabled": True, "model": "test"},
                "oc": {"transport": "opencode_harness", "enabled": True, "model": "test"},
            },
        }

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, title="task", **kwargs):
        kwargs.setdefault("assignee", "api")
        return task_store.create_task(self.cfg, title, **kwargs)

    def queue(self, task):
        task_store.promote_ready_tasks(self.cfg)
        return task_store.get_task(self.cfg, task["id"])

    def test_path_resolution_and_schema_wal(self):
        self.assertEqual(task_store.get_task_db_path({}), task_store.DEFAULT_TASK_DB_PATH)
        relative = task_store.get_task_db_path({"paths": {"task_db": "data/custom.db"}})
        self.assertEqual(relative, (usage_store.ROOT_DIR / "data" / "custom.db").resolve())
        task = self.create()
        db = task_store.get_task_db_path(self.cfg)
        self.assertTrue(db.exists())
        with sqlite3.connect(str(db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"tasks", "task_dependencies", "approvals", "task_events", "artifacts"} <= tables)
            self.assertTrue(conn.execute("PRAGMA foreign_key_check").fetchall() == [])
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["payload"], {})

    def test_old_database_gets_missing_columns(self):
        db = task_store.get_task_db_path(self.cfg)
        db.parent.mkdir(parents=True)
        with sqlite3.connect(str(db)) as conn:
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
            conn.execute("INSERT INTO tasks(id,title) VALUES('old','old task')")
        task = self.create("new")
        old = task_store.get_task(self.cfg, "old")
        self.assertEqual(old["status"], "pending")
        self.assertIn("lease_until", old)
        self.assertEqual(task["status"], "pending")

    def test_create_list_get_events_and_artifacts(self):
        task = self.create("hello", description="world", role="dev", priority=4,
                           payload={"x": 1}, dependencies=[])
        fetched = task_store.get_task(self.cfg, task["id"])
        self.assertEqual(fetched["payload"], {"x": 1})
        self.assertEqual(task_store.list_tasks(self.cfg)[0]["id"], task["id"])
        self.assertEqual(task_store.list_tasks(self.cfg, "queued"), [])
        self.assertEqual(task_store.list_events(self.cfg, task["id"])[0]["event_type"], "created")
        artifact = task_store.record_artifact(self.cfg, task["id"], "/tmp/result.md")
        self.assertEqual(task_store.list_artifacts(self.cfg, task["id"])[0]["id"], artifact["id"])
        with self.assertRaises(ValueError):
            task_store.list_tasks(self.cfg, "bogus")

    def test_dependencies_only_queue_after_all_succeed(self):
        first = self.create("first")
        second = self.create("second")
        child = self.create("child", dependencies=[first["id"], second["id"]])
        self.assertEqual({item["id"] for item in task_store.promote_ready_tasks(self.cfg)},
                         {first["id"], second["id"]})
        self.assertEqual(task_store.get_task(self.cfg, child["id"])["status"], "pending")
        self.queue(first)
        claimed = task_store.claim_ready_task(self.cfg, "owner")
        self.assertEqual(claimed["id"], first["id"])
        task_store.complete_task(self.cfg, first["id"], {"answer": 1}, owner="owner")
        task_store.promote_ready_tasks(self.cfg)
        self.assertEqual(task_store.get_task(self.cfg, child["id"])["status"], "pending")
        task_store.claim_ready_task(self.cfg, "owner-2")
        task_store.complete_task(self.cfg, second["id"], "done", owner="owner-2")
        task_store.promote_ready_tasks(self.cfg)
        self.assertEqual(task_store.get_task(self.cfg, child["id"])["status"], "queued")

    def test_claim_complete_guards_and_summary(self):
        task = self.queue(self.create())
        claimed = task_store.claim_ready_task(self.cfg, "owner-a")
        self.assertEqual(claimed["attempt"], 1)
        self.assertIsNone(task_store.claim_ready_task(self.cfg, "owner-b"))
        task_store.complete_task(self.cfg, task["id"], "done", owner="wrong")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "running")
        done = task_store.complete_task(self.cfg, task["id"], "done", owner="owner-a")
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"], "done")
        self.assertIsNone(done["lease_owner"])
        summary = task_store.task_summary(self.cfg)
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_status"]["succeeded"], 1)

    def test_approval_is_idempotent_and_decision_is_atomic(self):
        task = self.queue(self.create(require_approval=True))
        claimed = task_store.claim_ready_task(self.cfg, "owner")
        task_store.request_approval(self.cfg, task["id"], owner=claimed["lease_owner"])
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "waiting_approval")
        approval = task_store.create_approval(self.cfg, task["id"])
        self.assertEqual(task_store.create_approval(self.cfg, task["id"])["id"], approval["id"])
        self.assertEqual(len(task_store.list_approvals(self.cfg, task["id"])), 1)
        barrier = threading.Barrier(6)

        def decide(_):
            barrier.wait()
            return task_store.decide_approval(self.cfg, approval["id"], "approved")

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(decide, range(6)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "queued")

    def test_rejected_approval_fails_task(self):
        task = self.queue(self.create(require_approval=True))
        claimed = task_store.claim_ready_task(self.cfg, "owner")
        task_store.request_approval(self.cfg, task["id"], owner=claimed["lease_owner"])
        approval = task_store.list_approvals(self.cfg, task["id"])[0]
        task_store.decide_approval(self.cfg, approval["id"], "rejected", "no")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "failed")

    def test_retry_wait_then_success(self):
        task = self.queue(self.create(max_attempts=2))
        task_store.claim_ready_task(self.cfg, "owner")
        failed = task_store.fail_task(self.cfg, task["id"], "temporary", owner="owner")
        self.assertEqual(failed["status"], "retry_wait")
        self.assertIsNone(task_store.claim_ready_task(self.cfg, "other"))
        task_store.promote_ready_tasks(self.cfg)
        claimed = task_store.claim_ready_task(self.cfg, "other")
        self.assertEqual(claimed["attempt"], 2)
        task_store.complete_task(self.cfg, task["id"], "ok", owner="other")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "succeeded")

    def test_exhausted_attempts_fail(self):
        task = self.queue(self.create(max_attempts=1))
        task_store.claim_ready_task(self.cfg, "owner")
        failed = task_store.fail_task(self.cfg, task["id"], "permanent", owner="owner")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"], "permanent")

    def test_pause_resume_cancel(self):
        task = self.create()
        self.assertEqual(task_store.pause_task(self.cfg, task["id"])["status"], "paused")
        task_store.promote_ready_tasks(self.cfg)
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "paused")
        self.assertEqual(task_store.resume_task(self.cfg, task["id"])["status"], "queued")
        cancelled = task_store.cancel_task(self.cfg, task["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(task_store.claim_ready_task(self.cfg, "owner"))
        self.assertEqual(task_store.resume_task(self.cfg, task["id"])["status"], "cancelled")
        self.assertIsNone(task_store.cancel_task(self.cfg, "missing"))

    def test_running_pause_prevents_stale_completion(self):
        task = self.queue(self.create())
        task_store.claim_ready_task(self.cfg, "owner")
        self.assertEqual(task_store.pause_task(self.cfg, task["id"])["status"], "paused")
        task_store.complete_task(self.cfg, task["id"], "late", owner="owner")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "paused")

    def test_expired_lease_recovery_and_retry(self):
        task = self.queue(self.create(max_attempts=2))
        task_store.claim_ready_task(self.cfg, "dead", lease_seconds=300)
        with sqlite3.connect(str(task_store.get_task_db_path(self.cfg))) as conn:
            conn.execute("UPDATE tasks SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        recovered = task_store.recover_expired_leases(self.cfg)
        self.assertEqual(recovered[0]["status"], "retry_wait")
        task_store.complete_task(self.cfg, task["id"], "stale", owner="dead")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "retry_wait")
        task_store.promote_ready_tasks(self.cfg)
        claimed = task_store.claim_ready_task(self.cfg, "new")
        self.assertEqual(claimed["attempt"], 2)
        task_store.fail_task(self.cfg, task["id"], "again", owner="new")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "failed")

    def test_concurrent_claim_only_succeeds_once(self):
        self.queue(self.create())
        barrier = threading.Barrier(10)

        def claim(index):
            barrier.wait()
            return task_store.claim_ready_task(self.cfg, "owner-%s" % index)

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(claim, range(10)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(task_store.list_tasks(self.cfg, "running")[0]["attempt"], 1)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {
            "paths": {"task_db": str(self.root / "tasks.db"),
                      "tasks_output_dir": str(self.root / "tasks")},
            "tasks": {"retry_delay_seconds": 0, "max_tasks_per_tick": 10, "max_workers": 4, "notify_enabled": False},
            "guards": {"idle_wait_seconds": 1, "idle_timeout_seconds": 5},
            "agents": {
                "api": {"transport": "openai_api", "enabled": True, "model": "m"},
                "oc": {"transport": "opencode_harness", "enabled": True, "model": "m"},
                "desk": {"transport": "desktop_ui", "enabled": True, "app_name": "Gemini", "send_key": "return"},
                "desk_off": {"transport": "desktop_ui", "enabled": False, "app_name": "Gemini"},
            },
        }

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, **kwargs):
        kwargs.setdefault("assignee", "api")
        return task_store.create_task(self.cfg, "task", **kwargs)

    def test_tick_dependencies_success_and_artifact(self):
        first = self.create()
        second = self.create(dependencies=[first["id"]])
        runner = mock.Mock(side_effect=[{"ok": True, "reply": "one"}, {"ok": True, "reply": "two"}])
        report = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(len(report["executed"]), 1)
        self.assertEqual(task_store.get_task(self.cfg, first["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, second["id"])["status"], "queued")
        report = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(len(report["executed"]), 1)
        self.assertEqual(task_store.get_task(self.cfg, second["id"])["status"], "succeeded")
        self.assertEqual(runner.call_count, 2)
        task = task_store.get_task(self.cfg, second["id"])
        artifacts = task_store.list_artifacts(self.cfg, second["id"])
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(Path(artifacts[0]["path"]).read_text(encoding="utf-8"), "two\n")
        self.assertEqual(json.loads(task["result"]), {"ok": True, "reply": "two"})

    def test_tick_waits_for_approval_then_runs(self):
        task = self.create(require_approval=True)
        runner = mock.Mock(return_value={"ok": True, "reply": "approved result"})
        report = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(report["waiting_approval"], [task["id"]])
        runner.assert_not_called()
        approval = task_store.list_approvals(self.cfg, task["id"])[0]
        task_store.decide_approval(self.cfg, approval["id"], "approved")
        report = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(report["executed"][0]["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["attempt"], 1)
        runner.assert_called_once()

    def test_tick_retries_failures(self):
        task = self.create(max_attempts=2)
        runner = mock.Mock(side_effect=[{"ok": False, "error": "temporary"}, {"ok": True, "reply": "fixed"}])
        first = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(first["executed"][0]["status"], "retry_wait")
        second = task_engine.tick(self.cfg, runner=runner)
        self.assertEqual(second["executed"][0]["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["attempt"], 2)

    def test_tick_runner_exception_exhausts_attempts(self):
        task = self.create(max_attempts=1)
        report = task_engine.tick(self.cfg, runner=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(report["executed"][0]["status"], "failed")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["error"], "boom")

    def test_tick_recovers_expired_lease(self):
        task = self.create(max_attempts=2)
        task_store.promote_ready_tasks(self.cfg)
        task_store.claim_ready_task(self.cfg, "dead")
        with sqlite3.connect(str(task_store.get_task_db_path(self.cfg))) as conn:
            conn.execute("UPDATE tasks SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        report = task_engine.tick(self.cfg, runner=mock.Mock(return_value={"ok": True, "reply": "ok"}))
        self.assertEqual(report["recovered"][0]["status"], "retry_wait")
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "succeeded")

    def test_dry_run_has_no_side_effects(self):
        missing_cfg = {"paths": {"task_db": str(self.root / "absent" / "tasks.db"),
                                 "tasks_output_dir": str(self.root / "absent-output")}}
        runner = mock.Mock()
        preview = task_engine.tick(missing_cfg, dry_run=True, runner=runner)
        self.assertTrue(preview["dry_run"])
        runner.assert_not_called()
        self.assertFalse((self.root / "absent").exists())
        self.assertFalse((self.root / "absent-output").exists())
        self.create()
        db = task_store.get_task_db_path(self.cfg)
        before = db.read_bytes()
        events_before = task_store.list_events(self.cfg)
        preview = task_engine.tick(self.cfg, dry_run=True, runner=runner)
        self.assertEqual(preview["would_promote"], 1)
        self.assertEqual(preview["would_claim"], 1)
        self.assertEqual(preview["would_execute"], 1)
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(task_store.list_events(self.cfg), events_before)
        self.assertEqual(task_store.get_task(self.cfg, task_store.list_tasks(self.cfg)[0]["id"])["status"], "pending")
        self.assertFalse((self.root / "tasks").exists())

    def test_dry_run_existing_database_does_not_create_approval(self):
        task = self.create(require_approval=True)
        task_store.promote_ready_tasks(self.cfg)
        preview = task_engine.tick(self.cfg, dry_run=True, runner=mock.Mock())
        self.assertEqual(preview["would_request_approval"], 1)
        self.assertEqual(task_store.list_approvals(self.cfg), [])
        self.assertEqual(task_store.get_task(self.cfg, task["id"])["status"], "queued")

    def test_default_api_runner_arguments(self):
        task = self.create(payload={"prompt": "do work"})
        with mock.patch.object(usage_store, "call_openai_api_for_relay",
                               return_value={"ok": True, "reply": "api done"}) as call:
            report = task_engine.tick(self.cfg)
        self.assertEqual(report["executed"][0]["status"], "succeeded")
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs["agent_id"], "api")
        self.assertEqual(kwargs["user_prompt"], "do work")
        self.assertEqual(kwargs["stage"], "task::%s" % task["id"])
        self.assertEqual(kwargs["session_id"], task["id"])
        self.assertEqual(kwargs["round_num"], 1)

    def test_default_opencode_runner_arguments(self):
        task = self.create(assignee="oc", payload={"prompt": "build", "mode": "build", "workspace": str(self.root)})
        with mock.patch.object(task_engine.opencode_bridge, "run_opencode_task",
                               return_value={"ok": True, "reply": "oc done"}) as call:
            report = task_engine.tick(self.cfg)
        self.assertEqual(report["executed"][0]["status"], "succeeded")
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs["agent_id"], "oc")
        self.assertEqual(kwargs["prompt"], "build")
        self.assertEqual(kwargs["mode"], "build")
        self.assertEqual(kwargs["workspace"], str(self.root))

    def test_default_desktop_runner_dispatches_and_uses_lock(self):
        task = self.create(assignee="desk", payload={"prompt": "hello desktop"})
        with mock.patch.object(task_engine.desktop_ui, "DESKTOP_LOCK_PATH", self.root / ".desktop.lock"), \
                mock.patch.object(task_engine.desktop_ui, "wait_for_user_idle", return_value=True) as idle_mock, \
                mock.patch.object(task_engine.desktop_ui, "send_via_applescript", return_value=True) as send_mock:
            report = task_engine.tick(self.cfg)
        self.assertEqual(report["executed"][0]["status"], "succeeded")
        idle_mock.assert_called_once_with(1.0, 5.0)
        send_mock.assert_called_once()
        args = send_mock.call_args.args
        self.assertEqual(args[0], "Gemini")
        self.assertEqual(args[1], "hello desktop")
        self.assertEqual(args[2], "return")
        self.assertFalse(send_mock.call_args.kwargs["dry_run"])
        artifacts = task_store.list_artifacts(self.cfg, task["id"])
        self.assertEqual(len(artifacts), 1)
        self.assertIn("Gemini", Path(artifacts[0]["path"]).read_text(encoding="utf-8"))

    def test_default_desktop_runner_disabled_or_idle_timeout_fails(self):
        disabled_task = self.create(assignee="desk_off", payload={"prompt": "nope"})
        timeout_task = self.create(assignee="desk", max_attempts=2, payload={"prompt": "wait"})
        with mock.patch.object(task_engine.desktop_ui, "DESKTOP_LOCK_PATH", self.root / ".desktop.lock"), \
                mock.patch.object(task_engine.desktop_ui, "wait_for_user_idle", return_value=False), \
                mock.patch.object(task_engine.desktop_ui, "send_via_applescript") as send_mock:
            report = task_engine.tick(self.cfg)
        send_mock.assert_not_called()
        statuses = {item["task_id"]: item["status"] for item in report["executed"]}
        self.assertEqual(statuses[disabled_task["id"]], "failed")
        self.assertEqual(statuses[timeout_task["id"]], "retry_wait")

    def test_tick_executes_api_tasks_concurrently(self):
        t1 = self.create(assignee="api", payload={"prompt": "p1"})
        t2 = self.create(assignee="api", payload={"prompt": "p2"})
        t3 = self.create(assignee="api", payload={"prompt": "p3"})
        barrier = threading.Barrier(3)

        def parallel_runner(_cfg, task):
            barrier.wait(timeout=3.0)
            return {"ok": True, "reply": "done-" + task["id"]}

        report = task_engine.tick(self.cfg, runner=parallel_runner)
        self.assertEqual([item["task_id"] for item in report["executed"]], [t1["id"], t2["id"], t3["id"]])
        self.assertTrue(all(item["status"] == "succeeded" for item in report["executed"]))

    def test_tick_serializes_desktop_tasks_while_running_api_concurrently(self):
        d1 = self.create(assignee="desk", payload={"prompt": "d1"})
        d2 = self.create(assignee="desk", payload={"prompt": "d2"})
        a1 = self.create(assignee="api", payload={"prompt": "a1"})
        a2 = self.create(assignee="api", payload={"prompt": "a2"})

        api_barrier = threading.Barrier(2)
        desk_lock = threading.Lock()
        desk_active = 0
        desk_max_active = 0
        desktop_entered = threading.Event()
        release_desktop = threading.Event()

        def lane_runner(_cfg, task):
            nonlocal desk_active, desk_max_active
            if task["assignee"] == "desk":
                with desk_lock:
                    desk_active += 1
                    desk_max_active = max(desk_max_active, desk_active)
                desktop_entered.set()
                release_desktop.wait(timeout=3.0)
                with desk_lock:
                    desk_active -= 1
                return {"ok": True, "reply": "desk-ok"}
            # API tasks must run concurrently with each other even while desktop holds its lane.
            desktop_entered.wait(timeout=3.0)
            api_barrier.wait(timeout=3.0)
            release_desktop.set()
            return {"ok": True, "reply": "api-ok"}

        report = task_engine.tick(self.cfg, runner=lane_runner)
        self.assertEqual(desk_max_active, 1)
        self.assertEqual(len(report["executed"]), 4)
        self.assertTrue(all(item["status"] == "succeeded" for item in report["executed"]))
        self.assertEqual({item["task_id"] for item in report["executed"]},
                         {d1["id"], d2["id"], a1["id"], a2["id"]})

    def test_role_auto_routing_for_api_and_desktop_lanes(self):
        self.cfg["roles"] = {
            "preprocess_primary": "api",
            "desktop_writer": "desk",
        }
        api_task = task_store.create_task(
            self.cfg, "role-api", role="preprocess_primary", payload={"prompt": "via role"}
        )
        desk_task = task_store.create_task(
            self.cfg, "role-desk", role="desktop_writer", payload={"prompt": "via desk role"}
        )
        self.assertEqual(task_engine._task_lane(self.cfg, api_task), "api")
        self.assertEqual(task_engine._task_lane(self.cfg, desk_task), "desktop")

        with mock.patch.object(usage_store, "call_openai_api_for_relay",
                               return_value={"ok": True, "reply": "role-api-ok"}) as api_call, \
                mock.patch.object(task_engine.desktop_ui, "DESKTOP_LOCK_PATH", self.root / ".desktop.lock"), \
                mock.patch.object(task_engine.desktop_ui, "wait_for_user_idle", return_value=True), \
                mock.patch.object(task_engine.desktop_ui, "send_via_applescript", return_value=True) as send_call:
            report = task_engine.tick(self.cfg)

        self.assertEqual(len(report["executed"]), 2)
        self.assertTrue(all(item["status"] == "succeeded" for item in report["executed"]))
        self.assertEqual(api_call.call_args.kwargs["agent_id"], "api")
        self.assertEqual(api_call.call_args.kwargs["user_prompt"], "via role")
        self.assertEqual(send_call.call_args.args[0], "Gemini")
        self.assertEqual(send_call.call_args.args[1], "via desk role")

    def test_upstream_dependency_artifact_injected_into_downstream_prompt(self):
        first = task_store.create_task(
            self.cfg, "上游调研", assignee="api", payload={"prompt": "collect facts"}
        )
        second = task_store.create_task(
            self.cfg, "下游汇总", assignee="api", dependencies=[first["id"]],
            payload={"prompt": "summarize upstream"},
        )
        third = task_store.create_task(
            self.cfg, "截断测试", assignee="api", dependencies=[first["id"]],
            payload={"prompt": "short", "max_dependency_chars": 8},
        )
        fourth = task_store.create_task(
            self.cfg, "禁用注入", assignee="api", dependencies=[first["id"]],
            payload={"prompt": "plain only", "inject_dependencies": False},
        )
        task_engine.tick(self.cfg, runner=mock.Mock(return_value={"ok": True, "reply": "ALPHA_RESULT_42"}))

        captured = {}

        def fake_api(**kwargs):
            captured[kwargs["session_id"]] = kwargs["user_prompt"]
            return {"ok": True, "reply": "ok"}

        with mock.patch.object(usage_store, "call_openai_api_for_relay", side_effect=fake_api):
            report = task_engine.tick(self.cfg)

        self.assertEqual(len(report["executed"]), 3)
        self.assertIn("[上游依赖产出]", captured[second["id"]])
        self.assertIn("上游调研", captured[second["id"]])
        self.assertIn("ALPHA_RESULT_42", captured[second["id"]])
        self.assertIn("summarize upstream", captured[second["id"]])
        self.assertIn("ALPHA_RE", captured[third["id"]])
        self.assertIn("已截断", captured[third["id"]])
        self.assertEqual(captured[fourth["id"]], "plain only")

    def test_notifications_on_approval_failure_and_optional_success(self):
        approval_task = task_store.create_task(
            self.cfg, "审批任务", assignee="api", require_approval=True, payload={"prompt": "need ok"}
        )
        retry_task = task_store.create_task(
            self.cfg, "重试失败任务", assignee="api", max_attempts=2, payload={"prompt": "fail twice"}
        )
        quiet_ok = task_store.create_task(
            self.cfg, "静默成功", assignee="api", payload={"prompt": "quiet"}
        )
        loud_ok = task_store.create_task(
            self.cfg, "通知成功", assignee="api", payload={"prompt": "loud", "notify_on_success": True}
        )

        with mock.patch.object(task_engine, "_notify_hub_post", return_value=True) as notify_mock:
            task_engine.tick(self.cfg, dry_run=True)
            notify_mock.assert_not_called()

        def runner(_cfg, task):
            if task["id"] == retry_task["id"]:
                return {"ok": False, "error": "boom"}
            return {"ok": True, "reply": "done"}

        with mock.patch.object(task_engine, "_notify_hub_post", return_value=True) as notify_mock:
            task_engine.tick(self.cfg, runner=runner)
            calls_tick1 = [(c.args[1], c.args[2]) for c in notify_mock.call_args_list]
            push_keys = [body.get("dedup_key") for ep, body in calls_tick1 if ep == "/push"]
            todo_ids = [body.get("id") for ep, body in calls_tick1 if ep == "/todo"]
            self.assertIn(f"task_approval:{approval_task['id']}", push_keys)
            self.assertIn(f"task_approval_{approval_task['id']}", todo_ids)
            self.assertIn(f"task_succeeded:{loud_ok['id']}", push_keys)
            self.assertNotIn(f"task_succeeded:{quiet_ok['id']}", push_keys)
            self.assertNotIn(f"task_failed:{retry_task['id']}", push_keys)

            notify_mock.reset_mock()
            task_engine.tick(self.cfg, runner=runner)
            calls_tick2 = [(c.args[1], c.args[2]) for c in notify_mock.call_args_list]
            push_keys2 = [body.get("dedup_key") for ep, body in calls_tick2 if ep == "/push"]
            self.assertIn(f"task_failed:{retry_task['id']}", push_keys2)

    def test_upstream_failure_cascades_to_pending_descendants_and_retry_recovers(self):
        upstream = task_store.create_task(
            self.cfg, "Upstream fail", role="preprocess_primary",
            payload={"prompt": "fail me"},
        )
        mid = task_store.create_task(
            self.cfg, "Mid", role="preprocess_primary",
            dependencies=[upstream["id"]],
        )
        leaf = task_store.create_task(
            self.cfg, "Leaf", role="preprocess_primary",
            dependencies=[mid["id"]],
        )

        def fail_runner(_cfg, task):
            if task["id"] == upstream["id"]:
                return {"ok": False, "error": "upstream boom"}
            return {"ok": True, "reply": "ok"}

        task_engine.tick(self.cfg, runner=fail_runner)
        self.assertEqual(task_store.get_task(self.cfg, upstream["id"])["status"], "failed")
        self.assertEqual(task_store.get_task(self.cfg, mid["id"])["status"], "failed")
        self.assertEqual(task_store.get_task(self.cfg, leaf["id"])["status"], "failed")

        # Retrying downstream before upstream succeeds must raise ValueError
        with self.assertRaises(ValueError):
            task_store.retry_task(self.cfg, mid["id"])

        # Retrying upstream then mid & leaf should allow full recovery
        retried_up = task_store.retry_task(self.cfg, upstream["id"])
        self.assertEqual(retried_up["status"], "queued")
        self.assertEqual(retried_up["max_attempts"], 2)
        task_store.retry_task(self.cfg, mid["id"])
        task_store.retry_task(self.cfg, leaf["id"])
        task_engine.tick(self.cfg, runner=lambda _c, _t: {"ok": True, "reply": "recovered"})
        task_engine.tick(self.cfg, runner=lambda _c, _t: {"ok": True, "reply": "recovered"})
        task_engine.tick(self.cfg, runner=lambda _c, _t: {"ok": True, "reply": "recovered"})
        self.assertEqual(task_store.get_task(self.cfg, upstream["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, mid["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, leaf["id"])["status"], "succeeded")

    def test_role_fallback_switches_to_backup_agent_on_primary_failure(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["agents"]["api_a"] = {"transport": "openai_api", "model": "primary-m", "enabled": True}
        cfg["agents"]["backup_api"] = {"transport": "openai_api", "model": "backup-m", "enabled": True}
        cfg["agents"]["disabled_api"] = {"transport": "openai_api", "model": "off-m", "enabled": False}
        cfg.setdefault("roles", {})["preprocess_primary"] = ["disabled_api", "api_a", "backup_api"]

        task = task_store.create_task(
            cfg, "Fallback check", role="preprocess_primary",
            payload={"prompt": "hello"},
        )
        tried = []

        def fake_call(agent_id, **_kwargs):
            tried.append(agent_id)
            if agent_id == "api_a":
                return {"ok": False, "error": "rate limited"}
            return {"ok": True, "reply": "backup ok"}

        with mock.patch.object(task_engine.usage_store, "call_openai_api_for_relay", side_effect=fake_call):
            res = task_engine._default_runner(cfg, task)

        self.assertTrue(res["ok"])
        self.assertEqual(tried, ["api_a", "backup_api"])
        self.assertEqual(res["used_agent_id"], "backup_api")
        self.assertEqual(res["fallback_from"], "api_a")

    def test_cleanup_tasks_only_deletes_safe_terminal_tasks(self):
        done_standalone = task_store.create_task(self.cfg, "Done standalone", role="preprocess_primary")
        done_needed = task_store.create_task(self.cfg, "Done needed", role="preprocess_primary")
        active_child = task_store.create_task(
            self.cfg, "Active child", role="preprocess_primary",
            dependencies=[done_needed["id"]],
        )
        task_store.promote_ready_tasks(self.cfg)
        task_engine.tick(self.cfg, runner=lambda _c, _t: {"ok": True, "reply": "ok"})
        # Re-check: both done_standalone and done_needed succeeded; active_child is now queued
        self.assertEqual(task_store.get_task(self.cfg, done_needed["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, active_child["id"])["status"], "queued")

        deleted = task_store.cleanup_tasks(self.cfg, older_than_days=0)
        self.assertEqual(deleted, 1)
        self.assertIsNone(task_store.get_task(self.cfg, done_standalone["id"]))
        self.assertIsNotNone(task_store.get_task(self.cfg, done_needed["id"]))
        self.assertIsNotNone(task_store.get_task(self.cfg, active_child["id"]))

    def test_fast_task_promotes_downstream_before_slow_batch_peer_finishes(self):
        slow = self.create(assignee="desk", payload={"prompt": "slow desktop"})
        fast = self.create(assignee="api", payload={"prompt": "fast api"})
        child = self.create(assignee="api", dependencies=[fast["id"]], payload={"prompt": "downstream"})

        slow_entered = threading.Event()
        release_slow = threading.Event()
        promoted_while_slow_running = False
        orig_promote = task_store.promote_ready_tasks

        def tracking_promote(cfg):
            nonlocal promoted_while_slow_running
            res = orig_promote(cfg)
            if any(item["id"] == child["id"] for item in res):
                slow_row = task_store.get_task(cfg, slow["id"])
                if slow_row and slow_row["status"] == "running":
                    promoted_while_slow_running = True
                release_slow.set()
            return res

        def mixed_runner(_cfg, task):
            if task["id"] == slow["id"]:
                slow_entered.set()
                released = release_slow.wait(timeout=2.0)
                return {"ok": released, "reply": "slow-done" if released else "timed-out"}
            slow_entered.wait(timeout=2.0)
            return {"ok": True, "reply": "fast-done"}

        with mock.patch.object(task_store, "promote_ready_tasks", side_effect=tracking_promote):
            report = task_engine.tick(self.cfg, runner=mixed_runner)

        self.assertTrue(promoted_while_slow_running)
        self.assertEqual(task_store.get_task(self.cfg, fast["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, slow["id"])["status"], "succeeded")
        self.assertEqual(task_store.get_task(self.cfg, child["id"])["status"], "queued")
        self.assertIn(child["id"], [item["id"] for item in report["promoted"]])


if __name__ == "__main__":
    unittest.main()
