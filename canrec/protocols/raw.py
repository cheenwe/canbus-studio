"""Raw CAN 插件：不解析信号，只保留原始帧。万能兜底。"""

from __future__ import annotations

from typing import Any

from .base import RawFrame, SignalSpec, StatelessPlugin, register


@register("raw", "原始 CAN 帧：不做信号解析，任何总线都能用")
class RawPlugin(StatelessPlugin):
    name = "raw"
    description = "原始 CAN 帧（不解析信号）"

    def signal_specs(self) -> list[SignalSpec]:
        return []

    def decode_frame(self, frame: RawFrame) -> dict[str, Any]:
        return {}
