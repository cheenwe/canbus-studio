"""录制引擎：连接总线、写文件、实时统计。

设计要点
--------
* 接收线程只做“解码 + 落盘 + 计数”，绝不阻塞界面；
* 界面通过 ``drain()`` 主动取走最近的报文，缓冲区满了自动丢最旧的，
  界面卡顿不会影响录制（这是现场最怕的事故）；
* CSV / JSONL / BLF 三份文件同步写入，可按大小自动分卷；
* 停止时自动写 ``summary.json``，把解析口径、统计、分卷清单一起存下来，
  方便后续用任意程序复核。

只监听、不发送。
"""

from __future__ import annotations

import csv
import json
import math
import os
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional

from .j1939 import (
    DecodeParams,
    GEAR_CODES_EXT,
    decode_frame,
    gear_text,
    pgn_from_id,
)

try:  # 允许无 python-can 的环境下仍能启动界面查看历史数据
    import can
except ImportError:  # pragma: no cover - 打包时一定带上
    can = None  # type: ignore

FIELDS = [
    "seq", "timestamp", "monotonic", "channel", "can_id_hex", "can_id_dec",
    "is_extended", "is_remote", "dlc", "data_hex", "pgn", "pgn_hex",
    "speed_kmh", "rpm", "gear", "gear_text", "gear_raw",
    "service_brake", "parking_brake", "source",
]

# 界面表格使用的紧凑行：(相对时间, CAN ID, PGN, DLC, 数据, 车速, 转速, 挡位, 脚刹, 手刹)
UiRow = tuple


# --------------------------------------------------------------------------- 仿真数据
def _sim_profile(t: float) -> tuple[float, str, int, int]:
    """按时间生成 (车速 km/h, 挡位短码, 行车制动, 驻车制动)。

    90 秒一个循环：起步 → 巡航 → 制动停车 → 空挡怠速 → 倒车 → 加速超速。
    固定脚本便于自检断言，也能让演示画面有内容可看。
    """
    cycle = t % 90.0
    service = 0
    parking = 0
    if cycle < 8:
        speed, gear = 0.0, "N"
        parking = 1
    elif cycle < 26:
        speed = (cycle - 8) / 18.0 * 58.0
        gear = _gear_for_speed(speed)
    elif cycle < 48:
        speed = 58.0 + 4.0 * math.sin(cycle / 3.0)
        gear = _gear_for_speed(speed)
    elif cycle < 56:
        speed = max(0.0, 58.0 * (1.0 - (cycle - 48) / 8.0))
        gear = _gear_for_speed(speed)
        service = 1
    elif cycle < 64:
        speed, gear = 0.0, "N"
        parking = 1
    elif cycle < 74:
        speed = -(cycle - 64) / 10.0 * 9.0
        gear = "R"
        service = 1 if cycle < 66 else 0
    elif cycle < 88:
        speed = (cycle - 74) / 14.0 * 86.0
        gear = _gear_for_speed(speed)
    else:
        speed = 86.0 - (cycle - 88) / 2.0 * 20.0
        gear = _gear_for_speed(speed)
        service = 1
    return round(speed, 2), gear, service, parking


def _gear_for_speed(speed: float) -> str:
    if speed <= 0.5:
        return "N"
    for limit, gear in ((12, "1"), (22, "2"), (34, "3"), (46, "4"), (58, "5")):
        if speed < limit:
            return gear
    return "6"


def _encode_speed(speed: float, service: int, parking: int, p: DecodeParams) -> bytes:
    data = bytearray(8)
    raw = int(round(abs(speed) * 256)) & 0xFFFF
    if 0 <= p.speed_byte < 7:
        data[p.speed_byte] = raw & 0xFF
        data[p.speed_byte + 1] = (raw >> 8) & 0xFF
    if 0 <= p.service_brake_byte < 8:
        data[p.service_brake_byte] |= (service & 1) << p.service_brake_bit
    if 0 <= p.parking_brake_byte < 8:
        data[p.parking_brake_byte] |= (parking & 1) << p.parking_brake_bit
    return bytes(data)


def _encode_rpm(rpm: float, p: DecodeParams) -> bytes:
    data = bytearray(8)
    raw = int(round(rpm / 0.125)) & 0xFFFF
    if 0 <= p.rpm_byte < 7:
        data[p.rpm_byte] = raw & 0xFF
        data[p.rpm_byte + 1] = (raw >> 8) & 0xFF
    return bytes(data)


def _encode_gear(gear: str, p: DecodeParams) -> bytes:
    data = bytearray(8)
    reverse = {v: k for k, v in GEAR_CODES_EXT.items()}
    raw = reverse.get(gear, 0xFF)
    if 0 <= p.gear_byte < 8:
        data[p.gear_byte] = raw
    return bytes(data)


class _SimBus:
    """生成模拟 J1939 报文，接口与真实总线一致（可迭代 + shutdown）。"""

    def __init__(self, params: DecodeParams, stop_event: threading.Event):
        self.params = params
        self.stop_event = stop_event

    def __iter__(self) -> Iterable:
        t0 = time.time()
        tick = 0
        while not self.stop_event.is_set():
            t = time.time() - t0
            speed, gear, service, parking = _sim_profile(t)
            rpm = 620.0 + max(0.0, speed) * 24.0 + 6.0 * math.sin(t * 3)
            msgs = []
            # 车速 10Hz、转速 20Hz、挡位 5Hz、冷却液温度 1Hz
            if tick % 10 == 0:
                msgs.append(can.Message(
                    arbitration_id=0x18FEF100, is_extended_id=True, channel="sim",
                    data=_encode_speed(speed, service, parking, self.params), timestamp=time.time()))
            if tick % 5 == 0:
                msgs.append(can.Message(
                    arbitration_id=0x18F00400, is_extended_id=True, channel="sim",
                    data=_encode_rpm(rpm, self.params), timestamp=time.time()))
            if tick % 20 == 0:
                msgs.append(can.Message(
                    arbitration_id=0x18F00500, is_extended_id=True, channel="sim",
                    data=_encode_gear(gear, self.params), timestamp=time.time()))
            if tick % 100 == 0:
                temp = bytearray(8)
                temp[0] = int(80 + 40) & 0xFF       # 冷却液 80℃
                msgs.append(can.Message(
                    arbitration_id=0x18FEEE00, is_extended_id=True, channel="sim",
                    data=bytes(temp), timestamp=time.time()))
            for msg in msgs:
                yield msg
            tick += 1
            time.sleep(0.01)

    def shutdown(self) -> None:
        return None


# --------------------------------------------------------------------------- 录制器
class Recorder:
    """管理一次录制会话。"""

    def __init__(self, cfg: Mapping[str, Any], on_error: Optional[Callable[[str], None]] = None):
        self.cfg = dict(cfg)
        self.params = DecodeParams.from_config(self.cfg)
        self.on_error = on_error

        self.running = False
        self.out_dir: Optional[str] = None
        self.parts: list[str] = []
        self.error: Optional[str] = None

        self.t0 = 0.0
        self.started_at = ""
        self.seq = 0
        self._part_index = 0
        self._rows_in_part = 0
        self._max_bytes = max(0, int(self.cfg.get("max_file_mb") or 0)) * 1024 * 1024

        self._csv_file = None
        self._csv_writer = None
        self._jsonl_file = None
        self._blf_writer = None
        self._csv_path = ""
        self._jsonl_path = ""
        self._blf_path = ""

        self.bus: Any = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

        self.stats = {
            "total": 0, "extended": 0, "remote": 0,
            "speed_n": 0, "speed_min": None, "speed_max": None, "speed_sum": 0.0,
            "rpm_n": 0, "rpm_min": None, "rpm_max": None, "rpm_sum": 0.0,
            "gear_n": 0, "gear_counts": {},
            "service_brake_on": 0, "parking_brake_on": 0,
            "service_brake_events": 0, "parking_brake_events": 0,
        }
        self.pgn_counts: dict[int, int] = {}
        self.latest = {
            "speed_kmh": None, "rpm": None, "gear": None,
            "service_brake": None, "parking_brake": None,
        }
        self._ui_buf: deque = deque(maxlen=8000)
        self._rates: deque = deque(maxlen=4000)   # (时间, 位数)
        self._prev_brake = {"service_brake": None, "parking_brake": None}
        self._last_row: Optional[dict] = None
        self.ended_elapsed = 0.0

    # ------------------------------------------------------------------ 文件
    def _part_names(self, index: int) -> tuple[str, str, str]:
        suffix = "" if index == 1 else f"_part{index:03d}"
        base = os.path.join(self.out_dir or ".", f"messages{suffix}")
        return base + ".csv", base + ".jsonl", base + ".blf"

    def _open_part(self, index: int) -> None:
        self._part_index = index
        self._rows_in_part = 0
        self._csv_path, self._jsonl_path, self._blf_path = self._part_names(index)
        self._csv_file = open(self._csv_path, "w", newline="", encoding="utf-8-sig")
        self._csv_writer = csv.writer(self._csv_file)
        self._csv_writer.writerow(FIELDS)
        self._jsonl_file = open(self._jsonl_path, "w", encoding="utf-8")
        self._blf_writer = None
        if can is not None:
            try:
                self._blf_writer = can.BLFWriter(self._blf_path)
            except Exception:
                self._blf_writer = None
        self.parts.append(os.path.basename(self._csv_path))

    def _close_part(self) -> None:
        for fh in (self._csv_file, self._jsonl_file):
            try:
                if fh:
                    fh.flush()
                    fh.close()
            except Exception:
                pass
        self._csv_file = None
        self._jsonl_file = None
        if self._blf_writer is not None:
            try:
                self._blf_writer.stop()
            except Exception:
                pass
            self._blf_writer = None

    def _maybe_rotate(self) -> None:
        if not self._max_bytes or not self._csv_path:
            return
        if self._rows_in_part % 256 != 0:
            return
        try:
            if os.path.getsize(self._csv_path) < self._max_bytes:
                return
        except OSError:
            return
        self._close_part()
        self._open_part(self._part_index + 1)

    # ------------------------------------------------------------------ 总线
    def _make_bus(self):
        if can is None:
            raise RuntimeError("未安装 python-can，请先执行 pip install -r requirements.txt")
        itf = str(self.cfg.get("interface", "serial"))
        ch = str(self.cfg.get("channel", "") or "").strip()
        br = int(float(self.cfg.get("bitrate", 250000) or 250000))
        serial_baud = int(float(self.cfg.get("serial_baud", 115200) or 115200))

        try:
            if itf == "virtual_sim":
                return _SimBus(self.params, self._stop_event)
            if itf == "virtual":
                return can.Bus(interface="virtual", channel=ch or "vcan0",
                               receive_own_messages=True)
            if itf == "socketcan":
                return can.Bus(interface="socketcan", channel=ch or "can0", bitrate=br)
            if itf == "serial":
                if not ch:
                    raise RuntimeError("串口模式需要填写通道，例如 COM3 或 /dev/ttyACM0")
                return can.Bus(interface="serial", channel=ch,
                               baudrate=serial_baud, bitrate=br)
            if itf == "pcan":
                return can.Bus(interface="pcan", channel=ch or "PCAN_USBBUS1", bitrate=br)
            if itf == "kvaser":
                return can.Bus(interface="kvaser", channel=int(ch or 0), bitrate=br)
            if itf == "usb2can":
                return can.Bus(interface="usb2can", channel=ch, bitrate=br)
        except RuntimeError:
            raise
        except Exception as exc:  # 驱动缺失、端口占用等
            raise RuntimeError(f"打开 {itf} 接口失败：{exc}") from exc
        raise RuntimeError(f"不支持的接口: {itf}")

    # ------------------------------------------------------------------ 单帧
    def _handle_msg(self, msg: Any) -> None:
        data = bytes(getattr(msg, "data", b"") or b"")
        cid = int(msg.arbitration_id)
        ext = bool(getattr(msg, "is_extended_id", True))
        remote = bool(getattr(msg, "is_remote_frame", False))
        pgn = pgn_from_id(cid, ext)
        sig = decode_frame(cid, data, ext, self.params)
        now = time.time()
        rel = now - self.t0
        self.seq += 1

        gear = sig["gear"]
        row = {
            "seq": self.seq,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            "monotonic": f"{rel:.6f}",
            "channel": str(getattr(msg, "channel", "") or ""),
            "can_id_hex": f"{cid:08X}" if ext else f"{cid:03X}",
            "can_id_dec": cid,
            "is_extended": int(ext),
            "is_remote": int(remote),
            "dlc": len(data),
            "data_hex": data.hex().upper(),
            "pgn": pgn if pgn is not None else "",
            "pgn_hex": f"{pgn:04X}" if pgn is not None else "",
            "speed_kmh": "" if sig["speed_kmh"] is None else sig["speed_kmh"],
            "rpm": "" if sig["rpm"] is None else sig["rpm"],
            "gear": gear or "",
            "gear_text": gear_text(gear) if gear else "",
            "gear_raw": "" if sig["gear_raw"] is None else sig["gear_raw"],
            "service_brake": "" if sig["service_brake"] is None else sig["service_brake"],
            "parking_brake": "" if sig["parking_brake"] is None else sig["parking_brake"],
            "source": "sim" if self.cfg.get("interface") == "virtual_sim" else "bus",
        }

        # ---- 统计 ----
        bits = (67 if ext else 47) + 8 * len(data)
        with self._lock:
            st = self.stats
            st["total"] += 1
            if ext:
                st["extended"] += 1
            if remote:
                st["remote"] += 1
            if pgn is not None:
                self.pgn_counts[pgn] = self.pgn_counts.get(pgn, 0) + 1
            if row["speed_kmh"] != "":
                v = row["speed_kmh"]
                st["speed_n"] += 1
                st["speed_sum"] += v
                st["speed_min"] = v if st["speed_min"] is None else min(st["speed_min"], v)
                st["speed_max"] = v if st["speed_max"] is None else max(st["speed_max"], v)
                self.latest["speed_kmh"] = v
            if row["rpm"] != "":
                r = row["rpm"]
                st["rpm_n"] += 1
                st["rpm_sum"] += r
                st["rpm_min"] = r if st["rpm_min"] is None else min(st["rpm_min"], r)
                st["rpm_max"] = r if st["rpm_max"] is None else max(st["rpm_max"], r)
                self.latest["rpm"] = r
            if gear:
                st["gear_n"] += 1
                st["gear_counts"][gear] = st["gear_counts"].get(gear, 0) + 1
                self.latest["gear"] = gear
            for key in ("service_brake", "parking_brake"):
                val = row[key]
                if val != "":
                    self.latest[key] = val
                    if val == 1:
                        st[f"{key}_on"] += 1
                    if self._prev_brake[key] == 0 and val == 1:
                        st[f"{key}_events"] += 1
                    self._prev_brake[key] = val
            self._rates.append((now, bits))

        # ---- 落盘 ----
        self._csv_writer.writerow([row[k] for k in FIELDS])
        self._jsonl_file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        if self._blf_writer is not None:
            try:
                self._blf_writer.on_message_received(msg)
            except Exception:
                self._blf_writer = None
        self._rows_in_part += 1
        self._last_row = row

        self._ui_buf.append((
            rel, row["can_id_hex"], row["pgn_hex"], row["dlc"], row["data_hex"],
            row["speed_kmh"], row["rpm"], row["gear"], row["service_brake"], row["parking_brake"],
        ))
        self._maybe_rotate()

    # ------------------------------------------------------------------ 线程
    def _rx_loop(self) -> None:
        try:
            if isinstance(self.bus, _SimBus):
                for msg in self.bus:
                    if self._stop_event.is_set():
                        break
                    self._handle_msg(msg)
                return
            while not self._stop_event.is_set():
                try:
                    msg = self.bus.recv(timeout=0.2)
                except Exception as exc:
                    self.error = str(exc)
                    if self.on_error:
                        self.on_error(str(exc))
                    break
                if msg is not None:
                    self._handle_msg(msg)
        except Exception as exc:  # pragma: no cover - 现场异常兜底
            self.error = str(exc)
            if self.on_error:
                self.on_error(str(exc))

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> str:
        if self.running:
            return self.out_dir or ""
        base = str(self.cfg.get("out_dir") or os.getcwd())
        prefix = (str(self.cfg.get("prefix") or "canlog")).strip() or "canlog"
        safe_prefix = "".join(c for c in prefix if c not in '\\/:*?"<>|').strip() or "canlog"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.out_dir = os.path.join(base, f"{safe_prefix}_{stamp}")
        os.makedirs(self.out_dir, exist_ok=True)
        self.parts = []
        self._open_part(1)

        try:
            self.bus = self._make_bus()
        except Exception:
            self._close_part()
            try:
                if os.path.isdir(self.out_dir) and not os.listdir(self.out_dir):
                    os.rmdir(self.out_dir)
            except OSError:
                pass
            self.out_dir = None
            raise
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.t0 = time.time()
        self._stop_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._rx_loop, name="can-rx", daemon=True)
        self._thread.start()
        return self.out_dir

    def stop(self) -> str:
        if not self.running and not self._thread:
            return self.out_dir or ""
        self.running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        try:
            if self.bus is not None and hasattr(self.bus, "shutdown"):
                self.bus.shutdown()
        except Exception:
            pass
        self._close_part()
        self.ended_elapsed = (time.time() - self.t0) if self.t0 else 0.0
        self.write_summary()
        return self.out_dir or ""

    # ------------------------------------------------------------------ 取数
    def drain(self, limit: int = 400) -> list[UiRow]:
        """取走最近的界面行（录制线程与界面解耦的关键）。"""
        out: list[UiRow] = []
        try:
            with self._lock:
                n = min(limit, len(self._ui_buf))
                for _ in range(n):
                    out.append(self._ui_buf.popleft())
        except IndexError:
            pass
        return out

    def _rate(self) -> tuple[float, float]:
        now = time.time()
        with self._lock:
            while self._rates and now - self._rates[0][0] > 1.0:
                self._rates.popleft()
            n = len(self._rates)
            bits = sum(b for _, b in self._rates)
        return float(n), bits

    def snapshot(self) -> dict:
        fps, bits = self._rate()
        with self._lock:
            st = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.stats.items()}
            pgn_counts = dict(self.pgn_counts)
            latest = dict(self.latest)
        bitrate = max(1, int(float(self.cfg.get("bitrate", 250000) or 250000)))
        size = 0
        for path in (self._csv_path, self._jsonl_path, self._blf_path):
            try:
                size += os.path.getsize(path)
            except OSError:
                pass
        return {
            "stats": st,
            "pgn_counts": pgn_counts,
            "latest": latest,
            "fps": fps,
            "load": min(100.0, bits * 1.0 / bitrate * 100.0),
            "elapsed": (time.time() - self.t0) if self.running else self.ended_elapsed,
            "bytes": size,
            "parts": self._part_index,
            "out_dir": self.out_dir,
            "avg_speed": (st["speed_sum"] / st["speed_n"]) if st["speed_n"] else None,
            "avg_rpm": (st["rpm_sum"] / st["rpm_n"]) if st["rpm_n"] else None,
            "error": self.error,
        }

    # ------------------------------------------------------------------ 汇总
    def write_summary(self) -> Optional[str]:
        if not self.out_dir:
            return None
        with self._lock:
            stats = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.stats.items()}
            pgn_counts = dict(self.pgn_counts)
        end = datetime.now()
        duration = max(0.0, time.time() - self.t0) if self.t0 else 0.0
        stats["duration_s"] = round(duration, 3)
        stats["avg_speed"] = round(stats["speed_sum"] / stats["speed_n"], 3) if stats["speed_n"] else None
        stats["avg_rpm"] = round(stats["rpm_sum"] / stats["rpm_n"], 3) if stats["rpm_n"] else None
        data = {
            "schema_version": 2,
            "app": "CANRecorder",
            "started_at": self.started_at,
            "ended_at": end.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": round(duration, 3),
            "interface": self.cfg.get("interface"),
            "channel": self.cfg.get("channel"),
            "bitrate": int(float(self.cfg.get("bitrate", 250000) or 250000)),
            "prefix": self.cfg.get("prefix"),
            "j1939": dict(self.params.to_dict(), gear_codes_ext=GEAR_CODES_EXT),
            "stats": stats,
            "pgn_counts": {str(k): v for k, v in sorted(pgn_counts.items())},
            "files": {
                "csv": os.path.basename(self._csv_path),
                "jsonl": os.path.basename(self._jsonl_path),
                "blf": os.path.basename(self._blf_path),
            },
            "parts": list(self.parts),
            "columns": FIELDS,
            "error": self.error,
        }
        path = os.path.join(self.out_dir, "summary.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return path
