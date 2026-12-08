"""命令行工具：批量分析录制文件，便于在工控机上写脚本处理。

用法：
    python -m canrec.cli info    <日志目录|文件>
    python -m canrec.cli report  <日志目录|文件> -o 报告.html
    python -m canrec.cli signals <日志目录|文件> -o signals.csv [--hz 1]
    python -m canrec.cli events  <日志目录|文件> -o events.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analysis import (
    build_events,
    compute_stats,
    export_events_json,
    export_signals_csv,
    format_clock,
    format_duration,
    gear_distribution,
)
from .config import Config
from .devices import detect_devices, probe
from .j1939 import gear_text
from .loader import load_recording
from .protocols import available as available_protocols, create as create_protocol
from .report import build_report


def _load(path: str, cfg: Config, protocol: str = ""):
    rec = load_recording(path, protocol=protocol or None)
    events = build_events(rec, dict(cfg))
    stats = compute_stats(rec, dict(cfg), events)
    return rec, stats, events


def cmd_protocols(args, cfg: Config) -> int:
    print("已注册协议插件：")
    for p in available_protocols():
        print(f"  {p['name']:10s} {p['description']}")
        if args.detail:
            plugin = create_protocol(p["name"], dict(cfg))
            specs = plugin.signal_specs()
            if specs:
                print("    信号：" + "、".join(
                    f"{s.key}({s.unit or s.kind})" for s in specs[:12]))
                if len(specs) > 12:
                    print(f"    ... 共 {len(specs)} 个信号")
    return 0


def cmd_devices(args, cfg: Config) -> int:
    devices = detect_devices()
    if not devices:
        print("未检测到 USB-CAN 适配器。")
        print("请检查：USB 是否插好、驱动是否安装（设备管理器看端口）、换一个 USB 口再试。")
        print("无硬件时可用：python can_recorder_gui.py，接口选 virtual_sim")
        return 0
    print(f"检测到 {len(devices)} 个设备：")
    for i, dev in enumerate(devices, 1):
        flag = "CAN" if dev.likely_can else "可能"
        print(f"  [{i}] {dev.interface:10s} {str(dev.channel):22s} "
              f"{dev.display_desc or '-':32s} {flag} {dev.note}")
    if args.probe:
        bitrate = cfg.get_int("bitrate", 250000)
        serial_baud = cfg.get_int("serial_baud", 115200)
        print("\n开始逐个测试连接（每个 2 秒）…")
        for dev in devices:
            result = probe(dev.interface, dev.channel, bitrate, serial_baud, 2.0)
            print(f"  {dev.channel}: {result.message()}")
            if result.hint:
                print("    " + result.hint.replace("\n", "\n    "))
    return 0


def cmd_info(args, cfg: Config) -> int:
    rec, stats, events = _load(args.path, cfg, getattr(args, "protocol", ""))
    print(f"数据源      : {rec.path}")
    print(f"解码协议    : {rec.protocol}（{len(rec.signal_specs)} 个信号定义）")
    print(f"格式/分卷   : {rec.source_format.upper()} · {len(rec.parts)} 个文件")
    print(f"时长/帧数   : {format_clock(stats['duration'])} · {stats['frames']:,} 帧 "
          f"({stats['fps']:.0f} 帧/秒)")
    print(f"CAN ID      : {stats['unique_ids']} 个 · 扩展帧占比 {stats['ext_ratio']:.0f}% · "
          f"总线负载 {stats['bus_load']:.1f}%")
    if stats["speed_max"] is not None:
        print(f"车速        : 最高 {stats['speed_max']:.1f} / 平均 {stats['speed_avg']:.1f} / "
              f"P95 {stats['speed_p95']:.1f} km/h")
    if stats["rpm_max"] is not None:
        print(f"转速        : 最高 {stats['rpm_max']:.0f} / 平均 {stats['rpm_avg']:.0f} rpm")
    gears = "  ".join(f"{gear_text(g).split('（')[0]}:{s:.0f}s" for g, s in gear_distribution(stats))
    print(f"挡位时长    : {gears or '-'}")
    print(f"制动        : 脚刹 {stats['service_brake_count']} 次 / "
          f"{format_duration(stats['service_brake_time'])} · "
          f"手刹 {stats['parking_brake_count']} 次 / {format_duration(stats['parking_brake_time'])}")
    print(f"事件        : 倒挡 {stats['reverse_count']} · 超速 {stats['overspeed_count']} · "
          f"急刹 {stats['harsh_brake_count']} · 长怠速 {stats['idle_count']}")
    generic = [(k, len(v)) for k, v in rec.signals_v.items()
               if k not in ("speed_kmh", "rpm", "gear", "service_brake", "parking_brake")]
    if generic:
        print("通用信号    : " + "、".join(f"{k}({n} 点)" for k, n in generic[:12]))
    for w in rec.warnings:
        print(f"警告        : {w}")
    if args.json:
        payload = {k: v for k, v in stats.items() if k != "events"}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_report(args, cfg: Config) -> int:
    rec, stats, events = _load(args.path, cfg, getattr(args, "protocol", ""))
    out = Path(args.out or (Path(args.path).with_suffix(".html")))
    if out.is_dir():
        out = out / "report.html"
    build_report(rec, stats, events, out, __version__)
    print(f"报告已生成: {out}")
    return 0


def cmd_signals(args, cfg: Config) -> int:
    rec, _stats, _events = _load(args.path, cfg, getattr(args, "protocol", ""))
    out = Path(args.out or "signals.csv")
    export_signals_csv(rec, out, args.hz)
    print(f"信号已导出: {out}（{args.hz} Hz）")
    return 0


def cmd_events(args, cfg: Config) -> int:
    rec, stats, events = _load(args.path, cfg, getattr(args, "protocol", ""))
    out = Path(args.out or "events.json")
    export_events_json(rec, stats, out)
    print(f"事件已导出: {out}（{len(events)} 条）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="canrec", description="CAN 录制分析工具命令行")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default="", help="指定配置文件（默认读取用户配置）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_proto = sub.add_parser("protocols", help="列出已注册的协议插件")
    p_proto.add_argument("--detail", action="store_true", help="同时列出各插件的信号")

    p_dev = sub.add_parser("devices", help="检测 USB-CAN 适配器")
    p_dev.add_argument("--probe", action="store_true", help="逐个测试能否收到报文（每个 2 秒）")

    p_info = sub.add_parser("info", help="打印统计摘要")
    p_info.add_argument("path")
    p_info.add_argument("--json", action="store_true", help="同时输出 JSON")

    p_report = sub.add_parser("report", help="生成 HTML 报告")
    p_report.add_argument("path")
    p_report.add_argument("-o", "--out", default="")

    p_signals = sub.add_parser("signals", help="导出 1Hz 信号 CSV")
    p_signals.add_argument("path")
    p_signals.add_argument("-o", "--out", default="")
    p_signals.add_argument("--hz", type=float, default=1.0)

    p_events = sub.add_parser("events", help="导出事件 JSON")
    p_events.add_argument("path")
    p_events.add_argument("-o", "--out", default="")

    for p in (p_info, p_report, p_signals, p_events):
        p.add_argument("--protocol", default="", help="覆盖日志中的协议（j1939/raw/dbc/canopen/isotp）")

    args = parser.parse_args(argv)
    cfg = Config.load(Path(args.config)) if args.config else Config.load()

    handlers = {"protocols": cmd_protocols, "devices": cmd_devices, "info": cmd_info,
                "report": cmd_report, "signals": cmd_signals, "events": cmd_events}
    try:
        return handlers[args.command](args, cfg)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
