"""核心逻辑单元测试（不依赖界面，CI 三平台都会跑）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import canrec.recorder as rec_mod  # noqa: E402

from canrec.analysis import (  # noqa: E402
    build_events,
    compute_stats,
    decimate,
    export_signals_csv,
    gear_distribution,
    resample,
    value_at,
)
from canrec.config import (  # noqa: E402
    DEFAULTS,
    OLD_DEFAULT_LOG_DIR,
    Config,
    default_data_dir,
    ensure_writable_dir,
    fallback_data_dir,
    program_dir,
)
from canrec.j1939 import (  # noqa: E402
    DecodeParams,
    decode_frame,
    gear_text,
    normalize_gear,
    pgn_from_id,
)
from canrec.loader import batch_started_at, find_log_dirs, load_recording  # noqa: E402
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

    def _fake_batch(self, folder: Path, frames: int = 3) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        header = ("monotonic,can_id_dec,is_extended,dlc,data_hex,pgn,speed_kmh,rpm,"
                  "gear,service_brake,parking_brake\n")
        rows = "".join(f"{i}.0,418570496,1,8,,65265,{i},0,1,0,0\n" for i in range(frames))
        (folder / "messages.csv").write_text(header + rows, encoding="utf-8")
        (folder / "summary.json").write_text(
            json.dumps({"started_at": "2026-01-01 00:00:00", "stats": {"total": frames}}),
            encoding="utf-8")
        return folder

    def test_find_log_dirs_sorted_by_start_not_mtime(self):
        """长录制的 mtime 是结束时间，排序必须按开始时间。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            early = self._fake_batch(root / "2026-01-02" / "canlog_20260102_080000")
            late = self._fake_batch(root / "2026-01-02" / "canlog_20260102_090000")
            # 让“早开始”的那次拥有更新的 mtime（模拟它录到很晚）
            now = time.time()
            os.utime(early, (now, now))
            os.utime(late, (now - 7200, now - 7200))
            found = find_log_dirs(root)
            self.assertEqual([p.name for p in found],
                             ["canlog_20260102_090000", "canlog_20260102_080000"])

    def test_batch_started_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 有 summary.json → 以它为准
            batch = self._fake_batch(root / "2026-01-02" / "canlog_20260102_101500")
            (batch / "summary.json").write_text(
                json.dumps({"started_at": "2026-01-02 10:15:03"}), encoding="utf-8")
            self.assertEqual(batch_started_at(batch).strftime("%Y-%m-%d %H:%M:%S"),
                             "2026-01-02 10:15:03")
            # 没有 summary.json → 退回目录名里的时间
            bare = root / "2026-01-03" / "YC001_20260103_074500"
            bare.mkdir(parents=True)
            self.assertEqual(batch_started_at(bare).strftime("%Y-%m-%d %H:%M:%S"),
                             "2026-01-03 07:45:00")
            # 重名后缀 _2 也要能解析
            dup = root / "2026-01-03" / "YC001_20260103_074500_2"
            dup.mkdir(parents=True)
            self.assertEqual(batch_started_at(dup).strftime("%Y-%m-%d %H:%M:%S"),
                             "2026-01-03 07:45:00")
            # 完全无信息 → 用 mtime 兜底，不抛异常
            plain = root / "2026-01-04" / "whatever"
            plain.mkdir(parents=True)
            self.assertIsNotNone(batch_started_at(plain))
            self.assertIsNone(batch_started_at(root / "no_such_dir_xyz"))

    def test_find_log_dirs_date_layout(self):
        # data/<日期>/<前缀>_<开始时间>/ 与旧的 data/<前缀>_<时间>/ 都要能找到
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_batch(root / "2026-01-02" / "canlog_20260102_101500")
            self._fake_batch(root / "2026-01-02" / "canlog_20260102_113000")
            self._fake_batch(root / "2026-01-01" / "canlog_20260101_090000")
            self._fake_batch(root / "canlog_20251231_235900")   # v2.0 老布局
            (root / "README.txt").write_text("说明", encoding="utf-8")  # 干扰项
            (root / "2026-01-03").mkdir()                        # 空日期目录，跳过
            found = find_log_dirs(root)
            names = sorted(p.name for p in found)
            self.assertEqual(names, sorted([
                "canlog_20260102_101500", "canlog_20260102_113000",
                "canlog_20260101_090000", "canlog_20251231_235900",
            ]))
            # 返回的是批次目录本身，不是日期目录
            for p in found:
                self.assertTrue((p / "messages.csv").is_file(), p)
            self.assertEqual(find_log_dirs(root / "nope"), [])
            self.assertEqual(len(find_log_dirs(root, limit=2)), 2)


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

    def test_default_dir_is_program_data(self):
        # 默认目录必须是“程序目录/data”，不是用户文档目录
        self.assertEqual(Path(DEFAULTS["out_dir"]), default_data_dir())
        self.assertEqual(default_data_dir().name, "data")
        self.assertEqual(default_data_dir().parent, program_dir())
        self.assertNotEqual(str(default_data_dir()), OLD_DEFAULT_LOG_DIR)
        self.assertGreaterEqual(DEFAULTS["flush_seconds"], 0.1)

    def test_legacy_dir_migrated(self):
        # 老配置里存着旧默认目录 → 自动换成新默认目录
        cfg = Config({"out_dir": OLD_DEFAULT_LOG_DIR}, path=Path("/tmp/none.json"))
        self.assertEqual(cfg["out_dir"], str(default_data_dir()))
        cfg2 = Config({"out_dir": ""}, path=Path("/tmp/none.json"))
        self.assertEqual(cfg2["out_dir"], str(default_data_dir()))
        # 用户自己指定的目录不能被改写
        cfg3 = Config({"out_dir": "/data/custom"}, path=Path("/tmp/none.json"))
        self.assertEqual(cfg3["out_dir"], "/data/custom")

    def test_ensure_writable_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b"
            path, ok = ensure_writable_dir(target)
            self.assertTrue(ok)
            self.assertTrue(path.is_dir())
            # 写测试文件不能残留
            self.assertEqual(list(path.iterdir()), [])
        # 父路径是文件 → 建目录失败，返回 False 而不是抛异常
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("x", encoding="utf-8")
            _, ok = ensure_writable_dir(blocker / "sub")
            self.assertFalse(ok)

    def test_fallback_dir_outside_program_dir(self):
        fallback = fallback_data_dir()
        self.assertEqual(fallback.name, "data")
        self.assertNotEqual(fallback, default_data_dir())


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

    def test_summary_tracks_progress_while_recording(self):
        """录制中 summary.json 的帧数要跟着涨，不能停在开始时的 0。"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(self._cfg(tmp), interface="virtual_sim", channel="sim")
            rec = Recorder(cfg)
            rec._summary_seconds = 0.2      # 加快刷新，别等 5 秒
            out = Path(rec.start())
            try:
                time.sleep(0.6)
                first = json.loads((out / "summary.json").read_text(encoding="utf-8"))
                time.sleep(1.2)
                second = json.loads((out / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(second["status"], "recording")
                self.assertGreater(second["stats"]["total"], first["stats"]["total"],
                                   (first["stats"]["total"], second["stats"]["total"]))
                self.assertGreater(second["duration_s"], first["duration_s"])
                # 索引里的帧数也要跟着更新
                with open(Path(tmp) / "sessions.csv", encoding="utf-8-sig") as fh:
                    row = list(csv.DictReader(fh))[0]
                self.assertEqual(row["status"], "recording")
                self.assertGreaterEqual(int(row["frames"]), first["stats"]["total"])
            finally:
                rec.stop()

    def test_readme_created_when_dir_preexists(self):
        """data 目录已存在（安装包/版本库预先建好）时也要补一份 README。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "data"
            base.mkdir()                     # 预先存在，没有 README
            cfg = dict(self._cfg(str(base)), interface="virtual_sim", channel="sim")
            rec = Recorder(cfg)
            rec.start()
            try:
                self.assertTrue((base / "README.txt").is_file())
                text = (base / "README.txt").read_text(encoding="utf-8")
                self.assertIn("sessions.csv", text)
            finally:
                rec.stop()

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

    def test_storage_layout_and_index(self):
        """目录按 日期/开始时间 分层，并维护 README.txt 与 sessions.csv。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "data"
            cfg = dict(self._cfg(str(base)), interface="virtual_sim", channel="sim",
                       prefix="YC001")
            rec = Recorder(cfg)
            out = Path(rec.start())
            started = rec.started_dt
            time.sleep(0.8)
            rec.stop()

            # data/<YYYY-MM-DD>/YC001_<YYYYmmdd_HHMMSS>
            self.assertEqual(out.parent.parent, base)
            self.assertEqual(out.parent.name, started.strftime("%Y-%m-%d"))
            self.assertEqual(out.name, started.strftime("YC001_%Y%m%d_%H%M%S"))
            self.assertEqual(base.joinpath("README.txt").is_file(), True)

            # 索引：表头 + 一行，状态为 finished，路径相对 out_dir
            index = base / "sessions.csv"
            self.assertTrue(index.is_file())
            with open(index, encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1, rows)
            row = rows[0]
            self.assertEqual(row["status"], "finished")
            self.assertEqual(row["prefix"], "YC001")
            self.assertEqual(row["folder"],
                             f"{started.strftime('%Y-%m-%d')}/{out.name}")
            self.assertEqual(row["started_at"], started.strftime("%Y-%m-%d %H:%M:%S"))
            self.assertGreater(float(row["duration_s"]), 0.0)

            # summary 里的开始时间要和目录名一致
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "finished")
            self.assertEqual(summary["prefix"], "YC001")
            self.assertEqual(summary["started_at"], row["started_at"])
            self.assertAlmostEqual(summary["start_epoch"], started.timestamp(), places=0)

    def test_live_flush_while_recording(self):
        """录制过程中数据就要落盘，且 summary 先写 recording 再改 finished。"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(self._cfg(tmp), interface="virtual_sim", channel="sim",
                       flush_seconds=0.2)
            rec = Recorder(cfg)
            out = Path(rec.start())
            try:
                time.sleep(1.2)
                # 不调用 stop()，直接看磁盘
                live = json.loads((out / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(live["status"], "recording")
                self.assertGreater(live["start_epoch"], 1_600_000_000)
                self.assertGreater(live["stats"]["total"], 0)
                with open(out / "messages.csv", encoding="utf-8-sig") as fh:
                    data_rows = sum(1 for _ in fh) - 1
                self.assertGreater(data_rows, 10, "录制中 CSV 没落盘")
                with open(out / "messages.jsonl", encoding="utf-8") as fh:
                    self.assertGreater(sum(1 for _ in fh), 10, "录制中 JSONL 没落盘")
                # 索引里此时应显示 recording
                index_rows = (Path(tmp) / "sessions.csv").read_text(
                    encoding="utf-8-sig").splitlines()
                self.assertIn("recording", index_rows[1])
            finally:
                rec.stop()
            final = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(final["status"], "finished")
            self.assertGreaterEqual(final["stats"]["total"], live["stats"]["total"])
            # 停止后索引要同步成 finished
            index_rows = (Path(tmp) / "sessions.csv").read_text(
                encoding="utf-8-sig").splitlines()
            self.assertIn("finished", index_rows[1])

    def test_same_second_collision_suffix(self):
        """同一秒内连开两次录制，目录名要自动加 _2，不能互相覆盖。"""
        frozen = datetime(2026, 3, 4, 5, 6, 7)

        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen

        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(self._cfg(tmp), interface="virtual_sim", channel="sim", prefix="dup")
            recs = []
            real = rec_mod.datetime
            rec_mod.datetime = _Frozen
            try:
                for _ in range(2):
                    rec = Recorder(cfg)
                    recs.append((rec, Path(rec.start())))
            finally:
                rec_mod.datetime = real
                for rec, _ in recs:
                    rec.stop()
            (_, first), (_, second) = recs
            self.assertEqual(first.name, "dup_20260304_050607")
            self.assertEqual(second.parent, first.parent)
            self.assertEqual(second.name, "dup_20260304_050607_2")
            # 两次的数据各在各的目录里，不能串
            self.assertNotEqual(first, second)
            self.assertTrue((first / "messages.csv").is_file())
            self.assertTrue((second / "messages.csv").is_file())

    def test_sessions_index_sorted(self):
        """sessions.csv 按开始时间排序，最新的一次在最后。"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(self._cfg(tmp), interface="virtual_sim", channel="sim", prefix="s")
            made = []
            for _ in range(3):
                rec = Recorder(cfg)
                made.append(Path(rec.start()))
                time.sleep(1.05)   # 保证时间戳不同
                rec.stop()
            with open(Path(tmp) / "sessions.csv", encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 3)
            times = [r["started_at"] for r in rows]
            self.assertEqual(times, sorted(times))
            self.assertEqual(rows[-1]["folder"].split("/")[-1], made[-1].name)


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
