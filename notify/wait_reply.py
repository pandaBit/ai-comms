#!/usr/bin/env python3
"""挂机等用户回复（开场先喊一声 + 定点俏皮提醒 + 递增间隔 + 自动挂起）。

用户定的规矩：
  1. 一开始就把问题推过去（不要等 5 分钟才发第一条）；
  2. 第 1 轮 5 分钟到点再确认一次「还没回」；
  3. 之后可以俏皮地重复提醒（5/10/20/30/40/50 分钟）；
  4. 每轮扫描间隔 +3 秒（3 → 6 → 9 → …）；
  5. 满 10 轮（约 50 分钟）仍无回复 → 挂起并登记待办；
  6. 每条消息标题都带项目对话名称，用户一眼知道是哪儿的消息。

用法：
    wait_reply.py --source doubao --label 技术开发 \
        --ask-title "感知门补丁现在启用还是延后？" --ask-body "回「现在」或「延后」"
自测：
    wait_reply.py --rounds 2 --round-sec 5 --interval 1 --step 1
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "http://127.0.0.1:8721"
BJT = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "wait_state.json"

# 到这些轮次结束时提醒（轮次 1 = 5 分钟）
REMIND_ROUNDS = {1, 2, 4, 6, 8, 10}

TEASES = [
    "还在等，已经 {mins} 分钟。",
    "第 {mins} 分钟，仍在等。",
    "已等 {mins} 分钟，等你回复。",
    "提醒一次：{mins} 分钟了，还在等。",
    "已过 {mins} 分钟，仍未收到回复。",
    "最后一次提醒前：已等 {mins} 分钟。",
]


def stamp() -> str:
    return datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")


def _get(path: str, params: dict) -> dict:
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=8) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))


def _post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))


def write_state(**kw) -> None:
    data: dict = {}
    if STATE.exists():
        try:
            data = json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data.update(kw)
    data["updated_at"] = stamp()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def push(source: str, label: str, title: str, body: str, severity: str = "warn", dedup: str = "") -> None:
    head = f"【{label}】{title}" if label else title
    try:
        _post("/push", {
            "source": source,
            "title": head,
            "body": body,
            "severity": severity,
            "dedup_key": dedup or f"wait-{int(time.time())}",
        })
        print(f"[{stamp()}] 已推送：{head}", flush=True)
    except Exception as e:
        print(f"[{stamp()}] 推送失败 {e}", file=sys.stderr, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="doubao")
    ap.add_argument("--label", default="技术开发", help="项目对话名称，会加在每条消息标题前")
    ap.add_argument("--rounds", type=int, default=10, help="最多等几轮")
    ap.add_argument("--round-sec", type=int, default=300, help="每轮多少秒")
    ap.add_argument("--interval", type=float, default=3.0, help="首轮扫描间隔")
    ap.add_argument("--step", type=float, default=3.0, help="每轮间隔增加多少秒")
    ap.add_argument("--ask-title", default="", help="开场就问的问题（留空则不发开场消息）")
    ap.add_argument("--ask-body", default="", help="开场消息正文")
    ap.add_argument("--no-ask", action="store_true", help="不发开场消息（我自己已经发过）")
    ap.add_argument("--since-id", type=int, default=0)
    args = ap.parse_args()

    since = int(args.since_id or 0)
    if not since:
        try:
            latest = _get("/replies", {"limit": 1})
            items = latest.get("items") or []
            since = int(items[0]["id"]) if items else 0
        except Exception as e:
            # 没有可靠基线时，0 会把全部历史未读误认为本轮新回复。
            print(f"[{stamp()}] 无法获取回复基线，停止等待：{e}", file=sys.stderr, flush=True)
            return 2

    write_state(status="waiting", source=args.source, label=args.label, round=0,
                rounds=args.rounds, interval=args.interval, since_id=since,
                started_at=stamp(), result="")

    # 1) 开场就喊，不等 5 分钟
    if not args.no_ask and args.ask_title:
        push(args.source, args.label, args.ask_title,
             (args.ask_body or "回一句我就接着干。"),
             severity="warn", dedup=f"ask-{int(time.time())}")

    print(f"[{stamp()}] 开始挂机：{args.rounds} 轮 × {args.round_sec}s，间隔 {args.interval}s→+{args.step}s", flush=True)

    for rnd in range(1, args.rounds + 1):
        interval = args.interval + (rnd - 1) * args.step
        round_end = time.time() + args.round_sec
        write_state(round=rnd, interval=interval)
        print(f"[{stamp()}] 第 {rnd}/{args.rounds} 轮，间隔 {interval}s", flush=True)

        while time.time() < round_end:
            try:
                data = _get("/replies", {
                    "source": args.source, "unread": 1, "limit": 5, "since_id": since,
                })
                items = [it for it in (data.get("items") or []) if int(it.get("id") or 0) > since]
                if items:
                    consumed_ids = [int(it["id"]) for it in items]
                    text = " / ".join(f"#{it.get('id')} {it.get('text')}" for it in items)
                    print(f"[{stamp()}] 收到回复：{text}", flush=True)
                    try:
                        _post("/replies/ack", {"ids": consumed_ids, "source": args.source, "by": args.source})
                    except Exception:
                        pass
                    write_state(status="got", result=text, since_id=max(consumed_ids))
                    push(args.source, args.label, "收到，我接着办",
                         f"您说的是：{text}。这条我记下了，不用再回。", severity="info",
                         dedup=f"got-{int(time.time())}")
                    return 0
            except Exception as e:
                print(f"[{stamp()}] 查询失败 {type(e).__name__}", file=sys.stderr, flush=True)
            time.sleep(max(1.0, min(interval, round_end - time.time())))

        if rnd in REMIND_ROUNDS and rnd < args.rounds:
            mins = rnd * args.round_sec // 60
            tease = TEASES[(rnd // 2) % len(TEASES)].format(mins=mins)
            push(args.source, args.label, f"还在等你（{mins}分钟）",
                 tease,
                 severity="warn", dedup=f"remind-{rnd}-{int(time.time())}")

    print(f"[{stamp()}] 等满 {args.rounds} 轮仍无回复，挂起", flush=True)
    push(args.source, args.label, "先撤了，事情我记着",
         f"等了 {args.rounds * args.round_sec // 60} 分钟没等到回复，我先挂起。"
         f"您什么时候回一句，我立刻接着办。", severity="info",
         dedup=f"timeout-{int(time.time())}")
    try:
        _post("/todo", {
            "id": f"wait-{int(time.time())}",
            "source": args.source,
            "title": f"{args.label}：挂机等待超时，仍需回复",
            "detail": f"等了 {args.rounds * args.round_sec // 60} 分钟无回复，下次对话先提醒用户。",
            "action": "回复即可",
            "severity": "info",
        })
    except Exception:
        pass
    write_state(status="timeout", result="timeout")
    return 3


if __name__ == "__main__":
    sys.exit(main())
