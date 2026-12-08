"""录制文件读取：CSV / JSONL / BLF → Recording。

兼容 v1.x 生成的旧文件（gear 列是「1 挡」这类中文写法，也没有 gear_text 列），
也兼容 v2 的新格式。读取时一边解析一边汇总，几百 MB 的文件也不会把内存吃爆：
报文明细只保留前 ``max_frames`` 条给“报文浏览”用，曲线用的信号序列则完整保留。
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from .j1939 import DecodeParams, decode_frame, normalize_gear, pgn_from_id
from .protocols import RawFrame, create as create_protocol

try:
    import can
except ImportError:  # pragma: no cover
    can = None  # type: ignore


@dataclass
class Frame:
    """一条报文（供明细浏览）。"""

    t: float
    cid: int
    pgn: Optional[int]
    ext: bool
    dlc: int
    data: bytes
    speed: Optional[float] = None
    rpm: Optional[float] = None
    gear: Optional[str] = None
    sb: Optional[int] = None
    pb: Optional[int] = None
    raw_time: str = ""
    signals: dict = field(default_factory=dict)


@dataclass
class Recording:
    """一次录制（或一个日志目录）解析后的结果。"""

    path: Path
    summary: dict = field(default_factory=dict)
    params: DecodeParams = DecodeParams()
    frames: list[Frame] = field(default_factory=list)
    frame_total: int = 0
    truncated: bool = False
    duration: float = 0.0
    speed_t: list[float] = field(default_factory=list)
    speed_v: list[float] = field(default_factory=list)
    rpm_t: list[float] = field(default_factory=list)
    rpm_v: list[float] = field(default_factory=list)
    gear_points: list[tuple[float, str]] = field(default_factory=list)
    service_spans: list[tuple[float, float]] = field(default_factory=list)
    parking_spans: list[tuple[float, float]] = field(default_factory=list)
    pgn_counts: dict[int, int] = field(default_factory=dict)
    ids: set[int] = field(default_factory=set)
    ext_count: int = 0
    bits: float = 0.0
    source_format: str = "csv"
    parts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 通用信号（协议无关）：key -> 时间/值序列
    protocol: str = "j1939"
    signal_specs: list[dict] = field(default_factory=list)
    signals_t: dict[str, list[float]] = field(default_factory=dict)
    signals_v: dict[str, list] = field(default_factory=dict)
    signals_latest: dict[str, object] = field(default_factory=dict)

    # ---- 便捷属性 ----
    @property
    def name(self) -> str:
        return self.path.name

    @property
    def has_signals(self) -> bool:
        return bool(self.speed_v or self.rpm_v or self.gear_points or self.signals_v)

    @property
    def start_time(self) -> str:
        return str(self.summary.get("started_at") or "")

    def meta_lines(self) -> list[str]:
        items = []
        if self.start_time:
            items.append(f"开始 {self.start_time}")
        if self.summary.get("interface"):
            items.append(f"接口 {self.summary.get('interface')}")
        if self.summary.get("bitrate"):
            items.append(f"{self.summary.get('bitrate')} bps")
        return items


# --------------------------------------------------------------------------- 工具
def _to_float(value) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _to_bool(value, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes"):
        return True
    if text in ("0", "false", "no"):
        return False
    return default


def _parse_ts(text: str) -> Optional[float]:
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text.strip(), fmt).timestamp()
        except (ValueError, AttributeError):
            continue
    return None


def _csv_files(folder: Path) -> list[Path]:
    files = sorted(folder.glob("messages*.csv"))
    return [p for p in files if p.is_file()]


def _jsonl_files(folder: Path) -> list[Path]:
    return [p for p in sorted(folder.glob("messages*.jsonl")) if p.is_file()]


def _blf_files(folder: Path) -> list[Path]:
    return [p for p in sorted(folder.glob("messages*.blf")) if p.is_file()]


def _is_batch(path: Path) -> bool:
    return ((path / "summary.json").is_file()
            or bool(_csv_files(path)) or bool(_jsonl_files(path)))


_BATCH_STAMP = re.compile(r"_(?P<d>\d{8})_(?P<t>\d{6})(?:_\d+)?$")


def batch_started_at(folder: str | Path) -> Optional[datetime]:
    """一次录制的开始时间。

    优先读 ``summary.json`` 的 ``started_at``（最准），其次解析目录名里的
    ``_YYYYmmdd_HHMMSS``，最后才退回文件修改时间——长录制的 mtime 是**结束**时间，
    拿它当开始时间会误导人。
    """
    path = Path(folder)
    started = str(_load_summary(path).get("started_at") or "").strip()
    if started:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(started, fmt)
            except ValueError:
                continue
    match = _BATCH_STAMP.search(path.name)
    if match:
        try:
            return datetime.strptime(match.group("d") + match.group("t"), "%Y%m%d%H%M%S")
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def find_log_dirs(base: str | Path, limit: int = 30) -> list[Path]:
    """找出最近的录制批次。

    兼容两种布局：
      data/<前缀>_<开始时间>/                 （v2.0）
      data/<日期>/<前缀>_<开始时间>/           （v2.1 起）
    """
    root = Path(base)
    if not root.is_dir():
        return []
    found: list[Path] = []
    try:
        for child in root.iterdir():
            if not child.is_dir():
                continue
            if _is_batch(child):
                found.append(child)
                continue
            try:
                for sub in child.iterdir():
                    if sub.is_dir() and _is_batch(sub):
                        found.append(sub)
            except OSError:
                continue
    except OSError:
        return []
    # 按“录制开始时间”倒序（长录制的 mtime 是结束时间，用它排会错位）
    def _key(p: Path) -> tuple:
        started = batch_started_at(p)
        base = started.timestamp() if started else 0.0
        # summary.json 的开始时间可能只精确到秒，甚至多个批次共用同一个值；
        # 此时用目录名里的 _YYYYmmdd_HHMMSS 做 tie-breaker，保证排序不依赖
        # iterdir() 的文件系统顺序（各平台不一致，CI 上曾因此翻序）。
        stamp = 0.0
        match = _BATCH_STAMP.search(p.name)
        if match:
            try:
                stamp = datetime.strptime(
                    match.group("d") + match.group("t"), "%Y%m%d%H%M%S").timestamp()
            except ValueError:
                pass
        return (base, stamp, p.name)

    found.sort(key=_key, reverse=True)
    return found[:limit]


def _load_summary(folder: Path) -> dict:
    path = folder / "summary.json"
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------------------- 解析主体
class _Builder:
    """把逐行解析结果累积成 Recording，避免多次遍历。"""

    def __init__(self, rec: Recording, max_frames: int):
        self.rec = rec
        self.max_frames = max_frames
        self._gear_now: Optional[str] = None
        self._gear_t0 = 0.0
        self._sb_now: Optional[int] = None
        self._sb_t0 = 0.0
        self._pb_now: Optional[int] = None
        self._pb_t0 = 0.0
        self._prev_t = 0.0

    def add(self, t: float, cid: int, pgn: Optional[int], ext: bool, data: bytes,
            speed: Optional[float], rpm: Optional[float], gear: Optional[str],
            sb: Optional[int], pb: Optional[int], raw_time: str = "",
            signals: Optional[dict] = None) -> None:
        rec = self.rec
        if t < 0:
            t = 0.0
        if t > rec.duration:
            rec.duration = t
        rec.frame_total += 1
        rec.bits += (67 if ext else 47) + 8 * len(data)
        rec.ids.add(cid)
        if ext:
            rec.ext_count += 1
        if pgn is not None:
            rec.pgn_counts[pgn] = rec.pgn_counts.get(pgn, 0) + 1
        if len(rec.frames) < self.max_frames:
            rec.frames.append(Frame(t, cid, pgn, ext, len(data), data,
                                    speed, rpm, gear, sb, pb, raw_time,
                                    dict(signals or {})))
        elif not rec.truncated:
            rec.truncated = True

        if speed is not None:
            rec.speed_t.append(t)
            rec.speed_v.append(speed)
        if rpm is not None:
            rec.rpm_t.append(t)
            rec.rpm_v.append(rpm)
        if gear is not None:
            if gear != self._gear_now:
                self._gear_now = gear
                self._gear_t0 = t
                rec.gear_points.append((t, gear))
        self._step_span("sb", sb, t)
        self._step_span("pb", pb, t)
        if signals:
            for key, value in signals.items():
                if value is None:
                    continue
                rec.signals_latest[key] = value
                rec.signals_t.setdefault(key, []).append(t)
                rec.signals_v.setdefault(key, []).append(value)
        self._prev_t = t

    def _step_span(self, which: str, value: Optional[int], t: float) -> None:
        rec = self.rec
        now_attr = f"_{which}_now"
        t0_attr = f"_{which}_t0"
        current = getattr(self, now_attr)
        if value is None:
            return
        if current is None:
            setattr(self, now_attr, value)
            setattr(self, t0_attr, t)
            return
        if value != current:
            if current == 1:
                spans = rec.service_spans if which == "sb" else rec.parking_spans
                spans.append((getattr(self, t0_attr), t))
            setattr(self, now_attr, value)
            setattr(self, t0_attr, t)

    def finish(self) -> None:
        end = max(self.rec.duration, self._prev_t)
        if self._sb_now == 1:
            self.rec.service_spans.append((self._sb_t0, end))
        if self._pb_now == 1:
            self.rec.parking_spans.append((self._pb_t0, end))


def _row_signals(row, sig_idx, plugin, t: float, cid: int, ext: bool, data: bytes) -> dict:
    """从行的 signals 列读取通用信号；老文件则按当前协议插件重新解码。"""
    raw = None
    if sig_idx is not None:
        if isinstance(row, dict):
            raw = row.get(sig_idx)
        elif isinstance(sig_idx, int) and sig_idx < len(row):
            raw = row[sig_idx]
    if raw:
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    if plugin is not None and plugin.name != "j1939" and data:
        try:
            return plugin.decode(RawFrame(t, cid, ext, data))
        except Exception:
            pass
    return {}


def _iter_csv(path: Path, params: DecodeParams, plugin=None) -> Iterable[tuple]:
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            return
        idx = {name.strip(): i for i, name in enumerate(header)}
        has_speed = "speed_kmh" in idx
        has_rpm = "rpm" in idx
        has_gear = "gear" in idx
        t_idx = idx.get("monotonic")
        ts_idx = idx.get("timestamp")
        id_idx = idx.get("can_id_dec")
        hex_idx = idx.get("can_id_hex")
        pgn_idx = idx.get("pgn")
        ext_idx = idx.get("is_extended")
        dlc_idx = idx.get("dlc")
        data_idx = idx.get("data_hex")
        sb_idx = idx.get("service_brake")
        pb_idx = idx.get("parking_brake")
        sig_idx = idx.get("signals")
        base_ts = None

        for row in reader:
            if not row:
                continue
            try:
                if t_idx is not None and t_idx < len(row) and row[t_idx] != "":
                    t = float(row[t_idx])
                elif ts_idx is not None and ts_idx < len(row):
                    stamp = _parse_ts(row[ts_idx])
                    if stamp is None:
                        continue
                    base_ts = base_ts if base_ts is not None else stamp
                    t = stamp - base_ts
                else:
                    continue
                cid = _to_int(row[id_idx]) if id_idx is not None and id_idx < len(row) else None
                if cid is None and hex_idx is not None and hex_idx < len(row):
                    cid = int(row[hex_idx] or "0", 16)
                if cid is None:
                    continue
                pgn = _to_int(row[pgn_idx]) if pgn_idx is not None and pgn_idx < len(row) else None
                ext = _to_bool(row[ext_idx]) if ext_idx is not None and ext_idx < len(row) else True
                dlc = _to_int(row[dlc_idx]) if dlc_idx is not None and dlc_idx < len(row) else None
                data_hex = row[data_idx] if data_idx is not None and data_idx < len(row) else ""
                data = bytes.fromhex(data_hex) if data_hex else b""
                if dlc is None:
                    dlc = len(data)
                speed = _to_float(row[idx["speed_kmh"]]) if has_speed and idx["speed_kmh"] < len(row) else None
                rpm = _to_float(row[idx["rpm"]]) if has_rpm and idx["rpm"] < len(row) else None
                gear = normalize_gear(row[idx["gear"]]) if has_gear and idx["gear"] < len(row) else None
                sb = _to_int(row[sb_idx]) if sb_idx is not None and sb_idx < len(row) else None
                pb = _to_int(row[pb_idx]) if pb_idx is not None and pb_idx < len(row) else None
                raw_time = row[ts_idx] if ts_idx is not None and ts_idx < len(row) else ""
                if pgn is None:
                    pgn = pgn_from_id(cid, ext)
                if (not has_speed and not has_rpm and not has_gear) or data:
                    sig = decode_frame(cid, data, ext, params)
                    if speed is None:
                        speed = sig["speed_kmh"]
                    if rpm is None:
                        rpm = sig["rpm"]
                    if gear is None:
                        gear = sig["gear"]
                    if sb is None:
                        sb = sig["service_brake"]
                    if pb is None:
                        pb = sig["parking_brake"]
            except (ValueError, IndexError):
                continue
            signals = _row_signals(row, sig_idx, plugin, t, cid, ext, data)
            yield (t, cid, pgn, ext, data, speed, rpm, gear, sb, pb, raw_time, signals)


def _iter_jsonl(path: Path, params: DecodeParams, plugin=None) -> Iterable[tuple]:
    base_ts: Optional[float] = None
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            try:
                t = row.get("monotonic")
                t = float(t) if t not in (None, "") else None
                if t is None:
                    stamp = _parse_ts(str(row.get("timestamp", "")))
                    if stamp is None:
                        continue
                    if base_ts is None:
                        base_ts = stamp
                    t = stamp - base_ts
                cid = row.get("can_id_dec")
                if cid in (None, ""):
                    cid = int(str(row.get("can_id_hex", "0")), 16)
                cid = int(cid)
                ext = _to_bool(row.get("is_extended"), True)
                data_hex = row.get("data_hex") or ""
                data = bytes.fromhex(data_hex) if data_hex else b""
                pgn = _to_int(row.get("pgn"))
                speed = _to_float(row.get("speed_kmh"))
                rpm = _to_float(row.get("rpm"))
                gear = normalize_gear(row.get("gear"))
                sb = _to_int(row.get("service_brake"))
                pb = _to_int(row.get("parking_brake"))
                if pgn is None:
                    pgn = pgn_from_id(cid, ext)
                if data and (speed is None or rpm is None or gear is None):
                    sig = decode_frame(cid, data, ext, params)
                    speed = sig["speed_kmh"] if speed is None else speed
                    rpm = sig["rpm"] if rpm is None else rpm
                    gear = sig["gear"] if gear is None else gear
                    sb = sig["service_brake"] if sb is None else sb
                    pb = sig["parking_brake"] if pb is None else pb
            except (ValueError, TypeError):
                continue
            signals = _row_signals(row, "signals", plugin, t, cid, ext, data)
            yield (t, cid, pgn, ext, data, speed, rpm, gear, sb, pb,
                   str(row.get("timestamp", "")), signals)


def _iter_blf(path: Path, params: DecodeParams, plugin=None) -> Iterable[tuple]:
    if can is None:
        raise RuntimeError("读取 BLF 需要 python-can，请先 pip install python-can")
    base = None
    with can.BLFReader(str(path)) as reader:
        for msg in reader:
            stamp = float(getattr(msg, "timestamp", 0.0) or 0.0)
            if base is None:
                base = stamp
            t = stamp - base
            cid = int(msg.arbitration_id)
            ext = bool(getattr(msg, "is_extended_id", True))
            data = bytes(getattr(msg, "data", b"") or b"")
            sig = decode_frame(cid, data, ext, params)
            generic = {}
            if plugin is not None and plugin.name != "j1939":
                try:
                    generic = plugin.decode(RawFrame(t, cid, ext, data))
                except Exception:
                    generic = {}
            yield (t, cid, pgn_from_id(cid, ext), ext, data, sig["speed_kmh"], sig["rpm"],
                   sig["gear"], sig["service_brake"], sig["parking_brake"], "", generic)


# --------------------------------------------------------------------------- 入口
def load_recording(
    target: str | Path,
    params: Optional[DecodeParams] = None,
    max_frames: int = 200_000,
    progress: Optional[Callable[[float, str], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    protocol: Optional[str] = None,
) -> Recording:
    """读取一个日志目录或单个文件。

    progress(0~1, 文本) 用于界面进度条；cancelled() 返回 True 时尽快退出。
    """
    path = Path(target).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"路径不存在：{path}")

    folder = path if path.is_dir() else path.parent
    summary = _load_summary(folder) if path.is_dir() else {}
    if not summary and path.is_file():
        summary = _load_summary(path.parent)

    if params is None:
        j = summary.get("j1939") or {}
        params = DecodeParams.from_config(j) if j else DecodeParams()
    protocol = str(protocol or summary.get("protocol") or "j1939")
    plugin_cfg = dict(summary.get("protocol_config") or {})
    plugin = create_protocol(protocol, plugin_cfg)
    rec = Recording(path=path, summary=summary, params=params)
    rec.protocol = plugin.name
    rec.signal_specs = [s.to_dict() for s in plugin.signal_specs()]

    if path.is_dir():
        csvs = _csv_files(path)
        jsonls = _jsonl_files(path)
        blfs = _blf_files(path)
        if csvs:
            files, fmt, iterator = csvs, "csv", _iter_csv
        elif jsonls:
            files, fmt, iterator = jsonls, "jsonl", _iter_jsonl
        elif blfs:
            files, fmt, iterator = blfs, "blf", _iter_blf
        else:
            raise FileNotFoundError("该目录下没有 messages.csv / messages.jsonl / messages.blf")
    else:
        suffix = path.suffix.lower()
        if suffix == ".csv":
            files, fmt, iterator = [path], "csv", _iter_csv
        elif suffix in (".jsonl", ".ndjson", ".json"):
            files, fmt, iterator = [path], "jsonl", _iter_jsonl
        elif suffix == ".blf":
            files, fmt, iterator = [path], "blf", _iter_blf
        else:
            raise ValueError(f"不支持的文件类型：{suffix}（支持 csv / jsonl / blf）")

    rec.source_format = fmt
    rec.parts = [f.name for f in files]
    total_bytes = 0
    for f in files:
        try:
            total_bytes += f.stat().st_size
        except OSError:
            pass
    total_bytes = max(1, total_bytes)

    builder = _Builder(rec, max_frames)
    seen_bytes = 0
    last_cancel_check = 0
    for file_index, file in enumerate(files):
        try:
            file_size = max(1, file.stat().st_size)
        except OSError:
            file_size = 1
        rows = 0
        for item in iterator(file, params, plugin):
            builder.add(*item)
            rows += 1
            last_cancel_check += 1
            if last_cancel_check >= 5000:
                last_cancel_check = 0
                if cancelled is not None and cancelled():
                    builder.finish()
                    rec.warnings.append("读取已取消，结果为部分数据")
                    return rec
            if progress is not None and rows % 2000 == 0:
                frac = min(0.99, (seen_bytes + file_size * min(1.0, rows * 120 / file_size)) / total_bytes)
                progress(frac, f"读取 {file.name} · {rec.frame_total:,} 帧")
        seen_bytes += file_size
        if progress is not None:
            progress(min(0.99, seen_bytes / total_bytes),
                     f"已读取 {file_index + 1}/{len(files)} 个文件 · {rec.frame_total:,} 帧")

    builder.finish()
    if progress is not None:
        progress(1.0, f"完成 · {rec.frame_total:,} 帧")

    if rec.frame_total == 0:
        rec.warnings.append("没有读到任何报文，请检查文件是否为空")
    if not rec.has_signals:
        rec.warnings.append(
            f"没有解析到 {plugin.name} 协议信号"
            + ("（可能这台车不发对应 PGN，或解析字节需要调整）" if plugin.name == "j1939" else "")
        )
    return rec
