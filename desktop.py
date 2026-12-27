"""AgentLink LAN. Authorization is exclusively in this visible Tk window."""

import asyncio
import os
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import font, ttk
from tkinter.scrolledtext import ScrolledText

from agentlink import HOME, PORT
from compat import background, deadline
from details import describe
from inventory import report
from link import Network, source_for
from runner import TOOLS
from session import MODES, MODE_LABELS, Session
from details import TOOL_LABELS

BG = "#eff4f3"
WHITE = "#ffffff"
INK = "#193736"
TEXT = "#476463"
GREEN = "#006d58"
PALE = "#d9f2e8"
RED = "#a53528"
LINE = "#d3e3df"
FONT = "TkDefaultFont"
MONO = "TkFixedFont"


def styles(root):
    global FONT, MONO
    faces = set(font.families(root))
    FONT = next(
        (
            x
            for x in [
                "Microsoft YaHei UI",
                "Microsoft YaHei",
                "PingFang SC",
                "Noto Sans CJK SC",
                "WenQuanYi Micro Hei",
            ]
            if x in faces
        ),
        font.nametofont("TkDefaultFont").actual("family"),
    )
    MONO = next(
        (x for x in ["Consolas", "Menlo", "DejaVu Sans Mono"] if x in faces), FONT
    )
    root.option_add("*Font", (FONT, -14))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TNotebook", background=WHITE, borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        font=(FONT, -14),
        padding=(14, 8),
        background=BG,
        foreground=TEXT,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", PALE)],
        foreground=[("selected", GREEN)],
    )
    style.configure(
        "Treeview",
        rowheight=31,
        font=(FONT, -14),
        borderwidth=0,
        background=WHITE,
        fieldbackground=WHITE,
        foreground=INK,
    )
    style.configure(
        "Treeview.Heading", font=(FONT, -13), padding=5, background=BG, foreground=TEXT
    )
    style.map(
        "Treeview", background=[("selected", PALE)], foreground=[("selected", GREEN)]
    )


def frame(parent, bg=None, pad=0):
    return tk.Frame(parent, bg=bg or parent["bg"], padx=pad, pady=pad)


def label(parent, text, size=14, color=INK, bold=False, **kw):
    return tk.Label(
        parent,
        text=text,
        font=(FONT, -size, "bold" if bold else "normal"),
        fg=color,
        bg=parent["bg"],
        anchor="w",
        justify="left",
        **kw,
    )


def btn(parent, text, cmd, style="plain"):
    bg, fg = {"plain": (BG, INK), "go": (GREEN, WHITE), "stop": ("#ffebe5", RED)}[style]
    return tk.Button(
        parent,
        text=text,
        command=cmd,
        font=(FONT, -14, "bold"),
        bg=bg,
        fg=fg,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=LINE,
        activebackground=PALE,
        activeforeground=GREEN,
        cursor="hand2",
        padx=15,
        pady=9,
        disabledforeground="#91a6a1",
    )


def check(parent, text, var, fn=None):
    return tk.Checkbutton(
        parent,
        text=text,
        variable=var,
        command=fn,
        anchor="w",
        bg=parent["bg"],
        fg=INK,
        selectcolor=WHITE,
        activebackground=PALE,
        highlightthickness=0,
        bd=0,
        disabledforeground=TEXT,
    )


def entry(parent):
    return tk.Entry(
        parent,
        font=(FONT, -15),
        relief="flat",
        bg="#f9fbfa",
        fg=INK,
        highlightthickness=1,
        highlightbackground=LINE,
        highlightcolor=GREEN,
    )


def textview(parent, h=6):
    return ScrolledText(
        parent,
        wrap="word",
        height=h,
        width=14,
        relief="flat",
        font=(MONO, -14),
        bg="#f6f9f8",
        fg=INK,
        padx=12,
        pady=10,
        state="disabled",
        spacing3=3,
    )


def put(widget, text, add=False):
    widget.config(state="normal")
    if not add:
        widget.delete("1.0", "end")
    widget.insert("end", text + ("\n" if add else ""))
    if add:
        if int(widget.index("end-1c").split(".")[0]) > 600:
            widget.delete("1.0", "2.0")
        widget.see("end")
    widget.config(state="disabled")


def tree(parent, cols, h):
    row = frame(parent)
    row.pack(fill="both", expand=True, pady=(10, 6))
    t = ttk.Treeview(
        row,
        columns=list(range(len(cols))),
        show="headings",
        height=h,
        selectmode="browse",
    )
    for i, (title, width) in enumerate(cols):
        t.heading(i, text=title, anchor="w")
        t.column(i, width=width, minwidth=55, anchor="w")
    scroll = ttk.Scrollbar(row, command=t.yview)
    scroll.pack(side="right", fill="y")
    t.config(yscrollcommand=scroll.set)
    t.pack(fill="both", expand=True)
    return t


class Window:
    def __init__(self, root, loop):
        self.root, self.loop = root, loop
        styles(root)
        root.title("AgentLink LAN  ·  局域网协作")
        root.config(bg=BG)
        root.minsize(820, 600)
        w, h = (
            min(root.winfo_screenwidth() - 35, 970),
            min(root.winfo_screenheight() - 85, 710),
        )
        root.geometry(f"{max(w, 820)}x{max(h, 600)}")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.running = self.session = self.dialog = self.body = None
        self.closing = False
        self.mode_dialog = None
        self.mode_dialog_id = None
        self.home()
        self.tick()

    def page(self, title):
        if self.body:
            self.body.destroy()
        self.body = frame(self.root, pad=20)
        self.body.pack(fill="both", expand=True)
        bar = frame(self.body)
        bar.pack(fill="x", pady=(0, 16))
        label(bar, "AgentLink", 23, GREEN, True).pack(side="left")
        label(bar, "   /   局域网", 15, TEXT).pack(side="left")
        if self.running:
            btn(
                bar, "断开连接" if self.session else "取消并返回", self.cancel, "stop"
            ).pack(side="right", padx=(14, 0))
        label(bar, title, 14, GREEN, True).pack(side="right")
        return self.body

    def home(self, error=""):
        self.stage = "home"
        self.role = None
        base = self.page("未连接")
        area = frame(base, WHITE, 30)
        area.pack(expand=True, fill="x", padx=24)
        label(area, "这台电脑扮演什么角色？", 25, INK, True).pack(fill="x")
        label(
            area,
            "两台电脑接入同一个局域网，各自选择角色。连接前双方需核对指纹。",
            14,
            TEXT,
        ).pack(fill="x", pady=(6, 22))
        self.choices = {}
        for role, title, hint in [
            (
                "A",
                "A    控制端",
                "AI 在这台电脑上运行。查看每次调用、审核进度与结果，向本机 Agent 提问。",
            ),
            (
                "B",
                "B    被控端",
                "在这台电脑上逐条审核命令。可以关闭权限、插话，或随时停止任务。",
            ),
        ]:
            row = frame(area, BG, 16)
            row.pack(fill="x", pady=6)
            self.choices[role] = btn(row, title, lambda r=role: self.begin(r), "go")
            self.choices[role].pack(side="left", padx=(0, 22))
            label(row, hint, 14, TEXT, wraplength=500).pack(side="left")
        label(
            area,
            error[:320] if error else "无密码  ·  仅限同一局域网  ·  关闭窗口结束连接",
            13,
            RED if error else TEXT,
            wraplength=650,
        ).pack(fill="x", pady=(15, 0))

    def begin(self, role):
        if self.running:
            return
        self.role = role
        self.stage = "starting"
        self.target = self.loop.create_future()
        self.running = self.loop.create_task(self.lifecycle())
        self.page("正在准备局域网…")

    def discover(self):
        self.stage = "find"
        a = self.role == "A"
        base = self.page("A  控制端" if a else "B  被控端")
        area = frame(base, WHITE, 23)
        area.pack(fill="both", expand=True)
        label(
            area, "选择一台被控设备" if a else "等待控制端发起连接", 23, INK, True
        ).pack(fill="x")
        label(
            area,
            "本机地址    " + "   /   ".join(self.net.interfaces),
            14,
            GREEN,
            wraplength=710,
        ).pack(fill="x", pady=5)
        self.hint = label(
            area, "正在等待局域网中的其他设备响应…", 14, TEXT, wraplength=690
        )
        self.hint.pack(fill="x")
        self.devices = tree(
            area, [("设备名", 245), ("系统", 170), ("局域网地址", 200), ("状态", 95)], 5
        )
        self.last = None
        if a:
            row = frame(area)
            row.pack(fill="x", pady=(8, 0))
            btn(row, "连接选中的设备", self.select, "go").pack(side="left")
            btn(row, "按 IP 连接", lambda: self.select(True)).pack(side="right")
            self.manual = entry(row)
            self.manual.pack(side="right", ipady=6, padx=9)
            label(row, "或输入 B 的 IP", 13, TEXT).pack(side="right")
        else:
            label(
                area,
                "如 A 的列表里没有这台电脑，可把上方的本机地址告诉对方。",
                13,
                TEXT,
            ).pack(fill="x", pady=7)

    def select(self, manual=False):
        if self.stage != "find" or self.target.done():
            return
        try:
            if manual:
                host = self.manual.get().strip()
                key = None
            else:
                pick = self.devices.selection()
                if not pick or pick[0] not in self.net.peers:
                    raise ValueError("请先选择设备，或使用右下方的 IP 连接。")
                key = pick[0]
                host = self.net.peers[key][3]
            source_for(host, self.net.interfaces)
        except ValueError as e:
            self.hint.config(text=str(e), fg=RED)
            return
        self.stage = "dial"
        self.target.set_result((host, key))
        self.hint.config(text=f"正在连接 {host}…", fg=GREEN)

    def tick(self):
        if self.stage == "find":
            snap = sorted((k, *p[1:]) for k, p in self.net.peers.items())
            if snap != self.last:
                pick = self.devices.selection()
                self.devices.delete(*self.devices.get_children())
                for key, name, system, host in snap:
                    self.devices.insert(
                        "", "end", key, values=(name, system, host, "在线")
                    )
                if pick and self.devices.exists(pick[0]):
                    self.devices.selection_set(pick[0])
                self.last = snap
                self.hint.config(
                    text=self.net.warning
                    or (
                        f"发现 {len(snap)} 台在线设备"
                        if snap
                        else "正在等待局域网中的其他设备响应…"
                    ),
                    fg=TEXT,
                )
        elif self.stage == "live":
            sec = int(time.monotonic() - self.since)
            self.clock.config(text=f"加密直连  /  {sec // 60:02}:{sec % 60:02}")
        self.root.after(450, self.tick)

    async def verify(self, wire):
        self.stage = "verify"
        self.check = self.loop.create_future()
        base = self.page(self.role + "   /   等待双方确认")
        area = frame(base, WHITE, 21)
        area.pack(fill="both", expand=True)
        label(area, "请核对设备和连接指纹", 22, INK, True).pack(fill="x")
        label(area, wire.peer, 15, TEXT, wraplength=700).pack(fill="x", pady=5)
        label(area, wire.fingerprint, 24, GREEN, True).pack(fill="x", pady=(2, 10))
        label(
            area,
            "请通过当面或语音核对两边的完整指纹。设备不认识或指纹不一致时请取消。",
            14,
            RED,
            wraplength=705,
        ).pack(fill="x")
        self.share = tk.BooleanVar(self.root, True)
        self.snapshot = ""
        if self.role == "B":
            self.consent = check(
                area, "连接时分享下方清单，并允许 A 查询设备信息（可取消）", self.share
            )
            self.consent.pack(fill="x", pady=8)
            preview = textview(area, 4)
            preview.pack(fill="both", expand=True)
            put(preview, "正在本机读取系统与工具信息…")
            try:
                self.snapshot = await asyncio.wait_for(background(report), 5)
            except Exception:
                self.snapshot = "清单暂不可用，连接后可重新请求设备信息。"
            put(preview, self.snapshot)
        else:
            label(
                area,
                "连接后，Agent 可以请求在 B 上运行命令。每条命令都需要 B 单独确认。",
                14,
                TEXT,
                wraplength=600,
            ).pack(fill="x", expand=True)

        def approve():
            if not self.check.done():
                self.check.set_result(True)
                self.ok.config(state="disabled", text="已确认，等待对方…")
                if self.role == "B":
                    self.consent.config(state="disabled")

        self.ok = btn(area, "指纹一致，确认连接", approve, "go")
        self.ok.pack(fill="x", pady=(12, 0))
        async with deadline(120):
            await self.check
            await wire.send(dict(kind="confirmed"))
            if (await wire.read()).get("kind") != "confirmed":
                raise ValueError("对方未确认。")

    async def lifecycle(self):
        wire = net = None
        error = ""
        try:
            net = self.net = Network(self.role)
            await net.start()
            self.discover()
            if self.role == "A":
                host, pin = await self.target
                wire = await net.dial(host, pin)
            else:
                wire = await net.accept()
            net.close()
            await self.verify(wire)
            await Session(self, self.role, wire, wire.peer).run()
        except asyncio.CancelledError:
            pass
        except asyncio.TimeoutError:
            error = "连接、确认或心跳超时。请检查局域网、防火墙及对方窗口。"
        except (ConnectionError, asyncio.IncompleteReadError):
            error = "连接已断开。请确认两端都在使用局域网版，B 已在等待连接。"
        except Exception as exc:
            error = "连接失败。" + str(exc)
        finally:
            self.dismiss()
            if net:
                net.close()
            if wire:
                wire.close()
            self.session = self.running = None
            self.stage = "home"
            if self.closing:
                self.root.after_idle(self.root.destroy)
            else:
                self.home(error)

    def cancel(self):
        if self.running and self.stage != "ending":
            self.stage = "ending"
            self.loop.call_soon(self.running.cancel)
            self.dismiss()

    def close(self):
        self.closing = True
        if self.running:
            self.cancel()
        else:
            self.root.destroy()

    def ready(self, s):
        self.session = s
        self.mode_dialog = None
        self.mode_dialog_id = None
        self.stage = "live"
        self.since = time.monotonic()
        b = s.role == "B"
        area = self.page(("B  被控端" if b else "A  控制端") + "   /   已连接")
        line = frame(area)
        line.pack(fill="x", pady=(0, 12))
        self.clock = label(line, "局域网加密直连", 13, GREEN)
        self.clock.pack(side="right")
        label(line, s.peer, 15, INK, True, wraplength=610).pack(side="left")
        label(
            area,
            "断开时会尝试停止任务。已经产生的更改无法自动撤销，记录仅在当前连接内可见。",
            13,
            TEXT,
        ).pack(side="bottom", fill="x", pady=(10, 0))
        side = frame(area, WHITE, 14)
        side.pack(side="left", fill="y", padx=(0, 12))
        side.config(width=245)
        side.pack_propagate(False)
        label(side, "当前调用", 13, TEXT).pack(fill="x")
        self.now = label(side, "等待 Agent 调用", 16, INK, True)
        self.now.pack(fill="x", pady=5)
        self.stopbtn = btn(side, "停止当前任务", s.stop, "stop")
        self.stopbtn.config(state="disabled")
        self.stopbtn.pack(fill="x", pady=(0, 14))
        label(side, "本机授权" if b else "B 端授权", 15, INK, True).pack(
            fill="x", pady=4
        )
        self.grants = {}
        for k, title in TOOLS.items():
            v = self.grants[k] = tk.BooleanVar(self.root, s.grants[k])
            cb = check(
                side,
                title,
                v,
                lambda key=k, val=v: s.change(key, val.get()),
            )
            if not b:
                cb.config(state="disabled")
            cb.pack(fill="x", pady=1)

        # 三档权限单选（默认完全，本机人类可直接点击切换）
        label(side, "权限档位（默认完全）", 13, INK, True).pack(fill="x", pady=(8, 2))
        self.mode_var = tk.StringVar(self.root, s.mode)
        for m, desc in (
            ("readonly", "只读（免确认，禁命令）"),
            ("confirm", "确认（命令需确认）"),
            ("full", "完全（直接执行）"),
        ):
            rb = tk.Radiobutton(
                side,
                text=desc,
                value=m,
                variable=self.mode_var,
                command=lambda v=m: s.set_mode(v),
                anchor="w",
                bg=WHITE,
                fg=INK,
                selectcolor=WHITE,
                activebackground=PALE,
                highlightthickness=0,
                bd=0,
            )
            rb.pack(fill="x", pady=1)
        self.peer_mode_label = label(
            side,
            "对方权限档位：" + MODE_LABELS.get(s.peer_mode, s.peer_mode),
            12,
            TEXT,
            wraplength=205,
        )
        self.peer_mode_label.pack(fill="x", pady=(2, 0))
        self.permissions_label = label(side, "", 11, GREEN, wraplength=205)
        self.permissions_label.pack(fill="x")
        s._refresh_mode_labels()
        s.mode_var_init = True
        lower = frame(side)
        lower.pack(side="bottom", fill="x", pady=(8, 0))
        label(lower, "给 A 插话" if b else "问本机 Agent", 15, INK, True).pack(fill="x")
        self.context = label(lower, "当前会话", 12, TEXT)
        self.context.pack(fill="x", pady=3)
        self.text = entry(lower)
        self.text.pack(fill="x", ipady=6, pady=4)
        self.text.bind("<Return>", lambda event: self.speak())
        self.later = tk.BooleanVar(self.root, False)
        if b:
            self.laterbtn = check(lower, "随当前结果一起返回", self.later)
            self.laterbtn.config(state="disabled")
            self.laterbtn.pack(fill="x", pady=2)
        self.notehint = label(
            lower,
            "默认立即发送" if b else "空闲时等 Agent 下次读取",
            12,
            TEXT,
            wraplength=202,
        )
        self.notehint.pack(fill="x", pady=4)
        self.sendbtn = btn(lower, "插话" if b else "发送提问", self.speak, "go")
        self.sendbtn.pack(fill="x")
        main = frame(area, WHITE, 12)
        main.pack(side="left", fill="both", expand=True)
        self.tabs = ttk.Notebook(main)
        self.tabs.pack(fill="both", expand=True)
        panel = frame(self.tabs, WHITE)
        self.tabs.add(panel, text="工具调用")
        self.calls = tree(
            panel, [("时间", 83), ("工具", 98), ("状态", 128), ("任务 ID", 135)], 4
        )
        self.calls.bind("<<TreeviewSelect>>", self.detail)
        self.detailbox = textview(panel, 6)
        self.detailbox.pack(fill="both", expand=True)
        put(self.detailbox, "选择一条调用，查看命令、授权进度和执行结果。")

        def tab(title):
            pane = frame(self.tabs, WHITE, 5)
            self.tabs.add(pane, text=title)
            w = textview(pane)
            w.pack(fill="both", expand=True)
            return w

        self.summary = tab("设备清单")
        self.logs = tab("会话日志")
        self.messages = tab("插话记录" if b else "消息与答复")
        put(
            self.summary,
            ("本机分享给 A 的内容" if b else "B 设备环境") + "\n\n" + s.summary,
        )
        self.tabs.select(1)
        self.log("已建立局域网会话  ·  " + s.peer)
        self.permissions(s.grants)

    def permissions(self, grants):
        for name, val in grants.items():
            self.grants[name].set(val)
        self.log(
            "授权工具  ·  " + ("、".join(TOOLS[k] for k in grants if grants[k]) or "无")
        )

    def speak(self):
        try:
            if not self.session or self.session.closed:
                raise ValueError("会话未连接或已断开")
            if self.role == "B":
                self.session.note(self.text.get(), self.later.get())
                tip = "消息已附加到结果" if self.later.get() else "已发向 A"
            else:
                selected = self.calls.selection()
                self.session.ask(selected[0] if selected else None, self.text.get())
                tip = "已排队，等本机 Agent 读取"
            self.text.delete(0, "end")
            self.notehint.config(text=tip, fg=GREEN)
        except ValueError as exc:
            self.notehint.config(text=str(exc), fg=RED)

    def log(self, msg):
        line = time.strftime("%H:%M:%S") + "    " + msg
        put(self.logs, line, True)
        if msg.startswith(
            (
                "B 插话",
                "B 随结果插话",
                "立即发出",
                "随结果发送",
                "本机提问",
                "Agent 答复",
            )
        ):
            put(self.messages, line, True)
            if self.role == "A":
                self.tabs.select(3)

    def detail(self, event=None):
        ids = self.calls.selection()
        if ids and self.session and ids[0] in self.session.calls:
            put(self.detailbox, describe(self.session.calls[ids[0]]))
            if self.role == "A":
                self.context.config(text="关联任务  " + ids[0])

    def record(self, c):
        job = c["id"]
        name = TOOL_LABELS.get(c["spec"]["tool"], c["spec"]["tool"])
        state = "失败" if c.get("result", {}).get("error") else c["state"]
        if not self.calls.exists(job):
            self.calls.insert("", 0, job)
            self.calls.selection_set(job)
            self.calls.see(job)
            self.tabs.select(0)
            if len(self.calls.get_children()) > 100:
                self.calls.delete(self.calls.get_children()[-1])
        self.calls.item(job, values=(c["time"], name, state, job))
        if c.get("approved") and state == "执行中":
            self.log("B 已批准命令  ·  " + job)
        self.log(name + "   /   " + state + "   /   " + job)
        self.detail()
        active = self.session.active is not None
        self.stopbtn.config(state="normal" if active else "disabled")
        self.now.config(text=name + " · " + state if active else "等待 Agent 调用")
        if self.role == "B":
            self.context.config(text="任务  " + job if active else "当前会话")
            self.laterbtn.config(
                state="normal"
                if active and self.session.active.get("spec", {}).get("tool") != "mode_request"
                else "disabled"
            )
            if not active:
                self.later.set(False)
                self.dismiss()

    def dismiss(self):
        if self.dialog:
            self.dialog.destroy()
            self.dialog = None
        self.close_mode_dialog()

    def close_mode_dialog(self, jid=None):
        if self.mode_dialog is not None:
            if jid is None or jid == self.mode_dialog_id:
                try:
                    self.mode_dialog.destroy()
                except tk.TclError:
                    pass
                self.mode_dialog = None
                self.mode_dialog_id = None

    def permission_request(self, jid, target_label, mode, reason):
        """AI 权限审批申请弹窗：确认 / 拒绝 / 自定义文本。"""
        if self.mode_dialog is not None:
            self.close_mode_dialog()
        self.root.deiconify()
        dlg = self.mode_dialog = tk.Toplevel(self.root)
        self.mode_dialog_id = jid
        dlg.title("AgentLink LAN   /   权限审批申请")
        dlg.geometry("680x510")
        dlg.minsize(560, 420)
        dlg.transient(self.root)
        dlg.config(bg=WHITE)
        area = frame(dlg, WHITE, 17)
        area.pack(fill="both", expand=True)
        label(
            area,
            "AI 向你发起了一条权限审批申请",
            20,
            INK,
            True,
            wraplength=620,
        ).pack(fill="x")
        label(
            area,
            f"申请切换到：{MODE_LABELS.get(mode, mode)}（目标：{target_label}）",
            15,
            GREEN,
            True,
            wraplength=620,
        ).pack(fill="x", pady=(8, 2))
        label(area, "原因：" + reason, 14, INK, wraplength=620).pack(
            fill="x", pady=(4, 8)
        )
        label(
            area,
            "请核对申请原因。点「确认」立即切换到申请档位；点「拒绝」保持当前档位；"
            "或在下方输入一段自定义文本后点「发送自定义文本」（同样视为不直接切换，文本会回给 AI 参考）。",
            12,
            TEXT,
            wraplength=620,
        ).pack(fill="x", pady=(0, 6))
        custom = entry(area)
        custom.pack(fill="x", ipady=6, pady=(2, 8))
        tip = label(area, "", 12, RED, wraplength=620)
        tip.pack(fill="x")

        def submit(choice):
            try:
                self.session.decide_mode_request(jid, choice, custom.get())
                self.close_mode_dialog(jid)
            except ValueError as exc:
                tip.config(text=str(exc))

        row = frame(area)
        row.pack(fill="x", pady=(4, 0))
        btn(row, "确认", lambda: submit("approve"), "go").pack(side="left", padx=(0, 10))
        btn(row, "拒绝", lambda: submit("deny"), "stop").pack(side="left", padx=(0, 10))
        btn(row, "发送自定义文本", lambda: submit("custom"), "plain").pack(side="left")
        dlg.protocol("WM_DELETE_WINDOW", lambda: submit("deny"))
        dlg.lift()

    def a_review(self, c):
        """A 端为「确认」档时，本机人类确认 AI 发出的 exec 命令。"""
        self.root.deiconify()
        dlg = self.dialog = tk.Toplevel(self.root)
        dlg.title("AgentLink LAN   /   本机命令确认")
        dlg.geometry("680x445")
        dlg.minsize(530, 360)
        dlg.transient(self.root)
        dlg.config(bg=WHITE)
        area = frame(dlg, WHITE, 17)
        area.pack(fill="both", expand=True)
        label(area, "本机权限档位为「确认」，是否允许 AI 发出这条命令？", 18, INK, True, wraplength=620).pack(fill="x")
        label(
            area,
            "命令将发送到 B 端（若 B 端档位不是完全/只读规则放行，还可能需要 B 再次确认）。",
            12,
            TEXT,
            wraplength=620,
        ).pack(fill="x", pady=6)
        pane = textview(area)
        pane.pack(fill="both", expand=True)
        put(pane, describe(c))

        def finish(ok):
            self.session.a_decide(ok)
            self.dismiss()

        btn(area, "拒绝本次命令", lambda: finish(False), "stop").pack(
            side="left", pady=8
        )
        btn(area, "允许发出", lambda: finish(True), "go").pack(
            side="right", pady=8
        )
        dlg.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        dlg.lift()

    def review(self, c):
        self.root.deiconify()
        dlg = self.dialog = tk.Toplevel(self.root)
        dlg.title("AgentLink LAN   /   审核命令")
        dlg.geometry("680x445")
        dlg.minsize(530, 360)
        dlg.transient(self.root)
        dlg.config(bg=WHITE)
        area = frame(dlg, WHITE, 17)
        area.pack(fill="both", expand=True)
        label(area, "允许在本机执行这条命令吗？", 20, INK, True).pack(fill="x")
        label(
            area,
            "命令使用你当前账户的权限，可以读写文件、访问网络。请核对完整内容，不理解时请拒绝。",
            14,
            RED,
            wraplength=610,
        ).pack(fill="x", pady=7)
        pane = textview(area)
        pane.pack(fill="both", expand=True)
        put(pane, describe(c))

        def finish(ok):
            self.session.decide(
                ok
                and self.reviewed.get()
                and self.root.winfo_viewable()
                and dlg.winfo_viewable()
            )
            self.dismiss()

        self.reviewed = tk.BooleanVar(self.root, False)
        self.checkbtn = check(
            area,
            "我已核对命令和目录，仅允许本次执行",
            self.reviewed,
            lambda: self.approve.config(
                state="normal" if self.reviewed.get() else "disabled"
            ),
        )
        self.checkbtn.pack(fill="x", pady=9)
        self.deny = btn(area, "拒绝", lambda: finish(False), "stop")
        self.deny.pack(side="left")
        self.approve = btn(area, "允许执行一次", lambda: finish(True), "go")
        self.approve.config(state="disabled")
        self.approve.pack(side="right")
        dlg.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        dlg.bind("<Escape>", lambda e: finish(False))
        dlg.lift()


def lock_window():
    handle = open(HOME / "window.lock", "a+b")
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return handle


def main():
    HOME.mkdir(mode=0o700, exist_ok=True)
    flag = Path(sys.argv[1]) if len(sys.argv) == 2 else None

    def notify(msg):
        if (
            flag
            and flag.parent.parent == HOME
            and flag.name == "ready"
            and flag.parent.exists()
        ):
            try:
                flag.write_text(msg, encoding="utf8")
            except OSError:
                pass
        if sys.stdout:
            print(msg, flush=True)

    try:
        lock = lock_window()
    except OSError:
        notify("已有局域网版窗口，请切换到该窗口。")
        return 1
    try:
        root = tk.Tk()
    except tk.TclError:
        notify("需要可见的 Tk 桌面，无法启动窗口。")
        return 1
    if font.Font(root=root, size=14).measure("局域网") <= 0:
        notify(
            "Chinese text unavailable. Install Tk with font support and a Chinese font."
        )
        root.destroy()
        return 1
    PORT.unlink(missing_ok=True)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    win = Window(root, loop)
    root.deiconify()
    root.lift()

    def visible():
        if root.winfo_viewable():
            notify("ok")
        else:
            root.after(50, visible)

    def pump():
        loop.call_soon(loop.stop)
        loop.run_forever()
        root.after(12, pump)

    root.after(60, visible)
    root.after(12, pump)
    root.mainloop()
    if win.running:
        win.running.cancel()
        loop.run_until_complete(asyncio.gather(win.running, return_exceptions=True))
    loop.run_until_complete(loop.shutdown_asyncgens())
    loop.close()
    lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
