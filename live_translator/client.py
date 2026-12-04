"""和千问实时翻译服务之间的长连接：发音频、收译文，断线自动重连。

不依赖界面和声卡，可以单独测试。
"""

from __future__ import annotations

import asyncio
import json
from typing import Callable

import websockets
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from . import protocol

# 状态：connecting 连接中 / live 翻译中 / reconnecting 重连中 / stopped 已停止 / fatal 无法继续
StatusCallback = Callable[[str, str], None]
EventCallback = Callable[..., None]

MAX_QUEUE_CHUNKS = 150  # 断线时最多缓存约 3 秒声音，再多就丢旧的，避免越积越慢


class FatalError(Exception):
    """重试也没用的错误（密钥错误、设置没填等）。"""


class TranslatorClient:
    def __init__(self, cfg: dict, on_event: EventCallback, on_status: StatusCallback, proto=None):
        # proto：和哪家服务对话的"说法"（网址、握手、消息格式）。默认是阿里云千问，其他服务换一份即可。
        self.proto = proto or protocol
        self.input_rate = self.proto.INPUT_RATE  # 这家服务要的输入采样率
        self.cfg = cfg
        self.on_event = on_event
        self.on_status = on_status
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[bytes] | None = None
        self._stop: asyncio.Event | None = None
        self._reconfigure: asyncio.Event | None = None
        self._end: asyncio.Event | None = None
        self._live = False
        self._backoff = 1.0
        self.sent_bytes = 0  # 实际发给服务器的音频字节数（16kHz 16 位，按 input_rate 采样、16 位）

    # ---- 供其他线程调用 ----
    def feed(self, pcm16: bytes) -> None:
        """送入 16kHz 单声道 16 位 PCM。没连上时直接丢弃。"""
        loop = self._loop
        if loop is None or not self._live or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue, pcm16)
        except RuntimeError:
            pass

    def stop(self) -> None:
        loop, stop = self._loop, self._stop
        if loop is None or stop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(stop.set)
        except RuntimeError:
            pass

    def reconfigure(self, cfg: dict) -> None:
        """换一份新设置并立刻重连，让术语表、音色等修改马上生效。"""
        self.cfg = dict(cfg)
        loop, event = self._loop, self._reconfigure
        if loop is None or event is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass

    # ---- 内部 ----
    def _enqueue(self, pcm16: bytes) -> None:
        q = self._queue
        if q is None:
            return
        while q.qsize() >= MAX_QUEUE_CHUNKS:
            q.get_nowait()
        q.put_nowait(pcm16)

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._stop = asyncio.Event()
        self._reconfigure = asyncio.Event()
        self._backoff = 1.0

        state, note = "connecting", "正在连接翻译服务…"
        while not self._stop.is_set():
            # 每次连接前都按最新设置重新生成，这样改了设置再重连就一定生效
            try:
                url = self.proto.build_url(self.cfg)
                headers = self.proto.build_headers(self.cfg)
                setup = json.dumps(self.proto.build_session_update(self.cfg), ensure_ascii=False)
            except protocol.ConfigError as exc:
                self.on_status("fatal", str(exc))
                return
            self.on_event("sent", self.proto.build_session_update(self.cfg)["session"])
            self.on_status(state, note)
            state, note = "reconnecting", "正在连接翻译服务…"
            reason = ""
            try:
                await self._session(url, headers, setup)
            except FatalError as exc:
                self._live = False
                self.on_status("fatal", str(exc))
                return
            except InvalidStatus as exc:
                code = exc.response.status_code
                if code in (401, 403):
                    self._live = False
                    self.on_status(
                        "fatal",
                        getattr(self.proto, "AUTH_HINT", "连接被拒绝：API Key 无效，或者 Key / Workspace ID 和所选地域不匹配。请到「设置」里检查。"),
                    )
                    return
                if code == 404:
                    self._live = False
                    self.on_status("fatal", getattr(self.proto, "NOT_FOUND_HINT", "找不到服务地址：请检查 Workspace ID、地域和模型名称是否正确。"))
                    return
                reason = f"服务器返回 {code}"
            except ConnectionClosed as exc:
                detail = (exc.rcvd.reason if exc.rcvd else "") or ""
                reason = self.proto.explain_error("", detail) if detail else "连接断开"
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as exc:
                reason = f"网络不通（{type(exc).__name__}）"
            except _ServerError as exc:
                reason = str(exc)
            finally:
                self._live = False

            if self._stop.is_set():
                break
            if self._reconfigure.is_set():
                # 用户改了设置：不等待，马上用新设置重连
                self._reconfigure.clear()
                self._backoff = 1.0
                state, note = "connecting", "正在应用新设置…"
                continue
            delay = self._backoff
            self._backoff = min(delay * 2, 15.0)
            self.on_status("reconnecting", f"{reason}，{delay:.0f} 秒后自动重连…")
            waiters = [asyncio.create_task(self._stop.wait()), asyncio.create_task(self._reconfigure.wait())]
            await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            for waiter in waiters:
                waiter.cancel()
            if self._reconfigure.is_set():
                self._reconfigure.clear()
                self._backoff = 1.0
                state, note = "connecting", "正在应用新设置…"

        self.on_status("stopped", "已停止")

    async def _session(self, url: str, headers: dict, setup: str) -> None:
        """连接一次并一直翻译到断开。点「停止」或改了设置时，即使还卡在连接阶段也能马上退出。"""
        assert self._stop is not None and self._reconfigure is not None
        self._end = asyncio.Event()
        work = asyncio.create_task(self._connect_and_pump(url, headers, setup))
        stop = asyncio.create_task(self._stop.wait())
        reconfigure = asyncio.create_task(self._reconfigure.wait())
        try:
            await asyncio.wait({work, stop, reconfigure}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                # 已经在翻译：给它几秒钟正常结束会话；还在连接：直接取消
                self._end.set()
                if self._live:
                    await asyncio.wait({work}, timeout=5)
                if not work.done():
                    work.cancel()
            try:
                await work
            except asyncio.CancelledError:
                if not (self._stop.is_set() or self._reconfigure.is_set()):
                    raise
        finally:
            stop.cancel()
            reconfigure.cancel()

    async def _connect_and_pump(self, url: str, headers: dict, setup: str) -> None:
        async with connect(
            url,
            additional_headers=headers,
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
            max_size=None,
        ) as ws:
            await ws.send(setup)
            await self._wait_ready(ws)
            self._drain()
            self._live = True
            self._backoff = 1.0  # 连上了，下次断线从 1 秒开始重试
            self.on_status("live", "翻译中")
            await self._pump(ws)

    def _drain(self) -> None:
        q = self._queue
        while q is not None and not q.empty():
            q.get_nowait()

    async def _wait_ready(self, ws) -> None:
        async def wait() -> None:
            async for raw in ws:
                for event in self._parse(raw):
                    if event[0] == "session":
                        self.on_event(*event)
                        continue
                    if event[0] == "ready":
                        return
                    if event[0] == "error":
                        message = self.proto.explain_error(event[1], event[2])
                        if "限流" in message:
                            raise _ServerError(message)
                        raise FatalError(message)

        await asyncio.wait_for(wait(), timeout=15)

    def _parse(self, raw) -> list[tuple]:
        if isinstance(raw, bytes):
            return []
        try:
            evt = json.loads(raw)
        except ValueError:
            return []
        return self.proto.parse_event(evt) if isinstance(evt, dict) else []

    async def _pump(self, ws) -> None:
        sender = asyncio.create_task(self._sender(ws))
        receiver = asyncio.create_task(self._receiver(ws))
        stopper = asyncio.create_task(self._end.wait())
        done, _ = await asyncio.wait({sender, receiver, stopper}, return_when=asyncio.FIRST_COMPLETED)

        if stopper in done:
            sender.cancel()
            try:
                await ws.send(self.proto.session_finish())
                await asyncio.wait_for(receiver, timeout=3)
            except Exception:
                pass
            receiver.cancel()
            await asyncio.gather(sender, receiver, return_exceptions=True)
            return

        for task in (sender, receiver, stopper):
            if not task.done():
                task.cancel()
        results = await asyncio.gather(sender, receiver, stopper, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                raise result
        raise _ServerError("连接结束")

    async def _sender(self, ws) -> None:
        assert self._queue is not None
        pending = bytearray()
        while True:
            pending += await self._queue.get()
            while len(pending) >= self.proto.CHUNK_BYTES:
                chunk = bytes(pending[: self.proto.CHUNK_BYTES])
                del pending[: self.proto.CHUNK_BYTES]
                await ws.send(self.proto.audio_append(chunk))
                self.sent_bytes += len(chunk)

    async def _receiver(self, ws) -> None:
        async for raw in ws:
            for event in self._parse(raw):
                kind = event[0]
                if kind == "error":
                    message = self.proto.explain_error(event[1], event[2])
                    self.on_event("error", message)
                    raise _ServerError(message)
                if kind == "finished":
                    return
                if kind != "ready":
                    self.on_event(*event)


class _ServerError(Exception):
    """服务器主动报错或断开，重连即可。"""
