"""数据分析页：打开日志、曲线缩放、回放、事件清单、报告导出。"""

from __future__ import annotations

import bisect
import tkinter as tk
from tkinter import ttk
from typing import Optional

from .analysis import (
    EVENT_STYLE,
    Event,
    format_clock,
    format_duration,
    gear_distribution,
    kpi_summary,
    value_at,
)
from .j1939 import gear_color, gear_text, pgn_name
from .loader import Recording
from .theme import PALETTE
from .widgets import BarChart, Card, KpiCard, LineChart, Segmented, Series

SPEEDS = [("1x", 1.0), ("2x", 2.0), ("5x", 5.0), ("10x", 10.0), ("30x", 30.0)]


class AnalysisView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE["bg"])
        self.app = app
        self.recording: Optional[Recording] = None
        self.stats: Optional[dict] = None
        self.events: list[Event] = []
        self.playing = False
        self._speed = 1.0
        self._t = 0.0
        self._job = None
        self._updating_scale = False
        self._gear_ts: list[float] = []
        self._overlay: Optional[tk.Frame] = None
        self._kpis: list[KpiCard] = []
        self._build()

    # ------------------------------------------------------------------ 构建
    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=3)
        self.rowconfigure(3, weight=2)

        self._build_toolbar().grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        self._build_kpis().grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        self._build_chart().grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 6))
        self._build_bottom().grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 10))

    def _build_toolbar(self) -> Card:
        card = Card(self)
        body = card.body
        body.columnconfigure(0, weight=1)

        left = tk.Frame(body, bg=PALETTE["card"])
        left.grid(row=0, column=0, sticky="w")
        ttk.Button(left, text="打开文件", command=self.app.open_file_dialog).pack(side="left")
        ttk.Button(left, text="最近录制", command=self.app.show_recent).pack(side="left", padx=6)
        tk.Frame(left, bg=PALETTE["border"], width=1, height=22).pack(side="left", padx=10)
        self.btn_play = ttk.Button(left, text="▶  播放", style="Accent.TButton", command=self.toggle_play)
        self.btn_play.pack(side="left")
        self.btn_stop_play = ttk.Button(left, text="■  停止", command=self.stop_play, state="disabled")
        self.btn_stop_play.pack(side="left", padx=6)
        self.seg_speed = Segmented(left, [s[0] for s in SPEEDS], command=self._on_speed,
                                   bg=PALETTE["card"], value="1x")
        self.seg_speed.pack(side="left", padx=(10, 0))
        self.lbl_time = tk.Label(left, text="00:00 / 00:00", font=self.app.theme.f["mono_small"],
                                 bg=PALETTE["card"], fg=PALETTE["muted"])
        self.lbl_time.pack(side="left", padx=12)

        right = tk.Frame(body, bg=PALETTE["card"])
        right.grid(row=0, column=1, sticky="e")
        self.btn_report = ttk.Button(right, text="导出报告", command=self.app.export_report)
        self.btn_report.pack(side="left", padx=(0, 6))
        self.btn_data = ttk.Button(right, text="导出数据", command=self.app.export_data)
        self.btn_data.pack(side="left")

        self.scale_var = tk.DoubleVar(value=0.0)
        self.scale = ttk.Scale(body, from_=0.0, to=1.0, variable=self.scale_var,
                               command=self._on_scale, state="disabled")
        self.scale.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._set_play_enabled(False)
        return card

    def _build_kpis(self) -> tk.Frame:
        frame = tk.Frame(self, bg=PALETTE["bg"])
        accents = [PALETTE["muted"], PALETTE["accent"], PALETTE["danger"], PALETTE["speed"],
                   PALETTE["rpm"], PALETTE["danger"], "#EA580C", "#B91C1C"]
        for i in range(8):
            card = KpiCard(frame, title="--", unit="", accent=accents[i])
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            frame.columnconfigure(i, weight=1)
            self._kpis.append(card)
        return frame

    def _build_chart(self) -> Card:
        card = Card(self, title="车速 / 转速曲线", subtitle="浅红 = 行车制动 · 竖虚线 = 事件")
        self.lbl_cursor = tk.Label(card.head, text="打开一个录制批次开始分析",
                                   font=self.app.theme.f["small"], bg=PALETTE["card"],
                                   fg=PALETTE["muted"])
        self.lbl_cursor.pack(side="right")
        self.chart = LineChart(card.body, height=300, empty_text="打开录制文件后显示曲线")
        self.chart.pack(fill="both", expand=True)
        self.chart.on_seek = self.seek
        return card

    def _build_bottom(self) -> tk.Frame:
        frame = tk.Frame(self, bg=PALETTE["bg"])
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(2, weight=2)
        frame.rowconfigure(0, weight=1)

        gear_card = Card(frame, title="挡位时长")
        gear_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.gear_chart = BarChart(gear_card.body, height=150, unit="s", color=PALETTE["teal"])
        self.gear_chart.pack(fill="both", expand=True)

        pgn_card = Card(frame, title="PGN 分布")
        pgn_card.grid(row=0, column=1, sticky="nsew", padx=(0, 6))
        self.pgn_chart = BarChart(pgn_card.body, height=150, color=PALETTE["accent"])
        self.pgn_chart.pack(fill="both", expand=True)

        events_card = Card(frame, title="事件清单", subtitle="双击跳转到对应时刻")
        events_card.grid(row=0, column=2, sticky="nsew")
        cols = ("kind", "start", "dur", "detail")
        self.event_tree = ttk.Treeview(events_card.body, columns=cols, show="headings",
                                       selectmode="browse", height=6)
        for key, title, width, anchor in (("kind", "类型", 70, "center"),
                                          ("start", "开始", 74, "center"),
                                          ("dur", "持续", 66, "center"),
                                          ("detail", "说明", 220, "w")):
            self.event_tree.heading(key, text=title)
            self.event_tree.column(key, width=width, anchor=anchor,
                                   stretch=(key == "detail"))
        vsb = ttk.Scrollbar(events_card.body, orient="vertical", command=self.event_tree.yview)
        self.event_tree.configure(yscrollcommand=vsb.set)
        self.event_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.event_tree.bind("<Double-Button-1>", self._on_event_open)
        for kind, (label, color) in EVENT_STYLE.items():
            self.event_tree.tag_configure(kind, foreground=color)
        return frame

    # ------------------------------------------------------------------ 加载
    def show_loading(self, path: str) -> None:
        self.hide_loading()
        c = PALETTE
        overlay = tk.Frame(self, bg=c["bg"])
        overlay.place(x=0, y=0, relwidth=1, relheight=1)
        overlay.lift()
        box = Card(overlay, title="正在读取录制文件")
        box.place(relx=0.5, rely=0.45, anchor="center", width=520)
        tk.Label(box.body, text=path, font=self.app.theme.f["small"], bg=c["card"],
                 fg=c["muted"], wraplength=470, anchor="w", justify="left").pack(
            fill="x", pady=(0, 8))
        self._load_text = tk.StringVar(value="准备中…")
        tk.Label(box.body, textvariable=self._load_text, font=self.app.theme.f["body"],
                 bg=c["card"], fg=c["ink"], anchor="w").pack(fill="x", pady=(0, 6))
        self._load_bar = ttk.Progressbar(box.body, mode="determinate", maximum=1.0)
        self._load_bar.pack(fill="x")
        ttk.Button(box.body, text="取消", command=self.app.cancel_loading).pack(
            anchor="e", pady=(10, 0))
        self._overlay = overlay

    def update_loading(self, frac: float, text: str) -> None:
        if not self._overlay:
            return
        self._load_bar.configure(value=max(0.0, min(1.0, frac)))
        self._load_text.set(text)

    def hide_loading(self) -> None:
        if self._overlay is not None:
            self._overlay.destroy()
            self._overlay = None

    def set_recording(self, rec: Recording, stats: dict, events: list[Event]) -> None:
        self.recording = rec
        self.stats = stats
        self.events = events
        self._gear_ts = [p[0] for p in rec.gear_points]
        self.stop_play()

        for card, (title, value, unit) in zip(self._kpis, kpi_summary(stats)):
            card.title_label.config(text=title)
            card.set(value, unit=unit, sub="")

        duration = max(rec.duration, 0.001)
        self.scale.configure(to=duration, state="normal")
        self.scale_var.set(0.0)
        self._t = 0.0
        self._update_time_label()

        self.chart.set_series([
            Series("车速", PALETTE["speed"], rec.speed_t, rec.speed_v,
                   axis="left", fill=True, unit="km/h"),
            Series("转速", PALETTE["rpm"], rec.rpm_t, rec.rpm_v,
                   axis="right", unit="rpm"),
        ])
        self.chart.set_spans(rec.service_spans)
        markers = [(e.start, EVENT_STYLE.get(e.kind, ("", PALETTE["danger"]))[1])
                   for e in events if e.kind in ("overspeed", "harsh_brake")]
        self.chart.set_markers(markers)
        self.chart.set_cursor(0.0)

        gear_items = gear_distribution(stats)
        self.gear_chart.set_data(
            [(gear_text(g).split("（")[0], sec) for g, sec in gear_items],
            colors=[gear_color(g) for g, _ in gear_items], unit="s")
        pgn_items = []
        for pgn, count in sorted(rec.pgn_counts.items(), key=lambda kv: kv[1], reverse=True)[:6]:
            short = (pgn_name(pgn) or "").split(" ")[0]
            pgn_items.append((f"0x{pgn:04X} {short}".strip(), count))
        self.pgn_chart.set_data(pgn_items, unit="")

        self.event_tree.delete(*self.event_tree.get_children())
        for ev in events:
            self.event_tree.insert("", "end", tags=(ev.kind,), values=(
                ev.label, format_clock(ev.start), format_duration(ev.duration), ev.detail))

        self._set_play_enabled(True)
        self.lbl_cursor.config(text=self._meta_text(rec, stats))
        self.app.set_status_right(
            f"{rec.source_format.upper()} · {rec.frame_total:,} 帧 · "
            f"{stats['fps']:.0f} 帧/秒 · 总线负载 {stats['bus_load']:.1f}%")

    def _meta_text(self, rec: Recording, stats: dict) -> str:
        parts = [rec.name]
        if rec.start_time:
            parts.append(rec.start_time)
        parts.append(f"{stats['frames']:,} 帧")
        parts.append(f"{stats['unique_ids']} 个 ID")
        if stats["speed_max"] is not None:
            parts.append(f"最高 {stats['speed_max']:.0f} km/h")
        return " · ".join(parts)

    # ------------------------------------------------------------------ 回放
    def _set_play_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.btn_play.config(state=state)
        self.btn_stop_play.config(state=state)
        self.btn_report.config(state=state)
        self.btn_data.config(state=state)
        self.scale.configure(state="normal" if enabled else "disabled")

    def _on_speed(self, label: str) -> None:
        for text, speed in SPEEDS:
            if text == label:
                self._speed = speed
                break

    def toggle_play(self) -> None:
        if not self.recording:
            return
        if self.playing:
            self._pause()
        else:
            if self._t >= self.recording.duration - 0.05:
                self._t = 0.0
            self.playing = True
            self.btn_play.config(text="❚❚  暂停")
            self.btn_stop_play.config(state="normal")
            self._tick()

    def _pause(self) -> None:
        self.playing = False
        if self._job:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        self.btn_play.config(text="▶  播放")

    def stop_play(self) -> None:
        self._pause()
        self._t = 0.0
        self._update_cursor()

    def _tick(self) -> None:
        self._job = None
        if not self.playing or not self.recording:
            return
        duration = self.recording.duration
        self._t += 0.05 * self._speed
        if self._t >= duration:
            self._t = duration
            self._pause()
        self._update_cursor()
        if self.playing:
            self._job = self.after(50, self._tick)

    def seek(self, t: float) -> None:
        if not self.recording:
            return
        self._t = max(0.0, min(self.recording.duration, t))
        self._update_cursor()

    def _on_scale(self, value) -> None:
        if self._updating_scale or not self.recording:
            return
        try:
            t = float(value)
        except (TypeError, ValueError):
            return
        self._t = max(0.0, min(self.recording.duration, t))
        self._update_cursor(update_scale=False)

    def _update_cursor(self, update_scale: bool = True) -> None:
        if not self.recording:
            return
        self.chart.set_cursor(self._t)
        if update_scale:
            self._updating_scale = True
            self.scale_var.set(self._t)
            self._updating_scale = False
        self._update_time_label()
        speed = value_at(self.recording.speed_t, self.recording.speed_v, self._t)
        rpm = value_at(self.recording.rpm_t, self.recording.rpm_v, self._t)
        gear = None
        if self.recording.gear_points:
            idx = max(0, bisect.bisect_right(self._gear_ts, self._t) - 1)
            gear = self.recording.gear_points[idx][1]
        parts = [f"游标 {format_clock(self._t)}"]
        if speed is not None:
            parts.append(f"车速 {speed:.0f} km/h")
        if rpm is not None:
            parts.append(f"转速 {rpm:.0f} rpm")
        if gear:
            parts.append(f"挡位 {gear_text(gear)}")
        self.lbl_cursor.config(text=" · ".join(parts))

    def _update_time_label(self) -> None:
        duration = self.recording.duration if self.recording else 0.0
        self.lbl_time.config(text=f"{format_clock(self._t)} / {format_clock(duration)}")

    def _on_event_open(self, _event=None) -> None:
        sel = self.event_tree.selection()
        if not sel:
            return
        idx = self.event_tree.index(sel[0])
        if 0 <= idx < len(self.events):
            self._pause()
            self.seek(self.events[idx].start)

    def on_show(self) -> None:
        if self.chart.winfo_width() > 10:
            self.chart._invalidate()
