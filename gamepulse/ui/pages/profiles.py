"""游戏配置管理：模板 CRUD、复制、默认配置、导入导出。"""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QVBoxLayout, QWidget)

from ... import paths
from ..widgets import Card, make_button


class ProfilesPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._current_pid: int | None = None
        self._dirty = False
        self._loading = False
        self._build()
        self.app.subscribe("profiles", lambda *_: self.refresh())

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel("游戏配置管理")
        title.setObjectName("pageTitle")
        lay.addWidget(title)
        hint = QLabel("为每款游戏保存独立的事件 / 快捷键 / 音效模板；修改模板不影响已保存的历史会话。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(14)
        left = Card("配置列表")
        self.listw = QListWidget()
        self.listw.currentRowChanged.connect(self._on_select)
        left.vbox.addWidget(self.listw, 1)
        grid = QHBoxLayout()
        for text, fn in (("新建", self._new), ("复制", self._copy), ("设为默认", self._set_default),
                         ("删除", self._delete)):
            b = make_button(text, "danger" if text == "删除" else None)
            b.clicked.connect(fn)
            grid.addWidget(b)
        left.vbox.addLayout(grid)
        irow = QHBoxLayout()
        b_imp = make_button("导入 JSON")
        b_imp.clicked.connect(self._import)
        b_exp = make_button("导出 JSON")
        b_exp.clicked.connect(self._export)
        irow.addWidget(b_imp)
        irow.addWidget(b_exp)
        left.vbox.addLayout(irow)
        left.setFixedWidth(320)
        body.addWidget(left)

        right = Card("配置详情")
        form = QFormLayout()
        form.setSpacing(10)
        self.name_edit = QLineEdit()
        form.addRow("游戏名称", self.name_edit)
        self.mode_edit = QLineEdit()
        self.mode_edit.setPlaceholderText("开始会话时默认填入的游戏模式（可留空）")
        form.addRow("默认游戏模式", self.mode_edit)
        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setMaximumHeight(110)
        self.desc_edit.setPlaceholderText("配置说明（可选）")
        form.addRow("说明", self.desc_edit)
        self.name_edit.textChanged.connect(self._mark_dirty)
        self.mode_edit.textChanged.connect(self._mark_dirty)
        self.desc_edit.textChanged.connect(self._mark_dirty)
        right.vbox.addLayout(form)
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("muted")
        right.vbox.addWidget(self.meta_label)
        row = QHBoxLayout()
        b_save = make_button("保存", "primary")
        b_save.clicked.connect(self._save)
        row.addWidget(b_save)
        b_events = make_button("编辑")
        b_events.clicked.connect(self._goto_events)
        row.addWidget(b_events)
        row.addStretch(1)
        right.vbox.addLayout(row)
        right.vbox.addStretch(1)
        body.addWidget(right, 1)
        lay.addLayout(body, 1)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        profiles = self.app.db.list_profiles()
        keep = self._current_pid
        self.listw.blockSignals(True)
        self.listw.clear()
        row = 0
        for i, p in enumerate(profiles):
            label = f"{'★ ' if p.get('is_default') else '   '}{p['game_name']}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, p["id"])
            if p.get("is_default"):
                item.setForeground(Qt.GlobalColor.yellow)
            self.listw.addItem(item)
            if p["id"] == keep:
                row = i
        self.listw.blockSignals(False)
        if profiles:
            if keep is None:
                row = 0
            self.listw.setCurrentRow(row)
            self._load_current()
        else:
            self._current_pid = None
            self.meta_label.setText("暂无配置")

    def _on_select(self, row: int) -> None:
        self._load_current()

    def _load_current(self) -> None:
        item = self.listw.currentItem()
        if not item:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        p = self.app.db.get_profile(pid)
        if not p:
            return
        self._current_pid = pid
        self._loading = True
        self.name_edit.setText(p["game_name"])
        self.mode_edit.setText(p.get("game_mode") or "")
        self.desc_edit.setPlainText(p.get("description") or "")
        self._loading = False
        self._dirty = False
        ets = self.app.db.list_event_types(pid)
        self.meta_label.setText(
            f"配置 ID {pid} · 事件 {len(ets)} 个 · 创建于 {p.get('created_at', '')[:19]}"
            + ("　★ 当前默认配置" if p.get("is_default") else ""))

    def _save(self) -> None:
        if self._current_pid is None:
            return
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "游戏名称不能为空")
            return
        self.app.db.update_profile(self._current_pid, game_name=name,
                                   game_mode=self.mode_edit.text().strip(),
                                   description=self.desc_edit.toPlainText().strip())
        self._dirty = False
        self.app.emit_change("profiles")
        QMessageBox.information(self, "已保存", "配置已保存")

    def _mark_dirty(self, *_args) -> None:
        if self._loading:
            return
        self._dirty = True

    def has_unsaved_changes(self) -> bool:
        return bool(self._dirty)

    def _new(self) -> None:
        name, ok = QInputDialog.getText(self, "新建游戏配置", "游戏名称：")
        if not ok or not name.strip():
            return
        # 新增配置使用统一默认事件模板：F1 对局开始 / F2 对局结束
        pid = self.app.db.create_profile(name.strip(), "", "")
        self._current_pid = pid
        self.app.emit_change("profiles")

    def _copy(self) -> None:
        if self._current_pid is None:
            return
        src = self.app.db.get_profile(self._current_pid)
        name, ok = QInputDialog.getText(self, "复制配置", "新配置名称：",
                                        text=(src["game_name"] + " - 副本") if src else "")
        if not ok or not name.strip():
            return
        pid = self.app.db.copy_profile(self._current_pid, name.strip())
        self._current_pid = pid
        self.app.emit_change("profiles")

    def _set_default(self) -> None:
        if self._current_pid is None:
            return
        self.app.db.set_default_profile(self._current_pid)
        self.app.emit_change("profiles")

    def _delete(self) -> None:
        if self._current_pid is None:
            return
        profiles = self.app.db.list_profiles()
        if len(profiles) <= 1:
            QMessageBox.warning(self, "无法删除", "至少需要保留一个游戏配置")
            return
        p = self.app.db.get_profile(self._current_pid)
        r = QMessageBox.question(self, "确认删除",
                                 f"确定删除配置“{p['game_name']}”及其全部事件模板吗？\n（已保存的历史会话不受影响）",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        self.app.db.delete_profile(self._current_pid)
        self._current_pid = None
        self.app.emit_change("profiles")

    def _export(self) -> None:
        if self._current_pid is None:
            return
        p = self.app.db.get_profile(self._current_pid)
        default = str(paths.EXPORT_DIR / f"gamepulse_profile_{p['game_name']}.json")
        path, _ = QFileDialog.getSaveFileName(self, "导出配置", default, "JSON 文件 (*.json)")
        if not path:
            return
        data = self.app.db.export_profile(self._current_pid)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        QMessageBox.information(self, "导出成功", f"配置已导出到：\n{path}")

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", str(paths.EXPORT_DIR), "JSON 文件 (*.json)")
        if not path:
            return
        try:
            if len(open(path, "rb").read()) > self.app.cfg.data.max_import_file_mb * 1024 * 1024:
                QMessageBox.warning(self, "文件过大", "配置文件超过大小限制")
                return
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            pid = self.app.db.import_profile(data)
            self._current_pid = pid
            self.app.emit_change("profiles")
            QMessageBox.information(self, "导入成功", "配置已导入")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))

    def _goto_events(self) -> None:
        if self._current_pid is not None:
            self.app.goto("events", profile_id=self._current_pid)
