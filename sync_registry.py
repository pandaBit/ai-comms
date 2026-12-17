#!/usr/bin/env python3
"""
ai-comms · 全 AI 统一调用注册表同步脚本 (sync_registry.py)
===========================================================
唯一真相源（SSOT）：relay_config.json

只要任何模型的 ID、接口地址（base_url）、启用状态、预算上限或角色分工发生变化：
  1. 修改 relay_config.json
  2. 运行 python3 sync_registry.py
即可一键同步更新：
  - AI_REGISTRY.md（供所有 AI 读取的标准调用手册与实时节点清单）
  - opencode.json（项目根目录）
  - ~/.config/opencode/opencode.json（全局 OpenCode 配置）
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))
import api_usage_store as store  # noqa: E402
import opencode_bridge as ocb  # noqa: E402

REGISTRY_MD_PATH = ROOT_DIR / "AI_REGISTRY.md"
CONFIG_PATH = ROOT_DIR / "relay_config.json"


def load_config_strict(path: Optional[Path] = None) -> Dict[str, Any]:
    """Never turn unreadable/invalid SSOT into an empty configuration skeleton."""
    path = Path(path) if path is not None else CONFIG_PATH
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RuntimeError(f"读取配置失败，已中止同步：{path}：{e}") from e
    if not isinstance(cfg, dict) or not isinstance(cfg.get("agents"), dict):
        raise RuntimeError(f"配置缺少有效的 agents 对象，已中止同步：{path}")
    return cfg


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

DEFAULT_ROLES: Dict[str, Dict[str, str]] = {
    "boss_reply_assistant": {
        "agent_id": "ark_dsv4_econ",
        "title": "用户消息回复主力节点",
        "reason": "火山 DeepSeek-V4.1-Flash 经济版（¥1.6/6.4 每百万，三节点最便宜、免费包满额 50 万），与标准版同权重、效果不缩水，回话自然；异常降级 deepseek_chat。",
    },
    "audit_primary": {
        "agent_id": "ark_dsv4_econ",
        "title": "独立复核节点（查错/边界校验）",
        "reason": "先走经济版打底（最便宜、余额最足）；需要严苛裁决或超长文档时手动点名 kimi_audit（1M 上下文、挑错最强，但贵 8 倍且仅余 31.9 万）。",
    },
    "design_primary": {
        "agent_id": "ark_glm54",
        "title": "方案评审与长文档节点",
        "reason": "火山 GLM-5.4（MoE、面向长程 Agent 与多文件复杂开发，Function Call/联网搜索齐全），负责方案评审、跨模块一致性与长文整理。",
    },
    "build_primary": {
        "agent_id": "ark_glm54",
        "title": "代码构建与执行节点",
        "reason": "火山 GLM-5.4 代码生成与调试最强、工具链最全；额度吃紧时自动降到经济版。",
    },
    "preprocess_primary": {
        "agent_id": "ark_dsv4_econ",
        "title": "长文本与日志预处理节点",
        "reason": "火山经济版单价最低（¥1.6/6.4）、免费包 50 万全额，专做超长日志压缩、报错提炼与格式清洗。",
    },
    "emergency_fallback": {
        "agent_id": "deepseek_chat",
        "title": "应急保底节点",
        "reason": "火山账号整体不可用时（欠费/封禁/全区 429）走 DeepSeek 官方 API，是唯一不依赖火山免费额度的最后一道保险。",
    },
}


def ensure_roles_in_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    roles = cfg.get("roles")
    if not isinstance(roles, dict) or not roles:
        cfg["roles"] = {k: v["agent_id"] for k, v in DEFAULT_ROLES.items()}
        store.save_json_atomic(ROOT_DIR / "relay_config.json", cfg)
    return cfg


def render_registry_md(cfg: Dict[str, Any]) -> str:
    agents = cfg.get("agents") or {}
    roles = cfg.get("roles") or {k: v["agent_id"] for k, v in DEFAULT_ROLES.items()}
    gb = cfg.get("global_budget") or {}
    h = ocb.get_harness_settings(cfg, probe_opencode=False)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = [
        "# ai-comms · 全 AI 统一调用注册表（唯一真相源）",
        "",
        f"> **自动生成时间**：`{now_str}`  ",
        "> **唯一配置真相源**：本目录 `relay_config.json`（密钥统一隔离在 `600` 权限 `.secrets.json`）。  ",
        "> **变更广播规则**：任何模型 ID、接口地址（`base_url`）、预算或启停状态变更时，**只需修改 `relay_config.json` 并运行 `python3 sync_registry.py`**，本文件与项目/全局 `opencode.json` 会自动同步，所有 AI 读本文件即可获得最新调用方式。",
        "",
        "## 一、角色路由表（按任务选人，不硬编码模型名）",
        "",
        "| 角色键（`roles.<key>`） | 角色职责 | 当前绑定节点 | 实际模型 ID | 选型依据 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    for rkey, meta in DEFAULT_ROLES.items():
        raw_aid = roles.get(rkey, meta["agent_id"])
        aid = raw_aid[0] if isinstance(raw_aid, list) and raw_aid else (raw_aid if isinstance(raw_aid, str) else meta["agent_id"])
        acfg = agents.get(aid) or {}
        model = acfg.get("model") or "-"
        status_tag = "" if acfg.get("enabled", False) else "（当前停用）"
        lines.append(
            f"| `{rkey}` | **{meta['title']}** | `{aid}`{status_tag} | `{model}` | {meta['reason']} |"
        )

    lines += [
        "",
        "## 二、全部节点实时清单（同步自 `relay_config.json`）",
        "",
        f"全局预算熔断：单日 **¥{gb.get('daily_limit_cny', 0)}** / 自然月 **¥{gb.get('monthly_limit_cny', 0)}** / 单任务 **¥{gb.get('default_stage_limit_cny', 0)}**（触顶自动硬熔断）。",
        "",
        "| 节点 ID | 状态 | 显示名称与用途 | 实际模型 ID | 免费额度余量 | 日上限 | 月上限 | 总额度帽 | 备用节点 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    try:
        quota_map = store.get_quota_status(cfg, store.get_db_path(cfg))
    except Exception:
        quota_map = {}
    offline: list = []
    for aid, acfg in agents.items():
        if not isinstance(acfg, dict):
            continue
        if acfg.get("hidden_from_registry"):
            offline.append((aid, acfg))
            continue
        tr = acfg.get("transport", "")
        st = "启用" if acfg.get("enabled") else "停用"
        if tr == "desktop_ui":
            lines.append(
                f"| `{aid}` | {st} | {acfg.get('display_name', aid)}（桌面端） | `desktop_ui ({acfg.get('app_name', '')})` | - | - | - | - | - |"
            )
            continue
        day_lim = "不限" if float(acfg.get("daily_limit_cny") or 0) == 0 else f"¥{acfg.get('daily_limit_cny')}"
        mon_lim = "不限" if float(acfg.get("monthly_limit_cny") or 0) == 0 else f"¥{acfg.get('monthly_limit_cny')}"
        cap_lim = "不限" if float(acfg.get("usage_limit_cny") or 0) == 0 else f"¥{acfg.get('usage_limit_cny')}"
        fb = f"`{acfg.get('fallback_agent_id')}`" if acfg.get("fallback_agent_id") else "-"
        q = quota_map.get(aid)
        if q:
            left = q["calls_left"]
            q_txt = (
                f"{q['state']} {q['remaining_tokens']:,}/{q['quota_total_tokens']:,}"
                + (f"（≈{left} 次）" if left is not None else "")
            )
        else:
            q_txt = "无免费额度（现金）" if acfg.get("enabled") else "-"
        lines.append(
            f"| `{aid}` | {st} | {acfg.get('display_name', aid)} | `{acfg.get('model', '-')}` | {q_txt} | {day_lim} | {mon_lim} | {cap_lim} | {fb} |"
        )

    if offline:
        items = "；".join(
            f"`{aid}`（{(c.get('policy_action') or '已下线')}）" for aid, c in offline
        )
        lines += [
            "",
            f"**已下线节点（不参与路由、不显示在主表）**：{items}。配置仍保留，需用时把 `enabled` 改回 `true` 并去掉 `hidden_from_registry`。",
        ]


    raw_boss = roles.get("boss_reply_assistant", "bailian_qwen")
    boss_aid = raw_boss[0] if isinstance(raw_boss, list) and raw_boss else (raw_boss if isinstance(raw_boss, str) else "bailian_qwen")
    boss_model = (agents.get(boss_aid) or {}).get("model", "-")
    lines += [
        "",
        "## 三、所有 AI 的三种标准调用方式",
        "",
        "### 1. 统一本地 OpenAI 兼容代理（推荐，无需知道厂商地址与真实 Key）",
        f"- **Base URL**：`{h['proxy_url']}`",
        "- **API Key**：`local-aicomms-proxy`（占位即可，真实 Key 由 `8722` 后端从 `.secrets.json` 自动注入）",
        "- **Model 参数**：直接填上方表格里的 **节点 ID**（例如 `ark_dsv4_econ`、`ark_glm54`、`kimi_audit`、`deepseek_chat`），不要写死上游厂商的模型全名——这样上游换模型时调用方代码一行不用改。",
        f"- **示例（调用用户消息回复主力 `{boss_aid}`，当前映射 `{boss_model}`）**：向 `POST {h['proxy_url']}/chat/completions` 发送 `model: \"{boss_aid}\"`。",
        "",
        "### 2. 零网络弹窗后台派活（供沙盒内 AI 使用，无头 API/CLI 优先于桌面端）",
        "- 向 `signal/trigger.json` 原子写入 JSON 信号，由常驻 `launchd` 守护进程 `com.aicomms.ai-relay` 自动联网执行并落盘至 `output/`。",
        "- **单次静默回收技巧**：将 `initiator`、`from`、`target` 均设为目标节点 ID（例如都设为 `ark_dsv4_econ` 或 `kimi_audit`），即可后台执行并将结果落盘到 `output/`，不会触发桌面窗口抢焦点。",
        "",
        "### 3. 一键协同编排命令（`team_orchestrator.py` & OpenCode）",
        "- 查看分工表：`python3 ./team_orchestrator.py plan`",
        "- 并发探针测活：`python3 ./team_orchestrator.py probe`",
        "- 一键双审（Kimi 找漏洞 + 百炼审架构）：`python3 ./team_orchestrator.py dual-audit --file <文件路径>`",
        "- 免费日志/文本预处理（智谱）：`python3 ./team_orchestrator.py preprocess --file <文件路径>`",
        f"- OpenCode CLI（当前模式：`{h['mode']}`，工作区：`{h['workspace']}`）：`opencode run --model aicomms/<节点ID> \"<任务>\"`",
        "",
        "## 四、修改模型或接口后的标准同步动作",
        "",
        "```bash",
        "python3 ./sync_registry.py",
        "```",
        "",
        "执行后自动刷新本文件 `AI_REGISTRY.md`、项目根目录 `opencode.json` 以及全局 `~/.config/opencode/opencode.json`。",
        "",
    ]

    bp = cfg.get("billing_policy") or {}
    if isinstance(bp, dict) and bp:
        lines += [
            "## 五、额度与抵扣政策（随 `relay_config.json → billing_policy` 同步，不手工维护）",
            "",
            f"- **抵扣顺序**：{bp.get('deduction_order', '-')}",
            f"- **资源包优先级**：{bp.get('resource_pack_priority', '-')}",
            f"- **免费额度余量**：{bp.get('free_quota_total', '-')}",
            f"- **节省计划**：{bp.get('saving_plan', '-')}",
            f"- **欠费规则**：{bp.get('overdue_rule', '-')}",
            f"- **免费额度不覆盖**：{bp.get('not_covered', '-')}",
            f"- **执行结论**：{bp.get('conclusion', '-')}",
            f"- **核对时间**：{bp.get('checked_at', '-')}",
            "",
        ]
    tp = cfg.get("thinking_policy") or {}
    if isinstance(tp, dict) and tp:
        lines += [
            "## 六、思考档位策略（随 `relay_config.json → thinking_policy` 同步，不手工维护）",
            "",
            f"- **实现**：{tp.get('engine', '-')}",
            f"- **默认**：{tp.get('default', '-')}",
            f"- **自动升级**：{tp.get('auto_upgrade', '-')}",
            f"- **强制关闭线索**：{tp.get('force_fast', '-')}",
            f"- **强制开启线索**：{tp.get('force_on', '-')}",
            f"- **调用方覆盖**：{tp.get('caller_override', '-')}",
            f"- **分模型能力**：{tp.get('per_model', '-')}",
            f"- **实测收益**：{tp.get('measured', '-')}",
            f"- **核对时间**：{tp.get('checked_at', '-')}",
            "",
        ]
    eq = cfg.get("external_quota_policy") or {}
    if isinstance(eq, dict) and eq.get("items"):
        lines += [
            "## 七、外部厂商「隐形免费额度」政策与处置（随 `relay_config.json → external_quota_policy` 同步）",
            "",
            f"- **处置原则**：{eq.get('rule', '-')}",
            "",
            "| 节点 | 免费额度政策 | 风险 | 处置 |",
            "| :--- | :--- | :--- | :--- |",
        ]
        for aid, it in (eq.get("items") or {}).items():
            lines.append(
                f"| `{aid}` | {it.get('free_quota_policy', '-')} | {it.get('billing_note', '-')} | {it.get('action', '-')} |"
            )
        qs = cfg.get("quota_policy") if isinstance(cfg.get("quota_policy"), dict) else {}
        if qs:
            lines += [
                "",
                f"- **免费额度闸门**：{qs.get('engine', '-')}；余量口径 `remaining = 控制台校准余量 − 本机新增消耗 ×(1+{qs.get('safety_pct', 20)}%)`。",
                f"- **硬闸行为**：{qs.get('behavior', '-')}",
                f"- **校准方式**：{qs.get('calibration', '-')}",
                f"- **自查命令**：`{qs.get('cmd', '-')}`",
            ]
        lines += ["", f"- **核对时间**：{eq.get('updated_at', '-')}", ""]
    return "\n".join(lines)


def sync_all() -> Path:
    cfg = ensure_roles_in_config(load_config_strict())
    # Build before writing either artifact so invalid nodes cannot leave partial output.
    oc_cfg = ocb.build_opencode_config(cfg)
    md_text = render_registry_md(cfg)
    write_text_atomic(REGISTRY_MD_PATH, md_text)
    store.save_json_atomic(ROOT_DIR / "opencode.json", oc_cfg)
    # Explicit opt-in merge; write_opencode_config's default never touches user config.
    ocb.sync_global_opencode_config(oc_cfg)
    return REGISTRY_MD_PATH


if __name__ == "__main__":
    out = sync_all()
    print(f"✅ 已同步全 AI 注册表：{out}（同时更新项目与全局 opencode.json）")
