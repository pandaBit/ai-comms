#!/bin/bash
# ai-comms 根目录接力守护进程安装脚本（全相对路径，非交互可重复执行）
set -euo pipefail

COMMS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SIGNAL_DIR="$COMMS_ROOT/signal"
OUTPUT_DIR="$COMMS_ROOT/output"
PLIST_LABEL="${AI_RELAY_LABEL:-com.aicomms.ai-relay}"
REAL_HOME="$HOME"
if [[ "$REAL_HOME" == *"/.gemini/"* ]] && [ -d "/Users/$(id -un)/Library/LaunchAgents" ]; then
    REAL_HOME="/Users/$(id -un)"
fi
LA_DIR="${AI_RELAY_LAUNCHAGENTS_DIR:-$REAL_HOME/Library/LaunchAgents}"
PLIST_PATH="$LA_DIR/${PLIST_LABEL}.plist"
PYTHON_BIN="${AI_RELAY_PYTHON:-/usr/bin/python3}"
[ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3)"

mkdir -p "$LA_DIR" "$SIGNAL_DIR" "$OUTPUT_DIR"
chmod +x "$COMMS_ROOT/ai_relay.py" "$COMMS_ROOT/trigger_helper.py" 2>/dev/null || true

cat > "$PLIST_PATH" << PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${PLIST_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${COMMS_ROOT}/ai_relay.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${COMMS_ROOT}</string>
  <key>WatchPaths</key>
  <array>
    <string>${SIGNAL_DIR}</string>
  </array>
  <key>StartInterval</key>
  <integer>10</integer>
  <key>ThrottleInterval</key>
  <integer>2</integer>
  <key>StandardOutPath</key>
  <string>${COMMS_ROOT}/launchd_stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${COMMS_ROOT}/launchd_stderr.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>LANG</key>
    <string>en_US.UTF-8</string>
    <key>LC_ALL</key>
    <string>en_US.UTF-8</string>
  </dict>
</dict>
</plist>
PLISTEOF

launchctl bootout "gui/$(id -u)/${PLIST_LABEL}" 2>/dev/null || launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || launchctl load -w "$PLIST_PATH"

echo "✅ 根目录接力守护进程已就绪（label=${PLIST_LABEL}, WatchPaths=${SIGNAL_DIR}）"
