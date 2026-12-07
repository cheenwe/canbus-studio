"""自绘控件：卡片、KPI、折线图、条形图、挡位时间轴、表格。

Tkinter 没有现成图表，这里全部用 Canvas 画：
* 折线图支持双 Y 轴、缩放、拖动、十字光标、制动区间、事件标记；
* 大数据量按像素桶抽稀（保留毛刺），几十万点也能流畅重绘；
* 表格只保留有限行，录制再久界面也不会越来越卡。
"""

from __future__ import annotations

import bisect
import math
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional, Sequence

from .analysis import format_clock, value_at
from .theme import PALETTE

MONO_FAMILY = "Consolas"
UI_FAMILY = ""


def configure_fonts(mono: str, ui: str = "") -> None:
    """由 App 在启动时注入实际可用的字体族（Windows 上是 Consolas）。"""
    global MONO_FAMILY, UI_FAMILY
    MONO_FAMILY = mono
    UI_FAMILY = ui


# --------------------------------------------------------------------------- 基础
def mix(color: str, other: str = "#FFFFFF", ratio: float = 0.85) -> str:
    """把颜色往 other 混合（Tk Canvas 没有透明度，用混色模拟浅色填充）。"""
    try:
        c1 = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        c2 = tuple(int(other[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, IndexError):
        return color
    out = tuple(round(a + (b - a) * ratio) for a, b in zip(c1, c2))
    return "#%02X%02X%02X" % out


def round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
               r: float = 6, **kwargs):
    r = max(0, min(r, abs(x2 - x1) / 2, abs(y2 - y1) / 2))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class Card(tk.Frame):
    """白底圆角感卡片（1px 描边 + 内边距）。"""

    def __init__(self, parent, title: Optional[str] = None, subtitle: str = "",
                 pad: tuple[int, int] = (14, 12), **kwargs):
        super().__init__(parent, bg=PALETTE["card"], bd=0,
                         highlightbackground=PALETTE["border"], highlightthickness=1, **kwargs)
        self.body = tk.Frame(self, bg=PALETTE["card"])
        self.head: Optional[tk.Frame] = None
        if title:
            self.head = tk.Frame(self, bg=PALETTE["card"])
            self.head.pack(fill="x", padx=pad[0], pady=(8, 0))
            tk.Label(self.head, text=title, font=(UI_FAMILY, 10, "bold"), bg=PALETTE["card"],
                     fg=PALETTE["ink"]).pack(side="left")
            if subtitle:
                self.subtitle_label = tk.Label(self.head, text=subtitle, font=(UI_FAMILY, 8),
                                               bg=PALETTE["card"], fg=PALETTE["muted"])
                self.subtitle_label.pack(side="left", padx=(8, 0))
        self.body.pack(fill="both", expand=True, padx=pad[0],
                       pady=(6 if title else pad[1], pad[1]))

    def set_subtitle(self, text: str, color: Optional[str] = None) -> None:
        if getattr(self, "subtitle_label", None) is not None:
            self.subtitle_label.config(text=text)
            if color:
                self.subtitle_label.config(fg=color)


class KpiCard(tk.Frame):
    """顶部指标卡：左侧色条 + 大号数字 + 单位 + 副标题。"""

    def __init__(self, parent, title: str, unit: str = "", accent: str = PALETTE["accent"],
                 value: str = "--", width: int = 130):
        super().__init__(parent, bg=PALETTE["card"], bd=0, width=width,
                         highlightbackground=PALETTE["border"], highlightthickness=1)
        self._accent = accent
        bar = tk.Frame(self, bg=accent, width=4)
        bar.pack(side="left", fill="y")
        inner = tk.Frame(self, bg=PALETTE["card"])
        inner.pack(side="left", fill="both", expand=True, padx=(11, 10), pady=(7, 6))
        self.title_label = tk.Label(inner, text=title, font=(UI_FAMILY, 8), bg=PALETTE["card"],
                                    fg=PALETTE["muted"], anchor="w")
        self.title_label.pack(fill="x")
        line = tk.Frame(inner, bg=PALETTE["card"])
        line.pack(fill="x", pady=(2, 0))
        self.value_label = tk.Label(line, text=value, font=(MONO_FAMILY, 20, "bold"),
                                    bg=PALETTE["card"], fg=PALETTE["ink"], anchor="w")
        self.value_label.pack(side="left")
        self.unit_label = tk.Label(line, text=unit, font=(UI_FAMILY, 8), bg=PALETTE["card"],
                                   fg=PALETTE["muted"], anchor="sw")
        self.unit_label.pack(side="left", padx=(4, 0), pady=(0, 4))
        self.sub_label = tk.Label(inner, text="", font=(UI_FAMILY, 8), bg=PALETTE["card"],
                                  fg=PALETTE["muted"], anchor="w")
        self.sub_label.pack(fill="x")

    def set(self, value: str, sub: Optional[str] = None, color: Optional[str] = None,
            unit: Optional[str] = None) -> None:
        self.value_label.config(text=value, fg=color or PALETTE["ink"])
        if sub is not None:
            self.sub_label.config(text=sub)
        if unit is not None:
            self.unit_label.config(text=unit)


# --------------------------------------------------------------------------- 折线图
class Series:
    __slots__ = ("name", "color", "ts", "vs", "axis", "fill", "unit", "width", "dash")

    def __init__(self, name: str, color: str, ts: Sequence[float], vs: Sequence[float],
                 axis: str = "left", fill: bool = False, unit: str = "",
                 width: float = 1.8, dash: bool = False):
        self.name = name
        self.color = color
        self.ts = ts
        self.vs = vs
        self.axis = axis
        self.fill = fill
        self.unit = unit
        self.width = width
        self.dash = dash


def _nice_range(lo: float, hi: float, ticks: int = 4) -> tuple[float, float]:
    if hi <= lo:
        hi = lo + 1.0
    span = hi - lo
    step = 10 ** math.floor(math.log10(max(1e-9, span / ticks)))
    for mult in (1, 2, 2.5, 5, 10):
        if span / (step * mult) <= ticks:
            step *= mult
            break
    return math.floor(lo / step) * step, math.ceil(hi / step) * step


def _fmt_tick(value: float) -> str:
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    if abs(value) >= 10:
        return f"{value:.0f}"
    return f"{value:.1f}".rstrip("0").rstrip(".")


class LineChart(tk.Canvas):
    """双 Y 轴折线图（车速左轴 / 转速右轴）。"""

    MARGIN_LEFT = 52
    MARGIN_RIGHT = 52
    MARGIN_TOP = 30
    MARGIN_BOTTOM = 26

    def __init__(self, parent, height: int = 240, empty_text: str = "暂无数据",
                 show_legend: bool = True, **kwargs):
        super().__init__(parent, height=height, bg=PALETTE["card"],
                         highlightthickness=0, bd=0, **kwargs)
        self.series: list[Series] = []
        self.spans: list[tuple[float, float]] = []
        self.markers: list[tuple[float, str]] = []
        self.empty_text = empty_text
        self.show_legend = show_legend
        self.on_seek: Optional[Callable[[float], None]] = None
        self.on_view_change: Optional[Callable[[float, float], None]] = None

        self._data_range = (0.0, 1.0)
        self._view = (0.0, 1.0)
        self._cursor: Optional[float] = None
        self._hover: Optional[tuple[int, int]] = None
        self._geom: Optional[dict] = None
        self._cache_key = None
        self._draw_job = None
        self._drag_start: Optional[tuple[int, float]] = None
        self._dragged = False

        self.bind("<Configure>", lambda e: self._invalidate())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<MouseWheel>", self._on_wheel)
        self.bind("<Button-4>", lambda e: self._zoom(0.8, e.x))
        self.bind("<Button-5>", lambda e: self._zoom(1.25, e.x))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Double-Button-1>", lambda e: self.fit())

    # ---- 数据 ----
    def set_series(self, series: Sequence[Series], fit: bool = True) -> None:
        self.series = list(series)
        lo, hi = None, None
        for s in self.series:
            if not s.ts:
                continue
            lo = s.ts[0] if lo is None else min(lo, s.ts[0])
            hi = s.ts[-1] if hi is None else max(hi, s.ts[-1])
        if lo is None:
            lo, hi = 0.0, 1.0
        if hi <= lo:
            hi = lo + 1.0
        self._data_range = (lo, hi)
        if fit:
            self._view = (lo, hi)
        self._invalidate()

    def set_spans(self, spans: Sequence[tuple[float, float]]) -> None:
        self.spans = list(spans)
        self._invalidate()

    def set_markers(self, markers: Sequence[tuple[float, str]]) -> None:
        self.markers = list(markers)
        self._invalidate()

    def set_cursor(self, t: Optional[float]) -> None:
        self._cursor = t
        self._request_draw()

    def set_view(self, t0: float, t1: float) -> None:
        lo, hi = self._data_range
        if t1 <= t0:
            return
        t0 = max(lo, t0)
        t1 = min(hi, t1)
        if t1 - t0 < 0.2:
            t1 = t0 + 0.2
        self._view = (t0, t1)
        self._invalidate()
        if self.on_view_change:
            self.on_view_change(t0, t1)

    def fit(self) -> None:
        self._view = self._data_range
        self._invalidate()
        if self.on_view_change:
            self.on_view_change(*self._view)

    def get_view(self) -> tuple[float, float]:
        return self._view

    # ---- 交互 ----
    def _on_wheel(self, event) -> None:
        # Windows/macOS：delta 正负；缩放锚点跟随鼠标
        factor = 0.82 if event.delta > 0 else 1.22
        self._zoom(factor, event.x)

    def _zoom(self, factor: float, x: int) -> None:
        if not self._geom:
            self._prepare()
        g = self._geom
        if not g:
            return
        t0, t1 = self._view
        anchor = g["t0"] + (x - g["left"]) / max(1, g["pw"]) * (g["t1"] - g["t0"])
        span = (t1 - t0) * factor
        data_span = self._data_range[1] - self._data_range[0]
        span = max(0.5, min(span, data_span * 1.05))
        ratio = (anchor - t0) / max(1e-9, t1 - t0)
        new_t0 = anchor - span * ratio
        new_t1 = new_t0 + span
        if new_t0 < self._data_range[0]:
            new_t0 = self._data_range[0]
            new_t1 = new_t0 + span
        if new_t1 > self._data_range[1]:
            new_t1 = self._data_range[1]
            new_t0 = new_t1 - span
        self.set_view(new_t0, new_t1)

    def _on_press(self, event) -> None:
        self._drag_start = (event.x, self._view[0])
        self._dragged = False

    def _on_drag(self, event) -> None:
        if not self._drag_start or not self._geom:
            return
        g = self._geom
        dx = event.x - self._drag_start[0]
        if abs(dx) > 2:
            self._dragged = True
        dt = -dx / max(1, g["pw"]) * (self._view[1] - self._view[0])
        t0 = self._drag_start[1] + dt
        span = self._view[1] - self._view[0]
        lo, hi = self._data_range
        t0 = max(lo, min(t0, hi - span))
        self._view = (t0, t0 + span)
        self._invalidate()

    def _on_release(self, event) -> None:
        if not self._dragged and self.on_seek and self._geom:
            g = self._geom
            if g["left"] <= event.x <= g["left"] + g["pw"]:
                t = g["t0"] + (event.x - g["left"]) / max(1, g["pw"]) * (g["t1"] - g["t0"])
                self.on_seek(t)
        self._drag_start = None
        self._dragged = False

    def _on_motion(self, event) -> None:
        self._hover = (event.x, event.y)
        self._request_draw()

    def _on_leave(self, event) -> None:
        self._hover = None
        self._request_draw()

    # ---- 绘制 ----
    def _invalidate(self) -> None:
        self._cache_key = None
        self._request_draw()

    def _request_draw(self) -> None:
        if self._draw_job is None:
            self._draw_job = self.after(16, self._draw)

    def _prepare(self) -> Optional[dict]:
        w = max(1, self.winfo_width())
        h = max(1, self.winfo_height())
        right_axis = any(s.axis == "right" and s.vs for s in self.series)
        left = self.MARGIN_LEFT
        right = self.MARGIN_RIGHT if right_axis else 16
        top = self.MARGIN_TOP
        bottom = self.MARGIN_BOTTOM
        pw = max(20, w - left - right)
        ph = max(20, h - top - bottom)
        t0, t1 = self._view
        key = (round(t0, 4), round(t1, 4), w, h, len(self.series), self._data_version())
        if key == self._cache_key and self._geom:
            return self._geom

        def axis_values(axis: str) -> list[float]:
            values: list[float] = []
            for s in self.series:
                if s.axis != axis or not s.vs:
                    continue
                i0 = bisect.bisect_left(s.ts, t0)
                i1 = bisect.bisect_right(s.ts, t1)
                values.extend(s.vs[i0:i1])
            return values

        lvals = axis_values("left")
        rvals = axis_values("right")
        if lvals:
            llo, lhi = min(lvals), max(lvals)
            if llo >= 0:
                llo = 0.0
            llo, lhi = _nice_range(llo, lhi if lhi > llo else llo + 1)
        else:
            llo, lhi = 0.0, 1.0
        if rvals:
            rlo, rhi = min(rvals), max(rvals)
            if rlo >= 0:
                rlo = 0.0
            rlo, rhi = _nice_range(rlo, rhi if rhi > rlo else rlo + 1)
        else:
            rlo, rhi = 0.0, 1.0

        from .analysis import decimate

        points = {}
        for idx, s in enumerate(self.series):
            points[idx] = decimate(s.ts, s.vs, t0, t1, max(240, pw * 2))
        self._geom = {
            "w": w, "h": h, "left": left, "right": right, "top": top, "bottom": bottom,
            "pw": pw, "ph": ph, "t0": t0, "t1": t1,
            "llo": llo, "lhi": lhi, "rlo": rlo, "rhi": rhi,
            "right_axis": right_axis, "points": points,
        }
        self._cache_key = key
        return self._geom

    def _data_version(self) -> int:
        return sum(len(s.vs) for s in self.series)

    def _draw(self) -> None:
        self._draw_job = None
        self.delete("all")
        g = self._prepare()
        if not g:
            return
        c = PALETTE
        w, h = g["w"], g["h"]
        if w < 40 or h < 40:
            return
        left, top, pw, ph = g["left"], g["top"], g["pw"], g["ph"]
        t0, t1 = g["t0"], g["t1"]
        sx = lambda t: left + (t - t0) / max(1e-9, t1 - t0) * pw
        sy_l = lambda v: top + ph - (v - g["llo"]) / max(1e-9, g["lhi"] - g["llo"]) * ph
        sy_r = lambda v: top + ph - (v - g["rlo"]) / max(1e-9, g["rhi"] - g["rlo"]) * ph

        # 制动区间
        for a, b in self.spans:
            if b < t0 or a > t1:
                continue
            x1, x2 = sx(max(a, t0)), sx(min(b, t1))
            if x2 > x1:
                self.create_rectangle(x1, top, max(x1 + 0.7, x2), top + ph,
                                      fill="#FEE2E2", outline="")

        # 网格与刻度
        for i in range(5):
            frac = i / 4
            y = top + ph * frac
            self.create_line(left, y, left + pw, y, fill=c["chart_grid"])
            self.create_text(left - 8, y, anchor="e", font=(UI_FAMILY, 8), fill=c["muted"],
                             text=_fmt_tick(g["lhi"] - (g["lhi"] - g["llo"]) * frac))
            if g["right_axis"]:
                self.create_text(left + pw + 8, y, anchor="w", font=(UI_FAMILY, 8), fill=c["muted"],
                                 text=_fmt_tick(g["rhi"] - (g["rhi"] - g["rlo"]) * frac))

        for i in range(6):
            frac = i / 5
            x = left + pw * frac
            t = t0 + (t1 - t0) * frac
            self.create_line(x, top + ph, x, top + ph + 4, fill=c["chart_axis"])
            self.create_text(x, top + ph + 15, anchor="n", font=(UI_FAMILY, 8), fill=c["muted"],
                             text=format_clock(t))

        # 曲线
        for idx, s in enumerate(self.series):
            pts = g["points"].get(idx) or []
            if not pts:
                continue
            mapper = sy_r if s.axis == "right" else sy_l
            coords = []
            for t, v in pts:
                coords.extend((sx(t), mapper(v)))
            if s.fill and len(coords) >= 4:
                poly = list(coords) + [coords[-2], top + ph, coords[0], top + ph]
                self.create_polygon(poly, fill=mix(s.color, "#FFFFFF", 0.86), outline="")
            if len(coords) >= 4:
                self.create_line(coords, fill=s.color, width=s.width,
                                 dash=(4, 3) if s.dash else None, joinstyle="round",
                                 capstyle="round")

        # 事件标记
        for t, color in self.markers:
            if t0 <= t <= t1:
                x = sx(t)
                self.create_line(x, top, x, top + ph, fill=color, dash=(3, 3))

        # 单位
        left_series = [s for s in self.series if s.axis == "left" and s.vs]
        right_series = [s for s in self.series if s.axis == "right" and s.vs]
        if left_series:
            self.create_text(left - 8, top - 12, anchor="e", font=(UI_FAMILY, 8),
                             fill=left_series[0].color, text=left_series[0].unit)
        if right_series:
            self.create_text(left + pw + 8, top - 12, anchor="w", font=(UI_FAMILY, 8),
                             fill=right_series[0].color, text=right_series[0].unit)

        # 图例
        if self.show_legend and self.series:
            items = [(s.name, s.color) for s in self.series if s.vs]
            if items:
                widths = [7 * len(name) + 30 for name, _ in items]
                total = sum(widths)
                x = left + pw / 2 - total / 2
                y = 12
                for (name, color), iw in zip(items, widths):
                    self.create_line(x, y, x + 16, y, fill=color, width=2.4)
                    self.create_text(x + 21, y, anchor="w", font=(UI_FAMILY, 8),
                                     fill=c["ink"], text=name)
                    x += iw

        # 回放游标
        if self._cursor is not None and t0 <= self._cursor <= t1:
            x = sx(self._cursor)
            self.create_line(x, top, x, top + ph, fill=c["ink"], dash=(4, 3), width=1)
            label = format_clock(self._cursor)
            tw = 7.2 * len(label) + 12
            x0 = min(max(left, x - tw / 2), left + pw - tw)
            round_rect(self, x0, top + ph - 22, x0 + tw, top + ph - 4, 4,
                       fill=c["ink"], outline="")
            self.create_text(x0 + tw / 2, top + ph - 13, text=label,
                             font=(UI_FAMILY, 8, "bold"), fill="#FFFFFF")

        # 空状态
        if not any(s.vs for s in self.series):
            self.create_text(left + pw / 2, top + ph / 2, text=self.empty_text,
                             font=(UI_FAMILY, 10), fill=c["faint"])

        # 十字光标与提示
        if self._hover and self.series:
            hx, hy = self._hover
            if left <= hx <= left + pw and top <= hy <= top + ph:
                t = t0 + (hx - left) / max(1, pw) * (t1 - t0)
                self.create_line(hx, top, hx, top + ph, fill=c["chart_axis"], dash=(2, 3))
                rows = [format_clock(t)]
                for s in self.series:
                    v = value_at(s.ts, s.vs, t)
                    if v is None:
                        continue
                    rows.append(f"{s.name.split(' ')[0]}  {v:,.1f} {s.unit}")
                if len(rows) > 1:
                    bw = 7.0 * max(len(r) for r in rows) + 20
                    bh = 16 * len(rows) + 10
                    bx = hx + 12 if hx + 12 + bw < left + pw else hx - 12 - bw
                    by = min(max(top + 4, hy - bh / 2), top + ph - bh - 2)
                    round_rect(self, bx, by, bx + bw, by + bh, 6,
                               fill=c["ink"], outline="")
                    for i, text in enumerate(rows):
                        self.create_text(bx + 10, by + 8 + i * 16, anchor="w", text=text,
                                         font=(UI_FAMILY, 8, "bold" if i == 0 else "normal"),
                                         fill="#F8FAFC")

    def clear(self) -> None:
        self.series = []
        self.spans = []
        self.markers = []
        self._data_range = (0.0, 1.0)
        self._view = (0.0, 1.0)
        self._invalidate()


# --------------------------------------------------------------------------- 条形图
class BarChart(tk.Canvas):
    """横向条形图（挡位占比、PGN 分布）。"""

    def __init__(self, parent, height: int = 180, color: str = PALETTE["accent"],
                 unit: str = "", empty_text: str = "暂无数据", width: int = 10, **kwargs):
        super().__init__(parent, height=height, width=width, bg=PALETTE["card"],
                         highlightthickness=0, bd=0, **kwargs)
        self.items: list[tuple[str, float, Optional[str]]] = []
        self.color = color
        self.unit = unit
        self.empty_text = empty_text
        self._job = None
        self.bind("<Configure>", lambda e: self._request_draw())

    def set_data(self, items: Sequence[tuple[str, float]], colors: Optional[Sequence[str]] = None,
                 unit: Optional[str] = None) -> None:
        if unit is not None:
            self.unit = unit
        self.items = [(label, value, (colors[i] if colors and i < len(colors) else None))
                      for i, (label, value) in enumerate(items)]
        self._request_draw()

    def _request_draw(self) -> None:
        if self._job is None:
            self._job = self.after(16, self._draw)

    def _draw(self) -> None:
        self._job = None
        self.delete("all")
        w = max(1, self.winfo_width())
        h = max(1, self.winfo_height())
        c = PALETTE
        if not self.items:
            self.create_text(w / 2, h / 2, text=self.empty_text, font=(UI_FAMILY, 9), fill=c["faint"])
            return
        label_w = min(170, max(84, int(w * 0.30)))
        value_w = 96
        track_x = label_w + 6
        track_w = max(20, w - track_x - value_w)
        row_h = min(26, max(18, (h - 6) / len(self.items)))
        peak = max((v for _, v, _ in self.items), default=1) or 1
        total = sum(v for _, v, _ in self.items) or 1
        for i, (label, value, color) in enumerate(self.items):
            y = 3 + i * row_h
            self.create_text(0, y + row_h / 2, anchor="w", text=label,
                             font=(UI_FAMILY, 8), fill=c["ink"])
            bx = track_x
            bw = max(2.0, value / peak * track_w)
            round_rect(self, bx, y + row_h * 0.28, bx + track_w, y + row_h * 0.72, 3,
                       fill=c["card_alt"], outline="")
            round_rect(self, bx, y + row_h * 0.28, bx + bw, y + row_h * 0.72, 3,
                       fill=color or self.color, outline="")
            share = value / total * 100
            text = f"{value:,.0f}{self.unit}  {share:.0f}%"
            self.create_text(w - 2, y + row_h / 2, anchor="e", text=text,
                             font=(UI_FAMILY, 8), fill=c["muted"])


# --------------------------------------------------------------------------- 表格
class DataTable(tk.Frame):
    """带滚动条的报文表；支持批量追加、限量裁剪、行着色。"""

    def __init__(self, parent, columns: Sequence[tuple[str, str, int]],
                 height: int = 8, tagger: Optional[Callable[[tuple, int], list[str]]] = None):
        super().__init__(parent, bg=PALETTE["card"])
        self.columns = list(columns)
        keys = [c[0] for c in self.columns]
        self.tree = ttk.Treeview(self, columns=keys, show="headings", height=height,
                                 selectmode="browse")
        for key, title, width in self.columns:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="center",
                             stretch=(key in ("data", "gear", "id")))
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=self.vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.tagger = tagger
        self.tree.tag_configure("odd", background="#F8FAFC")
        self.tree.tag_configure("reverse", background="#FEE2E2", foreground="#991B1B")
        self.tree.tag_configure("braking", background="#FFF7ED", foreground="#9A3412")
        self.tree.tag_configure("warn", background="#FEF3C7", foreground="#92400E")
        self._count = 0

    def append(self, rows: Sequence[tuple], max_rows: int = 0) -> None:
        if not rows:
            return
        tree = self.tree
        for i, row in enumerate(rows):
            tags = self.tagger(row, self._count + i) if self.tagger else ()
            tree.insert("", "end", values=row, tags=tags)
        self._count += len(rows)
        if max_rows and self._count > max_rows:
            children = tree.get_children()
            drop = len(children) - max_rows
            if drop > 0:
                tree.delete(*children[:drop])
                self._count -= drop
        tree.yview_moveto(1.0)

    def set_rows(self, rows: Sequence[tuple]) -> None:
        self.clear()
        self.append(rows)
        self.tree.yview_moveto(0.0)

    def clear(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._count = 0

    def count(self) -> int:
        return self._count

    def selected(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self.tree.item(sel[0], "values")

    def bind_select(self, callback: Callable[[tuple], None]) -> None:
        def _handler(_event=None):
            sel = self.tree.selection()
            if sel:
                callback(self.tree.item(sel[0], "values"))
        self.tree.bind("<<TreeviewSelect>>", _handler)


class ScrollableFrame(tk.Frame):
    """竖向滚动容器（设置页用）。"""

    def __init__(self, parent, bg: str = PALETTE["bg"]):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", lambda e: self._bind_wheel(True))
        self.canvas.bind("<Leave>", lambda e: self._bind_wheel(False))

    def _on_inner(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    def _bind_wheel(self, active: bool) -> None:
        if active:
            self.canvas.bind_all("<MouseWheel>", self._on_wheel)
            self.canvas.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-3, "units"))
            self.canvas.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(3, "units"))
        else:
            self.canvas.unbind_all("<MouseWheel>")
            self.canvas.unbind_all("<Button-4>")
            self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event) -> None:
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta * 3, "units")


class StatusPill(tk.Frame):
    """顶部状态灯：● 就绪 / ● 录制中 / ● 已加载。"""

    def __init__(self, parent, bg: str = PALETTE["navy"]):
        super().__init__(parent, bg=bg)
        self.dot = tk.Label(self, text="●", font=(UI_FAMILY, 11), bg=bg, fg="#34D399")
        self.dot.pack(side="left")
        self.text = tk.Label(self, text="就绪", font=(UI_FAMILY, 9, "bold"), bg=bg, fg="#E2E8F0")
        self.text.pack(side="left", padx=(4, 0))

    def set(self, text: str, color: str = "#34D399") -> None:
        self.text.config(text=text)
        self.dot.config(fg=color)


class Segmented(tk.Frame):
    """分段选择器（时间窗、回放倍速）。"""

    def __init__(self, parent, options: Sequence[str], command: Optional[Callable[[str], None]] = None,
                 bg: str = PALETTE["card"], value: Optional[str] = None):
        super().__init__(parent, bg=bg)
        self.command = command
        self.value = value or (options[0] if options else "")
        self.buttons: dict[str, tk.Label] = {}
        for opt in options:
            lbl = tk.Label(self, text=opt, font=(UI_FAMILY, 8, "bold"), bg=bg, fg=PALETTE["muted"],
                           padx=9, pady=3, cursor="hand2")
            lbl.pack(side="left", padx=1)
            lbl.bind("<Button-1>", lambda e, o=opt: self.set(o))
            self.buttons[opt] = lbl
        self._bg = bg
        self._paint()

    def set(self, value: str, notify: bool = True) -> None:
        if value not in self.buttons:
            return
        self.value = value
        self._paint()
        if notify and self.command:
            self.command(value)

    def _paint(self) -> None:
        for opt, lbl in self.buttons.items():
            active = opt == self.value
            lbl.config(bg=PALETTE["accent"] if active else self._bg,
                       fg="#FFFFFF" if active else PALETTE["muted"])


class LinkLabel(tk.Label):
    """看起来像链接的标签（用于“打开目录 / 查看详情”）。"""

    def __init__(self, parent, text: str, command: Callable[[], None],
                 bg: str = PALETTE["card"], color: str = PALETTE["accent"]):
        super().__init__(parent, text=text, font=(UI_FAMILY, 8, "underline"), bg=bg, fg=color,
                         cursor="hand2")
        self.bind("<Button-1>", lambda e: command())
        self.bind("<Enter>", lambda e: self.config(fg=PALETTE["accent_dark"]))
        self.bind("<Leave>", lambda e: self.config(fg=color))


def divider(parent, bg: str = PALETTE["border"]) -> tk.Frame:
    line = tk.Frame(parent, bg=bg, height=1)
    return line
