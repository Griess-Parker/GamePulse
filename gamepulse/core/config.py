"""应用设置（data/config.json）。"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, fields
from typing import Any

from .. import paths

log = logging.getLogger(__name__)


@dataclass
class AppConfig:
    ws_url: str = "ws://127.0.0.1:8001"
    auto_connect: bool = True
    reconnect_min_seconds: float = 1.0
    reconnect_max_seconds: float = 10.0
    baseline_seconds: int = 180          # 赛前基线默认时长，0 表示跳过
    recovery_seconds: int = 180          # 赛后恢复默认时长
    gap_threshold_ms: int = 3000         # 相邻有效采样间隔超过该值视为数据中断
    expected_interval_ms: int = 1000     # 用于计算缺失比例的名义采样间隔
    audio_device: str = ""               # 空字符串 = 系统默认输出设备
    audio_buffer_ms: int = 40            # 低延迟音频缓冲
    sound_test_seconds: int = 5          # 音效录制测试引导秒数
    max_import_file_mb: int = 20
    locale: str = "zh_CN"
    active_profile_id: int = 0            # 当前使用的游戏配置
    # ---- 心率数据源 ----
    source_mode: str = "auto"             # auto | ble | ws
    ble_address: str = ""                # 在“软件设置 → 扫描蓝牙设备”中选择后保存
    ble_device_name: str = ""
    ble_connect_timeout: float = 8.0
    ble_fallback_ws: bool = True          # 蓝牙不可用时回退 HeartRateMonitor WebSocket
    hrm_manage_process: bool = False      # WS 模式下由 GamePulse 自动启动/关闭 HeartRateMonitor.exe
    hrm_exe_path: str = ""                # 留空 = 项目上级目录 HeartRateMonitor.exe
    # ---- 管理员权限与快捷键 ----
    run_as_admin: bool = True             # 启动时自动请求管理员权限（全屏/管理员游戏下全局快捷键需要）
    # ---- 多场对比 ----
    compare_threshold_bpm: int = 140       # 对比指标“高于阈值持续时间”的心率阈值
    # ---- 录像同步（Steam 时间轴锚点） ----
    sync_anchor_hotkey: str = "f11"        # 记录阶段创建同步锚点（旁听不拦截，Steam 仍收到 F11）
    sync_calibrate_hotkey: str = "ctrl+f11"  # 回放阶段校准快捷键（避免向 Steam 添加新标记）
    sync_missing_after_ms: int = 3000      # 回放时最近有效采样超过该时长即显示“数据缺失”
    sync_countdown_seconds: int = 5          # 点击开始播放后悬浮窗绿色倒计时秒数（0 = 立即开始）
    sync_anchor_sound_enabled: bool = True   # 创建锚点时播放提示音
    sync_anchor_sound_path: str = "anchor.wav"
    sync_anchor_volume: float = 0.8
    # ---- 心率悬浮窗 ----
    overlay_enabled: bool = False
    overlay_locked: bool = False          # 锁定后鼠标点击穿透、不可拖动
    overlay_x: int = -1                   # -1 = 自动放到屏幕右上角
    overlay_y: int = -1
    overlay_font_size: int = 30           # 像素（px），14~96
    overlay_color: str = "#ff5252"
    overlay_opacity: float = 0.85         # 0.2 ~ 1.0
    overlay_format: str = "❤ {bpm}"       # 可用占位符：{bpm} {phase} {time} {game}
    overlay_show_extra: bool = True       # 第二行显示状态说明（可关闭）
    overlay_extra_mode: str = "text"      # text=文字说明（阶段·时间·游戏）；icon=简化图标（图标+时间，赛前/赛后为倒计时）


class ConfigStore:
    def __init__(self, path=None):
        self.path = path or paths.CONFIG_PATH
        self._lock = threading.Lock()
        self._data = AppConfig()
        self.load()

    def load(self) -> AppConfig:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                known = {f.name for f in fields(AppConfig)}
                merged = {k: v for k, v in raw.items() if k in known}
                base = asdict(AppConfig())
                base.update(merged)
                self._data = AppConfig(**base)
            except Exception as exc:  # noqa: BLE001
                log.warning("config load failed, using defaults: %s", exc)
                backup = self.path.with_suffix(".broken.json")
                try:
                    self.path.replace(backup)
                except Exception:  # noqa: BLE001
                    pass
                self._data = AppConfig()
        return self._data

    def save(self) -> None:
        with self._lock:
            paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self._data), ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self.path)

    @property
    def data(self) -> AppConfig:
        return self._data

    def update(self, **kwargs: Any) -> AppConfig:
        for k, v in kwargs.items():
            if hasattr(self._data, k):
                cur = getattr(self._data, k)
                try:
                    if isinstance(cur, bool):
                        v = bool(v)
                    elif isinstance(cur, int) and not isinstance(v, bool):
                        v = int(v)
                    elif isinstance(cur, float):
                        v = float(v)
                    else:
                        v = str(v)
                except (TypeError, ValueError):
                    continue
                setattr(self._data, k, v)
        self.save()
        return self._data
