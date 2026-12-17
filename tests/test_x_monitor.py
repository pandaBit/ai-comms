#!/usr/bin/env python3
"""Offline tests for X monitor: no real network, database, output, or secrets."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comms_api_server  # noqa: E402
import task_scheduler  # noqa: E402
import x_monitor  # noqa: E402


class XMonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = {
            "paths": {
                "x_monitor_db": str(self.root / "data" / "x.db"),
                "x_monitor_output_dir": str(self.root / "output" / "x_monitor"),
            },
            "global_budget": {"notify_hub_port": 8721},
            "x_monitor": {
                "enabled": True,
                "provider_policy": "rsshub_first",
                "rsshub_base": "http://127.0.0.1:1200",
                "notify_on_new_post": True,
                "max_results_per_poll": 20,
            },
        }

    def test_parse_x_url(self):
        self.assertEqual(x_monitor.parse_x_url("@OpenAI"),
                         {"kind": "user_timeline", "identifier": "OpenAI"})
        self.assertEqual(x_monitor.parse_x_url("https://x.com/OpenAI"),
                         {"kind": "user_timeline", "identifier": "OpenAI"})
        self.assertEqual(x_monitor.parse_x_url("https://x.com/i/lists/123456"),
                         {"kind": "list", "identifier": "123456"})
        self.assertEqual(x_monitor.parse_x_url("https://x.com/OpenAI/status/999"),
                         {"kind": "status", "identifier": "999"})
        self.assertEqual(x_monitor.parse_x_url("https://x.com/search?q=AI%20Agent"),
                         {"kind": "search", "identifier": "AI Agent"})
        with self.assertRaises(ValueError):
            x_monitor.parse_x_url("https://example.com/OpenAI")

    def test_create_get_list_and_toggle(self):
        m = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", name="OpenAI", interval_seconds=60)
        self.assertEqual(m["kind"], "user_timeline")
        self.assertEqual(m["identifier"], "OpenAI")
        self.assertEqual(len(x_monitor.list_monitors(self.cfg)), 1)
        self.assertIsNotNone(x_monitor.get_monitor(self.cfg, m["id"]))
        x_monitor.set_monitor_enabled(self.cfg, m["id"], False)
        self.assertEqual(x_monitor.list_monitors(self.cfg, enabled_only=True), [])
        self.assertTrue(x_monitor.delete_monitor(self.cfg, m["id"]))

    def test_rsshub_feed_parse_and_author(self):
        xml = """<?xml version="1.0"?>
        <rss><channel>
          <item>
            <title>Hello X</title>
            <link>https://x.com/OpenAI/status/111</link>
            <guid>111</guid>
            <pubDate>Tue, 17 Dec 2026 09:00:00 +0000</pubDate>
            <description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description>
          </item>
          <item>
            <title>Second</title>
            <link>https://x.com/OpenAI/status/222</link>
            <guid>222</guid>
            <pubDate>Tue, 17 Dec 2026 08:00:00 +0000</pubDate>
            <description>Second post</description>
          </item>
        </channel></rss>"""
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        with mock.patch.object(x_monitor, "_http_get", return_value=(200, xml.encode("utf-8"), {})):
            posts = x_monitor.fetch_from_rsshub(self.cfg, monitor)
        self.assertEqual([p["post_id"] for p in posts], ["111", "222"])
        self.assertEqual(posts[0]["text"], "Hello world")
        self.assertEqual(posts[0]["source"], "rsshub")

    def test_rsshub_rejects_dtd(self):
        xml = b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss><channel/></rss>'
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        with mock.patch.object(x_monitor, "_http_get", return_value=(200, xml, {})):
            with self.assertRaises(RuntimeError):
                x_monitor.fetch_from_rsshub(self.cfg, monitor)

    def test_poll_dedupes_and_moves_cursor(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        posts = [
            x_monitor.normalize_post({"post_id": "222", "url": "https://x.com/OpenAI/status/222",
                                      "text": "newer", "created_at": "2026-12-17T09:00:00Z"}, "rsshub"),
            x_monitor.normalize_post({"post_id": "111", "url": "https://x.com/OpenAI/status/111",
                                      "text": "older", "created_at": "2026-12-17T08:00:00Z"}, "rsshub"),
        ]
        with mock.patch.object(x_monitor, "fetch_posts", return_value=(posts, "rsshub")), \
                mock.patch.object(x_monitor, "_notify", return_value=True):
            first = x_monitor.poll_monitor(self.cfg, monitor["id"])
            second = x_monitor.poll_monitor(self.cfg, monitor["id"])
        self.assertTrue(first["ok"])
        self.assertEqual(first["new"], 2)
        self.assertEqual(second["new"], 0)
        current = x_monitor.get_monitor(self.cfg, monitor["id"])
        self.assertEqual(current["last_seen_id"], "222")
        self.assertEqual(len(x_monitor.list_posts(self.cfg, monitor["id"])), 2)
        self.assertTrue((self.root / "output" / "x_monitor" / monitor["id"] / "latest.md").exists())
        self.assertTrue((self.root / "output" / "x_monitor" / monitor["id"] / "latest.json").exists())

    def test_provider_fallback(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", provider_policy="rsshub_first")
        posts = [x_monitor.normalize_post({"post_id": "1", "url": "https://x.com/OpenAI/status/1",
                                           "text": "x"}, "official_api")]
        def fake_rss(*args, **kwargs):
            raise RuntimeError("rss down")
        with mock.patch.object(x_monitor, "fetch_from_rsshub", side_effect=fake_rss), \
                mock.patch.object(x_monitor, "fetch_from_official_api", return_value=posts):
            result, provider = x_monitor.fetch_posts(self.cfg, monitor)
        self.assertEqual(provider, "official_api")
        self.assertEqual(result[0]["post_id"], "1")

    def test_official_api_normalization(self):
        data = {
            "data": [{
                "id": "123",
                "text": "official post",
                "author_id": "u1",
                "created_at": "2026-12-17T09:00:00.000Z",
            }],
            "includes": {"users": [{"id": "u1", "username": "OpenAI", "name": "OpenAI"}]},
        }
        with mock.patch.object(x_monitor, "_bearer_token", return_value="token"), \
                mock.patch.object(x_monitor, "_api_get_json", return_value=data):
            monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
            posts = x_monitor.fetch_from_official_api(self.cfg, monitor)
        self.assertEqual(posts[0]["post_id"], "123")
        self.assertEqual(posts[0]["author_handle"], "OpenAI")
        self.assertEqual(posts[0]["url"], "https://x.com/OpenAI/status/123")

    def test_poll_due_respects_interval(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", interval_seconds=600)
        def fake_poll(cfg, monitor_id):
            with x_monitor._connect(cfg) as conn:
                with conn:
                    conn.execute("UPDATE x_monitors SET last_poll_at=?,status='ok' WHERE id=?",
                                 (x_monitor._utc_now(), monitor_id))
            return {"ok": True}

        with mock.patch.object(x_monitor, "poll_monitor", side_effect=fake_poll) as poll:
            x_monitor.poll_due_monitors(self.cfg)
            x_monitor.poll_due_monitors(self.cfg)
        poll.assert_called_once()

    def test_official_api_status_single_post(self):
        data = {
            "data": {"id": "777", "text": "single status", "author_id": "u1",
                     "created_at": "2026-12-17T09:00:00.000Z"},
            "includes": {"users": [{"id": "u1", "username": "OpenAI", "name": "OpenAI"}]},
        }
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI/status/777")
        with mock.patch.object(x_monitor, "_bearer_token", return_value="token"), \
                mock.patch.object(x_monitor, "_api_get_json", return_value=data) as api:
            posts = x_monitor.fetch_from_official_api(self.cfg, monitor)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["post_id"], "777")
        self.assertEqual(posts[0]["url"], "https://x.com/OpenAI/status/777")
        self.assertEqual(api.call_args[0][1], "tweets/777")

    def test_cursor_never_moves_backwards(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        with x_monitor._connect(self.cfg) as conn:
            with conn:
                conn.execute("UPDATE x_monitors SET last_seen_id='300' WHERE id=?", (monitor["id"],))
        x_monitor._update_cursor(self.cfg, monitor["id"], [
            {"post_id": "111"}, {"post_id": "222"}, {"post_id": "rss_abc"},
        ])
        self.assertEqual(x_monitor.get_monitor(self.cfg, monitor["id"])["last_seen_id"], "300")
        x_monitor._update_cursor(self.cfg, monitor["id"], [{"post_id": "301"}])
        self.assertEqual(x_monitor.get_monitor(self.cfg, monitor["id"])["last_seen_id"], "301")

    def test_cursor_advances_even_when_artifact_write_fails(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        posts = [
            x_monitor.normalize_post({"post_id": "222", "url": "https://x.com/OpenAI/status/222",
                                      "text": "newer", "created_at": "2026-12-17T09:00:00Z"}, "rsshub"),
            x_monitor.normalize_post({"post_id": "111", "url": "https://x.com/OpenAI/status/111",
                                      "text": "older", "created_at": "2026-12-17T08:00:00Z"}, "rsshub"),
        ]
        with mock.patch.object(x_monitor, "fetch_posts", return_value=(posts, "rsshub")), \
                mock.patch.object(x_monitor, "write_artifacts", side_effect=RuntimeError("disk full")), \
                mock.patch.object(x_monitor, "_notify", return_value=False):
            failed = x_monitor.poll_monitor(self.cfg, monitor["id"])
        self.assertFalse(failed["ok"])
        self.assertEqual(x_monitor.get_monitor(self.cfg, monitor["id"])["last_seen_id"], "222")
        # 下一次即使这批帖子已入库（new_posts 为空），游标仍可继续前移。
        newer = x_monitor.normalize_post({"post_id": "333", "url": "https://x.com/OpenAI/status/333",
                                          "text": "newest"}, "rsshub")
        with mock.patch.object(x_monitor, "fetch_posts", return_value=([newer, posts[0]], "rsshub")), \
                mock.patch.object(x_monitor, "_notify", return_value=False):
            recovered = x_monitor.poll_monitor(self.cfg, monitor["id"])
        self.assertTrue(recovered["ok"])
        self.assertEqual(x_monitor.get_monitor(self.cfg, monitor["id"])["last_seen_id"], "333")

    def test_rsshub_rejects_utf16_dtd(self):
        xml = ('<?xml version="1.0" encoding="utf-16"?>'
               '<!DOCTYPE rss [<!ENTITY x "boom">]><rss><channel/></rss>')
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        with mock.patch.object(x_monitor, "_http_get", return_value=(200, xml.encode("utf-16"), {})):
            with self.assertRaises(RuntimeError):
                x_monitor.fetch_from_rsshub(self.cfg, monitor)

    def test_search_max_results_minimum(self):
        self.cfg["x_monitor"]["max_results_per_poll"] = 5
        search = x_monitor.create_monitor(self.cfg, "https://x.com/search?q=AI%20Agent")
        user = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI")
        def fake_api(cfg, endpoint, params, token):
            if endpoint.startswith("users/by/username/"):
                return {"data": {"id": "u1"}}
            return {"data": []}

        with mock.patch.object(x_monitor, "_bearer_token", return_value="token"), \
                mock.patch.object(x_monitor, "_api_get_json", side_effect=fake_api) as api:
            x_monitor.fetch_from_official_api(self.cfg, search)
            search_params = api.call_args[0][2]
            x_monitor.fetch_from_official_api(self.cfg, user)
            user_params = api.call_args[0][2]
        self.assertEqual(search_params["max_results"], 10)
        self.assertEqual(user_params["max_results"], 5)

    def test_url_numeric_id_validation(self):
        for bad in ("https://x.com/i/lists/abc", "https://x.com/OpenAI/lists/notanid",
                    "https://x.com/OpenAI/status/notanid"):
            with self.assertRaises(ValueError):
                x_monitor.parse_x_url(bad)
        self.assertEqual(x_monitor.parse_x_url("https://x.com/i/lists/12345"),
                         {"kind": "list", "identifier": "12345"})

    def test_rss_synthetic_ids_scoped_by_monitor(self):
        first = x_monitor.normalize_post({"post_id": "same-guid", "url": "https://example.com/a"},
                                          "rsshub", monitor_id="m1")
        second = x_monitor.normalize_post({"post_id": "same-guid", "url": "https://example.com/a"},
                                           "rsshub", monitor_id="m2")
        self.assertTrue(first["post_id"].startswith("rss_"))
        self.assertNotEqual(first["post_id"], second["post_id"])

    def test_notify_body_uses_relative_path(self):
        monitor = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", name="OpenAI")
        post = x_monitor.normalize_post({"post_id": "42", "url": "https://x.com/OpenAI/status/42",
                                         "text": "hello"}, "rsshub")
        captured = {}

        class _FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=3):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _FakeResponse()

        artifacts = {"latest_md": str(self.root / "output" / "x_monitor" / monitor["id"] / "latest.md")}
        with mock.patch.object(x_monitor.urllib.request, "urlopen", side_effect=fake_urlopen):
            notified = x_monitor._notify(self.cfg, monitor, [post], artifacts)
        self.assertTrue(notified)
        body = captured["payload"]["body"]
        self.assertIn("output/x_monitor/%s/latest.md" % monitor["id"], body)
        self.assertNotIn(str(self.root), body)

    def test_create_monitor_preserves_state_and_dedupes_url(self):
        first = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", name="A", monitor_id="fixed")
        with x_monitor._connect(self.cfg) as conn:
            with conn:
                conn.execute(
                    "UPDATE x_monitors SET last_seen_id='555',last_poll_at='2026-12-17T09:00:00+00:00',"
                    "status='error',error='boom',created_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                    (first["id"],),
                )
        updated = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", name="B",
                                           interval_seconds=120, monitor_id="fixed")
        self.assertEqual(updated["last_seen_id"], "555")
        self.assertEqual(updated["last_poll_at"], "2026-12-17T09:00:00+00:00")
        self.assertEqual(updated["status"], "error")
        self.assertEqual(updated["error"], "boom")
        self.assertEqual(updated["created_at"], "2020-01-01T00:00:00+00:00")
        self.assertEqual(updated["interval_seconds"], 120)
        self.assertEqual(updated["name"], "B")
        repeated = x_monitor.create_monitor(self.cfg, "https://x.com/OpenAI", name="C")
        self.assertEqual(repeated["id"], "fixed")
        self.assertEqual(repeated["last_seen_id"], "555")
        self.assertEqual(len(x_monitor.list_monitors(self.cfg)), 1)


class XScheduleTests(unittest.TestCase):
    def test_run_schedule_with_x_monitor_template(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = {
                "paths": {
                    "x_monitor_db": str(root / "x.db"),
                    "x_monitor_output_dir": str(root / "output"),
                },
                "global_budget": {"notify_hub_port": 8721},
                "x_monitor": {"enabled": True},
            }
            sched = task_scheduler.create_schedule(
                cfg, "x-openai", "interval", interval_seconds=600,
                task_title="抓 OpenAI 最新帖子", prompt="https://x.com/OpenAI",
                workflow_template="x_monitor_poll",
            )
            with mock.patch.object(x_monitor, "fetch_posts", return_value=([], "rsshub")), \
                    mock.patch.object(x_monitor, "_notify", return_value=False):
                result = task_scheduler.run_schedule_now(cfg, sched["id"])
            self.assertEqual(result["kind"], "x_monitor")
            self.assertIn("result", result)


class XAPITests(unittest.TestCase):
    class _Handler:
        def __init__(self):
            self.code = None
            self.payload = None

        def _send_json(self, code, payload):
            self.code = code
            self.payload = payload

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = {
            "paths": {
                "x_monitor_db": str(self.root / "x.db"),
                "x_monitor_output_dir": str(self.root / "output"),
            },
            "global_budget": {"notify_hub_port": 8721},
            "x_monitor": {"enabled": True},
        }

    def test_api_create_list_and_poll(self):
        with mock.patch.object(comms_api_server.store, "load_config", return_value=self.cfg), \
                mock.patch.object(x_monitor, "fetch_posts", return_value=([], "rsshub")):
            handler = self._Handler()
            comms_api_server._dispatch_x_post(
                handler, "/api/x/monitors/create",
                {"url": "https://x.com/OpenAI", "interval_seconds": 600},
            )
            self.assertEqual(handler.code, 200)
            monitor_id = handler.payload["monitor"]["id"]

            handler = self._Handler()
            comms_api_server._dispatch_x_get(handler, "/api/x/monitors", {})
            self.assertEqual(handler.code, 200)
            self.assertEqual(len(handler.payload["monitors"]), 1)

            handler = self._Handler()
            comms_api_server._dispatch_x_post(
                handler, "/api/x/monitors/%s/poll_now" % monitor_id, {},
            )
            self.assertEqual(handler.code, 200)
            self.assertTrue(handler.payload["result"]["ok"])

    def test_api_pause_resume_missing_returns_404(self):
        with mock.patch.object(comms_api_server.store, "load_config", return_value=self.cfg):
            for action in ("pause", "resume"):
                handler = self._Handler()
                comms_api_server._dispatch_x_post(
                    handler, "/api/x/monitors/does-not-exist/%s" % action, {},
                )
                self.assertEqual(handler.code, 404)
                self.assertFalse(handler.payload["ok"])

    def test_api_create_clamps_interval(self):
        with mock.patch.object(comms_api_server.store, "load_config", return_value=self.cfg):
            handler = self._Handler()
            comms_api_server._dispatch_x_post(
                handler, "/api/x/monitors/create",
                {"url": "https://x.com/OpenAI", "interval_seconds": 99999999},
            )
            self.assertEqual(handler.code, 200)
            self.assertEqual(handler.payload["monitor"]["interval_seconds"], 86400)


if __name__ == "__main__":
    unittest.main()
