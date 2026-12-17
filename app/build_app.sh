#!/bin/bash
set -euo pipefail

APP_SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$APP_SRC_DIR/.." && pwd)"
APP_OUT="$ROOT_DIR/AIComms.app"
ICON_PNG="$APP_SRC_DIR/AppIcon_1024.png"
ICONSET_DIR="$APP_SRC_DIR/AppIcon.iconset"

echo "=== 1. 检查 macOS 标准 AppIcon.icns（方案 C） ==="
if [ ! -f "$APP_SRC_DIR/AppIcon.icns" ]; then
  rm -rf "$ICONSET_DIR"
  mkdir -p "$ICONSET_DIR"
  for sz in 16 32 128 256 512; do
    sips -s format png -z $sz $sz "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}.png" >/dev/null
    dbl=$((sz * 2))
    sips -s format png -z $dbl $dbl "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET_DIR" -o "$APP_SRC_DIR/AppIcon.icns"
  rm -rf "$ICONSET_DIR"
fi

echo "=== 2. 编译 AIComms.app（arm64 原生 SwiftUI） ==="
rm -rf "$APP_OUT"
mkdir -p "$APP_OUT/Contents/MacOS" "$APP_OUT/Contents/Resources"
cp "$APP_SRC_DIR/AppIcon.icns" "$APP_OUT/Contents/Resources/AppIcon.icns"

cat > "$APP_OUT/Contents/Info.plist" << 'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>AIComms</string>
  <key>CFBundleDisplayName</key>
  <string>AIComms</string>
  <key>CFBundleIdentifier</key>
  <string>com.aicomms.app</string>
  <key>CFBundleVersion</key>
  <string>2.4</string>
  <key>CFBundleShortVersionString</key>
  <string>2.4</string>
  <key>CFBundleExecutable</key>
  <string>AIComms</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
PLIST

swiftc -O -target arm64-apple-macosx13.0 \
  -framework AppKit -framework SwiftUI -framework Foundation -framework UserNotifications \
  "$APP_SRC_DIR/AICommsApp.swift" \
  -o "$APP_OUT/Contents/MacOS/AIComms"

codesign --force --deep --sign - "$APP_OUT" 2>/dev/null || true
echo "✅ 构建完成：$APP_OUT"
