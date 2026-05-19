"""
logger.py — 简单日志系统
- 同时输出到文件和控制台
- 文件大小滚动（最大 5MB，保留 3 个备份）
- 替换全项目的 print()
"""
import logging
import os
from logging.handlers import RotatingFileHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "underfan.log")

os.makedirs(LOG_DIR, exist_ok=True)

_logger = None


def get_logger(name="underfan"):
    global _logger
    if _logger is not None:
        return _logger

    _logger = logging.getLogger(name)
    _logger.setLevel(logging.DEBUG)
    _logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # 文件处理器：最大 5MB，保留 3 个备份
    fh = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    # 控制台处理器
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)

    _logger.addHandler(fh)
    _logger.addHandler(ch)

    return _logger


def flush_logger(name="underfan"):
    """强制刷新日志到磁盘"""
    logger = logging.getLogger(name)
    for handler in logger.handlers:
        handler.flush()
