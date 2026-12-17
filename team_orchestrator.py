#!/usr/bin/env python3
"""
ai-comms · 多帮手协同编排器 (team_orchestrator.py)
==================================================
按智商梯队与用途合理编排 6 个本地代理节点，不触碰 signal/trigger.json（不干扰现有桌面接力）：
  - audit      -> kimi_audit          （火山 Kimi-K3.1-Pro，首席漏洞与边界审计）
  - design     -> bailian_qwen        （百炼 Qwen4-Max，架构评审与长文档梳理）
  - build      -> deepseek_chat       （火山 DeepSeek-V4.1-Flash，编码副手 / OpenCode 构建）
  - preprocess -> zhipu_glm           （智谱 GLM-4-Flash 免费，日志压缩与格式清洗）
  - emergency  -> siliconflow_deepseek（硅基流动 DeepSeek-V4.1-Flash，¥16 券应急保底）
  - suspended  -> qianfan_ernie       （千帆当前停服已关闭）

常用命令：
  python3 team_orchestrator.py plan
  python3 team_orchestrator.py probe
  python3 team_orchestrator.py dual-audit --file <文件路径> --prompt "关注重点"
  python3 team_orchestrator.py preprocess --file <文件路径> --prompt "提取关键报错"
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))
import api_usage_store as store  # noqa: E402

ROLE_MATRIX: List[Dict[str, str]] = [
    {
        "role": "audit",
        "agent_id": "kimi_audit",
        "tier": "第一梯队（Pro 旗舰）",
        "mission": "首席找茬/对抗式代码与逻辑审计（漏洞、边界条件、状态机漏判）",
    },
    {
        "role": "design",
        "agent_id": "bailian_qwen",
        "tier": "第一梯队（Max 旗舰）",
        "mission": "架构方案评审、跨模块一致性核对与长文档梳理",
    },
    {
        "role": "build",
        "agent_id": "deepseek_chat",
        "tier": "第二梯队（Flash 高速）",
        "mission": "编码副手：按明确需求写局部代码、补单测、OpenCode 构建执行",
    },
    {
        "role": "preprocess",
        "agent_id": "zhipu_glm",
        "tier": "第三梯队（永久免费）",
        "mission": "零成本文书：超长日志摘要、报错提取、格式清洗与分类",
    },
    {
        "role": "emergency",
        "agent_id": "siliconflow_deepseek",
        "tier": "第二梯队（¥16 应急券）",
        "mission": "纯应急保底：仅在其他节点 429/403 或触顶时顶上，平时不主动派活",
    },
    {
        "role": "suspended",
        "agent_id": "qianfan_ernie",
        "tier": "休眠中（停服待充值）",
        "mission": "已关闭；后续充值重启可切换为 deepseek-v4-pro / glm-5.4",
    },
]


def _call_chat_once(
    agent_id: str,
    messages: List[Dict[str, str]],
    max_tokens: int = 1024,
    timeout_sec: int = 60,
    cfg: Optional[Dict[str, Any]] = None,
    stage: str = "team_orchestrator",
) -> Dict[str, Any]:
    cfg = cfg or store.load_config()
    acfg = (cfg.get("agents") or {}).get(agent_id) or {}
    if not acfg:
        return {"ok": False, "agent_id": agent_id, "error": f"节点不存在：{agent_id}"}
    if not acfg.get("enabled", False):
        return {"ok": False, "agent_id": agent_id, "disabled": True, "error": "节点已停用"}
    if not isinstance(messages, list) or not messages or any(
        not isinstance(m, dict) or not isinstance(m.get("content"), str) for m in messages
    ):
        return {"ok": False, "agent_id": agent_id, "error": "messages 无效"}

    key = store.resolve_api_key(agent_id, acfg)
    if not key:
        return {"ok": False, "agent_id": agent_id, "error": "缺少 API Key"}

    try:
        base = store.validate_base_url(store.build_base_url(acfg))
        model = str(acfg.get("model") or "").strip()
        if not model:
            raise ValueError("缺少 model")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, int) or timeout_sec <= 0:
            raise ValueError("timeout_sec 必须是正整数")
        prompt_text = "\n".join(str(m.get("content") or "") for m in messages)
        est = store.estimate_request_cost(acfg, prompt_text, max_tokens_override=max_tokens)
    except ValueError as e:
        return {"ok": False, "agent_id": agent_id, "error": str(e)}

    url = base + "/chat/completions"
    body_obj: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if "kimi" not in model.lower():
        body_obj["temperature"] = 0.2
    try:
        payload = json.dumps(body_obj).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
    except (TypeError, ValueError) as e:
        return {"ok": False, "agent_id": agent_id, "error": f"请求参数无效：{e}"}

    db_path = store.get_db_path(cfg)
    try:
        allowed, reason, _, res_id = store.reserve_budget_for_call(
            agent_id, est["single_worst_cny"], cfg, db_path=db_path,
            emit_alerts=True, stage=stage,
        )
    except ValueError as e:
        return {"ok": False, "agent_id": agent_id, "error": str(e)}
    if not allowed:
        return {"ok": False, "agent_id": agent_id, "blocked": True, "budget_exceeded": True, "error": reason}

    t0 = time.time()
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("上游响应不是有效 JSON 对象")
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("上游响应缺少 choices")
            msg = choices[0].get("message") or {}
            if not isinstance(msg, dict):
                raise ValueError("上游响应 message 无效")
            content = str(msg.get("content") or msg.get("reasoning_content") or "").strip()
            usage = data.get("usage") or {}
            if not isinstance(usage, dict):
                raise ValueError("上游响应 usage 无效")
            in_tok = int(usage.get("prompt_tokens") or 0)
            out_tok = int(usage.get("completion_tokens") or 0)
            if in_tok < 0 or out_tok < 0:
                raise ValueError("上游 usage 不能为负数")
        except urllib.error.HTTPError as e:
            latency_ms = int((time.time() - t0) * 1000)
            body = e.read().decode("utf-8", errors="ignore")[:240]
            return {
                "ok": False,
                "agent_id": agent_id,
                "model": model,
                "latency_ms": latency_ms,
                "http_status": e.code,
                "error": store.sanitize_secrets_in_text(f"HTTP {e.code}: {body}"),
            }
        except Exception as e:
            latency_ms = int((time.time() - t0) * 1000)
            return {
                "ok": False,
                "agent_id": agent_id,
                "model": model,
                "latency_ms": latency_ms,
                "error": store.sanitize_secrets_in_text(str(e)[:240]),
            }

        latency_ms = int((time.time() - t0) * 1000)
        is_est = (in_tok == 0 and out_tok == 0)
        if is_est:
            in_tok = est["est_prompt_tokens"]
            out_tok = store.estimate_tokens(content)
        cost = store.compute_cost_cny(
            in_tok, out_tok,
            acfg.get("price_in_per_1m_cny") or 0.0,
            acfg.get("price_out_per_1m_cny") or 0.0,
        )
        try:
            store.record_usage(
                agent_id=agent_id,
                model=model,
                stage=stage,
                prompt_tokens=in_tok,
                completion_tokens=out_tok,
                est_cost_cny=est["single_worst_cny"],
                actual_cost_cny=cost,
                is_estimated=is_est,
                latency_ms=latency_ms,
                status="ok",
                note=f"team_orchestrator:{stage}",
                db_path=db_path,
            )
        except Exception as e:
            return {
                "ok": False,
                "upstream_ok": True,
                "agent_id": agent_id,
                "model": model,
                "latency_ms": latency_ms,
                "accounting_error": store.sanitize_secrets_in_text(str(e)[:240]),
            }
        return {
            "ok": True,
            "agent_id": agent_id,
            "model": model,
            "latency_ms": latency_ms,
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "cost_cny": round(cost, 6),
            "reply": content,
        }
    finally:
        store.release_budget_reservation(res_id)


def cmd_plan() -> None:
    cfg = store.load_config()
    agents = cfg.get("agents") or {}
    gb = cfg.get("global_budget") or {}
    print(f"=== ai-comms 帮手编排表（全局限额：日 ¥{gb.get('daily_limit_cny')} / 月 ¥{gb.get('monthly_limit_cny')} / 单任务 ¥{gb.get('default_stage_limit_cny')}） ===")
    for item in ROLE_MATRIX:
        aid = item["agent_id"]
        a = agents.get(aid) or {}
        st = "启用" if a.get("enabled") else "停用"
        fb = a.get("fallback_agent_id") or "-"
        print(
            f"- [{item['role']:10s}] {aid:20s} | {st} | model={a.get('model','-')} | "
            f"日上限=¥{a.get('daily_limit_cny',0)} | 备用={fb} | {item['tier']}：{item['mission']}"
        )


def cmd_probe() -> None:
    cfg = store.load_config()
    targets = [r["agent_id"] for r in ROLE_MATRIX]
    print("=== 并发连通性探针（极小 16-token 握手，不干扰 signal/trigger.json） ===")

    def _one(aid: str) -> Dict[str, Any]:
        return _call_chat_once(
            aid,
            [{"role": "user", "content": "请仅回复 OK 两个字母。"}],
            max_tokens=16,
            timeout_sec=25,
            cfg=cfg,
            stage="connectivity_probe",
        )

    results: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futs = {pool.submit(_one, aid): aid for aid in targets}
        for fut in concurrent.futures.as_completed(futs):
            aid = futs[fut]
            results[aid] = fut.result()

    for aid in targets:
        r = results[aid]
        if r.get("disabled"):
            print(f"[SKIP] {aid:20s} | 已停用（预期内）")
        elif r.get("ok"):
            reply_preview = r.get("reply", "").replace("\n", " ")[:30]
            print(
                f"[PASS] {aid:20s} | {r.get('model')} | {r.get('latency_ms')}ms | "
                f"tok={r.get('prompt_tokens')}+{r.get('completion_tokens')} | reply={reply_preview!r}"
            )
        else:
            print(f"[FAIL] {aid:20s} | {r.get('model','-')} | {r.get('latency_ms',0)}ms | {r.get('error')}")


def cmd_dual_audit(file_path: str, prompt: str) -> None:
    cfg = store.load_config()
    p = Path(file_path).expanduser().resolve()
    content = p.read_text(encoding="utf-8", errors="ignore")[:45000] if p.exists() else ""
    user_ctx = f"审核目标文件：{p}\n额外要求：{prompt or '请严格审查，指出真实风险、漏洞与改进点，拒绝空泛套话。'}\n\n```text\n{content}\n```"

    tasks: List[Tuple[str, str, str]] = [
        (
            "kimi_audit",
            "火山 Kimi-K3.1-Pro（对抗式漏洞与边界审计）",
            "你是严格的代码与逻辑审计员。只报告真实的 Bug、边界漏洞、状态机漏判、安全或资金风控风险，必须给出具体位置与触发条件；若无实质问题请明确写“未发现高危缺陷”。",
        ),
        (
            "bailian_qwen",
            "百炼 Qwen4-Max（架构与一致性评审）",
            "你是资深架构评审专家。重点核对设计一致性、跨模块接口契约、可维护性与文档/需求对齐情况，给出简洁、可落地的结构化评审意见。",
        ),
    ]

    outputs: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = {
            pool.submit(
                _call_chat_once,
                aid,
                [{"role": "system", "content": sys_p}, {"role": "user", "content": user_ctx}],
                2048,
                90,
                cfg,
                "dual_audit",
            ): (aid, title)
            for aid, title, sys_p in tasks
        }
        for fut in concurrent.futures.as_completed(futs):
            aid, title = futs[fut]
            res = fut.result()
            res["title"] = title
            outputs[aid] = res

    out_dir = ROOT_DIR / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file = out_dir / f"dual_audit_{ts}.md"
    lines = [
        f"# 双审报告（{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}）",
        f"- 目标文件：`{p}`",
        f"- 附加要求：{prompt or '无'}",
        "",
    ]
    for aid, title, _ in tasks:
        r = outputs[aid]
        lines.append(f"## {title}")
        if r.get("ok"):
            lines.append(f"- 状态：成功（{r.get('latency_ms')}ms，费用约 ¥{r.get('cost_cny')}）")
            lines.append("")
            lines.append(r.get("reply", ""))
        else:
            lines.append(f"- 状态：失败（{r.get('error')}）")
        lines.append("")

    out_file.write_text("\n".join(lines), encoding="utf-8")
    print(f"✅ 双审完成，报告已落盘：{out_file}")
    for aid, title, _ in tasks:
        r = outputs[aid]
        status = f"OK ({r.get('latency_ms')}ms)" if r.get("ok") else f"FAIL ({r.get('error')})"
        print(f"  - {aid}: {status}")


def cmd_preprocess(file_path: str, prompt: str) -> None:
    p = Path(file_path).expanduser().resolve()
    content = p.read_text(encoding="utf-8", errors="ignore")[:45000] if p.exists() else ""
    res = _call_chat_once(
        "zhipu_glm",
        [
            {"role": "system", "content": "你是高效的中文技术文书，负责将长日志或长文本精准压缩、提炼关键事实与报错行，不编造内容。"},
            {"role": "user", "content": f"任务：{prompt or '压缩提炼核心要点与异常'}\n\n```text\n{content}\n```"},
        ],
        max_tokens=1500,
        timeout_sec=60,
        stage="preprocess",
    )
    if res.get("ok"):
        print(res.get("reply", ""))
    else:
        print(f"❌ 智谱预处理失败：{res.get('error')}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description="ai-comms 多帮手协同编排器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan", help="查看 6 节点分工编排表")
    sub.add_parser("probe", help="并发实测所有启用节点的连通性")

    p_da = sub.add_parser("dual-audit", help="并发运行 Kimi 漏洞审计 + 百炼架构评审")
    p_da.add_argument("--file", required=True, help="待审核文件路径")
    p_da.add_argument("--prompt", default="", help="补充审核要求")

    p_pre = sub.add_parser("preprocess", help="使用免费智谱节点做日志摘要或格式清洗")
    p_pre.add_argument("--file", required=True, help="待处理文件路径")
    p_pre.add_argument("--prompt", default="", help="处理要求")

    args = ap.parse_args()
    if args.cmd == "plan":
        cmd_plan()
    elif args.cmd == "probe":
        cmd_probe()
    elif args.cmd == "dual-audit":
        cmd_dual_audit(args.file, args.prompt)
    elif args.cmd == "preprocess":
        cmd_preprocess(args.file, args.prompt)


if __name__ == "__main__":
    main()
