"""多场对比：先选记录会话，再选会话下的对局（回合）进行对比，支持跨会话。

所有对局共享原始连续采样；只读取对局时间范围内样本，不修改也不伪造数据。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView,
                               QLabel, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ...core import stats as stats_mod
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
        self._matches_by_session: dict[str, list[dict]] = {}
        self._all_matches: dict[str, dict] = {}
        self._checked_sessions: set[str] = set()
        self._checked_matches: set[str] = set()
        self._metrics_cache: dict[tuple[str, int], dict] = {}
        self._initialized = False
        self._loading = False
        self._build()
        self.app.subscribe("sessions", lambda *_: self.reload())

    # ---------------- 界面 ----------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 14)
        lay.setSpacing(8)
        title = QLabel("多场数据对比")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        # ---- 1. 选择会话 ----
        sel_card = Card()
        header = QHBoxLayout()
        header.setSpacing(8)
        t = QLabel("选择会话")
        t.setObjectName("sectionTitle")
        header.addWidget(t)
        self.sel_label = QLabel("已选 0 个会话")
        self.sel_label.setObjectName("muted")
        header.addWidget(self.sel_label)
        header.addStretch(1)
        b_all = make_button("全选会话")
        b_all.clicked.connect(lambda: self._check_all_sessions(True))
        b_none = make_button("清空会话")
        b_none.clicked.connect(lambda: self._check_all_sessions(False))
        b_ref = make_button("刷新")
        b_ref.clicked.connect(self.reload)
        header.addWidget(b_all)
        header.addWidget(b_none)
        header.addWidget(b_ref)
        sel_card.vbox.addLayout(header)
        self.session_table = QTableWidget(0, 4)
        self.session_table.setHorizontalHeaderLabels(["选", "会话（日期 · 游戏 · 模式）", "总时长", "回合"])
        self.session_table.verticalHeader().setVisible(False)
        self.session_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.session_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.session_table.setAlternatingRowColors(True)
        hh = self.session_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.session_table.setColumnWidth(0, 38)
        self.session_table.setColumnWidth(2, 86)
        self.session_table.setColumnWidth(3, 56)
        self.session_table.itemChanged.connect(self._on_session_item_changed)
        self.session_table.setFixedHeight(122)
        sel_card.vbox.addWidget(self.session_table)
        lay.addWidget(sel_card)

        # ---- 2. 选择回合（对局）----
        m_card = Card()
        mh = QHBoxLayout()
        mh.setSpacing(8)
        mt = QLabel("选择回合")
        mt.setObjectName("sectionTitle")
        mh.addWidget(mt)
        self.match_label = QLabel("已选 0 个回合")
        self.match_label.setObjectName("muted")
        mh.addWidget(self.match_label)
        mh.addStretch(1)
        b_mall = make_button("全选回合")
        b_mall.clicked.connect(lambda: self._check_all_matches(True))
        b_mnone = make_button("清空回合")
        b_mnone.clicked.connect(lambda: self._check_all_matches(False))
        mh.addWidget(b_mall)
        mh.addWidget(b_mnone)
        m_card.vbox.addLayout(mh)
        self.match_table = QTableWidget(0, 7)
        self.match_table.setHorizontalHeaderLabels(
            ["选", "回合（游戏 · 对局 #）", "所属会话", "开始", "时长", "平均", "最高"])
        self.match_table.verticalHeader().setVisible(False)
        self.match_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.match_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.match_table.setAlternatingRowColors(True)
        mhdr = self.match_table.horizontalHeader()
        mhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        mhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (2, 3, 4, 5, 6):
            mhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
        self.match_table.setColumnWidth(0, 38)
        self.match_table.setColumnWidth(2, 118)
        self.match_table.setColumnWidth(3, 76)
        self.match_table.setColumnWidth(4, 70)
        self.match_table.setColumnWidth(5, 58)
        self.match_table.setColumnWidth(6, 52)
        self.match_table.itemChanged.connect(self._on_match_item_changed)
        self.match_table.setFixedHeight(140)
        m_card.vbox.addWidget(self.match_table)
        self.match_hint = QLabel("先勾选上方的记录会话，再在下方勾选要对比的回合（可跨会话对比）")
        self.match_hint.setObjectName("muted")
        m_card.vbox.addWidget(self.match_hint)
        lay.addWidget(m_card)

        # ---- 3. 控制行 ----
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("曲线横轴"))
        self.xmode = QComboBox()
        self.xmode.addItem("对局相对时间", "raw")
        self.xmode.addItem("归一化进度（0-100%）", "norm")
        self.xmode.currentIndexChanged.connect(self._rebuild)
        ctrl.addWidget(self.xmode)
        ctrl.addSpacing(12)
        ctrl.addWidget(QLabel("高心率阈值"))
        self.threshold_spin = QSpinBox()
        self.threshold_spin.setRange(80, 220)
        self.threshold_spin.setSuffix(" BPM")
        try:
            self.threshold_spin.setValue(int(self.app.cfg.data.compare_threshold_bpm))
        except Exception:  # noqa: BLE001
            self.threshold_spin.setValue(140)
        self.threshold_spin.valueChanged.connect(self._on_threshold_changed)
        ctrl.addWidget(self.threshold_spin)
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
        # 指标明细
        self.metrics_tab = QWidget()
        mtl = QVBoxLayout(self.metrics_tab)
        mtl.setContentsMargins(6, 6, 6, 6)
        self.metrics_table = QTableWidget(0, 10)
        self.metrics_table.setHorizontalHeaderLabels(
            ["回合", "平均", "最高", "最低", "波动", "高于阈值", "开局30s", "收尾30s", "赛后60s", "恢复下降"])
        self.metrics_table.verticalHeader().setVisible(False)
        self.metrics_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.metrics_table.setAlternatingRowColors(True)
        self.metrics_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, 10):
            self.metrics_table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self.metrics_table.setColumnWidth(c, 82)
        mtl.addWidget(self.metrics_table)
        self.tabs.addTab(self.metrics_tab, "指标明细")
        lay.addWidget(self.tabs, 1)

    # ---------------- 数据加载 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def reload(self) -> None:
        sessions = [s for s in self.app.db.list_sessions()
                    if s.get("status") not in ("recording", "paused")]
        self._sessions = sessions
        valid_sids = {s["id"] for s in sessions}
        self._checked_sessions &= valid_sids
        self._matches_by_session = {}
        self._all_matches = {}
        for s in sessions:
            ms = self.app.db.list_matches_asc(s["id"])
            self._matches_by_session[s["id"]] = ms
            for m in ms:
                self._all_matches[m["id"]] = m
        valid_mids = set(self._all_matches.keys())
        self._checked_matches &= valid_mids
        if not self._initialized:
            self._initialized = True
            # 默认选中最近 2 个含对局的会话及其全部回合
            picked = 0
            for s in sessions:
                ms = self._matches_by_session.get(s["id"]) or []
                if not ms:
                    continue
                self._checked_sessions.add(s["id"])
                for m in ms:
                    self._checked_matches.add(m["id"])
                picked += 1
                if picked >= 2:
                    break
        self._metrics_cache.clear()
        self._fill_session_table()
        self._fill_match_table()

    def _fill_session_table(self) -> None:
        self._loading = True
        self.session_table.blockSignals(True)
        self.session_table.setRowCount(len(self._sessions))
        for r, s in enumerate(self._sessions):
            try:
                dt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                dt = (s.get("start_time_local") or "")[:11]
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if s["id"] in self._checked_sessions else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, s["id"])
            self.session_table.setItem(r, 0, chk)
            name = (s.get("game_name") or "--") + (f" · {s['game_mode']}" if s.get("game_mode") else "")
            ms = self._matches_by_session.get(s["id"]) or []
            vals = [f"{dt}  {name}", fmt_duration(stats_mod.session_record_duration_ms(s)), str(len(ms))]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c >= 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.session_table.setItem(r, c + 1, it)
        self.session_table.blockSignals(False)
        self._loading = False

    def _visible_matches(self) -> list[dict]:
        """按所选会话顺序展开其回合（对局）。"""
        out = []
        for s in self._sessions:
            if s["id"] in self._checked_sessions:
                out.extend(self._matches_by_session.get(s["id"]) or [])
        return out

    def _metric(self, match: dict) -> dict:
        threshold = int(self.threshold_spin.value())
        key = (match["id"], threshold)
        if key not in self._metrics_cache:
            self._metrics_cache[key] = stats_mod.compute_match_metrics(
                self.app.db, match, threshold_bpm=threshold,
                expected_interval_ms=self.app.cfg.data.expected_interval_ms)
        return self._metrics_cache[key]

    def _session_label(self, match: dict) -> str:
        s = next((x for x in self._sessions if x["id"] == match.get("session_id")), None)
        if not s:
            return "--"
        try:
            return datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            return (s.get("start_time_local") or "")[:11]

    def _match_title(self, match: dict) -> str:
        return f"{(match.get('game_name') or '--')} · 对局 #{match.get('match_no')}"

    def _fill_match_table(self) -> None:
        matches = self._visible_matches()
        valid = {m["id"] for m in matches}
        self._checked_matches &= valid
        self._loading = True
        self.match_table.blockSignals(True)
        self.match_table.setRowCount(len(matches))
        for r, m in enumerate(matches):
            metrics = self._metric(m)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if m["id"] in self._checked_matches else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.match_table.setItem(r, 0, chk)
            try:
                st_time = datetime.fromtimestamp(float(m.get("start_epoch") or 0)).strftime("%H:%M:%S")
            except Exception:  # noqa: BLE001
                st_time = "--"
            vals = [self._match_title(m), self._session_label(m), st_time,
                    fmt_duration(metrics.get("duration_ms") or 0),
                    fmt_num(metrics.get("average_bpm")), fmt_num(metrics.get("max_bpm"), 0)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c >= 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.match_table.setItem(r, c + 1, it)
        self.match_table.blockSignals(False)
        self._loading = False
        self._update_labels()
        self._rebuild()

    def _update_labels(self) -> None:
        self.sel_label.setText(f"已选 {len(self._checked_sessions)} 个会话")
        selected = self._selected_matches()
        self.match_label.setText(f"已选 {len(selected)} 个回合")
        if not self._checked_sessions:
            self.match_hint.setText("请先勾选上方的记录会话，再选择要对比的回合")
        elif not self.match_table.rowCount():
            self.match_hint.setText("所选会话暂无对局：可在「单场复盘 → 管理对局」中为旧会话补建对局")
        else:
            self.match_hint.setText("已选回合可来自不同会话（支持跨会话、跨日期、跨游戏对比）")

    # ---------------- 选择交互 ----------------
    def _session_at(self, r: int) -> str:
        it = self.session_table.item(r, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else ""

    def _is_session_checked(self, r: int) -> bool:
        it = self.session_table.item(r, 0)
        return bool(it and it.checkState() == Qt.CheckState.Checked)

    def _match_at(self, r: int) -> str:
        it = self.match_table.item(r, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else ""

    def _is_match_checked(self, r: int) -> bool:
        it = self.match_table.item(r, 0)
        return bool(it and it.checkState() == Qt.CheckState.Checked)

    def _check_all_sessions(self, on: bool) -> None:
        self._loading = True
        self.session_table.blockSignals(True)
        for r in range(self.session_table.rowCount()):
            self.session_table.item(r, 0).setCheckState(
                Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.session_table.blockSignals(False)
        self._loading = False
        if on:
            for s in self._sessions:
                self._checked_sessions.add(s["id"])
                for m in self._matches_by_session.get(s["id"]) or []:
                    self._checked_matches.add(m["id"])
        else:
            self._checked_sessions.clear()
            self._checked_matches.clear()
        self._fill_match_table()

    def _on_session_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != 0:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_sessions.add(sid)
            for m in self._matches_by_session.get(sid) or []:
                self._checked_matches.add(m["id"])
        else:
            self._checked_sessions.discard(sid)
            for m in self._matches_by_session.get(sid) or []:
                self._checked_matches.discard(m["id"])
        self._fill_match_table()

    def _check_all_matches(self, on: bool) -> None:
        self._checked_matches = ({m["id"] for m in self._visible_matches()} if on else set())
        self._fill_match_table()

    def _on_match_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != 0:
            return
        mid = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_matches.add(mid)
        else:
            self._checked_matches.discard(mid)
        self._update_labels()
        self._rebuild()

    def _selected_matches(self) -> list[dict]:
        return [m for m in self._visible_matches() if m["id"] in self._checked_matches]

    def _on_threshold_changed(self, value: int) -> None:
        self.app.cfg.update(compare_threshold_bpm=int(value))
        self._metrics_cache.clear()
        self._fill_match_table()

    # ---------------- 绘图 ----------------
    def _rebuild(self) -> None:
        sel = self._selected_matches()
        self._plot_curves(sel)
        self._plot_bars(sel)
        self._plot_recovery(sel)
        self._plot_trend(sel)
        self._fill_metrics_table(sel)

    def _short_name(self, m: dict) -> str:
        try:
            dt = datetime.fromtimestamp(float(m.get("start_epoch") or 0)).strftime("%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            dt = ""
        game = (m.get("game_name") or "--")
        return f"{game[:8]} #{m.get('match_no')} {dt}"

    def _bar_labels(self, sel: list[dict]) -> list[str]:
        out = []
        for m in sel:
            try:
                day = datetime.fromtimestamp(float(m.get("start_epoch") or 0)).strftime("%m-%d")
            except Exception:  # noqa: BLE001
                day = ""
            out.append(f"{(m.get('game_name') or '--')[:6]} #{m.get('match_no')} {day}")
        return out

    def _plot_curves(self, sel: list[dict]) -> None:
        self.curve_plot.clear()
        if self.curve_plot.plotItem.legend is not None:
            self.curve_plot.plotItem.legend.clear()
        norm = self.xmode.currentData() == "norm"
        if norm:
            self.curve_plot.setAxisItems({"bottom": pg.AxisItem("bottom")})
        else:
            self.curve_plot.setAxisItems({"bottom": TimeAxis("bottom")})
        _style_plot(self.curve_plot, "对局心率曲线对比",
                    "对局进度 (%)" if norm else "对局相对时间", "心率 BPM")
        if not sel:
            self.curve_plot.setTitle("请先选择会话，再选择至少一个回合", color=theme.MUTED, size="11pt")
            return
        for i, m in enumerate(sel):
            rows = stats_mod.samples_for_match(self.app.db, m, 0, 0, valid_only=True)
            if not rows:
                continue
            x = np.array([r["_match_t"] for r in rows], dtype=float)
            metrics = self._metric(m)
            dur = max(1.0, (metrics.get("duration_ms") or 0) / 1000.0)
            if norm:
                x = x / dur * 100.0
            y = np.array([r["bpm"] for r in rows], dtype=float)
            color = PALETTE[i % len(PALETTE)]
            self.curve_plot.plot(x, y, pen=pg.mkPen(color, width=2), name=self._short_name(m))
        if norm:
            self.curve_plot.setXRange(0, 100, padding=0.02)

    def _plot_bars(self, sel: list[dict]) -> None:
        self.bar_plot.clear()
        self.delta_plot.clear()
        _style_plot(self.bar_plot, "各回合平均 / 最高 / 最低心率", "", "BPM")
        _style_plot(self.delta_plot, "开局30秒 / 收尾30秒 / 赛后60秒平均心率", "", "BPM")
        if not sel:
            return
        labels = self._bar_labels(sel)
        xs = np.arange(len(sel), dtype=float)
        ms = [self._metric(m) for m in sel]
        avg = np.array([float(x["average_bpm"]) if x.get("average_bpm") is not None else 0.0 for x in ms])
        mx = np.array([float(x["max_bpm"]) if x.get("max_bpm") is not None else 0.0 for x in ms])
        mn = np.array([float(x["min_bpm"]) if x.get("min_bpm") is not None else 0.0 for x in ms])
        self.bar_plot.addItem(pg.BarGraphItem(x=xs - 0.25, height=avg, width=0.23,
                                              brush=pg.mkBrush(theme.ACCENT), pen=None))
        self.bar_plot.addItem(pg.BarGraphItem(x=xs, height=mx, width=0.23,
                                              brush=pg.mkBrush(theme.RED), pen=None))
        self.bar_plot.addItem(pg.BarGraphItem(x=xs + 0.25, height=mn, width=0.23,
                                              brush=pg.mkBrush(theme.GREEN), pen=None))
        self.bar_plot.plotItem.getAxis("bottom").setTicks([[(float(i), labels[i]) for i in range(len(sel))]])
        ymax = (max(float(mx.max()) if len(mx) else 0, 100) + 20) * 1.32
        ymin = min(float(mn.min()) if len(mn) else 60, 60)
        self.bar_plot.setYRange(max(0, ymin - 20), ymax)
        if self.bar_plot.plotItem.legend is None:
            self.bar_plot.addLegend(offset=(-10, 10), labelTextColor=theme.TEXT,
                                    brush=pg.mkBrush(15, 20, 26, 220), labelTextSize="8pt",
                                    colCount=3, horSpacing=8, verSpacing=-2)
        else:
            self.bar_plot.plotItem.legend.clear()
        legend = self.bar_plot.plotItem.legend
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.ACCENT)), "平均")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.RED)), "最高")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.GREEN)), "最低")

        st = np.array([float(x["start_30s_avg"]) if x.get("start_30s_avg") is not None else 0.0 for x in ms])
        en = np.array([float(x["end_30s_avg"]) if x.get("end_30s_avg") is not None else 0.0 for x in ms])
        post = np.array([float(x["post_60s_avg"]) if x.get("post_60s_avg") is not None else 0.0 for x in ms])
        self.delta_plot.addItem(pg.BarGraphItem(x=xs - 0.25, height=st, width=0.23,
                                                brush=pg.mkBrush(theme.PURPLE), pen=None))
        self.delta_plot.addItem(pg.BarGraphItem(x=xs, height=en, width=0.23,
                                                brush=pg.mkBrush(theme.ORANGE), pen=None))
        self.delta_plot.addItem(pg.BarGraphItem(x=xs + 0.25, height=post, width=0.23,
                                                brush=pg.mkBrush(theme.ACCENT), pen=None))
        self.delta_plot.plotItem.getAxis("bottom").setTicks([[(float(i), labels[i]) for i in range(len(sel))]])
        top = max(float(np.max(np.concatenate([st, en, post]))) if len(sel) else 120, 100) * 1.38 + 12
        self.delta_plot.setYRange(0, top)
        if self.delta_plot.plotItem.legend is None:
            self.delta_plot.addLegend(offset=(-10, 10), labelTextColor=theme.TEXT,
                                      brush=pg.mkBrush(15, 20, 26, 220), labelTextSize="8pt",
                                      colCount=3, horSpacing=8, verSpacing=-2)
        else:
            self.delta_plot.plotItem.legend.clear()
        legend = self.delta_plot.plotItem.legend
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.PURPLE)), "开局30秒")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.ORANGE)), "收尾30秒")
        legend.addItem(pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=pg.mkBrush(theme.ACCENT)), "赛后60秒")

    def _plot_recovery(self, sel: list[dict]) -> None:
        self.rec_plot.clear()
        if self.rec_plot.plotItem.legend is not None:
            self.rec_plot.plotItem.legend.clear()
        _style_plot(self.rec_plot, "回合结束后的恢复趋势（赛后 60 秒）", "回合结束后时间 (秒)", "心率 BPM")
        any_data = False
        for i, m in enumerate(sel):
            metrics = self._metric(m)
            dur_s = (metrics.get("duration_ms") or 0) / 1000.0
            rows = stats_mod.samples_for_match(self.app.db, m, 0, 60000, valid_only=True)
            rows = [r for r in rows if r["_match_t"] > dur_s + 0.5]
            if not rows:
                continue
            any_data = True
            x = np.array([r["_match_t"] - dur_s for r in rows], dtype=float)
            y = np.array([r["bpm"] for r in rows], dtype=float)
            self.rec_plot.plot(x, y, pen=pg.mkPen(PALETTE[i % len(PALETTE)], width=2),
                               name=self._short_name(m))
        if not any_data:
            self.rec_plot.setTitle("所选回合结束后 60 秒内没有可用心率采样（可在有后续样本的会话中回填时间范围）",
                                   color=theme.MUTED, size="10pt")

    def _plot_trend(self, sel: list[dict]) -> None:
        self.trend_plot.clear()
        if self.trend_plot.plotItem.legend is not None:
            self.trend_plot.plotItem.legend.clear()
        _style_plot(self.trend_plot, "按日期的心率变化趋势（平均 / 最高）", "日期", "BPM")
        if not sel:
            return
        by_date: dict[str, list[dict]] = defaultdict(list)
        for m in sel:
            try:
                day = datetime.fromtimestamp(float(m.get("start_epoch") or 0)).strftime("%Y-%m-%d")
            except Exception:  # noqa: BLE001
                day = ""
            if day:
                by_date[day].append(self._metric(m))
        if not by_date:
            return
        days = sorted(by_date)
        avgs, maxs = [], []
        for d in days:
            items = by_date[d]
            a = [float(x["average_bpm"]) for x in items if x.get("average_bpm") is not None]
            mx = [float(x["max_bpm"]) for x in items if x.get("max_bpm") is not None]
            avgs.append(sum(a) / len(a) if a else np.nan)
            maxs.append(max(mx) if mx else np.nan)
        xs = np.arange(len(days), dtype=float)
        self.trend_plot.plot(xs, avgs, pen=pg.mkPen(theme.ACCENT, width=2),
                             symbol="o", symbolBrush=theme.ACCENT, name="平均心率")
        self.trend_plot.plot(xs, maxs, pen=pg.mkPen(theme.RED, width=2),
                             symbol="t", symbolBrush=theme.RED, name="最高心率")
        self.trend_plot.plotItem.getAxis("bottom").setTicks([[(float(i), days[i]) for i in range(len(days))]])
        self.trend_plot.enableAutoRange()

    def _fill_metrics_table(self, sel: list[dict]) -> None:
        self.metrics_table.setRowCount(len(sel))
        for r, m in enumerate(sel):
            x = self._metric(m)
            vals = [
                self._match_title(m),
                fmt_num(x.get("average_bpm")),
                fmt_num(x.get("max_bpm"), 0),
                fmt_num(x.get("min_bpm"), 0),
                fmt_num(x.get("std_bpm")),
                fmt_duration(x.get("above_threshold_ms") or 0),
                fmt_num(x.get("start_30s_avg")),
                fmt_num(x.get("end_30s_avg")),
                fmt_num(x.get("post_60s_avg")),
                fmt_num(x.get("recovery_drop")),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c >= 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.metrics_table.setItem(r, c, it)
