#!/usr/bin/env python3
"""Isolated task_engine/legacy relay integration tests using temporary paths."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ai_relay as relay  # noqa: E402


class TaskRelayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state.json"
        self.signal = self.root / "signal" / "trigger.json"
        self.task_db = self.root / "data" / "task_state.db"
        self.task_output = self.root / "output" / "tasks"
        self.cfg = {
            "paths": {
                "signal_file": str(self.signal),
                "pause_file": str(self.root / "PAUSE"),
                "project_root": str(self.root),
                "output_dir": str(self.root / "output"),
                "sessions_dir": str(self.root / "sessions"),
                "usage_db": str(self.root / "usage.db"),
                "task_db": str(self.task_db),
                "tasks_output_dir": str(self.task_output),
            },
            "agents": {
                "api": {"transport": "openai_api", "enabled": True, "model": "test-model"},
            },
            "guards": {
                "api_max_rounds": 2,
                "max_rounds": 2,
                "semantic_dedup_seconds": 1800,
                "cooldown_seconds": 0,
                "idle_wait_seconds": 0,
                "idle_timeout_seconds": 0,
            },
            "tasks": {
                "enabled": False,
                "max_tasks_per_tick": 4,
                "retry_delay_seconds": 0,
            },
        }
        for name, value in (
            ("RELAY_DIR", self.root),
            ("LOG_PATH", self.root / "relay.log"),
            ("DISPATCH_LOCK_PATH", self.root / ".dispatch.lock"),
            ("DESKTOP_LOCK_PATH", self.root / ".desktop.lock"),
        ):
            patcher = mock.patch.object(relay, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        api_result = {
            "ok": True, "status": "PASS", "summary": "ok", "reply": "reply",
            "prompt_tokens": 0, "completion_tokens": 0, "actual_cost_cny": 0.0,
        }
        patcher = mock.patch.object(
            relay.usage_store, "call_openai_api_for_relay", return_value=api_result)
        self.api_call = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(relay, "notify")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _payload(self, event_id="evt-task-integration"):
        return {
            "event_id": event_id,
            "status": "ACTIVE",
            "from": "desktop",
            "target": "api",
            "stage": "stage",
            "phase": "request",
            "round": 1,
            "summary": "legacy work",
        }

    def _report(self, queued=0):
        return {"summary": {"by_status": {"queued": queued}}}

    def test_enabled_calls_tick_after_dispatch(self):
        self.cfg["tasks"]["enabled"] = True
        with mock.patch.object(relay.task_engine, "tick", return_value=self._report()) as tick:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        tick.assert_called_once_with(self.cfg, dry_run=False)

    def test_disabled_does_not_call_tick(self):
        with mock.patch.object(relay.task_engine, "tick") as tick:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        tick.assert_not_called()

    def test_missing_tasks_config_defaults_to_disabled(self):
        del self.cfg["tasks"]
        with mock.patch.object(relay.task_engine, "tick") as tick:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        tick.assert_not_called()

    def test_dry_run_uses_read_only_tick_without_database_or_artifacts(self):
        self.cfg["tasks"]["enabled"] = True
        with mock.patch.object(
                relay.task_engine, "tick", wraps=relay.task_engine.tick) as tick:
            self.assertEqual(relay.dispatch_loop(
                self.cfg, dry_run=True, state_path=self.state), 0)
        tick.assert_called_once_with(self.cfg, dry_run=True)
        self.assertFalse(self.task_db.exists())
        self.assertFalse(self.task_output.exists())
        self.assertFalse((self.signal.parent / ".wake").exists())
        self.assertFalse(self.state.exists())

    def test_tick_exception_does_not_affect_legacy_result(self):
        self.cfg["tasks"]["enabled"] = True
        job = relay.enqueue_event(self._payload(), self.cfg)
        with mock.patch.object(
                relay.task_engine, "tick", side_effect=RuntimeError("tick boom")), \
                mock.patch.object(relay, "log") as log:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 1)
        self.assertFalse(job.exists())
        self.assertEqual(len(list((self.signal.parent / "done").glob("*.json"))), 1)
        self.api_call.assert_called_once()
        self.assertTrue(any("task_engine.tick failed: tick boom" in call.args[0]
                            for call in log.call_args_list))

    def test_queued_remainder_pokes_wake_without_changing_legacy_count(self):
        self.cfg["tasks"]["enabled"] = True
        relay.enqueue_event(self._payload(), self.cfg)
        with mock.patch.object(
                relay.task_engine, "tick", return_value=self._report(queued=2)), \
                mock.patch.object(relay, "_poke_task_wake") as poke:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 1)
        poke.assert_called_once_with(self.cfg)

    def test_task_wake_is_atomic_and_uses_signal_directory(self):
        with mock.patch.object(relay.os, "replace", wraps=relay.os.replace) as replace:
            wake = relay._poke_task_wake(self.cfg)
        self.assertEqual(wake, (self.signal.parent / ".wake").resolve())
        self.assertEqual(wake.read_text(encoding="utf-8"), "tasks\n")
        replace.assert_called_once()
        source = Path(replace.call_args.args[0])
        self.assertEqual(source.parent, self.signal.parent.resolve())
        self.assertTrue(source.name.startswith(".wake.tasks."))
        self.assertFalse(source.exists())
        self.assertEqual(list(self.signal.parent.glob(".wake.tasks.*.tmp")), [])

    def test_legacy_trigger_ingest_remains_compatible_with_tasks(self):
        self.cfg["tasks"]["enabled"] = True
        relay.save_json_atomic(self.signal, self._payload("legacy-trigger"))
        with mock.patch.object(relay.task_engine, "tick", return_value=self._report()):
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 1)
        self.assertFalse(self.signal.exists())
        done = list((self.signal.parent / "done").glob("*.json"))
        self.assertEqual(len(done), 1)
        self.assertEqual(json.loads(done[0].read_text(encoding="utf-8"))["event_id"],
                         "legacy-trigger")
        self.assertTrue(self.state.exists())

    def test_dependency_chain_drains_across_bounded_ticks_in_one_dispatch(self):
        self.cfg["tasks"]["enabled"] = True
        self.cfg["tasks"]["max_ticks_per_dispatch"] = 4
        reports = [
            {"executed": [{"task_id": "t1", "status": "succeeded"}],
             "summary": {"by_status": {"queued": 1}}},
            {"executed": [{"task_id": "t2", "status": "succeeded"}],
             "summary": {"by_status": {"queued": 0}}},
        ]
        with mock.patch.object(relay.task_engine, "tick", side_effect=reports) as tick, \
                mock.patch.object(relay, "_poke_task_wake") as poke:
            self.assertEqual(relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        self.assertEqual(tick.call_count, 2)
        poke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
