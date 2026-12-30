"""音效管理：输出设备、默认音效库、OBS 录制测试。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QSlider, QSpinBox, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ... import paths
from ...core.audio import DEFAULT_SOUND_FILES, ensure_default_sounds
from ..widgets import Card, make_button

SOUND_DESC = {
    "kill.wav": "击杀：1320Hz→1760Hz 清脆双响",
    "death.wav": "阵亡：420Hz→160Hz 低沉下滑",
    "highlight.wav": "高光时刻：C6-E6-G6 三连上行和弦",
    "danger.wav": "危险提示：660Hz 三连急促脉冲",
    "mark.wav": "通用标记：1000Hz 短促点击音",
    "anchor.wav": "录像同步锚点：880→1318Hz 双音提示",
    "match_start.wav": "对局开始：C5-E5-A5-E6 上行明亮四连音",
    "match_end.wav": "对局结束：C6-G5-C5 下行收尾长音",
}


class SoundsPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._countdown = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._build()

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel("音效管理")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        # 设备
        dev_card = Card("音频输出设备")
        row = QHBoxLayout()
        self.dev_combo = QComboBox()
        self.dev_combo.setMinimumWidth(380)
        row.addWidget(self.dev_combo)
        b_ref = make_button("刷新设备")
        b_ref.clicked.connect(self._reload_devices)
        row.addWidget(b_ref)
        b_apply = make_button("应用设备", "primary")
        b_apply.clicked.connect(self._apply_device)
        row.addWidget(b_apply)
        b_test = make_button("测试音")
        b_test.clicked.connect(self._test_device)
        row.addWidget(b_test)
        row.addStretch(1)
        dev_card.vbox.addLayout(row)
        self.dev_status = QLabel("")
        self.dev_status.setObjectName("muted")
        self.dev_status.setWordWrap(True)
        dev_card.vbox.addWidget(self.dev_status)
        lay.addWidget(dev_card)

        # 默认音效库
        lib_card = Card("内置默认音效库")
        self.snd_table = QTableWidget(len(DEFAULT_SOUND_FILES), 3)
        self.snd_table.setHorizontalHeaderLabels(["文件", "音色说明", "操作"])
        self.snd_table.verticalHeader().setVisible(False)
        self.snd_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.snd_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.snd_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.snd_table.setColumnWidth(0, 138)
        self.snd_table.setColumnWidth(2, 88)
        self.snd_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.snd_table.verticalHeader().setDefaultSectionSize(30)
        self.snd_table.setFixedHeight(40 + len(DEFAULT_SOUND_FILES) * 30)
        for r, name in enumerate(DEFAULT_SOUND_FILES):
            self.snd_table.setItem(r, 0, QTableWidgetItem(name))
            self.snd_table.setItem(r, 1, QTableWidgetItem(SOUND_DESC.get(name, "")))
            btn = make_button("试听")
            btn.clicked.connect(lambda _=False, n=name: self._play_sound(n))
            self.snd_table.setCellWidget(r, 2, btn)
        lib_card.vbox.addWidget(self.snd_table)
        lrow = QHBoxLayout()
        b_regen = make_button("生成 / 恢复全部默认音效")
        b_regen.clicked.connect(self._regen)
        lrow.addWidget(b_regen)
        lrow.addStretch(1)
        lib_card.vbox.addLayout(lrow)
        path_lbl = QLabel(f"音效目录：{paths.SOUNDS_DIR}（事件更换音效请在“事件管理”中编辑）")
        path_lbl.setObjectName("muted")
        path_lbl.setWordWrap(True)
        lib_card.vbox.addWidget(path_lbl)
        lay.addWidget(lib_card)

        # 录制测试
        test_card = Card("音效录制测试（OBS 同步验证）")
        steps = QLabel(
            "先在 OBS 中用“应用程序音频采集/桌面音频”录制与下方一致的输出设备，再点击“开始录制测试”；"
            "倒计时结束后播放一次提示音，停止录制并回放，确认 OBS 音轨里能听到清晰提示音。")
        steps.setWordWrap(True)
        steps.setObjectName("muted")
        test_card.vbox.addWidget(steps)
        trow = QHBoxLayout()
        trow.addWidget(QLabel("测试音效"))
        self.test_combo = QComboBox()
        trow.addWidget(self.test_combo)
        trow.addWidget(QLabel("音量"))
        self.test_slider = QSlider(Qt.Orientation.Horizontal)
        self.test_slider.setRange(0, 100)
        self.test_slider.setValue(85)
        self.test_slider.setFixedWidth(140)
        trow.addWidget(self.test_slider)
        trow.addWidget(QLabel("倒计时"))
        self.count_spin = QSpinBox()
        self.count_spin.setRange(0, 15)
        self.count_spin.setSuffix(" 秒")
        self.count_spin.setValue(int(self.app.cfg.data.sound_test_seconds))
        trow.addWidget(self.count_spin)
        self.btn_test = make_button("开始录制测试", "primary")
        self.btn_test.clicked.connect(self._start_record_test)
        trow.addWidget(self.btn_test)
        trow.addStretch(1)
        test_card.vbox.addLayout(trow)
        self.test_status = QLabel("等待开始")
        self.test_status.setStyleSheet("font-size: 16px; font-weight: 600; color: #3fb6ff;")
        test_card.vbox.addWidget(self.test_status)
        lay.addWidget(test_card)

        lay.addStretch(1)

        self._reload_devices()
        self._reload_sound_files()
        self._update_dev_status()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reload_devices(keep=True)
        self._reload_sound_files()
        self._update_dev_status()

    # ---------- 设备 ----------
    def _reload_devices(self, keep: bool = False) -> None:
        cur = self.app.cfg.data.audio_device if keep else self.dev_combo.currentData()
        self.dev_combo.blockSignals(True)
        self.dev_combo.clear()
        self.dev_combo.addItem("系统默认输出", "")
        devices = self.app.audio.list_output_devices()
        for d in devices:
            self.dev_combo.addItem(f"{d['name']}  [{d['hostapi']}]", d["name"])
        idx = self.dev_combo.findData(cur or self.app.cfg.data.audio_device)
        if idx >= 0:
            self.dev_combo.setCurrentIndex(idx)
        self.dev_combo.blockSignals(False)

    def _apply_device(self) -> None:
        name = self.dev_combo.currentData() or ""
        self.app.cfg.update(audio_device=name)
        self.app.audio.set_device(name)
        self._update_dev_status()
        self.dev_status.setText(self.dev_status.text() + "　已应用。")

    def _test_device(self) -> None:
        name = self.dev_combo.currentData() or ""
        if name != (self.app.cfg.data.audio_device or ""):
            self._apply_device()
        self._play_sound("mark.wav")

    def _update_dev_status(self) -> None:
        dev = self.app.cfg.data.audio_device or "系统默认输出"
        lat = self.app.audio.output_latency_s
        lat_txt = f"，输出延迟设置约 {lat * 1000:.0f} ms" if lat else ""
        err = self.app.audio.last_error
        txt = f"当前输出：{dev}　缓冲区 {self.app.cfg.data.audio_buffer_ms} ms{lat_txt}"
        if err:
            txt += f"\n⚠ {err}"
        self.dev_status.setText(txt)

    # ---------- 音效库 ----------
    def _reload_sound_files(self) -> None:
        try:
            ensure_default_sounds(overwrite=False)
        except Exception:  # noqa: BLE001
            pass
        self.test_combo.clear()
        files = sorted({p.name for p in paths.SOUNDS_DIR.glob("*.wav")} | set(DEFAULT_SOUND_FILES))
        for f in files:
            self.test_combo.addItem(f, f)

    def _play_sound(self, name: str, volume: float | None = None) -> bool:
        ok, err = self.app.audio.play(name, 0.85 if volume is None else volume)
        self._update_dev_status()
        if not ok:
            QMessageBox.warning(self, "播放失败", err or "音频输出设备不可用")
        return ok

    def _regen(self) -> None:
        r = QMessageBox.question(self, "恢复默认音效",
                                 f"将用内置音色覆盖 sounds 目录中的 {len(DEFAULT_SOUND_FILES)} 个默认音效文件，继续吗？\n（自定义添加的其他 wav 文件不受影响）",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            n = ensure_default_sounds(overwrite=True)
            self._reload_sound_files()
            QMessageBox.information(self, "完成", f"已重新生成 {n} 个默认音效文件")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "失败", str(exc))

    # ---------- 录制测试 ----------
    def _start_record_test(self) -> None:
        if self._timer.isActive():
            return
        self._countdown = int(self.count_spin.value())
        self.btn_test.setEnabled(False)
        if self._countdown <= 0:
            self._fire_test_sound()
            return
        self.test_status.setText(f"倒计时 {self._countdown} 秒… 请先在 OBS 开始录制")
        self.app.cfg.update(sound_test_seconds=self._countdown)
        self._timer.start(1000)

    def _tick(self) -> None:
        self._countdown -= 1
        if self._countdown <= 0:
            self._timer.stop()
            self._fire_test_sound()
            return
        self.test_status.setText(f"倒计时 {self._countdown} 秒… 请先在 OBS 开始录制")

    def _fire_test_sound(self) -> None:
        name = self.test_combo.currentData() or "mark.wav"
        vol = self.test_slider.value() / 100.0
        ok, err = self.app.audio.play(name, vol)
        self.btn_test.setEnabled(True)
        self._update_dev_status()
        if ok:
            self.test_status.setText(f"已播放 {name}（音量 {int(vol * 100)}%）。请到 OBS 回放，确认音轨中能听到该提示音。")
        else:
            self.test_status.setText(f"播放失败：{err or '音频设备不可用'}")
            QMessageBox.warning(self, "播放失败", err or "音频输出设备不可用")
