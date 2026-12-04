"""界面测试。重点：窗口里每个能改的东西都真的生效，不是摆设。"""

import pytest
from PySide6.QtWidgets import QApplication

from live_translator import audio, config, theme

CABLE = "CABLE Input (VB-Audio Virtual Cable)"


class StubEngine:
    """代替真正的语音引擎，记录界面对它做了什么。"""

    def __init__(self):
        self.running = False
        self.gain = None
        self.mic_boost = None
        self.clips = []
        self.passthrough = None
        self.started_with = None
        self.reconfigured_with = None

    def is_running(self):
        return self.running

    def start(self, cfg):
        self.running = True
        self.started_with = dict(cfg)

    def stop(self):
        self.running = False

    def wait(self, timeout=0):
        pass

    def set_gain(self, gain):
        self.gain = gain

    def play_clip(self, mono, rate):
        if self.running:
            self.clips.append((mono.size, rate))
        return self.running

    def set_mic_boost(self, boost):
        self.mic_boost = boost

    def set_passthrough(self, on):
        self.passthrough = on

    def reconfigure(self, cfg):
        self.reconfigured_with = dict(cfg)
        return True


class StubComments:
    def __init__(self):
        self.running = False
        self.updated_with = None
        self.started_with = None
        self.stops = 0

    def is_running(self):
        return self.running

    def start(self, cfg):
        self.running = True
        self.started_with = dict(cfg)

    def stop(self):
        self.stops += 1
        self.running = False

    def wait(self, timeout=0):
        pass

    def update_cfg(self, cfg):
        self.updated_with = dict(cfg)


@pytest.fixture
def window(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "log_dir", lambda: tmp_path / "logs")
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    mic2 = {"index": 3, "name": "Lavalier", "rate": 48000, "channels": 1}
    cable = {"index": 1, "name": CABLE, "rate": 48000, "channels": 2}
    phones = {"index": 2, "name": "Headphones", "rate": 48000, "channels": 2}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic, mic2], [phones, cable]))
    monkeypatch.setattr(audio, "sd", object())
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    from live_translator.ui import MainWindow

    win = MainWindow()
    win.engine = StubEngine()
    win.comment_engine = StubComments()
    win.show()
    yield win
    win.close()
    app.processEvents()


def saved(tmp_path):
    return config.load(tmp_path / "config.json")


def comment(**extra):
    base = {"id": 1, "kind": "comment", "name": "Mike_92", "name_zh": "迈克", "text": "Do you have it in blue?",
            "text_zh": "这个有蓝色的吗？", "question": True, "translated": True}
    base.update(extra)
    return base


# ---------------------------------------------------------------- 每个控件都写进设置
def test_every_input_is_saved(window, tmp_path):
    w = window
    w.key_edit.setText("sk-abc")
    w.workspace_edit.setText("ws-1")
    w.region_box.setCurrentIndex(w.region_box.findData("beijing"))
    w.model_box.setCurrentText("qwen3.5-livetranslate-flash-realtime")
    w.text_model_edit.setText("qwen-custom")
    w.endpoint_edit.setText("wss://example.test/rt")
    w.euler_edit.setText("euler-1")
    w.username_edit.setText("@myshop")
    w.input_box.setCurrentIndex(w.input_box.findData("Lavalier"))
    w.output_box.setCurrentIndex(w.output_box.findData(CABLE))
    w.monitor_box.setCurrentIndex(w.monitor_box.findData("Headphones"))
    w._add_glossary_row("冰丝", "ice silk")
    w._add_glossary_row("只填了一边", "")
    w.voice_preset.setChecked(True)
    w.voice_preset_edit.setText("Cherry")
    w.voice_id_edit.setText("voice-9")
    w.gain_slider.setValue(150)
    assert w._save_timer.isActive()  # 改动触发了自动保存，不需要点任何"保存"按钮
    w._autosave()

    cfg = saved(tmp_path)
    assert cfg["api_key"] == "sk-abc" and cfg["workspace_id"] == "ws-1" and cfg["region"] == "beijing"
    assert cfg["model"] == "qwen3.5-livetranslate-flash-realtime" and cfg["text_model"] == "qwen-custom"
    assert cfg["endpoint_override"] == "wss://example.test/rt" and cfg["euler_api_key"] == "euler-1"
    assert cfg["tiktok_username"] == "myshop"
    assert (cfg["input_device"], cfg["output_device"], cfg["monitor_device"]) == ("Lavalier", CABLE, "Headphones")
    assert cfg["glossary"] == [["冰丝", "ice silk"]]
    assert cfg["voice_mode"] == "preset" and cfg["voice_preset"] == "Cherry" and cfg["voice_id"] == "voice-9"
    assert cfg["output_gain"] == 1.5
    assert "已自动保存" in w.saved_label.text()


def test_settings_survive_restart(window, tmp_path):
    window.key_edit.setText("sk-keep")
    window.username_edit.setText("shop2")
    window._add_glossary_row("加绒", "fleece-lined")
    window.voice_saved.setChecked(True)
    window.voice_id_edit.setText("v-1")
    window.close()  # 关窗口时也会保存

    from live_translator.ui import MainWindow

    again = MainWindow()
    assert again.key_edit.text() == "sk-keep" and again.username_edit.text() == "shop2"
    assert again._read_glossary() == [["加绒", "fleece-lined"]]
    assert again.voice_saved.isChecked() and again.voice_id_edit.text() == "v-1"
    again.close()


def test_typing_in_a_voice_field_selects_that_option(window):
    assert window.voice_clone.isChecked()
    window.voice_id_edit.textEdited.emit("v")
    assert window.voice_saved.isChecked()
    window.voice_preset_edit.textEdited.emit("T")
    assert window.voice_preset.isChecked()


def test_deleting_glossary_rows_is_saved(window, tmp_path):
    window._add_glossary_row("a", "A")
    window._add_glossary_row("b", "B")
    window._autosave()
    window.glossary_table.selectRow(0)
    window._delete_glossary_rows()
    assert window._save_timer.isActive()
    window._autosave()
    assert saved(tmp_path)["glossary"] == [["b", "B"]]
    assert "共 1 条" in window.glossary_count.text()


# ---------------------------------------------------------------- 开始翻译用的是窗口里的当前值
def test_start_uses_current_window_values(window):
    w = window
    w.key_edit.setText("sk-abc")
    w.workspace_edit.setText("ws-1")
    w.output_box.setCurrentIndex(w.output_box.findData(CABLE))
    w._add_glossary_row("冰丝", "ice silk")
    w.passthrough_btn.setChecked(True)
    w._toggle_run()  # 没等自动保存的计时器，直接点开始
    started = w.engine.started_with
    assert started["api_key"] == "sk-abc" and started["output_device"] == CABLE
    assert started["glossary"] == [["冰丝", "ice silk"]] and started["voice_mode"] == "clone_once"
    assert w.engine.passthrough is True
    assert w.start_btn.text() == "停止翻译" and not w.input_box.isEnabled()
    w._toggle_run()
    assert w.engine.running is False


def test_start_without_account_goes_to_settings(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: shown.append(a[2]))
    window._toggle_run()
    assert window.engine.started_with is None and window.tabs.currentWidget() is window._settings_page and "API Key" in shown[0]


# ---------------------------------------------------------------- 立即生效的控件
def test_volume_and_passthrough_apply_immediately(window):
    window.gain_slider.setValue(180)
    assert window.engine.gain == 1.8 and window.gain_label.text() == "180%"
    window.passthrough_btn.setChecked(True)
    assert window.engine.passthrough is True and "原声直通中" in window.passthrough_btn.text()
    window.passthrough_btn.setChecked(False)
    assert window.engine.passthrough is False


# ---------------------------------------------------------------- 翻译进行中修改：提示并应用
def running(window):
    window.key_edit.setText("sk-abc")
    window.workspace_edit.setText("ws-1")
    window._toggle_run()
    assert window.engine.running and not window.banner.isVisible()


def test_changes_during_translation_show_banner_and_apply(window):
    running(window)
    window._add_glossary_row("冰丝", "ice silk")
    window._autosave()
    assert window.banner.isVisible() and "术语表" in window.banner_label.text()
    assert window.engine.reconfigured_with is None  # 没点应用之前不会偷偷重连

    window.apply_btn.click()
    assert window.engine.reconfigured_with["glossary"] == [["冰丝", "ice silk"]]
    assert not window.banner.isVisible()

    window.voice_preset.setChecked(True)
    window._autosave()
    assert window.banner.isVisible()
    window.apply_btn.click()
    assert window.engine.reconfigured_with["voice_mode"] == "preset" and not window.banner.isVisible()


def test_changes_that_need_no_reconnect_do_not_nag(window):
    running(window)
    window.gain_slider.setValue(140)
    window.text_model_edit.setText("other-model")
    window.username_edit.setText("shop")
    window._autosave()
    assert not window.banner.isVisible()


def test_banner_goes_away_when_translation_stops(window):
    running(window)
    window._add_glossary_row("a", "A")
    window._autosave()
    assert window.banner.isVisible()
    window.engine.running = False
    window._on_status("stopped", "已停止")
    assert not window.banner.isVisible() and window.start_btn.text() == "开始翻译" and window.input_box.isEnabled()


# ---------------------------------------------------------------- 弹幕
def test_comment_settings_reach_running_comment_engine(window):
    window.username_edit.setText("myshop")
    window._toggle_comments()
    assert window.comment_engine.started_with["tiktok_username"] == "myshop"
    assert not window.username_edit.isEnabled() and window.comment_btn.text() == "断开弹幕"

    window.key_edit.setText("sk-new")
    window.text_model_edit.setText("model-2")
    window._add_glossary_row("冰丝", "ice silk")
    window._autosave()
    updated = window.comment_engine.updated_with
    assert updated["api_key"] == "sk-new" and updated["text_model"] == "model-2"
    assert updated["glossary"] == [["冰丝", "ice silk"]]
    assert not window.banner.isVisible()  # 弹幕不用重连就生效，不需要提示

    window.euler_edit.setText("euler-2")  # 这个要重连才生效
    window._autosave()
    assert window.banner.isVisible() and "弹幕连接 Key" in window.banner_label.text()
    window.apply_btn.click()
    assert window.comment_engine.stops == 1


def test_comments_render_and_filter(window):
    window._on_comment_item(comment())
    window._on_comment_item(comment(id=2, name="Sarah", name_zh="莎拉", text="love it", text_zh="好喜欢", question=False))
    window._on_comment_item(comment(id=3, kind="gift", name="Sarah", name_zh="莎拉", text="Rose x5", text_zh=""))
    text = window.comment_view.toPlainText()
    assert "迈克 (Mike_92)：这个有蓝色的吗？" in text and "Do you have it in blue?" in text
    assert "莎拉 (Sarah)：好喜欢" in text and "送了 Rose x5" in text
    window.only_questions.setChecked(True)
    filtered = window.comment_view.toPlainText()
    assert "这个有蓝色的吗？" in filtered and "好喜欢" not in filtered and "Rose" not in filtered
    window._on_comment_item(comment(id=4, name="Bob", name_zh="", text="nice", text_zh="不错", question=False))
    assert "不错" not in window.comment_view.toPlainText()
    window.only_questions.setChecked(False)
    assert "Bob：不错" in window.comment_view.toPlainText()
    window._clear_comments()
    assert window.comment_view.toPlainText() == ""


def test_hostile_comment_is_shown_as_text(window):
    nasty = '<img src="http://evil.example/x.png"><b>x</b><a href="http://evil.example">click</a>'
    window._on_comment_item(comment(name="<i>h4x</i>", name_zh="", text=nasty, text_zh="", translated=False, question=False))
    assert nasty in window.comment_view.toPlainText() and "<i>h4x</i>" in window.comment_view.toPlainText()
    html = window.comment_view.toHtml()
    assert "<img" not in html and "<a " not in html and "&lt;img" in html


def test_status_pills_follow_state(window):
    window._on_status("live", "翻译中")
    assert "翻译中" in window.voice_pill.text() and theme.SUCCESS in window.voice_pill.text()
    window._on_comment_status("live", "已连上 @x 的直播间")
    assert "已连接" in window.comment_pill.text()
    window._on_comment_status("warning", "弹幕翻译服务返回 500")
    assert "已连接" in window.comment_pill.text()
    assert "已连上" in window.comment_status.text()  # 连接状态没有被翻译的提示盖掉
    assert "500" in window.translate_status.text()


def test_translation_status_line_explains_why_nothing_is_translated(window):
    w = window
    # 没填 Key：一打开就写明原因
    assert "还没有填写 API Key" in w.translate_status.text()
    # 连上直播间之后，这句话还在（之前的版本会被"已连上"盖掉）
    w._on_comment_status("warning", w.translate_status.text())
    w._on_comment_status("live", "已连上 @x 的直播间")
    assert "还没有填写 API Key" in w.translate_status.text() and "已连上" in w.comment_status.text()
    # 只填了 Key 还不够，会接着提示缺 Workspace ID
    w.key_edit.setText("sk-abc")
    w._autosave()
    assert "Workspace ID" in w.translate_status.text()
    # 都填上：马上变成"已开启"，并写明用的是哪家
    w.workspace_edit.setText("ws-1")
    w._autosave()
    assert "翻译已开启" in w.translate_status.text() and "阿里云千问" in w.translate_status.text()
    # 翻译出错时显示原因，恢复后回到正常
    w._on_comment_status("warning", "弹幕翻译被拒绝：API Key 无效或和地域不匹配。")
    assert "API Key 无效" in w.translate_status.text()
    w._on_comment_status("translating", "翻译已恢复正常")
    assert "翻译已开启" in w.translate_status.text()


# ---------------------------------------------------------------- 窗口大小、位置、分隔条
def test_window_size_and_dividers_are_remembered(window, tmp_path):
    from live_translator.ui import MainWindow

    app = QApplication.instance()
    w = window
    w.tabs.setCurrentIndex(0)
    w.resize(980, 707)  # 用最小宽度：测试环境的假屏幕很小，恢复时宽度会被限制到这个值
    import time as _time
    for _ in range(100):
        app.processEvents()
        if w._splits_applied:
            break
        _time.sleep(0.01)
    assert w._splits_applied and w._save_timer.isActive()  # 改窗口大小会触发自动保存
    default_left = w.main_splitter.sizes()[0]
    total = sum(w.main_splitter.sizes())
    w.main_splitter.setSizes([total // 4, total - total // 4])  # 把弹幕区拖宽
    sub_total = sum(w.subtitle_splitter.sizes())
    w.subtitle_splitter.setSizes([sub_total // 4, sub_total - sub_total // 4])
    app.processEvents()
    w.main_splitter.splitterMoved.emit(0, 1)  # 用户拖动分隔条时软件收到的就是这个通知
    main_before, sub_before = w.main_splitter.sizes(), w.subtitle_splitter.sizes()
    assert default_left - main_before[0] > 60  # 确实和默认位置不一样了

    # 切到别的页再关：这时分隔条读出来是 0，不能把刚才记住的位置冲掉
    w.tabs.setCurrentIndex(3)
    app.processEvents()
    w.close()
    stored = saved(tmp_path)
    assert stored["window_geometry"] and stored["split_main"] == main_before and stored["split_subtitles"] == sub_before

    again = MainWindow()
    again.show()
    again.tabs.setCurrentIndex(0)
    import time as _time
    for _ in range(100):  # 分隔条要等页面排好版才恢复
        app.processEvents()
        if again._splits_applied:
            break
        _time.sleep(0.01)
    app.processEvents()
    assert again._splits_applied
    # 测试机的屏幕很小，窗口会被限制在屏幕以内，所以高度允许差一点（真实电脑的屏幕放得下，不会差）
    assert abs(again.height() - 707) <= 40
    left, right = again.main_splitter.sizes()
    top, bottom = again.subtitle_splitter.sizes()
    assert abs(left - main_before[0]) <= 12 and abs(top - sub_before[0]) <= 20  # 还是我调好的位置，不是默认的
    assert default_left - left > 60
    again.close()


def test_broken_window_settings_do_not_stop_startup(tmp_path, monkeypatch, window):
    from live_translator.ui import MainWindow

    cfg = dict(config.DEFAULTS, window_geometry="这不是合法的数据!!", split_main=[0, -5, "x"], split_subtitles=[1])
    config.save(cfg, tmp_path / "config.json")
    again = MainWindow()
    again.show()
    again.tabs.setCurrentIndex(0)
    QApplication.instance().processEvents()
    assert again.width() >= 980 and all(size > 0 for size in again.main_splitter.sizes())
    again.close()


def test_quick_service_chooser_stays_in_sync_with_settings(window, tmp_path):
    w = window
    assert w.quick_provider_box.currentData() == "aliyun"
    w.quick_provider_box.setCurrentIndex(w.quick_provider_box.findData("google_free"))
    w.quick_provider_box.activated.emit(w.quick_provider_box.currentIndex())  # 用户在弹幕区亲手选的
    assert w.provider_box.currentData() == "google_free"
    assert saved(tmp_path)["comment_provider"] == "google_free"
    assert "谷歌翻译" in w.translate_status.text()
    w.provider_box.setCurrentIndex(w.provider_box.findData("tencent"))  # 在设置页改，弹幕区跟着变
    assert w.quick_provider_box.currentData() == "tencent"


def test_confirmed_voice_is_shown_and_mismatch_is_flagged(window):
    w = window
    w._on_voice_confirmed("qwen-translate-vc-mine", "qwen-translate-vc-mine")
    assert "服务器已确认采用 qwen-translate-vc-mine" in w.voice_label.text()
    w._on_voice_confirmed("qwen-translate-vc-mine", "Tina")
    assert "音色不一致" in w.voice_label.text() and "Tina" in w.voice_label.text()
    w._on_voice_confirmed("qwen-translate-vc-mine", "")
    assert "没有写它采用了哪个" in w.voice_label.text()
    w._on_status("stopped", "已停止")
    assert w.voice_label.text() == ""
