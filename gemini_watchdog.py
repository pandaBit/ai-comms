#!/usr/bin/env python3
"""Gemini 接力看护（5 分钟节拍，单实例）。

职责边界（刻意做窄，避免与审计方抢活）：
  * 只做「探测 + 唤醒」，绝不直接给 Gemini 发接力棒，避免重复轮次。
  * 发现「有新产出待终审」或「等 Gemini 但长时间无动静」时，通过既有 relay 管道
    唤醒豆包（desktop_b），由豆包用 GUI 做权威判断（是否生成中/是否卡授权）。
  * 文件级信号为主（git HEAD / 报告 mtime / relay state），不依赖脆弱的 AX 遍历。

用户 2026-12-15 指令：每 5 分钟检查 Gemini 状态并帮助他。
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECTS = ROOT.parent
STATE_F = ROOT / "watchdog_state.json"
STATUS_F = ROOT / "output" / "watchdog_status.md"
LOG_F = ROOT / "watchdog.log"
LOCK_F = ROOT / ".watchdog.lock"

STALL_SECONDS = 600          # 等 Gemini 超过 10 分钟无动静 → 唤醒
WAKE_COOLDOWN = 900          # 两次唤醒至少间隔 15 分钟，避免刷屏
CLAIM_F = ROOT / "audit_claim.json"   # 豆包终审认领标记：认领期间不重复唤醒
CLAIM_TTL = 2700             # 认领有效期 45 分钟，过期自动失效防卡死
REPOS = ["QuantDesk_自动化策略看板", "StrategyResearch_策略研究"]


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    with LOG_F.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    if LOG_F.stat().st_size > 256 * 1024:
        LOG_F.write_text("\n".join(LOG_F.read_text(encoding="utf-8").splitlines()[-200:]) + "\n", encoding="utf-8")


def git_head(repo: Path) -> str:
    try:
        res = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=20,
                             env={k: v for k, v in os.environ.items()
                                  if not k.upper().endswith(("_API_KEY", "_TOKEN", "_SECRET"))})
        if res.returncode == 0:
            return res.stdout.strip()[:12]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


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


def newest_mtime(paths: list[Path]) -> float:
    best = 0.0
    status_path = STATUS_F.resolve()
    for p in paths:
        if not p.exists():
            continue
        try:
            for f in p.rglob("*"):
                try:
                    if f.is_file() and f.resolve() != status_path:
                        best = max(best, f.stat().st_mtime)
                except OSError:
                    continue
        except OSError:
            continue
    return best


def snapshot() -> dict:
    heads = {r: git_head(PROJECTS / r) for r in REPOS}
    reports = newest_mtime([ROOT / "output", Path.home() / "research_out" / "reports"])
    st = {}
    try:
        st = json.loads((ROOT / "state.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"heads": heads, "reports_mtime": reports,
            "last_event_id": st.get("last_event_id", ""),
            "rounds": (st.get("stage_rounds") or {}).get("M3研究侧底座对齐", 0)}


def wake(reason: str, detail: str) -> bool:
    """通过既有 relay 管道唤醒豆包审计方；只在上一棒确已投递后才写信号，避免覆盖待投递的接力棒。"""
    sig = ROOT / "signal" / "trigger.json"
    try:
        cur = json.loads(sig.read_text(encoding="utf-8"))
        st = json.loads((ROOT / "state.json").read_text(encoding="utf-8"))
        if cur.get("event_id") != st.get("last_event_id"):
            log("SKIP wake: 上一棒尚未投递，不覆盖 signal")
            return False
        payload = {
            "event_id": f"{datetime.now():%Y%m%d_%H%M%S}_wd",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "from": "desktop_a", "target": "desktop_b",
            "stage": "Gemini看护", "phase": "request", "round": 1, "status": "ACTIVE",
            "doc_path": str(STATUS_F),
            "summary": (f"{reason}（{datetime.now():%H:%M}）。{detail} "
                        "请用 omni_device_use 核查 Gemini 真实状态：正在生成则不打断只记录；"
                        "卡命令授权弹窗则按安全边界处理或推用户；空闲有新产出则立即独立终审并 relay 回 desktop_a；"
                        "空闲无产出则发续跑提醒点明 J-19~J-22。不要新建看门狗定时任务。"),
        }
        tmp = sig.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(sig)
        log(f"WAKE -> desktop_b: {reason}")
        return True
    except Exception as e:
        log(f"WAKE failed: {e}")
        return False


def main() -> None:
    LOCK_F.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_F.open("w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # 已有实例在跑，单实例保障
        now = time.time()
        prev = {}
        if STATE_F.exists():
            try:
                prev = json.loads(STATE_F.read_text(encoding="utf-8"))
            except Exception:
                prev = {}
        cur = snapshot()
        prev_heads = prev.get("heads") if isinstance(prev.get("heads"), dict) else {}
        # A failed git probe returns ""; it is unknown, not a new commit.
        changed = any(head and head != prev_heads.get(repo)
                      for repo, head in cur["heads"].items()) \
            or (cur["reports_mtime"] > float(prev.get("reports_mtime", 0)) + 1) \
            or (cur["last_event_id"] != prev.get("last_event_id", ""))
        if changed or not prev:
            last_progress = now
        else:
            last_progress = float(prev.get("last_progress", now))
        idle = now - last_progress

        # 谁在等谁：最后一棒由豆包(desktop_b)发出 → 正在等 Gemini
        waiting_gemini = False
        try:
            waiting_gemini = json.loads((ROOT / "signal" / "trigger.json").read_text(encoding="utf-8")).get("from") == "desktop_b"
        except Exception:
            pass

        action = "无变化，仅记录"
        last_wake = float(prev.get("last_wake", 0))
        pending = ROOT / "pending_baton.json"
        # 豆包已认领本轮终审 → 不再重复唤醒（避免审到一半被叫醒复审同一份）
        claimed = False
        try:
            c = json.loads(CLAIM_F.read_text(encoding="utf-8"))
            claimed = (now - float(c.get("ts", 0)) < CLAIM_TTL) and int(c.get("round", -1)) == int(cur["rounds"])
        except Exception:
            pass
        if claimed:
            action = "豆包已认领本轮终审，跳过唤醒"
        elif pending.exists() and idle >= 180 and now - last_wake >= WAKE_COOLDOWN:
            # 有待发接力棒且对方已静默 3 分钟：唤醒豆包做 GUI 权威判空闲后再发，绝不代发。
            if wake("有待发终审接力棒且 Gemini 疑似已空闲", f"pending_baton.json 已就绪，静默 {int(idle // 60)} 分钟；核实空闲后立即发棒，正在生成则继续等"):
                last_wake = now
                action = "已唤醒豆包发棒"
        elif waiting_gemini and idle >= STALL_SECONDS and now - last_wake >= WAKE_COOLDOWN:
            if wake("Gemini 疑似停滞或卡在授权弹窗", f"已 {int(idle // 60)} 分钟无新 commit / 新报告 / 新接力事件"):
                last_wake = now
                action = "已唤醒豆包核查"
        elif cur["last_event_id"] != prev.get("last_event_id") and not waiting_gemini and now - last_wake >= WAKE_COOLDOWN:
            if wake("Gemini 已回传新一轮结果，待终审", f"轮次计数 {cur['rounds']}"):
                last_wake = now
                action = "已唤醒豆包终审"

        write_text_atomic(STATE_F, json.dumps(
            {**cur, "last_progress": last_progress, "last_wake": last_wake},
            ensure_ascii=False, indent=2) + "\n")
        STATUS_F.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(STATUS_F,
            f"# Gemini 接力看护状态\n\n"
            f"- 更新时间：{datetime.now():%Y-%m-%d %H:%M:%S}\n"
            f"- 阶段：M3研究侧底座对齐（当前轮次计数 {cur['rounds']}）\n"
            f"- 等待方：{'等 Gemini 返工（详见最新接力棒）' if waiting_gemini else '等豆包终审'}\n"
            f"- 无进展时长：{int(idle // 60)} 分钟\n"
            f"- 本轮动作：{action}\n"
            f"- QuantDesk HEAD：{cur['heads'].get(REPOS[0], '')}\n"
            f"- StrategyResearch HEAD：{cur['heads'].get(REPOS[1], '')}\n"
            f"- 最近接力事件：{cur['last_event_id']}\n\n"
            f"节拍 5 分钟；仅探测与唤醒，不直接给 Gemini 发棒。GUI 权威判断由豆包执行。\n")
        log(f"tick idle={int(idle)}s waiting_gemini={waiting_gemini} action={action}")


if __name__ == "__main__":
    main()