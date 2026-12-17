#!/usr/bin/env python3
"""
ai-comms v2.1 · 纯 API 密钥管理、厂商预设、用量预估、SQLite 账本、
7日趋势与性价比统计、单任务预算帽、自动降级兜底与额度告警模块。
零外部依赖（Python 3 标准库 + SQLite WAL）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

BJT = timezone(timedelta(hours=8))
ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "relay_config.json"
SECRETS_PATH = ROOT_DIR / ".secrets.json"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "api_usage.db"

_log = logging.getLogger("aicomms.usage")

DEFAULT_RELAY_PROTOCOL_PROMPT = (
    "你正在通过 AIComms 多 AI 接力通道与另一位 AI 进行协作交流。\n"
    "交流原理：每轮你会收到当前阶段、轮次、对方上一轮摘要以及关联文档内容；"
    "你的回复会被自动保存为结果文档，并由接力程序把你的摘要和状态传回给对方继续处理，"
    "直到双方达成一致或需要人工介入。\n"
    "请直接围绕当前议题与对方交流。在回复的最后两行，请严格附上以下接力控制标记（供程序解析）：\n"
    "[RELAY_STATUS: PASS 或 REVISE 或 ESCALATE]"
    "（PASS=本阶段达成一致可结束，REVISE=需要对方继续修改或回应，ESCALATE=需要人工介入）\n"
    "[RELAY_SUMMARY: 一句话概括本轮核心结论，将直接传给对方]"
)

PROVIDER_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "scheme": "https",
        "api_host": "api.deepseek.com",
        "api_path": "/v1",
        "models": [
            {"id": "deepseek-reasoner", "label": "DeepSeek R1（深度推理）", "price_in": 4.0, "price_out": 16.0},
            {"id": "deepseek-chat", "label": "DeepSeek V3（高性价比）", "price_in": 2.0, "price_out": 8.0},
        ],
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "scheme": "https",
        "api_host": "api.openai.com",
        "api_path": "/v1",
        "models": [
            {"id": "gpt-4o", "label": "GPT-4o", "price_in": 18.0, "price_out": 72.0},
            {"id": "gpt-4o-mini", "label": "GPT-4o mini（轻量）", "price_in": 1.1, "price_out": 4.4},
            {"id": "o3-mini", "label": "o3-mini（推理）", "price_in": 8.0, "price_out": 32.0},
        ],
    },
    {
        "id": "ark",
        "name": "火山方舟",
        "scheme": "https",
        "api_host": "ark.cn-beijing.volces.com",
        "api_path": "/api/v3",
        "models": [
            {"id": "ep-custom", "label": "方舟推理接入点（填 Endpoint ID）", "price_in": 2.0, "price_out": 8.0},
        ],
    },
    {
        "id": "siliconflow",
        "name": "硅基流动",
        "scheme": "https",
        "api_host": "api.siliconflow.cn",
        "api_path": "/v1",
        "models": [
            {"id": "deepseek-ai/DeepSeek-R1", "label": "DeepSeek-R1（硅基）", "price_in": 4.0, "price_out": 16.0},
            {"id": "deepseek-ai/DeepSeek-V3", "label": "DeepSeek-V3（硅基）", "price_in": 2.0, "price_out": 8.0},
            {"id": "Qwen/Qwen2.5-72B-Instruct", "label": "Qwen2.5-72B", "price_in": 4.0, "price_out": 4.0},
        ],
    },
    {
        "id": "ollama",
        "name": "本地 Ollama",
        "scheme": "http",
        "api_host": "127.0.0.1:11434",
        "api_path": "/v1",
        "models": [
            {"id": "qwen2.5:14b", "label": "Qwen2.5 14B（本地免费）", "price_in": 0.0, "price_out": 0.0},
            {"id": "deepseek-r1:14b", "label": "DeepSeek-R1 14B（本地免费）", "price_in": 0.0, "price_out": 0.0},
        ],
    },
    {
        "id": "custom",
        "name": "自定义",
        "scheme": "https",
        "api_host": "",
        "api_path": "/v1",
        "models": [],
    },
]


def now_bjt() -> datetime:
    return datetime.now(BJT)


def now_iso() -> str:
    return now_bjt().isoformat(timespec="seconds")


def today_str() -> str:
    return now_bjt().strftime("%Y-%m-%d")


def month_str() -> str:
    return now_bjt().strftime("%Y-%m")


_BUDGET_LOCK = threading.Lock()
_INFLIGHT_RESERVATIONS: Dict[str, Tuple[str, str, float, float]] = {}
_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: Dict[str, threading.Lock] = {}


def _get_session_lock(key: str) -> threading.Lock:
    with _SESSION_LOCKS_GUARD:
        lk = _SESSION_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _SESSION_LOCKS[key] = lk
        return lk


def normalize_session_id(raw: object) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    cleaned = re.sub(r"[^\w-]+", "_", txt)
    if len(cleaned) <= 32 and cleaned == txt:
        return cleaned
    h = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:6]
    prefix = cleaned[:25].rstrip("_") or "sess"
    return f"{prefix}_{h}"


def save_json_atomic(path: Path, data: Any, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass


def load_config(path: Path = CONFIG_PATH) -> Dict[str, Any]:
    if not path.exists():
        return {"version": "2.1", "global_budget": {}, "agents": {}, "guards": {}, "paths": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": "2.1", "global_budget": {}, "agents": {}, "guards": {}, "paths": {}}


def save_config(cfg: Dict[str, Any], path: Path = CONFIG_PATH) -> None:
    save_json_atomic(path, cfg)


def load_secrets(path: Path = SECRETS_PATH) -> Dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if v is not None}
    except Exception:
        pass
    return {}


def save_secrets(secrets: Dict[str, str], path: Path = SECRETS_PATH) -> None:
    save_json_atomic(path, secrets, mode=0o600)


def mask_secret(key: str) -> str:
    k = str(key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "*" * len(k)
    return f"{k[:4]}...{k[-4:]}"


def build_base_url(acfg: Dict[str, Any]) -> str:
    raw = str(acfg.get("base_url") or "").strip().rstrip("/")
    if raw:
        return raw
    scheme = str(acfg.get("scheme") or "https").strip()
    host = str(acfg.get("api_host") or "").strip().strip("/")
    path = str(acfg.get("api_path") or "/v1").strip()
    if not host:
        return ""
    if path and not path.startswith("/"):
        path = "/" + path
    return f"{scheme}://{host}{path}".rstrip("/")


def resolve_api_key(agent_id: str, agent_cfg: Dict[str, Any], secrets_path: Path = SECRETS_PATH) -> str:
    secrets = load_secrets(secrets_path)
    if secrets.get(agent_id, "").strip():
        return secrets[agent_id].strip()
    env_name = str(agent_cfg.get("api_key_env") or "").strip()
    if env_name and secrets.get(env_name, "").strip():
        return secrets[env_name].strip()
    if env_name and os.environ.get(env_name, "").strip():
        return os.environ[env_name].strip()
    if str(agent_cfg.get("provider") or "") == "ollama":
        return "ollama"
    return ""


def set_agent_secret(agent_id: str, api_key: str, secrets_path: Path = SECRETS_PATH) -> None:
    secrets = load_secrets(secrets_path)
    clean = str(api_key or "").strip()
    if clean:
        secrets[agent_id] = clean
    else:
        secrets.pop(agent_id, None)
    save_secrets(secrets, secrets_path)


def sanitize_secrets_in_text(text: str, secrets_path: Path = SECRETS_PATH) -> str:
    out = str(text or "")
    for val in load_secrets(secrets_path).values():
        v = val.strip()
        if len(v) >= 8 and v in out:
            out = out.replace(v, mask_secret(v))
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS api_usage (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    day                TEXT NOT NULL,
    month              TEXT NOT NULL,
    agent_id           TEXT NOT NULL,
    model              TEXT NOT NULL,
    stage              TEXT DEFAULT '',
    round              INTEGER DEFAULT 1,
    prompt_tokens      INTEGER DEFAULT 0,
    completion_tokens  INTEGER DEFAULT 0,
    total_tokens       INTEGER DEFAULT 0,
    est_cost_cny       REAL DEFAULT 0.0,
    actual_cost_cny    REAL DEFAULT 0.0,
    is_estimated       INTEGER DEFAULT 0,
    status             TEXT DEFAULT 'ok',
    latency_ms         INTEGER DEFAULT 0,
    note               TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON api_usage(day, agent_id);
CREATE INDEX IF NOT EXISTS idx_usage_month ON api_usage(month, agent_id);
CREATE INDEX IF NOT EXISTS idx_usage_stage ON api_usage(stage);

CREATE TABLE IF NOT EXISTS budget_alerts (
    alert_key   TEXT PRIMARY KEY,
    sent_at     TEXT NOT NULL,
    detail      TEXT DEFAULT ''
);
"""


def resolve_root_path(raw: Optional[str], default_path: Path) -> Path:
    if not raw or not str(raw).strip():
        return default_path
    p = Path(str(raw).strip()).expanduser()
    return p.resolve() if p.is_absolute() else (ROOT_DIR / p).resolve()


def get_db_path(cfg: Optional[Dict[str, Any]] = None) -> Path:
    raw = ((cfg or {}).get("paths") or {}).get("usage_db")
    return resolve_root_path(raw, DEFAULT_DB_PATH)


def connect_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def estimate_tokens(text: str, safety_factor: float = 1.15) -> int:
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", text))
    other = max(0, len(text) - cjk)
    raw = (cjk / 1.6) + (other / 4.0)
    return max(1, int(raw * safety_factor))


def validate_nonnegative_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是非负有限数字")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是非负有限数字")
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} 必须是非负有限数字")
    return number


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} 必须是正整数")
    return value


def _nonnegative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} 必须是非负整数")
    return value


def validate_base_url(raw: Any) -> str:
    base_url = str(raw or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("缺少接口地址")
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
    except ValueError as e:
        raise ValueError(f"接口地址无效：{e}")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("接口地址必须是有效的 HTTP/HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("接口地址不能包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ValueError("接口地址不能包含查询参数或片段")
    if port is not None and not 0 < port < 65536:
        raise ValueError("接口地址端口无效")
    return base_url


def compute_cost_cny(
    prompt_tokens: int,
    completion_tokens: int,
    price_in_per_1m: float,
    price_out_per_1m: float,
) -> float:
    prompt_tokens = validate_nonnegative_float(prompt_tokens, "prompt_tokens")
    completion_tokens = validate_nonnegative_float(completion_tokens, "completion_tokens")
    price_in_per_1m = validate_nonnegative_float(price_in_per_1m, "price_in_per_1m_cny")
    price_out_per_1m = validate_nonnegative_float(price_out_per_1m, "price_out_per_1m_cny")
    return (prompt_tokens / 1_000_000.0) * price_in_per_1m + (
        completion_tokens / 1_000_000.0
    ) * price_out_per_1m


def estimate_request_cost(
    agent_cfg: Dict[str, Any],
    prompt_text: str,
    system_prompt: str = "",
    max_tokens_override: Optional[int] = None,
    rounds: int = 1,
    history_text: str = "",
) -> Dict[str, Any]:
    raw_max_out = max_tokens_override if max_tokens_override is not None else agent_cfg.get("max_tokens", 32768)
    max_out = _positive_int(raw_max_out, "max_tokens")
    rounds = _positive_int(rounds, "rounds")
    p_in = validate_nonnegative_float(agent_cfg.get("price_in_per_1m_cny") or 0.0, "price_in_per_1m_cny")
    p_out = validate_nonnegative_float(agent_cfg.get("price_out_per_1m_cny") or 0.0, "price_out_per_1m_cny")
    in_toks = estimate_tokens(system_prompt) + estimate_tokens(prompt_text) + estimate_tokens(history_text) + 32
    single_worst_cny = compute_cost_cny(in_toks, max_out, p_in, p_out)
    single_typical_cny = compute_cost_cny(in_toks, int(max_out * 0.45), p_in, p_out)
    return {
        "est_prompt_tokens": in_toks,
        "est_max_completion_tokens": max_out,
        "price_in_per_1m_cny": p_in,
        "price_out_per_1m_cny": p_out,
        "single_typical_cny": round(single_typical_cny, 6),
        "single_worst_cny": round(single_worst_cny, 6),
        "rounds": rounds,
        "total_typical_cny": round(single_typical_cny * rounds, 6),
        "total_worst_cny": round(single_worst_cny * rounds, 6),
    }


def get_usage_summary(db_path: Path = DEFAULT_DB_PATH) -> Dict[str, Any]:
    now = now_bjt()
    day = now.strftime("%Y-%m-%d")
    mon = now.strftime("%Y-%m")
    days_7 = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]
    weekdays_cn = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    with connect_db(db_path) as conn:
        g_day = conn.execute(
            "SELECT COALESCE(SUM(actual_cost_cny),0) cost, COALESCE(SUM(total_tokens),0) toks, COUNT(*) cnt "
            "FROM api_usage WHERE day=? AND status='ok'",
            (day,),
        ).fetchone()
        g_mon = conn.execute(
            "SELECT COALESCE(SUM(actual_cost_cny),0) cost, COALESCE(SUM(total_tokens),0) toks, COUNT(*) cnt "
            "FROM api_usage WHERE month=? AND status='ok'",
            (mon,),
        ).fetchone()
        g_tot = conn.execute(
            "SELECT COALESCE(SUM(actual_cost_cny),0) cost, COALESCE(SUM(total_tokens),0) toks, COUNT(*) cnt "
            "FROM api_usage WHERE status='ok'"
        ).fetchone()
        by_day = conn.execute(
            "SELECT agent_id, COALESCE(SUM(actual_cost_cny),0) cost, COALESCE(SUM(prompt_tokens),0) pt, "
            "COALESCE(SUM(completion_tokens),0) ct, COUNT(*) cnt "
            "FROM api_usage WHERE day=? AND status='ok' GROUP BY agent_id",
            (day,),
        ).fetchall()
        by_mon = conn.execute(
            "SELECT agent_id, COALESCE(SUM(actual_cost_cny),0) cost, COUNT(*) cnt "
            "FROM api_usage WHERE month=? AND status='ok' GROUP BY agent_id",
            (mon,),
        ).fetchall()
        by_tot = conn.execute(
            "SELECT agent_id, COALESCE(SUM(actual_cost_cny),0) cost, COUNT(*) cnt "
            "FROM api_usage WHERE status='ok' GROUP BY agent_id"
        ).fetchall()
        by_eff = conn.execute(
            "SELECT agent_id, COUNT(*) total_cnt, "
            "SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) ok_cnt, "
            "COALESCE(AVG(CASE WHEN status='ok' THEN actual_cost_cny END), 0) avg_cost, "
            "COALESCE(AVG(CASE WHEN status='ok' THEN latency_ms END), 0) avg_ms "
            "FROM api_usage GROUP BY agent_id"
        ).fetchall()
        daily_7_rows = conn.execute(
            "SELECT day, COALESCE(SUM(actual_cost_cny),0) cost, COUNT(*) cnt "
            "FROM api_usage WHERE day >= ? AND status='ok' GROUP BY day",
            (days_7[0],),
        ).fetchall()
        recent = conn.execute("SELECT * FROM api_usage ORDER BY id DESC LIMIT 40").fetchall()

    d7_map = {r["day"]: (float(r["cost"]), int(r["cnt"])) for r in daily_7_rows}
    last_7_days: List[Dict[str, Any]] = []
    for d in days_7:
        dt = datetime.strptime(d, "%Y-%m-%d")
        cost, cnt = d7_map.get(d, (0.0, 0))
        last_7_days.append({
            "day": d,
            "label": "今天" if d == day else weekdays_cn[dt.weekday()],
            "cost_cny": round(cost, 4),
            "calls": cnt,
        })

    agents_map: Dict[str, Dict[str, Any]] = {}
    def _ensure(aid: str) -> Dict[str, Any]:
        return agents_map.setdefault(aid, {
            "daily_cost_cny": 0.0, "daily_calls": 0, "daily_prompt_tokens": 0, "daily_completion_tokens": 0,
            "monthly_cost_cny": 0.0, "monthly_calls": 0,
            "total_cost_cny": 0.0, "total_calls": 0,
            "avg_cost_cny": 0.0, "avg_latency_ms": 0, "success_rate_pct": 100.0,
        })

    for r in by_day:
        _ensure(r["agent_id"]).update({
            "daily_cost_cny": round(float(r["cost"]), 6),
            "daily_calls": int(r["cnt"]),
            "daily_prompt_tokens": int(r["pt"]),
            "daily_completion_tokens": int(r["ct"]),
        })
    for r in by_mon:
        _ensure(r["agent_id"]).update({
            "monthly_cost_cny": round(float(r["cost"]), 6),
            "monthly_calls": int(r["cnt"]),
        })
    for r in by_tot:
        _ensure(r["agent_id"]).update({
            "total_cost_cny": round(float(r["cost"]), 6),
            "total_calls": int(r["cnt"]),
        })
    for r in by_eff:
        tot = max(1, int(r["total_cnt"]))
        okc = int(r["ok_cnt"] or 0)
        _ensure(r["agent_id"]).update({
            "avg_cost_cny": round(float(r["avg_cost"]), 5),
            "avg_latency_ms": int(float(r["avg_ms"])),
            "success_rate_pct": round((okc / tot) * 100.0, 1),
        })

    return {
        "day": day,
        "month": mon,
        "global_daily_cost_cny": round(float(g_day["cost"]), 6),
        "global_daily_tokens": int(g_day["toks"]),
        "global_daily_calls": int(g_day["cnt"]),
        "global_monthly_cost_cny": round(float(g_mon["cost"]), 6),
        "global_monthly_tokens": int(g_mon["toks"]),
        "global_monthly_calls": int(g_mon["cnt"]),
        "global_total_cost_cny": round(float(g_tot["cost"]), 6),
        "global_total_tokens": int(g_tot["toks"]),
        "global_total_calls": int(g_tot["cnt"]),
        "last_7_days": last_7_days,
        "by_agent": agents_map,
        "recent": [dict(r) for r in recent],
    }


def get_stage_spent_cny(stage: str, db_path: Path = DEFAULT_DB_PATH) -> float:
    if not stage:
        return 0.0
    with connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(actual_cost_cny), 0) s FROM api_usage WHERE stage=? AND status='ok'",
            (stage,),
        ).fetchone()
        return float(row["s"]) if row else 0.0


# ---------------------------------------------------------------------------
# 免费额度账本（token 口径）
#
# 钱口径（actual_cost_cny）无法反映"免费额度还剩多少"：免费额度内成本是 0，
# 额度一旦用尽就会静默滑入按量付费。所以这里另建一套 token 口径的账：
#   remaining = 校准时刻控制台余量 − (本机账本累计 − 校准时刻本机累计) × (1+安全垫)
# 本机账本只统计本机调用，别的机器/别的工具也在消耗同一个免费包，
# 所以差额用 quota_safety_pct 保守放大，宁可提前切换，也不要悄悄扣钱。
# ---------------------------------------------------------------------------

QUOTA_DEFAULT_SAFETY_PCT = 20.0
QUOTA_DEFAULT_RESERVE_TOKENS = 4000


def _quota_valid_until(acfg: Dict[str, Any]) -> Optional[str]:
    raw = str(acfg.get("quota_valid_until") or "").strip()
    if not raw:
        return None
    return raw[:10]


def get_quota_status(
    cfg: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """按节点返回免费额度余量（token 口径）。没有配免费额度的节点不出现在结果里。"""
    db_path = db_path or get_db_path(cfg)
    agents = cfg.get("agents") or {}
    today = today_str()
    out: Dict[str, Any] = {}
    for aid, acfg in agents.items():
        if not isinstance(acfg, dict):
            continue
        try:
            total = int(float(acfg.get("quota_free_tokens_total") or 0))
        except (TypeError, ValueError):
            total = 0
        if total <= 0:
            continue
        anchor_rem = float(acfg.get("quota_free_tokens_remaining") or 0.0)
        anchor_used = int(float(acfg.get("quota_used_tokens_at_sync") or 0))
        safety = float(acfg.get("quota_safety_pct", QUOTA_DEFAULT_SAFETY_PCT) or 0.0)
        reserve = int(float(acfg.get("quota_reserve_tokens", QUOTA_DEFAULT_RESERVE_TOKENS) or 0))

        with connect_db(db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(total_tokens),0) t, COUNT(*) c FROM api_usage "
                "WHERE agent_id=? AND status='ok'",
                (aid,),
            ).fetchone()
            avg_row = conn.execute(
                "SELECT COALESCE(AVG(total_tokens),0) a FROM ("
                "  SELECT total_tokens FROM api_usage WHERE agent_id=? AND status='ok' "
                "  ORDER BY id DESC LIMIT 20)",
                (aid,),
            ).fetchone()
        local_now = int(row["t"] or 0)
        calls = int(row["c"] or 0)
        delta = max(0, local_now - anchor_used)
        consumed = delta * (1.0 + max(0.0, safety) / 100.0)
        remaining = anchor_rem - consumed
        valid_until = _quota_valid_until(acfg)
        expired = bool(valid_until and valid_until < today)
        avg_tokens = float(avg_row["a"] or 0.0)

        if expired:
            state = "已过期"
            usable = 0.0
        elif remaining <= reserve:
            state = "额度耗尽"
            usable = 0.0
        elif remaining <= total * 0.1:
            state = "额度告急"
            usable = remaining
        else:
            state = "正常"
            usable = remaining

        out[aid] = {
            "agent_id": aid,
            "display_name": str(acfg.get("display_name") or aid),
            "model": str(acfg.get("model") or ""),
            "quota_total_tokens": total,
            "quota_anchor_remaining": round(anchor_rem, 1),
            "local_used_since_sync": delta,
            "conservative_consumed": round(consumed, 1),
            "remaining_tokens": int(max(0.0, remaining)),
            "usable_tokens": int(max(0.0, usable)),
            "used_pct": round((1.0 - max(0.0, remaining) / total) * 100.0, 1),
            "valid_until": valid_until or "",
            "expired": expired,
            "state": state,
            "avg_tokens_per_call": int(avg_tokens),
            "calls_left": int(max(0.0, remaining) // avg_tokens) if avg_tokens > 0 else None,
            "local_calls": calls,
            "safety_pct": safety,
            "reserve_tokens": reserve,
            "hard_stop": bool(acfg.get("quota_hard_stop", True)),
        }
    return out


def check_quota_before_call(
    agent_id: str,
    est_tokens: int,
    cfg: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    """调用前的免费额度闸门：额度不够就拦，交给 fallback 链换下一个节点。"""
    try:
        est_tokens = int(max(0, int(est_tokens)))
    except (TypeError, ValueError):
        est_tokens = 0
    status = get_quota_status(cfg, db_path).get(agent_id)
    if not status:
        return True, "无免费额度配置（不适用额度闸门）", {}
    if status["expired"]:
        return False, f"{status['display_name']} 免费额度已于 {status['valid_until']} 过期", status
    need = max(status["reserve_tokens"], est_tokens)
    if status["remaining_tokens"] < need:
        return (
            False,
            f"{status['display_name']} 免费额度不足（余 {status['remaining_tokens']:,} tokens，"
            f"本次需 ≥{need:,}）",
            status,
        )
    if not status["hard_stop"]:
        return True, f"{status['display_name']} 额度告警但未设硬闸（余 {status['remaining_tokens']:,}）", status
    return True, f"OK（余 {status['remaining_tokens']:,} tokens）", status


def record_usage(
    *,
    agent_id: str,
    model: str,
    stage: str = "",
    round_num: int = 1,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    est_cost_cny: float = 0.0,
    actual_cost_cny: float = 0.0,
    is_estimated: bool = False,
    status: str = "ok",
    latency_ms: int = 0,
    note: str = "",
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    est_cost_cny = validate_nonnegative_float(est_cost_cny, "est_cost_cny")
    actual_cost_cny = validate_nonnegative_float(actual_cost_cny, "actual_cost_cny")
    prompt_tokens = _nonnegative_int(prompt_tokens, "prompt_tokens")
    completion_tokens = _nonnegative_int(completion_tokens, "completion_tokens")
    round_num = _nonnegative_int(round_num, "round_num")
    latency_ms = _nonnegative_int(latency_ms, "latency_ms")
    now = now_bjt()
    ts = now.isoformat(timespec="seconds")
    day = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    with connect_db(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO api_usage(created_at,day,month,agent_id,model,stage,round,"
            "prompt_tokens,completion_tokens,total_tokens,est_cost_cny,actual_cost_cny,"
            "is_estimated,status,latency_ms,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts, day, month, agent_id, model, stage, int(round_num),
                int(prompt_tokens), int(completion_tokens), int(prompt_tokens + completion_tokens),
                float(est_cost_cny), float(actual_cost_cny), int(is_estimated),
                status, int(latency_ms), note[:300],
            ),
        )
        return int(cur.lastrowid)


def _send_budget_notification(cfg: Dict[str, Any], title: str, body: str, severity: str = "warn", dedup_key: str = "") -> None:
    port = int(((cfg.get("global_budget") or {}).get("notify_hub_port")) or 8721)
    hub_url = f"{'http'}://127.0.0.1:{port}/push"
    payload = {
        "source": "ai-comms-budget",
        "title": title,
        "body": body,
        "severity": severity,
        "dedup_key": dedup_key or f"budget::{today_str()}::{title}",
    }
    sent_hub = False
    try:
        req = urllib.request.Request(
            hub_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4) as resp:
            sent_hub = resp.status == 200
    except Exception as e:
        sent_hub = False
        _log.debug("notify-hub 预算推送失败: %s", e, exc_info=True)

    if not sent_hub:
        safe_t = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_b = body.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:180]
        try:
            subprocess.run(["osascript", "-e", f'display notification "{safe_b}" with title "{safe_t}"'], check=False, timeout=4)
        except Exception as e:
            _log.debug("macOS 原生通知失败: %s", e, exc_info=True)


def _emit_alert_once(db_path: Path, cfg: Dict[str, Any], alert_key: str, title: str, body: str, severity: str) -> bool:
    with connect_db(db_path) as conn:
        exists = conn.execute("SELECT 1 FROM budget_alerts WHERE alert_key=?", (alert_key,)).fetchone()
        if exists:
            return False
        conn.execute(
            "INSERT OR REPLACE INTO budget_alerts(alert_key, sent_at, detail) VALUES(?,?,?)",
            (alert_key, now_iso(), f"{title} | {body}"[:300]),
        )
    _send_budget_notification(cfg, title, body, severity=severity, dedup_key=alert_key)
    return True


def _inflight_totals(agent_id: str, stage: str = "") -> Tuple[float, float, float]:
    now_ts = time.time()
    stale = [k for k, (_, _, _, ts) in _INFLIGHT_RESERVATIONS.items() if now_ts - ts > 600.0]
    for k in stale:
        _INFLIGHT_RESERVATIONS.pop(k, None)
    g_inflight = 0.0
    a_inflight = 0.0
    s_inflight = 0.0
    for aid, stg, amt, _ in _INFLIGHT_RESERVATIONS.values():
        g_inflight += amt
        if aid == agent_id:
            a_inflight += amt
        if stage and stg == stage:
            s_inflight += amt
    return g_inflight, a_inflight, s_inflight


def _check_budget_unlocked(
    agent_id: str,
    est_worst_cny: float,
    cfg: Dict[str, Any],
    db_path: Path = DEFAULT_DB_PATH,
    emit_alerts: bool = True,
    stage: str = "",
    stage_limit_cny: Optional[float] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    if isinstance(est_worst_cny, bool):
        raise ValueError("est_worst_cny 必须是非负有限数字")
    try:
        est_worst_cny = float(est_worst_cny)
    except (TypeError, ValueError):
        raise ValueError("est_worst_cny 必须是非负有限数字")
    if not math.isfinite(est_worst_cny):
        raise ValueError("est_worst_cny 必须是非负有限数字")
    summary = get_usage_summary(db_path)
    g_inf, a_inf, s_inf = _inflight_totals(agent_id, stage)
    gb = cfg.get("global_budget") or {}
    acfg = (cfg.get("agents") or {}).get(agent_id) or {}
    disp = str(acfg.get("display_name") or agent_id)
    a_use = summary["by_agent"].get(agent_id) or {"daily_cost_cny": 0.0, "monthly_cost_cny": 0.0, "total_cost_cny": 0.0}
    default_model_lim = validate_nonnegative_float(gb.get("default_model_limit_cny") or 50.0, "default_model_limit_cny")
    custom_model_lim = validate_nonnegative_float(acfg.get("usage_limit_cny") or 0.0, "usage_limit_cny")
    eff_model_lim = custom_model_lim if custom_model_lim > 0 else default_model_lim
    gb_warn = validate_nonnegative_float(gb.get("warn_pct") or 80, "warn_pct")
    agent_warn = validate_nonnegative_float(acfg.get("warn_pct") or 80, "warn_pct")

    checks = [
        ("global_daily", "全局日额度", summary["global_daily_cost_cny"] + g_inf, validate_nonnegative_float(gb.get("daily_limit_cny") or 0, "daily_limit_cny"), gb_warn, bool(gb.get("hard_stop_on_limit", True)), today_str()),
        ("global_monthly", "全局月额度", summary["global_monthly_cost_cny"] + g_inf, validate_nonnegative_float(gb.get("monthly_limit_cny") or 0, "monthly_limit_cny"), gb_warn, bool(gb.get("hard_stop_on_limit", True)), month_str()),
        (f"{agent_id}_model", f"{disp} 额度", float(a_use.get("total_cost_cny") or 0.0) + a_inf, eff_model_lim, agent_warn, bool(acfg.get("hard_stop", True)), "all"),
        (f"{agent_id}_daily", f"{disp} 日额度", float(a_use["daily_cost_cny"]) + a_inf, validate_nonnegative_float(acfg.get("daily_limit_cny") or 0, "daily_limit_cny"), agent_warn, bool(acfg.get("hard_stop", True)), today_str()),
        (f"{agent_id}_monthly", f"{disp} 月额度", float(a_use["monthly_cost_cny"]) + a_inf, validate_nonnegative_float(acfg.get("monthly_limit_cny") or 0, "monthly_limit_cny"), agent_warn, bool(acfg.get("hard_stop", True)), month_str()),
    ]

    # 单任务预算帽
    raw_stage_lim = stage_limit_cny if stage_limit_cny is not None else (gb.get("default_stage_limit_cny") or 0.0)
    eff_stage_lim = validate_nonnegative_float(raw_stage_lim, "stage_limit_cny")
    if stage and eff_stage_lim > 0:
        stage_spent = get_stage_spent_cny(stage, db_path) + s_inf
        checks.append((f"stage_{stage[:24]}", f"单任务预算({stage[:16]})", stage_spent, eff_stage_lim, gb_warn, bool(gb.get("hard_stop_on_limit", True)), today_str()))

    if est_worst_cny < 0:
        for key_prefix, label, spent, limit, warn_pct, hard_stop, period in checks:
            if limit > 0 and spent >= limit and hard_stop:
                msg = f"{label}已触顶（已用 ¥{spent:.2f} / 上限 ¥{limit:.2f}）"
                return False, msg, {"spent": spent, "limit": limit, "est_worst_cny": est_worst_cny, "label": label}
        raise ValueError("est_worst_cny 必须是非负有限数字")

    warnings: List[str] = []
    for key_prefix, label, spent, limit, warn_pct, hard_stop, period in checks:
        if limit <= 0:
            continue
        projected = spent + est_worst_cny
        pct_now = (spent / limit) * 100.0
        pct_proj = (projected / limit) * 100.0
        if spent >= limit or projected >= limit:
            msg = f"{label}已触顶（已用 ¥{spent:.2f} + 本次预估 ¥{est_worst_cny:.2f} / 上限 ¥{limit:.2f}）"
            if emit_alerts:
                _emit_alert_once(db_path, cfg, f"cap::{key_prefix}::{period}", f"API 额度触顶：{label}", msg, "urgent")
            if hard_stop:
                return False, msg, {"spent": spent, "limit": limit, "est_worst_cny": est_worst_cny, "label": label}
            warnings.append(msg)
        elif pct_now >= warn_pct or pct_proj >= warn_pct:
            msg = f"{label}已达预警线（已用 ¥{spent:.2f} / ¥{limit:.2f}，{max(pct_now, pct_proj):.0f}%）"
            if emit_alerts:
                _emit_alert_once(db_path, cfg, f"warn::{key_prefix}::{period}", f"API 额度预警：{label}", msg, "warn")
            warnings.append(msg)

    return True, ("; ".join(warnings) if warnings else "OK"), {"warnings": warnings}


def check_budget_before_call(
    agent_id: str,
    est_worst_cny: float,
    cfg: Dict[str, Any],
    db_path: Path = DEFAULT_DB_PATH,
    emit_alerts: bool = True,
    stage: str = "",
    stage_limit_cny: Optional[float] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    with _BUDGET_LOCK:
        return _check_budget_unlocked(
            agent_id, est_worst_cny, cfg, db_path=db_path,
            emit_alerts=emit_alerts, stage=stage, stage_limit_cny=stage_limit_cny,
        )


def reserve_budget_for_call(
    agent_id: str,
    est_worst_cny: float,
    cfg: Dict[str, Any],
    db_path: Path = DEFAULT_DB_PATH,
    emit_alerts: bool = True,
    stage: str = "",
    stage_limit_cny: Optional[float] = None,
) -> Tuple[bool, str, Dict[str, Any], str]:
    with _BUDGET_LOCK:
        ok, msg, info = _check_budget_unlocked(
            agent_id, est_worst_cny, cfg, db_path=db_path,
            emit_alerts=emit_alerts, stage=stage, stage_limit_cny=stage_limit_cny,
        )
        if not ok:
            return False, msg, info, ""
        res_id = uuid.uuid4().hex
        _INFLIGHT_RESERVATIONS[res_id] = (agent_id, stage, max(0.0, float(est_worst_cny)), time.time())
        return True, msg, info, res_id


def release_budget_reservation(res_id: str) -> None:
    if not res_id:
        return
    with _BUDGET_LOCK:
        _INFLIGHT_RESERVATIONS.pop(res_id, None)


def test_inline_connection(base_url: str, model: str, api_key: str, price_in: float = 0.0, price_out: float = 0.0, agent_id: str = "inline_test", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    try:
        base_url = validate_base_url(base_url)
        price_in = validate_nonnegative_float(price_in, "price_in_per_1m_cny")
        price_out = validate_nonnegative_float(price_out, "price_out_per_1m_cny")
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    model = str(model or "").strip()
    api_key = str(api_key or "").strip()
    if not model:
        return {"ok": False, "error": "缺少模型名"}
    if not api_key:
        return {"ok": False, "error": "请先填写 API Key"}

    prompt_text = "Reply OK"
    est_cfg = {
        "max_tokens": 8,
        "price_in_per_1m_cny": price_in,
        "price_out_per_1m_cny": price_out,
    }
    try:
        est = estimate_request_cost(est_cfg, prompt_text)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    res_id = ""
    if cfg is not None:
        try:
            allowed, reason, _, res_id = reserve_budget_for_call(
                agent_id, est["single_worst_cny"], cfg, db_path=get_db_path(cfg),
                emit_alerts=False, stage="connectivity_test",
            )
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not allowed:
            return {"ok": False, "blocked": True, "budget_exceeded": True, "error": reason}

    def _safe_error(text: str) -> str:
        return text.replace(api_key, mask_secret(api_key)) if api_key else text

    try:
        t0 = time.time()
        payload = {"model": model, "messages": [{"role": "user", "content": prompt_text}], "max_tokens": 8}
        try:
            req = urllib.request.Request(
                f"{base_url}/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "ai-comms/2.1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if not isinstance(raw, dict):
                raise ValueError("上游响应不是有效 JSON 对象")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="ignore")[:220]
            except Exception:
                pass
            return {"ok": False, "error": _safe_error(f"HTTP {e.code}: {body}")}
        except Exception as e:
            return {"ok": False, "error": _safe_error(str(e)[:220])}

        ms = int((time.time() - t0) * 1000)
        try:
            choices = raw.get("choices") or [{}]
            text = str(((choices[0].get("message") or {}).get("content") or "")).strip()
            usage = raw.get("usage") or {}
            if not isinstance(usage, dict):
                raise ValueError("上游响应 usage 无效")
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            if pt < 0 or ct < 0:
                raise ValueError("上游 usage 不能为负数")
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as e:
            return {"ok": False, "error": _safe_error(f"上游响应无效：{e}")}
        prompt_missing = pt == 0
        completion_missing = ct == 0
        if prompt_missing:
            pt = est["est_prompt_tokens"]
        if completion_missing:
            ct = estimate_tokens(text)
        cost = compute_cost_cny(pt, ct, price_in, price_out)
        if cfg is not None:
            try:
                record_usage(
                    agent_id=agent_id, model=model, stage="connectivity_test", round_num=1,
                    prompt_tokens=pt, completion_tokens=ct, est_cost_cny=est["single_worst_cny"], actual_cost_cny=cost,
                    is_estimated=prompt_missing or completion_missing, status="ok", latency_ms=ms, note="连通性测试",
                    db_path=get_db_path(cfg),
                )
            except Exception as e:
                return {"ok": False, "upstream_ok": True, "accounting_error": _safe_error(str(e)[:220])}
        return {"ok": True, "latency_ms": ms, "reply": text[:80], "prompt_tokens": pt, "completion_tokens": ct, "cost_cny": round(cost, 6)}
    finally:
        release_budget_reservation(res_id)


def test_api_connection(agent_id: str, cfg: Optional[Dict[str, Any]] = None, secrets_path: Path = SECRETS_PATH) -> Dict[str, Any]:
    cfg = cfg or load_config()
    acfg = (cfg.get("agents") or {}).get(agent_id)
    if not isinstance(acfg, dict) or acfg.get("transport") != "openai_api":
        return {"ok": False, "error": f"{agent_id} 不是纯 API 通道"}
    return test_inline_connection(
        base_url=build_base_url(acfg),
        model=str(acfg.get("model") or ""),
        api_key=resolve_api_key(agent_id, acfg, secrets_path),
        price_in=float(acfg.get("price_in_per_1m_cny") or 0.0),
        price_out=float(acfg.get("price_out_per_1m_cny") or 0.0),
        agent_id=agent_id,
        cfg=cfg,
    )


def parse_relay_markers(reply_text: str) -> Tuple[str, str]:
    status = "REVISE"
    summary = ""
    m_st = re.search(r"\[RELAY_STATUS\s*[:：]\s*(PASS|REVISE|ESCALATE|DONE)\s*\]", reply_text, re.I)
    if m_st:
        status = m_st.group(1).upper()
    m_sum = re.search(r"\[RELAY_SUMMARY\s*[:：]\s*(.+?)\]", reply_text)
    if m_sum:
        summary = m_sum.group(1).strip()[:300]
    if not summary:
        first_line = next((ln.strip() for ln in reply_text.splitlines() if ln.strip() and not ln.strip().startswith("[RELAY_")), "")
        summary = first_line[:200] or "纯 API 已完成本轮回复"
    return status, summary


# ==== 思考档位（thinking）统一策略：代理层与 relay 层共用同一套判定 ====
THINKING_FORCE_FAST_CUES = ("快速回答", "#快", "别想太久", "直接说")
THINKING_FORCE_ON_CUES = ("深度思考", "#想", "仔细想", "认真想", "深思")
THINKING_AUTO_COMPLEX_CUES = (
    "深度分析", "推理", "审计", "架构", "报错",
    "Traceback", "traceback", "Exception",
    "bug", "Bug", "重构", "公式推导", "证明",
    "逐行检查", "根因", "排查",
)


def extract_last_user_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    for msg in reversed(messages):
        if isinstance(msg, dict) and str(msg.get("role") or "").lower() == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = []
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        parts.append(str(item.get("text") or ""))
                return "\n".join(parts)
            return str(content or "")
    return ""


def apply_thinking_defaults(fwd: Dict[str, Any], acfg: Dict[str, Any], last_user_text: str = "") -> None:
    """按节点能力与提示词复杂度注入 thinking 档位；不支持切换思考的模型一律不注入。

    节点字段：
      thinking_supported        False 表示完全不注入 thinking/reasoning_effort（如 GLM-5.4 强制开启思考）
      thinking_disable_supported False 表示只能开不能关，mode 被压回 enabled
      default_thinking          "enabled" / "disabled"，缺省时按旧规则仅对 deepseek 官方 flash 关思考
      auto_thinking             True 时命中复杂线索或长代码自动升级为 enabled
    """
    if not isinstance(fwd, dict) or not isinstance(acfg, dict):
        return
    if acfg.get("thinking_supported") is False:
        return
    default_thinking = str(acfg.get("default_thinking") or "").strip().lower()
    provider = str(acfg.get("provider") or "").strip().lower()
    upstream_model = str(fwd.get("model") or "").strip().lower()
    if not default_thinking:
        if provider == "deepseek" and upstream_model in ("deepseek-flash", "deepseek-v4-pro"):
            default_thinking = "disabled"
        else:
            return
    if default_thinking not in ("enabled", "disabled"):
        default_thinking = "disabled"

    existing_thinking = fwd.get("thinking")
    if isinstance(existing_thinking, dict) and existing_thinking.get("type") in ("enabled", "disabled"):
        return
    if fwd.get("reasoning_effort") is not None:
        return

    can_disable = acfg.get("thinking_disable_supported") is not False
    mode = default_thinking
    if not can_disable:
        mode = "enabled"
    else:
        if any(k in last_user_text for k in THINKING_FORCE_FAST_CUES):
            mode = "disabled"
        elif any(k in last_user_text for k in THINKING_FORCE_ON_CUES):
            mode = "enabled"
        elif bool(acfg.get("auto_thinking", False)):
            last_lower = last_user_text.lower()
            is_complex_kw = any(k.lower() in last_lower for k in THINKING_AUTO_COMPLEX_CUES)
            is_long_code = len(last_user_text) > 1200 and any(
                tok in last_user_text for tok in ("```", "def ", "class ", "function ")
            )
            if is_complex_kw or is_long_code:
                mode = "enabled"

    fwd["thinking"] = {"type": mode}
    if mode == "enabled":
        fwd.setdefault("reasoning_effort", "high")



def call_openai_api_for_relay(
    *,
    agent_id: str,
    user_prompt: str,
    stage: str,
    round_num: int,
    cfg: Dict[str, Any],
    secrets_path: Path = SECRETS_PATH,
    db_path: Optional[Path] = None,
    dry_run: bool = False,
    stage_limit_cny: Optional[float] = None,
    session_id: str = "",
    _allow_fallback: bool = True,
) -> Dict[str, Any]:
    db_path = db_path or get_db_path(cfg)
    agents = cfg.get("agents") or {}
    acfg = agents.get(agent_id) or {}
    fallback_id = str(acfg.get("fallback_agent_id") or "").strip()

    def _try_fallback(reason: str) -> Optional[Dict[str, Any]]:
        if not _allow_fallback or not fallback_id or fallback_id == agent_id or fallback_id not in agents:
            return None
        fb_cfg = agents[fallback_id]
        if not isinstance(fb_cfg, dict) or fb_cfg.get("transport") != "openai_api" or not fb_cfg.get("enabled", False):
            return None
        fb_res = call_openai_api_for_relay(
            agent_id=fallback_id, user_prompt=user_prompt, stage=stage, round_num=round_num,
            cfg=cfg, secrets_path=secrets_path, db_path=db_path, dry_run=dry_run,
            stage_limit_cny=stage_limit_cny, session_id=session_id, _allow_fallback=False,
        )
        if fb_res.get("ok"):
            fb_res["fallback_from"] = agent_id
            fb_res["fallback_reason"] = reason
            fb_res["used_agent_id"] = fallback_id
        return fb_res

    if not isinstance(acfg, dict) or not acfg.get("enabled", False):
        return {"ok": False, "blocked": True, "error": f"纯 API 通道 {agent_id} 当前未启用"}
    if not isinstance(user_prompt, str):
        return {"ok": False, "error": "user_prompt 必须是字符串"}

    sys_prompt = str(acfg.get("system_prompt") or "").strip() or DEFAULT_RELAY_PROTOCOL_PROMPT
    try:
        base_url = validate_base_url(build_base_url(acfg))
        model = str(acfg.get("model") or "").strip()
        if not model:
            raise ValueError("缺少 model")
        timeout_sec = _positive_int(acfg.get("timeout_sec", 120), "timeout_sec")
        max_tokens = _positive_int(acfg.get("max_tokens", 32768), "max_tokens")
        estimate_request_cost(acfg, user_prompt, sys_prompt, max_tokens_override=max_tokens)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    api_key = resolve_api_key(agent_id, acfg, secrets_path)
    if not api_key:
        return {"ok": False, "error": f"{agent_id} 未配置 API Key，请在 AIComms 桌面端或 .secrets.json 中填写"}

    sessions_dir = resolve_root_path(((cfg.get("paths") or {}).get("sessions_dir")), ROOT_DIR / "sessions")
    safe_stage = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", stage)[:60] or "default"
    safe_sess = normalize_session_id(session_id)
    safe_agent = re.sub(r"[^\w-]+", "_", str(agent_id))
    sess_name = f"{safe_stage}__{safe_sess}__{safe_agent}.json" if safe_sess else f"{safe_stage}_{safe_agent}.json"
    sess_file = sessions_dir / sess_name

    sess_lock = _get_session_lock(str(sess_file))
    with sess_lock:
        history: List[Dict[str, str]] = []
        if sess_file.exists():
            try:
                loaded = json.loads(sess_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    history = [m for m in loaded if isinstance(m, dict) and "role" in m and "content" in m][-8:]
            except Exception:
                history = []

        history_text = "\n".join(str(m.get("content") or "") for m in history)
        est = estimate_request_cost(acfg, user_prompt, sys_prompt, max_tokens_override=max_tokens, history_text=history_text)
        messages: List[Dict[str, str]] = []
        if sys_prompt:
            messages.append({"role": "system", "content": sys_prompt})
        messages.extend(history)
        messages.append({"role": "user", "content": user_prompt})
        req_body: Dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
        try:
            apply_thinking_defaults(req_body, acfg, user_prompt or "")
        except Exception:
            pass
        if "qwen" in model.lower():
            req_body["enable_thinking"] = False
        try:
            req = urllib.request.Request(
                f"{base_url}/chat/completions",
                data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "ai-comms/2.1",
                },
                method="POST",
            )
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": f"请求参数无效：{e}"}

        # 免费额度闸门（token 口径）：额度耗尽/过期即硬拦，交给 fallback 链换节点，
        # 避免额度用完后静默滑入按量付费。
        if not dry_run:
            try:
                q_ok, q_msg, q_info = check_quota_before_call(
                    agent_id,
                    int(est.get("est_prompt_tokens") or 0) + int(est.get("est_max_completion_tokens") or 0),
                    cfg,
                    db_path=db_path,
                )
            except Exception as e:  # 账本异常不应阻断主链路
                q_ok, q_msg, q_info = True, f"额度账本校验异常（放行）：{e}", {}
            if not q_ok:
                fb = _try_fallback(f"免费额度不足：{q_msg}")
                if fb and fb.get("ok"):
                    return fb
                return {
                    "ok": False, "blocked": True, "quota_exceeded": True,
                    "error": q_msg, "estimate": est, "quota": q_info,
                }

        try:
            allowed, reason, binfo, res_id = reserve_budget_for_call(
                agent_id, est["single_worst_cny"], cfg, db_path=db_path,
                emit_alerts=not dry_run, stage=stage, stage_limit_cny=stage_limit_cny,
            )
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not allowed:
            fb = _try_fallback(reason)
            if fb and fb.get("ok"):
                return fb
            return {"ok": False, "blocked": True, "budget_exceeded": True, "error": reason, "estimate": est, "budget": binfo}

        try:
            if dry_run:
                return {"ok": True, "dry_run": True, "used_agent_id": agent_id, "reply": "[DRY-RUN] OK\n[RELAY_STATUS: PASS]\n[RELAY_SUMMARY: dry-run]", "status": "PASS", "summary": "dry-run", "estimate": est}

            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if not isinstance(data, dict):
                    raise ValueError("上游响应不是有效 JSON 对象")
                choices = data.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    raise ValueError("上游响应缺少 choices")
                msg_obj = choices[0].get("message") or {}
                if not isinstance(msg_obj, dict):
                    raise ValueError("上游响应 message 无效")
                reply_text = str(msg_obj.get("content") or msg_obj.get("reasoning_content") or "").strip()
                usage = data.get("usage") or {}
                if not isinstance(usage, dict):
                    raise ValueError("上游响应 usage 无效")
                pt = _nonnegative_int(usage.get("prompt_tokens") or 0, "prompt_tokens")
                ct = _nonnegative_int(usage.get("completion_tokens") or 0, "completion_tokens")
            except Exception as e:
                ms = int((time.time() - t0) * 1000)
                err = sanitize_secrets_in_text(str(e)[:280], secrets_path)
                try:
                    record_usage(
                        agent_id=agent_id, model=model, stage=stage, round_num=round_num,
                        est_cost_cny=est["single_worst_cny"], actual_cost_cny=0.0,
                        status="error", latency_ms=ms, note=err, db_path=db_path,
                    )
                except Exception:
                    _log.exception("记录代理失败用量失败 agent=%s", agent_id)
                fb = _try_fallback(err)
                if fb and fb.get("ok"):
                    return fb
                return {"ok": False, "error": err}

            ms = int((time.time() - t0) * 1000)
            is_est = (pt == 0 and ct == 0)
            if is_est:
                pt = est["est_prompt_tokens"]
                ct = estimate_tokens(reply_text)
            actual_cny = compute_cost_cny(pt, ct, acfg.get("price_in_per_1m_cny") or 0, acfg.get("price_out_per_1m_cny") or 0)
            try:
                record_usage(
                    agent_id=agent_id, model=model, stage=stage, round_num=round_num,
                    prompt_tokens=pt, completion_tokens=ct,
                    est_cost_cny=est["single_worst_cny"], actual_cost_cny=actual_cny,
                    is_estimated=is_est, status="ok", latency_ms=ms, note=f"R{round_num}",
                    db_path=db_path,
                )
            except Exception as e:
                _log.exception("记录代理成功用量失败 agent=%s", agent_id)
                return {"ok": False, "upstream_ok": True, "accounting_error": sanitize_secrets_in_text(str(e)[:280], secrets_path)}

            try:
                check_budget_before_call(agent_id, 0.0, cfg, db_path=db_path, emit_alerts=True, stage=stage, stage_limit_cny=stage_limit_cny)
            except Exception:
                _log.exception("代理调用后预算检查失败 agent=%s", agent_id)

            history.append({"role": "user", "content": user_prompt[:4000]})
            history.append({"role": "assistant", "content": reply_text[:4000]})
            try:
                save_json_atomic(sess_file, history[-8:])
            except Exception:
                _log.exception("保存会话历史失败 agent=%s session=%s", agent_id, sess_file)

            parsed_status, parsed_summary = parse_relay_markers(reply_text)
            return {
                "ok": True,
                "used_agent_id": agent_id,
                "reply": reply_text,
                "status": parsed_status,
                "summary": parsed_summary,
                "prompt_tokens": pt,
                "completion_tokens": ct,
                "actual_cost_cny": round(actual_cny, 6),
                "latency_ms": ms,
            }
        finally:
            release_budget_reservation(res_id)


def _selftest() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = tmp / "test.db"
        sec = tmp / ".secrets.json"
        cfg = load_config()
        cfg["agents"]["deepseek_reasoner"] = dict(cfg["agents"]["deepseek_chat"])
        cfg["agents"]["deepseek_reasoner"]["display_name"] = "DeepSeek R1"
        cfg["agents"]["deepseek_reasoner"]["enabled"] = True
        cfg["agents"]["deepseek_reasoner"]["daily_limit_cny"] = 0.05
        cfg["agents"]["deepseek_reasoner"]["hard_stop"] = True
        cfg["agents"]["deepseek_reasoner"]["fallback_agent_id"] = "deepseek_chat"
        cfg["agents"]["deepseek_chat"]["enabled"] = True
        cfg["agents"]["deepseek_chat"]["daily_limit_cny"] = 10.0
        set_agent_secret("deepseek_reasoner", "sk-test-1234567890abcdef", sec)
        set_agent_secret("deepseek_chat", "sk-test-fallback-1234567890", sec)
        assert "1234567890" not in sanitize_secrets_in_text("err sk-test-1234567890abcdef", sec)

        record_usage(agent_id="deepseek_reasoner", model="deepseek-reasoner", stage="S1", prompt_tokens=1000, completion_tokens=2000, actual_cost_cny=0.045, db_path=db)
        # 触发自动降级到 deepseek_chat
        fb_res = call_openai_api_for_relay(agent_id="deepseek_reasoner", user_prompt="测试降级", stage="S1", round_num=1, cfg=cfg, secrets_path=sec, db_path=db, dry_run=True)
        assert fb_res["ok"] and fb_res.get("used_agent_id") == "deepseek_chat" and fb_res.get("fallback_from") == "deepseek_reasoner"

        # 验证 7 日趋势与单任务预算帽
        summ = get_usage_summary(db)
        assert len(summ["last_7_days"]) == 7
        allowed_st, _, _ = check_budget_before_call("deepseek_chat", 0.02, cfg, db_path=db, emit_alerts=False, stage="S1", stage_limit_cny=0.05)
        assert not allowed_st
    print("✅ api_usage_store.py v2.1 离线自测全部通过（自动降级兜底/单任务预算帽/7日趋势/脱敏）")


def main() -> None:
    ap = argparse.ArgumentParser(description="ai-comms v2.1 纯 API 密钥与用量管理工具")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("selftest")
    sub.add_parser("summary")
    sub.add_parser("quota")

    p_sk = sub.add_parser("set-key")
    p_sk.add_argument("--agent", required=True)
    p_sk.add_argument("--key", required=True)
    p_sk.add_argument("--enable", action="store_true")

    p_t = sub.add_parser("test")
    p_t.add_argument("--agent", required=True)

    args = ap.parse_args()
    if args.cmd == "selftest":
        _selftest()
    elif args.cmd == "summary":
        print(json.dumps(get_usage_summary(get_db_path(load_config())), ensure_ascii=False, indent=2))
    elif args.cmd == "quota":
        cfg = load_config()
        st = get_quota_status(cfg, get_db_path(cfg))
        if not st:
            print("（没有任何节点配置了免费额度字段）")
        for aid, s in st.items():
            left = s["calls_left"]
            print(
                f"{aid:<18} {s['state']:<6} 余 {s['remaining_tokens']:>9,} / {s['quota_total_tokens']:,} tokens"
                f"  已用 {s['used_pct']:>5.1f}%"
                f"  单次均 {s['avg_tokens_per_call']:,}"
                f"  约还能跑 {left if left is not None else '-'} 次"
                f"  有效期至 {s['valid_until'] or '-'}"
            )
    elif args.cmd == "set-key":
        set_agent_secret(args.agent, args.key)
        if args.enable:
            cfg = load_config()
            if args.agent in (cfg.get("agents") or {}):
                cfg["agents"][args.agent]["enabled"] = True
                save_config(cfg)
        print(f"✅ 已安全写入 {args.agent} 密钥（{mask_secret(args.key)}）")
    elif args.cmd == "test":
        print(json.dumps(test_api_connection(args.agent), ensure_ascii=False, indent=2))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
