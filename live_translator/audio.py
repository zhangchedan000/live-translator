"""声卡相关：列出设备、采集麦克风、播放到指定设备、采样率转换。"""

from __future__ import annotations

import collections
import threading

import numpy as np

try:
    import sounddevice as sd

    SD_ERROR = ""
except Exception as exc:  # 没有声卡驱动的环境（比如构建服务器）
    sd = None
    SD_ERROR = str(exc)

MAX_BUFFER_SECONDS = 30.0


class AudioError(RuntimeError):
    """给用户看的中文报错。"""


def _wasapi_index():
    for i, api in enumerate(sd.query_hostapis()):
        if "WASAPI" in api["name"]:
            return i, api
    return None, None


def list_devices(rescan: bool = False) -> tuple[list[dict], list[dict]]:
    """返回 (输入设备, 输出设备)。Windows 上只列 WASAPI 这一组，避免同一设备重复出现。

    rescan=True 会重新扫描硬件（能发现刚插上的设备），但会打断正在使用的声音流，
    所以只能在没有翻译的时候用。
    """
    if sd is None:
        return [], []
    if rescan:
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
    api_index, api = _wasapi_index()
    inputs: list[dict] = []
    outputs: list[dict] = []
    for index, dev in enumerate(sd.query_devices()):
        if api_index is not None and dev["hostapi"] != api_index:
            continue
        info = {"index": index, "name": dev["name"], "rate": int(dev["default_samplerate"])}
        if dev["max_input_channels"] > 0:
            inputs.append({**info, "channels": min(2, dev["max_input_channels"])})
        if dev["max_output_channels"] > 0:
            outputs.append({**info, "channels": min(2, dev["max_output_channels"])})
    if api is not None:
        default_in, default_out = api.get("default_input_device", -1), api.get("default_output_device", -1)
    else:
        default_in, default_out = sd.default.device
    inputs.sort(key=lambda d: d["index"] != default_in)
    outputs.sort(key=lambda d: d["index"] != default_out)
    return inputs, outputs


def find_device(devices: list[dict], name: str) -> dict | None:
    """按名字找设备；名字为空时用系统默认（列表第一个）。"""
    if not devices:
        return None
    if not name:
        return devices[0]
    for dev in devices:
        if dev["name"] == name:
            return dev
    return None


def looks_like_virtual_cable(name: str) -> bool:
    lowered = name.lower()
    return "cable" in lowered or "voicemeeter" in lowered or "virtual" in lowered


class Resampler:
    """流式采样率转换（线性插值，降采样前做简单平滑），语音够用。"""

    def __init__(self, src_rate: int, dst_rate: int):
        self.src = int(src_rate)
        self.dst = int(dst_rate)
        self.step = self.src / self.dst
        self.box = max(1, int(round(self.step))) if self.src > self.dst else 1
        self._tail = np.zeros(self.box - 1, dtype=np.float32)
        self._prev = np.float32(0.0)
        self._pos = 1.0

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32)
        if x.size == 0 or self.src == self.dst:
            return x
        if self.box > 1:
            padded = np.concatenate([self._tail, x])
            self._tail = padded[-(self.box - 1):]
            x = np.convolve(padded, np.full(self.box, 1.0 / self.box, dtype=np.float32), mode="valid")
        n = x.size
        y = np.concatenate([[self._prev], x])
        count = int(np.ceil((n - self._pos) / self.step)) if self._pos < n else 0
        if count > 0:
            positions = self._pos + self.step * np.arange(count)
            out = np.interp(positions, np.arange(n + 1), y).astype(np.float32)
            self._pos = float(positions[-1] + self.step) - n
        else:
            out = np.zeros(0, dtype=np.float32)
            self._pos -= n
        self._prev = x[-1]
        return out


class Player:
    """把单声道声音播放到指定输出设备。"""

    def __init__(self, device: dict):
        if sd is None:
            raise AudioError(f"声卡组件加载失败：{SD_ERROR}")
        self.device = device
        self.rate = device["rate"]
        self.channels = device["channels"]
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._queued = 0
        self._lock = threading.Lock()
        try:
            self._stream = sd.OutputStream(
                device=device["index"],
                samplerate=self.rate,
                channels=self.channels,
                dtype="float32",
                latency="low",
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            raise AudioError(f"无法打开输出设备「{device['name']}」：{exc}") from exc

    def push(self, mono: np.ndarray) -> None:
        if mono.size == 0:
            return
        with self._lock:
            self._chunks.append(mono)
            self._queued += mono.size
            limit = int(self.rate * MAX_BUFFER_SECONDS)
            while self._queued > limit and len(self._chunks) > 1:
                self._queued -= self._chunks.popleft().size

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._queued = 0

    def _callback(self, outdata, frames, time_info, status) -> None:
        filled = 0
        with self._lock:
            while filled < frames and self._chunks:
                chunk = self._chunks[0]
                take = min(frames - filled, chunk.size)
                outdata[filled:filled + take, :] = chunk[:take, None]
                filled += take
                self._queued -= take
                if take == chunk.size:
                    self._chunks.popleft()
                else:
                    self._chunks[0] = chunk[take:]
        if filled < frames:
            outdata[filled:, :] = 0.0

    def close(self) -> None:
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass


class Capture:
    """采集麦克风，回调里给出单声道 float32（设备原始采样率）。"""

    def __init__(self, device: dict, on_audio):
        if sd is None:
            raise AudioError(f"声卡组件加载失败：{SD_ERROR}")
        self.device = device
        self.rate = device["rate"]
        self._on_audio = on_audio
        try:
            self._stream = sd.InputStream(
                device=device["index"],
                samplerate=self.rate,
                channels=device["channels"],
                dtype="float32",
                blocksize=max(1, self.rate // 50),
                latency="low",
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            raise AudioError(
                f"无法打开麦克风「{device['name']}」：{exc}\n"
                "请检查 Windows 设置 → 隐私和安全性 → 麦克风，是否允许桌面应用访问。"
            ) from exc

    def _callback(self, indata, frames, time_info, status) -> None:
        mono = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0].copy()
        self._on_audio(mono)

    def close(self) -> None:
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass
