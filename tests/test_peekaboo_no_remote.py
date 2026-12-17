import io
import json
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import desktop_ui
import peekaboo_bridge as pb


class TestPeekabooNoRemoteAndApi(unittest.TestCase):
    def test_run_pb_injects_no_remote_when_enabled(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            m = MagicMock()
            m.returncode = 0
            m.stdout = "{}"
            m.stderr = ""
            return m

        with patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             patch.object(pb, "_no_remote_enabled", return_value=True), \
             patch.object(pb.subprocess, "run", side_effect=fake_run):
            rc, _, _ = pb._run_pb(["see", "--mode", "window"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["cmd"], ["/opt/homebrew/bin/peekaboo", "see", "--mode", "window", "--no-remote"])

    def test_run_pb_does_not_duplicate_no_remote(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            m = MagicMock()
            m.returncode = 0
            m.stdout = "{}"
            m.stderr = ""
            return m

        with patch.object(pb, "find_peekaboo_cmd", return_value=(["/opt/homebrew/bin/peekaboo"], "native")), \
             patch.object(pb, "_no_remote_enabled", return_value=True), \
             patch.object(pb.subprocess, "run", side_effect=fake_run):
            pb._run_pb(["see", "--no-remote", "--mode", "window"])
        self.assertEqual(captured["cmd"].count("--no-remote"), 1)

    def test_desktop_ui_routes_via_api_and_fails_closed_on_500_json(self):
        err_body = json.dumps({
            "ok": False,
            "stage": "verify",
            "dispatched": True,
            "delivery_status": "uncertain",
            "needs_human_confirm": True,
            "error": "screen_unchanged",
        }).encode("utf-8")
        http_err = urllib.error.HTTPError(
            url="local",
            code=500,
            msg="Internal Server Error",
            hdrs={},
            fp=io.BytesIO(err_body),
        )
        with patch("urllib.request.urlopen", side_effect=http_err), \
             patch.object(pb, "send_text_to_app") as mock_local:
            ok = desktop_ui.send_via_applescript(
                app_name="Doubao",
                prompt_text="hi",
                send_key="return",
                guards={"use_peekaboo": True, "peekaboo_via_api": True, "peekaboo_api_port": 8722},
                dry_run=False,
            )
        self.assertFalse(ok)
        mock_local.assert_not_called()

    def test_desktop_ui_fails_closed_on_timeout_no_local_replay(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")), \
             patch.object(pb, "send_text_to_app") as mock_local:
            ok = desktop_ui.send_via_applescript(
                app_name="Doubao",
                prompt_text="hi",
                send_key="return",
                guards={"use_peekaboo": True, "peekaboo_via_api": True, "peekaboo_api_port": 8722},
                dry_run=False,
            )
        self.assertFalse(ok)
        mock_local.assert_not_called()


if __name__ == "__main__":
    unittest.main()
