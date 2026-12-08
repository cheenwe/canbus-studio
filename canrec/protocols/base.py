"""协议插件的公共类型与注册表。

设计目标：录制层只认识 ``RawFrame`` 和插件返回的 ``dict[str, Any]``，
不再认识任何具体协议；新增协议时只需实现 ``ProtocolPlugin`` 并注册。

有状态协议（ISO-TP / UDS / CANopen SDO）通过 ``feed()`` 接收帧，
可以在实例内部维护多帧重组状态；无状态协议用默认 ``decode()`` 即可。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class RawFrame:
    """协议无关的原始帧。"""

    t: float
    cid: int
    ext: bool
    data: bytes
    remote: bool = False
    channel: str = ""


@dataclass(frozen=True)
class SignalSpec:
    """一个信号的元信息，供 UI / 报告 / CSV 表头通用渲染。"""

    key: str
    name: str
    unit: str = ""
    kind: str = "number"          # number | enum | text | flag
    choices: dict = field(default_factory=dict)
    axis: str = ""                # 建议的曲线轴分组；同组信号共用一个 Y 轴
    color: str = ""               # 可选显示色

    def to_dict(self) -> dict:
        return {
            "key": self.key, "name": self.name, "unit": self.unit,
            "kind": self.kind, "choices": dict(self.choices),
            "axis": self.axis, "color": self.color,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "SignalSpec":
        return cls(
            key=str(d.get("key", "")), name=str(d.get("name", d.get("key", ""))),
            unit=str(d.get("unit", "")), kind=str(d.get("kind", "number")),
            choices=dict(d.get("choices") or {}), axis=str(d.get("axis", "")),
            color=str(d.get("color", "")),
        )


@dataclass
class SignalSample:
    """带时间的信号值，供有状态插件返回跨帧结果。"""

    t: float
    values: dict[str, Any]


@runtime_checkable
class ProtocolPlugin(Protocol):
    """协议插件接口。"""

    name: str
    description: str

    def signal_specs(self) -> list[SignalSpec]: ...
    def decode(self, frame: RawFrame) -> dict[str, Any]: ...


class StatelessPlugin:
    """无状态插件基类：只需实现 ``decode_frame``。"""

    name = ""
    description = ""

    def __init__(self, config: Optional[Mapping[str, Any]] = None):
        self.config = dict(config or {})

    def signal_specs(self) -> list[SignalSpec]:
        return []

    def decode_frame(self, frame: RawFrame) -> dict[str, Any]:
        return {}

    def decode(self, frame: RawFrame) -> dict[str, Any]:
        return self.decode_frame(frame)


class StreamingPlugin(StatelessPlugin):
    """有状态插件基类：覆盖 ``feed``，内部可缓存多帧状态。"""

    def feed(self, frame: RawFrame) -> dict[str, Any]:
        return {}

    def decode(self, frame: RawFrame) -> dict[str, Any]:
        return self.feed(frame)


# --------------------------------------------------------------------------- 注册表
_REGISTRY: dict[str, Callable[[Optional[Mapping[str, Any]]], ProtocolPlugin]] = {}
_META: dict[str, tuple[str, str]] = {}


def register(name: str, description: str = ""):
    """注册插件工厂。name 用小写短名，如 ``j1939`` / ``dbc``。"""

    def deco(factory):
        key = name.lower()
        _REGISTRY[key] = factory
        _META[key] = (name, description)
        return factory
    return deco


def available() -> list[dict[str, str]]:
    """列出所有已注册协议（供设置页 / CLI 展示）。"""
    return [
        {"name": key, "label": _META[key][0], "description": _META[key][1]}
        for key in sorted(_REGISTRY)
    ]


def create(name: str, config: Optional[Mapping[str, Any]] = None) -> ProtocolPlugin:
    """按名称创建插件实例。未知协议回退到 ``raw``。"""
    key = str(name or "raw").lower()
    factory = _REGISTRY.get(key) or _REGISTRY.get("raw")
    if factory is None:  # pragma: no cover - raw 必定注册
        raise RuntimeError("no protocol plugin registered")
    return factory(config)


def is_registered(name: str) -> bool:
    return str(name or "").lower() in _REGISTRY
