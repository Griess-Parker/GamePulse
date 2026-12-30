"""事件管理：自定义事件、快捷键、音效、颜色、排序、冲突检测。

编辑采用“暂存 → 显式保存”模式，与游戏配置页保持一致：
新建/编辑/删除/上下移/启用勾选都只修改本地草稿并标记“有未保存的修改”，
点击右上角“保存修改”才写入数据库并刷新全局热键；可随时“撤销修改”。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...core.hotkeys import (find_conflicts, find_special_conflicts, is_valid_hotkey,
                             normalize_hotkey)
from ..dialogs import EventEditDialog
from ..widgets import make_button


class EventsPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._pid: int | None = None
        self._draft: list[dict] = []
        self._removed_ids: set[int] = set()
        self._dirty = False
        self._tmp_seq = -1
        self._build()
        self.app.subscribe("profiles", lambda *_: self.refresh_profiles())

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel("事件管理")
        title.setObjectName("pageTitle")
        lay.addWidget(title)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("游戏配置："))
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(260)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        bar.addWidget(self.profile_combo)
        self.dirty_label = QLabel("")
        bar.addWidget(self.dirty_label)
        bar.addStretch(1)
        self.btn_save = make_button("保存修改", "primary")
        self.btn_save.clicked.connect(self._save_clicked)
        bar.addWidget(self.btn_save)
        self.btn_revert = make_button("撤销修改")
        self.btn_revert.clicked.connect(self._revert_clicked)
        bar.addWidget(self.btn_revert)
        bar.addSpacing(8)
        self.active_label = QLabel("")
        self.active_label.setObjectName("muted")
        bar.addWidget(self.active_label)
        lay.addLayout(bar)
        self.conflict_label = QLabel("")
        self.conflict_label.setStyleSheet("color: #ffb74d; font-weight: 600;")
        self.conflict_label.setWordWrap(True)
        lay.addWidget(self.conflict_label)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["启用", "事件名称", "快捷键", "绑定功能", "音效", "音量", "颜色", "顺序"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(3, 128)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.doubleClicked.connect(lambda _: self._edit())
        lay.addWidget(self.table, 1)

        btns = QHBoxLayout()
        b_new = make_button("新建事件", "primary")
        b_new.clicked.connect(self._new)
        b_edit = make_button("编辑")
        b_edit.clicked.connect(self._edit)
        b_del = make_button("删除", "danger")
        b_del.clicked.connect(self._delete)
        b_up = make_button("上移")
        b_up.clicked.connect(lambda: self._move(-1))
        b_down = make_button("下移")
        b_down.clicked.connect(lambda: self._move(1))
        b_play = make_button("试听音效")
        b_play.clicked.connect(self._preview)
        for b in (b_new, b_edit, b_del, b_up, b_down, b_play):
            btns.addWidget(b)
        btns.addStretch(1)
        lay.addLayout(btns)
        hint = QLabel("改动先暂存，点击右上角“保存修改”后生效并更新全局快捷键；"
                      "「绑定功能」可把该行快捷键绑定为开始/结束对局（仍会记录事件，同一功能只能绑定一行）。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self._update_dirty_ui()

    # ---------------- 配置选择 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_profiles()

    def select_profile(self, pid: int) -> None:
        self.refresh_profiles(select_pid=pid)

    def refresh_profiles(self, select_pid: int | None = None) -> None:
        profiles = self.app.db.list_profiles()
        keep = select_pid if select_pid is not None else self._pid
        wanted = keep
        if wanted is None and profiles:
            aid = self.app.active_profile_id()
            wanted = aid if any(p["id"] == aid for p in profiles) else profiles[0]["id"]
        # 如果外部要求切换配置且存在未保存修改：先询问
        if wanted is not None and self._pid is not None and wanted != self._pid and self._dirty:
            if not self._confirm_unsaved():
                wanted = self._pid
                if select_pid is not None:
                    return
        if wanted is not None and not any(p["id"] == wanted for p in profiles):
            wanted = profiles[0]["id"] if profiles else None
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        target = 0
        for i, p in enumerate(profiles):
            self.profile_combo.addItem(p["game_name"] + ("（默认）" if p.get("is_default") else ""), p["id"])
            if p["id"] == wanted:
                target = i
        if profiles:
            self.profile_combo.setCurrentIndex(target)
        self.profile_combo.blockSignals(False)
        new_pid = self.profile_combo.currentData() if profiles else None
        if new_pid != self._pid:
            self._pid = new_pid
            self._reload_draft()
        elif not self._dirty:
            self._reload_draft()
        else:
            self._update_labels()

    def _on_profile_changed(self) -> None:
        new_pid = self.profile_combo.currentData()
        if new_pid == self._pid:
            return
        if self._dirty and not self._confirm_unsaved():
            self.profile_combo.blockSignals(True)
            idx = self.profile_combo.findData(self._pid)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)
            self.profile_combo.blockSignals(False)
            return
        self._pid = new_pid
        self._reload_draft()

    def _confirm_unsaved(self) -> bool:
        """返回 True 表示可以继续（已保存或已放弃）；False 表示取消操作。"""
        if not self._dirty:
            return True
        msg = QMessageBox(self)
        msg.setWindowTitle("有未保存的修改")
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setText("当前事件配置有未保存的修改，是否先保存？")
        b_save = msg.addButton("保存并继续", QMessageBox.ButtonRole.AcceptRole)
        b_discard = msg.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        b_cancel = msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is b_save:
            return self._save_draft()
        if clicked is b_discard:
            return True
        return False

    # ---------------- 草稿加载 / 渲染 ----------------
    def _reload_draft(self) -> None:
        self._removed_ids = set()
        self._tmp_seq = -1
        if self._pid is None:
            self._draft = []
        else:
            self._draft = [dict(x) for x in self.app.db.list_event_types(self._pid)]
        self._dirty = False
        self._render()

    def _render(self) -> None:
        self._update_labels()
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._draft))
        conflicts = find_conflicts(self._draft)
        for r, et in enumerate(self._draft):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if et.get("enabled") else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, et["id"])
            self.table.setItem(r, 0, chk)
            sound_txt = "开" if et.get("sound_enabled") else "关"
            if et.get("sound_enabled"):
                sound_txt += " · " + (et.get("sound_path") or "未选择")
            # 列：0 启用 1 名称 2 快捷键 3 绑定功能(下拉) 4 音效 5 音量 6 颜色 7 顺序
            cols = {
                1: et["name"],
                2: (et.get("hotkey") or "—").upper(),
                4: sound_txt,
                5: f"{int(round(float(et.get('volume', 0.8)) * 100))}%",
                6: et.get("color") or "",
                7: str(r + 1),
            }
            for c, v in cols.items():
                it = QTableWidgetItem(str(v))
                if c in (2, 4, 5, 6, 7):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 6:
                    col = QColor(et.get("color") or "#4FC3F7")
                    it.setForeground(col)
                    it.setBackground(QColor(col.red(), col.green(), col.blue(), 40))
                if c == 2 and et["id"] in conflicts:
                    it.setForeground(QColor("#ffb74d"))
                if c == 1 and et["id"] < 0:
                    it.setToolTip("新增事件（未保存）")
                self.table.setItem(r, c, it)
            combo = QComboBox()
            combo.addItem("无", "")
            combo.addItem("开始对局", "match_start")
            combo.addItem("结束对局", "match_end")
            cur = et.get("bind_function") or ""
            idx = combo.findData(cur)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.setToolTip("把该行的快捷键绑定为对局功能；触发时执行功能并照常记录本事件")
            combo.currentIndexChanged.connect(
                lambda _i, eid=et["id"], cb=combo: self._on_bind_changed(eid, cb))
            self.table.setCellWidget(r, 3, combo)
        self.table.blockSignals(False)
        self._update_dirty_ui()

    def _on_bind_changed(self, eid, combo: QComboBox) -> None:
        et = next((e for e in self._draft if e["id"] == eid), None)
        if et is None:
            return
        val = combo.currentData() or ""
        if val == (et.get("bind_function") or ""):
            return
        et["bind_function"] = val
        self._mark_dirty()
        self._update_labels()

    def _duplicate_bind_messages(self) -> list[str]:
        labels = {"match_start": "开始对局", "match_end": "结束对局"}
        groups: dict[str, list[str]] = {}
        for et in self._draft:
            fn = et.get("bind_function") or ""
            if fn:
                groups.setdefault(fn, []).append(et.get("name") or "未命名")
        msgs = []
        for fn, names in groups.items():
            if len(names) > 1:
                msgs.append(f"「{labels.get(fn, fn)}」按钮已绑定到多个事件行：{'、'.join(names)}")
        return msgs

    def _update_labels(self) -> None:
        if self._pid == self.app.active_profile_id():
            self.active_label.setText("当前正在使用的配置：是")
        else:
            self.active_label.setText("当前正在使用的配置：否（切换请在首页下拉框操作）")
        conflicts = find_conflicts(self._draft)
        if conflicts:
            parts = []
            for eid, other in conflicts.items():
                a = next((e for e in self._draft if e["id"] == eid), None)
                b = next((e for e in self._draft if e["id"] == other), None)
                if a and b:
                    parts.append(f"「{a['name']}」与「{b['name']}」均使用 {a.get('hotkey','').upper()}")
            self.conflict_label.setText("⚠ 快捷键冲突：" + "；".join(parts) + "。冲突事件中后一个不会注册，请修改其一。")
        else:
            self.conflict_label.setText("")
        missing = [et["name"] for et in self._draft if et.get("enabled") and not (et.get("hotkey") or "").strip()]
        if missing:
            self.conflict_label.setText(self.conflict_label.text() + f"　无快捷键事件（仅可手动点击触发）：{'、'.join(missing)}")
        c = self.app.cfg.data
        special_msgs = find_special_conflicts(
            self._draft,
            {"anchor": c.sync_anchor_hotkey or "f10", "calibrate": c.sync_calibrate_hotkey or "ctrl+f10"})
        if special_msgs:
            prefix = "　" if self.conflict_label.text() else ""
            self.conflict_label.setText(self.conflict_label.text() + prefix + "⚠ " + "；".join(special_msgs) + "。")
        dup_msgs = self._duplicate_bind_messages()
        if dup_msgs:
            prefix = "　" if self.conflict_label.text() else ""
            self.conflict_label.setText(
                self.conflict_label.text() + prefix + "⚠ 绑定功能重复：" + "；".join(dup_msgs) + "。同一功能只能绑定一行。")

    def has_unsaved_changes(self) -> bool:
        return bool(self._dirty)

    def _update_dirty_ui(self) -> None:
        self.btn_save.setEnabled(self._dirty and self._pid is not None)
        self.btn_revert.setEnabled(self._dirty and self._pid is not None)
        if self._dirty:
            self.dirty_label.setText("● 有未保存的修改")
            self.dirty_label.setStyleSheet("color: #ffb74d; font-weight: 600;")
        else:
            self.dirty_label.setText("")
            self.dirty_label.setStyleSheet("")

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_dirty_ui()

    # ---------------- 选择 / 草稿编辑 ----------------
    def _selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        eid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((e for e in self._draft if e["id"] == eid), None)

    def _row_of(self, eid) -> int:
        for i, e in enumerate(self._draft):
            if e["id"] == eid:
                return i
        return -1

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        eid = item.data(Qt.ItemDataRole.UserRole)
        et = next((e for e in self._draft if e["id"] == eid), None)
        if et is None:
            return
        et["enabled"] = 1 if item.checkState() == Qt.CheckState.Checked else 0
        self._mark_dirty()
        self._update_labels()

    def _new(self) -> None:
        if self._pid is None:
            return
        dlg = EventEditDialog(self, self.app.audio)
        if dlg.exec() == dlg.DialogCode.Accepted:
            v = dlg.values()
            et = {"id": self._tmp_seq, "bind_function": "", **v}
            self._tmp_seq -= 1
            self._draft.append(et)
            self._mark_dirty()
            self._render()
            self.table.selectRow(len(self._draft) - 1)

    def _edit(self) -> None:
        et = self._selected()
        if not et:
            QMessageBox.information(self, "提示", "请先选择一个事件")
            return
        dlg = EventEditDialog(self, self.app.audio, event=et)
        if dlg.exec() == dlg.DialogCode.Accepted:
            et.update(dlg.values())
            self._mark_dirty()
            self._render()
            row = self._row_of(et["id"])
            if row >= 0:
                self.table.selectRow(row)

    def _delete(self) -> None:
        et = self._selected()
        if not et:
            QMessageBox.information(self, "提示", "请先选择一个事件")
            return
        r = QMessageBox.question(self, "确认删除",
                                 f"确定删除事件“{et['name']}”吗？（点击“保存修改”后生效，已保存的历史会话不受影响）",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        if et["id"] > 0:
            self._removed_ids.add(et["id"])
        self._draft.remove(et)
        self._mark_dirty()
        self._render()

    def _move(self, delta: int) -> None:
        et = self._selected()
        if not et:
            return
        idx = self._draft.index(et)
        j = idx + delta
        if j < 0 or j >= len(self._draft):
            return
        self._draft[idx], self._draft[j] = self._draft[j], self._draft[idx]
        self._mark_dirty()
        self._render()
        self.table.selectRow(j)

    def _preview(self) -> None:
        et = self._selected()
        if not et:
            QMessageBox.information(self, "提示", "请先选择一个事件")
            return
        ok, err = self.app.audio.play(et.get("sound_path") or "", float(et.get("volume", 0.8)))
        if not ok:
            QMessageBox.warning(self, "试听失败", err or "音频设备不可用")

    # ---------------- 保存 / 撤销 ----------------
    def _save_clicked(self) -> None:
        if self._save_draft():
            # 短暂提示已保存
            self.dirty_label.setText("✓ 已保存")
            self.dirty_label.setStyleSheet("color: #7cf0b0; font-weight: 600;")
            from PySide6.QtCore import QTimer
            QTimer.singleShot(2500, self._update_dirty_ui)

    def _revert_clicked(self) -> None:
        if not self._dirty:
            return
        r = QMessageBox.question(self, "撤销修改", "确定放弃所有未保存的修改并恢复为上次保存的内容吗？",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r == QMessageBox.StandardButton.Yes:
            self._reload_draft()

    def _save_draft(self) -> bool:
        if self._pid is None:
            return True
        # 校验
        for i, et in enumerate(self._draft):
            name = (et.get("name") or "").strip()
            if not name:
                QMessageBox.warning(self, "无法保存", f"第 {i + 1} 行事件名称不能为空")
                self.table.selectRow(i)
                return False
            et["name"] = name
            hk = normalize_hotkey(et.get("hotkey") or "")
            et["hotkey"] = hk
            if hk:
                ok, msg = is_valid_hotkey(hk)
                if not ok:
                    QMessageBox.warning(self, "无法保存", f"事件“{name}”的快捷键无效：{msg}")
                    self.table.selectRow(i)
                    return False
        dup_msgs = self._duplicate_bind_messages()
        if dup_msgs:
            QMessageBox.warning(self, "绑定功能重复",
                                "同一功能只能绑定一个事件行：\n" + "\n".join(dup_msgs))
            return False
        conflicts = find_conflicts(self._draft)
        if conflicts:
            r = QMessageBox.question(
                self, "快捷键冲突",
                "当前事件配置中存在快捷键冲突，冲突的事件中后一个将不会注册全局热键。\n仍要保存吗？（建议先修改冲突的快捷键）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return False
        try:
            for rid in self._removed_ids:
                self.app.db.delete_event_type(rid)
            for i, et in enumerate(self._draft):
                kw = {
                    "name": et["name"], "hotkey": et.get("hotkey") or "",
                    "enabled": int(et.get("enabled", 1)),
                    "sound_enabled": int(et.get("sound_enabled", 1)),
                    "sound_path": et.get("sound_path") or "",
                    "volume": float(et.get("volume", 0.8)),
                    "color": et.get("color") or "#4FC3F7", "sort_order": i,
                    "bind_function": et.get("bind_function") or "",
                }
                if et["id"] > 0:
                    self.app.db.update_event_type(et["id"], **kw)
                else:
                    self.app.db.create_event_type(self._pid, **kw)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"写入数据库失败：{exc}")
            return False
        self._reload_draft()
        if self._pid == self.app.active_profile_id():
            self.app.refresh_hotkeys()
        self.app.emit_change("events")
        return True
