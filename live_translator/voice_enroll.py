"""在软件里创建自己的固定音色：录一段声音 → 上传到阿里云百炼 → 得到音色 ID。

接口文档：https://help.aliyun.com/zh/model-studio/qwen-omni-voice-cloning
注意：文档里列出的"适用模型"只有 omni 系列，没有明确写实时翻译模型。这里默认把
适用模型设成当前的语音翻译模型，如果服务器不接受，会把服务器的原话显示出来，
并且可以在「设置」里的「音色适用模型」改成别的。
"""

from __future__ import annotations

import base64
import io
import re
import time
import wave

import httpx
import numpy as np

from . import protocol

MIN_SECONDS = 5.0  # 文档建议 10–20 秒，至少要有 3 秒连续清晰的人声
MAX_SECONDS = 20.0
MIN_RATE = 24000  # 文档要求采样率不低于 24kHz
QUIET_RMS = 0.01
READ_ALOUD = (
    "大家好，欢迎来到我的直播间。今天给大家带来几款非常实用的好东西，"
    "质量很好，价格也很实惠。喜欢的朋友可以点个关注，有什么问题都可以在评论区问我。"
)


class EnrollError(Exception):
    """给用户看的中文报错。"""


def enroll_url(cfg: dict) -> str:
    override = (cfg.get("voice_endpoint_override") or "").strip()
    if override:
        return override
    workspace = (cfg.get("workspace_id") or "").strip()
    host = protocol.REGION_HOSTS.get(cfg.get("region", ""))
    if not workspace or not host:
        raise EnrollError("还没有填写 Workspace ID，请先到「设置」里填写。")
    return f"https://{workspace}.{host}.maas.aliyuncs.com/api/v1/services/audio/tts/customization"


def target_model(cfg: dict) -> str:
    return (cfg.get("voice_target_model") or "").strip() or (cfg.get("model") or "").strip()


def check_recording(mono: np.ndarray, rate: int) -> str:
    """录音不合格时返回原因（中文），合格返回空字符串。"""
    seconds = mono.size / float(rate) if rate else 0.0
    if seconds < MIN_SECONDS:
        return f"录音太短（{seconds:.1f} 秒），至少要 {MIN_SECONDS:.0f} 秒，建议 10 到 20 秒。"
    if rate < MIN_RATE:
        return f"这个麦克风的采样率是 {rate}Hz，创建音色要求不低于 {MIN_RATE}Hz，请换一个麦克风。"
    if float(np.sqrt(np.mean(mono * mono))) < QUIET_RMS:
        return "录到的声音太小，几乎听不见。请检查麦克风是否选对，离嘴近一点再录。"
    if float(np.mean(np.abs(mono) > 0.98)) > 0.01:
        return "录音爆音了（声音太大失真）。请离麦克风远一点，或者调低麦克风音量再录。"
    return ""


def build_wav(mono: np.ndarray, rate: int) -> bytes:
    """单声道 16 位 WAV。"""
    pcm = (np.clip(mono, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(rate))
        out.writeframes(pcm)
    return buffer.getvalue()


def read_wav(data: bytes) -> tuple[np.ndarray, int]:
    """把 build_wav 存下的录音读回来。文件有问题时抛 ValueError。"""
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            if source.getnchannels() != 1 or source.getsampwidth() != 2:
                raise ValueError("不是单声道 16 位的录音")
            rate = source.getframerate()
            frames = source.readframes(source.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError(str(exc)) from exc
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32767.0, rate


def default_name() -> str:
    """音色名只能用字母、数字、下划线，最多 16 个字符。"""
    return "live_" + time.strftime("%m%d_%H%M")


def clean_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "", name or "")[:16] or default_name()


def build_request(cfg: dict, wav: bytes, name: str) -> dict:
    model = target_model(cfg)
    body: dict = {
        "model": "qwen-voice-enrollment",
        "input": {
            "action": "create",
            "target_model": model,
            "preferred_name": clean_name(name),
            "audio": {"data": "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")},
            "language": "zh",
        },
    }
    if not protocol.is_legacy_model(model):
        # 用中文录音生成说英文的音色，属于跨语言克隆
        body["parameters"] = {"voice_clone_mode": "crosslingual"}
    return body


def create_voice(cfg: dict, wav: bytes, name: str = "", http: httpx.Client | None = None) -> str:
    """上传录音创建音色，返回音色 ID。失败抛 EnrollError。"""
    key = (cfg.get("api_key") or "").strip()
    if not key:
        raise EnrollError("还没有填写 API Key，请先到「设置」里填写。")
    if not target_model(cfg):
        raise EnrollError("没有选择语音翻译模型，请先到「设置」里选择。")
    url = enroll_url(cfg)
    body = build_request(cfg, wav, name)
    client = http or httpx.Client(timeout=60.0)
    try:
        response = client.post(url, headers={"Authorization": f"Bearer {key}"}, json=body)
    except httpx.HTTPError as exc:
        raise EnrollError(f"上传失败，网络不通（{type(exc).__name__}）。") from exc
    finally:
        if http is None:
            client.close()

    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code in (401, 403):
        raise EnrollError("创建音色被拒绝：API Key 无效，或者和所选地域不匹配。")
    if response.status_code != 200:
        code = str(data.get("code") or "")
        message = str(data.get("message") or response.text[:200])
        hint = ""
        lowered = f"{code} {message}".lower()
        if "target_model" in lowered or "model" in lowered:
            hint = "\n可能是「音色适用模型」不被接受，请到「设置」里修改后再试。"
        elif "audio" in lowered:
            hint = "\n可能是录音不合格：请在安静环境里重新录 10 到 20 秒清晰的说话声。"
        raise EnrollError(f"创建音色失败（{response.status_code}）：{code} {message}".strip() + hint)
    voice = str((data.get("output") or {}).get("voice") or "").strip()
    if not voice:
        raise EnrollError("服务器返回成功，但没有给出音色 ID。")
    return voice
