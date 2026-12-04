"""文件保存位置：设置、日志、更新包可以搬到别的盘。"""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

from live_translator import audio, config, theme


@pytest.fixture
def home(monkeypatch, tmp_path):
    """假装这是一台新电脑：C 盘的默认位置都在 tmp_path/c 下面。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "c" / "AppData"))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "c" / "Users" / "me"))
    return tmp_path


def test_default_locations(home):
    assert config.custom_data_dir() is None
    assert config.config_path() == home / "c" / "AppData" / "LiveTranslator" / "config.json"
    assert config.log_dir() == home / "c" / "Users" / "me" / "Documents" / "LiveTranslator" / "logs"
    assert "默认位置" in config.data_dir_description()


def test_move_to_another_drive_and_back(home):
    cfg = dict(config.DEFAULTS, api_key="sk-secret", glossary=[["帝舵", "Tudor"]])
    config.save(cfg)
    config.log_dir().mkdir(parents=True)
    (config.log_dir() / "2026-12-04_153648.txt").write_text("中文：喂喂喂", encoding="utf-8")
    old_config, old_logs = config.config_path(), config.log_dir()
    config.voice_sample_path().write_bytes(b"RIFFsample")

    target = home / "d" / "LiveTranslator数据"
    config.move_data_dir(target)
    assert config.voice_sample_path() == target / "voice_sample.wav"
    assert config.voice_sample_path().read_bytes() == b"RIFFsample"  # 录音样本也一起搬
    assert config.custom_data_dir() == target
    assert config.config_path() == target / "config.json" and config.log_dir() == target / "logs"
    assert config.cache_dir() == target / "cache"  # 更新包也下载到这里，不再占 C 盘
    loaded = config.load()
    assert loaded["api_key"] == "sk-secret" and loaded["glossary"] == [["帝舵", "Tudor"]]
    assert (target / "logs" / "2026-12-04_153648.txt").read_text(encoding="utf-8") == "中文：喂喂喂"
    assert not old_config.exists() and not old_logs.exists()  # 旧位置不留带密钥的设置文件
    assert str(target) in config.data_dir_description()

    config.save(dict(loaded, api_key="sk-new"))  # 之后的保存都落在新位置
    assert "sk-new" in (target / "config.json").read_text(encoding="utf-8") and not old_config.exists()

    config.move_data_dir(None)  # 搬回默认位置
    assert config.custom_data_dir() is None and config.load()["api_key"] == "sk-new"
    assert (old_logs / "2026-12-04_153648.txt").exists() and not (target / "config.json").exists()


def test_move_to_unwritable_place_changes_nothing(home):
    config.save(dict(config.DEFAULTS, api_key="sk-secret"))
    blocker = home / "file.txt"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(config.DataDirError, match="不能写入"):
        config.move_data_dir(blocker / "sub")  # 上一级是个文件，建不了文件夹
    assert config.custom_data_dir() is None and config.load()["api_key"] == "sk-secret"


def test_moving_to_the_same_place_is_harmless(home):
    config.save(dict(config.DEFAULTS, api_key="k"))
    config.move_data_dir(None)
    target = home / "d" / "data"
    config.move_data_dir(target)
    config.move_data_dir(target)
    assert config.load()["api_key"] == "k"


def test_change_location_from_the_window(home, monkeypatch):
    mic = {"index": 0, "name": "Mic", "rate": 48000, "channels": 1}
    monkeypatch.setattr(audio, "list_devices", lambda rescan=False: ([mic], []))
    monkeypatch.setattr(audio, "sd", object())
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    from live_translator.ui import MainWindow

    w = MainWindow()
    w.show()
    try:
        w.key_edit.setText("sk-abc")  # 还没来得及自动保存
        assert "默认位置" in w.data_dir_label.text() and not w.reset_dir_btn.isEnabled()

        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: "")  # 用户点了取消
        w._choose_data_dir()
        assert config.custom_data_dir() is None

        picked = home / "d"
        picked.mkdir()
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(picked))
        w._choose_data_dir()
        target = picked / "LiveTranslator数据"
        assert config.custom_data_dir() == target
        assert config.load()["api_key"] == "sk-abc"  # 搬之前先保存过，刚填的内容没丢
        assert str(target) in w.data_dir_label.text() and w.reset_dir_btn.isEnabled()
        assert "已更改" in w.data_dir_status.text()

        w.workspace_edit.setText("ws-9")
        w._autosave()
        assert "ws-9" in (target / "config.json").read_text(encoding="utf-8")

        # 翻译进行中不让搬
        class Busy:
            def is_running(self):
                return True

            def stop(self):
                pass

            def wait(self, timeout=0):
                pass

            def set_gain(self, gain):
                pass

            def update_cfg(self, cfg):
                pass

        real = w.engine
        w.engine = Busy()
        w.reset_dir_btn.click()
        assert config.custom_data_dir() == target and "请先停止翻译" in w.data_dir_status.text()
        w.engine = real
        w.reset_dir_btn.click()
        assert config.custom_data_dir() is None and config.load()["workspace_id"] == "ws-9"
    finally:
        w.close()
