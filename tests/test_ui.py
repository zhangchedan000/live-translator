"""界面冒烟测试：窗口能建出来，弹幕显示正确且不会被恶意评论注入。"""

import pytest
from PySide6.QtWidgets import QApplication

from live_translator import audio, config


@pytest.fixture
def window(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "log_dir", lambda: tmp_path / "logs")
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    cable = {"index": 1, "name": "CABLE Input (VB-Audio Virtual Cable)", "rate": 48000, "channels": 2}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], [cable]))
    monkeypatch.setattr(audio, "sd", object())
    app = QApplication.instance() or QApplication([])
    from live_translator.ui import MainWindow

    win = MainWindow()
    yield win
    win.close()
    app.processEvents()


def comment(**extra):
    base = {"id": 1, "kind": "comment", "name": "Mike_92", "name_zh": "迈克", "text": "Do you have it in blue?",
            "text_zh": "这个有蓝色的吗？", "question": True, "translated": True}
    base.update(extra)
    return base


def test_window_builds_and_saves_settings(window, tmp_path):
    assert window.tabs.count() == 4
    assert window.output_box.findData("CABLE Input (VB-Audio Virtual Cable)") >= 0
    window.key_edit.setText("sk-abc")
    window.workspace_edit.setText("ws-1")
    window.username_edit.setText("@myshop")
    window._add_glossary_row("冰丝", "ice silk")
    window._save_settings_clicked()
    saved = config.load(tmp_path / "config.json")
    assert saved["api_key"] == "sk-abc" and saved["workspace_id"] == "ws-1"
    assert saved["tiktok_username"] == "myshop" and saved["glossary"] == [["冰丝", "ice silk"]]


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
    assert "不错" not in window.comment_view.toPlainText()  # 开着"只看提问"时新来的闲聊不显示
    window.only_questions.setChecked(False)
    assert "Bob：不错" in window.comment_view.toPlainText()


def test_hostile_comment_is_shown_as_text(window):
    nasty = '<img src="http://evil.example/x.png"><b>x</b><a href="http://evil.example">click</a>'
    window._on_comment_item(comment(name="<i>h4x</i>", name_zh="", text=nasty, text_zh="", translated=False, question=False))
    assert nasty in window.comment_view.toPlainText() and "<i>h4x</i>" in window.comment_view.toPlainText()
    html = window.comment_view.toHtml()
    # 文档里不能出现真正的图片或链接标签，只能是转义后的文字
    assert "<img" not in html
    assert "<a " not in html
    assert "&lt;img" in html


def test_untranslated_comment_shows_original_once(window):
    window._on_comment_item(comment(name_zh="", text="hello", text_zh="", translated=False, question=False))
    assert window.comment_view.toPlainText().count("hello") == 1
