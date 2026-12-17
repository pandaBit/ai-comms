#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AIComms 统一日志：按大小轮转的文件日志 + 控制台输出。

- 日志目录：<项目根>/logs/aicomms.log（*.log 已被 .gitignore 忽略）
- 单文件 5MB，保留 5 个历史分片，避免无限增长。
- 业务模块统一用 get_logger("xxx")，日志名形如 aicomms.xxx，
  子 logger 会向上传播到根 aicomms，只需在入口（如 comms_api_server.main）
  配置一次即可；未配置时不影响脚本独立运行。
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
LOG_DIR = ROOT_DIR / "logs"
LOG_FILE = LOG_DIR / "aicomms.log"

_BASE_NAME = "aicomms"
_MAX_BYTES = 5 * 1024 * 1024
_BACKUP_COUNT = 5
_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

_configured = False


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """配置根 aicomms logger（幂等，重复调用不会叠加 handler）。"""
    global _configured
    base = logging.getLogger(_BASE_NAME)
    if _configured:
        return base

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(_FORMAT)

    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=_MAX_BYTES,
        backupCount=_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.setLevel(level)

    base.setLevel(level)
    base.addHandler(file_handler)
    base.addHandler(console)
    base.propagate = False
    _configured = True
    return base


def get_logger(suffix: str = "") -> logging.Logger:
    """返回 aicomms 或 aicomms.<suffix> 子 logger。"""
    configure_logging()
    if not suffix:
        return logging.getLogger(_BASE_NAME)
    return logging.getLogger(f"{_BASE_NAME}.{suffix}")
