"""语音翻译可以换不同的服务来做。这里管"有哪些服务、各自怎么连"。

每个服务对外都是同一个样子（和 client.TranslatorClient 一样）：
    run()  feed(16 位 PCM)  stop()  reconfigure(cfg)  input_rate  sent_bytes
并且都把译音以 24kHz 16 位 PCM 交给 on_event("audio", ...)，所以声卡、字幕、快捷话那边不用区分服务。

说明：阿里云是在真实服务上验证过的；Azure 和 OpenAI 是按官方文档（2026-12 查阅）写的，
在用户填好 Key 实测之前，不保证每个细节都对得上。
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
from typing import Callable

import numpy as np

from . import audio, protocol
from .client import TranslatorClient

# (代号, 界面上的名字)
PROVIDERS = [
    ("aliyun", "阿里云百炼 · 千问实时同传"),
    ("azure", "微软 Azure · Live Interpreter"),
    ("openai", "OpenAI · 实时翻译"),
]
NAMES = dict(PROVIDERS)


def provider_of(cfg: dict) -> str:
    value = cfg.get("voice_provider") or "aliyun"
    return value if value in NAMES else "aliyun"


def problem(cfg: dict) -> str:
    """开始翻译前检查：这个服务还缺什么没填。没问题返回空字符串。"""
    provider = provider_of(cfg)
    if provider == "azure":
        if not (cfg.get("azure_key") or "").strip() or not (cfg.get("azure_endpoint") or "").strip():
            return "请先在「设置 → 语音翻译服务」里填写 Azure 的密钥和终结点。"
        return ""
    if provider == "openai":
        if not (cfg.get("openai_key") or "").strip():
            return "请先在「设置 → 语音翻译服务」里填写 OpenAI 的 API Key。"
        return ""
    if not cfg.get("api_key") or (not cfg.get("workspace_id") and not cfg.get("endpoint_override")):
        return "请先在「设置」里填写 API Key 和 Workspace ID。"
    return ""


def make_client(cfg: dict, on_event: Callable, on_status: Callable):
    provider = provider_of(cfg)
    if provider == "azure":
        return AzureClient(cfg, on_event, on_status)
    if provider == "openai":
        return TranslatorClient(cfg, on_event, on_status, proto=OpenAIProtocol())
    return TranslatorClient(cfg, on_event, on_status)


# ====================================================================== OpenAI 实时翻译
class OpenAIProtocol:
    """OpenAI gpt-realtime-translate 的 WebSocket 说法（官方文档 Realtime translation）。

    它只发"增量文字"，没有"这一句结束了"的消息，所以这里按句末标点自己断句。
    """

    INPUT_RATE = 24000
    OUTPUT_RATE = 24000
    CHUNK_BYTES = 4800  # 24kHz 16 位，每 100 毫秒一包
    DEFAULT_URL = "wss://api.openai.com/v1/realtime/translations"
    DEFAULT_MODEL = "gpt-realtime-translate"
    AUTH_HINT = "连接被拒绝：OpenAI 的 API Key 无效，或者这个账号没有开通实时翻译模型。请到「设置」里检查。"
    NOT_FOUND_HINT = "找不到服务地址：请检查 OpenAI 的接口地址和模型名称。"
    ENDINGS = "。！？.!?…"
    MAX_LINE = 160

    def __init__(self):
        self._text = {"src": "", "tgt": ""}
        self._count = {"src": 0, "tgt": 0}

    def build_url(self, cfg: dict) -> str:
        base = (cfg.get("openai_url") or "").strip() or self.DEFAULT_URL
        model = (cfg.get("openai_model") or "").strip() or self.DEFAULT_MODEL
        if "model=" in base:
            return base
        return f"{base}{'&' if '?' in base else '?'}model={model}"

    def build_headers(self, cfg: dict) -> dict:
        key = (cfg.get("openai_key") or "").strip()
        if not key:
            raise protocol.ConfigError("还没有填写 OpenAI 的 API Key，请到「设置」里填写。")
        return {"Authorization": f"Bearer {key}"}

    def build_session_update(self, cfg: dict) -> dict:
        language = cfg.get("target_language") or "en"
        return {"type": "session.update", "session": {"audio": {"output": {"language": language}}}}

    def audio_append(self, pcm16: bytes) -> str:
        return json.dumps(
            {"type": "session.input_audio_buffer.append", "audio": base64.b64encode(pcm16).decode("ascii")}
        )

    def session_finish(self) -> str:
        return json.dumps({"type": "session.close"})

    def explain_error(self, code: str, message: str) -> str:
        return f"OpenAI 返回错误：{message or code}"

    def _text_delta(self, side: str, delta: str) -> list[tuple]:
        if not delta:
            return []
        text = self._text[side] + delta
        item = f"{side}{self._count[side]}"
        stripped = text.rstrip()
        if (stripped and stripped[-1] in self.ENDINGS) or len(text) >= self.MAX_LINE:
            self._text[side] = ""
            self._count[side] += 1
            return [(f"{side}_final", item, stripped)]
        self._text[side] = text
        return [(f"{side}_partial", item, text)]

    def parse_event(self, evt: dict) -> list[tuple]:
        etype = evt.get("type") or ""
        if etype == "error":
            err = evt.get("error") if isinstance(evt.get("error"), dict) else evt
            return [("error", str(err.get("code") or ""), str(err.get("message") or json.dumps(evt, ensure_ascii=False)))]
        if etype == "session.updated":
            return [("ready",)]
        if etype == "session.closed":
            return [("finished",)]
        if etype == "session.output_audio.delta":
            try:
                data = base64.b64decode(evt.get("delta") or "")
            except Exception:
                return []
            return [("audio", data)] if data else []
        if etype == "session.output_transcript.delta":
            return self._text_delta("tgt", evt.get("delta") or "")
        if etype == "session.input_transcript.delta":
            return self._text_delta("src", evt.get("delta") or "")
        return []


# ====================================================================== Azure Live Interpreter
def azure_endpoint(value: str, llm: bool = False) -> str:
    """把用户填的东西（完整终结点、资源名、或旧式的区域终结点）变成 Live Interpreter 要的 v2 地址。"""
    value = (value or "").strip().rstrip("/")
    if not value:
        raise protocol.ConfigError("还没有填写 Azure 的终结点，请到「设置」里填写。")
    if value.startswith("wss://"):
        url = value
    else:
        host = value.split("://", 1)[-1].split("/", 1)[0]
        if "." not in host:
            host = f"{host}.cognitiveservices.azure.com"  # 只填了资源名
        if host.endswith(".api.cognitive.microsoft.com"):  # 旧式：<区域>.api.cognitive.microsoft.com
            url = f"wss://{host.split('.', 1)[0]}.stt.speech.microsoft.com/speech/universal/v2"
        else:
            url = f"wss://{host}/stt/speech/universal/v2"
    if llm and "setfeature=" not in url:
        url += ("&" if "?" in url else "?") + "setfeature=llm"
    return url


def split_wav(data: bytes) -> tuple[bytes, int | None]:
    """Azure 返回的译音可能带 WAV 文件头：去掉文件头，并读出采样率。没有文件头时采样率返回 None。"""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data, None
    rate, pos = None, 12
    while pos + 8 <= len(data):
        tag, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if tag == b"fmt " and pos + 16 <= len(data):
            rate = struct.unpack("<I", data[pos + 12:pos + 16])[0]
        if tag == b"data":
            return data[pos + 8:], rate
        pos += 8 + size + (size & 1)
    return b"", rate


class AzureClient:
    """Azure Speech 的 Live Interpreter：语音进、带个人音色的译音出。用微软官方 SDK 连接。"""

    FATAL_CODES = {
        "AuthenticationFailure": "Azure 拒绝了连接：密钥不对，或者密钥和终结点不是同一个资源。",
        "Forbidden": "Azure 拒绝了这个请求：这个资源没有权限使用该功能（个人音色需要先向微软申请开通）。",
        "BadRequest": "Azure 不接受当前设置（常见原因：这个区域不支持 Live Interpreter，或者音色名称不对）。",
    }

    def __init__(self, cfg: dict, on_event: Callable, on_status: Callable, sdk=None):
        self.cfg = dict(cfg)
        self.on_event = on_event
        self.on_status = on_status
        self.input_rate = 16000
        self.sent_bytes = 0
        self._sdk = sdk
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._stopping = False
        self._restart = False
        self._live = False
        self._stream = None
        self._problem: tuple[str, str] | None = None  # (错误代号, 说明)
        self._utterance = 0
        self._resampler: audio.Resampler | None = None
        self._out_rate = 16000

    # ---- 供其他线程调用 ----
    def feed(self, pcm16: bytes) -> None:
        stream = self._stream
        if not self._live or stream is None:
            return
        try:
            stream.write(pcm16)
            self.sent_bytes += len(pcm16)
        except Exception:
            pass

    def stop(self) -> None:
        self._stopping = True
        self._kick()

    def reconfigure(self, cfg: dict) -> None:
        self.cfg = dict(cfg)
        self._restart = True
        self._kick()

    def _kick(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:
            pass

    # ---- 内部 ----
    def _voice(self) -> str:
        return (self.cfg.get("azure_voice") or "").strip() or "personal-voice"

    def _open(self):
        """建立一次会话并开始识别。在工作线程里跑（SDK 的调用会阻塞）。"""
        sdk = self._sdk
        if sdk is None:
            try:
                import azure.cognitiveservices.speech as sdk  # noqa: PLC0415
            except Exception as exc:
                raise protocol.ConfigError(f"Azure 语音组件加载失败：{exc}") from exc
            self._sdk = sdk
        key = (self.cfg.get("azure_key") or "").strip()
        if not key:
            raise protocol.ConfigError("还没有填写 Azure 的密钥，请到「设置」里填写。")
        endpoint = azure_endpoint(self.cfg.get("azure_endpoint", ""), bool(self.cfg.get("azure_llm")))
        config = sdk.translation.SpeechTranslationConfig(subscription=key, endpoint=endpoint)
        config.add_target_language(self.cfg.get("target_language") or "en")
        config.voice_name = self._voice()
        stream = sdk.audio.PushAudioInputStream(
            stream_format=sdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1)
        )
        recognizer = sdk.translation.TranslationRecognizer(
            translation_config=config,
            auto_detect_source_language_config=sdk.languageconfig.AutoDetectSourceLanguageConfig(),
            audio_config=sdk.audio.AudioConfig(stream=stream),
        )
        recognizer.recognizing.connect(self._on_recognizing)
        recognizer.recognized.connect(self._on_recognized)
        recognizer.synthesizing.connect(self._on_synthesizing)
        recognizer.canceled.connect(self._on_canceled)
        recognizer.session_stopped.connect(lambda event: self._kick())
        recognizer.start_continuous_recognition_async().get()
        self._stream = stream
        return recognizer, stream

    def _close(self, session) -> None:
        recognizer, stream = session
        self._stream = None
        try:
            stream.close()
        except Exception:
            pass
        try:
            recognizer.stop_continuous_recognition_async().get()
        except Exception:
            pass

    @staticmethod
    def _first_translation(result) -> str:
        translations = getattr(result, "translations", None) or {}
        for text in translations.values():
            return text or ""
        return ""

    def _on_recognizing(self, event) -> None:
        item = f"az{self._utterance}"
        if event.result.text:
            self.on_event("src_partial", item, event.result.text)
        translated = self._first_translation(event.result)
        if translated:
            self.on_event("tgt_partial", item, translated)

    def _on_recognized(self, event) -> None:
        item = f"az{self._utterance}"
        self._utterance += 1
        self.on_event("src_final", item, event.result.text or "")
        self.on_event("tgt_final", item, self._first_translation(event.result))

    def _on_synthesizing(self, event) -> None:
        data = event.result.audio
        if not data:
            return
        pcm, rate = split_wav(bytes(data))
        if rate and rate != self._out_rate:
            self._out_rate, self._resampler = rate, None
        if len(pcm) < 2:
            return
        if self._out_rate != protocol.OUTPUT_RATE:
            if self._resampler is None:
                self._resampler = audio.Resampler(self._out_rate, protocol.OUTPUT_RATE)
            mono = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
            pcm = (np.clip(self._resampler.process(mono), -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        self.on_event("audio", pcm)

    def _on_canceled(self, event) -> None:
        sdk = self._sdk
        if event.reason == sdk.CancellationReason.Error:
            code = getattr(event.error_code, "name", str(event.error_code).split(".")[-1])
            self._problem = (code, str(event.error_details or ""))
        self._kick()

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        state, note, backoff = "connecting", "正在连接 Azure 翻译服务…", 1.0
        while not self._stopping:
            self._wake.clear()
            self._problem, self._restart = None, False
            self.on_event("sent", {"voice": self._voice(), "provider": "azure"})
            self.on_status(state, note)
            state, note = "reconnecting", "正在连接 Azure 翻译服务…"
            reason = "连接断开"
            try:
                session = await self._loop.run_in_executor(None, self._open)
            except protocol.ConfigError as exc:
                self.on_status("fatal", str(exc))
                return
            except Exception as exc:
                reason = f"连接失败（{type(exc).__name__}: {exc}）"
            else:
                try:
                    # 密钥不对之类的错误会在开始后很快通过"取消"事件报上来：先等一小会儿再说"翻译中"
                    await asyncio.wait_for(self._wake.wait(), timeout=1.5)
                except asyncio.TimeoutError:
                    self._live, backoff = True, 1.0
                    self.on_status("live", "翻译中")
                    await self._wake.wait()
                self._live = False
                await self._loop.run_in_executor(None, self._close, session)
                if self._problem is not None:
                    code, details = self._problem
                    if code in self.FATAL_CODES:
                        self.on_status("fatal", f"{self.FATAL_CODES[code]}\n详细信息：{details}")
                        return
                    reason = f"Azure 报错（{code}）：{details}"[:300]
                    self.on_event("error", reason)
            if self._stopping:
                break
            if self._restart:
                state, note, backoff = "connecting", "正在应用新设置…", 1.0
                continue
            delay, backoff = backoff, min(backoff * 2, 15.0)
            self.on_status("reconnecting", f"{reason}，{delay:.0f} 秒后自动重连…")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
        self.on_status("stopped", "已停止")
