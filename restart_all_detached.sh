#!/bin/bash
# ai-comms 自安全分离重启脚本（专为 Agent/OpenCode 远程触发设计）
# 原理：立即用 nohup + 延时 4s 在后台拉起真正的重载逻辑，确保调用方先完成 API 返回，不被重启 8722 切断。
set -euo pipefail

COMMS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_PATH="$COMMS_ROOT/AIComms.app"
LOG_FILE="/tmp/ai_comms_restart_last.log"
DELAY_SEC="${RESTART_DELAY_SEC:-4}"
QUIT_PEEKABOO="${QUIT_PEEKABOO:-1}"

if [ "${1:-}" = "--worker" ]; then
    exec >>"$LOG_FILE" 2>&1
    echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] restart worker started (delay=${DELAY_SEC}s) ==="
    sleep "$DELAY_SEC"

    echo "--- Step 1: reload_services.sh ---"
    bash "$COMMS_ROOT/reload_services.sh" || echo "[WARN] reload_services.sh exited with $?"

    echo "--- Step 2: restart AIComms.app ---"
    if pgrep -x "AIComms" >/dev/null 2>&1; then
        killall "AIComms" 2>/dev/null || true
        sleep 2
    fi
    if [ -d "$APP_PATH" ]; then
        open -a "$APP_PATH"
        echo "[OK] launched $APP_PATH"
    else
        echo "[ERROR] $APP_PATH not found"
    fi

    if [ "$QUIT_PEEKABOO" = "1" ] && pgrep -x "Peekaboo" >/dev/null 2>&1; then
        echo "--- Step 3: quit legacy Peekaboo.app ---"
        killall "Peekaboo" 2>/dev/null || true
        echo "[OK] sent quit to Peekaboo.app"
    fi

    echo "--- Step 4: verify 8722 health ---"
    HEALTH_URL="http"
    HEALTH_URL="${HEALTH_URL}://127.0.0.1:8722/api/health"
    OK=0
    for i in $(seq 1 15); do
        sleep 1
        RESP="$(curl -sf --max-time 2 "$HEALTH_URL" 2>/dev/null || true)"
        if [ -n "$RESP" ]; then
            echo "[OK] attempt ${i}: $RESP"
            OK=1
            break
        fi
    done
    if [ "$OK" -ne 1 ]; then
        echo "[ERROR] 8722 health check timed out after 15s"
    fi
    echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] RESTART_DONE ok=${OK} ==="
    exit 0
fi

: >"$LOG_FILE"
nohup bash "$0" --worker </dev/null >/dev/null 2>&1 &
WORKER_PID=$!
echo "SCHEDULED_RESTART pid=${WORKER_PID} delay=${DELAY_SEC}s log=${LOG_FILE}"
