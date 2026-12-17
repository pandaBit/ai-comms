#!/usr/bin/env python3
"""notify-hub · 用户待办与消息回复网页 UI（移动端优先 v2.1）"""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _js_literal(val: Any) -> str:
    raw = json.dumps(str(val or ""), ensure_ascii=True)
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _js_string(val: Any) -> str:
    """JSON 字符串 + HTML 属性转义，阻止引号和 </script> 逃逸。"""
    return html.escape(_js_literal(val), quote=True)


def render_boss_page(
    todos: List[Dict[str, Any]],
    msgs: List[Dict[str, Any]],
    replies: List[Dict[str, Any]],
    health: Dict[str, Any],
    token: str,
    prefixes: List[str],
) -> str:
    routing = health.get("routing") or {}
    active_agent = str(routing.get("active_default_agent") or "doubao")
    active_disp = str(routing.get("active_default_display") or active_agent)
    active_chat = str(routing.get("active_chat_title") or "").strip()
    active_label = f"{active_disp} · {active_chat}" if active_chat else active_disp
    dispatch_on = bool(routing.get("dispatch_enabled", False))
    agents_map: Dict[str, Any] = routing.get("agents") or {}

    sources = sorted({
        str(m.get("source") or "").strip()
        for m in msgs
        if str(m.get("source") or "").strip()
    } | {
        str(t.get("source") or "").strip()
        for t in todos
        if str(t.get("source") or "").strip()
    } | set(agents_map.keys()) | {"gemini", "doubao", "checker"})

    source_options = [f'<option value="">当前默认（{_esc(active_label)}）</option>'] + [
        f'<option value="{_esc(s)}">{_esc(s)}</option>' for s in sources
    ]

    agent_btns: List[str] = []
    for name, info in agents_map.items():
        disp = str(info.get("display_name") or name)
        is_def = name == active_agent
        cls = "secondary" if is_def else "ghost"
        mark = " ✓" if is_def else ""
        en_tag = "自动" if (info.get("enabled") and info.get("ready")) else "仅入库"
        agent_btns.append(
            f'<button type="button" class="{cls}" onclick="setDefaultAgent({_js_string(name)})">'
            f'{_esc(disp)}{mark}（{en_tag}）</button>'
        )

    toggle_cls = "secondary" if dispatch_on else "ghost"
    toggle_label = "自动调用：开" if dispatch_on else "自动调用：关"
    routing_card = f"""
    <div class="card routing-card">
      <div class="meta">
        <span class="badge src">默认目标：{_esc(active_label)}</span>
        <span class="badge {'st-acked' if dispatch_on else 'st-queued'}">{toggle_label}</span>
        <span class="time">谁发消息自动切给谁 · 可用 @d / @g 切换</span>
      </div>
      <div class="btns">
        {''.join(agent_btns)}
        <button type="button" class="{toggle_cls}" onclick="toggleDispatch({'false' if dispatch_on else 'true'})">{toggle_label}</button>
      </div>
    </div>"""

    im_status = str(health.get("imessage_read_status") or "disabled")
    im_banner = ""
    if im_status == "permission_denied":
        im_banner = (
            '<div class="banner warn">'
            '<b>iMessage 回复读取待授权</b>：网页端文字回复已可直接用；'
            '如需用 iMessage 回复，请到「系统设置 → 隐私与安全性 → 完全磁盘访问权限」勾选 Python 后重启服务。'
            '</div>'
        )
    elif im_status == "ok":
        im_banner = (
            '<div class="banner ok">'
            '<b>双通道就绪</b>：手机直接回复默认送给 <b>' + _esc(active_label) + '</b>，'
            '临时指定用 <code>@节点别名 内容</code>（兼容已有 <code>@d</code> / <code>@g</code>）。'
            '</div>'
        )

    todo_cards: List[str] = []
    for t in todos:
        tid = str(t.get("id") or "")
        src = str(t.get("source") or "system")
        sev = str(t.get("severity") or "warn")
        action_html = f'<div class="a">→ {_esc(t.get("action"))}</div>' if t.get("action") else ""
        detail_html = f'<div class="d">{_esc(t.get("detail"))}</div>' if t.get("detail") else ""
        todo_cards.append(f"""
        <div class="card sev-{_esc(sev)}" data-todo="{_esc(tid)}">
          <div class="meta">
            <span class="badge src">{_esc(src)}</span>
            <span class="badge id">#{_esc(tid)}</span>
            <span class="time">{_esc(str(t.get('created_at') or '')[5:16])}</span>
          </div>
          <div class="t">{_esc(t.get('title'))}</div>
          {detail_html}
          {action_html}
          <div class="reply-box">
            <input type="text" id="todo-inp-{_esc(tid)}" placeholder="输入回复内容给 {_esc(src)}（可选）..." />
            <div class="chips">
              <button type="button" class="chip" onclick="fillAndSendTodo({_js_string(tid)},{_js_string(src)},'同意，按方案执行',true)">同意执行</button>
              <button type="button" class="chip" onclick="fillAndSendTodo({_js_string(tid)},{_js_string(src)},'先延后处理',false)">先延后</button>
            </div>
            <div class="btns">
              <button type="button" onclick="replyTodo({_js_string(tid)},{_js_string(src)},true)">回复并完成</button>
              <button type="button" class="secondary" onclick="replyTodo({_js_string(tid)},{_js_string(src)},false)">仅回复</button>
              <button type="button" class="ghost" onclick="actTodo({_js_string(tid)},'done')">直接完成</button>
              <button type="button" class="ghost" onclick="actTodo({_js_string(tid)},'park')">搁置</button>
            </div>
          </div>
        </div>""")

    msg_cards: List[str] = []
    for m in msgs:
        mid = int(m.get("id") or 0)
        src = str(m.get("source") or "unknown")
        ctitle = str(m.get("chat_title") or "").strip()
        ctitle_badge = f'<span class="badge">{_esc(ctitle)}</span>' if ctitle else ""
        status = str(m.get("status") or "")
        body_text = str(m.get("body") or "")
        msg_cards.append(f"""
        <div class="card msg-card">
          <div class="meta">
            <span class="badge src">{_esc(src)}</span>
            {ctitle_badge}
            <span class="badge id">#{mid}</span>
            <span class="badge st-{_esc(status)}">{_esc(status)}</span>
            <span class="time">{_esc(str(m.get('created_at') or '')[5:16])}</span>
          </div>
          <div class="t">{_esc(m.get('title'))}</div>
          <div class="d">{_esc(body_text)}</div>
          <div class="reply-inline">
            <input type="text" id="msg-inp-{mid}" placeholder="直接回复 #{mid} 给 {_esc(src)}..." />
            <button type="button" onclick="replyMsg({mid},{_js_string(src)})">回复</button>
          </div>
        </div>""")

    reply_items: List[str] = []
    for r in replies:
        ch = str(r.get("channel") or "imessage")
        tsrc = str(r.get("target_source") or "全部")
        tchat = str(r.get("target_chat_title") or "").strip()
        tchat_badge = f'<span class="badge">{_esc(tchat)}</span>' if tchat else ""
        handled = int(r.get("handled") or 0)
        acked_by = str(r.get("acked_by") or "")
        read_badge = (
            f'<span class="badge st-acked">已处理{_esc(" · " + acked_by if acked_by else "")}</span>'
            if handled
            else '<span class="badge st-queued">待 AI 读取</span>'
        )
        ref = ""
        if r.get("reply_to_msg_id"):
            ref += f' <span class="badge id">回 #{int(r["reply_to_msg_id"])}</span>'
        if r.get("reply_to_todo_id"):
            ref += f' <span class="badge id">待办 {_esc(r["reply_to_todo_id"])}</span>'
        reply_items.append(f"""
        <div class="reply-row">
          <div class="meta">
            <span class="badge ch-{_esc(ch)}">{_esc(ch)}</span>
            <span class="badge src">→ {_esc(tsrc)}</span>
            {tchat_badge}
            {ref}
            {read_badge}
            <span class="time">{_esc(str(r.get('sent_at') or '')[5:16])}</span>
          </div>
          <div class="rtext">{_esc(r.get('text'))}</div>
        </div>""")

    token_js = _js_literal(token)
    sent_today = int(health.get("sent_today") or 0)
    daily_cap = int(health.get("daily_cap") or 12)
    unread_replies = int(health.get("unread_replies") or 0)
    active_waits = int(health.get("active_waits") or 0)

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>NotifyHub · 用户控制台</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f6f7f9;
  --card: #ffffff;
  --border: #e2e5ea;
  --text: #14171a;
  --muted: #657786;
  --accent: #111827;
  --accent-fg: #ffffff;
  --chip-bg: #eef2f6;
  --ok-bg: #ecfdf5;
  --ok-fg: #065f46;
  --warn-bg: #fffbeb;
  --warn-fg: #92400e;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0f1115;
    --card: #181b22;
    --border: #2a2f3a;
    --text: #f3f4f6;
    --muted: #9ca3af;
    --accent: #f3f4f6;
    --accent-fg: #111827;
    --chip-bg: #252a35;
    --ok-bg: #064e3b;
    --ok-fg: #a7f3d0;
    --warn-bg: #451a03;
    --warn-fg: #fde68a;
  }}
}}
* {{ box-sizing: border-box; }}
body {{
  font: 15px/1.55 -apple-system, BlinkMacSystemFont, "PingFang SC", "SF Pro Text", sans-serif;
  margin: 0;
  padding: 16px;
  background: var(--bg);
  color: var(--text);
}}
.wrap {{ max-width: 720px; margin: 0 auto 48px; }}
header {{
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}}
h1 {{ font-size: 20px; margin: 0; }}
h2 {{ font-size: 16px; margin: 22px 0 10px; }}
.stats {{ font-size: 13px; color: var(--muted); }}
.banner {{
  font-size: 13px;
  padding: 10px 12px;
  border-radius: 10px;
  margin-bottom: 14px;
}}
.banner.ok {{ background: var(--ok-bg); color: var(--ok-fg); }}
.banner.warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
.card {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 14px;
  margin-bottom: 12px;
}}
.card.sev-urgent {{ border-left: 4px solid #ef4444; }}
.card.sev-warn {{ border-left: 4px solid #f59e0b; }}
.meta {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
  font-size: 12px;
}}
.time {{ color: var(--muted); margin-left: auto; }}
.badge {{
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: var(--chip-bg);
  color: var(--text);
}}
.badge.src {{ background: #dbeafe; color: #1e40af; }}
.badge.ch-web {{ background: #e0e7ff; color: #3730a3; }}
.badge.ch-imessage {{ background: #dcfce7; color: #166534; }}
.badge.st-acked {{ background: #dcfce7; color: #166534; }}
.badge.st-queued {{ background: #fef3c7; color: #92400e; }}
.badge.st-failed {{ background: #fee2e2; color: #991b1b; }}
.t {{ font-weight: 600; font-size: 15px; }}
.d {{ color: var(--muted); font-size: 14px; margin-top: 6px; white-space: pre-wrap; word-break: break-word; }}
.a {{ color: #059669; font-size: 13px; margin-top: 6px; font-weight: 500; }}
.reply-box {{ margin-top: 10px; }}
input[type=text], select {{
  width: 100%;
  font: inherit;
  padding: 9px 11px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--text);
}}
.reply-inline {{
  display: flex;
  gap: 8px;
  margin-top: 10px;
}}
.reply-inline input {{ flex: 1; }}
.chips {{ display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }}
.btns {{ display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }}
button {{
  font: inherit;
  font-size: 13px;
  padding: 7px 13px;
  border-radius: 9px;
  border: none;
  background: var(--accent);
  color: var(--accent-fg);
  cursor: pointer;
  white-space: nowrap;
}}
button.secondary {{ background: #2563eb; color: #fff; }}
button.ghost {{ background: var(--chip-bg); color: var(--text); }}
button.chip {{ background: var(--chip-bg); color: var(--text); font-size: 12px; padding: 4px 10px; }}
.reply-row {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 8px;
}}
.rtext {{ font-size: 14px; white-space: pre-wrap; }}
.empty {{ color: var(--muted); font-size: 14px; padding: 8px 2px; }}
.quick-send {{ display: flex; flex-direction: column; gap: 8px; }}
.quick-row {{ display: flex; gap: 8px; }}
.quick-row select {{ width: 165px; flex-shrink: 0; }}
.toast {{
  position: fixed;
  bottom: 20px;
  left: 50%;
  transform: translateX(-50%);
  background: #111827;
  color: #fff;
  padding: 9px 16px;
  border-radius: 999px;
  font-size: 13px;
  display: none;
  z-index: 99;
}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>NotifyHub 用户控制台</h1>
    <div class="stats">今日推送 {sent_today}/{daily_cap} · 待读回复 {unread_replies}{f' · 等待回复 {active_waits}' if active_waits else ''}</div>
  </header>
  {im_banner}
  {routing_card}

  <h2>待你拍板（{len(todos)}）</h2>
  {''.join(todo_cards) or '<div class="empty">当前没有待拍板事项。</div>'}

  <h2>发一条新指令 / 回复给 AI</h2>
  <div class="card quick-send">
    <div class="quick-row">
      <select id="global-src">{''.join(source_options)}</select>
      <input type="text" id="global-inp" placeholder="直接发给 {_esc(active_label)}，或输入 @d / @g 指定..." />
      <button type="button" onclick="sendGlobalReply()">发送</button>
    </div>
  </div>

  <h2>最近推送（{len(msgs)}）</h2>
  {''.join(msg_cards) or '<div class="empty">暂无推送记录。</div>'}

  <h2>最近回复（{len(replies)}）</h2>
  {''.join(reply_items) or '<div class="empty">暂无回复记录。</div>'}
</div>
<div class="toast" id="toast"></div>
<script>
const TOKEN = {token_js};

function toast(msg) {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  setTimeout(() => {{ el.style.display = 'none'; }}, 2200);
}}

async function postJson(path, body) {{
  const r = await fetch(path, {{
    method: 'POST',
    headers: {{
      'Content-Type': 'application/json',
      'X-Notify-Token': TOKEN
    }},
    body: JSON.stringify(Object.assign({{ t: TOKEN }}, body))
  }});
  const j = await r.json();
  if (!r.ok || !j.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}}

async function setDefaultAgent(agent) {{
  try {{
    await postJson('/routing', {{ default_agent: agent }});
    toast('默认 AI 已切换为 ' + agent);
    setTimeout(() => location.reload(), 300);
  }} catch (e) {{ alert(e.message); }}
}}

async function toggleDispatch(flag) {{
  try {{
    await postJson('/routing', {{ dispatch_enabled: flag }});
    toast(flag ? '已开启自动调用' : '已关闭自动调用');
    setTimeout(() => location.reload(), 300);
  }} catch (e) {{ alert(e.message); }}
}}

async function actTodo(id, act) {{
  try {{
    await postJson('/boss/act', {{ id, act }});
    location.reload();
  }} catch (e) {{ alert(e.message); }}
}}

async function replyTodo(id, source, markDone) {{
  const inp = document.getElementById('todo-inp-' + id);
  const text = (inp ? inp.value : '').trim();
  if (!text && !markDone) {{
    toast('请先输入回复内容');
    return;
  }}
  try {{
    await postJson('/boss/reply', {{
      text: text || '已处理',
      target_source: source,
      reply_to_todo_id: id,
      mark_done: markDone
    }});
    toast('已发送回复');
    setTimeout(() => location.reload(), 400);
  }} catch (e) {{ alert(e.message); }}
}}

async function fillAndSendTodo(id, source, text, markDone) {{
  const inp = document.getElementById('todo-inp-' + id);
  if (inp) inp.value = text;
  await replyTodo(id, source, markDone);
}}

async function replyMsg(msgId, source) {{
  const inp = document.getElementById('msg-inp-' + msgId);
  const text = (inp ? inp.value : '').trim();
  if (!text) {{
    toast('请先输入回复内容');
    return;
  }}
  try {{
    await postJson('/boss/reply', {{
      text,
      target_source: source,
      reply_to_msg_id: msgId
    }});
    toast('已回复给 ' + source);
    setTimeout(() => location.reload(), 400);
  }} catch (e) {{ alert(e.message); }}
}}

async function sendGlobalReply() {{
  const src = document.getElementById('global-src').value;
  const inp = document.getElementById('global-inp');
  const text = inp.value.trim();
  if (!text) {{
    toast('请先输入内容');
    return;
  }}
  try {{
    const j = await postJson('/boss/reply', {{
      text,
      target_source: src
    }});
    inp.value = '';
    if (j.switched_default) {{
      toast('默认 AI 已切换为 ' + (j.display_name || j.switched_default));
      setTimeout(() => location.reload(), 300);
      return;
    }}
    toast(j.dispatched ? '已触发 ' + j.target_source + ' 自动处理' : '已发送到 ' + j.target_source + ' 队列');
    setTimeout(() => location.reload(), 400);
  }} catch (e) {{ alert(e.message); }}
}}
</script>
</body>
</html>"""
