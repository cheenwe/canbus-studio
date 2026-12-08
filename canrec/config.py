"""配置持久化。

Windows : %APPDATA%\\CANRecorder\\config.json
macOS   : ~/Library/Application Support/CANRecorder/config.json
Linux   : ~/.config/CANRecorder/config.json

配置项都是“扁平”的字符串/数字，界面上直接绑定，读写简单可靠。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from . import APP_ID


# v2.0.0 及以前的默认目录，用于一次性迁移
OLD_DEFAULT_LOG_DIR = str(Path.home() / "Documents" / "CANRecorderLogs")


def program_dir() -> Path:
    """程序所在目录：打包后是 exe 目录，源码运行时是项目根目录。"""
    if getattr(sys, "frozen", False):
        try:
            return Path(sys.executable).resolve().parent
        except OSError:
            pass
    return Path(__file__).resolve().parent.parent


def default_data_dir() -> Path:
    """默认数据目录：<程序目录>/data。"""
    return program_dir() / "data"


def fallback_data_dir() -> Path:
    """程序目录不可写时（如装在 Program Files）的备选目录。"""
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_ID / "data"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_ID / "data"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_ID / "data"


def ensure_writable_dir(path: str | Path) -> tuple[Path, bool]:
    """创建目录并做一次写测试，返回 (路径, 是否可写)。"""
    target = Path(path).expanduser()
    probe = target / ".canrec_write_test"
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return target, True
    except OSError:
        return target, False


def config_dir() -> Path:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_ID
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_ID
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_ID


def config_path() -> Path:
    return config_dir() / "config.json"


def log_path() -> Path:
    return config_dir() / "logs" / "app.log"


DEFAULTS: dict[str, Any] = {
    # 连接
    "interface": "serial",
    "channel": "COM3",
    "bitrate": "250000",
    "serial_baud": "115200",
    # 存储
    "out_dir": str(default_data_dir()),
    "prefix": "canlog",
    "max_file_mb": 256,          # 单卷上限，0 = 不分卷
    "flush_seconds": 1.0,        # 录制中每隔多久把缓冲刷到磁盘
    # 协议插件
    "protocol": "j1939",         # j1939 / raw / dbc / canopen / isotp
    "dbc_path": "",              # DBC 文件或目录（dbc 插件用）
    "canopen_eds": "",           # EDS 文件路径（canopen 插件用）
    "isotp_timeout": 2.0,        # 多帧重组超时（秒）
    # J1939 解析
    "speed_byte": 1,
    "rpm_byte": 3,
    "gear_byte": 3,
    "service_brake_byte": 5,
    "service_brake_bit": 0,
    "parking_brake_byte": 5,
    "parking_brake_bit": 1,
    "brake_active_level": 1,
    # 分析阈值
    "overspeed_warn": 60.0,
    "overspeed_alarm": 80.0,
    "harsh_brake_ms2": 3.0,
    "idle_seconds": 60.0,
    "event_rules": "[]",         # 通用事件规则 JSON，见 analysis.parse_event_rules
    # 界面
    "window": "1400x900",
    "auto_load_analysis": True,
    "last_open_dir": "",
}


class Config(dict):
    """带类型读取与落盘能力的配置字典。"""

    def __init__(self, data: dict | None = None, path: Path | None = None):
        super().__init__(DEFAULTS)
        self.path = path or config_path()
        if data:
            self.update({k: v for k, v in data.items() if k in DEFAULTS or k.startswith("_")})
        # 老版本默认存在“文档/CANRecorderLogs”，v2.1 起改为程序目录下的 data
        current = str(self.get("out_dir") or "")
        if not current or current == OLD_DEFAULT_LOG_DIR:
            self["out_dir"] = str(default_data_dir())

    # ---- 读取 ----
    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        p = path or config_path()
        data: dict = {}
        try:
            if p.is_file():
                with open(p, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    data = raw
        except (OSError, ValueError):
            data = {}
        return cls(data, p)

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(float(self.get(key, default)))
        except (TypeError, ValueError):
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self.get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    # ---- 写入 ----
    def save(self, path: Path | None = None) -> Path:
        target = path or self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(self), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        return target

    def reset(self) -> None:
        self.clear()
        self.update(DEFAULTS)

    def decode_kwargs(self) -> dict:
        """转成 Recorder / 解码器需要的扁平参数。"""
        return {k: self[k] for k in (
            "speed_byte", "rpm_byte", "gear_byte",
            "service_brake_byte", "service_brake_bit",
            "parking_brake_byte", "parking_brake_bit", "brake_active_level",
        )}
