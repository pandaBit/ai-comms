#!/bin/bash
# ai-comms 服务重载脚本（全相对路径，自动渲染 plist 模板中的目录与 Python 路径）
set -euo pipefail

COMMS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NOTIFY_DIR="$COMMS_ROOT/notify"
REAL_HOME="$HOME"
if [[ "$REAL_HOME" == *"/.gemini/"* ]] && [ -d "/Users/$(id -un)/Library/LaunchAgents" ]; then
    REAL_HOME="/Users/$(id -un)"
fi
LA_DIR="${AI_RELAY_LAUNCHAGENTS_DIR:-$REAL_HOME/Library/LaunchAgents}"
if [ -n "${AI_COMMS_PYTHON:-}" ] && [ -x "${AI_COMMS_PYTHON}" ]; then
    PYTHON_BIN="${AI_COMMS_PYTHON}"
elif [ -x "/opt/homebrew/bin/python3.12" ]; then
    PYTHON_BIN="/opt/homebrew/bin/python3.12"
else
    PYTHON_BIN="/usr/bin/python3"
    [ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3)"
fi
mkdir -p "$LA_DIR" "$NOTIFY_DIR/logs"

echo "=== 1. 重载 ai-relay 守护进程 ==="
if [ -f "$COMMS_ROOT/install_relay.sh" ]; then
    AI_RELAY_PYTHON="$PYTHON_BIN" bash "$COMMS_ROOT/install_relay.sh"
else
    echo "  [ERROR] 未找到 $COMMS_ROOT/install_relay.sh（旧版 relay/ 目录已于 2026-12-16 清理）" >&2
    exit 1
fi

echo "=== 2. 重载 notify-hub 守护进程（按需） ==="
NOTIFY_PLIST_SRC="$NOTIFY_DIR/launchd/com.aicomms.notifyhub.plist"
NOTIFY_PLIST_DST="$LA_DIR/com.aicomms.notifyhub.plist"
if [ -f "$NOTIFY_PLIST_SRC" ]; then
    launchctl bootout "gui/$(id -u)/com.aicomms.notifyhub" 2>/dev/null || launchctl unload "$NOTIFY_PLIST_DST" 2>/dev/null || true
    sed -e "s|__NOTIFY_DIR__|${NOTIFY_DIR}|g" \
        -e "s|/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/[0-9.]*/Resources/Python.app/Contents/MacOS/Python|${PYTHON_BIN}|g" \
        "$NOTIFY_PLIST_SRC" > "$NOTIFY_PLIST_DST"
    launchctl bootstrap "gui/$(id -u)" "$NOTIFY_PLIST_DST" 2>/dev/null || launchctl load -w "$NOTIFY_PLIST_DST"
    echo "  [OK] Loaded com.aicomms.notifyhub (NOTIFY_DIR=$NOTIFY_DIR)"
else
    echo "  [SKIP] 未找到 $NOTIFY_PLIST_SRC"
fi

MENUBAR_PLIST_SRC="$NOTIFY_DIR/launchd/com.aicomms.notifyhub.menubar.plist"
MENUBAR_PLIST_DST="$LA_DIR/com.aicomms.notifyhub.menubar.plist"
if [ -f "$MENUBAR_PLIST_SRC" ]; then
    launchctl bootout "gui/$(id -u)/com.aicomms.notifyhub.menubar" 2>/dev/null || launchctl unload "$MENUBAR_PLIST_DST" 2>/dev/null || true
    sed "s|__NOTIFY_DIR__|${NOTIFY_DIR}|g" "$MENUBAR_PLIST_SRC" > "$MENUBAR_PLIST_DST"
    launchctl bootstrap "gui/$(id -u)" "$MENUBAR_PLIST_DST" 2>/dev/null || launchctl load -w "$MENUBAR_PLIST_DST"
    echo "  [OK] Loaded com.aicomms.notifyhub.menubar"
fi

echo "=== 3. 检查并重启 8722 API 服务（comms_api_server.py） ==="
API_PORT=8722
API_PID="$(lsof -tiTCP:${API_PORT} -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
if [ -n "$API_PID" ]; then
    API_CMD="$(ps -p "$API_PID" -o command= 2>/dev/null || true)"
    if [[ "$API_CMD" == *"comms_api_server.py"* ]]; then
        echo "  检测到旧 ${API_PORT} 进程 PID=${API_PID}，发送优雅停止信号..."
        kill "$API_PID" 2>/dev/null || true
        HEALTH_URL="http"
        HEALTH_URL="${HEALTH_URL}://127.0.0.1:${API_PORT}/api/health"
        for _ in 1 2 3 4 5 6; do
            sleep 1
            if curl -sf --max-time 1 "$HEALTH_URL" >/dev/null 2>&1; then
                NEW_API_PID="$(lsof -tiTCP:${API_PORT} -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
                if [ -n "$NEW_API_PID" ] && [ "$NEW_API_PID" != "$API_PID" ]; then
                    echo "  [OK] ${API_PORT} 已重新拉起 (PID=${NEW_API_PID})"
                    break
                fi
            fi
        done
        CUR_API_PID="$(lsof -tiTCP:${API_PORT} -sTCP:LISTEN 2>/dev/null | head -n 1 || true)"
        if [ -z "$CUR_API_PID" ] || [ "$CUR_API_PID" = "$API_PID" ]; then
            echo "  [WARN] ${API_PORT} 未自动拉起新进程，请重启 AIComms.app 使新代码生效" >&2
        fi
    else
        echo "  [WARN] ${API_PORT} 端口被非 comms_api_server.py 进程占用 (PID=${API_PID})，跳过重启" >&2
    fi
else
    echo "  [SKIP] ${API_PORT} 当前未运行（启动 AIComms.app 时会自动拉起）"
fi

echo "=== 完成：所有 ai-comms 服务已切换至 $COMMS_ROOT ==="
