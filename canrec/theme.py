"""界面配色、字体与 ttk 样式。

统一在 clam 主题上重绘，保证 Windows / macOS / Linux 三端观感一致，
也避免 Windows 原生主题不支持按钮底色的问题。
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

PALETTE = {
    "bg": "#F1F5F9",          # 窗口背景
    "card": "#FFFFFF",
    "card_alt": "#F8FAFC",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "ink": "#0F172A",
    "muted": "#64748B",
    "faint": "#94A3B8",
    "navy": "#0B2545",
    "navy2": "#13315C",
    "accent": "#2563EB",
    "accent_dark": "#1D4ED8",
    "accent_soft": "#DBEAFE",
    "ok": "#059669",
    "ok_soft": "#D1FAE5",
    "warn": "#D97706",
    "warn_soft": "#FEF3C7",
    "danger": "#DC2626",
    "danger_soft": "#FEE2E2",
    "purple": "#7C3AED",
    "teal": "#0D9488",
    "chart_grid": "#E9EEF6",
    "chart_axis": "#94A3B8",
    "speed": "#2563EB",
    "rpm": "#D97706",
    "gear": "#0D9488",
}

_FONT_CANDIDATES = {
    "win32": ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"),
    "darwin": ("PingFang SC", "Hiragino Sans GB", "Helvetica Neue"),
    "linux": ("Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "DejaVu Sans"),
}
_MONO_CANDIDATES = {
    "win32": ("Consolas", "Cascadia Mono", "Courier New"),
    "darwin": ("Menlo", "Monaco", "Courier New"),
    "linux": ("DejaVu Sans Mono", "Noto Sans Mono", "Liberation Mono"),
}


def _platform() -> str:
    if sys.platform.startswith("win"):
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def enable_dpi_awareness() -> None:
    """Windows 高分屏下让文字清晰（必须在创建 Tk 之前调用）。"""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class Theme:
    """一套字体 + 一套 ttk 样式。"""

    def __init__(self, root: tk.Misc):
        self.root = root
        self.c = PALETTE
        family = self._pick(_FONT_CANDIDATES[_platform()], "TkDefaultFont")
        mono = self._pick(_MONO_CANDIDATES[_platform()], "TkFixedFont")
        self.family = family
        self.mono_family = mono

        self.f = {
            "title": (family, 16, "bold"),
            "h1": (family, 12, "bold"),
            "h2": (family, 10, "bold"),
            "body": (family, 9),
            "body_bold": (family, 9, "bold"),
            "small": (family, 8),
            "small_bold": (family, 8, "bold"),
            "tiny": (family, 7),
            "num": (mono, 24, "bold"),
            "num_mid": (mono, 15, "bold"),
            "mono": (mono, 9),
            "mono_small": (mono, 8),
            "mono_bold": (mono, 10, "bold"),
        }
        # 行高随字体缩放，避免高分屏下文字被裁
        body_font = tkfont.Font(root=root, font=self.f["body"])
        self.row_height = max(22, int(body_font.metrics("linespace") * 1.75))

    def _pick(self, candidates: tuple[str, ...], fallback: str) -> str:
        try:
            available = set(tkfont.families(self.root))
        except tk.TclError:
            available = set()
        for name in candidates:
            if name in available:
                return name
        try:
            return tkfont.nametofont(fallback).actual("family")
        except tk.TclError:
            return "TkDefaultFont"

    # ------------------------------------------------------------------ 样式
    def apply(self) -> None:
        c = self.c
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", background=c["bg"], foreground=c["ink"], font=self.f["body"])
        style.configure("TFrame", background=c["bg"])
        style.configure("Card.TFrame", background=c["card"])
        style.configure("TLabel", background=c["bg"], foreground=c["ink"], font=self.f["body"])
        style.configure("Muted.TLabel", background=c["bg"], foreground=c["muted"], font=self.f["small"])
        style.configure("Card.TLabel", background=c["card"], foreground=c["ink"])
        style.configure("CardMuted.TLabel", background=c["card"], foreground=c["muted"], font=self.f["small"])
        style.configure("CardTitle.TLabel", background=c["card"], foreground=c["ink"], font=self.f["h2"])
        style.configure("CardValue.TLabel", background=c["card"], foreground=c["ink"], font=self.f["num"])

        # 按钮
        style.configure(
            "TButton", font=self.f["body"], padding=(10, 5), relief="flat",
            background=c["card"], foreground=c["ink"], bordercolor=c["border_strong"],
            lightcolor=c["card"], darkcolor=c["card"], focusthickness=0,
        )
        style.map(
            "TButton",
            background=[("disabled", c["card_alt"]), ("pressed", c["border"]), ("active", c["card_alt"])],
            foreground=[("disabled", c["faint"])],
            bordercolor=[("active", c["accent"]), ("disabled", c["border"])],
        )
        for name, bg, fg, active in (
            ("Accent", c["accent"], "#FFFFFF", c["accent_dark"]),
            ("Danger", c["danger"], "#FFFFFF", "#B91C1C"),
            ("Success", c["ok"], "#FFFFFF", "#047857"),
        ):
            style.configure(
                f"{name}.TButton", font=self.f["body_bold"], padding=(12, 6),
                background=bg, foreground=fg, bordercolor=bg, lightcolor=bg, darkcolor=bg,
            )
            style.map(
                f"{name}.TButton",
                background=[("disabled", c["border_strong"]), ("pressed", active), ("active", active)],
                foreground=[("disabled", "#F8FAFC")],
                bordercolor=[("disabled", c["border_strong"])],
            )
        style.configure(
            "Ghost.TButton", background=c["card"], foreground=c["accent"],
            bordercolor=c["card"], padding=(6, 3),
        )
        style.map("Ghost.TButton", background=[("active", c["accent_soft"])],
                  foreground=[("active", c["accent_dark"])])
        style.configure("Nav.TButton", font=self.f["body_bold"], padding=(14, 8),
                        background=c["card"], foreground=c["muted"], bordercolor=c["card"])
        style.map("Nav.TButton",
                  background=[("active", c["card_alt"])],
                  foreground=[("active", c["ink"])])

        # 输入
        style.configure("TEntry", fieldbackground="#FFFFFF", foreground=c["ink"],
                        bordercolor=c["border_strong"], lightcolor=c["border_strong"],
                        darkcolor=c["border_strong"], insertcolor=c["ink"], padding=4)
        style.map("TEntry", bordercolor=[("focus", c["accent"])],
                  lightcolor=[("focus", c["accent"])], darkcolor=[("focus", c["accent"])])
        style.configure("TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF",
                        foreground=c["ink"], bordercolor=c["border_strong"],
                        lightcolor=c["border_strong"], darkcolor=c["border_strong"],
                        arrowcolor=c["muted"], padding=3)
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#FFFFFF"), ("disabled", c["card_alt"])],
            foreground=[("disabled", c["faint"])],
            selectbackground=[("readonly", "#FFFFFF")],
            selectforeground=[("readonly", c["ink"])],
            bordercolor=[("focus", c["accent"])],
        )
        self.root.option_add("*TCombobox*Listbox.background", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.foreground", c["ink"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.font", self.f["body"])

        style.configure("TCheckbutton", background=c["card"], foreground=c["ink"],
                        font=self.f["body"], focuscolor=c["card"])
        style.map("TCheckbutton", background=[("active", c["card"])],
                  indicatorcolor=[("selected", c["accent"]), ("!selected", "#FFFFFF")])

        # 表格
        style.configure(
            "Treeview", background="#FFFFFF", fieldbackground="#FFFFFF", foreground=c["ink"],
            rowheight=self.row_height, borderwidth=0, font=self.f["mono_small"],
        )
        style.configure(
            "Treeview.Heading", background=c["card_alt"], foreground=c["muted"],
            font=self.f["small_bold"], relief="flat", padding=(4, 6),
            bordercolor=c["border"], lightcolor=c["card_alt"], darkcolor=c["card_alt"],
        )
        style.map("Treeview.Heading", background=[("active", c["border"])])
        style.map("Treeview", background=[("selected", c["accent_soft"])],
                  foreground=[("selected", c["ink"])])

        # 滚动条
        style.configure(
            "Vertical.TScrollbar", background=c["border"], troughcolor=c["card_alt"],
            bordercolor=c["card_alt"], arrowcolor=c["muted"], width=12, relief="flat",
        )
        style.map("Vertical.TScrollbar", background=[("active", c["border_strong"])])
        style.configure(
            "Horizontal.TScrollbar", background=c["border"], troughcolor=c["card_alt"],
            bordercolor=c["card_alt"], arrowcolor=c["muted"], relief="flat",
        )

        style.configure("TProgressbar", background=c["accent"], troughcolor=c["border"],
                        bordercolor=c["border"], lightcolor=c["accent"], darkcolor=c["accent"],
                        thickness=6)
        style.configure("TSeparator", background=c["border"])
        style.configure("TScale", background=c["card"], troughcolor=c["border"],
                        sliderlength=16, gripcount=0)
        style.map("TScale", background=[("active", c["card"])])

        # 全局默认字体，覆盖 tk 原生控件
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=self.family, size=9)
            except tk.TclError:
                pass
        try:
            tkfont.nametofont("TkFixedFont").configure(family=self.mono_family, size=9)
        except tk.TclError:
            pass
