"""当前会话管理：会话工作台（基本信息、统计、对局列表、完整时间线、事件归属、备注）。

实时控制（开始/暂停/恢复/结束记录、开始/结束对局等）统一在首页·数据采集，
本页只负责本次会话的查看、整理与复盘入口。
"""
from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ...core import stats as stats_mod
from .. import theme
from ..dialogs import MatchManagerDialog
from ..widgets import Card, Pill, StatCard, fmt_duration, fmt_num, make_button

PHASE_CN = {"baseline": "赛前基线", "gaming": "游戏记录", "paused": "暂停", "recovery": "赛后恢复"}


class SessionPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._sid = ""
        self._active = None
        self._phase_pill_phase = None
        self._matches: list[dict] = []
        self._events: list[dict] = []
        self._phases: list[dict] = []
        self._anchors: list[dict] = []
        self._sel_match_id: str = ""
        self._loading_match_note = False
        self._loading_notes = False
        self._sig_match = None
        self._sig_timeline = None
        self._sig_event = None
        self._filter_sig = None
        self._event_filter_key = "all"
        self._live_stats: dict | None = None
        self._live_stats_at = 0.0
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(400)

    # ---------------- UI 构建 ----------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)

        title_row = QHBoxLayout()
        title = QLabel("当前会话")
        title.setObjectName("pageTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.btn_manage = make_button("管理对局", tip="打开对局管理：补建/删除对局、编辑备注、归属旧事件")
        self.btn_manage.clicked.connect(self._manage_matches)
        title_row.addWidget(self.btn_manage)
        self.btn_review = make_button("打开复盘", "primary", tip="打开本次会话的单场复盘")
        self.btn_review.clicked.connect(self._open_review)
        title_row.addWidget(self.btn_review)
        lay.addLayout(title_row)

        # ---- 会话概览 + 整体统计 ----
        overview = Card()
        orow = QHBoxLayout()
        self.game_label = QLabel("当前没有进行中的会话")
        self.game_label.setStyleSheet("font-size: 17px; font-weight: 600;")
        orow.addWidget(self.game_label, 1)
        self.phase_pill = Pill("空闲", "neutral")
        orow.addWidget(self.phase_pill)
        overview.vbox.addLayout(orow)

        self.meta_label = QLabel("开始时间：--　·　会话总记录时长 00:00　·　有效游戏时长 00:00")
        self.meta_label.setObjectName("muted")
        overview.vbox.addWidget(self.meta_label)
        self.info_label = QLabel("在首页开始一场记录后，这里会显示本次会话的完整管理信息。")
        self.info_label.setObjectName("muted")
        self.info_label.setWordWrap(True)
        overview.vbox.addWidget(self.info_label)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.stat_cards: dict[str, StatCard] = {}
        cards = [
            ("avg", "平均心率"), ("max", "最高"), ("min", "最低"), ("points", "有效点"),
            ("missing", "缺失比例"), ("events", "事件数"), ("matches", "对局数"),
            ("integrity", "完整性"),
        ]
        for i, (key, label) in enumerate(cards):
            c = StatCard(label, "--")
            self.stat_cards[key] = c
            grid.addWidget(c, 0, i)
            grid.setColumnStretch(i, 1)
        overview.vbox.addLayout(grid)
        lay.addWidget(overview)

        # ---- 主体：左列（对局列表 + 时间线）/ 右列（事件 + 备注）----
        body = QHBoxLayout()
        body.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)

        # 本次对局列表
        match_card = Card("本次对局列表")
        self.match_table = QTableWidget(0, 7)
        self.match_table.setHorizontalHeaderLabels(
            ["对局", "游戏名称", "开始", "结束", "持续时长", "状态", "备注"])
        self.match_table.verticalHeader().setVisible(False)
        self.match_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.match_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.match_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.match_table.setAlternatingRowColors(True)
        self.match_table.setWordWrap(False)
        mh = self.match_table.horizontalHeader()
        for c, w in ((0, 42), (2, 62), (3, 62), (4, 60), (5, 56)):
            mh.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self.match_table.setColumnWidth(c, w)
        for c in (1, 6):
            mh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
        self.match_table.itemSelectionChanged.connect(self._on_match_selected)
        self.match_table.doubleClicked.connect(lambda _: self._review_match())
        match_card.vbox.addWidget(self.match_table, 1)

        note_row = QHBoxLayout()
        note_row.setSpacing(8)
        note_row.addWidget(QLabel("对局备注"))
        self.match_note_edit = QLineEdit()
        self.match_note_edit.setPlaceholderText("选中对局后编辑备注")
        self.match_note_edit.setEnabled(False)
        note_row.addWidget(self.match_note_edit, 1)
        self.btn_save_match_note = make_button("保存备注")
        self.btn_save_match_note.clicked.connect(self._save_match_note)
        self.btn_save_match_note.setEnabled(False)
        note_row.addWidget(self.btn_save_match_note)
        match_card.vbox.addLayout(note_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.match_status_label = QLabel("双击对局行进入该对局复盘")
        self.match_status_label.setObjectName("muted")
        act_row.addWidget(self.match_status_label, 1)
        self.btn_review_match = make_button("进入对局复盘", tip="打开单场复盘并切到该对局视角")
        self.btn_review_match.clicked.connect(self._review_match)
        self.btn_review_match.setEnabled(False)
        act_row.addWidget(self.btn_review_match)
        self.btn_manage_matches = make_button("管理对局…", tip="补建/删除对局、编辑备注、归属旧事件")
        self.btn_manage_matches.clicked.connect(self._manage_matches)
        act_row.addWidget(self.btn_manage_matches)
        match_card.vbox.addLayout(act_row)
        left.addWidget(match_card, 5)

        # 完整会话时间线
        tl_card = Card("完整会话时间线")
        self.timeline_table = QTableWidget(0, 4)
        self.timeline_table.setHorizontalHeaderLabels(["时间", "类型", "内容", "详情"])
        self.timeline_table.verticalHeader().setVisible(False)
        self.timeline_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.timeline_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.timeline_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.timeline_table.setAlternatingRowColors(True)
        self.timeline_table.setWordWrap(False)
        th = self.timeline_table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        th.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        th.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.timeline_table.setColumnWidth(0, 66)
        self.timeline_table.setColumnWidth(1, 50)
        tl_card.vbox.addWidget(self.timeline_table, 1)
        left.addWidget(tl_card, 6)

        # 会话事件（带归属筛选）
        ev_card = Card("会话事件")
        frow = QHBoxLayout()
        frow.setSpacing(8)
        frow.addWidget(QLabel("显示"))
        self.event_filter_combo = QComboBox()
        self.event_filter_combo.setMinimumWidth(160)
        self.event_filter_combo.addItem("全部事件", "all")
        self.event_filter_combo.currentIndexChanged.connect(self._on_event_filter_changed)
        frow.addWidget(self.event_filter_combo, 1)
        ev_card.vbox.addLayout(frow)
        self.event_table = QTableWidget(0, 5)
        self.event_table.setHorizontalHeaderLabels(["时间", "事件", "归属", "心率", "音效"])
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.event_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.event_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.event_table.setAlternatingRowColors(True)
        self.event_table.setWordWrap(False)
        eh = self.event_table.horizontalHeader()
        for c, w in ((0, 56), (2, 68), (3, 46), (4, 56)):
            eh.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self.event_table.setColumnWidth(c, w)
        eh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ev_card.vbox.addWidget(self.event_table, 1)
        self.event_info = QLabel("暂无事件记录")
        self.event_info.setObjectName("muted")
        self.event_info.setWordWrap(True)
        ev_card.vbox.addWidget(self.event_info)
        right.addWidget(ev_card, 3)

        # 会话备注
        note_card = Card("会话备注")
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("记录本次会话的情况、感受或赛后想法…")
        self.notes_edit.setEnabled(False)
        self.notes_edit.textChanged.connect(self._on_notes_edited)
        note_card.vbox.addWidget(self.notes_edit, 1)
        nrow = QHBoxLayout()
        self.note_status = QLabel("")
        self.note_status.setObjectName("muted")
        nrow.addWidget(self.note_status, 1)
        self.btn_save_note = make_button("保存备注", "primary")
        self.btn_save_note.clicked.connect(self._save_notes)
        self.btn_save_note.setEnabled(False)
        nrow.addWidget(self.btn_save_note)
        note_card.vbox.addLayout(nrow)
        right.addWidget(note_card, 2)

        body.addLayout(left, 11)
        body.addLayout(right, 9)
        lay.addLayout(body, 1)

    # ---------------- 对局列表 ----------------
    def _selected_match(self) -> dict | None:
        rows = self.match_table.selectionModel().selectedRows() if self.match_table.selectionModel() else []
        if not rows:
            return None
        it = self.match_table.item(rows[0].row(), 0)
        mid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((m for m in self._matches if m["id"] == mid), None)

    def _on_match_selected(self) -> None:
        m = self._selected_match()
        self._loading_match_note = True
        if m is None:
            self._sel_match_id = ""
            self.match_note_edit.clear()
            self.match_note_edit.setEnabled(False)
            self.btn_save_match_note.setEnabled(False)
            self.btn_review_match.setEnabled(False)
        else:
            self._sel_match_id = m["id"]
            self.match_note_edit.setText(m.get("note") or "")
            self.match_note_edit.setEnabled(True)
            self.btn_save_match_note.setEnabled(True)
            self.btn_review_match.setEnabled(True)
            self.match_status_label.setText(
                f"已选对局 #{m.get('match_no')} · 双击或点击「进入对局复盘」查看该对局曲线")
        self._loading_match_note = False

    def _select_match_row(self, mid: str) -> bool:
        for r in range(self.match_table.rowCount()):
            it = self.match_table.item(r, 0)
            if it and it.data(Qt.ItemDataRole.UserRole) == mid:
                self.match_table.selectRow(r)
                return True
        return False

    def _match_duration_ms(self, m: dict, st=None) -> int:
        if st is not None and st.active_match and m["id"] == st.active_match["id"] \
                and m.get("end_epoch") is None:
            return max(0, int(st.active_match_elapsed_ms))
        start, end = stats_mod.match_bounds(m, now_mono=time.monotonic(), now_epoch=time.time())
        return max(0, int(round((end - start) * 1000)))

    def _rebuild_match_table(self, matches: list[dict], st) -> None:
        prev_mid = self._sel_match_id
        self.match_table.blockSignals(True)
        self.match_table.clearContents()
        self.match_table.setRowCount(len(matches))
        for r, m in enumerate(matches):
            active = m.get("status") == "active" or m.get("end_epoch") is None
            game_name = m.get("game_name") or st.game_name or "--"
            vals = [
                f"#{m.get('match_no')}",
                game_name,
                self._fmt_clock(m.get("start_epoch")) if m.get("start_epoch") else "--",
                "—" if active else self._fmt_clock(m.get("end_epoch")),
                fmt_duration(self._match_duration_ms(m, st)),
                "进行中" if active else "已完成",
                m.get("note") or "",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c in (0, 2, 3, 4, 5):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, m["id"])
                if c == 5 and active:
                    it.setForeground(QColor(theme.ACCENT))
                if c in (1, 6):
                    it.setToolTip(str(v))
                self.match_table.setItem(r, c, it)
        self.match_table.blockSignals(False)
        restored = bool(prev_mid) and self._select_match_row(prev_mid)
        if not restored:
            if len(matches) == 0:
                self.match_status_label.setText("本会话还没有对局：游戏中按 F1 或到首页点击「开始对局」")
            else:
                self.match_status_label.setText("双击对局行进入该对局复盘")
        self._on_match_selected()

    def _update_active_match_row(self, matches: list[dict], st) -> None:
        if not st.active_match:
            return
        for r, m in enumerate(matches):
            if m["id"] == st.active_match["id"]:
                it = self.match_table.item(r, 4)
                if it:
                    it.setText(fmt_duration(self._match_duration_ms(m, st)))
                break

    def _save_match_note(self) -> None:
        m = self._selected_match()
        if not m:
            return
        text = self.match_note_edit.text().strip()
        try:
            self.app.db.update_match(m["id"], note=text)
        except Exception as exc:  # noqa: BLE001
            self.match_status_label.setText(f"保存备注失败：{exc}")
            return
        m["note"] = text
        self._sig_match = None
        self._sig_timeline = None
        self.refresh()
        self.match_status_label.setText(f"对局 #{m.get('match_no')} 备注已保存")

    def _review_match(self) -> None:
        m = self._selected_match()
        if not m or not self._sid:
            return
        self.app.open_review(self._sid, match_id=m["id"])

    def _manage_matches(self) -> None:
        if not self._sid:
            return
        dlg = MatchManagerDialog(self, self.app, self._sid)
        dlg.exec()
        if dlg.changed:
            self.app.emit_change("sessions")
            self._sig_match = self._sig_timeline = self._sig_event = None
            self._filter_sig = None
            self.refresh()

    def _open_review(self) -> None:
        if self._sid:
            self.app.open_review(self._sid)

    # ---------------- 会话事件 ----------------
    def _sync_event_filter(self, matches: list[dict]) -> None:
        sig = tuple((m["id"], m["match_no"]) for m in matches)
        if sig == self._filter_sig:
            return
        self._filter_sig = sig
        cur = self.event_filter_combo.currentData() or self._event_filter_key or "all"
        self.event_filter_combo.blockSignals(True)
        self.event_filter_combo.clear()
        self.event_filter_combo.addItem("全部事件", "all")
        self.event_filter_combo.addItem("仅会话事件", "session")
        for m in matches:
            self.event_filter_combo.addItem(f"对局 #{m['match_no']}", f"match:{m['id']}")
        idx = self.event_filter_combo.findData(cur)
        if idx < 0:
            idx = 0
        self.event_filter_combo.setCurrentIndex(idx)
        self.event_filter_combo.blockSignals(False)
        self._event_filter_key = self.event_filter_combo.currentData() or "all"
        self._sig_event = None

    def _on_event_filter_changed(self) -> None:
        self._event_filter_key = self.event_filter_combo.currentData() or "all"
        self._sig_event = None
        self.refresh()

    def _filtered_events(self) -> list[dict]:
        key = self._event_filter_key
        if key == "session":
            return [e for e in self._events if not e.get("match_id")]
        if key.startswith("match:"):
            mid = key.split(":", 1)[1]
            return [e for e in self._events if e.get("match_id") == mid]
        return list(self._events)

    def _update_events(self, matches: list[dict], events: list[dict]) -> None:
        self._sync_event_filter(matches)
        match_nos = {m["id"]: m.get("match_no") for m in matches}
        shown = self._filtered_events()
        sig = (
            self._event_filter_key,
            tuple((e.get("id"), e.get("match_id"), e.get("sound_played"),
                   e.get("event_name_snapshot"), e.get("heart_rate"), e.get("elapsed_ms"))
                  for e in shown),
            tuple(sorted(match_nos.items())),
        )
        n_session = sum(1 for e in events if not e.get("match_id"))
        n_match = len(events) - n_session
        if len(events) == 0:
            self.event_info.setText("暂无事件记录：对局中按事件快捷键或点击首页事件按钮记录")
        else:
            part = f"共 {len(events)} 条 · 会话事件 {n_session} 条 · 对局事件 {n_match} 条"
            if self._event_filter_key != "all":
                part += f" · 当前显示 {len(shown)} 条"
            self.event_info.setText(part)
        if sig == self._sig_event:
            return
        self._sig_event = sig
        self.event_table.setRowCount(len(shown))
        for r, ev in enumerate(shown):
            mid = ev.get("match_id")
            owner = f"对局 #{match_nos.get(mid)}" if mid and mid in match_nos else ("会话" if not mid else "对局")
            vals = [
                fmt_duration(ev.get("elapsed_ms") or 0),
                ev.get("event_name_snapshot") or "",
                owner,
                str(ev.get("heart_rate")) if ev.get("heart_rate") is not None else "--",
                "已播放" if ev.get("sound_played") else "—",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c != 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 2:
                    it.setForeground(QColor(theme.ACCENT if mid else theme.ORANGE))
                if c == 1:
                    qc = QColor(ev.get("color_snapshot") or theme.ACCENT)
                    if qc.isValid():
                        it.setForeground(qc)
                    it.setToolTip(str(v))
                self.event_table.setItem(r, c, it)

    # ---------------- 完整会话时间线 ----------------
    def _build_timeline_nodes(self, phases: list[dict], matches: list[dict],
                              events: list[dict], anchors: list[dict]) -> list[dict]:
        match_nos = {m["id"]: m.get("match_no") for m in matches}
        nodes: list[dict] = []
        for ph in phases:
            kind = ph.get("phase") or ""
            label = PHASE_CN.get(kind, kind)
            start = ph.get("start_epoch")
            if start is None:
                continue
            detail = (f"至 {self._fmt_clock(ph.get('end_epoch'))} · 时长 {fmt_duration(ph.get('duration_ms') or 0)}"
                      if ph.get("end_epoch") else "进行中")
            if kind == "baseline":
                detail += " · 不计入游戏时长"
            nodes.append({"epoch": float(start), "prio": 0, "type": "阶段", "content": label,
                          "detail": detail, "color": theme.MUTED})
        for m in matches:
            no = m.get("match_no")
            game_name = m.get("game_name") or "--"
            start = m.get("start_epoch")
            if start is not None:
                nodes.append({"epoch": float(start), "prio": 1, "type": "对局",
                              "content": f"对局 #{no} 开始 · {game_name}",
                              "detail": "已结束" if m.get("end_epoch") is not None else "进行中",
                              "color": theme.ACCENT})
            end = m.get("end_epoch")
            if end is not None:
                dur_ms = self._match_duration_ms(m)
                n_ev = sum(1 for e in events if e.get("match_id") == m["id"])
                nodes.append({"epoch": float(end), "prio": 1, "type": "对局",
                              "content": f"对局 #{no} 结束 · {game_name}",
                              "detail": f"时长 {fmt_duration(dur_ms)} · 事件 {n_ev} 条",
                              "color": theme.ACCENT})
        for ev in events:
            mid = ev.get("match_id")
            owner = f"对局 #{match_nos.get(mid)}" if mid and mid in match_nos else ("会话" if not mid else "对局")
            src = {"hotkey": "按键", "manual": "手动"}.get(ev.get("source") or "", ev.get("source") or "")
            detail = (f"归属：{owner} · 心率 {ev.get('heart_rate') if ev.get('heart_rate') is not None else '--'} BPM"
                      f" · 游戏时间 {fmt_duration(ev.get('elapsed_ms') or 0)}" + (f" · {src}" if src else ""))
            qc = QColor(ev.get("color_snapshot") or theme.ACCENT)
            nodes.append({"epoch": float(ev.get("timestamp_epoch") or 0), "prio": 2, "type": "事件",
                          "content": ev.get("event_name_snapshot") or "事件",
                          "detail": detail, "color": qc.name() if qc.isValid() else theme.ACCENT})
        for a in anchors:
            mid = a.get("match_id")
            owner = f"对局 #{match_nos.get(mid)}" if mid and mid in match_nos else "会话（旧锚点）"
            nodes.append({"epoch": float(a.get("wall_clock_epoch") or 0), "prio": 3, "type": "锚点",
                          "content": f"同步锚点 #{a.get('anchor_no')}",
                          "detail": f"归属：{owner}",
                          "color": theme.PURPLE})
        nodes.sort(key=lambda n: (n["epoch"], n["prio"]))
        return nodes

    def _update_timeline(self, phases: list[dict], matches: list[dict],
                         events: list[dict], anchors: list[dict]) -> None:
        sig = (
            tuple((p.get("id"), p.get("phase"), p.get("start_epoch"), p.get("end_epoch"),
                   p.get("duration_ms"), p.get("start_elapsed_ms")) for p in phases),
            tuple((m["id"], m.get("match_no"), m.get("game_name"), m.get("start_epoch"),
                   m.get("end_epoch"), m.get("status"), m.get("start_mono_ns"),
                   m.get("end_mono_ns")) for m in matches),
            tuple((e.get("id"), e.get("match_id"), e.get("event_name_snapshot"),
                   e.get("timestamp_epoch"), e.get("elapsed_ms"), e.get("heart_rate"),
                   e.get("sound_played"), e.get("source"), e.get("color_snapshot"))
                  for e in events),
            tuple((a.get("id"), a.get("anchor_no"), a.get("wall_clock_epoch"),
                   a.get("match_id")) for a in anchors),
        )
        if sig == self._sig_timeline:
            return
        self._sig_timeline = sig
        nodes = self._build_timeline_nodes(phases, matches, events, anchors)
        sb = self.timeline_table.verticalScrollBar()
        sb_pos = sb.value()
        self.timeline_table.setRowCount(len(nodes))
        for r, n in enumerate(nodes):
            vals = [self._fmt_clock(n["epoch"]), n["type"], n["content"], n["detail"]]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c in (0, 1):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 0:
                    it.setForeground(QColor(theme.MUTED))
                elif c == 1:
                    it.setForeground(QColor(n["color"]))
                elif c == 2:
                    it.setForeground(QColor(n["color"]))
                    it.setToolTip(str(v))
                elif c == 3:
                    it.setForeground(QColor(theme.MUTED))
                    it.setToolTip(str(v))
                self.timeline_table.setItem(r, c, it)
        sb.setValue(sb_pos)

    # ---------------- 概览与统计 ----------------
    def _update_overview(self, st, sess: dict, events: list[dict], matches: list[dict]) -> None:
        phase = st.phase
        plabel = theme.PHASE_LABEL.get(phase, phase)
        if phase != self._phase_pill_phase:
            self._phase_pill_phase = phase
            self.phase_pill.set(plabel, {
                "baseline": "purple", "gaming": "success", "paused": "warning",
                "recovery": "info", "idle": "neutral"}.get(phase, "neutral"))
        self.game_label.setText(st.game_name + (f" · {st.game_mode}" if st.game_mode else ""))
        start_txt = self._format_start(sess)
        total_ms = stats_mod.session_record_duration_ms(sess)
        self.meta_label.setText(
            f"开始时间：{start_txt}　·　会话总记录时长 {fmt_duration(total_ms)}"
            f"　·　有效游戏时长 {fmt_duration(st.elapsed_ms)}")
        if phase == "baseline":
            self.info_label.setText(
                f"当前阶段：赛前基线 · 剩余 {fmt_duration(st.baseline_rem_ms)}（基线不计入游戏时长）")
        elif phase == "recovery":
            self.info_label.setText(
                f"当前阶段：赛后恢复 · 剩余 {fmt_duration(st.recovery_rem_ms)} · 游戏时长已锁定")
        elif phase == "paused":
            self.info_label.setText(
                f"当前阶段：已暂停（暂停期间不计入有效游戏时长） · 有效点 {st.valid_count}"
                f" · 数据中断 {st.gap_count} 次")
        else:
            extra = f"当前阶段：游戏记录中 · 有效点 {st.valid_count} · 数据中断 {st.gap_count} 次"
            if st.active_match:
                extra += f" · 当前对局 #{st.active_match.get('match_no')}（{fmt_duration(st.active_match_elapsed_ms)}）"
            self.info_label.setText(extra)

        now = time.monotonic()
        if phase != "baseline" and (self._live_stats is None or now - self._live_stats_at >= 1.0):
            try:
                self._live_stats = stats_mod.compute_session_stats(
                    self.app.db, self._sid, self.app.cfg.data.expected_interval_ms)
            except Exception:  # noqa: BLE001
                self._live_stats = None
            self._live_stats_at = now
        live = self._live_stats or {}
        if phase == "baseline":
            for k in ("avg", "max", "min", "points", "missing", "integrity"):
                self.stat_cards[k].set_value("--")
        else:
            avg, mx, mn = live.get("average_bpm"), live.get("max_bpm"), live.get("min_bpm")
            self.stat_cards["avg"].set_value(fmt_num(avg))
            self.stat_cards["max"].set_value(fmt_num(mx, 0))
            self.stat_cards["min"].set_value(fmt_num(mn, 0))
            self.stat_cards["points"].set_value(str(live.get("valid_points") or 0))
            ratio = float(live.get("missing_ratio") or 0.0)
            self.stat_cards["missing"].set_value(f"{ratio * 100:.1f}%",
                                                 theme.ORANGE if ratio > 0.10 else None)
            integ = live.get("integrity_status") or "complete"
            integ_color = {"complete": None, "partial": theme.ORANGE,
                           "interrupted": theme.RED}.get(integ)
            self.stat_cards["integrity"].set_value(theme.INTEGRITY_LABEL.get(integ, integ), integ_color)
            self.stat_cards["integrity"].value_label.setStyleSheet(
                f"font-size: 16px; color: {integ_color};" if integ_color else "font-size: 16px;")
        self.stat_cards["events"].set_value(str(len(events)))
        self.stat_cards["matches"].set_value(str(len(matches)))

    @staticmethod
    def _format_start(sess: dict) -> str:
        try:
            return datetime.fromisoformat(sess.get("start_time_local") or "").strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            lo = sess.get("start_time_local")
            if lo:
                return str(lo)[:19]
        try:
            return datetime.fromtimestamp(float(sess.get("start_epoch") or 0)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            return "--"

    @staticmethod
    def _fmt_clock(epoch) -> str:
        try:
            return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            return "--"

    # ---------------- 备注 ----------------
    def _on_notes_edited(self) -> None:
        if not self._loading_notes:
            self.note_status.setText("未保存")

    def _save_notes(self) -> None:
        sid = self._sid
        if not sid:
            return
        try:
            self.app.db.update_session(sid, notes=self.notes_edit.toPlainText().strip())
        except Exception as exc:  # noqa: BLE001
            self.note_status.setText(f"保存失败：{exc}")
            return
        self.note_status.setText("已保存")
        self.app.emit_change("sessions")

    # ---------------- 空闲状态 ----------------
    def _apply_idle(self) -> None:
        self.phase_pill.set("空闲", "neutral")
        self._phase_pill_phase = "idle"
        self.game_label.setText("当前没有进行中的会话")
        self.meta_label.setText("开始时间：--　·　会话总记录时长 00:00　·　有效游戏时长 00:00")
        self.info_label.setText("在首页·数据采集开始一场记录后，这里会显示本次会话的管理工作台。")
        for c in self.stat_cards.values():
            c.set_value("--")
        self.stat_cards["integrity"].value_label.setStyleSheet("font-size: 16px;")
        self.btn_manage.setEnabled(False)
        self.btn_review.setEnabled(False)
        self.btn_manage_matches.setEnabled(False)
        self.btn_review_match.setEnabled(False)
        self.btn_save_match_note.setEnabled(False)
        self.match_note_edit.clear()
        self.match_note_edit.setEnabled(False)
        self.match_status_label.setText("当前没有进行中的会话")
        self.match_table.setRowCount(0)
        self.timeline_table.setRowCount(0)
        self.event_table.setRowCount(0)
        self.event_info.setText("暂无事件记录")
        self.event_filter_combo.blockSignals(True)
        self.event_filter_combo.clear()
        self.event_filter_combo.addItem("全部事件", "all")
        self.event_filter_combo.blockSignals(False)
        self._loading_notes = True
        self.notes_edit.clear()
        self._loading_notes = False
        self.notes_edit.setEnabled(False)
        self.btn_save_note.setEnabled(False)
        self.note_status.setText("")

    # ---------------- 刷新 ----------------
    def refresh(self) -> None:
        st = self.app.engine.snapshot()
        phase = st.phase
        sid = st.session_id if phase != "idle" else ""
        if not sid:
            if self._active is not False:
                self._clear_runtime()
                self._apply_idle()
                self._active = False
            return

        if sid != self._sid or self._active is False:
            self._sid = sid
            self._sel_match_id = ""
            self._sig_match = self._sig_timeline = self._sig_event = None
            self._filter_sig = None
            self._event_filter_key = "all"
            self._live_stats = None
            self._live_stats_at = 0.0
            sess0 = self.app.db.get_session(sid) or {}
            self._loading_notes = True
            self.notes_edit.setPlainText(sess0.get("notes") or "")
            self._loading_notes = False
            self.note_status.setText("")
            self.notes_edit.setEnabled(True)
            self.btn_save_note.setEnabled(True)
        self._active = True
        self.btn_manage.setEnabled(True)
        self.btn_review.setEnabled(True)
        self.btn_manage_matches.setEnabled(True)

        sess = self.app.db.get_session(sid) or {}
        phases = self.app.db.list_phases(sid)
        matches = self.app.db.list_matches_asc(sid)
        events = self.app.db.list_events(sid)
        anchors = self.app.db.list_sync_anchors(sid)
        self._phases, self._matches, self._events, self._anchors = phases, matches, events, anchors

        self._update_overview(st, sess, events, matches)

        match_sig = (
            st.game_name,
            tuple((m["id"], m.get("match_no"), m.get("game_name"), m.get("start_epoch"),
                   m.get("end_epoch"), m.get("status"), m.get("note") or "",
                   m.get("start_mono_ns"), m.get("end_mono_ns")) for m in matches),
        )
        if match_sig != self._sig_match:
            self._sig_match = match_sig
            self._rebuild_match_table(matches, st)
        else:
            self._update_active_match_row(matches, st)

        self._update_timeline(phases, matches, events, anchors)
        self._update_events(matches, events)

    def _clear_runtime(self) -> None:
        self._sid = ""
        self._matches = []
        self._events = []
        self._phases = []
        self._anchors = []
        self._sel_match_id = ""
        self._sig_match = self._sig_timeline = self._sig_event = None
        self._filter_sig = None
        self._event_filter_key = "all"
        self._live_stats = None
        self._live_stats_at = 0.0
