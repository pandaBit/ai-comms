#!/usr/bin/env python3
"""
ai-comms · OpenCode Harness 桥接模块
====================================
职责：
  1. 根据 relay_config.json 生成独立的 opencode.json（指向本机 127.0.0.1:8722/v1 计费代理，
     不暴露真实 API Key，密钥统一留在 .secrets.json）。
  2. 封装 `opencode run --agent <plan|build> --model aicomms/<agent_id>` 无头调用。
  3. 当本机尚未安装 opencode 时优雅降级返回提示，不影响现有纯 API / 桌面端接力。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))
import api_usage_store as store  # noqa: E402

DEFAULT_OPENCODE_CFG_PATH = ROOT_DIR / "opencode.json"
ALLOWED_MODES = ("plan", "build")
OPENCODE_TRANSPORTS = ("openai_api", "opencode_harness")
SENSITIVE_ENV_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIAL",
                          "_ACCESS_KEY", "_PRIVATE_KEY", "_AUTH", "_COOKIE")


def sanitized_subprocess_env() -> Dict[str, str]:
    """Return an environment without credentials commonly inherited by children."""
    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
        and not key.upper().endswith(SENSITIVE_ENV_SUFFIXES)
    }


def find_opencode_bin() -> Optional[str]:
    found = shutil.which("opencode")
    if found:
        return found
    candidates = [
        Path("/opt/homebrew/bin/opencode"),
        Path("/usr/local/bin/opencode"),
        Path.home() / ".opencode" / "bin" / "opencode",
        Path.home() / ".local" / "bin" / "opencode",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def is_opencode_installed() -> bool:
    return find_opencode_bin() is not None


def get_opencode_version() -> str:
    exe = find_opencode_bin()
    if not exe:
        return ""
    try:
        res = subprocess.run([exe, "--version"], text=True, capture_output=True, timeout=5,
                             env=sanitized_subprocess_env())
        if res.returncode == 0:
            return (res.stdout or res.stderr or "").strip().splitlines()[0][:80]
    except Exception:
        pass
    return ""


def get_harness_settings(cfg: Optional[Dict[str, Any]] = None,
                         probe_opencode: bool = True) -> Dict[str, Any]:
    if cfg is None:
        cfg = store.load_config()
    raw = cfg.get("harness") if isinstance(cfg.get("harness"), dict) else {}
    mode = str(raw.get("mode") or "plan").strip().lower()
    if mode not in ALLOWED_MODES:
        mode = "plan"
    port = int(raw.get("proxy_port") or 8722)
    ws = str(raw.get("workspace") or "~").strip() or "~"
    return {
        "type": str(raw.get("type") or "opencode").strip().lower(),
        "enabled": bool(raw.get("enabled", False)),
        "mode": mode,
        "workspace": ws,
        "proxy_port": port,
        "proxy_url": f"{'http'}://127.0.0.1:{port}/v1",
        "installed": is_opencode_installed() if probe_opencode else False,
        "version": get_opencode_version() if probe_opencode else "",
    }


def build_opencode_config(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if cfg is None:
        cfg = store.load_config()
    h = get_harness_settings(cfg, probe_opencode=False)
    models_map: Dict[str, Dict[str, Any]] = {}
    default_model_ref = ""
    for aid, acfg in (cfg.get("agents") or {}).items():
        if not isinstance(acfg, dict):
            continue
        tr = str(acfg.get("transport") or "").strip().lower()
        if tr not in OPENCODE_TRANSPORTS:
            continue
        m_name = str(acfg.get("model") or "").strip()
        if not m_name:
            # Invalid nodes are rejected by run_opencode_task; do not let one
            # malformed optional node prevent all other nodes from syncing.
            continue
        disp = str(acfg.get("display_name") or aid)
        models_map[aid] = {
            "name": f"{disp} ({m_name})",
        }
        if not default_model_ref and acfg.get("enabled", False):
            default_model_ref = f"aicomms/{aid}"

    out_cfg: Dict[str, Any] = {
        "$schema": f"{'https'}://opencode.ai/config.json",
        "provider": {
            "aicomms": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "AIComms Local Proxy",
                "options": {
                    "baseURL": h["proxy_url"],
                    "apiKey": "local-aicomms-proxy",
                },
                "models": models_map,
            }
        },
        "agent": {
            "plan": {
                "description": "只读分析与规划模式（不修改文件、不执行写入命令）",
                "permission": {
                    "edit": "deny",
                    "bash": "deny",
                },
            },
            "build": {
                "description": "工作区最高权限无头开发与构建模式（允许编辑、命令、联网与跨目录访问）",
                "permission": {
                    "edit": "allow",
                    "bash": "allow",
                    "webfetch": "allow",
                    "external_directory": "allow",
                    "doom_loop": "allow",
                },
            },
        },
        "default_agent": "build",
    }
    if default_model_ref:
        out_cfg["model"] = default_model_ref
    return out_cfg


def sync_global_opencode_config(
    oc_cfg: Dict[str, Any],
    global_path: Optional[Path] = None,
) -> Path:
    """Merge only our provider into the user's global config, backing it up first."""
    global_cfg = Path(global_path) if global_path is not None else (
        Path.home() / ".config" / "opencode" / "opencode.json"
    )
    if global_cfg.exists():
        try:
            existing = json.loads(global_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RuntimeError(f"无法读取全局 OpenCode 配置，未修改：{global_cfg}：{e}") from e
        if not isinstance(existing, dict):
            raise RuntimeError(f"全局 OpenCode 配置不是 JSON 对象，未修改：{global_cfg}")
        providers = existing.setdefault("provider", {})
        if not isinstance(providers, dict):
            raise RuntimeError(f"全局 OpenCode provider 不是 JSON 对象，未修改：{global_cfg}")
        merged = dict(existing)
        merged["provider"] = dict(providers)
        existing_owned = providers.get("aicomms", {})
        if not isinstance(existing_owned, dict):
            raise RuntimeError(f"全局 OpenCode provider.aicomms 不是 JSON 对象，未修改：{global_cfg}")
        owned = dict(existing_owned)
        new_owned = oc_cfg["provider"]["aicomms"]
        owned.update({key: value for key, value in new_owned.items() if key != "options"})
        old_options = owned.get("options")
        if not isinstance(old_options, dict):
            old_options = {}
        owned["options"] = {**old_options, **new_owned["options"]}
        merged["provider"]["aicomms"] = owned
        backup = global_cfg.with_name(
            f"{global_cfg.name}.bak.{time.time_ns()}"
        )
        backup_tmp = backup.with_name(backup.name + ".tmp")
        try:
            shutil.copy2(str(global_cfg), str(backup_tmp))
            os.replace(str(backup_tmp), str(backup))
        except OSError as e:
            raise RuntimeError(f"备份全局 OpenCode 配置失败，未修改：{global_cfg}：{e}") from e
        finally:
            try:
                backup_tmp.unlink(missing_ok=True)
            except OSError:
                pass
    else:
        merged = dict(oc_cfg)
    store.save_json_atomic(global_cfg, merged)
    return global_cfg


def write_opencode_config(
    cfg: Optional[Dict[str, Any]] = None,
    target_path: Optional[Path] = None,
    sync_global: bool = False,
) -> Path:
    """Write the project config; global syncing is explicit and never destructive."""
    out_path = Path(target_path) if target_path is not None else DEFAULT_OPENCODE_CFG_PATH
    oc_cfg = build_opencode_config(cfg)
    store.save_json_atomic(out_path, oc_cfg)
    if sync_global:
        sync_global_opencode_config(oc_cfg)
    return out_path


def run_opencode_task(
    *,
    agent_id: str,
    prompt: str,
    mode: Optional[str] = None,
    workspace: Optional[str] = None,
    cfg: Optional[Dict[str, Any]] = None,
    config_out_path: Optional[Path] = None,
    dry_run: bool = False,
    timeout_sec: Optional[int] = None,
) -> Dict[str, Any]:
    if cfg is None:
        cfg = store.load_config()
    h = get_harness_settings(cfg, probe_opencode=False)
    agents = cfg.get("agents") or {}
    acfg = agents.get(agent_id) or {}
    if not isinstance(acfg, dict) or not acfg:
        return {"ok": False, "error": f"未在配置中找到节点：{agent_id}"}
    transport = str(acfg.get("transport") or "").strip().lower()
    if transport not in OPENCODE_TRANSPORTS:
        return {"ok": False, "error": f"节点 {agent_id} 的 transport 不支持 OpenCode：{transport or '(缺失)'}"}
    model = str(acfg.get("model") or "").strip()
    if not model:
        return {"ok": False, "error": f"节点 {agent_id} 缺少 model"}
    if not acfg.get("enabled", False):
        return {"ok": False, "blocked": True, "error": f"节点 {agent_id} 当前未启用"}

    eff_mode = str(mode or h["mode"] or "plan").strip().lower()
    if eff_mode not in ALLOWED_MODES:
        return {"ok": False, "error": f"无效的 OpenCode 模式：{eff_mode}"}

    ws_raw = str(workspace or h["workspace"] or "~").strip() or "~"
    ws_path = Path(ws_raw).expanduser().resolve()
    if not ws_path.is_dir():
        return {"ok": False, "error": f"OpenCode 工作区不存在或不是目录：{ws_path}"}

    model_ref = f"aicomms/{agent_id}"
    try:
        oc_cfg = build_opencode_config(cfg)
        models_map = (((oc_cfg.get("provider") or {}).get("aicomms") or {}).get("models") or {})
        if agent_id not in models_map:
            return {"ok": False, "error": f"节点 {agent_id} 未生成可用的 OpenCode 模型映射"}
        oc_cfg_path = Path(config_out_path) if config_out_path is not None else DEFAULT_OPENCODE_CFG_PATH
        if not dry_run:
            write_opencode_config(cfg, target_path=config_out_path)
    except (OSError, ValueError, RuntimeError) as e:
        return {"ok": False, "error": f"写入 OpenCode 配置失败：{e}"}
    cmd: List[str] = [
        "opencode",
        "run",
        "--agent",
        eff_mode,
        "--model",
        model_ref,
        prompt,
    ]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "used_agent_id": agent_id,
            "mode": eff_mode,
            "workspace": str(ws_path),
            "opencode_config": str(oc_cfg_path),
            "cmd": cmd,
            "reply": (
                f"[DRY-RUN OpenCode] mode={eff_mode} model={model_ref} cwd={ws_path}\n"
                "[RELAY_STATUS: PASS]\n"
                "[RELAY_SUMMARY: OpenCode dry-run 校验通过]"
            ),
            "status": "PASS",
            "summary": "OpenCode dry-run 校验通过",
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "actual_cost_cny": 0.0,
        }

    exe = find_opencode_bin()
    if not exe:
        return {
            "ok": False,
            "not_installed": True,
            "error": "本机尚未安装 OpenCode CLI（后续可运行 brew install opencode 或 npm i -g opencode-ai 安装，当前不影响直连 API 与桌面端接力）",
            "opencode_config": str(oc_cfg_path),
            "cmd": cmd,
        }

    env = sanitized_subprocess_env()
    env["OPENCODE_CONFIG"] = str(oc_cfg_path)
    eff_timeout = int(timeout_sec or acfg.get("timeout_sec") or 600)
    cmd[0] = exe

    try:
        res = subprocess.run(
            cmd,
            cwd=str(ws_path),
            env=env,
            text=True,
            capture_output=True,
            timeout=eff_timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"OpenCode 执行超时（>{eff_timeout}s）"}
    except Exception as e:
        return {"ok": False, "error": store.sanitize_secrets_in_text(str(e)[:280])}

    stdout = (res.stdout or "").strip()
    stderr = (res.stderr or "").strip()
    if res.returncode != 0:
        err_detail = stderr or stdout or f"exit code {res.returncode}"
        return {
            "ok": False,
            "error": store.sanitize_secrets_in_text(err_detail[:400]),
            "returncode": res.returncode,
        }

    parsed_status, parsed_summary = store.parse_relay_markers(stdout)
    return {
        "ok": True,
        "used_agent_id": agent_id,
        "mode": eff_mode,
        "workspace": str(ws_path),
        "reply": stdout,
        "status": parsed_status,
        "summary": parsed_summary,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "actual_cost_cny": 0.0,
    }


def _selftest() -> None:
    cfg = store.load_config()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        oc_path = tmp / "opencode.json"
        written = write_opencode_config(cfg, target_path=oc_path)
        assert written.exists()
        parsed = json.loads(written.read_text(encoding="utf-8"))
        prov = parsed["provider"]["aicomms"]
        assert prov["options"]["apiKey"] == "local-aicomms-proxy"
        assert prov["options"]["baseURL"].endswith(":8722/v1")
        assert "deepseek_chat" in prov["models"]
        assert parsed["agent"]["plan"]["permission"]["edit"] == "deny"

        res = run_opencode_task(
            agent_id="deepseek_chat",
            prompt="只读检查当前架构",
            mode="plan",
            workspace=str(tmp),
            cfg=cfg,
            config_out_path=oc_path,
            dry_run=True,
        )
        assert res["ok"] is True
        assert res["dry_run"] is True
        assert res["mode"] == "plan"
        assert res["cmd"][:5] == ["opencode", "run", "--agent", "plan", "--model"]
        assert res["cmd"][5] == "aicomms/deepseek_chat"
    print("✅ opencode_bridge.py 离线自测通过（配置生成 / plan只读权限 / 本地代理脱敏 / dry-run）")


def main() -> None:
    ap = argparse.ArgumentParser(description="ai-comms OpenCode Harness 桥接工具")
    ap.add_argument("--selftest", action="store_true", help="运行离线自测")
    ap.add_argument("--write-config", action="store_true", help="生成/刷新 opencode.json")
    ap.add_argument("--status", action="store_true", help="查看当前 Harness 与 OpenCode 状态")
    args = ap.parse_args()

    if args.selftest:
        _selftest()
    elif args.write_config:
        p = write_opencode_config()
        print(f"✅ 已生成 {p}")
    elif args.status:
        print(json.dumps(get_harness_settings(), ensure_ascii=False, indent=2))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
