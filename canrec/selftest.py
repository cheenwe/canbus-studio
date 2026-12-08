"""无界面自检：CI 与打包后的 exe 都用它验证“功能确实可用”。

覆盖：J1939 解码、配置读写、仿真录制、CSV/JSONL/BLF 三格式回读、
统计与事件、HTML 报告、1Hz 信号导出，以及可选的界面冒烟测试。

打包后的 exe 没有控制台，结果写到 JSON 文件（--out）里，CI 读文件判断。
"""

from __future__ import annotations

import json
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from . import __version__
from .analysis import build_events, compute_stats, export_signals_csv, resample
from .config import Config, default_data_dir, ensure_writable_dir, program_dir
from .j1939 import DecodeParams, decode_frame, pgn_from_id
from .loader import find_log_dirs, load_recording
from .protocols import RawFrame, available, create
from .recorder import Recorder
from .report import build_report


class _Result:
    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.ok = True

    def add(self, name: str, ok: bool, detail: str = "") -> None:
        self.steps.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            self.ok = False

    def run(self, name: str, func) -> None:
        try:
            detail = func()
            self.add(name, True, "" if detail is None else str(detail))
        except Exception as exc:  # noqa: BLE001 - 自检需要把失败原因记下来
            self.add(name, False, f"{type(exc).__name__}: {exc}")

    def payload(self, extra: Optional[dict] = None) -> dict:
        data = {
            "ok": self.ok,
            "version": __version__,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "frozen": bool(getattr(sys, "frozen", False)),
            "steps": self.steps,
        }
        if extra:
            data.update(extra)
        return data


def _synthetic_csv(path: Path) -> Path:
    """构造一段已知答案的数据：加速 → 超速 → 急刹 → 倒挡 → 停车。"""
    header = ("seq,timestamp,monotonic,channel,can_id_hex,can_id_dec,is_extended,is_remote,"
              "dlc,data_hex,pgn,pgn_hex,speed_kmh,rpm,gear,gear_text,gear_raw,"
              "service_brake,parking_brake,source\n")
    rows = []
    seq = 0

    def add(t: float, speed: float, gear: str, gear_raw: int, sb: int, pb: int, rpm: float = 800):
        nonlocal seq
        seq += 1
        rows.append(
            f"{seq},2026-01-01 00:00:{int(t) % 60:02d}.{int(t * 1000) % 1000:03d},"
            f"{t:.3f},1,18FEF100,418570496,1,0,8,,65265,FEF1,{speed:.3f},{rpm},"
            f"{gear},,{gear_raw},{sb},{pb},test\n"
        )

    t = 0.0
    # 0~10s 加速到 100 km/h
    while t < 10.0:
        speed = min(100.0, t * 10.0)
        gear = "1" if speed < 15 else "2" if speed < 30 else "3" if speed < 50 else "4" if speed < 70 else "5" if speed < 90 else "6"
        add(t, speed, gear, {"1": 0x7E, "2": 0x7F, "3": 0x80, "4": 0x81, "5": 0x82, "6": 0x83}[gear], 0, 0)
        t += 0.1
    # 10~12s 急刹到 20 km/h，脚刹踩下
    while t < 12.0:
        speed = max(20.0, 100.0 - (t - 10.0) * 40.0)
        add(t, speed, "4", 0x81, 1, 0)
        t += 0.1
    # 12~15s 倒挡 5 km/h
    while t < 15.0:
        add(t, 5.0, "R", 0x7C, 0, 0)
        t += 0.1
    # 15~20s 停车拉手刹
    while t < 20.0:
        add(t, 0.0, "N", 0x7D, 0, 1)
        t += 0.1
    path.write_text(header + "".join(rows), encoding="utf-8")
    return path


def run_selftest(out_path: Optional[str] = None, with_ui: bool = False,
                 keep: bool = False) -> int:
    started = time.time()
    result = _Result()
    work = Path(tempfile.mkdtemp(prefix="canrec_selftest_"))
    extra = {"workdir": str(work)}

    def step_decode():
        p = DecodeParams()
        frame = bytes([0, 0x00, 0x19, 0x00, 0x00, 0x01, 0, 0])  # 车速 25.0，脚刹位0=1
        sig = decode_frame(0x18FEF100, frame, True, p)
        assert abs(sig["speed_kmh"] - 25.0) < 1e-6, sig
        assert sig["service_brake"] == 1, sig
        rpm_frame = bytes([0, 0, 0, 0x40, 0x1F, 0, 0, 0])  # 0x1F40 = 8000 * 0.125 = 1000
        rpm = decode_frame(0x18F00400, rpm_frame, True, p)
        assert abs(rpm["rpm"] - 1000.0) < 1e-6, rpm
        gear = decode_frame(0x18F00500, bytes([0, 0, 0, 0x7C, 0, 0, 0, 0]), True, p)
        assert gear["gear"] == "R", gear
        return f"车速 {sig['speed_kmh']} / 转速 {rpm['rpm']} / 挡位 {gear['gear']}"

    def step_pgn():
        assert pgn_from_id(0x18FEF100, True) == 65265
        assert pgn_from_id(0x18F00400, True) == 61444
        assert pgn_from_id(0x18EAFFF9, True) == 0xEA00  # PDU1：PS 是目标地址
        assert pgn_from_id(0x123, False) is None
        return "PDU1/PDU2/标准帧判定正确"

    def step_config():
        cfg = Config(path=work / "cfg" / "config.json")
        cfg["prefix"] = "selftest"
        cfg["overspeed_alarm"] = 88
        cfg.save()
        again = Config.load(work / "cfg" / "config.json")
        assert again["prefix"] == "selftest"
        assert again.get_int("overspeed_alarm") == 88
        return str(again.path)

    def step_datadir():
        # 默认目录必须是“程序目录/data”：打包后要落在 exe 旁边，
        # 不能落到 PyInstaller 的临时解包目录 _MEIPASS 里。
        data = default_data_dir()
        assert data.name == "data", data
        assert data.parent == program_dir(), (data.parent, program_dir())
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            assert data.parent == exe_dir, (data.parent, exe_dir)
            meipass = getattr(sys, "_MEIPASS", "")
            assert not meipass or meipass not in str(data), (data, meipass)
        path, writable = ensure_writable_dir(work / "datadir_probe")
        assert writable, path
        return f"{data}{'（exe 同级）' if getattr(sys, 'frozen', False) else '（源码目录）'}"

    def step_record():
        cfg = {
            "interface": "virtual_sim", "channel": "sim", "bitrate": "250000",
            "out_dir": str(work / "logs"), "prefix": "sim", "max_file_mb": 0,
            "flush_seconds": 0.5,
            "speed_byte": 1, "rpm_byte": 3, "gear_byte": 3,
            "service_brake_byte": 5, "service_brake_bit": 0,
            "parking_brake_byte": 5, "parking_brake_bit": 1, "brake_active_level": 1,
        }
        rec = Recorder(cfg)
        out = Path(rec.start())
        time.sleep(2.0)
        # 录制中就要能读到数据：模拟界面 drain()
        drained = rec.drain(100)
        # 录制中 CSV 应已落盘（不等 stop），这是“实时录制”的硬指标
        live_csv = out / "messages.csv"
        assert live_csv.is_file(), "CSV 未创建"
        live_rows = sum(1 for _ in live_csv.open(encoding="utf-8")) - 1
        assert live_rows > 20, f"录制中 CSV 只有 {live_rows} 行，落盘不及时"
        live_summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        assert live_summary["status"] == "recording", live_summary.get("status")
        assert live_summary["start_epoch"] > 1e9, live_summary.get("start_epoch")
        rec.stop()
        assert drained, "没有实时数据"
        assert (out / "messages.jsonl").is_file()
        assert (out / "messages.blf").is_file()
        assert (out / "summary.json").is_file()
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        assert summary["stats"]["total"] > 50, summary["stats"]
        assert summary["schema_version"] == 2
        assert summary["status"] == "finished", summary.get("status")
        assert summary["app_version"], "summary 缺 app_version"
        # 目录结构：<out_dir>/<日期>/<前缀>_<开始时间>
        assert out.parent.parent == work / "logs", out
        assert len(out.parent.name) == 10 and out.parent.name[4] == "-", out.parent.name
        assert out.name.startswith("sim_"), out.name
        # 目录说明与索引
        assert (work / "logs" / "README.txt").is_file(), "缺 README.txt"
        index = work / "logs" / "sessions.csv"
        assert index.is_file(), "缺 sessions.csv"
        index_rows = index.read_text(encoding="utf-8-sig").splitlines()
        assert len(index_rows) == 2, index_rows
        assert "finished" in index_rows[1], index_rows[1]
        return (f"{summary['stats']['total']} 帧 / 录制中已落盘 {live_rows} 行 / "
                f"{out.parent.name}/{out.name}")

    def step_load():
        batches = find_log_dirs(work / "logs")
        assert batches, "find_log_dirs 没找到日期目录下的批次"
        batch = batches[0]
        assert batch.parent.parent == work / "logs", batch
        rec_csv = load_recording(batch / "messages.csv")
        rec_jsonl = load_recording(batch / "messages.jsonl")
        rec_blf = load_recording(batch / "messages.blf")
        assert rec_csv.frame_total > 50
        assert rec_csv.frame_total == rec_jsonl.frame_total == rec_blf.frame_total, (
            rec_csv.frame_total, rec_jsonl.frame_total, rec_blf.frame_total)
        assert rec_csv.speed_v, "CSV 未解析到车速"
        assert rec_blf.speed_v, "BLF 未解析到车速"
        # 直接读目录也要能工作
        rec_dir = load_recording(batch)
        assert rec_dir.frame_total == rec_csv.frame_total, rec_dir.frame_total
        return f"CSV/JSONL/BLF 各 {rec_csv.frame_total} 帧，车速采样 {len(rec_csv.speed_v)}"

    def step_synthetic():
        path = _synthetic_csv(work / "synthetic.csv")
        rec = load_recording(path)
        cfg = {"overspeed_alarm": 80, "harsh_brake_ms2": 3.0, "idle_seconds": 60}
        events = build_events(rec, cfg)
        stats = compute_stats(rec, cfg, events)
        assert abs(stats["speed_max"] - 100.0) < 1.0, stats["speed_max"]
        assert stats["reverse_count"] >= 1, stats["reverse_count"]
        assert stats["overspeed_count"] >= 1, stats["overspeed_count"]
        assert stats["harsh_brake_count"] >= 1, stats["harsh_brake_count"]
        assert stats["parking_brake_time"] > 1.0, stats["parking_brake_time"]
        assert any(g == "R" for g in stats["gear_time"]), stats["gear_time"]
        return (f"最高 {stats['speed_max']:.0f} km/h · 倒挡 {stats['reverse_count']} · "
                f"超速 {stats['overspeed_count']} · 急刹 {stats['harsh_brake_count']}")

    def step_devices():
        from .devices import detect_devices, probe

        devices = detect_devices()
        for dev in devices:
            assert dev.interface and dev.channel
        result = probe("virtual_sim", "sim", 250000, 115200, 0.6)
        assert result.opened, result.error
        assert result.frames > 0, result.message()
        return (f"枚举到 {len(devices)} 个真实设备；仿真探测 {result.frames} 帧"
                f"（{result.ids} 个 ID）")

    def step_report():
        rec = load_recording(work / "synthetic.csv")
        cfg = {"overspeed_alarm": 80, "harsh_brake_ms2": 3.0, "idle_seconds": 60}
        events = build_events(rec, cfg)
        stats = compute_stats(rec, cfg, events)
        out = build_report(rec, stats, events, work / "report.html", __version__)
        html = out.read_text(encoding="utf-8")
        assert "<svg" in html and "车速" in html
        assert len(html) > 8000, len(html)
        return f"{out.stat().st_size / 1024:.0f} KB"

    def step_export():
        rec = load_recording(work / "synthetic.csv")
        out = export_signals_csv(rec, work / "signals_1hz.csv", 1.0)
        lines = out.read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) > 15, len(lines)
        rows = resample(rec, 1.0)
        assert len(rows) > 15
        return f"{len(lines) - 1} 行 1Hz 信号"

    def step_protocols():
        names = {p["name"] for p in available()}
        required = {"j1939", "raw", "dbc", "canopen", "isotp"}
        assert required.issubset(names), required - names
        assert create("j1939", {}).decode(
            RawFrame(0, 0x18FEF100, True, bytes([0, 0x80, 0x25, 0, 0, 0, 0, 0]))
        )["speed_kmh"] == 37.5
        assert create("canopen", {}).decode(
            RawFrame(0, 0x701, False, bytes([0x05]))
        )["nmt_state"] == "operational"
        uds = create("isotp", {})
        assert uds.decode(RawFrame(0, 0x7E8, False,
                                  bytes([0x05, 0x62, 0xF1, 0x90, 0x01, 0x02])))["uds_did"] == 0xF190
        return f"{len(required)} 个协议插件均可加载并解码"

    result.run("协议插件", step_protocols)
    result.run("J1939 解码", step_decode)
    result.run("PGN 提取", step_pgn)
    result.run("配置读写", step_config)
    result.run("默认数据目录", step_datadir)
    result.run("仿真录制", step_record)
    result.run("三格式回读", step_load)
    result.run("设备检测与连接测试", step_devices)
    result.run("统计与事件", step_synthetic)
    result.run("HTML 报告", step_report)
    result.run("信号导出", step_export)

    if with_ui:
        def step_ui():
            import tkinter as tk
            from .app import App

            cfg = Config.load(work / "cfg" / "config.json")
            cfg["out_dir"] = str(work / "logs")
            app = None
            try:
                app = App(cfg=cfg)
            except tk.TclError as exc:
                raise RuntimeError(f"无法创建窗口（可能没有图形环境）：{exc}") from exc
            app.withdraw()
            try:
                app.update_idletasks()
                app.update()
                for page in ("analysis", "messages", "settings", "live"):
                    app.show_page(page)
                    app.update()
                app.load_recording(work / "synthetic.csv", switch=True)
                deadline = time.time() + 20
                while app._loading and time.time() < deadline:
                    app.update()
                    time.sleep(0.02)
                assert not app._loading, "读取超时"
                assert app.recording is not None, "界面未拿到数据"
                app.show_page("analysis")
                app.update()
                app.pages["analysis"].toggle_play()
                for _ in range(5):
                    app.update()
                    time.sleep(0.02)
                app.pages["analysis"].stop_play()
                app.show_page("messages")
                app.update()
                app.update_idletasks()
                return f"四个页面均正常，载入 {app.recording.frame_total} 帧"
            finally:
                if app is not None:
                    try:
                        app.destroy()
                    except Exception:
                        pass

        result.run("界面冒烟测试", step_ui)

    payload = result.payload(extra)
    payload["duration_s"] = round(time.time() - started, 2)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(text, encoding="utf-8")
    try:
        print(text)
    except Exception:
        pass
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if result.ok else 1


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="CAN 录制分析工具自检")
    parser.add_argument("--out", default="", help="把结果写入 JSON 文件")
    parser.add_argument("--with-ui", action="store_true", help="包含界面冒烟测试")
    parser.add_argument("--keep", action="store_true", help="保留临时文件")
    args = parser.parse_args(argv)
    return run_selftest(args.out or None, args.with_ui, args.keep)


if __name__ == "__main__":
    sys.exit(main())
