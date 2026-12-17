<div align="center">
  <img src="docs/assets/icon.gif" width="128" height="128" alt="AIComms Animated App Icon" />

  <h1>AIComms</h1>
  <p><strong>本地优先的多 AI 协作中枢、API 额度看板与原生 macOS 控制台</strong></p>
  <p>
    <code>License: MIT</code> ·
    <code>macOS 13+ (arm64)</code> ·
    <code>Python 3.9+ (Zero Deps)</code> ·
    <code>零 API 桌面双端互调</code>
  </p>
  <p>
    <a href="#核心亮点">核心亮点</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#快速开始3-分钟跑起来">快速开始</a> ·
    <a href="#macos-权限说明">权限说明</a> ·
    <a href="#安全与隐私">安全与隐私</a>
  </p>
</div>

**AIComms** 把「零 API 桌面双端接力」「多平台 API 花费统计与熔断」「OpenCode 本地代理」和「原生 macOS 桌面控制台」收敛进一套零第三方 Python 依赖的本地工具里。支持任意 OpenAI 兼容接口（DeepSeek、火山方舟、百炼、硅基流动、智谱、Ollama 等）与桌面 AI 客户端混合协作，所有数据与密钥只留在你的 Mac 本地。

## 核心亮点

- **零 API 桌面双端互调（纯客户端来回接力）**：**不用花一分钱 API 额度、不用填 Key**，就能让两个桌面 AI 客户端直接“互相喊话、轮流干活”——比如让客户端 A 写方案、自动把结果递给客户端 B 挑刺复核，再把意见传回客户端 A 改到满意为止。底层通过 `desktop_ui.py` + `.desktop.lock` 串行互斥与本地信号队列完成，两个窗口稳稳接力不打架，也可以随时和纯 API 节点混编协作。
- **原生 macOS 控制端（`AIComms.app`，SwiftUI + AppKit）**：
  - **首页总览**：运行模式切换（正常 / 仅停纯 API / 全部暂停）、今日与本月花费、全局预算与熔断。
  - **会呼吸的可爱图标 & 动态图表**：菜单栏和 Dock 住着一只会“喘气”的小家伙 **`( · · )`**，忙起来跟着轻轻呼吸；首页的近 7 日花费柱状图和「模型花费 / 平均延迟」对比图会随着真实调用实时长高、秒切维度，谁是“花钱大户”谁是“慢吞吞”一眼抓现行～
  - **API 与密钥**：密钥独立隔离于 `.secrets.json`（`0600` 权限）；每张卡片内嵌累计用量进度条、自定义上限、**原生 AppKit 120fps 警报线滑块**（快超支会自动变黄变红提醒你收手）；支持 `手动`（拖拽排序 + 弹簧动画）/ `按次数` / `按花费` / `按占比` 一键切换。
  - **任务中心**：SQLite 异步任务队列、依赖自动传递、角色自动路由、人工审批门控、定时计划与工作流模板。
  - **统一通知中心**：支持 Bark / iMessage 推送、分级分流与夜间勿扰（默认全部监听 `127.0.0.1`）。
- **OpenAI 兼容本地代理（`127.0.0.1:8722`）**：可无缝对接 OpenCode 等无头 Agent 工具，自动注入真实 Key、记账并按规则触发预算熔断与故障降级。
- **双车道调度引擎（`task_engine.py`）**：API / OpenCode 车道多线程并发执行，桌面 UI 车道通过 `.desktop.lock` 串行互斥，互不阻塞。

## 界面预览

> 截图位已预留：为保护隐私，请先对界面中的 API 节点名称、真实金额、联系方式或聊天记录打码后，将截图放入 `docs/assets/`（如 `overview.png`、`apis.png`），再取消下面对应图片标签的注释即可在 GitHub 自动展示。

<!--
<div align="center">
  <img src="docs/assets/overview.png" width="48%" alt="AIComms 首页总览与动态图表" />
  <img src="docs/assets/apis.png" width="48%" alt="AIComms API 与密钥及 120fps 警报滑块" />
</div>
-->

## 快速开始（3 分钟跑起来）

### 前置环境
- **macOS 13+**（Apple Silicon `arm64`，编译 `AIComms.app` 需要 Xcode Command Line Tools：`xcode-select --install`）
- **Python 3.9+**（推荐 3.12，运行期仅使用标准库）

### 1. 准备配置与密钥
```bash
cp relay_config.example.json relay_config.json
python3 ./api_usage_store.py set-key --agent deepseek_chat --key "YOUR_API_KEY" --enable
```

### 2. 编译并启动原生 macOS 客户端
```bash
bash ./app/build_app.sh
open ./AIComms.app
```

### 3. 安装后台接力守护进程（可选）
```bash
bash ./install_relay.sh
```
> 守护进程同时使用 `WatchPaths` 秒级唤醒和 `StartInterval: 10` 兜底轮询，确保异步任务不会因漏信号而卡死。

## macOS 权限说明

- **仅使用纯 API 节点与预算看板**：无需任何额外系统权限。
- **使用桌面 UI 自动投递**：需在「系统设置 → 隐私与安全性 → 辅助功能」授权。
- **使用 iMessage 回信监听**：需在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」授权。

## 目录结构

| 文件 / 目录 | 说明 |
| :--- | :--- |
| `docs/assets/icon.png` | 原生应用图标（`( · · )` 呼吸小家伙） |
| `app/AICommsApp.swift` | 原生 macOS SwiftUI + AppKit 控制端源码 |
| `app/build_app.sh` | 一键编译打包 `AIComms.app` |
| `relay_config.example.json` | 脱敏配置模板（复制为 `relay_config.json` 后使用） |
| `ai_relay.py` | 接力引擎入口（兼容 `signal/inbox/` 与 SQLite 任务调度） |
| `comms_api_server.py` | 本地控制面与 OpenAI 兼容代理（`127.0.0.1:8722`） |
| `api_usage_store.py` | 密钥隔离（`0600`）、Token 预估、SQLite 账本与预算熔断 |
| `task_store.py` / `task_engine.py` | SQLite 状态机与双车道依赖感知调度器 |
| `task_cli.py` | 任务队列与审批命令行客户端 |
| `opencode_bridge.py` / `sync_registry.py` | OpenCode 配置生成与注册表同步 |
| `notify/` | 通知中枢（Bark / iMessage 分流与勿扰，`127.0.0.1:8721`） |
| `notify/config.example.json` | 通知中枢脱敏配置模板（复制为 `notify/config.json` 后使用） |
| `ARCHITECTURE.md` | 系统架构、双车道调度与安全边界说明 |
| `tests/` | 离线单元测试套件 |

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 安全与隐私

详见 [SECURITY.md](SECURITY.md)。`.secrets.json`、`relay_config.json`、`notify/config.json`、`data/`、`logs/`、`output/` 与 `sessions/` 均已在 `.gitignore` 中忽略，请勿提交真实密钥或个人配置。

## 开源协议

基于 [MIT License](LICENSE) 发布。
