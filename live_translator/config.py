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


def config_dir() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / ".config"
    return root / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.json"


def log_dir() -> Path:
    return Path.home() / "Documents" / APP_NAME / "logs"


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
