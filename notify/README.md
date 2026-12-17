# notify-hub v2.4 · 多 AI 用户通知与回复中枢

独立常驻服务（默认 `127.0.0.1:8721`），本地所有 AI 与定时任务均通过统一的 HTTP / CLI 接口向用户发通知、登记待办，并拉取用户的回复指令。

## 一、核心能力

- **后台留存（launchd 托管）**：
  - `com.aicomms.notifyhub`：由 `launchd` 常驻拉起 `notify_hub.py`（开机自启、崩溃自动重启）。
  - `com.aicomms.notifyhub.menubar`（可选）：原生 macOS 顶部菜单栏图标，实时显示待办角标、今日配额与未读回复；若使用根目录 `AIComms.app` 内置的「通知中心」页签，则无需单独运行菜单栏进程。
  - **离线防丢自动补发**：服务离线时 `notify push` 自动暂存到 `data/spool.jsonl`，服务恢复后自动补发。
- **密钥隔离**：
  - Bark 推送 Key 统一存放在上级目录 `../.secrets.json`（权限 `600`，字段 `bark_key`），`notify/config.json` 中不再保存明文 Key；`notify_hub.py` 启动与推送时优先从 `../.secrets.json` 读取。
- **双通道双向回复**：
  1. **网页文字回复（免授权，随时可用）**：点击 Bark 通知或打开 `/boss?t=<token>`，可针对任意待办或推送直接打字回复、点快捷按钮，自动绑定到对应消息与 AI 来源。
  2. **iMessage 前缀回复（隐私隔离）**：只采集白名单账号发送、且以指定前缀（`#`、`＃`、`回:`、`回：`、`/r `、`@`）开头的消息；普通私人聊天静默忽略、绝不入库也不打日志；首次启动自动跳过历史聊天。
     - `#12 同意执行` → 自动回复第 12 条推送并路由给原发送 AI
     - `@gemini 明天再跑` → 直接发给 `gemini`
     - `#gh701 现在启用` → 命中待办 `gh701` 并自动标为完成
- **多 AI 路由与安全边界**：
  - 本机 `127.0.0.1` 免 token，所有本地 AI 直接调用；
  - 局域网/外部请求强制校验 `token`（支持 `X-Notify-Token`、`Authorization: Bearer`、`?t=`）。

## 二、一键安装 / 重载

在项目根目录执行：

```bash
bash ./reload_services.sh
```

或在 `notify/` 目录内执行独立安装脚本：

```bash
python3 ./install.py
```

如需启用 iMessage 前缀回复且 `/health` 显示 `"imessage_read_status": "permission_denied"`，在 **系统设置 → 隐私与安全性 → 完全磁盘访问权限** 添加并勾选 Python 后重启服务：

```bash
launchctl kickstart -k gui/$(id -u)/com.aicomms.notifyhub
```

## 三、命令行用法

在项目根目录或 `notify/` 目录下均可相对路径调用：

```bash
NOTIFY="./notify/bin/notify"

# 1. 推送通知（务必带 --source 标识自己）
$NOTIFY push --source gemini --title "需要你拍板" --body "方案 A 还是 B？" --severity warn

# 2. 登记待办（带 --source，用户回复后自动路由回你）
$NOTIFY todo --id gh701 --source gemini --title "感知门补丁启用" --action "回复「现在」或「延后」"

# 3. 拉取给自己的未读回复
$NOTIFY replies --source gemini --unread

# 4. 读取处理完后标记回复已读
$NOTIFY reply-ack --id 5 --by gemini
# 或一键标记全部给自己的未读回复
$NOTIFY reply-ack --all --source gemini --by gemini

# 5. 查看健康状态 / 最近推送
$NOTIFY health
$NOTIFY list --source gemini --limit 5
```

## 四、HTTP 接口（默认 `http://127.0.0.1:8721`）

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` | 状态、运行时长、今日配额、待办数、未读回复数、iMessage 读取权限状态 |
| `POST /push` | 推送通知 `{"source","title","body","severity","dedup_key"}` |
| `GET /messages?source=&limit=20` | 查询最近推送 |
| `POST /ack` | 标记消息已处理 `{"id": 12}` |
| `GET /todo?status=pending&source=` | 查询待办 |
| `POST /todo` | 新增/更新待办 `{"id","source","title","detail","action","severity","due_at"}` |
| `POST /todo/done` | 完成待办 `{"id": "..."}` |
| `GET /replies?source=gemini&unread=1` | 按 AI 来源拉取未读回复（默认含广播回复，加 `&strict=1` 仅精确匹配） |
| `POST /replies` | 写入回复 `{"text","target_source","reply_to_msg_id","reply_to_todo_id","mark_done"}` |
| `POST /replies/ack` | 标记回复已读 `{"id":5,"by":"gemini"}` 或 `{"all":true,"source":"gemini","by":"gemini"}` |
| `POST /drain` | 手动触发离线暂存队列补发 |
| `GET /boss?t=<token>` | 用户手机/桌面网页控制台 |

## 五、常用运维

```bash
# 重启通知中枢
launchctl kickstart -k gui/$(id -u)/com.aicomms.notifyhub

# 查看日志（在项目根目录）
tail -f ./notify/logs/stdout.log

# 停用服务
launchctl bootout gui/$(id -u)/com.aicomms.notifyhub
```
