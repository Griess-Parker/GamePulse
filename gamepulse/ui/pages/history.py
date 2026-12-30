"""历史记录：查询、批量导出、备份、删除。"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ... import paths
from ...core import exporter, stats as stats_mod
from .. import theme
from ..dialogs import MatchManagerDialog
from ..widgets import fmt_duration, fmt_num, make_button


class HistoryPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._sessions: list[dict] = []
        self._build()
        self.app.subscribe("sessions", lambda *_: self.refresh())

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel("历史记录 · 记录会话")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索游戏 / 模式 / 备注…")
        self.search_edit.setFixedWidth(230)
        self.search_edit.returnPressed.connect(self.refresh)
        bar.addWidget(self.search_edit)
        self.game_combo = QComboBox()
        self.game_combo.setFixedWidth(160)
        self.game_combo.currentIndexChanged.connect(lambda: self.refresh())
        bar.addWidget(self.game_combo)
        b_refresh = make_button("刷新")
        b_refresh.clicked.connect(self.refresh)
        bar.addWidget(b_refresh)
        bar.addStretch(1)
        b_sum = make_button("导出摘要 CSV")
        b_sum.clicked.connect(self._export_summary)
        bar.addWidget(b_sum)
        b_backup = make_button("备份数据库")
        b_backup.clicked.connect(self._backup)
        bar.addWidget(b_backup)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels(
            ["开始时间", "游戏", "总记录时长", "平均", "最高", "最低", "有效点", "对局", "事件",
             "缺失", "完整性", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 165)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(lambda _: self._open_review())
        lay.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        b_open = make_button("打开会话复盘", "primary")
        b_open.clicked.connect(self._open_review)
        b_manage = make_button("管理对局")
        b_manage.clicked.connect(self._manage_matches)
        bottom.addWidget(b_manage)
        b_csv = make_button("导出原始心率 CSV")
        b_csv.clicked.connect(lambda: self._export("csv"))
        b_json = make_button("导出完整 JSON")
        b_json.clicked.connect(lambda: self._export("json"))
        b_del = make_button("删除选中记录", "danger")
        b_del.clicked.connect(self._delete)
        for b in (b_open, b_csv, b_json):
            bottom.addWidget(b)
        bottom.addStretch(1)
        bottom.addWidget(b_del)
        self.count_label = QLabel("")
        self.count_label.setObjectName("muted")
        bottom.insertWidget(0, self.count_label)
        lay.addLayout(bottom)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        games = self.app.db.list_session_games()
        cur = self.game_combo.currentText()
        self.game_combo.blockSignals(True)
        self.game_combo.clear()
        self.game_combo.addItem("全部游戏", "")
        for g in games:
            self.game_combo.addItem(g, g)
        idx = self.game_combo.findData(cur)
        if idx >= 0:
            self.game_combo.setCurrentIndex(idx)
        self.game_combo.blockSignals(False)
        game_filter = self.game_combo.currentData() or ""
        sessions = self.app.db.list_sessions(search=self.search_edit.text().strip(), game_name=game_filter)
        self._sessions = sessions
        match_counts = self.app.db.count_matches_by_session()
        self.table.setRowCount(len(sessions))
        for r, s in enumerate(sessions):
            start = s.get("start_time_local") or ""
            try:
                start = datetime.fromisoformat(start).strftime("%Y-%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                pass
            total_ms = stats_mod.session_record_duration_ms(s)
            vals = [
                start, s.get("game_name") or "--", fmt_duration(total_ms),
                fmt_num(s.get("average_bpm")), fmt_num(s.get("max_bpm"), 0), fmt_num(s.get("min_bpm"), 0),
                str(s.get("valid_points") or 0), str(match_counts.get(s["id"], 0)),
                str(s.get("event_count") or 0),
                f"{float(s.get('missing_ratio') or 0) * 100:.0f}%",
                theme.INTEGRITY_LABEL.get(s.get("integrity_status"), s.get("integrity_status") or "--"),
                theme.SESSION_STATUS_LABEL.get(s.get("status"), s.get("status") or "--"),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setData(Qt.ItemDataRole.UserRole, s["id"])
                if c not in (0, 1):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 10:
                    # 正常=中性灰，异常才高亮
                    color = {"complete": theme.MUTED, "partial": theme.ORANGE,
                             "interrupted": theme.RED}.get(s.get("integrity_status"), theme.TEXT)
                    it.setForeground(QColor(color))
                self.table.setItem(r, c, it)
        self.count_label.setText(f"共 {len(sessions)} 个记录会话")

    def _selected_ids(self) -> list[str]:
        ids = []
        for idx in self.table.selectionModel().selectedRows():
            it = self.table.item(idx.row(), 0)
            if it:
                ids.append(it.data(Qt.ItemDataRole.UserRole))
        return ids

    def _open_review(self) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择一个记录会话")
            return
        self.app.open_review(ids[0])

    def _manage_matches(self) -> None:
        ids = self._selected_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "提示", "请选择一个记录会话后再管理对局")
            return
        dlg = MatchManagerDialog(self, self.app, ids[0])
        dlg.exec()
        if dlg.changed:
            self.app.emit_change("sessions")
            self.refresh()

    def _export(self, kind: str) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择要导出的会话（可多选）")
            return
        if kind == "csv":
            suffix, ffilter = ".csv", "CSV 文件 (*.csv)"
        else:
            suffix, ffilter = ".json", "JSON 文件 (*.json)"
        default = str(paths.EXPORT_DIR / f"gamepulse_{len(ids)}sessions{suffix}")
        if len(ids) > 1:
            default = str(paths.EXPORT_DIR / f"gamepulse_export{suffix}")
        path, _ = QFileDialog.getSaveFileName(self, "导出", default, ffilter)
        if not path:
            return
        try:
            if len(ids) == 1:
                if kind == "csv":
                    exporter.export_samples_csv(self.app.db, ids[0], path)
                else:
                    exporter.export_session_json(self.app.db, ids[0], path)
            else:
                sess = [s for s in self._sessions if s["id"] in ids]
                if kind == "csv":
                    exporter.export_samples_csv(self.app.db, ids[0], path)
                else:
                    import json
                    data = [exporter.build_session_json(self.app.db, sid) for sid in ids]
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump({"format": "gamepulse-sessions", "version": 1, "sessions": data},
                                  f, ensure_ascii=False, indent=2)
            QMessageBox.information(self, "导出成功", f"已导出到：\n{path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))

    def _export_summary(self) -> None:
        if not self._sessions:
            QMessageBox.information(self, "提示", "当前没有可导出的会话")
            return
        default = str(paths.EXPORT_DIR / "gamepulse_sessions_summary.csv")
        path, _ = QFileDialog.getSaveFileName(self, "导出摘要", default, "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            exporter.export_sessions_summary_csv(self._sessions, path)
            QMessageBox.information(self, "导出成功", f"已导出到：\n{path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))

    def _backup(self) -> None:
        try:
            dest = self.app.db.backup()
            QMessageBox.information(self, "备份完成", f"数据库已备份到：\n{dest}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "备份失败", str(exc))

    def _delete(self) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先选择要删除的记录")
            return
        active = self.app.engine.snapshot().session_id
        if active and active in ids:
            QMessageBox.warning(self, "无法删除", "不能删除正在记录的会话，请先结束记录。")
            ids = [i for i in ids if i != active]
            if not ids:
                return
        r = QMessageBox.question(self, "确认删除",
                                 f"确定删除选中的 {len(ids)} 条记录会话吗？\n"
                                 f"所属对局、全部心率采样、事件、阶段与同步锚点将一并删除，此操作不可恢复。",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        for sid in ids:
            self.app.db.delete_session(sid)
        self.app.emit_change("sessions")
        self.refresh()
