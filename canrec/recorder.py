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
import shutil
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional

from . import __version__
from .bus import open_bus
from .config import default_data_dir
from .j1939 import (
    DecodeParams,
    GEAR_CODES_EXT,
    decode_frame as decode_j1939_frame,
    gear_text,
    pgn_from_id,
)
from .protocols import RawFrame, create as create_protocol

try:  # 允许无 python-can 的环境下仍能启动界面查看历史数据
    import can
except ImportError:  # pragma: no cover - 打包时一定带上
    can = None  # type: ignore

FIELDS = [
    "seq", "timestamp", "monotonic", "channel", "can_id_hex", "can_id_dec",
    "is_extended", "is_remote", "dlc", "data_hex", "pgn", "pgn_hex",
    "speed_kmh", "rpm", "gear", "gear_text", "gear_raw",
    "service_brake", "parking_brake", "source", "signals",
]

# 界面表格使用的紧凑行：(相对时间, CAN ID, PGN, DLC, 数据, 车速, 转速, 挡位, 脚刹, 手刹)
UiRow = tuple

# sessions.csv 的列（数据根目录下的录制索引）
SESSION_FIELDS = [
    "started_at", "ended_at", "duration_s", "frames", "prefix",
    "interface", "channel", "bitrate", "folder", "status", "size_mb",
]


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
        # 按真实时间补帧，而不是按循环次数。CI runner 上 sleep(0.01) 可能实际
        # 30ms+，按 tick 计数会掉帧（1.6s 只录到十几帧），导致测试不稳定。
        t0 = time.time()
        next_at = {"speed": t0, "rpm": t0, "gear": t0, "temp": t0}
        period = {"speed": 0.1, "rpm": 0.05, "gear": 0.2, "temp": 1.0}
        while not self.stop_event.is_set():
            now = time.time()
            msgs = []

            # 车速 + 制动开关 10Hz
            while next_at["speed"] <= now and not self.stop_event.is_set():
                st = next_at["speed"] - t0
                speed, _gear, service, parking = _sim_profile(st)
                msgs.append(can.Message(
                    arbitration_id=0x18FEF100, is_extended_id=True, channel="sim",
                    data=_encode_speed(speed, service, parking, self.params),
                    timestamp=next_at["speed"]))
                next_at["speed"] += period["speed"]

            # 转速 20Hz
            while next_at["rpm"] <= now and not self.stop_event.is_set():
                st = next_at["rpm"] - t0
                speed, _gear, _service, _parking = _sim_profile(st)
                rpm = 620.0 + max(0.0, speed) * 24.0 + 6.0 * math.sin(st * 3)
                msgs.append(can.Message(
                    arbitration_id=0x18F00400, is_extended_id=True, channel="sim",
                    data=_encode_rpm(rpm, self.params), timestamp=next_at["rpm"]))
                next_at["rpm"] += period["rpm"]

            # 挡位 5Hz
            while next_at["gear"] <= now and not self.stop_event.is_set():
                st = next_at["gear"] - t0
                _speed, gear, _service, _parking = _sim_profile(st)
                msgs.append(can.Message(
                    arbitration_id=0x18F00500, is_extended_id=True, channel="sim",
                    data=_encode_gear(gear, self.params), timestamp=next_at["gear"]))
                next_at["gear"] += period["gear"]

            # 冷却液温度 1Hz
            while next_at["temp"] <= now and not self.stop_event.is_set():
                temp = bytearray(8)
                temp[0] = 120 & 0xFF             # 冷却液 80℃ + 40 偏移
                msgs.append(can.Message(
                    arbitration_id=0x18FEEE00, is_extended_id=True, channel="sim",
                    data=bytes(temp), timestamp=next_at["temp"]))
                next_at["temp"] += period["temp"]

            for msg in msgs:
                yield msg
            # 只用于让出 CPU，帧率由上面的时间戳决定
            time.sleep(0.005)

    def shutdown(self) -> None:
        return None


# --------------------------------------------------------------------------- 录制器
class Recorder:
    """管理一次录制会话。"""

    def __init__(self, cfg: Mapping[str, Any], on_error: Optional[Callable[[str], None]] = None):
        self.cfg = dict(cfg)
        self.params = DecodeParams.from_config(self.cfg)
        self.protocol_name = str(self.cfg.get("protocol") or "j1939")
        self.plugin = create_protocol(self.protocol_name, self.cfg)
        self.protocol_name = self.plugin.name
        self.signal_specs = [s.to_dict() for s in self.plugin.signal_specs()]
        self.on_error = on_error

        self.running = False
        self.out_dir: Optional[str] = None
        self.parts: list[str] = []
        self.error: Optional[str] = None

        self.t0 = 0.0
        self.started_at = ""
        self.started_dt: Optional[datetime] = None
        self.start_epoch = 0.0
        self.base_dir: Optional[str] = None
        self.seq = 0
        self._part_index = 0
        self._rows_in_part = 0
        self._max_bytes = max(0, int(self.cfg.get("max_file_mb") or 0)) * 1024 * 1024
        # 实时落盘：每秒把缓冲刷到系统，每 10 秒 fsync 一次，进程崩溃/断电也尽量少丢
        self._flush_seconds = max(0.2, float(self.cfg.get("flush_seconds", 1.0) or 1.0))
        self._fsync_seconds = 10.0
        self._last_flush = 0.0
        self._last_fsync = 0.0
        # 录制中定期刷新 summary.json，进程被杀也能看到大致进度
        self._summary_seconds = 5.0
        self._last_summary = 0.0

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
            "signal_counts": {},
        }
        self.pgn_counts: dict[int, int] = {}
        self.latest = {
            "speed_kmh": None, "rpm": None, "gear": None,
            "service_brake": None, "parking_brake": None,
        }
        self.latest_signals: dict[str, Any] = {}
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
        self._csv_file.flush()          # 表头立刻可见，录制中也能被别的程序读
        self._jsonl_file = open(self._jsonl_path, "w", encoding="utf-8")
        self._blf_writer = None
        if can is not None:
            try:
                self._blf_writer = can.BLFWriter(self._blf_path)
            except Exception:
                self._blf_writer = None
        self.parts.append(os.path.basename(self._csv_path))
        now = time.time()
        self._last_flush = now
        self._last_fsync = now

    def _close_part(self) -> None:
        for fh in (self._csv_file, self._jsonl_file):
            try:
                if fh:
                    fh.flush()
                    try:
                        os.fsync(fh.fileno())
                    except OSError:
                        pass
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

    def _flush_buffers(self, now: Optional[float] = None, force: bool = False) -> None:
        """把 CSV/JSONL 缓冲刷到磁盘，保证“边录边能看到数据”。"""
        now = time.time() if now is None else now
        if not force and now - self._last_flush < self._flush_seconds:
            return
        for fh in (self._csv_file, self._jsonl_file):
            try:
                if fh:
                    fh.flush()
            except Exception:
                pass
        self._last_flush = now
        if self._fsync_seconds <= 0:
            return
        if force or now - self._last_fsync >= self._fsync_seconds:
            for fh in (self._csv_file, self._jsonl_file):
                try:
                    if fh:
                        os.fsync(fh.fileno())
                except Exception:
                    pass
            self._last_fsync = now

    def _maybe_write_summary(self, now: Optional[float] = None) -> None:
        """录制中每 ``_summary_seconds`` 刷新一次 summary.json。

        只在开始/结束各写一次的话，崩溃后看到的 ``stats.total`` 永远是 0，
        现场排查会误以为一帧都没收到。
        """
        now = time.time() if now is None else now
        if now - self._last_summary < self._summary_seconds:
            return
        self._last_summary = now
        try:
            self.write_summary(status="recording")
        except Exception:  # noqa: BLE001 - 刷新失败不能影响录制
            pass
        try:
            self._update_sessions("recording")
        except Exception:  # noqa: BLE001
            pass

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
        itf = str(self.cfg.get("interface", "serial"))
        if itf == "virtual_sim":
            return _SimBus(self.params, self._stop_event)
        return open_bus(
            itf,
            str(self.cfg.get("channel", "") or ""),
            int(float(self.cfg.get("bitrate", 250000) or 250000)),
            int(float(self.cfg.get("serial_baud", 115200) or 115200)),
        )

    # ------------------------------------------------------------------ 单帧
    def _handle_msg(self, msg: Any) -> None:
        data = bytes(getattr(msg, "data", b"") or b"")
        cid = int(msg.arbitration_id)
        ext = bool(getattr(msg, "is_extended_id", True))
        remote = bool(getattr(msg, "is_remote_frame", False))
        now = time.time()
        raw_frame = RawFrame(now, cid, ext, data, remote,
                             str(getattr(msg, "channel", "") or ""))
        try:
            sig = self.plugin.decode(raw_frame)
        except Exception:
            sig = {}
        if self.protocol_name == "j1939":
            # 保留 J1939 专有列的完整行为（gear_raw / gear_text 等）
            dec = decode_j1939_frame(cid, data, ext, self.params)
            pgn = dec.get("pgn") if "pgn" in dec else pgn_from_id(cid, ext)
        else:
            dec = {}
            pgn = sig.get("pgn")
        rel = now - self.t0
        self.seq += 1

        gear = dec.get("gear")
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
            "speed_kmh": "" if dec.get("speed_kmh") is None else dec["speed_kmh"],
            "rpm": "" if dec.get("rpm") is None else dec["rpm"],
            "gear": gear or "",
            "gear_text": gear_text(gear) if gear else "",
            "gear_raw": "" if dec.get("gear_raw") is None else dec["gear_raw"],
            "service_brake": "" if dec.get("service_brake") is None else dec["service_brake"],
            "parking_brake": "" if dec.get("parking_brake") is None else dec["parking_brake"],
            "source": "sim" if self.cfg.get("interface") == "virtual_sim" else "bus",
            "signals": json.dumps(sig, ensure_ascii=False, separators=(",", ":")),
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
            for key, value in sig.items():
                if value is None:
                    continue
                self.latest_signals[key] = value
                st["signal_counts"][key] = st["signal_counts"].get(key, 0) + 1
            self._rates.append((now, bits))

        # ---- 落盘 ----
        self._csv_writer.writerow([row[k] for k in FIELDS])
        self._jsonl_file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        if self._blf_writer is not None:
            try:
                self._blf_writer.on_message_received(msg)
            except Exception:
                self._blf_writer = None
        self._flush_buffers(now)
        self._maybe_write_summary(now)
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
        base = str(self.cfg.get("out_dir") or default_data_dir())
        self.base_dir = base
        prefix = (str(self.cfg.get("prefix") or "canlog")).strip() or "canlog"
        safe_prefix = "".join(c for c in prefix if c not in '\\/:*?"<>|').strip() or "canlog"

        now = datetime.now()
        self.started_dt = now
        self.started_at = now.strftime("%Y-%m-%d %H:%M:%S")
        self.start_epoch = now.timestamp()
        day_dir = os.path.join(base, now.strftime("%Y-%m-%d"))
        stem = f"{safe_prefix}_{now.strftime('%Y%m%d_%H%M%S')}"
        out_dir = os.path.join(day_dir, stem)
        suffix = 2
        while os.path.exists(out_dir):
            out_dir = os.path.join(day_dir, f"{stem}_{suffix}")
            suffix += 1
        self.out_dir = out_dir
        os.makedirs(self.out_dir, exist_ok=False)
        # 目录说明只在缺失时补写：data 目录可能是安装包/版本库预先建好的，
        # 那时也该有一份说明
        if not os.path.isfile(os.path.join(base, "README.txt")):
            self._write_readme(base)

        self.parts = []
        self._open_part(1)

        try:
            self.bus = self._make_bus()
        except Exception:
            self._close_part()
            shutil.rmtree(self.out_dir, ignore_errors=True)
            self.out_dir = None
            raise

        self.t0 = time.time()
        self._stop_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._rx_loop, name="can-rx", daemon=True)
        self._thread.start()
        # 先落一份 summary：即使程序崩溃/断电，也能从开始时间、口径追溯这次录制
        self._last_summary = time.time()
        self.write_summary(status="recording")
        self._update_sessions("recording")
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
        self.write_summary(status="finished")
        self._update_sessions("finished")
        return self.out_dir or ""

    def _write_readme(self, base: str) -> None:
        path = os.path.join(base, "README.txt")
        if os.path.exists(path):
            return
        text = (
            "CAN 录制数据目录\n"
            "================\n\n"
            "目录结构：\n"
            "  <日期>/<前缀>_<开始时间>/    每次录制一个批次\n"
            "    messages.csv               人读 / Excel\n"
            "    messages.jsonl             每行一条 JSON，程序解析首选\n"
            "    messages.blf               CANoe / CANalyzer 可回放\n"
            "    summary.json               开始时间、解析口径、统计\n"
            "    messages_part002.*         超过单卷上限后的分卷\n\n"
            "  sessions.csv                 所有批次的索引（按开始时间排序）\n\n"
            "目录名里的时间就是录制开始时间；summary.json 里还有 start_epoch。\n"
        )
        try:
            with open(path, "w", encoding="utf-8-sig") as fh:
                fh.write(text)
        except OSError:
            pass

    def _update_sessions(self, status: str) -> None:
        """维护数据根目录下的 sessions.csv 索引，按开始时间记录每次录制。"""
        if not self.out_dir or not self.base_dir:
            return
        index_path = os.path.join(self.base_dir, "sessions.csv")
        folder = os.path.relpath(self.out_dir, self.base_dir).replace("\\", "/")
        rows: list[dict] = []
        try:
            if os.path.isfile(index_path):
                with open(index_path, "r", encoding="utf-8-sig", newline="") as fh:
                    rows = [r for r in csv.DictReader(fh) if r.get("folder")]
        except OSError:
            rows = []
        rows = [r for r in rows if r.get("folder") != folder]

        size = 0
        try:
            for name in os.listdir(self.out_dir):
                full = os.path.join(self.out_dir, name)
                if os.path.isfile(full):
                    size += os.path.getsize(full)
        except OSError:
            pass
        duration = (self.ended_elapsed if status != "recording"
                    else (time.time() - self.t0 if self.t0 else 0.0))
        rows.append({
            "started_at": self.started_at,
            "ended_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status != "recording" else "",
            "duration_s": f"{duration:.1f}",
            "frames": int(self.stats.get("total", 0)),
            "prefix": self.cfg.get("prefix", ""),
            "interface": self.cfg.get("interface", ""),
            "channel": self.cfg.get("channel", ""),
            "bitrate": int(float(self.cfg.get("bitrate", 250000) or 250000)),
            "folder": folder,
            "status": status,
            "size_mb": f"{size / 1048576:.2f}",
        })
        rows.sort(key=lambda r: str(r.get("started_at", "")))
        # 唯一临时名：录制中 start/stop 与界面刷新可能并发写索引，
        # 固定 .tmp 名会让两个线程交错写同一文件，产生损坏 CSV。
        tmp = f"{index_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:
                writer = csv.DictWriter(fh, fieldnames=SESSION_FIELDS, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({k: row.get(k, "") for k in SESSION_FIELDS})
            os.replace(tmp, index_path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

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
            signals_latest = dict(self.latest_signals)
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
            "signals": signals_latest,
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
    def write_summary(self, status: str = "finished") -> Optional[str]:
        if not self.out_dir:
            return None
        with self._lock:
            stats = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.stats.items()}
            pgn_counts = dict(self.pgn_counts)
        end = datetime.now()
        if status == "finished":
            duration = self.ended_elapsed
        elif self.running:
            duration = max(0.0, time.time() - self.t0) if self.t0 else 0.0
        else:
            duration = self.ended_elapsed
        stats["duration_s"] = round(duration, 3)
        stats["avg_speed"] = round(stats["speed_sum"] / stats["speed_n"], 3) if stats["speed_n"] else None
        stats["avg_rpm"] = round(stats["rpm_sum"] / stats["rpm_n"], 3) if stats["rpm_n"] else None
        data = {
            "schema_version": 2,
            "app": "CANRecorder",
            "app_version": __version__,
            "status": status,
            "started_at": self.started_at,
            "start_epoch": round(self.start_epoch, 3),
            "ended_at": end.strftime("%Y-%m-%d %H:%M:%S") if status == "finished" else "",
            "duration_s": round(duration, 3),
            "interface": self.cfg.get("interface"),
            "channel": self.cfg.get("channel"),
            "bitrate": int(float(self.cfg.get("bitrate", 250000) or 250000)),
            "prefix": self.cfg.get("prefix"),
            "j1939": dict(self.params.to_dict(), gear_codes_ext=GEAR_CODES_EXT),
            "protocol": self.protocol_name,
            "protocol_config": {
                k: self.cfg[k] for k in (
                    "protocol", "dbc_path", "canopen_eds", "isotp_timeout",
                    "speed_byte", "rpm_byte", "gear_byte",
                    "service_brake_byte", "service_brake_bit",
                    "parking_brake_byte", "parking_brake_bit", "brake_active_level",
                ) if k in self.cfg
            },
            "signal_schema": self.signal_specs,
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
        # 唯一临时名：录制中 start/stop 与界面刷新可能并发写汇总，
        # 固定 .tmp 名会让两个线程交错写同一文件，产生 "Extra data" 损坏 JSON。
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, path)
        except OSError:
            return None
        return path
