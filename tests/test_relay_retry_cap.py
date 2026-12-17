import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ai_relay


class TestRelayRetryCap(unittest.TestCase):
    def _make_cfg(self, tmp: Path, max_job_retries: int = 3):
        sig = tmp / "signal" / "trigger.json"
        sig.parent.mkdir(parents=True, exist_ok=True)
        return {
            "paths": {
                "signal_file": str(sig),
                "output_dir": str(tmp / "output"),
            },
            "guards": {
                "max_job_retries": max_job_retries,
            },
            "agents": {
                "deepseek_chat": {
                    "display_name": "DeepSeek",
                    "transport": "openai_api",
                    "enabled": True,
                }
            },
            "tasks": {"enabled": False},
        }

    def test_retry_cap_archives_to_failed_after_limit(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = self._make_cfg(tmp, max_job_retries=3)
            state_path = tmp / "state.json"
            inbox = tmp / "signal" / "inbox"
            failed = tmp / "signal" / "failed"
            inbox.mkdir(parents=True, exist_ok=True)
            job = inbox / "job_1.json"
            job.write_text(json.dumps({
                "event_id": "evt-retry-cap",
                "from": "deepseek_chat",
                "target": "deepseek_chat",
                "stage": "s",
                "phase": "request",
                "round": 1,
                "status": "ACTIVE",
            }), encoding="utf-8")

            with patch.object(ai_relay, "process_raw_payload", return_value=ai_relay.OUTCOME_RETRY), \
                 patch.object(ai_relay, "notify") as mock_notify:
                # Attempt 1 -> requeued to inbox
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                self.assertTrue(job.exists())
                self.assertEqual(mock_notify.call_count, 0)

                # Attempt 2 -> requeued to inbox
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                self.assertTrue(job.exists())
                self.assertEqual(mock_notify.call_count, 0)

                # Attempt 3 -> hits max_job_retries=3, archived to failed/
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                self.assertFalse(job.exists())
                self.assertTrue((failed / "job_1.json").exists())
                self.assertEqual(mock_notify.call_count, 1)

            st = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertNotIn("job_1.json", st.get("job_retries", {}))

    def test_paused_outcome_does_not_increment_retry_counter(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = self._make_cfg(tmp, max_job_retries=2)
            state_path = tmp / "state.json"
            inbox = tmp / "signal" / "inbox"
            inbox.mkdir(parents=True, exist_ok=True)
            job = inbox / "job_paused.json"
            job.write_text(json.dumps({
                "event_id": "evt-paused",
                "from": "deepseek_chat",
                "target": "deepseek_chat",
                "stage": "s",
                "phase": "request",
                "round": 1,
                "status": "ACTIVE",
            }), encoding="utf-8")

            with patch.object(ai_relay, "process_raw_payload", return_value=ai_relay.OUTCOME_PAUSED):
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                ai_relay.dispatch_loop(cfg, dry_run=False, state_path=state_path)
                self.assertTrue(job.exists())

            self.assertFalse(state_path.exists())


if __name__ == "__main__":
    unittest.main()
