"""OneBot 11 正向 WebSocket 客户端（NapCat 兼容）。

- 连接 ws://127.0.0.1:3001，可带 Bearer token
- 收发 JSON，按 echo 关联 action 响应
- 事件交给 on_event(payload) 同步处理（落库 + 规则抽取，保证不丢事件）
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable

import aiohttp

from .config import Config

log = logging.getLogger(__name__)


class OneBotError(RuntimeError):
    pass


class OneBotClient:
    def __init__(self, config: Config, on_event: Callable[[dict], None], on_ready: Callable[[], Any] | None = None):
        self.config = config
        ob = config.data["onebot"]
        self.ws_url: str = ob["ws_url"]
        self.token: str = ob.get("token") or ""
        self.request_timeout: float = float(ob.get("request_timeout_sec") or 20)
        self.reconnect_sec: float = float(ob.get("reconnect_sec") or 5)
        self.on_event = on_event
        self.on_ready = on_ready
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._echo = 0
        self._stop = False
        self.state: dict[str, Any] = {
            "connected": False,
            "self_id": "",
            "nickname": "",
            "last_event_at": None,
            "last_connected_at": None,
            "last_error": None,
            "reconnects": 0,
        }

    # ---------- public ----------
    def stop(self) -> None:
        self._stop = True

    async def call(self, action: str, params: dict | None = None, timeout: float | None = None) -> Any:
        ws = self._ws
        if ws is None or ws.closed:
            raise OneBotError("OneBot 未连接")
        self._echo += 1
        echo = str(self._echo)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[echo] = fut
        try:
            await ws.send_json({"action": action, "params": params or {}, "echo": echo})
            resp = await asyncio.wait_for(fut, timeout or self.request_timeout)
        except asyncio.TimeoutError as exc:
            raise OneBotError(f"OneBot 调用超时: {action}") from exc
        finally:
            self._pending.pop(echo, None)
        if not isinstance(resp, dict):
            raise OneBotError(f"OneBot 响应格式异常: {action}")
        retcode = resp.get("retcode", 0)
        status = resp.get("status", "ok")
        if retcode not in (0, None) or status == "failed":
            raise OneBotError(f"OneBot 调用失败 {action}: retcode={retcode} msg={resp.get('message') or resp.get('wording')}")
        return resp.get("data")

    async def run(self) -> None:
        backoff = self.reconnect_sec
        while not self._stop:
            try:
                await self._connect_once()
                backoff = self.reconnect_sec
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.state["connected"] = False
                self.state["last_error"] = str(exc)
                log.warning("OneBot 连接中断/失败: %s（%.0fs 后重连）", exc, backoff)
            if self._stop:
                break
            self.state["reconnects"] += 1
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    # ---------- internals ----------
    async def _connect_once(self) -> None:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        timeout = aiohttp.ClientWSTimeout(ws_close=5)
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(
                self.ws_url, headers=headers, heartbeat=25, max_msg_size=0, timeout=timeout, autoping=True
            ) as ws:
                self._ws = ws
                self.state.update(
                    connected=True,
                    last_connected_at=time.time(),
                    last_error=None,
                )
                log.info("OneBot 已连接 %s", self.ws_url)
                reader = asyncio.create_task(self._reader(ws))
                try:
                    await self._post_connect()
                    await reader
                finally:
                    reader.cancel()
                    self._ws = None
                    self.state["connected"] = False
                    for fut in self._pending.values():
                        if not fut.done():
                            fut.set_exception(OneBotError("连接已关闭"))
                    self._pending.clear()

    async def _post_connect(self) -> None:
        try:
            info = await self.call("get_login_info")
            if isinstance(info, dict):
                self.state["self_id"] = str(info.get("user_id") or "")
                self.state["nickname"] = str(info.get("nickname") or "")
        except Exception as exc:
            log.warning("get_login_info 失败: %s", exc)
        if self.on_ready is not None:
            try:
                res = self.on_ready()
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                log.exception("on_ready 处理异常: %s", exc)

    async def _reader(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except (TypeError, ValueError):
                    log.warning("收到无法解析的 OneBot 消息")
                    continue
                if isinstance(data, dict) and "echo" in data and "retcode" in data:
                    fut = self._pending.get(str(data["echo"]))
                    if fut is not None and not fut.done():
                        fut.set_result(data)
                    continue
                post_type = data.get("post_type") if isinstance(data, dict) else None
                if not post_type:
                    continue
                if post_type == "meta_event":
                    continue
                self.state["last_event_at"] = time.time()
                try:
                    self.on_event(data)
                except Exception:
                    log.exception("on_event 处理失败: post_type=%s", post_type)
            elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                break
