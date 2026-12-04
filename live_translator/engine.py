"""把声卡和翻译连接串起来，并用信号通知界面。"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, Signal

from . import audio, comments, config, protocol, voice_providers
from .client import TranslatorClient


class LatencyMeter:
    """估算"开口说话 → 听到英文"隔了多久。

    只用本机能看到的两件事：麦克风从安静变成有声音的时刻，和之后第一段英文语音到达的时刻。
    所以是近似值：环境噪音、连续不停地说，都会让个别读数不准。
    """

    LOUD = 0.012  # 麦克风音量（RMS）超过这个算"在说话"
    QUIET_GAP = 0.7  # 安静这么久之后再出声，才算新的一句
    AUDIO_GAP = 1.0  # 英文停了这么久之后再来，才算新的一段
    STALE = 20.0  # 开口这么久还没等到英文，这次就不算了

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._last_loud = -1e9
        self._last_audio = -1e9
        self._onset: float | None = None
        self.samples: list[float] = []

    def mic(self, rms: float, now: float) -> None:
        if rms < self.LOUD:
            return
        if now - self._last_loud > self.QUIET_GAP and (self._onset is None or now - self._onset > self.STALE):
            self._onset = now
        self._last_loud = now

    def audio(self, now: float) -> float | None:
        """收到一段英文语音。是新一段的开头、并且对得上一次开口时，返回延时秒数。"""
        fresh = now - self._last_audio > self.AUDIO_GAP
        self._last_audio = now
        if not fresh or self._onset is None:
            return None
        delay, self._onset = now - self._onset, None
        if not 0.2 <= delay <= self.STALE:
            return None
        self.samples = (self.samples + [delay])[-20:]
        return delay

    def average(self) -> float:
        return sum(self.samples) / len(self.samples) if self.samples else 0.0


class Engine(QObject):
    # 状态：idle / connecting / live / reconnecting / stopped / fatal
    status = Signal(str, str)
    # (哪一边: "src" 原文 / "tgt" 译文, 文字, 是否已定稿)
    text = Signal(str, str, bool)
    level = Signal(float)
    notice = Signal(str)
    # (已发送的语音秒数, 已收到的译音秒数)，大约每秒更新一次
    usage = Signal(float, float)
    # (软件要求的音色, 服务器确认采用的音色)
    voice_confirmed = Signal(str, str)
    # (最近一句的延时秒数, 最近 20 句的平均)
    latency = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._client: TranslatorClient | None = None
        self._passthrough = False
        self._partials: dict[tuple[str, str], str] = {}
        self._players: list = []
        self._gain = 1.0
        self._mic_boost = 1.0
        self._provider = "aliyun"
        self._switch_to: dict | None = None
        self._latency = LatencyMeter()
        self._received_samples = 0
        self._requested_voice = ""
        self._log = None

    # ---- 界面调用 ----
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg: dict) -> None:
        if self.is_running():
            return
        self._partials.clear()
        self._thread = threading.Thread(target=self._run, args=(dict(cfg),), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        client = self._client
        if client is not None:
            client.stop()

    def wait(self, timeout: float = 5.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def set_gain(self, gain: float) -> None:
        """英文音量，拖动滑块时立即生效。"""
        self._gain = max(0.0, float(gain))

    def set_mic_boost(self, boost: float) -> None:
        """麦克风放大倍数，拖动滑块时立即生效。"""
        self._mic_boost = min(8.0, max(0.1, float(boost)))

    def reconfigure(self, cfg: dict) -> bool:
        """翻译进行中修改了术语表 / 音色 / 账号设置：用新设置重连（约一两秒）。"""
        self.set_gain(cfg.get("output_gain", 1.0) or 1.0)
        client = self._client
        if client is None:
            return False
        if voice_providers.provider_of(cfg) != self._provider:
            # 换了一家翻译服务：结束当前这家的连接，工作线程会用新的服务接着翻译
            self._switch_to = dict(cfg)
            client.stop()
        else:
            client.reconfigure(cfg)
        return True

    def play_clip(self, mono: np.ndarray, rate: int) -> bool:
        """把一段现成的声音（快捷话）送到直播输出和监听耳机。没在翻译时返回 False。"""
        players = list(self._players)
        if not self.is_running() or not players or mono.size == 0:
            return False
        gain = self._gain
        clip = np.clip(mono * gain, -1.0, 1.0) if gain != 1.0 else mono
        for player, _, _ in players:
            player.push(audio.Resampler(rate, player.rate).process(clip.astype(np.float32)))
        return True

    def set_passthrough(self, on: bool) -> None:
        """原声直通：暂停翻译，把麦克风原声直接送到输出。"""
        self._passthrough = bool(on)
        if on:
            for player, _, _ in list(self._players):
                player.clear()

    # ---- 工作线程 ----
    def _run(self, cfg: dict) -> None:
        capture = None
        self._players = []
        try:
            inputs, outputs = audio.list_devices()
            mic = audio.find_device(inputs, cfg.get("input_device", ""))
            out = audio.find_device(outputs, cfg.get("output_device", ""))
            if mic is None:
                raise audio.AudioError("找不到麦克风。请检查设备是否接好，然后点「刷新设备」重新选择。")
            if out is None:
                raise audio.AudioError("找不到输出设备。请点「刷新设备」重新选择。")

            targets = [out]
            monitor_name = cfg.get("monitor_device", "")
            if monitor_name and monitor_name != out["name"]:
                monitor = audio.find_device(outputs, monitor_name)
                if monitor is not None:
                    targets.append(monitor)
            for dev in targets:
                player = audio.Player(dev)
                self._players.append(
                    (
                        player,
                        audio.Resampler(protocol.OUTPUT_RATE, player.rate),  # 译音 → 设备
                        audio.Resampler(mic["rate"], player.rate),  # 原声直通 → 设备
                    )
                )

            self.set_gain(cfg.get("output_gain", 1.0) or 1.0)
            self.set_mic_boost(cfg.get("mic_boost", 1.0) or 1.0)
            self._latency.reset()
            live: dict = {}  # 当前这家服务的连接和配套的重采样器；中途换服务时整个换掉

            def connect_to(settings: dict) -> None:
                self._provider = voice_providers.provider_of(settings)
                fresh = voice_providers.make_client(settings, self._on_event_factory(), self._on_status)
                live["to_model"] = audio.Resampler(mic["rate"], fresh.input_rate)
                live["sent_before"] = live.get("sent_before", 0.0) + (
                    live["client"].sent_bytes / (live["client"].input_rate * 2.0) if "client" in live else 0.0
                )
                live["client"] = fresh
                self._client = fresh

            self._switch_to = None
            connect_to(cfg)
            self._open_log()
            self._write_log("语音翻译服务", voice_providers.NAMES[self._provider])
            self._received_samples = 0
            self.usage.emit(0.0, 0.0)
            meter = {"n": 0}

            def on_audio(mono: np.ndarray) -> None:
                client, to_model = live["client"], live["to_model"]
                meter["n"] += 1
                boost = self._mic_boost
                if boost != 1.0:
                    mono = np.clip(mono * boost, -1.0, 1.0)
                rms = float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0
                if not self._passthrough:
                    self._latency.mic(rms, time.monotonic())
                if meter["n"] % 3 == 0:
                    self.level.emit(rms)
                if meter["n"] % 50 == 0:
                    self.usage.emit(
                        live["sent_before"] + client.sent_bytes / (client.input_rate * 2.0),
                        self._received_samples / float(protocol.OUTPUT_RATE),
                    )
                if self._passthrough:
                    for player, _, direct in self._players:
                        player.push(direct.process(mono))
                    return
                pcm = np.clip(to_model.process(mono), -1.0, 1.0)
                client.feed((pcm * 32767.0).astype("<i2").tobytes())

            capture = audio.Capture(mic, on_audio)
            while True:
                asyncio.run(live["client"].run())
                switch, self._switch_to = self._switch_to, None
                if switch is None:
                    break
                connect_to(switch)
                self._write_log("语音翻译服务", "切换到 " + voice_providers.NAMES[self._provider])
        except audio.AudioError as exc:
            self.status.emit("fatal", str(exc))
        except Exception as exc:  # 兜底：任何意外都告诉用户，而不是悄悄死掉
            self.status.emit("fatal", f"出现意外错误：{type(exc).__name__}: {exc}")
        finally:
            if capture is not None:
                capture.close()
            for player, _, _ in self._players:
                player.close()
            self._players = []
            self._client = None
            self._close_log()
            self.level.emit(0.0)

    def _on_status(self, state: str, message: str) -> None:
        if state == "stopped" and self._switch_to is not None:
            return  # 只是在换翻译服务，不是真的停了
        self.status.emit(state, message)
        if state in ("reconnecting", "fatal"):
            self._write_log("状态", message)

    def _on_event_factory(self):
        def on_event(kind: str, *args) -> None:
            if kind == "audio":
                if self._passthrough:
                    return
                pcm = np.frombuffer(args[0][: len(args[0]) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
                self._received_samples += pcm.size
                delay = self._latency.audio(time.monotonic())
                if delay is not None:
                    self.latency.emit(delay, self._latency.average())
                    self._write_log("延时", f"开口到出英文约 {delay:.1f} 秒")
                gain = self._gain
                if gain != 1.0:
                    pcm = np.clip(pcm * gain, -1.0, 1.0)
                for player, from_model, _ in self._players:
                    player.push(from_model.process(pcm))
            elif kind in ("src_delta", "tgt_delta"):
                side = kind[:3]
                key = (side, args[0])
                self._partials[key] = self._partials.get(key, "") + args[1]
                self.text.emit(side, self._partials[key], False)
            elif kind in ("src_partial", "tgt_partial"):
                side = kind[:3]
                self._partials[(side, args[0])] = args[1]
                self.text.emit(side, args[1], False)
            elif kind in ("src_final", "tgt_final"):
                side = kind[:3]
                final = args[1] or self._partials.get((side, args[0]), "")
                self._partials.pop((side, args[0]), None)
                if final.strip():
                    self.text.emit(side, final.strip(), True)
                    self._write_log("中文" if side == "src" else "英文", final.strip())
                else:
                    self.text.emit(side, "", False)
            elif kind == "error":
                self.notice.emit(args[0])
                self._write_log("报错", args[0])
            elif kind == "sent":
                self._requested_voice = str(args[0].get("voice") or "")
                self._write_log("发给服务器的设置", json.dumps(args[0], ensure_ascii=False))
            elif kind == "session":
                stage, session = args[0], args[1]
                self._write_log(
                    "服务器确认的设置" if stage == "updated" else "服务器的初始设置",
                    json.dumps(session, ensure_ascii=False)[:4000],
                )
                if stage == "updated":
                    self.voice_confirmed.emit(self._requested_voice, protocol.confirmed_voice(session))

        return on_event

    # ---- 日志 ----
    def _open_log(self) -> None:
        try:
            folder = config.log_dir()
            folder.mkdir(parents=True, exist_ok=True)
            name = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S") + ".txt"
            self._log = open(folder / name, "a", encoding="utf-8")
        except Exception:
            self._log = None

    def _write_log(self, tag: str, message: str) -> None:
        log = self._log
        if log is None:
            return
        try:
            log.write(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {tag}：{message}\n")
            log.flush()
        except Exception:
            pass

    def _close_log(self) -> None:
        log, self._log = self._log, None
        if log is not None:
            try:
                log.close()
            except Exception:
                pass


def trim_silence(mono: np.ndarray, rate: int, floor: float = 0.01, pad: float = 0.06) -> np.ndarray:
    """去掉开头和结尾的空白，这样点一下就立刻出声。"""
    loud = np.flatnonzero(np.abs(mono) > floor)
    if loud.size == 0:
        return mono[:0]
    extra = int(rate * pad)
    return mono[max(0, int(loud[0]) - extra): min(mono.size, int(loud[-1]) + extra + 1)]


class PhraseMaker(QObject):
    """做一句快捷话：你用中文说一遍，把翻译服务用你的音色说出的英文录下来存好。

    走的就是直播时的同一条翻译通道，所以音色、术语表都和直播一致。
    """

    QUIET_AFTER = 2.5  # 英文说完、你也不说了，安静这么久就自动收尾
    MAX_SECONDS = 45.0
    LOUD = 0.012

    status = Signal(str, str)  # connecting / listening / idle
    text = Signal(str, str)  # (目前听到的中文, 目前翻出的英文)
    level = Signal(float)
    finished = Signal(object, str, str)  # (单声道 float32 24kHz, 中文, 英文)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._client: TranslatorClient | None = None
        self._cancelled = False
        self._finish_at: float | None = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg: dict) -> None:
        if self.is_running():
            return
        self._cancelled, self._finish_at = False, None
        self._thread = threading.Thread(target=self._run, args=(dict(cfg),), daemon=True)
        self._thread.start()

    def finish(self) -> None:
        """用户点了"说完了"：不再收新的话，等英文出完就收尾。"""
        if self._finish_at is None:
            self._finish_at = time.monotonic()

    def cancel(self) -> None:
        self._cancelled = True
        client = self._client
        if client is not None:
            client.stop()

    def wait(self, timeout: float = 5.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, cfg: dict) -> None:
        capture = None
        chunks: list[np.ndarray] = []
        zh: list[str] = []
        en: list[str] = []
        state = {"ready": None, "last_audio": 0.0, "last_loud": 0.0, "problem": "", "n": 0}
        try:
            inputs, _ = audio.list_devices()
            mic = audio.find_device(inputs, cfg.get("input_device", ""))
            if mic is None:
                raise audio.AudioError("找不到麦克风。请到「直播」页点「刷新设备」重新选择。")
            boost = min(8.0, max(0.1, float(cfg.get("mic_boost", 1.0) or 1.0)))

            def on_event(kind: str, *args) -> None:
                if kind == "audio":
                    pcm = np.frombuffer(args[0][: len(args[0]) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
                    chunks.append(pcm)
                    state["last_audio"] = time.monotonic()
                elif kind in ("src_final", "tgt_final") and (args[1] or "").strip():
                    (zh if kind == "src_final" else en).append(args[1].strip())
                    self.text.emit("".join(zh), " ".join(en))
                elif kind == "error":
                    state["problem"] = args[0]

            def on_status(status: str, message: str) -> None:
                if status == "connecting":
                    self.status.emit("connecting", "正在连接翻译服务…")
                elif status == "live":
                    state["ready"] = state["last_loud"] = time.monotonic()
                    self.status.emit("listening", "已连上，现在用中文把这句话说一遍，说完点「说完了」。")
                elif status in ("reconnecting", "fatal"):
                    state["problem"] = message
                    client.stop()

            client = voice_providers.make_client(cfg, on_event, on_status)
            to_model = audio.Resampler(mic["rate"], client.input_rate)
            self._client = client

            def on_audio(mono: np.ndarray) -> None:
                if boost != 1.0:
                    mono = np.clip(mono * boost, -1.0, 1.0)
                rms = float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0
                state["n"] += 1
                if state["n"] % 3 == 0:
                    self.level.emit(rms)
                now = time.monotonic()
                pcm = np.clip(to_model.process(mono), -1.0, 1.0)
                if self._finish_at is not None:
                    pcm = np.zeros_like(pcm)  # 说完了：只送静音，让服务器把最后一句收尾
                elif rms >= self.LOUD:
                    state["last_loud"] = now
                client.feed((pcm * 32767.0).astype("<i2").tobytes())
                if state["ready"] is None:
                    return
                quiet = now - max(state["last_audio"], state["last_loud"], self._finish_at or 0.0)
                if (
                    (chunks and en and quiet > self.QUIET_AFTER)
                    or (self._finish_at is not None and now - self._finish_at > 12.0)
                    or now - state["ready"] > self.MAX_SECONDS
                ):
                    client.stop()

            capture = audio.Capture(mic, on_audio)
            asyncio.run(client.run())
        except audio.AudioError as exc:
            state["problem"] = str(exc)
        except Exception as exc:
            state["problem"] = f"出现意外错误：{type(exc).__name__}: {exc}"
        finally:
            if capture is not None:
                capture.close()
            self._client = None
            self.level.emit(0.0)

        self.status.emit("idle", "")
        if self._cancelled:
            return
        mono = trim_silence(np.concatenate(chunks), protocol.OUTPUT_RATE) if chunks else np.zeros(0, dtype=np.float32)
        if mono.size < protocol.OUTPUT_RATE // 10:
            self.failed.emit(state["problem"] or "没有录到英文。请检查麦克风，离近一点、声音大一点再试一次。")
            return
        self.finished.emit(mono.astype(np.float32), "".join(zh), " ".join(en))


class Recorder(QObject):
    """录一小段麦克风声音，用来创建音色。录满上限会自动停。"""

    level = Signal(float)
    progress = Signal(float)  # 已录秒数
    finished = Signal(object, int)  # (单声道 float32 数组, 采样率)
    failed = Signal(str)

    def __init__(self, max_seconds: float, parent=None):
        super().__init__(parent)
        self.max_seconds = max_seconds
        self._capture = None
        self._chunks: list[np.ndarray] = []
        self._samples = 0
        self._rate = 0
        self._lock = threading.Lock()
        self._done = True

    def is_recording(self) -> bool:
        return not self._done

    def start(self, device_name: str) -> None:
        if self.is_recording():
            return
        inputs, _ = audio.list_devices()
        mic = audio.find_device(inputs, device_name)
        if mic is None:
            self.failed.emit("找不到麦克风。请到「直播」页点「刷新设备」重新选择。")
            return
        self._chunks, self._samples, self._rate, self._done = [], 0, mic["rate"], False
        try:
            self._capture = audio.Capture(mic, self._on_audio)
        except audio.AudioError as exc:
            self._done = True
            self.failed.emit(str(exc))

    def _on_audio(self, mono: np.ndarray) -> None:
        with self._lock:
            if self._done:
                return
            self._chunks.append(mono.copy())
            self._samples += mono.size
            seconds = self._samples / float(self._rate)
        self.level.emit(float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0)
        self.progress.emit(seconds)
        if seconds >= self.max_seconds:
            # 不能在声卡的回调线程里关闭声卡自己，交给另一个线程去停
            threading.Thread(target=self.stop, daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
            chunks, rate = self._chunks, self._rate
            self._chunks = []
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.close()
        mono = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        self.level.emit(0.0)
        self.finished.emit(mono[: int(rate * self.max_seconds)], rate)


class MicTester(QObject):
    """不开始翻译也能看麦克风有没有收到声音。只读音量，不录音、不上传。"""

    level = Signal(float)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._capture = None
        self.blocks = 0  # 这次测试里声卡送来了多少块数据；一直是 0 说明设备根本没在工作
        self.device: dict | None = None  # 这次测试用的是哪个设备

    def is_running(self) -> bool:
        return self._capture is not None

    def _on_audio(self, mono: np.ndarray) -> None:
        self.blocks += 1
        self.level.emit(float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0)

    def start(self, device_name: str) -> bool:
        self.stop()
        self.blocks = 0
        inputs, _ = audio.list_devices()
        mic = audio.find_device(inputs, device_name)
        if mic is None:
            self.failed.emit("找不到麦克风。请检查设备是否接好，然后点「刷新设备」重新选择。")
            return False
        self.device = mic
        try:
            self._capture = audio.Capture(mic, self._on_audio)
        except audio.AudioError as exc:
            self.failed.emit(str(exc))
            return False
        return True

    def stop(self) -> None:
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.close()
            self.level.emit(0.0)


class Preview:
    """把一段录音放出来听一听。"""

    def __init__(self):
        self._player = None

    def play(self, mono: np.ndarray, rate: int, device_name: str) -> float:
        """开始播放，返回时长（秒）。找不到设备或打不开时抛 AudioError。"""
        self.stop()
        _, outputs = audio.list_devices()
        device = audio.find_device(outputs, device_name) or audio.find_device(outputs, "")
        if device is None:
            raise audio.AudioError("找不到可以播放声音的设备。")
        self._player = audio.Player(device)
        self._player.push(audio.Resampler(rate, self._player.rate).process(mono))
        return mono.size / float(rate)

    def stop(self) -> None:
        player, self._player = self._player, None
        if player is not None:
            player.close()


class CommentEngine(QObject):
    """弹幕翻译的后台线程。和语音翻译互相独立，一个出问题不影响另一个。"""

    # 状态：connecting / live / reconnecting / warning / stopped / fatal
    status = Signal(str, str)
    item = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._pipeline: comments.CommentPipeline | None = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg: dict, source=None) -> None:
        if self.is_running():
            return
        cfg = dict(cfg)
        source = source or comments.TikTokSource(cfg.get("tiktok_username", ""), cfg.get("euler_api_key", ""))
        self._pipeline = comments.CommentPipeline(cfg, source, self.item.emit, self.status.emit)
        self._thread = threading.Thread(target=self._run, args=(self._pipeline,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        pipeline = self._pipeline
        if pipeline is not None:
            pipeline.stop()

    def update_cfg(self, cfg: dict) -> None:
        """弹幕连接不用断开，直接换用新的 Key / 模型 / 术语表，下一批弹幕就生效。"""
        pipeline = self._pipeline
        if pipeline is not None:
            pipeline.update_cfg(dict(cfg))

    def wait(self, timeout: float = 5.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, pipeline: comments.CommentPipeline) -> None:
        try:
            asyncio.run(pipeline.run())
        except Exception as exc:
            self.status.emit("fatal", f"弹幕功能出现意外错误：{type(exc).__name__}: {exc}")
