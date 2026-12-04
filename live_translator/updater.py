"""软件内更新：到 GitHub 的发布页查最新版本，下载安装包，校验后覆盖安装。

只从本项目自己的发布页下载，并且核对文件大小和 SHA-256 校验值，对不上就不安装。
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

REPO = "zhangchedan000/live-translator"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
INSTALLER_NAME = "LiveTranslator-Setup.exe"


class UpdateError(Exception):
    """给用户看的中文报错。"""


@dataclass
class Release:
    version: str  # 例如 v0.7.3
    notes: str
    url: str
    size: int
    sha256: str  # 可能为空（发布页没给校验值时）


def parse_version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", (text or "").strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。当前是开发版（没有版本号）时不提示更新。"""
    new, old = parse_version(latest), parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def fetch_latest(http: httpx.Client | None = None) -> Release:
    client = http or httpx.Client(timeout=15.0, follow_redirects=True)
    try:
        response = client.get(API_URL, headers={"Accept": "application/vnd.github+json"})
    except httpx.HTTPError as exc:
        raise UpdateError(f"检查更新失败：连不上 GitHub（{type(exc).__name__}）。") from exc
    finally:
        if http is None:
            client.close()
    if response.status_code in (403, 429):
        raise UpdateError("检查更新太频繁，被 GitHub 暂时限制了，过一会儿再试。")
    if response.status_code == 404:
        raise UpdateError("没有找到发布的版本（仓库可能被设成了私有）。")
    if response.status_code != 200:
        raise UpdateError(f"检查更新失败：GitHub 返回 {response.status_code}。")
    try:
        data = response.json()
        version = str(data["tag_name"])
        assets = data.get("assets") or []
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("检查更新失败：GitHub 返回的内容看不懂。") from exc
    if parse_version(version) is None:
        raise UpdateError(f"检查更新失败：版本号 {version} 看不懂。")
    for asset in assets:
        if asset.get("name") == INSTALLER_NAME:
            url = str(asset.get("browser_download_url") or "")
            if not url.startswith(DOWNLOAD_PREFIX):
                raise UpdateError("安装包的下载地址不是本项目的发布页，为安全起见不下载。")
            digest = str(asset.get("digest") or "")
            sha256 = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else ""
            return Release(version, str(data.get("body") or ""), url, int(asset.get("size") or 0), sha256)
    raise UpdateError(f"{version} 这个版本没有提供安装包，请到发布页手动下载。")


def download(release: Release, progress: Callable[[int, int], None] | None = None,
             http: httpx.Client | None = None, folder: Path | None = None) -> Path:
    """下载安装包并校验，返回文件路径。校验不通过会删掉文件并报错。"""
    if not release.url.startswith(DOWNLOAD_PREFIX):
        raise UpdateError("安装包的下载地址不是本项目的发布页，为安全起见不下载。")
    folder = folder or Path(tempfile.gettempdir()) / "LiveTranslator-update"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"LiveTranslator-Setup-{release.version}.exe"
    partial = target.with_suffix(".part")
    client = http or httpx.Client(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=True)
    digest = hashlib.sha256()
    received = 0
    try:
        with client.stream("GET", release.url) as response:
            if response.status_code != 200:
                raise UpdateError(f"下载失败：服务器返回 {response.status_code}。")
            total = release.size or int(response.headers.get("Content-Length") or 0)
            with open(partial, "wb") as out:
                for chunk in response.iter_bytes(1 << 16):
                    out.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    if progress:
                        progress(received, total)
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        raise UpdateError(f"下载中断（{type(exc).__name__}），请再试一次。") from exc
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise UpdateError(f"安装包保存失败：{exc}") from exc
    finally:
        if http is None:
            client.close()

    if release.size and received != release.size:
        partial.unlink(missing_ok=True)
        raise UpdateError("下载的安装包大小不对（可能没下完），请再试一次。")
    if release.sha256 and digest.hexdigest() != release.sha256:
        partial.unlink(missing_ok=True)
        raise UpdateError("下载的安装包校验不通过（内容和发布的不一致），已删除，没有安装。")
    os.replace(partial, target)
    return target


def launch_installer(path: Path) -> None:
    """启动安装包做覆盖安装：不弹提问、只显示进度，装完自动重新打开软件。调用后本软件应当马上退出。"""
    if sys.platform != "win32":
        raise UpdateError("软件内更新只支持 Windows。")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(
            [str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"],
            creationflags=flags, close_fds=True,
        )
    except OSError as exc:
        raise UpdateError(f"安装包启动失败：{exc}") from exc
