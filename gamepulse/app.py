"""应用控制器：组装各模块、连接信号、提供页面调用的统一入口。"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import time

from . import paths
from .core.audio import AudioEngine, ensure_default_sounds
from .core.config import ConfigStore
from .core.database import Database
from .core.engine import RecordEngine, fire_bound_event, fire_event
from .core.hotkeys import HotkeyManager
from .core.playback import PlaybackController
from .core.source_manager import SourceManager, SOURCE_BLE, SOURCE_WS, SOURCE_AUTO

log = logging.getLogger(__name__)


def is_admin() -> bool:
    """当前进程是否以管理员权限运行（Windows）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def setup_logging() -> None:
    paths.ensure_dirs()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        fh = logging.handlers.RotatingFileHandler(
            paths.LOG_DIR / "gamepulse.log", maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:  # noqa: BLE001
        pass
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)


class AppController:
    def __init__(self):
        setup_logging()
        paths.ensure_dirs()
        ensure_default_sounds()
        self.cfg = ConfigStore()
        self.db = Database()
        self.audio = AudioEngine(self.cfg.data.audio_device, self.cfg.data.audio_buffer_ms)
        try:
            self.audio.warmup()
        except Exception:  # noqa: BLE001
            log.exception("audio warmup failed (non-fatal)")
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()
        self.source = SourceManager(self.cfg, self.engine, self.db)
        self.playback = PlaybackController(self.db, self.cfg)
        self.hotkeys = HotkeyManager(self._on_hotkey, self._on_special_hotkey)
        self._subscribers: dict[str, list] = {}
        self.main_window = None
        self.overlay = None
        self._admin = is_admin()
        if sys.platform == "win32" and not self._admin:
            self.engine.post_message("当前为普通权限：若游戏以管理员身份运行，全屏下快捷键可能无法触发（可在“软件设置”中提权重启）")
        # 校验 active_profile_id
        pid = int(self.cfg.data.active_profile_id or 0)
        if not self.db.get_profile(pid):
            dp = self.db.get_default_profile()
            pid = int(dp["id"]) if dp else 0
            self.cfg.update(active_profile_id=pid)
        self.refresh_hotkeys()
        log.info("app initialized, data dir=%s", paths.DATA_DIR)

    # ---------------- 事件通知 ----------------
    def subscribe(self, topic: str, cb) -> None:
        self._subscribers.setdefault(topic, []).append(cb)

    def emit_change(self, topic: str, **kw) -> None:
        for cb in list(self._subscribers.get(topic, [])):
            try:
                cb(**kw)
            except Exception:  # noqa: BLE001
                log.exception("subscriber error topic=%s", topic)
        for cb in list(self._subscribers.get("*", [])):
            try:
                cb(topic, **kw)
            except Exception:  # noqa: BLE001
                log.exception("wildcard subscriber error")

    # ---------------- 配置 / 配置模板 ----------------
    def active_profile_id(self) -> int:
        return int(self.cfg.data.active_profile_id or 0)

    def set_active_profile(self, pid: int) -> None:
        if not self.db.get_profile(pid):
            return
        self.cfg.update(active_profile_id=int(pid))
        errors = self.refresh_hotkeys()
        self.engine.post_message("已切换游戏配置（快捷键已更新）" if not errors else
                                 "已切换游戏配置；" + "；".join(errors))
        self.emit_change("profile_active")

    def refresh_hotkeys(self) -> list[str]:
        pid = self.active_profile_id()
        try:
            ets = self.db.list_event_types(pid)
        except Exception:  # noqa: BLE001
            ets = []
        specials = {
            "anchor": self.cfg.data.sync_anchor_hotkey or "f10",
            "calibrate": self.cfg.data.sync_calibrate_hotkey or "ctrl+f10",
        }
        return self.hotkeys.register_all(ets, specials)

    def _on_hotkey(self, et: dict) -> None:
        if (et.get("bind_function") or "") in ("match_start", "match_end"):
            fire_bound_event(self.engine, self.audio, et, "hotkey")
        else:
            fire_event(self.engine, self.audio, et, "hotkey")

    def _on_special_hotkey(self, name: str, mono_ns: int, utc: float) -> None:
        """键盘钩子线程回调：保持极简，不做界面操作。"""
        if name == "anchor":
            self.request_anchor(mono_ns, utc, source="hotkey")
        elif name == "calibrate":
            if self.playback.calibrate():
                log.info("playback calibrated by hotkey")
        else:
            log.warning("unknown special hotkey: %s", name)

    def request_anchor(self, mono_ns: int | None = None, utc: float | None = None,
                       source: str = "hotkey") -> bool:
        """创建同步锚点的统一入口（全局快捷键 / 首页按钮）。"""
        if mono_ns is None:
            mono_ns = time.monotonic_ns()
        if utc is None:
            utc = time.time()
        if self.playback.is_engaged():
            self.engine.post_message("当前处于回放模式，未创建同步锚点；请先停止回放（记录阶段按快捷键创建锚点）")
            log.info("anchor ignored while playback engaged")
            return False
        if self.engine.has_active_session():
            c = self.cfg.data
            path = (c.sync_anchor_sound_path or "").strip()
            if c.sync_anchor_sound_enabled and path:
                try:
                    self.audio.play(path, float(c.sync_anchor_volume or 0.8))
                except Exception:  # noqa: BLE001
                    log.exception("anchor sound play failed")
        # 空闲会话由引擎给出“未开始心率会话”提示
        self.engine.post_anchor_request(mono_ns, utc, source=source)
        return True

    def fire_manual(self, et: dict) -> None:
        fire_event(self.engine, self.audio, et, "manual")

    # ---------------- 心率数据源（BLE / WebSocket） ----------------
    def ws_running(self) -> bool:
        return self.source.running()

    def current_source(self) -> str | None:
        return self.source.current_source()

    def source_label(self) -> str:
        s = self.current_source()
        if s == SOURCE_BLE:
            return "蓝牙"
        if s == SOURCE_WS:
            return "WS"
        mode = (self.cfg.data.source_mode or "auto").lower()
        return {"ble": "蓝牙", "ws": "WS"}.get(mode, "数据源")

    def source_mode(self) -> str:
        return (self.cfg.data.source_mode or "auto").lower()

    def set_source_mode(self, mode: str, restart: bool = True) -> None:
        mode = (mode or "auto").lower()
        if mode not in (SOURCE_AUTO, SOURCE_BLE, SOURCE_WS):
            mode = SOURCE_AUTO
        self.cfg.update(source_mode=mode)
        if restart:
            self.source.start(mode)
        self.emit_change("source")

    def connect_ws(self, url: str | None = None, restart: bool = False) -> None:
        """保留旧接口名：按当前数据源模式启动（可同时更新 WS 地址）。"""
        if url is not None:
            url = url.strip()
            if url and url != self.cfg.data.ws_url:
                self.cfg.update(ws_url=url)
        self.source.start()

    def apply_source_settings(self) -> None:
        self.source.start()
        self.emit_change("source")

    def disconnect_ws(self) -> None:
        self.source.stop()

    def startup_auto_connect(self) -> None:
        if self.cfg.data.auto_connect:
            self.source.start()

    # ---------------- 管理员权限 ----------------
    def is_elevated(self) -> bool:
        return is_admin()

    def elevate_now(self) -> bool:
        """以管理员身份重新启动 GamePulse（UAC 提权）。返回是否成功发起。"""
        if sys.platform != "win32":
            return False
        if self.is_elevated():
            return False
        try:
            import ctypes
            import subprocess
            if paths.FROZEN:
                params = subprocess.list2cmdline(sys.argv[1:])
                cwd = str(paths.EXE_DIR)
            else:
                main_py = str(paths.APP_DIR / "main.py")
                params = f'"{main_py}"'
                cwd = str(paths.APP_DIR)
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas",
                                                     sys.executable, params, cwd, 1)
            return int(rc) > 32
        except Exception:  # noqa: BLE001
            log.exception("elevate failed")
            return False

    # ---------------- 心率悬浮窗 ----------------
    def ensure_overlay(self):
        if self.overlay is None:
            try:
                from PySide6.QtWidgets import QApplication
                if QApplication.instance() is None:
                    return None
                from .ui.overlay import HeartRateOverlay
                self.overlay = HeartRateOverlay(self)
                self.overlay.apply_config()
                if self.cfg.data.overlay_enabled:
                    self.overlay.show()
            except Exception:  # noqa: BLE001
                log.exception("create overlay failed")
                self.overlay = None
        return self.overlay

    def set_overlay_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.cfg.update(overlay_enabled=enabled)
        ov = self.ensure_overlay()
        if ov is not None:
            ov.apply_config()
            ov.setVisible(enabled)
        self.emit_change("overlay")

    def apply_overlay_settings(self) -> None:
        ov = self.ensure_overlay()
        if ov is not None:
            ov.apply_config()
            ov.setVisible(bool(self.cfg.data.overlay_enabled))
        self.emit_change("overlay")

    # ---------------- 页面导航 ----------------
    def goto(self, key: str, **kw) -> None:
        if self.main_window is not None:
            self.main_window.navigate(key, **kw)

    def open_review(self, sid: str, match_id: Optional[str] = None) -> None:
        if self.main_window is not None:
            self.main_window.navigate("review", session_id=sid, match_id=match_id)

    # ---------------- 关闭 ----------------
    def shutdown(self) -> None:
        log.info("shutting down")
        try:
            if self.overlay is not None:
                self.overlay.hide()
                self.overlay.close()
                self.overlay = None
        except Exception:  # noqa: BLE001
            pass
        try:
            self.source.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.hotkeys.unregister_all()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.engine.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.audio.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.05)
