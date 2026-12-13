# -*- coding: utf-8 -*-
"""
噪音反击系统 —— 界面层（tkinter）

布局：
    顶部：标题条 + 状态徽标
    左列：电平仪表（输入 / 输出 / 门控）+ 统计 + 使用提示
    右列：参数面板（设备、阈值、延迟、增益、模式、警报）+ 日志
    底部：开始 / 停止 / 保存录音 + 录音目录

布局全部使用 pack，避免 grid 行号冲突导致的错位。
"""

import json
import math
import os
import subprocess
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from engine import NoiseCounter

APP_NAME = "噪音反击系统 by zk"
CFG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")

MODES = [
    ("monitor", "实时监听"),
    ("counter", "触发反击"),
    ("echo", "回声堆叠"),
]

TRIGGER_MODES = [
    ("peak", "峰值判定"),
    ("rms", "RMS 判定"),
]

MODE_HINTS = {
    "monitor": "实时监听 · 原声回放",
    "counter": "触发反击 · 附加警报",
    "echo": "回声堆叠 · 三段延迟",
}


# ---------------------------------------------------------------- 主题

class Theme:
    bg = "#eef1f6"
    panel = "#ffffff"
    border = "#d3dae6"
    text = "#1d2530"
    muted = "#6b7787"
    accent = "#2f6fed"
    green = "#1f9d55"
    amber = "#e08a00"
    red = "#d64545"
    meter_bg = "#e4e9f2"
    trough = "#dbe3ef"


def level_color(db: float) -> str:
    if db < -50:
        return "#8fa0b8"
    if db < -30:
        return Theme.green
    if db < -12:
        return Theme.amber
    return Theme.red


# ---------------------------------------------------------------- 电平表

class Meter(tk.Frame):
    """单条电平表：标题 + 数值 + 分段刻度条。"""

    def __init__(self, master, title, width=300):
        super().__init__(master, bg=Theme.panel)
        self.title = title
        tk.Label(self, text=title, bg=Theme.panel, fg=Theme.muted,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.val_lbl = tk.Label(self, text="-- dB", bg=Theme.panel, fg=Theme.text,
                                font=("Consolas", 10, "bold"), width=10, anchor="e")
        self.val_lbl.pack(side="right")
        self.canvas = tk.Canvas(self, height=16, width=width, bg=Theme.meter_bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="x", pady=(6, 0))
        self.canvas.bind("<Configure>", lambda e: self._draw(0.0))
        self._level = 0.0
        self._db = -120.0

    def _draw(self, level: float):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width() or 300
        h = c.winfo_height() or 16
        n_seg = 30
        for i in range(n_seg):
            x0 = i * w / n_seg
            c.create_rectangle(x0, 0, x0 + w / n_seg - 1, h,
                               fill="#dbe2ee" if i % 2 == 0 else "#e8edf5", outline="")
        n = max(0, min(n_seg, int(level * n_seg)))
        if n:
            c.create_rectangle(0, 0, n * w / n_seg, h, fill=level_color(self._db), outline="")
        c.create_rectangle(0, 0, w, h, outline=Theme.border)

    def set(self, db: float, peak: float = 0.0):
        self._db = db
        lvl = max(0.0, min(1.0, (db + 60.0) / 60.0))
        self._level = lvl
        if db <= -119:
            self.val_lbl.config(text="-- dB", fg=Theme.muted)
        else:
            self.val_lbl.config(text="%6.1f dB" % db, fg=level_color(db))
        self._draw(lvl)


class GateBar(tk.Frame):
    """门控开度：0~100% 进度条。"""

    def __init__(self, master, title="门控开度 (Gate)"):
        super().__init__(master, bg=Theme.panel)
        tk.Label(self, text=title, bg=Theme.panel, fg=Theme.muted,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.val_lbl = tk.Label(self, text="0%", bg=Theme.panel, fg=Theme.text,
                                font=("Consolas", 10, "bold"), width=10, anchor="e")
        self.val_lbl.pack(side="right")
        self.canvas = tk.Canvas(self, height=16, bg=Theme.meter_bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="x", pady=(6, 0))
        self.canvas.bind("<Configure>", lambda e: self._draw(0.0))
        self._v = 0.0

    def _draw(self, v):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width() or 300
        h = c.winfo_height() or 16
        c.create_rectangle(0, 0, w, h, fill="#e4e9f2", outline="")
        n = max(0, min(int(v * 40), 40))
        if n:
            c.create_rectangle(0, 0, n * w / 40.0, h, fill=Theme.accent, outline="")
        c.create_rectangle(0, 0, w, h, outline=Theme.border)

    def set(self, v):
        self._v = max(0.0, min(1.0, v))
        self.val_lbl.config(text="%3d%%" % int(self._v * 100),
                            fg=Theme.accent if self._v > 0.02 else Theme.muted)
        self._draw(self._v)


# ---------------------------------------------------------------- 滑块行

class SliderRow(tk.Frame):
    """一行参数：标题 + 数值 + 说明 + 滑块。"""

    def __init__(self, master, name, var, lo, hi, unit, hint, on_change):
        super().__init__(master, bg=Theme.panel)
        self.unit = unit
        self.var = var
        self.on_change = on_change

        head = tk.Frame(self, bg=Theme.panel)
        head.pack(fill="x")
        tk.Label(head, text=name, bg=Theme.panel, fg=Theme.text,
                 font=("Microsoft YaHei UI", 10)).pack(side="left")
        self.val_lbl = tk.Label(head, text="", bg=Theme.panel, fg=Theme.accent,
                                font=("Consolas", 10, "bold"), width=11, anchor="e")
        self.val_lbl.pack(side="right")
        tk.Label(head, text=hint, bg=Theme.panel, fg=Theme.muted,
                 font=("Microsoft YaHei UI", 8)).pack(side="right", padx=(0, 10))

        self.scale = ttk.Scale(self, from_=lo, to=hi, variable=var, orient="horizontal",
                               style="Noise.Horizontal.TScale",
                               command=lambda v: self._fmt(v))
        self.scale.pack(fill="x", pady=(4, 0))

        var.trace_add("write", lambda *_: self._on_write())
        self._fmt(var.get())

    def _fmt(self, v):
        self.val_lbl.config(text=("%g" % round(float(v), 2)) + self.unit)

    def _on_write(self):
        self._fmt(self.var.get())
        self.on_change()


# ---------------------------------------------------------------- 主窗口

class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_NAME)
        self.root.configure(bg=Theme.bg)
        self.root.geometry("1010x820")
        self.root.minsize(940, 700)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.engine = NoiseCounter()
        self.cfg = self.load_cfg()
        self._in_list = []
        self._out_list = []
        self._last_status = ""

        self._build_style()
        self._build_ui()
        self._apply_cfg()
        self._refresh_devices()
        self.running_ui = False
        self.root.after(80, self._tick)

    # -------------------------------------------------- 配置

    def load_cfg(self):
        default = {
            "threshold_db": -45.0,
            "delay_ms": 250,
            "output_gain": 0.9,
            "alarm_gain": 0.55,
            "mode": "echo",
            "trigger_mode": "peak",
            "input_gain_db": 0.0,
            "input_device": None,
            "output_device": None,
            "output_dir": os.path.join(os.path.expanduser("~"), "噪音反击录音"),
        }
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                default.update(json.load(f))
        except Exception:
            pass
        return default

    def save_cfg(self):
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _apply_cfg(self):
        c = self.cfg
        self.thr_val.set(c["threshold_db"])
        self.dly_val.set(c["delay_ms"])
        self.gain_val.set(c["output_gain"])
        self.alarm_val.set(c["alarm_gain"])
        self.ingain_val.set(c.get("input_gain_db", 0.0))
        self.mode_var.set(c["mode"])
        self.trigger_var.set(c.get("trigger_mode", "peak"))
        self.outdir_var.set(c["output_dir"])
        self.engine.threshold_db = c["threshold_db"]
        self.engine.delay_ms = c["delay_ms"]
        self.engine.output_gain = c["output_gain"]
        self.engine.alarm_gain = c["alarm_gain"]
        self.engine.input_gain_db = c.get("input_gain_db", 0.0)
        self.engine.mode = c["mode"]
        self.engine.trigger_mode = c.get("trigger_mode", "peak")

    def _collect_cfg(self):
        self.cfg["threshold_db"] = self.thr_val.get()
        self.cfg["delay_ms"] = int(self.dly_val.get())
        self.cfg["output_gain"] = self.gain_val.get()
        self.cfg["alarm_gain"] = self.alarm_val.get()
        self.cfg["input_gain_db"] = self.ingain_val.get()
        self.cfg["mode"] = self.mode_var.get()
        self.cfg["trigger_mode"] = self.trigger_var.get()
        self.cfg["output_dir"] = self.outdir_var.get()
        self.save_cfg()

    # -------------------------------------------------- 样式

    def _build_style(self):
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure("TFrame", background=Theme.bg)
        s.configure("Card.TFrame", background=Theme.panel)
        s.configure("TLabel", background=Theme.bg, foreground=Theme.text,
                    font=("Microsoft YaHei UI", 10))
        s.configure("Card.TLabel", background=Theme.panel, foreground=Theme.text,
                    font=("Microsoft YaHei UI", 10))
        s.configure("Muted.TLabel", background=Theme.panel, foreground=Theme.muted,
                    font=("Microsoft YaHei UI", 9))
        s.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(10, 6))
        s.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"),
                    padding=(14, 8))
        s.configure("TLabelframe", background=Theme.panel, bordercolor=Theme.border,
                    relief="solid", borderwidth=1)
        s.configure("TLabelframe.Label", background=Theme.bg, foreground=Theme.accent,
                    font=("Microsoft YaHei UI", 10, "bold"))
        s.configure("TCheckbutton", background=Theme.panel, foreground=Theme.text,
                    font=("Microsoft YaHei UI", 10))
        s.configure("TRadiobutton", background=Theme.panel, foreground=Theme.text,
                    font=("Microsoft YaHei UI", 10))
        s.configure("TCombobox", padding=4)
        s.configure("TEntry", padding=4)
        # 自定义滑块外观
        s.configure("Noise.Horizontal.TScale", background=Theme.panel,
                    troughcolor=Theme.trough, bordercolor=Theme.border,
                    lightcolor=Theme.accent, darkcolor=Theme.accent,
                    borderwidth=1, relief="flat", sliderthickness=14,
                    slidercolor="#ffffff")
        s.map("Noise.Horizontal.TScale",
              background=[("active", Theme.panel)],
              troughcolor=[("active", "#cfd9ea")])

    # -------------------------------------------------- 界面

    def _build_ui(self):
        # ---------- 标题条 ----------
        head = tk.Frame(self.root, bg=Theme.bg)
        head.pack(fill="x", padx=18, pady=(14, 8))
        tk.Label(head, text="🔊  " + APP_NAME, bg=Theme.bg, fg=Theme.text,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(side="left")
        self.badge = tk.Label(head, text="●  已停止", bg="#e2e6ec", fg=Theme.muted,
                              font=("Microsoft YaHei UI", 10, "bold"), padx=12, pady=4)
        self.badge.pack(side="right")

        # 底栏先占位（side="bottom"），再让主体吃掉剩余空间
        self._build_bottom()

        # ---------- 主体 ----------
        body = tk.Frame(self.root, bg=Theme.bg)
        body.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        body.columnconfigure(0, weight=3, uniform="cols")
        body.columnconfigure(1, weight=4, uniform="cols")
        left = tk.Frame(body, bg=Theme.bg)
        left.grid(row=0, column=0, sticky="nsew")
        right = tk.Frame(body, bg=Theme.bg)
        right.grid(row=0, column=1, sticky="nsew", padx=(14, 0))

        self._build_left(left)
        self._build_right(right)

    def _build_bottom(self):
        """底栏。必须在主体之前 pack，否则会被 expand 的主体挤出可视区。"""
        bar = tk.Frame(self.root, bg=Theme.bg)
        bar.pack(side="bottom", fill="x", padx=18, pady=(0, 14))
        btns = tk.Frame(bar, bg=Theme.bg)
        btns.pack(side="left")
        self.start_btn = ttk.Button(btns, text="▶  开始监听", style="Accent.TButton",
                                    command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(btns, text="💾  保存最近 10 秒",
                   command=self.save_rec).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="📂  打开目录",
                   command=self.open_dir).pack(side="left", padx=(8, 0))

        dirrow = tk.Frame(bar, bg=Theme.bg)
        dirrow.pack(side="left", padx=(18, 0))
        ttk.Label(dirrow, text="录音目录", style="TLabel").pack(side="left", padx=(0, 6))
        self.outdir_var = tk.StringVar()
        ttk.Entry(dirrow, textvariable=self.outdir_var, width=34).pack(side="left")
        ttk.Button(dirrow, text="…", width=3, command=self.pick_outdir).pack(side="left", padx=(6, 0))

        self.hint_lbl = tk.Label(bar, text="", bg=Theme.bg, fg=Theme.muted,
                                 font=("Microsoft YaHei UI", 9))
        self.hint_lbl.pack(side="right", padx=(14, 0))

    # -------------------------------------------------- 左列

    def _build_left(self, parent):
        card = tk.Frame(parent, bg=Theme.panel, highlightbackground=Theme.border,
                        highlightthickness=1)
        card.pack(fill="x")
        inner = tk.Frame(card, bg=Theme.panel)
        inner.pack(fill="both", expand=True, padx=16, pady=14)

        ttk.Label(inner, text="实时电平", style="Card.TLabel").pack(anchor="w")
        self.m_in = Meter(inner, "麦克风输入 (RMS)")
        self.m_in.pack(fill="x", pady=(10, 0))
        self.m_peak = Meter(inner, "瞬态峰值 (敲击/震动)")
        self.m_peak.pack(fill="x", pady=(13, 0))
        self.m_out = Meter(inner, "扬声器输出")
        self.m_out.pack(fill="x", pady=(13, 0))
        self.m_gate = GateBar(inner)
        self.m_gate.pack(fill="x", pady=(13, 0))

        stats = tk.Frame(inner, bg=Theme.panel)
        stats.pack(fill="x", pady=(16, 0))
        self.stat_trig = self._stat(stats, "反击触发次数", "0")
        self.stat_sr = self._stat(stats, "采样率", "—")
        self.stat_wave = self._stat(stats, "当前波形", "待机")

        # 使用提示
        tip = tk.Frame(parent, bg=Theme.panel, highlightbackground=Theme.border,
                       highlightthickness=1)
        tip.pack(fill="x", pady=(12, 0))
        ti = tk.Frame(tip, bg=Theme.panel)
        ti.pack(fill="both", expand=True, padx=16, pady=12)
        ttk.Label(ti, text="使用提示", style="Card.TLabel").pack(anchor="w")
        for txt in (
            "• 敲击、震动这类瞬态噪音：峰值比 RMS 高 10~25 dB，",
            "  必须用「峰值判定」，且阈值要调低（如 -60 dBFS）",
            "• 麦克风信号太弱时，用「输入增益」放大（最高 +40 dB）",
            "• 点「🔍 检测当前麦克风信号」可确认设备是否真的有信号",
            "• 强烈建议佩戴耳机，避免扬声器声音被麦克风再次拾取",
            "  形成尖锐啸叫",
            "• 「回放延迟」越大越安全，越小越即时",
            "• 程序内置自激检测，检测到正反馈会自动衰减输出",
            "",
            "工作模式说明：",
            "  实时监听 —— 单段延迟原声，最接近照镜子，适合自检",
            "  触发反击 —— 触发时在原声上叠加合成警报音",
            "  回声堆叠 —— 三段不同延迟叠加，空间感最强",
        ):
            ttk.Label(ti, text=txt, style="Muted.TLabel").pack(anchor="w")

    def _stat(self, parent, name, value):
        f = tk.Frame(parent, bg=Theme.panel)
        f.pack(side="left", fill="x", expand=True)
        tk.Label(f, text=name, bg=Theme.panel, fg=Theme.muted,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        lbl = tk.Label(f, text=value, bg=Theme.panel, fg=Theme.text,
                       font=("Consolas", 13, "bold"))
        lbl.pack(anchor="w")
        return lbl

    # -------------------------------------------------- 右列

    def _build_right(self, parent):
        # ---- 设备 ----
        dev = tk.LabelFrame(parent, text=" 音频设备 ", padx=12, pady=10)
        dev.pack(fill="x")
        dev.configure(bg=Theme.panel)

        self.in_dev_var = tk.StringVar()
        self.out_dev_var = tk.StringVar()

        row1 = tk.Frame(dev, bg=Theme.panel)
        row1.pack(fill="x", pady=(0, 6))
        ttk.Label(row1, text="麦克风", style="Card.TLabel").pack(side="left", padx=(0, 8))
        self.in_dev_box = ttk.Combobox(row1, textvariable=self.in_dev_var,
                                       state="readonly")
        self.in_dev_box.pack(side="left", fill="x", expand=True)
        ttk.Button(row1, text="刷新", width=6,
                   command=self._refresh_devices).pack(side="left", padx=(8, 0))

        row2 = tk.Frame(dev, bg=Theme.panel)
        row2.pack(fill="x")
        ttk.Label(row2, text="扬声器", style="Card.TLabel").pack(side="left", padx=(0, 8))
        self.out_dev_box = ttk.Combobox(row2, textvariable=self.out_dev_var,
                                        state="readonly")
        self.out_dev_box.pack(side="left", fill="x", expand=True)
        ttk.Button(row2, text="默认", width=6,
                   command=self._use_defaults).pack(side="left", padx=(8, 0))

        # ---- 设备信号体检：直接告诉用户这个麦克风到底有没有信号 ----
        probe = tk.Frame(dev, bg=Theme.panel)
        probe.pack(fill="x", pady=(10, 0))
        ttk.Button(probe, text="🔍 检测当前麦克风信号",
                   command=self.probe_input).pack(side="left")
        self.probe_lbl = ttk.Label(probe, text="", style="Muted.TLabel")
        self.probe_lbl.pack(side="left", padx=(10, 0))

        # ---- 参数 ----
        par = tk.LabelFrame(parent, text=" 反击参数 ", padx=12, pady=8)
        par.pack(fill="x", pady=(12, 0))
        par.configure(bg=Theme.panel)

        self.thr_val = tk.DoubleVar(value=-45)
        self.dly_val = tk.DoubleVar(value=250)
        self.gain_val = tk.DoubleVar(value=0.9)
        self.alarm_val = tk.DoubleVar(value=0.55)
        self.ingain_val = tk.DoubleVar(value=0)

        # ---- 触发判定方式（放在最前，这是捕捉瞬态噪音的关键）----
        trig_row = tk.Frame(par, bg=Theme.panel)
        trig_row.pack(fill="x", pady=(6, 0))
        tk.Label(trig_row, text="触发判定", bg=Theme.panel, fg=Theme.text,
                 font=("Microsoft YaHei UI", 10)).pack(side="left", padx=(0, 12))
        self.trigger_var = tk.StringVar(value="peak")
        for key, label in TRIGGER_MODES:
            ttk.Radiobutton(trig_row, text=label, value=key, variable=self.trigger_var,
                            command=self._on_param).pack(side="left", padx=(0, 10))
        ttk.Label(par, text="敲击、震动等瞬态噪音的峰值比 RMS 高 10~25 dB，请使用「峰值判定」",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

        SliderRow(par, "输入增益", self.ingain_val, 0, 40, " dB",
                  "放大微弱信号", self._on_param).pack(fill="x", pady=(8, 0))
        SliderRow(par, "触发阈值", self.thr_val, -70, -10, " dBFS",
                  "低于此电平不反击", self._on_param).pack(fill="x", pady=(8, 0))
        SliderRow(par, "回放延迟", self.dly_val, 50, 1500, " ms",
                  "越大越安全", self._on_param).pack(fill="x", pady=(8, 0))
        SliderRow(par, "输出增益", self.gain_val, 0.0, 1.5, "×",
                  "回放音量", self._on_param).pack(fill="x", pady=(8, 0))
        SliderRow(par, "警报强度", self.alarm_val, 0.0, 1.0, "",
                  "触发时叠加警报音", self._on_param).pack(fill="x", pady=(8, 0))

        mode_row = tk.Frame(par, bg=Theme.panel)
        mode_row.pack(fill="x", pady=(10, 0))
        tk.Label(mode_row, text="工作模式", bg=Theme.panel, fg=Theme.text,
                 font=("Microsoft YaHei UI", 10)).pack(side="left", padx=(0, 12))
        self.mode_var = tk.StringVar(value="echo")
        for key, label in MODES:
            ttk.Radiobutton(mode_row, text=label, value=key, variable=self.mode_var,
                            command=self._on_param).pack(side="left", padx=(0, 10))

        # ---- 日志 ----
        logf = tk.LabelFrame(parent, text=" 运行日志 ", padx=8, pady=6)
        logf.pack(fill="x", pady=(10, 0))
        logf.configure(bg=Theme.panel)
        logf.pack_propagate(False)
        logf.configure(height=110)
        self.log = tk.Text(logf, height=4, bg="#f7f9fc", fg=Theme.text,
                           font=("Consolas", 9), relief="flat", bd=0,
                           wrap="word", state="disabled")
        sb = tk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

    # -------------------------------------------------- 参数回调

    def _on_param(self):
        """参数变化 -> 立即同步到引擎（落盘推迟到关闭时）。"""
        self.engine.threshold_db = self.thr_val.get()
        self.engine.delay_ms = int(self.dly_val.get())
        self.engine.output_gain = self.gain_val.get()
        self.engine.alarm_gain = self.alarm_val.get()
        self.engine.input_gain_db = self.ingain_val.get()
        self.engine.mode = self.mode_var.get()
        self.engine.trigger_mode = self.trigger_var.get()

    # -------------------------------------------------- 设备

    def _refresh_devices(self):
        try:
            import sounddevice as sd
            devs = sd.query_devices()
        except Exception as e:
            self.write_log("无法枚举音频设备: %s" % e)
            return

        self._in_list = []
        self._out_list = []
        in_names, out_names = [], []

        for i, d in enumerate(devs):
            if d["max_input_channels"] > 0:
                self._in_list.append(i)
                in_names.append("%d · %s" % (i, d["name"][:40]))
            if d["max_output_channels"] > 0:
                self._out_list.append(i)
                out_names.append("%d · %s" % (i, d["name"][:40]))

        self.in_dev_box["values"] = in_names or ["无可用麦克风"]
        self.out_dev_box["values"] = out_names or ["无可用扬声器"]

        # 智能默认：跳过「声音映射器」「立体声混音」这类虚拟端点
        if not self.in_dev_var.get():
            pick = self._pick_default(in_names)
            self.in_dev_var.set(pick or (in_names[0] if in_names else ""))
        if not self.out_dev_var.get():
            pick = self._pick_default(out_names)
            self.out_dev_var.set(pick or (out_names[0] if out_names else ""))
        self.write_log("已枚举音频设备：%d 个输入 / %d 个输出" % (len(in_names), len(out_names)))

    @staticmethod
    def _pick_default(names):
        bad = ("声音映射器", "立体声混音", "主声音捕获", "Microsoft Sound Mapper")
        good = [n for n in names if not any(b in n for b in bad)]
        return good[0] if good else None

    def _use_defaults(self):
        self.in_dev_var.set(self._pick_default(self.in_dev_box["values"]) or "")
        self.out_dev_var.set(self._pick_default(self.out_dev_box["values"]) or "")

    def probe_input(self):
        """诊断当前麦克风是否有真实信号。

        实现要点：
        1. 采集用回调式 InputStream（与引擎一致）。
           不能用 sd.rec()——它是阻塞式 API，Windows WDM-KS 驱动不支持，
           且会永久破坏该设备的后续可用性。
        2. 如果引擎正在监听，直接复用引擎已采集的数据：
           同设备并发开两条流会互相分摊采样，导致读数失真（实测 RMS 从 -90 变 -76 dB），
           且会打断正在进行的监听。复用引擎数据既准确又不干扰。
        3. 引擎未运行时才自行录音，且放在后台线程，避免冻结界面。
        """
        import threading

        dev = self._selected_device(self.in_dev_var, self._in_list, None)

        # ---- 优先复用引擎数据（引擎在监听时最准确、零干扰）----
        if self.running_ui and self.engine.running:
            try:
                text, color, detail = self._probe_from_engine()
                self._probe_done(text, color, detail)
                return
            except Exception as e:      # noqa: BLE001
                self.probe_lbl.config(text="检测失败：%s" % e, foreground=Theme.red)
                return

        self.probe_lbl.config(text="检测中…", foreground=Theme.accent)

        def worker():
            try:
                text, color, detail = self._probe_once(dev)
            except Exception as e:      # noqa: BLE001
                text, color = "打开失败：%s" % e, Theme.red
                detail = ""
            self.root.after(0, lambda: self._probe_done(text, color, detail))

        threading.Thread(target=worker, daemon=True).start()

    def _probe_done(self, text, color, detail):
        self.probe_lbl.config(text=text, foreground=color)
        if detail:
            self.write_log(detail)

    def _probe_from_engine(self):
        """复用引擎已采集的音频做诊断（不新开流，零干扰）。"""
        import numpy as np

        seg = self.engine._ring.read_history(0, int(self.engine.sr_in * 2.0))
        if seg.size == 0:
            raise RuntimeError("引擎缓冲区暂无数据")
        return self._judge(np.asarray(seg, dtype=np.float64), "（取自实时监听数据）")

    def _probe_once(self, dev):
        """引擎未运行时自行录音检测。

        实现说明（两个关键坑）：
        1. 不能用 InputStream.wait()——该方法不存在（那是 PyAudio 的 API），
           会抛 "Inputstream object has no attribute wait"。
        2. 也不能用 sd.rec() + sd.wait()——那是阻塞式 API，
           Windows 的 WDM-KS 驱动不支持（"Blocking API not supported yet"），
           且一旦触发会让该设备的驱动进入阻塞态，之后 InputStream 再也无法打开。
           实测 dev39 被 sd.rec 打开后，引擎启动直接报 Invalid device。
           因此统一使用回调式 InputStream（与引擎一致的非阻塞 API），
           实测释放后可立即重新打开设备。
        """
        import numpy as np
        import sounddevice as sd

        sr = 48000
        seconds = 2.0
        chunks = []

        def cb(indata, frames, t, st):
            chunks.append(indata[:, 0].copy())

        st = sd.InputStream(device=dev, channels=1, samplerate=sr,
                            blocksize=1024, dtype="float32", callback=cb)
        try:
            st.start()
            time.sleep(seconds)
        finally:
            st.stop()
            st.close()

        d = np.asarray(chunks, dtype=np.float64) if chunks else np.zeros(0)
        if d.size == 0:
            return "未采集到数据", Theme.red, ""
        d = d.reshape(-1)
        return self._judge(d, "")

    def _judge(self, d, extra=""):
        """根据采集到的波形给出诊断结论。"""
        import numpy as np

        d = np.asarray(d, dtype=np.float64).reshape(-1)
        rms = float(np.sqrt(np.mean(d ** 2)))
        peak = float(np.abs(d).max())
        rms_db = 20 * math.log10(rms + 1e-12)
        peak_db = 20 * math.log10(peak + 1e-12)

        # 逐块峰值：判断信号是否有起伏（真实麦克风有起伏，数字静音则完全平坦）
        block = 1024
        nblocks = d.size // block
        block_peaks = [float(np.abs(d[i * block:(i + 1) * block]).max())
                       for i in range(max(0, nblocks))]
        varied = bool(block_peaks) and (max(block_peaks) - min(block_peaks)) > 1e-6

        name = self.in_dev_var.get()
        # 数字静音的判定：电平极低 且 信号完全平坦（块峰值毫无起伏）
        # 两个条件同时满足才判为"无信号"，避免因环境偶发安静而误判。
        is_silent = peak_db < -70 and not varied
        if is_silent:
            verdict = "❌ 设备无信号"
            color = Theme.red
            advice = "该端点输出恒定极低电平，属数字静音。请改选其他麦克风，或检查耳机麦克风是否插好/被系统静音"
        elif peak_db < -45:
            verdict = "⚠ 信号很弱"
            color = Theme.amber
            advice = "可用：调高「输入增益」+20~40 dB，并把「触发阈值」降到 -60 dBFS"
        else:
            verdict = "✅ 信号正常"
            color = Theme.green
            advice = "可用：敲击测试即可触发。若仍无反应，确认触发判定为「峰值」"

        text = "%s   RMS %.0f dB / 峰值 %.0f dB   %s" % (verdict, rms_db, peak_db, advice)
        detail = "麦克风检测 [%s]: RMS %.1f dB, 峰值 %.1f dB, %s -> %s %s" % (
            name, rms_db, peak_db,
            "信号有起伏" if varied else "信号完全平坦(数字静音)", verdict, extra)
        return text, color, detail

    def _selected_device(self, combo_var, lst, fallback):
        try:
            return int(combo_var.get().split(" · ")[0])
        except Exception:
            return lst[0] if lst else fallback

    # -------------------------------------------------- 控制

    def toggle(self):
        self.stop() if self.running_ui else self.start()

    def start(self):
        try:
            self.engine.input_device = self._selected_device(self.in_dev_var, self._in_list, None)
            self.engine.output_device = self._selected_device(self.out_dev_var, self._out_list, None)
            self._on_param()
            self.engine.start()
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            self.write_log("启动失败：%s" % e)
            return

        self.running_ui = True
        self.start_btn.config(text="■  停止监听")
        self.badge.config(text="●  运行中", bg="#d6f0df", fg=Theme.green)
        self.write_log("开始监听 | 输入设备 %s | 输出设备 %s | %dHz→%dHz" % (
            self.engine.input_device, self.engine.output_device,
            self.engine.sr_in, self.engine.sr_out))
        self.hint_lbl.config(text="监听中：麦克风声音将延迟回放到扬声器", fg=Theme.green)

    def stop(self):
        try:
            self.engine.stop()
        except Exception:
            pass
        self.running_ui = False
        self.start_btn.config(text="▶  开始监听")
        self.badge.config(text="●  已停止", bg="#e2e6ec", fg=Theme.muted)
        self.hint_lbl.config(text="已停止", fg=Theme.muted)
        self.write_log("已停止监听")

    def save_rec(self):
        outdir = self.outdir_var.get().strip() or os.path.join(
            os.path.expanduser("~"), "噪音反击录音")
        try:
            os.makedirs(outdir, exist_ok=True)
        except Exception as e:
            messagebox.showerror("保存失败", str(e))
            return
        path = filedialog.asksaveasfilename(
            initialdir=outdir,
            initialfile="反击录音_%s.wav" % time.strftime("%Y%m%d_%H%M%S"),
            defaultextension=".wav", filetypes=[("WAV 音频", "*.wav")])
        if not path:
            return
        try:
            self.engine.save_recording(path, seconds=10.0)
            self.outdir_var.set(os.path.dirname(path))
            self.write_log("录音已保存：%s" % path)
            messagebox.showinfo("保存成功", "已保存最近 10 秒音频：\n%s" % path)
        except Exception as e:
            messagebox.showerror("保存失败", str(e))

    def open_dir(self):
        outdir = self.outdir_var.get().strip() or os.path.join(
            os.path.expanduser("~"), "噪音反击录音")
        os.makedirs(outdir, exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(outdir)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", outdir])
            else:
                subprocess.Popen(["xdg-open", outdir])
        except Exception as e:
            self.write_log("打开目录失败：%s" % e)

    def pick_outdir(self):
        d = filedialog.askdirectory(
            initialdir=self.outdir_var.get() or os.path.expanduser("~"))
        if d:
            self.outdir_var.set(d)
            self.cfg["output_dir"] = d
            self.save_cfg()

    # -------------------------------------------------- 刷新

    def _tick(self):
        try:
            s = self.engine.snapshot()
            self.m_in.set(s["input_rms"], s["input_peak"])
            self.m_peak.set(s.get("live_peak", -120.0), s["input_peak"])
            self.m_out.set(20 * math.log10(s["output_peak"] + 1e-9), s["output_peak"])
            self.m_gate.set(s["gate"])
            self.stat_trig.config(text=str(s["trigger_count"]))
            self.stat_sr.config(text="%dHz" % s["sr_in"])
            if s.get("auto_gain", 1.0) < 0.99:
                self.stat_wave.config(text="自激衰减 %d%%" % int(s["auto_gain"] * 100))
            elif s["triggered"]:
                self.stat_wave.config(text="反击中")
            else:
                self.stat_wave.config(text="待机")

            if s["status"] and s["status"] not in self._last_status:
                self.write_log("音频状态：" + s["status"])
            self._last_status = s["status"]
        except Exception:
            pass
        self.root.after(60, self._tick)

    def write_log(self, msg):
        try:
            self.log.config(state="normal")
            self.log.insert("end", "[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
            self.log.see("end")
            self.log.config(state="disabled")
        except Exception:
            pass

    def on_close(self):
        self._collect_cfg()
        try:
            self.engine.stop()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
