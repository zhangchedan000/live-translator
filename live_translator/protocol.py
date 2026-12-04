"""千问实时翻译（LiveTranslate）接口的消息格式。

只做"拼消息 / 解消息"，不碰网络和声卡，方便单独测试。
接口文档：https://help.aliyun.com/zh/model-studio/qwen3-5-livetranslate-flash-realtime
"""

from __future__ import annotations

import base64
import json

REGION_HOSTS = {
    "singapore": "ap-southeast-1",
    "beijing": "cn-beijing",
}

INPUT_RATE = 16000  # 发给模型：16kHz 单声道 16 位 PCM
OUTPUT_RATE = 24000  # 模型返回：24kHz 单声道 16 位 PCM
CHUNK_BYTES = INPUT_RATE * 2 // 10  # 每 100 毫秒发一包


# 费用估算用：官方计费规则是输入音频每秒 7 个 token，输出音频每秒 12.5 个 token。
# 单价是 qwen3.5 实时翻译模型的公开价格（元 / 百万 token），其他模型请在「设置」里改成实际单价。
TOKENS_PER_SECOND_IN = 7.0
TOKENS_PER_SECOND_OUT = 12.5
DEFAULT_PRICES = {"beijing": (40.0, 160.0), "singapore": (56.2, 224.8)}


def prices(cfg: dict) -> tuple[float, float]:
    auto_in, auto_out = DEFAULT_PRICES.get(cfg.get("region", ""), DEFAULT_PRICES["singapore"])
    price_in = float(cfg.get("price_in") or 0.0)
    price_out = float(cfg.get("price_out") or 0.0)
    return (price_in if price_in > 0 else auto_in, price_out if price_out > 0 else auto_out)


def estimate_cost(cfg: dict, sent_seconds: float, received_seconds: float) -> float:
    """按"发出去的语音时长 + 收到的译音时长"估算费用（元）。

    服务器不对静音计费，而这里把发出去的声音全算上了，所以实际费用通常更低。
    """
    price_in, price_out = prices(cfg)
    tokens_in = max(0.0, sent_seconds) * TOKENS_PER_SECOND_IN
    tokens_out = max(0.0, received_seconds) * TOKENS_PER_SECOND_OUT
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000.0


class ConfigError(ValueError):
    """设置没填全。消息是给用户看的中文。"""


def is_legacy_model(model: str) -> bool:
    """qwen3 / qwen3.5 用的是旧版字段名，qwen3.8 起换了一套。"""
    name = model.lower()
    return name.startswith("qwen3-") or name.startswith("qwen3.5-")


def build_url(cfg: dict) -> str:
    override = (cfg.get("endpoint_override") or "").strip()
    model = (cfg.get("model") or "").strip()
    if not model:
        raise ConfigError("没有选择模型，请到「设置」里选择。")
    if override:
        sep = "&" if "?" in override else "?"
        return override if "model=" in override else f"{override}{sep}model={model}"
    workspace = (cfg.get("workspace_id") or "").strip()
    if not workspace:
        raise ConfigError("还没有填写 Workspace ID（业务空间 ID），请到「设置」里填写。")
    host = REGION_HOSTS.get(cfg.get("region", ""))
    if not host:
        raise ConfigError("地域设置不正确，请到「设置」里重新选择。")
    return f"wss://{workspace}.{host}.maas.aliyuncs.com/api-ws/v1/realtime?model={model}"


def build_headers(cfg: dict) -> dict:
    key = (cfg.get("api_key") or "").strip()
    if not key:
        raise ConfigError("还没有填写 API Key，请到「设置」里填写。")
    return {"Authorization": f"Bearer {key}"}


# 实时翻译模型（qwen3.8 / qwen3.5）自带的预设音色：(voice 参数值, 中文名, 简单描述)。
# 来自阿里云百炼文档「音色列表 → LiveTranslate 音色」，2026-12 查阅。阿里云以后增减音色时，仍可手动填写名称。
PRESET_VOICES = [
    ("Tina", "甜甜", "甜美温暖的女声（默认）"),
    ("Serena", "苏瑶", "温柔女声"),
    ("Ethan", "晨煦", "阳光有活力，略带北方口音"),
    ("Raymond", "林川野", "清亮的年轻男声"),
    ("Evan", "江晨", "男大学生"),
    ("Andre", "安德雷", "磁性沉稳的男声"),
    ("Harvey", "厚", "低沉温和的成熟声线"),
    ("Theo Calm", "予安", "平静治愈"),
    ("Aiden", "艾登", "美式英语年轻男声"),
    ("Jennifer", "詹妮弗", "电影质感的美式英语女声"),
    ("Mione", "敏儿", "知性的英式英语女声"),
    ("Katerina", "卡捷琳娜", "成熟有气场的女声"),
    ("Maia", "四月", "知性温柔"),
    ("Mia", "舒然", "温柔的生活博主"),
    ("Liora Mira", "清欢", "温柔、有烟火气"),
    ("Sunnybobi", "知芝", "大大咧咧的邻家姑娘"),
    ("Momo", "茉兔", "活泼搞怪"),
    ("Cindy", "林欣宜", "台湾口音女声"),
    ("Qiao", "小乔妹", "台湾口音甜妹"),
    ("Angel", "安琪", "略带台湾口音，很甜"),
    ("Wil", "伟伦", "港台腔年轻男声"),
    ("Joyner", "阿逗", "夸张搞笑"),
    ("Ryan", "甜茶", "戏剧感强、有张力"),
    ("Gold", "金爷", "说唱风格"),
    ("Li Cassian", "李公公", "古风宫廷腔"),
    ("Radio Gol", "拉迪奥·戈尔", "足球解说风格"),
    ("Roya", "萝雅", "运动型、自由随性的女声"),
    ("Marina", "玛丽娜", "多元文化城市长大的女生"),
    ("Chloe", "思怡", "马来西亚白领女声"),
    ("Bea", "雅娜", "菲律宾甜美女声"),
    ("Hana", "阿幸", "越南成熟女声"),
    ("Rizky", "阿力", "印尼年轻男声"),
    ("Sohee", "素熙", "温柔开朗的韩国女声"),
    ("Ono Anna", "小野杏", "俏皮的青梅竹马"),
    ("Sonrisa", "索尼莎", "热情开朗的拉美女声"),
    ("Bodega", "博德加", "热情的西班牙大叔"),
    ("Emilien", "埃米尔安", "浪漫的法国男声"),
    ("Dolce", "多尔切", "慵懒的意大利大叔"),
    ("Lenn", "莱恩", "理性的德国青年"),
    ("Alek", "阿列克", "俄式冷峻又温暖"),
    ("Arda", "阿尔达", "干净清爽、暖色调"),
    ("Jakub", "雅克", "有磁性的波兰文艺青年"),
    ("Griet", "海娜", "成熟文艺的荷兰女声"),
    ("Eliška", "艾莉卡", "中欧风格、温暖"),
    ("Siiri", "西芮", "内敛温柔、语速舒缓"),
    ("Ingrid", "林恩", "挪威乡村姑娘"),
    ("Sigga", "海娜", "冰岛知性女青年"),
]


# 说话检测的门槛。服务器默认 0.5；"standard" 不发送，保持默认。
SENSITIVITY = {"high": 0.3, "standard": None, "low": 0.7}


def build_session_update(cfg: dict) -> dict:
    model = cfg.get("model", "")
    session: dict = {}
    if is_legacy_model(model):
        session["modalities"] = ["text", "audio"]
        session["input_audio_transcription"] = {
            "model": "qwen3-asr-flash-realtime",
            "language": "zh",
        }
    else:
        session["output_modalities"] = ["text", "audio"]

    translation: dict = {"language": cfg.get("target_language") or "en"}
    phrases = {src: dst for src, dst in cfg.get("glossary") or [] if src and dst}
    if phrases:
        translation["corpus"] = {"phrases": phrases}
    session["translation"] = translation

    mode = cfg.get("voice_mode", "preset")
    voice_id = (cfg.get("voice_id") or "").strip()
    if mode == "clone_once":
        session["enable_voice_clone"] = True
        session["voice_clone_options"] = {"frequency": "once"}
        session["voice"] = "default"
    elif mode == "voice_id" and voice_id:
        session["enable_voice_clone"] = True
        session["voice_clone_options"] = {"frequency": "never"}
        session["voice"] = voice_id
    else:
        session["voice"] = (cfg.get("voice_preset") or "Tina").strip() or "Tina"

    if not is_legacy_model(model):
        # 实测（2026-12）：qwen3.8 只认 session.audio.output.voice。只写在 session.voice 时服务器会把它原样
        # 回显，但实际播出的仍是默认音色 Tina，预设音色和克隆音色都是如此。所以两个位置都写上。
        session["audio"] = {"output": {"voice": session["voice"]}}
        threshold = SENSITIVITY.get(cfg.get("mic_sensitivity") or "standard")
        if threshold is not None:
            # 只改门槛，其余（类型、停顿时长）沿用服务器默认。数值越小越容易被当成"在说话"。
            session["audio"]["input"] = {"turn_detection": {"type": "speaker_detection", "threshold": threshold}}

    return {"type": "session.update", "session": session}


def audio_append(pcm16: bytes) -> str:
    return json.dumps(
        {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm16).decode("ascii")}
    )


def session_finish() -> str:
    return json.dumps({"type": "session.finish"})


def parse_event(evt: dict) -> list[tuple]:
    """把服务器消息翻成统一的内部事件。

    返回若干个元组：
      ("ready",)
      ("audio", pcm16_bytes)
      ("src_delta" | "tgt_delta", item_id, 增量文字)
      ("src_partial" | "tgt_partial", item_id, 当前完整的临时文字)
      ("src_final" | "tgt_final", item_id, 最终文字)
      ("usage", dict)
      ("error", code, message)
      ("finished",)
    """
    etype = evt.get("type") or ""
    item = evt.get("item_id") or evt.get("response_id") or ""

    if etype == "error" or (not etype and "code" in evt):
        err = evt.get("error") if isinstance(evt.get("error"), dict) else evt
        return [("error", str(err.get("code") or ""), str(err.get("message") or json.dumps(evt, ensure_ascii=False)))]

    if etype == "session.created":
        return [("session", "created", evt.get("session") if isinstance(evt.get("session"), dict) else {})]
    if etype == "session.updated":
        # 服务器把它实际采用的设置发回来了：先交出去留作核对，再报告"准备好了"
        return [("session", "updated", evt.get("session") if isinstance(evt.get("session"), dict) else {}), ("ready",)]
    if etype == "session.finished":
        return [("finished",)]

    if etype == "response.audio.delta":
        data = evt.get("delta") or ""
        try:
            return [("audio", base64.b64decode(data))] if data else []
        except Exception:
            return []

    # 译文
    if etype in ("response.audio_transcript.delta", "response.text.delta"):
        return [("tgt_delta", item, evt.get("delta") or "")]
    if etype in ("response.audio_transcript.text", "response.text.text"):
        return [("tgt_partial", item, (evt.get("text") or "") + (evt.get("stash") or ""))]
    if etype in ("response.audio_transcript.done", "response.text.done"):
        text = evt.get("transcript") or evt.get("text") or ""
        return [("tgt_final", item, text)]

    # 原文
    if etype == "conversation.item.input_audio_transcription.delta":
        return [("src_delta", item, evt.get("delta") or "")]
    if etype == "conversation.item.input_audio_transcription.text":
        return [("src_partial", item, (evt.get("text") or "") + (evt.get("stash") or ""))]
    if etype == "conversation.item.input_audio_transcription.completed":
        return [("src_final", item, evt.get("transcript") or evt.get("text") or "")]
    if etype == "conversation.item.input_audio_transcription.failed":
        return [("src_final", item, "")]

    if etype == "response.done":
        usage = (evt.get("response") or {}).get("usage")
        return [("usage", usage)] if isinstance(usage, dict) else []

    return []


def confirmed_voice(session: dict) -> str:
    """从服务器回复的会话设置里找出它实际采用的音色。不同版本放的位置不一样。"""
    output = (session.get("audio") or {}).get("output") if isinstance(session.get("audio"), dict) else None
    for candidate in ((output or {}).get("voice") if isinstance(output, dict) else None, session.get("voice")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def explain_error(code: str, message: str) -> str:
    """把常见报错翻成用户能看懂的话。"""
    text = f"{code} {message}".lower()
    if "exceeded 60s" in text or "no semantic result" in text:
        return "超过 60 秒没有识别到有效内容，正在重新连接。"
    if "rate limit" in text or "throttl" in text:
        return "连接太频繁，被限流了，稍后自动重试。"
    if "arrear" in text or "balance" in text or "quota" in text:
        return "账户余额或额度不足，请到阿里云百炼控制台检查。"
    if "voice" in text:
        return f"音色设置有问题：{message}"
    if "invalid" in text and ("key" in text or "auth" in text or "token" in text):
        return "API Key 无效，或者和所选地域不匹配。"
    return f"服务器报错：{code} {message}".strip()
