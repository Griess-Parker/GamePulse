"""首页 / 数据采集面板。"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QProgressBar,
                               QPushButton, QVBoxLayout, QWidget)

from ...core.engine import PHASE_IDLE, fire_bound_event, fire_event
from ...core.hotkeys import normalize_hotkey
from .. import theme
from ..dialogs import EndSessionDialog, StartSessionDialog, end_session_with_prompt
from ..widgets import Card, LiveSpark, Pill, fmt_duration, make_button


class HomePage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._last_event_sig = None
        self._last_profile_sig = None
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(120)
        self._spark_timer = QTimer(self)
        self._spark_timer.timeout.connect(self._refresh_spark)
        self._spark_timer.start(300)
        self.app.subscribe("profiles", self.reload_events)
        self.app.subscribe("events", self.reload_events)
        self.app.subscribe("profile_active", self.reload_events)
        self.app.subscribe("sync_settings", self.reload_events)
        self.app.subscribe("source", self._on_source_changed)
        self.app.subscribe("overlay", self._sync_overlay_button)
        self._load_source_mode()
        self._sync_overlay_button()
        self.reload_profiles()
        self.reload_events()

    # ---------------- UI 构建 ----------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)
        title_row = QHBoxLayout()
        title = QLabel("首页 · 数据采集")
        title.setObjectName("pageTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.btn_overlay = make_button("显示悬浮窗")
        self.btn_overlay.setCheckable(True)
        self.btn_overlay.setToolTip("显示/隐藏置顶心率悬浮窗（可拖动；锁定后点击穿透；在“软件设置”中调整样式）")
        self.btn_overlay.toggled.connect(self._toggle_overlay)
        title_row.addWidget(self.btn_overlay)
        lay.addLayout(title_row)

        # ---- 连接卡片 ----
        conn = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("数据源"))
        self.source_combo = QComboBox()
        self.source_combo.setMinimumWidth(170)
        self.source_combo.addItem("自动（智能）", "auto")
        self.source_combo.addItem("内置蓝牙（BLE 直连）", "ble")
        self.source_combo.addItem("HeartRateMonitor（WS）", "ws")
        self.source_combo.currentIndexChanged.connect(self._source_mode_changed)
        row.addWidget(self.source_combo)
        self.ws_pill = Pill("未连接", "neutral")
        row.addWidget(self.ws_pill)
        self.url_edit = QLineEdit(self.app.cfg.data.ws_url)
        self.url_edit.setFixedWidth(200)
        self.url_edit.setPlaceholderText("ws://127.0.0.1:8001")
        row.addWidget(self.url_edit)
        self.btn_connect = make_button("连接", "primary")
        self.btn_connect.clicked.connect(self._toggle_connect)
        row.addWidget(self.btn_connect)
        self.btn_reconnect = make_button("应用地址并重连")
        self.btn_reconnect.clicked.connect(self._apply_url_and_reconnect)
        row.addWidget(self.btn_reconnect)
        row.addSpacing(6)
        self.watch_pill = Pill("手表未连接", "neutral")
        row.addWidget(self.watch_pill)
        self.last_recv_label = QLabel("最后接收：--")
        self.last_recv_label.setObjectName("muted")
        row.addWidget(self.last_recv_label)
        row.addStretch(1)
        conn.vbox.addLayout(row)
        lay.addWidget(conn)

        # ---- BPM + 会话 ----
        mid = QHBoxLayout()
        mid.setSpacing(14)
        bpm_card = Card()
        bpm_card.setFixedWidth(360)
        self.bpm_label = QLabel("--")
        self.bpm_label.setObjectName("bigBpm")
        self.bpm_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bpm_card.vbox.addWidget(self.bpm_label)
        unit = QLabel("BPM · 实时心率")
        unit.setObjectName("bpmUnit")
        unit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bpm_card.vbox.addWidget(unit)
        self.bpm_sub = QLabel("等待心率数据…")
        self.bpm_sub.setObjectName("muted")
        self.bpm_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bpm_sub.setWordWrap(True)
        bpm_card.vbox.addWidget(self.bpm_sub)
        mid.addWidget(bpm_card)

        sess_card = Card("当前会话")
        top = QHBoxLayout()
        self.game_label = QLabel("未开始记录")
        self.game_label.setStyleSheet("font-size: 17px; font-weight: 600;")
        top.addWidget(self.game_label, 1)
        self.phase_pill = Pill("空闲", "neutral")
        top.addWidget(self.phase_pill)
        sess_card.vbox.addLayout(top)
        self.timer_label = QLabel("00:00")
        self.timer_label.setObjectName("timer")
        sess_card.vbox.addWidget(self.timer_label)
        self.phase_info = QLabel("")
        self.phase_info.setObjectName("muted")
        sess_card.vbox.addWidget(self.phase_info)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        sess_card.vbox.addWidget(self.progress)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_start = make_button("开始记录", "primary")
        self.btn_pause = make_button("暂停", "warning")
        self.btn_resume = make_button("恢复", "success")
        self.btn_end = make_button("结束记录", "danger")
        self.btn_skip = make_button("跳过基线")
        self.btn_finish_rec = make_button("完成恢复", "success")
        for b in (self.btn_start, self.btn_pause, self.btn_resume, self.btn_end,
                  self.btn_skip, self.btn_finish_rec):
            btns.addWidget(b)
        btns.addStretch(1)
        self.btn_start.clicked.connect(self._start_session)
        self.btn_pause.clicked.connect(self._pause)
        self.btn_resume.clicked.connect(self._resume)
        self.btn_end.clicked.connect(self._end_session)
        self.btn_skip.clicked.connect(self._skip_baseline)
        self.btn_finish_rec.clicked.connect(self._finish_recovery)
        sess_card.vbox.addLayout(btns)
        match_row = QHBoxLayout()
        match_row.setSpacing(8)
        self.match_label = QLabel("当前对局：--")
        self.match_label.setObjectName("muted")
        match_row.addWidget(self.match_label, 1)
        self.btn_match_start = make_button("开始对局", tip="标记一场独立对局的开始（仅游戏记录中可用）")
        self.btn_match_start.clicked.connect(self._start_match)
        match_row.addWidget(self.btn_match_start)
        self.btn_match_end = make_button("结束对局", tip="标记当前对局的结束（仅游戏记录中可用）")
        self.btn_match_end.clicked.connect(self._end_match)
        match_row.addWidget(self.btn_match_end)
        sess_card.vbox.addLayout(match_row)
        self.msg_label = QLabel("")
        self.msg_label.setObjectName("muted")
        self.msg_label.setWordWrap(True)
        sess_card.vbox.addWidget(self.msg_label)
        sess_card.vbox.addStretch(1)
        mid.addWidget(sess_card, 1)
        lay.addLayout(mid)

        # ---- 事件 + 实时曲线 + 最近事件 ----
        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        ev_card = Card("当前事件")
        prow = QHBoxLayout()
        prow.addWidget(QLabel("游戏配置："))
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._profile_selected)
        prow.addWidget(self.profile_combo, 1)
        manage = make_button("管理事件")
        manage.clicked.connect(lambda: self.app.goto("events"))
        prow.addWidget(manage)
        ev_card.vbox.addLayout(prow)
        self.events_container = QWidget()
        self.events_container.setStyleSheet("background: transparent;")
        self.events_grid = QGridLayout(self.events_container)
        self.events_grid.setContentsMargins(0, 0, 0, 0)
        self.events_grid.setSpacing(8)
        ev_card.vbox.addWidget(self.events_container)
        self.events_hint = QLabel("游戏中点击按钮或按快捷键标记事件")
        self.events_hint.setObjectName("muted")
        self.events_hint.setWordWrap(True)
        ev_card.vbox.addWidget(self.events_hint)
        ev_card.vbox.addStretch(1)
        bottom.addWidget(ev_card, 5)

        spark_card = Card("实时心率曲线（近 2 分钟）")
        self.spark = LiveSpark()
        spark_card.vbox.addWidget(self.spark)
        self.spark_info = QLabel("仅在游戏记录阶段绘制")
        self.spark_info.setObjectName("muted")
        spark_card.vbox.addWidget(self.spark_info)
        bottom.addWidget(spark_card, 6)

        recent_card = Card("最近事件 / 锚点")
        self.recent_list = QListWidget()
        self.recent_list.setMinimumHeight(150)
        self.recent_list.setWordWrap(False)
        recent_card.vbox.addWidget(self.recent_list)
        bottom.addWidget(recent_card, 4)
        lay.addLayout(bottom, 1)

    # ---------------- 悬浮窗 ----------------
    def _toggle_overlay(self, checked: bool) -> None:
        self.app.set_overlay_enabled(checked)

    def _sync_overlay_button(self) -> None:
        want = bool(self.app.cfg.data.overlay_enabled)
        if self.btn_overlay.isChecked() != want:
            self.btn_overlay.blockSignals(True)
            self.btn_overlay.setChecked(want)
            self.btn_overlay.blockSignals(False)
        self.btn_overlay.setText("隐藏悬浮窗" if want else "显示悬浮窗")
        if want and bool(self.app.cfg.data.overlay_locked):
            self.btn_overlay.setToolTip("悬浮窗已锁定（点击穿透），解锁请在软件设置中取消“锁定”")
        else:
            self.btn_overlay.setToolTip("显示/隐藏置顶心率悬浮窗（可拖动；锁定后点击穿透；在“软件设置”中调整样式）")

    # ---------------- 数据源 ----------------
    def _load_source_mode(self) -> None:
        mode = self.app.source_mode()
        self.source_combo.blockSignals(True)
        idx = self.source_combo.findData(mode)
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)
        self.source_combo.blockSignals(False)
        self._update_ws_controls()

    def _on_source_changed(self, *_args) -> None:
        self._load_source_mode()

    def _update_ws_controls(self) -> None:
        is_ble = self.app.source_mode() == "ble"
        self.url_edit.setVisible(not is_ble)
        self.btn_reconnect.setVisible(not is_ble)

    def _source_mode_changed(self) -> None:
        mode = self.source_combo.currentData()
        if mode and mode != self.app.source_mode():
            self.app.set_source_mode(mode)
            self._update_ws_controls()

    # ---------------- 连接操作 ----------------
    def _toggle_connect(self) -> None:
        if self.app.ws_running():
            self.app.disconnect_ws()
        else:
            mode = self.app.source_mode()
            if mode != "ble":
                url = self.url_edit.text().strip()
                if not url.startswith("ws://") and not url.startswith("wss://"):
                    QMessageBox.warning(self, "地址无效", "WebSocket 地址需以 ws:// 或 wss:// 开头")
                    return
                if url != self.app.cfg.data.ws_url:
                    self.app.cfg.update(ws_url=url)
            self.app.connect_ws()

    def _apply_url_and_reconnect(self) -> None:
        url = self.url_edit.text().strip()
        if not url.startswith("ws://") and not url.startswith("wss://"):
            QMessageBox.warning(self, "地址无效", "WebSocket 地址需以 ws:// 或 wss:// 开头")
            return
        self.app.cfg.update(ws_url=url)
        self.app.connect_ws()

    # ---------------- 配置 / 事件列表 ----------------
    def reload_profiles(self) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for p in self.app.db.list_profiles():
            label = p["game_name"] + ("（默认）" if p.get("is_default") else "")
            self.profile_combo.addItem(label, p["id"])
        aid = self.app.active_profile_id()
        idx = self.profile_combo.findData(aid)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.blockSignals(False)

    def _profile_selected(self) -> None:
        pid = self.profile_combo.currentData()
        if pid is not None and pid != self.app.active_profile_id():
            self.app.set_active_profile(int(pid))

    def reload_events(self, *_args) -> None:
        pid = self.app.active_profile_id()
        self.reload_profiles()
        ets = self.app.db.list_event_types(pid) if pid is not None else []
        # 整体替换容器，避免旧控件残留
        old = self.events_container
        self.events_container = QWidget()
        self.events_container.setStyleSheet("background: transparent;")
        self.events_grid = QGridLayout(self.events_container)
        self.events_grid.setContentsMargins(0, 0, 0, 0)
        self.events_grid.setSpacing(8)
        parent_card = old.parentWidget()
        if parent_card is not None and parent_card.layout() is not None:
            lay = parent_card.layout()
            idx = lay.indexOf(old)
            if idx >= 0:
                lay.insertWidget(idx, self.events_container)
                lay.removeWidget(old)
        old.hide()
        old.deleteLater()
        self._event_buttons: list[tuple[QPushButton, dict]] = []
        row = col = 0

        def style_event_button(b: QPushButton, qc: QColor) -> None:
            # QSS 不支持半透明混色，用实色混合（事件色 × 透明度 + 卡片底色）
            def blend(alpha: float) -> str:
                r_ = int(qc.red() * alpha + 22 * (1 - alpha))
                g_ = int(qc.green() * alpha + 29 * (1 - alpha))
                b_ = int(qc.blue() * alpha + 38 * (1 - alpha))
                return f"#{r_:02x}{g_:02x}{b_:02x}"
            b.setStyleSheet(
                f"QPushButton#eventBtn {{ background: {blend(0.18)}; border: 1px solid {qc.name()}; color: #ffffff; }}"
                f"QPushButton#eventBtn:hover {{ background: {blend(0.34)}; }}"
                f"QPushButton#eventBtn:pressed {{ background: {blend(0.52)}; }}")

        for et in ets:
            if not et.get("enabled"):
                continue
            hk = (et.get("hotkey") or "").upper()
            text = et["name"] + (f"  [{hk}]" if hk else "")
            b = QPushButton(text)
            b.setObjectName("eventBtn")
            qc = QColor(et.get("color") or theme.ACCENT)
            if not qc.isValid():
                qc = QColor(theme.ACCENT)
            style_event_button(b, qc)
            b.clicked.connect(lambda _=False, e=et: self._manual_event(e))
            self.events_grid.addWidget(b, row, col)
            self._event_buttons.append((b, et))
            col += 1
            if col >= 2:
                col = 0
                row += 1
        if not any(et.get("enabled") for et in ets):
            empty = QLabel("该配置暂无启用的事件，请到“事件管理”中添加。")
            empty.setObjectName("muted")
            self.events_grid.addWidget(empty, row, col)
            col += 1
            if col >= 2:
                col = 0
                row += 1

        # 全局同步锚点按钮：与游戏配置无关，始终显示在事件按钮末尾
        c = self.app.cfg.data
        anchor_hk = normalize_hotkey(c.sync_anchor_hotkey or "f11")
        anchor_text = "时间锚点" + (f"  [{anchor_hk.upper()}]" if anchor_hk else "")
        ab = QPushButton(anchor_text)
        ab.setObjectName("eventBtn")
        style_event_button(ab, QColor("#B388FF"))
        ab.setToolTip(
            f"创建同步锚点（快捷键 {anchor_hk.upper() or '未设置'}；可在“录像同步 → 按键设置”中修改）\n"
            f"GP 只创建自己的锚点，Steam 标记请以 Steam 界面为准")
        ab.clicked.connect(lambda: self._manual_anchor())
        self.events_grid.addWidget(ab, row, col)
        self._anchor_button = ab

    def _manual_event(self, et: dict) -> None:
        if (et.get("bind_function") or "") in ("match_start", "match_end"):
            fire_bound_event(self.app.engine, self.app.audio, et, "manual")
            return
        if self.app.engine.snapshot().phase != "gaming":
            self.msg_label.setText("只有游戏记录阶段才能标记事件（赛前基线与恢复期不记录事件）")
            return
        fire_event(self.app.engine, self.app.audio, et, "manual")

    def _start_match(self) -> None:
        self.app.engine.start_match()

    def _end_match(self) -> None:
        self.app.engine.end_match()

    def _manual_anchor(self) -> None:
        self.app.request_anchor(source="manual")

    # ---------------- 会话操作 ----------------
    def _start_session(self) -> None:
        profiles = self.app.db.list_profiles()
        if not profiles:
            QMessageBox.warning(self, "无配置", "请先在“游戏配置”中创建配置")
            return
        dlg = StartSessionDialog(self, profiles, self.app.active_profile_id(),
                                 self.app.cfg.data.baseline_seconds, self.app.cfg.data.recovery_seconds)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        v = dlg.values()
        p = v["profile"]
        if not p:
            return
        try:
            self.app.set_active_profile(int(p["id"]))
        except Exception:  # noqa: BLE001
            pass
        ets = self.app.db.list_event_types(p["id"])
        res = self.app.engine.start_session(p, ets, game_mode=v["game_mode"],
                                            baseline_seconds=v["baseline_seconds"],
                                            recovery_seconds=v["recovery_seconds"],
                                            notes=v["notes"])
        if not res.get("ok"):
            QMessageBox.warning(self, "无法开始", res.get("error", "未知错误"))
            return
        if self.app.playback.is_engaged():
            self.app.playback.stop_replay()
        self.app.refresh_hotkeys()
        self.app.emit_change("sessions")

    def _pause(self) -> None:
        res = self.app.engine.pause()
        if not res.get("ok"):
            QMessageBox.information(self, "提示", res.get("error", ""))

    def _resume(self) -> None:
        res = self.app.engine.resume()
        if not res.get("ok"):
            QMessageBox.information(self, "提示", res.get("error", ""))

    def _skip_baseline(self) -> None:
        res = self.app.engine.skip_baseline()
        if not res.get("ok"):
            QMessageBox.information(self, "提示", res.get("error", ""))

    def _finish_recovery(self) -> None:
        res = self.app.engine.finish_recovery()
        if res.get("ok") and res.get("session_id"):
            self._after_finalized(res)

    def _end_session(self) -> None:
        st = self.app.engine.snapshot()
        text = (f"游戏：{st.game_name} {('· ' + st.game_mode) if st.game_mode else ''}\n"
                f"已记录有效时长：{fmt_duration(st.elapsed_ms)}\n"
                f"最近有效心率：{st.latest_valid_bpm if st.latest_valid_bpm is not None else '--'} BPM\n"
                f"已标记事件：{len(st.events_recent)} 条（最近 30 条内）")
        dlg = EndSessionDialog(self, text, self.app.cfg.data.recovery_seconds)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        enter_rec, sec = dlg.values()
        res = end_session_with_prompt(self.app, self, enter_rec, sec)
        if not res or not res.get("ok"):
            return
        if res.get("phase") == "idle":
            self._after_finalized(res)

    def _after_finalized(self, res: dict) -> None:
        self.app.emit_change("sessions")
        sid = res.get("session_id")
        stats = res.get("stats") or {}
        text = (f"会话已完成并保存。\n平均心率：{stats.get('average_bpm', '--')} BPM"
                f"　最高：{stats.get('max_bpm', '--')}　最低：{stats.get('min_bpm', '--')}")
        if sid:
            r = QMessageBox.question(self, "会话完成", text + "\n\n是否立即进入单场复盘？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if r == QMessageBox.StandardButton.Yes:
                self.app.open_review(sid)
        else:
            QMessageBox.information(self, "会话完成", text)

    # ---------------- 刷新 ----------------
    def refresh(self) -> None:
        self._sync_overlay_button()
        st = self.app.engine.snapshot()
        label = self.app.source_label()
        ws_map = {
            "connected": ("已连接", "success"),
            "connecting": ("连接中…", "warning"),
            "reconnecting": ("重连中…", "warning"),
            "disconnected": ("未连接", "neutral"),
        }
        txt, tone = ws_map.get(st.ws_state, (st.ws_state, "neutral"))
        self.ws_pill.set(f"{label} {txt}", tone)
        self.ws_pill.setToolTip(st.ws_detail)
        # 数据源模式/地址与配置保持同步
        if self.source_combo.currentData() != self.app.source_mode():
            self._load_source_mode()
        if not self.url_edit.hasFocus() and self.url_edit.text() != self.app.cfg.data.ws_url:
            self.url_edit.setText(self.app.cfg.data.ws_url)
        running = self.app.ws_running()
        self.btn_connect.setText("断开" if running else "连接")
        self.btn_connect.setObjectName("danger" if running else "primary")
        self.btn_connect.style().unpolish(self.btn_connect)
        self.btn_connect.style().polish(self.btn_connect)

        if st.ws_state == "connected":
            if st.watch_connected:
                self.watch_pill.set("手表已连接", "success")
            else:
                self.watch_pill.set("等待手表心率", "warning")
        else:
            self.watch_pill.set("手表未连接", "neutral")
        if st.last_recv_epoch:
            self.last_recv_label.setText("最后接收：" + datetime.fromtimestamp(st.last_recv_epoch).strftime("%H:%M:%S"))
        else:
            self.last_recv_label.setText("最后接收：--")

        if st.latest_bpm is not None:
            self.bpm_label.setText(str(st.latest_bpm))
        else:
            self.bpm_label.setText("--")
        sub = f"最近有效心率 {st.latest_valid_bpm if st.latest_valid_bpm is not None else '--'} BPM"
        if st.ws_state == "connected" and not st.watch_connected:
            sub = ("蓝牙已连接，等待心率数据\n" if self.app.current_source() == "ble"
                   else "心率服务已连接，但手表当前无信号\n") + sub
        self.bpm_sub.setText(sub)

        phase = st.phase
        self.phase_pill.set(theme.PHASE_LABEL.get(phase, phase), {
            "idle": "neutral", "baseline": "purple", "gaming": "success",
            "paused": "warning", "recovery": "info"}.get(phase, "neutral"))
        if phase == PHASE_IDLE:
            self.game_label.setText("未开始记录")
            self.timer_label.setText("00:00")
            self.phase_info.setText("选择游戏配置后点击“开始记录”")
            self.progress.setVisible(False)
        else:
            gm = st.game_name + (f" · {st.game_mode}" if st.game_mode else "")
            self.game_label.setText(gm)
            self.timer_label.setText(fmt_duration(st.elapsed_ms))
            if phase == "baseline":
                self.phase_info.setText(f"赛前基线剩余 {fmt_duration(st.baseline_rem_ms)}（基线不计入游戏时长）")
                total = max(1, st.baseline_total_ms)
                self.progress.setVisible(True)
                self.progress.setValue(int(100 * (1 - st.baseline_rem_ms / total)))
            elif phase == "recovery":
                self.phase_info.setText(f"赛后恢复期剩余 {fmt_duration(st.recovery_rem_ms)} · 游戏时长已锁定")
                total = max(1, st.recovery_total_ms)
                self.progress.setVisible(True)
                self.progress.setValue(int(100 * (1 - st.recovery_rem_ms / total)))
            elif phase == "paused":
                self.phase_info.setText("已暂停：暂停期间的数据不计入有效游戏记录")
                self.progress.setVisible(False)
            else:
                extra = f" · 有效点 {st.valid_count}"
                if st.gap_count:
                    extra += f" · 数据中断 {st.gap_count} 次"
                self.phase_info.setText("游戏记录中" + extra + f" · 有效心率 {st.latest_valid_bpm or '--'} BPM")
                self.progress.setVisible(False)

        self.btn_start.setEnabled(phase == "idle")
        self.btn_pause.setEnabled(phase == "gaming")
        self.btn_resume.setEnabled(phase == "paused")
        self.btn_end.setEnabled(phase in ("gaming", "paused"))
        self.btn_skip.setEnabled(phase == "baseline")
        self.btn_finish_rec.setEnabled(phase == "recovery")
        active_match = st.active_match
        if active_match:
            suffix = "（已暂停）" if phase == "paused" else ""
            self.match_label.setText(
                f"对局 #{active_match.get('match_no')} 进行中{suffix} · "
                f"{fmt_duration(st.active_match_elapsed_ms)}")
            self.match_label.setStyleSheet(f"color: {theme.ACCENT}; font-weight: 600;")
        elif phase == "gaming":
            self.match_label.setText("当前对局：未开始")
            self.match_label.setStyleSheet("")
        else:
            self.match_label.setText("当前对局：--")
            self.match_label.setStyleSheet("")
        self.match_label.setObjectName("muted" if not active_match else "")
        self.btn_match_start.setEnabled(phase == "gaming")
        self.btn_match_end.setEnabled(phase == "gaming" and bool(active_match))
        if st.message and st.message != self.msg_label.text():
            self.msg_label.setText(st.message)

        recent_items = list(st.events_recent) + list(getattr(st, "recent_anchors", []))
        recent_items.sort(key=lambda x: x.get("epoch") or 0.0)
        sig = (len(st.events_recent), len(getattr(st, "recent_anchors", [])),
               recent_items[-1]["id"] if recent_items else None)
        if sig != self._last_event_sig:
            self._last_event_sig = sig
            self.recent_list.clear()
            ordered = list(reversed(recent_items[-30:]))
            if not ordered:
                empty = QListWidgetItem("暂无事件，按快捷键或点击上方按钮记录")
                empty.setForeground(QColor(theme.MUTED))
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                self.recent_list.addItem(empty)
            for ev in ordered:
                item = QListWidgetItem(self._recent_item_text(ev))
                is_anchor = bool(ev.get("is_anchor"))
                has_match = bool(ev.get("match_no"))
                if is_anchor:
                    item.setForeground(QColor(theme.PURPLE))
                elif has_match:
                    item.setForeground(QColor("#ffffff"))
                else:
                    item.setForeground(QColor(theme.YELLOW))
                item.setToolTip("同步锚点 · 归属：" + (f"对局 #{ev.get('match_no')}" if has_match else "会话")
                                if is_anchor else
                                "事件 · 归属：" + (f"对局 #{ev.get('match_no')}" if has_match else "会话（不属于具体对局）"))
                self.recent_list.addItem(item)
        self.spark_info.setText(
            "仅在游戏记录阶段绘制" if phase != "gaming"
            else f"近期采样 {len(st.live_points)} 点 · 最新 {st.latest_valid_bpm or '--'} BPM")

    @staticmethod
    def _recent_item_text(ev: dict) -> str:
        ts = datetime.fromtimestamp(ev["epoch"]).strftime("%H:%M:%S")
        hr = ev.get("heart_rate")
        hr_txt = f"{hr} BPM" if hr is not None else "-- BPM"
        src = "按键" if ev.get("source") == "hotkey" else "手动"
        match_no = ev.get("match_no")
        if ev.get("is_anchor"):
            owner = (f"对局 #{match_no} · 锚点 #{ev.get('anchor_no')}"
                     if match_no else f"会话锚点 #{ev.get('anchor_no')}")
            return f"{ts}  [{owner}]  {hr_txt}  [{src}]"
        owner = f"对局 #{match_no}" if match_no else "会话"
        return f"{ts}  [{owner}]  {ev['name']}  {hr_txt}  [{src}]"

    def _refresh_spark(self) -> None:
        st = self.app.engine.snapshot()
        self.spark.set_points(st.live_points if st.phase in ("gaming", "paused") else [])
