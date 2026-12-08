"""协议插件与通用信号链路测试（无界面，CI 三平台都会跑）。"""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from canrec.analysis import build_events, export_signals_csv  # noqa: E402
from canrec.config import DEFAULTS  # noqa: E402
from canrec.loader import load_recording  # noqa: E402
from canrec.protocols import (  # noqa: E402
    RawFrame, available, create,
)
from canrec.protocols.dbc import _parse_dbc  # noqa: E402
from canrec.recorder import FIELDS, Recorder  # noqa: E402

try:
    import can  # noqa: F401
except ImportError:  # pragma: no cover
    can = None


class TestRegistry(unittest.TestCase):
    def test_all_builtin_protocols_registered(self):
        names = {p["name"] for p in available()}
        self.assertTrue({"j1939", "raw", "dbc", "canopen", "isotp"}.issubset(names))

    def test_unknown_protocol_falls_back_to_raw(self):
        self.assertEqual(create("no-such-protocol", {}).name, "raw")


class TestJ1939Plugin(unittest.TestCase):
    def test_speed_and_brakes(self):
        p = create("j1939", {})
        data = bytearray(8)
        data[1], data[2] = 0x80, 0x25        # 9600 / 256 = 37.5 km/h
        out = p.decode(RawFrame(0, 0x18FEF100, True, bytes(data)))
        self.assertEqual(out["speed_kmh"], 37.5)
        self.assertIn("pgn", out)

    def test_signal_specs(self):
        specs = {s.key for s in create("j1939", {}).signal_specs()}
        self.assertIn("speed_kmh", specs)
        self.assertIn("gear", specs)


class TestDbcPlugin(unittest.TestCase):
    DBC = '''VERSION ""
BO_ 100 MsgA: 8 ECU
 SG_ SigIntel : 0|16@1+ (0.1,0) [0|6553.5] "km/h" ECU
 SG_ SigSigned : 16|8@1- (1,0) [-128|127] "deg" ECU
BO_ 200 MsgB: 8 ECU
 SG_ SigMotorola : 7|16@0+ (1,0) [0|65535] "rpm" ECU
'''

    def test_parse_and_decode_intel(self):
        msgs = _parse_dbc(self.DBC)
        self.assertEqual(set(msgs), {100, 200})
        p = create("dbc", {})
        p.messages = msgs
        p.path = "inline"
        data = bytes([0x10, 0x27, 0xFF, 0, 0, 0, 0, 0])   # 10000*0.1=1000, -1
        out = p.decode(RawFrame(0, 100, False, data))
        self.assertEqual(out["SigIntel"], 1000)
        self.assertEqual(out["SigSigned"], -1)

    def test_decode_motorola(self):
        p = create("dbc", {})
        p.messages = _parse_dbc(self.DBC)
        p.path = "inline"
        data = bytes([0x12, 0x34, 0, 0, 0, 0, 0, 0])
        out = p.decode(RawFrame(0, 200, False, data))
        self.assertEqual(out["SigMotorola"], 0x1234)

    def test_missing_dbc_degrades_gracefully(self):
        p = create("dbc", {"dbc_path": "/nonexistent/file.dbc"})
        self.assertEqual(p.decode(RawFrame(0, 100, False, b"\x00" * 8)), {})


class TestCanopenPlugin(unittest.TestCase):
    def test_heartbeat(self):
        p = create("canopen", {})
        out = p.decode(RawFrame(0, 0x701, False, bytes([0x05])))
        self.assertEqual(out["nmt_state"], "operational")
        self.assertEqual(out["node_id"], 1)

    def test_emergency_and_tpdo(self):
        p = create("canopen", {})
        out = p.decode(RawFrame(0, 0x081, False, bytes([0x10, 0x00, 0x2F])))
        self.assertEqual(out["emergency_code"], 0x0010)
        self.assertEqual(out["emergency_register"], 0x2F)
        out = p.decode(RawFrame(0, 0x181, False, bytes([1, 2, 3, 4, 5, 6, 7, 8])))
        self.assertEqual(out["tpdo1_b0"], 1)
        self.assertEqual(out["tpdo1_b7"], 8)


class TestIsoTpPlugin(unittest.TestCase):
    def test_single_frame_did(self):
        p = create("isotp", {})
        out = p.decode(RawFrame(0, 0x7E8, False, bytes([0x05, 0x62, 0xF1, 0x90, 0x01, 0x02])))
        self.assertEqual(out["uds_did"], 0xF190)
        self.assertEqual(out["uds_data_hex"], "0102")

    def test_multi_frame_reassembly(self):
        p = create("isotp", {})
        p.decode(RawFrame(0, 0x7E8, False,
                          bytes([0x10, 0x14, 0x49, 0x02, 0x01]) + b"LSV"))
        p.decode(RawFrame(0.01, 0x7E8, False, bytes([0x21]) + b"AA4187N"))
        out = p.decode(RawFrame(0.02, 0x7E8, False, bytes([0x22]) + b"2000001"))
        self.assertEqual(out["uds_vin"], "LSVAA4187N2000001")

    def test_negative_response(self):
        p = create("isotp", {})
        out = p.decode(RawFrame(0, 0x7E8, False, bytes([0x03, 0x7F, 0x22, 0x11])))
        self.assertEqual(out["uds_negative"], 0x11)
        self.assertEqual(out["uds_negative_text"], "服务不支持")


def _write_generic_csv(path: Path, values: list[tuple[float, dict]]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "monotonic", "can_id_dec", "data_hex", "signals"])
        for i, (t, sig) in enumerate(values):
            stamp = f"2026-01-01 00:00:{i:02d}.000"
            w.writerow([stamp, f"{t:.3f}", 100, "0000000000000000",
                        json.dumps(sig, ensure_ascii=False)])


class TestGenericPipeline(unittest.TestCase):
    @unittest.skipIf(can is None, "未安装 python-can")
    def test_recording_writes_protocol_and_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            dbc = Path(tmp) / "t.dbc"
            cid = 0x18FEF100
            dbc.write_text(
                f'VERSION ""\nBO_ {cid} Speed: 8 ECU\n'
                ' SG_ CustomSpeed : 0|16@1+ (0.1,0) [0|6553.5] "km/h" ECU\n',
                encoding="utf-8")
            cfg = dict(DEFAULTS)
            cfg.update(interface="virtual_sim", out_dir=str(Path(tmp) / "logs"),
                       protocol="dbc", dbc_path=str(dbc), max_file_mb=0,
                       flush_seconds=0.1)
            r = Recorder(cfg)
            out = r.start()
            try:
                time.sleep(0.8)
            finally:
                r.stop()
            summary = json.loads((Path(out) / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["protocol"], "dbc")
            self.assertIn("signals", summary["columns"])
            header = (Path(out) / "messages.csv").read_text(encoding="utf-8-sig").splitlines()[0]
            self.assertIn("signals", header)
            rec = load_recording(out)
            self.assertEqual(rec.protocol, "dbc")
            self.assertIn("CustomSpeed", rec.signals_v)
            self.assertGreater(len(rec.signals_v["CustomSpeed"]), 0)

    def test_generic_event_rules(self):
        rec = load_recording(Path(__file__).parent / "data" / "generic.csv") if (
            Path(__file__).parent / "data" / "generic.csv").exists() else None
        if rec is None:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "g.csv"
                _write_generic_csv(p, [(0, {}), (1, {"temp": 90}), (2, {"temp": 95})])
                rec = load_recording(p)
        rules = [{"signal": "temp", "op": ">=", "value": 90, "label": "高温", "duration_s": 1}]
        events = build_events(rec, {"event_rules": json.dumps(rules)})
        self.assertTrue(any(e.label == "高温" for e in events))

    def test_generic_signal_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "g.csv"
            _write_generic_csv(p, [(0, {}), (1, {"temp": 90})])
            rec = load_recording(p)
            out = export_signals_csv(rec, Path(tmp) / "s.csv", 1.0)
            lines = out.read_text(encoding="utf-8-sig").splitlines()
            self.assertIn("temp", lines[0])


if __name__ == "__main__":
    unittest.main()
