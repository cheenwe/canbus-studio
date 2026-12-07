"""USB-CAN 适配器检测对话框：列出设备、测试连接、一键选用。"""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

from .devices import Device, probe
from .theme import PALETTE

VIRTUAL_DEVICE = Device("virtual_sim", "sim", "内置仿真数据（无需硬件）", "", None, None,
                        False, "用于无硬件时体验完整流程")


class DeviceDialog(tk.Toplevel):
    def __init__(self, app, on_use: Callable[[Device], None]):
        super().__init__(app)
        self.app = app
        self.on_use = on_use
        self.devices: list[Device] = []
        self._probe_queue: queue.Queue = queue.Queue()
        self._probe_stop = threading.Event()
        self._busy = False

        self.title("USB-CAN 适配器检测")
        self.configure(bg=PALETTE["bg"])
        self.geometry("760x470")
        self.minsize(680, 420)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._build()
        self.after(60, self.refresh)

    # ------------------------------------------------------------------ 构建
    def _build(self) -> None:
        c = PALETTE
        head = tk.Frame(self, bg=c["navy"])
        head.pack(fill="x")
        tk.Label(head, text="USB-CAN 适配器检测", font=(self.app.theme.family, 12, "bold"),
                 bg=c["navy"], fg="#FFFFFF").pack(anchor="w", padx=16, pady=(12, 2))
        tk.Label(head,
                 text="检测到设备只说明 USB 端已连接；能否收到总线数据，请点【测试连接】实测 2 秒。",
                 font=self.app.theme.f["small"], bg=c["navy"], fg="#9FB3C8").pack(
            anchor="w", padx=16, pady=(0, 12))

        body = tk.Frame(self, bg=c["bg"])
        body.pack(fill="both", expand=True, padx=14, pady=12)

        columns = ("kind", "channel", "desc", "verdict")
        self.tree = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse",
                                 height=8)
        for key, title, width, anchor in (
            ("kind", "类型", 130, "w"), ("channel", "通道", 130, "w"),
            ("desc", "描述", 210, "w"), ("verdict", "识别结果", 230, "w"),
        ):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=anchor, stretch=(key in ("desc", "verdict")))
        vsb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_buttons())
        self.tree.bind("<Double-Button-1>", lambda e: self._use())

        self.tree.tag_configure("can", background="#ECFDF5", foreground="#065F46")
        self.tree.tag_configure("maybe", background="#FFF7ED", foreground="#9A3412")
        self.tree.tag_configure("virtual", foreground=PALETTE["muted"])

        self.lbl_status = tk.Label(self, text="正在检测…", font=self.app.theme.f["small"],
                                   bg=c["bg"], fg=c["muted"], anchor="w", justify="left")
        self.lbl_status.pack(fill="x", padx=16)

        tip = tk.Label(self,
                       text="提示：CH340 / CP210x / FTDI 只是 USB 转串口芯片，很多设备都用；"
                            "必须【测试连接】看到报文才算接通。",
                       font=self.app.theme.f["small"], bg=c["bg"], fg=c["faint"],
                       anchor="w", wraplength=720, justify="left")
        tip.pack(fill="x", padx=16, pady=(2, 6))

        bar = tk.Frame(self, bg=c["card"], highlightbackground=c["border"], highlightthickness=1)
        bar.pack(fill="x", side="bottom")
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="left", padx=(12, 6), pady=8)
        self.btn_test = ttk.Button(bar, text="测试连接（2 秒）", command=self._test, state="disabled")
        self.btn_test.pack(side="left", padx=6, pady=8)
        self.btn_use = ttk.Button(bar, text="使用此设备", style="Accent.TButton",
                                  command=self._use, state="disabled")
        self.btn_use.pack(side="left", padx=6, pady=8)
        ttk.Button(bar, text="关闭", command=self._close).pack(side="right", padx=12, pady=8)

    # ------------------------------------------------------------------ 列表
    def refresh(self) -> None:
        self.lbl_status.config(text="正在检测 USB / 串口 / CAN 驱动…", fg=PALETTE["muted"])
        self.app.scan_devices(self._populate)

    def _populate(self, devices: list[Device]) -> None:
        if not self.winfo_exists():
            return
        self.devices = list(devices)
        self.tree.delete(*self.tree.get_children())
        for dev in self.devices:
            verdict = dev.note or ("已识别" if dev.likely_can else "—")
            tag = "can" if dev.likely_can else ("maybe" if dev.note else "")
            self.tree.insert("", "end", iid=f"{dev.interface}|{dev.channel}",
                             values=(dev.kind_label, dev.channel,
                                     dev.display_desc or "—", verdict), tags=(tag,))
        self.tree.insert("", "end", iid=f"{VIRTUAL_DEVICE.interface}|{VIRTUAL_DEVICE.channel}",
                         values=(VIRTUAL_DEVICE.kind_label, VIRTUAL_DEVICE.channel,
                                 VIRTUAL_DEVICE.display_desc, VIRTUAL_DEVICE.note),
                         tags=("virtual",))
        if self.devices:
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.lbl_status.config(
                text=f"检测到 {len(self.devices)} 个设备 · {time.strftime('%H:%M:%S')} · "
                     f"选择后点【测试连接】验证能否收到报文", fg=PALETTE["ok"])
        else:
            self.lbl_status.config(
                text="未检测到 USB-CAN 适配器。请检查：USB 是否插好、驱动是否安装"
                     "（设备管理器看端口）、换一个 USB 口再试。无硬件可先用下方虚拟仿真。",
                fg=PALETTE["warn"])
        self._update_buttons()

    def _selected(self) -> Optional[Device]:
        sel = self.tree.selection()
        if not sel:
            return None
        iid = sel[0]
        if iid == f"{VIRTUAL_DEVICE.interface}|{VIRTUAL_DEVICE.channel}":
            return VIRTUAL_DEVICE
        for dev in self.devices:
            if f"{dev.interface}|{dev.channel}" == iid:
                return dev
        return None

    def _update_buttons(self) -> None:
        state = "normal" if (self._selected() and not self._busy) else "disabled"
        self.btn_test.config(state=state)
        self.btn_use.config(state=state)

    # ------------------------------------------------------------------ 操作
    def _use(self) -> None:
        dev = self._selected()
        if not dev:
            return
        self.on_use(dev)
        self._close()

    def _test(self) -> None:
        dev = self._selected()
        if not dev or self._busy:
            return
        self._busy = True
        self._probe_stop.clear()
        self._update_buttons()
        self.lbl_status.config(text=f"正在监听 {dev.channel} 2 秒，请稍候…", fg=PALETTE["warn"])
        cfg = self.app.cfg
        bitrate = cfg.get_int("bitrate", 250000)
        serial_baud = cfg.get_int("serial_baud", 115200)
        self._probe_queue = queue.Queue()

        def _work():
            result = probe(dev.interface, dev.channel, bitrate, serial_baud, 2.0,
                           self._probe_stop.is_set)
            self._probe_queue.put(result)

        threading.Thread(target=_work, name="can-probe", daemon=True).start()
        self.after(80, self._poll_probe, dev)

    def _poll_probe(self, dev: Device) -> None:
        if not self.winfo_exists():
            return
        try:
            result = self._probe_queue.get_nowait()
        except queue.Empty:
            self.after(80, self._poll_probe, dev)
            return
        self._busy = False
        self._update_buttons()
        if not result.opened:
            self.lbl_status.config(text=f"{dev.channel} 打开失败：{result.error}",
                                   fg=PALETTE["danger"])
            messagebox.showerror("连接测试失败", f"{dev.channel}\n\n{result.error}", parent=self)
            return
        if result.frames > 0:
            self.lbl_status.config(text=result.message(), fg=PALETTE["ok"])
            messagebox.showinfo("连接测试", result.message(), parent=self)
        else:
            self.lbl_status.config(text=f"{dev.channel} 已打开，但没有收到报文", fg=PALETTE["warn"])
            messagebox.showwarning("没有收到报文",
                                   result.message() + "\n\n" + result.hint, parent=self)

    def _close(self) -> None:
        self._probe_stop.set()
        try:
            self.destroy()
        except tk.TclError:
            pass
