"""快捷话（提前做好的英文，点一下就播）和断线提醒。"""
import asyncio
import threading
import time

import numpy as np
from PySide6.QtWidgets import QApplication
from websockets.asyncio.server import serve

from live_translator import audio, config, engine as engine_module
from live_translator.engine import Engine, PhraseMaker, trim_silence
from tests.test_core import FakeServer
from tests.test_engine import FakeCapture, FakePlayer
from tests.test_ui import window  # noqa: F401


def test_trim_silence_keeps_only_the_voice():
    rate = 24000
    clip = np.concatenate([np.zeros(rate), 0.3 * np.ones(rate // 2), np.zeros(rate)]).astype(np.float32)
    trimmed = trim_silence(clip, rate)
    assert rate // 2 <= trimmed.size <= rate // 2 + int(rate * 0.13)
    assert trim_silence(np.zeros(1000, dtype=np.float32), rate).size == 0


def test_phrase_maker_records_the_translated_english(monkeypatch):
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], []))
    monkeypatch.setattr(audio, "Capture", FakeCapture)
    monkeypatch.setattr(PhraseMaker, "QUIET_AFTER", 0.3)
    server, ready, box = FakeServer(), threading.Event(), {}

    def serve_thread():
        async def main():
            box["stop"] = asyncio.Event()
            async with serve(server.handler, "127.0.0.1", 0) as srv:
                box["port"], box["loop"] = srv.sockets[0].getsockname()[1], asyncio.get_running_loop()
                ready.set()
                await box["stop"].wait()

        asyncio.run(main())

    threading.Thread(target=serve_thread, daemon=True).start()
    assert ready.wait(5)
    app = QApplication.instance() or QApplication([])
    maker = PhraseMaker()
    done, failed, states = [], [], []
    maker.finished.connect(lambda mono, zh, en: done.append((mono, zh, en)))
    maker.failed.connect(failed.append)
    maker.status.connect(lambda s, m: states.append(s))
    cfg = dict(config.DEFAULTS)
    cfg.update(api_key="sk-test", endpoint_override=f"ws://127.0.0.1:{box['port']}/rt", voice_mode="voice_id", voice_id="vc-me")
    maker.start(cfg)

    def pump(until, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            app.processEvents()
            if until():
                return True
            time.sleep(0.01)
        return False

    assert pump(lambda: "listening" in states)
    time.sleep(0.3)
    maker.finish()  # 用户点"说完了"
    assert pump(lambda: done or failed), states
    box["loop"].call_soon_threadsafe(box["stop"].set)
    assert not failed, failed
    mono, zh, en = done[0]
    assert zh == "大家好" and en == "Hello everyone" and mono.size == 2400
    assert server.setups[0]["session"]["audio"]["output"]["voice"] == "vc-me"  # 用的是你自己的音色
    assert states[-1] == "idle" and not maker.is_running()


def test_engine_plays_a_clip_to_every_output():
    FakePlayer.instances.clear()
    eng = Engine()
    assert eng.play_clip(np.ones(2400, dtype=np.float32), 24000) is False  # 没在翻译
    cable, phones = FakePlayer({"rate": 48000, "channels": 2}), FakePlayer({"rate": 44100, "channels": 2})
    eng._players = [(cable, None, None), (phones, None, None)]
    eng.is_running = lambda: True
    assert eng.play_clip(np.ones(2400, dtype=np.float32) * 0.2, 24000) is True
    assert abs(cable.samples - 4800) < 50 and abs(phones.samples - 4410) < 50


def test_phrase_board_saves_plays_and_deletes(window, tmp_path):  # noqa: F811
    from live_translator.ui import MainWindow

    w = window
    assert not w.phrase_strip.isVisibleTo(w) and w.cfg["phrases"] == []
    clip = (0.2 * np.sin(np.arange(24000) / 10)).astype(np.float32)
    w._on_phrase_finished(clip, "欢迎来到直播间", "Welcome to my live stream")
    (phrase,) = w.cfg["phrases"]
    pid = phrase["id"]
    assert (tmp_path / "phrases" / f"{pid}.wav").exists()
    assert config.load()["phrases"] == [{"id": pid, "zh": "欢迎来到直播间", "en": "Welcome to my live stream"}]
    assert w.phrase_buttons[pid].text() == "欢迎来到直播间"

    played = []
    w.preview.play = lambda mono, rate, device: played.append((mono.size, rate))
    w.phrase_buttons[pid].click()  # 没在翻译：只在本机试听
    assert played == [(24000, 24000)] and w.engine.clips == []
    w.engine.running = True
    w.phrase_buttons[pid].click()  # 翻译中：送进直播
    assert w.engine.clips == [(24000, 24000)] and len(played) == 1
    assert "Welcome to my live stream" in w.status_label.text()

    w._toggle_phrase_record()  # 翻译中不能录新的
    assert "停止翻译" in w.phrase_status.text() and not w.phrase_maker.is_running()
    w.engine.running = False
    w._rename_phrase(pid, "欢迎")
    w.close()

    again = MainWindow()  # 重启后还在，而且是从文件读回来的
    try:
        assert again.phrase_buttons[pid].text() == "欢迎"
        played.clear()
        again.preview.play = lambda mono, rate, device: played.append((mono.size, rate))
        again.phrase_buttons[pid].click()
        assert played == [(24000, 24000)]
        again._delete_phrase(pid)
        assert again.cfg["phrases"] == [] and not (tmp_path / "phrases" / f"{pid}.wav").exists()
        assert config.load()["phrases"] == [] and again.phrase_buttons == {}
    finally:
        again.close()


def test_disconnect_raises_an_alarm(window):  # noqa: F811
    w = window
    beeps = []
    w._beep = lambda: beeps.append(1)
    w._on_status("connecting", "正在连接")
    w._on_status("reconnecting", "连不上")  # 还没连上过，不算断线
    assert not w._alarms and not beeps
    w._on_status("live", "翻译中")
    w._on_status("reconnecting", "连接断开，1 秒后自动重连…")
    assert "语音翻译断开" in w.alarm_label.text() and w.alarm.isVisibleTo(w) and beeps == [1]
    w._on_comment_status("live", "已连上")
    w._on_comment_status("reconnecting", "断开")
    assert "弹幕断开" in w.alarm_label.text() and "语音翻译断开" in w.alarm_label.text() and len(beeps) == 2
    w._on_status("live", "翻译中")  # 恢复后自动消掉对应的提醒
    assert "语音" not in w.alarm_label.text() and "弹幕断开" in w.alarm_label.text()
    w._on_comment_status("live", "已连上")
    assert not w.alarm.isVisibleTo(w)

    w.alert_sound_box.setChecked(False)  # 关掉提示音：仍然亮红条，但不响
    w._autosave()
    assert config.load()["alert_sound"] is False
    w._on_status("reconnecting", "断开")
    assert w.alarm.isVisibleTo(w) and len(beeps) == 2


def test_phrases_move_with_the_data_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(config, "default_config_dir", lambda: home / "appdata")
    monkeypatch.setattr(config.Path, "home", lambda: home)
    config.phrases_dir().mkdir(parents=True)
    (config.phrases_dir() / "p1.wav").write_bytes(b"RIFF")
    config.save({**config.DEFAULTS, "phrases": [{"id": "p1", "zh": "欢迎", "en": "Welcome"}]})
    old = config.phrases_dir()
    config.move_data_dir(home / "d" / "data")
    assert config.phrases_dir() == home / "d" / "data" / "phrases"
    assert (config.phrases_dir() / "p1.wav").read_bytes() == b"RIFF" and not old.exists()
    assert config.load()["phrases"] == [{"id": "p1", "zh": "欢迎", "en": "Welcome"}]
    assert config.clean_phrases([{"id": "../x"}, {"id": "p1"}, {"id": "p1"}, "junk"]) == [{"id": "p1", "zh": "", "en": ""}]


def test_unplugged_device_choice_is_not_thrown_away(window, monkeypatch):  # noqa: F811
    """用户反馈：设置过的东西关掉再开变回默认。耳机没插时，不能把选过的设备悄悄换成默认再存掉。"""
    w = window
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    phones = {"index": 2, "name": "My Headset", "rate": 48000, "channels": 2}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], [phones]))
    w._refresh_devices(rescan=True)
    w.monitor_box.setCurrentIndex(w.monitor_box.findData("My Headset"))
    w._autosave()
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], []))  # 耳机拔了
    w._refresh_devices(rescan=True)
    assert w.monitor_box.currentData() == "My Headset" and "没接上" in w.monitor_box.currentText()
    w._autosave()
    assert config.load()["monitor_device"] == "My Headset"
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], [phones]))  # 又插上
    w._refresh_devices(rescan=True)
    assert w.monitor_box.currentText() == "My Headset"


def test_mouse_wheel_does_not_change_settings(window):  # noqa: F811
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    w = window
    w.sensitivity_box.setCurrentIndex(w.sensitivity_box.findData("high"))
    before = w.boost_slider.value()
    for control in (w.sensitivity_box, w.boost_slider):
        event = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, -120), QPoint(0, -120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(control, event)
    assert w.sensitivity_box.currentData() == "high" and w.boost_slider.value() == before


def test_app_icon_is_set():
    from live_translator import theme

    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    assert theme.icon_path().exists() and not app.windowIcon().isNull()


def test_preset_voice_list_really_changes_the_voice(window):  # noqa: F811
    from live_translator import protocol

    w = window
    values = [v for v, _, _ in protocol.PRESET_VOICES]
    assert len(values) == len(set(values)) == 47 and values[0] == "Tina"
    assert w.voice_preset_box.currentData() == "Tina"
    index = w.voice_preset_box.findData("Ethan")
    w.voice_preset_box.setCurrentIndex(index)
    w.voice_preset_box.activated.emit(index)  # 用户从列表里选了 Ethan
    assert w.voice_preset.isChecked() and w.voice_preset_edit.text() == "Ethan"
    w._autosave()
    stored = config.load()
    assert stored["voice_mode"] == "preset" and stored["voice_preset"] == "Ethan"
    session = protocol.build_session_update(stored)["session"]
    assert session["voice"] == "Ethan" and session["audio"]["output"]["voice"] == "Ethan"
    w.voice_preset_edit.setText("SomeNewVoice")  # 列表里没有的名称也能手动填
    assert w.voice_preset_box.currentData() == ""
    w.voice_preset_edit.setText("Liora Mira")
    assert w.voice_preset_box.currentData() == "Liora Mira"
