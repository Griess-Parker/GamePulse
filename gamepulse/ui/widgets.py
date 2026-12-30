"""通用界面组件：卡片、统计块、状态标签、心率图表。"""
from __future__ import annotations

import bisect
from typing import Optional

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import theme

pg.setConfigOptions(antialias=True, background=theme.BG, foreground="#c9d4e3")


# ---------------------------------------------------------------- 格式化工具
def fmt_duration(ms_or_s: Optional[float], is_ms: bool = True) -> str:
    if ms_or_s is None:
        return "--:--"
    total = int((ms_or_s or 0) / 1000) if is_ms else int(ms_or_s or 0)
    if total < 0:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_elapsed_s(seconds: float) -> str:
    return fmt_duration(seconds, is_ms=False)


def fmt_num(v, digits: int = 1, suffix: str = "") -> str:
    if v is None:
        return "--"
    if digits == 0:
        return f"{int(round(v))}{suffix}"
    return f"{float(v):.{digits}f}{suffix}"


# ---------------------------------------------------------------- 基础组件
class Card(QFrame):
    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(16, 14, 16, 14)
        self.vbox.setSpacing(10)
        self.title_label: Optional[QLabel] = None
        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("sectionTitle")
            self.vbox.addWidget(self.title_label)


class StatCard(QFrame):
    def __init__(self, title: str, value: str = "--", color: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(1)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("statValue")
        if color:
            self.value_label.setStyleSheet(f"color: {color};")
        self.title_label = QLabel(title)
        self.title_label.setObjectName("statLabel")
        lay.addWidget(self.value_label)
        lay.addWidget(self.title_label)
        self.setMinimumHeight(60)

    def set_value(self, text: str, color: Optional[str] = None) -> None:
        self.value_label.setText(text)
        # 默认中性色；仅在传入 color（异常/告警）时高亮
        self.value_label.setStyleSheet(f"color: {color};" if color else "")


class Pill(QLabel):
    def __init__(self, text: str = "", tone: str = "neutral", parent=None):
        super().__init__(text, parent)
        self.setObjectName("pill")
        self.set_tone(tone)

    def set(self, text: str, tone: str = "neutral") -> None:
        self.setText(text)
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        palette = {
            "neutral": ("#2a3646", "#c9d4e3"),
            "success": ("#1d5a3a", "#7cf0b0"),
            "info": ("#164a70", "#8fd6ff"),
            "warning": ("#6b4a12", "#ffd27a"),
            "danger": ("#6e2323", "#ff9a9a"),
            "purple": ("#44306b", "#d0b8ff"),
        }
        bg, fg = palette.get(tone, palette["neutral"])
        self.setStyleSheet(f"background: {bg}; color: {fg};")


def make_button(text: str, style: Optional[str] = None, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    if style:
        b.setObjectName(style)
    if tip:
        b.setToolTip(tip)
    return b


def hbox(*widgets, spacing: int = 8, stretch=None) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for x in widgets:
        if x is None:
            lay.addStretch(1)
        elif isinstance(x, int):
            lay.addSpacing(x)
        else:
            lay.addWidget(x, 1 if isinstance(widgets, tuple) and False else 0)
    return w


# ---------------------------------------------------------------- 时间轴
class TimeAxis(pg.AxisItem):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 禁止自动 SI 前缀（否则几千秒会被换算成 k 并造成刻度文字重复/错乱）
        self.enableAutoSIPrefix(False)

    def tickStrings(self, values, scale, spacing):
        out = []
        for v in values:
            neg = v < 0
            s = int(round(abs(v)))
            m, sec = divmod(s, 60)
            h, m = divmod(m, 60)
            txt = f"{m}:{sec:02d}" if h == 0 else f"{h}:{m:02d}:{sec:02d}"
            out.append(("-" + txt) if neg else txt)
        return out


class _ChartPlot(pg.PlotWidget):
    def __init__(self, chart, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._chart = chart

    def mousePressEvent(self, ev):
        self._chart._handle_press(ev)
        if self._chart._drag is None:
            super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._chart._drag is not None:
            self._chart._handle_drag_move(ev)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._chart._drag is not None:
            self._chart._handle_drag_release(ev)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)


class HeartRateChart(QWidget):
    """完整心率曲线：阶段切换、缺口断开、事件标记、悬停、缩放拖动、拖动事件、点击添加。"""
    eventClicked = Signal(str)
    eventMoved = Signal(str, float)      # event_id, new elapsed seconds
    chartClicked = Signal(float)         # elapsed seconds in current view

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.plot = _ChartPlot(self, axisItems={"bottom": TimeAxis("bottom")})
        lay.addWidget(self.plot)
        pi = self.plot.plotItem
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("bottom", "时间 (分:秒)", color=theme.MUTED)
        pi.setLabel("left", "心率 BPM", color=theme.MUTED)
        pi.setMouseEnabled(x=True, y=True)
        self.plot.setMinimumHeight(320)
        self.vb = pi.vb
        self.curve = pg.PlotCurveItem(pen=pg.mkPen(theme.ACCENT, width=2.2), connect="finite")
        pi.addItem(self.curve)
        self._dynamic: list = []
        self._events: list[dict] = []
        self._event_items: list[dict] = []
        self._valid_x: list[float] = []
        self._valid_bpm: list[int] = []
        self._valid_epoch: list[float] = []
        self._x_range = (0.0, 1.0)
        self._y_range = (60.0, 140.0)
        self._mode = "all"
        self._editable = False
        self._add_mode = False
        self._drag: Optional[dict] = None
        self._just_dragged = False
        self._phase_offsets: dict[str, tuple[float, float]] = {}

        self.vline = pg.InfiniteLine(angle=90, movable=False,
                                     pen=pg.mkPen("#9fb3c8", width=1, style=Qt.PenStyle.DashLine))
        self.vline.setVisible(False)
        pi.addItem(self.vline, ignoreBounds=True)
        self.hover_label = pg.TextItem(anchor=(0, 0), color=theme.TEXT,
                                       fill=pg.mkBrush(18, 25, 34, 235))
        self.hover_label.setZValue(50)
        self.hover_label.setVisible(False)
        pi.addItem(self.hover_label, ignoreBounds=True)
        self.plot.scene().sigMouseMoved.connect(self._on_hover)
        self.plot.scene().sigMouseClicked.connect(self._on_scene_clicked)

    # ---------- 外部接口 ----------
    def reset_view(self) -> None:
        self.vb.setXRange(self._x_range[0] - 1, self._x_range[1] + 1, padding=0)
        self.vb.setYRange(self._y_range[0], self._y_range[1], padding=0.02)

    def set_editable(self, enabled: bool) -> None:
        self._editable = enabled
        self._drag = None
        self.plot.setCursor(Qt.CursorShape.OpenHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def set_add_mode(self, enabled: bool) -> None:
        self._add_mode = enabled
        if enabled:
            self.plot.setCursor(Qt.CursorShape.CrossCursor)
        elif not self._editable:
            self.plot.setCursor(Qt.CursorShape.ArrowCursor)

    def select_event(self, event_id: Optional[str]) -> None:
        for it in self._event_items:
            sel = event_id is not None and it["ev"]["id"] == event_id
            w = 3.2 if sel else 1.6
            it["line"].setPen(pg.mkPen(it["color"], width=w))
            it["dot"].setSize(15 if sel else 10)

    def set_data(self, samples: list[dict], events: list[dict], mode: str = "all",
                 show_events: bool = True, session: Optional[dict] = None,
                 gap_threshold_ms: int = 3000, baseline_duration_ms: int = 0,
                 recovery_duration_ms: int = 0) -> None:
        self._mode = mode
        self._events = list(events or [])
        self._clear_dynamic()
        sess = session or {}
        dur_g = (sess.get("duration_ms") or 0) / 1000.0

        by_phase: dict[str, list[dict]] = {}
        for s in samples:
            if s.get("validity") == "valid" and s.get("bpm") is not None and s.get("elapsed_ms") is not None:
                by_phase.setdefault(s["phase"], []).append(s)
        for lst in by_phase.values():
            lst.sort(key=lambda r: r["elapsed_ms"])

        base_dur = max([s["elapsed_ms"] for s in by_phase.get("baseline", [])], default=0) / 1000.0
        if baseline_duration_ms:
            base_dur = max(base_dur, baseline_duration_ms / 1000.0)
        rec_dur = max([s["elapsed_ms"] for s in by_phase.get("recovery", [])], default=0) / 1000.0
        rec_dur = max(rec_dur, (recovery_duration_ms or 0) / 1000.0)

        if mode == "all":
            phases = [("baseline", -base_dur), ("gaming", 0.0), ("recovery", dur_g)]
        elif mode == "gaming":
            phases = [("gaming", 0.0)]
        elif mode == "baseline":
            phases = [("baseline", 0.0)]
        elif mode == "recovery":
            phases = [("recovery", 0.0)]
        elif mode == "gaming_recovery":
            phases = [("gaming", 0.0), ("recovery", dur_g)]
        elif mode == "baseline_recovery":
            # 赛前与赛后合并：基线位于 0 时刻左侧，恢复期从 0 开始
            phases = [("baseline", -base_dur), ("recovery", 0.0)]
        else:
            phases = [("gaming", 0.0)]

        self._phase_offsets = {ph: (off, 0.0) for ph, off in phases}
        xs: list[float] = []
        ys: list[float] = []
        valid_x: list[float] = []
        valid_bpm: list[int] = []
        valid_epoch: list[float] = []
        gap_regions: list[tuple[float, float]] = []
        thr_s = max(0.5, gap_threshold_ms / 1000.0)
        all_x: list[float] = []
        for idx, (phase, offset) in enumerate(phases):
            rows = by_phase.get(phase, [])
            if idx > 0 and xs:
                xs.append(float("nan"))
                ys.append(float("nan"))
            prev_x = None
            for r in rows:
                x = r["elapsed_ms"] / 1000.0 + offset
                y = float(r["bpm"])
                if prev_x is not None and (x - prev_x) > thr_s:
                    xs.append(float("nan"))
                    ys.append(float("nan"))
                    gap_regions.append((prev_x, x))
                xs.append(x)
                ys.append(y)
                valid_x.append(x)
                valid_bpm.append(int(y))
                valid_epoch.append(float(r["timestamp_epoch"]))
                all_x.append(x)
                prev_x = x

        self._valid_x = valid_x
        self._valid_bpm = valid_bpm
        self._valid_epoch = valid_epoch
        self.curve.setData(np.asarray(xs, dtype=float), np.asarray(ys, dtype=float))

        if all_x:
            xmin, xmax = min(all_x), max(all_x)
        else:
            xmin, xmax = phases[0][1], phases[-1][1] + max(dur_g, 30.0)
        if xmax - xmin < 5:
            xmax = xmin + 5
        self._x_range = (xmin, xmax)
        if valid_bpm:
            ymin, ymax = min(valid_bpm), max(valid_bpm)
            pad = max(8.0, (ymax - ymin) * 0.15)
            self._y_range = (max(20.0, ymin - pad), ymax + pad)
        else:
            self._y_range = (50.0, 150.0)

        # 阶段边界与缺口阴影
        if mode == "all":
            if "baseline" in self._phase_offsets and by_phase.get("baseline"):
                self._add_phase_line(-base_dur, "基线开始", theme.PURPLE)
            if by_phase.get("baseline") and by_phase.get("gaming"):
                self._add_phase_line(0.0, "游戏开始", theme.GREEN)
            if by_phase.get("gaming") and (by_phase.get("recovery") or mode == "all"):
                self._add_phase_line(dur_g, "游戏结束", theme.ACCENT)
            if by_phase.get("gaming"):
                self._add_region(0.0, dur_g, QColor(46, 204, 113, 16))
        elif mode == "gaming_recovery" and by_phase.get("gaming"):
            self._add_phase_line(dur_g, "恢复期开始", theme.ACCENT)
            self._add_region(0.0, dur_g, QColor(46, 204, 113, 16))
        if mode in ("all", "baseline") and by_phase.get("baseline") and mode == "baseline":
            self._add_region(0.0, base_dur, QColor(179, 136, 255, 16))
        if mode == "recovery" and by_phase.get("recovery"):
            self._add_region(0.0, max(rec_dur, 1.0), QColor(63, 182, 255, 16))
        if mode == "baseline_recovery":
            if by_phase.get("baseline"):
                self._add_region(-base_dur, 0.0, QColor(179, 136, 255, 16))
            if by_phase.get("recovery"):
                self._add_phase_line(0.0, "赛后恢复开始", theme.ACCENT)
                self._add_region(0.0, max(rec_dur, 1.0), QColor(63, 182, 255, 16))
        for a, b in gap_regions:
            self._add_region(a, b, QColor(140, 140, 140, 55))

        # 事件标记
        self._event_items = []
        if show_events and self._events and mode in ("all", "gaming", "gaming_recovery"):
            for ev in self._events:
                if ev.get("elapsed_ms") is None:
                    continue
                x = (ev["elapsed_ms"] or 0) / 1000.0
                if x < xmin - 1 or x > xmax + 1:
                    continue
                color = ev.get("color_snapshot") or theme.ACCENT
                y = self._nearest_bpm_at_x(x) or (sum(valid_bpm) / len(valid_bpm) if valid_bpm else 100)
                line = pg.InfiniteLine(pos=x, angle=90, movable=False,
                                       pen=pg.mkPen(color, width=1.6))
                line.setZValue(20)
                self.plot.addItem(line)
                dot = pg.ScatterPlotItem([x], [y], symbol="o", size=10,
                                         brush=pg.mkBrush(color), pen=pg.mkPen("#0f141a", width=1.5))
                dot.setZValue(21)
                self.plot.addItem(dot)
                self._dynamic.extend([line, dot])
                self._event_items.append({"ev": ev, "line": line, "dot": dot, "color": color, "y": y})

        self.reset_view()

    def _add_phase_line(self, x: float, text: str, color: str) -> None:
        line = pg.InfiniteLine(pos=x, angle=90, movable=False,
                               pen=pg.mkPen(color, width=1.2, style=Qt.PenStyle.DashLine))
        self.plot.addItem(line)
        self._dynamic.append(line)

    def _add_region(self, a: float, b: float, color: QColor) -> None:
        if b <= a:
            return
        region = pg.LinearRegionItem(values=(a, b), orientation="vertical", movable=False,
                                     brush=pg.mkBrush(color), pen=pg.mkPen(None))
        region.setZValue(-10)
        self.plot.addItem(region)
        self._dynamic.append(region)

    def _clear_dynamic(self) -> None:
        for it in self._dynamic:
            try:
                self.plot.removeItem(it)
            except Exception:  # noqa: BLE001
                pass
        self._dynamic = []
        self._event_items = []

    # ---------- 图像导出 ----------
    def export_png(self, path: str, width: int = 1800) -> bool:
        try:
            from pyqtgraph.exporters import ImageExporter
            exp = ImageExporter(self.plot.plotItem)
            exp.parameters()["width"] = int(width)
            exp.export(path)
            return True
        except Exception:  # noqa: BLE001
            try:
                self.plot.grab().save(path)
                return True
            except Exception:  # noqa: BLE001
                return False

    # ---------- 坐标辅助 ----------
    def _nearest_index(self, x: float) -> Optional[int]:
        if not self._valid_x:
            return None
        i = bisect.bisect_left(self._valid_x, x)
        if i <= 0:
            return 0
        if i >= len(self._valid_x):
            return len(self._valid_x) - 1
        return i if abs(self._valid_x[i] - x) < abs(self._valid_x[i - 1] - x) else i - 1

    def _nearest_bpm_at_x(self, x: float) -> Optional[int]:
        i = self._nearest_index(x)
        return None if i is None else self._valid_bpm[i]

    def nearest_sample(self, x: float) -> Optional[tuple[float, int, float]]:
        """返回 (x_s, bpm, timestamp_epoch) 最接近的采样点。"""
        i = self._nearest_index(x)
        if i is None:
            return None
        ep = self._valid_epoch[i] if i < len(self._valid_epoch) else None
        return self._valid_x[i], self._valid_bpm[i], ep

    def _view_pos(self, ev) -> Optional[tuple[float, float]]:
        try:
            pt = ev.position().toPoint()
        except Exception:  # noqa: BLE001
            pt = ev.pos()
        if not self.plot.sceneBoundingRect().contains(self.plot.mapToScene(pt)):
            return None
        sp = self.plot.mapToScene(pt)
        vp = self.vb.mapSceneToView(sp)
        return vp.x(), vp.y()

    # ---------- 悬停 ----------
    def _on_hover(self, pos) -> None:
        if not self._valid_x:
            self.vline.setVisible(False)
            self.hover_label.setVisible(False)
            return
        v = self.vb.mapSceneToView(pos)
        x = v.x()
        if x < self._x_range[0] - 2 or x > self._x_range[1] + 2:
            self.vline.setVisible(False)
            self.hover_label.setVisible(False)
            return
        i = self._nearest_index(x)
        if i is None:
            return
        nx, bpm, ep = self._valid_x[i], self._valid_bpm[i], self._valid_epoch[i]
        phase = self._phase_for_x(nx)
        xr = self.vb.viewRange()[0]
        y_plot = self.vb.viewRange()[1]
        self.vline.setPos(x)
        self.vline.setVisible(True)
        from datetime import datetime
        ts = datetime.fromtimestamp(ep).strftime("%H:%M:%S") if ep else ""
        rel = nx - self._phase_offset(phase)
        txt = f"心率 {bpm} BPM\n时间 {fmt_elapsed_s(max(0.0, rel))}  ({ts})"
        self.hover_label.setText(txt)
        # 标签锚点改为顶部对齐(ax,0)：文字从顶部向下展开，避免超出图表上边界被裁切；
        # 靠近右边缘时改为右对齐向左展开，避免右侧被裁切。
        xspan = max(1e-9, xr[1] - xr[0])
        offset_x = xspan * 0.012
        if x > xr[0] + xspan * 0.74:
            ax = 1.0
            px = x - offset_x
        else:
            ax = 0.0
            px = x + offset_x
        self.hover_label.setAnchor((ax, 0.0))
        self.hover_label.setPos(px, y_plot[1] - (y_plot[1] - y_plot[0]) * 0.025)
        self.hover_label.setVisible(True)

    def _phase_for_x(self, x: float) -> str:
        if self._mode == "baseline_recovery":
            return "baseline" if x < 0 else "recovery"
        if self._mode == "all":
            if x < 0:
                return "baseline"
            dur_g = None
            if "gaming" in self._phase_offsets:
                dur_g = None
            if x <= self._x_range[1] and self._mode == "all":
                # 以恢复阶段偏移区分
                rec = self._phase_offsets.get("recovery", (None, 0))[0]
                if rec is not None and x > rec + 1e-6:
                    return "recovery"
            return "gaming"
        if self._mode == "gaming_recovery":
            rec = self._phase_offsets.get("recovery", (None, 0))[0]
            if rec is not None and x >= rec:
                return "recovery"
            return "gaming"
        return self._mode

    def _phase_offset(self, phase: str) -> float:
        if self._mode == "baseline_recovery":
            return self._phase_offsets.get(phase, (0.0, 0.0))[0]
        if self._mode == "all":
            return {"baseline": 0.0, "gaming": 0.0, "recovery": self._phase_offsets.get("recovery", (0, 0))[0]}.get(phase, 0.0)
        if self._mode == "gaming_recovery":
            return self._phase_offsets.get("recovery", (0, 0))[0] if phase == "recovery" else 0.0
        return 0.0

    # ---------- 点击 / 拖动 ----------
    def _event_at_scene_pos(self, scene_x: float, scene_y: float, px: float = 9.0) -> Optional[dict]:
        best = None
        best_d = px
        for it in self._event_items:
            lx = it["line"].scenePos().x()
            d = abs(lx - scene_x)
            if d < best_d:
                best_d = d
                best = it
        return best

    def _handle_press(self, ev) -> None:
        self._drag = None
        if ev.button() != Qt.MouseButton.LeftButton or not self._editable:
            return
        try:
            pt = ev.position().toPoint()
        except Exception:  # noqa: BLE001
            pt = ev.pos()
        sp = self.plot.mapToScene(pt)
        hit = self._event_at_scene_pos(sp.x(), sp.y())
        if hit is not None:
            self._drag = {"item": hit, "orig_x": hit["line"].value(), "moved": False}
            self._just_dragged = False

    def _handle_drag_move(self, ev) -> None:
        if not self._drag:
            return
        try:
            pt = ev.position().toPoint()
        except Exception:  # noqa: BLE001
            pt = ev.pos()
        sp = self.plot.mapToScene(pt)
        vp = self.vb.mapSceneToView(sp)
        x = self._clamp_x(vp.x())
        item = self._drag["item"]
        item["line"].setPos(x)
        item["dot"].setPos(x, item.get("y", 100))
        if abs(x - self._drag["orig_x"]) > 0.02:
            self._drag["moved"] = True
            self._drag["new_x"] = x

    def _handle_drag_release(self, ev) -> None:
        d = self._drag
        self._drag = None
        if not d:
            return
        if d.get("moved"):
            self._just_dragged = True
            ev_id = d["item"]["ev"]["id"]
            new_x = d.get("new_x", d["orig_x"])
            self.eventMoved.emit(ev_id, float(new_x))

    def _clamp_x(self, x: float) -> float:
        if self._mode in ("gaming", "gaming_recovery"):
            return max(0.0, min(x, self._x_range[1]))
        return max(self._x_range[0], min(x, self._x_range[1]))

    def _on_scene_clicked(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._just_dragged:
            self._just_dragged = False
            return
        sp = event.scenePos()
        hit = self._event_at_scene_pos(sp.x(), sp.y())
        if hit is not None:
            self.eventClicked.emit(hit["ev"]["id"])
            return
        if self._add_mode:
            vp = self.vb.mapSceneToView(sp)
            self.chartClicked.emit(float(self._clamp_x(vp.x())))


class LiveSpark(QWidget):
    """首页实时心率迷你曲线（仅显示当前游戏阶段的最近采样）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.plot = pg.PlotWidget()
        lay.addWidget(self.plot)
        self.plot.setMinimumHeight(150)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.hideButtons()
        pi = self.plot.plotItem
        pi.showGrid(x=True, y=True, alpha=0.10)
        pi.setLabel("left", "BPM", color=theme.MUTED)
        pi.setLabel("bottom", "游戏时间 (秒)", color=theme.MUTED)
        pi.getAxis("left").setWidth(40)
        self.curve = pg.PlotCurveItem(pen=pg.mkPen(theme.ACCENT, width=2), connect="finite")
        pi.addItem(self.curve)
        self.fill = pg.FillBetweenItem(self.curve, pg.PlotCurveItem([0, 1], [0, 0]), brush=pg.mkBrush(63, 182, 255, 30))
        self._empty = True

    def set_points(self, pts: list) -> None:
        if not pts:
            self.curve.setData([], [])
            self._empty = True
            return
        xs = np.array([p[0] for p in pts], dtype=float)
        ys = np.array([p[1] for p in pts], dtype=float)
        self.curve.setData(xs, ys)
        x0 = max(0.0, xs[-1] - 120.0) if xs[-1] > 120 else 0.0
        self.plot.setXRange(x0, max(xs[-1], x0 + 10), padding=0)
        ymin, ymax = float(ys.min()), float(ys.max())
        pad = max(6.0, (ymax - ymin) * 0.2)
        self.plot.setYRange(ymin - pad, ymax + pad, padding=0)
