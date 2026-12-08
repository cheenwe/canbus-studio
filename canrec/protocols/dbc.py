"""DBC 协议插件（内置轻量解析器，无需 cantools）。

支持常见 DBC 语法：BO_ 报文定义、SG_ 信号定义（Intel/Motorola 字节序、
有符号、factor/offset、单位）。可选依赖 cantools 存在时优先用它，
否则用内置解析器——保证现场电脑不装额外库也能解析 DBC。

配置：``dbc_path`` 指向 .dbc 文件或包含 .dbc 的目录。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional

from .base import RawFrame, SignalSpec, StatelessPlugin, register

_BO_RE = re.compile(r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\S+)")
_SG_RE = re.compile(
    r"SG_\s+(\w+)\s*(?:\([^)]*\))?\s*:\s*(\d+)\|(\d+)@([01])([+-])"
    r"\s*\(\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)\s*\)"
    r"\s*\[\s*([-\d.eE+]+)\s*\|\s*([-\d.eE+]+)\s*\]\s*\"([^\"]*)\""
)


def _bits_le(data: bytes, start: int, length: int) -> int:
    value = int.from_bytes(data, "little")
    return (value >> start) & ((1 << length) - 1)


def _bits_be(data: bytes, start: int, length: int) -> int:
    """DBC Motorola 字节序：start 是最高位，字节内从高位往低位走。"""
    byte_idx, bit_idx = divmod(start, 8)
    value = 0
    for _ in range(length):
        if byte_idx >= len(data):
            break
        value = (value << 1) | ((data[byte_idx] >> bit_idx) & 1)
        bit_idx -= 1
        if bit_idx < 0:
            bit_idx = 7
            byte_idx += 1
    return value


class _Message:
    def __init__(self, name: str, dlc: int):
        self.name = name
        self.dlc = dlc
        self.signals: list[dict] = []


def _parse_dbc(text: str) -> dict[int, _Message]:
    messages: dict[int, _Message] = {}
    current: Optional[_Message] = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("BO_ "):
            m = _BO_RE.match(line)
            if not m:
                current = None
                continue
            frame_id = int(m.group(1))
            # DBC 中 0x80000000 位表示扩展帧；统一存低 29/11 位
            frame_id &= 0x7FFFFFFF
            current = _Message(m.group(2), int(m.group(3)))
            messages[frame_id] = current
        elif line.startswith("SG_ ") and current is not None:
            m = _SG_RE.match(line)
            if not m:
                continue
            try:
                current.signals.append({
                    "name": m.group(1),
                    "start": int(m.group(2)),
                    "length": int(m.group(3)),
                    "byte_order": int(m.group(4)),   # 1=Intel, 0=Motorola
                    "signed": m.group(5) == "-",
                    "factor": float(m.group(6)),
                    "offset": float(m.group(7)),
                    "unit": m.group(10),
                })
            except ValueError:
                continue
    return messages


def _load_dbc_files(path: str) -> dict[int, _Message]:
    p = Path(path).expanduser()
    files = []
    if p.is_dir():
        files = sorted(p.rglob("*.dbc"))
    elif p.is_file():
        files = [p]
    merged: dict[int, _Message] = {}
    for f in files:
        try:
            merged.update(_parse_dbc(f.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return merged


@register("dbc", "DBC 通用解析：按 .dbc 文件还原报文与信号（内置解析器）")
class DbcPlugin(StatelessPlugin):
    name = "dbc"
    description = "DBC 文件通用信号解析"

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        super().__init__(config)
        self.path = str(self.config.get("dbc_path") or "")
        self.messages = _load_dbc_files(self.path) if self.path else {}
        self.using_cantools = False
        self.db = None
        if self.path and not self.messages:
            try:  # 可选：装了 cantools 时支持更复杂的 DBC
                import cantools  # type: ignore
                self.db = cantools.database.load_file(str(Path(self.path).expanduser()))
                self.using_cantools = True
            except Exception:
                self.db = None

    def signal_specs(self) -> list[SignalSpec]:
        specs: list[SignalSpec] = []
        seen: set[str] = set()
        for msg in self.messages.values():
            for sig in msg.signals:
                key = sig["name"]
                if key in seen:
                    continue
                seen.add(key)
                specs.append(SignalSpec(
                    key=key, name=key, unit=sig["unit"], axis=f"dbc:{msg.name}",
                ))
        if self.using_cantools and self.db is not None:
            for msg in getattr(self.db, "messages", []):
                for sig in getattr(msg, "signals", []):
                    if sig.name not in seen:
                        seen.add(sig.name)
                        specs.append(SignalSpec(sig.name, sig.name, sig.unit or "",
                                                axis=f"dbc:{msg.name}"))
        return specs

    def decode_frame(self, frame: RawFrame) -> dict[str, Any]:
        if frame.remote or not self.path:
            return {}
        if self.using_cantools and self.db is not None:
            try:
                msg = self.db.get_message_by_frame_id(frame.cid)
                return {k: (v.item() if hasattr(v, "item") else v)
                        for k, v in msg.decode(frame.data).items()}
            except Exception:
                return {}
        msg = self.messages.get(frame.cid)
        if msg is None:
            return {}
        out: dict[str, Any] = {}
        for sig in msg.signals:
            length = sig["length"]
            if length <= 0 or length > 64:
                continue
            if sig["byte_order"] == 1:
                raw = _bits_le(frame.data, sig["start"], length)
            else:
                raw = _bits_be(frame.data, sig["start"], length)
            if sig["signed"] and raw & (1 << (length - 1)):
                raw -= 1 << length
            try:
                value = raw * sig["factor"] + sig["offset"]
            except (TypeError, ValueError):
                continue
            out[sig["name"]] = int(value) if float(value).is_integer() else round(float(value), 6)
        return out

    def frame_label(self, frame: RawFrame) -> str:
        msg = self.messages.get(frame.cid)
        if msg:
            return msg.name
        if self.using_cantools and self.db is not None:
            try:
                return self.db.get_message_by_frame_id(frame.cid).name
            except Exception:
                pass
        return ""
