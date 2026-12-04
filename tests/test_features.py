"""全局快捷键、创建音色、待回复列表、用量和费用估算。"""

import io
import json
import sys
import time
import wave

import httpx
import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from live_translator import audio, config, hotkeys, protocol, voice_enroll
from live_translator.engine import Recorder
from tests.test_ui import comment, saved, window  # noqa: F401  （window 是共用的窗口夹具）


def app():
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------- 快捷键
def test_virtual_keys():
    assert hotkeys.virtual_key("F9") == 0x78 and hotkeys.virtual_key("f6") == 0x75
    assert hotkeys.virtual_key("F5") is None and hotkeys.virtual_key("") is None


@pytest.mark.skipif(sys.platform != "win32", reason="全局快捷键只在 Windows 上有")
def test_global_hotkey_fires_when_windows_delivers_the_key():
    import ctypes

    fired = []
    hotkey = hotkeys.GlobalHotkey(app(), lambda: fired.append(1), hotkey_id=0xB0F1)
    try:
        assert hotkey.set_key("F7") is True and hotkey.key == "F7"
        # 模拟系统在用户按下快捷键时发来的消息
        thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        ctypes.windll.user32.PostThreadMessageW(thread_id, 0x0312, 0xB0F1, 0)
        ctypes.windll.user32.PostThreadMessageW(thread_id, 0x0312, 0x1234, 0)  # 别人的快捷键，不该响应
        for _ in range(50):
            app().processEvents()
            if fired:
                break
            time.sleep(0.01)
        assert fired == [1]
        # 同一个键被占用时再注册会失败，并且要如实返回 False
        other = hotkeys.GlobalHotkey(app(), lambda: None, hotkey_id=0xB0F2)
        assert other.set_key("F7") is False
        other.close()
        # 换键后旧键释放
        assert hotkey.set_key("F8") is True
        again = hotkeys.GlobalHotkey(app(), lambda: None, hotkey_id=0xB0F3)
        assert again.set_key("F7") is True
        again.close()
    finally:
        hotkey.close()


def test_hotkey_choice_updates_button_shortcut_and_settings(window, tmp_path):  # noqa: F811
    w = window
    assert "F9" in w.passthrough_btn.text()
    w.hotkey_box.setCurrentText("F7")
    assert "F7" in w.passthrough_btn.text() and "F7" in w.hotkey_status.text()
    if hotkeys.SUPPORTED:
        assert w.hotkey.key == "F7" and w._shortcut.key().isEmpty()
    else:
        assert w._shortcut.key().toString() == "F7"  # 退回窗口内快捷键，并且提示里说明了
        assert "只在本软件窗口" in w.hotkey_status.text()
    w.passthrough_btn.setChecked(True)
    assert "按 F7 恢复" in w.passthrough_btn.text()
    w._autosave()
    assert saved(tmp_path)["passthrough_hotkey"] == "F7"


# ---------------------------------------------------------------- 费用估算
def test_cost_estimate_and_price_overrides():
    cfg = dict(config.DEFAULTS, region="beijing")
    assert protocol.prices(cfg) == (40.0, 160.0)
    # 一分钟输入 + 一分钟输出：60×7×40 + 60×12.5×160 = 136800 → 0.1368 元
    assert abs(protocol.estimate_cost(cfg, 60, 60) - 0.1368) < 1e-9
    assert protocol.prices(dict(cfg, region="singapore")) == (56.2, 224.8)
    custom = dict(cfg, price_in=10.0, price_out=20.0)
    assert abs(protocol.estimate_cost(custom, 100, 100) - (100 * 7 * 10 + 100 * 12.5 * 20) / 1e6) < 1e-12
    assert protocol.estimate_cost(cfg, 0, 0) == 0.0


def test_usage_label_and_price_fields_are_live(window, tmp_path):  # noqa: F811
    w = window
    assert w.usage_label.text() == ""
    w._on_usage(600.0, 300.0)
    text = w.usage_label.text()
    assert "已发送语音 00:10:00" in text and "译音 00:05:00" in text
    expected = protocol.estimate_cost(w.cfg, 600, 300)
    assert f"¥{expected:.2f}" in text
    w.price_in_edit.setText("1000")
    w.price_out_edit.setText("2000")
    w._autosave()
    assert f"¥{(600 * 7 * 1000 + 300 * 12.5 * 2000) / 1e6:.2f}" in w.usage_label.text()
    assert "输入 1000 元" in w.price_hint.text()
    cfg = saved(tmp_path)
    assert cfg["price_in"] == 1000.0 and cfg["price_out"] == 2000.0
    w.price_in_edit.setText("abc")  # 乱填时退回自动价格，不会崩
    w._autosave()
    assert saved(tmp_path)["price_in"] == 0.0 and "输入 56.2 元" in w.price_hint.text()


def test_config_accepts_whole_number_prices(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"price_in": 40, "output_gain": 2, "api_key": 5}), encoding="utf-8")
    cfg = config.load(path)
    assert cfg["price_in"] == 40.0 and cfg["output_gain"] == 2.0 and cfg["api_key"] == ""


# ---------------------------------------------------------------- 待回复列表
def test_pending_questions_list(window):  # noqa: F811
    w = window
    assert w.pending_box.isHidden()
    w._on_comment_item(comment())
    w._on_comment_item(comment(id=2, name="Sarah", name_zh="莎拉", text="love it", text_zh="好喜欢", question=False))
    w._on_comment_item(comment(id=3, name="Anna", name_zh="", text="price?", text_zh="", translated=False, question=True))
    assert not w.pending_box.isHidden() and w.pending_list.count() == 2
    assert w.pending_list.item(0).text() == "迈克 (Mike_92)：这个有蓝色的吗？"
    assert w.pending_list.item(1).text() == "Anna：price?"
    assert "（2）" in w.pending_title.text()
    w._answer_pending(w.pending_list.item(0))  # 点一下 = 已回复
    assert w.pending_list.count() == 1 and "（1）" in w.pending_title.text()
    w._clear_comments()  # 清空弹幕不会把没回复的提问弄丢
    assert w.pending_list.count() == 1
    w._clear_pending()
    assert w.pending_box.isHidden()


def test_pending_list_is_capped_and_plain_text(window):  # noqa: F811
    for i in range(60):
        window._on_comment_item(comment(id=i, name=f"u{i}", name_zh="", text=f"<b>q{i}</b>?", text_zh="", translated=False))
    assert window.pending_list.count() == 50
    assert window.pending_list.item(49).text() == "u59：<b>q59</b>?"


# ---------------------------------------------------------------- 创建音色：录音检查和请求
def tone(seconds=12.0, rate=48000, amp=0.2):
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_recording_checks():
    assert voice_enroll.check_recording(tone(), 48000) == ""
    assert "太短" in voice_enroll.check_recording(tone(2.0), 48000)
    assert "采样率" in voice_enroll.check_recording(tone(12.0, 16000), 16000)
    assert "太小" in voice_enroll.check_recording(tone(amp=0.001), 48000)
    assert "爆音" in voice_enroll.check_recording(np.clip(tone(amp=5.0), -1, 1), 48000)


def test_wav_is_valid_mono_16bit():
    data = voice_enroll.build_wav(tone(6.0), 48000)
    with wave.open(io.BytesIO(data)) as f:
        assert (f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getnframes()) == (1, 2, 48000, 288000)


def enroll_cfg(**extra):
    cfg = dict(config.DEFAULTS, api_key="sk-test", workspace_id="ws1", region="singapore")
    cfg.update(extra)
    return cfg


def test_enroll_request_shape():
    assert voice_enroll.enroll_url(enroll_cfg()) == (
        "https://ws1.ap-southeast-1.maas.aliyuncs.com/api/v1/services/audio/tts/customization"
    )
    body = voice_enroll.build_request(enroll_cfg(), b"RIFFdata", "我的 voice-1!")
    assert body["model"] == "qwen-voice-enrollment"
    assert body["input"]["action"] == "create"
    assert body["input"]["target_model"] == "qwen3.8-livetranslate-flash-realtime"
    assert body["input"]["preferred_name"] == "voice1"  # 只留字母数字下划线
    assert body["input"]["audio"]["data"].startswith("data:audio/wav;base64,UklGRmRhdGE")
    assert body["parameters"] == {"voice_clone_mode": "crosslingual"}
    legacy = voice_enroll.build_request(enroll_cfg(model="qwen3.5-livetranslate-flash-realtime"), b"x", "")
    assert "parameters" not in legacy and legacy["input"]["preferred_name"].startswith("live_")
    custom = voice_enroll.build_request(enroll_cfg(voice_target_model="qwen3.8-omni-flash-realtime"), b"x", "a")
    assert custom["input"]["target_model"] == "qwen3.8-omni-flash-realtime"
    assert len(voice_enroll.clean_name("x" * 40)) == 16


def enroll_with(handler, **cfg_extra):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return voice_enroll.create_voice(enroll_cfg(**cfg_extra), b"RIFF", "v1", http=http)


def test_create_voice_success_and_errors():
    seen = {}

    def ok(request):
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"output": {"voice": "qwen-voice-abc", "target_model": "m"}, "usage": {"count": 1}})

    assert enroll_with(ok) == "qwen-voice-abc"
    assert seen["auth"] == "Bearer sk-test" and seen["body"]["input"]["action"] == "create"

    with pytest.raises(voice_enroll.EnrollError, match="API Key"):
        enroll_with(lambda r: httpx.Response(401, json={"code": "InvalidApiKey", "message": "bad"}))
    with pytest.raises(voice_enroll.EnrollError, match="音色适用模型"):
        enroll_with(lambda r: httpx.Response(400, json={"code": "InvalidParameter", "message": "target_model not supported"}))
    with pytest.raises(voice_enroll.EnrollError, match="录音不合格"):
        enroll_with(lambda r: httpx.Response(400, json={"code": "Audio.PreprocessError", "message": "audio too noisy"}))
    with pytest.raises(voice_enroll.EnrollError, match="没有给出音色 ID"):
        enroll_with(lambda r: httpx.Response(200, json={"output": {}}))
    with pytest.raises(voice_enroll.EnrollError, match="API Key"):
        enroll_with(ok, api_key="")
    with pytest.raises(voice_enroll.EnrollError, match="Workspace ID"):
        enroll_with(ok, workspace_id="")

    def offline(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(voice_enroll.EnrollError, match="网络不通"):
        enroll_with(offline)


# ---------------------------------------------------------------- 录音器
class PulseCapture:
    """假麦克风：每次回调给 0.1 秒 48kHz 的声音。"""

    instances = []

    def __init__(self, device, on_audio):
        import threading

        self.rate = device["rate"]
        self.closed = False
        self._alive = True
        PulseCapture.instances.append(self)
        block = tone(0.1, 48000)

        def loop():
            while self._alive:
                on_audio(block)
                time.sleep(0.001)

        threading.Thread(target=loop, daemon=True).start()

    def close(self):
        self._alive = False
        self.closed = True


def record(monkeypatch, max_seconds, stop_after=None):
    PulseCapture.instances.clear()
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], []))
    monkeypatch.setattr(audio, "Capture", PulseCapture)
    recorder = Recorder(max_seconds)
    results, progress = [], []
    recorder.finished.connect(lambda mono, rate: results.append((mono, rate)))
    recorder.progress.connect(progress.append)
    recorder.start("")
    assert recorder.is_recording()
    deadline = time.time() + 10
    while time.time() < deadline and not results:
        app().processEvents()
        if stop_after is not None and progress and progress[-1] >= stop_after:
            recorder.stop()
        time.sleep(0.002)
    return recorder, results, progress


def test_recorder_stops_itself_at_the_limit(monkeypatch):
    recorder, results, progress = record(monkeypatch, max_seconds=1.0)
    assert len(results) == 1 and not recorder.is_recording()
    mono, rate = results[0]
    assert rate == 48000 and mono.size == 48000  # 正好截到上限
    assert PulseCapture.instances[0].closed and max(progress) >= 1.0


def test_recorder_manual_stop_and_missing_mic(monkeypatch):
    recorder, results, _ = record(monkeypatch, max_seconds=20.0, stop_after=0.5)
    mono, rate = results[0]
    assert 0.5 <= mono.size / rate < 2.0 and PulseCapture.instances[0].closed
    recorder.stop()  # 再点一次不会重复出结果
    app().processEvents()
    assert len(results) == 1

    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([], []))
    failures = []
    recorder.failed.connect(failures.append)
    recorder.start("")
    assert failures and "找不到麦克风" in failures[0] and not recorder.is_recording()


# ---------------------------------------------------------------- 创建音色：界面流程
def test_voice_creation_flow_in_window(window, tmp_path, monkeypatch):  # noqa: F811
    w = window
    w.key_edit.setText("sk-abc")
    w.workspace_edit.setText("ws-1")
    assert not w.preview_btn.isEnabled() and not w.create_voice_btn.isEnabled()

    w._on_record_finished(tone(2.0), 48000)  # 太短：能试听，但不能拿去创建
    assert w.preview_btn.isEnabled() and not w.create_voice_btn.isEnabled() and "太短" in w.record_status.text()

    w._on_record_finished(tone(12.0), 48000)
    assert w.create_voice_btn.isEnabled() and "12.0 秒" in w.record_status.text()

    calls = {}

    def fake_create(cfg, wav, name="", http=None):
        calls["cfg"], calls["wav"] = cfg, wav
        return "qwen-voice-xyz"

    monkeypatch.setattr(voice_enroll, "create_voice", fake_create)
    w._create_voice()
    deadline = time.time() + 5
    while time.time() < deadline and w.voice_id_edit.text() != "qwen-voice-xyz":
        app().processEvents()
        time.sleep(0.01)
    assert calls["cfg"]["api_key"] == "sk-abc" and calls["wav"][:4] == b"RIFF"
    assert w.voice_id_edit.text() == "qwen-voice-xyz" and w.voice_saved.isChecked()
    assert "创建成功" in w.record_status.text()
    cfg = saved(tmp_path)
    assert cfg["voice_id"] == "qwen-voice-xyz" and cfg["voice_mode"] == "voice_id"  # 下次开始翻译就会用它


def test_voice_creation_failure_is_shown_and_retryable(window, monkeypatch):  # noqa: F811
    w = window
    w._on_record_finished(tone(12.0), 48000)

    def boom(cfg, wav, name="", http=None):
        raise voice_enroll.EnrollError("创建音色失败（400）：target_model not supported")

    monkeypatch.setattr(voice_enroll, "create_voice", boom)
    w._create_voice()
    deadline = time.time() + 5
    while time.time() < deadline and "失败" not in w.record_status.text():
        app().processEvents()
        time.sleep(0.01)
    assert "target_model" in w.record_status.text()
    assert w.create_voice_btn.isEnabled() and w.record_btn.isEnabled() and w.voice_id_edit.text() == ""


def test_cannot_record_while_translating(window):  # noqa: F811
    window.engine.running = True
    window._toggle_record()
    assert "先停止翻译" in window.record_status.text() and not window.recorder.is_recording()


# ---------------------------------------------------------------- 测试麦克风（不用开始翻译）
def mic_setup(monkeypatch, capture_class):
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], []))
    monkeypatch.setattr(audio, "Capture", capture_class)


def pump(seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app().processEvents()
        time.sleep(0.005)


def test_mic_test_shows_level_without_translating(window, monkeypatch):  # noqa: F811
    w = window
    PulseCapture.instances.clear()
    mic_setup(monkeypatch, PulseCapture)
    assert w.level_bar.value() == 0
    w.mic_test_btn.click()
    assert w.mic_tester.is_running() and w.mic_test_btn.text() == "停止测试" and not w.input_box.isEnabled()
    assert "正在测试麦克风" in w.status_label.text()
    assert "连接中" not in w.voice_pill.text()  # 只是测麦克风，不能显示成语音翻译在连接
    pump(0.3)
    assert w.level_bar.value() > 30  # 音量条在动
    assert w.engine.started_with is None  # 没有开始翻译，不花钱
    w.mic_test_btn.click()
    pump(0.05)
    assert not w.mic_tester.is_running() and PulseCapture.instances[0].closed
    assert w.mic_test_btn.text() == "测试麦克风" and w.input_box.isEnabled() and w.level_bar.value() == 0
    assert "收音正常" in w.status_label.text()


def test_mic_test_reports_silence_and_stops_itself(window, monkeypatch):  # noqa: F811
    import numpy as _np
    import threading

    class SilentCapture(PulseCapture):
        def __init__(self, device, on_audio):
            self.rate, self.closed, self._alive = device["rate"], False, True
            PulseCapture.instances.append(self)
            block = _np.zeros(4800, dtype=_np.float32)

            def loop():
                while self._alive:
                    on_audio(block)
                    time.sleep(0.002)

            threading.Thread(target=loop, daemon=True).start()

    w = window
    mic_setup(monkeypatch, SilentCapture)
    monkeypatch.setattr(type(w), "MIC_TEST_SECONDS", 0.2)
    w.mic_test_btn.click()
    pump(0.6)  # 到时间自己停
    assert not w.mic_tester.is_running() and not w.mic_test_btn.isChecked()
    assert "收到的是静音" in w.status_label.text() and "隐私" in w.status_label.text()


def test_mic_test_gives_way_to_translation_and_reports_missing_mic(window, monkeypatch):  # noqa: F811
    w = window
    PulseCapture.instances.clear()
    mic_setup(monkeypatch, PulseCapture)
    w.key_edit.setText("sk-abc")
    w.workspace_edit.setText("ws-1")
    w.mic_test_btn.click()
    assert w.mic_tester.is_running()
    w._toggle_run()  # 开始翻译：测试自动停，把麦克风让出来
    assert not w.mic_tester.is_running() and PulseCapture.instances[0].closed and w.engine.running
    assert not w.mic_test_btn.isEnabled()
    w._toggle_run()
    w._on_status("stopped", "已停止")
    assert w.mic_test_btn.isEnabled()

    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([], []))
    w.mic_test_btn.click()
    assert not w.mic_tester.is_running() and not w.mic_test_btn.isChecked()
    assert "找不到麦克风" in w.status_label.text()


def test_level_meter_shows_quiet_sounds():
    from live_translator.ui import level_percent

    assert level_percent(0.0) == 0 and level_percent(0.0005) == 0
    assert 20 <= level_percent(0.005) <= 30   # 很小的声音也看得出在动（旧的算法这里只有 2%）
    assert 55 <= level_percent(0.05) <= 60    # 正常说话
    assert level_percent(1.0) == 100 and level_percent(5.0) == 100
    values = [level_percent(v) for v in (0.001, 0.003, 0.01, 0.03, 0.1, 0.3)]
    assert values == sorted(values) and len(set(values)) == len(values)


def test_mic_test_tells_quiet_from_dead_device(window, monkeypatch):  # noqa: F811
    import numpy as _np
    import threading

    def capture_with(amplitude, send=True):
        class Capture(PulseCapture):
            def __init__(self, device, on_audio):
                self.rate, self.closed, self._alive = device["rate"], False, True
                block = _np.full(4800, amplitude, dtype=_np.float32)

                def loop():
                    while self._alive and send:
                        on_audio(block)
                        time.sleep(0.002)

                threading.Thread(target=loop, daemon=True).start()
        return Capture

    w = window
    mic_setup(monkeypatch, capture_with(0.006))
    w.mic_test_btn.click()
    pump(0.2)
    assert w.level_bar.value() > 15  # 偏小的声音，音量条也有显示
    w.mic_test_btn.click()
    assert "偏小" in w.status_label.text()
    # 结论后面带着排查用的数据
    assert "诊断信息：Mic · 48000Hz · 1 声道" in w.status_label.text() and "-44 分贝" in w.status_label.text()

    mic_setup(monkeypatch, capture_with(0.0, send=False))
    w.mic_test_btn.click()
    pump(0.2)
    w.mic_test_btn.click()
    assert "没有送来任何数据" in w.status_label.text() and "收到 0 块数据" in w.status_label.text()


# ---------------------------------------------------------------- 录音和音色在重启后还在
def test_wav_roundtrip_and_bad_file():
    mono, rate = voice_enroll.read_wav(voice_enroll.build_wav(tone(1.0), 48000))
    assert rate == 48000 and mono.size == 48000 and abs(float(np.max(np.abs(mono))) - 0.2) < 0.01
    with pytest.raises(ValueError):
        voice_enroll.read_wav(b"not a wav file")


def test_recording_and_voice_survive_a_restart(window, tmp_path, monkeypatch):  # noqa: F811
    """用户反馈：更新之后"试听"变灰、提示没了，以为音色丢了。"""
    from live_translator.ui import MainWindow

    w = window
    assert "在安静的环境里点" in w.record_status.text() and not w.preview_btn.isEnabled()
    w._on_record_finished(tone(12.0), 48000)
    assert (tmp_path / "voice_sample.wav").exists()  # 录音存进了数据文件夹
    monkeypatch.setattr(voice_enroll, "create_voice", lambda cfg, wav, name="", http=None: "qwen-translate-vc-mine")
    w._create_voice()
    deadline = time.time() + 5
    while time.time() < deadline and w.voice_id_edit.text() != "qwen-translate-vc-mine":
        app().processEvents()
        time.sleep(0.01)
    w.close()

    again = MainWindow()  # 相当于更新后重新打开
    try:
        assert again.voice_id_edit.text() == "qwen-translate-vc-mine" and again.voice_saved.isChecked()
        assert again.preview_btn.isEnabled() and again.record_btn.text() == "● 重新录"
        assert "已有创建好的音色，可以直接使用" in again.record_status.text()
        assert "qwen-translate-vc-mine" in again.record_status.text()
        mono, rate = again._recording
        assert rate == 48000 and abs(mono.size / rate - 12.0) < 0.01
    finally:
        again.close()


# ---------------------------------------------------------------- 延时显示、收音放大、灵敏度
def test_latency_meter_measures_speech_to_english():
    from live_translator.engine import LatencyMeter

    m = LatencyMeter()
    assert m.audio(0.5) is None  # 还没开口，英文不算
    m.mic(0.001, 9.0)  # 安静
    for i in range(30):  # 10.0 秒开口，连说 3 秒
        m.mic(0.1, 10.0 + i * 0.1)
    assert abs(m.audio(12.1) - 2.1) < 1e-6
    assert m.audio(12.2) is None and m.audio(12.3) is None  # 同一段英文的后续数据不重复计
    for i in range(10):  # 停顿后第二句，20.0 秒开口
        m.mic(0.1, 20.0 + i * 0.1)
    assert abs(m.audio(22.5) - 2.5) < 1e-6
    assert abs(m.average() - 2.3) < 1e-6
    m.mic(0.1, 30.0)  # 开口后一直没等到英文
    m.mic(0.1, 60.0)  # 过期了，从这次重新算
    assert abs(m.audio(61.5) - 1.5) < 1e-6
    m.reset()
    assert m.average() == 0.0


def test_sensitivity_goes_into_the_session():
    base = {"model": "qwen3.8-livetranslate-flash-realtime", "voice_mode": "preset"}
    assert "input" not in protocol.build_session_update(base)["session"]["audio"]
    high = protocol.build_session_update({**base, "mic_sensitivity": "high"})["session"]["audio"]
    assert high["input"]["turn_detection"] == {"type": "speaker_detection", "threshold": 0.3}
    assert high["output"]["voice"] == "Tina"
    low = protocol.build_session_update({**base, "mic_sensitivity": "low"})["session"]["audio"]
    assert low["input"]["turn_detection"]["threshold"] == 0.7


def test_pickup_controls_really_take_effect(window):  # noqa: F811
    w = window
    w.boost_slider.setValue(250)
    assert w.engine.mic_boost == 2.5 and w.boost_label.text() == "250%"
    from live_translator.engine import Engine

    real = Engine()
    real.set_mic_boost(2.5)
    assert real._mic_boost == 2.5
    w.sensitivity_box.setCurrentIndex(w.sensitivity_box.findData("high"))
    w._autosave()
    stored = config.load()
    assert stored["mic_boost"] == 2.5 and stored["mic_sensitivity"] == "high"
    assert protocol.build_session_update(stored)["session"]["audio"]["input"]["turn_detection"]["threshold"] == 0.3
    w._on_latency(2.14, 2.3)
    assert "2.1 秒" in w.latency_label.text() and "2.3 秒" in w.latency_label.text()
