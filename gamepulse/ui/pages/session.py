"""当前会话管理：阶段时间线、暂停/恢复/结束、备注、最近事件。"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from .. import theme
from ..dialogs import EndSessionDialog, end_session_with_prompt
from ..widgets import Card, Pill, fmt_duration, make_button

PHASE_CN = {"baseline": "赛前基线", "gaming": "游戏", "paused": "暂停", "recovery": "赛后恢复"}


class SessionPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._loaded_sid = ""
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(400)

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)
        title = QLabel("当前会话")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        top = Card()
        row1 = QHBoxLayout()
        self.game_label = QLabel("当前没有进行中的会话")
        self.game_label.setStyleSheet("font-size: 18px; font-weight: 600;")
        row1.addWidget(self.game_label, 1)
        self.phase_pill = Pill("空闲", "neutral")
        row1.addWidget(self.phase_pill)
        top.vbox.addLayout(row1)
        self.timer_label = QLabel("00:00")
        self.timer_label.setObjectName("timer")
        top.vbox.addWidget(self.timer_label)
        self.info_label = QLabel("在首页开始一场记录后，这里会显示详细阶段与数据。")
        self.info_label.setObjectName("muted")
        self.info_label.setWordWrap(True)
        top.vbox.addWidget(self.info_label)
        btns = QHBoxLayout()
        self.btn_pause = make_button("暂停", "warning")
        self.btn_resume = make_button("恢复", "success")
        self.btn_skip = make_button("跳过基线")
        self.btn_end = make_button("结束记录", "danger")
        self.btn_finish = make_button("完成恢复期", "primary")
        for b in (self.btn_pause, self.btn_resume, self.btn_skip, self.btn_end, self.btn_finish):
            btns.addWidget(b)
        btns.addStretch(1)
        self.btn_pause.clicked.connect(lambda: self.app.engine.pause())
        self.btn_resume.clicked.connect(lambda: self.app.engine.resume())
        self.btn_skip.clicked.connect(lambda: self.app.engine.skip_baseline())
        self.btn_finish.clicked.connect(self._finish_recovery)
        self.btn_end.clicked.connect(self._end)
        top.vbox.addLayout(btns)
        lay.addWidget(top)

        body = QHBoxLayout()
        body.setSpacing(14)
        left = Card("记录阶段时间线")
        self.phase_table = QTableWidget(0, 5)
        self.phase_table.setHorizontalHeaderLabels(["阶段", "开始时间", "结束时间", "起始进度", "时长"])
        self.phase_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.phase_table.verticalHeader().setVisible(False)
        self.phase_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.phase_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.phase_table.setAlternatingRowColors(True)
        left.vbox.addWidget(self.phase_table)
        self.data_label = QLabel("")
        self.data_label.setObjectName("muted")
        left.vbox.addWidget(self.data_label)
        body.addWidget(left, 3)

        right = QVBoxLayout()
        right.setSpacing(14)
        ev_card = Card("本场事件")
        self.event_table = QTableWidget(0, 4)
        self.event_table.setHorizontalHeaderLabels(["时间", "事件", "心率", "音效"])
        self.event_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.event_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.event_table.setAlternatingRowColors(True)
        ev_card.vbox.addWidget(self.event_table)
        right.addWidget(ev_card, 3)

        note_card = Card("会话备注")
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("记录本场游戏的情况、感受或赛后想法…")
        note_card.vbox.addWidget(self.notes_edit)
        nrow = QHBoxLayout()
        self.btn_save_note = make_button("保存备注", "primary")
        self.btn_save_note.clicked.connect(self._save_notes)
        nrow.addStretch(1)
        nrow.addWidget(self.btn_save_note)
        note_card.vbox.addLayout(nrow)
        right.addWidget(note_card, 2)
        body.addLayout(right, 2)
        lay.addLayout(body, 1)

    def _save_notes(self) -> None:
        st = self.app.engine.snapshot()
        sid = st.session_id
        if not sid:
            QMessageBox.information(self, "提示", "当前没有进行中的会话")
            return
        self.app.db.update_session(sid, notes=self.notes_edit.toPlainText().strip())
        QMessageBox.information(self, "已保存", "会话备注已保存")

    def _finish_recovery(self) -> None:
        res = self.app.engine.finish_recovery()
        if res.get("ok"):
            self.app.emit_change("sessions")
            sid = res.get("session_id")
            if sid:
                r = QMessageBox.question(self, "会话完成", "恢复期已结束，会话已保存。是否进入单场复盘？",
                                         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if r == QMessageBox.StandardButton.Yes:
                    self.app.open_review(sid)

    def _end(self) -> None:
        st = self.app.engine.snapshot()
        text = (f"游戏：{st.game_name}\n有效游戏时长：{fmt_duration(st.elapsed_ms)}\n"
                f"最近有效心率：{st.latest_valid_bpm or '--'} BPM")
        dlg = EndSessionDialog(self, text, self.app.cfg.data.recovery_seconds)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        enter, sec = dlg.values()
        res = end_session_with_prompt(self.app, self, enter, sec)
        if res and res.get("ok") and res.get("phase") == "idle":
            self.app.emit_change("sessions")
            sid = res.get("session_id")
            if sid:
                r = QMessageBox.question(self, "会话完成", "会话已保存。是否进入单场复盘？",
                                         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if r == QMessageBox.StandardButton.Yes:
                    self.app.open_review(sid)

    def refresh(self) -> None:
        st = self.app.engine.snapshot()
        phase = st.phase
        self.phase_pill.set(theme.PHASE_LABEL.get(phase, phase), {
            "idle": "neutral", "baseline": "purple", "gaming": "success",
            "paused": "warning", "recovery": "info"}.get(phase, "neutral"))
        self.btn_pause.setEnabled(phase == "gaming")
        self.btn_resume.setEnabled(phase == "paused")
        self.btn_skip.setEnabled(phase == "baseline")
        self.btn_end.setEnabled(phase in ("gaming", "paused"))
        self.btn_finish.setEnabled(phase == "recovery")
        self.btn_save_note.setEnabled(bool(st.session_id))
        if phase == "idle":
            self.game_label.setText("当前没有进行中的会话")
            self.timer_label.setText("00:00")
            self.info_label.setText("在首页开始一场记录后，这里会显示详细阶段与数据。")
            self.phase_table.setRowCount(0)
            self.event_table.setRowCount(0)
            self.data_label.setText("")
            if self._loaded_sid:
                self._loaded_sid = ""
                self.notes_edit.clear()
            return
        sid = st.session_id
        self.game_label.setText(st.game_name + (f" · {st.game_mode}" if st.game_mode else ""))
        self.timer_label.setText(fmt_duration(st.elapsed_ms))
        extra = ""
        if phase == "baseline":
            extra = f"赛前基线剩余 {fmt_duration(st.baseline_rem_ms)}"
        elif phase == "recovery":
            extra = f"赛后恢复期剩余 {fmt_duration(st.recovery_rem_ms)}"
        elif phase == "paused":
            extra = "已暂停，暂停时长不计入有效游戏时长"
        else:
            extra = "游戏记录中"
        extra += f" · 有效点 {st.valid_count} · 数据中断 {st.gap_count} 次"
        self.info_label.setText(extra)

        phases = self.app.db.list_phases(sid)
        self.phase_table.setRowCount(len(phases))
        for r, ph in enumerate(phases):
            elapsed = 0 if ph["end_utc"] is None else None
            vals = [
                PHASE_CN.get(ph["phase"], ph["phase"]),
                datetime.fromtimestamp(ph["start_epoch"]).strftime("%H:%M:%S"),
                datetime.fromtimestamp(ph["end_epoch"]).strftime("%H:%M:%S") if ph.get("end_epoch") else "进行中",
                fmt_duration(ph.get("start_elapsed_ms") or 0) if ph["phase"] != "baseline" else "--",
                fmt_duration(ph.get("duration_ms")) if ph.get("duration_ms") is not None else "进行中",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.phase_table.setItem(r, c, it)

        evs = self.app.db.list_events(sid)
        self.event_table.setRowCount(len(evs))
        for r, ev in enumerate(evs):
            vals = [fmt_duration(ev.get("elapsed_ms") or 0), ev["event_name_snapshot"],
                    str(ev.get("heart_rate") or "--"),
                    "已播放" if ev.get("sound_played") else ("无音效" if not ev.get("sound_played") else "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c != 1:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.event_table.setItem(r, c, it)

        if sid != self._loaded_sid:
            self._loaded_sid = sid
            row = self.app.db.get_session(sid) or {}
            self.notes_edit.setPlainText(row.get("notes") or "")
        counts = self.app.db.stats_counts()
        self.data_label.setText(
            f"会话 ID：{sid[:8]}… · 事件 {len(evs)} 条 · 数据库共保存会话 {counts['sessions']} 场 / 采样 {counts['samples']} 条")
