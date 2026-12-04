"""设置的读取与保存。所有设置只存在本机，不会上传到任何地方。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import APP_NAME

DEFAULTS: dict = {
    # 账号
    "api_key": "",
    "workspace_id": "",
    "region": "singapore",  # singapore / beijing
    "model": "qwen3.8-livetranslate-flash-realtime",
    "endpoint_override": "",  # 一般留空
    # 翻译
    "target_language": "en",
    "glossary": [],  # [[中文, English], ...]
    # 音色
    "voice_mode": "clone_once",  # clone_once / preset / voice_id
    "voice_preset": "Tina",
    "voice_id": "",
    # 设备（按名字保存）
    "input_device": "",
    "output_device": "",
    "monitor_device": "",
    "output_gain": 1.0,
    "voice_provider": "aliyun",  # 语音翻译用哪家：aliyun / azure / openai
    "azure_key": "",
    "azure_endpoint": "",  # 资源的终结点（或资源名）
    "azure_voice": "personal-voice",  # personal-voice = 用你自己的声音；也可以填预置音色名
    "azure_llm": False,  # 用带大模型的翻译（终结点加 setfeature=llm）
    "openai_key": "",
    "openai_url": "",  # 留空 = 官方地址
    "openai_model": "",  # 留空 = gpt-realtime-translate
    "phrases": [],  # 快捷话：[{"id": 文件名, "zh": 中文, "en": 英文}]，声音存在数据文件夹的 phrases 里
    "alert_sound": True,  # 直播中断线时响提示音
    "mic_boost": 1.0,  # 麦克风声音放大倍数（发给翻译前先放大）
    "mic_sensitivity": "standard",  # 服务器判断"有人在说话"的灵敏度：high / standard / low
    # 弹幕翻译
    "tiktok_username": "",
    "text_model": "qwen3.5-flash",
    "euler_api_key": "",  # 可选：EulerStream 的 Key，用来提高弹幕连接的额度
    "text_endpoint_override": "",  # 一般留空
    # 弹幕翻译用哪家服务：aliyun / custom / tencent / baidu / google_free
    "comment_provider": "aliyun",
    "comment_fallback": "",  # 备用服务，空 = 不用
    "name_mode": "smart",  # 名字怎么处理：smart 像真人名的才翻 / all 都尝试翻 / off 不翻，保留原名
    "llm_preset": "siliconflow",
    "llm_base_url": "https://api.siliconflow.cn/v1",
    "llm_api_key": "",
    "llm_model": "Qwen/Qwen2.5-7B-Instruct",
    "tencent_secret_id": "",
    "tencent_secret_key": "",
    "tencent_region": "ap-guangzhou",
    "baidu_app_id": "",
    "baidu_secret": "",
    # 快捷键、创建音色、费用估算
    "passthrough_hotkey": "F9",
    "voice_target_model": "",  # 创建音色时的"适用模型"，留空 = 用语音翻译模型
    "voice_endpoint_override": "",  # 一般留空
    "auto_check_update": True,
    # 窗口的大小、位置和各区域的分隔位置，下次打开时恢复
    "window_geometry": "",
    "window_maximized": False,
    "split_main": [],
    "split_subtitles": [],
    "price_in": 0.0,  # 元 / 百万 token，0 = 按地域自动
    "price_out": 0.0,
}


def default_config_dir() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / ".config"
    return root / APP_NAME


def _pointer_path() -> Path:
    """一个只有一行字的小文件，记着用户把数据文件夹改到了哪里。它本身只能留在默认位置，否则启动时找不到。"""
    return default_config_dir() / "location.txt"


def custom_data_dir() -> Path | None:
    """用户自己指定的数据文件夹；没指定过返回 None。"""
    try:
        text = _pointer_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(text) if text else None


def data_dir_description() -> str:
    custom = custom_data_dir()
    if custom is not None:
        return str(custom)
    return f"默认位置（设置在 {default_config_dir()}，日志在 {Path.home() / 'Documents' / APP_NAME}）"


def config_dir() -> Path:
    return custom_data_dir() or default_config_dir()


def config_path() -> Path:
    return config_dir() / "config.json"


def log_dir() -> Path:
    custom = custom_data_dir()
    return custom / "logs" if custom is not None else Path.home() / "Documents" / APP_NAME / "logs"


def voice_sample_path() -> Path:
    """创建音色时录的那段声音。存下来是为了重启后还能试听；音色本身在阿里云，靠音色 ID 使用。"""
    return config_dir() / "voice_sample.wav"


def phrases_dir() -> Path:
    """快捷话的声音文件。"""
    return config_dir() / "phrases"


def clean_phrases(items) -> list[dict]:
    result, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid or pid in seen or not pid.replace("-", "").replace("_", "").isalnum():
            continue
        seen.add(pid)
        result.append({"id": pid, "zh": str(item.get("zh") or "").strip(), "en": str(item.get("en") or "").strip()})
    return result


def cache_dir() -> Path:
    """下载的更新包、界面用的小图标等临时文件放这里。指定了数据文件夹就跟着走，不再占 C 盘。"""
    custom = custom_data_dir()
    if custom is not None:
        return custom / "cache"
    import tempfile

    return Path(tempfile.gettempdir()) / APP_NAME


class DataDirError(Exception):
    """给用户看的中文报错。"""


def move_data_dir(target: Path | None) -> None:
    """把设置和日志搬到新的文件夹（target=None 表示搬回默认位置），之后都存在新位置。

    先确认新位置能写，再搬文件，最后才改"位置记录"。中途失败的话位置不变，原来的文件还在。
    """
    old_config, old_logs = config_path(), log_dir()
    if target is not None:
        target = Path(target)
        new_config, new_logs = target / "config.json", target / "logs"
    else:
        new_config = default_config_dir() / "config.json"
        new_logs = Path.home() / "Documents" / APP_NAME / "logs"
    if new_config == old_config:
        return
    try:
        new_logs.mkdir(parents=True, exist_ok=True)
        probe = new_config.parent / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise DataDirError(f"这个文件夹不能写入，请换一个：{exc}") from exc

    import shutil

    old_sample, new_sample = old_config.parent / "voice_sample.wav", new_config.parent / "voice_sample.wav"
    old_phrases, new_phrases = old_config.parent / "phrases", new_config.parent / "phrases"
    try:
        if old_sample.exists():
            shutil.copy2(old_sample, new_sample)
        if old_phrases.is_dir():
            new_phrases.mkdir(parents=True, exist_ok=True)
            for item in old_phrases.iterdir():
                if item.is_file():
                    shutil.copy2(item, new_phrases / item.name)
        if old_config.exists():
            shutil.copy2(old_config, new_config)
        if old_logs.is_dir():
            for item in old_logs.iterdir():
                if item.is_file() and not (new_logs / item.name).exists():
                    shutil.copy2(item, new_logs / item.name)
    except OSError as exc:
        raise DataDirError(f"搬文件时出错，位置没有改动：{exc}") from exc

    pointer = _pointer_path()
    try:
        if target is None:
            pointer.unlink(missing_ok=True)
        else:
            pointer.parent.mkdir(parents=True, exist_ok=True)
            pointer.write_text(str(target), encoding="utf-8")
    except OSError as exc:
        raise DataDirError(f"记录新位置时出错，位置没有改动：{exc}") from exc

    # 新位置已经生效：把旧位置的文件清掉（设置文件里有密钥，不留两份）。清不掉也不影响使用。
    try:
        old_config.unlink(missing_ok=True)
        old_sample.unlink(missing_ok=True)
        if old_phrases.is_dir():
            shutil.rmtree(old_phrases, ignore_errors=True)
        if old_logs.is_dir():
            for item in old_logs.iterdir():
                if item.is_file() and (new_logs / item.name).exists():
                    item.unlink()
            if not any(old_logs.iterdir()):
                old_logs.rmdir()
    except OSError:
        pass


def load(path: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    p = path or config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key in DEFAULTS:
                if key not in data:
                    continue
                value, default = data[key], DEFAULTS[key]
                if isinstance(default, float) and isinstance(value, (int, float)) and not isinstance(value, bool):
                    cfg[key] = float(value)
                elif isinstance(value, type(default)):
                    cfg[key] = value
    except FileNotFoundError:
        pass
    except Exception:
        # 文件损坏时用默认设置，不让软件打不开
        pass
    cfg["glossary"] = clean_glossary(cfg["glossary"])
    cfg["phrases"] = clean_phrases(cfg["phrases"])
    return cfg


def save(cfg: dict, path: Path | None = None) -> None:
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {key: cfg.get(key, DEFAULTS[key]) for key in DEFAULTS}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def clean_glossary(rows) -> list[list[str]]:
    """去掉空行和重复项，保证每行都是 [原文, 译文]。"""
    out: list[list[str]] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        src, dst = str(row[0]).strip(), str(row[1]).strip()
        if not src or not dst or src in seen:
            continue
        seen.add(src)
        out.append([src, dst])
    return out
