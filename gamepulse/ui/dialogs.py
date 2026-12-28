"""对话框：开始/结束会话、快捷键录入、事件编辑。"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QRadioButton, QSlider, QSpinBox,
                               QVBoxLayout, QWidget)

from .. import paths
from ..core.audio import DEFAULT_SOUND_FILES
from ..core.hotkeys import is_valid_hotkey, normalize_hotkey
from . import theme
from .widgets import make_button


class StartSessionDialog(QDialog):
    def __init__(self, parent, profiles: list[dict], default_profile_id: Optional[int],
                 default_baseline: int = 180, default_recovery: int = 180):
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
    def __init__(self, parent, summary_text: str, default_recovery: int = 180):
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
        self.spin.setValue(max(10, int(default_recovery or 180)))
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
