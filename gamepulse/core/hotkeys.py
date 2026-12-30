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
import time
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


def find_special_conflicts(event_types: list[dict],
                            special_hotkeys: Optional[dict[str, str]] = None) -> list[str]:
    """返回事件快捷键与录像同步快捷键冲突的说明文字。"""
    specials: dict[str, str] = {}
    labels = {"anchor": "同步锚点", "calibrate": "回放校准"}
    for name, raw in (special_hotkeys or {}).items():
        hk = normalize_hotkey(raw or "")
        if hk:
            specials[hk] = labels.get(name, name)
    msgs: list[str] = []
    for et in event_types:
        if not et.get("enabled"):
            continue
        hk = normalize_hotkey(et.get("hotkey") or "")
        if hk and hk in specials:
            msgs.append(
                f"事件「{et.get('name')}」的 {hk.upper()} 与{specials[hk]}快捷键冲突，该事件不会注册")
    return msgs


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
    def __init__(self, on_trigger: Callable[[dict], None],
                 on_special: Optional[Callable[[str, int, float], None]] = None):
        self.on_trigger = on_trigger
        self.on_special = on_special
        self._handles: list = []
        self._special_cleanups: list[tuple[Callable, Callable]] = []
        self._lock = threading.Lock()
        self.errors: list[str] = []
        self.registered: dict[int, str] = {}
        self.special_registered: dict[str, str] = {}
        try:
            import keyboard  # noqa: F401
            self.available = True
        except Exception as exc:  # noqa: BLE001
            log.warning("keyboard library unavailable: %s", exc)
            self.available = False

    def unregister_all(self) -> None:
        with self._lock:
            if self.available:
                try:
                    import keyboard
                except Exception:  # noqa: BLE001
                    keyboard = None
                for h in self._handles:
                    if keyboard is None:
                        break
                    try:
                        keyboard.remove_hotkey(h)
                    except Exception:  # noqa: BLE001
                        pass
                for main_handle, release_remover in self._special_cleanups:
                    if keyboard is not None:
                        try:
                            keyboard.remove_hotkey(main_handle)
                        except Exception:  # noqa: BLE001
                            pass
                    try:
                        release_remover()
                    except Exception:  # noqa: BLE001
                        pass
            self._handles = []
            self._special_cleanups = []
            self.registered = {}
            self.special_registered = {}

    def register_all(self, event_types: list[dict],
                     special_hotkeys: Optional[dict[str, str]] = None) -> list[str]:
        """按配置重新注册全部热键，返回错误列表（可供界面提示）。

        special_hotkeys: {名称: 热键}，使用边沿触发（长按只在首次按下触发一次），
        与事件快捷键冲突时跳过事件并报告错误，保证同步快捷键可用。
        """
        self.unregister_all()
        self.errors = []
        if not self.available:
            self.errors.append("keyboard 库不可用")
            return self.errors
        import keyboard

        specials: dict[str, str] = {}
        for name, raw in (special_hotkeys or {}).items():
            hk = normalize_hotkey(raw or "")
            if not hk:
                continue
            ok, msg = is_valid_hotkey(hk)
            if not ok:
                self.errors.append(f"录像同步快捷键 {name}: {msg}")
                continue
            if hk in specials.values():
                self.errors.append(f"录像同步快捷键冲突：{name} 的 {hk} 与其他同步快捷键重复，已跳过")
                continue
            specials[name] = hk

        blocked_event_ids: set = set()
        if specials:
            used = set(specials.values())
            for et in event_types:
                if not et.get("enabled"):
                    continue
                hk = normalize_hotkey(et.get("hotkey") or "")
                if hk and hk in used:
                    blocked_event_ids.add(et.get("id"))
                    self.errors.append(
                        f"快捷键冲突：事件「{et.get('name')}」的 {hk.upper()} 与录像同步快捷键重复，已跳过该事件")

        conflicts = find_conflicts(event_types)
        with self._lock:
            for et in event_types:
                if not et.get("enabled") or et.get("id") in blocked_event_ids:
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
            for name, hk in specials.items():
                try:
                    self._register_special(name, hk)
                    self.special_registered[name] = hk
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"录像同步快捷键 {name} ({hk}) 注册失败: {exc}")
        if self.errors:
            log.warning("hotkey registration issues: %s", self.errors)
        return list(self.errors)

    def _register_special(self, name: str, hk: str) -> None:
        """注册边沿触发的特殊热键：长按不重复触发，松开主键后重新允许。"""
        import keyboard
        held = {"down": False}

        def on_down() -> None:
            if held["down"]:
                return
            held["down"] = True
            self._safe_special(name)

        def on_release(_event=None) -> None:
            held["down"] = False

        main_handle = keyboard.add_hotkey(
            hk, on_down, suppress=False, trigger_on_release=False)
        main_key = hk.split("+")[-1]
        try:
            release_remover = keyboard.on_release_key(main_key, on_release, suppress=False)
        except Exception:
            # 释放监听失败时回退为仅主热键，避免注册中断
            try:
                keyboard.remove_hotkey(main_handle)
            except Exception:  # noqa: BLE001
                pass
            raise
        self._special_cleanups.append((main_handle, release_remover))

    def _safe_special(self, name: str) -> None:
        mono_ns = time.monotonic_ns()
        utc = time.time()
        if self.on_special is None:
            return
        try:
            self.on_special(name, mono_ns, utc)
        except Exception:  # noqa: BLE001
            log.exception("special hotkey callback error: %s", name)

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
