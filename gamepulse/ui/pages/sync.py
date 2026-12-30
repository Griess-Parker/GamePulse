"""录像同步：管理同步锚点，并在历史回放时用锚点校准心率播放位置。

第一版为手动锚点同步：
- 记录阶段按 F10（可自定义）：GP 记录单调时钟锚点（仅旁听，不拦截 Steam 自己的标记）。
- 回放阶段：Steam 定位到标记并暂停 → 选择锚点并校准 → 两边开始播放。
- GP 无法读取 Steam 的播放/暂停状态，暂停、跳转、倍速变化后需重新校准。
"""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QMessageBox, QSlider, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ... import paths
from ...core.audio import DEFAULT_SOUND_FILES, ensure_default_sounds
from ...core.hotkeys import is_valid_hotkey, normalize_hotkey
from ...core.playback import (STATE_AWAITING, STATE_CALIBRATED, STATE_IDLE,
                              STATE_PLAYING, STATE_STALE)
from .. import theme
from ..widgets import Card, Pill, fmt_duration, make_button


class _CaptureBridge(QObject):
    captured = Signal(object)


def _fmt_anchor_ms(ms) -> str:
    if ms is None:
        return "--:--"
    ms = int(ms)
    sign = "-" if ms < 0 else ""
    total = abs(ms) // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m:02d}:{s:02d}"


def _fmt_play_time(ms) -> str:
    ms = int(ms or 0)
    sign = "-" if ms < 0 else ""
    total = abs(ms) // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m:02d}:{s:02d}"


def _fmt_clock(epoch) -> str:
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
    except Exception:  # noqa: BLE001
        return "--"


def _match_duration_ms(match: dict) -> int:
    try:
        start = float(match.get("start_epoch") or 0)
        end = match.get("end_epoch")
        if end is not None and start:
            return max(0, int(round((float(end) - start) * 1000)))
    except Exception:  # noqa: BLE001
        pass
    return 0


_PHASE_SHORT = {"baseline": "赛前基线", "gaming": "游戏中", "paused": "已暂停", "recovery": "赛后恢复"}

_STATE_TONES = {
    STATE_IDLE: "neutral",
    STATE_AWAITING: "info",
    STATE_CALIBRATED: "info",
    STATE_PLAYING: "success",
    STATE_STALE: "warning",
}


class SyncPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._sessions: list[dict] = []
        self._anchors: list[dict] = []
        self._current_mid = ""
        self._selected_anchor_id: str | None = None
        self._loading = False
        self._prev_pb_state = ""
        self._syncing_offset = False
        self._capturing = False
        self._capture_field: str | None = None
        self._capture_gen = 0
        self._cap_buttons: dict[str, object] = {}
        self._loading_keys = False
        self._key_dirty = False
        self._capture_bridge = _CaptureBridge(self)
        self._capture_bridge.captured.connect(self._on_capture_result)
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)
        self.app.subscribe("overlay", lambda *_: self._sync_overlay_btn())
        self.app.subscribe("sessions", lambda *_: self._on_sessions_signal())

    # ---------------- 界面 ----------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("录像同步")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.overlay_btn = make_button("显示悬浮窗")
        self.overlay_btn.clicked.connect(self._toggle_overlay)
        head.addWidget(self.overlay_btn)
        lay.addLayout(head)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("muted")
        lay.addWidget(self.hint_label)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("历史对局"))
        self.match_combo = QComboBox()
        self.match_combo.setMinimumWidth(360)
        self.match_combo.currentIndexChanged.connect(self._on_match_changed)
        bar.addWidget(self.match_combo, 1)
        self.btn_refresh_matches = make_button("刷新对局")
        self.btn_refresh_matches.clicked.connect(lambda: self.refresh_matches(force=True))
        bar.addWidget(self.btn_refresh_matches)
        lay.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(12)

        # ---- 左：锚点列表 ----
        left = Card("时间锚点")
        self.anchor_table = QTableWidget(0, 5)
        self.anchor_table.setHorizontalHeaderLabels(
            ["编号", "心率会话时间", "创建时间", "已用于同步", "备注"])
        self.anchor_table.verticalHeader().setVisible(False)
        self.anchor_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.anchor_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.anchor_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.anchor_table.setAlternatingRowColors(True)
        hh = self.anchor_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.anchor_table.setColumnWidth(0, 62)
        self.anchor_table.setColumnWidth(1, 118)
        self.anchor_table.setColumnWidth(2, 152)
        self.anchor_table.setColumnWidth(3, 96)
        self.anchor_table.itemSelectionChanged.connect(self._on_anchor_selected)
        left.vbox.addWidget(self.anchor_table, 1)
        self.anchor_empty = QLabel("该对局还没有锚点：对局进行中按 F10 创建。")
        self.anchor_empty.setObjectName("muted")
        self.anchor_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.vbox.addWidget(self.anchor_empty)

        left_bar = QHBoxLayout()
        self.anchor_count = QLabel("")
        self.anchor_count.setObjectName("muted")
        left_bar.addWidget(self.anchor_count)
        left_bar.addStretch(1)
        self.btn_edit_note = make_button("编辑备注")
        self.btn_edit_note.clicked.connect(self._edit_note)
        left_bar.addWidget(self.btn_edit_note)
        self.btn_delete_anchor = make_button("删除锚点", "danger")
        self.btn_delete_anchor.clicked.connect(self._delete_anchor)
        left_bar.addWidget(self.btn_delete_anchor)
        left.vbox.addLayout(left_bar)
        body.addWidget(left, 3)

        # ---- 右：回放控制 ----
        right = Card("回放控制")
        state_row = QHBoxLayout()
        self.state_pill = Pill("未同步", "neutral")
        state_row.addWidget(self.state_pill)
        state_row.addStretch(1)
        right.vbox.addLayout(state_row)

        self.bpm_label = QLabel("--")
        self.bpm_label.setStyleSheet(
            f"font-size: 64px; font-weight: 800; color: {theme.MUTED};")
        right.vbox.addWidget(self.bpm_label)
        self.meta_label = QLabel("选择会话与锚点后校准")
        self.meta_label.setObjectName("muted")
        self.meta_label.setWordWrap(True)
        right.vbox.addWidget(self.meta_label)
        self.missing_label = QLabel("")
        self.missing_label.setWordWrap(True)
        self.missing_label.setStyleSheet(f"color: {theme.ORANGE};")
        self.missing_label.setVisible(False)
        right.vbox.addWidget(self.missing_label)
        self.live_hint = QLabel("")
        self.live_hint.setObjectName("muted")
        self.live_hint.setWordWrap(True)
        self.live_hint.setVisible(False)
        right.vbox.addWidget(self.live_hint)

        self.anchor_info = QLabel("未选择锚点")
        self.anchor_info.setObjectName("muted")
        self.anchor_info.setWordWrap(True)
        right.vbox.addWidget(self.anchor_info)

        self.btn_calibrate = make_button("同步到当前回放位置", "primary")
        self.btn_calibrate.clicked.connect(self._on_calibrate)
        right.vbox.addWidget(self.btn_calibrate)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        ctrl_row.addWidget(QLabel("倒计时"))
        self.countdown_spin = QSpinBox()
        self.countdown_spin.setRange(0, 60)
        self.countdown_spin.setSingleStep(1)
        self.countdown_spin.setSuffix(" s")
        self.countdown_spin.setFixedWidth(64)
        self.countdown_spin.setKeyboardTracking(False)
        try:
            cd_secs = int(self.app.cfg.data.sync_countdown_seconds)
        except Exception:  # noqa: BLE001
            cd_secs = 5
        self.countdown_spin.setValue(max(0, min(60, cd_secs)))
        self.countdown_spin.setToolTip(
            "点击「开始播放」后先在悬浮窗显示绿色倒计时，倒计时结束后从同步点开始回放心率。\n"
            "倒计时期间可切到 Steam 准备，看到倒计时结束后手动播放录像；0 表示立即开始。")
        self.countdown_spin.valueChanged.connect(self._on_countdown_changed)
        ctrl_row.addWidget(self.countdown_spin)
        self.btn_start = make_button("开始播放", "success")
        self.btn_start.clicked.connect(self._on_start)
        self.btn_pause = make_button("暂停")
        self.btn_pause.clicked.connect(self._on_pause)
        self.btn_stop = make_button("停止回放", "danger")
        self.btn_stop.clicked.connect(self._on_stop)
        for b in (self.btn_start, self.btn_pause, self.btn_stop):
            ctrl_row.addWidget(b, 1)
        right.vbox.addLayout(ctrl_row)

        adjust_row = QHBoxLayout()
        adjust_row.setSpacing(5)
        adjust_row.addWidget(QLabel("微调"))
        self._offset_buttons = []
        for delta, text in ((-500, "-0.5s"), (-100, "-0.1s"), (100, "+0.1s"), (500, "+0.5s")):
            b = make_button(text, tip="微调历史心率相对 Steam 录像的位置")
            b.clicked.connect(lambda _=False, d=delta: self.app.playback.adjust_offset_ms(d))
            adjust_row.addWidget(b)
            self._offset_buttons.append(b)
        adjust_row.addWidget(QLabel("偏移"))
        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-10.0, 10.0)
        self.offset_spin.setDecimals(1)
        self.offset_spin.setSingleStep(0.1)
        self.offset_spin.setSuffix(" s")
        self.offset_spin.setValue(0.0)
        self.offset_spin.setKeyboardTracking(False)
        self.offset_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.offset_spin.setFixedWidth(92)
        self.offset_spin.setToolTip(
            "直接输入偏移秒数（负值=心率提前，正值=心率延后）。\n"
            "例如 Steam 点击标记后从标记前 5 秒开始播放：同步后在此输入 -5 并回车。\n"
            "范围 ±10 秒。")
        self.offset_spin.valueChanged.connect(self._on_offset_spin_changed)
        adjust_row.addWidget(self.offset_spin)
        adjust_row.addStretch(1)
        right.vbox.addLayout(adjust_row)

        steps = QLabel(
            "1. Steam 定位到标记并暂停录像\n"
            "2. 选择对应锚点，点击「同步到当前回放位置」\n"
            "3. 点「开始播放」看悬浮窗倒计时，归零时立即播放 Steam 录像")
        steps.setObjectName("muted")
        steps.setWordWrap(True)
        right.vbox.addSpacing(2)
        right.vbox.addWidget(steps)
        right.vbox.addStretch(1)

        right_col = QVBoxLayout()
        right_col.setSpacing(12)
        right_col.addWidget(right, 1)
        right_col.addWidget(self._build_key_card())
        body.addLayout(right_col, 2)

        lay.addLayout(body, 1)
        self._refresh_hotkey_texts()
        self._sync_overlay_btn()

    # ---------------- 按键设置卡片 ----------------
    def _build_key_card(self) -> Card:
        card = Card("按键设置")

        hk_row = QHBoxLayout()
        hk_row.addWidget(QLabel("锚点快捷键"))
        self.anchor_hk_edit = QLineEdit()
        self.anchor_hk_edit.setPlaceholderText("例如 f10")
        self.anchor_hk_edit.setMaxLength(40)
        self.anchor_hk_edit.setMinimumWidth(92)
        self.anchor_hk_edit.textChanged.connect(self._mark_key_dirty)
        hk_row.addWidget(self.anchor_hk_edit, 1)
        b_cap_a = make_button("录入按键")
        b_cap_a.clicked.connect(lambda: self._capture("anchor"))
        hk_row.addWidget(b_cap_a)
        self._cap_buttons["anchor"] = b_cap_a
        b_def_a = make_button("重置", tip="恢复默认 F10")
        b_def_a.clicked.connect(lambda: self._restore_default_hk("anchor"))
        hk_row.addWidget(b_def_a)
        card.vbox.addLayout(hk_row)

        cal_row = QHBoxLayout()
        cal_row.addWidget(QLabel("校准快捷键"))
        self.cal_hk_edit = QLineEdit()
        self.cal_hk_edit.setPlaceholderText("例如 ctrl+f10")
        self.cal_hk_edit.setMaxLength(40)
        self.cal_hk_edit.setMinimumWidth(92)
        self.cal_hk_edit.textChanged.connect(self._mark_key_dirty)
        cal_row.addWidget(self.cal_hk_edit, 1)
        b_cap_c = make_button("录入按键")
        b_cap_c.clicked.connect(lambda: self._capture("calibrate"))
        cal_row.addWidget(b_cap_c)
        self._cap_buttons["calibrate"] = b_cap_c
        b_def_c = make_button("重置", tip="恢复默认 Ctrl+F10")
        b_def_c.clicked.connect(lambda: self._restore_default_hk("calibrate"))
        cal_row.addWidget(b_def_c)
        card.vbox.addLayout(cal_row)

        snd_row = QHBoxLayout()
        self.anchor_sound_cb = QCheckBox("启用锚点音效")
        self.anchor_sound_cb.toggled.connect(self._on_sound_toggled)
        snd_row.addWidget(self.anchor_sound_cb)
        snd_row.addStretch(1)
        snd_row.addWidget(QLabel("音量"))
        self.anchor_vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.anchor_vol_slider.setRange(0, 100)
        self.anchor_vol_slider.setFixedWidth(110)
        self.anchor_vol_slider.valueChanged.connect(self._on_vol_changed)
        snd_row.addWidget(self.anchor_vol_slider)
        self.anchor_vol_label = QLabel("80%")
        self.anchor_vol_label.setFixedWidth(38)
        snd_row.addWidget(self.anchor_vol_label)
        card.vbox.addLayout(snd_row)

        file_row = QHBoxLayout()
        self.anchor_sound_combo = QComboBox()
        self.anchor_sound_combo.currentIndexChanged.connect(self._mark_key_dirty)
        file_row.addWidget(self.anchor_sound_combo, 1)
        self.btn_preview_sound = make_button("试听")
        self.btn_preview_sound.clicked.connect(self._preview_anchor_sound)
        file_row.addWidget(self.btn_preview_sound)
        self.btn_browse_sound = make_button("浏览…")
        self.btn_browse_sound.clicked.connect(self._browse_anchor_sound)
        file_row.addWidget(self.btn_browse_sound)
        card.vbox.addLayout(file_row)

        self.key_status = QLabel("")
        self.key_status.setObjectName("muted")
        self.key_status.setWordWrap(True)
        card.vbox.addWidget(self.key_status)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.btn_revert_keys = make_button("撤销修改")
        self.btn_revert_keys.clicked.connect(self._revert_key_settings)
        save_row.addWidget(self.btn_revert_keys)
        self.btn_save_keys = make_button("保存设置", "primary")
        self.btn_save_keys.clicked.connect(self._save_key_settings)
        save_row.addWidget(self.btn_save_keys)
        card.vbox.addLayout(save_row)

        self._load_key_settings()
        return card

    def _load_key_settings(self) -> None:
        c = self.app.cfg.data
        self._loading_keys = True
        self.anchor_hk_edit.setText(normalize_hotkey(c.sync_anchor_hotkey or "f10").upper())
        self.cal_hk_edit.setText(normalize_hotkey(c.sync_calibrate_hotkey or "ctrl+f10").upper())
        self._reload_anchor_sounds(c.sync_anchor_sound_path or "anchor.wav")
        self.anchor_sound_cb.setChecked(bool(c.sync_anchor_sound_enabled))
        vol = int(round(max(0.0, min(1.0, float(c.sync_anchor_volume or 0.8))) * 100))
        self.anchor_vol_slider.blockSignals(True)
        self.anchor_vol_slider.setValue(vol)
        self.anchor_vol_slider.blockSignals(False)
        self.anchor_vol_label.setText(f"{vol}%")
        self._loading_keys = False
        self._key_dirty = False
        self._update_sound_controls()
        self._update_key_dirty_ui()
        self._set_key_status("")

    def _set_key_status(self, text: str, color: str | None = None) -> None:
        self.key_status.setText(text)
        self.key_status.setStyleSheet(f"color: {color};" if color else "")
        self.key_status.setVisible(bool(text))

    def has_unsaved_changes(self) -> bool:
        return bool(self._key_dirty)

    def _update_key_dirty_ui(self) -> None:
        self.btn_save_keys.setEnabled(bool(self._key_dirty and not self._capturing))
        self.btn_revert_keys.setEnabled(bool(self._key_dirty and not self._capturing))
        for b in self._cap_buttons.values():
            b.setEnabled(not self._capturing)

    def _mark_key_dirty(self, *_args) -> None:
        if self._loading_keys or self._capturing:
            return
        self._key_dirty = True
        self.btn_save_keys.setEnabled(True)
        self.btn_revert_keys.setEnabled(True)
        self._set_key_status("● 有未保存的修改", theme.ORANGE)

    def _on_sound_toggled(self, _checked: bool) -> None:
        self._update_sound_controls()
        if not self._loading_keys and not self._capturing:
            self._mark_key_dirty()

    def _on_vol_changed(self, value: int) -> None:
        self.anchor_vol_label.setText(f"{value}%")
        if not self._loading_keys and not self._capturing:
            self._mark_key_dirty()

    def _update_sound_controls(self) -> None:
        on = self.anchor_sound_cb.isChecked()
        self.anchor_vol_slider.setEnabled(on)
        self.anchor_sound_combo.setEnabled(on)
        self.btn_preview_sound.setEnabled(on)
        self.btn_browse_sound.setEnabled(on)

    def _reload_anchor_sounds(self, current: str) -> None:
        try:
            ensure_default_sounds(overwrite=False)
        except Exception:  # noqa: BLE001
            pass
        self.anchor_sound_combo.blockSignals(True)
        self.anchor_sound_combo.clear()
        paths.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        names = sorted({p.name for p in paths.SOUNDS_DIR.glob("*.wav")} | set(DEFAULT_SOUND_FILES))
        if current and current not in names:
            names.append(current)
        for n in names:
            self.anchor_sound_combo.addItem(n, n)
        if current:
            i = self.anchor_sound_combo.findData(current)
            if i >= 0:
                self.anchor_sound_combo.setCurrentIndex(i)
        self.anchor_sound_combo.blockSignals(False)

    def _preview_anchor_sound(self) -> None:
        self.app.audio.play(
            self.anchor_sound_combo.currentData() or "anchor.wav",
            self.anchor_vol_slider.value() / 100.0)

    def _browse_anchor_sound(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self, "选择锚点 WAV 音效文件", str(paths.SOUNDS_DIR), "WAV 音频 (*.wav)")
        if not f:
            return
        p = Path(f)
        dest = paths.SOUNDS_DIR / p.name
        try:
            if p.resolve() != dest.resolve():
                dest.write_bytes(p.read_bytes())
        except Exception as exc:  # noqa: BLE001
            self._set_key_status(f"音效复制失败：{exc}", theme.RED)
            return
        self._reload_anchor_sounds(dest.name)
        self._mark_key_dirty()

    def _restore_default_hk(self, field: str) -> None:
        if self._capturing:
            self._cancel_capture()
        edit = self.anchor_hk_edit if field == "anchor" else self.cal_hk_edit
        edit.setText("F10" if field == "anchor" else "CTRL+F10")

    def _capture(self, field: str) -> None:
        if self._capturing:
            self._cancel_capture()
            return
        self._capturing = True
        self._capture_field = field
        self._capture_gen += 1
        gen = self._capture_gen
        for name, b in self._cap_buttons.items():
            b.setText("取消录入" if name == field else "录入按键")
            b.setEnabled(name == field)
        self.btn_save_keys.setEnabled(False)
        self.btn_revert_keys.setEnabled(False)
        self._set_key_status("请直接按下按键或组合键…（例如 F10、Ctrl+F10；Esc 取消）", theme.ACCENT)
        # 录入期间暂停全局热键，避免正在录入的按键触发事件或创建锚点
        try:
            self.app.hotkeys.unregister_all()
        except Exception:  # noqa: BLE001
            pass

        def worker():
            try:
                import keyboard
                hk = keyboard.read_hotkey(suppress=False)
            except Exception:  # noqa: BLE001
                hk = ""
            try:
                self._capture_bridge.captured.emit((gen, field, hk or ""))
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _restore_capture_ui(self) -> None:
        for b in self._cap_buttons.values():
            b.setText("录入按键")
            b.setEnabled(True)
        self._update_key_dirty_ui()

    def _cancel_capture(self) -> None:
        was = self._capturing
        self._capture_gen += 1
        self._capturing = False
        self._capture_field = None
        self._restore_capture_ui()
        if was:
            try:
                self.app.refresh_hotkeys()
            except Exception:  # noqa: BLE001
                pass
        self._set_key_status("● 有未保存的修改" if self._key_dirty else "",
                             theme.ORANGE if self._key_dirty else None)

    def _on_capture_result(self, payload) -> None:
        gen, field, raw_hk = payload
        if gen != self._capture_gen or not self._capturing:
            return
        self._capturing = False
        self._capture_field = None
        self._restore_capture_ui()
        try:
            self.app.refresh_hotkeys()
        except Exception:  # noqa: BLE001
            pass
        hk = normalize_hotkey(raw_hk or "")
        if not hk or hk in ("esc", "escape"):
            self._set_key_status("● 有未保存的修改" if self._key_dirty else "",
                                 theme.ORANGE if self._key_dirty else None)
            return
        ok, msg = is_valid_hotkey(hk)
        if not ok:
            self._set_key_status(f"无法使用该按键：{msg}", theme.RED)
            return
        edit = self.anchor_hk_edit if field == "anchor" else self.cal_hk_edit
        edit.setText(hk.upper())
        self._key_dirty = True
        self._mark_key_dirty()

    def _save_key_settings(self) -> None:
        if self._capturing:
            self._cancel_capture()
        a = normalize_hotkey(self.anchor_hk_edit.text())
        c_hk = normalize_hotkey(self.cal_hk_edit.text())
        for label, hk in (("锚点快捷键", a), ("校准快捷键", c_hk)):
            if not hk:
                self._set_key_status(f"{label}不能为空", theme.RED)
                return
            ok, msg = is_valid_hotkey(hk)
            if not ok:
                self._set_key_status(f"{label}无效：{msg}", theme.RED)
                return
        if a == c_hk:
            self._set_key_status("锚点快捷键与校准快捷键不能相同", theme.RED)
            return
        sound_path = self.anchor_sound_combo.currentData() or "anchor.wav"
        self.app.cfg.update(
            sync_anchor_hotkey=a,
            sync_calibrate_hotkey=c_hk,
            sync_anchor_sound_enabled=bool(self.anchor_sound_cb.isChecked()),
            sync_anchor_sound_path=sound_path,
            sync_anchor_volume=self.anchor_vol_slider.value() / 100.0,
        )
        try:
            errors = self.app.refresh_hotkeys()
        except Exception as exc:  # noqa: BLE001
            errors = [str(exc)]
        self._key_dirty = False
        self._loading_keys = True
        self.anchor_hk_edit.setText(a.upper())
        self.cal_hk_edit.setText(c_hk.upper())
        self._loading_keys = False
        self._update_key_dirty_ui()
        self._refresh_hotkey_texts()
        self.app.emit_change("sync_settings")
        if errors:
            self._set_key_status("已保存，但存在冲突：" + "；".join(errors), theme.ORANGE)
        else:
            self._set_key_status("已保存", theme.GREEN)

    def _revert_key_settings(self) -> None:
        if self._capturing:
            self._cancel_capture()
        self._load_key_settings()

    def hideEvent(self, event) -> None:
        if self._capturing:
            self._cancel_capture()
        super().hideEvent(event)

    def _refresh_hotkey_texts(self) -> None:
        c = self.app.cfg.data
        anchor_hk = normalize_hotkey(c.sync_anchor_hotkey or "f10").upper() or "F10"
        cal_hk = normalize_hotkey(c.sync_calibrate_hotkey or "ctrl+f10").upper() or "CTRL+F10"
        self.hint_label.setText(
            f"对局进行中按 {anchor_hk} 创建该对局锚点（仅旁听按键，不拦截 Steam 标记，"
            f"Steam 标记请以 Steam 界面为准）；回放校准快捷键 {cal_hk}。")
        self.btn_calibrate.setToolTip(
            f"快捷键 {cal_hk}；请先在 Steam 定位到对应标记并暂停录像")
        self.anchor_empty.setText(f"该对局还没有锚点：对局进行中按 {anchor_hk} 创建。")
        self.hint_label.setToolTip(
            "若 GamePulse 已创建锚点但 Steam 时间轴上没有标记，请检查：\n"
            "· Steam 设置 → 游戏录制 中时间轴快捷键仍为 Steam 自己的 F11（GamePulse 锚点默认是 F10），且录制/叠加层已开启；\n"
            "· 游戏以管理员身份运行时，GamePulse 也需以管理员身份运行；\n"
            "· 独占全屏可能拦截叠加层，建议改为无边框窗口模式。\n"
            f"GamePulse 只能确认自身检测到 {anchor_hk} 并创建锚点，无法验证 Steam 是否添加标记。")

    # ---------------- 页面生命周期 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._key_dirty and not self._capturing:
            self._load_key_settings()
        self._refresh_hotkey_texts()
        self._sync_overlay_btn()
        self.refresh_matches(keep=True)

    def refresh_matches(self, keep: bool = True, force: bool = False) -> None:
        try:
            sessions = [s for s in self.app.db.list_sessions()
                        if s.get("status") in ("completed", "interrupted")]
        except Exception:  # noqa: BLE001
            sessions = []
        matches: list[tuple[dict, dict]] = []
        for s in sessions:
            try:
                for m in self.app.db.list_matches_asc(s["id"]):
                    matches.append((s, m))
            except Exception:  # noqa: BLE001
                continue
        self._sessions = sessions
        self._match_rows = matches
        prev = self.match_combo.currentData() if keep else None
        self._loading = True
        self.match_combo.blockSignals(True)
        self.match_combo.clear()
        if not matches:
            self.match_combo.addItem("暂无可回放的对局（可在单场复盘 → 管理对局中补建）", None)
        else:
            for s, m in matches:
                t = (s.get("start_time_local") or "")[:16].replace("T", " ")
                st_txt = _fmt_clock(m.get("start_epoch"))
                en_txt = _fmt_clock(m.get("end_epoch")) if m.get("end_epoch") else "进行中"
                label = (f"{t} · {m.get('game_name') or s.get('game_name') or '未命名'} · "
                         f"对局 #{m.get('match_no')} · {st_txt}-{en_txt} · "
                         f"{fmt_duration(_match_duration_ms(m))}")
                self.match_combo.addItem(label, m["id"])
            idx = self.match_combo.findData(prev) if prev else -1
            if idx < 0:
                idx = self.match_combo.findData(self._current_mid)
            self.match_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.match_combo.blockSignals(False)
        self._loading = False
        mid = self.match_combo.currentData() or ""
        if mid != self._current_mid:
            self._load_match(mid)
        elif force or not mid:
            self._reload_anchors()

    def _on_sessions_signal(self) -> None:
        if self.isVisible():
            self.refresh_matches(keep=True)

    def _load_match(self, mid: str) -> None:
        self._current_mid = mid or ""
        self._selected_anchor_id = None
        if self._current_mid:
            self.app.playback.set_match(self._current_mid)
        else:
            self.app.playback.set_session("")
        self._reload_anchors()

    def _on_match_changed(self, _index: int) -> None:
        if self._loading:
            return
        mid = self.match_combo.currentData() or ""
        if mid != self._current_mid:
            self._load_match(mid)

    # ---------------- 锚点列表 ----------------
    def _reload_anchors(self) -> None:
        try:
            rows = self.app.db.list_sync_anchors_for_match(self._current_mid) if self._current_mid else []
        except Exception:  # noqa: BLE001
            rows = []
        self._anchors = rows
        ids = {a["id"] for a in rows}
        if self._selected_anchor_id and self._selected_anchor_id not in ids:
            self._selected_anchor_id = None
            self.app.playback.clear_selection()
        self.anchor_table.blockSignals(True)
        self.anchor_table.setRowCount(len(rows))
        for r, a in enumerate(rows):
            try:
                created = datetime.fromtimestamp(float(a.get("wall_clock_epoch") or 0)).strftime(
                    "%Y-%m-%d %H:%M:%S")
            except Exception:  # noqa: BLE001
                created = (a.get("created_at") or "")[:19].replace("T", " ")
            phase = _PHASE_SHORT.get(a.get("phase"), a.get("phase") or "")
            vals = [
                f"#{a.get('anchor_no')}",
                _fmt_anchor_ms(a.get("session_elapsed_ms")),
                created,
                "是" if a.get("used_for_sync") else "否",
                a.get("note") or "",
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, a["id"])
                    it.setToolTip(f"创建阶段：{phase}")
                if c in (0, 1, 2, 3):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 3 and a.get("used_for_sync"):
                    it.setForeground(QColor(theme.ACCENT))
                self.anchor_table.setItem(r, c, it)
            if a["id"] == self._selected_anchor_id:
                self.anchor_table.selectRow(r)
        self.anchor_table.blockSignals(False)
        self.anchor_empty.setVisible(len(rows) == 0)
        self.anchor_count.setText(f"共 {len(rows)} 个锚点" if rows else "")
        self.btn_edit_note.setEnabled(bool(rows))
        self.btn_delete_anchor.setEnabled(bool(rows))

    def _row_anchor(self) -> dict | None:
        rows = self.anchor_table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.anchor_table.item(rows[0].row(), 0)
        aid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((a for a in self._anchors if a["id"] == aid), None)

    def _on_anchor_selected(self) -> None:
        a = self._row_anchor()
        aid = a["id"] if a else None
        if aid == self._selected_anchor_id:
            return
        self._selected_anchor_id = aid
        if aid:
            self.app.playback.select_anchor(aid)

    def _edit_note(self) -> None:
        a = self._row_anchor()
        if not a:
            return
        text, ok = QInputDialog.getText(
            self, "编辑备注", f"锚点 #{a.get('anchor_no')} 的备注：", text=a.get("note") or "")
        if not ok:
            return
        try:
            self.app.db.update_sync_anchor_note(a["id"], text)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "修改失败", str(exc))
            return
        self._reload_anchors()

    def _delete_anchor(self) -> None:
        a = self._row_anchor()
        if not a:
            return
        r = QMessageBox.question(
            self, "删除锚点",
            f"确定删除锚点 #{a.get('anchor_no')}？\n仅删除该同步锚点，不影响任何心率采样数据。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.app.db.delete_sync_anchor(a["id"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        if self._selected_anchor_id == a["id"]:
            self._selected_anchor_id = None
            self.app.playback.clear_selection()
        self._reload_anchors()

    # ---------------- 回放控制 ----------------
    def _on_calibrate(self) -> None:
        if not self._selected_anchor_id:
            return
        self.app.playback.calibrate()

    def _on_start(self) -> None:
        self.app.playback.start_play()

    def _on_pause(self) -> None:
        self.app.playback.pause_play()

    def _on_stop(self) -> None:
        self.app.playback.stop_replay()

    # ---------------- 悬浮窗 ----------------
    def _toggle_overlay(self) -> None:
        self.app.set_overlay_enabled(not bool(self.app.cfg.data.overlay_enabled))

    def _sync_overlay_btn(self) -> None:
        self.overlay_btn.setText("隐藏悬浮窗" if self.app.cfg.data.overlay_enabled else "显示悬浮窗")

    def _on_offset_spin_changed(self, value: float) -> None:
        if getattr(self, "_syncing_offset", False):
            return
        self.app.playback.set_offset_ms(int(round(float(value) * 1000)))

    def _on_countdown_changed(self, value: int) -> None:
        self.app.cfg.update(sync_countdown_seconds=int(value))

    # ---------------- 周期刷新 ----------------
    def _tick(self) -> None:
        if not self.isVisible():
            return
        pb = self.app.playback.snapshot()
        secs_left = (pb.countdown_remaining_ms + 999) // 1000 if pb.countdown_remaining_ms > 0 else 0
        if secs_left > 0:
            self.state_pill.set(f"倒计时 {secs_left} 秒", "success")
        else:
            self.state_pill.set(pb.state_label, _STATE_TONES.get(pb.state, "neutral"))
        if pb.state == STATE_CALIBRATED and self._prev_pb_state != STATE_CALIBRATED:
            # 校准（按钮或校准快捷键）会把锚点标记为已用于同步，刷新列表显示
            self._reload_anchors()
        self._prev_pb_state = pb.state

        if pb.anchor_id and pb.anchor_id != self._selected_anchor_id:
            # 例如通过全局热键校准后，保持界面与控制器一致
            self._selected_anchor_id = pb.anchor_id
            for r in range(self.anchor_table.rowCount()):
                it = self.anchor_table.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == pb.anchor_id:
                    self.anchor_table.blockSignals(True)
                    self.anchor_table.selectRow(r)
                    self.anchor_table.blockSignals(False)
                    break

        st = self.app.engine.snapshot()
        show_live_hint = bool(pb.engaged and st.phase != "idle")
        if self.live_hint.isVisible() != show_live_hint:
            self.live_hint.setVisible(show_live_hint)
        if show_live_hint and not self.live_hint.text():
            self.live_hint.setText("实时采集仍在后台运行，回放仅接管当前显示")

        if pb.engaged:
            lead = (f"倒计时 {secs_left} 秒后从同步点开始" if secs_left > 0 else pb.phase_label)
            if pb.missing or pb.bpm is None:
                self.bpm_label.setText("--")
                self.bpm_label.setStyleSheet(
                    f"font-size: 64px; font-weight: 800; color: {theme.MUTED};")
                self.missing_label.setText(pb.missing_reason or "数据缺失")
                self.missing_label.setVisible(True)
                self.meta_label.setText(f"{lead} · {_fmt_play_time(pb.elapsed_ms)}")
            else:
                self.bpm_label.setText(str(pb.bpm))
                self.bpm_label.setStyleSheet(
                    f"font-size: 64px; font-weight: 800; color: {theme.ACCENT};")
                self.missing_label.setVisible(False)
                parts = [lead, _fmt_play_time(pb.elapsed_ms)]
                if pb.game_name:
                    parts.append(pb.game_name)
                self.meta_label.setText(" · ".join(parts))
        else:
            self.bpm_label.setText("--")
            self.bpm_label.setStyleSheet(
                f"font-size: 64px; font-weight: 800; color: {theme.MUTED};")
            self.missing_label.setVisible(False)
            if pb.state == STATE_AWAITING:
                self.meta_label.setText("已选择锚点：请在 Steam 定位到对应标记并暂停后点击「同步到当前回放位置」")
            else:
                self.meta_label.setText("选择会话与锚点后校准")

        a = next((x for x in self._anchors if x["id"] == self._selected_anchor_id), None)
        if a:
            phase = _PHASE_SHORT.get(a.get("phase"), a.get("phase") or "")
            info = f"锚点 #{a.get('anchor_no')} · {phase} · {_fmt_anchor_ms(a.get('session_elapsed_ms'))}"
            if a.get("note"):
                info += f" · 备注：{a['note']}"
            self.anchor_info.setText(info)
        else:
            self.anchor_info.setText("未选择锚点")

        has_anchor = bool(a)
        self.btn_calibrate.setEnabled(has_anchor)
        self.btn_start.setEnabled(pb.state == STATE_CALIBRATED)
        self.btn_pause.setEnabled(pb.state == STATE_PLAYING)
        self.btn_stop.setEnabled(pb.state in (STATE_CALIBRATED, STATE_PLAYING, STATE_STALE))
        for b in self._offset_buttons:
            b.setEnabled(pb.engaged)
        self.offset_spin.setEnabled(pb.engaged)
        if not self.offset_spin.hasFocus():
            self._syncing_offset = True
            self.offset_spin.setValue(pb.offset_ms / 1000.0)
            self._syncing_offset = False
