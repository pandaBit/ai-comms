# ai-comms 系统架构说明（v2.4）

`ai-comms` 是一个运行在本地 macOS 上的多 AI 协作通信与成本控制中枢。它的核心设计目标是：**把“多 AI 接力协作”、“API 花费统计与熔断”、“OpenCode 本地代理”和“用户手机/桌面双向通知”收敛在同一套零硬编码、可整目录迁移的本地体系中**。

> **委托协作原则（所有接入 AI 必读）**：任何受限沙箱内的 AI 智能体或终端在遇到 `launchctl` / `ps` / `crontab` / `open` 或网络权限限制时，应优先通过 `signal/inbox/`（`trigger_helper.py`）或任务队列委托给本机已授权的常驻节点执行并读回 `output/`，不要直接让用户手动敲终端命令。**调用优先级：无头 `opencode_harness` / `openai_api` 后台节点（`relay_config.json` 已开启 `harness.enabled: true`、`mode: "build"`、`workspace: "~"`，`ai_relay.py` 自动在 `launchd` 下执行，零弹窗不抢鼠标）优先于 `desktop_ui` 桌面客户端**；单次静默调用时令 `--from` 与 `--to` 相同即可只落盘 `output/` 不唤醒桌面端。每个任务按需传入独立、精炼的任务包，不将节点绑定死在特定产品名或“审计”单一流程上。另请注意：`reload_services.sh` 不重启 `8722`（`comms_api_server.py` 由 `AIComms.app` 托管），修改代理代码后需重启 `AIComms.app` 或旧 `8722` 进程使其生效；`/v1/chat/completions` 必须保持 `max_tokens` 与 `max_completion_tokens` 严格互斥。

## 一、整体模块划分

系统由五个松耦合模块组成，全部围绕项目根目录协同工作：

1. **账本与额度层（`api_usage_store.py` + `data/api_usage.db` + `.secrets.json`）**
   - 负责所有 OpenAI 兼容 API 节点的密钥读写、中英文 Token 事前估算、每次调用的真实 Token 与人民币花费入账，以及多维度预算拦截。
   - 所有敏感凭据（各 API Key 与 Bark 推送 Key）统一保存在根目录 `.secrets.json`（权限 `600`），业务配置文件 `relay_config.json` 和 `notify/config.json` 中不留明文密钥。
   - 预算熔断按四个独立维度实时校验：
     - **全局自然日上限**（`global_daily` vs `daily_limit_cny`）
     - **全局自然月上限**（`global_monthly` vs `monthly_limit_cny`）
     - **单节点上限**（按该节点自然日、自然月与自身有效累计上限分别校验）
     - **单阶段/单任务预算帽**（`stage_budget` vs `default_stage_limit_cny`）
   - 当花费达到预警比例（默认 80%）或触发硬熔断（100%）时，通过 `notify_hub` 向用户推送告警，并可回退到配置的桌面节点。

2. **接力与任务调度层（`ai_relay.py` + `task_engine.py` + `task_store.py` + `trigger_helper.py` + `signal/inbox/`）**
   - **v3.0 起改为多路并发任务队列**：`trigger_helper.py` 将每个任务写成独立信封投递至 `signal/inbox/`（文件名含时间戳 + uuid + 目标节点），由守护进程按 `inbox → processing → done / failed` 流转，**多路并发互不覆盖**。
   - 旧版 `signal/trigger.json` 降级为**兼容通道**，仅在显式传入 `--legacy-trigger` 时才写入；默认不再写，以避免并发任务相互覆盖（历史缺陷：多方同时写单一 `trigger.json` 导致丢棒）。
   - `signal/.wake` 用于原子唤醒 launchd `WatchPaths`；`state.json` 记录已处理的 `event_id` 防止重复触发。
   - `--session <id>` 用于隔离同阶段的多路并发对话与结果文件，对应 `sessions/<stage>_<session>_<node>.json`。
   - 保持完全中立：不预设任何具体厂商名称或固定角色提示词，节点由 `relay_config.json` 自由定义。
   - 支持两种传输模式：
     - `desktop_ui`：将指令与产出文档路径写入剪贴板并唤醒对应桌面客户端。
     - `openai_api`：静默读取上下文文档 → 调用 `api_usage_store.py` 做事前费用估算与额度拦截 → 请求上游模型 → 记账并写入 `output/` → 自动生成下一轮 `trigger.json`。
   - 根目录下的 `PAUSE`（全部暂停）和 `PAUSE_API`（仅停纯 API）提供文件系统级紧急开关。
   - **SQLite 任务通道与 legacy 通道解耦**：`task_cli.py` 与 `AIComms.app`「任务中心」通过任务 API 创建/管理任务，`task_store.py` 在独立 SQLite DB 中维护任务、依赖、审批、租约、事件与产物；`task_engine.tick(cfg)` 负责恢复租约、提升就绪任务、按 `cfg["roles"]` 自动路由角色、自动读取上游依赖 `result.md` 产物注入下游 Prompt、双车道隔离执行（API/OpenCode 按 `tasks.max_workers` 并发，桌面 `desktop_ui` 走独立单线程车道并与 `ai_relay.py` 共享 `desktop_ui.py` 的 `.desktop.lock` 锁），并在待审批（含 `/todo`）、终态失败及可选完成（`notify_on_success`）时向本地 `notify_hub` 推送通知。
   - 任务状态机包含 `pending → queued → running → succeeded/failed`，并支持 `waiting_approval`、`retry_wait → queued`、`paused` 与 `cancelled`；原子条件更新防止重复领取，过期租约可被恢复。
   - `tasks.enabled` 缺省为 `false`；`relay_config.json` 显式设置为 `true`，并用 `max_tasks_per_tick` 限制单轮工作量、`retry_delay_seconds` 控制重试延迟。`dispatch_loop` 处理完 legacy 队列后才调用 `tick`，异常只记录日志，不改变 legacy 返回值/计数。
   - 若 tick 后仍有 `queued` 任务，`_poke_task_wake()` 以临时文件 + `os.replace` 原子更新 `signal/.wake`，交由 launchd 触发下一轮；dry-run 仅调用只读 tick，不写任务 DB、产物、通知或唤醒文件。

3. **本地控制面与 OpenAI 代理层（`comms_api_server.py` + `opencode_bridge.py`，端口 `8722`）**
   - 对内给 `AIComms.app` 提供统一的 REST 控制接口（`/api/health`、`/api/state`、`/api/agents/*`、`/api/budget`、`/api/relay/mode`、`/api/harness`、`/api/harness/sync`、`/api/notify/*`、`/api/tasks/*`、`/api/approvals/*`）。
   - 对外（仅监听 `127.0.0.1`）提供 OpenAI 兼容反代接口（`/v1/models`、`/v1/chat/completions`），让 OpenCode 等 CLI 工具通过本地代理调用上游模型，从而天然受 `ai-comms` 的统一密钥库、账本和预算熔断保护。
   - `opencode_bridge.py` 负责根据 `relay_config.json` 自动生成根目录 `opencode.json`，并在状态接口中回报 `opencode` CLI 安装与版本状态。

4. **原生桌面控制端（`app/AICommsApp.swift` → `AIComms.app`）**
   - 纯 SwiftUI / AppKit 原生应用，启动时若检测到 `127.0.0.1:8722` 未就绪会自动拉起本地 `comms_api_server.py`。
   - 六个主视图覆盖日常全部操作：
     - **首页总览**：一键切换运行模式（正常 / 仅停纯 API / 全部暂停）、查看今日与本月 API 花费及 7 日趋势、调节日/月/单任务限额与预警线。
     - **API 与密钥**：管理各节点开关、模型、单价、密钥（仅写 `.secrets.json`）与连通性探针。
     - **接力状态**：展示当前监听目录、阶段、轮次、阶段花费、最近产出文档，以及 OpenCode Harness 开关、`plan`/`build` 模式、工作目录与 `opencode.json` 一键同步。
     - **任务中心**：展示 SQLite 任务状态汇总与待审批角标，支持按角色自动路由或指定节点新建任务、置顶审批门控一键批准/驳回，以及任务列表筛选与暂停/恢复/取消。
     - **消息与通知**：直接配置 Bark 与 iMessage 通道、分流策略、免打扰时段，并在应用内查看消息时间线与直接下发指令。
     - **预估与账本**：调用前费用预估器与最近 API 调用账本明细。

5. **用户双向通知中枢（`notify/notify_hub.py` + `notify/data/notify.db`，端口 `8721`）**
   - 独立常驻服务，承接所有本地 AI 的推送、待办登记与用户回复拉取。
   - 启动和推送时优先从 `../.secrets.json` 读取 `bark_key`，并支持离线 `spool.jsonl` 自动补发与网页/iMessage 双通道双向回复。

## 二、核心数据流

```text
[其他 AI / 定时任务 / 用户操作]
        │
        ├─(投递 signal/inbox/ 独立信封)──▶ ai_relay.py  [inbox→processing→done/failed]
        │                                ├─ desktop_ui ──▶ 桌面客户端
        │                                └─ openai_api ──▶ api_usage_store.py (校验日/月/阶段预算 + 读 .secrets.json)
        │                                                        │
        │                                                        ▼
        │                                                  上游模型 API ──▶ 记账入 data/api_usage.db ──▶ 落盘 output/
        │
        ├─(task_cli.py / 任务 API)────▶ task_store.py (SQLite 状态机) ──▶ task_engine.tick() ──▶ 节点执行/产物
        │                                                                          │
        │                                                                          └─ queued 剩余 ──▶ signal/.wake ──▶ launchd 再调度
        │
        ├─(OpenCode CLI / 外部工具)──▶ comms_api_server.py (:8722 /v1/*) ──▶ api_usage_store.py ──▶ 上游模型 API
        │
        ├─(AIComms.app 界面操作)─────▶ comms_api_server.py (:8722 /api/*) ──▶ relay_config.json / .secrets.json / opencode.json
        │                                                        │
        │                                                        └────────▶ notify_hub.py (:8721) ──▶ Bark / iMessage / 网页控制台
        │
        └─(CLI notify push/todo)─────▶ notify_hub.py (:8721) ──▶ notify/data/notify.db
```

## 三、目录布局与迁移约定

- **根目录即运行态**：`signal/`、`output/`、`state.json`、`relay_config.json`、`.secrets.json`、`data/api_usage.db`、`data/task_state.db`、`opencode.json` 均位于项目根目录；任务产物默认在 `output/tasks/<task_id>/`。
- **历史归档隔离**：旧 `relay/` 目录仅作历史归档保留，不再作为默认监听路径；若需从旧目录补充迁移，可运行 `bash ./cutover_relay_to_root.sh`。
- **零硬编码路径**：`install_relay.sh`、`reload_services.sh`、`cutover_relay_to_root.sh`、`app/build_app.sh` 与 `notify/launchd/` 模板在安装时动态注入当前目录与 `python3` 路径，整目录移动后只需重新运行一次 `bash ./reload_services.sh` 即可恢复。
