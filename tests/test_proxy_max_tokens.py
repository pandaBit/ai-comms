import io
import json
import unittest
from unittest.mock import patch

import comms_api_server as srv


class _FakeResp:
    status = 200

    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _TestHandler(srv.ApiHandler):
    def __init__(self):
        self.status_code = None
        self.headers_sent = []
        self.wfile = io.BytesIO()
        self._response_started = False

    def send_response(self, code, message=None):
        self.status_code = code
        self._response_started = True

    def send_header(self, k, v):
        self.headers_sent.append((k, v))

    def end_headers(self):
        pass


class TestProxyMaxTokens(unittest.TestCase):
    def _call_proxy(self, body):
        captured = {}

        def fake_urlopen(req, timeout=30):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(
                json.dumps(
                    {
                        "id": "cmpl-test",
                        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                    }
                ).encode("utf-8")
            )

        cfg = {
            "agents": {
                "deepseek_chat": {
                    "display_name": "DeepSeek",
                    "transport": "openai_api",
                    "enabled": True,
                    "base_url": "https://example.com/v1",
                    "model": "ds-test",
                    "max_tokens": 4096,
                    "timeout_sec": 30,
                    "price_in_per_1m_cny": 1.0,
                    "price_out_per_1m_cny": 2.0,
                }
            }
        }
        handler = _TestHandler()
        with patch.object(srv.store, "load_config", return_value=cfg), \
             patch.object(srv, "_relay_mode", return_value="active"), \
             patch.object(srv.store, "resolve_api_key", return_value="sk-test"), \
             patch.object(srv.store, "get_db_path", return_value=":memory:"), \
             patch.object(srv.store, "reserve_budget_for_call", return_value=(True, "", {}, "res-1")), \
             patch.object(srv.store, "release_budget_reservation"), \
             patch.object(srv.store, "record_usage"), \
             patch.object(srv.store, "check_budget_before_call"), \
             patch.object(srv.urllib.request, "urlopen", side_effect=fake_urlopen):
            handler._handle_v1_chat_completions(body)
        return handler, captured.get("payload")

    def test_only_max_completion_tokens_forwarded_without_max_tokens(self):
        h, fwd = self._call_proxy({
            "model": "deepseek_chat",
            "messages": [{"role": "user", "content": "hi"}],
            "max_completion_tokens": 512,
        })
        self.assertEqual(h.status_code, 200)
        self.assertEqual(fwd["max_completion_tokens"], 512)
        self.assertNotIn("max_tokens", fwd)

    def test_only_max_tokens_forwarded_without_max_completion_tokens(self):
        h, fwd = self._call_proxy({
            "model": "deepseek_chat",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 256,
        })
        self.assertEqual(h.status_code, 200)
        self.assertEqual(fwd["max_tokens"], 256)
        self.assertNotIn("max_completion_tokens", fwd)

    def test_both_fields_deduplicated_to_max_tokens(self):
        h, fwd = self._call_proxy({
            "model": "deepseek_chat",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 256,
            "max_completion_tokens": 512,
        })
        self.assertEqual(h.status_code, 200)
        self.assertEqual(fwd["max_tokens"], 256)
        self.assertNotIn("max_completion_tokens", fwd)

    def test_invalid_max_completion_tokens_rejected(self):
        for bad in (-1, True, 0):
            h, fwd = self._call_proxy({
                "model": "deepseek_chat",
                "messages": [{"role": "user", "content": "hi"}],
                "max_completion_tokens": bad,
            })
            self.assertEqual(h.status_code, 400)
            self.assertIsNone(fwd)


if __name__ == "__main__":
    unittest.main()
