# -*- coding: utf-8 -*-
"""
噪音反击系统 —— 音频核心引擎

设计要点
--------
1. 麦克风输入流以回调方式写入一个环形缓冲 (RingBuffer)。
2. 扬声器输出流同样以回调方式运行，每次从环形缓冲的「历史位置」取样回放：
       主抽头 = 延迟 delay_ms 之后的那段音频
       副抽头 = 主抽头 + 0.18s / +0.36s（回声堆叠效果）
   因为回放的是已经录下来的历史，所以天然形成「延迟回声」，
   同时也避免了麦克风与扬声器同机时的直接啸叫。
3. 门控 (gate)：只有当延迟通道的 RMS 超过阈值时才淡入输出，
   带 20ms 平滑避免咔哒声。
4. 触发反击：超过阈值即视为一次「反击」，可在触发窗口内叠加合成警报音。
5. 软限幅 (tanh) 保护听力与设备。
6. 录音留证：环形缓冲同时充当录音缓冲，可随时导出最近 N 秒为 WAV。

线程模型：
    - sounddevice 的 portaudio 线程：输入回调 / 输出回调（不做 UI 操作）
    - 主线程：tkinter 事件循环，负责读取引擎状态刷新界面
"""

import math
import threading
import time
import wave

import numpy as np
import sounddevice as sd


# ---------------------------------------------------------------- 基础工具

def rms_db(x: np.ndarray) -> float:
    """均方根电平转分贝（满刻度 = 0 dBFS）。"""
    if x.size == 0:
        return -120.0
    r = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20.0 * math.log10(r + 1e-12)


def db_to_amp(db: float) -> float:
    return 10.0 ** (db / 20.0)


class RingBuffer:
    """线程安全的浮点环形缓冲，支持按「距最新样本的偏移」读取历史。"""

    def __init__(self, capacity: int):
        self.capacity = int(capacity)
        self.buf = np.zeros(self.capacity, dtype=np.float32)
        self.write_index = 0
        self._lock = threading.Lock()

    def write(self, arr: np.ndarray) -> None:
        arr = np.asarray(arr, dtype=np.float32)
        n = arr.size
        if n == 0:
            return
        with self._lock:
            if n >= self.capacity:
                self.buf[:] = arr[-self.capacity:]
                self.write_index += n
                return
            idx = (self.write_index + np.arange(n)) % self.capacity
            self.buf[idx] = arr
            self.write_index += n

    def read_history(self, end_offset: int, n: int) -> np.ndarray:
        """
        读取 [write_index-end_offset-n, write_index-end_offset) 这段历史。
        end_offset=0 表示取最新的 n 个样本。
        """
        if n <= 0:
            return np.zeros(0, dtype=np.float32)
        with self._lock:
            end = self.write_index - int(end_offset)
            start = end - n
            idx = (start + np.arange(n)) % self.capacity
            return self.buf[idx].copy()

    @property
    def available(self) -> int:
        with self._lock:
            return min(self.write_index, self.capacity)


# ---------------------------------------------------------------- 警报音合成

def make_alarm_wave(sr: int, duration: float = 1.6) -> np.ndarray:
    """
    合成一段「警报反击」音：两段高低交替的双音 + 轻微颤音，
    首尾带淡入淡出，避免爆音。
    """
    n = int(sr * duration)
    t = np.arange(n, dtype=np.float64) / sr
    f = np.where((t % 0.4) < 0.2, 987.77, 659.25)   # B5 / E5 交替
    wave_ = np.sin(2 * np.pi * f * t)
    wave_ += 0.18 * np.sin(2 * np.pi * (f * 2.01) * t)   # 泛音
    wave_ *= 0.5 + 0.5 * np.sin(2 * np.pi * 5.5 * t)      # 颤音
    env = np.ones(n)
    ramp = int(sr * 0.01)
    env[:ramp] = np.linspace(0, 1, ramp)
    env[-ramp:] = np.linspace(1, 0, ramp)
    return (wave_ * env * 0.6).astype(np.float32)


# ---------------------------------------------------------------- 引擎

class NoiseCounter:
    """噪音反击引擎：麦克风监听 + 延迟回放 + 阈值反击 + 录音导出。"""

    BLOCK = 1024

    def __init__(self):
        # ---- 运行状态 ----
        self.running = False
        self._lock = threading.Lock()

        # ---- 参数（UI 直接改这些属性即可，引擎每块重新读取）----
        self.threshold_db = -45.0     # 触发阈值 dBFS
        self.delay_ms = 250           # 回放延迟
        self.output_gain = 0.9        # 输出增益 0~1.5
        self.alarm_gain = 0.55        # 警报音强度 0~1
        self.mode = "echo"            # 'monitor' | 'counter' | 'echo'
        self.alarm_window = 1.2       # 触发后警报持续秒数
        self.input_device = None      # None = 系统默认
        self.output_device = None
        self.input_gain_db = 0.0      # 输入软件增益（放大微弱信号）
        self.trigger_mode = "peak"    # 'peak' 瞬态优先 | 'rms' 持续声优先
        self.noise_gate_db = -90.0    # 底噪门限：低于此值视为数字静音

        # ---- 运行时数据 ----
        self.sr_in = 48000
        self.sr_out = 48000
        self.input_rms = -120.0
        self.input_peak = -120.0
        self.input_peak_db = -120.0
        self.output_peak = 0.0
        self.gate = 0.0
        self.trigger_count = 0
        self.last_trigger = 0.0
        self.triggered = False
        self.status_flags = set()
        self.auto_gain = 1.0        # 防自激自动衰减系数
        self._hot_blocks = 0         # 连续接近限幅的块计数
        self._live_peak = -120.0     # 最近 3 秒内的峰值（供 UI 显示）
        self._peak_hist = []         # (时间, 峰值dB) 环形记录
        self._flat_hist = []         # 块峰值 dB，用于数字静音(平坦度)检测

        self._in_stream = None
        self._out_stream = None
        self._ring = None
        self._alarm = None
        self._alarm_ptr = 0

    # ------------------------------------------------------------ 生命周期
    def _pick_samplerate(self, device, kind: str) -> int:
        """尽量用 48000，设备不支持则退回设备默认。"""
        try:
            if device is None:
                info = sd.query_devices(kind=kind)
            else:
                info = sd.query_devices(device)
            native = int(info["default_samplerate"])
        except Exception:
            native = 48000
        for sr in (48000, 44100, 32000, 22050, 16000):
            try:
                sd.check_input_settings(device=device, samplerate=sr, channels=1, dtype="float32")
                return sr
            except Exception:
                continue
        try:
            sd.check_input_settings(device=device, samplerate=native, channels=1, dtype="float32")
            return native
        except Exception:
            return 48000

    def start(self) -> None:
        with self._lock:
            if self.running:
                return

            self.sr_in = self._pick_samplerate(self.input_device, "input")
            self.sr_out = self._pick_samplerate(self.output_device, "output")

            # 环形缓冲容量：至少能存下最大延迟 + 回声链 + 20 秒录音
            need = int(self.sr_in * (self.delay_ms / 1000.0 + 1.2))
            need = max(need, int(self.sr_in * 20))
            self._ring = RingBuffer(need)
            self._alarm = make_alarm_wave(self.sr_out)
            self._alarm_ptr = 0

            self._in_stream = self._open_stream(sd.InputStream, "input")
            self._out_stream = self._open_stream(sd.OutputStream, "output")

            self._in_stream.start()
            self._out_stream.start()
            self.running = True
            self.status_flags.clear()

    def _open_stream(self, cls, kind: str):
        """按 1 -> 2 声道逐个尝试打开，兼容只支持多声道的设备。"""
        device = self.input_device if kind == "input" else self.output_device
        sr = self.sr_in if kind == "input" else self.sr_out
        cb = self._input_callback if kind == "input" else self._output_callback
        last_err = None
        for ch in (1, 2):
            try:
                return cls(device=device, channels=ch, samplerate=sr,
                           blocksize=self.BLOCK, dtype="float32", callback=cb)
            except Exception as e:      # noqa: BLE001
                last_err = e
        raise RuntimeError("无法打开%s设备: %s" % (kind, last_err))

    def stop(self) -> None:
        with self._lock:
            self.running = False
            for st in (self._in_stream, self._out_stream):
                if st is not None:
                    try:
                        st.stop()
                    except Exception:
                        pass
                    try:
                        st.close()
                    except Exception:
                        pass
            self._in_stream = None
            self._out_stream = None

    # ------------------------------------------------------------ 抽头配置

    def _taps(self):
        """
        返回 [(距最新样本的偏移秒, 增益)] 列表。

        增益做归一化处理，保证所有抽头增益之和 <= 1.0。
        这一点很关键：回放信号会被麦克风再次拾取形成反馈环路，
        环路总增益 = 输出增益 × 麦克风拾取率 × 抽头增益和，
        只有让「抽头增益和」不超过 1，才能保证环路收敛、不产生自激啸叫。
        """
        d = self.delay_ms / 1000.0
        if self.mode == "monitor":
            raw = [(d, 1.0)]
        elif self.mode == "counter":
            raw = [(d, 1.0)]
        else:
            raw = [(d, 1.0), (d + 0.18, 0.42), (d + 0.36, 0.22)]
        total = sum(g for _, g in raw) or 1.0
        if total > 1.0:
            raw = [(off, g / total) for off, g in raw]
        return raw

    # ------------------------------------------------------------ 回调

    def _input_callback(self, indata, frames, time_info, status):
        if status:
            self.status_flags.add(str(status))
        mono = indata[:, 0] if indata.ndim > 1 else indata
        mono = np.asarray(mono, dtype=np.float32)

        # ---- 底噪门限：必须基于「增益前」的原始信号判定 ----
        #   某些 USB/蓝牙耳机麦克风在未激活时输出恒定的极低电平（如 -90 dB 恒定）。
        #   若在增益之后再判定，放大后的底噪会超过门限，导致识别失效。
        raw_peak = float(np.max(np.abs(mono))) if mono.size else 0.0
        raw_peak_db = 20.0 * math.log10(raw_peak + 1e-12)
        if raw_peak_db < self.noise_gate_db:
            self.status_flags.add("输入信号低于底噪门限，设备可能未激活或静音")
            self.triggered = False
            self._live_peak = -120.0
            self.input_rms = raw_peak_db
            self.input_peak = raw_peak
            self.input_peak_db = raw_peak_db
            return

        # ---- 数字静音检测：电平低 且 信号完全平坦 ----
        #   未激活的耳机麦克风输出恒定电平，其块峰值毫无起伏；
        #   而真实麦克风即使很安静，块峰值也必然有微小起伏。
        #   两者结合可稳定识别，不会因环境偶发安静而误判。
        self._flat_hist.append(raw_peak_db)
        if len(self._flat_hist) > 40:
            self._flat_hist.pop(0)
        if (len(self._flat_hist) >= 20 and raw_peak_db < -60.0):
            spread = max(self._flat_hist) - min(self._flat_hist)
            if spread < 0.5:
                self.status_flags.add("输入信号恒定无起伏，设备可能未激活或静音")
                self.triggered = False
                self._live_peak = -120.0
                self.input_rms = raw_peak_db
                self.input_peak = raw_peak
                self.input_peak_db = raw_peak_db
                return
        else:
            self._flat_hist.clear()

        # ---- 输入软件增益：放大麦克风拾取到的微弱信号 ----
        gain = db_to_amp(self.input_gain_db)
        if gain != 1.0:
            mono = mono * gain
            # 软限幅而非硬削顶：
            # 硬削顶(np.clip)会把所有超过 1.0 的信号压成同一个值 1.0，
            # 导致"强敲击"和"被放大的底噪"无法区分，反而漏掉真正的瞬态。
            # tanh 保持信号之间的相对差异，仅在极端值时渐进压缩。
            if np.any(np.abs(mono) > 0.7):
                mono = np.tanh(mono / 0.76)

        if self._ring is not None:
            self._ring.write(mono)

        self.input_rms = rms_db(mono)
        peak = float(np.max(np.abs(mono))) if mono.size else 0.0
        self.input_peak = peak
        self.input_peak_db = 20.0 * math.log10(peak + 1e-12)

        # ---- 峰值历史（用于 UI 的瞬态指示）----
        now = time.monotonic()
        self._peak_hist.append((now, self.input_peak_db))
        while self._peak_hist and now - self._peak_hist[0][0] > 3.0:
            self._peak_hist.pop(0)
        self._live_peak = max((p for _, p in self._peak_hist), default=-120.0)

        # ---- 触发判定 ----
        # 敲击/震动属于瞬态：峰值远高于 RMS，用 RMS 判定会整段漏掉。
        # 因此提供两种判定方式，由 trigger_mode 切换。
        if self.trigger_mode == "peak":
            level = self.input_peak_db
        else:
            level = self.input_rms

        if level >= self.threshold_db:
            self.last_trigger = now
            # 只在「静默 -> 触发」的边沿计数，避免按音频块重复累加
            if not self.triggered:
                self.trigger_count += 1
            self.triggered = True
        elif now - self.last_trigger > 0.35:
            self.triggered = False

    def _output_callback(self, outdata, frames, time_info, status):
        if status:
            self.status_flags.add(str(status))

        if self._ring is None:
            outdata[:] = 0
            return

        n_out = int(frames)
        sr_in, sr_out = self.sr_in, self.sr_out
        # 需要多少输入样本才能填满这块输出（支持输入输出采样率不同）
        n_in = max(1, int(round(n_out * sr_in / sr_out)))
        avail = self._ring.available

        taps = self._taps()
        mixed = np.zeros(n_in, dtype=np.float32)
        primary_level = -120.0

        for idx, (off_s, gain) in enumerate(taps):
            off = int(off_s * sr_in)
            if off < 0:
                continue
            # 历史不足的部分按静音处理，避免播出尚未录到的未来数据
            if avail < off + n_in:
                seg = np.zeros(n_in, dtype=np.float32)
                valid = max(0, avail - off)
                if valid > 0:
                    seg[:valid] = self._ring.read_history(off, valid)
            else:
                seg = self._ring.read_history(off, n_in)
            if idx == 0:
                # 主通道电平：峰值模式取峰值（瞬态友好），RMS 模式取 RMS
                if self.trigger_mode == "peak":
                    p = float(np.max(np.abs(seg))) if seg.size else 0.0
                    primary_level = 20.0 * math.log10(p + 1e-12)
                else:
                    primary_level = rms_db(seg)
            mixed += gain * seg

        # 重采样到输出长度（线性插值，够用且无额外依赖）
        if n_in != n_out:
            src = np.linspace(0, n_in - 1, n_out)
            mixed = np.interp(src, np.arange(n_in), mixed).astype(np.float32)

        # ---- 门控：只看主通道电平，回声尾巴不会顶开门控 ----
        # 底噪门限同时生效：极低的信号直接静音，避免放大底噪
        if primary_level < self.noise_gate_db:
            target = 0.0
        else:
            target = 1.0 if primary_level >= self.threshold_db else 0.0
        alpha = 0.35 if target > self.gate else 0.12
        self.gate += (target - self.gate) * alpha
        out = mixed * self.gate

        # ---- 触发窗口内叠加警报音 ----
        now = time.monotonic()
        in_alarm = (now - self.last_trigger) < self.alarm_window
        if in_alarm and self.alarm_gain > 0 and self.mode != "monitor":
            al = self._alarm
            ptr = self._alarm_ptr
            take = min(n_out, al.size - ptr)
            if take <= 0:
                self._alarm_ptr = 0
                take = min(n_out, al.size)
                ptr = 0
            out[:take] += al[ptr:ptr + take] * self.alarm_gain * self.gate
            self._alarm_ptr = (ptr + take) % al.size

        # ---- 增益 + 软限幅 ----
        out *= self.output_gain * self.auto_gain
        out = np.tanh(out * 1.1) * 0.92

        self.output_peak = float(np.max(np.abs(out))) if out.size else 0.0

        # ---- 自激保护：输出持续顶到限幅且输入同时很高，说明形成正反馈 ----
        if self.output_peak > 0.80 and self.input_peak_db > self.threshold_db:
            self._hot_blocks += 1
            if self._hot_blocks > 20:
                self.auto_gain = max(0.15, self.auto_gain * 0.85)
                self._hot_blocks = 0
                self.status_flags.add("检测到反馈自激，已自动衰减输出")
        else:
            self._hot_blocks = max(0, self._hot_blocks - 1)
            if self.auto_gain < 1.0:
                self.auto_gain = min(1.0, self.auto_gain * 1.02)

        if outdata.ndim > 1:
            for ch in range(outdata.shape[1]):
                outdata[:, ch] = out[:outdata.shape[0]]
        else:
            outdata[:, 0] = out[:n_out]

    # ------------------------------------------------------------ 录音导出

    def save_recording(self, path: str, seconds: float = 10.0) -> str:
        """把环形缓冲里最近 N 秒导出为 WAV（单声道 16bit）。"""
        if self._ring is None:
            raise RuntimeError("引擎尚未启动")
        n = int(self.sr_in * seconds)
        seg = self._ring.read_history(0, n)
        pcm = (np.clip(seg, -1.0, 1.0) * 32767.0).astype("<i2")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.sr_in)
            w.writeframes(pcm.tobytes())
        return path

    # ------------------------------------------------------------ 状态

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.last_trigger if self.last_trigger else 0.0

    def snapshot(self) -> dict:
        return {
            "running": self.running,
            "input_rms": self.input_rms,
            "input_peak": self.input_peak,
            "input_peak_db": self.input_peak_db,
            "live_peak": self._live_peak,
            "output_peak": self.output_peak,
            "gate": self.gate,
            "trigger_count": self.trigger_count,
            "triggered": self.triggered,
            "sr_in": self.sr_in,
            "sr_out": self.sr_out,
            "auto_gain": self.auto_gain,
            "status": "; ".join(sorted(self.status_flags))[:200],
        }
