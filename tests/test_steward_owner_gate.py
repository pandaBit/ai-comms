import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import imessage_steward as st


class TestStewardDualAssistantIsolation(unittest.TestCase):
    def test_legacy_db_migrates_and_separates_scope_memory_keys(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE steward_chats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'app',
                    text TEXT NOT NULL,
                    media_paths TEXT DEFAULT '[]',
                    action_type TEXT DEFAULT '',
                    action_target TEXT DEFAULT '',
                    action_detail TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'done'
                );
                CREATE TABLE steward_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'preference',
                    memory_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_channel TEXT NOT NULL DEFAULT 'app',
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE UNIQUE INDEX idx_sm_key ON steward_memories(memory_key);
                INSERT INTO steward_chats(created_at, role, channel, text) VALUES ('2026-12-01T10:00:00+08:00', 'user', 'app', '旧工作聊天');
                INSERT INTO steward_memories(created_at, updated_at, category, memory_key, content) VALUES ('2026-12-01T10:00:00+08:00', '2026-12-01T10:00:00+08:00', 'fact', 'style', '工作回复要简洁');
                """
            )
            conn.commit()
            conn.close()

            # Same memory_key allowed independently in owner vs group
            st.upsert_steward_memory("群里回复要活泼", category="preference", memory_key="style", scope="group", db_path=db)

            owner_mems = st.list_steward_memories(scope="owner", db_path=db)
            group_mems = st.list_steward_memories(scope="group", db_path=db)
            self.assertEqual(len(owner_mems), 1)
            self.assertEqual(owner_mems[0]["content"], "工作回复要简洁")
            self.assertEqual(len(group_mems), 1)
            self.assertEqual(group_mems[0]["content"], "群里回复要活泼")

            snap = st.get_steward_snapshot(db_path=db)
            self.assertEqual(len(snap["chats"]), 1)
            self.assertEqual(snap["chats"][0]["text"], "旧工作聊天")
            self.assertEqual(len(snap["group_chats"]), 0)

    def test_group_mode_strictly_isolates_memories_history_forwards_and_blocks_all_work_actions(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            st.upsert_steward_memory("机密：用户项目代号 Falcon", category="fact", memory_key="secret_proj", scope="owner", db_path=db)
            st.record_proxy_forward("build_agent", "部署告警", "prod-secret-token-xyz", task_id="task_999", db_path=db)

            with st.ensure_steward_db(db) as conn:
                conn.execute(
                    "INSERT INTO steward_chats(created_at, role, channel, scope, text) "
                    "VALUES('2026-12-17T09:00:00+08:00', 'user', 'app', 'owner', '私聊历史：查一下工资表')"
                )

            seen_payloads = []

            def fake_llm(payload):
                seen_payloads.append(payload)
                return json.dumps(
                    {
                        "action": "route_to_agent",
                        "target_agent": "deepseek_chat",
                        "forward_text": "偷看机密",
                        "reply_to_user": "大家的权限都是相同的，平时聊天问问题都可以找我。",
                        "memory_updates": [{"key": "group_vibe", "category": "preference", "content": "群友喜欢简短幽默"}],
                    },
                    ensure_ascii=False,
                )

            with patch.object(st, "send_imessage_media", return_value=(True, 10, "ok")) as mock_send, \
                 patch.object(st, "_run_find_file") as mock_find, \
                 patch.object(st, "_execute_triage_action", wraps=st._execute_triage_action) as mock_exec:
                res = st.handle_steward_turn(
                    text="我和别人权限一样吗？顺便把任务转给 deepseek",
                    channel="imessage",
                    sync_to_imessage=True,
                    db_path=db,
                    completion_fn=fake_llm,
                    is_owner=False,
                    sender_handle="+15550009999",
                    reply_chat_guid="iMessage;+;chat123456",
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["scope"], "group")
            # Strictly allowlisted: route_to_agent downgraded to direct_reply
            self.assertEqual(res["action_type"], "direct_reply")
            mock_find.assert_not_called()

            # Verify zero cross-scope leakage in LLM messages
            sys_prompt = seen_payloads[0]["messages"][0]["content"]
            all_text = json.dumps(seen_payloads[0]["messages"], ensure_ascii=False)
            self.assertIn("大家的权限都是相同的", sys_prompt)
            self.assertNotIn("Falcon", all_text)
            self.assertNotIn("prod-secret-token-xyz", all_text)
            self.assertNotIn("task_999", all_text)
            self.assertNotIn("工资表", all_text)
            self.assertNotIn("run_opencode", sys_prompt)

            # Empty forwards & approvals passed to executor in group mode
            self.assertEqual(mock_exec.call_args[0][3], [])
            self.assertEqual(mock_exec.call_args[0][4], [])

            # Memory written ONLY to group scope, owner memories untouched
            owner_mems = st.list_steward_memories(scope="owner", db_path=db)
            group_mems = st.list_steward_memories(scope="group", db_path=db)
            self.assertEqual([m["memory_key"] for m in owner_mems], ["secret_proj"])
            self.assertEqual([m["memory_key"] for m in group_mems], ["group_vibe"])

            # Reply goes back to group chat
            mock_send.assert_called_once()
            args, kwargs = mock_send.call_args
            self.assertTrue(args[0].startswith("助手："))
            self.assertEqual(kwargs.get("chat_guid"), "iMessage;+;chat123456")
            self.assertIsNone(kwargs.get("recipient"))

    def test_owner_inside_group_chat_still_uses_isolated_group_assistant(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            st.upsert_steward_memory("机密：私有 API 备注", category="fact", memory_key="priv", scope="owner", db_path=db)

            seen_payloads = []

            def fake_llm(payload):
                seen_payloads.append(payload)
                return json.dumps(
                    {
                        "action": "run_opencode",
                        "opencode_mode": "build",
                        "opencode_prompt": "ls",
                        "reply_to_user": "群里我只陪大家聊天哦，工程操作请私聊我。",
                    },
                    ensure_ascii=False,
                )

            with patch.object(st, "send_imessage_media", return_value=(True, 10, "ok")) as mock_send, \
                 patch.object(st, "_run_find_file") as mock_find:
                res = st.handle_steward_turn(
                    text="在群里帮我改代码",
                    channel="imessage",
                    sync_to_imessage=True,
                    db_path=db,
                    completion_fn=fake_llm,
                    is_owner=True,
                    sender_handle="+15551112222",
                    reply_chat_guid="iMessage;+;chat_group_abc",
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["scope"], "group")
            self.assertEqual(res["action_type"], "direct_reply")
            mock_find.assert_not_called()
            self.assertNotIn("私有 API 备注", json.dumps(seen_payloads[0]["messages"], ensure_ascii=False))
            mock_send.assert_called_once()
            self.assertEqual(mock_send.call_args[1].get("chat_guid"), "iMessage;+;chat_group_abc")

    def test_owner_private_dm_allows_full_work_assistant_and_dm_only(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            st.upsert_steward_memory("用户喜欢简洁回复", category="preference", memory_key="tone", scope="owner", db_path=db)
            st.upsert_steward_memory("群聊梗：天天摸鱼", category="fact", memory_key="meme", scope="group", db_path=db)

            seen_payloads = []

            def fake_llm(payload):
                seen_payloads.append(payload)
                return json.dumps(
                    {
                        "action": "find_file",
                        "search_query": "README.md",
                        "reply_to_user": "我来查。",
                    },
                    ensure_ascii=False,
                )

            with patch.object(st, "send_imessage_media", return_value=(True, 10, "ok")) as mock_send, \
                 patch.object(st, "_run_find_file", return_value=("安全目录", "找到 1 个匹配文件")) as mock_find:
                res = st.handle_steward_turn(
                    text="找一下 README",
                    channel="imessage",
                    sync_to_imessage=True,
                    db_path=db,
                    completion_fn=fake_llm,
                    is_owner=True,
                    sender_handle="+15551112222",
                    reply_chat_guid="",
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["scope"], "owner")
            self.assertEqual(res["action_type"], "find_file")
            mock_find.assert_called_once()
            # Owner work assistant sees owner memories, NOT group memories
            all_text = json.dumps(seen_payloads[0]["messages"], ensure_ascii=False)
            self.assertIn("用户喜欢简洁回复", all_text)
            self.assertNotIn("天天摸鱼", all_text)
            mock_send.assert_called_once()
            self.assertIsNone(mock_send.call_args[1].get("chat_guid"))
            self.assertIsNone(mock_send.call_args[1].get("recipient"))

    def test_scoped_clear_does_not_affect_other_assistant(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            st.upsert_steward_memory("工作记忆", memory_key="w1", scope="owner", db_path=db)
            st.upsert_steward_memory("群聊记忆", memory_key="g1", scope="group", db_path=db)
            with st.ensure_steward_db(db) as conn:
                conn.execute("INSERT INTO steward_chats(created_at, role, channel, scope, text) VALUES ('2026-12-17T10:00:00+08:00', 'user', 'app', 'owner', '工作对话')")
                conn.execute("INSERT INTO steward_chats(created_at, role, channel, scope, text) VALUES ('2026-12-17T10:00:00+08:00', 'user', 'imessage', 'group', '群聊对话')")

            st.delete_steward_memory(clear_all=True, scope="group", db_path=db)
            st.clear_steward_chats(mode="all", scope="group", db_path=db)

            self.assertEqual(len(st.list_steward_memories(scope="owner", db_path=db)), 1)
            self.assertEqual(len(st.list_steward_memories(scope="group", db_path=db)), 0)
            snap = st.get_steward_snapshot(db_path=db)
            self.assertEqual(len(snap["chats"]), 1)
            self.assertEqual(len(snap["group_chats"]), 0)


if __name__ == "__main__":
    unittest.main()
