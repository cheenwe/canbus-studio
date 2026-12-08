"""主窗口：顶部品牌条 + 自绘导航 + 四个功能页 + 状态栏。"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Optional

from . import APP_NAME, __version__
from .analysis import build_events, compute_stats, export_bundle
from .bus import REAL_INTERFACES
from .devices import Device, detect_devices
from .config import Config, config_dir, ensure_writable_dir, fallback_data_dir
from .loader import Recording, batch_started_at, find_log_dirs, load_recording as load_log
from .recorder import Recorder
from .report import build_report
from .resources import resource_path
from .theme import PALETTE, Theme, enable_dpi_awareness
from .widgets import configure_fonts
from .views_analysis import AnalysisView
from .views_devices import DeviceDialog
from .views_live import LiveView
from .views_messages import MessagesView
from .views_settings import SettingsView

log = logging.getLogger(__name__)

NAV_ITEMS = [
    ("live", "实时录制"),
    ("analysis", "数据分析"),
    ("messages", "报文浏览"),
    ("settings", "设置"),
]


class App(tk.Tk):
    def __init__(self, version: str = __version__, cfg: Optional[Config] = None):
        enable_dpi_awareness()
        super().__init__()
        self.version = version
        self.cfg = cfg or Config.load()
        self.theme = Theme(self)
        configure_fonts(self.theme.mono_family, self.theme.family)
        self.theme.apply()

        self.title(f"{APP_NAME} · CAN 总线录制与分析  v{version}")
        self.configure(bg=PALETTE["bg"])
        self.minsize(1120, 700)
        self._restore_geometry()
        self._set_icon()

        self.recorder: Optional[Recorder] = None
        self.recording: Optional[Recording] = None
        self.stats: Optional[dict] = None
        self.events: list = []
        self._current_page = "live"
        self._loading = False
        self._load_queue: queue.Queue = queue.Queue()
        self._load_cancel = threading.Event()
        self._toast_job = None
        self.devices: list[Device] = []
        self._devices_scanned = False
        self._scanning = False
        self._scan_token = 0
        self._scan_started = 0.0
        self._scan_queue: queue.Queue = queue.Queue()
        self._scan_callbacks: list = []
        self._scan_job = None
        self._device_dialog = None

        self.report_callback_exception = self._on_tk_error
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._bind_shortcuts()
        self.show_page("live")
        self._deps_job = self.after(200, self._maybe_prompt_deps)
        self._scan_job = self.after(400, self._auto_scan)

    # ------------------------------------------------------------------ 布局
    def _restore_geometry(self) -> None:
        geom = str(self.cfg.get("window") or "")
        match = re.match(r"^(\d+)x(\d+)([+-]\d+[+-]\d+)?$", geom)
        width, height, suffix = 1400, 900, ""
        if match:
            width, height = int(match.group(1)), int(match.group(2))
            suffix = match.group(3) or ""
        # 换到更小的屏幕时，既不要把窗口撑出屏幕，也不要让标题栏跑到屏幕外
        max_w = max(1120, self.winfo_screenwidth() - 40)
        max_h = max(700, self.winfo_screenheight() - 80)
        width, height = min(max(width, 1120), max_w), min(max(height, 700), max_h)
        if suffix:
            pos = re.match(r"([+-]\d+)([+-]\d+)", suffix)
            if pos:
                x = max(0, min(int(pos.group(1)), max_w - width))
                y = max(0, min(int(pos.group(2)), max_h - height))
                suffix = f"+{x}+{y}"
        try:
            self.geometry(f"{width}x{height}{suffix}")
        except tk.TclError:
            self.geometry("1400x900")

    def _set_icon(self) -> None:
        for name in ("assets/logo.png", "assets/app.ico"):
            path = resource_path(name)
            if not path.is_file():
                continue
            try:
                self._icon_image = tk.PhotoImage(file=str(path))
                self.iconphoto(True, self._icon_image)
                return
            except tk.TclError:
                continue

    def _build(self) -> None:
        self._build_header()
        self._build_nav()
        self.page_host = tk.Frame(self, bg=PALETTE["bg"])
        self.page_host.pack(fill="both", expand=True)
        self._build_toast()
        self._build_statusbar()

        self.pages = {
            "live": LiveView(self.page_host, self),
            "analysis": AnalysisView(self.page_host, self),
            "messages": MessagesView(self.page_host, self),
            "settings": SettingsView(self.page_host, self),
        }

    def _build_header(self) -> None:
        c = PALETTE
        header = tk.Frame(self, bg=c["navy"])
        header.pack(fill="x", side="top")
        left = tk.Frame(header, bg=c["navy"])
        left.pack(side="left", padx=(18, 0), pady=10)

        logo = tk.Canvas(left, width=36, height=36, bg=c["navy"], highlightthickness=0)
        logo.pack(side="left", padx=(0, 12))
        logo.create_rectangle(0, 0, 36, 36, fill=c["accent"], outline="")
        logo.create_line(7, 24, 12, 24, 16, 11, 20, 27, 24, 18, 29, 18,
                         fill="#FFFFFF", width=2.4, capstyle="round", joinstyle="round")
        logo.create_oval(5.5, 22.5, 8.5, 25.5, fill="#BFDBFE", outline="")
        logo.create_oval(27.5, 16.5, 30.5, 19.5, fill="#BFDBFE", outline="")

        titles = tk.Frame(left, bg=c["navy"])
        titles.pack(side="left")
        tk.Label(titles, text=APP_NAME, font=self.theme.f["title"], bg=c["navy"],
                 fg="#FFFFFF").pack(anchor="w")
        tk.Label(titles, text=f"J1939 实时录制 · 报文解析 · 数据分析 · 只监听不发送 · v{self.version}",
                 font=self.theme.f["small"], bg=c["navy"], fg="#93A9C4").pack(anchor="w")

        right = tk.Frame(header, bg=c["navy"])
        right.pack(side="right", padx=16, pady=10)
        self.status_pill = _Pill(right, bg=c["navy"], family=self.theme.family)
        self.status_pill.pack(side="right", padx=(10, 0))
        for text, cmd in (("帮助", self.show_help), ("最近录制", self.show_recent),
                          ("打开日志", self.open_log_dialog)):
            btn = tk.Label(right, text=text, font=self.theme.f["body"], bg=c["navy2"],
                           fg="#E2E8F0", padx=12, pady=5, cursor="hand2")
            btn.pack(side="right", padx=4)
            btn.bind("<Button-1>", lambda e, f=cmd: f())
            btn.bind("<Enter>", lambda e, b=btn: b.config(bg="#1E4A7B"))
            btn.bind("<Leave>", lambda e, b=btn: b.config(bg=c["navy2"]))

    def _build_nav(self) -> None:
        c = PALETTE
        bar = tk.Frame(self, bg=c["card"])
        bar.pack(fill="x")
        tk.Frame(bar, bg=c["border"], height=1).pack(fill="x", side="bottom")
        inner = tk.Frame(bar, bg=c["card"])
        inner.pack(side="left", padx=12)
        self.nav: dict[str, tuple[tk.Frame, tk.Label, tk.Frame]] = {}
        for key, label in NAV_ITEMS:
            item = tk.Frame(inner, bg=c["card"], cursor="hand2")
            item.pack(side="left", padx=(0, 2))
            lbl = tk.Label(item, text=label, font=self.theme.f["body_bold"], bg=c["card"],
                           fg=c["muted"], padx=16, pady=9, cursor="hand2")
            lbl.pack()
            underline = tk.Frame(item, bg=c["card"], height=3)
            underline.pack(fill="x")
            for widget in (item, lbl):
                widget.bind("<Button-1>", lambda e, k=key: self.show_page(k))
                widget.bind("<Enter>", lambda e, k=key: self._hover_nav(k, True))
                widget.bind("<Leave>", lambda e, k=key: self._hover_nav(k, False))
            self.nav[key] = (item, lbl, underline)

    def _hover_nav(self, key: str, entering: bool) -> None:
        if key == self._current_page:
            return
        lbl = self.nav[key][1]
        lbl.config(fg=PALETTE["ink"] if entering else PALETTE["muted"])

    def _build_toast(self) -> None:
        c = PALETTE
        self.toast = tk.Frame(self, bg=c["accent_soft"], highlightbackground="#BFDBFE",
                              highlightthickness=1)
        self.toast_label = tk.Label(self.toast, text="", font=self.theme.f["body"],
                                    bg=c["accent_soft"], fg="#1E3A8A", anchor="w")
        self.toast_label.pack(side="left", padx=12, pady=7)
        self.toast_action = tk.Label(self.toast, text="", font=self.theme.f["body_bold"],
                                     bg=c["accent_soft"], fg=c["accent"], cursor="hand2")
        self.toast_action.pack(side="right", padx=12)
        self.toast_close = tk.Label(self.toast, text="✕", font=self.theme.f["small"],
                                    bg=c["accent_soft"], fg="#3B82F6", cursor="hand2")
        self.toast_close.pack(side="right", padx=(0, 6))
        self.toast_close.bind("<Button-1>", lambda e: self.hide_toast())

    def _build_statusbar(self) -> None:
        c = PALETTE
        bar = tk.Frame(self, bg=c["card"], height=26)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        tk.Frame(bar, bg=c["border"], height=1).pack(fill="x", side="top")
        self.status_var = tk.StringVar(value="就绪")
        self.status_label = tk.Label(bar, textvariable=self.status_var, font=self.theme.f["small"],
                                     bg=c["card"], fg=c["muted"], anchor="w")
        self.status_label.pack(side="left", padx=12)
        self.status_right = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_right, font=self.theme.f["mono_small"],
                 bg=c["card"], fg=c["faint"], anchor="e").pack(side="right", padx=12)

    # ------------------------------------------------------------------ 页面
    def show_page(self, key: str) -> None:
        if key not in self.pages:
            return
        for name, page in self.pages.items():
            if name == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        self._current_page = key
        c = PALETTE
        for name, (_item, lbl, underline) in self.nav.items():
            active = name == key
            lbl.config(fg=c["ink"] if active else c["muted"],
                       bg=c["card"])
            underline.config(bg=c["accent"] if active else c["card"])
        page = self.pages[key]
        if hasattr(page, "on_show"):
            page.on_show()

    def set_status(self, text: str, kind: str = "info") -> None:
        color = {"info": PALETTE["muted"], "ok": PALETTE["ok"],
                 "warn": PALETTE["warn"], "error": PALETTE["danger"]}.get(kind, PALETTE["muted"])
        self.status_var.set(text)
        self.status_label.config(fg=color)

    def set_status_right(self, text: str) -> None:
        self.status_right.set(text)

    def show_toast(self, text: str, action_text: str = "", action=None, seconds: int = 10) -> None:
        self.toast_label.config(text=text)
        if action_text and action:
            self.toast_action.config(text=action_text)
            self.toast_action.bind("<Button-1>", lambda e: action())
            self.toast_action.pack(side="right", padx=12)
        else:
            self.toast_action.pack_forget()
        self.toast.pack(fill="x", before=self.status_label.master)
        if self._toast_job:
            self.after_cancel(self._toast_job)
        self._toast_job = self.after(seconds * 1000, self.hide_toast)

    def hide_toast(self) -> None:
        if self._toast_job:
            self.after_cancel(self._toast_job)
            self._toast_job = None
        self.toast.pack_forget()

    # ------------------------------------------------------------------ 录制
    def _record_cfg(self) -> dict:
        cfg = dict(self.cfg)
        cfg["out_dir"] = str(self.cfg.get("out_dir") or "")
        return cfg

    def start_recording(self) -> None:
        if self.recorder and self.recorder.running:
            return
        cfg = self._record_cfg()
        out_dir = str(cfg.get("out_dir") or "").strip()
        if not out_dir:
            messagebox.showwarning("缺少保存目录", "请先在「实时录制」页选择保存目录。")
            return
        if not self._confirm_adapter(cfg):
            return
        path, writable = ensure_writable_dir(out_dir)
        if not writable:
            fallback, ok = ensure_writable_dir(fallback_data_dir())
            if not ok:
                messagebox.showerror(
                    "保存目录不可用",
                    f"无法写入：\n{out_dir}\n\n程序目录可能没有写权限（例如装在 Program Files）。\n"
                    f"备选目录也不可用：{fallback}\n\n请在「实时录制」页换一个目录。")
                return
            cfg["out_dir"] = str(fallback)
            self.cfg["out_dir"] = str(fallback)
            self.pages["live"].var_out_dir.set(str(fallback))
            self.show_toast(f"程序目录不可写，已改存到 {fallback}", seconds=14)
            out_dir = str(fallback)
        rec = Recorder(cfg, on_error=self._on_recorder_error)
        try:
            out = rec.start()
        except Exception as exc:
            messagebox.showerror("启动失败", f"{exc}")
            self.set_status(f"启动失败：{exc}", "error")
            return
        self.recorder = rec
        self.set_status(f"录制中 · {out}", "ok")
        self.status_pill.set("录制中", "#F87171")
        self.pages["live"].on_recording_started(out)
        self.show_page("live")

    def stop_recording(self) -> None:
        rec = self.recorder
        if not rec:
            return
        out = rec.stop()
        snap = rec.snapshot()
        self.recorder = None
        self.status_pill.set("就绪", "#34D399")
        self.set_status(f"已停止 · {snap['stats']['total']:,} 帧已保存到 {out}", "ok")
        self.pages["live"].on_recording_stopped(snap)
        if self.cfg.get_bool("auto_load_analysis", True) and out:
            self.show_toast(f"录制完成，共 {snap['stats']['total']:,} 帧", "打开分析",
                            self._open_last_analysis, seconds=12)
            self.load_recording(out, switch=False)

    def _confirm_adapter(self, cfg: dict) -> bool:
        """真实接口下，如果当前电脑没检测到该通道，先提醒一次再决定是否继续。"""
        interface = str(cfg.get("interface") or "")
        if interface not in REAL_INTERFACES or not self._devices_scanned:
            return True
        channel = str(cfg.get("channel") or "").strip()
        if any(d.interface == interface and str(d.channel) == channel for d in self.devices):
            return True
        found = "、".join(d.channel for d in self.devices[:5]) or "无"
        return messagebox.askyesno(
            "未检测到该适配器",
            f"当前电脑上没有检测到 {channel or '（空通道）'}。\n"
            f"已检测到：{found}\n\n"
            "可能是没插好、驱动没装，或端口填错了。\n"
            "仍要尝试打开吗？（无硬件可改用 virtual_sim 体验）",
            parent=self,
            default=messagebox.NO,
        )

    def scan_devices(self, callback=None) -> None:
        """后台扫描适配器；结果回到主线程后再更新界面。"""
        if callback is not None:
            self._scan_callbacks.append(callback)
        if self._scanning:
            return
        self._scanning = True
        self._scan_started = time.time()
        self._scan_token += 1
        token = self._scan_token

        def _work():
            try:
                found = detect_devices()
            except Exception as exc:  # noqa: BLE001 - 驱动异常不能让界面挂掉
                log.warning("设备检测失败: %s", exc)
                found = []
            self._scan_queue.put((token, found))

        threading.Thread(target=_work, name="can-scan", daemon=True).start()
        self.after(60, self._poll_scan)

    def _poll_scan(self) -> None:
        if not self.winfo_exists():
            return
        try:
            token, found = self._scan_queue.get_nowait()
        except queue.Empty:
            if time.time() - self._scan_started > 8.0:
                self._scanning = False
                self._flush_scan_callbacks()
                self.set_status("设备检测超时，请检查 USB-CAN 驱动", "warn")
            else:
                self.after(80, self._poll_scan)
            return
        if token != self._scan_token:
            self.after(20, self._poll_scan)
            return
        self._scanning = False
        self.devices = found
        self._devices_scanned = True
        live = self.pages.get("live")
        if live is not None and hasattr(live, "on_devices_changed"):
            live.on_devices_changed(found)
        self._flush_scan_callbacks()

    def _flush_scan_callbacks(self) -> None:
        callbacks = self._scan_callbacks[:]
        self._scan_callbacks.clear()
        for callback in callbacks:
            try:
                callback(self.devices)
            except Exception:  # noqa: BLE001
                log.exception("设备检测回调失败")

    def _auto_scan(self) -> None:
        self._scan_job = None
        if not self._loading and not (self.recorder and self.recorder.running):
            self.scan_devices()
        self._scan_job = self.after(6000, self._auto_scan)

    def show_devices(self) -> None:
        if self._device_dialog is not None and self._device_dialog.winfo_exists():
            self._device_dialog.lift()
            self._device_dialog.focus_set()
            return
        self._device_dialog = DeviceDialog(self, on_use=self.apply_device)

    def apply_device(self, device: Device) -> None:
        self.pages["live"].apply_device(device)
        self.show_page("live")
        self.set_status(f"已选择 {device.channel} · {device.kind_label}", "ok")

    def _open_last_analysis(self) -> None:
        if self.recording is not None:
            self.show_page("analysis")
        else:
            out = self.cfg.get("last_open_dir") or ""
            if out:
                self.load_recording(out, switch=True)

    def _on_recorder_error(self, message: str) -> None:
        self.after(0, lambda: self._handle_recorder_error(message))

    def _handle_recorder_error(self, message: str) -> None:
        log.error("录制线程异常: %s", message)
        self.set_status(f"录制异常：{message}", "error")
        if self.recorder and self.recorder.running:
            self.stop_recording()
        messagebox.showerror("录制异常", message)

    # ------------------------------------------------------------------ 打开 / 分析
    def open_log_dialog(self) -> None:
        initial = str(self.cfg.get("last_open_dir") or self.cfg.get("out_dir") or "")
        path = filedialog.askdirectory(title="选择录制批次目录（含 messages.csv）",
                                       initialdir=initial or os.getcwd())
        if path:
            self.load_recording(path, switch=True)

    def open_file_dialog(self) -> None:
        initial = str(self.cfg.get("last_open_dir") or self.cfg.get("out_dir") or "")
        path = filedialog.askopenfilename(
            title="打开录制文件",
            initialdir=initial or os.getcwd(),
            filetypes=[("CAN 录制文件", "*.csv *.jsonl *.blf"), ("CSV", "*.csv"),
                       ("JSONL", "*.jsonl"), ("BLF", "*.blf"), ("所有文件", "*.*")],
        )
        if path:
            self.load_recording(path, switch=True)

    def show_recent(self) -> None:
        dirs = find_log_dirs(self.cfg.get("out_dir") or "", limit=25)
        win = tk.Toplevel(self)
        win.title("最近录制")
        win.configure(bg=PALETTE["bg"])
        win.geometry("620x420")
        win.transient(self)
        frame = tk.Frame(win, bg=PALETTE["card"])
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        tk.Label(frame, text="最近的录制批次（双击打开）", font=self.theme.f["h2"],
                 bg=PALETTE["card"], fg=PALETTE["ink"]).pack(anchor="w", padx=10, pady=(10, 4))
        if not dirs:
            tk.Label(frame, text="保存目录下还没有录制批次", font=self.theme.f["body"],
                     bg=PALETTE["card"], fg=PALETTE["muted"]).pack(anchor="w", padx=10, pady=10)
        else:
            lb = tk.Listbox(frame, font=self.theme.f["mono_small"], bd=0,
                            highlightthickness=1, highlightbackground=PALETTE["border"],
                            selectbackground=PALETTE["accent_soft"], selectforeground=PALETTE["ink"])
            lb.pack(fill="both", expand=True, padx=10, pady=6)
            for d in dirs:
                try:
                    started = batch_started_at(d)
                    stamp = (started.strftime("%m-%d %H:%M") if started
                             else time.strftime("%m-%d %H:%M", time.localtime(d.stat().st_mtime)))
                    size = sum(f.stat().st_size for f in d.glob("messages*") if f.is_file())
                    try:
                        shown = d.relative_to(Path(self.cfg.get("out_dir") or ""))
                    except (ValueError, OSError):
                        shown = d
                    lb.insert("end", f"{stamp}   {size / 1048576:6.1f} MB   {shown}")
                except OSError:
                    lb.insert("end", d.name)
            def _open(_event=None):
                sel = lb.curselection()
                if sel:
                    win.destroy()
                    self.load_recording(dirs[sel[0]], switch=True)
            lb.bind("<Double-Button-1>", _open)
            lb.bind("<Return>", _open)
        tk.Button(frame, text="关闭", command=win.destroy, relief="flat", bg=PALETTE["card_alt"],
                  fg=PALETTE["ink"], padx=14, pady=4).pack(anchor="e", padx=10, pady=(0, 10))
        win.bind("<Escape>", lambda e: win.destroy())

    def load_recording(self, path: str | Path, switch: bool = True) -> None:
        if self._loading:
            self.set_status("正在读取上一个文件，请稍候…", "warn")
            return
        self._loading = True
        self._load_cancel.clear()
        if switch:
            self.show_page("analysis")
        self.pages["analysis"].show_loading(str(path))
        self.set_status(f"正在读取 {path} …")

        def _work():
            try:
                rec = load_log(
                    path,
                    progress=lambda frac, text: self._load_queue.put(("progress", frac, text)),
                    cancelled=self._load_cancel.is_set,
                )
                events = build_events(rec, dict(self.cfg))
                stats = compute_stats(rec, dict(self.cfg), events)
                self._load_queue.put(("done", rec, stats, events))
            except Exception as exc:  # noqa: BLE001 - 需要把错误带回界面
                self._load_queue.put(("error", str(exc)))

        threading.Thread(target=_work, name="can-load", daemon=True).start()
        self.after(80, self._poll_load)

    def _poll_load(self) -> None:
        try:
            while True:
                item = self._load_queue.get_nowait()
                if item[0] == "progress":
                    self.pages["analysis"].update_loading(item[1], item[2])
                    self.set_status(item[2])
                elif item[0] == "done":
                    _, rec, stats, events = item
                    self._finish_load(rec, stats, events)
                    return
                elif item[0] == "error":
                    self._loading = False
                    self.pages["analysis"].hide_loading()
                    self.set_status(f"读取失败：{item[1]}", "error")
                    messagebox.showerror("读取失败", item[1])
                    return
        except queue.Empty:
            pass
        if self._loading:
            self.after(80, self._poll_load)

    def _finish_load(self, rec: Recording, stats: dict, events: list) -> None:
        self._loading = False
        self.recording = rec
        self.stats = stats
        self.events = events
        self.pages["analysis"].hide_loading()
        self.pages["analysis"].set_recording(rec, stats, events)
        self.pages["messages"].set_recording(rec)
        self.status_pill.set("已加载", "#93C5FD")
        self.cfg["last_open_dir"] = str(rec.path.parent if rec.path.is_file() else rec.path)
        self.set_status(
            f"已加载 {rec.name} · {rec.frame_total:,} 帧 · 时长 {stats['duration']:.1f}s"
            + (f" · {len(events)} 个事件" if events else ""), "ok")
        self.status_right.set(
            f"帧率 {stats['fps']:.0f}/s · 总线负载 {stats['bus_load']:.1f}% · {rec.source_format.upper()}")
        if rec.warnings:
            self.show_toast("；".join(rec.warnings), seconds=14)

    def cancel_loading(self) -> None:
        self._load_cancel.set()

    # ------------------------------------------------------------------ 导出
    def export_report(self) -> None:
        rec = self.recording
        if not rec or not self.stats:
            messagebox.showinfo("还没有数据", "请先打开一个录制批次，或先录制一段数据。")
            return
        default = f"{rec.path.stem if rec.path.is_file() else rec.path.name}_report.html"
        path = filedialog.asksaveasfilename(
            title="导出分析报告", defaultextension=".html", initialfile=default,
            initialdir=str(self.cfg.get("last_open_dir") or ""),
            filetypes=[("HTML 报告", "*.html")])
        if not path:
            return
        try:
            self.config(cursor="watch")
            self.update_idletasks()
            build_report(rec, self.stats, self.events, path, self.version)
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))
            self.set_status(f"导出失败：{exc}", "error")
            return
        finally:
            self.config(cursor="")
        self.set_status(f"报告已导出：{path}", "ok")
        self.show_toast("报告已导出", "打开报告", lambda: self._open_path(path), seconds=12)

    def export_data(self) -> None:
        rec = self.recording
        if not rec or not self.stats:
            messagebox.showinfo("还没有数据", "请先打开一个录制批次，或先录制一段数据。")
            return
        folder = filedialog.askdirectory(title="选择导出目录")
        if not folder:
            return
        try:
            out = Path(folder)
            export_bundle(rec, self.stats, out)
            self.set_status(f"已导出信号 CSV 与事件 JSON：{folder}", "ok")
            self.show_toast("数据已导出（1Hz 信号 + 事件）", "打开目录",
                            lambda: self._open_path(str(out)), seconds=12)
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))

    def _open_path(self, path: str) -> None:
        try:
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            elif os.uname().sysname == "Darwin":
                import subprocess
                subprocess.Popen(["open", path])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            messagebox.showinfo("无法打开", f"{path}\n{exc}")

    def open_config_dir(self) -> None:
        self._open_path(str(config_dir()))

    def refresh_analysis(self) -> None:
        """阈值改变后重算事件与统计（不重新读文件）。"""
        if not self.recording:
            return
        try:
            self.events = build_events(self.recording, dict(self.cfg))
            self.stats = compute_stats(self.recording, dict(self.cfg), self.events)
            self.pages["analysis"].set_recording(self.recording, self.stats, self.events)
            self.set_status("已按新阈值重新计算统计与事件", "ok")
        except Exception as exc:  # noqa: BLE001
            log.exception("重算失败")
            self.set_status(f"重算失败：{exc}", "error")

    # ------------------------------------------------------------------ 帮助
    def show_help(self) -> None:
        win = tk.Toplevel(self)
        win.title("使用说明")
        win.geometry("760x620")
        win.configure(bg=PALETTE["bg"])
        win.transient(self)
        text = tk.Text(win, wrap="word", bd=0, padx=20, pady=16,
                       font=self.theme.f["body"], bg=PALETTE["card"], fg=PALETTE["ink"],
                       highlightthickness=0)
        text.pack(fill="both", expand=True, padx=12, pady=12)
        content = f"""CAN 总线录制分析工具 v{self.version}

一、现场录制
1. 插好 CAN-USB 适配器（CANable/slcan 需装驱动），确认串口号（如 COM3）。
2. 点「实时录制」页的【检测】：确认适配器已被识别；再点【测试连接】确认 2 秒内能收到报文。
   （检测到设备只代表 USB 端已连接，能否收到数据要实测。）
3. 选择接口、通道、CAN 波特率（玉柴 J1939 通常 250000）。
4. 选择保存目录（建议 SSD 或大容量盘），填车辆号作为文件名前缀。
5. 点【开始录制】，仪表盘与曲线会实时刷新；结束点【停止录制】。
6. 没有硬件时选 virtual_sim，可完整走一遍录制 → 分析 → 导出流程。

二、数据分析
1. 「打开日志」选择录制批次目录（含 messages.csv），或「打开文件」直接选 csv/jsonl/blf。
2. 曲线支持滚轮缩放、按住拖动平移、双击复位；点击曲线可定位回放位置。
3. 事件列表双击可跳到对应时刻；倒挡、超速、急刹、长怠速会自动识别。
4. 【导出报告】生成单文件 HTML（可直接发同事）；【导出数据】生成 1Hz 信号 CSV 与事件 JSON。

三、录制文件
每个批次一个时间戳目录，包含：
  messages.csv    人读 / Excel，UTF-8 BOM
  messages.jsonl  每行一条 JSON，程序解析首选
  messages.blf    CANoe / CANanalyzer 可直接回放
  summary.json    解析口径、统计、分卷清单
超过设定大小会自动分卷：messages_part002.csv ...

四、快捷键
  Ctrl+O 打开日志    F5 开始/停止录制    F1 帮助

五、注意
  * 只监听、不发送，不会影响车辆总线。
  * 刹车开关的字节/位各车型不同，可在「设置」里调整后重录。
  * 原始 8 字节始终完整保存，任何口径都能事后重新解析。
"""
        text.insert("1.0", content)
        text.config(state="disabled")
        tk.Button(win, text="关闭", command=win.destroy, relief="flat",
                  bg=PALETTE["card_alt"], fg=PALETTE["ink"], padx=16, pady=5).pack(pady=(0, 12))

    # ------------------------------------------------------------------ 其他
    def _bind_shortcuts(self) -> None:
        self.bind_all("<Control-o>", lambda e: self.open_log_dialog())
        self.bind_all("<F5>", lambda e: self._toggle_recording())
        self.bind_all("<F1>", lambda e: self.show_help())

    def _toggle_recording(self) -> None:
        if self.recorder and self.recorder.running:
            self.stop_recording()
        else:
            self.start_recording()

    def _maybe_prompt_deps(self) -> None:
        self._deps_job = None
        if not self.winfo_exists():
            return
        try:
            from .recorder import can
            if can is None:
                self.show_toast("未检测到 python-can，无法连接真实总线；安装依赖后即可录制。", seconds=15)
        except Exception:
            pass

    def _on_tk_error(self, exc_type, exc_value, exc_tb) -> None:
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log.error("界面异常:\n%s", detail)
        self.set_status(f"界面异常：{exc_value}", "error")
        try:
            messagebox.showerror("程序异常", f"{exc_value}\n\n详细信息已写入日志：\n{config_dir() / 'logs'}")
        except Exception:
            pass

    def destroy(self) -> None:
        for job in (getattr(self, "_deps_job", None), getattr(self, "_scan_job", None)):
            if job:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        super().destroy()

    def on_close(self) -> None:
        try:
            if self.recorder and self.recorder.running:
                self.recorder.stop()
        except Exception:
            pass
        try:
            self.cfg["window"] = self.geometry()
            self.cfg.save()
        except Exception:
            pass
        self.destroy()


class _Pill(tk.Frame):
    """深色底上的状态灯。"""

    def __init__(self, parent, bg: str, family: str = ""):
        super().__init__(parent, bg=bg)
        self.dot = tk.Label(self, text="●", font=(family, 10), bg=bg, fg="#34D399")
        self.dot.pack(side="left")
        self.text = tk.Label(self, text="就绪", font=(family, 9, "bold"), bg=bg, fg="#E2E8F0")
        self.text.pack(side="left", padx=(5, 0))

    def set(self, text: str, color: str = "#34D399") -> None:
        self.text.config(text=text)
        self.dot.config(fg=color)


def main(argv: Optional[list[str]] = None) -> int:
    app = App()
    app.mainloop()
    return 0
