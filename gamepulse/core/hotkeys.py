"""全局快捷键管理（基于 keyboard 库的底层键盘钩子）。

- 支持单键（f1、a）、组合键（ctrl+shift+k、alt+f4 等）
- 游戏全屏时同样生效（Windows 低级键盘钩子；若目标游戏以管理员身份运行，
  GamePulse 也需以管理员身份运行才能接收到按键）
- 回调在钩子线程中执行，只做时间戳捕获 + 非阻塞入队，不阻塞键盘与采集
- 允许部分热键注册失败（例如与系统保留键冲突），错误会被收集返回给界面
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

log = logging.getLogger(__name__)

_MOD_ORDER = ["ctrl", "alt", "shift", "windows"]


def normalize_hotkey(hotkey: str) -> str:
    if not hotkey:
        return ""
    parts = [p.strip().lower() for p in hotkey.replace(" ", "").split("+") if p.strip()]
    parts = ["windows" if p in ("win", "super", "meta") else p for p in parts]
    mods = sorted([p for p in parts if p in _MOD_ORDER], key=_MOD_ORDER.index)
    keys = [p for p in parts if p not in _MOD_ORDER]
    # 去重保序
    seen = []
    for p in mods + keys:
        if p not in seen:
            seen.append(p)
    return "+".join(seen)


def is_valid_hotkey(hotkey: str) -> tuple[bool, str]:
    hk = normalize_hotkey(hotkey)
    if not hk:
        return False, "快捷键为空"
    if hk in _MOD_ORDER:
        return False, "只有修饰键，需要再加一个主键"
    try:
        import keyboard
        keyboard.parse_hotkey(hk)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"无法识别的按键: {exc}"


def find_conflicts(event_types: list[dict]) -> dict[int, int]:
    """返回 {event_type_id: 冲突对象 id}，仅统计已启用且有热键的事件。"""
    seen: dict[str, int] = {}
    conflicts: dict[int, int] = {}
    for et in event_types:
        if not et.get("enabled"):
            continue
        hk = normalize_hotkey(et.get("hotkey") or "")
        if not hk:
            continue
        eid = et.get("id")
        if hk in seen:
            conflicts[eid] = seen[hk]
        else:
            seen[hk] = eid
    return conflicts


class HotkeyManager:
    def __init__(self, on_trigger: Callable[[dict], None]):
        self.on_trigger = on_trigger
        self._handles: list = []
        self._lock = threading.Lock()
        self.errors: list[str] = []
        self.registered: dict[int, str] = {}
        try:
            import keyboard  # noqa: F401
            self.available = True
        except Exception as exc:  # noqa: BLE001
            log.warning("keyboard library unavailable: %s", exc)
            self.available = False

    def unregister_all(self) -> None:
        with self._lock:
            if self.available:
                for h in self._handles:
                    try:
                        import keyboard
                        keyboard.remove_hotkey(h)
                    except Exception:  # noqa: BLE001
                        pass
            self._handles = []
            self.registered = {}

    def register_all(self, event_types: list[dict]) -> list[str]:
        """按配置重新注册全部热键，返回错误列表（可供界面提示）。"""
        self.unregister_all()
        self.errors = []
        if not self.available:
            self.errors.append("keyboard 库不可用")
            return self.errors
        import keyboard
        conflicts = find_conflicts(event_types)
        with self._lock:
            for et in event_types:
                if not et.get("enabled"):
                    continue
                hk = normalize_hotkey(et.get("hotkey") or "")
                if not hk:
                    continue
                if et.get("id") in conflicts:
                    self.errors.append(f"快捷键冲突：{et.get('name')} 的 {hk} 与其他事件重复，已跳过")
                    continue
                ok, msg = is_valid_hotkey(hk)
                if not ok:
                    self.errors.append(f"{et.get('name')}: {msg}")
                    continue
                et_copy = dict(et)
                try:
                    handle = keyboard.add_hotkey(
                        hk, lambda _et=et_copy: self._safe_trigger(_et),
                        suppress=False, trigger_on_release=False)
                    self._handles.append(handle)
                    self.registered[et.get("id")] = hk
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"{et.get('name')} ({hk}) 注册失败: {exc}")
        if self.errors:
            log.warning("hotkey registration issues: %s", self.errors)
        return list(self.errors)

    def _safe_trigger(self, et: dict) -> None:
        try:
            self.on_trigger(et)
        except Exception:  # noqa: BLE001
            log.exception("hotkey trigger callback error")

    @staticmethod
    def capture_hotkey(timeout: float = 10.0) -> Optional[str]:
        """阻塞读取用户按下的下一个热键组合（应在后台线程调用）。"""
        try:
            import keyboard
            hk = keyboard.read_hotkey(suppress=False)
            return normalize_hotkey(hk)
        except Exception as exc:  # noqa: BLE001
            log.warning("capture hotkey failed: %s", exc)
            return None
