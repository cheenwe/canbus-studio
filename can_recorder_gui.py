#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CAN 总线录制分析工具 —— 程序入口。

功能概览
--------
* 实时录制：CAN-USB 适配器（CANable/slcan、PCAN、Kvaser、SocketCAN 等）
  只监听不发送，同步写 CSV / JSONL / BLF，可按大小自动分卷；
* 实时显示：车速、转速、挡位、脚刹、手刹仪表盘 + 滚动曲线 + 实时报文表；
* 离线分析：打开任意录制批次，缩放曲线、回放、事件识别（倒挡/超速/急刹/长怠速）、
  导出单文件 HTML 报告与 1Hz 信号 CSV；
* 命令行：``python -m canrec.cli info|report|signals|events <路径>``；
* 自检：``can_recorder_gui.py --selftest --out result.json``（打包后的 exe 同样支持）。

版本号唯一来源是 ``canrec/__init__.py``，与 GitHub Release tag 对应。
"""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler

from canrec import APP_NAME, __version__
from canrec.config import log_path

log = logging.getLogger(__name__)


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3,
                                      encoding="utf-8")
        handler.setFormatter(fmt)
        root.addHandler(handler)
    except OSError:
        pass
    if verbose and sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="can-recorder",
        description=f"{APP_NAME} v{__version__} —— 图形界面启动器",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} v{__version__}")
    parser.add_argument("--selftest", action="store_true",
                        help="运行无界面自检（录制→回读→统计→报告），结果可写入 JSON")
    parser.add_argument("--with-ui", action="store_true", help="自检时包含界面冒烟测试")
    parser.add_argument("--out", default="", help="自检结果 JSON 输出路径")
    parser.add_argument("--keep", action="store_true", help="自检保留临时文件")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志到控制台")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)

    if args.selftest:
        from canrec.selftest import run_selftest
        return run_selftest(args.out or None, args.with_ui, args.keep)

    try:
        from canrec.app import App
    except Exception as exc:  # noqa: BLE001 - 启动期错误必须让人看见
        log.exception("启动失败")
        _fatal(f"启动失败：{exc}\n\n详细日志：{log_path()}")
        return 1

    try:
        app = App(version=__version__)
        app.mainloop()
        return 0
    except Exception as exc:  # noqa: BLE001
        log.exception("运行异常")
        _fatal(f"运行异常：{exc}\n\n详细日志：{log_path()}")
        return 1


def _fatal(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_NAME, message)
        root.destroy()
    except Exception:
        try:
            print(message, file=sys.stderr)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
