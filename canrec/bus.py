"""总线打开逻辑（录制与连接测试共用）。

单独抽出来，保证「测试连接」和「开始录制」走完全相同的代码路径，
测试通过就等于录制时能打开，不会出现“测试能连、录制报错”的假象。
"""

from __future__ import annotations

from typing import Any

try:
    import can
except ImportError:  # pragma: no cover
    can = None  # type: ignore

REAL_INTERFACES = ("serial", "socketcan", "pcan", "kvaser", "usb2can")
INTERFACE_LABELS = {
    "serial": "串口 (CANable / slcan)",
    "socketcan": "SocketCAN",
    "pcan": "PEAK PCAN",
    "kvaser": "Kvaser",
    "usb2can": "USB2CAN",
    "virtual": "虚拟总线",
    "virtual_sim": "虚拟仿真",
}


def open_bus(interface: str, channel: str, bitrate: int = 250000,
             serial_baud: int = 115200) -> Any:
    """按界面选择打开总线；失败时抛出带中文说明的 RuntimeError。"""
    if can is None:
        raise RuntimeError("未安装 python-can，请先执行 pip install -r requirements.txt")
    interface = str(interface or "").strip()
    channel = str(channel or "").strip()

    try:
        if interface == "virtual":
            return can.Bus(interface="virtual", channel=channel or "vcan0",
                           receive_own_messages=True)
        if interface == "socketcan":
            return can.Bus(interface="socketcan", channel=channel or "can0",
                           bitrate=int(bitrate))
        if interface == "serial":
            if not channel:
                raise RuntimeError("串口模式需要填写通道，例如 COM3 或 /dev/ttyACM0")
            return can.Bus(interface="serial", channel=channel,
                           baudrate=int(serial_baud), bitrate=int(bitrate))
        if interface == "pcan":
            return can.Bus(interface="pcan", channel=channel or "PCAN_USBBUS1",
                           bitrate=int(bitrate))
        if interface == "kvaser":
            try:
                ch: Any = int(channel or 0)
            except ValueError:
                ch = channel
            return can.Bus(interface="kvaser", channel=ch, bitrate=int(bitrate))
        if interface == "usb2can":
            return can.Bus(interface="usb2can", channel=channel, bitrate=int(bitrate))
        return can.Bus(interface=interface, channel=channel, bitrate=int(bitrate))
    except RuntimeError:
        raise
    except Exception as exc:  # 驱动缺失、端口占用、接线错误等
        raise RuntimeError(f"打开 {interface} 接口失败：{exc}") from exc
