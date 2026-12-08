"""UDS / ISO-TP 协议插件（有状态，多帧重组）。

只监听、不发送：不主动发流控帧，但能对总线上出现的多帧响应做重组，
并解析常见 UDS 服务（0x19 DTC / 0x22 DID / 0x09 VIN / 0x01 OBD PID）。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Optional

from .base import RawFrame, SignalSpec, StreamingPlugin, register

_SIDS = {
    0x01: "OBD Mode 1 读当前数据",
    0x09: "OBD Mode 9 读车辆信息",
    0x19: "读取 DTC",
    0x22: "按 DID 读数据",
    0x2E: "按 DID 写数据",
    0x10: "诊断会话控制",
    0x27: "安全访问",
    0x31: "例程控制",
}
_NRC = {
    0x11: "服务不支持", 0x12: "子功能不支持", 0x13: "报文长度错误",
    0x22: "条件不满足", 0x31: "请求超出范围", 0x7E: "子功能在会话中不支持",
    0x78: "响应挂起", 0x7F: "服务在会话中不支持",
}


class _Reassembler:
    """按 CAN ID 维护 ISO-TP 分段状态。"""

    def __init__(self):
        self.buf: dict[int, bytearray] = {}
        self.total: dict[int, int] = {}
        self.next_seq: dict[int, int] = {}
        self.last_t: dict[int, float] = {}

    def feed(self, cid: int, data: bytes, t: float) -> Optional[bytes]:
        if not data:
            return None
        pci = data[0] & 0xF0
        if pci == 0x00:                    # 单帧
            length = data[0] & 0x0F
            return bytes(data[1:1 + length])
        if pci == 0x10:                    # 首帧
            if len(data) < 2:
                return None
            total = ((data[0] & 0x0F) << 8) | data[1]
            self.buf[cid] = bytearray(data[2:2 + total])
            self.total[cid] = total
            self.next_seq[cid] = 1
            self.last_t[cid] = t
            return None
        if pci == 0x20:                    # 连续帧
            if cid not in self.buf:
                return None
            seq = data[0] & 0x0F
            if seq != self.next_seq[cid]:
                self.buf.pop(cid, None)
                return None
            self.buf[cid].extend(data[1:])
            self.next_seq[cid] = (seq + 1) % 16
            self.last_t[cid] = t
            if len(self.buf[cid]) >= self.total[cid]:
                out = bytes(self.buf[cid][:self.total[cid]])
                self.buf.pop(cid, None)
                self.total.pop(cid, None)
                return out
        if pci == 0x30:                    # 流控帧：监听侧忽略
            return None
        return None

    def clear(self) -> None:
        self.buf.clear()
        self.total.clear()
        self.next_seq.clear()


def _parse_uds(payload: bytes) -> dict[str, Any]:
    if not payload:
        return {}
    out: dict[str, Any] = {}
    sid = payload[0]
    if sid == 0x7F:                       # 负响应
        if len(payload) >= 3:
            out["uds_service"] = f"0x{payload[1]:02X}"
            out["uds_negative"] = payload[2]
            out["uds_negative_text"] = _NRC.get(payload[2], "未知错误")
        return out
    if sid & 0x40 == 0:                   # 请求
        out["uds_direction"] = "request"
        out["uds_service"] = f"0x{sid:02X}"
        out["uds_service_name"] = _SIDS.get(sid, "")
        return out
    service = sid & 0x3F
    out["uds_direction"] = "response"
    out["uds_service"] = f"0x{service:02X}"
    out["uds_service_name"] = _SIDS.get(service, "")
    body = payload[1:]
    if service == 0x19 and body:
        out["uds_dtc_count"] = len(body) // 4
        out["uds_dtc"] = " ".join(f"{body[i]:02X}{body[i+1]:02X}" for i in range(0, len(body) - 1, 4))
    elif service == 0x09 and len(body) >= 3 and body[0] == 0x02:
        out["uds_vin"] = body[2:].decode("ascii", errors="replace").strip("\x00 ")
    elif service == 0x22 and len(body) >= 2:
        out["uds_did"] = (body[0] << 8) | body[1]
        out["uds_data_hex"] = body[2:].hex().upper()
    elif service == 0x01 and len(body) >= 2:
        out["uds_pid"] = body[0]
        out["uds_data_hex"] = body[1:].hex().upper()
    return out


@register("isotp", "UDS / ISO-TP：多帧重组与诊断服务解析（只监听）")
class IsoTpPlugin(StreamingPlugin):
    name = "isotp"
    description = "UDS / ISO-TP 诊断报文解析"

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        super().__init__(config)
        self.rb = _Reassembler()
        self.timeout = float(self.config.get("isotp_timeout", 2.0) or 2.0)

    def signal_specs(self) -> list[SignalSpec]:
        return [
            SignalSpec("uds_direction", "方向", "", "enum", {"request": "请求", "response": "响应"}, axis="uds"),
            SignalSpec("uds_service", "服务", "", axis="uds"),
            SignalSpec("uds_service_name", "服务说明", "", "text", axis="uds"),
            SignalSpec("uds_negative", "否定码", "", axis="uds"),
            SignalSpec("uds_negative_text", "否定说明", "", "text", axis="uds"),
            SignalSpec("uds_dtc_count", "DTC 数量", "", axis="uds"),
            SignalSpec("uds_dtc", "DTC 列表", "", "text", axis="uds"),
            SignalSpec("uds_vin", "VIN", "", "text", axis="uds"),
            SignalSpec("uds_did", "DID", "", axis="uds"),
            SignalSpec("uds_data_hex", "数据", "", "text", axis="uds"),
        ]

    def feed(self, frame: RawFrame) -> dict[str, Any]:
        if frame.remote or len(frame.data) < 2:
            return {}
        payload = self.rb.feed(frame.cid, frame.data, frame.t)
        if payload is None:
            return {}
        for cid, last in list(self.rb.last_t.items()):
            if frame.t - last > self.timeout:
                self.rb.buf.pop(cid, None)
                self.rb.total.pop(cid, None)
                self.rb.last_t.pop(cid, None)
        out = _parse_uds(payload)
        if not frame.ext:
            # 标准帧 11 位通常是 OBD 的 7DF / 7E0~7E7
            out["isotp_id"] = frame.cid
        return out

    def reset(self) -> None:
        self.rb.clear()
