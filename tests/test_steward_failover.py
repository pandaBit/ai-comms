import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import imessage_steward as st


class TestStewardFailover(unittest.TestCase):
    def _cfg(self):
        return {
            "roles": {
                "boss_reply_assistant": ["bailian_qwen", "deepseek_chat", "zhipu_glm"],
            },
            "agents": {
                "desktop_a": {"transport": "desktop_ui", "enabled": True},
                "bailian_qwen": {"transport": "openai_api", "enabled": True, "fallback_agent_id": "kimi_audit"},
                "deepseek_chat": {"transport": "openai_api", "enabled": True},
                "zhipu_glm": {"transport": "openai_api", "enabled": True},
                "kimi_audit": {"transport": "openai_api", "enabled": True},
                "disabled_one": {"transport": "openai_api", "enabled": False},
                "extra_ok": {"transport": "openai_api", "enabled": True},
            },
        }

    def test_candidate_order_and_filtering(self):
        with patch.object(st, "_load_relay_config", return_value=self._cfg()):
            cands = st.pick_steward_model_candidates({"model_agent_id": "bailian_qwen"})
        self.assertEqual(
            cands,
            ["bailian_qwen", "deepseek_chat", "zhipu_glm", "kimi_audit", "extra_ok"],
        )

    def test_handle_steward_turn_fails_over_to_second_model(self):
        seen = []

        def fake_completion(payload):
            seen.append(payload["model"])
            if payload["model"] == "bailian_qwen":
                raise RuntimeError("primary timeout")
            return json.dumps({"action": "direct_reply", "reply_to_user": "兜底回复成功"}, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            with patch.object(st, "_load_relay_config", return_value=self._cfg()), \
                 patch.object(st, "get_steward_config", return_value={
                     "enabled": True,
                     "model_agent_id": "bailian_qwen",
                     "system_prompt": "你是测试管家",
                     "auto_reply_enabled": True,
                     "auto_memory_enabled": False,
                     "sync_app_to_imessage": False,
                 }), \
                 patch.object(st, "send_imessage_media", return_value=(True, 10, "ok")):
                res = st.handle_steward_turn(
                    "你好",
                    channel="app",
                    sync_to_imessage=False,
                    completion_fn=fake_completion,
                    db_path=db,
                )
        self.assertEqual(seen, ["bailian_qwen", "deepseek_chat"])
        self.assertEqual(res["reply"], "兜底回复成功")
        self.assertEqual(res["model"], "deepseek_chat")

    def test_handle_steward_turn_all_models_fail_returns_graceful_reply(self):
        def always_fail(payload):
            raise RuntimeError(f"{payload['model']} down")

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "notify.db"
            with patch.object(st, "_load_relay_config", return_value=self._cfg()), \
                 patch.object(st, "get_steward_config", return_value={
                     "enabled": True,
                     "model_agent_id": "bailian_qwen",
                     "system_prompt": "你是测试管家",
                     "auto_reply_enabled": True,
                     "auto_memory_enabled": False,
                     "sync_app_to_imessage": False,
                 }), \
                 patch.object(st, "send_imessage_media", return_value=(True, 10, "ok")):
                res = st.handle_steward_turn(
                    "测试",
                    channel="app",
                    sync_to_imessage=False,
                    completion_fn=always_fail,
                    db_path=db,
                )
        self.assertIn("所有备用 AI 节点都暂时没响应", res["reply"])
        self.assertIn("bailian_qwen", res["reply"])


if __name__ == "__main__":
    unittest.main()
