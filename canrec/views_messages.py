"""报文浏览页：过滤、分页、单帧详情（含逐字节与解码结果）。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Optional

from .analysis import format_clock
from .j1939 import bit_rows, gear_text, pgn_from_id, pgn_name
from .loader import Frame, Recording
from .theme import PALETTE
from .widgets import Card, DataTable

PAGE_SIZE = 1000
FILTERS = ["全部", "有 J1939 信号", "仅扩展帧", "仅倒挡", "仅制动"]
COLUMNS = [
    ("time", "时间(s)", 82), ("id", "CAN ID", 86), ("pgn", "PGN", 56),
    ("dlc", "DLC", 40), ("data", "数据 (HEX)", 168), ("speed", "车速", 56),
    ("rpm", "转速", 60), ("gear", "挡位", 50), ("sb", "脚刹", 42), ("pb", "手刹", 42),
]


class MessagesView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE["bg"])
        self.app = app
        self.recording: Optional[Recording] = None
        self._filtered: list[int] = []
        self._page = 0
        self._build()

    # ------------------------------------------------------------------ 构建
    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        self._build_filter().grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        body = tk.Frame(self, bg=PALETTE["bg"])
        body.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        table_card = Card(body, title="报文明细")
        table_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.table = DataTable(table_card.body, COLUMNS, height=16, tagger=self._row_tags)
        self.table.pack(fill="both", expand=True)
        self.table.bind_select(self._show_detail)

        pager = tk.Frame(table_card.body, bg=PALETTE["card"])
        pager.pack(fill="x", pady=(8, 0))
        self.btn_prev = ttk.Button(pager, text="上一页", command=lambda: self._go(-1))
        self.btn_prev.pack(side="left")
        self.btn_next = ttk.Button(pager, text="下一页", command=lambda: self._go(1))
        self.btn_next.pack(side="left", padx=6)
        self.lbl_page = tk.Label(pager, text="未加载数据", font=self.app.theme.f["small"],
                                 bg=PALETTE["card"], fg=PALETTE["muted"])
        self.lbl_page.pack(side="left", padx=10)
        self.lbl_hint = tk.Label(pager, text="", font=self.app.theme.f["small"],
                                 bg=PALETTE["card"], fg=PALETTE["warn"])
        self.lbl_hint.pack(side="right")

        detail_card = Card(body, title="单帧详情", pad=(
            12, 10))
        detail_card.grid(row=0, column=1, sticky="nsew")
        detail_card.configure(width=340)
        self.detail = tk.Text(detail_card.body, width=40, wrap="none", bd=0,
                              font=self.app.theme.f["mono_small"], bg=PALETTE["card_alt"],
                              fg=PALETTE["ink"], padx=10, pady=8, highlightthickness=0)
        detail_scroll = ttk.Scrollbar(detail_card.body, orient="vertical",
                                      command=self.detail.yview)
        self.detail.configure(yscrollcommand=detail_scroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")
        self.detail.tag_configure("head", font=self.app.theme.f["small_bold"],
                                  foreground=PALETTE["muted"])
        self.detail.tag_configure("val", font=self.app.theme.f["mono_small"],
                                  foreground=PALETTE["ink"])
        self.detail.tag_configure("key", font=self.app.theme.f["small_bold"],
                                  foreground=PALETTE["accent"])
        self._set_detail_placeholder()

    def _build_filter(self) -> Card:
        card = Card(self)
        body = card.body
        body.columnconfigure(3, weight=1)
        tk.Label(body, text="搜索", font=self.app.theme.f["small"], bg=PALETTE["card"],
                 fg=PALETTE["muted"]).grid(row=0, column=0, padx=(0, 6))
        self.var_query = tk.StringVar()
        entry = ttk.Entry(body, textvariable=self.var_query, width=34)
        entry.grid(row=0, column=1, sticky="w")
        entry.bind("<Return>", lambda e: self.apply_filter())
        tk.Label(body, text="CAN ID 前缀 / PGN / 数据 HEX，留空显示全部",
                 font=self.app.theme.f["small"], bg=PALETTE["card"],
                 fg=PALETTE["faint"]).grid(row=0, column=2, padx=(8, 18), sticky="w")

        self.var_filter = tk.StringVar(value=FILTERS[0])
        ttk.Combobox(body, textvariable=self.var_filter, values=FILTERS, state="readonly",
                     width=14).grid(row=0, column=3, sticky="w")
        ttk.Button(body, text="查询", style="Accent.TButton",
                   command=self.apply_filter).grid(row=0, column=4, padx=8)
        ttk.Button(body, text="清除", command=self.clear_filter).grid(row=0, column=5)
        return card

    # ------------------------------------------------------------------ 数据
    def set_recording(self, rec: Recording) -> None:
        self.recording = rec
        self.var_query.set("")
        self.var_filter.set(FILTERS[0])
        self.apply_filter()
        if rec.truncated:
            self.lbl_hint.config(text=f"明细仅保留前 {len(rec.frames):,} 帧，统计仍为全量")
        else:
            self.lbl_hint.config(text="")

    def _matches(self, fr: Frame, query: str, mode: str) -> bool:
        if mode == "有 J1939 信号" and not any(
                v is not None for v in (fr.speed, fr.rpm, fr.gear, fr.sb, fr.pb)):
            return False
        if mode == "仅扩展帧" and not fr.ext:
            return False
        if mode == "仅倒挡" and fr.gear != "R":
            return False
        if mode == "仅制动" and not (fr.sb == 1 or fr.pb == 1):
            return False
        if not query:
            return True
        if query in fr.data.hex().upper():
            return True
        cid_hex = f"{fr.cid:08X}" if fr.ext else f"{fr.cid:03X}"
        if cid_hex.startswith(query) or query in cid_hex:
            return True
        if fr.pgn is not None:
            if query == str(fr.pgn) or query == f"0X{fr.pgn:04X}" or query == f"{fr.pgn:04X}":
                return True
        return False

    def apply_filter(self) -> None:
        if not self.recording:
            return
        query = self.var_query.get().strip().upper().replace("0X", "").replace(" ", "")
        mode = self.var_filter.get()
        frames = self.recording.frames
        self._filtered = [i for i, fr in enumerate(frames) if self._matches(fr, query, mode)]
        self._page = 0
        self._render_page()

    def clear_filter(self) -> None:
        self.var_query.set("")
        self.var_filter.set(FILTERS[0])
        self.apply_filter()

    def _go(self, delta: int) -> None:
        pages = max(1, (len(self._filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(0, self._page + delta), pages - 1)
        if page != self._page:
            self._page = page
            self._render_page()

    def _render_page(self) -> None:
        if not self.recording:
            return
        frames = self.recording.frames
        start = self._page * PAGE_SIZE
        chunk = self._filtered[start:start + PAGE_SIZE]
        rows = []
        for i in chunk:
            fr = frames[i]
            rows.append((
                f"{fr.t:8.3f}",
                f"{fr.cid:08X}" if fr.ext else f"{fr.cid:03X}",
                f"{fr.pgn:04X}" if fr.pgn is not None else "",
                fr.dlc,
                fr.data.hex().upper(),
                "" if fr.speed is None else f"{fr.speed:.1f}",
                "" if fr.rpm is None else f"{fr.rpm:.0f}",
                fr.gear or "",
                "" if fr.sb is None else str(fr.sb),
                "" if fr.pb is None else str(fr.pb),
            ))
        self.table.set_rows(rows)
        pages = max(1, (len(self._filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.lbl_page.config(
            text=f"第 {self._page + 1}/{pages} 页 · 命中 {len(self._filtered):,} 帧 · "
                 f"全量 {self.recording.frame_total:,} 帧")
        self.btn_prev.config(state="normal" if self._page > 0 else "disabled")
        self.btn_next.config(state="normal" if self._page < pages - 1 else "disabled")
        if rows:
            self.table.tree.selection_set(self.table.tree.get_children()[0])

    def _row_tags(self, row: tuple, index: int) -> list[str]:
        tags = ["odd"] if index % 2 else []
        if row[7] == "R":
            tags.append("reverse")
        elif row[8] == "1":
            tags.append("braking")
        return tags

    # ------------------------------------------------------------------ 详情
    def _set_detail_placeholder(self) -> None:
        self.detail.config(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", "选择上方任意一帧，这里显示\nCAN ID、PGN、逐字节与解码结果。\n", "head")
        self.detail.config(state="disabled")

    def _show_detail(self, values: tuple) -> None:
        if not self.recording:
            return
        idx = self.table.tree.index(self.table.tree.selection()[0]) if self.table.tree.selection() else -1
        if idx < 0:
            return
        pos = self._page * PAGE_SIZE + idx
        if pos >= len(self._filtered):
            return
        fr = self.recording.frames[self._filtered[pos]]
        self.detail.config(state="normal")
        self.detail.delete("1.0", "end")
        pgn = fr.pgn if fr.pgn is not None else pgn_from_id(fr.cid, fr.ext)
        rows = [
            ("时间", f"{format_clock(fr.t)}  ({fr.t:.3f}s)"),
            ("CAN ID", f"0x{fr.cid:08X}" if fr.ext else f"0x{fr.cid:03X}"),
            ("帧类型", "扩展帧 (29 位)" if fr.ext else "标准帧 (11 位)"),
            ("PGN", f"{pgn} / 0x{pgn:04X}" if pgn is not None else "—"),
            ("PGN 说明", pgn_name(pgn) or "—"),
            ("DLC", str(fr.dlc)),
            ("数据", " ".join(f"{b:02X}" for b in fr.data)),
        ]
        if fr.speed is not None:
            rows.append(("车速 SPN84", f"{fr.speed:.2f} km/h"))
        if fr.rpm is not None:
            rows.append(("转速 SPN190", f"{fr.rpm:.1f} rpm"))
        if fr.gear is not None:
            rows.append(("挡位 SPN523", gear_text(fr.gear)))
        if fr.sb is not None:
            rows.append(("行车制动", "踩下" if fr.sb else "松开"))
        if fr.pb is not None:
            rows.append(("驻车制动", "拉起" if fr.pb else "松开"))

        for key, value in rows:
            self.detail.insert("end", f"{key}\n", "head")
            self.detail.insert("end", f"{value}\n", "val")
        self.detail.insert("end", "\n逐字节\n", "key")
        for i, hex_value, binary in bit_rows(fr.data):
            self.detail.insert("end", f"[{i}]  {hex_value}  {binary}\n", "val")
        self.detail.config(state="disabled")

    def on_show(self) -> None:
        return None
