import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import comms_api_server
import imessage_steward


class TestDeepSeekThinkingToggle(unittest.TestCase):
    def setUp(self) -> None:
        self.acfg = {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "default_thinking": "disabled",
            "auto_thinking": True,
        }

    def test_defaults_to_disabled(self) -> None:
        body = {"model": "deepseek_chat", "messages": [{"role": "user", "content": "你好，今天天气怎么样"}]}
        fwd = {"model": "deepseek-flash", "messages": body["messages"]}
        comms_api_server._apply_thinking_config(fwd, body, self.acfg)
        self.assertEqual(fwd.get("thinking"), {"type": "disabled"})
        self.assertNotIn("reasoning_effort", fwd)

    def test_auto_enables_on_complexity_keyword(self) -> None:
        body = {"model": "deepseek_chat", "messages": [{"role": "user", "content": "帮我排查这个 Traceback 报错的根因"}]}
        fwd = {"model": "deepseek-flash", "messages": body["messages"]}
        comms_api_server._apply_thinking_config(fwd, body, self.acfg)
        self.assertEqual(fwd.get("thinking"), {"type": "enabled"})
        self.assertEqual(fwd.get("reasoning_effort"), "high")

    def test_manual_fast_overrides_complexity_keyword(self) -> None:
        body = {"model": "deepseek_chat", "messages": [{"role": "user", "content": "#快 帮我排查这个报错"}]}
        fwd = {"model": "deepseek-flash", "messages": body["messages"]}
        comms_api_server._apply_thinking_config(fwd, body, self.acfg)
        self.assertEqual(fwd.get("thinking"), {"type": "disabled"})

    def test_manual_think_enables_on_simple_prompt(self) -> None:
        body = {"model": "deepseek_chat", "messages": [{"role": "user", "content": "深度思考 1+1 为什么等于 2"}]}
        fwd = {"model": "deepseek-flash", "messages": body["messages"]}
        comms_api_server._apply_thinking_config(fwd, body, self.acfg)
        self.assertEqual(fwd.get("thinking"), {"type": "enabled"})
        self.assertEqual(fwd.get("reasoning_effort"), "high")

    def test_respects_explicit_caller_thinking(self) -> None:
        body = {
            "model": "deepseek_chat",
            "thinking": {"type": "enabled"},
            "messages": [{"role": "user", "content": "#快 你好"}],
        }
        fwd = dict(body)
        fwd["model"] = "deepseek-flash"
        comms_api_server._apply_thinking_config(fwd, body, self.acfg)
        self.assertEqual(fwd.get("thinking"), {"type": "enabled"})

    def test_steward_escalates_once_for_owner(self) -> None:
        calls = []

        def fake_completion(req_payload):
            calls.append(dict(req_payload))
            if len(calls) == 1:
                return json.dumps(
                    {
                        "action": "direct_reply",
                        "need_thinking": True,
                        "reply_to_user": "初稿",
                        "memory_updates": [],
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "action": "direct_reply",
                    "need_thinking": False,
                    "reply_to_user": "深度思考后的最终答案",
                    "memory_updates": [],
                },
                ensure_ascii=False,
            )

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "relay.db"
            res = imessage_steward.handle_steward_turn(
                text="帮我看看这个方案可行吗",
                sync_to_imessage=False,
                db_path=db_path,
                completion_fn=fake_completion,
                is_owner=True,
            )
        self.assertEqual(len(calls), 2)
        self.assertNotIn("thinking", calls[0])
        self.assertEqual(calls[1].get("thinking"), {"type": "enabled"})
        self.assertEqual(calls[1].get("reasoning_effort"), "high")
        self.assertIn("深度思考后的最终答案", str(res.get("reply") or ""))

    def test_steward_does_not_escalate_when_forced_fast_or_non_owner(self) -> None:
        for text, is_owner in (("#快 分析一下", True), ("#快 帮我分析下", False)):
            calls = []

            def fake_completion(req_payload):
                calls.append(dict(req_payload))
                return json.dumps(
                    {
                        "action": "direct_reply",
                        "need_thinking": True,
                        "reply_to_user": "单次回复",
                        "memory_updates": [],
                    },
                    ensure_ascii=False,
                )

            with tempfile.TemporaryDirectory() as td:
                db_path = Path(td) / "relay.db"
                imessage_steward.handle_steward_turn(
                    text=text,
                    sync_to_imessage=False,
                    db_path=db_path,
                    completion_fn=fake_completion,
                    is_owner=is_owner,
                )
            self.assertEqual(len(calls), 1, f"Expected 1 call for text={text!r}, is_owner={is_owner}")


if __name__ == "__main__":
    unittest.main()
