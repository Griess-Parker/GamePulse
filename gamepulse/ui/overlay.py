"""心率悬浮窗：无边框、置顶、半透明、可拖动、可锁定点击穿透。

用于无边框全屏 / 窗口化游戏时实时查看心率（独占全屏需要游戏切到无边框或窗口化，
这一点与原 HeartRateMonitor 悬浮窗一致；置顶窗口无法覆盖独占全屏 DirectX 画面）。
"""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from . import theme

PHASE_SHORT = {
    "idle": "",
    "baseline": "赛前基线",
    "gaming": "游戏中",
    "paused": "已暂停",
    "recovery": "赛后恢复",
}


def _fmt_time(ms: int) -> str:
    ms = int(ms or 0)
    sign = "-" if ms < 0 else ""
    total = abs(ms) // 1000
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m:02d}:{s:02d}"


class HeartRateOverlay(QWidget):
    def __init__(self, app):
        super().__init__(None)
        self.app = app
        self._bpm = None
        self._phase = "idle"
        self._elapsed_ms = 0
        self._game = ""
        self._source = "live"
        self._missing_reason = ""
        self._last_main_text = None
        self._last_extra_text = None
        self._countdown_left = 0
        self._drag_offset: QPoint | None = None
        self._drag_moved = False
        self._locked = False
        self._font_size = 44
        self._color = "#ff5252"
        self._opacity = 0.85
        self._fmt = "❤ {bpm}"
        self._show_extra = True
        self._extra_mode = "text"
        self._baseline_rem_ms = 0
        self._recovery_rem_ms = 0
        self._content_size = (200, 84)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | \
            Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setWindowTitle("GamePulse 心率悬浮窗")
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(200)

    # ---------------- 字体（按像素，屏蔽高 DPI 下 pt 换算差异） ----------------
    def _main_font(self) -> QFont:
        f = QFont("Microsoft YaHei UI")
        f.setBold(True)
        f.setPixelSize(max(10, int(self._font_size)))
        return f

    def _extra_font(self) -> QFont:
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(max(9, int(round(self._font_size * 0.34))))
        return f

    def _padding(self) -> tuple[int, int]:
        """紧贴文字的内边距（随字号自适应），避免外框显得过大。"""
        pad_x = max(7, int(round(self._font_size * 0.28)))
        pad_y = max(3, int(round(self._font_size * 0.10)))
        return pad_x, pad_y

    # ---------------- 配置 ----------------
    def apply_config(self) -> None:
        c = self.app.cfg.data
        self._font_size = max(14, min(96, int(c.overlay_font_size)))
        self._color = c.overlay_color or "#ff5252"
        self._opacity = max(0.2, min(1.0, float(c.overlay_opacity)))
        self._fmt = c.overlay_format or "❤ {bpm}"
        self._show_extra = bool(c.overlay_show_extra)
        self._extra_mode = getattr(c, "overlay_extra_mode", "text") or "text"
        self.set_locked(bool(c.overlay_locked))
        self._reposition_if_needed()
        self._resize_to_content()
        self.update()

    def _reposition_if_needed(self) -> None:
        c = self.app.cfg.data
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else None
        x, y = int(c.overlay_x), int(c.overlay_y)
        w, h = self._content_size
        if x < 0 or y < 0 or geo is None:
            x = (geo.right() - w - 40) if geo else 100
            y = (geo.top() + 120) if geo else 100
            x = max(0, x)
        if geo is not None:
            x = min(max(x, geo.left()), geo.right() - w)
            y = min(max(y, geo.top()), geo.bottom() - h)
        self.move(x, y)

    # ---------------- 锁定 / 点击穿透 ----------------
    def set_locked(self, locked: bool) -> None:
        self._locked = bool(locked)
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                GWL_EXSTYLE = -20
                WS_EX_LAYERED = 0x00080000
                WS_EX_TRANSPARENT = 0x00000020
                WS_EX_NOACTIVATE = 0x08000000
                get_l = user32.GetWindowLongPtrW
                set_l = user32.SetWindowLongPtrW
                get_l.restype = ctypes.c_longlong
                get_l.argtypes = [ctypes.c_void_p, ctypes.c_int]
                set_l.restype = ctypes.c_longlong
                set_l.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
                ex = get_l(hwnd, GWL_EXSTYLE)
                if self._locked:
                    ex |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
                else:
                    ex &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
                    ex |= WS_EX_LAYERED
                set_l(hwnd, GWL_EXSTYLE, ex)
                SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x2, 0x1, 0x4, 0x10, 0x20
                user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
            except Exception:  # noqa: BLE001
                pass
        self.setCursor(Qt.CursorShape.ArrowCursor if self._locked else Qt.CursorShape.OpenHandCursor)
        self.update()

    # ---------------- 数据刷新 ----------------
    def _tick(self) -> None:
        if not self.isVisible():
            return
        pb = self.app.playback.snapshot()
        countdown_left = 0
        if pb.engaged:
            source = "replay"
            bpm = None if pb.missing else pb.bpm
            phase = pb.phase_label or "回放"
            elapsed = pb.elapsed_ms
            game = pb.game_name
            missing_reason = pb.missing_reason if pb.missing else ""
            if pb.countdown_remaining_ms > 0:
                countdown_left = (pb.countdown_remaining_ms + 999) // 1000
            baseline_rem_ms = 0
            recovery_rem_ms = 0
        else:
            source = "live"
            st = self.app.engine.snapshot()
            bpm = st.latest_bpm if st.latest_bpm is not None else None
            phase = st.phase
            elapsed = st.elapsed_ms
            game = st.game_name
            missing_reason = ""
            baseline_rem_ms = int(st.baseline_rem_ms or 0)
            recovery_rem_ms = int(st.recovery_rem_ms or 0)
        self._source = source
        self._bpm = bpm
        self._phase = phase
        self._elapsed_ms = elapsed
        self._game = game
        self._missing_reason = missing_reason
        self._countdown_left = countdown_left
        self._baseline_rem_ms = baseline_rem_ms
        self._recovery_rem_ms = recovery_rem_ms
        if countdown_left > 0:
            new_main = str(countdown_left)
        else:
            new_main = self._format_text(bpm, phase, elapsed, game)
        new_extra = self._extra_text()
        if new_main != self._last_main_text or new_extra != self._last_extra_text:
            self._last_main_text = new_main
            self._last_extra_text = new_extra
            self._resize_to_content()
            self.update()

    def _format_text(self, bpm, phase: str, elapsed_ms: int, game: str) -> str:
        text = self._fmt
        text = text.replace("{bpm}", str(bpm) if bpm is not None else "--")
        text = text.replace("{phase}", PHASE_SHORT.get(phase, phase))
        text = text.replace("{time}", _fmt_time(elapsed_ms))
        text = text.replace("{game}", game or "")
        return text

    def _extra_icon_text(self) -> str:
        """简化图标模式：只显示图标 + 时间；赛前/赛后显示倒计时。"""
        if self._source == "replay":
            if self._countdown_left > 0:
                return f"⏳ {self._countdown_left}"
            phase = self._phase or ""
            icon = "⏸" if "已暂停" in phase else ("■" if "失效" in phase else "▶")
            text = f"{icon} {_fmt_time(self._elapsed_ms)}"
            if self._bpm is None:
                text += " · 数据缺失"
            return text
        if self._phase == "baseline":
            return f"⏳ {_fmt_time(self._baseline_rem_ms)}"
        if self._phase == "gaming":
            return f"▶ {_fmt_time(self._elapsed_ms)}"
        if self._phase == "paused":
            return f"⏸ {_fmt_time(self._elapsed_ms)}"
        if self._phase == "recovery":
            return f"⏳ {_fmt_time(self._recovery_rem_ms)}"
        return ""

    def _extra_text(self) -> str:
        if not self._show_extra:
            return ""
        if self._extra_mode == "icon":
            return self._extra_icon_text()
        if self._source == "replay":
            if self._countdown_left > 0:
                return "回放倒计时 · 准备播放录像"
            parts = [self._phase]
            if self._bpm is None:
                parts.append("数据缺失")
            parts.append(_fmt_time(self._elapsed_ms))
            if self._game:
                parts.append(self._game)
            return " · ".join(p for p in parts if p)
        # 空闲时不再显示任何第二行文字（避免 “GamePulse · 未开始记录” 把边框撑大）
        if self._phase == "idle":
            return ""
        phase = PHASE_SHORT.get(self._phase, self._phase)
        t = _fmt_time(self._elapsed_ms)
        parts = [p for p in (phase, t, self._game) if p]
        return " · ".join(parts)

    def _resize_to_content(self) -> None:
        main_font = self._main_font()
        fm = QFontMetrics(main_font)
        text = self._last_main_text if self._last_main_text is not None else \
            self._fmt.replace("{bpm}", "--")
        w = fm.horizontalAdvance(text)
        h = fm.height()
        extra = self._last_extra_text if self._last_extra_text is not None else self._extra_text()
        ex_h = 0
        if extra:
            ex_font = self._extra_font()
            ex_fm = QFontMetrics(ex_font)
            w = max(w, ex_fm.horizontalAdvance(extra))
            ex_h = ex_fm.height() + 2
        pad_x, pad_y = self._padding()
        self._content_size = (max(40, w + pad_x * 2), h + ex_h + pad_y * 2)
        self.setFixedSize(*self._content_size)

    # ---------------- 绘制 ----------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        path = QPainterPath()
        radius = min(16.0, rect.height() / 2.0)
        path.addRoundedRect(rect, radius, radius)
        bg = QColor(15, 20, 26)
        bg.setAlphaF(self._opacity)
        p.fillPath(path, bg)
        border = QColor(self._color)
        if not border.isValid():
            border = QColor("#ff5252")
        border.setAlphaF(min(1.0, self._opacity + 0.1))
        p.setPen(QPen(border, 1.8))
        p.drawPath(path)

        main_font = self._main_font()
        p.setFont(main_font)
        if self._countdown_left > 0:
            main_color = QColor(theme.GREEN)
        else:
            main_color = QColor(self._color if self._bpm is not None else "#8b9bb0")
        p.setPen(main_color)
        if self._last_main_text is None:
            self._tick()
        text = self._last_main_text if self._last_main_text is not None else \
            self._format_text(self._bpm, self._phase, self._elapsed_ms, self._game)
        fm = QFontMetrics(main_font)
        pad_x, pad_y = self._padding()
        main_rect = self.rect().adjusted(pad_x, pad_y, -pad_x, -pad_y)
        extra = self._extra_text()
        if extra:
            ex_font = self._extra_font()
            ex_fm = QFontMetrics(ex_font)
            main_h = fm.height()
            p.drawText(main_rect.adjusted(0, 0, 0, -(ex_fm.height() + 2)),
                       Qt.AlignmentFlag.AlignCenter, text)
            p.setFont(ex_font)
            p.setPen(QColor(theme.MUTED))
            p.drawText(main_rect.adjusted(0, main_h, 0, 0),
                       Qt.AlignmentFlag.AlignCenter, extra)
        else:
            p.drawText(main_rect, Qt.AlignmentFlag.AlignCenter, text)
        p.end()

    # ---------------- 鼠标拖动 / 右键菜单 ----------------
    def mousePressEvent(self, event) -> None:
        if self._locked:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and not self._locked:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._drag_moved = True
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if not self._locked else Qt.CursorShape.ArrowCursor)
            if self._drag_moved:
                self.app.cfg.update(overlay_x=int(self.x()), overlay_y=int(self.y()))
            event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        if not self._locked:
            self._show_menu(event.globalPosition().toPoint())
            event.accept()

    def _show_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        act_lock = menu.addAction("锁定悬浮窗（点击穿透）")
        act_hide = menu.addAction("隐藏悬浮窗")
        act_reset = menu.addAction("重置位置")
        chosen = menu.exec(pos)
        if chosen is act_lock:
            self.app.cfg.update(overlay_locked=True)
            self.set_locked(True)
            self.app.emit_change("overlay")
        elif chosen is act_hide:
            self.app.set_overlay_enabled(False)
        elif chosen is act_reset:
            self.app.cfg.update(overlay_x=-1, overlay_y=-1)
            self._reposition_if_needed()
            self.app.emit_change("overlay")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.apply_config()
        self._tick()
        # 确保置顶与锁定样式生效
        if sys.platform == "win32":
            QTimer.singleShot(0, lambda: self.set_locked(self._locked))
