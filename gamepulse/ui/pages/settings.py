"""软件设置：数据源（蓝牙/WS）、记录参数、音效缓冲、数据管理与连接日志。"""
from __future__ import annotations

import os
import threading
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QScrollArea, QSlider, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ... import paths
from ...core.ble_client import BleClient
from ...core.config import effective_gap_threshold_ms
from ..widgets import Card, make_button

class _NoWheelSpinBox(QSpinBox):
    """禁用鼠标滚轮修改数值，避免在设置页滚动时误改参数。"""
    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class _NoWheelDoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class _NoWheelSlider(QSlider):
    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


def _resolve_app_version() -> str:
    """源码运行显示仓库版本；PyInstaller 冻结版读取打包的 VERSION（如 2.1-PreReleases）。"""
    try:
        if paths.FROZEN:
            vf = paths.RESOURCE_DIR / "VERSION"
            if vf.is_file():
                v = vf.read_text(encoding="utf-8").strip()
                if v:
                    return v
    except Exception:  # noqa: BLE001
        pass
    return "2.1-Beta"


APP_VERSION = _resolve_app_version()


class SettingsPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._scan_thread: threading.Thread | None = None
        self._scan_result: list[dict] | None = None
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(200)
        self._scan_timer.timeout.connect(self._poll_scan)
        self._overlay_loading = True
        self._overlay_timer = QTimer(self)
        self._overlay_timer.setSingleShot(True)
        self._overlay_timer.setInterval(80)
        self._overlay_timer.timeout.connect(self._overlay_live_apply)
        self._build()
        self.load_from_config()

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(10)
        title = QLabel("软件设置")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        # ---- 数据源设置 ----
        src_card = Card("心率数据源（内置蓝牙直连 / HeartRateMonitor WebSocket）")
        sform = QFormLayout()
        sform.setSpacing(8)
        self.source_mode_combo = QComboBox()
        self.source_mode_combo.addItem("自动（智能）：HeartRateMonitor 在提供心率就用它，否则用内置蓝牙", "auto")
        self.source_mode_combo.addItem("内置蓝牙（BLE 直连手表，不需要 HeartRateMonitor）", "ble")
        self.source_mode_combo.addItem("HeartRateMonitor（WebSocket 127.0.0.1:8001）", "ws")
        sform.addRow("数据源模式", self.source_mode_combo)
        ble_row = QHBoxLayout()
        self.ble_addr_edit = QLineEdit()
        self.ble_addr_edit.setPlaceholderText("AA:BB:CC:DD:EE:FF")
        self.ble_addr_edit.setFixedWidth(170)
        self.ble_name_edit = QLineEdit()
        self.ble_name_edit.setPlaceholderText("设备名称（可选，仅显示用）")
        self.btn_scan = make_button("扫描蓝牙设备")
        self.btn_scan.clicked.connect(self._start_scan)
        ble_row.addWidget(QLabel("地址"))
        ble_row.addWidget(self.ble_addr_edit)
        ble_row.addWidget(QLabel("名称"))
        ble_row.addWidget(self.ble_name_edit, 1)
        ble_row.addWidget(self.btn_scan)
        sform.addRow("蓝牙手表", ble_row)
        pick_row = QHBoxLayout()
        self.scan_combo = QComboBox()
        self.scan_combo.setVisible(False)
        pick_row.addWidget(self.scan_combo, 1)
        self.btn_use_scan = make_button("使用此设备")
        self.btn_use_scan.setVisible(False)
        self.btn_use_scan.clicked.connect(self._use_scanned)
        pick_row.addWidget(self.btn_use_scan)
        self.scan_label = QLabel("点击“扫描蓝牙设备”查找开启了心率广播的手表（❤ 表示广播 0x180D 心率服务）")
        self.scan_label.setObjectName("muted")
        pick_row.addWidget(self.scan_label, 2)
        sform.addRow("", pick_row)
        self.fallback_cb = QCheckBox("蓝牙不可用或被占用时，自动回退到 HeartRateMonitor WebSocket")
        sform.addRow("", self.fallback_cb)
        self.manage_cb = QCheckBox("WS 模式下由 GamePulse 自动启动 / 关闭 HeartRateMonitor.exe")
        sform.addRow("", self.manage_cb)
        hrm_row = QHBoxLayout()
        self.hrm_path_edit = QLineEdit()
        self.hrm_path_edit.setPlaceholderText("留空 = 上一级目录 HeartRateMonitor.exe")
        hrm_row.addWidget(self.hrm_path_edit, 1)
        b_hrm = make_button("浏览…")
        b_hrm.clicked.connect(self._browse_hrm)
        hrm_row.addWidget(b_hrm)
        sform.addRow("HeartRateMonitor 路径", hrm_row)
        src_card.vbox.addLayout(sform)
        src_hint = QLabel("手表需开启“心率广播”；内置蓝牙与 HeartRateMonitor 二选一（多数手表仅允许单个连接）；蓝牙约 1 秒推送一次。")
        src_hint.setObjectName("muted")
        src_hint.setWordWrap(True)
        src_card.vbox.addWidget(src_hint)
        lay.addWidget(src_card)

        # ---- 全局快捷键权限 ----
        admin_card = Card("全局快捷键权限（全屏游戏）")
        arow = QHBoxLayout()
        self.admin_label = QLabel("")
        self.admin_label.setStyleSheet("font-weight: 600;")
        arow.addWidget(self.admin_label)
        self.btn_elevate = make_button("以管理员身份重启", "primary")
        self.btn_elevate.clicked.connect(self._elevate_now)
        arow.addWidget(self.btn_elevate)
        arow.addStretch(1)
        admin_card.vbox.addLayout(arow)
        self.run_admin_cb = QCheckBox("启动 GamePulse 时自动请求管理员权限（UAC）")
        admin_card.vbox.addWidget(self.run_admin_cb)
        admin_hint = QLabel("游戏以管理员身份运行时，GamePulse 也需管理员权限才能接收全局快捷键；“自动请求管理员权限”在下次启动生效。")
        admin_hint.setObjectName("muted")
        admin_hint.setWordWrap(True)
        admin_card.vbox.addWidget(admin_hint)
        lay.addWidget(admin_card)

        # ---- 心率悬浮窗 ----
        ov_card = Card("心率悬浮窗（置顶显示实时心率）")
        oform = QFormLayout()
        oform.setSpacing(8)
        ov_row = QHBoxLayout()
        self.overlay_enable_cb = QCheckBox("启用悬浮窗")
        self.overlay_enable_cb.toggled.connect(self._overlay_apply_partial)
        ov_row.addWidget(self.overlay_enable_cb)
        self.overlay_lock_cb = QCheckBox("锁定（点击穿透，不可拖动；解锁请回到本页取消勾选）")
        self.overlay_lock_cb.toggled.connect(self._overlay_apply_partial)
        ov_row.addWidget(self.overlay_lock_cb)
        ov_row.addStretch(1)
        oform.addRow("", ov_row)
        size_row = QHBoxLayout()
        self.overlay_size_spin = _NoWheelSpinBox()
        self.overlay_size_spin.setRange(14, 96)
        self.overlay_size_spin.setSingleStep(2)
        self.overlay_size_spin.setSuffix(" px")
        size_row.addWidget(QLabel("字号"))
        size_row.addWidget(self.overlay_size_spin)
        size_row.addSpacing(12)
        size_row.addWidget(QLabel("颜色"))
        self.overlay_color_edit = QLineEdit()
        self.overlay_color_edit.setFixedWidth(90)
        size_row.addWidget(self.overlay_color_edit)
        b_color = make_button("选择颜色")
        b_color.clicked.connect(self._pick_overlay_color)
        size_row.addWidget(b_color)
        size_row.addSpacing(12)
        size_row.addWidget(QLabel("不透明度"))
        self.overlay_opacity_slider = _NoWheelSlider(Qt.Orientation.Horizontal)
        self.overlay_opacity_slider.setRange(20, 100)
        self.overlay_opacity_slider.setFixedWidth(130)
        self.overlay_opacity_label = QLabel("85%")
        self.overlay_opacity_label.setFixedWidth(42)
        self.overlay_opacity_slider.valueChanged.connect(lambda v: self.overlay_opacity_label.setText(f"{v}%"))
        size_row.addWidget(self.overlay_opacity_slider)
        size_row.addWidget(self.overlay_opacity_label)
        size_row.addStretch(1)
        oform.addRow("样式", size_row)
        fmt_row = QHBoxLayout()
        self.overlay_fmt_edit = QLineEdit()
        self.overlay_fmt_edit.setPlaceholderText("❤ {bpm}")
        fmt_row.addWidget(self.overlay_fmt_edit, 1)
        self.overlay_extra_cb = QCheckBox("显示第二行状态")
        fmt_row.addWidget(self.overlay_extra_cb)
        self.overlay_extra_mode_combo = QComboBox()
        self.overlay_extra_mode_combo.addItem("文字说明", "text")
        self.overlay_extra_mode_combo.addItem("简化图标", "icon")
        self.overlay_extra_mode_combo.setToolTip(
            "文字说明：阶段 · 时间 · 游戏名\n简化图标：仅显示图标与时间（赛前/赛后显示倒计时）")
        fmt_row.addWidget(self.overlay_extra_mode_combo)
        oform.addRow("显示格式", fmt_row)
        fmt_hint = QLabel("修改后实时预览并自动保存；占位符：{bpm} {phase} {time} {game}；"
                          "第二行状态可关闭或切换为简化图标（仅图标+时间）；未锁定时可拖动位置。")
        fmt_hint.setObjectName("muted")
        fmt_hint.setWordWrap(True)
        oform.addRow("", fmt_hint)
        # 实时预览：任何样式改动 80ms 防抖后立即生效
        self.overlay_size_spin.valueChanged.connect(self._overlay_schedule_live)
        self.overlay_opacity_slider.valueChanged.connect(self._overlay_schedule_live)
        self.overlay_color_edit.editingFinished.connect(self._overlay_schedule_live)
        self.overlay_fmt_edit.editingFinished.connect(self._overlay_schedule_live)
        self.overlay_extra_cb.toggled.connect(self._on_overlay_extra_changed)
        self.overlay_extra_mode_combo.currentIndexChanged.connect(self._overlay_schedule_live)
        ov_card.vbox.addLayout(oform)
        ov_btns = QHBoxLayout()
        b_ov_reset = make_button("重置悬浮窗位置")
        b_ov_reset.clicked.connect(self._overlay_reset_pos)
        ov_btns.addWidget(b_ov_reset)
        ov_btns.addStretch(1)
        self.overlay_status = QLabel("")
        self.overlay_status.setObjectName("muted")
        ov_btns.addWidget(self.overlay_status)
        ov_card.vbox.addLayout(ov_btns)
        lay.addWidget(ov_card)

        card = Card("参数设置")
        form = QFormLayout()
        form.setSpacing(10)
        self.ws_edit = QLineEdit()
        form.addRow("WebSocket 地址（HRM 模式）", self.ws_edit)
        self.auto_cb = QCheckBox("启动软件时自动连接数据源")
        form.addRow("", self.auto_cb)
        rrow = QHBoxLayout()
        self.rec_min = _NoWheelDoubleSpinBox()
        self.rec_min.setRange(0.2, 60)
        self.rec_min.setSingleStep(0.5)
        self.rec_min.setSuffix(" 秒")
        self.rec_max = _NoWheelDoubleSpinBox()
        self.rec_max.setRange(0.2, 300)
        self.rec_max.setSingleStep(1)
        self.rec_max.setSuffix(" 秒")
        rrow.addWidget(QLabel("最小"))
        rrow.addWidget(self.rec_min)
        rrow.addWidget(QLabel("最大"))
        rrow.addWidget(self.rec_max)
        rrow.addStretch(1)
        form.addRow("断线重连退避", rrow)
        self.baseline_spin = _NoWheelSpinBox()
        self.baseline_spin.setRange(0, 3600)
        self.baseline_spin.setSuffix(" 秒")
        form.addRow("默认赛前基线时长", self.baseline_spin)
        self.recovery_spin = _NoWheelSpinBox()
        self.recovery_spin.setRange(0, 3600)
        self.recovery_spin.setSuffix(" 秒")
        form.addRow("默认赛后恢复时长", self.recovery_spin)
        self.gap_spin = _NoWheelSpinBox()
        self.gap_spin.setRange(2000, 60000)
        self.gap_spin.setSingleStep(500)
        self.gap_spin.setSuffix(" ms")
        self.gap_spin.setToolTip("实际判定阈值不低于 2×名义采样间隔；约 1Hz 采样建议使用默认 3000 ms，避免采样抖动被误判为中断。")
        form.addRow("数据中断判定阈值", self.gap_spin)
        gap_hint = QLabel("实际中断阈值不低于 2×名义采样间隔（约 1Hz 采样抖动不会被误判为数据中断）。")
        gap_hint.setObjectName("muted")
        gap_hint.setWordWrap(True)
        form.addRow("", gap_hint)
        self.interval_spin = _NoWheelSpinBox()
        self.interval_spin.setRange(100, 10000)
        self.interval_spin.setSingleStep(100)
        self.interval_spin.setSuffix(" ms")
        form.addRow("名义采样间隔（计算缺失比例）", self.interval_spin)
        self.buffer_spin = _NoWheelSpinBox()
        self.buffer_spin.setRange(10, 200)
        self.buffer_spin.setSingleStep(10)
        self.buffer_spin.setSuffix(" ms")
        form.addRow("音效输出缓冲（重启后生效）", self.buffer_spin)
        self.test_sec_spin = _NoWheelSpinBox()
        self.test_sec_spin.setRange(0, 30)
        self.test_sec_spin.setSuffix(" 秒")
        form.addRow("音效录制测试默认倒计时", self.test_sec_spin)
        card.vbox.addLayout(form)
        roww = QHBoxLayout()
        b_save = make_button("保存设置", "primary")
        b_save.clicked.connect(self._save)
        roww.addWidget(b_save)
        self.save_label = QLabel("")
        self.save_label.setObjectName("muted")
        roww.addWidget(self.save_label, 1)
        card.vbox.addLayout(roww)
        lay.addWidget(card)

        data_card = Card("数据管理（全部保存在本地，不上传任何数据）")
        drow = QHBoxLayout()
        for text, fn in (("打开数据目录", lambda: self._open_dir(paths.DATA_DIR)),
                         ("打开导出目录", lambda: self._open_dir(paths.EXPORT_DIR)),
                         ("打开日志目录", lambda: self._open_dir(paths.LOG_DIR)),
                         ("立即备份数据库", self._backup)):
            b = make_button(text)
            b.clicked.connect(fn)
            drow.addWidget(b)
        drow.addStretch(1)
        data_card.vbox.addLayout(drow)
        self.data_label = QLabel("")
        self.data_label.setObjectName("muted")
        self.data_label.setWordWrap(True)
        data_card.vbox.addWidget(self.data_label)
        lay.addWidget(data_card)

        log_card = Card("连接日志（最近 100 条）")
        self.log_table = QTableWidget(0, 3)
        self.log_table.setHorizontalHeaderLabels(["时间", "事件", "详情"])
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_table.setAlternatingRowColors(True)
        hh = self.log_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.log_table.setColumnWidth(0, 175)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.log_table.setColumnWidth(1, 165)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        log_card.vbox.addWidget(self.log_table)
        lr = QHBoxLayout()
        b_ref = make_button("刷新日志")
        b_ref.clicked.connect(self._reload_logs)
        lr.addWidget(b_ref)
        lr.addStretch(1)
        about = QLabel(f"GamePulse v{APP_VERSION} · 本地运行 · 离线优先 · Steam 录像时间轴同步 · 独立对局管理")
        about.setObjectName("muted")
        lr.addWidget(about)
        log_card.vbox.addLayout(lr)
        lay.addWidget(log_card)
        scroll.setWidget(content)
        outer.addWidget(scroll)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reload_logs()
        self._reload_data_label()
        self._refresh_admin_ui()
        self._load_overlay_ui()

    def load_from_config(self) -> None:
        c = self.app.cfg.data
        idx = self.source_mode_combo.findData((c.source_mode or "auto").lower())
        if idx >= 0:
            self.source_mode_combo.setCurrentIndex(idx)
        self.ble_addr_edit.setText(c.ble_address or "")
        self.ble_name_edit.setText(c.ble_device_name or "")
        self.fallback_cb.setChecked(bool(c.ble_fallback_ws))
        self.manage_cb.setChecked(bool(c.hrm_manage_process))
        self.hrm_path_edit.setText(c.hrm_exe_path or "")
        self.run_admin_cb.setChecked(bool(c.run_as_admin))
        self.ws_edit.setText(c.ws_url)
        self.auto_cb.setChecked(bool(c.auto_connect))
        self.rec_min.setValue(float(c.reconnect_min_seconds))
        self.rec_max.setValue(float(c.reconnect_max_seconds))
        self.baseline_spin.setValue(int(c.baseline_seconds))
        self.recovery_spin.setValue(int(c.recovery_seconds))
        self.gap_spin.setValue(int(effective_gap_threshold_ms(c)))
        self.interval_spin.setValue(int(c.expected_interval_ms))
        self.buffer_spin.setValue(int(c.audio_buffer_ms))
        self.test_sec_spin.setValue(int(c.sound_test_seconds))
        self._refresh_admin_ui()
        self._load_overlay_ui()

    # ---------------- 管理员权限 ----------------
    def _refresh_admin_ui(self) -> None:
        try:
            admin = self.app.is_elevated()
        except Exception:  # noqa: BLE001
            admin = False
        if admin:
            self.admin_label.setText("当前权限：管理员 ✓（全屏/管理员游戏下全局快捷键可正常接收）")
            self.admin_label.setStyleSheet("color: #7cf0b0; font-weight: 600;")
        else:
            self.admin_label.setText("当前权限：普通用户 ⚠ 若游戏以管理员身份运行，全屏下快捷键可能无效")
            self.admin_label.setStyleSheet("color: #ffb74d; font-weight: 600;")
        self.btn_elevate.setEnabled(not admin)

    def _elevate_now(self) -> None:
        if self.app.is_elevated():
            return
        st = self.app.engine.snapshot()
        if st.phase != "idle":
            QMessageBox.warning(self, "正在记录中", "请先结束当前会话，再以管理员身份重启。")
            return
        r = QMessageBox.question(
            self, "以管理员身份重启",
            "将通过 UAC 提权启动新的管理员实例，当前窗口随后会自动关闭。\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if r != QMessageBox.StandardButton.Yes:
            return
        if self.app.elevate_now():
            self.app.cfg.update(run_as_admin=True)
            QMessageBox.information(self, "正在重启", "已启动管理员实例，当前普通权限窗口即将关闭。")
            win = self.window()
            if win is not None:
                win.close()
        else:
            QMessageBox.warning(self, "提权未完成", "UAC 提权被取消或失败，当前仍以普通权限运行。")

    # ---------------- 悬浮窗设置 ----------------
    def _load_overlay_ui(self) -> None:
        c = self.app.cfg.data
        self._overlay_loading = True
        widgets = (self.overlay_enable_cb, self.overlay_lock_cb, self.overlay_extra_cb,
                   self.overlay_extra_mode_combo, self.overlay_size_spin,
                   self.overlay_opacity_slider, self.overlay_color_edit, self.overlay_fmt_edit)
        for w in widgets:
            w.blockSignals(True)
        try:
            self.overlay_enable_cb.setChecked(bool(c.overlay_enabled))
            self.overlay_lock_cb.setChecked(bool(c.overlay_locked))
            self.overlay_extra_cb.setChecked(bool(c.overlay_show_extra))
            mode = getattr(c, "overlay_extra_mode", "text") or "text"
            mi = self.overlay_extra_mode_combo.findData(mode)
            self.overlay_extra_mode_combo.setCurrentIndex(mi if mi >= 0 else 0)
            self.overlay_extra_mode_combo.setEnabled(bool(c.overlay_show_extra))
            self.overlay_size_spin.setValue(int(c.overlay_font_size))
            self.overlay_color_edit.setText(c.overlay_color or "#ff5252")
            val = int(round(float(c.overlay_opacity) * 100))
            self.overlay_opacity_slider.setValue(max(20, min(100, val)))
            self.overlay_opacity_label.setText(f"{max(20, min(100, val))}%")
            self.overlay_fmt_edit.setText(c.overlay_format or "❤ {bpm}")
        finally:
            for w in widgets:
                w.blockSignals(False)
            self._overlay_loading = False

    def _pick_overlay_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.overlay_color_edit.text() or "#ff5252"), self, "选择悬浮窗颜色")
        if col.isValid():
            self.overlay_color_edit.setText(col.name().upper())
            self._overlay_schedule_live()

    def _collect_overlay_fields(self, warn: bool = True) -> dict | None:
        color = self.overlay_color_edit.text().strip() or "#ff5252"
        if not QColor(color).isValid():
            if warn:
                QMessageBox.warning(self, "颜色无效", "请输入 #RRGGBB 格式的颜色，例如 #ff5252")
                return None
            color = self.app.cfg.data.overlay_color or "#ff5252"
        fmt = self.overlay_fmt_edit.text().strip() or "❤ {bpm}"
        return dict(
            overlay_enabled=self.overlay_enable_cb.isChecked(),
            overlay_locked=self.overlay_lock_cb.isChecked(),
            overlay_font_size=int(self.overlay_size_spin.value()),
            overlay_color=color,
            overlay_opacity=self.overlay_opacity_slider.value() / 100.0,
            overlay_format=fmt,
            overlay_show_extra=self.overlay_extra_cb.isChecked(),
            overlay_extra_mode=self.overlay_extra_mode_combo.currentData() or "text",
        )

    def _on_overlay_extra_changed(self, checked: bool) -> None:
        self.overlay_extra_mode_combo.setEnabled(bool(checked))
        self._overlay_schedule_live()

    def _overlay_schedule_live(self, *_args) -> None:
        if self._overlay_loading:
            return
        self._overlay_timer.start()

    def _overlay_live_apply(self) -> None:
        if self._overlay_loading:
            return
        fields = self._collect_overlay_fields(warn=False)
        if not fields:
            return
        self.app.cfg.update(**fields)
        self.app.apply_overlay_settings()
        self.overlay_status.setText("已实时应用" if fields["overlay_enabled"] else "已保存（未启用悬浮窗）")

    def _overlay_apply_partial(self, *_args) -> None:
        """启用/锁定复选框即时生效。"""
        if self._overlay_loading:
            return
        self._overlay_timer.stop()
        fields = self._collect_overlay_fields(warn=False)
        if not fields:
            return
        self.app.cfg.update(**fields)
        self.app.apply_overlay_settings()
        self.overlay_status.setText("已实时应用" if fields["overlay_enabled"] else "已保存（未启用悬浮窗）")

    def _overlay_reset_pos(self) -> None:
        self.app.cfg.update(overlay_x=-1, overlay_y=-1)
        ov = self.app.ensure_overlay()
        if ov is not None:
            ov._reposition_if_needed()
        self.overlay_status.setText("已重置到屏幕右上角")

    # ---------------- 蓝牙扫描 ----------------
    def _start_scan(self) -> None:
        if self._scan_thread and self._scan_thread.is_alive():
            return
        self._scan_result = None
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("扫描中…")
        self.scan_label.setText("正在扫描附近蓝牙设备（约 8 秒）…")

        def worker():
            try:
                res = BleClient.scan(8.0)
            except Exception:  # noqa: BLE001
                res = []
            self._scan_result = res

        self._scan_thread = threading.Thread(target=worker, daemon=True)
        self._scan_thread.start()
        self._scan_timer.start()

    def _poll_scan(self) -> None:
        if self._scan_result is None:
            return
        self._scan_timer.stop()
        res = self._scan_result or []
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText("扫描蓝牙设备")
        self.scan_combo.clear()
        if not res:
            self.scan_combo.setVisible(False)
            self.btn_use_scan.setVisible(False)
            self.scan_label.setText("未发现蓝牙设备，请确认手表已开启心率广播且电脑蓝牙已打开")
            return
        for d in res:
            label = ("❤ " if d.get("has_hr") else "   ") + (d.get("name") or "(无名称)") + \
                    f"  {d['address']}  RSSI {d.get('rssi', 0)}"
            self.scan_combo.addItem(label, d)
        hr_idx = next((i for i, d in enumerate(res) if d.get("has_hr") and d["address"].upper() == self.ble_addr_edit.text().strip().upper()), None)
        if hr_idx is None:
            hr_idx = next((i for i, d in enumerate(res) if d.get("has_hr")), 0)
        self.scan_combo.setCurrentIndex(hr_idx)
        self.scan_combo.setVisible(True)
        self.btn_use_scan.setVisible(True)
        self.scan_label.setText(f"发现 {len(res)} 个设备，已优先显示心率广播设备。选择后点“使用此设备”。")

    def _use_scanned(self) -> None:
        d = self.scan_combo.currentData()
        if not d:
            return
        self.ble_addr_edit.setText(d.get("address", ""))
        self.ble_name_edit.setText(d.get("name", ""))
        self.scan_label.setText(f"已选择 {d.get('name') or '(无名称)'} {d.get('address')}，点击“保存设置”生效。")

    def _browse_hrm(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "选择 HeartRateMonitor.exe", "", "可执行文件 (*.exe)")
        if f:
            self.hrm_path_edit.setText(f)

    def _save(self) -> None:
        url = self.ws_edit.text().strip()
        if not (url.startswith("ws://") or url.startswith("wss://")):
            QMessageBox.warning(self, "地址无效", "WebSocket 地址需以 ws:// 或 wss:// 开头")
            return
        addr = self.ble_addr_edit.text().strip().upper()
        if addr and len(addr.replace(":", "")) != 12:
            QMessageBox.warning(self, "地址无效", "蓝牙地址格式应类似 AA:BB:CC:DD:EE:FF")
            return
        mode = self.source_mode_combo.currentData() or "auto"
        if mode in ("ble", "auto") and not addr:
            QMessageBox.warning(self, "缺少蓝牙地址", "内置蓝牙模式需要填写或扫描选择手表蓝牙地址")
            return
        self.app.cfg.update(
            source_mode=mode, ble_address=addr, ble_device_name=self.ble_name_edit.text().strip(),
            ble_fallback_ws=self.fallback_cb.isChecked(),
            hrm_manage_process=self.manage_cb.isChecked(), hrm_exe_path=self.hrm_path_edit.text().strip(),
            run_as_admin=self.run_admin_cb.isChecked(),
            ws_url=url, auto_connect=self.auto_cb.isChecked(),
            reconnect_min_seconds=self.rec_min.value(), reconnect_max_seconds=self.rec_max.value(),
            baseline_seconds=self.baseline_spin.value(), recovery_seconds=self.recovery_spin.value(),
            gap_threshold_ms=self.gap_spin.value(), expected_interval_ms=self.interval_spin.value(),
            audio_buffer_ms=self.buffer_spin.value(), sound_test_seconds=self.test_sec_spin.value())
        # 全局“保存设置”同样保存悬浮窗样式，避免只改字号没点悬浮窗卡片里的应用按钮而丢失
        self._overlay_timer.stop()
        ov_fields = self._collect_overlay_fields(warn=False)
        if ov_fields:
            self.app.cfg.update(**ov_fields)
            self.app.apply_overlay_settings()
        st = self.app.engine.snapshot()
        if st.phase == "idle":
            self.app.apply_source_settings()
            self.save_label.setText("设置已保存，数据源已按新配置重新连接")
        else:
            self.app.emit_change("source")
            self.save_label.setText("设置已保存；当前正在记录中，数据源切换将在结束会话后或手动重连时生效")
        self.app.emit_change("settings")

    def _open_dir(self, p) -> None:
        p.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法打开", str(exc))

    def _backup(self) -> None:
        try:
            dest = self.app.db.backup()
            QMessageBox.information(self, "备份完成", f"数据库已备份到：\n{dest}")
            self._reload_data_label()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "备份失败", str(exc))

    def _reload_data_label(self) -> None:
        c = self.app.db.stats_counts()
        size = os.path.getsize(self.app.db.path) / 1024 / 1024 if os.path.exists(self.app.db.path) else 0
        self.data_label.setText(
            f"数据库：{self.app.db.path}（{size:.2f} MB）\n"
            f"已保存：会话 {c['sessions']} 场 · 原始采样 {c['samples']} 条 · 事件 {c['events']} 条\n"
            f"备份目录：{paths.BACKUP_DIR}")

    def _reload_logs(self) -> None:
        logs = self.app.db.list_connection_log(100)
        self.log_table.setRowCount(len(logs))
        for r, lg in enumerate(logs):
            try:
                ts = datetime.fromisoformat(lg["timestamp_utc"].replace("Z", "+00:00")).astimezone() \
                    .strftime("%Y-%m-%d %H:%M:%S")
            except Exception:  # noqa: BLE001
                ts = lg["timestamp_utc"]
            for c, v in enumerate([ts, lg["event"], lg.get("detail") or ""]):
                it = QTableWidgetItem(str(v))
                if c == 0:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.log_table.setItem(r, c, it)
        self._reload_data_label()
