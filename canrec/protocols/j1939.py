"""J1939 协议插件（内置，默认）。

封装已有 ``canrec.j1939`` 的解码逻辑，对外只暴露通用插件接口。
原有 J1939 专有列继续由录制器写出，保证老用户与老日志不受影响。
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .. import j1939 as legacy
from .base import RawFrame, SignalSpec, StatelessPlugin, register


SPECS = [
    SignalSpec("speed_kmh", "车速", "km/h", axis="speed", color="#2563EB"),
    SignalSpec("rpm", "转速", "rpm", axis="rpm", color="#DC2626"),
    SignalSpec("gear", "挡位", "", "enum", legacy.GEAR_TEXT, axis="gear", color="#0EA5E9"),
    SignalSpec("service_brake", "行车制动", "", "flag", axis="brake"),
    SignalSpec("parking_brake", "驻车制动", "", "flag", axis="brake"),
]


@register("j1939", "SAE J1939 商用车：车速/转速/挡位/制动（PGN/SPN）")
class J1939Plugin(StatelessPlugin):
    name = "j1939"
    description = "SAE J1939 商用车报文解析"

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        super().__init__(config)
        self.params = legacy.DecodeParams.from_config(self.config)

    def signal_specs(self) -> list[SignalSpec]:
        return list(SPECS)

    def decode_frame(self, frame: RawFrame) -> dict[str, Any]:
        sig = legacy.decode_frame(frame.cid, frame.data, frame.ext, self.params)
        pgn = legacy.pgn_from_id(frame.cid, frame.ext)
        out: dict[str, Any] = {}
        for key in ("speed_kmh", "rpm", "gear", "gear_text", "gear_raw",
                    "service_brake", "parking_brake"):
            value = sig.get(key)
            if value is not None and value != "":
                out[key] = value
        if pgn is not None:
            out["pgn"] = pgn
            name = legacy.pgn_name(pgn)
            if name:
                out["pgn_name"] = name
        return out

    def frame_label(self, frame: RawFrame) -> str:
        pgn = legacy.pgn_from_id(frame.cid, frame.ext)
        return legacy.pgn_name(pgn) if pgn is not None else ""
