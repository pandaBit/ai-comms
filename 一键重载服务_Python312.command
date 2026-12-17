#!/bin/bash
# 双击即可在真实系统环境重载 ai-comms 守护进程（切换至 Homebrew Python 3.12.16）
set -euo pipefail
cd "$(dirname "$0")"
AI_COMMS_PYTHON=/opt/homebrew/bin/python3.12 bash ./reload_services.sh
echo ""
echo "✅ 服务已重载完成，窗口可安全关闭。"
