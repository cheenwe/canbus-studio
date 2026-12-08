"""统计、事件识别、抽稀与导出。

界面曲线和报告都基于这里的结果，保证「屏幕上看到的」和「导出的」完全一致。
"""

from __future__ import annotations

import bisect
import csv
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable, Optional, Sequence

from .j1939 import GEAR_ORDER, pgn_name
from .loader import Recording


# --------------------------------------------------------------------------- 小工具
def format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    if seconds < 60:
        return f"{seconds:.1f}s"
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = int(seconds % 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_clock(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_bytes(size: float) -> str:
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def value_at(ts: Sequence[float], vs: Sequence[float], t: float) -> Optional[float]:
    """取 t 时刻最近一次采样值（时间序列必须升序）。"""
    if not ts:
        return None
    i = bisect.bisect_right(ts, t) - 1
    if i < 0:
        return vs[0]
    if i >= len(vs):
        return vs[-1]
    return vs[i]


def gear_at(points: Sequence[tuple[float, str]], t: float) -> Optional[str]:
    if not points:
        return None
    i = bisect.bisect_right([p[0] for p in points], t) - 1
    if i < 0:
        return points[0][1]
    return points[i][1]


# --------------------------------------------------------------------------- 抽稀
def decimate(ts: Sequence[float], vs: Sequence[float], t0: float, t1: float,
             max_points: int = 1600) -> list[tuple[float, float]]:
    """按像素桶取 min/max，既降点数又保留毛刺。

    100 万点的曲线在 1000px 宽的画布上只画约 2000 个点，重绘才跟得上界面。
    """
    if not ts or t1 <= t0:
        return []
    i0 = bisect.bisect_left(ts, t0)
    i1 = bisect.bisect_right(ts, t1)
    if i1 <= i0:
        return []
    count = i1 - i0
    if count <= max_points:
        return list(zip(ts[i0:i1], vs[i0:i1]))

    buckets = max(1, max_points // 4)
    span = (t1 - t0) / buckets
    out: list[tuple[float, float]] = []
    for b in range(buckets):
        start = t0 + b * span
        end = start + span
        lo = bisect.bisect_left(ts, start, i0, i1)
        hi = bisect.bisect_left(ts, end, lo, i1)
        if hi <= lo:
            continue
        first = (ts[lo], vs[lo])
        last = (ts[hi - 1], vs[hi - 1])
        vmin = vmax = vs[lo]
        imin = imax = lo
        for i in range(lo + 1, hi):
            v = vs[i]
            if v < vmin:
                vmin, imin = v, i
            elif v > vmax:
                vmax, imax = v, i
        pts = [first]
        middle = sorted({imin, imax} - {lo, hi - 1})
        for i in middle:
            pts.append((ts[i], vs[i]))
        pts.append(last)
        pts.sort(key=lambda p: p[0])
        out.extend(pts)
    return out


# --------------------------------------------------------------------------- 事件
@dataclass
class Event:
    kind: str
    label: str
    start: float
    end: float
    peak: Optional[float] = None
    detail: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["duration"] = round(self.duration, 3)
        return data


EVENT_STYLE = {
    "reverse": ("倒挡", "#DC2626"),
    "overspeed": ("超速", "#EA580C"),
    "harsh_brake": ("急刹", "#B91C1C"),
    "idle": ("长怠速", "#64748B"),
}


def _segments_from_states(t: Sequence[float], flag: Sequence[bool]) -> list[tuple[float, float]]:
    spans = []
    start = None
    for i, on in enumerate(flag):
        if on and start is None:
            start = t[i]
        elif not on and start is not None:
            spans.append((start, t[i]))
            start = None
    if start is not None and t:
        spans.append((start, t[-1]))
    return spans


def parse_event_rules(cfg: dict) -> list[dict]:
    """读取通用事件规则。支持 JSON 字符串或列表。

    规则格式：{"signal": "speed_kmh", "op": ">=", "value": 80,
              "label": "超速", "duration_s": 3, "color": "#EA580C"}
    """
    raw = cfg.get("event_rules", "[]")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (ValueError, TypeError):
            return []
    return [r for r in raw if isinstance(r, dict) and r.get("signal")] if isinstance(raw, list) else []


_OPS = {
    ">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "contains": lambda a, b: str(b) in str(a),
}


def build_generic_events(rec: Recording, rules: list[dict]) -> list[Event]:
    """按任意信号规则识别事件（协议无关）。"""
    out: list[Event] = []
    for rule in rules:
        key = str(rule.get("signal", ""))
        ts, vs = rec.signals_t.get(key), rec.signals_v.get(key)
        if not ts or not vs:
            continue
        op = _OPS.get(str(rule.get("op", ">=")), _OPS[">="])
        try:
            target = float(rule.get("value", 0))
        except (TypeError, ValueError):
            target = rule.get("value", 0)
        try:
            flags = [bool(op(v, target)) for v in vs]
        except (TypeError, ValueError):
            continue
        min_s = max(0.0, float(rule.get("duration_s", 0) or 0))
        for t0, t1 in _segments_from_states(ts, flags):
            if t1 - t0 < min_s:
                continue
            lo = bisect.bisect_left(ts, t0)
            hi = bisect.bisect_right(ts, t1)
            nums = [v for v in vs[lo:hi] if isinstance(v, (int, float))]
            peak = max(nums) if nums else None
            out.append(Event(
                str(rule.get("kind") or f"rule_{key}"),
                str(rule.get("label") or f"{key} {rule.get('op', '>=')} {target}"),
                t0, t1, peak,
                f"持续 {format_duration(t1 - t0)}" + (f" · 峰值 {peak:g}" if peak is not None else ""),
            ))
    return out


def build_events(rec: Recording, cfg: dict) -> list[Event]:
    """识别倒挡 / 超速 / 急刹 / 长怠速四类事件。"""
    events: list[Event] = []
    duration = rec.duration

    # 倒挡：挡位序列里 R 的区间
    points = rec.gear_points
    for i, (t0, gear) in enumerate(points):
        if gear != "R":
            continue
        t1 = points[i + 1][0] if i + 1 < len(points) else duration
        peak = None
        if rec.speed_t:
            lo = bisect.bisect_left(rec.speed_t, t0)
            hi = bisect.bisect_right(rec.speed_t, t1)
            if hi > lo:
                peak = max(abs(v) for v in rec.speed_v[lo:hi])
        events.append(Event("reverse", "倒挡", t0, t1, peak,
                            f"持续 {format_duration(t1 - t0)}" + (f" · 最高 {peak:.0f} km/h" if peak else "")))

    # 超速：车速 >= 告警阈值
    alarm = float(cfg.get("overspeed_alarm", 80) or 80)
    if rec.speed_t:
        flags = [v >= alarm for v in rec.speed_v]
        for t0, t1 in _segments_from_states(rec.speed_t, flags):
            lo = bisect.bisect_left(rec.speed_t, t0)
            hi = bisect.bisect_right(rec.speed_t, t1)
            peak = max(rec.speed_v[lo:hi]) if hi > lo else None
            events.append(Event("overspeed", f"超速 ≥{alarm:.0f}", t0, t1, peak,
                                f"持续 {format_duration(t1 - t0)}" + (f" · 峰值 {peak:.0f} km/h" if peak else "")))

    # 急刹：1 秒窗口内减速度超过阈值（km/h/s → m/s²）
    thr = float(cfg.get("harsh_brake_ms2", 3.0) or 3.0)
    if len(rec.speed_t) > 3:
        ts, vs = rec.speed_t, rec.speed_v
        j = 0
        found: list[Event] = []
        i = 1
        while i < len(ts):
            while j < i and ts[i] - ts[j] > 1.0:
                j += 1
            dt = ts[i] - ts[j]
            if dt > 0.2 and vs[i] >= 10:
                decel = (vs[j] - vs[i]) / dt / 3.6
                if decel >= thr:
                    start, end = ts[j], ts[i]
                    peak = decel
                    k = i + 1
                    while k < len(ts) and ts[k] - end <= 2.0:
                        k += 1
                    found.append(Event("harsh_brake", "急刹", start, end, peak,
                                       f"减速度 {peak:.1f} m/s²"))
                    i = k
                    j = max(j, k - 1)
                    continue
            i += 1
        events.extend(found)

    # 长怠速：车速 < 1 km/h 持续超过阈值
    idle_s = float(cfg.get("idle_seconds", 60) or 60)
    if rec.speed_t:
        flags = [abs(v) < 1.0 for v in rec.speed_v]
        for t0, t1 in _segments_from_states(rec.speed_t, flags):
            if t1 - t0 >= idle_s:
                events.append(Event("idle", "长怠速", t0, t1, None,
                                    f"静止 {format_duration(t1 - t0)}"))

    events.extend(build_generic_events(rec, parse_event_rules(cfg)))
    events.sort(key=lambda e: e.start)
    return events


# --------------------------------------------------------------------------- 统计
def compute_stats(rec: Recording, cfg: dict, events: Optional[list[Event]] = None) -> dict:
    duration = max(rec.duration, 0.0)
    speed = rec.speed_v
    rpm = rec.rpm_v

    def _p95(values: list[float]) -> Optional[float]:
        if not values:
            return None
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        return ordered[idx]

    gear_time: dict[str, float] = {}
    for i, (t0, gear) in enumerate(rec.gear_points):
        t1 = rec.gear_points[i + 1][0] if i + 1 < len(rec.gear_points) else duration
        if t1 > t0:
            gear_time[gear] = gear_time.get(gear, 0.0) + (t1 - t0)
    known_gear_time = sum(gear_time.values())

    def _span_time(spans: Iterable[tuple[float, float]]) -> float:
        return sum(max(0.0, b - a) for a, b in spans)

    events = events if events is not None else build_events(rec, cfg)
    overspeed = [e for e in events if e.kind == "overspeed"]
    harsh = [e for e in events if e.kind == "harsh_brake"]
    reverse = [e for e in events if e.kind == "reverse"]
    idle = [e for e in events if e.kind == "idle"]

    bitrate = float(rec.summary.get("bitrate") or cfg.get("bitrate", 250000) or 250000)
    stats = {
        "duration": round(duration, 3),
        "frames": rec.frame_total,
        "unique_ids": len(rec.ids),
        "ext_ratio": (rec.ext_count / rec.frame_total * 100.0) if rec.frame_total else 0.0,
        "fps": (rec.frame_total / duration) if duration > 0 else 0.0,
        "bus_load": (rec.bits / duration / max(1.0, bitrate) * 100.0) if duration > 0 else 0.0,
        "speed_n": len(speed),
        "speed_min": min(speed) if speed else None,
        "speed_max": max(speed) if speed else None,
        "speed_avg": (sum(speed) / len(speed)) if speed else None,
        "speed_p95": _p95(speed),
        "rpm_n": len(rpm),
        "rpm_min": min(rpm) if rpm else None,
        "rpm_max": max(rpm) if rpm else None,
        "rpm_avg": (sum(rpm) / len(rpm)) if rpm else None,
        "gear_time": gear_time,
        "gear_known_time": known_gear_time,
        "gear_unknown_time": max(0.0, duration - known_gear_time),
        "gear_switches": max(0, len(rec.gear_points) - 1),
        "service_brake_time": _span_time(rec.service_spans),
        "parking_brake_time": _span_time(rec.parking_spans),
        "service_brake_count": len(rec.service_spans),
        "parking_brake_count": len(rec.parking_spans),
        "reverse_count": len(reverse),
        "reverse_time": sum(e.duration for e in reverse),
        "overspeed_count": len(overspeed),
        "overspeed_time": sum(e.duration for e in overspeed),
        "overspeed_peak": max((e.peak or 0) for e in overspeed) if overspeed else None,
        "harsh_brake_count": len(harsh),
        "harsh_brake_peak": max((e.peak or 0) for e in harsh) if harsh else None,
        "idle_count": len(idle),
        "idle_time": sum(e.duration for e in idle),
        "pgn_top": sorted(rec.pgn_counts.items(), key=lambda kv: kv[1], reverse=True)[:10],
    }
    stats["events"] = [e.as_dict() for e in events]
    return stats


# --------------------------------------------------------------------------- 重采样 / 导出
def resample(rec: Recording, hz: float = 1.0) -> list[tuple[float, Optional[float], Optional[float], Optional[str], Optional[int], Optional[int]]]:
    """按固定频率重采样，方便导入 Excel / 数据库 / 后端。"""
    hz = max(0.1, float(hz))
    if rec.duration <= 0:
        return []
    n = int(rec.duration * hz) + 1
    gear_ts = [p[0] for p in rec.gear_points]
    rows = []
    for i in range(n):
        t = i / hz
        speed = value_at(rec.speed_t, rec.speed_v, t)
        rpm = value_at(rec.rpm_t, rec.rpm_v, t)
        gear = None
        if gear_ts:
            k = bisect.bisect_right(gear_ts, t) - 1
            gear = rec.gear_points[max(0, k)][1] if rec.gear_points else None
        sb = 1 if any(a <= t <= b for a, b in rec.service_spans) else 0
        pb = 1 if any(a <= t <= b for a, b in rec.parking_spans) else 0
        rows.append((round(t, 3), speed, rpm, gear, sb, pb))
    return rows


def resample_generic(rec: Recording, hz: float = 1.0) -> dict[str, list]:
    """按固定频率重采样任意协议信号（取最近的前一个值）。"""
    if rec.duration <= 0:
        return {}
    n = int(rec.duration * hz) + 1
    out: dict[str, list] = {}
    for key, ts in rec.signals_t.items():
        vs = rec.signals_v.get(key, [])
        if not ts or not vs:
            continue
        series = []
        for i in range(n):
            t = i / hz
            k = bisect.bisect_right(ts, t) - 1
            series.append(vs[max(0, k)] if k >= 0 else None)
        out[key] = series
    return out


def export_signals_csv(rec: Recording, path: str | Path, hz: float = 1.0) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    generic = resample_generic(rec, hz)
    extra = [k for k in generic if k not in (
        "speed_kmh", "rpm", "gear", "service_brake", "parking_brake")]
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["t_seconds", "time", "speed_kmh", "rpm", "gear",
                         "service_brake", "parking_brake"] + extra)
        for i, (t, speed, rpm, gear, sb, pb) in enumerate(resample(rec, hz)):
            writer.writerow([
                f"{t:.3f}", format_clock(t),
                "" if speed is None else f"{speed:.2f}",
                "" if rpm is None else f"{rpm:.1f}",
                gear or "", sb, pb,
            ] + ["" if generic[k][i] is None else generic[k][i] for k in extra])
    return path


def export_events_json(rec: Recording, stats: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": str(rec.path),
        "duration_s": stats["duration"],
        "frames": stats["frames"],
        "events": stats["events"],
        "stats": {k: v for k, v in stats.items() if k != "events"},
        "pgn_counts": {str(k): v for k, v in sorted(rec.pgn_counts.items())},
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def export_bundle(rec: Recording, stats: dict, out_dir: str | Path, hz: float = 1.0) -> list[Path]:
    """一次性导出：信号 CSV + 事件 JSON。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    return [
        export_signals_csv(rec, out / "signals_1hz.csv", hz),
        export_events_json(rec, stats, out / "events.json"),
    ]


# --------------------------------------------------------------------------- 展示用
def gear_distribution(stats: dict) -> list[tuple[str, float]]:
    """按 J1939 标准挡位顺序输出 (挡位, 秒)。"""
    order = {g: i for i, g in enumerate(GEAR_ORDER)}
    items = list(stats.get("gear_time", {}).items())
    items.sort(key=lambda kv: order.get(kv[0], 99))
    return items


def top_pgns(rec: Recording, limit: int = 8, short: bool = False) -> list[tuple[str, int]]:
    items = sorted(rec.pgn_counts.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    out = []
    for pgn, count in items:
        name = pgn_name(pgn)
        if name and short:
            name = name.split(" ")[0]
        label = f"0x{pgn:04X} {name}".strip() if name else f"0x{pgn:04X}"
        out.append((label, count))
    return out


def kpi_summary(stats: dict) -> list[tuple[str, str, str]]:
    """(标题, 主值, 单位) —— 供界面卡片与报告复用。"""
    def _num(value, digits=0, dash="--"):
        return dash if value is None else f"{value:.{digits}f}"

    return [
        ("时长", format_clock(stats["duration"]), ""),
        ("总帧数", f"{stats['frames']:,}", "帧"),
        ("最高车速", _num(stats["speed_max"]), "km/h"),
        ("平均车速", _num(stats["speed_avg"], 1), "km/h"),
        ("最高转速", _num(stats["rpm_max"]), "rpm"),
        ("倒挡次数", f"{stats['reverse_count']}", "次"),
        ("超速事件", f"{stats['overspeed_count']}", "次"),
        ("急刹事件", f"{stats['harsh_brake_count']}", "次"),
    ]
