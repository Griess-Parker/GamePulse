"""心率数据源管理：内置蓝牙（BLE）/ HeartRateMonitor WebSocket / 自动。

- ble : 只用内置 bleak 直连手表
- ws  : 只用 HeartRateMonitor WebSocket（可选由 GamePulse 托管 HRM 进程）
- auto: 先探测本机 WS 是否正在提供“已连接手表”的心率（HRM 在跑就用它，避免抢连接），
        否则优先 BLE；BLE 连续拿不到 0x180D / 连接失败时自动回退到 WS
所有数据源统一回调 engine.post_ws_message / post_ws_state（引擎状态字段名沿用 ws_state）。
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .ble_client import BleClient
from .config import ConfigStore
from .ws_client import WsClient, STATE_DISCONNECTED

log = logging.getLogger(__name__)

SOURCE_BLE = "ble"
SOURCE_WS = "ws"
SOURCE_AUTO = "auto"
WS_NO_HEARTBEAT_SWITCH_SECONDS = 15.0   # 自动模式下 WS 超过该时长无“已连接手表”心率 → 切回蓝牙


def default_hrm_exe() -> Path:
    # 默认约定：HeartRateMonitor.exe 与 GamePulse 目录位于同一父目录下（源码模式）
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir.parent, exe_dir.parent.parent):
            cand = base / "HeartRateMonitor.exe"
            if cand.exists():
                return cand
        return exe_dir / "HeartRateMonitor.exe"
    return Path(__file__).resolve().parent.parent.parent.parent / "HeartRateMonitor.exe"


def is_hrm_running() -> bool:
    """不依赖 psutil：用 tasklist 判断 HeartRateMonitor.exe 是否在运行。"""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq HeartRateMonitor.exe", "/NH"],
                             capture_output=True, timeout=3, creationflags=flags)
        text = (out.stdout or b"").decode("mbcs", errors="ignore") + \
               (out.stdout or b"").decode("utf-8", errors="ignore")
        return "HeartRateMonitor.exe" in text
    except Exception:  # noqa: BLE001
        return False


def _ws_has_heartbeat(url: str, timeout: float = 2.5) -> bool:
    """快速探测 WS：连上后在 timeout 内收到 connected=true 的消息即认为 HRM 正在服务。"""
    async def probe() -> bool:
        from websockets.asyncio.client import connect
        try:
            async with connect(url, open_timeout=1.5, close_timeout=0.5, ping_interval=None) as ws:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.4)
                    except asyncio.TimeoutError:
                        continue
                    text = raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    try:
                        import json
                        obj = json.loads(text)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(obj, dict) and obj.get("connected") is True:
                        return True
                return False
        except Exception:  # noqa: BLE001
            return False

    try:
        return asyncio.run(probe())
    except Exception:  # noqa: BLE001
        return False


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


class SourceManager:
    def __init__(self, cfg: ConfigStore, engine, db):
        self.cfg = cfg
        self.engine = engine
        self.db = db
        self._lock = threading.RLock()
        self.client = None             # WsClient | BleClient | None
        self.source: Optional[str] = None      # 实际运行的数据源 "ble" / "ws"
        self.mode: str = "auto"
        self._stop_flag = False
        self._hrm_proc: Optional[subprocess.Popen] = None
        self._wall_clock = False
        self._ble_failures = 0
        self._ble_hint_sent = False
        self._fallback_done = False
        self._fallback_in_progress = False
        self._switch_in_progress = False
        self._ws_started_mono = 0.0
        self._ws_last_heartbeat_mono = 0.0
        self._probe_thread: Optional[threading.Thread] = None
        self._supervisor_thread: Optional[threading.Thread] = None

    # ---------------- 对外查询 ----------------
    def running(self) -> bool:
        with self._lock:
            c = self.client
            if c is None:
                return False
            try:
                return bool(c.running())
            except Exception:  # noqa: BLE001
                return bool(getattr(c, "_thread", None) and c._thread.is_alive())

    def current_source(self) -> Optional[str]:
        with self._lock:
            return self.source

    def source_label(self) -> str:
        s = self.current_source()
        return "蓝牙" if s == SOURCE_BLE else ("WS" if s == SOURCE_WS else "数据源")

    # ---------------- 启动 / 停止 ----------------
    def start(self, mode: Optional[str] = None) -> None:
        self.stop()
        self.mode = (mode or self.cfg.data.source_mode or SOURCE_AUTO).lower()
        if self.mode not in (SOURCE_AUTO, SOURCE_BLE, SOURCE_WS):
            self.mode = SOURCE_AUTO
        self._stop_flag = False
        self._ble_failures = 0
        self._ble_hint_sent = False
        self._fallback_done = False
        self._fallback_in_progress = False
        self._switch_in_progress = False
        self._ws_started_mono = 0.0
        self._ws_last_heartbeat_mono = 0.0
        log.info("source manager start mode=%s", self.mode)
        self._probe_thread = threading.Thread(target=self._decide, name="gamepulse-source-decide", daemon=True)
        self._probe_thread.start()
        self._supervisor_thread = threading.Thread(target=self._supervise, name="gamepulse-source-supervisor", daemon=True)
        self._supervisor_thread.start()

    def stop(self) -> None:
        self._stop_flag = True
        for t in (self._probe_thread, self._supervisor_thread):
            if t and t.is_alive():
                t.join(1.2)
        self._probe_thread = None
        self._supervisor_thread = None
        self._stop_client()
        self._stop_managed_hrm()
        self.source = None

    def _stop_client(self) -> None:
        with self._lock:
            c = self.client
            self.client = None
        if c is not None:
            try:
                c.stop()
            except Exception:  # noqa: BLE001
                pass

    def restart(self) -> None:
        self.start()

    # ---------------- 决策 ----------------
    def _decide(self) -> None:
        mode = self.mode
        if self._stop_flag:
            return
        if mode == SOURCE_WS:
            self._start_ws()
            return
        if mode == SOURCE_BLE:
            self._start_ble()
            return
        # auto：先看 HRM WebSocket 是否已经在提供已连接手表的心率
        url = self.cfg.data.ws_url
        if _port_open_later(url) and _ws_has_heartbeat(url):
            if not self._stop_flag:
                log.info("auto: HeartRateMonitor WebSocket 正在服务，使用 WS")
                self._start_ws(note="自动检测到 HeartRateMonitor 正在提供心率")
            return
        if self._stop_flag:
            return
        if self.cfg.data.ble_address:
            self._start_ble(note="自动模式：使用内置蓝牙直连")
        else:
            self._start_ws(note="未配置蓝牙设备，回退 WebSocket")

    def _on_message(self, parsed, mono, utc) -> None:
        # 成功收到 BLE 数据说明链路正常，重置失败计数
        if self.source == SOURCE_BLE:
            self._ble_failures = 0
            self._ble_hint_sent = False
        if self.source == SOURCE_WS and getattr(parsed, "connected", None) is True:
            self._ws_last_heartbeat_mono = time.monotonic()
        self.engine.post_ws_message(parsed, mono, utc)

    def _on_state(self, state: str, detail: str) -> None:
        self.engine.post_ws_state(state, detail)
        client = self.client
        if self.source == SOURCE_BLE and not self._stop_flag and client is not None:
            kind = getattr(client, "last_failure_kind", "")
            if state == "reconnecting" and ("0x180D" in detail or kind == "service_missing"):
                self._ble_failures += 1
                if self._ble_failures >= 2:
                    self._hint_ble_retry()
                if self._ble_failures == 2:
                    self._maybe_fallback_to_ws("蓝牙不可用")
            elif state == "reconnecting" and kind == "connect_failed":
                self._ble_failures += 1
                if self._ble_failures >= 3:
                    self._hint_ble_retry()
                if self._ble_failures == 3:
                    self._maybe_fallback_to_ws("蓝牙连接失败")

    def _hint_ble_retry(self) -> None:
        if not self._ble_hint_sent:
            self._ble_hint_sent = True
            self.engine.post_message(
                "蓝牙未找到手表：请确认手表已开启“心率广播”（手表长时间未连接会自动关闭广播，需在手表上重新开启；"
                "开启后无需重启软件，GamePulse 会自动重连）")

    def _fallback_allowed(self) -> bool:
        if self._fallback_done or self._stop_flag:
            return False
        if not self.cfg.data.ble_fallback_ws:
            return False
        return self.mode in (SOURCE_BLE, SOURCE_AUTO)

    def _maybe_fallback_to_ws(self, reason: str) -> None:
        """蓝牙失败达到阈值后，在后台确认 WS 真的在服务（connected=true）才回退，避免空转 WS 重连。"""
        if not self._fallback_allowed() or self._fallback_in_progress:
            return

        def worker():
            self._fallback_in_progress = True
            try:
                url = self.cfg.data.ws_url
                if _port_open_later(url) and _ws_has_heartbeat(url, 2.0):
                    if not self._stop_flag:
                        log.info("BLE 失败且 WS 正在服务，回退 WebSocket")
                        self._fallback_to_ws(f"{reason}，已自动回退 HeartRateMonitor WebSocket")
            finally:
                self._fallback_in_progress = False

        threading.Thread(target=worker, name="gamepulse-fallback-probe", daemon=True).start()

    def _supervise(self) -> None:
        """自动模式监督：如果一直在用 WS 但长时间拿不到“已连接手表”的心率（如 HRM 未连手表/手表广播关闭），
        自动切回内置蓝牙重试；这样手表重新开启广播后无需重启软件即可连回。"""
        while not self._stop_flag:
            time.sleep(1.0)
            if self._stop_flag or self._switch_in_progress:
                continue
            if self.mode != SOURCE_AUTO or self.source != SOURCE_WS:
                continue
            if not (self.cfg.data.ble_address or "").strip():
                continue
            last_hb = max(self._ws_started_mono, self._ws_last_heartbeat_mono)
            if last_hb <= 0:
                continue
            idle = time.monotonic() - last_hb
            if idle > WS_NO_HEARTBEAT_SWITCH_SECONDS:
                log.info("auto: WS 已 %.0f 秒无有效心率，切换到内置蓝牙", idle)
                self._switch_in_progress = True
                try:
                    self._fallback_done = True      # 防止立即又被判回 WS 形成乒乓
                    self._ble_failures = 0
                    self._ble_hint_sent = False
                    self._stop_client()
                    if not self._stop_flag:
                        self._switch_to_ble("HeartRateMonitor 超过 15 秒没有心率数据，已自动切换到内置蓝牙直连")
                finally:
                    self._switch_in_progress = False

    def _switch_to_ble(self, note: str) -> None:
        self._fallback_done = False
        self._start_ble(note=note)

    def _fallback_to_ws(self, note: str) -> None:
        self._fallback_done = True
        self._stop_client()
        if not self._stop_flag:
            self._start_ws(note=note)

    def _start_ble(self, note: str = "") -> None:
        with self._lock:
            if self._stop_flag:
                return
            addr = (self.cfg.data.ble_address or "").strip().upper()
            if not addr:
                self._start_ws(note="未配置蓝牙设备地址")
                return
            self.source = SOURCE_BLE
            c = BleClient(addr, self.cfg.data.ble_device_name or "",
                          on_message=self._on_message, on_state=self._on_state,
                          connect_timeout=self.cfg.data.ble_connect_timeout,
                          reconnect_min=min(1.0, max(0.5, self.cfg.data.reconnect_min_seconds)),
                          reconnect_max=min(4.0, max(1.0, self.cfg.data.reconnect_max_seconds)))
            self.client = c
        log.info("starting BLE client %s", addr)
        c.start()
        if note:
            self.engine.post_message(note)

    def _start_ws(self, note: str = "") -> None:
        with self._lock:
            if self._stop_flag:
                return
            url = self.cfg.data.ws_url
            if self.cfg.data.hrm_manage_process:
                self._ensure_managed_hrm()
            self.source = SOURCE_WS
            self._ws_started_mono = time.monotonic()
            self._ws_last_heartbeat_mono = 0.0
            c = WsClient(url, self._on_message, self._on_state,
                         self.cfg.data.reconnect_min_seconds, self.cfg.data.reconnect_max_seconds)
            self.client = c
        log.info("starting WS client %s", url)
        c.start()
        if note:
            self.engine.post_message(note)

    # ---------------- 托管 HeartRateMonitor 进程 ----------------
    def _managed_exe(self) -> Path:
        p = (self.cfg.data.hrm_exe_path or "").strip()
        return Path(p) if p else default_hrm_exe()

    def _ensure_managed_hrm(self) -> None:
        if is_hrm_running():
            return
        exe = self._managed_exe()
        if not exe.exists():
            self.db.add_connection_log("hrm_manage_fail", f"未找到 {exe}")
            return
        try:
            flags = 0
            if sys.platform == "win32":
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            self._hrm_proc = subprocess.Popen([str(exe)], cwd=str(exe.parent),
                                              creationflags=flags, close_fds=True)
            log.info("managed HeartRateMonitor started pid=%s", self._hrm_proc.pid)
            self.db.add_connection_log("hrm_managed_start", str(exe))
        except Exception as exc:  # noqa: BLE001
            log.exception("managed HRM start failed")
            self.db.add_connection_log("hrm_manage_fail", str(exc))

    def _stop_managed_hrm(self) -> None:
        proc = self._hrm_proc
        self._hrm_proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                # 结束其进程树（PyInstaller 可能有两个进程）
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=5, creationflags=flags)
                self.db.add_connection_log("hrm_managed_stop", f"pid={proc.pid}")
        except Exception:  # noqa: BLE001
            log.exception("managed HRM stop failed")


def _port_open_later(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        return _port_open(host, port)
    except Exception:  # noqa: BLE001
        return False
