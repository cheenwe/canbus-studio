"""J1939 报文解析。

只做“读”的事情：从 29 位扩展帧 ID 提取 PGN，再从数据字节解出
车速 / 转速 / 挡位 / 行车制动 / 驻车制动。

所有字节偏移与有效电平都可配置，兼容不同厂家差异；原始 8 字节始终
完整保留在录制文件里，事后可按任意口径重新解析。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping, Optional

# --------------------------------------------------------------------------- PGN
J1939_SPEED_PGN = 65265   # 0xFEF1  CCVS1 车辆速度 + 制动开关
J1939_RPM_PGN = 61444     # 0xF004  EEC1  发动机转速
J1939_GEAR_PGN = 61445    # 0xF005  ETC2  当前挡位

PGN_NAMES = {
    61442: "EEC3 油门/负载",
    61443: "EEC2 油门踏板",
    61444: "EEC1 发动机转速",
    61445: "ETC2 挡位",
    65165: "EEC4 发动机配置",
    65262: "ET1 冷却液温度",
    65263: "EFL/P1 机油压力",
    65265: "CCVS1 车速/制动",
    65266: "LFE 燃油经济性",
    65269: "AMB 环境条件",
    65276: "DD 仪表显示",
}

# --------------------------------------------------------------------------- 挡位
# 扩展编码（多数整车厂 ETC2 实际使用）
GEAR_CODES_EXT = {
    0x7C: "R",
    0x7D: "N",
    0x7E: "1",
    0x7F: "2",
    0x80: "3",
    0x81: "4",
    0x82: "5",
    0x83: "6",
    0x84: "7",
    0x85: "8",
    0xFB: "P",
    0xFF: "-",
}
# 标准小值编码（SAE J1939-71：0=空挡，1~15=前进挡，16=倒挡，17=驻车）
GEAR_CODES_STD = {0: "N", 16: "R", 17: "P"}
for _i in range(1, 16):
    GEAR_CODES_STD[_i] = str(_i)

GEAR_TEXT = {
    "P": "P（驻车）",
    "R": "R（倒车）",
    "N": "N（空挡）",
    "-": "不可用",
}
GEAR_ORDER = ["P", "R", "N", "1", "2", "3", "4", "5", "6", "7", "8", "-"]

# 挡位在图表上的颜色（倒挡红、空挡灰、前进挡蓝）
GEAR_COLORS = {
    "P": "#7C3AED",
    "R": "#DC2626",
    "N": "#94A3B8",
    "1": "#2563EB",
    "2": "#0EA5E9",
    "3": "#0D9488",
    "4": "#16A34A",
    "5": "#CA8A04",
    "6": "#EA580C",
    "7": "#DB2777",
    "8": "#9333EA",
    "-": "#CBD5E1",
}

GEAR_SHORT_SET = set(GEAR_ORDER)


def gear_text(short: Optional[str]) -> str:
    """短码 -> 中文说明。"""
    if not short:
        return "--"
    if short in GEAR_TEXT:
        return GEAR_TEXT[short]
    if short.isdigit():
        return f"{short} 挡"
    if short.startswith("?"):
        return f"未知(0x{short[1:]})"
    return f"未知({short})"


def gear_color(short: Optional[str]) -> str:
    return GEAR_COLORS.get(short or "", "#94A3B8")


def normalize_gear(value: Any) -> Optional[str]:
    """把各种历史写法统一成短码：'R（倒车）' / 'R' / '1 挡' -> 'R' / '1'。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("None", "nan", "--", "不可用"):
        return None
    if text in GEAR_SHORT_SET:
        return text
    head = text[0].upper()
    if head in GEAR_SHORT_SET:
        return head
    if text.startswith("未知"):
        return None
    return None


# --------------------------------------------------------------------------- 解码参数
@dataclass(frozen=True)
class DecodeParams:
    """各信号的字节/位偏移。字节下标从 0 开始。"""

    speed_byte: int = 1
    rpm_byte: int = 3
    gear_byte: int = 3
    service_brake_byte: int = 5
    service_brake_bit: int = 0
    parking_brake_byte: int = 5
    parking_brake_bit: int = 1
    brake_active_level: int = 1

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "DecodeParams":
        def _int(key: str, default: int) -> int:
            try:
                return int(float(cfg.get(key, default)))
            except (TypeError, ValueError):
                return default

        return cls(
            speed_byte=_int("speed_byte", 1),
            rpm_byte=_int("rpm_byte", 3),
            gear_byte=_int("gear_byte", 3),
            service_brake_byte=_int("service_brake_byte", 5),
            service_brake_bit=_int("service_brake_bit", 0),
            parking_brake_byte=_int("parking_brake_byte", 5),
            parking_brake_bit=_int("parking_brake_bit", 1),
            brake_active_level=_int("brake_active_level", 1),
        )

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_PARAMS = DecodeParams()


# --------------------------------------------------------------------------- 基础工具
def pgn_from_id(can_id: int, is_extended: bool = True) -> Optional[int]:
    """从 29 位扩展帧 ID 提取 PGN；标准帧返回 None。

    PDU1（PF < 0xF0）时 PS 是目标地址，不属于 PGN；PDU2 时 PS 是组扩展，
    属于 PGN。
    """
    if not is_extended:
        return None
    dp = (can_id >> 24) & 0x1
    pf = (can_id >> 16) & 0xFF
    ps = (can_id >> 8) & 0xFF
    if pf >= 0xF0:
        return (dp << 16) | (pf << 8) | ps
    return (dp << 16) | (pf << 8)


def pgn_name(pgn: Optional[int]) -> str:
    if pgn is None:
        return "标准帧"
    return PGN_NAMES.get(pgn, "")


def u16_le(data: bytes, start: int) -> Optional[int]:
    """小端 16 位无符号数；越界返回 None。"""
    if start < 0 or start + 1 >= len(data):
        return None
    return data[start] | (data[start + 1] << 8)


def get_bit(data: bytes, byte_idx: int, bit_idx: int) -> Optional[int]:
    """取某字节的某一位（0/1）；越界返回 None。"""
    if byte_idx is None or bit_idx is None:
        return None
    if byte_idx < 0 or byte_idx >= len(data) or not (0 <= bit_idx <= 7):
        return None
    return (data[byte_idx] >> bit_idx) & 0x1


def decode_gear(raw: int) -> str:
    """SPN523 挡位字节 -> 短码；兼容扩展编码与标准小值编码。"""
    if raw in GEAR_CODES_EXT:
        return GEAR_CODES_EXT[raw]
    if raw in GEAR_CODES_STD:
        return GEAR_CODES_STD[raw]
    return f"?{raw:02X}"


def decode_frame(
    can_id: int,
    data: bytes,
    is_extended: bool = True,
    params: DecodeParams = DEFAULT_PARAMS,
) -> dict:
    """解一帧，返回信号字典（不可用时为 None）。

    车速 SPN84   PGN65265 data[speed_byte:speed_byte+2] 小端，1/256 km/h/bit
    转速 SPN190  PGN61444 data[rpm_byte:rpm_byte+2] 小端，0.125 rpm/bit
    挡位 SPN523  PGN61445 data[gear_byte]
    制动开关     PGN65265 data[byte] 的第 bit 位，按有效电平判定
    """
    out = {
        "speed_kmh": None,
        "rpm": None,
        "gear": None,
        "gear_text": "",
        "gear_raw": None,
        "service_brake": None,
        "parking_brake": None,
    }
    pgn = pgn_from_id(can_id, is_extended)
    if pgn is None:
        return out

    if pgn == J1939_SPEED_PGN:
        raw = u16_le(data, params.speed_byte)
        if raw is not None and raw != 0xFFFF:      # 0xFFFF = 不可用
            out["speed_kmh"] = round(raw / 256.0, 3)
        sb = get_bit(data, params.service_brake_byte, params.service_brake_bit)
        pb = get_bit(data, params.parking_brake_byte, params.parking_brake_bit)
        level = 1 if params.brake_active_level else 0
        out["service_brake"] = None if sb is None else int(sb == level)
        out["parking_brake"] = None if pb is None else int(pb == level)
    elif pgn == J1939_RPM_PGN:
        raw = u16_le(data, params.rpm_byte)
        if raw is not None and raw != 0xFFFF:
            out["rpm"] = round(raw * 0.125, 3)
    elif pgn == J1939_GEAR_PGN:
        if 0 <= params.gear_byte < len(data):
            raw = data[params.gear_byte]
            out["gear_raw"] = raw
            out["gear"] = decode_gear(raw)
            out["gear_text"] = gear_text(out["gear"])
    return out


def decode_detail(can_id: int, data: bytes, is_extended: bool,
                  params: DecodeParams = DEFAULT_PARAMS) -> list[tuple[str, str]]:
    """生成“报文详情”展示用的键值对列表。"""
    pgn = pgn_from_id(can_id, is_extended)
    sig = decode_frame(can_id, data, is_extended, params)
    rows: list[tuple[str, str]] = [
        ("CAN ID", f"0x{can_id:08X}" if is_extended else f"0x{can_id:03X}"),
        ("帧类型", "扩展帧 (29 位)" if is_extended else "标准帧 (11 位)"),
        ("PGN", f"{pgn} / 0x{pgn:04X}" if pgn is not None else "—"),
        ("PGN 说明", pgn_name(pgn) or "—"),
        ("DLC", str(len(data))),
        ("数据", " ".join(f"{b:02X}" for b in data)),
    ]
    if sig["speed_kmh"] is not None:
        rows.append(("车速 SPN84", f"{sig['speed_kmh']:.2f} km/h"))
    if sig["rpm"] is not None:
        rows.append(("转速 SPN190", f"{sig['rpm']:.0f} rpm"))
    if sig["gear"] is not None:
        rows.append(("挡位 SPN523", f"{sig['gear_text']} (原始 0x{sig['gear_raw']:02X})"))
    for key, label in (("service_brake", "行车制动"), ("parking_brake", "驻车制动")):
        if sig[key] is not None:
            rows.append((label, "踩下/拉起" if sig[key] else "松开"))
    return rows


def bit_rows(data: bytes) -> list[tuple[int, str, str]]:
    """每字节的十六进制与二进制，供详情面板显示。"""
    return [(i, f"0x{b:02X}", f"{b:08b}") for i, b in enumerate(data)]
