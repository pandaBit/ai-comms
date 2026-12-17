#!/usr/bin/env python3
"""notify-hub · 可选 AI 自动调用分发器（模块化）

职责：
1. 解析 @g / @d / @geminicli / @agy / @doubao / @豆包 等路由别名与纯切换指令
2. 根据 config.json 的 dispatch 配置，异步调用本机 CLI / 脚本（支持 agy --conversation 固定会话续聊）
3. 执行完成后，按配置的 reply_channel（默认仅 iMessage）把带 AI 名前缀的结果推回手机，不占每日告警配额
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


BJT = timezone(timedelta(hours=8))
_AGENT_LOCKS: Dict[str, threading.Lock] = {}
_LOCK_GUARD = threading.Lock()


def _now_stamp() -> str:
    return datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")


def _get_agent_lock(agent: str) -> threading.Lock:
    with _LOCK_GUARD:
        if agent not in _AGENT_LOCKS:
            _AGENT_LOCKS[agent] = threading.Lock()
        return _AGENT_LOCKS[agent]


def get_dispatch_cfg(config: Dict[str, Any]) -> Dict[str, Any]:
    return dict(config.get("dispatch") or {})


def resolve_alias(name: str, config: Dict[str, Any]) -> str:
    raw = str(name or "").strip().lower()
    if not raw:
        return ""
    aliases = (config.get("dispatch") or {}).get("aliases") or {}
    norm_aliases = {str(k).strip().lower(): str(v).strip().lower() for k, v in aliases.items()}
    return norm_aliases.get(raw, raw)


def get_display_name(source: str, config: Dict[str, Any]) -> str:
    canonical = resolve_alias(source, config)
    agents = (config.get("dispatch") or {}).get("agents") or {}
    agent_cfg = agents.get(canonical) or {}
    if agent_cfg.get("display_name"):
        return str(agent_cfg["display_name"]).strip()
    builtin = {
        "doubao": "豆包",
        "geminicli": "GeminiCLI",
        "gemini": "Gemini",
        "checker": "系统核查",
        "system": "系统",
    }
    if canonical in builtin:
        return builtin[canonical]
    return str(source or "AI").strip()


def is_known_agent(source: str, config: Dict[str, Any]) -> Optional[str]:
    """若 source 对应 dispatch.agents 中已注册的 AI，返回规范名，否则返回 None。"""
    canonical = resolve_alias(source, config)
    agents = (config.get("dispatch") or {}).get("agents") or {}
    return canonical if canonical in agents else None


def parse_at_command(text: str, config: Dict[str, Any]) -> Tuple[Optional[str], str, bool]:
    """解析文本开头的 @别名。

    返回: (target_agent_or_None, clean_text, is_switch_only)
    """
    s = str(text or "").strip()
    if not s:
        return None, "", False
    if s[0] not in ("@", "＠"):
        return None, s, False

    m = re.match(r"^[@＠]([a-zA-Z0-9_-]+|豆包|双子)(?:[\s:：]+(.*))?$", s, re.S)
    if not m:
        return None, s, False

    raw_alias = m.group(1)
    body = (m.group(2) or "").strip()
    resolved = resolve_alias(raw_alias, config)
    agents = (config.get("dispatch") or {}).get("agents") or {}
    aliases = {str(k).strip().lower() for k in ((config.get("dispatch") or {}).get("aliases") or {}).keys()}

    if raw_alias.lower() not in aliases and resolved not in agents:
        return None, s, False

    if not body:
        return resolved, "", True
    return resolved, body, False


def _append_dispatch_log(base_dir: Path, line: str) -> None:
    try:
        log_path = base_dir / "logs" / "dispatch.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"[{_now_stamp()}] {line}\n")
    except Exception:
        pass


def _parse_json_conversation(raw_stdout: str) -> Tuple[str, str]:
    """从 agy --output-format json 输出中提取 (response_text, conversation_id)。"""
    s = (raw_stdout or "").strip()
    if not s:
        return "", ""
    # 尝试整体解析，或取最后一个合法 JSON 对象
    candidates = [s]
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    if len(lines) > 1:
        candidates.extend(reversed(lines))
    for cand in candidates:
        if not cand.startswith("{"):
            continue
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                resp = str(obj.get("response") or obj.get("result") or obj.get("text") or "").strip()
                cid = str(obj.get("conversation_id") or obj.get("session_id") or "").strip()
                if resp or cid:
                    return resp or s, cid
        except Exception:
            continue
    return s, ""


def _exec_cmd_template(
    cmd_tpl: List[Any],
    repl: Dict[str, str],
    prompt: str,
    cwd: Optional[str],
    env: Dict[str, str],
    timeout_sec: int,
) -> Tuple[bool, str, int]:
    used_placeholder = False
    cmd: List[str] = []
    for part in cmd_tpl:
        s = str(part)
        for k, v in repl.items():
            if k in s:
                s = s.replace(k, v)
                if k in ("{prompt}", "{text}"):
                    used_placeholder = True
        cmd.append(s)

    stdin_data = None if used_placeholder else prompt
    try:
        res = subprocess.run(
            cmd,
            input=stdin_data,
            text=True,
            capture_output=True,
            timeout=timeout_sec,
            cwd=cwd,
            env=env,
        )
    except FileNotFoundError:
        return False, f"找不到可执行命令：{cmd[0]}（请检查 PATH 或填写绝对路径）", 127
    except subprocess.TimeoutExpired:
        return False, f"执行超时（超过 {timeout_sec} 秒）", 124
    except Exception as e:
        return False, f"执行异常：{str(e)[:200]}", 1

    out = (res.stdout or "").strip()
    err = (res.stderr or "").strip()
    if res.returncode == 0:
        return True, out or "（命令执行完成，无文本输出）", 0
    detail = err or out or f"退出码 {res.returncode}"
    return False, f"执行失败（exit={res.returncode}）：{detail[:400]}", res.returncode


def _run_command_agent(
    agent: str,
    agent_cfg: Dict[str, Any],
    prompt: str,
    raw_text: str,
    reply_id: int,
    session_id: str,
    config: Dict[str, Any],
) -> Tuple[bool, str, str]:
    """返回 (ok, reply_text, returned_conversation_id)。"""
    cmd_tpl = agent_cfg.get("command") or []
    if not isinstance(cmd_tpl, list) or not cmd_tpl:
        return False, f"{agent} 未配置 command 命令", ""

    env = os.environ.copy()
    extra_path = str((config.get("dispatch") or {}).get("extra_path") or "").strip()
    if extra_path:
        env["PATH"] = f"{extra_path}:{env.get('PATH', '/usr/bin:/bin')}"
    for k, v in (agent_cfg.get("env") or {}).items():
        env[str(k)] = str(v)

    cwd_raw = str(agent_cfg.get("cwd") or "").strip()
    cwd: Optional[str] = None
    if cwd_raw:
        p = Path(os.path.expanduser(cwd_raw))
        try:
            p.mkdir(parents=True, exist_ok=True)
            cwd = str(p)
        except OSError:
            cwd = None

    timeout_sec = int(agent_cfg.get("timeout_sec") or (config.get("dispatch") or {}).get("timeout_sec") or 120)
    resume_tpl = agent_cfg.get("resume_command") or []
    effective_sid = str(session_id or "").strip()
    if not effective_sid and agent_cfg.get("resume_latest", False) and resume_tpl:
        effective_sid = "latest"

    repl = {
        "{prompt}": prompt,
        "{text}": raw_text,
        "{reply_id}": str(reply_id),
        "{agent}": agent,
        "{session_id}": effective_sid,
    }

    ok, raw_out, rc = False, "", 1
    if effective_sid and isinstance(resume_tpl, list) and resume_tpl:
        ok, raw_out, rc = _exec_cmd_template(resume_tpl, repl, prompt, cwd, env, timeout_sec)
        if not ok and rc not in (124, 127):
            # 续接失败（如旧会话已清理）→ 自动冷启动新会话
            ok, raw_out, rc = _exec_cmd_template(cmd_tpl, repl, prompt, cwd, env, timeout_sec)
    else:
        ok, raw_out, rc = _exec_cmd_template(cmd_tpl, repl, prompt, cwd, env, timeout_sec)

    if ok and agent_cfg.get("parse_json_conversation", False):
        resp_text, conv_id = _parse_json_conversation(raw_out)
        return True, resp_text or "（命令执行完成，无文本输出）", conv_id
    return ok, raw_out, ""


def _run_openai_agent(
    agent: str,
    agent_cfg: Dict[str, Any],
    prompt: str,
    config: Dict[str, Any],
) -> Tuple[bool, str]:
    base_url = str(agent_cfg.get("base_url") or "").rstrip("/")
    api_key = str(agent_cfg.get("api_key") or os.environ.get(str(agent_cfg.get("api_key_env") or ""), "")).strip()
    model = str(agent_cfg.get("model") or "").strip()
    if not base_url or not api_key or not model:
        return False, f"{agent} 缺少 base_url / api_key / model 配置"

    timeout_sec = int(agent_cfg.get("timeout_sec") or (config.get("dispatch") or {}).get("timeout_sec") or 90)
    messages = []
    sys_prompt = str(agent_cfg.get("system_prompt") or "").strip()
    if sys_prompt:
        messages.append({"role": "system", "content": sys_prompt})
    messages.append({"role": "user", "content": prompt})

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps({"model": model, "messages": messages}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return True, content or "（模型返回空内容）"
    except Exception as e:
        return False, f"API 调用失败：{str(e)[:240]}"


def _resolve_boss_fallback_cfg(base_dir: Path, config: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """从 ../relay_config.json 动态读取 roles.boss_reply_assistant，走本机 8722/v1 统一代理。"""
    agent_id = "ark_dsv4_econ"
    port = 8722
    try:
        rcfg_path = base_dir.parent / "relay_config.json"
        if rcfg_path.is_file():
            rcfg = json.loads(rcfg_path.read_text(encoding="utf-8"))
            roles = rcfg.get("roles") if isinstance(rcfg.get("roles"), dict) else {}
            boss_role = roles.get("boss_reply_assistant")
            if isinstance(boss_role, list):
                for item in boss_role:
                    if str(item or "").strip():
                        agent_id = str(item).strip()
                        break
            elif boss_role:
                agent_id = str(boss_role).strip()
            h = rcfg.get("harness") if isinstance(rcfg.get("harness"), dict) else {}
            if h.get("proxy_port"):
                port = int(h["proxy_port"])
    except Exception:
        pass
    dcfg = config.get("dispatch") or {}
    existing = (dcfg.get("agents") or {}).get(agent_id)
    if isinstance(existing, dict) and existing.get("type") == "openai_compatible":
        return agent_id, existing
    scheme = "http"
    return agent_id, {
        "display_name": f"默认回复AI ({agent_id})",
        "enabled": True,
        "type": "openai_compatible",
        "base_url": f"{scheme}://127.0.0.1:{port}/v1",
        "api_key": "local-aicomms-proxy",
        "model": agent_id,
        "timeout_sec": int(dcfg.get("timeout_sec") or 90),
        "system_prompt": "你是用户的专属默认回复 AI 助手，请用简洁、清晰、大白话的中文直接回应用户的消息或确认指令。",
    }


def dispatch_reply_async(
    *,
    agent: str,
    reply_id: int,
    text: str,
    context_summary: str,
    session_id: str,
    chat_title: str = "",
    config: Dict[str, Any],
    dispatch_enabled: bool,
    agent_enabled_override: Optional[bool],
    base_dir: Path,
    log_fn: Callable[[str], None],
    ack_fn: Callable[[int, str], None],
    send_back_fn: Callable[..., None],
    get_default_session_fn: Optional[Callable[[str], str]] = None,
    save_default_session_fn: Optional[Callable[[str, str], None]] = None,
) -> bool:
    """若目标 AI 已启用自动调用则直接执行；若无模型回应且开启默认兜底，则由默认回复 AI 接管回应。"""
    if not dispatch_enabled:
        return False

    dcfg = config.get("dispatch") or {}
    fallback_on_unhandled = bool(dcfg.get("fallback_to_default_reply", True))
    canonical = resolve_alias(agent, config)
    agents = dcfg.get("agents") or {}
    agent_cfg = agents.get(canonical)

    use_fallback = False
    if not isinstance(agent_cfg, dict):
        use_fallback = True
    else:
        is_enabled = bool(agent_cfg.get("enabled", False)) if agent_enabled_override is None else bool(agent_enabled_override)
        agent_type = str(agent_cfg.get("type") or "command").strip().lower()
        if (not is_enabled) or (agent_type == "command" and not (agent_cfg.get("command") or [])) or agent_type in ("queue_only", "desktop_ui"):
            use_fallback = True

    if use_fallback:
        if not fallback_on_unhandled:
            return False
        fb_id, fb_cfg = _resolve_boss_fallback_cfg(base_dir, config)
        log_fn(f"目标 [{canonical or '无'}] 未配置自动回应，自动由默认兜底 AI [{fb_id}] 接管回复 #{reply_id}")
        canonical = fb_id
        agent_cfg = fb_cfg
        agent_type = "openai_compatible"
    else:
        agent_type = str(agent_cfg.get("type") or "command").strip().lower()

    chat_title = str(chat_title or "").strip()
    prompt = f"{context_summary}\n\n用户指令：{text}" if context_summary else text
    max_chars = int(dcfg.get("max_reply_chars") or 1500)
    disp_name = get_display_name(canonical, config)
    persist_default = bool(agent_cfg.get("persist_default_session", False))

    def _worker() -> None:
        lock = _get_agent_lock(canonical)
        with lock:

            use_sid = str(session_id or "").strip()
            using_default_session = False
            if not use_sid and persist_default and get_default_session_fn:
                use_sid = str(get_default_session_fn(canonical) or "").strip()
                using_default_session = True
            elif not use_sid and persist_default:
                using_default_session = True

            log_fn(f"自动调用 [{disp_name}] 处理回复 #{reply_id}（sid={use_sid[:12] or 'new'}）：{text[:40]}")
            _append_dispatch_log(base_dir, f"START reply=#{reply_id} agent={canonical} sid={use_sid or 'new'} text={text}")
            new_cid = ""
            if agent_type == "openai_compatible":
                ok, output = _run_openai_agent(canonical, agent_cfg, prompt, config)
            else:
                ok, output, new_cid = _run_command_agent(canonical, agent_cfg, prompt, text, reply_id, use_sid, config)

            if ok and new_cid and using_default_session and save_default_session_fn:
                try:
                    save_default_session_fn(canonical, new_cid)
                except Exception as e:
                    log_fn(f"保存 [{disp_name}] 默认会话 ID 失败：{e}")

            _append_dispatch_log(base_dir, f"END reply=#{reply_id} agent={canonical} ok={ok} cid={new_cid or use_sid} out={output[:500]}")
            if len(output) > max_chars:
                output = output[:max_chars].rstrip() + "\n…（内容较长已截断，完整日志见 dispatch.log）"

            try:
                ack_fn(reply_id, f"{canonical}:auto" if ok else f"{canonical}:error")
            except Exception as e:
                log_fn(f"标记回复 #{reply_id} 已读失败：{e}")

            try:
                reply_body = output if ok else f"调用失败：{output}"
                send_back_fn(canonical, reply_body, chat_title)
                log_fn(f"已回传 [{disp_name}] 回复（对应 #{reply_id}，ok={ok}）")
            except Exception as e:
                log_fn(f"回传 [{disp_name}] 回复失败：{e}")

    threading.Thread(target=_worker, daemon=True, name=f"dispatch-{canonical}-{reply_id}").start()
    return True
