"""USB-CAN 适配器检测与连接测试。

要回答两个不同的问题：

1. **设备插上了吗？** —— 枚举串口（CANable/slcan）、PCAN、Kvaser、SocketCAN，
   列出通道、描述、VID/PID；
2. **能收到总线数据吗？** —— 打开接口监听若干秒，统计收到的帧数。
   插上设备不等于接对了线、波特率对、车辆上电，所以必须实测。

检测和测试都放在后台线程里跑，避免某些驱动初始化慢把界面卡住。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .bus import INTERFACE_LABELS, open_bus

try:
    from serial.tools import list_ports
except ImportError:  # pragma: no cover
    list_ports = None  # type: ignore

try:
    import can
except ImportError:  # pragma: no cover
    can = None  # type: ignore

# 明显不是 CAN 适配器的虚拟串口（macOS 调试口、蓝牙串口、老式拨号猫）
_NOISE = ("debug-console", "bluetooth", "bt-incoming", "ircomm",
          "rfcomm", "wlan", "airport")

# 描述里出现这些词，基本可以确定是 CAN 适配器
_STRONG_KEYWORDS = (
    "canable", "candle", "gs_usb", "gsusb", "slcan", "usb-can", "usbcan",
    "usb can", "canbus", "can bus", "pcan", "peak system", "kvaser",
    "innomaker", "canalyst", "zlg", "创芯", "周立功", "can fd",
)

# 常见 USB 转串口芯片：CAN 适配器常用，但别的设备也用，只能提示“可能”
_CHIP_VID = {
    0x1A86: "CH340/CH343",
    0x10C4: "CP210x",
    0x0403: "FTDI",
    0x067B: "PL2303",
}

# 已知 CAN 厂商的 USB VID
_KNOWN_CAN_VID = {
    0x1D50: "candleLight / gs_usb 固件",
    0x0C72: "PEAK PCAN-USB",
    0x0BFD: "Kvaser",
}


@dataclass
class Device:
    interface: str
    channel: str
    description: str = ""
    hwid: str = ""
    vid: Optional[int] = None
    pid: Optional[int] = None
    likely_can: bool = False
    note: str = ""

    @property
    def kind_label(self) -> str:
        return INTERFACE_LABELS.get(self.interface, self.interface)

    @property
    def display_desc(self) -> str:
        desc = (self.description or "").strip()
        return "" if desc.lower() in ("", "n/a", "none") else desc

    @property
    def label(self) -> str:
        return f"{self.channel} · {self.display_desc}" if self.display_desc else self.channel

    def as_dict(self) -> dict:
        return {
            "interface": self.interface, "channel": self.channel,
            "description": self.description, "hwid": self.hwid,
            "vid": self.vid, "pid": self.pid,
            "likely_can": self.likely_can, "note": self.note,
        }


@dataclass
class ProbeResult:
    opened: bool
    frames: int = 0
    ids: int = 0
    seconds: float = 0.0
    error: str = ""
    hint: str = ""

    def message(self) -> str:
        if not self.opened:
            return f"打开失败：{self.error}"
        if self.frames > 0:
            return (f"连接成功：{self.seconds:.1f} 秒收到 {self.frames:,} 帧"
                    f"（{self.ids} 个 CAN ID）")
        return f"端口已打开，但 {self.seconds:.1f} 秒内没有收到任何报文。"


# --------------------------------------------------------------------------- 识别
def _is_noise(device: str, description: str) -> bool:
    text = f"{device} {description}".lower()
    if any(word in text for word in _NOISE):
        return True
    # macOS 的 /dev/cu.* 里混着蓝牙、调试口；真正的 USB 转串口一定带 usb/serial/acm
    if sys.platform == "darwin" and device.startswith("/dev/"):
        low = device.lower()
        if not any(word in low for word in ("usb", "serial", "acm", "slcan", "can")):
            return True
    return False


def _classify(description: str, hwid: str, vid: Optional[int],
              pid: Optional[int]) -> tuple[bool, str]:
    text = f"{description} {hwid}".lower()
    if any(word in text for word in _STRONG_KEYWORDS):
        return True, "已识别为 USB-CAN 适配器"
    if vid in _KNOWN_CAN_VID:
        return True, _KNOWN_CAN_VID[vid]
    if vid in _CHIP_VID:
        return False, f"{_CHIP_VID[vid]} 转串口芯片，可能是 USB-CAN 适配器"
    return False, ""


# --------------------------------------------------------------------------- 枚举
def list_serial_devices() -> list[Device]:
    """枚举串口设备，过滤掉蓝牙/调试口等干扰项。"""
    if list_ports is None:
        return []
    devices: list[Device] = []
    try:
        ports = list(list_ports.comports())
    except Exception:
        return []
    for port in ports:
        device = str(getattr(port, "device", "") or "")
        if not device:
            continue
        description = str(getattr(port, "description", "") or "")
        hwid = str(getattr(port, "hwid", "") or "")
        if _is_noise(device, description):
            continue
        vid = getattr(port, "vid", None)
        pid = getattr(port, "pid", None)
        likely, note = _classify(description, hwid, vid, pid)
        devices.append(Device("serial", device, description, hwid,
                              int(vid) if vid is not None else None,
                              int(pid) if pid is not None else None,
                              likely, note))
    return devices


def _detect_backend(interface: str) -> list[Device]:
    """用 python-can 的探测接口找 PCAN / Kvaser / SocketCAN / USB2CAN。"""
    if can is None:
        return []
    try:
        configs = can.detect_available_configs([interface])
    except Exception:
        return []
    labels = {
        "pcan": "PEAK PCAN-USB",
        "kvaser": "Kvaser 设备",
        "socketcan": "SocketCAN 接口",
        "usb2can": "USB2CAN 设备",
    }
    devices = []
    for cfg in configs or []:
        if not isinstance(cfg, dict):
            continue
        channel = cfg.get("channel")
        if channel in (None, ""):
            continue
        devices.append(Device(interface, str(channel), labels.get(interface, interface),
                              "", None, None, True, "驱动已识别"))
    return devices


def detect_devices() -> list[Device]:
    """返回当前电脑上检测到的候选设备（不含虚拟仿真）。"""
    devices: list[Device] = []
    devices.extend(list_serial_devices())
    for interface in ("pcan", "kvaser", "socketcan", "usb2can"):
        devices.extend(_detect_backend(interface))

    seen = set()
    unique: list[Device] = []
    for dev in devices:
        key = (dev.interface, str(dev.channel))
        if key in seen:
            continue
        seen.add(key)
        unique.append(dev)
    # 更像 CAN 适配器的排前面，其次按通道名
    unique.sort(key=lambda d: (not d.likely_can, d.interface != "serial", d.channel))
    return unique


def device_summary(devices: list[Device]) -> str:
    """给界面卡片副标题用的一句话。"""
    if not devices:
        return "○ 未检测到适配器 · 无硬件可选 virtual_sim 体验完整流程"
    first = devices[0]
    desc = first.display_desc or first.kind_label
    if len(devices) == 1:
        return f"● 已检测到 {first.channel}（{desc}）· 点击「检测」可测试收数"
    return f"● 已检测到 {len(devices)} 个设备 · 首个 {first.channel}（{desc}）"


# --------------------------------------------------------------------------- 连接测试
def probe(interface: str, channel: str, bitrate: int = 250000,
          serial_baud: int = 115200, seconds: float = 2.0,
          should_stop: Optional[Callable[[], bool]] = None) -> ProbeResult:
    """打开接口监听若干秒，验证“是否真的能收到报文”。"""
    interface = str(interface or "").strip()
    channel = str(channel or "").strip()
    seconds = max(0.3, float(seconds))

    if interface == "virtual_sim":
        deadline = time.time() + min(seconds, 0.6)
        while time.time() < deadline:
            if should_stop and should_stop():
                break
            time.sleep(0.02)
        return ProbeResult(True, int(seconds * 30), 4, seconds, "",
                           "仿真接口：不连接真实总线，仅用于体验流程")

    bus = None
    try:
        bus = open_bus(interface, channel, bitrate, serial_baud)
    except Exception as exc:  # noqa: BLE001 - 错误原样带回界面
        return ProbeResult(False, 0, 0, 0.0, str(exc), "")

    frames = 0
    ids: set[int] = set()
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            if should_stop and should_stop():
                break
            try:
                msg = bus.recv(timeout=0.2)
            except Exception as exc:  # 拔线等
                return ProbeResult(False, frames, len(ids), time.time() - t0,
                                   f"接收中断：{exc}", "")
            if msg is None:
                continue
            frames += 1
            ids.add(int(msg.arbitration_id))
    finally:
        try:
            if bus is not None:
                bus.shutdown()
        except Exception:
            pass

    elapsed = max(0.0, time.time() - t0)
    if frames:
        return ProbeResult(True, frames, len(ids), elapsed, "", "总线有数据，可以开始录制")
    return ProbeResult(
        True, 0, 0, elapsed, "",
        "端口已打开但没有报文。请检查：\n"
        "  • CAN-H / CAN-L 是否接反、是否接在 J1939 总线上\n"
        "  • 波特率是否匹配（玉柴 J1939 常见 250000，部分车型 500000）\n"
        "  • 终端电阻：CAN-H 与 CAN-L 之间应约 60Ω\n"
        "  • 车辆是否上电、钥匙是否在 ON 档",
    )
