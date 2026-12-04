"""把假声卡、假服务器和 Engine 接在一起跑一遍，检查整条链路。"""

import asyncio
import threading
import time

import numpy as np
from PySide6.QtWidgets import QApplication
from websockets.asyncio.server import serve

from live_translator import audio, config, protocol
from live_translator.engine import Engine
from tests.test_core import FakeServer


class FakePlayer:
    instances = []

    def __init__(self, device):
        self.device, self.rate, self.channels = device, device["rate"], device["channels"]
        self.samples = 0
        self.cleared = 0
        self.closed = False
        FakePlayer.instances.append(self)

    def push(self, mono):
        self.samples += mono.size

    def clear(self):
        self.cleared += 1

    def close(self):
        self.closed = True


class FakeCapture:
    """以 48kHz 持续送入正弦波，模拟麦克风。"""

    def __init__(self, device, on_audio):
        self.rate = device["rate"]
        self._alive = True
        self.closed = False

        def loop():
            block = (0.2 * np.sin(2 * np.pi * 300 * np.arange(960) / 48000)).astype(np.float32)
            while self._alive:
                on_audio(block)
                time.sleep(0.004)

        threading.Thread(target=loop, daemon=True).start()

    def close(self):
        self._alive = False
        self.closed = True


def test_engine_end_to_end(monkeypatch, tmp_path):
    FakePlayer.instances.clear()
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    cable = {"index": 1, "name": "CABLE Input", "rate": 48000, "channels": 2}
    phones = {"index": 2, "name": "Headphones", "rate": 44100, "channels": 2}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], [cable, phones]))
    monkeypatch.setattr(audio, "Player", FakePlayer)
    monkeypatch.setattr(audio, "Capture", FakeCapture)
    monkeypatch.setattr(config, "log_dir", lambda: tmp_path)

    server = FakeServer()
    ready = threading.Event()
    box = {}

    def serve_thread():
        async def main():
            box["stop"] = asyncio.Event()
            async with serve(server.handler, "127.0.0.1", 0) as srv:
                box["port"] = srv.sockets[0].getsockname()[1]
                box["loop"] = asyncio.get_running_loop()
                ready.set()
                await box["stop"].wait()

        asyncio.run(main())

    thread = threading.Thread(target=serve_thread, daemon=True)
    thread.start()
    assert ready.wait(5)

    app = QApplication.instance() or QApplication([])
    engine = Engine()
    statuses, texts, levels, voices = [], [], [], []
    engine.voice_confirmed.connect(lambda requested, confirmed: voices.append((requested, confirmed)))
    engine.status.connect(lambda s, m: statuses.append((s, m)))
    engine.text.connect(lambda side, t, final: texts.append((side, t, final)))
    engine.level.connect(levels.append)

    cfg = dict(config.DEFAULTS)
    cfg.update(
        api_key="sk-test",
        endpoint_override=f"ws://127.0.0.1:{box['port']}/rt",
        output_device="CABLE Input",
        monitor_device="Headphones",
    )
    engine.start(cfg)

    def pump(until, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            app.processEvents()
            if until():
                return True
            time.sleep(0.01)
        return False

    assert pump(lambda: ("tgt", "Hello everyone", True) in texts), statuses
    assert ("src", "大家好", True) in texts
    assert ("tgt", "Hello ", False) in texts and ("tgt", "Hello everyone", False) in texts
    assert any(level > 0.05 for level in levels)

    # 译音 2400 个采样（24kHz，0.1 秒）应分别转成两个设备各自的采样率
    main_player, monitor_player = FakePlayer.instances
    assert pump(lambda: main_player.samples > 0 and monitor_player.samples > 0)
    assert abs(main_player.samples - 4800) <= 2
    assert abs(monitor_player.samples - 4410) <= 2
    # 麦克风 48kHz 被转成 16kHz 后按整包发出
    assert server.audio_bytes > 0 and server.audio_bytes % protocol.CHUNK_BYTES == 0

    # 原声直通：不再往服务器发音频，麦克风原声直接进输出设备
    engine.set_passthrough(True)
    time.sleep(0.3)
    sent_before, played_before = server.audio_bytes, main_player.samples
    time.sleep(0.5)
    assert server.audio_bytes - sent_before <= protocol.CHUNK_BYTES * 2
    assert main_player.samples - played_before > 4800
    assert main_player.cleared == 1
    engine.set_passthrough(False)

    engine.stop()
    assert pump(lambda: statuses and statuses[-1][0] == "stopped")
    engine.wait(5)
    assert not engine.is_running()
    assert main_player.closed and monitor_player.closed
    assert server.finished == 1

    logs = list(tmp_path.glob("*.txt"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8")
    assert "中文：大家好" in content and "英文：Hello everyone" in content
    # 日志里留有"发了什么设置、服务器确认了什么"，音色不对时可以对照
    assert "发给服务器的设置：" in content and '"enable_voice_clone": true' in content
    assert "服务器确认的设置：" in content and "sk-test" not in content  # 密钥不会写进日志
    assert voices == [("default", "default")]

    box["loop"].call_soon_threadsafe(box["stop"].set)
    thread.join(5)


def test_engine_reports_missing_microphone(monkeypatch, tmp_path):
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([], []))
    monkeypatch.setattr(config, "log_dir", lambda: tmp_path)
    app = QApplication.instance() or QApplication([])
    engine = Engine()
    statuses = []
    engine.status.connect(lambda s, m: statuses.append((s, m)))
    engine.start(dict(config.DEFAULTS))
    deadline = time.time() + 5
    while time.time() < deadline and not statuses:
        app.processEvents()
        time.sleep(0.01)
    engine.wait(5)
    assert statuses and statuses[-1][0] == "fatal" and "麦克风" in statuses[-1][1]


def test_volume_slider_takes_effect_on_the_next_audio_chunk():
    class Recorder:
        def __init__(self):
            self.peak = 0.0

        def push(self, mono):
            self.peak = float(np.max(np.abs(mono)))

    engine = Engine()
    recorder = Recorder()
    engine._players = [(recorder, audio.Resampler(24000, 24000), None)]
    on_event = engine._on_event_factory()
    chunk = (np.full(240, 8000, dtype="<i2")).tobytes()

    on_event("audio", chunk)
    assert abs(recorder.peak - 8000 / 32768) < 1e-3
    engine.set_gain(2.0)
    on_event("audio", chunk)
    assert abs(recorder.peak - 16000 / 32768) < 1e-3
    engine.set_gain(0.5)
    on_event("audio", chunk)
    assert abs(recorder.peak - 4000 / 32768) < 1e-3
    engine.set_gain(10.0)  # 放大过头时削顶，不会爆音溢出
    on_event("audio", chunk)
    assert recorder.peak <= 1.0
