#!/usr/bin/env python3
"""Offline task API/CLI tests: temporary SQLite only, no running service."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comms_api_server as api  # noqa: E402
import task_cli  # noqa: E402
import task_store  # noqa: E402


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {"paths": {"task_db": str(self.root / "tasks.db")}}
        self.config_patch = mock.patch.object(api.store, "load_config", return_value=self.cfg)
        self.config_patch.start()
        self.wake_patch = mock.patch.object(api, "_poke_relay_wake")
        self.wake = self.wake_patch.start()

    def tearDown(self):
        self.wake_patch.stop()
        self.config_patch.stop()
        self.tmp.cleanup()

    def request(self, method, path, body=None, raw=None):
        handler = api.ApiHandler.__new__(api.ApiHandler)
        handler.path = path
        handler.headers = {}
        if raw is not None:
            payload = raw
        elif body is not None:
            payload = json.dumps(body).encode("utf-8")
        else:
            payload = b""
        handler.headers["Content-Length"] = str(len(payload))
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        handler._response_started = False
        handler._send_json = mock.Mock()
        getattr(handler, "do_" + method)()
        handler._send_json.assert_called_once()
        return handler._send_json.call_args.args

    def create(self, title="hello", **kwargs):
        status, result = self.request("POST", "/api/tasks/create", {"title": title, **kwargs})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        return result["task"]

    def test_create_query_parsing_get_events_artifacts_and_summary(self):
        task = self.create(description="world", role="dev", assignee="api", priority=3,
                           require_approval=True, max_attempts=2,
                           dependencies=[], payload={"x": 1})
        task_store.record_artifact(self.cfg, task["id"], "/tmp/result.md")
        self.wake.assert_called_once_with()
        status, result = self.request("GET", f"/api/tasks/{task['id']}")
        self.assertEqual((status, result["task"]["payload"]), (200, {"x": 1}))
        status, result = self.request("GET", "/api/tasks?status=pending&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in result["tasks"]], [task["id"]])
        status, result = self.request("GET", f"/api/tasks/{task['id']}/events?limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 1)
        self.assertEqual(result["events"][0]["event_type"], "created")
        status, result = self.request("GET", f"/api/tasks/{task['id']}/artifacts")
        self.assertEqual(status, 200)
        self.assertEqual(result["artifacts"][0]["path"], "/tmp/result.md")
        status, result = self.request("GET", "/api/tasks/summary")
        self.assertEqual(status, 200)
        self.assertEqual(result["summary"]["total"], 1)
        self.assertEqual(result["summary"]["by_status"]["pending"], 1)

    def test_pause_resume_cancel(self):
        task = self.create()
        task_id = task["id"]
        for action, expected in (("pause", "paused"), ("resume", "queued"), ("cancel", "cancelled")):
            with self.subTest(action=action):
                status, result = self.request("POST", f"/api/tasks/{task_id}/{action}", {})
                self.assertEqual(status, 200)
                self.assertEqual(result["task"]["status"], expected)
        self.assertEqual(self.wake.call_count, 4)

    def test_approval_list_approve_and_reject(self):
        approved = self.create("approve", require_approval=True)
        rejected = self.create("reject", require_approval=True)
        by_task = {
            task["id"]: task_store.create_approval(self.cfg, task["id"])
            for task in (approved, rejected)
        }
        status, result = self.request("GET", "/api/approvals?status=pending&task_id=" + approved["id"])
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in result["approvals"]], [by_task[approved["id"]]["id"]])
        task_store.promote_ready_tasks(self.cfg)
        approved_claim = task_store.claim_ready_task(self.cfg, "test-owner")
        rejected_claim = task_store.claim_ready_task(self.cfg, "test-owner")
        self.assertEqual(approved_claim["id"], approved["id"])
        self.assertEqual(rejected_claim["id"], rejected["id"])
        task_store.request_approval(self.cfg, approved["id"])
        task_store.request_approval(self.cfg, rejected["id"])
        status, result = self.request(
            "POST", f"/api/approvals/{by_task[approved['id']]['id']}/approve", {"note": "ok"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["approval"]["status"], "approved")
        self.assertEqual(task_store.get_task(self.cfg, approved["id"])["status"], "queued")
        status, result = self.request(
            "POST", f"/api/approvals/{by_task[rejected['id']]['id']}/reject", {"note": "no"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["approval"]["status"], "rejected")
        self.assertEqual(task_store.get_task(self.cfg, rejected["id"])["status"], "failed")
        status, result = self.request("GET", "/api/approvals?status=all")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["approvals"]), 2)

    def test_error_responses(self):
        cases = [
            ("POST", "/api/tasks/create", {}, 400),
            ("POST", "/api/tasks/create", {"title": "bad", "max_attempts": 0}, 400),
            ("POST", "/api/tasks/create", {"title": "bad", "dependencies": ["missing"]}, 400),
            ("POST", "/api/tasks/create", {"title": "bad", "payload": []}, 400),
            ("POST", "/api/tasks/create", {"title": "bad", "priority": "high"}, 400),
            ("GET", "/api/tasks?status=bogus", None, 400),
            ("GET", "/api/tasks?limit=nope", None, 400),
            ("GET", "/api/tasks/missing", None, 404),
            ("GET", "/api/tasks/missing/events?limit=5", None, 404),
            ("POST", "/api/tasks/missing/pause", {}, 404),
            ("POST", "/api/approvals/missing/approve", {}, 409),
            ("GET", "/api/unknown", None, 404),
        ]
        for method, path, body, expected in cases:
            with self.subTest(method=method, path=path, body=body):
                status, result = self.request(method, path, body)
                self.assertEqual(status, expected)
                self.assertFalse(result["ok"])
                self.assertIn("error", result)
        self.wake.assert_not_called()

    def test_post_requires_json_object(self):
        for raw in (b"", b"[]", b"null", b"{bad"):
            with self.subTest(raw=raw):
                status, result = self.request("POST", "/api/tasks/create", raw=raw)
                self.assertEqual(status, 400)
                self.assertFalse(result["ok"])

    def test_wake_failure_does_not_break_success(self):
        self.wake_patch.stop()
        with mock.patch.object(api, "_active_relay_dir", side_effect=OSError("read only")), \
                mock.patch.object(api.logger, "exception") as log:
            status, result = self.request("POST", "/api/tasks/create", {"title": "still ok"})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        log.assert_called_once()

    def test_poke_relay_wake_atomically_writes_timestamp(self):
        self.wake_patch.stop()
        signal = self.root / "relay" / "signal"
        signal.mkdir(parents=True)
        (signal / ".wake").write_text("old\n", encoding="utf-8")
        with mock.patch.object(api, "_active_relay_dir", return_value=self.root / "relay"), \
                mock.patch.object(api.store, "now_iso", return_value="2026-12-16T00:00:00+00:00"):
            api._poke_relay_wake()
        self.assertEqual((signal / ".wake").read_text(encoding="utf-8"),
                         "2026-12-16T00:00:00+00:00\n")
        self.assertEqual(list(signal.glob("*.tmp")), [])

    def test_poke_relay_wake_logs_failure(self):
        self.wake_patch.stop()
        with mock.patch.object(api, "_active_relay_dir", side_effect=OSError("bad")), \
                mock.patch.object(api.logger, "exception") as log:
            api._poke_relay_wake()
        log.assert_called_once()


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"ok": true, "task": {"id": "task_1"}}'


class TaskCliTests(unittest.TestCase):
    def test_run_with_prompt_and_url_port_override(self):
        with mock.patch.object(task_cli.urllib.request, "urlopen", return_value=FakeResponse()) as open_url, \
                mock.patch("builtins.print"):
            code = task_cli.main(["--url", "http://localhost:8722/base", "--port", "9000",
                                  "run", "write a report"])
        self.assertEqual(code, 0)
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:9000/base/api/tasks/create")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data)["title"], "write a report")

    def test_run_with_title_and_non_2xx_exit(self):
        with mock.patch.object(task_cli.urllib.request, "urlopen", return_value=FakeResponse()) as open_url, \
                mock.patch("builtins.print"):
            self.assertEqual(task_cli.main(["run", "--title", "report"]), 0)
        self.assertEqual(json.loads(open_url.call_args.args[0].data)["title"], "report")
        error = urllib.error.HTTPError("http://127.0.0.1", 400, "bad", {},
                                       io.BytesIO(b'{"ok": false, "error": "bad"}'))
        with mock.patch.object(task_cli.urllib.request, "urlopen", side_effect=error), \
                mock.patch("builtins.print"):
            self.assertEqual(task_cli.main(["task", "list"]), 1)

    def test_connection_error_exit(self):
        with mock.patch.object(task_cli.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("offline")), \
                mock.patch("builtins.print"):
            self.assertEqual(task_cli.main(["summary"]), 1)

    def test_run_requires_prompt_or_title(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as raised:
            task_cli.main(["run"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
