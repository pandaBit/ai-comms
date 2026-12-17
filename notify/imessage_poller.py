#!/usr/bin/env python3
"""已废弃：iMessage 前缀回复轮询已内置到 notify_hub.py。

保留此文件仅为防止旧脚本报错；请勿再手动后台运行本脚本。
"""
import sys

print("提示：iMessage 前缀回复轮询已整合进 notify_hub.py 并由 launchd 托管，无需单独运行 imessage_poller.py。", file=sys.stderr)
sys.exit(0)
