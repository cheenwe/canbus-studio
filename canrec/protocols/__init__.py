"""协议插件包。

内置协议：j1939（默认）、raw、dbc、canopen、isotp。
新增协议：在下方 import 一行并在模块里用 ``@register(...)`` 装饰工厂即可。
"""

from .base import (  # noqa: F401
    ProtocolPlugin, RawFrame, SignalSample, SignalSpec,
    StatelessPlugin, StreamingPlugin, available, create, is_registered, register,
)
from . import j1939, raw, dbc, canopen, isotp  # noqa: F401  注册副作用

__all__ = [
    "ProtocolPlugin", "RawFrame", "SignalSample", "SignalSpec",
    "StatelessPlugin", "StreamingPlugin",
    "available", "create", "is_registered", "register",
]
