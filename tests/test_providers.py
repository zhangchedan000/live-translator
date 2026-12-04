"""弹幕翻译的各家服务：腾讯云、百度、谷歌免费接口、其他大模型，以及主备切换。"""

import asyncio
import hashlib
import hmac
import json
import time

import httpx
import pytest

from live_translator import comments, config
from tests.test_comments import FakeLLM, FakeSource, item
from tests.test_ui import saved, window  # noqa: F401


def cfg(**extra):
    base = dict(config.DEFAULTS)
    base.update(extra)
    return base


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 能不能用、缺什么
def test_provider_problem_and_describe():
    assert "API Key" in comments.provider_problem(cfg(), "aliyun")
    assert "Workspace ID" in comments.provider_problem(cfg(api_key="k"), "aliyun")
    assert comments.provider_problem(cfg(api_key="k", workspace_id="w"), "aliyun") == ""
    assert "SecretId" in comments.provider_problem(cfg(tencent_secret_id="a"), "tencent")
    assert comments.provider_problem(cfg(tencent_secret_id="a", tencent_secret_key="b"), "tencent") == ""
    assert "APP ID" in comments.provider_problem(cfg(), "baidu")
    assert comments.provider_problem(cfg(), "google_free") == ""
    assert "API Key" in comments.provider_problem(cfg(), "custom")  # 默认预设是硅基流动，需要 Key
    local = cfg(llm_base_url="http://localhost:11434/v1", llm_model="qwen2.5:7b")
    assert comments.provider_problem(local, "custom") == ""  # 本地 Ollama 不用 Key

    ready, text = comments.describe(cfg())
    assert not ready and "还没有填写 API Key" in text and "阿里云千问" in text
    ready, text = comments.describe(cfg(comment_provider="google_free"))
    assert ready and "谷歌翻译" in text
    ready, text = comments.describe(cfg(comment_fallback="google_free"))
    assert ready and "备用" in text and "谷歌翻译" in text  # 主服务没配好，但备用能用
    ready, text = comments.describe(cfg(api_key="k", workspace_id="w", comment_fallback="google_free"))
    assert ready and text.startswith("翻译已开启 · 阿里云千问") and "备用：谷歌翻译" in text


# ---------------------------------------------------------------- 腾讯云
def tencent_cfg(**extra):
    return cfg(comment_provider="tencent", tencent_secret_id="AKIDexample", tencent_secret_key="secretexample", **extra)


def expected_tencent_signature(secret_key, payload, timestamp):
    """按腾讯云签名文档的步骤独立再算一遍，用来核对软件里的实现。"""
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    hashed_payload = hashlib.sha256(payload.encode()).hexdigest()
    canonical = "\n".join([
        "POST", "/", "",
        "content-type:application/json; charset=utf-8",
        "host:tmt.tencentcloudapi.com",
        "x-tc-action:texttranslatebatch",
        "",
        "content-type;host;x-tc-action",
        hashed_payload,
    ])
    string_to_sign = "\n".join([
        "TC3-HMAC-SHA256", str(timestamp), f"{date}/tmt/tc3_request", hashlib.sha256(canonical.encode()).hexdigest(),
    ])
    k_date = hmac.new(("TC3" + secret_key).encode(), date.encode(), hashlib.sha256).digest()
    k_service = hmac.new(k_date, b"tmt", hashlib.sha256).digest()
    k_signing = hmac.new(k_service, b"tc3_request", hashlib.sha256).digest()
    return hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest(), date


def test_tencent_signature_headers():
    translator = comments.TencentTranslator(tencent_cfg(tencent_region="ap-singapore"))
    payload = '{"Source":"auto","Target":"zh","ProjectId":0,"SourceTextList":["hi"]}'
    headers = translator.sign(payload, 1796360000)
    signature, date = expected_tencent_signature("secretexample", payload, 1796360000)
    assert headers["Authorization"] == (
        f"TC3-HMAC-SHA256 Credential=AKIDexample/{date}/tmt/tc3_request, "
        f"SignedHeaders=content-type;host;x-tc-action, Signature={signature}"
    )
    assert headers["X-TC-Action"] == "TextTranslateBatch" and headers["X-TC-Version"] == "2018-03-21"
    assert headers["X-TC-Timestamp"] == "1796360000" and headers["X-TC-Region"] == "ap-singapore"
    assert headers["Host"] == "tmt.tencentcloudapi.com"
    assert translator.sign(payload + " ", 1796360000)["Authorization"] != headers["Authorization"]


def test_tencent_translates_text_and_names():
    seen = {}

    def handler(request):
        body = json.loads(request.content)
        seen["url"], seen["body"], seen["headers"] = str(request.url), body, request.headers
        # 服务器端验签：用收到的原始内容重新算，必须和请求头里的一致
        signature, _ = expected_tencent_signature("secretexample", request.content.decode(), int(request.headers["X-TC-Timestamp"]))
        assert f"Signature={signature}" in request.headers["Authorization"]
        table = {"Do you have it in blue?": "你有蓝色的吗？", "Mike": "迈克", "love it": "喜欢", "Coffee Lover": "Coffee爱好者"}
        return httpx.Response(200, json={"Response": {"TargetTextList": [table[t] for t in body["SourceTextList"]], "RequestId": "r"}})

    translator = comments.TencentTranslator(tencent_cfg(), http=client(handler))
    batch = [item(1, "Mike_92", "Do you have it in blue?"), item(2, "Coffee Lover", "love it"), item(3, "12345", "😂😂")]
    run(translator.translate(batch))
    assert seen["url"] == "https://tmt.tencentcloudapi.com/"
    assert seen["body"]["Source"] == "auto" and seen["body"]["Target"] == "zh"
    # 名字去掉数字下划线后再翻；纯表情不送；重复的不重复送
    assert seen["body"]["SourceTextList"] == ["Do you have it in blue?", "Mike", "love it", "Coffee Lover"]
    assert batch[0]["text_zh"] == "你有蓝色的吗？" and batch[0]["name_zh"] == "迈克" and batch[0]["question"] is True
    assert batch[1]["text_zh"] == "喜欢" and batch[1]["question"] is False
    assert batch[1]["name_zh"] == ""  # 翻出来还夹着英文的名字不采用，保留原名
    assert batch[2]["text_zh"] == "" and batch[2]["name_zh"] == ""  # 纯数字的名字没法翻
    assert translator.cached_name("Mike_92") == "迈克" and translator.cached_name("12345") == ""


@pytest.mark.parametrize("code,fatal,word", [
    ("AuthFailure.SignatureFailure", True, "SecretId 或 SecretKey"),
    ("FailedOperation.NoFreeAmount", True, "免费额度已用完"),
    ("FailedOperation.UserNotRegistered", True, "还没开通"),
    ("FailedOperation.ServiceIsolate", True, "欠费"),
    ("RequestLimitExceeded", False, "限流"),
    ("InternalError", False, "InternalError"),
])
def test_tencent_errors(code, fatal, word):
    def handler(request):
        return httpx.Response(200, json={"Response": {"Error": {"Code": code, "Message": "x"}, "RequestId": "r"}})

    translator = comments.TencentTranslator(tencent_cfg(), http=client(handler))
    with pytest.raises(comments.TranslateError) as info:
        run(translator.translate([item(1, "A", "hello there")]))
    assert info.value.fatal is fatal and word in str(info.value)


def test_tencent_without_keys_and_count_mismatch():
    with pytest.raises(comments.TranslateError) as info:
        run(comments.TencentTranslator(cfg()).translate([item(1, "A", "hello there")]))
    assert info.value.fatal and "SecretId" in str(info.value)

    translator = comments.TencentTranslator(
        tencent_cfg(), http=client(lambda r: httpx.Response(200, json={"Response": {"TargetTextList": ["只有一条"]}}))
    )
    with pytest.raises(comments.TranslateError, match="条数对不上"):
        run(translator.translate([item(1, "Amy", "hello there"), item(2, "Bob", "second one")]))


# ---------------------------------------------------------------- 百度
def test_baidu_sign_lines_and_pacing(monkeypatch):
    monkeypatch.setattr(comments.BaiduTranslator, "min_interval", 0.25)
    calls = []

    def handler(request):
        form = dict(httpx.QueryParams(request.content.decode()))
        calls.append((time.monotonic(), form))
        assert form["sign"] == hashlib.md5(("app1" + form["q"] + form["salt"] + "sec1").encode()).hexdigest()
        return httpx.Response(200, json={"trans_result": [{"src": line, "dst": f"译:{line}"} for line in form["q"].split("\n")]})

    translator = comments.BaiduTranslator(cfg(baidu_app_id="app1", baidu_secret="sec1"), http=client(handler))

    async def go():
        first = [item(1, "12", "hello there"), item(2, "34", "multi\nline text")]
        second = [item(3, "56", "another one")]
        await asyncio.gather(translator.translate(first), translator.translate(second))
        return first, second

    first, second = run(go())
    assert first[0]["text_zh"] == "译:hello there" and first[1]["text_zh"] == "译:multi line text"
    assert second[0]["text_zh"] == "译:another one"
    assert calls[0][1]["from"] == "auto" and calls[0][1]["to"] == "zh"
    assert len(calls) == 2 and calls[1][0] - calls[0][0] >= 0.2  # 免费档每秒只许 1 次：两次请求自动隔开


@pytest.mark.parametrize("code,fatal,word", [("52003", True, "APP ID"), ("54004", True, "余额不足"), ("54003", False, "限流")])
def test_baidu_errors(code, fatal, word):
    translator = comments.BaiduTranslator(
        cfg(baidu_app_id="a", baidu_secret="b"),
        http=client(lambda r: httpx.Response(200, json={"error_code": code, "error_msg": "x"})),
    )
    with pytest.raises(comments.TranslateError) as info:
        run(translator.translate([item(1, "11", "hello there")]))
    assert info.value.fatal is fatal and word in str(info.value)


# ---------------------------------------------------------------- 谷歌免费接口
def google_reply(lines):
    return httpx.Response(200, json=[[[f"译:{line}\n" if i < len(lines) - 1 else f"译:{line}", line, None] for i, line in enumerate(lines)], None, "en"])


def test_google_free_batch_and_fallback_to_single_lines():
    requests = []

    def handler(request):
        query = request.url.params["q"]
        requests.append(request.url.params)
        return google_reply(query.split("\n"))

    translator = comments.GoogleFreeTranslator(cfg(), http=client(handler))
    batch = [item(1, "11", "hello there"), item(2, "22", "how much is it")]
    run(translator.translate(batch))
    assert [b["text_zh"] for b in batch] == ["译:hello there", "译:how much is it"]
    assert batch[1]["question"] is True
    assert len(requests) == 1 and requests[0]["tl"] == "zh-CN" and requests[0]["client"] == "gtx"

    merged = []

    def merging(request):
        query = request.url.params["q"]
        merged.append(query)
        if "\n" in query:  # 模拟接口把两行并成了一行
            return httpx.Response(200, json=[[["并在一起了", query, None]], None, "en"])
        return google_reply([query])

    translator = comments.GoogleFreeTranslator(cfg(), http=client(merging))
    batch = [item(1, "11", "first line here"), item(2, "22", "second line here")]
    run(translator.translate(batch))
    assert [b["text_zh"] for b in batch] == ["译:first line here", "译:second line here"]
    assert len(merged) == 3  # 一次合并请求 + 两次单条请求


def test_google_free_errors():
    translator = comments.GoogleFreeTranslator(cfg(), http=client(lambda r: httpx.Response(429)))
    with pytest.raises(comments.TranslateError, match="两个免费入口都被限流") as info:
        run(translator.translate([item(1, "11", "hello there")]))
    assert info.value.fatal is False and "腾讯云" in str(info.value)  # 告诉用户原因和出路

    translator = comments.GoogleFreeTranslator(cfg(), http=client(lambda r: httpx.Response(503)))
    with pytest.raises(comments.TranslateError, match="503"):
        run(translator.translate([item(1, "11", "hello there")]))
    translator = comments.GoogleFreeTranslator(cfg(), http=client(lambda r: httpx.Response(200, json={"oops": 1})))
    with pytest.raises(comments.TranslateError, match="看不懂"):
        run(translator.translate([item(1, "11", "hello there")]))


def test_google_free_switches_entry_when_one_is_limited_and_remembers():
    hits = {"main": 0, "alt": 0}

    def handler(request):
        assert "Mozilla/5.0" in request.headers["User-Agent"]  # 不带浏览器标识很容易被直接拒绝
        if "translate.googleapis.com" in str(request.url):
            hits["main"] += 1
            return httpx.Response(429)
        hits["alt"] += 1
        assert request.url.params["client"] == "dict-chrome-ex" and request.url.params["tl"] == "zh-CN"
        queries = request.url.params.get_list("q")
        if len(queries) == 1:
            return httpx.Response(200, json=[f"译:{queries[0]}", "en"])
        return httpx.Response(200, json=[[f"译:{q}", "en"] for q in queries])

    translator = comments.GoogleFreeTranslator(cfg(), http=client(handler))
    batch = [item(1, "11", "hello there"), item(2, "22", "how much is it")]
    run(translator.translate(batch))
    assert [b["text_zh"] for b in batch] == ["译:hello there", "译:how much is it"]
    assert hits == {"main": 1, "alt": 1}

    single = [item(3, "33", "just one line")]
    run(translator.translate(single))
    assert single[0]["text_zh"] == "译:just one line"
    assert hits == {"main": 1, "alt": 2}  # 记住了哪个入口能用，不再先去撞被限流的那个


# ---------------------------------------------------------------- 其他大模型
def test_custom_llm_endpoint_and_headers():
    llm = FakeLLM()
    settings = cfg(comment_provider="custom", llm_base_url="https://api.siliconflow.cn/v1/", llm_api_key="sk-sf",
                   llm_model="Qwen/Qwen2.5-7B-Instruct")
    translator = comments.CommentTranslator(settings, http=client(llm.handler), provider="custom")
    batch = [item(1, "Mike", "Do you have it in blue?")]
    run(translator.translate(batch))
    request, body = llm.requests[0]
    assert str(request.url) == "https://api.siliconflow.cn/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-sf" and body["model"] == "Qwen/Qwen2.5-7B-Instruct"
    assert "enable_thinking" not in body and body["response_format"] == {"type": "json_object"}  # 千问专用参数不发给别家
    assert batch[0]["name_zh"] == "名·Mike"

    local = cfg(llm_base_url="http://localhost:11434/v1/chat/completions", llm_model="qwen2.5:7b")
    translator = comments.CommentTranslator(local, http=client(llm.handler), provider="custom")
    run(translator.translate([item(2, "Amy", "hello there")]))
    request, _ = llm.requests[1]
    assert str(request.url) == "http://localhost:11434/v1/chat/completions" and "Authorization" not in request.headers


# ---------------------------------------------------------------- 主服务 + 备用
def chain_with(handlers, **settings):
    """handlers: {域名关键字: 处理函数}，按请求地址分发给假的各家服务。"""
    def route(request):
        for key, handler in handlers.items():
            if key in str(request.url):
                return handler(request)
        raise AssertionError(f"没想到会请求 {request.url}")

    return comments.ChainTranslator(cfg(**settings), http=client(route))


def google_ok(request):
    return google_reply(request.url.params["q"].split("\n"))


def test_chain_uses_fallback_when_primary_fails_then_recovers():
    state = {"tencent_up": False, "tencent_calls": 0}

    def tencent(request):
        state["tencent_calls"] += 1
        if not state["tencent_up"]:
            return httpx.Response(200, json={"Response": {"Error": {"Code": "InternalError", "Message": "boom"}}})
        texts = json.loads(request.content)["SourceTextList"]
        return httpx.Response(200, json={"Response": {"TargetTextList": [f"腾讯:{t}" for t in texts]}})

    chain = chain_with({"tencentcloudapi": tencent, "translate.googleapis": google_ok},
                       comment_provider="tencent", comment_fallback="google_free",
                       tencent_secret_id="a", tencent_secret_key="b")
    batch = [item(1, "11", "hello there")]
    run(chain.translate(batch))
    assert batch[0]["text_zh"] == "译:hello there"
    assert "腾讯云机器翻译出错" in chain.note and "谷歌翻译" in chain.note

    state["tencent_up"] = True  # 非致命错误：下一批还会先试主服务
    batch = [item(2, "22", "second message")]
    run(chain.translate(batch))
    assert batch[0]["text_zh"] == "腾讯:second message" and chain.note == ""
    assert state["tencent_calls"] == 2


def test_chain_stops_retrying_a_dead_primary_until_settings_change():
    calls = {"tencent": 0}

    def tencent(request):
        calls["tencent"] += 1
        return httpx.Response(200, json={"Response": {"Error": {"Code": "AuthFailure.SecretIdNotFound", "Message": "x"}}})

    chain = chain_with({"tencentcloudapi": tencent, "translate.googleapis": google_ok},
                       comment_provider="tencent", comment_fallback="google_free",
                       tencent_secret_id="bad", tencent_secret_key="bad")
    for i in range(3):
        batch = [item(i, "11", f"message number {i}")]
        run(chain.translate(batch))
        assert batch[0]["text_zh"].startswith("译:")
    assert calls["tencent"] == 1  # 密钥错了就不再每批都去撞
    assert chain.enabled

    chain.cfg = dict(chain.cfg, tencent_secret_id="fixed")  # 用户改了设置：重新给机会
    run(chain.translate([item(9, "11", "after the fix")]))
    assert calls["tencent"] == 2


def test_chain_without_fallback_reports_fatal_and_disables():
    def tencent(request):
        return httpx.Response(200, json={"Response": {"Error": {"Code": "AuthFailure.SignatureFailure", "Message": "x"}}})

    chain = chain_with({"tencentcloudapi": tencent}, comment_provider="tencent",
                       tencent_secret_id="bad", tencent_secret_key="bad")
    with pytest.raises(comments.TranslateError) as info:
        run(chain.translate([item(1, "11", "hello there")]))
    assert info.value.fatal and not chain.enabled and "SecretId" in chain.problem()

    nothing = comments.ChainTranslator(cfg())
    assert not nothing.enabled
    with pytest.raises(comments.TranslateError, match="还没有填写 API Key") as info:
        run(nothing.translate([item(1, "11", "hello there")]))
    assert info.value.fatal


def test_chain_shares_cache_between_services():
    chain = chain_with({"translate.googleapis": google_ok}, comment_provider="google_free")
    run(chain.translate([item(1, "11", "hello there")]))
    assert chain.cached_text("HELLO THERE") == ("译:hello there", False)
    chain.cfg = dict(chain.cfg, comment_provider="tencent", tencent_secret_id="a", tencent_secret_key="b")
    assert chain.cached_text("hello there") is not None  # 换服务后缓存还在，不重复花钱


def test_pipeline_reports_fallback_and_switches_service_live():
    """弹幕连着的时候，在设置里把翻译服务从谷歌换成腾讯：不断开，下一条就用新的。"""
    def tencent(request):
        texts = json.loads(request.content)["SourceTextList"]
        return httpx.Response(200, json={"Response": {"TargetTextList": [f"腾讯:{t}" for t in texts]}})

    def google_down(request):
        return httpx.Response(503)

    settings = cfg(comment_provider="google_free", comment_fallback="tencent",
                   tencent_secret_id="a", tencent_secret_key="b")
    http = client(lambda r: tencent(r) if "tencentcloudapi" in str(r.url) else google_down(r))
    emitted, statuses = [], []
    source = FakeSource([])

    async def go():
        pipeline = comments.CommentPipeline(settings, source, emitted.append, lambda s, m: statuses.append((s, m)),
                                            translator=comments.ChainTranslator(settings, http=http))
        task = asyncio.create_task(pipeline.run())
        await asyncio.sleep(0.05)
        pipeline._on_item("comment", "11", "hello there")
        for _ in range(100):
            if emitted:
                break
            await asyncio.sleep(0.02)
        pipeline.update_cfg(dict(settings, comment_provider="tencent", comment_fallback=""))
        pipeline._on_item("comment", "22", "second message")
        for _ in range(100):
            if len(emitted) == 2:
                break
            await asyncio.sleep(0.02)
        pipeline.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(go())
    assert [e["text_zh"] for e in emitted] == ["腾讯:hello there", "腾讯:second message"]
    warnings = [m for s, m in statuses if s == "warning"]
    assert len(warnings) == 1 and "谷歌翻译" in warnings[0] and "已自动改用备用" in warnings[0]
    assert ("translating", "翻译已开启") in statuses


def test_test_translation_helper():
    def tencent(request):
        return httpx.Response(200, json={"Response": {"TargetTextList": ["你有蓝色的吗？", "迈克"]}})

    result = comments.test_translation(tencent_cfg(), "tencent", http=client(tencent))
    assert result == "迈克 (Mike_92)：你有蓝色的吗？"
    with pytest.raises(comments.TranslateError, match="SecretId"):
        comments.test_translation(cfg(), "tencent")


# ---------------------------------------------------------------- 设置界面
def test_service_fields_follow_selection_and_are_saved(window, tmp_path):  # noqa: F811
    w = window
    visible = lambda: {key for key, box in w.provider_groups.items() if not box.isHidden()}  # noqa: E731
    assert visible() == {"aliyun"}
    w.provider_box.setCurrentIndex(w.provider_box.findData("tencent"))
    w.fallback_box.setCurrentIndex(w.fallback_box.findData("google_free"))
    assert visible() == {"tencent", "google_free"}
    w.tencent_id_edit.setText("AKID1")
    w.tencent_key_edit.setText("key1")
    w.tencent_region_box.setCurrentText("ap-singapore")
    w.baidu_id_edit.setText("app")
    w.baidu_secret_edit.setText("sec")
    w.text_model_edit.setText("qwen-x")
    w._autosave()
    stored = saved(tmp_path)
    assert stored["comment_provider"] == "tencent" and stored["comment_fallback"] == "google_free"
    assert (stored["tencent_secret_id"], stored["tencent_secret_key"], stored["tencent_region"]) == ("AKID1", "key1", "ap-singapore")
    assert (stored["baidu_app_id"], stored["baidu_secret"], stored["text_model"]) == ("app", "sec", "qwen-x")
    assert "翻译已开启" in w.translate_status.text() and "腾讯云机器翻译" in w.translate_status.text()
    assert "备用：谷歌翻译" in w.translate_status.text()


def test_llm_preset_fills_fields_only_when_user_picks_one(window, tmp_path):  # noqa: F811
    w = window
    w.provider_box.setCurrentIndex(w.provider_box.findData("custom"))
    assert w.llm_url_edit.text() == "https://api.siliconflow.cn/v1"
    w.llm_url_edit.setText("https://my.own/v1")  # 用户自己改过的地址
    w.preset_box.setCurrentIndex(w.preset_box.findData("zhipu"))
    w.preset_box.activated.emit(w.preset_box.currentIndex())  # 用户亲手选了预设
    assert w.llm_url_edit.text() == "https://open.bigmodel.cn/api/paas/v4" and w.llm_model_edit.text() == "glm-4-flash"
    w.llm_key_edit.setText("zp-key")
    w._autosave()
    stored = saved(tmp_path)
    assert (stored["llm_preset"], stored["llm_base_url"], stored["llm_api_key"], stored["llm_model"]) == (
        "zhipu", "https://open.bigmodel.cn/api/paas/v4", "zp-key", "glm-4-flash")
    w.preset_box.setCurrentIndex(w.preset_box.findData("other"))
    w.preset_box.activated.emit(w.preset_box.currentIndex())
    assert w.llm_url_edit.text() == "https://open.bigmodel.cn/api/paas/v4"  # "自定义"不会清空已填的内容


def wait_for(predicate, timeout=5.0):
    from PySide6.QtWidgets import QApplication

    deadline = time.time() + timeout
    while time.time() < deadline and not predicate():
        QApplication.instance().processEvents()
        time.sleep(0.01)
    return predicate()


def test_test_button_shows_real_outcome(window, monkeypatch):  # noqa: F811
    w = window
    w._test_translation()  # 什么都没填
    assert "还没有填写 API Key" in w.test_status.text() and w.test_btn.isEnabled()

    w.provider_box.setCurrentIndex(w.provider_box.findData("google_free"))
    called = {}

    def fake(cfg_, provider, http=None):
        called["provider"] = provider
        return "迈克 (Mike_92)：你有蓝色的吗？"

    monkeypatch.setattr(comments, "test_translation", fake)
    w._test_translation()
    assert wait_for(lambda: "测试成功" in w.test_status.text())
    assert called["provider"] == "google_free" and "你有蓝色的吗？" in w.test_status.text() and w.test_btn.isEnabled()

    def failing(cfg_, provider, http=None):
        raise comments.TranslateError("谷歌翻译免费接口限流了")

    monkeypatch.setattr(comments, "test_translation", failing)
    w._test_translation()
    assert wait_for(lambda: "测试失败" in w.test_status.text()) and "限流" in w.test_status.text()


def test_service_change_reaches_running_comments_without_banner(window):  # noqa: F811
    w = window
    w.username_edit.setText("myshop")
    w._toggle_comments()
    w.provider_box.setCurrentIndex(w.provider_box.findData("google_free"))
    w._autosave()
    assert w.comment_engine.updated_with["comment_provider"] == "google_free"
    assert not w.banner.isVisible()


# ---------------------------------------------------------------- 名字的处理方式
def test_real_name_detection():
    yes = ["Mike", "Brendan Jensen", "Harshe Potula", "Manny", "Banuelos Music", "Mary Ann Lee", "José"]
    no = ["djob", "athletictapes", "doudou", "FunWithMusic", "Double A", "Cwoody extra words here now", "MIKE", "Al", "mike jones", ""]
    for name in yes:
        assert comments.looks_like_real_name(name), name
    for name in no:
        assert not comments.looks_like_real_name(name), name


def names_sent(mode, names):
    """用机器翻译时，哪些名字会被送去翻译。"""
    sent = []

    def handler(request):
        texts = json.loads(request.content)["SourceTextList"]
        sent.extend(texts)
        return httpx.Response(200, json={"Response": {"TargetTextList": ["工作" if t == "djob" else "迈克" if t == "Mike" else "译文" for t in texts]}})

    translator = comments.TencentTranslator(tencent_cfg(name_mode=mode), http=client(handler))
    batch = [item(i, name, "hello there") for i, name in enumerate(names)]
    run(translator.translate(batch))
    return [t for t in sent if t != "hello there"], {b["name"]: b["name_zh"] for b in batch}


def test_name_modes_with_machine_translation():
    names = ["djob007", "Mike_92", "athletictapes", "Brendan Jensen"]
    sent, shown = names_sent("smart", names)
    assert sent == ["Mike", "Brendan Jensen"]  # 网名不送去翻，也省了字符额度
    assert shown["djob007"] == "" and shown["athletictapes"] == "" and shown["Mike_92"] == "迈克"

    sent, shown = names_sent("all", names)
    assert sent == ["djob", "Mike", "athletictapes", "Brendan Jensen"] and shown["djob007"] == "工作"  # 之前的行为，想要可以选回来

    sent, shown = names_sent("off", names)
    assert sent == [] and set(shown.values()) == {""}


def test_name_mode_off_with_llm_and_cache_reset_on_change():
    llm = FakeLLM()
    settings = cfg(api_key="k", workspace_id="w", name_mode="off")
    translator = comments.CommentTranslator(settings, http=client(llm.handler))
    batch = [item(1, "Mike", "hello there")]
    run(translator.translate(batch))
    assert "name" not in json.loads(llm.requests[0][1]["messages"][1]["content"])["comments"][0]
    assert batch[0]["name_zh"] == ""

    chain = comments.ChainTranslator(cfg(comment_provider="google_free"))
    chain.cache.put_name("djob007", "工作")
    chain.cfg = dict(chain.cfg, llm_model="x")  # 改别的设置：名字缓存保留
    assert chain.cached_name("djob007") == "工作"
    chain.cfg = dict(chain.cfg, name_mode="off")  # 改名字的处理方式：之前翻错的名字不再沿用
    assert chain.cached_name("djob007") is None


def test_name_mode_setting_is_saved_and_reaches_running_comments(window, tmp_path):  # noqa: F811
    w = window
    assert w.name_mode_box.currentData() == "smart"
    w.username_edit.setText("myshop")
    w._toggle_comments()
    w.name_mode_box.setCurrentIndex(w.name_mode_box.findData("off"))
    w._autosave()
    assert saved(tmp_path)["name_mode"] == "off"
    assert w.comment_engine.updated_with["name_mode"] == "off"


def test_machine_translation_uses_the_glossary_for_brand_names():
    """截图里 Tudor 被翻成"都铎"。术语表里写了 帝舵/Tudor 之后，送去翻译的原文里已经换成了帝舵。"""
    sent = []

    def handler(request):
        texts = json.loads(request.content)["SourceTextList"]
        sent.extend(texts)
        return httpx.Response(200, json={"Response": {"TargetTextList": [t.replace("What happened to ", "怎么了：") for t in texts]}})

    translator = comments.TencentTranslator(tencent_cfg(glossary=[["帝舵", "Tudor"]]), http=client(handler))
    batch = [item(1, "11", "What happened to Tudor"), item(2, "22", "What happened to Tudor")]
    run(translator.translate(batch))
    assert sent == ["What happened to 帝舵"]  # 两条相同的评论只送一次
    assert batch[0]["text_zh"] == "怎么了：帝舵" and batch[1]["text_zh"] == "怎么了：帝舵"
    assert translator.cached_text("what happened to tudor") == ("怎么了：帝舵", True)
