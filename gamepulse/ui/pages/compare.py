"""多场游戏对比：心率曲线、统计柱状图、游戏前后差异、恢复曲线、日期趋势。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import theme
from ..widgets import Card, TimeAxis, fmt_duration, fmt_num, make_button

PALETTE = ["#3fb6ff", "#ff7043", "#66bb6a", "#ab47bc", "#ffca28", "#26c6da",
           "#ef5350", "#8d6e63", "#9ccc65", "#5c6bc0"]


def _style_plot(plot: pg.PlotWidget, title: str = "", bottom: str = "", left: str = "") -> None:
    pi = plot.plotItem
    pi.showGrid(x=True, y=True, alpha=0.15)
    if title:
        pi.setTitle(title, color=theme.TEXT, size="11pt")
    if bottom:
        pi.setLabel("bottom", bottom, color=theme.MUTED)
    if left:
        pi.setLabel("left", left, color=theme.MUTED)


class ComparePage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._sessions: list[dict] = []
        self._build()
        self.app.subscribe("sessions", lambda *_: self.reload())

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel("多场数据对比")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        # ---- 顶部：会话选择（横向全宽，紧凑高度）----
        sel_card = Card()
        header = QHBoxLayout()
        header.setSpacing(8)
        sel_title = QLabel("选择会话")
        sel_title.setObjectName("sectionTitle")
        header.addWidget(sel_title)
        self.sel_label = QLabel("已选 0 场")
        self.sel_label.setObjectName("muted")
        header.addWidget(self.sel_label)
        header.addStretch(1)
        b_all = make_button("全选")
        b_all.clicked.connect(lambda: self._check_all(True))
        b_none = make_button("清空")
        b_none.clicked.connect(lambda: self._check_all(False))
        b_ref = make_button("刷新")
        b_ref.clicked.connect(self.reload)
        header.addWidget(b_all)
        header.addWidget(b_none)
        header.addWidget(b_ref)
        sel_card.vbox.addLayout(header)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["选", "会话（日期 · 游戏 · 模式）", "时长", "平均", "最高"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 38)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 80)
        self.table.setColumnWidth(3, 64)
        self.table.setColumnWidth(4, 56)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.setFixedHeight(158)
        sel_card.vbox.addWidget(self.table)
        lay.addWidget(sel_card)

        # ---- 下部：全宽图表区 ----
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("曲线横轴"))
        self.xmode = QComboBox()
        self.xmode.addItem("原始时间", "raw")
        self.xmode.addItem("归一化进度（0-100%）", "norm")
        self.xmode.currentIndexChanged.connect(self._rebuild)
        ctrl.addWidget(self.xmode)
        ctrl.addStretch(1)
        lay.addLayout(ctrl)
        self.tabs = QTabWidget()
        # 曲线
        self.curve_tab = QWidget()
        cl = QVBoxLayout(self.curve_tab)
        cl.setContentsMargins(6, 6, 6, 6)
        self.curve_plot = pg.PlotWidget(axisItems={"bottom": TimeAxis("bottom")})
        self.curve_plot.addLegend(offset=(10, 10), labelTextColor=theme.TEXT, labelTextSize="8pt",
                                  brush=pg.mkBrush(15, 20, 26, 200), verSpacing=-2, colCount=1)
        self.curve_plot.setMouseEnabled(x=True, y=True)
        cl.addWidget(self.curve_plot)
        self.tabs.addTab(self.curve_tab, "心率曲线")
        # 统计柱状图
        self.bar_tab = QWidget()
        bl = QVBoxLayout(self.bar_tab)
        bl.setContentsMargins(6, 6, 6, 6)
        self.bar_plot = pg.PlotWidget()
        bl.addWidget(self.bar_plot, 1)
        self.delta_plot = pg.PlotWidget()
        bl.addWidget(self.delta_plot, 1)
        self.tabs.addTab(self.bar_tab, "统计柱状图")
        # 恢复曲线
        self.rec_tab = QWidget()
        rl = QVBoxLayout(self.rec_tab)
        rl.setContentsMargins(6, 6, 6, 6)
        self.rec_plot = pg.PlotWidget()
        self.rec_plot.addLegend(offset=(10, 10), labelTextColor=theme.TEXT, labelTextSize="8pt",
                                brush=pg.mkBrush(15, 20, 26, 200), verSpacing=-2, colCount=1)
        rl.addWidget(self.rec_plot)
        self.tabs.addTab(self.rec_tab, "恢复曲线")
        # 日期趋势
        self.trend_tab = QWidget()
        tl = QVBoxLayout(self.trend_tab)
        tl.setContentsMargins(6, 6, 6, 6)
        self.trend_plot = pg.PlotWidget()
        self.trend_plot.addLegend(offset=(-10, 10), labelTextColor=theme.TEXT)
        tl.addWidget(self.trend_plot)
        self.tabs.addTab(self.trend_tab, "日期趋势")
        lay.addWidget(self.tabs, 1)

    # ---------------- 数据加载 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def reload(self) -> None:
        checked = {self._sid_at(r) for r in range(self.table.rowCount()) if self._is_checked(r)}
        self._sessions = [s for s in self.app.db.list_sessions() if s.get("status") != "recording"
                          and s.get("status") != "paused"]
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._sessions))
        for r, s in enumerate(self._sessions):
            try:
                dt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                dt = (s.get("start_time_local") or "")[:11]
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            checked_flag = (s["id"] in checked) if checked else (r < 4)
            chk.setCheckState(Qt.CheckState.Checked if checked_flag else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, s["id"])
            self.table.setItem(r, 0, chk)
            name = (s.get("game_name") or "--") + (f" · {s['game_mode']}" if s.get("game_mode") else "")
            vals = [f"{dt}  {name}", fmt_duration(s.get("duration_ms") or 0),
                    fmt_num(s.get("average_bpm")), fmt_num(s.get("max_bpm"), 0)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c >= 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(r, c + 1, it)
        self.table.blockSignals(False)
        self._rebuild()

    def _sid_at(self, r: int) -> str:
        it = self.table.item(r, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else ""

    def _is_checked(self, r: int) -> bool:
        it = self.table.item(r, 0)
        return bool(it and it.checkState() == Qt.CheckState.Checked)

    def _check_all(self, on: bool) -> None:
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            self.table.item(r, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._rebuild()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._rebuild()

    def _selected(self) -> list[dict]:
        ids = [self._sid_at(r) for r in range(self.table.rowCount()) if self._is_checked(r)]
        return [s for s in self._sessions if s["id"] in ids]

    # ---------------- 绘图 ----------------
    def _rebuild(self) -> None:
        sel = self._selected()
        self.sel_label.setText(f"已选 {len(sel)} 场")
        self._plot_curves(sel)
        self._plot_bars(sel)
        self._plot_recovery(sel)
        self._plot_trend(sel)

    def _short_name(self, s: dict) -> str:
        try:
            dt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            dt = ""
        name = (s.get("game_name") or "--") + (f"/{s['game_mode']}" if s.get("game_mode") else "")
        return f"{name} {dt}"

    def _plot_curves(self, sel: list[dict]) -> None:
        self.curve_plot.clear()
        if self.curve_plot.plotItem.legend is not None:
            self.curve_plot.plotItem.legend.clear()
        norm = self.xmode.currentData() == "norm"
        if norm:
            self.curve_plot.setAxisItems({"bottom": pg.AxisItem("bottom")})
        else:
            self.curve_plot.setAxisItems({"bottom": TimeAxis("bottom")})
        _style_plot(self.curve_plot, "游戏阶段心率曲线对比",
                    "游戏进度 (%)" if norm else "游戏时间", "心率 BPM")
        if not sel:
            self.curve_plot.setTitle("请选择至少一场会话", color=theme.MUTED, size="11pt")
            return
        for i, s in enumerate(sel):
            rows = [r for r in self.app.db.get_samples(s["id"], ["gaming"])
                    if r.get("validity") == "valid" and r.get("bpm") is not None and r.get("elapsed_ms") is not None]
            if not rows:
                continue
            rows.sort(key=lambda r: r["elapsed_ms"])
            x = np.array([r["elapsed_ms"] / 1000.0 for r in rows], dtype=float)
            dur = max(1.0, (s.get("duration_ms") or (rows[-1]["elapsed_ms"] or 0)) / 1000.0)
            if norm:
                x = x / dur * 100.0
            y = np.array([r["bpm"] for r in rows], dtype=float)
            color = PALETTE[i % len(PALETTE)]
            self.curve_plot.plot(x, y, pen=pg.mkPen(color, width=2), name=self._short_name(s))
        if norm:
            self.curve_plot.setXRange(0, 100, padding=0.02)

    def _plot_bars(self, sel: list[dict]) -> None:
        self.bar_plot.clear()
        self.delta_plot.clear()
        _style_plot(self.bar_plot, "各场平均心率 / 最高心率", "", "BPM")
        _style_plot(self.delta_plot, "游戏前后心率差异（基线平均 / 游戏平均 / 恢复期平均）", "", "BPM")
        if not sel:
            return
        labels = []
        for i, s in enumerate(sel):
            try:
                dt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d")
            except Exception:  # noqa: BLE001
                dt = ""
            name = s.get("game_name") or "--"
            labels.append(f"{name[:6]} {dt}")
        xs = np.arange(len(sel), dtype=float)
        avg = np.array([float(s["average_bpm"]) if s.get("average_bpm") is not None else 0.0 for s in sel])
        mx = np.array([float(s["max_bpm"]) if s.get("max_bpm") is not None else 0.0 for s in sel])
        self.bar_plot.addItem(pg.BarGraphItem(x=xs - 0.18, height=avg, width=0.34,
                                              brush=pg.mkBrush(theme.ACCENT), pen=None, name="平均心率"))
        self.bar_plot.addItem(pg.BarGraphItem(x=xs + 0.18, height=mx, width=0.34,
                                              brush=pg.mkBrush(theme.RED), pen=None, name="最高心率"))
        self.bar_plot.plotItem.getAxis("bottom").setTicks([[(float(i), labels[i]) for i in range(len(sel))]])
        ymax = max(mx.max() if len(mx) else 0, 100) + 20
        self.bar_plot.setYRange(max(0, min(avg.min() if len(avg) else 0, 60) - 20), ymax)
        if self.bar_plot.plotItem.legend is None:
            self.bar_plot.addLegend(offset=(-10, 10), labelTextColor=theme.TEXT)
        else:
            self.bar_plot.plotItem.legend.clear()
        bl = self.bar_plot.plotItem.legend
        bl.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.ACCENT)), "平均心率")
        bl.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.RED)), "最高心率")

        base = np.array([float(s["baseline_avg"]) if s.get("baseline_avg") is not None else 0.0 for s in sel])
        game = avg
        rec = np.array([float(s["recovery_avg"]) if s.get("recovery_avg") is not None else 0.0 for s in sel])
        self.delta_plot.addItem(pg.BarGraphItem(x=xs - 0.25, height=base, width=0.24,
                                                brush=pg.mkBrush(theme.PURPLE), pen=None))
        self.delta_plot.addItem(pg.BarGraphItem(x=xs, height=game, width=0.24,
                                                brush=pg.mkBrush(theme.GREEN), pen=None))
        self.delta_plot.addItem(pg.BarGraphItem(x=xs + 0.25, height=rec, width=0.24,
                                                brush=pg.mkBrush(theme.ORANGE), pen=None))
        self.delta_plot.plotItem.getAxis("bottom").setTicks([[(float(i), labels[i]) for i in range(len(sel))]])
        top = max(float(np.max(np.concatenate([base, game, rec]))) if len(sel) else 120, 100) * 1.28 + 10
        self.delta_plot.setYRange(0, top)
        legend = self.delta_plot.plotItem.legend
        if legend is None:
            self.delta_plot.addLegend(offset=(-10, 10), labelTextColor=theme.TEXT)
        else:
            legend.clear()
        legend = self.delta_plot.plotItem.legend
        from pyqtgraph import LegendItem
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.PURPLE)), "基线平均")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.GREEN)), "游戏平均")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.ORANGE)), "恢复平均")

    def _plot_recovery(self, sel: list[dict]) -> None:
        self.rec_plot.clear()
        if self.rec_plot.plotItem.legend is not None:
            self.rec_plot.plotItem.legend.clear()
        _style_plot(self.rec_plot, "赛后恢复曲线（游戏结束后的心率回落）", "恢复时间 (秒)", "心率 BPM")
        any_data = False
        for i, s in enumerate(sel):
            rows = [r for r in self.app.db.get_samples(s["id"], ["recovery"])
                    if r.get("validity") == "valid" and r.get("bpm") is not None and r.get("elapsed_ms") is not None]
            if not rows:
                continue
            any_data = True
            rows.sort(key=lambda r: r["elapsed_ms"])
            x = np.array([r["elapsed_ms"] / 1000.0 for r in rows], dtype=float)
            y = np.array([r["bpm"] for r in rows], dtype=float)
            self.rec_plot.plot(x, y, pen=pg.mkPen(PALETTE[i % len(PALETTE)], width=2), name=self._short_name(s))
            if s.get("end_bpm") is not None and len(x):
                self.rec_plot.addItem(pg.ScatterPlotItem(
                    [0.0], [float(s["end_bpm"])], symbol="t", size=12,
                    brush=pg.mkBrush(PALETTE[i % len(PALETTE)])))
        if not any_data:
            self.rec_plot.setTitle("所选会话没有赛后恢复期数据（结束会话时选择“进入赛后恢复期监测”即可采集）",
                                   color=theme.MUTED, size="10pt")

    def _plot_trend(self, sel: list[dict]) -> None:
        self.trend_plot.clear()
        if self.trend_plot.plotItem.legend is not None:
            self.trend_plot.plotItem.legend.clear()
        _style_plot(self.trend_plot, "按日期的心率变化趋势（平均 / 最高）", "日期", "BPM")
        if not sel:
            return
        by_date: dict[str, list[dict]] = defaultdict(list)
        for s in sel:
            day = ""
            try:
                day = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%Y-%m-%d")
            except Exception:  # noqa: BLE001
                day = (s.get("start_time_local") or "")[:10]
            if day:
                by_date[day].append(s)
        if not by_date:
            return
        days = sorted(by_date)
        avgs, maxs = [], []
        for d in days:
            items = by_date[d]
            a = [float(x["average_bpm"]) for x in items if x.get("average_bpm") is not None]
            m = [float(x["max_bpm"]) for x in items if x.get("max_bpm") is not None]
            avgs.append(sum(a) / len(a) if a else np.nan)
            maxs.append(max(m) if m else np.nan)
        xs = np.arange(len(days), dtype=float)
        self.trend_plot.plot(xs, avgs, pen=pg.mkPen(theme.ACCENT, width=2),
                             symbol="o", symbolBrush=theme.ACCENT, name="平均心率")
        self.trend_plot.plot(xs, maxs, pen=pg.mkPen(theme.RED, width=2),
                             symbol="t", symbolBrush=theme.RED, name="最高心率")
        self.trend_plot.plotItem.getAxis("bottom").setTicks([[(float(i), days[i]) for i in range(len(days))]])
        self.trend_plot.enableAutoRange()
