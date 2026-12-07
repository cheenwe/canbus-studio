"""核心逻辑单元测试（不依赖界面，CI 三平台都会跑）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from canrec.analysis import (  # noqa: E402
    build_events,
    compute_stats,
    decimate,
    export_signals_csv,
    gear_distribution,
    resample,
    value_at,
)
from canrec.config import Config  # noqa: E402
from canrec.j1939 import (  # noqa: E402
    DecodeParams,
    decode_frame,
    gear_text,
    normalize_gear,
    pgn_from_id,
)
from canrec.loader import load_recording  # noqa: E402
from canrec.recorder import FIELDS, Recorder  # noqa: E402
from canrec.report import build_report  # noqa: E402

try:
    import can
except ImportError:  # pragma: no cover
    can = None


class TestDecode(unittest.TestCase):
    def setUp(self):
        self.p = DecodeParams()

    def test_speed(self):
        data = bytes([0, 0x00, 0x19, 0, 0, 0, 0, 0])
        sig = decode_frame(0x18FEF100, data, True, self.p)
        self.assertAlmostEqual(sig["speed_kmh"], 25.0, places=3)

    def test_speed_unavailable(self):
        data = bytes([0, 0xFF, 0xFF, 0, 0, 0, 0, 0])
        sig = decode_frame(0x18FEF100, data, True, self.p)
        self.assertIsNone(sig["speed_kmh"])

    def test_rpm(self):
        data = bytes([0, 0, 0, 0x40, 0x1F, 0, 0, 0])  # 0x1F40 = 8000 -> 1000 rpm
        sig = decode_frame(0x18F00400, data, True, self.p)
        self.assertAlmostEqual(sig["rpm"], 1000.0, places=3)

    def test_gear_codes(self):
        for raw, short in ((0x7C, "R"), (0x7D, "N"), (0x7E, "1"), (0x83, "6"),
                           (0xFB, "P"), (16, "R"), (3, "3")):
            sig = decode_frame(0x18F00500, bytes([0, 0, 0, raw, 0, 0, 0, 0]), True, self.p)
            self.assertEqual(sig["gear"], short, f"raw=0x{raw:02X}")
        self.assertEqual(gear_text("R"), "R（倒车）")

    def test_brakes(self):
        # 字节5 bit0=1 脚刹，bit1=0 手刹
        sig = decode_frame(0x18FEF100, bytes([0, 0, 0, 0, 0, 0x01, 0, 0]), True, self.p)
        self.assertEqual(sig["service_brake"], 1)
        self.assertEqual(sig["parking_brake"], 0)
        sig2 = decode_frame(0x18FEF100, bytes([0, 0, 0, 0, 0, 0x02, 0, 0]), True, self.p)
        self.assertEqual(sig2["service_brake"], 0)
        self.assertEqual(sig2["parking_brake"], 1)

    def test_custom_offsets(self):
        p = DecodeParams(speed_byte=3, rpm_byte=0, gear_byte=7,
                         service_brake_byte=2, service_brake_bit=3,
                         parking_brake_byte=2, parking_brake_bit=4,
                         brake_active_level=0)
        data = bytes([0, 0, 0b00010000, 0x00, 0x64, 0, 0, 0x7C])
        sig = decode_frame(0x18FEF100, data, True, p)
        self.assertAlmostEqual(sig["speed_kmh"], 100.0, places=3)
        self.assertEqual(sig["service_brake"], 1)   # 有效电平=0：bit3=0 视为踩下
        self.assertEqual(sig["parking_brake"], 0)   # bit4=1 视为松开
        gear = decode_frame(0x18F00500, data, True, p)
        self.assertEqual(gear["gear"], "R")

    def test_pgn(self):
        self.assertEqual(pgn_from_id(0x18FEF100, True), 65265)
        self.assertEqual(pgn_from_id(0x18F00400, True), 61444)
        self.assertEqual(pgn_from_id(0x18EAFFF9, True), 0xEA00)
        self.assertIsNone(pgn_from_id(0x123, False))

    def test_normalize_gear(self):
        self.assertEqual(normalize_gear("R（倒车）"), "R")
        self.assertEqual(normalize_gear("1 挡"), "1")
        self.assertEqual(normalize_gear("N（空挡）"), "N")
        self.assertIsNone(normalize_gear(""))
        self.assertIsNone(normalize_gear("未知(0x99)"))


class TestAnalysis(unittest.TestCase):
    def test_value_at(self):
        ts = [0.0, 1.0, 2.0]
        vs = [10.0, 20.0, 30.0]
        self.assertEqual(value_at(ts, vs, -1), 10.0)
        self.assertEqual(value_at(ts, vs, 0.5), 10.0)
        self.assertEqual(value_at(ts, vs, 1.0), 20.0)
        self.assertEqual(value_at(ts, vs, 99), 30.0)

    def test_decimate_keeps_spike(self):
        ts = [i * 0.01 for i in range(10000)]
        vs = [0.0] * 10000
        vs[5000] = 99.0
        pts = decimate(ts, vs, 0.0, 100.0, max_points=400)
        self.assertLessEqual(len(pts), 420)
        self.assertAlmostEqual(max(v for _, v in pts), 99.0)

    def test_stats_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _synthetic_csv(Path(tmp) / "s.csv")
            rec = load_recording(path)
            cfg = {"overspeed_alarm": 80, "harsh_brake_ms2": 3.0, "idle_seconds": 60}
            events = build_events(rec, cfg)
            stats = compute_stats(rec, cfg, events)
            self.assertAlmostEqual(stats["speed_max"], 100.0, delta=0.5)
            self.assertGreaterEqual(stats["reverse_count"], 1)
            self.assertGreaterEqual(stats["overspeed_count"], 1)
            self.assertGreaterEqual(stats["harsh_brake_count"], 1)
            self.assertGreater(stats["parking_brake_time"], 1.0)
            self.assertGreater(stats["duration"], 19.0)
            self.assertEqual(len(events), len(stats["events"]))
            gears = [g for g, _ in gear_distribution(stats)]
            self.assertIn("R", gears)

    def test_resample_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _synthetic_csv(Path(tmp) / "s.csv")
            rec = load_recording(path)
            rows = resample(rec, 1.0)
            self.assertGreater(len(rows), 15)
            out = export_signals_csv(rec, Path(tmp) / "sig.csv", 1.0)
            with open(out, encoding="utf-8-sig") as fh:
                lines = fh.read().splitlines()
            self.assertGreater(len(lines), 15)
            self.assertIn("speed_kmh", lines[0])

    def test_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _synthetic_csv(Path(tmp) / "s.csv")
            rec = load_recording(path)
            cfg = {"overspeed_alarm": 80, "harsh_brake_ms2": 3.0, "idle_seconds": 60}
            events = build_events(rec, cfg)
            stats = compute_stats(rec, cfg, events)
            out = build_report(rec, stats, events, Path(tmp) / "r.html", "test")
            html = out.read_text(encoding="utf-8")
            for token in ("<svg", "车速 / 转速曲线", "挡位时间轴", "事件清单", "解析口径"):
                self.assertIn(token, html)
            self.assertNotIn("nan", html.lower())


class TestLoader(unittest.TestCase):
    def test_old_format_gear_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.csv"
            header = ("seq,timestamp,monotonic,channel,can_id_hex,can_id_dec,is_extended,"
                      "is_remote,dlc,data_hex,pgn,pgn_hex,speed_kmh,rpm,gear,gear_raw,"
                      "service_brake,parking_brake,source\n")
            rows = []
            for i in range(10):
                rows.append(f"{i},2025-01-01 00:00:0{i}.000,{i}.0,,18FEF100,418570496,1,0,8,,"
                            f"65265,FEF1,{i * 5},800,,0,0,0,bus\n")
            path.write_text(header + "".join(rows), encoding="utf-8")
            rec = load_recording(path)
            self.assertEqual(rec.frame_total, 10)
            self.assertEqual(len(rec.speed_v), 10)

    def test_gear_column_display_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "g.csv"
            header = ("monotonic,can_id_dec,is_extended,dlc,data_hex,pgn,speed_kmh,rpm,"
                      "gear,service_brake,parking_brake\n")
            path.write_text(header + '0.0,418570496,1,8,,65265,0,,R（倒车）,0,0\n',
                            encoding="utf-8")
            rec = load_recording(path)
            self.assertEqual(rec.frames[0].gear, "R")

    def test_missing_path(self):
        with self.assertRaises(FileNotFoundError):
            load_recording("/nonexistent/path/xyz")


class TestDevices(unittest.TestCase):
    class _Port:
        def __init__(self, device, description="", hwid="", vid=None, pid=None):
            self.device = device
            self.description = description
            self.hwid = hwid
            self.vid = vid
            self.pid = pid

    def test_serial_enumeration_and_classification(self):
        from types import SimpleNamespace
        import canrec.devices as devices

        fake = [
            self._Port("COM3", "USB-SERIAL CH340 (COM3)", "USB VID:PID=1A86:7523", 0x1A86, 0x7523),
            self._Port("COM5", "CANable 2.0", "USB VID:PID=1D50:606F", 0x1D50, 0x606F),
            self._Port("COM7", "Standard Serial over Bluetooth link", ""),
            self._Port("/dev/cu.debug-console", "n/a", ""),
            self._Port("/dev/cu.usbmodem1234", "n/a", ""),
        ]
        original = devices.list_ports
        devices.list_ports = SimpleNamespace(comports=lambda: fake)
        try:
            found = devices.list_serial_devices()
        finally:
            devices.list_ports = original

        channels = [d.channel for d in found]
        self.assertIn("COM3", channels)
        self.assertIn("COM5", channels)
        self.assertNotIn("COM7", channels)                 # 蓝牙串口过滤
        self.assertNotIn("/dev/cu.debug-console", channels)
        self.assertIn("/dev/cu.usbmodem1234", channels)    # macOS USB 串口保留

        ch340 = next(d for d in found if d.channel == "COM3")
        self.assertFalse(ch340.likely_can)
        self.assertIn("CH340", ch340.note)
        canable = next(d for d in found if d.channel == "COM5")
        self.assertTrue(canable.likely_can)

    def test_summary(self):
        from canrec.devices import Device, device_summary
        self.assertIn("未检测到", device_summary([]))
        one = [Device("serial", "COM3", "USB-SERIAL CH340", "", 0x1A86, 0x7523, False, "")]
        self.assertIn("COM3", device_summary(one))

    def test_probe_virtual_sim(self):
        from canrec.devices import probe
        result = probe("virtual_sim", "sim", seconds=0.4)
        self.assertTrue(result.opened, result.error)
        self.assertGreater(result.frames, 0)
        self.assertIn("连接成功", result.message())

    def test_probe_bad_port(self):
        from canrec.devices import probe
        result = probe("serial", "COM_DOES_NOT_EXIST_9999", seconds=0.3)
        self.assertFalse(result.opened)
        self.assertTrue(result.error)
        self.assertIn("打开失败", result.message())


class TestConfig(unittest.TestCase):
    def test_roundtrip_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            cfg = Config(path=path)
            cfg["prefix"] = "abc"
            cfg["max_file_mb"] = 512
            cfg.save()
            again = Config.load(path)
            self.assertEqual(again["prefix"], "abc")
            self.assertEqual(again.get_int("max_file_mb"), 512)
            again.reset()
            self.assertEqual(again["prefix"], "canlog")

    def test_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            path.write_text("{not json", encoding="utf-8")
            cfg = Config.load(path)
            self.assertEqual(cfg["prefix"], "canlog")


@unittest.skipIf(can is None, "未安装 python-can")
class TestRecorder(unittest.TestCase):
    def _cfg(self, tmp: str) -> dict:
        return {
            "interface": "virtual", "channel": "unittest", "bitrate": "250000",
            "out_dir": tmp, "prefix": "ut", "max_file_mb": 0,
            "speed_byte": 1, "rpm_byte": 3, "gear_byte": 3,
            "service_brake_byte": 5, "service_brake_bit": 0,
            "parking_brake_byte": 5, "parking_brake_bit": 1, "brake_active_level": 1,
        }

    def test_write_and_rotate(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Recorder(self._cfg(tmp))
            out = Path(rec.start())
            rec._max_bytes = 20000      # 强制分卷
            for i in range(700):
                speed = (i % 120) * 256
                data = bytes([0, speed & 0xFF, (speed >> 8) & 0xFF, 0, 0, 0x01, 0, 0])
                msg = can.Message(arbitration_id=0x18FEF100, data=data,
                                  is_extended_id=True, channel=0, timestamp=time.time())
                rec._handle_msg(msg)
            snap = rec.snapshot()
            rec.stop()
            self.assertEqual(snap["stats"]["total"], 700)
            self.assertGreaterEqual(len(rec.parts), 2, rec.parts)
            self.assertTrue((out / "messages.csv").is_file())
            self.assertTrue((out / "messages_part002.csv").is_file())
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["stats"]["total"], 700)
            self.assertGreaterEqual(len(summary["parts"]), 2)
            with open(out / "messages.csv", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[0], FIELDS)
            # 多分卷回读（CSV 合并 + 每个 BLF 分卷都能单独打开）
            merged = load_recording(out)
            self.assertEqual(merged.frame_total, 700)
            blf_parts = sorted(out.glob("messages*.blf"))
            self.assertGreaterEqual(len(blf_parts), 2)
            total_blf = sum(load_recording(p).frame_total for p in blf_parts)
            self.assertEqual(total_blf, 700)

    def test_simulator(self):
        cfg = {
            "interface": "virtual_sim", "channel": "sim", "bitrate": "250000",
            "out_dir": tempfile.mkdtemp(), "prefix": "sim", "max_file_mb": 0,
        }
        rec = Recorder(cfg)
        out = Path(rec.start())
        time.sleep(1.6)
        rows = rec.drain(50)
        rec.stop()
        self.assertTrue(rows)
        loaded = load_recording(out)
        self.assertGreater(loaded.frame_total, 30)
        self.assertTrue(loaded.speed_v)
        self.assertTrue(loaded.gear_points)


def _synthetic_csv(path: Path) -> Path:
    """加速→超速→急刹→倒挡→停车，20 秒 10Hz。"""
    header = ("seq,timestamp,monotonic,channel,can_id_hex,can_id_dec,is_extended,is_remote,"
              "dlc,data_hex,pgn,pgn_hex,speed_kmh,rpm,gear,gear_text,gear_raw,"
              "service_brake,parking_brake,source\n")
    rows = []
    seq = 0

    def add(t: float, speed: float, gear: str, raw: int, sb: int, pb: int):
        nonlocal seq
        seq += 1
        rows.append(f"{seq},2026-01-01 00:00:{int(t) % 60:02d}.000,{t:.3f},,18FEF100,"
                    f"418570496,1,0,8,,65265,FEF1,{speed:.3f},900,{gear},,{raw},{sb},{pb},test\n")

    t = 0.0
    while t < 10.0:
        speed = min(100.0, t * 10.0)
        gear = "1" if speed < 30 else "3" if speed < 60 else "5" if speed < 90 else "6"
        raw = {"1": 0x7E, "3": 0x80, "5": 0x82, "6": 0x83}[gear]
        add(t, speed, gear, raw, 0, 0)
        t = round(t + 0.1, 3)
    while t < 12.0:
        add(t, max(20.0, 100.0 - (t - 10.0) * 40.0), "4", 0x81, 1, 0)
        t = round(t + 0.1, 3)
    while t < 15.0:
        add(t, 5.0, "R", 0x7C, 0, 0)
        t = round(t + 0.1, 3)
    while t < 20.0:
        add(t, 0.0, "N", 0x7D, 0, 1)
        t = round(t + 0.1, 3)
    path.write_text(header + "".join(rows), encoding="utf-8")
    return path


if __name__ == "__main__":
    unittest.main(verbosity=2)
