#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图书馆抢座面板（图形界面·竖向布局）

- 勾选自习室，只在勾选的里面抢；"全选"只勾开放中的房间
- 只勾一个时显示座位图（鼠标滚轮上下滚动），可直接点绿格子选座
- 勾多个时显示各房间空位数
- 等待空位间隔可调，抢到弹窗响铃

用法：双击 抢座面板.bat，或 python gui.py
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import socket
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox, ttk

import paths
import sniper
import winproxy
from autocapture import AutoCapture

BASE = paths.APP_DIR

BG = "#eef2f7"
CARD = "#ffffff"
GREEN = "#2e7d32"
RED = "#c62828"

COLORS = {1: "#43a047", 2: "#1e88e5", 3: "#ef5350", 4: "#fb8c00"}
GREY = "#bdbdbd"
STATUS_TEXT = {1: "可选", 2: "已预约", 3: "使用中", 4: "暂离"}

PREF_ITEMS = [("edge", "靠边"), ("pair", "双人座"),
              ("socket_right", "右手插座"), ("socket_left", "左手插座")]
PREF_LABEL = dict(PREF_ITEMS)


def annotate_seats(seats):
    """给座位标上 _edge（每排连续座位的两端）和 _pair（两连座）。"""
    rows = {}
    for s in seats:
        if s.get("type") == 1:
            rows.setdefault(s.get("y"), []).append(s)
    for row in rows.values():
        row.sort(key=lambda s: s.get("x") or 0)
        run = []

        def emit(block):
            n = len(block)
            for i, seat in enumerate(block):
                seat["_edge"] = (i == 0 or i == n - 1)
                seat["_pair"] = (n == 2)

        for seat in row:
            if run and (seat.get("x") or 0) - (run[-1].get("x") or 0) > 1:
                emit(run)
                run = []
            run.append(seat)
        emit(run)
    return seats


def seat_parity(seat):
    """座位号的奇偶：奇数=插座在右手边，偶数=左手边。"""
    name = str(seat.get("name") or "")
    if not name.isdigit():
        return None
    return int(name) % 2


RESERVE_MUTATION = (
    "mutation reserueSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {\n"
    " userAuth {\n  reserve {\n   reserueSeat(\n    libId: $libId\n    seatKey: $seatKey\n"
    "    captchaCode: $captchaCode\n    captcha: $captcha\n   )\n  }\n }\n}"
)


def build_reserve_template(layout_tpl):
    """用 layout 那条请求的 header/cookie 拼出预约请求（语句固定）。"""
    body = json.dumps({
        "operationName": "reserueSeat",
        "query": RESERVE_MUTATION,
        "variables": {"libId": 0, "seatKey": "", "captchaCode": "", "captcha": ""},
    }, ensure_ascii=False, separators=(",", ":"))
    return sniper.Template("POST", layout_tpl.url, dict(layout_tpl.headers), body)


def match_pref(seat, prefs, reversed_socket=False):
    """多选偏好取交集，例如 靠边 + 右手插座 要同时满足。"""
    prefs = list(prefs or [])
    if "socket_right" in prefs and "socket_left" in prefs:
        prefs = [x for x in prefs if not x.startswith("socket")]
    for key in prefs:
        if key == "edge" and not seat.get("_edge"):
            return False
        if key == "pair" and not seat.get("_pair"):
            return False
        if key in ("socket_right", "socket_left"):
            parity = seat_parity(seat)
            if parity is None:
                return False
            right = (parity == 1)
            if reversed_socket:
                right = not right
            if key == "socket_right" and not right:
                return False
            if key == "socket_left" and right:
                return False
    return True
CELL = 15           # 座位图固定格子大小，靠滚动查看


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("东农 · 图书馆抢座面板")
        self.root.geometry("620x600")
        self.root.minsize(540, 520)
        self.root.configure(bg=BG)

        self.cfg = self.load_cfg()
        try:
            self.layout_tpl = self.load_curl(
                self.cfg.get("layout_curl_file", "layout.curl"))
        except FileNotFoundError:
            self.layout_tpl = None
        # 预约请求的语句是固定的，直接用 layout 的 header/cookie 拼，
        # 以后换账号只要重抓 layout.curl 这一条
        if self.layout_tpl is not None:
            self.reserve_tpl = build_reserve_template(self.layout_tpl)
            self.layout_query = json.loads(self.layout_tpl.body)["query"]
            self.expire_at = self.read_expiry(self.layout_tpl)
        else:
            self.reserve_tpl = None
            self.layout_query = None
            self.expire_at = None
        self.user_id = (self.read_claims(self.layout_tpl).get("userId")
                        if self.layout_tpl is not None else None)

        self.rooms: list[dict] = []
        self.room_check: dict[int, tk.BooleanVar] = {}
        self.seats: list[dict] = []
        self.lib_id = self.cfg.get("lib_id")
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.queue: queue.Queue = queue.Queue()
        self.active_session = None
        self.capture = None
        self.grid = (0, 0, CELL, CELL)
        self.offset = (8, 10)
        self._resize_job = None
        self.summary: dict = {}
        self.reversed_rooms = set(self.cfg.get("socket_reversed", [126549]))
        self.last_free: dict = {}

        self.log_path = os.path.join(BASE, "logs", f"gui-{datetime.now():%Y%m%d}.log")
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)

        self.setup_style()
        self.build_ui()
        self._fit_window()
        self._fix_leftover_proxy()
        self.root.after(100, self.drain)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        threading.Thread(target=self.fetch_rooms, daemon=True).start()

    # ---------------- 基础 ----------------
    def load_cfg(self) -> dict:
        path = os.path.join(BASE, "config.json")
        if not os.path.exists(path):
            example = os.path.join(BASE, "config.example.json")
            if os.path.exists(example):
                with open(example, "r", encoding="utf-8-sig") as fh:
                    data = json.load(fh)
            else:
                data = {}
            data.setdefault("layout_curl_file", "layout.curl")
            data.setdefault("watch", {"interval_ms": 3000, "duration_min": 30})
            data.setdefault("detect", {})
            data.setdefault("log_dir", "logs")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)

    def load_curl(self, name: str) -> sniper.Template:
        path = name if os.path.isabs(name) else os.path.join(BASE, name)
        with open(path, "r", encoding="utf-8-sig") as fh:
            return sniper.parse_curl(fh.read())

    @staticmethod
    def read_claims(tpl):
        cookie = next((v for k, v in tpl.headers.items() if k.lower() == "cookie"), "")
        m = re.search(r"Authorization=([A-Za-z0-9_\-\.]+)", cookie)
        if not m:
            return {}
        try:
            payload = m.group(1).split(".")[1]
            payload += "=" * (-len(payload) % 4)
            return json.loads(base64.urlsafe_b64decode(payload))
        except Exception:
            return {}

    @staticmethod
    def read_expiry(tpl):
        cookie = next((v for k, v in tpl.headers.items() if k.lower() == "cookie"), "")
        m = re.search(r"Authorization=([A-Za-z0-9_\-\.]+)", cookie)
        if not m:
            return None
        try:
            payload = m.group(1).split(".")[1]
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(payload))
            return int(data.get("expireAt") or 0) or None
        except Exception:
            return None

    def update_expiry_label(self):
        if not self.layout_tpl:
            self.exp_label.config(text="还没有登录态：点“自动抓包”或“导入请求”", fg=RED)
            return
        if not self.expire_at:
            self.exp_label.config(text="", fg="#8290a3")
            return
        left = self.expire_at - time.time()
        when = datetime.fromtimestamp(self.expire_at).strftime("%m-%d %H:%M")
        uid = f" · 用户 {self.user_id}" if self.user_id else ""
        if left <= 0:
            self.exp_label.config(text=f"登录已过期（{when}）{uid}，请重新抓包", fg=RED)
        elif left < 3600:
            self.exp_label.config(text=f"登录有效至 {when}（剩 {left/60:.0f} 分钟）{uid}", fg="#e08b00")
        else:
            self.exp_label.config(text=f"登录有效至 {when}{uid}", fg="#2e7d32")

    def setup_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        ui = ("Microsoft YaHei UI", 10)
        style.configure(".", background=BG, font=ui)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground="#333")
        style.configure("Title.TLabel", background=BG, foreground="#1f2d3d",
                        font=("Microsoft YaHei UI", 15, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground="#8290a3",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Hint.TLabel", background=BG, foreground="#98a2b3",
                        font=("Microsoft YaHei UI", 8))
        style.configure("Status.TLabel", background=BG, foreground="#344054",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Start.TButton", background=GREEN, foreground="white",
                        borderwidth=0, padding=(14, 8),
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Start.TButton",
                  background=[("active", "#256428"), ("disabled", "#9ccc9f")])
        style.configure("Stop.TButton", background=RED, foreground="white",
                        borderwidth=0, padding=(14, 8),
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Stop.TButton",
                  background=[("active", "#9f1f1f"), ("disabled", "#e6a5a5")])
        style.configure("Ghost.TButton", background="#dfe6f0", foreground="#33415c",
                        borderwidth=0, padding=(9, 4))
        style.map("Ghost.TButton", background=[("active", "#cfd9e8")])
        style.configure("TEntry", padding=4)
        style.configure("TSpinbox", padding=4)

    # ---------------- 界面（竖向） ----------------
    def build_ui(self):
        head = ttk.Frame(self.root, padding=(16, 12, 16, 2))
        head.pack(fill="x")
        ttk.Label(head, text="东农 · 图书馆抢座面板", style="Title.TLabel").pack(side="left")
        ttk.Button(head, text="刷新", style="Ghost.TButton",
                   command=self.refresh_rooms).pack(side="right")
        ttk.Button(head, text="导入请求", style="Ghost.TButton",
                   command=self.import_request).pack(side="right", padx=(0, 8))
        self.capture_btn = ttk.Button(head, text="自动抓包", style="Ghost.TButton",
                                      command=self.start_auto_capture)
        self.capture_btn.pack(side="right", padx=(0, 8))

        sub = ttk.Frame(self.root, padding=(16, 0, 16, 6))
        sub.pack(fill="x")
        self.exp_label = tk.Label(sub, text="", bg=BG, fg="#8290a3",
                                  font=("Microsoft YaHei UI", 9))
        self.exp_label.pack(side="left")
        ttk.Button(sub, text="清理并退出", style="Ghost.TButton",
                   command=self.cleanup_and_exit).pack(side="right")
        self.update_expiry_label()

        # --- 房间 ---
        card1 = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                         highlightbackground="#dde3ec")
        card1.pack(fill="x", padx=16, pady=(0, 8))

        bar = tk.Frame(card1, bg=CARD, padx=12, pady=8)
        bar.pack(fill="x")
        tk.Label(bar, text="自习室", bg=CARD,
                 font=("Microsoft YaHei UI", 10, "bold"), fg="#1f2d3d").pack(side="left")
        ttk.Button(bar, text="全选", style="Ghost.TButton",
                   command=lambda: self.set_all(True)).pack(side="left", padx=(10, 4))
        ttk.Button(bar, text="全不选", style="Ghost.TButton",
                   command=lambda: self.set_all(False)).pack(side="left")

        self.room_area = tk.Frame(card1, bg=CARD, padx=12, pady=4)
        self.room_area.pack(fill="x")

        # --- 参数 ---
        card2 = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                         highlightbackground="#dde3ec")
        card2.pack(fill="x", padx=16, pady=(0, 8))

        r1 = tk.Frame(card2, bg=CARD, padx=12, pady=8)
        r1.pack(fill="x")
        tk.Label(r1, text="座位号", bg=CARD, width=7, anchor="w").pack(side="left")
        self.seat_entry = ttk.Entry(r1, width=22)
        self.seat_entry.pack(side="left", padx=(4, 6))
        tk.Label(r1, text="留空=任意空位，多个用逗号分隔", bg=CARD,
                 fg="#98a2b3").pack(side="left")

        rp = tk.Frame(card2, bg=CARD, padx=12, pady=2)
        rp.pack(fill="x")
        tk.Label(rp, text="座位偏好", bg=CARD, width=7, anchor="w").pack(side="left")
        self.pref_vars = {}
        for key, label in PREF_ITEMS:
            var = tk.BooleanVar(value=False)
            self.pref_vars[key] = var
            tk.Checkbutton(rp, text=label, variable=var, bg=CARD,
                           activebackground=CARD, selectcolor="#ffffff",
                           fg="#344054", command=self.on_pref_change).pack(
                side="left", padx=(0, 12))

        r2 = tk.Frame(card2, bg=CARD, padx=12, pady=4)
        r2.pack(fill="x")
        tk.Label(r2, text="间隔", bg=CARD, width=7, anchor="w").pack(side="left")
        self.interval_var = tk.StringVar(
            value=str(int(self.cfg.get("watch", {}).get("interval_ms", 3000) / 1000)))
        ttk.Spinbox(r2, from_=0.5, to=30, increment=0.5,
                    textvariable=self.interval_var, width=5).pack(side="left", padx=(4, 2))
        tk.Label(r2, text="秒", bg=CARD, fg="#98a2b3").pack(side="left", padx=(0, 14))
        tk.Label(r2, text="等待", bg=CARD).pack(side="left")
        self.minutes_var = tk.StringVar(
            value=str(int(self.cfg.get("watch", {}).get("duration_min", 30))))
        ttk.Spinbox(r2, from_=1, to=240, textvariable=self.minutes_var,
                    width=5).pack(side="left", padx=(4, 2))
        tk.Label(r2, text="分钟", bg=CARD, fg="#98a2b3").pack(side="left")

        r3 = tk.Frame(card2, bg=CARD, padx=12, pady=10)
        r3.pack(fill="x")
        self.start_btn = ttk.Button(r3, text="开始等待空位", style="Start.TButton",
                                    command=self.start)
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.stop_btn = ttk.Button(r3, text="停止", style="Stop.TButton",
                                   command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")

        # --- 座位图 / 概览 ---
        mid = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                       highlightbackground="#dde3ec")
        mid.pack(fill="both", expand=False, padx=16, pady=(0, 6))

        mid.grid_rowconfigure(0, weight=1)
        mid.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(mid, background=CARD, highlightthickness=0, height=245)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=(6, 0))
        self.vbar = ttk.Scrollbar(mid, orient="vertical", command=self.canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns", pady=(6, 0), padx=(0, 2))
        self.hbar = ttk.Scrollbar(mid, orient="horizontal", command=self.canvas.xview)
        self.hbar.grid(row=1, column=0, sticky="ew", padx=(6, 0), pady=(0, 2))
        self.canvas.configure(yscrollcommand=self.vbar.set,
                              xscrollcommand=self.hbar.set)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Motion>", self.on_hover)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<Configure>", self.on_canvas_resize)

        legend = ttk.Frame(self.root, padding=(16, 2))
        legend.pack(fill="x")
        for status in (1, 2, 3, 4):
            row = tk.Frame(legend, bg=BG)
            row.pack(side="left", padx=(0, 16))
            tk.Label(row, bg=COLORS[status], width=2, height=1).pack(side="left")
            tk.Label(row, text=" " + STATUS_TEXT[status], bg=BG,
                     fg="#475467").pack(side="left")

        foot = ttk.Frame(self.root, padding=(16, 4))
        foot.pack(fill="x")
        self.dot = tk.Label(foot, text="●", fg="#98a2b3", bg=BG,
                            font=("Microsoft YaHei UI", 11))
        self.dot.pack(side="left")
        self.status_var = tk.StringVar(value="准备就绪，正在读取自习室列表…")
        ttk.Label(foot, textvariable=self.status_var, style="Status.TLabel",
                  padding=(4, 0)).pack(side="left")

        log_wrap = ttk.Frame(self.root, padding=(16, 0, 16, 20))
        log_wrap.pack(fill="x")
        mono = tkfont.Font(family="Consolas", size=9)
        self.log_box = tk.Text(log_wrap, height=6, state="disabled", bg="#101828",
                               fg="#d0d5dd", insertbackground="#d0d5dd",
                               relief="flat", font=mono, padx=10, pady=6)
        self.log_scroll = ttk.Scrollbar(log_wrap, orient="vertical",
                                        command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=self.log_scroll.set)
        self.log_scroll.pack(side="right", fill="y")
        self.log_box.pack(side="left", fill="x", expand=True)

    def on_wheel(self, event):
        step = -3 if event.delta > 0 else 3
        self.canvas.yview_scroll(step, "units")

    # ---------------- 房间选择 ----------------
    def apply_rooms(self, rooms):
        self.rooms = rooms
        if not rooms and not self.layout_tpl:
            self.status_var.set("还没有登录态：点“自动抓包”")
            return
        if not rooms:
            if self.expire_at and time.time() > self.expire_at:
                self.status_var.set("登录已过期：在微信里重新进一次选座，重抓两条请求")
            else:
                self.status_var.set("读取自习室失败，点右上角“刷新”重试")
            return
        old = {rid: var.get() for rid, var in self.room_check.items()}
        first_load = not old
        for w in self.room_area.winfo_children():
            w.destroy()
        for c in range(3):
            self.room_area.grid_columnconfigure(c, weight=1, uniform="room")
        self.room_check = {}
        for i, room in enumerate(rooms):
            if first_load:
                # 第一次打开：默认勾上所有开放中的自习室
                default = room["open"]
            else:
                default = old.get(room["id"], room["open"])
            var = tk.BooleanVar(value=default)
            label = f"{room['name']} {room['seats']}座" + ("" if room["open"] else " 关")
            tk.Checkbutton(self.room_area, text=label, variable=var,
                           bg=CARD, activebackground=CARD, anchor="w",
                           selectcolor="#ffffff",
                           fg="#344054" if room["open"] else "#b0b7c3",
                           command=self.on_selection_change).grid(
                row=i // 3, column=i % 3, sticky="w", padx=(0, 6), pady=1)
            self.room_check[room["id"]] = var
        self.log(f"共 {len(rooms)} 个自习室，"
                 f"{sum(1 for r in rooms if r['open'])} 个开放")
        self._fit_window()
        self.on_selection_change()

    def set_all(self, value: bool):
        """全选只勾选开放中的房间。"""
        for room in self.rooms:
            var = self.room_check.get(room["id"])
            if var is not None:
                var.set(value and room["open"])
        self.on_selection_change()

    def selected_rooms(self) -> list[dict]:
        return [r for r in self.rooms
                if self.room_check.get(r["id"]) and self.room_check[r["id"]].get()]

    def on_selection_change(self):
        rooms = self.selected_rooms()
        if len(rooms) == 1:
            self.lib_id = rooms[0]["id"]
            threading.Thread(target=self.load_seats_once,
                             args=(self.lib_id,), daemon=True).start()
        else:
            self.seats = []
            self.canvas.delete("all")
            self.canvas.yview_moveto(0)
            self.canvas.configure(scrollregion=(0, 0, 1, 1))
            self.draw_placeholder()
            self.status_var.set("")

    def draw_placeholder(self):
        self.hbar.grid_remove()

    def load_seats_once(self, lib_id):
        try:
            self.queue.put(("seats", self.fetch_seats(lib_id)))
        except Exception as exc:
            self.queue.put(("log", f"读座位图失败：{exc}"))

    # ---------------- 网络 ----------------
    def build_layout_body(self, lib_id=None) -> str:
        variables = {"libType": 0} if lib_id is None else {"libId": lib_id, "libType": 0}
        return json.dumps({"operationName": "libLayout", "query": self.layout_query,
                           "variables": variables},
                          ensure_ascii=False, separators=(",", ":"))

    def fetch_rooms(self):
        if not self.layout_tpl:
            self.queue.put(("log", "还没有登录态：点“自动抓包”或“导入请求”"))
            self.queue.put(("rooms", []))
            return
        try:
            session = sniper.Session(self.layout_tpl, timeout=10)
            status, _h, text = session.send(body=self.build_layout_body())
            session.close()
            obj = json.loads(text)
            libs = (((obj.get("data") or {}).get("userAuth") or {})
                    .get("reserve") or {}).get("libs") or []
            if not libs:
                errs = obj.get("errors")
                msg = ""
                if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                    msg = str(errs[0].get("msg") or errs[0].get("code") or "")
                self.queue.put(("log", f"读取自习室失败：{msg or '返回里没有 libs'}"))
                self.exp_label.config(text="登录已过期，请重新抓包", fg=RED)
                self.queue.put(("rooms", []))
                return
            rooms = [{"id": lib.get("lib_id"), "name": lib.get("lib_name"),
                      "floor": lib.get("lib_floor"),
                      "seats": (lib.get("lib_layout") or {}).get("seats_total") or 0,
                      "open": bool(lib.get("is_open"))} for lib in libs]
            self.queue.put(("rooms", rooms))
        except Exception as exc:
            self.queue.put(("log", f"读取自习室列表失败：{exc}"))
            self.queue.put(("rooms", []))

    def fetch_seats(self, lib_id) -> list[dict]:
        if not self.layout_tpl:
            return []
        session = sniper.Session(self.layout_tpl, timeout=6)
        self.active_session = session
        try:
            status, _h, text = session.send(body=self.build_layout_body(lib_id))
            obj = json.loads(text)
            libs = (((obj.get("data") or {}).get("userAuth") or {})
                    .get("reserve") or {}).get("libs") or []
            if not libs:
                return []
            seats = (libs[0].get("lib_layout") or {}).get("seats") or []
            return annotate_seats(seats)
        finally:
            if self.active_session is session:
                self.active_session = None
            session.close()

    def do_reserve(self, lib_id, seat_key):
        session = sniper.Session(self.reserve_tpl, timeout=6)
        self.active_session = session
        try:
            body = sniper.build_body(self.reserve_tpl, {
                "variables": {"libId": lib_id, "seatKey": seat_key}})
            status, _h, text = session.send(body=body)
            ok, why, kind = sniper.classify(text, status, self.cfg.get("detect") or {})
            return ok, kind, why
        finally:
            if self.active_session is session:
                self.active_session = None
            session.close()

    # ---------------- 交互 ----------------
    def current_prefs(self):
        return [k for k, v in self.pref_vars.items() if v.get()]

    def on_pref_change(self, _event=None):
        if len(self.selected_rooms()) == 1 and self.seats:
            self.draw_seats(self.seats)

    def ask_paste(self) -> str:
        """剪贴板读不到时，弹窗让人直接粘贴。"""
        win = tk.Toplevel(self.root)
        win.title("粘贴请求")
        win.geometry("760x340")
        tk.Label(win, text="把 Charles 里复制的 cURL 粘贴到下面，然后点确定：",
                 bg=CARD).pack(anchor="w", padx=10, pady=(10, 4))
        box = tk.Text(win, height=10, wrap="none", font=("Consolas", 9))
        box.pack(fill="both", expand=True, padx=10)
        result = {"v": ""}

        def ok():
            result["v"] = box.get("1.0", "end").strip()
            win.destroy()

        bar = tk.Frame(win, bg=CARD)
        bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="确定", command=ok).pack(side="right", padx=(6, 10))
        ttk.Button(bar, text="取消", command=win.destroy).pack(side="right")
        win.transient(self.root)
        win.grab_set()
        self.root.wait_window(win)
        return result["v"]

    def _apply_curl(self, text: str) -> str | None:
        """校验并应用一条 cURL；成功返回 None，失败返回错误文案。"""
        text = (text or "").strip()
        if not text.lower().startswith("curl"):
            return "剪贴板里不是 cURL"
        try:
            tpl = sniper.parse_curl(text)
            body = json.loads(tpl.body)
        except Exception as exc:
            return f"解析不了这条请求：{exc}"
        if "traceint" not in tpl.url:
            return "这不是图书馆系统的请求"
        query = str(body.get("query") or "")
        if "libLayout" not in query:
            return f"这条是 {body.get('operationName') or '未知'}，不是 libLayout"
        claims = self.read_claims(tpl)
        if not claims.get("userId"):
            return "请求里没有登录凭证（Cookie 里应有 Authorization=eyJ...）"
        path = os.path.join(BASE, "layout.curl")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except Exception as exc:
            return f"保存失败：{exc}"
        self.layout_tpl = tpl
        self.reserve_tpl = build_reserve_template(tpl)
        self.layout_query = query
        self.expire_at = self.read_expiry(tpl)
        self.user_id = claims.get("userId")
        self.update_expiry_label()
        left = (self.expire_at - time.time()) / 60 if self.expire_at else 0
        self.log(f"已导入请求：用户 {self.user_id}，登录剩余 {left:.0f} 分钟")
        self.refresh_rooms()
        return None

    def import_request(self):
        """从剪贴板读 cURL（Charles 的 Copy cURL Request），校验后直接生效。"""
        try:
            text = self.root.clipboard_get()
        except Exception:
            text = ""
        if not (text or "").strip():
            text = self.ask_paste()
        if not (text or "").strip():
            return
        err = self._apply_curl(text)
        if err:
            messagebox.showwarning("导入失败", err)

    def start_auto_capture(self):
        if self.capture and self.capture.is_alive():
            return
        self.capture_btn.config(state="disabled")
        self.log("开始自动抓包…")

        def log(msg):
            self.queue.put(("log", msg))

        seconds = int(self.cfg.get("capture_seconds", 180))
        self.capture = AutoCapture(log=log, seconds=seconds)
        self.capture.start()
        self.root.after(200, self.watch_capture)

    def watch_capture(self):
        cap = self.capture
        if cap is None:
            return
        if cap.is_alive():
            self.root.after(300, self.watch_capture)
            return
        self.capture_btn.config(state="normal")
        if cap.result:
            err = self._apply_curl(cap.result["curl"])
            if err:
                self.log(f"抓到了请求，但导入失败：{err}")
            else:
                self.log("自动抓包完成，登录态已更新")
                self.root.bell()
        else:
            self.log(f"自动抓包没成功：{cap.error or '未知原因'}")

    def _fit_window(self):
        """按内容高度调整窗口，避免未登录时底部留一大片空白。"""
        try:
            self.root.update_idletasks()
            need = self.root.winfo_reqheight()
            if abs(need - self.root.winfo_height()) > 8:
                self.root.geometry(f"620x{need}")
        except Exception:
            pass

    def _fix_leftover_proxy(self):
        """上次被强杀时系统代理可能还指着本程序，启动时修掉。"""
        try:
            saved = winproxy.read_proxy()
        except Exception:
            return
        server = str(saved.get("server") or "")
        if not server.startswith("127.0.0.1:889"):
            return
        # 只有端口确实没人监听（上次被强杀）才关闭，避免误伤用户自己的代理
        alive = False
        try:
            with socket.socket() as sock:
                sock.settimeout(0.3)
                alive = sock.connect_ex(("127.0.0.1", int(server.rsplit(":", 1)[-1]))) == 0
        except Exception:
            pass
        if not alive:
            winproxy.write_proxy(0, server, saved.get("override", ""))
            self.log("检测到上次异常残留的系统代理，已关闭")

    def cleanup_and_exit(self):
        from cleanup import clean_env

        if self.capture and self.capture.is_alive():
            messagebox.showinfo("稍等", "正在抓包，等它结束（或超时）后再清理")
            return
        if not messagebox.askyesno("清理并退出",
                                   "将移除临时证书、还原系统代理，然后关闭程序。\n继续吗？"):
            return
        purge = messagebox.askyesno(
            "顺带清理",
            "要同时删除登录票据（layout.curl）和日志吗？\n"
            "选“否”只清环境和证书。")
        for line in clean_env(purge=purge):
            self.log(line)
        self.on_close()

    def refresh_rooms(self):
        self.log("刷新自习室列表…")
        threading.Thread(target=self.fetch_rooms, daemon=True).start()

    def on_hover(self, event):
        if len(self.selected_rooms()) != 1:
            return
        seat = self.seat_at(event.x, event.y)
        if seat:
            self.status_var.set(f"{seat.get('name')} 号 · "
                                f"{STATUS_TEXT.get(seat.get('seat_status'), '未知')}")
        else:
            self.status_var.set(self.base_status())

    def on_click(self, event):
        if len(self.selected_rooms()) != 1:
            return
        seat = self.seat_at(event.x, event.y)
        if seat is None:
            return
        if seat.get("seat_status") == 1:
            names = [x for x in self.seat_entry.get().split(",") if x.strip()]
            if str(seat.get("name")) not in names:
                names.append(str(seat.get("name")))
            self.seat_entry.delete(0, "end")
            self.seat_entry.insert(0, ",".join(names))
            self.log(f"加入目标座位：{seat.get('name')} 号")

    def seat_at(self, px, py):
        minx, miny, cell_w, cell_h = self.grid
        ox, oy = self.offset
        for seat in self.seats:
            if seat.get("type") != 1:
                continue
            x0 = ox + (seat["x"] - minx) * cell_w
            y0 = oy + (seat["y"] - miny) * cell_h
            if x0 <= px <= x0 + cell_w - 2 and y0 <= py <= y0 + cell_h - 2:
                return seat
        return None

    def base_status(self):
        seats = [s for s in self.seats if s.get("type") == 1]
        if not seats:
            return "座位图未加载"
        free = sum(1 for s in seats if s.get("seat_status") == 1)
        room = ""
        for r in self.rooms:
            if r["id"] == self.lib_id:
                room = r["name"]
        return f"{room}：座位 {len(seats)} 个，可选 {free} 个"

    # ---------------- 抢座 ----------------
    def start(self):
        if self.worker and self.worker.is_alive():
            return
        try:
            interval = max(0.5, float(self.interval_var.get()))
            minutes = max(1.0, float(self.minutes_var.get()))
        except ValueError:
            messagebox.showwarning("参数错误", "间隔和时长要填数字")
            return
        rooms = self.selected_rooms()
        if not rooms:
            messagebox.showwarning("还没选房间", "先勾选至少一个自习室")
            return
        names = [x.strip() for x in self.seat_entry.get().split(",") if x.strip()]
        prefs = self.current_prefs()
        self.last_free = {}
        self.stop_event.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.dot.config(fg=GREEN)
        self.worker = threading.Thread(
            target=self.worker_entry,
            args=(rooms, names, interval, minutes, prefs), daemon=True)
        self.worker.start()

    def interruptible_sleep(self, seconds):
        end = time.time() + max(0.0, seconds)
        while not self.stop_event.is_set() and time.time() < end:
            time.sleep(min(0.1, max(0.0, end - time.time())))

    def stop(self):
        self.stop_event.set()
        self.status_var.set("正在停止…")
        self.stop_btn.config(state="disabled")
        session = self.active_session
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        self.log("已请求停止…")

    def worker_entry(self, rooms, names, interval, minutes, prefs=None):
        try:
            self.worker_loop(rooms, names, interval, minutes, prefs)
        except Exception:
            import traceback
            tb = traceback.format_exc()
            try:
                with open(self.log_path, "a", encoding="utf-8") as fh:
                    fh.write("\n[worker 异常]\n" + tb + "\n")
            except Exception:
                pass
            self.queue.put(("log", f"后台异常退出：{tb.strip().splitlines()[-1]}"))
        finally:
            self.queue.put(("done", "等待结束"))

    def worker_loop(self, rooms, names, interval, minutes, prefs=None):
        deadline = time.time() + minutes * 60
        single = len(rooms) == 1
        label = rooms[0]["name"] if single else f"{len(rooms)} 个自习室"
        prefs = prefs or []
        pref_text = "、".join(PREF_LABEL.get(k, k) for k in prefs) or "不限"
        self.queue.put(("log", f"开始等待 · {label} · 目标 {names or '任意空位'} · "
                               f"偏好 {pref_text} · 间隔 {interval:.1f}s · "
                               f"最长 {minutes:.0f} 分钟"))
        round_no = 0
        while not self.stop_event.is_set() and time.time() < deadline:
            round_no += 1
            for room in rooms:
                if self.stop_event.is_set() or time.time() >= deadline:
                    break
                try:
                    raw = self.fetch_seats(room["id"])
                except Exception as exc:
                    self.queue.put(("log", f"#{round_no} {room['name']} 查询失败：{exc}"))
                    continue
                seats = [s for s in raw if s.get("type") == 1]
                free_all = [s for s in seats if s.get("seat_status") == 1]
                rev = room["id"] in self.reversed_rooms
                free = [s for s in free_all if match_pref(s, prefs, rev)]
                self.summary[room["id"]] = {"name": room["name"], "floor": room["floor"],
                                            "total": len(seats), "free": len(free)}
                self.queue.put(("scan", room["id"]))
                if single:
                    self.queue.put(("seats", raw))

                # 空位有变化就记一条；不符合偏好的也照记（只记录，不抢）
                names_all = [str(s.get("name")) for s in free_all]
                key = frozenset(names_all)
                if self.last_free.get(room["id"]) != key:
                    self.last_free[room["id"]] = key
                    if names_all:
                        shown = "、".join(names_all[:12]) + ("…" if len(names_all) > 12 else "")
                        if not prefs:
                            self.queue.put(("log", f"{room['name']} 空位 {len(names_all)} 个："
                                                   f"{shown}"))
                        elif free:
                            good = "、".join(str(s.get("name")) for s in free[:12])
                            self.queue.put(("log", f"{room['name']} 空位 {len(names_all)} 个："
                                                   f"{shown}（符合偏好：{good}）"))
                        else:
                            self.queue.put(("log", f"{room['name']} 空位 {len(names_all)} 个："
                                                   f"{shown}（不符合偏好，只记录）"))

                if not free:
                    continue
                target = self.pick(free, names)
                self.queue.put(("log", f"#{round_no} {room['name']} 空位 "
                                       f"{target.get('name')} 号，提交预约"))
                try:
                    ok, kind, why = self.do_reserve(room["id"], target.get("key"))
                except Exception as exc:
                    self.queue.put(("log", f"提交异常：{exc}"))
                    continue
                self.queue.put(("log", f"结果 {kind.upper()} | {why}"))
                if ok:
                    self.queue.put(("done", f"抢到了：{room['name']} "
                                            f"{target.get('name')} 号"))
                    return
                if kind in ("dup", "auth"):
                    msg = ("你名下已有预约，先取消再等" if kind == "dup"
                           else "登录失效，重新抓 reserve.curl")
                    self.queue.put(("done", msg))
                    return
            self.interruptible_sleep(max(0.3, interval))

    def pick(self, free, names):
        if names:
            for name in names:
                for seat in free:
                    if str(seat.get("name")) == name:
                        return seat
        free.sort(key=lambda s: (s.get("y") or 0, s.get("x") or 0))
        return free[0]

    # ---------------- 队列 ----------------
    def drain(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "rooms":
                    self.apply_rooms(payload)
                elif kind == "seats":
                    self.apply_seats(payload)
                elif kind == "scan":
                    self.apply_scan(payload)
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "log":
                    self.log(payload)
                elif kind == "done":
                    self.finish(payload)
        except queue.Empty:
            pass
        # 兜底：线程没了但按钮还灰着，说明 done 丢了
        if (self.worker is not None and not self.worker.is_alive()
                and str(self.start_btn["state"]) == "disabled"):
            try:
                self.finish("等待结束")
            except Exception:
                pass
        self.root.after(120, self.drain)

    def apply_seats(self, seats):
        if len(self.selected_rooms()) == 1:
            self.seats = seats
            self.draw_seats(seats)
            self.status_var.set(self.base_status())
            # 窗口布局稳定后再按真实宽度重画一次，避免首次绘制用错宽度
            self.root.after(250, self.redraw_current)

    def apply_scan(self, lib_id):
        rooms = self.selected_rooms()
        if len(rooms) <= 1:
            return
        self.draw_summary(rooms)
        total_free = sum(self.summary.get(r["id"], {}).get("free", 0) for r in rooms)
        self.status_var.set(f"已扫描 {len(self.summary)} 个房间 · 可抢 {total_free} 个座位")

    def finish(self, msg):
        self.log(msg)
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.dot.config(fg="#98a2b3")
        self.worker = None
        self.root.bell()
        if "抢到了" in msg:
            messagebox.showinfo("抢到了", msg + "\n快去微信里确认一下")
        else:
            self.status_var.set(msg)

    # ---------------- 画图 ----------------
    def draw_seats(self, seats):
        self.canvas.delete("all")
        cells = [s for s in seats if s.get("type") == 1]
        if not cells:
            self.draw_placeholder()
            return
        xs = [s["x"] for s in cells]
        ys = [s["y"] for s in cells]
        minx, maxx = min(xs), max(xs)
        miny, maxy = min(ys), max(ys)
        cols = maxx - minx + 1
        cw = max(self.canvas.winfo_width(), 320)
        cell_w = int(max(22, min(56, (cw - 24) / max(1, cols))))
        cell_h = int(cell_w * 0.86)
        self.grid = (minx, miny, cell_w, cell_h)
        grid_w = cols * cell_w
        if grid_w + 16 <= cw:
            ox = int((cw - grid_w) / 2)
        else:
            ox = 8
        oy = 10
        self.offset = (ox, oy)

        # 先画椅子/桌子（type=2），再画座位，避免压住编号
        for seat in seats:
            if seat.get("type") != 2:
                continue
            x0 = ox + (seat["x"] - minx) * cell_w
            y0 = oy + (seat["y"] - miny) * cell_h
            self.canvas.create_rectangle(x0 + 3, y0 + int(cell_h * 0.38),
                                         x0 + cell_w - 3, y0 + int(cell_h * 0.62),
                                         fill="#dbeafe", outline="")

        font = ("Microsoft YaHei UI", max(7, int(cell_w / 3.2)))
        prefs = self.current_prefs()
        rev = self.lib_id in self.reversed_rooms
        socket_mode = ("socket_left" in prefs) ^ ("socket_right" in prefs)
        for seat in cells:
            x0 = ox + (seat["x"] - minx) * cell_w
            y0 = oy + (seat["y"] - miny) * cell_h
            color = COLORS.get(seat.get("seat_status"), GREY)
            if prefs and match_pref(seat, prefs, rev):
                self.canvas.create_rectangle(x0, y0, x0 + cell_w - 2, y0 + cell_h - 2,
                                             fill=color, outline="#00c853", width=2)
            else:
                self.canvas.create_rectangle(x0, y0, x0 + cell_w - 2, y0 + cell_h - 2,
                                             fill=color, outline="")
            if socket_mode and match_pref(seat, prefs, rev):
                self.canvas.create_oval(x0 + cell_w - 8, y0 + 2,
                                        x0 + cell_w - 3, y0 + 7,
                                        fill="#ffd54f", outline="")
            name = seat.get("name")
            if name is not None:
                self.canvas.create_text(x0 + (cell_w - 2) / 2, y0 + (cell_h - 2) / 2,
                                        text=str(name), fill="white", font=font)

        width = ox * 2 + grid_w
        height = oy * 2 + (maxy - miny + 1) * cell_h
        self.canvas.configure(scrollregion=(0, 0, max(width, cw), height))
        self.canvas.yview_moveto(0)
        self.canvas.xview_moveto(0)
        if width > cw + 4:
            self.hbar.grid()
        else:
            self.hbar.grid_remove()

    def on_canvas_resize(self, _event=None):
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(150, self.redraw_current)

    def redraw_current(self):
        self._resize_job = None
        if len(self.selected_rooms()) == 1 and self.seats:
            self.draw_seats(self.seats)

    def draw_summary(self, rooms):
        self.canvas.delete("all")
        rows = [self.summary[r["id"]] for r in rooms if r["id"] in self.summary]
        if not rows:
            self.draw_placeholder()
            return
        w = max(self.canvas.winfo_width(), 460)
        top, row_h = 12, 34
        max_free = max([r["free"] for r in rows] + [1])
        for i, r in enumerate(rows):
            y = top + i * row_h
            self.canvas.create_text(14, y + 9, anchor="w", fill="#344054",
                                    font=("Microsoft YaHei UI", 10),
                                    text=f"{r['name']}（{r['floor']}）")
            bar_x0, bar_x1 = 210, w - 74
            self.canvas.create_rectangle(bar_x0, y + 4, bar_x1, y + 22,
                                         fill="#f2f4f7", outline="")
            if r["free"]:
                span = int((bar_x1 - bar_x0) * min(1.0, r["free"] / max_free))
                self.canvas.create_rectangle(bar_x0, y + 4,
                                             bar_x0 + max(6, span), y + 22,
                                             fill="#43a047", outline="")
            self.canvas.create_text(w - 16, y + 9, anchor="e", fill="#98a2b3",
                                    text=f"{r['free']} / {r['total']}")
        self.canvas.configure(scrollregion=(0, 0, w, top + len(rows) * row_h + 10))
        self.canvas.yview_moveto(0)
        self.hbar.grid_remove()

    # ---------------- 其他 ----------------
    def log(self, msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        self.log_box.config(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.config(state="disabled")
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    def on_close(self):
        self.stop_event.set()
        self.root.destroy()


def main():
    os.chdir(BASE)
    if "--selftest-proxy" in sys.argv:
        import traceback
        lines = []
        try:
            import winproxy
            saved = winproxy.read_proxy()
            lines.append(f"原代理: enable={saved.get('enable')} server={saved.get('server')}")
            winproxy.write_proxy(1, "127.0.0.1:8899", "<local>")
            now = winproxy.read_proxy()
            lines.append(f"写入后: enable={now.get('enable')} server={now.get('server')}")
            winproxy.restore_proxy(saved)
            back = winproxy.read_proxy()
            lines.append(f"还原后: enable={back.get('enable')} server={back.get('server')}")
            lines.append("RESULT OK")
        except Exception:
            lines.append(traceback.format_exc())
            lines.append("RESULT FAIL")
        os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
        with open(os.path.join(BASE, "logs", "selftest.log"), "w",
                  encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return 0
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
        return 0
    except Exception:
        import traceback
        tb = traceback.format_exc()
        try:
            with open(os.path.join(BASE, "logs", "gui-error.log"), "a",
                      encoding="utf-8") as fh:
                fh.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{tb}\n")
        except Exception:
            pass
        try:
            messagebox.showerror("抢座面板启动失败", tb[-1500:])
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
