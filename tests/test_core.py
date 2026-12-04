"""不需要声卡和真实账号的测试：消息格式、采样率转换、连接流程（用本地假服务器）。"""

import asyncio
import base64
import json
import threading
import time

import numpy as np
import pytest
from websockets.asyncio.server import serve

from live_translator import audio, config, protocol
from live_translator.client import TranslatorClient


# ---------------------------------------------------------------- 消息格式
def base_cfg(**extra):
    cfg = dict(config.DEFAULTS)
    cfg.update(api_key="sk-test", workspace_id="ws123")
    cfg.update(extra)
    return cfg


def test_url_and_headers():
    cfg = base_cfg(region="singapore", model="qwen3.8-livetranslate-flash-realtime")
    assert protocol.build_url(cfg) == (
        "wss://ws123.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/realtime"
        "?model=qwen3.8-livetranslate-flash-realtime"
    )
    assert "cn-beijing" in protocol.build_url(base_cfg(region="beijing"))
    assert protocol.build_headers(cfg) == {"Authorization": "Bearer sk-test"}


def test_missing_settings_give_chinese_errors():
    with pytest.raises(protocol.ConfigError):
        protocol.build_url(base_cfg(workspace_id=""))
    with pytest.raises(protocol.ConfigError):
        protocol.build_headers(base_cfg(api_key=" "))


def test_endpoint_override():
    cfg = base_cfg(endpoint_override="ws://127.0.0.1:1/x", model="m")
    assert protocol.build_url(cfg) == "ws://127.0.0.1:1/x?model=m"


def test_session_update_new_model_clone_once_with_glossary():
    cfg = base_cfg(voice_mode="clone_once", glossary=[["冰丝", "ice silk"], ["", "x"]])
    session = protocol.build_session_update(cfg)["session"]
    assert session["output_modalities"] == ["text", "audio"]
    assert "modalities" not in session
    assert session["translation"] == {"language": "en", "corpus": {"phrases": {"冰丝": "ice silk"}}}
    assert session["enable_voice_clone"] is True
    assert session["voice_clone_options"] == {"frequency": "once"}
    assert session["voice"] == "default"
    assert session["audio"] == {"output": {"voice": "default"}}


def test_session_update_voice_modes():
    saved = protocol.build_session_update(base_cfg(voice_mode="voice_id", voice_id="v-1"))["session"]
    assert saved["voice"] == "v-1" and saved["voice_clone_options"] == {"frequency": "never"}
    preset = protocol.build_session_update(base_cfg(voice_mode="preset", voice_preset="Tina"))["session"]
    assert preset["voice"] == "Tina" and "enable_voice_clone" not in preset
    # 选了"已创建音色"但没填 ID 时退回预设音色，而不是发一个空 ID
    fallback = protocol.build_session_update(base_cfg(voice_mode="voice_id", voice_id=""))["session"]
    assert fallback["voice"] == "Tina"


def test_new_model_voice_is_also_sent_where_the_server_actually_reads_it():
    """在用户电脑上实测过：qwen3.8 只有写在 audio.output.voice 的音色才会真的生效，
    只写 session.voice 时服务器回显了它，播出来的却还是默认的女声 Tina。"""
    mine = "qwen-translate-vc-live_1204_1541-voice-x"
    saved = protocol.build_session_update(base_cfg(voice_mode="voice_id", voice_id=mine))["session"]
    assert saved["voice"] == mine and saved["audio"]["output"]["voice"] == mine
    preset = protocol.build_session_update(base_cfg(voice_mode="preset", voice_preset="Cherry"))["session"]
    assert preset["audio"]["output"]["voice"] == "Cherry"
    once = protocol.build_session_update(base_cfg(voice_mode="clone_once"))["session"]
    assert once["audio"]["output"]["voice"] == "default"
    legacy = protocol.build_session_update(
        base_cfg(model="qwen3.5-livetranslate-flash-realtime", voice_mode="voice_id", voice_id=mine)
    )["session"]
    assert legacy["voice"] == mine and "audio" not in legacy  # 旧版模型按文档只用 session.voice


def test_session_update_legacy_model_layout():
    session = protocol.build_session_update(base_cfg(model="qwen3.5-livetranslate-flash-realtime"))["session"]
    assert session["modalities"] == ["text", "audio"]
    assert "output_modalities" not in session
    assert session["input_audio_transcription"]["language"] == "zh"


def test_parse_events():
    pcm = b"\x01\x00\x02\x00"
    assert protocol.parse_event({"type": "session.updated"}) == [("session", "updated", {}), ("ready",)]
    assert protocol.parse_event({"type": "session.created", "session": {"voice": "Tina"}}) == [
        ("session", "created", {"voice": "Tina"})
    ]
    assert protocol.confirmed_voice({"audio": {"output": {"voice": "v-new"}}, "voice": "v-old"}) == "v-new"
    assert protocol.confirmed_voice({"voice": "Tina"}) == "Tina"
    assert protocol.confirmed_voice({"audio": "weird"}) == "" and protocol.confirmed_voice({}) == ""
    assert protocol.parse_event({"type": "response.audio.delta", "delta": base64.b64encode(pcm).decode()}) == [
        ("audio", pcm)
    ]
    assert protocol.parse_event({"type": "response.audio_transcript.delta", "item_id": "a", "delta": "Hi"}) == [
        ("tgt_delta", "a", "Hi")
    ]
    assert protocol.parse_event({"type": "response.audio_transcript.done", "item_id": "a", "transcript": "Hi."}) == [
        ("tgt_final", "a", "Hi.")
    ]
    assert protocol.parse_event({"type": "response.text.text", "item_id": "a", "text": "He", "stash": "llo"}) == [
        ("tgt_partial", "a", "Hello")
    ]
    assert protocol.parse_event(
        {"type": "conversation.item.input_audio_transcription.completed", "item_id": "b", "transcript": "你好"}
    ) == [("src_final", "b", "你好")]
    assert protocol.parse_event({"type": "error", "error": {"code": "E1", "message": "bad"}}) == [
        ("error", "E1", "bad")
    ]
    assert protocol.parse_event({"type": "something.new"}) == []


def test_glossary_cleaning_and_config_roundtrip(tmp_path):
    rows = config.clean_glossary([["a", "b"], ["a", "c"], [" ", "x"], ["only"], ["d", " e "]])
    assert rows == [["a", "b"], ["d", "e"]]
    path = tmp_path / "config.json"
    cfg = config.load(path)
    assert cfg == config.DEFAULTS
    cfg["api_key"] = "sk-1"
    cfg["glossary"] = [["冰丝", "ice silk"]]
    config.save(cfg, path)
    assert config.load(path)["glossary"] == [["冰丝", "ice silk"]]
    path.write_text("{broken", encoding="utf-8")
    assert config.load(path)["api_key"] == ""


# ---------------------------------------------------------------- 采样率转换
@pytest.mark.parametrize("src,dst", [(48000, 16000), (44100, 16000), (24000, 48000), (24000, 44100), (16000, 16000)])
def test_resampler_length_and_pitch(src, dst):
    seconds = 2.0
    t = np.arange(int(src * seconds)) / src
    tone = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    resampler = audio.Resampler(src, dst)
    out = np.concatenate([resampler.process(tone[i:i + 777]) for i in range(0, tone.size, 777)])
    assert abs(out.size - dst * seconds) <= 2
    # 分块处理不能改变音高：数过零点估算频率
    crossings = np.sum((out[:-1] < 0) & (out[1:] >= 0))
    assert abs(crossings / seconds - 440) < 3
    assert np.max(np.abs(out)) <= 1.01


def test_resampler_chunking_is_seamless():
    src, dst = 48000, 16000
    rng = np.random.default_rng(0)
    signal = np.cumsum(rng.normal(size=48000)).astype(np.float32)
    signal /= np.max(np.abs(signal))
    whole = audio.Resampler(src, dst).process(signal)
    stream = audio.Resampler(src, dst)
    pieces = np.concatenate([stream.process(signal[i:i + 480]) for i in range(0, signal.size, 480)])
    n = min(whole.size, pieces.size)
    assert abs(whole.size - pieces.size) <= 1
    assert np.max(np.abs(whole[:n] - pieces[:n])) < 1e-4


# ---------------------------------------------------------------- 连接流程
class FakeServer:
    """模拟千问服务：检查鉴权和握手，收到音频就回一段译音和字幕。"""

    def __init__(self, drop_first=False, reject_setup=None, send_error_after=None, force_voice=None):
        self.force_voice = force_voice  # 模拟服务器不理会要求的音色、自己换一个
        self.drop_first = drop_first
        self.reject_setup = reject_setup
        self.send_error_after = send_error_after
        self.connections = 0
        self.setups = []
        self.auth = []
        self.paths = []
        self.audio_bytes = 0
        self.finished = 0

    async def handler(self, ws):
        self.connections += 1
        number = self.connections
        self.auth.append(ws.request.headers.get("Authorization"))
        self.paths.append(ws.request.path)
        setup = json.loads(await ws.recv())
        self.setups.append(setup)
        if self.reject_setup:
            await ws.send(json.dumps({"type": "error", "error": self.reject_setup}))
            return
        await ws.send(json.dumps({"type": "session.created", "session": {"audio": {"output": {"voice": "Tina"}}}}))
        requested = ((setup["session"].get("audio") or {}).get("output") or {}).get("voice")
        confirmed = self.force_voice or requested or "Tina"  # 和真实服务器一样：只认 audio.output.voice
        await ws.send(json.dumps({"type": "session.updated", "session": {"audio": {"output": {"voice": confirmed}}}}))
        if self.drop_first and number == 1:
            await ws.close(code=1011, reason="boom")
            return
        chunks = 0
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "input_audio_buffer.append":
                data = base64.b64decode(msg["audio"])
                self.audio_bytes += len(data)
                chunks += 1
                if self.send_error_after and chunks == self.send_error_after and number == 1:
                    await ws.send(json.dumps({"type": "error", "error": {
                        "code": "x", "message": "no semantic result after merged audio exceeded 60s"}}))
                    await ws.close()
                    return
                if chunks == 2:
                    await ws.send(json.dumps({
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": "s1", "transcript": "大家好"}))
                    await ws.send(json.dumps({
                        "type": "response.audio_transcript.delta", "item_id": "t1", "delta": "Hello "}))
                    await ws.send(json.dumps({
                        "type": "response.audio_transcript.delta", "item_id": "t1", "delta": "everyone"}))
                    await ws.send(json.dumps({
                        "type": "response.audio.delta",
                        "delta": base64.b64encode(b"\x00\x10" * 2400).decode()}))
                    await ws.send(json.dumps({
                        "type": "response.audio_transcript.done", "item_id": "t1",
                        "transcript": "Hello everyone"}))
            elif msg["type"] == "session.finish":
                self.finished += 1
                await ws.send(json.dumps({"type": "session.finished"}))
                return


def run_client(server: FakeServer, cfg_extra=None, feed_seconds=0.6, stop_when=None, timeout=10.0):
    events, statuses = [], []
    result = {}

    async def scenario():
        async with serve(server.handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = base_cfg(endpoint_override=f"ws://127.0.0.1:{port}/api-ws/v1/realtime", **(cfg_extra or {}))
            client = TranslatorClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)))
            result["client"] = client
            stop_flag = threading.Event()

            def feeder():
                silence = b"\x00\x00" * 320  # 20 毫秒
                deadline = time.time() + timeout
                while not stop_flag.is_set() and time.time() < deadline:
                    client.feed(silence)
                    time.sleep(0.005)

            thread = threading.Thread(target=feeder, daemon=True)
            thread.start()

            async def stopper():
                deadline = time.time() + timeout
                while time.time() < deadline:
                    await asyncio.sleep(0.05)
                    if stop_when(events, statuses, server):
                        break
                client.stop()

            task = asyncio.create_task(stopper()) if stop_when else None
            await asyncio.wait_for(client.run(), timeout=timeout + 5)
            stop_flag.set()
            if task:
                task.cancel()

    asyncio.run(scenario())
    return events, statuses


def got_translation(events, statuses, server):
    return any(e[0] == "tgt_final" for e in events)


def test_client_happy_path():
    server = FakeServer()
    events, statuses = run_client(server, {"glossary": [["冰丝", "ice silk"]]}, stop_when=got_translation)
    states = [s for s, _ in statuses]
    assert states[0] == "connecting" and "live" in states and states[-1] == "stopped"
    assert server.auth == ["Bearer sk-test"]
    assert server.paths[0].endswith("model=qwen3.8-livetranslate-flash-realtime")
    assert server.setups[0]["session"]["translation"]["corpus"]["phrases"] == {"冰丝": "ice silk"}
    # 音频按 100 毫秒一包发送
    assert server.audio_bytes > 0 and server.audio_bytes % protocol.CHUNK_BYTES == 0
    kinds = [e[0] for e in events]
    assert kinds.count("tgt_delta") == 2
    assert ("src_final", "s1", "大家好") in events
    assert ("tgt_final", "t1", "Hello everyone") in events
    audio_events = [e for e in events if e[0] == "audio"]
    assert len(audio_events) == 1 and len(audio_events[0][1]) == 4800
    assert server.finished == 1  # 停止时礼貌地结束会话


def test_client_reconnects_after_drop():
    server = FakeServer(drop_first=True)
    events, statuses = run_client(server, stop_when=got_translation, timeout=15)
    states = [s for s, _ in statuses]
    assert server.connections == 2
    assert "reconnecting" in states
    assert states.count("live") == 2
    assert ("tgt_final", "t1", "Hello everyone") in events
    # 重连后重新发了配置
    assert len(server.setups) == 2


def test_client_reconnects_after_60s_rule_error():
    server = FakeServer(send_error_after=1)
    events, statuses = run_client(server, stop_when=got_translation, timeout=15)
    assert server.connections == 2
    assert any(e[0] == "error" and "60 秒" in e[1] for e in events)
    assert any(s == "reconnecting" and "60 秒" in m for s, m in statuses)
    assert ("tgt_final", "t1", "Hello everyone") in events


def test_client_stops_on_setup_error():
    server = FakeServer(reject_setup={"code": "InvalidParameter", "message": "voice not found"})
    events, statuses = run_client(server, timeout=5)
    assert statuses[-1][0] == "fatal"
    assert "音色" in statuses[-1][1]
    assert server.connections == 1  # 设置错误不会反复重试


def test_client_missing_key_is_fatal_without_connecting():
    server = FakeServer()
    events, statuses = run_client(server, {"api_key": ""}, timeout=5)
    assert statuses == [("fatal", "还没有填写 API Key，请到「设置」里填写。")]
    assert server.connections == 0


def test_client_bad_auth_is_fatal():
    events, statuses = [], []

    async def scenario():
        async def reject(connection, request):
            return connection.respond(401, "nope\n")

        async def handler(ws):
            pass

        async with serve(handler, "127.0.0.1", 0, process_request=reject) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = base_cfg(endpoint_override=f"ws://127.0.0.1:{port}/x")
            client = TranslatorClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)))
            await asyncio.wait_for(client.run(), timeout=10)

    asyncio.run(scenario())
    assert statuses[-1][0] == "fatal" and "API Key" in statuses[-1][1]


def test_client_retries_when_server_unreachable_then_stops():
    events, statuses = [], []

    async def scenario():
        cfg = base_cfg(endpoint_override="ws://127.0.0.1:9/x")  # 没有服务在听
        client = TranslatorClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)))
        task = asyncio.create_task(client.run())
        for _ in range(200):  # Windows 上"连接被拒绝"要等两秒左右才返回
            await asyncio.sleep(0.05)
            if any(s == "reconnecting" for s, _ in statuses):
                break
        client.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    states = [s for s, _ in statuses]
    assert "reconnecting" in states and states[-1] == "stopped"


def test_client_stop_while_still_connecting_returns_quickly():
    """服务器接了连接却一直不回应时，点停止也要马上退出，不能卡十几秒。"""
    events, statuses = [], []

    async def scenario():
        release = asyncio.Event()

        async def silent(ws):
            await release.wait()

        async with serve(silent, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = base_cfg(endpoint_override=f"ws://127.0.0.1:{port}/x")
            client = TranslatorClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)))
            task = asyncio.create_task(client.run())
            await asyncio.sleep(0.5)
            started = time.time()
            client.stop()
            await asyncio.wait_for(task, timeout=5)
            release.set()
            return time.time() - started

    elapsed = asyncio.run(scenario())
    assert elapsed < 2.0
    assert [s for s, _ in statuses] == ["connecting", "stopped"]


def test_client_reconfigure_reconnects_with_new_settings_immediately():
    """翻译进行中改了术语表和音色：马上用新设置重连，服务器第二次收到的配置必须是新的。"""
    server = FakeServer()
    events, statuses = [], []
    timing = {}

    async def scenario():
        async with serve(server.handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = base_cfg(endpoint_override=f"ws://127.0.0.1:{port}/rt", glossary=[["冰丝", "ice silk"]],
                           voice_mode="preset", voice_preset="Tina")
            client = TranslatorClient(cfg, lambda *e: events.append(e), lambda s, m: statuses.append((s, m)))
            task = asyncio.create_task(client.run())

            async def wait_for(predicate):
                for _ in range(200):
                    if predicate():
                        return
                    await asyncio.sleep(0.02)
                raise AssertionError(f"timed out: {statuses}")

            await wait_for(lambda: ("live", "翻译中") in statuses)
            new_cfg = dict(cfg, glossary=[["冰丝", "cooling silk"], ["加绒", "fleece-lined"]],
                           voice_mode="voice_id", voice_id="my-voice-1")
            started = time.time()
            client.reconfigure(new_cfg)
            await wait_for(lambda: [s for s, _ in statuses].count("live") == 2)
            timing["elapsed"] = time.time() - started
            client.stop()
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert server.connections == 2
    first, second = (s["session"] for s in server.setups)
    assert first["translation"]["corpus"]["phrases"] == {"冰丝": "ice silk"} and first["voice"] == "Tina"
    assert second["translation"]["corpus"]["phrases"] == {"冰丝": "cooling silk", "加绒": "fleece-lined"}
    assert second["voice"] == "my-voice-1" and second["voice_clone_options"] == {"frequency": "never"}
    assert ("connecting", "正在应用新设置…") in statuses
    assert timing["elapsed"] < 1.5  # 不走断线重连的等待时间
    assert server.finished == 2  # 旧会话和新会话都是正常结束的


def test_client_reconfigure_to_invalid_settings_reports_clearly():
    server = FakeServer()
    statuses = []

    async def scenario():
        async with serve(server.handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            cfg = base_cfg(endpoint_override=f"ws://127.0.0.1:{port}/rt")
            client = TranslatorClient(cfg, lambda *e: None, lambda s, m: statuses.append((s, m)))
            task = asyncio.create_task(client.run())
            for _ in range(200):
                if ("live", "翻译中") in statuses:
                    break
                await asyncio.sleep(0.02)
            client.reconfigure(dict(cfg, api_key=""))
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert statuses[-1] == ("fatal", "还没有填写 API Key，请到「设置」里填写。")


def test_client_reports_what_was_sent_and_what_the_server_confirmed():
    server = FakeServer(force_voice="Tina")
    events, statuses = run_client(server, {"voice_mode": "voice_id", "voice_id": "qwen-translate-vc-mine"},
                                  stop_when=got_translation)
    sent = [e for e in events if e[0] == "sent"]
    assert sent and sent[0][1]["voice"] == "qwen-translate-vc-mine"
    assert sent[0][1]["voice_clone_options"] == {"frequency": "never"} and "api_key" not in json.dumps(sent[0][1])
    sessions = [e for e in events if e[0] == "session"]
    assert [e[1] for e in sessions] == ["created", "updated"]
    assert protocol.confirmed_voice(sessions[1][2]) == "Tina"  # 服务器没照办，这里能看出来
