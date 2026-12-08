"""设置页：连接、存储、J1939 口径、分析阈值，写入本地配置文件。"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from .config import DEFAULTS, config_path
from .protocols import available as available_protocols
from .theme import PALETTE
from .widgets import Card, ScrollableFrame

INTERFACES = ["serial", "socketcan", "pcan", "kvaser", "usb2can", "virtual", "virtual_sim"]
BITRATES = ["125000", "250000", "500000", "1000000"]


class SettingsView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE["bg"])
        self.app = app
        self.vars: dict[str, tk.Variable] = {}
        self._entries: dict[str, tk.Widget] = {}
        self._build()
        self.load_values()

    # ------------------------------------------------------------------ 构建
    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.scroll = ScrollableFrame(self, bg=PALETTE["bg"])
        self.scroll.grid(row=0, column=0, sticky="nsew", padx=12, pady=(10, 6))
        host = self.scroll.inner
        host.columnconfigure(0, weight=1)

        self._section_connection(host).grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self._section_storage(host).grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self._section_protocol(host).grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self._section_j1939(host).grid(row=3, column=0, sticky="ew", pady=(0, 8))
        self._section_threshold(host).grid(row=4, column=0, sticky="ew", pady=(0, 8))
        self._section_about(host).grid(row=5, column=0, sticky="ew")

        bar = tk.Frame(self, bg=PALETTE["card"], highlightbackground=PALETTE["border"],
                       highlightthickness=1)
        bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        ttk.Button(bar, text="保存设置", style="Accent.TButton",
                   command=self.save).pack(side="left", padx=(12, 8), pady=8)
        ttk.Button(bar, text="恢复默认", command=self.reset).pack(side="left", pady=8)
        ttk.Button(bar, text="打开配置目录", command=self.app.open_config_dir).pack(
            side="left", padx=8, pady=8)
        self.lbl_msg = tk.Label(bar, text="", font=self.app.theme.f["small"],
                                bg=PALETTE["card"], fg=PALETTE["muted"])
        self.lbl_msg.pack(side="left", padx=10)

    def _label(self, parent, text: str) -> tk.Label:
        return tk.Label(parent, text=text, font=self.app.theme.f["small"],
                        bg=PALETTE["card"], fg=PALETTE["muted"], anchor="w")

    def _entry(self, parent, key: str, kind: str = "text", width: int = 18,
               options: tuple = ()) -> tk.Widget:
        current = self.app.cfg.get(key, "")
        if kind == "bool":
            var = tk.BooleanVar(value=bool(current))
        else:
            var = tk.StringVar(value=str(current))
        self.vars[key] = var
        if kind == "combo":
            widget = ttk.Combobox(parent, textvariable=var, values=list(options),
                                  state="readonly", width=width - 2)
        elif kind == "bool":
            widget = ttk.Checkbutton(parent, variable=var, text="", style="TCheckbutton")
        else:
            widget = ttk.Entry(parent, textvariable=var, width=width)
        self._entries[key] = widget
        return widget

    def _section_connection(self, host) -> Card:
        card = Card(host, title="连接默认值", subtitle="启动录制时使用，可在实时录制页临时修改")
        body = card.body
        specs = [
            ("interface", "接口", "combo", INTERFACES),
            ("channel", "通道 / 端口", "text", ()),
            ("bitrate", "CAN 波特率", "combo", BITRATES),
            ("serial_baud", "串口波特率", "text", ()),
        ]
        for i, (key, label, kind, options) in enumerate(specs):
            row, col = divmod(i, 2)
            self._label(body, label).grid(row=row, column=col * 2, sticky="w",
                                          padx=(0, 8), pady=4)
            self._entry(body, key, kind, 18, options).grid(
                row=row, column=col * 2 + 1, sticky="w", padx=(0, 36), pady=4)
        tk.Label(body, text="无硬件时把接口设为 virtual_sim，可完整演示录制与分析流程。",
                 font=self.app.theme.f["small"], bg=PALETTE["card"],
                 fg=PALETTE["faint"]).grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        return card

    def _section_storage(self, host) -> Card:
        card = Card(host, title="存储与录制")
        body = card.body
        body.columnconfigure(1, weight=1)
        self._label(body, "保存目录").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        row = tk.Frame(body, bg=PALETTE["card"])
        row.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)
        row.columnconfigure(0, weight=1)
        self._entry(row, "out_dir", "text", 52).grid(row=0, column=0, sticky="ew")
        ttk.Button(row, text="浏览…", command=self._choose_dir).grid(row=0, column=1, padx=8)
        self._label(body, "文件名前缀").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self._entry(body, "prefix", "text", 18).grid(row=1, column=1, sticky="w", pady=4)
        self._label(body, "单卷上限 (MB)").grid(row=1, column=2, sticky="w", padx=(24, 8), pady=4)
        self._entry(body, "max_file_mb", "text", 10).grid(row=1, column=3, sticky="w", pady=4)
        self._label(body, "落盘刷新 (秒)").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self._entry(body, "flush_seconds", "text", 10).grid(row=2, column=1, sticky="w", pady=4)
        tk.Label(body, text="默认 1 秒：录制过程中就把数据刷到磁盘，断电/崩溃最多丢 1 秒。",
                 font=self.app.theme.f["small"], bg=PALETTE["card"],
                 fg=PALETTE["faint"]).grid(row=2, column=2, columnspan=2, sticky="w", padx=(24, 0))
        tk.Label(body, text="默认目录：程序所在目录下的 data（exe 同级），按 日期/开始时间 分文件夹；0 表示不分卷。",
                 font=self.app.theme.f["small"], bg=PALETTE["card"],
                 fg=PALETTE["faint"]).grid(row=3, column=1, columnspan=3, sticky="w", pady=(2, 0))
        chk = self._entry(body, "auto_load_analysis", "bool")
        chk.grid(row=4, column=1, sticky="w", pady=(8, 0))
        tk.Label(body, text="停止录制后自动载入分析页", font=self.app.theme.f["body"],
                 bg=PALETTE["card"], fg=PALETTE["ink"]).grid(row=4, column=2, columnspan=2,
                                                             sticky="w", pady=(8, 0))
        return card

    def _section_protocol(self, host) -> Card:
        plugins = available_protocols()
        options = tuple(p["name"] for p in plugins)
        card = Card(host, title="协议插件",
                    subtitle="录制时按所选协议解码信号；原始报文始终完整保存，可事后换口径重算")
        body = card.body
        body.columnconfigure(1, weight=1)
        self._label(body, "解码协议").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        self._entry(body, "protocol", "combo", 22, options).grid(
            row=0, column=1, sticky="w", pady=4)
        tk.Label(body, text=" | ".join(f"{p['name']}: {p['description']}" for p in plugins),
                 font=self.app.theme.f["small"], bg=PALETTE["card"], fg=PALETTE["faint"],
                 wraplength=1000, justify="left").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(2, 8))

        for row, (key, label, pattern) in enumerate((
            ("dbc_path", "DBC 文件/目录", "*.dbc"),
            ("canopen_eds", "EDS 文件", "*.eds"),
        ), start=2):
            self._label(body, label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            holder = tk.Frame(body, bg=PALETTE["card"])
            holder.grid(row=row, column=1, columnspan=3, sticky="ew", pady=4)
            holder.columnconfigure(0, weight=1)
            self._entry(holder, key, "text", 58).grid(row=0, column=0, sticky="ew")
            ttk.Button(holder, text="浏览…",
                       command=lambda k=key, p=pattern: self._choose_file(k, p)).grid(
                row=0, column=1, padx=8)
        self._label(body, "多帧超时 (秒)").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=4)
        self._entry(body, "isotp_timeout", "text", 10).grid(row=4, column=1, sticky="w", pady=4)
        return card

    def _choose_file(self, key: str, pattern: str) -> None:
        path = filedialog.askopenfilename(title="选择文件", filetypes=[(pattern, pattern)])
        if path:
            self.vars[key].set(path)

    def _section_j1939(self, host) -> Card:
        card = Card(host, title="J1939 解析参数",
                    subtitle="字节下标从 0 开始；原始数据始终完整保存，可随时改口径重新解析")
        body = card.body
        specs = [
            ("speed_byte", "车速字节"),
            ("rpm_byte", "转速字节"),
            ("gear_byte", "挡位字节"),
            ("service_brake_byte", "行车制动字节"),
            ("service_brake_bit", "行车制动位"),
            ("parking_brake_byte", "驻车制动字节"),
            ("parking_brake_bit", "驻车制动位"),
            ("brake_active_level", "刹车有效电平"),
        ]
        for i, (key, label) in enumerate(specs):
            row, col = divmod(i, 4)
            self._label(body, label).grid(row=row, column=col * 2, sticky="w",
                                          padx=(0, 6), pady=4)
            self._entry(body, key, "text", 6).grid(
                row=row, column=col * 2 + 1, sticky="w", padx=(0, 26), pady=4)
        tk.Label(body, text="标准值：车速=1，转速=3，挡位=3，脚刹=字节5位0，手刹=字节5位1。"
                            "各车型刹车位差异大，可录制一段后对照原始字节调整。",
                 font=self.app.theme.f["small"], bg=PALETTE["card"], fg=PALETTE["faint"],
                 wraplength=980, justify="left").grid(row=2, column=0, columnspan=8,
                                                      sticky="w", pady=(6, 0))
        return card

    def _section_threshold(self, host) -> Card:
        card = Card(host, title="分析阈值",
                    subtitle="用于超速 / 急刹 / 长怠速事件识别，修改后会自动重算已加载的数据")
        body = card.body
        specs = [
            ("overspeed_warn", "超速预警 (km/h)", 8),
            ("overspeed_alarm", "超速告警 (km/h)", 8),
            ("harsh_brake_ms2", "急刹减速度 (m/s²)", 8),
            ("idle_seconds", "长怠速阈值 (秒)", 8),
        ]
        for i, (key, label, width) in enumerate(specs):
            row, col = divmod(i, 2)
            self._label(body, label).grid(row=row, column=col * 2, sticky="w",
                                          padx=(0, 8), pady=4)
            self._entry(body, key, "text", width).grid(
                row=row, column=col * 2 + 1, sticky="w", padx=(0, 40), pady=4)
        self._label(body, "通用事件规则 (JSON)").grid(row=2, column=0, sticky="w",
                                                      padx=(0, 8), pady=4)
        self._entry(body, "event_rules", "text", 86).grid(
            row=2, column=1, columnspan=3, sticky="ew", pady=4)
        tk.Label(body, text='例：[{"signal":"rpm","op":">=","value":3000,"label":"高转速","duration_s":2}]'
                            "　signal 可为任意协议解析出的信号名；留空 [] 表示只用内置规则。",
                 font=self.app.theme.f["small"], bg=PALETTE["card"], fg=PALETTE["faint"],
                 wraplength=1000, justify="left").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(2, 0))
        return card

    def _section_about(self, host) -> Card:
        card = Card(host, title="关于")
        body = card.body
        try:
            import can
            can_version = can.__version__
        except Exception:
            can_version = "未安装"
        lines = [
            ("版本", f"v{self.app.version}"),
            ("Python", sys.version.split()[0]),
            ("平台", f"{sys.platform}"),
            ("python-can", can_version),
            ("配置文件", str(config_path())),
        ]
        for i, (key, value) in enumerate(lines):
            self._label(body, key).grid(row=i, column=0, sticky="w", padx=(0, 14), pady=2)
            tk.Label(body, text=value, font=self.app.theme.f["mono_small"],
                     bg=PALETTE["card"], fg=PALETTE["ink"], anchor="w").grid(
                row=i, column=1, sticky="w", pady=2)
        return card

    # ------------------------------------------------------------------ 读写
    def _choose_dir(self) -> None:
        path = filedialog.askdirectory(title="选择保存目录",
                                       initialdir=self.vars["out_dir"].get() or None)
        if path:
            self.vars["out_dir"].set(path)

    def load_values(self) -> None:
        for key, var in self.vars.items():
            value = self.app.cfg.get(key, DEFAULTS.get(key, ""))
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set(str(value))
        self.lbl_msg.config(text="")

    def _validate(self) -> tuple[Optional[str], Optional[str]]:
        """返回 (错误字段, 错误说明)。"""
        def _int(key: str, lo: int, hi: int, label: str):
            try:
                value = int(float(self.vars[key].get()))
            except (TypeError, ValueError):
                return None, f"{label}必须是整数"
            if not (lo <= value <= hi):
                return None, f"{label}需在 {lo}~{hi} 之间"
            return value, None

        for key, label in (("speed_byte", "车速字节"), ("rpm_byte", "转速字节"),
                           ("gear_byte", "挡位字节"), ("service_brake_byte", "行车制动字节"),
                           ("service_brake_bit", "行车制动位"),
                           ("parking_brake_byte", "驻车制动字节"),
                           ("parking_brake_bit", "驻车制动位")):
            _, err = _int(key, 0, 7, label)
            if err:
                return key, err
        level, err = _int("brake_active_level", 0, 1, "刹车有效电平")
        if err:
            return "brake_active_level", err
        max_mb, err = _int("max_file_mb", 0, 1024 * 64, "单卷上限")
        if err:
            return "max_file_mb", err
        try:
            bitrate = int(float(self.vars["bitrate"].get()))
            if bitrate <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return "bitrate", "CAN 波特率必须是正整数"
        try:
            serial_baud = int(float(self.vars["serial_baud"].get()))
            if serial_baud <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return "serial_baud", "串口波特率必须是正整数"
        try:
            warn = float(self.vars["overspeed_warn"].get())
            alarm = float(self.vars["overspeed_alarm"].get())
            harsh = float(self.vars["harsh_brake_ms2"].get())
            idle = float(self.vars["idle_seconds"].get())
        except (TypeError, ValueError):
            return "overspeed_warn", "阈值必须是数字"
        if warn < 0 or alarm <= 0 or harsh <= 0 or idle <= 0:
            return "overspeed_warn", "阈值必须大于 0"
        try:
            flush = float(self.vars["flush_seconds"].get())
        except (TypeError, ValueError):
            return "flush_seconds", "落盘刷新必须是数字"
        if not (0.2 <= flush <= 60):
            return "flush_seconds", "落盘刷新需在 0.2~60 秒之间"
        if warn > alarm:
            return "overspeed_warn", "超速预警值不能大于告警值"
        if not self.vars["prefix"].get().strip():
            return "prefix", "文件名前缀不能为空"
        if not self.vars["out_dir"].get().strip():
            return "out_dir", "保存目录不能为空"
        return None, None

    def save(self) -> None:
        key, err = self._validate()
        if err:
            self.lbl_msg.config(text=err, fg=PALETTE["danger"])
            widget = self._entries.get(key or "")
            if widget is not None:
                widget.focus_set()
            return
        cfg = self.app.cfg
        for name, var in self.vars.items():
            value = var.get()
            if name in ("max_file_mb", "speed_byte", "rpm_byte", "gear_byte",
                        "service_brake_byte", "service_brake_bit",
                        "parking_brake_byte", "parking_brake_bit", "brake_active_level"):
                value = int(float(value))
            elif name in ("overspeed_warn", "overspeed_alarm", "harsh_brake_ms2",
                          "idle_seconds", "flush_seconds"):
                value = float(value)
            cfg[name] = value
        try:
            cfg.save()
        except OSError as exc:
            self.lbl_msg.config(text=f"保存失败：{exc}", fg=PALETTE["danger"])
            return
        self.lbl_msg.config(text=f"已保存 · {self.app.cfg.path}", fg=PALETTE["ok"])
        self.app.set_status("设置已保存", "ok")
        live = self.app.pages.get("live")
        if live is not None and hasattr(live, "sync_from_config"):
            live.sync_from_config()
        self.app.refresh_analysis()

    def reset(self) -> None:
        if not messagebox.askyesno("恢复默认", "把所有设置恢复为默认值？\n（不会删除已录制的数据）"):
            return
        for key, var in self.vars.items():
            value = DEFAULTS.get(key, "")
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set(str(value))
        self.lbl_msg.config(text="已填入默认值，点【保存设置】生效", fg=PALETTE["warn"])

    def on_show(self) -> None:
        self.load_values()
