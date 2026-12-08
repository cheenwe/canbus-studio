# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（本地 build.bat 与 GitHub Actions 共用）。

产出：dist/CANBusStudio.exe
* 单文件，双击即用，无需安装 Python；
* 已内置 assets/app.ico 与 assets/logo.png；
* python-can 的后端是运行时动态加载的，必须整包收集，否则 exe 里打不开接口。
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)  # noqa: F821 - PyInstaller 注入

datas = [
    (str(ROOT / "assets" / "app.ico"), "assets"),
    (str(ROOT / "assets" / "logo.png"), "assets"),
]
binaries = []
hiddenimports = []

for pkg in ("can", "can.interfaces", "can.io"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += [
    "can",
    "can.interfaces.serial",
    "can.interfaces.socketcan",
    "can.interfaces.pcan",
    "can.interfaces.kvaser",
    "can.interfaces.usb2can",
    "can.interfaces.virtual",
    "can.io.blf",
    "can.io.csv",
    "serial",
    "serial.tools.list_ports",
    "tkinter",
    "tkinter.ttk",
    "tkinter.filedialog",
    "tkinter.messagebox",
    "tkinter.font",
    "canrec",
    "canrec.app",
    "canrec.bus",
    "canrec.devices",
    "canrec.views_devices",
    "canrec.selftest",
    "canrec.views_live",
    "canrec.views_analysis",
    "canrec.views_messages",
    "canrec.views_settings",
]

a = Analysis(
    ["can_recorder_gui.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib", "numpy", "pandas", "scipy", "PIL", "pytest",
        "PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "notebook",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data)

icon = str(ROOT / "assets" / "app.ico") if sys.platform.startswith("win") else None

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CANBusStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # 纯 GUI，无控制台窗口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)
