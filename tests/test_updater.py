"""软件内更新：查版本、下载校验、启动安装。"""

import hashlib
import sys
import time

import httpx
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from live_translator import updater
from tests.test_ui import saved, window  # noqa: F401

PREFIX = updater.DOWNLOAD_PREFIX


def release_json(tag="v0.7.3", name=updater.INSTALLER_NAME, url=None, size=5, digest=None):
    asset = {"name": name, "size": size, "browser_download_url": url or f"{PREFIX}{tag}/{name}"}
    if digest:
        asset["digest"] = digest
    return {"tag_name": tag, "body": "更新说明", "assets": [asset, {"name": "LiveTranslator-win64.zip", "size": 9,
            "browser_download_url": f"{PREFIX}{tag}/LiveTranslator-win64.zip"}]}


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_version_compare():
    assert updater.parse_version("v0.6.7") == (0, 6, 7) and updater.parse_version("1.2") == (1, 2)
    assert updater.parse_version("dev") is None and updater.parse_version("") is None
    assert updater.is_newer("v0.7.1", "v0.6.9") and updater.is_newer("v0.6.10", "v0.6.9")  # 按数字比，不是按字符比
    assert updater.is_newer("v1.0", "v0.99.99") and updater.is_newer("v0.7.0.1", "v0.7")
    assert not updater.is_newer("v0.6.7", "v0.6.7") and not updater.is_newer("v0.6.6", "v0.6.7")
    assert not updater.is_newer("v0.7", "v0.7.0")
    assert not updater.is_newer("v9.9.9", "dev")  # 开发版不提示更新


def test_fetch_latest_reads_installer_asset():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json=release_json(digest="sha256:" + "AB" * 32))

    release = updater.fetch_latest(http=client(handler))
    assert seen["url"] == "https://api.github.com/repos/zhangchedan000/live-translator/releases/latest"
    assert release.version == "v0.7.3" and release.size == 5 and release.notes == "更新说明"
    assert release.url == f"{PREFIX}v0.7.3/LiveTranslator-Setup.exe" and release.sha256 == "ab" * 32


@pytest.mark.parametrize("response,word", [
    (httpx.Response(403, json={}), "太频繁"),
    (httpx.Response(404, json={}), "私有"),
    (httpx.Response(500, json={}), "500"),
    (httpx.Response(200, text="not json"), "看不懂"),
    (httpx.Response(200, json={"tag_name": "nightly", "assets": []}), "版本号"),
    (httpx.Response(200, json=release_json(name="other.exe")), "没有提供安装包"),
    (httpx.Response(200, json=release_json(url="https://evil.example/LiveTranslator-Setup.exe")), "不是本项目的发布页"),
])
def test_fetch_latest_errors(response, word):
    with pytest.raises(updater.UpdateError, match=word):
        updater.fetch_latest(http=client(lambda request: response))


def test_fetch_latest_network_error():
    def offline(request):
        raise httpx.ConnectError("down")

    with pytest.raises(updater.UpdateError, match="连不上 GitHub"):
        updater.fetch_latest(http=client(offline))


def make_release(content=b"MZ-installer-bytes", **extra):
    values = dict(version="v0.7.3", notes="", url=f"{PREFIX}v0.7.3/LiveTranslator-Setup.exe", size=len(content),
                  sha256=hashlib.sha256(content).hexdigest())
    values.update(extra)
    return updater.Release(**values)


def test_download_verifies_and_reports_progress(tmp_path):
    content = b"MZ" + b"x" * 200000
    release = make_release(content)
    progress = []
    path = updater.download(release, progress=lambda got, total: progress.append((got, total)),
                            http=client(lambda request: httpx.Response(200, content=content)), folder=tmp_path)
    assert path.name == "LiveTranslator-Setup-v0.7.3.exe" and path.read_bytes() == content
    assert progress[-1] == (len(content), len(content)) and len(progress) >= 2
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("extra,word", [
    ({"sha256": "0" * 64}, "校验不通过"),
    ({"size": 999}, "大小不对"),
])
def test_download_rejects_tampered_or_incomplete_file(tmp_path, extra, word):
    content = b"MZ-installer-bytes"
    with pytest.raises(updater.UpdateError, match=word):
        updater.download(make_release(content, **extra),
                         http=client(lambda request: httpx.Response(200, content=content)), folder=tmp_path)
    assert list(tmp_path.iterdir()) == []  # 不合格的文件不留在电脑上


def test_download_refuses_foreign_url_and_handles_errors(tmp_path):
    with pytest.raises(updater.UpdateError, match="不是本项目的发布页"):
        updater.download(make_release(url="https://evil.example/x.exe"), folder=tmp_path)
    with pytest.raises(updater.UpdateError, match="404"):
        updater.download(make_release(), http=client(lambda request: httpx.Response(404)), folder=tmp_path)

    def broken(request):
        raise httpx.ReadError("cut")

    with pytest.raises(updater.UpdateError, match="下载中断"):
        updater.download(make_release(), http=client(broken), folder=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_without_published_checksum_still_checks_size(tmp_path):
    content = b"MZ-installer-bytes"
    path = updater.download(make_release(content, sha256=""),
                            http=client(lambda request: httpx.Response(200, content=content)), folder=tmp_path)
    assert path.exists()


def test_launch_installer_arguments(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(updater.sys, "platform", "win32")
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    updater.launch_installer(tmp_path / "Setup.exe")
    args, _ = calls[0]
    assert args[0].endswith("Setup.exe")
    assert args[1:] == ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"]

    monkeypatch.setattr(updater.sys, "platform", "linux")
    with pytest.raises(updater.UpdateError, match="只支持 Windows"):
        updater.launch_installer(tmp_path / "Setup.exe")


# ---------------------------------------------------------------- 界面
def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline and not predicate():
        QApplication.instance().processEvents()
        time.sleep(0.01)
    return predicate()


def test_update_flow_in_window(window, monkeypatch, tmp_path):  # noqa: F811
    from live_translator import ui

    w = window
    monkeypatch.setattr(ui, "VERSION", "v0.6.7")
    assert w.update_btn.isHidden() and w.install_update_btn.isHidden()

    monkeypatch.setattr(updater, "fetch_latest", lambda http=None: make_release(version="v0.6.7"))
    w._check_update(manual=True)
    assert wait_for(lambda: "已经是最新版本" in w.update_status.text())
    assert w.update_btn.isHidden() and w.check_update_btn.isEnabled()

    release = make_release(size=52428800)
    monkeypatch.setattr(updater, "fetch_latest", lambda http=None: release)
    w._check_update(manual=True)
    assert wait_for(lambda: not w.install_update_btn.isHidden())
    assert "发现新版本 v0.7.3" in w.update_status.text() and "50 MB" in w.update_status.text()
    assert "v0.7.3" in w.update_btn.text() and not w.update_btn.isHidden()

    launched, closed = [], []

    def fake_download(rel, progress=None, http=None, folder=None):
        progress(26214400, 52428800)
        return tmp_path / "Setup.exe"

    monkeypatch.setattr(updater, "download", fake_download)
    monkeypatch.setattr(updater, "launch_installer", lambda path: launched.append(str(path)))
    monkeypatch.setattr(w, "close", lambda: closed.append(True))
    monkeypatch.setattr(QApplication.instance(), "quit", lambda: closed.append("quit"))
    w.install_update_btn.click()
    assert wait_for(lambda: bool(launched))
    assert launched == [str(tmp_path / "Setup.exe")] and closed == [True, "quit"]  # 启动安装后软件自己退出
    assert w.update_progress.value() == 100


def test_update_failure_is_shown_and_retryable(window, monkeypatch):  # noqa: F811
    from live_translator import ui

    w = window
    monkeypatch.setattr(ui, "VERSION", "v0.6.7")
    w._on_update_checked(make_release(), "", True)

    def failing(rel, progress=None, http=None, folder=None):
        raise updater.UpdateError("下载的安装包校验不通过（内容和发布的不一致），已删除，没有安装。")

    launched = []
    monkeypatch.setattr(updater, "download", failing)
    monkeypatch.setattr(updater, "launch_installer", lambda path: launched.append(path))
    w._start_update()
    assert wait_for(lambda: "校验不通过" in w.update_status.text())
    assert launched == [] and w.install_update_btn.isEnabled() and not w._updating
    assert "releases/latest" in w.update_status.text()  # 给出手动下载的地址


def test_update_asks_before_interrupting_a_live_session(window, monkeypatch):  # noqa: F811
    from live_translator import ui

    w = window
    monkeypatch.setattr(ui, "VERSION", "v0.6.7")
    w._on_update_checked(make_release(), "", False)
    w.engine.running = True
    started = []
    monkeypatch.setattr(updater, "download", lambda *a, **k: started.append(1))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    w._start_update()
    time.sleep(0.1)
    assert started == [] and not w._updating  # 选了"否"：不更新，翻译继续


def test_automatic_check_failure_stays_quiet_and_checkbox_is_saved(window, tmp_path):  # noqa: F811
    w = window
    before = w.update_status.text()
    w._on_update_checked(None, "检查更新失败：连不上 GitHub", False)
    assert w.update_status.text() == before  # 自动检查失败不打扰
    w._on_update_checked(None, "检查更新失败：连不上 GitHub", True)
    assert "连不上 GitHub" in w.update_status.text()
    w.auto_update_box.setChecked(False)
    w._autosave()
    assert saved(tmp_path)["auto_check_update"] is False
