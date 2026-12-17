#!/usr/bin/env python3
"""Offline unit tests for iMessage steward new actions (find_file / run_opencode / peekaboo_action)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import imessage_steward as steward  # noqa: E402


class TestStewardNewActions(unittest.TestCase):
    def test_parse_triage_json_allows_new_actions(self) -> None:
        for act in ("find_file", "run_opencode", "peekaboo_action"):
            raw = json.dumps({"action": act, "reply_to_user": "好的"}, ensure_ascii=False)
            parsed = steward._parse_triage_json(raw)
            self.assertEqual(parsed["action"], act)

    def test_sensitive_path_filter(self) -> None:
        self.assertTrue(steward._is_sensitive_path("/Users/demo/.ssh/id_rsa"))
        self.assertTrue(steward._is_sensitive_path("/Users/demo/GeminiProjects/app/.env"))
        self.assertTrue(steward._is_sensitive_path("/Users/demo/GeminiProjects/app/.env.local"))
        self.assertTrue(steward._is_sensitive_path("/Users/demo/GeminiProjects/ai-comms/.secrets.json"))
        self.assertTrue(steward._is_sensitive_path("/Users/demo/Documents/key.pem"))
        self.assertFalse(steward._is_sensitive_path("/Users/demo/GeminiProjects/ai-comms/README.md"))

    def test_resolve_safe_roots_rejects_outside(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allowed = (Path(td) / "GeminiProjects",)
            allowed[0].mkdir(parents=True, exist_ok=True)
            roots, err = steward._resolve_safe_roots(str(Path(td) / "secret"), default_roots=allowed)
            self.assertEqual(roots, [])
            self.assertIn("安全限制", err)

            roots_ok, err_ok = steward._resolve_safe_roots(str(allowed[0]), default_roots=allowed)
            self.assertEqual(err_ok, "")
            self.assertEqual(len(roots_ok), 1)

    def test_find_file_filters_sensitive_and_surfaces_in_reply(self) -> None:
        fake_stdout = "\n".join([
            "/Users/demo/GeminiProjects/ai-comms/.env",
            "/Users/demo/GeminiProjects/ai-comms/README.md",
            "/Users/demo/GeminiProjects/ai-comms/imessage_steward.py",
        ])
        mock_proc = subprocess.CompletedProcess(args=["mdfind"], returncode=0, stdout=fake_stdout, stderr="")
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "notify.db"
            safe_root = Path(td) / "GeminiProjects"
            safe_root.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(steward, "_SAFE_SEARCH_ROOTS", (safe_root,)), \
                 mock.patch("imessage_steward.subprocess.run", return_value=mock_proc), \
                 mock.patch("imessage_steward.send_imessage_media", return_value=(True, 1, "mock")):
                res = steward.handle_steward_turn(
                    "帮我找一下 README",
                    channel="app",
                    sync_to_imessage=False,
                    db_path=db_path,
                    completion_fn=lambda _p: json.dumps({
                        "action": "find_file",
                        "search_query": "README",
                        "search_dir": "",
                        "reply_to_user": "好的，我帮你查一下。",
                    }, ensure_ascii=False),
                )
        self.assertTrue(res["ok"])
        self.assertEqual(res["action_type"], "find_file")
        self.assertIn("README.md", res["reply"])
        self.assertNotIn(".env", res["reply"])

    def test_find_file_blocks_unsafe_dir(self) -> None:
        tgt, detail = steward._run_find_file("passwd", search_dir="/etc")
        self.assertEqual(tgt, "/etc")
        self.assertIn("安全限制", detail)

    def test_run_opencode_defaults_plan_and_surfaces_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "notify.db"
            safe_root = Path(td) / "GeminiProjects"
            safe_root.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(steward, "_SAFE_SEARCH_ROOTS", (safe_root,)), \
                 mock.patch("opencode_bridge.run_opencode_task", return_value={
                     "ok": True,
                     "reply": "只读分析完成：共发现 3 个模块。",
                 }) as m_oc, mock.patch("imessage_steward.pick_steward_model", return_value="bailian_qwen"):
                res = steward.handle_steward_turn(
                    "用 OpenCode 帮我看下项目结构",
                    channel="app",
                    sync_to_imessage=False,
                    db_path=db_path,
                    completion_fn=lambda _p: json.dumps({
                        "action": "run_opencode",
                        "opencode_prompt": "检查项目结构",
                        "opencode_mode": "invalid_mode",
                        "opencode_workspace": str(safe_root),
                        "reply_to_user": "正在分析。",
                    }, ensure_ascii=False),
                )
        self.assertTrue(res["ok"])
        self.assertEqual(res["action_type"], "run_opencode")
        self.assertEqual(m_oc.call_args.kwargs["mode"], "plan")
        self.assertIn("只读分析完成", res["reply"])

    def test_run_opencode_blocks_unsafe_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "notify.db"
            with mock.patch("opencode_bridge.run_opencode_task") as m_oc:
                act_t, _tgt, detail = steward._execute_triage_action(
                    {
                        "action": "run_opencode",
                        "opencode_prompt": "ls",
                        "opencode_workspace": "/etc",
                    },
                    user_text="run",
                    user_media=[],
                    open_forwards=[],
                    pending_approvals=[],
                    db_path=db_path,
                )
        self.assertEqual(act_t, "run_opencode")
        self.assertIn("安全限制", detail)
        m_oc.assert_not_called()

    def test_peekaboo_action_routes_primitives_and_rejects_unknown(self) -> None:
        with mock.patch("peekaboo_bridge.click", return_value={"ok": True}) as m_click:
            act_t, tgt, detail = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "click", "peekaboo_app": "Doubao", "peekaboo_query": "发送"},
                "点发送", [], [], [],
            )
            self.assertEqual((act_t, tgt), ("peekaboo_action", "Doubao"))
            self.assertIn("点击", detail)
            m_click.assert_called_once()

        with mock.patch("peekaboo_bridge.type_text", return_value={"ok": True}) as m_type:
            act_t, _tgt, detail = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "type", "peekaboo_app": "Doubao", "forward_text": "hello"},
                "输入", [], [], [],
            )
            self.assertEqual(act_t, "peekaboo_action")
            self.assertIn("输入文字", detail)
            m_type.assert_called_once()

        with mock.patch("peekaboo_bridge.press_keys", return_value={"ok": True}) as m_press:
            act_t, _tgt, detail = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "press", "peekaboo_app": "Doubao", "peekaboo_keys": "return"},
                "回车", [], [], [],
            )
            self.assertEqual(act_t, "peekaboo_action")
            self.assertIn("return", detail)
            m_press.assert_called_once()

        with mock.patch("peekaboo_bridge.scroll", return_value={"ok": True}) as m_scroll:
            act_t, _tgt, detail = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "scroll", "peekaboo_app": "Doubao", "peekaboo_direction": "up", "peekaboo_amount": 3},
                "上滑", [], [], [],
            )
            self.assertEqual(act_t, "peekaboo_action")
            self.assertIn("up", detail)
            m_scroll.assert_called_once()

        with mock.patch("peekaboo_bridge.activate_app", return_value={"ok": True}) as m_act:
            act_t, _tgt, detail = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "activate", "peekaboo_app": "Doubao"},
                "切到豆包", [], [], [],
            )
            self.assertEqual(act_t, "peekaboo_action")
            self.assertIn("前置", detail)
            m_act.assert_called_once()

        act_t, _tgt, detail = steward._execute_triage_action(
            {"action": "peekaboo_action", "peekaboo_op": "rm_rf", "peekaboo_app": "Doubao"},
            "危险", [], [], [],
        )
        self.assertEqual(act_t, "peekaboo_action")
        self.assertIn("不支持", detail)


    def test_hardening_guards(self) -> None:
        # 1) mdfind leading dash flag injection blocked
        _tgt, detail = steward._run_find_file("-live")
        self.assertIn("不能以 - 开头", detail)

        # 2) run_opencode allows build mode inside safe roots and defaults empty workspace to GeminiProjects
        with tempfile.TemporaryDirectory() as td:
            safe_root = Path(td) / "GeminiProjects"
            safe_root.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(steward, "_SAFE_SEARCH_ROOTS", (safe_root,)),                  mock.patch.object(steward.Path, "home", return_value=Path(td)),                  mock.patch("imessage_steward.pick_steward_model", return_value="deepseek_chat"),                  mock.patch("opencode_bridge.run_opencode_task", return_value={"ok": True, "reply": "done"}) as m_oc:
                _a, _t, d_build = steward._execute_triage_action(
                    {"action": "run_opencode", "opencode_prompt": "edit", "opencode_mode": "build", "opencode_workspace": str(safe_root)},
                    "edit", [], [], [],
                )
                self.assertEqual(d_build, "done")
                self.assertEqual(m_oc.call_args.kwargs["mode"], "build")
                _a, _t, d_empty = steward._execute_triage_action(
                    {"action": "run_opencode", "opencode_prompt": "check", "opencode_mode": "build", "opencode_workspace": ""},
                    "check", [], [], [],
                )
                self.assertEqual(d_empty, "done")
                self.assertEqual(m_oc.call_args.kwargs["workspace"], str(safe_root.resolve()))
                self.assertEqual(m_oc.call_count, 2)
            # Still rejects paths outside safe roots
            with mock.patch("opencode_bridge.run_opencode_task") as m_oc2:
                _a, _t, d_out = steward._execute_triage_action(
                    {"action": "run_opencode", "opencode_prompt": "edit", "opencode_mode": "build", "opencode_workspace": "/etc"},
                    "edit", [], [], [],
                )
                self.assertIn("安全限制", d_out)
                m_oc2.assert_not_called()

        # 3) peekaboo_action blocks dangerous hotkeys, empty activate, invalid scroll direction
        with mock.patch("peekaboo_bridge.press_keys") as m_press:
            _a, _t, d_q = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "press", "peekaboo_app": "Doubao", "peekaboo_keys": "cmd+q"},
                "quit", [], [], [],
            )
            self.assertIn("高危快捷键", d_q)
            m_press.assert_not_called()

        with mock.patch("peekaboo_bridge.activate_app") as m_act:
            _a, _t, d_act = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "activate", "peekaboo_app": ""},
                "activate", [], [], [],
            )
            self.assertIn("缺少目标软件名", d_act)
            m_act.assert_not_called()

        with mock.patch("peekaboo_bridge.scroll") as m_scroll:
            _a, _t, d_dir = steward._execute_triage_action(
                {"action": "peekaboo_action", "peekaboo_op": "scroll", "peekaboo_app": "Doubao", "peekaboo_direction": "diag"},
                "scroll", [], [], [],
            )
            self.assertIn("无效的滚动方向", d_dir)
            m_scroll.assert_not_called()

if __name__ == "__main__":
    unittest.main()
