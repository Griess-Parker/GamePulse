"""对话框：开始/结束会话、快捷键录入、事件编辑。"""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QColorDialog, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QSlider, QSpinBox, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .. import paths
from ..core import stats as stats_mod
from ..core.audio import DEFAULT_SOUND_FILES
from ..core.hotkeys import is_valid_hotkey, normalize_hotkey
from . import theme
from .widgets import make_button


class StartSessionDialog(QDialog):
    def __init__(self, parent, profiles: list[dict], default_profile_id: Optional[int],
                 default_baseline: int = 120, default_recovery: int = 120):
        super().__init__(parent)
        self.setWindowTitle("开始记录新会话")
        self.setMinimumWidth(440)
        self.profiles = profiles or []
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)
        self.profile_combo = QComboBox()
        for p in self.profiles:
            label = p["game_name"] + ("（默认）" if p.get("is_default") else "")
            self.profile_combo.addItem(label, p["id"])
        if default_profile_id is not None:
            idx = self.profile_combo.findData(default_profile_id)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)
        form.addRow("游戏配置", self.profile_combo)

        self.game_name_label = QLabel()
        self.game_name_label.setStyleSheet(f"color: {theme.ACCENT}; font-weight: 600;")
        form.addRow("游戏名称", self.game_name_label)

        self.mode_edit = QLineEdit()
        self.mode_edit.setPlaceholderText("例如：排位赛 / 休闲 / BOSS 战（可留空）")
        form.addRow("游戏模式", self.mode_edit)

        self.baseline_spin = QSpinBox()
        self.baseline_spin.setRange(0, 3600)
        self.baseline_spin.setSuffix(" 秒")
        self.baseline_spin.setValue(max(0, int(default_baseline)))
        form.addRow("赛前基线", self.baseline_spin)
        hint = QLabel("0 = 跳过基线，立即开始游戏记录。建议静息记录 3～5 分钟，基线不计入游戏统计。")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        form.addRow("", hint)

        self.recovery_spin = QSpinBox()
        self.recovery_spin.setRange(0, 3600)
        self.recovery_spin.setSuffix(" 秒")
        self.recovery_spin.setValue(max(0, int(default_recovery)))
        form.addRow("默认赛后恢复", self.recovery_spin)
        lay.addLayout(form)

        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("会话备注（可选）")
        lay.addWidget(self.notes_edit)

        btns = QDialogButtonBox()
        ok = btns.addButton("开始记录", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        btns.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        self._on_profile_changed()

    def _current_profile(self) -> Optional[dict]:
        pid = self.profile_combo.currentData()
        for p in self.profiles:
            if p["id"] == pid:
                return p
        return None

    def _on_profile_changed(self) -> None:
        p = self._current_profile()
        self.game_name_label.setText(p["game_name"] if p else "--")
        if p and p.get("game_mode"):
            self.mode_edit.setText(p.get("game_mode") or "")

    def values(self) -> dict:
        p = self._current_profile()
        return {
            "profile": p,
            "game_mode": self.mode_edit.text().strip(),
            "baseline_seconds": int(self.baseline_spin.value()),
            "recovery_seconds": int(self.recovery_spin.value()),
            "notes": self.notes_edit.text().strip(),
        }


class EndSessionDialog(QDialog):
    def __init__(self, parent, summary_text: str, default_recovery: int = 120):
        super().__init__(parent)
        self.setWindowTitle("结束游戏记录")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        info = QLabel(summary_text)
        info.setWordWrap(True)
        lay.addWidget(info)
        lay.addSpacing(6)
        self.rb_recovery = QRadioButton("进入赛后恢复期监测")
        self.rb_direct = QRadioButton("直接完成并生成复盘")
        self.rb_recovery.setChecked(default_recovery > 0)
        self.rb_direct.setChecked(default_recovery <= 0)
        row = QHBoxLayout()
        row.addWidget(self.rb_recovery)
        self.spin = QSpinBox()
        self.spin.setRange(10, 3600)
        self.spin.setSuffix(" 秒")
        self.spin.setValue(max(10, int(default_recovery or 120)))
        row.addWidget(self.spin)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(self.rb_direct)
        hint = QLabel("恢复期将记录游戏结束后的心率回落过程，时长结束后自动完成复盘。")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        lay.addWidget(hint)
        btns = QDialogButtonBox()
        ok = btns.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        btns.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.spin.setEnabled(self.rb_recovery.isChecked())
        self.rb_recovery.toggled.connect(self.spin.setEnabled)

    def values(self) -> tuple[bool, int]:
        return self.rb_recovery.isChecked(), int(self.spin.value())


class _CaptureBridge(QWidget):
    captured = Signal(object)


class EventEditDialog(QDialog):
    def __init__(self, parent, audio, event: Optional[dict] = None):
        super().__init__(parent)
        self.audio = audio
        self._event_data = dict(event) if event else {}
        self._capture_gen = 0
        self._capturing = False
        self._bridge = _CaptureBridge(self)
        self._bridge.captured.connect(self._on_capture_thread_result)
        self.setWindowTitle("编辑事件" if event else "新建事件")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.name_edit = QLineEdit(self._event_data.get("name", ""))
        self.name_edit.setPlaceholderText("事件名称")
        self.name_edit.textChanged.connect(self._clear_error)
        form.addRow("事件名称", self.name_edit)

        hk_row = QHBoxLayout()
        self.hotkey_edit = QLineEdit(self._event_data.get("hotkey", ""))
        self.hotkey_edit.setPlaceholderText("例如 f1 或 ctrl+shift+k")
        self.hotkey_edit.textChanged.connect(self._clear_error)
        hk_row.addWidget(self.hotkey_edit, 1)
        self._cap_btn = make_button("录入按键")
        self._cap_btn.clicked.connect(self._capture)
        hk_row.addWidget(self._cap_btn)
        clear = make_button("清除")
        clear.clicked.connect(self.hotkey_edit.clear)
        hk_row.addWidget(clear)
        form.addRow("快捷键", hk_row)
        self.hk_hint = QLabel("")
        self.hk_hint.setObjectName("muted")
        self.hk_hint.setWordWrap(True)
        form.addRow("", self.hk_hint)

        self.enabled_cb = QCheckBox("启用此事件")
        self.enabled_cb.setChecked(bool(self._event_data.get("enabled", 1)))
        form.addRow("", self.enabled_cb)

        self.sound_cb = QCheckBox("触发时播放音效")
        self.sound_cb.setChecked(bool(self._event_data.get("sound_enabled", 1)))
        form.addRow("", self.sound_cb)

        snd_row = QHBoxLayout()
        self.sound_combo = QComboBox()
        self._reload_sounds(self._event_data.get("sound_path", ""))
        snd_row.addWidget(self.sound_combo, 1)
        browse = make_button("浏览…")
        browse.clicked.connect(self._browse)
        snd_row.addWidget(browse)
        form.addRow("音效文件", snd_row)

        vol_row = QHBoxLayout()
        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(int(round(float(self._event_data.get("volume", 0.8)) * 100)))
        self.vol_label = QLabel(f"{self.vol_slider.value()}%")
        self.vol_label.setFixedWidth(44)
        self.vol_slider.valueChanged.connect(lambda v: self.vol_label.setText(f"{v}%"))
        vol_row.addWidget(self.vol_slider, 1)
        vol_row.addWidget(self.vol_label)
        form.addRow("音效音量", vol_row)

        color_row = QHBoxLayout()
        self.color = self._event_data.get("color", "#4FC3F7")
        self.color_btn = QPushButton()
        self.color_btn.setFixedSize(64, 26)
        self._apply_color()
        self.color_btn.clicked.connect(self._pick_color)
        color_row.addWidget(self.color_btn)
        self.color_label = QLabel(self.color)
        self.color_label.setObjectName("muted")
        color_row.addWidget(self.color_label)
        color_row.addStretch(1)
        form.addRow("事件颜色", color_row)

        lay.addLayout(form)

        test_row = QHBoxLayout()
        self.test_btn = make_button("试听音效")
        self.test_btn.clicked.connect(self._preview)
        test_row.addWidget(self.test_btn)
        self.test_status = QLabel("")
        self.test_status.setObjectName("muted")
        test_row.addWidget(self.test_status, 1)
        lay.addLayout(test_row)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #ff9a9a; font-weight: 600;")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        lay.addWidget(self.error_label)

        btns = QDialogButtonBox()
        ok = btns.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        btns.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.sound_cb.toggled.connect(self._update_sound_enabled)
        self._update_sound_enabled(self.sound_cb.isChecked())

    def _update_sound_enabled(self, on: bool) -> None:
        self.sound_combo.setEnabled(on)
        self.vol_slider.setEnabled(on)
        self.test_btn.setEnabled(on)

    def _reload_sounds(self, current: str) -> None:
        self.sound_combo.clear()
        paths.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        names = sorted({p.name for p in paths.SOUNDS_DIR.glob("*.wav")} | set(DEFAULT_SOUND_FILES))
        if current and current not in names:
            names.append(current)
        for n in names:
            self.sound_combo.addItem(n, n)
        if current:
            i = self.sound_combo.findData(current)
            if i >= 0:
                self.sound_combo.setCurrentIndex(i)

    def _browse(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "选择 WAV 音效文件", str(paths.SOUNDS_DIR),
                                           "WAV 音频 (*.wav)")
        if not f:
            return
        p = Path(f)
        # 复制到项目 sounds 目录，保持音效库自包含
        dest = paths.SOUNDS_DIR / p.name
        try:
            if p.resolve() != dest.resolve():
                dest.write_bytes(p.read_bytes())
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"音效复制失败：{exc}")
            return
        self._reload_sounds(dest.name)

    def _apply_color(self) -> None:
        c = QColor(self.color)
        self.color_btn.setStyleSheet(
            f"background: {self.color}; border: 1px solid rgba(255,255,255,0.25); border-radius: 6px;")

    def _pick_color(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self, "选择事件颜色")
        if c.isValid():
            self.color = c.name().upper()
            self.color_label.setText(self.color)
            self._apply_color()

    def _capture(self) -> None:
        """在弹窗内直接录入按键（不再弹出二级对话框）。"""
        if self._capturing:
            # 再次点击取消录入
            self._capture_gen += 1
            self._capturing = False
            self._cap_btn.setText("录入按键")
            self.hk_hint.setText("")
            return
        self._capturing = True
        self._capture_gen += 1
        gen = self._capture_gen
        self._cap_btn.setText("取消录入")
        self.hk_hint.setText("请直接按下按键或组合键…（例如 F6、Ctrl+Shift+K；Esc 取消）")
        self._clear_error()

        def worker():
            try:
                import keyboard
                hk = keyboard.read_hotkey(suppress=False)
            except Exception:  # noqa: BLE001
                hk = ""
            try:
                self._bridge.captured.emit((gen, hk or ""))
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_capture_thread_result(self, payload) -> None:
        gen, hk = payload
        if gen != self._capture_gen or not self._capturing:
            return
        self._capturing = False
        self._cap_btn.setText("录入按键")
        self.hk_hint.setText("")
        hk = normalize_hotkey(hk or "")
        if not hk or hk in ("esc", "escape"):
            return
        ok, msg = is_valid_hotkey(hk)
        if not ok:
            self._show_error(f"无法使用该按键：{msg}")
            return
        self.hotkey_edit.setText(hk)

    def _show_error(self, msg: str) -> None:
        self.error_label.setText(msg)
        self.error_label.setVisible(bool(msg))

    def _clear_error(self, *_args) -> None:
        if self.error_label.isVisible():
            self.error_label.setVisible(False)
            self.error_label.setText("")

    def _preview(self) -> None:
        if self.audio is None:
            self.test_status.setText("音频引擎不可用")
            return
        ok, err = self.audio.play(self.sound_combo.currentData() or "",
                                  self.vol_slider.value() / 100.0)
        self.test_status.setText("已发送到音频输出" if ok else (err or "播放失败"))

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            self._show_error("事件名称不能为空")
            self.name_edit.setFocus()
            return
        hk = normalize_hotkey(self.hotkey_edit.text())
        if hk:
            ok, msg = is_valid_hotkey(hk)
            if not ok:
                self._show_error(f"快捷键无效：{msg}")
                self.hotkey_edit.setFocus()
                return
        self._capture_gen += 1
        self._capturing = False
        self.accept()

    def values(self) -> dict:
        return {
            "name": self.name_edit.text().strip(),
            "hotkey": normalize_hotkey(self.hotkey_edit.text()),
            "enabled": 1 if self.enabled_cb.isChecked() else 0,
            "sound_enabled": 1 if self.sound_cb.isChecked() else 0,
            "sound_path": self.sound_combo.currentData() or "",
            "volume": self.vol_slider.value() / 100.0,
            "color": self.color,
        }

def end_session_with_prompt(app, parent, enter_recovery: bool = False,
                            recovery_seconds: int = 0) -> Optional[dict]:
    """结束记录会话；若有进行中对局，弹出「先结束对局 / 自动结束并继续 / 取消」。

    返回引擎结果 dict；用户取消时返回 None。
    """
    res = app.engine.end_session(enter_recovery, recovery_seconds)
    if res.get("ok"):
        return res
    if res.get("code") != "active_match":
        QMessageBox.warning(parent, "无法结束", res.get("error", ""))
        return res
    m = res.get("active_match") or {}
    msg = QMessageBox(parent)
    msg.setWindowTitle("存在进行中的对局")
    msg.setIcon(QMessageBox.Icon.Question)
    msg.setText(
        f"当前对局 #{m.get('match_no')} 仍在进行中。\n\n"
        "请选择结束记录会话的方式：\n"
        "· 先结束对局：先结束当前对局，再按刚才的选择结束会话；\n"
        "· 自动结束并继续：自动结束当前对局并继续结束会话。")
    b_end = msg.addButton("先结束对局", QMessageBox.ButtonRole.AcceptRole)
    b_auto = msg.addButton("自动结束并继续", QMessageBox.ButtonRole.DestructiveRole)
    b_cancel = msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    msg.exec()
    clicked = msg.clickedButton()
    if clicked is b_cancel or clicked is None:
        return None
    if clicked is b_end:
        r2 = app.engine.end_match()
        if not r2.get("ok"):
            QMessageBox.warning(parent, "无法结束对局", r2.get("error", ""))
            return None
        res2 = app.engine.end_session(enter_recovery, recovery_seconds)
        if not res2.get("ok"):
            QMessageBox.warning(parent, "无法结束", res2.get("error", ""))
        return res2
    res3 = app.engine.end_session(enter_recovery, recovery_seconds, auto_end_active_match=True)
    if not res3.get("ok"):
        QMessageBox.warning(parent, "无法结束", res3.get("error", ""))
    return res3

class MatchManagerDialog(QDialog):
    """会话对局管理：查看/删除对局、编辑备注、为旧会话手动补建对局。"""

    def __init__(self, parent, app, session_id: str):
        super().__init__(parent)
        self.app = app
        self.sid = session_id
        self.session = app.db.get_session(session_id) or {}
        self.changed = False
        self._matches: list[dict] = []
        self.setWindowTitle("管理对局")
        self.setMinimumWidth(720)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        game = self.session.get("game_name") or "--"
        self.info_label = QLabel(f"会话：{game}　开始：{(self.session.get('start_time_local') or '')[:19]}")
        self.info_label.setObjectName("muted")
        lay.addWidget(self.info_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["编号", "开始", "结束", "时长", "状态", "备注"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        for c in (0, 2, 3, 4):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 56)
        self.table.setColumnWidth(1, 132)
        self.table.setColumnWidth(2, 132)
        self.table.setColumnWidth(3, 74)
        self.table.setColumnWidth(4, 76)
        self.table.itemSelectionChanged.connect(self._on_selected)
        lay.addWidget(self.table, 1)

        note_row = QHBoxLayout()
        note_row.addWidget(QLabel("对局备注"))
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("选中对局后编辑备注，或为新建对局填写备注")
        note_row.addWidget(self.note_edit, 1)
        self.btn_save_note = make_button("保存备注")
        self.btn_save_note.clicked.connect(self._save_note)
        note_row.addWidget(self.btn_save_note)
        self.btn_delete = make_button("删除选中对局", "danger")
        self.btn_delete.clicked.connect(self._delete_selected)
        note_row.addWidget(self.btn_delete)
        lay.addLayout(note_row)

        add_row = QHBoxLayout()
        add_row.addWidget(QLabel("新建/补建对局"))
        add_row.addWidget(QLabel("开始"))
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("mm:ss 或 h:mm:ss")
        self.start_edit.setFixedWidth(108)
        add_row.addWidget(self.start_edit)
        add_row.addWidget(QLabel("结束"))
        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("mm:ss 或 h:mm:ss")
        self.end_edit.setFixedWidth(108)
        add_row.addWidget(self.end_edit)
        self.btn_add = make_button("添加对局", "primary")
        self.btn_add.clicked.connect(self._add_match)
        add_row.addWidget(self.btn_add)
        lay.addLayout(add_row)

        self.assoc_cb = QCheckBox("把时间范围内未归属的旧事件/旧锚点归入该对局")
        self.assoc_cb.setChecked(True)
        lay.addWidget(self.assoc_cb)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #ff9a9a; font-weight: 600;")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        lay.addWidget(self.error_label)
        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        btns = QDialogButtonBox()
        close_btn = btns.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        close_btn.clicked.connect(self.accept)
        lay.addWidget(btns)
        self._reload()

    def _set_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def _session_bounds(self) -> tuple[float, float]:
        start = float(self.session.get("start_epoch") or 0)
        total_ms = stats_mod.session_record_duration_ms(self.session)
        if total_ms <= 0:
            samples = self.app.db.get_samples(self.sid)
            if samples:
                total_ms = int(round((max(s.get("timestamp_epoch") or 0 for s in samples) - start) * 1000))
        return start, start + max(0, total_ms) / 1000.0

    @staticmethod
    def _fmt_clock(epoch: float) -> str:
        try:
            return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            return "--"

    def _reload(self) -> None:
        self._matches = self.app.db.list_matches_asc(self.sid)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._matches))
        for r, m in enumerate(self._matches):
            start = m.get("start_epoch")
            end = m.get("end_epoch")
            dur_ms = 0
            if start and end:
                dur_ms = max(0, int(round((float(end) - float(start)) * 1000)))
            vals = [
                f"#{m.get('match_no')}",
                self._fmt_clock(start) if start else "--",
                self._fmt_clock(end) if end else "--",
                f"{int(dur_ms // 60000)}:{int(dur_ms % 60000 // 1000):02d}",
                "进行中" if m.get("status") == "active" else "已完成",
                m.get("note") or "",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c in (0, 1, 2, 3, 4):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, m["id"])
                self.table.setItem(r, c, it)
        self.table.blockSignals(False)
        self._update_buttons()

    def _selected(self) -> Optional[dict]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        mid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((m for m in self._matches if m["id"] == mid), None)

    def _update_buttons(self) -> None:
        has = self._selected() is not None
        self.btn_save_note.setEnabled(has)
        self.btn_delete.setEnabled(has)
        self.note_edit.setEnabled(has)

    def _on_selected(self) -> None:
        m = self._selected()
        self.note_edit.setText((m or {}).get("note") or "")
        self._update_buttons()
        self._set_error("")

    def _save_note(self) -> None:
        m = self._selected()
        if not m:
            return
        try:
            self.app.db.update_match(m["id"], note=self.note_edit.text().strip())
        except Exception as exc:  # noqa: BLE001
            self._set_error(f"保存备注失败：{exc}")
            return
        self.changed = True
        self.status_label.setText(f"对局 #{m.get('match_no')} 备注已保存")
        self._reload()
        # 恢复选中同一行
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.data(Qt.ItemDataRole.UserRole) == m["id"]:
                self.table.selectRow(r)
                break

    def _delete_selected(self) -> None:
        m = self._selected()
        if not m:
            return
        r = QMessageBox.question(
            self, "删除对局",
            f"确定删除对局 #{m.get('match_no')}？\n不会删除记录会话与任何心率采样；其事件/锚点将解除归属但保留。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.app.db.delete_match(m["id"])
        except Exception as exc:  # noqa: BLE001
            self._set_error(f"删除失败：{exc}")
            return
        self.changed = True
        self.status_label.setText(f"已删除对局 #{m.get('match_no')}")
        self._reload()

    def _add_match(self) -> None:
        s_start, s_end = self._session_bounds()
        total_s = max(0.0, s_end - s_start)
        st = _parse_time_seconds(self.start_edit.text())
        en = _parse_time_seconds(self.end_edit.text())
        if st is None or en is None:
            self._set_error("请输入有效的开始/结束时间（例如 00:30、05:20 或 1:02:03）")
            return
        if st < 0 or en <= st:
            self._set_error("结束时间必须晚于开始时间")
            return
        if total_s <= 0 or en > total_s + 1.0:
            self._set_error(f"对局时间超出会话范围（0 ~ {_fmt_seconds(total_s)}）")
            return
        start_epoch = s_start + st
        end_epoch = s_start + en
        for m in self._matches:
            ms = float(m.get("start_epoch") or 0)
            me = float(m.get("end_epoch") or ms)
            if start_epoch < me - 0.001 and end_epoch > ms + 0.001:
                self._set_error(f"与对局 #{m.get('match_no')} 时间重叠，不允许重叠对局")
                return
        try:
            mid = self.app.db.create_match(
                self.sid, start_epoch, game_profile_id=self.session.get("game_profile_id"),
                game_name=self.session.get("game_name") or "",
                game_mode=self.session.get("game_mode") or "",
                start_elapsed_ms=int(round(st * 1000)), note=self.note_edit.text().strip())
            self.app.db.end_match(mid["id"], end_epoch, end_elapsed_ms=int(round(en * 1000)))
            n_ev = n_an = 0
            if self.assoc_cb.isChecked():
                n_ev, n_an = self.app.db.assign_unassigned_to_match(mid["id"])
        except Exception as exc:  # noqa: BLE001
            self._set_error(f"添加对局失败：{exc}")
            return
        self.changed = True
        self._set_error("")
        self.status_label.setText(
            f"已添加对局 #{mid.get('match_no')}" +
            (f"，并归入旧事件 {n_ev} 条、旧锚点 {n_an} 个" if self.assoc_cb.isChecked() else ""))
        self.start_edit.clear()
        self.end_edit.clear()
        self.note_edit.clear()
        self._reload()


def _parse_time_seconds(text: str) -> Optional[float]:
    text = (text or "").strip().replace("：", ":")
    if not text:
        return None
    parts = text.split(":")
    if len(parts) > 3:
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if any(n < 0 for n in nums):
        return None
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def _fmt_seconds(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
