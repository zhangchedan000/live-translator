"""弹幕翻译的测试：用假的弹幕来源和假的翻译接口。"""

import asyncio
import json

import httpx
import pytest

from live_translator import comments, config, protocol


def cfg(**extra):
    base = dict(config.DEFAULTS)
    base.update(api_key="sk-test", workspace_id="ws1", region="singapore", glossary=[["冰丝", "ice silk"]])
    base.update(extra)
    return base


def test_helpers():
    assert comments.needs_translation("Do you have it in blue?")
    assert not comments.needs_translation("😂😂😂")
    assert not comments.needs_translation("666")
    assert not comments.needs_translation("这个多少钱 ok")
    assert comments.looks_like_question("how much")
    assert comments.looks_like_question("price")
    assert comments.looks_like_question("Shipping to Canada")
    assert not comments.looks_like_question("love this")
    # 用户真实截图里的句子
    for text in ["What happened to Tudor", "are those marks from wrap?", "Year?", "Card or box?", "Full link ?",
                 "If I got watch from you do you know place to get more links?", "@Brendan Jensen is it real",
                 "can you show the back", "Could you ship to Canada", "does it come with box", "anyone know the size"]:
        assert comments.looks_like_question(text), text
    for text in ["Let's hope this one doesn't sell for above resale price🤦", "Could be wrong tho! I'm newer to this world",
                 "Cheapest I see is $3908", "@Brendan Jensen not worth that on secondary market", "It's gold capped",
                 "Gold capped!", "good deal!", "custom bidding looks like jumps.", "what a deal!", "Tf how",
                 "they seem to run away pretty quick", "could be", "I like the color of this one a lot"]:
        assert not comments.looks_like_question(text), text


def test_apply_glossary_before_machine_translation():
    glossary = [["帝舵", "Tudor"], ["冰丝", "ice silk"], ["冰", "ice"], ["", "x"]]
    assert comments.apply_glossary("What happened to Tudor", glossary) == "What happened to 帝舵"
    assert comments.apply_glossary("TUDOR or tudor?", glossary) == "帝舵 or 帝舵?"
    assert comments.apply_glossary("is it ice silk or just ice", glossary) == "is it 冰丝 or just 冰"  # 长的词优先
    assert comments.apply_glossary("Tudors and nice price", glossary) == "Tudors and nice price"  # 只换完整的词
    assert comments.apply_glossary("hello", []) == "hello"
    assert comments.chat_url(cfg()) == "https://ws1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    with pytest.raises(protocol.ConfigError):
        comments.chat_url(cfg(workspace_id=""))


def test_parse_items_is_tolerant():
    assert comments.parse_items('{"items":[{"id":1,"text_zh":"好"}]}') == {1: {"id": 1, "text_zh": "好"}}
    assert 2 in comments.parse_items('好的，结果如下：\n```json\n{"items":[{"id":"2","text_zh":"x"}]}\n```')
    assert comments.parse_items("抱歉我不能") == {}
    assert comments.parse_items('{"items":[{"text_zh":"没有id"}, "乱七八糟"]}') == {}


class FakeLLM:
    """模拟千问文字接口：按 id 返回"[译]原文"，名字返回"名·原名"。"""

    def __init__(self, status=200, reject_extras=False, garbage=False):
        self.status = status
        self.reject_extras = reject_extras
        self.garbage = garbage
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((request, body))
        if self.reject_extras and "enable_thinking" in body:
            return httpx.Response(400, json={"error": {"message": "unknown parameter"}})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "nope"}})
        if self.garbage:
            return httpx.Response(200, json={"choices": [{"message": {"content": "I cannot help with that"}}]})
        data = json.loads(body["messages"][1]["content"])
        items = []
        for c in data["comments"]:
            out = {"id": c["id"], "text_zh": "[译]" + c["text"], "q": "?" in c["text"]}
            if "name" in c:
                out["name_zh"] = "名·" + c["name"]
            items.append(out)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"items": items}, ensure_ascii=False)}}]})

    def translator(self, config_=None):
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return comments.CommentTranslator(config_ or cfg(), http=http)


def item(i, name, text):
    return {"id": i, "kind": "comment", "name": name, "name_zh": "", "text": text, "text_zh": "", "question": False, "translated": False}


def test_translator_request_and_cache():
    llm = FakeLLM()
    tr = llm.translator()

    async def go():
        batch = [item(1, "Mike_92", "Do you have it in blue?"), item(2, "Sarah", "love it")]
        await tr.translate(batch)
        second = [item(3, "Mike_92", "ok thanks")]
        await tr.translate(second)
        return batch, second

    batch, second = asyncio.run(go())
    assert batch[0]["text_zh"] == "[译]Do you have it in blue?" and batch[0]["question"] is True
    assert batch[0]["name_zh"] == "名·Mike_92" and batch[1]["question"] is False
    request, body = llm.requests[0]
    assert request.headers["Authorization"] == "Bearer sk-test"
    assert str(request.url) == comments.chat_url(cfg())
    assert body["model"] == "qwen3.5-flash" and body["response_format"] == {"type": "json_object"}
    sent = json.loads(body["messages"][1]["content"])
    assert sent["glossary"] == {"ice silk": "冰丝"}  # 反过来给：英文 → 中文
    assert [c.get("name") for c in sent["comments"]] == ["Mike_92", "Sarah"]
    # 第二次同一个人：名字用缓存，不再让模型翻
    again = json.loads(llm.requests[1][1]["messages"][1]["content"])
    assert "name" not in again["comments"][0]
    assert second[0]["name_zh"] == "名·Mike_92"
    assert tr.cached_text("DO YOU HAVE IT IN BLUE?") == ("[译]Do you have it in blue?", True)


def test_translator_drops_unsupported_extras_and_retries():
    llm = FakeLLM(reject_extras=True)
    tr = llm.translator()
    batch = [item(1, "A", "hello there")]
    asyncio.run(tr.translate(batch))
    assert batch[0]["text_zh"] == "[译]hello there"
    assert len(llm.requests) == 2 and "enable_thinking" not in llm.requests[1][1]
    asyncio.run(tr.translate([item(2, "B", "second one")]))
    assert len(llm.requests) == 3  # 记住了，之后不再带附加参数


@pytest.mark.parametrize("status,fatal,word", [(401, True, "API Key"), (404, True, "模型"), (500, False, "500")])
def test_translator_errors(status, fatal, word):
    tr = FakeLLM(status=status).translator()
    with pytest.raises(comments.TranslateError) as info:
        asyncio.run(tr.translate([item(1, "A", "hello there")]))
    assert info.value.fatal is fatal and word in str(info.value)


def test_translator_garbage_reply_is_not_fatal():
    tr = FakeLLM(garbage=True).translator()
    with pytest.raises(comments.TranslateError) as info:
        asyncio.run(tr.translate([item(1, "A", "hello there")]))
    assert info.value.fatal is False


class FakeSource:
    def __init__(self, script):
        self.script = script
        self._stop = None

    def stop(self):
        if self._stop is not None:
            self._stop.set()

    async def run(self, on_item, on_status):
        self._stop = asyncio.Event()
        on_status("live", "已连上")
        for step in self.script:
            if isinstance(step, float):
                await asyncio.sleep(step)
            else:
                on_item(*step)
        await self._stop.wait()
        on_status("stopped", "弹幕已停止")


def run_pipeline(script, llm=None, config_=None, expect=1, timeout=5.0):
    emitted, statuses = [], []
    llm = llm or FakeLLM()
    source = FakeSource(script)

    async def go():
        pipeline = comments.CommentPipeline(
            config_ or cfg(), source, emitted.append, lambda s, m: statuses.append((s, m)), translator=llm.translator(config_)
        )
        task = asyncio.create_task(pipeline.run())
        deadline = asyncio.get_running_loop().time() + timeout
        while len(emitted) < expect and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        pipeline.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(go())
    return emitted, statuses, llm


def test_pipeline_translates_batches_and_skips_what_it_can():
    script = [
        ("comment", "Mike_92", "Do you have it in blue?"),
        ("comment", "Sarah", "love this"),
        ("gift", "Mike_92", "Rose x5"),
        0.9,
        ("comment", "Mike_92", "😂😂"),          # 纯表情 + 名字已缓存：不调用模型
        ("comment", "Sarah", "LOVE THIS"),        # 重复内容：用缓存
        ("follow", "Sarah", ""),
    ]
    emitted, statuses, llm = run_pipeline(script, expect=6)
    assert len(llm.requests) == 1  # 前两条合成一批，后面的都没再花钱
    by_text = {e["text"]: e for e in emitted}
    q = by_text["Do you have it in blue?"]
    assert q["translated"] and q["question"] and q["name_zh"] == "名·Mike_92"
    assert by_text["😂😂"]["translated"] is False and by_text["😂😂"]["name_zh"] == "名·Mike_92"
    assert by_text["LOVE THIS"]["text_zh"] == "[译]love this" and by_text["LOVE THIS"]["translated"]
    kinds = [e["kind"] for e in emitted]
    assert kinds.count("gift") == 1 and kinds.count("follow") == 1
    # 礼物在名字翻译回来之前就到了，所以没有中文名；之后的关注有
    assert [e for e in emitted if e["kind"] == "follow"][0]["name_zh"] == "名·Sarah"
    assert statuses[0] == ("live", "已连上") and statuses[-1][0] == "stopped"


def test_pipeline_without_api_key_shows_originals():
    emitted, statuses, llm = run_pipeline(
        [("comment", "Mike", "how much is it")], config_=cfg(api_key=""), expect=1
    )
    assert llm.requests == []
    assert emitted[0]["translated"] is False and emitted[0]["question"] is True
    assert any(s == "warning" and "API Key" in m for s, m in statuses)


def test_pipeline_survives_translation_failures():
    llm = FakeLLM(status=500)
    emitted, statuses, _ = run_pipeline(
        [("comment", "A", "where do you ship"), 0.8, ("comment", "B", "nice one here")], llm=llm, expect=2
    )
    assert [e["translated"] for e in emitted] == [False, False]
    assert emitted[0]["question"] is True  # 翻译失败时用本地规则判断提问
    assert len(llm.requests) == 2  # 非致命错误：下一批还会再试
    assert sum(1 for s, _ in statuses if s == "warning") == 1  # 同样的提示只说一次


def test_pipeline_stops_trying_after_fatal_error():
    llm = FakeLLM(status=401)
    emitted, statuses, _ = run_pipeline(
        [("comment", "A", "hello friend"), 0.8, ("comment", "B", "second message")], llm=llm, expect=2
    )
    assert len(emitted) == 2 and len(llm.requests) == 1


def test_pipeline_under_flood_prioritises_questions():
    flood = [("comment", f"user{i}", f"hello number {i}") for i in range(120)]
    flood.insert(100, ("comment", "Asker", "how much is shipping?"))
    emitted, statuses, llm = run_pipeline(flood, expect=121, timeout=10)
    assert len(emitted) == 121  # 一条都不丢
    asker = [e for e in emitted if e["name"] == "Asker"][0]
    assert asker["translated"] and asker["question"]
    assert any(not e["translated"] for e in emitted)  # 部分闲聊直接显示原文
    assert len(llm.requests) < 121 / comments.BATCH_MAX + 6


def test_tiktok_source_rejects_empty_username_and_stops_early():
    statuses = []

    async def go():
        await comments.TikTokSource("  @ ").run(lambda *a: None, lambda s, m: statuses.append((s, m)))
        source = comments.TikTokSource("@someone")
        assert source.username == "someone"
        source.stop()  # 还没开始就点了停止
        await asyncio.wait_for(source.run(lambda *a: None, lambda s, m: statuses.append((s, m))), timeout=5)

    asyncio.run(go())
    assert statuses[0][0] == "fatal" and statuses[-1] == ("stopped", "弹幕已停止")


def test_pipeline_update_cfg_takes_effect_without_reconnecting():
    """弹幕连接着的时候才填上 API Key：不用断开，后面的评论就开始翻译。"""
    llm = FakeLLM()
    emitted, statuses = [], []
    source = FakeSource([])

    async def go():
        no_key = cfg(api_key="")
        pipeline = comments.CommentPipeline(no_key, source, emitted.append, lambda s, m: statuses.append((s, m)),
                                            translator=llm.translator(no_key))
        task = asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.1)
        pipeline._on_item("comment", "Mike", "how much is it")
        await asyncio.sleep(0.1)
        pipeline.update_cfg(cfg(glossary=[["加绒", "fleece"]], text_model="my-model"))
        pipeline._on_item("comment", "Anna", "is it fleece inside")
        for _ in range(100):
            if len(emitted) == 2:
                break
            await asyncio.sleep(0.02)
        pipeline.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(go())
    assert [e["translated"] for e in emitted] == [False, True]
    assert len(llm.requests) == 1
    body = llm.requests[0][1]
    assert body["model"] == "my-model"
    assert json.loads(body["messages"][1]["content"])["glossary"] == {"fleece": "加绒"}
    assert len(source.script) == 0 and statuses[0] == ("warning", statuses[0][1])  # 来源没有被重启过


def test_pipeline_reports_when_translation_recovers():
    """翻译出过错、后来又好了：要通知界面把报错撤掉。"""
    class Flaky(FakeLLM):
        def handler(self, request):
            self.status = 500 if len(self.requests) == 0 else 200
            return super().handler(request)

    llm = Flaky()
    emitted, statuses, _ = run_pipeline(
        [("comment", "A", "where do you ship"), 0.8, ("comment", "B", "nice one here")], llm=llm, expect=2
    )
    assert [e["translated"] for e in emitted] == [False, True]
    kinds = [s for s, _ in statuses]
    assert kinds.index("warning") < kinds.index("translating")


def test_tiktok_source_gives_up_waiting_and_says_why(monkeypatch):
    """连接一直没回应时不能无限转圈，要明确提示并重试。"""
    import TikTokLive

    class HangingClient:
        def __init__(self, unique_id):
            pass

        def add_listener(self, *args):
            pass

        async def start(self):
            await asyncio.sleep(60)

        async def disconnect(self):
            pass

    monkeypatch.setattr(TikTokLive, "TikTokLiveClient", HangingClient)
    monkeypatch.setattr(comments, "CONNECT_TIMEOUT", 0.3)
    statuses = []
    source = comments.TikTokSource("someone")

    async def go():
        task = asyncio.create_task(source.run(lambda *a: None, lambda s, m: statuses.append((s, m))))
        for _ in range(200):
            if any("连接超时" in m for _, m in statuses):
                break
            await asyncio.sleep(0.02)
        source.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(go())
    assert statuses[0][0] == "connecting"
    assert any(s == "reconnecting" and "连接超时" in m and "代理" in m for s, m in statuses)
    assert statuses[-1] == ("stopped", "弹幕已停止")


def test_tiktok_source_shows_error_detail(monkeypatch):
    import TikTokLive

    class BrokenClient(object):
        def __init__(self, unique_id):
            pass

        def add_listener(self, *args):
            pass

        async def start(self):
            raise RuntimeError("sign server said no\nsecond line")

        async def disconnect(self):
            pass

    monkeypatch.setattr(TikTokLive, "TikTokLiveClient", BrokenClient)
    statuses = []
    source = comments.TikTokSource("someone")

    async def go():
        task = asyncio.create_task(source.run(lambda *a: None, lambda s, m: statuses.append((s, m))))
        for _ in range(100):
            if len(statuses) >= 2:
                break
            await asyncio.sleep(0.02)
        source.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(go())
    assert "RuntimeError：sign server said no" in statuses[1][1] and "second line" not in statuses[1][1]


def test_replayed_messages_are_dropped():
    """TikTok 连接时会把最近的消息重发一遍（截图里同样六条评论出现了两次），要挡掉。"""
    class Common:
        def __init__(self, msg_id):
            self.msg_id = msg_id

    class Event:
        def __init__(self, msg_id=None):
            self.common = Common(msg_id) if msg_id is not None else None

    source = comments.TikTokSource("someone")
    first = [source.is_duplicate(Event(i), "comment", "A", "hi") for i in (101, 102, 103)]
    replay = [source.is_duplicate(Event(i), "comment", "A", "hi") for i in (101, 102, 103)]
    assert first == [False, False, False] and replay == [True, True, True]
    assert source.is_duplicate(Event(104), "comment", "A", "hi") is False  # 同一个人真的又发了一遍同样的话：编号不同，保留

    # 没有编号的消息：短时间内完全相同才算重复
    assert source.is_duplicate(Event(), "comment", "B", "nice") is False
    assert source.is_duplicate(Event(), "comment", "B", "nice") is True
    assert source.is_duplicate(Event(), "comment", "B", "nice!") is False
    assert source.is_duplicate(Event(), "comment", "C", "nice") is False
    assert source.is_duplicate(Event(0), "gift", "B", "Rose x1") is False  # 编号是 0 等于没有编号
