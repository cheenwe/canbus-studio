"""实时录制页：连接设置、六项指标、滚动曲线、实时报文表。"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from .analysis import format_bytes, format_duration
from .devices import device_summary
from .j1939 import gear_text, pgn_name
from .theme import PALETTE
from .widgets import BarChart, Card, DataTable, KpiCard, LineChart, Segmented, Series

INTERFACES = ["serial", "socketcan", "pcan", "kvaser", "usb2can", "virtual", "virtual_sim"]
BITRATES = ["125000", "250000", "500000", "1000000"]
WINDOWS = [("30 秒", 30), ("60 秒", 60), ("2 分钟", 120), ("5 分钟", 300)]


class LiveView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE["bg"])
        self.app = app
        self._poll_job = None
        self._speed: list[tuple[float, float]] = []
        self._rpm: list[tuple[float, float]] = []
        self._spans: list[tuple[float, float]] = []
        self._brake_on = False
        self._brake_start = 0.0
        self._gear_counts: dict[str, int] = {}
        self._last_t = 0.0
        self._window = 60
        self._paused = False
        self._last_pgn_refresh = 0.0
        self._rows_total = 0
        self._build()

    # ------------------------------------------------------------------ 构建
    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=4)
        self.rowconfigure(3, weight=2)

        self._build_controls().grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        self._build_kpis().grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        self._build_chart().grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 6))
        self._build_bottom().grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 10))

    def _label(self, parent, text: str, row: int, col: int) -> tk.Label:
        lbl = tk.Label(parent, text=text, font=self.app.theme.f["small"], bg=PALETTE["card"],
                       fg=PALETTE["muted"])
        lbl.grid(row=row, column=col, sticky="w", padx=(0, 5), pady=3)
        return lbl

    def _build_controls(self) -> Card:
        card = Card(self, title="采集设置", subtitle="正在检测适配器…")
        self.control_card = card
        body = card.body
        body.columnconfigure(8, weight=1)
        cfg = self.app.cfg

        self.var_interface = tk.StringVar(value=str(cfg.get("interface", "serial")))
        self.var_channel = tk.StringVar(value=str(cfg.get("channel", "COM3")))
        self.var_bitrate = tk.StringVar(value=str(cfg.get("bitrate", "250000")))
        self.var_serial_baud = tk.StringVar(value=str(cfg.get("serial_baud", "115200")))
        self.var_prefix = tk.StringVar(value=str(cfg.get("prefix", "canlog")))
        self.var_out_dir = tk.StringVar(value=str(cfg.get("out_dir", "")))

        self._label(body, "接口", 0, 0)
        self.cmb_interface = ttk.Combobox(body, textvariable=self.var_interface, values=INTERFACES,
                                          state="readonly", width=11)
        self.cmb_interface.grid(row=0, column=1, padx=(0, 12), pady=3)
        self._label(body, "通道/端口", 0, 2)
        self.cmb_channel = ttk.Combobox(body, textvariable=self.var_channel, width=15)
        self.cmb_channel.grid(row=0, column=3, padx=(0, 4), pady=3)
        self.cmb_channel.bind("<<ComboboxSelected>>", self._on_channel_selected)
        ttk.Button(body, text="检测", width=5, command=self.app.show_devices).grid(
            row=0, column=4, padx=(0, 12), pady=3)
        self._label(body, "CAN 波特率", 0, 5)
        ttk.Combobox(body, textvariable=self.var_bitrate, values=BITRATES, width=9,
                     state="readonly").grid(row=0, column=6, padx=(0, 12), pady=3)
        self._label(body, "前缀", 0, 7)
        ttk.Entry(body, textvariable=self.var_prefix, width=9).grid(
            row=0, column=8, sticky="ew", pady=3)
        actions = tk.Frame(body, bg=PALETTE["card"])
        actions.grid(row=0, column=9, sticky="e", padx=(12, 0))
        self.btn_start = ttk.Button(actions, text="▶  开始录制", style="Success.TButton",
                                    command=self.app.start_recording)
        self.btn_start.pack(side="left", padx=(0, 8))
        self.btn_stop = ttk.Button(actions, text="■  停止录制", style="Danger.TButton",
                                   command=self.app.stop_recording, state="disabled")
        self.btn_stop.pack(side="left")

        self._label(body, "保存目录", 1, 0)
        ttk.Entry(body, textvariable=self.var_out_dir).grid(
            row=1, column=1, columnspan=7, sticky="ew", padx=(0, 6), pady=(5, 0))
        ttk.Button(body, text="浏览…", command=self._choose_dir).grid(
            row=1, column=8, sticky="w", pady=(5, 0))
        ttk.Button(body, text="打开", width=5, command=self._open_data_dir).grid(
            row=1, column=9, sticky="w", padx=(12, 0), pady=(5, 0))
        return card

    def _build_kpis(self) -> tk.Frame:
        frame = tk.Frame(self, bg=PALETTE["bg"])
        specs = [
            ("speed", "车速", "km/h", PALETTE["speed"]),
            ("rpm", "转速", "rpm", PALETTE["rpm"]),
            ("gear", "挡位", "", PALETTE["gear"]),
            ("service_brake", "行车制动", "", PALETTE["danger"]),
            ("parking_brake", "驻车制动", "", PALETTE["purple"]),
            ("fps", "帧率", "帧/秒", PALETTE["muted"]),
        ]
        self.kpi: dict[str, KpiCard] = {}
        for i, (key, title, unit, color) in enumerate(specs):
            card = KpiCard(frame, title=title, unit=unit, accent=color)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            frame.columnconfigure(i, weight=1)
            self.kpi[key] = card
        self.kpi["speed"].set("--", "最高 --")
        self.kpi["rpm"].set("--", "平均 --")
        self.kpi["gear"].set("--", "SPN523")
        self.kpi["service_brake"].set("--", "脚刹")
        self.kpi["parking_brake"].set("--", "手刹")
        self.kpi["fps"].set("--", "总线负载 --")
        return frame

    def _build_chart(self) -> Card:
        card = Card(self, title="实时曲线", subtitle="滚轮缩放 · 拖动平移 · 双击复位")
        bar = tk.Frame(card.head, bg=PALETTE["card"])
        bar.pack(side="right")
        self.seg_window = Segmented(bar, [w[0] for w in WINDOWS], command=self._on_window,
                                    bg=PALETTE["card"], value="60 秒")
        self.seg_window.pack(side="right")
        self.btn_pause = tk.Label(bar, text="暂停滚动", font=self.app.theme.f["small"],
                                  bg=PALETTE["card"], fg=PALETTE["accent"], cursor="hand2",
                                  padx=8)
        self.btn_pause.pack(side="right", padx=(0, 6))
        self.btn_pause.bind("<Button-1>", lambda e: self._toggle_pause())

        self.chart = LineChart(card.body, height=240, empty_text="开始录制后，这里显示车速与转速曲线")
        self.chart.pack(fill="both", expand=True)
        return card

    def _build_bottom(self) -> tk.Frame:
        frame = tk.Frame(self, bg=PALETTE["bg"])
        frame.columnconfigure(0, weight=3)
        frame.columnconfigure(1, weight=2)
        frame.rowconfigure(0, weight=1)

        table_card = Card(frame, title="实时报文", subtitle="界面只显示最近 800 帧，完整数据全部落盘")
        table_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        columns = [
            ("time", "时间(s)", 76), ("id", "CAN ID", 84), ("pgn", "PGN", 58),
            ("dlc", "DLC", 42), ("data", "数据 (HEX)", 170), ("speed", "车速", 58),
            ("rpm", "转速", 62), ("gear", "挡位", 52), ("sb", "脚刹", 44), ("pb", "手刹", 44),
        ]
        self.table = DataTable(table_card.body, columns, height=5, tagger=self._row_tags)
        self.table.pack(fill="both", expand=True)

        side = tk.Frame(frame, bg=PALETTE["bg"])
        side.grid(row=0, column=1, sticky="nsew")
        side.rowconfigure(0, weight=1)
        side.rowconfigure(1, weight=1)
        pgn_card = Card(side, title="PGN 分布")
        pgn_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        self.pgn_chart = BarChart(pgn_card.body, height=70, color=PALETTE["accent"])
        self.pgn_chart.pack(fill="both", expand=True)
        gear_card = Card(side, title="挡位帧数")
        gear_card.grid(row=1, column=0, sticky="nsew")
        self.gear_chart = BarChart(gear_card.body, height=70, color=PALETTE["teal"])
        self.gear_chart.pack(fill="both", expand=True)
        return frame

    # ------------------------------------------------------------------ 事件
    def _choose_dir(self) -> None:
        path = filedialog.askdirectory(title="选择保存目录",
                                       initialdir=self.var_out_dir.get() or None)
        if path:
            self.var_out_dir.set(path)

    def _open_data_dir(self) -> None:
        path = self.var_out_dir.get().strip()
        if not path:
            return
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.app.set_status(f"无法创建目录：{exc}", "error")
            return
        self.app._open_path(path)

    def _on_window(self, label: str) -> None:
        for text, seconds in WINDOWS:
            if text == label:
                self._window = seconds
                break
        if not self._paused and self._last_t:
            self.chart.set_view(max(0.0, self._last_t - self._window), self._last_t)

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self.btn_pause.config(text="继续滚动" if self._paused else "暂停滚动",
                              fg=PALETTE["warn"] if self._paused else PALETTE["accent"])

    def _row_tags(self, row: tuple, index: int) -> list[str]:
        tags = ["odd"] if index % 2 else []
        if row[7] == "R":
            tags.append("reverse")
        elif row[8] == "1":
            tags.append("braking")
        return tags

    # ------------------------------------------------------------------ 录制联动
    def _sync_cfg(self) -> None:
        cfg = self.app.cfg
        cfg["interface"] = self.var_interface.get()
        cfg["channel"] = self.var_channel.get().strip()
        cfg["bitrate"] = self.var_bitrate.get()
        cfg["serial_baud"] = self.var_serial_baud.get()
        cfg["prefix"] = self.var_prefix.get().strip()
        cfg["out_dir"] = self.var_out_dir.get().strip()
        try:
            cfg.save()
        except OSError:
            pass

    def on_recording_started(self, out_dir: str) -> None:
        self._sync_cfg()
        self._speed.clear()
        self._rpm.clear()
        self._spans.clear()
        self._gear_counts.clear()
        self._brake_on = False
        self._last_t = 0.0
        self._rows_total = 0
        self._last_pgn_refresh = 0.0
        self.table.clear()
        self.chart.clear()
        self.chart.set_spans([])
        self.pgn_chart.set_data([])
        self.gear_chart.set_data([])
        for key in ("speed", "rpm", "gear", "service_brake", "parking_brake", "fps"):
            self.kpi[key].set("--")
        self.kpi["fps"].set("--", "总线负载 --")
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.cmb_interface.config(state="disabled")
        self.ent_channel.config(state="disabled")
        self._paused = False
        self.btn_pause.config(text="暂停滚动", fg=PALETTE["accent"])
        self._start_poll()

    def on_recording_stopped(self, snap: dict) -> None:
        self.btn_start.config(state="normal")
        self.btn_stop.config(state="disabled")
        self.cmb_interface.config(state="readonly")
        self.ent_channel.config(state="normal")
        self._cancel_poll()
        self._refresh(snap, [])

    def _start_poll(self) -> None:
        self._cancel_poll()
        self._poll_job = self.after(120, self._poll)

    def _cancel_poll(self) -> None:
        if self._poll_job:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None

    def _poll(self) -> None:
        self._poll_job = None
        rec = self.app.recorder
        if not rec or not rec.running:
            return
        rows = rec.drain(400)
        snap = rec.snapshot()
        if rows:
            self._ingest(rows)
        if self.winfo_ismapped():
            self._refresh(snap, rows)
        self._poll_job = self.after(120, self._poll)

    # ------------------------------------------------------------------ 刷新
    def _ingest(self, rows: list[tuple]) -> None:
        table_rows = []
        for (t, cid, pgn, dlc, data, speed, rpm, gear, sb, pb) in rows:
            if speed != "":
                self._speed.append((t, float(speed)))
            if rpm != "":
                self._rpm.append((t, float(rpm)))
            if gear:
                self._gear_counts[gear] = self._gear_counts.get(gear, 0) + 1
            if sb != "":
                on = int(sb) == 1
                if on and not self._brake_on:
                    self._brake_on = True
                    self._brake_start = t
                elif not on and self._brake_on:
                    self._brake_on = False
                    self._spans.append((self._brake_start, t))
            self._last_t = t
            table_rows.append((
                f"{t:8.3f}", cid, pgn, dlc, data,
                "" if speed == "" else f"{float(speed):.1f}",
                "" if rpm == "" else f"{float(rpm):.0f}",
                gear or "", "" if sb == "" else str(sb), "" if pb == "" else str(pb),
            ))
        self._rows_total += len(rows)
        # 保留最长窗口 + 余量，避免长时间录制内存增长
        cutoff = self._last_t - max(320, self._window + 30)
        if self._speed and self._speed[0][0] < cutoff:
            self._speed = [p for p in self._speed if p[0] >= cutoff]
        if self._rpm and self._rpm[0][0] < cutoff:
            self._rpm = [p for p in self._rpm if p[0] >= cutoff]
        self._spans = [s for s in self._spans if s[1] >= cutoff][-300:]
        # 极端高帧率下（上千帧/秒）给曲线缓冲设上限，避免重绘变慢
        if len(self._speed) > 120_000:
            self._speed = self._speed[::2]
        if len(self._rpm) > 120_000:
            self._rpm = self._rpm[::2]
        if self.winfo_ismapped():
            self.table.append(table_rows, max_rows=800)

    def _refresh(self, snap: dict, rows: list[tuple]) -> None:
        c = PALETTE
        latest = snap.get("latest", {})
        st = snap.get("stats", {})
        cfg = self.app.cfg
        warn = cfg.get_float("overspeed_warn", 60.0)
        alarm = cfg.get_float("overspeed_alarm", 80.0)

        speed = latest.get("speed_kmh")
        if speed is None:
            self.kpi["speed"].set("--", "最高 --")
        else:
            color = c["danger"] if speed >= alarm else (c["warn"] if speed >= warn else c["ink"])
            self.kpi["speed"].set(f"{speed:.0f}", f"最高 {st.get('speed_max') or 0:.0f}", color)

        rpm = latest.get("rpm")
        if rpm is None:
            self.kpi["rpm"].set("--", "平均 --")
        else:
            avg = (st.get("rpm_sum", 0) / st["rpm_n"]) if st.get("rpm_n") else 0
            self.kpi["rpm"].set(f"{rpm:.0f}", f"平均 {avg:.0f}")

        gear = latest.get("gear")
        self.kpi["gear"].set(gear or "--", gear_text(gear),
                             c["danger"] if gear == "R" else c["ink"])

        for key, label in (("service_brake", "脚刹"), ("parking_brake", "手刹")):
            val = latest.get(key)
            on = val == 1
            self.kpi[key].set("踩下" if on else ("松开" if val == 0 else "--"),
                              f"{label} · {st.get(key + '_events', 0)} 次",
                              c["danger"] if on else c["ok"])

        fps = snap.get("fps", 0.0)
        self.kpi["fps"].set(f"{fps:.0f}", f"总线负载 {snap.get('load', 0):.1f}%")

        # 曲线
        if self._speed or self._rpm:
            series = [
                Series("车速", c["speed"], [p[0] for p in self._speed], [p[1] for p in self._speed],
                       axis="left", fill=True, unit="km/h"),
                Series("转速", c["rpm"], [p[0] for p in self._rpm], [p[1] for p in self._rpm],
                       axis="right", unit="rpm"),
            ]
            self.chart.set_series(series, fit=False)
            spans = list(self._spans)
            if self._brake_on:
                spans.append((self._brake_start, self._last_t))
            self.chart.set_spans(spans)
            if not self._paused:
                self.chart.set_view(max(0.0, self._last_t - self._window),
                                    max(0.5, self._last_t))

        # PGN / 挡位统计每秒刷新一次，避免闪烁
        now = self._last_t
        if now - self._last_pgn_refresh >= 1.0:
            self._last_pgn_refresh = now
            pgn_items = []
            for pgn, count in sorted(snap.get("pgn_counts", {}).items(),
                                     key=lambda kv: kv[1], reverse=True)[:5]:
                name = pgn_name(int(pgn))
                pgn_items.append((f"0x{int(pgn):04X} {name}".strip(), count))
            self.pgn_chart.set_data(pgn_items, unit="")
            gear_items = sorted(self._gear_counts.items(), key=lambda kv: -kv[1])[:6]
            self.gear_chart.set_data([(gear_text(g).split("（")[0], n) for g, n in gear_items],
                                     colors=None, unit="")

        self.app.set_status_right(
            f"帧率 {fps:.0f}/s · 已录 {st.get('total', 0):,} 帧 · "
            f"{format_bytes(snap.get('bytes', 0))} · 时长 {format_duration(snap.get('elapsed', 0))}")

    def sync_from_config(self) -> None:
        cfg = self.app.cfg
        self.var_interface.set(str(cfg.get("interface", "serial")))
        self.var_channel.set(str(cfg.get("channel", "")))
        self.var_bitrate.set(str(cfg.get("bitrate", "250000")))
        self.var_serial_baud.set(str(cfg.get("serial_baud", "115200")))
        self.var_prefix.set(str(cfg.get("prefix", "canlog")))
        self.var_out_dir.set(str(cfg.get("out_dir", "")))

    def _on_channel_selected(self, _event=None) -> None:
        """从下拉里选了设备通道，就把接口类型一起切过去。"""
        channel = self.var_channel.get().strip()
        for dev in self.app.devices:
            if str(dev.channel) == channel:
                self.var_interface.set(dev.interface)
                break

    def on_devices_changed(self, devices) -> None:
        channels = sorted({str(d.channel) for d in devices})
        self.cmb_channel.configure(values=channels)
        if devices:
            self.control_card.set_subtitle(device_summary(devices), PALETTE["ok"])
        else:
            self.control_card.set_subtitle(device_summary(devices), PALETTE["warn"])

    def apply_device(self, device) -> None:
        self.var_interface.set(device.interface)
        self.var_channel.set(str(device.channel))
        if device.interface == "serial":
            self.var_serial_baud.set("115200")

    def on_show(self) -> None:
        if self.chart.winfo_width() > 10:
            self.chart._invalidate()
