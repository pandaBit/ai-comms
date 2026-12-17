#!/usr/bin/env python3
"""Offline unit tests for the official Peekaboo v4.9.12 CLI bridge."""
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

import desktop_ui
import imessage_steward as stw
import peekaboo_bridge as pb


class TestPeekabooBridge(unittest.TestCase):
    def test_find_peekaboo_cmd_official_only(self):
        with mock.patch("os.path.isfile", side_effect=lambda p: p == "/opt/homebrew/bin/peekaboo"), \
             mock.patch("os.access", return_value=True):
            cmd, mode = pb.find_peekaboo_cmd()
            self.assertEqual(cmd, ["/opt/homebrew/bin/peekaboo"])
            self.assertEqual(mode, "native")

        with mock.patch("os.path.isfile", return_value=False), \
             mock.patch("shutil.which", return_value=None):
            cmd, mode = pb.find_peekaboo_cmd()
            self.assertIsNone(cmd)
            self.assertEqual(mode, "missing")

    def test_see_parses_v4_nested_schema_and_bounds(self):
        fake_see_out = json.dumps({
            "success": True,
            "data": {
                "snapshot_id": "ps1_abc",
                "ui_elements": [
                    {"id": "elem_0", "ax_role": "AXWindow", "bounds": {"x": 20, "y": 41, "width": 1545, "height": 884}},
                    {"id": "elem_8", "ax_role": "AXButton", "label": "关闭按钮"},
                ],
                "observation": {
                    "target": {"window_id": 4332, "bounds": [[20, 41], [1545, 884]]}
                },
            },
        })
        m = mock.MagicMock(returncode=0, stdout=fake_see_out, stderr="")
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=m):
            res = pb.see(app_name="豆包", mode="window")

        self.assertTrue(res["ok"])
        self.assertEqual(res["window_id"], 4332)
        self.assertEqual(res["snapshot_id"], "ps1_abc")
        self.assertEqual(len(res["elements"]), 2)
        self.assertEqual(res["window_bounds"], {"x": 20.0, "y": 41.0, "width": 1545.0, "height": 884.0})

    def test_send_text_to_app_coords_fallback_for_electron(self):
        calls = []

        def fake_run(argv, capture_output=True, text=True, timeout=20, env=None):
            calls.append(argv)
            m = mock.MagicMock(returncode=0, stderr="")
            if "see" in argv:
                m.stdout = json.dumps({
                    "success": True,
                    "data": {
                        "snapshot_id": "ps1_doubao",
                        "ui_elements": [
                            {"id": "elem_8", "ax_role": "AXButton", "label": "关闭按钮"}
                        ],
                        "observation": {
                            "target": {"window_id": 4332, "bounds": [[20, 41], [1545, 884]]}
                        },
                    },
                })
            else:
                m.stdout = json.dumps({"success": True})
            return m

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(pb, "_file_sha256", side_effect=["aaa", "bbb"]), \
             mock.patch("time.sleep"):
            res = pb.send_text_to_app("豆包", "hello")

        self.assertTrue(res["ok"])
        self.assertEqual(res["window_id"], 4332)
        self.assertEqual(res["click_mode"], "coords:916,845")
        self.assertEqual(res["delivery_status"], "weak_visual_change")
        self.assertFalse(res["needs_human_confirm"])
        self.assertEqual(calls[1][1:4], ["window", "focus", "--window-id"])
        self.assertEqual(calls[2][1], "click")
        self.assertIn("--at", calls[2])
        self.assertIn("916,845", calls[2])
        self.assertIn("--global", calls[2])
        self.assertNotIn("--window-id", calls[2])
        self.assertEqual(calls[3][1], "paste")
        self.assertIn("--text=hello", calls[3])
        self.assertEqual(calls[4][1], "press")
        self.assertIn("return", calls[4])
        self.assertEqual(calls[5][1], "see")

    def test_send_text_to_app_uncertain_does_not_replay(self):
        calls = []

        def fake_run(argv, capture_output=True, text=True, timeout=20, env=None):
            calls.append(argv)
            m = mock.MagicMock(returncode=0, stderr="")
            if "see" in argv:
                m.stdout = json.dumps({
                    "success": True,
                    "data": {
                        "snapshot_id": "ps1_g",
                        "ui_elements": [],
                        "observation": {"target": {"window_id": 100, "bounds": [[0, 0], [1000, 800]]}},
                    },
                })
            else:
                m.stdout = json.dumps({"success": True})
            return m

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(pb, "_file_sha256", side_effect=["same", "same"]), \
             mock.patch("time.sleep"):
            res = pb.send_text_to_app("Gemini", "继续")

        self.assertFalse(res["ok"])
        self.assertEqual(res["delivery_status"], "uncertain")
        self.assertTrue(res["needs_human_confirm"])
        self.assertEqual(sum(1 for c in calls if c[1] == "press"), 1)

    def test_detect_app_busy_ignores_long_history_text(self):
        busy_out = json.dumps({
            "success": True,
            "data": {
                "ui_elements": [
                    {"id": "b1", "ax_role": "AXButton", "label": "停止回答"},
                ],
                "observation": {"target": {"window_id": 10}},
            },
        })
        idle_out = json.dumps({
            "success": True,
            "data": {
                "ui_elements": [
                    {
                        "id": "t1",
                        "ax_role": "AXStaticText",
                        "label": "这是一段很长的历史对话记录，里面曾经提到过停止回答和正在深入思考以及子智能体正在运行，不应该误判为忙碌。",
                    },
                ],
                "observation": {"target": {"window_id": 10}},
            },
        })
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=busy_out, stderr="")):
            b = pb.detect_app_busy("Gemini")
        self.assertTrue(b["busy"])
        self.assertEqual(b["state"], "busy")

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=idle_out, stderr="")):
            i = pb.detect_app_busy("Gemini")
        self.assertFalse(i["busy"])
        self.assertEqual(i["state"], "idle")

    def test_paste_text_accepts_dispatched_unverified(self):
        m = mock.MagicMock(
            returncode=1,
            stdout=json.dumps({"success": False, "error": {"message": "Action dispatched but not verified"}}),
            stderr="",
        )
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=m):
            res = pb.paste_text("hello", app_name="豆包", foreground=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dispatched"])
        self.assertFalse(res["verified"])

    def test_see_diff_returns_baseline_then_incremental_delta(self):
        pb._LAST_AX_BY_KEY.clear()
        obs1 = json.dumps({
            "success": True,
            "data": {
                "snapshot_id": "s1",
                "ui_elements": [
                    {"id": "e1", "ax_role": "AXButton", "label": "发送"},
                    {"id": "e2", "ax_role": "AXTextArea", "value": "旧文本"},
                ],
                "observation": {"target": {"window_id": 77}},
            },
        })
        obs2 = json.dumps({
            "success": True,
            "data": {
                "snapshot_id": "s2",
                "ui_elements": [
                    {"id": "e1", "ax_role": "AXButton", "label": "发送"},
                    {"id": "e2", "ax_role": "AXTextArea", "value": ""},
                    {"id": "e3", "ax_role": "AXButton", "label": "停止回答"},
                ],
                "observation": {"target": {"window_id": 77}},
            },
        })
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=obs1, stderr="")):
            r1 = pb.see_diff(app_name="Gemini")
        self.assertTrue(r1["is_baseline"])
        self.assertEqual(len(r1["elements"]), 2)
        self.assertIsNone(r1["diff"])

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=obs2, stderr="")):
            r2 = pb.see_diff(app_name="Gemini")
        self.assertFalse(r2["is_baseline"])
        self.assertEqual(r2["elements"], [])
        self.assertEqual(r2["diff"]["unchanged_count"], 1)
        self.assertEqual(len(r2["diff"]["added"]), 1)
        self.assertEqual(r2["diff"]["added"][0]["id"], "e3")
        self.assertEqual(len(r2["diff"]["changed"]), 1)
        self.assertEqual(r2["diff"]["changed"][0]["id"], "e2")
        self.assertEqual(len(r2["diff"]["removed"]), 0)

    def test_desktop_ui_uses_peekaboo_when_enabled_and_falls_back(self):
        fake_osascript = mock.MagicMock(returncode=0, stdout="10,20,800,600", stderr="")
        with mock.patch.object(pb, "send_text_to_app", return_value={"ok": True, "delivery_status": "confirmed_visual_change"}) as pb_send, \
             mock.patch("subprocess.run") as sub_run, \
             mock.patch("desktop_ui.cg_left_click") as cg_click:
            ok = desktop_ui.send_via_applescript(
                "Doubao", "hello", "return", {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0}, dry_run=False
            )
        self.assertTrue(ok)
        pb_send.assert_called_once()
        sub_run.assert_not_called()
        cg_click.assert_not_called()

        # Anti-replay: uncertain Peekaboo delivery must NOT fall back to CGEvent.
        with mock.patch.object(
            pb,
            "send_text_to_app",
            return_value={"ok": False, "delivery_status": "uncertain", "needs_human_confirm": True, "verify_reason": "screen_unchanged"},
        ), mock.patch("desktop_ui.cg_left_click") as cg_click_u:
            ok_u = desktop_ui.send_via_applescript(
                "Doubao", "hello", "return", {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0}, dry_run=False
            )
        self.assertFalse(ok_u)
        cg_click_u.assert_not_called()

        # Pre-send failure (stage="see", dispatched=False) safely falls back to AppleScript + CGEvent.
        with mock.patch("desktop_ui.get_clipboard", return_value=b""), \
             mock.patch("desktop_ui.set_clipboard"), \
             mock.patch("subprocess.run", return_value=fake_osascript), \
             mock.patch.object(pb, "send_text_to_app", return_value={"ok": False, "stage": "see", "dispatched": False, "error": "bridge down"}), \
             mock.patch("desktop_ui.cg_left_click") as cg_click2, \
             mock.patch("desktop_ui.cg_paste_and_send", return_value=True):
            ok2 = desktop_ui.send_via_applescript(
                "Gemini", "hello", "return", {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0}, dry_run=False
            )
        self.assertTrue(ok2)
        cg_click2.assert_called_once()

    def test_paste_text_indeterminate_preserves_error_and_melt_stops(self):
        indeterminate_err = "Action outcome is indeterminate; observe the target before retrying"
        paste_fail = mock.MagicMock(
            returncode=1,
            stdout=json.dumps({"success": False, "error": {"message": indeterminate_err}}),
            stderr="",
        )
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=paste_fail):
            p_res = pb.paste_text("- bullet item", app_name="豆包", foreground=True)
        self.assertTrue(p_res["ok"])
        self.assertTrue(p_res["dispatched"])
        self.assertFalse(p_res["verified"])
        self.assertIn("indeterminate", p_res["error"].lower())

        calls = []

        def fake_run(argv, capture_output=True, text=True, timeout=20, env=None):
            calls.append(argv)
            if "see" in argv:
                return mock.MagicMock(
                    returncode=0,
                    stderr="",
                    stdout=json.dumps({
                        "success": True,
                        "data": {
                            "snapshot_id": "ps1_m",
                            "ui_elements": [],
                            "observation": {"target": {"window_id": 55, "bounds": [[0, 0], [1000, 800]]}},
                        },
                    }),
                )
            if "paste" in argv:
                return paste_fail
            return mock.MagicMock(returncode=0, stderr="", stdout=json.dumps({"success": True}))

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(pb, "_file_sha256", side_effect=["same", "same"]), \
             mock.patch("time.sleep"):
            s_res = pb.send_text_to_app("豆包", "- bullet item")

        self.assertFalse(s_res["ok"])
        self.assertEqual(s_res["stage"], "paste")
        self.assertTrue(s_res["dispatched"])
        self.assertFalse(s_res["paste_verified"])
        self.assertEqual(s_res["delivery_status"], "uncertain")
        self.assertTrue(s_res["needs_human_confirm"])
        self.assertIn("indeterminate", s_res["error"].lower())
        # Must NOT press Return or replay when post-paste observation does not confirm paste.
        self.assertEqual(sum(1 for c in calls if "press" in c), 0)
        self.assertTrue(any("--text=- bullet item" in c for c in calls if "paste" in c))

    def test_paste_text_indeterminate_presses_return_when_paste_confirmed(self):
        indeterminate_err = "Action outcome is indeterminate; observe the target before retrying"
        paste_fail = mock.MagicMock(
            returncode=1,
            stdout=json.dumps({"success": False, "error": {"message": indeterminate_err}}),
            stderr="",
        )
        calls = []

        def fake_run(argv, capture_output=True, text=True, timeout=20, env=None):
            calls.append(argv)
            if "see" in argv:
                return mock.MagicMock(
                    returncode=0,
                    stderr="",
                    stdout=json.dumps({
                        "success": True,
                        "data": {
                            "snapshot_id": "ps1_c",
                            "ui_elements": [],
                            "observation": {"target": {"window_id": 55, "bounds": [[0, 0], [1000, 800]]}},
                        },
                    }),
                )
            if "paste" in argv:
                return paste_fail
            return mock.MagicMock(returncode=0, stderr="", stdout=json.dumps({"success": True}))

        # before -> paste (changed -> confirmed!), then paste -> after (changed -> sent!)
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(pb, "_file_sha256", side_effect=["before", "pasted", "pasted", "after"]), \
             mock.patch("time.sleep"):
            s_res = pb.send_text_to_app("豆包", "hello")

        self.assertTrue(s_res["ok"])
        self.assertEqual(s_res["paste_confirm_reason"], "screenshot_changed")
        self.assertEqual(sum(1 for c in calls if "press" in c), 1)
        self.assertEqual(s_res["delivery_status"], "weak_visual_change")

    def test_desktop_ui_fail_closed_no_fallback_for_unknown_or_missing_dispatched(self):
        cases = [
            {"ok": False, "delivery_status": "not_sent", "needs_human_confirm": True, "stage": "verify"},
            {"ok": False, "stage": "unknown_stage", "dispatched": False},
            {"ok": False, "stage": "see"},  # missing dispatched field
        ]
        for payload in cases:
            with mock.patch.object(pb, "send_text_to_app", return_value=payload), \
                 mock.patch("desktop_ui.cg_left_click") as cg_click, \
                 mock.patch("desktop_ui.cg_paste_and_send") as cg_send:
                ok = desktop_ui.send_via_applescript(
                    "Doubao", "hello", "return", {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0}, dry_run=False
                )
            self.assertFalse(ok)
            cg_click.assert_not_called()
            cg_send.assert_not_called()

        with mock.patch.object(pb, "send_text_to_app", side_effect=RuntimeError("boom")), \
             mock.patch("desktop_ui.cg_left_click") as cg_click_ex, \
             mock.patch("desktop_ui.cg_paste_and_send") as cg_send_ex:
            ok_ex = desktop_ui.send_via_applescript(
                "Doubao", "hello", "return", {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0}, dry_run=False
            )
        self.assertFalse(ok_ex)
        cg_click_ex.assert_not_called()
        cg_send_ex.assert_not_called()

    def test_send_text_to_app_uses_unique_screenshot_paths(self):
        seen_paths = []

        def fake_run(argv, capture_output=True, text=True, timeout=20, env=None):
            if "see" in argv and "--path" in argv:
                seen_paths.append(argv[argv.index("--path") + 1])
                return mock.MagicMock(
                    returncode=0,
                    stderr="",
                    stdout=json.dumps({
                        "success": True,
                        "data": {
                            "snapshot_id": "ps1_u",
                            "ui_elements": [],
                            "observation": {"target": {"window_id": 9, "bounds": [[0, 0], [800, 600]]}},
                        },
                    }),
                )
            return mock.MagicMock(returncode=0, stderr="", stdout=json.dumps({"success": True}))

        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch("time.sleep"):
            pb.send_text_to_app("Doubao", "msg1")
            pb.send_text_to_app("Doubao", "msg2")

        self.assertEqual(len(seen_paths), 4)
        self.assertEqual(len(set(seen_paths)), 4)
        for p in seen_paths:
            self.assertRegex(Path(p).name, r"^peekaboo_(before|after)_[0-9a-f]{12}\.png$")

    def test_resolve_app_selector_filters_noise_and_invalid_pids(self):
        with mock.patch.object(pb, "list_apps", return_value={"ok": True, "apps": []}):
            self.assertIsNone(pb._resolve_app_selector("Doubao"))

        apps_payload = {
            "ok": True,
            "apps": [
                {"name": "Doubao Updater", "pid": 100, "bundle_id": "com.doubao.updater"},
                {"name": "Doubao ShipIt", "pid": 101, "bundle_id": "com.doubao.shipit"},
                {"name": "Doubao", "pid": 0, "bundle_id": "com.doubao.app"},
                {"name": "Doubao", "pid": True, "bundle_id": "com.doubao.app"},
                {"name": "Doubao", "pid": None, "bundle_id": "com.doubao.app"},
                {"name": "Doubao Browser Helper", "pid": 200, "bundle_id": "com.doubao.helper"},
                {"name": "Doubao", "pid": 300, "bundle_id": "com.doubao.app"},
            ],
        }
        with mock.patch.object(pb, "list_apps", return_value=apps_payload):
            self.assertEqual(pb._resolve_app_selector("Doubao"), "PID:300")

    def test_cleanup_old_snapshots_and_weak_visual_change_warn_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            import os
            import time

            old_p = d / "peekaboo_before_000000000001.png"
            old_p.write_bytes(b"old")
            stale_ts = time.time() - 90000
            os.utime(old_p, (stale_ts, stale_ts))

            recent = []
            base_ts = time.time() - 10
            for i in range(4):
                p = d / f"peekaboo_after_00000000000{i+2}.png"
                p.write_bytes(b"new")
                os.utime(p, (base_ts + i, base_ts + i))
                recent.append(p)

            removed = pb._cleanup_old_snapshots(d, max_files=2, max_age_seconds=86400)
            self.assertEqual(removed, 3)
            self.assertFalse(old_p.exists())
            self.assertFalse(recent[0].exists())
            self.assertFalse(recent[1].exists())
            self.assertTrue(recent[2].exists())
            self.assertTrue(recent[3].exists())

        logs = []
        with mock.patch.object(
            pb,
            "send_text_to_app",
            return_value={"ok": True, "delivery_status": "weak_visual_change", "verify_reason": "screenshot_changed"},
        ):
            ok = desktop_ui.send_via_applescript(
                "Doubao",
                "hello",
                "return",
                {"use_peekaboo": True, "activate_delay_seconds": 0, "paste_delay_seconds": 0},
                dry_run=False,
                log_fn=logs.append,
            )
        self.assertTrue(ok)
        self.assertTrue(any("weak-verified" in line and "WARN:" in line for line in logs))
        self.assertFalse(any("Peekaboo send OK" in line for line in logs))

    def test_detect_app_busy_only_triggers_stop_phrase_on_button(self):
        static_stop = json.dumps({
            "success": True,
            "data": {
                "ui_elements": [
                    {"id": "s1", "ax_role": "AXStaticText", "label": "停止回答"},
                ],
                "observation": {"target": {"window_id": 10}},
            },
        })
        with mock.patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=static_stop, stderr="")):
            res = pb.detect_app_busy("Gemini")
        self.assertFalse(res["busy"])
        self.assertEqual(res["state"], "idle")

    def test_steward_triage_peekaboo_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "notify.db"
            fake_cfg = dict(stw.DEFAULT_STEWARD_CONFIG)
            fake_cfg["sync_app_to_imessage"] = False

            def fake_completion(_payload):
                return json.dumps({
                    "action": "peekaboo_send",
                    "peekaboo_app": "豆包",
                    "forward_text": "hello",
                    "reply_to_user": "已通过 Peekaboo 给豆包发送 hello。",
                }, ensure_ascii=False)

            with mock.patch.object(stw, "get_steward_config", return_value=fake_cfg), \
                 mock.patch.object(pb, "send_text_to_app", return_value={"ok": True, "click_mode": "coords:916,845"}) as send_mock:
                res = stw.handle_steward_turn(
                    text="给豆包发 hello",
                    channel="app",
                    sync_to_imessage=False,
                    db_path=db_path,
                    completion_fn=fake_completion,
                )

            self.assertTrue(res["ok"])
            self.assertEqual(res["action_type"], "peekaboo_send")
            self.assertEqual(res["action_target"], "豆包")
            send_mock.assert_called_once_with(app_name="豆包", text="hello")


if __name__ == "__main__":
    unittest.main()
