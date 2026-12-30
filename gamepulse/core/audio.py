"""低延迟音效引擎（sounddevice 回调混音）与默认音效生成。

设计要点：
- 回调在 PortAudio 实时线程中只做数组混音，不做任何 IO / 日志
- 每个事件音效独立音量，多音效可叠加
- 播放开始时刻在回调首次混入时记录（time.time / time.monotonic），
  回调给上层用于填写 sound_play_timestamp
- 任何播放失败只返回错误信息，不抛异常、不影响事件记录
"""
from __future__ import annotations

import logging
import math
import struct
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .. import paths

log = logging.getLogger(__name__)

STREAM_SR = 48000
DEFAULT_SOUND_FILES = ("kill.wav", "death.wav", "highlight.wav", "danger.wav", "mark.wav", "anchor.wav", "match_start.wav", "match_end.wav")


# ---------------------------------------------------------------- 默认音效
def _tone(freq: float, dur: float, amp: float = 0.6, sr: int = STREAM_SR,
          decay: float = 6.0, sweep_to: Optional[float] = None) -> np.ndarray:
    n = int(sr * dur)
    t = np.arange(n) / sr
    if sweep_to is not None:
        f = np.linspace(freq, sweep_to, n)
        phase = 2 * np.pi * np.cumsum(f) / sr
    else:
        phase = 2 * np.pi * freq * t
    env = np.exp(-decay * t / max(dur, 1e-3)) * np.minimum(1.0, t / 0.004) * \
        np.minimum(1.0, (dur - t) / 0.006)
    return (amp * np.sin(phase) * env).astype(np.float32)


def _silence(dur: float, sr: int = STREAM_SR) -> np.ndarray:
    return np.zeros(int(sr * dur), dtype=np.float32)


def build_default_sounds() -> dict[str, np.ndarray]:
    return {
        # 击杀：清脆双响
        "kill.wav": np.concatenate([_tone(1320, 0.07, 0.7), _silence(0.03), _tone(1760, 0.10, 0.7)]),
        # 阵亡：低沉下滑
        "death.wav": _tone(420, 0.32, 0.65, decay=3.0, sweep_to=160),
        # 高光：三连上行和弦
        "highlight.wav": np.concatenate([_tone(1046.5, 0.08, 0.55), _tone(1318.5, 0.08, 0.55),
                                         _tone(1568.0, 0.20, 0.6, decay=4.0)]),
        # 危险：三连急促脉冲
        "danger.wav": np.concatenate([_tone(660, 0.06, 0.6), _silence(0.03), _tone(660, 0.06, 0.6),
                                      _silence(0.03), _tone(660, 0.08, 0.6)]),
        # 标记：短促点击音
        "mark.wav": _tone(1000, 0.07, 0.6, decay=10.0),
        # 录像同步锚点：双音提示（与普通事件音效区分）
        "anchor.wav": np.concatenate([_tone(880.0, 0.06, 0.55), _silence(0.02),
                                      _tone(1318.5, 0.12, 0.6, decay=5.0)]),
        # 对局开始：上行明亮四连音（C5-E5-A5-E6），一耳朵可辨“开始”
        "match_start.wav": np.concatenate([
            _tone(523.25, 0.06, 0.55), _silence(0.015), _tone(659.25, 0.06, 0.6),
            _silence(0.015), _tone(880.0, 0.07, 0.65), _silence(0.015),
            _tone(1318.5, 0.16, 0.65, decay=4.5)]),
        # 对局结束：下行收尾长音（C6-G5-C5→G4），低沉收束，与开始音明显区分
        "match_end.wav": np.concatenate([
            _tone(1046.5, 0.07, 0.6), _silence(0.02), _tone(783.99, 0.08, 0.6),
            _silence(0.02), _tone(523.25, 0.26, 0.65, decay=3.0, sweep_to=392.0)]),
    }


def write_wav(path: Path, samples: np.ndarray, sr: int = STREAM_SR) -> None:
    pcm = np.clip(samples, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())


def ensure_default_sounds(sounds_dir: Optional[Path] = None, overwrite: bool = False) -> int:
    sounds_dir = Path(sounds_dir or paths.SOUNDS_DIR)
    sounds_dir.mkdir(parents=True, exist_ok=True)
    created = 0
    for name, arr in build_default_sounds().items():
        p = sounds_dir / name
        if overwrite or not p.exists():
            write_wav(p, arr)
            created += 1
    return created


def read_wav(path: str | Path, target_sr: int = STREAM_SR) -> np.ndarray:
    """读取 PCM WAV 为 float32 单声道数组，采样率不一致时线性重采样。"""
    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        frames = w.readframes(w.getnframes())
    if sw == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 2:
        data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 3:
        b = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        data = v.astype(np.float32) / 8388608.0
    elif sw == 4:
        data = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"不支持的 WAV 位深: {sw * 8}bit")
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != target_sr and len(data) > 1:
        n_new = int(round(len(data) * target_sr / sr))
        x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_new, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return np.ascontiguousarray(data, dtype=np.float32)


def resolve_sound_path(sound_path: str) -> Optional[Path]:
    if not sound_path:
        return None
    p = Path(sound_path)
    if p.is_absolute():
        return p if p.exists() else None
    cand = paths.SOUNDS_DIR / p
    return cand if cand.exists() else None


class _Voice:
    __slots__ = ("uid", "data", "pos", "volume", "started", "on_start")

    def __init__(self, uid, data, volume, on_start):
        self.uid = uid
        self.data = data
        self.pos = 0
        self.volume = float(volume)
        self.started = False
        self.on_start = on_start


class AudioEngine:
    def __init__(self, device_name: str = "", buffer_ms: int = 40):
        self.device_name = device_name or ""
        self.buffer_ms = max(10, int(buffer_ms))
        self._lock = threading.Lock()
        self._voices: list[_Voice] = []
        self._cache: dict[str, tuple[float, np.ndarray]] = {}
        self._stream = None
        self._creating = False
        self.last_error: str = ""
        self.output_latency_s: Optional[float] = None

    # ---------- 设备 ----------
    @staticmethod
    def list_output_devices() -> list[dict]:
        try:
            import sounddevice as sd
        except Exception as exc:  # noqa: BLE001
            log.warning("sounddevice unavailable: %s", exc)
            return []
        out = []
        try:
            hostapis = sd.query_hostapis()
            for idx, d in enumerate(sd.query_devices()):
                if d.get("max_output_channels", 0) <= 0:
                    continue
                api = hostapis[d["hostapi"]]["name"] if d.get("hostapi") is not None else ""
                out.append({"index": idx, "name": d["name"], "hostapi": api,
                            "channels": d["max_output_channels"],
                            "default_samplerate": d.get("default_samplerate", 0)})
        except Exception as exc:  # noqa: BLE001
            log.warning("query devices failed: %s", exc)
        return out

    def _find_device_index(self) -> Optional[int]:
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            hostapis = sd.query_hostapis()
            if not self.device_name:
                # 未指定设备时优先使用 WASAPI 默认输出（低延迟），否则用 sounddevice 默认
                for hi, h in enumerate(hostapis):
                    if "WASAPI" in h.get("name", ""):
                        di = h.get("default_output_device")
                        if di is not None and di >= 0 and devices[di].get("max_output_channels", 0) > 0:
                            return int(di)
                        break
                return None
            fallback = None
            for idx, d in enumerate(devices):
                if d.get("max_output_channels", 0) > 0 and d["name"] == self.device_name:
                    api = hostapis[d["hostapi"]]["name"] if d.get("hostapi") is not None else ""
                    if "WASAPI" in api:
                        return idx
                    if fallback is None:
                        fallback = idx
            return fallback
        except Exception:  # noqa: BLE001
            return None

    def set_device(self, device_name: str) -> None:
        self.device_name = device_name or ""
        self._restart_stream()

    def warmup(self) -> bool:
        """启动时预先打开输出流，避免首次触发热键时才冷启动音频设备造成延迟。"""
        return self._try_ensure_stream()

    def _restart_stream(self) -> None:
        self._stop_stream()
        if self._voices:
            self._try_ensure_stream()

    def _stop_stream(self) -> None:
        s = self._stream
        self._stream = None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:  # noqa: BLE001
                pass

    def _try_ensure_stream(self) -> bool:
        if self._stream is not None:
            return True
        if self._creating:
            return False
        self._creating = True
        try:
            import sounddevice as sd
            blocksize = 256 if self.buffer_ms <= 20 else 512 if self.buffer_ms <= 40 else 1024
            idx = self._find_device_index()
            kwargs = dict(samplerate=STREAM_SR, channels=1, dtype="float32", blocksize=blocksize,
                          latency="low", callback=self._callback)
            if idx is not None:
                kwargs["device"] = idx
            stream = sd.OutputStream(**kwargs)
            stream.start()
            self._stream = stream
            try:
                self.output_latency_s = float(stream.latency)
            except Exception:  # noqa: BLE001
                self.output_latency_s = None
            self.last_error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"音频输出设备打开失败: {exc}"
            log.warning(self.last_error)
            self._stream = None
            return False
        finally:
            self._creating = False

    # ---------- 播放 ----------
    def _load(self, path: Path) -> Optional[np.ndarray]:
        key = str(path)
        try:
            mtime = path.stat().st_mtime
            cached = self._cache.get(key)
            if cached and cached[0] == mtime:
                return cached[1]
            arr = read_wav(path, STREAM_SR)
            self._cache[key] = (mtime, arr)
            return arr
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"音效读取失败 {path.name}: {exc}"
            log.warning(self.last_error)
            return None

    def play(self, sound_path: str, volume: float = 0.8, uid: str = "",
             on_start: Optional[Callable[[str, float, float], None]] = None) -> tuple[bool, str]:
        """非阻塞播放。返回 (是否已入队, 错误信息)。"""
        p = resolve_sound_path(sound_path)
        if p is None:
            self.last_error = f"音效文件不存在: {sound_path}"
            return False, self.last_error
        data = self._load(p)
        if data is None or len(data) == 0:
            return False, self.last_error or "音效为空"
        if not self._try_ensure_stream():
            return False, self.last_error or "音频设备不可用"
        v = _Voice(uid, data, max(0.0, min(1.0, volume)), on_start)
        with self._lock:
            self._voices.append(v)
        return True, ""

    def stop_all(self) -> None:
        with self._lock:
            self._voices.clear()

    def shutdown(self) -> None:
        self.stop_all()
        self._stop_stream()

    def _callback(self, outdata, frames, time_info, status) -> None:  # PortAudio 线程
        try:
            outdata.fill(0.0)
        except Exception:  # noqa: BLE001
            return
        if not self._voices:
            return
        started: list[_Voice] = []
        still: list[_Voice] = []
        try:
            with self._lock:
                for v in self._voices:
                    if not v.started:
                        v.started = True
                        started.append(v)
                    remaining = len(v.data) - v.pos
                    n = min(frames, remaining)
                    if n > 0:
                        outdata[:n, 0] += v.data[v.pos:v.pos + n] * v.volume
                        v.pos += n
                    if v.pos < len(v.data):
                        still.append(v)
                self._voices = still
            np.clip(outdata, -1.0, 1.0, out=outdata)
        except Exception:  # noqa: BLE001
            return
        if started:
            now_utc = time.time()
            now_mono = time.monotonic()
            for v in started:
                cb = v.on_start
                if cb is not None:
                    try:
                        cb(v.uid, now_mono, now_utc)
                    except Exception:  # noqa: BLE001
                        pass
