#!/usr/bin/env python3
"""Offline unit tests for iMessage Steward long-term memory."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import imessage_steward as stw


class TestStewardMemories(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "notify.db"

    def tearDown(self):
        self._tmp.cleanup()

    def test_upsert_dedup_and_delete(self):
        r1 = stw.upsert_steward_memory(
            content="以后周报只发核心结论",
            category="rule",
            memory_key="weekly_report_style",
            source_channel="app",
            db_path=self.db_path,
        )
        self.assertTrue(r1["ok"])
        m1 = r1["memory"]
        self.assertEqual(m1["category"], "rule")
        self.assertEqual(m1["memory_key"], "weekly_report_style")

        # Same key updates in place instead of duplicating
        r2 = stw.upsert_steward_memory(
            content="以后周报只发3条核心结论",
            category="rule",
            memory_key="weekly_report_style",
            source_channel="imessage",
            db_path=self.db_path,
        )
        self.assertTrue(r2["ok"])
        mems = stw.list_steward_memories(db_path=self.db_path)
        self.assertEqual(len(mems), 1)
        self.assertEqual(mems[0]["content"], "以后周报只发3条核心结论")
        self.assertEqual(mems[0]["source_channel"], "imessage")

        # Add a second memory without explicit key (hash key)
        r3 = stw.upsert_steward_memory(
            content="用户常用美西时间",
            category="fact",
            db_path=self.db_path,
        )
        self.assertTrue(r3["ok"])
        mems = stw.list_steward_memories(db_path=self.db_path)
        self.assertEqual(len(mems), 2)

        # Delete single
        del_one = stw.delete_steward_memory(memory_id=mems[0]["id"], db_path=self.db_path)
        self.assertEqual(del_one["deleted"], 1)
        self.assertEqual(len(stw.list_steward_memories(db_path=self.db_path)), 1)

        # Clear all
        del_all = stw.delete_steward_memory(clear_all=True, scope="all", db_path=self.db_path)
        self.assertEqual(del_all["deleted"], 1)
        self.assertEqual(len(stw.list_steward_memories(db_path=self.db_path)), 0)

    def test_handle_turn_injects_and_extracts_memories(self):
        stw.upsert_steward_memory(
            content="称呼我为用户，回复尽量简短",
            category="preference",
            memory_key="address_style",
            db_path=self.db_path,
        )

        captured_prompts = []

        def fake_completion(payload):
            captured_prompts.append(payload["messages"][0]["content"])
            return json.dumps(
                {
                    "action": "direct_reply",
                    "reply_to_user": "好的，以后晚上10点后不打扰您。",
                    "memory_updates": [
                        {
                            "key": "quiet_hours",
                            "category": "rule",
                            "content": "晚上10点后非紧急消息不要发 iMessage 打扰",
                        }
                    ],
                },
                ensure_ascii=False,
            )

        fake_cfg = dict(stw.DEFAULT_STEWARD_CONFIG)
        fake_cfg["auto_memory_enabled"] = True
        fake_cfg["sync_app_to_imessage"] = False

        with mock.patch.object(stw, "get_steward_config", return_value=fake_cfg):
            res = stw.handle_steward_turn(
                text="记住，晚上10点后非紧急别发 iMessage 吵我",
                channel="app",
                sync_to_imessage=False,
                db_path=self.db_path,
                completion_fn=fake_completion,
            )

        self.assertTrue(res["ok"])
        self.assertIn("称呼我为用户，回复尽量简短", captured_prompts[0])
        self.assertEqual(len(res["memory_updates_saved"]), 1)

        mems = stw.list_steward_memories(db_path=self.db_path)
        keys = {m["memory_key"] for m in mems}
        self.assertIn("address_style", keys)
        self.assertIn("quiet_hours", keys)

        # When auto_memory_enabled=False, memory_updates should not be saved
        fake_cfg_off = dict(fake_cfg)
        fake_cfg_off["auto_memory_enabled"] = False

        def fake_completion_off(_payload):
            return json.dumps(
                {
                    "action": "direct_reply",
                    "reply_to_user": "收到",
                    "memory_updates": [
                        {"key": "should_skip", "category": "fact", "content": "不应自动保存"}
                    ],
                },
                ensure_ascii=False,
            )

        with mock.patch.object(stw, "get_steward_config", return_value=fake_cfg_off):
            res2 = stw.handle_steward_turn(
                text="测试关闭自动记忆",
                channel="app",
                sync_to_imessage=False,
                db_path=self.db_path,
                completion_fn=fake_completion_off,
            )

        self.assertEqual(res2["memory_updates_saved"], [])
        keys_after = {m["memory_key"] for m in stw.list_steward_memories(db_path=self.db_path)}
        self.assertNotIn("should_skip", keys_after)

    def test_clear_chats_preserves_memories(self):
        stw.upsert_steward_memory(
            content="重要长期规则",
            category="rule",
            memory_key="keep_me",
            db_path=self.db_path,
        )
        with stw.ensure_steward_db(self.db_path) as conn:
            conn.execute(
                "INSERT INTO steward_chats(created_at, role, channel, text) VALUES('2026-12-16T00:00:00+08:00', 'user', 'app', 'hi')"
            )

        with mock.patch.object(stw, "update_steward_config", return_value=dict(stw.DEFAULT_STEWARD_CONFIG)):
            cleared = stw.clear_steward_chats(mode="all", db_path=self.db_path)

        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["deleted"], 1)
        mems = stw.list_steward_memories(db_path=self.db_path)
        self.assertEqual(len(mems), 1)
        self.assertEqual(mems[0]["memory_key"], "keep_me")


if __name__ == "__main__":
    unittest.main()
