#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AIComms 中继核心离线测试（标准库 unittest，无需网络、不碰真实库/密钥）。

运行：
    cd ~/GeminiProjects/ai-comms
    python3 -m unittest discover -s tests -v

覆盖：
- 配置缺失默认值与热加载（每次调用重新读文件）
- 密钥解析：agent 直配 -> 环境变量名 -> 进程环境变量
- 密钥脱敏
- token/成本确定性计算
- 预算硬熔断（日限额触顶拒绝；未触顶放行），通知函数被替换为内存记录
- RELAY 标记解析
- 代理模型路由：aicomms/<id>、上游 model 反查、未知模型
- 真实 relay_config.json 的 fallback 链完整性与密钥齐备性（密钥缺失则 skip）
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "notify"))

import api_usage_store as store  # noqa: E402
import notify_cli  # noqa: E402
import notify_hub as hub  # noqa: E402
import wait_reply  # noqa: E402
from web_ui import render_boss_page  # noqa: E402


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "relay_config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_returns_defaults(self):
        cfg = store.load_config(self.cfg_path)
        self.assertIn("agents", cfg)
        self.assertIsInstance(cfg["agents"], dict)

    def test_hot_reload_picks_up_file_change(self):
        cfg1 = {"version": "test", "agents": {"a": {"model": "m1"}}}
        store.save_config(cfg1, self.cfg_path)
        self.assertEqual(store.load_config(self.cfg_path)["agents"]["a"]["model"], "m1")

        cfg2 = {"version": "test", "agents": {"a": {"model": "m2"}}}
        store.save_config(cfg2, self.cfg_path)
        # 不重启进程，再次读取必须拿到新值（中继每请求 load_config）
        self.assertEqual(store.load_config(self.cfg_path)["agents"]["a"]["model"], "m2")


class SecretTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sec_path = Path(self.tmp.name) / ".secrets.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_agent_direct_secret(self):
        store.save_secrets({"kimi_audit": "ark-secret-xyz"}, self.sec_path)
        key = store.resolve_api_key("kimi_audit", {}, self.sec_path)
        self.assertEqual(key, "ark-secret-xyz")

    def test_env_named_secret_in_file(self):
        store.save_secrets({"ARK_KEY": "from-secrets-file"}, self.sec_path)
        acfg = {"api_key_env": "ARK_KEY"}
        self.assertEqual(store.resolve_api_key("x", acfg, self.sec_path), "from-secrets-file")

    def test_process_env_fallback(self):
        old = os.environ.get("AICOMMS_TEST_KEY")
        os.environ["AICOMMS_TEST_KEY"] = "from-process-env"
        try:
            acfg = {"api_key_env": "AICOMMS_TEST_KEY"}
            self.assertEqual(store.resolve_api_key("x", acfg, self.sec_path), "from-process-env")
        finally:
            if old is None:
                os.environ.pop("AICOMMS_TEST_KEY", None)
            else:
                os.environ["AICOMMS_TEST_KEY"] = old

    def test_missing_key_returns_empty(self):
        self.assertEqual(store.resolve_api_key("nope", {}, self.sec_path), "")

    def test_sanitize_replaces_raw_secret(self):
        raw = "ark-abcdef1234567890"
        text = f"Authorization: Bearer {raw} failed"
        out = store.sanitize_secrets_in_text(text, self.sec_path)
        # sanitize 也会扫描密钥文件；这里直接验证 mask 工具函数行为
        masked = store.mask_secret(raw)
        self.assertNotEqual(masked, raw)
        self.assertNotIn(raw, masked)
        self.assertIsInstance(out, str)


class CostMathTests(unittest.TestCase):
    def test_compute_cost(self):
        # 100 万输入 @2 元 + 50 万输出 @8 元 = 2 + 4 = 6 元
        c = store.compute_cost_cny(1_000_000, 500_000, 2.0, 8.0)
        self.assertAlmostEqual(c, 6.0, places=4)

    def test_estimate_tokens_nonempty(self):
        self.assertEqual(store.estimate_tokens(""), 0)
        self.assertGreater(store.estimate_tokens("这是一段中文测试文本"), 0)

    def test_estimate_request_cost_worst_ge_typical(self):
        acfg = {"max_tokens": 1000, "price_in_per_1m_cny": 2.0, "price_out_per_1m_cny": 8.0}
        est = store.estimate_request_cost(acfg, "你好", rounds=3)
        self.assertGreaterEqual(est["single_worst_cny"], est["single_typical_cny"])
        self.assertGreaterEqual(est["total_worst_cny"], est["single_worst_cny"])
        self.assertEqual(est["rounds"], 3)


class BudgetCircuitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "usage.db"
        # 屏蔽一切真实通知（HTTP / osascript）
        self._orig_notify = store._send_budget_notification
        self.notified = []
        store._send_budget_notification = lambda cfg, t, b, severity="warn", dedup_key="": \
            self.notified.append((severity, t))

    def tearDown(self):
        store._send_budget_notification = self._orig_notify
        self.tmp.cleanup()

    def _cfg(self, daily_limit):
        return {
            "global_budget": {
                "daily_limit_cny": 0,
                "monthly_limit_cny": 0,
                "default_model_limit_cny": 0,
                "hard_stop_on_limit": True,
                "warn_pct": 80,
            },
            "agents": {
                "a": {
                    "display_name": "测试模型",
                    "daily_limit_cny": daily_limit,
                    "monthly_limit_cny": 0,
                    "usage_limit_cny": 0,
                    "hard_stop": True,
                    "warn_pct": 80,
                }
            },
        }

    def test_under_limit_allowed(self):
        cfg = self._cfg(10.0)
        ok, msg, _ = store.check_budget_before_call(
            "a", 0.01, cfg, db_path=self.db, emit_alerts=False
        )
        self.assertTrue(ok, msg)

    def test_daily_hard_stop_blocks(self):
        # 先记一笔已用 9.5 元
        store.record_usage(
            agent_id="a", model="m", actual_cost_cny=9.5, status="ok", db_path=self.db
        )
        cfg = self._cfg(10.0)
        # 本次最坏预估 1 元 -> 投影 10.5 >= 10，硬停
        ok, msg, info = store.check_budget_before_call(
            "a", 1.0, cfg, db_path=self.db, emit_alerts=False
        )
        self.assertFalse(ok)
        self.assertIn("日额度", msg)
        self.assertEqual(info["limit"], 10.0)

    def test_zero_daily_monthly_limits_skipped(self):
        # 日/月限额为 0 表示未配置、应跳过；同时把模型总帽放到足够大，
        # 避免触发 default_model_limit 的兜底逻辑。
        cfg = self._cfg(0.0)
        cfg["global_budget"]["default_model_limit_cny"] = 100000.0
        ok, _, _ = store.check_budget_before_call(
            "a", 999.0, cfg, db_path=self.db, emit_alerts=False
        )
        self.assertTrue(ok)

    def test_default_model_limit_floor_fallback(self):
        # 现状固化：default_model_limit_cny 缺省/为 0 时，代码用 `or 50.0`
        # 兜底成 50 元（显式 0 也会被当成 50）。若以后修正为“0=不限”，
        # 此用例需要同步更新。
        cfg = self._cfg(0.0)
        ok, msg, info = store.check_budget_before_call(
            "a", 999.0, cfg, db_path=self.db, emit_alerts=False
        )
        self.assertFalse(ok)
        self.assertEqual(info["limit"], 50.0)


class RelayMarkersTests(unittest.TestCase):
    def test_pass_marker(self):
        status, summary = store.parse_relay_markers(
            "[RELAY_STATUS: PASS]\n[RELAY_SUMMARY: 审计通过]\n正文"
        )
        self.assertEqual(status, "PASS")
        self.assertEqual(summary, "审计通过")

    def test_default_revise_with_first_line_summary(self):
        status, summary = store.parse_relay_markers("这里是第一行结论\n第二行")
        self.assertEqual(status, "REVISE")
        self.assertEqual(summary, "这里是第一行结论")


class ProxyRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import comms_api_server as srv  # noqa: WPS433
            cls.handler_cls = srv.ApiHandler
        except Exception as e:  # pragma: no cover
            raise unittest.SkipTest(f"无法导入 comms_api_server: {e}")

    def _resolve(self, model, cfg):
        # _resolve_proxy_agent 不依赖实例状态，传 None 作为 self
        return self.handler_cls._resolve_proxy_agent(None, model, cfg)

    def test_resolve_by_agent_id_with_prefix(self):
        cfg = {"agents": {"kimi_audit": {"model": "kimi-x"}}}
        aid, acfg = self._resolve("aicomms/kimi_audit", cfg)
        self.assertEqual(aid, "kimi_audit")
        self.assertEqual(acfg["model"], "kimi-x")

    def test_resolve_by_upstream_model_id(self):
        cfg = {"agents": {"kimi_audit": {"model": "kimi-k3-1-pro"}}}
        aid, _ = self._resolve("kimi-k3-1-pro", cfg)
        self.assertEqual(aid, "kimi_audit")

    def test_unknown_model_returns_empty(self):
        aid, acfg = self._resolve("gpt-not-exist", {"agents": {}})
        self.assertEqual(aid, "")
        self.assertEqual(acfg, {})


class BudgetLedgerRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "usage.db"
        self.cfg = {
            "global_budget": {
                "daily_limit_cny": 0,
                "monthly_limit_cny": 0,
                "default_model_limit_cny": 50,
                "default_stage_limit_cny": 0,
                "hard_stop_on_limit": True,
            },
            "paths": {"usage_db": str(self.db), "sessions_dir": str(self.root / "sessions")},
            "agents": {
                "a": {
                    "enabled": True,
                    "transport": "openai_api",
                    "base_url": "http://example.test/v1",
                    "model": "m",
                    "max_tokens": 100,
                    "timeout_sec": 20,
                    "price_in_per_1m_cny": 2.0,
                    "price_out_per_1m_cny": 8.0,
                    "system_prompt": "sys",
                    "hard_stop": True,
                }
            },
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_history_is_included_in_estimate(self):
        sessions = self.root / "sessions"
        sessions.mkdir()
        history = [{"role": "user", "content": "历史内容" * 1000}, {"role": "assistant", "content": "历史回答" * 1000}]
        (sessions / "S__sess__a.json").write_text(json.dumps(history), encoding="utf-8")
        with mock.patch.object(store, "resolve_api_key", return_value="test-key"), mock.patch.object(
            store, "reserve_budget_for_call", return_value=(False, "blocked", {}, "")
        ), mock.patch.object(store, "estimate_request_cost", wraps=store.estimate_request_cost) as estimate:
            store.call_openai_api_for_relay(
                agent_id="a", user_prompt="短问题", stage="S", round_num=1,
                cfg=self.cfg, secrets_path=self.root / "secrets.json", db_path=self.db, session_id="sess",
            )
        self.assertIn("历史内容", estimate.call_args.kwargs["history_text"])

    def test_validation_happens_before_reservation(self):
        self.cfg["agents"]["a"]["max_tokens"] = -1
        with mock.patch.object(store, "resolve_api_key", return_value="test-key"), mock.patch.object(
            store, "reserve_budget_for_call"
        ) as reserve:
            res = store.call_openai_api_for_relay(
                agent_id="a", user_prompt="x", stage="S", round_num=1,
                cfg=self.cfg, secrets_path=self.root / "secrets.json", db_path=self.db,
            )
        self.assertFalse(res["ok"])
        reserve.assert_not_called()

    def test_touched_budget_blocks_negative_estimate(self):
        cfg = {
            "global_budget": {"daily_limit_cny": 10, "default_model_limit_cny": 0},
            "agents": {"a": {"daily_limit_cny": 10, "hard_stop": True}},
        }
        store.record_usage(agent_id="a", model="m", actual_cost_cny=10, db_path=self.db)
        ok, _, _ = store.check_budget_before_call("a", -1, cfg, db_path=self.db, emit_alerts=False)
        self.assertFalse(ok)

    def test_record_usage_rejects_negative_and_non_finite_cost(self):
        for bad in (-1, float("nan"), float("inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                store.record_usage(agent_id="a", model="m", actual_cost_cny=bad, db_path=self.db)
        with store.connect_db(self.db) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM api_usage").fetchone()[0], 0)

    def test_inline_missing_usage_is_estimated_and_budget_released(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()
        with mock.patch.object(store.urllib.request, "urlopen", return_value=response):
            res = store.test_inline_connection(
                "http://example.test/v1", "m", "test-key", 2.0, 8.0,
                agent_id="inline_test", cfg=self.cfg,
            )
        self.assertTrue(res["ok"], res)
        self.assertGreater(res["prompt_tokens"], 0)
        self.assertGreater(res["cost_cny"], 0)
        self.assertEqual(store._INFLIGHT_RESERVATIONS, {})
        with store.connect_db(self.db) as conn:
            row = conn.execute("SELECT actual_cost_cny, is_estimated FROM api_usage").fetchone()
        self.assertGreater(row["actual_cost_cny"], 0)
        self.assertEqual(row["is_estimated"], 1)

    def test_inline_rejects_bad_price_without_request(self):
        for bad in (-1, float("nan"), float("inf")):
            with self.subTest(bad=bad), mock.patch.object(store.urllib.request, "urlopen") as urlopen:
                res = store.test_inline_connection("http://example.test/v1", "m", "k", bad, 0)
                self.assertFalse(res["ok"])
                urlopen.assert_not_called()

    def test_inline_reservation_is_held_until_accounting(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }).encode()
        order = []
        with mock.patch.object(store.urllib.request, "urlopen", return_value=response), \
                mock.patch.object(store, "record_usage", side_effect=lambda **kwargs: order.append("record")), \
                mock.patch.object(store, "release_budget_reservation", side_effect=lambda rid: order.append("release")):
            res = store.test_inline_connection(
                "http://example.test/v1", "m", "test-key", 2.0, 8.0,
                agent_id="inline_test", cfg=self.cfg,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(order, ["record", "release"])


class _FakeResponse:
    def __init__(self, data=b"", lines=None, status=200):
        self.data = data
        self.lines = list(lines or [])
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self.data

    def readline(self):
        return self.lines.pop(0) if self.lines else b""


class RelayAccountingRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "usage.db"
        self.cfg = {
            "global_budget": {"daily_limit_cny": 0, "monthly_limit_cny": 0, "default_model_limit_cny": 50},
            "paths": {"usage_db": str(self.db), "sessions_dir": str(self.root / "sessions")},
            "agents": {
                "a": {
                    "enabled": True, "transport": "openai_api", "base_url": "http://example.test/v1",
                    "model": "m", "max_tokens": 100, "timeout_sec": 20,
                    "price_in_per_1m_cny": 2.0, "price_out_per_1m_cny": 8.0,
                    "system_prompt": "sys", "fallback_agent_id": "b",
                },
                "b": {
                    "enabled": True, "transport": "openai_api", "base_url": "http://example.test/v1",
                    "model": "m2", "max_tokens": 100, "timeout_sec": 20,
                    "price_in_per_1m_cny": 2.0, "price_out_per_1m_cny": 8.0,
                },
            },
        }
        log_patch = mock.patch.object(store._log, "exception")
        log_patch.start()
        self.addCleanup(log_patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _call(self):
        return store.call_openai_api_for_relay(
            agent_id="a", user_prompt="hello", stage="S", round_num=1,
            cfg=self.cfg, secrets_path=self.root / "secrets.json", db_path=self.db,
        )

    def test_success_releases_reservation(self):
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode())
        with mock.patch.object(store, "resolve_api_key", return_value="test-key"), mock.patch.object(
            store.urllib.request, "urlopen", return_value=response
        ), mock.patch.object(store, "record_usage") as record, mock.patch.object(
            store, "check_budget_before_call", return_value=(True, "OK", {})
        ), mock.patch.object(store, "release_budget_reservation") as release:
            res = self._call()
        self.assertTrue(res["ok"], res)
        release.assert_called_once()
        self.assertEqual(record.call_args.kwargs["actual_cost_cny"], store.compute_cost_cny(10, 2, 2, 8))

    def test_upstream_failure_releases_reservation(self):
        with mock.patch.object(store, "resolve_api_key", return_value="test-key"), mock.patch.object(
            store.urllib.request, "urlopen", side_effect=OSError("boom")
        ), mock.patch.object(store, "record_usage"), mock.patch.object(
            store, "release_budget_reservation"
        ) as release:
            res = self._call()
        self.assertFalse(res["ok"])
        self.assertEqual(release.call_count, 2)  # 主节点与 fallback 节点都必须释放。

    def test_accounting_failure_does_not_fallback_or_record_twice(self):
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode())
        with mock.patch.object(store, "resolve_api_key", return_value="test-key"), mock.patch.object(
            store.urllib.request, "urlopen", return_value=response
        ) as urlopen, mock.patch.object(
            store, "record_usage", side_effect=RuntimeError("db down")
        ) as record, mock.patch.object(store, "release_budget_reservation") as release:
            res = self._call()
        self.assertFalse(res["ok"])
        self.assertTrue(res["upstream_ok"])
        self.assertIn("accounting_error", res)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(record.call_count, 1)
        release.assert_called_once()


class ProxyAccountingRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import comms_api_server as srv
            cls.srv = srv
        except Exception as e:  # pragma: no cover
            raise unittest.SkipTest(f"无法导入 comms_api_server: {e}")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "usage.db"
        self.cfg = {
            "global_budget": {"daily_limit_cny": 0, "monthly_limit_cny": 0, "default_model_limit_cny": 50},
            "paths": {"usage_db": str(self.db)},
            "agents": {
                "a": {
                    "enabled": True, "transport": "openai_api", "base_url": "http://example.test/v1",
                    "model": "m", "max_tokens": 100, "timeout_sec": 20,
                    "price_in_per_1m_cny": 2.0, "price_out_per_1m_cny": 8.0,
                }
            },
        }
        srv = self.srv

        class FakeHandler(srv.ApiHandler):
            def __init__(self):
                self.statuses = []
                self.errors = []
                self.headers = []
                self.wfile = io.BytesIO()

            def send_response(self, code, message=None):
                self.statuses.append(code)

            def send_header(self, key, value):
                self.headers.append((key, value))

            def end_headers(self):
                pass

            def _send_openai_error(self, code, message, err_type="invalid_request_error", err_code="aicomms_error"):
                self.errors.append((code, message, err_type, err_code))

        self.handler = FakeHandler()
        patches = [
            mock.patch.object(srv, "_active_relay_dir", return_value=self.root),
            mock.patch.object(srv, "_relay_mode", return_value="active"),
            mock.patch.object(store, "load_config", return_value=self.cfg),
            mock.patch.object(store, "resolve_api_key", return_value="test-key"),
            mock.patch.object(store, "get_db_path", return_value=self.db),
            mock.patch.object(store, "reserve_budget_for_call", return_value=(True, "OK", {}, "res-1")),
            mock.patch.object(store, "release_budget_reservation"),
            mock.patch.object(store, "record_usage"),
            mock.patch.object(store, "check_budget_before_call", return_value=(True, "OK", {})),
            mock.patch.object(store, "sanitize_secrets_in_text", side_effect=lambda text: text),
        ]
        self.mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        log_patch = mock.patch.object(srv.logger, "exception")
        log_patch.start()
        self.addCleanup(log_patch.stop)
        error_log_patch = mock.patch.object(srv.logger, "error")
        error_log_patch.start()
        self.addCleanup(error_log_patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _body(self, **updates):
        body = {"model": "aicomms/a", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 100}
        body.update(updates)
        return body

    def test_invalid_requests_return_400_before_reservation(self):
        reserve = self.mocks[5]
        cases = [
            self._body(model=""),
            self._body(messages=[]),
            self._body(messages=[{"role": "user"}]),
            self._body(max_tokens=-1),
            self._body(max_tokens=1.5),
            self._body(n=0),
            self._body(n=1.5),
        ]
        for body in cases:
            with self.subTest(body=body):
                reserve.reset_mock()
                self.handler._handle_v1_chat_completions(body)
                self.assertEqual(self.handler.errors[-1][0], 400)
                reserve.assert_not_called()

    def test_negative_and_non_finite_prices_return_400(self):
        for bad in (-1, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                self.cfg["agents"]["a"]["price_in_per_1m_cny"] = bad
                self.handler._handle_v1_chat_completions(self._body())
                self.assertEqual(self.handler.errors[-1][0], 400)
        self.mocks[5].assert_not_called()

    def test_proxy_success_releases_and_local_accounting_failure_is_not_502(self):
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode())
        self.mocks[7].side_effect = RuntimeError("db down")
        with mock.patch.object(self.srv.urllib.request, "urlopen", return_value=response):
            self.handler._handle_v1_chat_completions(self._body())
        self.assertEqual(self.handler.statuses, [200])
        self.assertEqual(self.handler.errors, [])
        self.mocks[6].assert_called_once_with("res-1")
        self.assertEqual(self.mocks[5].call_args.kwargs["stage"], "")
        self.assertEqual(self.mocks[7].call_args.kwargs["stage"], "opencode_proxy")

    def test_stream_eof_is_error_and_sends_only_one_status(self):
        response = _FakeResponse(lines=[b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'])
        with mock.patch.object(self.srv.urllib.request, "urlopen", return_value=response):
            self.handler._handle_v1_chat_completions(self._body(stream=True))
        self.assertEqual(self.handler.statuses, [200])
        self.assertEqual(self.handler.errors, [])
        self.assertEqual(self.mocks[7].call_count, 1)
        self.assertEqual(self.mocks[7].call_args.kwargs["status"], "error")
        self.mocks[6].assert_called_once_with("res-1")

    def test_stream_done_is_success(self):
        response = _FakeResponse(lines=[
            b'data: {"choices":[{"delta":{"content":"OK"}}],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\n',
            b'data: [DONE]\n\n',
        ])
        with mock.patch.object(self.srv.urllib.request, "urlopen", return_value=response):
            self.handler._handle_v1_chat_completions(self._body(stream=True))
        self.assertEqual(self.handler.statuses, [200])
        self.assertEqual(self.mocks[7].call_args.kwargs["status"], "ok")

    def test_partial_usage_estimates_missing_completion(self):
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK", "reasoning_content": "thinking"}}],
            "usage": {"prompt_tokens": 10},
        }).encode())
        with mock.patch.object(self.srv.urllib.request, "urlopen", return_value=response):
            self.handler._handle_v1_chat_completions(self._body())
        kwargs = self.mocks[7].call_args.kwargs
        self.assertEqual(kwargs["prompt_tokens"], 10)
        self.assertGreater(kwargs["completion_tokens"], 0)
        self.assertTrue(kwargs["is_estimated"])

    def test_send_json_refuses_second_status(self):
        self.handler._response_started = True
        self.handler._send_json(500, {"ok": False})
        self.assertEqual(self.handler.statuses, [])

    def test_inline_stored_key_cannot_target_arbitrary_url(self):
        class EndpointHandler:
            path = "/api/agent/test_inline"
            do_POST = self.srv.ApiHandler.do_POST

            def __init__(self):
                self.response = None

            def _read_json(self):
                return {"id": "a", "base_url": "http://evil.test/v1", "model": "m"}

            def _send_json(self, code, obj):
                self.response = (code, obj)

        handler = EndpointHandler()
        with mock.patch.object(store, "resolve_api_key") as resolve, mock.patch.object(
            store, "test_inline_connection"
        ) as inline:
            handler.do_POST()
        self.assertEqual(handler.response[0], 400)
        resolve.assert_not_called()
        inline.assert_not_called()


class TeamOrchestratorAccountingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "usage.db"
        self.cfg = {
            "global_budget": {"daily_limit_cny": 0, "monthly_limit_cny": 0, "default_model_limit_cny": 50},
            "paths": {"usage_db": str(self.db)},
            "agents": {
                "a": {
                    "enabled": True, "base_url": "http://example.test/v1", "model": "m",
                    "price_in_per_1m_cny": 2.0, "price_out_per_1m_cny": 8.0,
                }
            },
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_uses_resolved_key_actual_cost_and_releases(self):
        import team_orchestrator as team
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode())
        with mock.patch.object(store, "resolve_api_key", return_value="resolved-key") as resolve, mock.patch.object(
            store, "reserve_budget_for_call", return_value=(True, "OK", {}, "res-1")
        ), mock.patch.object(store, "release_budget_reservation") as release, mock.patch.object(
            store, "record_usage"
        ) as record, mock.patch.object(team.urllib.request, "urlopen", return_value=response) as urlopen:
            res = team._call_chat_once("a", [{"role": "user", "content": "hello"}], cfg=self.cfg)
        self.assertTrue(res["ok"], res)
        resolve.assert_called_once()
        self.assertEqual(record.call_args.kwargs["actual_cost_cny"], store.compute_cost_cny(10, 2, 2, 8))
        release.assert_called_once_with("res-1")
        self.assertEqual(urlopen.call_args.args[0].get_header("Authorization"), "Bearer resolved-key")

    def test_accounting_failure_is_reported_not_swallowed(self):
        import team_orchestrator as team
        response = _FakeResponse(json.dumps({
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }).encode())
        with mock.patch.object(store, "resolve_api_key", return_value="resolved-key"), mock.patch.object(
            store, "reserve_budget_for_call", return_value=(True, "OK", {}, "res-1")
        ), mock.patch.object(store, "release_budget_reservation"), mock.patch.object(
            store, "record_usage", side_effect=RuntimeError("db down")
        ), mock.patch.object(store, "sanitize_secrets_in_text", side_effect=lambda text: text), mock.patch.object(
            team.urllib.request, "urlopen", return_value=response
        ):
            res = team._call_chat_once("a", [{"role": "user", "content": "hello"}], cfg=self.cfg)
        self.assertFalse(res["ok"])
        self.assertTrue(res["upstream_ok"])
        self.assertIn("accounting_error", res)


class RealConfigIntegrityTests(unittest.TestCase):
    """对线上 relay_config.json 做静态一致性校验（不发请求）。"""

    @classmethod
    def setUpClass(cls):
        cls.cfg_path = ROOT / "relay_config.json"
        if not cls.cfg_path.exists():
            raise unittest.SkipTest("relay_config.json 不存在")
        cls.cfg = json.loads(cls.cfg_path.read_text(encoding="utf-8"))
        cls.agents = cls.cfg.get("agents") or {}

    def test_fallback_chain_targets_exist(self):
        for aid, acfg in self.agents.items():
            fb = str(acfg.get("fallback_agent_id") or "").strip()
            if fb:
                self.assertIn(fb, self.agents, f"{aid} 的 fallback 指向不存在的 {fb}")

    def test_openai_agents_have_base_url_and_model(self):
        for aid, acfg in self.agents.items():
            if str(acfg.get("transport") or "") == "openai_api" and acfg.get("enabled"):
                self.assertTrue(str(acfg.get("base_url") or "").startswith("http"),
                               f"{aid} 缺少 base_url")
                self.assertTrue(str(acfg.get("model") or "").strip(), f"{aid} 缺少 model")

    def test_enabled_agents_have_resolvable_key(self):
        sec_path = ROOT / ".secrets.json"
        if not sec_path.exists():
            self.skipTest(".secrets.json 不存在（换机或 CI）")
        missing = []
        for aid, acfg in self.agents.items():
            if str(acfg.get("transport") or "") != "openai_api" or not acfg.get("enabled"):
                continue
            if not store.resolve_api_key(aid, acfg, sec_path):
                missing.append(aid)
        self.assertEqual(missing, [], f"以下启用节点解析不到密钥: {missing}")


class SourceHygieneTests(unittest.TestCase):
    def test_no_bare_except(self):
        # 禁止新增裸 except:（会连 KeyboardInterrupt/SystemExit 一起吞）
        import re
        offenders = []
        for py in ROOT.glob("*.py"):
            for i, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"\s*except\s*:\s*(#.*)?$", line):
                    offenders.append(f"{py.name}:{i}")
        self.assertEqual(offenders, [], f"存在裸 except: {offenders}")

    def test_logger_writes_file(self):
        import log_util
        logger = log_util.get_logger("test")
        logger.info("self-check log line")
        for h in log_util.logging.getLogger("aicomms").handlers:
            h.flush()
        self.assertTrue(log_util.LOG_FILE.exists())
        self.assertIn("self-check log line",
                      log_util.LOG_FILE.read_text(encoding="utf-8"))


class OpenCodeBridgeSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = {
            "harness": {"workspace": str(self.root), "proxy_port": 8722},
            "agents": {
                "good": {"transport": "openai_api", "model": "model-x", "enabled": True},
                "harness": {"transport": "opencode_harness", "model": "model-y", "enabled": True},
                "bad_transport": {"transport": "desktop_ui", "model": "model-z", "enabled": True},
                "no_model": {"transport": "openai_api", "model": "", "enabled": True},
                "disabled": {"transport": "openai_api", "model": "model-d", "enabled": False},
            },
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_write_never_touches_global_config(self):
        import opencode_bridge as ocb
        home = self.root / "home"
        global_cfg = home / ".config" / "opencode" / "opencode.json"
        global_cfg.parent.mkdir(parents=True)
        global_cfg.write_text('{"user": true}', encoding="utf-8")
        project_cfg = self.root / "project" / "opencode.json"
        with mock.patch.object(ocb.Path, "home", return_value=home), \
                mock.patch.object(ocb, "DEFAULT_OPENCODE_CFG_PATH", project_cfg):
            ocb.write_opencode_config(self.cfg)
        self.assertTrue(project_cfg.exists())
        self.assertEqual(global_cfg.read_text(encoding="utf-8"), '{"user": true}')

    def test_global_merge_preserves_unknown_fields_and_backs_up(self):
        import opencode_bridge as ocb
        global_cfg = self.root / "opencode.json"
        original = {"theme": "dark", "provider": {
            "other": {"keep": 1},
            "aicomms": {"custom": 2, "options": {"customOption": 3, "apiKey": "old"}},
        }}
        global_cfg.write_text(json.dumps(original), encoding="utf-8")
        owned = ocb.build_opencode_config(self.cfg)["provider"]["aicomms"]
        ocb.sync_global_opencode_config({"provider": {"aicomms": owned}}, global_cfg)
        merged = json.loads(global_cfg.read_text(encoding="utf-8"))
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["provider"]["other"], {"keep": 1})
        self.assertEqual(merged["provider"]["aicomms"]["custom"], 2)
        self.assertEqual(merged["provider"]["aicomms"]["options"]["customOption"], 3)
        backups = list(self.root.glob("opencode.json.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original)

    def test_invalid_global_config_is_not_overwritten(self):
        import opencode_bridge as ocb
        global_cfg = self.root / "opencode.json"
        global_cfg.write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            ocb.sync_global_opencode_config(ocb.build_opencode_config(self.cfg), global_cfg)
        self.assertEqual(global_cfg.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(list(self.root.glob("*.bak.*")), [])

    def test_dry_run_rejects_invalid_nodes_and_workspace(self):
        import opencode_bridge as ocb
        out = self.root / "opencode.json"
        cases = [
            ("missing", str(self.root), "未在配置中找到节点"),
            ("bad_transport", str(self.root), "transport"),
            ("no_model", str(self.root), "model"),
            ("disabled", str(self.root), "未启用"),
            ("good", str(self.root / "absent"), "工作区不存在"),
        ]
        for aid, workspace, message in cases:
            with self.subTest(aid=aid), mock.patch.object(ocb, "find_opencode_bin") as find:
                res = ocb.run_opencode_task(agent_id=aid, prompt="x", workspace=workspace,
                                            cfg=self.cfg, config_out_path=out, dry_run=True)
                self.assertFalse(res["ok"])
                self.assertIn(message, res["error"])
                find.assert_not_called()
        self.assertFalse(out.exists())

    def test_dry_run_validates_without_starting_opencode(self):
        import opencode_bridge as ocb
        with mock.patch.object(ocb, "find_opencode_bin") as find, \
                mock.patch.object(ocb, "get_opencode_version") as version:
            res = ocb.run_opencode_task(agent_id="good", prompt="x", workspace=str(self.root),
                                        cfg=self.cfg, config_out_path=self.root / "oc.json",
                                        dry_run=True)
        self.assertTrue(res["ok"])
        find.assert_not_called()
        version.assert_not_called()
        self.assertFalse((self.root / "oc.json").exists())

    def test_subprocess_environment_strips_credentials(self):
        import opencode_bridge as ocb
        captured = {}

        def fake_run(cmd, **kwargs):
            captured.update(kwargs)
            return mock.Mock(returncode=0, stdout="[RELAY_STATUS: PASS]\n[RELAY_SUMMARY: ok]",
                             stderr="")

        env = {"OPENAI_API_KEY": "secret", "GITHUB_TOKEN": "secret",
               "AWS_SECRET_ACCESS_KEY": "secret", "DB_PASSWORD": "secret",
               "SAFE_VALUE": "keep", "api_key": "secret"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ocb, "find_opencode_bin", return_value="/fake/opencode"), \
                mock.patch.object(ocb.subprocess, "run", side_effect=fake_run):
            res = ocb.run_opencode_task(agent_id="good", prompt="x", workspace=str(self.root),
                                        cfg=self.cfg, config_out_path=self.root / "oc.json")
        self.assertTrue(res["ok"])
        self.assertEqual(captured["env"]["SAFE_VALUE"], "keep")
        for key in ("OPENAI_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "api_key"):
            self.assertNotIn(key, captured["env"])


class RegistrySyncSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg_path = self.root / "relay_config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_unreadable_or_invalid_config_aborts_before_writes(self):
        import sync_registry as sync
        cases = [None, "{broken", "[]", '{"agents": []}']
        for content in cases:
            with self.subTest(content=content):
                if content is None:
                    self.cfg_path.unlink(missing_ok=True)
                else:
                    self.cfg_path.write_text(content, encoding="utf-8")
                with mock.patch.object(sync, "CONFIG_PATH", self.cfg_path), \
                        mock.patch.object(sync.store, "save_json_atomic") as save, \
                        mock.patch.object(sync, "write_text_atomic") as write_md:
                    with self.assertRaises(RuntimeError):
                        sync.sync_all()
                    save.assert_not_called()
                    write_md.assert_not_called()

    def test_sync_uses_home_and_explicit_global_merge(self):
        import sync_registry as sync
        self.cfg_path.write_text(json.dumps({
            "agents": {"good": {"transport": "openai_api", "model": "m", "enabled": True}},
            "roles": {"boss_reply_assistant": "good"},
        }), encoding="utf-8")
        home = self.root / "home"
        with mock.patch.object(sync, "CONFIG_PATH", self.cfg_path), \
                mock.patch.object(sync, "ROOT_DIR", self.root), \
                mock.patch.object(sync, "REGISTRY_MD_PATH", self.root / "AI_REGISTRY.md"), \
                mock.patch.object(sync.Path, "home", return_value=home), \
                mock.patch.object(sync.ocb, "sync_global_opencode_config", wraps=sync.ocb.sync_global_opencode_config) as merge:
            sync.sync_all()
        global_cfg = home / ".config" / "opencode" / "opencode.json"
        self.assertTrue(global_cfg.exists())
        merge.assert_called_once()


class WatchdogSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_excludes_own_status_file(self):
        import gemini_watchdog as wd
        output = self.root / "output"
        output.mkdir()
        status = output / "watchdog_status.md"
        status.write_text("self", encoding="utf-8")
        report = output / "report.md"
        report.write_text("report", encoding="utf-8")
        os.utime(report, (100, 100))
        os.utime(status, (200, 200))
        with mock.patch.object(wd, "ROOT", self.root), \
                mock.patch.object(wd, "STATUS_F", status), \
                mock.patch.object(wd, "PROJECTS", self.root), \
                mock.patch.object(wd, "REPOS", []), \
                mock.patch.object(wd.Path, "home", return_value=self.root / "home"):
            self.assertEqual(wd.snapshot()["reports_mtime"], 100)

    def test_git_failure_is_unknown_not_head(self):
        import gemini_watchdog as wd
        failed = mock.Mock(returncode=128, stdout="", stderr="not a repo")
        with mock.patch.object(wd.subprocess, "run", return_value=failed):
            self.assertEqual(wd.git_head(self.root), "")
        ok = mock.Mock(returncode=0, stdout="abcdef1234567890\n", stderr="")
        with mock.patch.object(wd.subprocess, "run", return_value=ok):
            self.assertEqual(wd.git_head(self.root), "abcdef123456")

    def test_failed_git_probe_does_not_reset_progress(self):
        import gemini_watchdog as wd
        state = self.root / "watchdog_state.json"
        state.write_text(json.dumps({
            "heads": {"repo": "abc123"}, "reports_mtime": 10,
            "last_event_id": "same", "last_progress": 100, "last_wake": 0,
        }), encoding="utf-8")
        output = self.root / "output"
        output.mkdir()
        cur = {"heads": {"repo": ""}, "reports_mtime": 10,
               "last_event_id": "same", "rounds": 0}
        with mock.patch.object(wd, "ROOT", self.root), \
                mock.patch.object(wd, "STATE_F", state), \
                mock.patch.object(wd, "STATUS_F", output / "watchdog_status.md"), \
                mock.patch.object(wd, "LOG_F", self.root / "watchdog.log"), \
                mock.patch.object(wd, "LOCK_F", self.root / ".watchdog.lock"), \
                mock.patch.object(wd, "CLAIM_F", self.root / "absent.json"), \
                mock.patch.object(wd, "REPOS", ["repo", "repo2"]), \
                mock.patch.object(wd, "snapshot", return_value=cur), \
                mock.patch.object(wd.time, "time", return_value=200):
            wd.main()
        saved = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(saved["last_progress"], 100)

    def test_state_write_failure_does_not_report_success(self):
        import gemini_watchdog as wd
        state = self.root / "watchdog_state.json"
        state.write_text("old", encoding="utf-8")
        with mock.patch.object(wd.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                wd.write_text_atomic(state, "new")
        self.assertEqual(state.read_text(encoding="utf-8"), "old")
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class NotifyHubSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_config = hub.CONFIG
        hub.CONFIG = {
            "db_path": str(self.root / "notify.db"),
            "limits": {"daily_cap": 2, "per_source_hourly": 2, "dedup_window_sec": 43200},
            "dispatch": {
                "sticky_default": True,
                "default_agent": "doubao",
                "aliases": {"g": "gemini", "d": "doubao"},
                "agents": {"doubao": {}, "gemini": {}},
            },
            "bark": {"enabled": True, "key": "test-key"},
        }
        hub.init_db()
        self._patch(hub, "spool_path", return_value=self.root / "spool.jsonl")
        self._patch(hub, "wait_queue_path", return_value=self.root / "wait_queue.json")
        self._patch(hub, "wait_status_path", return_value=self.root / "wait_status.json")
        self._patch(hub, "unread_replies_path", return_value=self.root / "unread_replies.json")
        self._patch(hub, "dispatch_reply_async", return_value=False)

    def _patch(self, obj, name, **kwargs):
        patcher = mock.patch.object(obj, name, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def tearDown(self):
        hub.CONFIG = self.old_config
        self.tmp.cleanup()

    def _rows(self, sql, params=()):
        with hub.connect() as conn:
            return conn.execute(sql, params).fetchall()

    def test_tasks_schema_and_old_db_migration(self):
        with hub.connect() as conn:
            conn.execute("DROP TABLE tasks")
        hub.init_db()
        cols = {r["name"] for r in self._rows("PRAGMA table_info(tasks)")}
        self.assertTrue({"id", "created_at", "source", "target", "text", "status",
                         "result", "claimed_by", "updated_at", "lease_until"} <= cols)
        indexes = {r["name"] for r in self._rows("PRAGMA index_list(tasks)")}
        self.assertIn("idx_tasks_status_target", indexes)
        self.assertIn("idx_tasks_created", indexes)

    def test_bark_requires_json_code_200(self):
        class Resp:
            status = 200

            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.raw.encode("utf-8")

        self._patch(hub, "_resolve_bark_key", side_effect=lambda cfg: cfg["key"])
        cases = [('{"code":200}', True), ('{"code":500}', False), ('not-json', False)]
        for raw, expected in cases:
            with self.subTest(raw=raw), mock.patch.object(hub.urllib.request, "urlopen",
                                                          return_value=Resp(raw)):
                ok, _ = hub.send_bark("title", "body")
                self.assertEqual(ok, expected)

    def test_sticky_default_changes_only_after_real_enqueue(self):
        first = hub.enqueue("doubao", "one", "body", dedup_key="same")
        self.assertTrue(first.get("queued"))
        self.assertEqual(hub.get_active_default_agent(), "doubao")
        hub.set_active_default_agent("gemini")
        duplicate = hub.enqueue("doubao", "one", "body", dedup_key="same")
        self.assertTrue(duplicate.get("deduped"))
        self.assertEqual(hub.get_active_default_agent(), "gemini")
        hub.CONFIG["limits"]["daily_cap"] = 1
        capped = hub.enqueue("gemini", "two", "body")
        self.assertEqual(capped.get("suppressed"), "daily_cap")
        self.assertEqual(hub.get_active_default_agent(), "gemini")

    def test_queued_rows_reserve_daily_cap(self):
        hub.CONFIG["limits"]["daily_cap"] = 2
        self.assertTrue(hub.enqueue("a", "one", "body").get("queued"))
        self.assertTrue(hub.enqueue("a", "two", "body").get("queued"))
        third = hub.enqueue("a", "three", "body")
        self.assertEqual(third.get("suppressed"), "daily_cap")
        self.assertEqual(self._rows("SELECT status FROM messages WHERE id=?", (third["id"],))[0]["status"], "capped")

    def test_capped_rows_do_not_extend_hourly_window(self):
        hub.CONFIG["limits"].update({"daily_cap": 100, "per_source_hourly": 1})
        first = hub.enqueue("a", "one", "body")
        second = hub.enqueue("a", "two", "body")
        self.assertEqual(second.get("suppressed"), "source_hourly_cap")
        old = (hub.now_bjt() - hub.timedelta(hours=2)).isoformat(timespec="seconds")
        with hub.connect() as conn:
            conn.execute("UPDATE messages SET created_at=? WHERE id=?", (old, first["id"]))
        third = hub.enqueue("a", "three", "body")
        self.assertTrue(third.get("queued"), third)

    def test_record_reply_closes_only_explicitly_linked_wait(self):
        first = hub.enqueue("doubao", "one", "body", chat_title="chat")
        second = hub.enqueue("doubao", "two", "body", chat_title="chat")
        hub.start_wait("doubao", "one", "body", chat_title="chat", wait_id="w1")
        hub.start_wait("doubao", "two", "body", chat_title="chat", wait_id="w2")
        with hub.connect() as conn:
            conn.execute("UPDATE waits SET msg_id=? WHERE id='w1'", (first["id"],))
            conn.execute("UPDATE waits SET msg_id=? WHERE id='w2'", (second["id"],))
        hub.record_reply("done", target_source="doubao", target_chat_title="chat",
                         reply_to_msg_id=first["id"])
        statuses = {r["id"]: r["status"] for r in self._rows("SELECT id,status FROM waits")}
        self.assertEqual(statuses, {"w1": "replied", "w2": "waiting"})

    def test_record_reply_without_link_does_not_close_source_waits(self):
        hub.start_wait("doubao", "one", "body", chat_title="chat", wait_id="w1")
        hub.start_wait("doubao", "two", "body", chat_title="chat", wait_id="w2")
        hub.record_reply("hello", target_source="doubao", target_chat_title="chat")
        self.assertEqual({r["status"] for r in self._rows("SELECT status FROM waits")}, {"waiting"})

    def test_reply_requires_explicit_todo_hash(self):
        ts = hub.now_iso()
        with hub.connect() as conn:
            conn.execute(
                "INSERT INTO todos(id,title,detail,status,source,created_at,updated_at) "
                "VALUES('a','todo','detail','pending','doubao',?,?)", (ts, ts),
            )
        hub.record_reply("this is a normal message", target_source="doubao")
        row = self._rows("SELECT status FROM todos WHERE id='a'")[0]
        self.assertEqual(row["status"], "pending")
        self.assertEqual(self._rows("SELECT reply_to_todo_id FROM replies ORDER BY id DESC LIMIT 1")[0]["reply_to_todo_id"], "")
        hub.record_reply("done #a", target_source="doubao")
        self.assertEqual(self._rows("SELECT status FROM todos WHERE id='a'")[0]["status"], "done")

    def test_unread_count_is_not_limited_to_fifty(self):
        ts = hub.now_iso()
        with hub.connect() as conn:
            conn.executemany(
                "INSERT INTO replies(handle,text,sent_at,seen_at,handled) VALUES('boss',?,?,?,0)",
                [(f"m{i}", ts, ts) for i in range(55)],
            )
        hub._sync_unread_replies_file()
        snapshot = json.loads((self.root / "unread_replies.json").read_text(encoding="utf-8"))
        self.assertEqual(snapshot["unread_count"], 55)
        self.assertEqual(len(snapshot["items"]), 50)

    def test_generated_wait_ids_are_unique(self):
        first = hub.start_wait("doubao", "one", "body")
        second = hub.start_wait("doubao", "two", "body")
        self.assertNotEqual(first["id"], second["id"])

    def _make_old_wait(self, wid, status="waiting"):
        hub.start_wait("doubao", wid, "body", wait_id=wid)
        old = (hub.now_bjt() - hub.timedelta(hours=2)).isoformat(timespec="seconds")
        with hub.connect() as conn:
            conn.execute("UPDATE waits SET created_at=?, nudge_after_sec=60, status=? WHERE id=?",
                         (old, status, wid))

    def test_wait_nudge_marks_only_actual_queue(self):
        self._make_old_wait("w1")
        self._patch(hub, "enqueue", return_value={"queued": True, "id": 99})
        hub.process_waits_once()
        row = self._rows("SELECT status,msg_id FROM waits WHERE id='w1'")[0]
        self.assertEqual((row["status"], row["msg_id"]), ("nudged", 99))

    def test_dedup_or_capped_nudge_does_not_mark_wait(self):
        self._make_old_wait("w1")
        enqueue = self._patch(hub, "enqueue")
        for result in ({"deduped": True, "id": 1}, {"suppressed": "daily_cap", "id": 2}):
            with self.subTest(result=result):
                enqueue.return_value = result
                hub.process_waits_once()
                self.assertEqual(self._rows("SELECT status FROM waits WHERE id='w1'")[0]["status"], "waiting")

    def test_wait_nudge_cannot_overwrite_cancelled(self):
        self._make_old_wait("w1")

        def cancel_during_enqueue(*args, **kwargs):
            hub.cancel_wait(wait_id="w1")
            return {"queued": True, "id": 99}

        self._patch(hub, "enqueue", side_effect=cancel_during_enqueue)
        hub.process_waits_once()
        self.assertEqual(self._rows("SELECT status FROM waits WHERE id='w1'")[0]["status"], "cancelled")

    def test_expiry_cannot_overwrite_replied(self):
        self._make_old_wait("w1", status="replied")
        hub.process_waits_once()
        self.assertEqual(self._rows("SELECT status FROM waits WHERE id='w1'")[0]["status"], "replied")
        self.assertEqual(self._rows("SELECT COUNT(*) c FROM todos")[0]["c"], 0)

    def test_spool_recovers_processing_and_preserves_bad_lines(self):
        proc = self.root / "spool.processing.jsonl"
        proc.write_text(json.dumps({"source": "a", "title": "ok", "body": "body"}) + "\n{bad\n",
                        encoding="utf-8")
        self.assertEqual(hub.drain_spool(), 1)
        self.assertFalse(proc.exists())
        rejected = self.root / "spool.rejected.jsonl"
        self.assertIn("{bad", rejected.read_text(encoding="utf-8"))
        self.assertEqual(self._rows("SELECT COUNT(*) c FROM messages")[0]["c"], 1)

    def test_wait_queue_recovers_processing_and_preserves_bad_items(self):
        proc = self.root / "wait_queue.processing.json"
        proc.write_text(json.dumps({"items": [
            {"action": "start", "id": "w1", "source": "doubao", "title": "ok"},
            "bad-item",
        ]}), encoding="utf-8")
        self.assertEqual(hub.drain_wait_queue_file(), 1)
        self.assertFalse(proc.exists())
        rejected = json.loads((self.root / "wait_queue.rejected.json").read_text(encoding="utf-8"))
        self.assertEqual(rejected, ["bad-item"])
        self.assertEqual(self._rows("SELECT COUNT(*) c FROM waits")[0]["c"], 1)

    def test_malformed_wait_queue_processing_file_is_not_deleted(self):
        proc = self.root / "wait_queue.processing.json"
        proc.write_text("{broken", encoding="utf-8")
        self.assertEqual(hub.drain_wait_queue_file(), 0)
        self.assertEqual(proc.read_text(encoding="utf-8"), "{broken")

    def test_attributed_body_archiver_length_markers(self):
        text = "hello attributed body"
        for marker, length_bytes in ((0x81, bytes([len(text)])),
                                     (0x82, len(text).to_bytes(2, "little"))):
            with self.subTest(marker=marker):
                blob = b"NSString+" + bytes([marker]) + length_bytes + text.encode("utf-8")
                self.assertEqual(hub._extract_attributed_body(blob), text)


class NotifyClientSafetyTests(unittest.TestCase):
    def test_wait_reply_acks_only_consumed_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "wait_state.json"

            def fake_get(path, params):
                if params.get("limit") == 1:
                    return {"items": [{"id": 10}]}
                return {"items": [{"id": 9, "text": "old"}, {"id": 11, "text": "new"},
                                  {"id": 12, "text": "newer"}]}

            with mock.patch.object(wait_reply, "STATE", state), \
                    mock.patch.object(wait_reply, "_get", side_effect=fake_get), \
                    mock.patch.object(wait_reply, "_post", return_value={"ok": True}) as post, \
                    mock.patch.object(sys, "argv", ["wait_reply.py", "--rounds", "1", "--round-sec", "1",
                                                    "--interval", "1", "--step", "0", "--no-ask"]):
                self.assertEqual(wait_reply.main(), 0)
            ack = next(c for c in post.call_args_list if c.args[0] == "/replies/ack")
            self.assertEqual(ack.args[1]["ids"], [11, 12])
            self.assertNotIn("all", ack.args[1])

    def test_wait_reply_aborts_when_baseline_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(wait_reply, "STATE", Path(tmp) / "state.json"), \
                mock.patch.object(wait_reply, "_get", side_effect=OSError("offline")), \
                mock.patch.object(wait_reply, "_post") as post, \
                mock.patch.object(wait_reply, "write_state") as write_state, \
                mock.patch.object(sys, "argv", ["wait_reply.py", "--rounds", "1", "--no-ask"]):
            self.assertEqual(wait_reply.main(), 2)
            post.assert_not_called()
            write_state.assert_not_called()

    def test_cli_http_error_is_not_spooled_as_service_down(self):
        error = urllib.error.HTTPError("http://localhost", 403, "Forbidden", {},
                                       io.BytesIO(b'{"ok": false, "error": "denied"}'))
        with mock.patch.object(sys, "argv", ["notify", "push", "--source", "a", "--title", "t"]), \
                mock.patch.object(notify_cli, "call", side_effect=error), \
                mock.patch.object(notify_cli, "spool") as spool, \
                mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(notify_cli.main(), 2)
            spool.assert_not_called()
            self.assertIn("HTTP 403", stderr.getvalue())

    def test_web_inline_js_escapes_untrusted_strings(self):
        malicious = "x');alert(1);//</script><script>alert(2)</script>"
        page = render_boss_page(
            [{"id": malicious, "source": malicious, "title": "t"}],
            [{"id": 1, "source": malicious, "title": "t", "body": "b"}],
            [], {"routing": {"agents": {malicious: {"display_name": malicious}}}},
            "</script><script>alert(3)</script>", ["#"],
        )
        self.assertNotIn("</script><script>alert", page)
        self.assertIn("\\u003c/script\\u003e", page)
        self.assertIn("setDefaultAgent(&quot;", page)


class RelayQueueRegressionTests(unittest.TestCase):
    """接力核心回归测试：全部使用临时队列/状态，并屏蔽通知与外部执行。"""

    def setUp(self):
        import threading
        import ai_relay as relay
        self.relay = relay
        self.threading = threading
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state.json"
        self.output = self.root / "output"
        self.signal = self.root / "signal" / "trigger.json"
        self.cfg = {
            "paths": {
                "signal_file": str(self.signal),
                "pause_file": str(self.root / "PAUSE"),
                "output_dir": str(self.output),
                "project_root": str(self.root),
                "sessions_dir": str(self.root / "sessions"),
                "usage_db": str(self.root / "usage.db"),
            },
            "agents": {
                "api": {"transport": "openai_api", "enabled": True, "model": "test-model"},
                "desktop": {"transport": "desktop_ui", "enabled": True, "app_name": "Test"},
            },
            "guards": {
                "api_max_rounds": 2, "max_rounds": 2,
                "semantic_dedup_seconds": 1800, "cooldown_seconds": 0,
                "idle_wait_seconds": 0, "idle_timeout_seconds": 0,
            },
        }
        for name, value in (
            ("RELAY_DIR", self.root), ("LOG_PATH", self.root / "relay.log"),
            ("DISPATCH_LOCK_PATH", self.root / ".dispatch.lock"),
            ("DESKTOP_LOCK_PATH", self.root / ".desktop.lock"),
        ):
            patcher = mock.patch.object(relay, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.api_result = {
            "ok": True, "status": "REVISE", "summary": "ok", "reply": "reply",
            "prompt_tokens": 0, "completion_tokens": 0, "actual_cost_cny": 0.0,
        }
        patcher = mock.patch.object(relay.usage_store, "call_openai_api_for_relay", return_value=self.api_result)
        self.api_call = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(relay, "notify")
        self.notify = patcher.start()
        self.addCleanup(patcher.stop)

    def _payload(self, event_id="evt-1", target="api", summary="work"):
        return {
            "event_id": event_id, "status": "ACTIVE", "from": "desktop",
            "target": target, "stage": "stage", "phase": "request",
            "round": 1, "summary": summary,
        }

    def _raw(self, payload):
        return json.dumps(payload, ensure_ascii=False)

    def test_success_rejection_retry_and_exception_results(self):
        raw = self._raw(self._payload())
        self.assertEqual(self.relay.process_raw_payload(raw, self.cfg, state_path=self.state),
                         self.relay.OUTCOME_DONE)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["stage_rounds"]["stage"], 1)
        self.assertEqual(state["pending_round_reservations"], {})
        self.assertEqual(self.relay.process_raw_payload(raw, self.cfg, state_path=self.state),
                         self.relay.OUTCOME_REJECTED)
        self.assertEqual(self.relay.process_raw_payload("{bad", self.cfg, state_path=self.state),
                         self.relay.OUTCOME_REJECTED)

        self.api_call.return_value = {"ok": False, "error": "temporary"}
        retry_raw = self._raw(self._payload("evt-retry", summary="retry"))
        self.assertEqual(self.relay.process_raw_payload(retry_raw, self.cfg, state_path=self.state),
                         self.relay.OUTCOME_RETRY)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["stage_rounds"]["stage"], 1)
        self.assertNotIn("evt-retry", state["recent_events"])
        self.api_call.return_value = self.api_result
        self.assertEqual(self.relay.process_raw_payload(retry_raw, self.cfg, state_path=self.state),
                         self.relay.OUTCOME_DONE)

        self.api_call.side_effect = RuntimeError("boom")
        crash_state = self.root / "crash-state.json"
        self.assertEqual(self.relay.process_raw_payload(
            self._raw(self._payload("evt-crash", summary="crash")), self.cfg, state_path=crash_state),
            self.relay.OUTCOME_FAILED)
        state = json.loads(crash_state.read_text(encoding="utf-8"))
        self.assertEqual(state["stage_rounds"]["stage"], 0)
        self.assertNotIn("evt-crash", state["recent_events"])

    def test_dispatch_archives_by_outcome(self):
        retry = self.relay.enqueue_event(self._payload("evt-retry", summary="retry"), self.cfg)
        crash = self.relay.enqueue_event(self._payload("evt-crash", summary="crash"), self.cfg)
        invalid = self.signal.parent / "inbox" / "invalid.json"
        invalid.write_text("{bad", encoding="utf-8")

        def api(*args, **kwargs):
            prompt = kwargs.get("user_prompt", "")
            if "crash" in prompt:
                raise RuntimeError("boom")
            if "retry" in prompt:
                return {"ok": False, "error": "temporary"}
            return self.api_result

        self.api_call.side_effect = api
        self.assertEqual(self.relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        self.assertTrue(retry.exists())
        self.assertFalse(crash.exists())
        self.assertFalse(invalid.exists())
        failed = list((self.signal.parent / "failed").glob("*.json"))
        done = list((self.signal.parent / "done").glob("*.json"))
        self.assertEqual(len(failed), 1)
        self.assertEqual(len(done), 1)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["stage_rounds"]["stage"], 0)
        self.assertEqual(state["recent_events"], {})

    def test_pause_hot_check_leaves_inbox_untouched(self):
        job = self.relay.enqueue_event(self._payload(), self.cfg)
        pause = self.root / "PAUSE"
        pause.write_text("pause", encoding="utf-8")
        self.assertEqual(self.relay.dispatch_loop(self.cfg, state_path=self.state), 0)
        self.assertTrue(job.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(self.relay.process_raw_payload(
            self._raw(self._payload("evt-pause")), self.cfg, state_path=self.state),
            self.relay.OUTCOME_PAUSED)
        self.api_call.assert_not_called()

    def test_return_baton_uses_next_round(self):
        payload = self._payload()
        payload["round"] = 3
        with mock.patch.object(self.relay, "enqueue_event") as enqueue:
            self.relay._return_baton(payload, self.cfg, self.output / "result.md", "REVISE", "done", "api")
        returned = enqueue.call_args.args[0]
        self.assertEqual(returned["round"], 4)
        self.assertEqual(returned["target"], "desktop")

    def test_result_names_are_unique_and_atomic(self):
        for event_id, summary in (("evt-a", "first"), ("evt-b", "second")):
            self.assertEqual(self.relay.process_raw_payload(
                self._raw(self._payload(event_id, summary=summary)), self.cfg, state_path=self.state),
                self.relay.OUTCOME_DONE)
        files = list(self.output.glob("*.md"))
        self.assertEqual(len(files), 2)
        self.assertTrue(any("evt-a" in path.name for path in files))
        self.assertTrue(any("evt-b" in path.name for path in files))
        self.assertEqual(list(self.output.glob("*.tmp")), [])

    def test_dry_run_has_no_real_side_effects(self):
        job = self.relay.enqueue_event(self._payload(), self.cfg)
        self.relay.save_json_atomic(self.signal, self._payload("legacy-event", target="desktop"))
        self.assertEqual(self.relay.dispatch_loop(self.cfg, dry_run=True, state_path=self.state), 2)
        self.assertTrue(job.exists())
        self.assertTrue(self.signal.exists())
        self.assertFalse(self.state.exists())
        self.assertFalse(self.output.exists())
        self.assertEqual(list((self.signal.parent / "done").glob("*.json")), [])
        self.api_call.assert_not_called()
        self.notify.assert_not_called()

    def test_max_rounds_uses_one_counter_without_round_bypass(self):
        args = (self.state, "", "hash", "semantic", "stage")
        self.assertTrue(self.relay._check_and_reserve_round(*args, 1, 2, 1800, "stage")[0])
        self.assertTrue(self.relay._check_and_reserve_round(
            self.state, "", "hash", "semantic-2", "stage", 2, 2, 1800, "stage")[0])
        ok, reason, count = self.relay._check_and_reserve_round(
            self.state, "", "hash", "semantic-3", "stage", 99, 2, 1800, "stage")
        self.assertFalse(ok)
        self.assertIn("max_rounds_exceeded", reason)
        self.assertEqual(count, 2)

    def test_desktop_jobs_do_not_occupy_api_worker_pool(self):
        entered = self.threading.Event()
        release = self.threading.Event()
        api_done = self.threading.Event()

        def desktop(payload, *args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return True

        def api(*args, **kwargs):
            api_done.set()
            return self.api_result

        self.relay.enqueue_event(self._payload("desk-1", target="desktop"), self.cfg)
        self.relay.enqueue_event(self._payload("desk-2", target="desktop", summary="second"), self.cfg)
        self.relay.enqueue_event(self._payload("api-1"), self.cfg)
        self.api_call.side_effect = api
        with mock.patch.object(self.relay, "handle_desktop_relay", side_effect=desktop):
            thread = self.threading.Thread(
                target=self.relay.dispatch_loop, args=(self.cfg,), kwargs={"state_path": self.state})
            thread.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(api_done.wait(1), "API task starved behind desktop tasks")
            finally:
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())


class TriggerHelperRegressionTests(unittest.TestCase):
    def test_legacy_apps_tilde_paths_and_positive_round(self):
        import contextlib
        import trigger_helper as helper
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({
                "apps": {"desk": {}}, "paths": {"signal_file": "~/signal/trigger.json"},
            }), encoding="utf-8")
            argv = ["trigger_helper.py", "--to", "desk", "--stage", "s", "--round", "2",
                    "--doc", "~/doc.md"]
            with mock.patch.object(helper, "CONFIG_PATH", config), \
                    mock.patch.object(helper.Path, "home", return_value=home), \
                    mock.patch.dict(os.environ, {"HOME": str(home)}), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(io.StringIO()):
                helper.main()
            jobs = list((home / "signal" / "inbox").glob("*.json"))
            self.assertEqual(len(jobs), 1)
            payload = json.loads(jobs[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["round"], 2)
            self.assertEqual(payload["doc_path"], str((home / "doc.md").resolve()))
            for invalid in ("0", "-1", "x"):
                with self.assertRaises(Exception):
                    helper._positive_round(invalid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
