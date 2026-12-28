"""WebSocket 心率接收线程。

独立线程运行 asyncio 事件循环，与界面线程完全隔离；
断线后按指数退避自动重连；重连过程不做任何数据伪造，只上报状态变化。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable, Optional

from .protocol import parse_message

log = logging.getLogger(__name__)

STATE_DISCONNECTED = "disconnected"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_RECONNECTING = "reconnecting"


class WsClient:
    def __init__(self, url: str,
                 on_message: Callable,
                 on_state: Callable[[str, str], None],
                 reconnect_min: float = 1.0, reconnect_max: float = 10.0):
        self.url = url
        self.on_message = on_message          # (ParsedMessage, recv_mono, recv_utc)
        self.on_state = on_state              # (state, detail)
        self.reconnect_min = max(0.2, float(reconnect_min))
        self.reconnect_max = max(self.reconnect_min, float(reconnect_max))
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._state = STATE_DISCONNECTED
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.messages_received = 0
        self.reconnect_count = 0

    @property
    def state(self) -> str:
        return self._state

    def _set_state(self, state: str, detail: str = "") -> None:
        self._state = state
        try:
            self.on_state(state, detail)
        except Exception:  # noqa: BLE001
            log.exception("on_state callback error")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gamepulse-ws", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout)
        self._thread = None
        self._set_state(STATE_DISCONNECTED, "用户断开")

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # noqa: BLE001
            log.exception("ws thread crashed")
            self._set_state(STATE_DISCONNECTED, f"线程异常: {exc}")

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        backoff = self.reconnect_min
        first = True
        while not self._stop.is_set():
            self._set_state(STATE_CONNECTING if first else STATE_RECONNECTING, self.url)
            try:
                await self._connect_once()
                if self._stop.is_set():
                    break
                # 正常关闭也视为断开
                self._set_state(STATE_RECONNECTING, "连接被服务端关闭")
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set():
                    self._set_state(STATE_RECONNECTING, f"{type(exc).__name__}: {exc}")
            first = False
            if self._stop.is_set():
                break
            self.reconnect_count += 1
            # 可被 stop 打断的退避等待
            deadline = time.monotonic() + backoff
            while not self._stop.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            backoff = min(self.reconnect_max, backoff * 2)

    async def _connect_once(self) -> None:
        from websockets.asyncio.client import connect
        async with connect(self.url, ping_interval=20, ping_timeout=20, close_timeout=2,
                           max_queue=256, open_timeout=5) as ws:
            self._set_state(STATE_CONNECTED, self.url)
            while not self._stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    raise ConnectionError(f"接收中断: {type(exc).__name__}: {exc}") from exc
                recv_mono = time.monotonic()
                recv_utc = time.time()
                self.messages_received += 1
                try:
                    parsed = parse_message(raw, recv_utc)
                except Exception as exc:  # noqa: BLE001  解析器不应抛异常，双保险
                    log.exception("parse crashed: %s", exc)
                    continue
                try:
                    self.on_message(parsed, recv_mono, recv_utc)
                except Exception:  # noqa: BLE001
                    log.exception("on_message callback error")
