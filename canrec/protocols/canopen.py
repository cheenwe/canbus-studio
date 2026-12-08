"""CANopen 协议插件（内置，EDS 可选增强）。

不依赖 canopen 库即可解析：
* 心跳 0x700+node：NMT 状态（启动/停止/运行/预运行）
* 紧急 0x080+node：错误码与错误寄存器
* TPDO1~4（0x180/0x280/0x380/0x480 + node）：字节级信号

若配置 ``canopen_eds`` 指向 EDS 文件，则按对象字典与 PDO 映射把
TPDO 数据还原成有名字的信号。
"""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Any, Mapping, Optional

from .base import RawFrame, SignalSpec, StatelessPlugin, register

_HEARTBEAT = {0x00: "bootup", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}
_TPDO = {0x180: 1, 0x280: 2, 0x380: 3, 0x480: 4}


def _parse_eds(path: str) -> tuple[dict[int, str], dict[int, list[tuple[int, int, str, int]]]]:
    """返回 (对象名字典, TPDO 号 -> [(索引, 子索引, 名称, 位数)])。"""
    p = Path(path).expanduser()
    if not p.is_file():
        return {}, {}
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(p, encoding="utf-8", errors="replace")
    except (OSError, configparser.Error):
        return {}, {}
    names: dict[int, str] = {}
    key_to_name: dict[tuple[int, int], str] = {}
    for section in cp.sections():
        m = section.strip().strip("[]")
        if re_match_index(m) is None:
            continue
        idx = re_match_index(m)
        if idx is None:
            continue
        name = ""
        for key in ("ParameterName", "ObjectName"):
            if cp.has_option(section, key):
                name = cp.get(section, key).strip().strip('"')
                break
        if not name:
            continue
        names[idx] = name
        key_to_name[(idx, 0)] = name
        for opt in cp.options(section):
            low = opt.lower()
            if low.startswith("sub") and low[3:].isdigit():
                sub = int(low[3:])
                val = cp.get(section, opt).strip().strip('"')
                key_to_name[(idx, sub)] = val or name
    tpdo: dict[int, list[tuple[int, int, str, int]]] = {}
    for comm_idx, pdo_no in ((0x1A00, 1), (0x1A01, 2), (0x1A02, 3), (0x1A03, 4)):
        sec = f"{comm_idx:04X}"
        if not cp.has_section(sec):
            continue
        entries = []
        for opt in cp.options(sec):
            low = opt.lower()
            if not (low.startswith("sub") and low[3:].isdigit()):
                continue
            try:
                raw = int(cp.get(sec, opt).strip().replace("0x", ""), 16)
            except ValueError:
                continue
            idx = (raw >> 16) & 0xFFFF
            sub = (raw >> 8) & 0xFF
            bits = raw & 0xFF
            if not bits or bits > 64:
                continue
            entries.append((idx, sub, key_to_name.get((idx, sub), f"0x{idx:04X}:{sub}"), bits))
        if entries:
            tpdo[pdo_no] = entries
    return names, tpdo


def re_match_index(text: str) -> Optional[int]:
    text = text.strip()
    if re_fullmatch_index(text):
        return int(text, 16)
    if text.lower().startswith("0x"):
        try:
            return int(text, 16)
        except ValueError:
            return None
    return None


def re_fullmatch_index(text: str) -> bool:
    return len(text) == 4 and all(c in "0123456789abcdefABCDEF" for c in text)


@register("canopen", "CANopen：心跳/紧急/TPDO，支持 EDS 对象字典映射")
class CanopenPlugin(StatelessPlugin):
    name = "canopen"
    description = "CANopen 报文解析（心跳 / 紧急 / TPDO / EDS）"

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        super().__init__(config)
        eds = str(self.config.get("canopen_eds") or "")
        self.names, self.tpdo_map = _parse_eds(eds) if eds else ({}, {})

    def signal_specs(self) -> list[SignalSpec]:
        specs = [
            SignalSpec("nmt_state", "NMT 状态", "", "enum", _HEARTBEAT, axis="canopen"),
            SignalSpec("emergency_code", "紧急错误码", "", axis="emergency"),
            SignalSpec("emergency_register", "错误寄存器", "", axis="emergency"),
        ]
        for no in range(1, 5):
            for i in range(8):
                specs.append(SignalSpec(f"tpdo{no}_b{i}", f"TPDO{no} 字节{i}", "", axis=f"tpdo{no}"))
        for no, entries in self.tpdo_map.items():
            for _, _, name, _bits in entries:
                specs.append(SignalSpec(name, name, "", axis=f"tpdo{no}"))
        return specs

    def decode_frame(self, frame: RawFrame) -> dict[str, Any]:
        if frame.ext or frame.remote or len(frame.data) < 1:
            return {}
        cid = frame.cid & 0x7FF
        base = cid & 0x780
        node = cid & 0x7F
        if node == 0:
            return {}
        out: dict[str, Any] = {"node_id": node}
        if base == 0x700:
            state = frame.data[0]
            out["nmt_state"] = _HEARTBEAT.get(state, f"0x{state:02X}")
        elif base == 0x080:
            if len(frame.data) >= 2:
                out["emergency_code"] = frame.data[0] | (frame.data[1] << 8)
                out["emergency_register"] = frame.data[2] if len(frame.data) > 2 else None
        elif base in _TPDO:
            no = _TPDO[base]
            for i, b in enumerate(frame.data[:8]):
                out[f"tpdo{no}_b{i}"] = b
            mapping = self.tpdo_map.get(no)
            if mapping:
                bit_pos = 0
                for _idx, _sub, name, bits in mapping:
                    raw = _extract_bits(frame.data, bit_pos, bits)
                    if raw is not None:
                        out[name] = raw
                    bit_pos += bits
        return out

    def frame_label(self, frame: RawFrame) -> str:
        if frame.ext:
            return ""
        cid = frame.cid & 0x7FF
        base, node = cid & 0x780, cid & 0x7F
        if base == 0x700:
            return f"Heartbeat node {node}"
        if base == 0x080:
            return f"Emergency node {node}"
        if base in _TPDO:
            return f"TPDO{_TPDO[base]} node {node}"
        return ""


def _extract_bits(data: bytes, start: int, length: int) -> Optional[int]:
    """CANopen PDO 按高位在前打包。"""
    if start + length > len(data) * 8:
        return None
    value = 0
    byte_idx, bit_idx = divmod(start, 8)
    for _ in range(length):
        value = (value << 1) | ((data[byte_idx] >> bit_idx) & 1)
        bit_idx -= 1
        if bit_idx < 0:
            bit_idx = 7
            byte_idx += 1
    return value
