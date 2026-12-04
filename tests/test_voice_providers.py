"""语音翻译可以换服务：Azure Live Interpreter、OpenAI 实时翻译。用假的服务端 / 假的 SDK 来测。"""
import asyncio
import base64
import json
import struct
import threading
import time
import types

import numpy as np
import pytest
from websockets.asyncio.server import serve

from live_translator import config, protocol, voice_providers
from live_translator.client import TranslatorClient
from live_translator.voice_providers import AzureClient, OpenAIProtocol, azure_endpoint, split_wav
from tests.test_ui import window  # noqa: F401


def test_provider_choice_and_missing_settings():
    base = dict(config.DEFAULTS)
    assert voice_providers.provider_of(base) == "aliyun" and "API Key" in voice_providers.problem(base)
    assert voice_providers.provider_of({"voice_provider": "nonsense"}) == "aliyun"
    assert "Azure" in voice_providers.problem({**base, "voice_provider": "azure"})
    assert voice_providers.problem({**base, "voice_provider": "azure", "azure_key": "k", "azure_endpoint": "res"}) == ""
    assert "OpenAI" in voice_providers.problem({**base, "voice_provider": "openai"})
    assert voice_providers.problem({**base, "voice_provider": "openai", "openai_key": "sk"}) == ""
    events = lambda *a: None  # noqa: E731
    assert isinstance(voice_providers.make_client({**base, "voice_provider": "azure"}, events, events), AzureClient)
    openai = voice_providers.make_client({**base, "voice_provider": "openai"}, events, events)
    assert isinstance(openai, TranslatorClient) and openai.input_rate == 24000
    assert voice_providers.make_client(base, events, events).input_rate == 16000


def test_azure_endpoint_forms():
    v2 = "wss://my-res.cognitiveservices.azure.com/stt/speech/universal/v2"
    assert azure_endpoint("https://my-res.cognitiveservices.azure.com/") == v2
    assert azure_endpoint("my-res") == v2
    assert azure_endpoint(v2) == v2
    assert azure_endpoint("https://eastus.api.cognitive.microsoft.com/") == "wss://eastus.stt.speech.microsoft.com/speech/universal/v2"
    assert azure_endpoint("my-res", llm=True) == v2 + "?setfeature=llm"
    with pytest.raises(protocol.ConfigError):
        azure_endpoint("  ")


def test_split_wav():
    pcm = b"\x01\x02" * 100
    header = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
              + b"data" + struct.pack("<I", len(pcm)))
    assert split_wav(header + pcm) == (pcm, 24000)
    assert split_wav(pcm) == (pcm, None)


def test_openai_protocol_messages_and_sentence_splitting():
    proto = OpenAIProtocol()
    cfg = {"openai_key": "sk-x", "target_language": "en"}
    assert proto.build_url(cfg) == "wss://api.openai.com/v1/realtime/translations?model=gpt-realtime-translate"
    assert proto.build_url({"openai_url": "wss://proxy.example/v1/rt", "openai_model": "m2"}) == "wss://proxy.example/v1/rt?model=m2"
    assert proto.build_headers(cfg) == {"Authorization": "Bearer sk-x"}
    with pytest.raises(protocol.ConfigError):
        proto.build_headers({})
    assert proto.build_session_update(cfg) == {"type": "session.update", "session": {"audio": {"output": {"language": "en"}}}}
    sent = json.loads(proto.audio_append(b"\x00\x01"))
    assert sent["type"] == "session.input_audio_buffer.append" and base64.b64decode(sent["audio"]) == b"\x00\x01"
    assert json.loads(proto.session_finish()) == {"type": "session.close"}
    assert proto.parse_event({"type": "session.updated"}) == [("ready",)]
    assert proto.parse_event({"type": "session.closed"}) == [("finished",)]
    audio_event = {"type": "session.output_audio.delta", "delta": base64.b64encode(b"abcd").decode()}
    assert proto.parse_event(audio_event) == [("audio", b"abcd")]
    assert proto.parse_event({"type": "session.output_transcript.delta", "delta": "Hello "}) == [("tgt_partial", "tgt0", "Hello ")]
    assert proto.parse_event({"type": "session.output_transcript.delta", "delta": "everyone."}) == [("tgt_final", "tgt0", "Hello everyone.")]
    assert proto.parse_event({"type": "session.output_transcript.delta", "delta": "Next"}) == [("tgt_partial", "tgt1", "Next")]
    assert proto.parse_event({"type": "session.input_transcript.delta", "delta": "大家好。"}) == [("src_final", "src0", "大家好。")]
    assert proto.parse_event({"type": "error", "error": {"code": "bad", "message": "nope"}}) == [("error", "bad", "nope")]


def test_openai_end_to_end_over_websocket():
    """假的 OpenAI 服务端：检查握手、收到 24kHz 音频后回译音和字幕。"""
    seen = {"auth": None, "path": None, "setup": None, "audio": 0, "closed": 0}

    async def handler(ws):
        seen["auth"], seen["path"] = ws.request.headers.get("Authorization"), ws.request.path
        await ws.send(json.dumps({"type": "session.created"}))
        seen["setup"] = json.loads(await ws.recv())
        await ws.send(json.dumps({"type": "session.updated"}))
        replied = False
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "session.input_audio_buffer.append":
                seen["audio"] += len(base64.b64decode(msg["audio"]))
                if not replied:
                    replied = True
                    await ws.send(json.dumps({"type": "session.input_transcript.delta", "delta": "大家好。"}))
                    await ws.send(json.dumps({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x00\x10" * 240).decode()}))
                    await ws.send(json.dumps({"type": "session.output_transcript.delta", "delta": "Hello everyone."}))
            elif msg["type"] == "session.close":
                seen["closed"] += 1
                await ws.send(json.dumps({"type": "session.closed"}))
                return

    events, statuses = [], []

    async def main():
        async with serve(handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = {"voice_provider": "openai", "openai_key": "sk-test", "openai_url": f"ws://127.0.0.1:{port}/v1/realtime/translations", "target_language": "en"}
            client = voice_providers.make_client(cfg, lambda *e: events.append(e), lambda s, m: statuses.append(s))
            task = asyncio.create_task(client.run())
            deadline = time.time() + 8
            while time.time() < deadline and not any(e[0] == "tgt_final" for e in events):
                client.feed(b"\x00\x01" * 2400)
                await asyncio.sleep(0.02)
            client.stop()
            await asyncio.wait_for(task, 8)

    asyncio.run(main())
    assert seen["auth"] == "Bearer sk-test" and seen["path"].endswith("?model=gpt-realtime-translate")
    assert seen["setup"]["session"]["audio"]["output"]["language"] == "en"
    assert seen["audio"] >= 4800 and seen["audio"] % 4800 == 0 and seen["closed"] == 1
    assert ("src_final", "src0", "大家好。") in events and ("tgt_final", "tgt0", "Hello everyone.") in events
    assert ("audio", b"\x00\x10" * 240) in events
    assert statuses[0] == "connecting" and "live" in statuses and statuses[-1] == "stopped"


# ---------------------------------------------------------------- Azure：用假的 SDK
class _Signal:
    def __init__(self):
        self.handlers = []

    def connect(self, handler):
        self.handlers.append(handler)

    def fire(self, event):
        for handler in self.handlers:
            handler(event)


class _Future:
    def __init__(self, action=None):
        self.action = action

    def get(self):
        if self.action:
            self.action()


def make_fake_sdk(log, cancel_with=None):
    class Stream:
        def __init__(self, stream_format=None):
            self.format, self.written, self.closed = stream_format, 0, False
            log["stream"] = self

        def write(self, data):
            self.written += len(data)

        def close(self):
            self.closed = True

    class Recognizer:
        def __init__(self, translation_config=None, auto_detect_source_language_config=None, audio_config=None):
            self.config = translation_config
            for name in ("recognizing", "recognized", "synthesizing", "canceled", "session_stopped"):
                setattr(self, name, _Signal())
            self.stopped = False
            log["recognizers"].append(self)

        def start_continuous_recognition_async(self):
            def started():
                if cancel_with:
                    event = types.SimpleNamespace(reason="Error", error_code=types.SimpleNamespace(name=cancel_with), error_details="details here")
                    threading.Timer(0.05, lambda: self.canceled.fire(event)).start()

            return _Future(started)

        def stop_continuous_recognition_async(self):
            return _Future(lambda: setattr(self, "stopped", True))

    class Config:
        def __init__(self, subscription=None, endpoint=None):
            self.subscription, self.endpoint, self.targets, self.voice_name = subscription, endpoint, [], ""

        def add_target_language(self, language):
            self.targets.append(language)

    return types.SimpleNamespace(
        translation=types.SimpleNamespace(SpeechTranslationConfig=Config, TranslationRecognizer=Recognizer),
        audio=types.SimpleNamespace(
            PushAudioInputStream=Stream,
            AudioStreamFormat=lambda samples_per_second, bits_per_sample, channels: (samples_per_second, bits_per_sample, channels),
            AudioConfig=lambda stream=None: ("audio-config", stream),
        ),
        languageconfig=types.SimpleNamespace(AutoDetectSourceLanguageConfig=lambda: "open-range"),
        CancellationReason=types.SimpleNamespace(Error="Error"),
    )


def run_azure(cfg, sdk, during):
    events, statuses = [], []
    client = AzureClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)), sdk=sdk)

    async def main():
        task = asyncio.create_task(client.run())
        await during(client, statuses)
        client.stop()
        await asyncio.wait_for(task, 8)

    asyncio.run(main())
    return client, events, statuses


async def _until(check, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline and not check():
        await asyncio.sleep(0.02)
    assert check()


def test_azure_client_translates_with_personal_voice():
    log = {"recognizers": []}
    sdk = make_fake_sdk(log)
    cfg = {"azure_key": "key-1", "azure_endpoint": "https://my-res.cognitiveservices.azure.com/", "azure_voice": "", "target_language": "en"}
    tone = (np.sin(np.arange(1600) / 5) * 8000).astype("<i2").tobytes()  # 0.1 秒 16kHz
    wav = (b"RIFF" + struct.pack("<I", 36 + len(tone)) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
           + b"data" + struct.pack("<I", len(tone)) + tone)

    async def during(client, statuses):
        await _until(lambda: any(s == "live" for s, _ in statuses))
        client.feed(b"\x00\x01" * 1600)
        rec = log["recognizers"][0]
        result = types.SimpleNamespace(text="大家好", translations={"en": "Hello everyone"})
        rec.recognizing.fire(types.SimpleNamespace(result=types.SimpleNamespace(text="大家", translations={"en": "Hello"})))
        rec.recognized.fire(types.SimpleNamespace(result=result))
        rec.synthesizing.fire(types.SimpleNamespace(result=types.SimpleNamespace(audio=wav)))
        rec.synthesizing.fire(types.SimpleNamespace(result=types.SimpleNamespace(audio=b"")))  # 空的表示这一段结束

    client, events, statuses = run_azure(cfg, sdk, during)
    rec = log["recognizers"][0]
    assert rec.config.subscription == "key-1" and rec.config.targets == ["en"]
    assert rec.config.endpoint == "wss://my-res.cognitiveservices.azure.com/stt/speech/universal/v2"
    assert rec.config.voice_name == "personal-voice"  # 没填就用你自己的声音
    assert log["stream"].format == (16000, 16, 1) and log["stream"].written == 3200 and client.sent_bytes == 3200
    assert ("src_partial", "az0", "大家") in events and ("tgt_partial", "az0", "Hello") in events
    assert ("src_final", "az0", "大家好") in events and ("tgt_final", "az0", "Hello everyone") in events
    audio_events = [e for e in events if e[0] == "audio"]
    assert len(audio_events) == 1 and abs(len(audio_events[0][1]) - 2400 * 2) <= 200  # 16k 的 0.1 秒变成 24k 的 0.1 秒
    assert rec.stopped and log["stream"].closed and statuses[-1][0] == "stopped"


def test_azure_wrong_key_is_reported_clearly():
    log = {"recognizers": []}

    async def during(client, statuses):
        await _until(lambda: any(s == "fatal" for s, _ in statuses))

    _, _, statuses = run_azure({"azure_key": "bad", "azure_endpoint": "res"}, make_fake_sdk(log, cancel_with="AuthenticationFailure"), during)
    assert [s for s, _ in statuses] == ["connecting", "fatal"]  # 没有假装"翻译中"
    assert "密钥不对" in statuses[-1][1] and "details here" in statuses[-1][1]


def test_azure_other_errors_reconnect_and_settings_apply():
    log = {"recognizers": []}
    sdk = make_fake_sdk(log)

    async def during(client, statuses):
        await _until(lambda: any(s == "live" for s, _ in statuses))
        first = log["recognizers"][0]
        first.canceled.fire(types.SimpleNamespace(reason="Error", error_code=types.SimpleNamespace(name="ConnectionFailure"), error_details="net down"))
        await _until(lambda: any(s == "reconnecting" and "net down" in m for s, m in statuses))
        await _until(lambda: len(log["recognizers"]) == 2, timeout=6)
        await _until(lambda: [s for s, _ in statuses].count("live") == 2)
        client.reconfigure({"azure_key": "k", "azure_endpoint": "res", "azure_voice": "en-US-AvaMultilingualNeural"})
        await _until(lambda: len(log["recognizers"]) == 3)

    run_azure({"azure_key": "k", "azure_endpoint": "res"}, sdk, during)
    assert log["recognizers"][2].config.voice_name == "en-US-AvaMultilingualNeural"


def test_missing_azure_settings_stop_before_connecting():
    _, _, statuses = run_azure({"azure_key": "", "azure_endpoint": "res"}, make_fake_sdk({"recognizers": []}), lambda c, s: asyncio.sleep(0.1))
    assert statuses[-1][0] == "fatal" and "密钥" in statuses[-1][1]


# ---------------------------------------------------------------- 界面
def test_voice_service_choice_in_settings(window):  # noqa: F811
    w = window
    assert w.voice_provider_box.currentData() == "aliyun"
    assert w.azure_group.isHidden() and w.openai_group.isHidden() and w.voice_provider_note.isHidden()
    w.voice_provider_box.setCurrentIndex(w.voice_provider_box.findData("azure"))
    assert not w.azure_group.isHidden() and w.openai_group.isHidden() and not w.voice_provider_note.isHidden()
    assert "Azure" in w.voice_provider_note.text()

    shown = []
    from PySide6.QtWidgets import QMessageBox
    QMessageBox.information = staticmethod(lambda *a: shown.append(a[2]))
    w._toggle_run()  # 还没填 Azure 的密钥：不能开始，并说清楚缺什么
    assert w.engine.started_with is None and "Azure" in shown[0] and w.tabs.currentWidget() is w._settings_page

    w.azure_key_edit.setText("key-1")
    w.azure_endpoint_edit.setText("https://my-res.cognitiveservices.azure.com/")
    w._toggle_run()
    started = w.engine.started_with
    assert started["voice_provider"] == "azure" and started["azure_key"] == "key-1" and started["azure_voice"] == "personal-voice"
    stored = config.load()
    assert stored["voice_provider"] == "azure" and stored["azure_endpoint"].startswith("https://my-res")

    w.voice_provider_box.setCurrentIndex(w.voice_provider_box.findData("openai"))  # 翻译中换服务：提示要应用
    w.openai_key_edit.setText("sk-1")
    w._autosave()
    assert not w.banner.isHidden()
    w._apply_now()
    assert w.engine.reconfigured_with["voice_provider"] == "openai" and w.banner.isHidden()
    w._on_usage(60.0, 30.0)
    assert "OpenAI" in w.usage_label.text() and "¥" not in w.usage_label.text()


def test_engine_switches_service_without_stopping(monkeypatch, tmp_path):
    """翻译进行中换服务：旧连接结束、新服务接上，界面不会收到"已停止"，麦克风的声音按新服务要的采样率送。"""
    from PySide6.QtWidgets import QApplication

    from live_translator import audio
    from live_translator.engine import Engine
    from tests.test_engine import FakeCapture, FakePlayer

    made = []

    class FakeClient:
        def __init__(self, cfg, on_event, on_status):
            self.cfg, self.on_status = cfg, on_status
            self.input_rate = 24000 if cfg["voice_provider"] == "openai" else 16000
            self.sent_bytes, self.fed, self._done = 0, [], threading.Event()
            made.append(self)

        def feed(self, pcm):
            self.fed.append(len(pcm))
            self.sent_bytes += len(pcm)

        def stop(self):
            self._done.set()

        def reconfigure(self, cfg):
            self.cfg = cfg

        async def run(self):
            self.on_status("live", "翻译中")
            while not self._done.is_set():
                await asyncio.sleep(0.01)
            self.on_status("stopped", "已停止")

    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    out = {"index": 1, "name": "Out", "rate": 48000, "channels": 2}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], [out]))
    monkeypatch.setattr(audio, "Player", FakePlayer)
    monkeypatch.setattr(audio, "Capture", FakeCapture)
    monkeypatch.setattr(config, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(voice_providers, "make_client", lambda cfg, e, s: FakeClient(cfg, e, s))
    app = QApplication.instance() or QApplication([])
    engine, statuses = Engine(), []
    engine.status.connect(lambda s, m: statuses.append(s))

    def pump(check, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            app.processEvents()
            if check():
                return True
            time.sleep(0.01)
        return False

    cfg = dict(config.DEFAULTS)
    engine.start(cfg)
    assert pump(lambda: made and made[0].fed)
    assert engine.reconfigure({**cfg, "voice_provider": "openai"}) is True
    assert pump(lambda: len(made) == 2 and made[1].fed)
    assert made[0].fed[0] == 960 * 16000 // 48000 * 2 and made[1].fed[0] == 960 * 24000 // 48000 * 2
    assert engine.is_running() and "stopped" not in statuses
    engine.stop()
    assert pump(lambda: not engine.is_running())
    app.processEvents()
    assert statuses[-1] == "stopped"
    assert "切换到 OpenAI" in next(tmp_path.glob("*.txt")).read_text(encoding="utf-8")
