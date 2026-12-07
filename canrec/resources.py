"""资源路径（源码运行 / PyInstaller 单文件 exe 通用）。"""

from __future__ import annotations

import sys
from pathlib import Path


def base_dir() -> Path:
    """打包后为解包临时目录，源码运行为项目根目录。"""
    if getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def resource_path(relative: str) -> Path:
    return base_dir() / relative
