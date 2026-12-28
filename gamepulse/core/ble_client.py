"""BLE 心率直连客户端（bleak / WinRT）。

实测协议（见 docs/BLE_PROTOCOL.md）：
    支持标准心率广播的手表广播 Heart Rate 服务 0x180D，
    连接后订阅特征 0x2A37 (notify)，约 1Hz 推送 00 58 这类 8bit 心率帧。

接口与 WsClient 完全一致：独立线程 asyncio，on_message(ParsedMessage, mono, utc)，
on_state(state, detail)，指数退避自动重连，不阻塞界面与记录线程。
注意：该手表同一时刻只允许一个中心设备连接，HeartRateMonitor 连接时本客户端会拿不到 0x180D，
由 SourceManager 决定回退 WebSocket。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable, Optional

from .protocol import parse_ble_measurement
from .ws_client import STATE_CONNECTED, STATE_CONNECTING, STATE_DISCONNECTED, STATE_RECONNECTING

log = logging.getLogger(__name__)

HR_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HR_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
BATTERY_SERVICE_UUID = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

MSG_SERVICE_MISSING = "未找到心率服务 0x180D（手表可能被 HeartRateMonitor 等程序占用，或未开启心率广播）"

# 链路保活与静默看门狗：手表广播在熄屏/省电时可能静默断流，周期读 GATT 保活并检测静默
KEEPALIVE_INTERVAL_S = 4.0
NOTIFY_STALL_SECONDS = 12.0


class ServiceMissingError(Exception):
    pass


class BleClient:
    def __init__(self, address: str, name: str = "",
                 on_message: Callable = None,
                 on_state: Callable[[str, str], None] = None,
                 connect_timeout: float = 15.0,
                 reconnect_min: float = 1.0, reconnect_max: float = 10.0):
        self.address = address.strip().upper()
        self.name = name or ""
        self.on_message = on_message
        self.on_state = on_state
        self.connect_timeout = float(connect_timeout)
        self.reconnect_min = max(0.3, float(reconnect_min))
        self.reconnect_max = max(self.reconnect_min, float(reconnect_max))
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._state = STATE_DISCONNECTED
        self.messages_received = 0
        self.reconnect_count = 0
        self.battery: Optional[int] = None
        self.last_error: str = ""
        self.last_failure_kind: str = ""     # service_missing / connect_failed / notify_stall / ""
        self._last_notify_mono: float = 0.0
        self.stall_reconnects: int = 0
        self.ever_connected = False

    @property
    def state(self) -> str:
        return self._state

    def _set_state(self, state: str, detail: str = "") -> None:
        self._state = state
        try:
            if self.on_state:
                self.on_state(state, detail)
        except Exception:  # noqa: BLE001
            log.exception("ble on_state callback error")

    def start(self) -> None:
        if not self.address:
            self._set_state(STATE_DISCONNECTED, "未配置蓝牙设备地址")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.last_failure_kind = ""
        self._thread = threading.Thread(target=self._run, name="gamepulse-ble", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 4.0) -> None:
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
            if hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
            asyncio.run(self._main())
        except Exception as exc:  # noqa: BLE001
            log.exception("ble thread crashed")
            self._set_state(STATE_DISCONNECTED, f"线程异常: {exc}")

    async def _main(self) -> None:
        backoff = self.reconnect_min
        first = True
        while not self._stop.is_set():
            label = self.name or self.address
            self._set_state(STATE_CONNECTING if first else STATE_RECONNECTING, f"蓝牙 {label}")
            try:
                connected, ever = await self._connect_once()
                if self._stop.is_set():
                    break
                if connected:
                    backoff = self.reconnect_min
                    if self.last_failure_kind == "notify_stall":
                        self.stall_reconnects += 1
                        self._set_state(STATE_RECONNECTING,
                                        f"心率通知中断超过 {NOTIFY_STALL_SECONDS:.0f} 秒，已自动重连中")
                    else:
                        self._set_state(STATE_RECONNECTING, "设备连接断开，自动重连中")
                    self.last_failure_kind = ""
                else:
                    self._set_state(STATE_RECONNECTING, "设备连接断开，自动重连中")
            except ServiceMissingError as exc:
                if self._stop.is_set():
                    break
                self.last_error = str(exc)
                self.last_failure_kind = "service_missing"
                self._set_state(STATE_RECONNECTING, str(exc))
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    break
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.last_failure_kind = "connect_failed"
                self._set_state(STATE_RECONNECTING, f"连接失败: {type(exc).__name__}: {exc}")
            first = False
            if self._stop.is_set():
                break
            self.reconnect_count += 1
            deadline = time.monotonic() + backoff
            while not self._stop.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            backoff = min(self.reconnect_max, backoff * 2)

    async def _connect_once(self) -> tuple[bool, bool]:
        """连接并订阅；返回 (是否曾成功进入已连接状态, ever_connected)。"""
        from bleak import BleakClient
        disconnected = asyncio.Event()

        def disc_cb(_client):
            disconnected.set()

        client = BleakClient(self.address, timeout=self.connect_timeout,
                             disconnected_callback=disc_cb)
        connected_state = False
        async with client:
            services = client.services
            hr_char = None
            battery_char = None
            keepalive_char = None
            fallback_read_char = None
            for svc in services:
                su = svc.uuid.lower()
                for ch in svc.characteristics:
                    props = getattr(ch, "properties", []) or []
                    if "read" in props and fallback_read_char is None:
                        fallback_read_char = ch
                if su == HR_SERVICE_UUID:
                    for ch in svc.characteristics:
                        cu = ch.uuid.lower()
                        if cu == HR_MEASUREMENT_UUID:
                            hr_char = ch
                        elif "2a38" in cu:      # Body Sensor Location (read)，用于链路保活
                            keepalive_char = ch
                elif su == BATTERY_SERVICE_UUID:
                    for ch in svc.characteristics:
                        if ch.uuid.lower() == BATTERY_LEVEL_UUID:
                            battery_char = ch
            if hr_char is None:
                # 兜底：按描述查找
                for svc in services:
                    for ch in svc.characteristics:
                        desc = (getattr(ch, "description", "") or "").lower()
                        if "heart rate measurement" in desc:
                            hr_char = ch
                            break
                    if hr_char is not None:
                        break
            if hr_char is None:
                raise ServiceMissingError(MSG_SERVICE_MISSING)

            if battery_char is not None:
                try:
                    val = await client.read_gatt_char(battery_char)
                    if val:
                        self.battery = int(val[0])
                except Exception:  # noqa: BLE001
                    pass

            def handler(_sender, data):
                mono = time.monotonic()
                utc = time.time()
                self._last_notify_mono = mono
                self.messages_received += 1
                try:
                    parsed = parse_ble_measurement(bytes(data), utc)
                except Exception:  # noqa: BLE001
                    log.exception("ble parse crashed")
                    return
                try:
                    if self.on_message:
                        self.on_message(parsed, mono, utc)
                except Exception:  # noqa: BLE001
                    log.exception("ble on_message callback error")

            await client.start_notify(hr_char, handler)
            self._last_notify_mono = time.monotonic()
            connected_state = True
            self.ever_connected = True
            self.last_error = ""
            label = self.name or self.address
            self._set_state(STATE_CONNECTED, f"BLE {label} ({self.address})")
            watchdog = asyncio.create_task(
                self._link_watchdog(client, keepalive_char or fallback_read_char, disconnected))
            try:
                while not self._stop.is_set() and not disconnected.is_set():
                    await asyncio.sleep(0.15)
            finally:
                watchdog.cancel()
                try:
                    await watchdog
                except BaseException:  # noqa: BLE001  含 CancelledError
                    pass
                try:
                    if client.is_connected:
                        await client.stop_notify(hr_char)
                except Exception:  # noqa: BLE001
                    pass
        return connected_state, self.ever_connected

    async def _link_watchdog(self, client, read_char, disconnected: asyncio.Event) -> None:
        """链路看门狗：周期读取可读特征保活；心率通知静默超过阈值时主动断开触发重连。"""
        try:
            while not self._stop.is_set() and not disconnected.is_set():
                await asyncio.sleep(KEEPALIVE_INTERVAL_S)
                if self._stop.is_set() or disconnected.is_set():
                    break
                try:
                    if not client.is_connected:
                        disconnected.set()
                        break
                except Exception:  # noqa: BLE001
                    disconnected.set()
                    break
                silent = time.monotonic() - self._last_notify_mono
                if silent > NOTIFY_STALL_SECONDS:
                    self.last_error = f"心率通知静默 {silent:.0f} 秒"
                    self.last_failure_kind = "notify_stall"
                    log.warning("BLE notify stall for %.1fs, force reconnect", silent)
                    disconnected.set()
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                    break
                if read_char is not None:
                    try:
                        await asyncio.wait_for(client.read_gatt_char(read_char), timeout=3.0)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        log.debug("BLE keepalive read failed: %s", exc)
        except asyncio.CancelledError:
            return

    # ---------------- 扫描（供设置页“扫描设备”使用） ----------------
    @staticmethod
    async def _scan_async(timeout: float = 8.0) -> list[dict]:
        from bleak import BleakScanner
        advs = await BleakScanner.discover(timeout=timeout, return_adv=True)
        out = []
        for addr, (dev, adv) in advs.items():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            out.append({
                "address": addr.upper(),
                "name": dev.name or "",
                "rssi": adv.rssi,
                "has_hr": HR_SERVICE_UUID in uuids,
                "uuids": uuids,
            })
        out.sort(key=lambda d: (not d["has_hr"], d["name"] == "", -d["rssi"]))
        return out

    @classmethod
    def scan(cls, timeout: float = 8.0) -> list[dict]:
        """同步扫描（会阻塞调用线程，界面请放到工作线程中调用）。"""
        if hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        return asyncio.run(cls._scan_async(timeout))
