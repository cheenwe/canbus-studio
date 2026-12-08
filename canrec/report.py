"""离线分析报告（单文件 HTML）。

导出后可以直接发微信 / 邮件给同事，双击用浏览器打开即可看：
曲线、挡位时间轴、挡位占比、事件清单、PGN 分布、解析口径。
图表用内联 SVG 画，不依赖网络、不依赖 JS，打印也正常。
"""

from __future__ import annotations

import html
import math
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence

from .analysis import (
    Event,
    decimate,
    format_clock,
    format_duration,
    gear_distribution,
    kpi_summary,
    top_pgns,
)
from .j1939 import gear_color, gear_text, pgn_name
from .loader import Recording

SPEED_COLOR = "#2563EB"
RPM_COLOR = "#D97706"
GRID = "#E6ECF4"
AXIS = "#94A3B8"
INK = "#0F172A"
MUTED = "#64748B"


# --------------------------------------------------------------------------- SVG 基础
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


def _path(points: Sequence[tuple[float, float]], sx, sy) -> str:
    if not points:
        return ""
    parts = [f"M{sx(points[0][0]):.1f},{sy(points[0][1]):.1f}"]
    for t, v in points[1:]:
        parts.append(f"L{sx(t):.1f},{sy(v):.1f}")
    return "".join(parts)


def svg_chart(series: list[dict], t0: float, t1: float, width: int = 1080,
              height: int = 340, spans: Optional[Sequence[tuple[float, float]]] = None,
              markers: Optional[Sequence[tuple[float, str]]] = None) -> str:
    """双 Y 轴折线图（左：车速，右：转速）。"""
    left = 62
    right = 62
    top = 34
    bottom = 30
    pw = width - left - right
    ph = height - top - bottom
    t1 = max(t1, t0 + 1e-6)

    left_series = [s for s in series if s.get("axis", "left") == "left" and s["points"]]
    right_series = [s for s in series if s.get("axis") == "right" and s["points"]]

    def _range(items):
        values = [v for s in items for _, v in s["points"]]
        if not values:
            return 0.0, 1.0
        lo, hi = min(values), max(values)
        lo = 0.0 if lo >= 0 else lo
        return _nice_range(lo, hi if hi > lo else lo + 1)

    llo, lhi = _range(left_series)
    rlo, rhi = _range(right_series)

    def sx(t: float) -> float:
        return left + (t - t0) / (t1 - t0) * pw

    def sy_left(v: float) -> float:
        return top + ph - (v - llo) / max(1e-9, lhi - llo) * ph

    def sy_right(v: float) -> float:
        return top + ph - (v - rlo) / max(1e-9, rhi - rlo) * ph

    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
           f'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">']
    out.append(f'<rect x="0" y="0" width="{width}" height="{height}" fill="#FFFFFF"/>')

    # 制动区间
    for a, b in (spans or []):
        x1, x2 = sx(max(a, t0)), sx(min(b, t1))
        if x2 > x1:
            out.append(f'<rect x="{x1:.1f}" y="{top}" width="{max(0.8, x2 - x1):.1f}" '
                       f'height="{ph}" fill="#FEE2E2" opacity="0.75"/>')

    # 网格 + 左右刻度
    for i in range(5):
        frac = i / 4
        y = top + ph * frac
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + pw}" y2="{y:.1f}" '
                   f'stroke="{GRID}" stroke-width="1"/>')
        lv = lhi - (lhi - llo) * frac
        rv = rhi - (rhi - rlo) * frac
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" '
                   f'fill="{MUTED}">{_fmt_tick(lv)}</text>')
        if right_series:
            out.append(f'<text x="{left + pw + 8}" y="{y + 4:.1f}" text-anchor="start" font-size="11" '
                       f'fill="{MUTED}">{_fmt_tick(rv)}</text>')

    # 时间刻度
    for i in range(6):
        frac = i / 5
        t = t0 + (t1 - t0) * frac
        x = left + pw * frac
        out.append(f'<line x1="{x:.1f}" y1="{top + ph}" x2="{x:.1f}" y2="{top + ph + 5}" '
                   f'stroke="{AXIS}" stroke-width="1"/>')
        out.append(f'<text x="{x:.1f}" y="{top + ph + 19}" text-anchor="middle" font-size="11" '
                   f'fill="{MUTED}">{format_clock(t)}</text>')

    # 曲线
    for s in series:
        pts = s["points"]
        if not pts:
            continue
        mapper = sy_right if s.get("axis") == "right" else sy_left
        color = s["color"]
        if s.get("fill"):
            area = (_path(pts, sx, mapper) +
                    f"L{sx(pts[-1][0]):.1f},{top + ph}L{sx(pts[0][0]):.1f},{top + ph}Z")
            out.append(f'<path d="{area}" fill="{color}" opacity="0.10" stroke="none"/>')
        out.append(f'<path d="{_path(pts, sx, mapper)}" fill="none" stroke="{color}" '
                   f'stroke-width="{s.get("width", 1.8)}" stroke-linejoin="round" stroke-linecap="round"/>')

    # 事件标记
    for t, color in (markers or []):
        if t0 <= t <= t1:
            x = sx(t)
            out.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + ph}" '
                       f'stroke="{color}" stroke-width="1" stroke-dasharray="3 3" opacity="0.7"/>')

    # 图例与轴名
    lx = left + 6
    for s in series:
        if not s["points"]:
            continue
        out.append(f'<rect x="{lx}" y="12" width="16" height="3" rx="1.5" fill="{s["color"]}"/>')
        out.append(f'<text x="{lx + 22}" y="18" font-size="12" fill="{INK}">{html.escape(s["name"])}</text>')
        lx += 26 + 7.0 * len(s["name"]) + 26

    if left_series:
        out.append(f'<text x="{left}" y="{top - 8}" font-size="11" fill="{left_series[0]["color"]}">'
                   f'{html.escape(left_series[0].get("unit", ""))}</text>')
    if right_series:
        out.append(f'<text x="{left + pw}" y="{top - 8}" text-anchor="end" font-size="11" '
                   f'fill="{right_series[0]["color"]}">{html.escape(right_series[0].get("unit", ""))}</text>')
    out.append("</svg>")
    return "".join(out)


def svg_gear_timeline(segments: Sequence[tuple[float, float, str]], t0: float, t1: float,
                      width: int = 1080, height: int = 74) -> str:
    left, right, top, bottom = 62, 62, 20, 22
    pw = width - left - right
    ph = height - top - bottom
    t1 = max(t1, t0 + 1e-6)
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
           f'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">']
    out.append(f'<rect x="{left}" y="{top}" width="{pw}" height="{ph}" fill="#F8FAFC" rx="4"/>')
    for a, b, gear in segments:
        x1 = left + (max(a, t0) - t0) / (t1 - t0) * pw
        x2 = left + (min(b, t1) - t0) / (t1 - t0) * pw
        w = max(1.0, x2 - x1)
        out.append(f'<rect x="{x1:.1f}" y="{top + 4}" width="{w:.1f}" height="{ph - 8}" rx="2" '
                   f'fill="{gear_color(gear)}" opacity="0.85"/>')
        if w > 30:
            label = gear_text(gear).split("（")[0]
            out.append(f'<text x="{x1 + w / 2:.1f}" y="{top + ph / 2 + 4:.1f}" text-anchor="middle" '
                       f'font-size="11" fill="#FFFFFF">{html.escape(label)}</text>')
    out.append(f'<text x="{left - 8}" y="{top + ph / 2 + 4:.1f}" text-anchor="end" font-size="11" '
               f'fill="{MUTED}">挡位</text>')
    out.append("</svg>")
    return "".join(out)


# --------------------------------------------------------------------------- HTML
def _bar_list(items: Sequence[tuple[str, float]], total: float, color: str = "#2563EB",
              unit: str = "s") -> str:
    if not items:
        return '<p class="empty">无数据</p>'
    peak = max(v for _, v in items) or 1.0
    rows = []
    for label, value in items:
        pct = max(1.0, value / peak * 100)
        share = (value / total * 100) if total else 0
        rows.append(
            '<div class="bar-row">'
            f'<span class="bar-label">{html.escape(label)}</span>'
            f'<span class="bar-track"><span class="bar-fill" style="width:{pct:.1f}%;background:{color}"></span></span>'
            f'<span class="bar-value">{value:,.0f}{unit} · {share:.0f}%</span>'
            "</div>"
        )
    return "".join(rows)


def _kpi_cards(stats: dict) -> str:
    cards = []
    accents = ["#2563EB", "#0F766E", "#DC2626", "#D97706", "#7C3AED", "#B91C1C", "#EA580C", "#475569"]
    for (title, value, unit), color in zip(kpi_summary(stats), accents):
        cards.append(
            f'<div class="kpi" style="--accent:{color}">'
            f'<div class="kpi-title">{html.escape(title)}</div>'
            f'<div class="kpi-value">{html.escape(value)}<span class="kpi-unit">{html.escape(unit)}</span></div>'
            "</div>"
        )
    return "".join(cards)


def _events_table(events: Sequence[Event], limit: int = 200) -> str:
    if not events:
        return '<p class="empty">未识别到事件（倒挡 / 超速 / 急刹 / 长怠速）</p>'
    rows = []
    for ev in events[:limit]:
        rows.append(
            "<tr>"
            f'<td><span class="tag tag-{ev.kind}">{html.escape(ev.label)}</span></td>'
            f"<td>{format_clock(ev.start)}</td>"
            f"<td>{format_duration(ev.duration)}</td>"
            f"<td>{html.escape(ev.detail)}</td>"
            "</tr>"
        )
    more = ""
    if len(events) > limit:
        more = f'<p class="empty">共 {len(events)} 条，此处仅列出前 {limit} 条。</p>'
    return ("<table><thead><tr><th>类型</th><th>开始</th><th>持续</th><th>说明</th></tr></thead>"
            "<tbody>" + "".join(rows) + "</tbody></table>" + more)


def _pgn_table(rec: Recording) -> str:
    total = max(1, rec.frame_total)
    rows = []
    for pgn, count in sorted(rec.pgn_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]:
        rows.append(
            f"<tr><td>0x{pgn:04X}</td><td>{pgn}</td><td>{html.escape(pgn_name(pgn) or '—')}</td>"
            f"<td>{count:,}</td><td>{count / total * 100:.1f}%</td></tr>"
        )
    return ("<table><thead><tr><th>PGN</th><th>十进制</th><th>含义</th><th>帧数</th><th>占比</th></tr></thead>"
            "<tbody>" + "".join(rows) + "</tbody></table>")


def _params_table(rec: Recording) -> str:
    if rec.protocol != "j1939" and rec.signal_specs:
        rows = [
            (html.escape(str(s.get("name") or s.get("key"))),
             html.escape(str(s.get("key"))),
             html.escape(str(s.get("unit") or "—")),
             html.escape(str(s.get("kind") or "—")))
            for s in rec.signal_specs
        ]
        return ("<table><thead><tr><th>信号</th><th>键名</th><th>单位</th><th>类型</th></tr></thead><tbody>"
                + "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td><td>{d}</td></tr>"
                          for a, b, c, d in rows)
                + "</tbody></table>")
    p = rec.params
    rows = [
        ("车速 SPN84", "PGN65265", f"data[{p.speed_byte}:{p.speed_byte + 2}] 小端", "1/256 km/h"),
        ("转速 SPN190", "PGN61444", f"data[{p.rpm_byte}:{p.rpm_byte + 2}] 小端", "0.125 rpm"),
        ("挡位 SPN523", "PGN61445", f"data[{p.gear_byte}]", "标准/扩展编码"),
        ("行车制动", "PGN65265", f"data[{p.service_brake_byte}] bit{p.service_brake_bit}",
         f"有效电平 {p.brake_active_level}"),
        ("驻车制动", "PGN65265", f"data[{p.parking_brake_byte}] bit{p.parking_brake_bit}",
         f"有效电平 {p.brake_active_level}"),
    ]
    return ("<table><thead><tr><th>信号</th><th>PGN</th><th>位置</th><th>分辨率/判定</th></tr></thead><tbody>"
            + "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td><td>{d}</td></tr>" for a, b, c, d in rows)
            + "</tbody></table>")


def build_report(rec: Recording, stats: dict, events: Sequence[Event], out_path: str | Path,
                 version: str = "", generated_at: Optional[datetime] = None) -> Path:
    """生成单文件 HTML 报告，返回路径。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    t1 = max(rec.duration, 1e-3)
    speed_pts = decimate(rec.speed_t, rec.speed_v, 0.0, t1, 1400)
    rpm_pts = decimate(rec.rpm_t, rec.rpm_v, 0.0, t1, 1400)
    series = [
        {"name": "车速", "color": SPEED_COLOR, "points": speed_pts,
         "axis": "left", "fill": True, "unit": "km/h"},
        {"name": "转速", "color": RPM_COLOR, "points": rpm_pts,
         "axis": "right", "unit": "rpm"},
    ]
    spans = rec.service_spans[:400]
    markers = [(e.start, "#B91C1C") for e in events if e.kind in ("overspeed", "harsh_brake")][:300]
    chart = svg_chart(series, 0.0, t1, spans=spans, markers=markers)

    segments = []
    for i, (t, gear) in enumerate(rec.gear_points):
        end = rec.gear_points[i + 1][0] if i + 1 < len(rec.gear_points) else t1
        segments.append((t, end, gear))
    timeline = svg_gear_timeline(segments, 0.0, t1)

    gear_items = [(gear_text(g).split("（")[0], sec) for g, sec in gear_distribution(stats)]
    gear_bars = _bar_list(gear_items, max(1.0, stats["gear_known_time"]), "#0D9488")
    pgn_items = [(label, count) for label, count in top_pgns(rec, 8, short=True)]
    pgn_bars = _bar_list(pgn_items, max(1, rec.frame_total), "#2563EB", unit="")

    warnings = ""
    if rec.warnings:
        warnings = '<div class="warn">' + "<br>".join(html.escape(w) for w in rec.warnings) + "</div>"

    extra_colors = ["#0D9488", "#7C3AED", "#D97706", "#0891B2"]
    for i, (key, ts) in enumerate(list(rec.signals_t.items())[:4]):
        if key in ("speed_kmh", "rpm") or not ts:
            continue
        vs = rec.signals_v.get(key, [])
        if not vs or not all(isinstance(v, (int, float)) for v in vs[:200]):
            continue
        pts = decimate(ts, vs, 0.0, t1, 1400)
        spec = next((s for s in rec.signal_specs if s.get("key") == key), {})
        series.append({
            "name": str(spec.get("name") or key),
            "color": extra_colors[i % len(extra_colors)],
            "points": pts, "axis": "right", "unit": str(spec.get("unit") or ""),
        })

    meta_bits = [f"解码协议 {html.escape(rec.protocol)}"]
    if rec.start_time:
        meta_bits.append(f"开始时间 {html.escape(rec.start_time)}")
    if rec.summary.get("interface"):
        meta_bits.append(f"接口 {html.escape(str(rec.summary.get('interface')))}")
    if rec.summary.get("channel"):
        meta_bits.append(f"通道 {html.escape(str(rec.summary.get('channel')))}")
    if rec.summary.get("bitrate"):
        meta_bits.append(f"{rec.summary.get('bitrate')} bps")
    meta_bits.append(f"数据源 {html.escape(str(rec.path))}")
    meta_bits.append(f"格式 {rec.source_format.upper()}")
    if rec.truncated:
        meta_bits.append(f"明细仅保留前 {len(rec.frames):,} 帧，统计基于全量")

    now = generated_at or datetime.now()
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CAN 总线分析报告 · {html.escape(rec.name)}</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #F1F5F9; color: {INK};
         font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans SC", -apple-system, sans-serif; }}
  .page {{ max-width: 1180px; margin: 0 auto; padding: 24px 20px 48px; }}
  header {{ background: linear-gradient(120deg, #0B2545, #13315C); color: #fff;
            border-radius: 14px; padding: 22px 26px; }}
  header h1 {{ margin: 0 0 6px; font-size: 22px; letter-spacing: .5px; }}
  header .sub {{ color: #9FB3C8; font-size: 13px; }}
  .meta {{ margin-top: 12px; display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: #CBD5E1; }}
  .card {{ background: #fff; border: 1px solid #E2E8F0; border-radius: 12px; padding: 18px 20px;
           margin-top: 16px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }}
  .card h2 {{ margin: 0 0 12px; font-size: 15px; color: {INK}; }}
  .card h2 small {{ font-weight: 400; color: {MUTED}; font-size: 12px; margin-left: 8px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 16px; }}
  .kpi {{ background: #fff; border: 1px solid #E2E8F0; border-left: 4px solid var(--accent);
          border-radius: 10px; padding: 12px 14px; }}
  .kpi-title {{ font-size: 12px; color: {MUTED}; }}
  .kpi-value {{ font-size: 24px; font-weight: 700; margin-top: 4px; letter-spacing: .3px; }}
  .kpi-unit {{ font-size: 12px; font-weight: 400; color: {MUTED}; margin-left: 4px; }}
  .grid2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  th, td {{ text-align: left; padding: 7px 8px; border-bottom: 1px solid #EEF2F7; }}
  th {{ color: {MUTED}; font-weight: 600; background: #F8FAFC; }}
  tr:last-child td {{ border-bottom: none; }}
  .bar-row {{ display: grid; grid-template-columns: 76px 1fr 108px; align-items: center;
              gap: 8px; font-size: 12px; margin: 6px 0; }}
  .bar-track {{ background: #F1F5F9; border-radius: 4px; height: 12px; overflow: hidden; }}
  .bar-fill {{ display: block; height: 100%; border-radius: 4px; }}
  .bar-value {{ color: {MUTED}; text-align: right; font-variant-numeric: tabular-nums; }}
  .tag {{ display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 11px; color: #fff; }}
  .tag-reverse {{ background: #DC2626; }}
  .tag-overspeed {{ background: #EA580C; }}
  .tag-harsh_brake {{ background: #B91C1C; }}
  .tag-idle {{ background: #64748B; }}
  .empty {{ color: {MUTED}; font-size: 12.5px; margin: 6px 0; }}
  .warn {{ background: #FFF7ED; border: 1px solid #FED7AA; color: #9A3412; padding: 10px 14px;
           border-radius: 10px; font-size: 12.5px; margin-top: 16px; }}
  footer {{ color: {MUTED}; font-size: 11.5px; text-align: center; margin-top: 24px; }}
  @media (max-width: 820px) {{ .kpis {{ grid-template-columns: repeat(2, 1fr); }} .grid2 {{ grid-template-columns: 1fr; }} }}
  @media print {{
    body {{ background: #fff; }}
    .page {{ max-width: none; padding: 0; }}
    .card, .kpi {{ box-shadow: none; break-inside: avoid; }}
    header {{ border-radius: 0; }}
  }}
</style>
</head>
<body>
<div class="page">
  <header>
    <h1>CAN 总线录制分析报告</h1>
    <div class="sub">{html.escape(rec.name)} · 共 {stats['frames']:,} 帧 · 时长 {format_clock(stats['duration'])}</div>
    <div class="meta">{''.join(f'<span>{m}</span>' for m in meta_bits)}</div>
  </header>

  {warnings}

  <div class="kpis">{_kpi_cards(stats)}</div>

  <section class="card">
    <h2>车速 / 转速曲线 <small>浅红色带 = 行车制动踩下</small></h2>
    {chart}
  </section>

  <section class="card">
    <h2>挡位时间轴 <small>红色为倒挡 R</small></h2>
    {timeline}
  </section>

  <div class="grid2">
    <section class="card">
      <h2>挡位时长占比</h2>
      {gear_bars}
    </section>
    <section class="card">
      <h2>报文 PGN 分布</h2>
      {pgn_bars}
    </section>
  </div>

  <section class="card">
    <h2>事件清单 <small>共 {len(events)} 条</small></h2>
    {_events_table(events)}
  </section>

  <section class="card">
    <h2>解析口径</h2>
    {_params_table(rec)}
  </section>

  <section class="card">
    <h2>PGN 明细</h2>
    {_pgn_table(rec)}
  </section>

  <footer>
    由 CAN 总线录制分析工具 v{html.escape(version)} 生成 · {now.strftime('%Y-%m-%d %H:%M:%S')}<br>
    统计基于全量报文；明细与曲线为抽稀显示，原始数据见 CSV / JSONL / BLF。
  </footer>
</div>
</body>
</html>
"""
    out_path.write_text(doc, encoding="utf-8")
    return out_path
