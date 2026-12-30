"""单场游戏复盘：心率统计、完整曲线、事件时间轴、事后事件编辑、导出。"""
from __future__ import annotations

import uuid
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMessageBox, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ... import paths
from ...core import exporter, stats as stats_mod, video_sync
from ...core.config import effective_gap_threshold_ms
from ...core.database import iso_utc
from ..dialogs import MatchManagerDialog
from .. import theme
from ..widgets import Card, HeartRateChart, StatCard, fmt_duration, fmt_elapsed_s, fmt_num, make_button

VIEW_OPTIONS = [
    ("全部阶段", "all"),
    ("仅游戏阶段", "gaming"),
    ("赛前+赛后", "baseline_recovery"),
]


def _parse_time_text(text: str) -> float | None:
    text = text.strip().replace("：", ":")
    if not text:
        return None
    parts = text.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 1:
        return nums[0]
    return None


class _AddEventDialog(QDialog):
    def __init__(self, parent, event_types: list[dict], elapsed_ms: int):
        super().__init__(parent)
        self.setWindowTitle("在曲线上添加事件")
        self.setMinimumWidth(400)
        self._ets = event_types
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("时间", QLabel(fmt_duration(elapsed_ms) + f"（{elapsed_ms / 1000:.1f} 秒）"))
        self.type_combo = QComboBox()
        for et in event_types:
            self.type_combo.addItem(f"{et['name']}" + (f" [{et.get('hotkey','')}]" if et.get("hotkey") else ""),
                                    et.get("id"))
        self.type_combo.addItem("自定义名称…", None)
        self.type_combo.currentIndexChanged.connect(self._on_type)
        form.addRow("事件类型", self.type_combo)
        self.name_edit = QLineEdit()
        self.name_edit.textChanged.connect(self._clear_error)
        form.addRow("事件名称", self.name_edit)
        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("备注（可选）")
        form.addRow("备注", self.notes_edit)
        lay.addLayout(form)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #ff9a9a; font-weight: 600;")
        self.error_label.setVisible(False)
        lay.addWidget(self.error_label)
        btns = QDialogButtonBox()
        ok = btns.addButton("添加", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        btns.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self._accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self._on_type()

    def _on_type(self) -> None:
        et = self._current_type()
        if et is not None:
            self.name_edit.setText(et["name"])

    def _clear_error(self, *_args) -> None:
        self.error_label.setVisible(False)

    def _current_type(self):
        eid = self.type_combo.currentData()
        for et in self._ets:
            if et.get("id") == eid:
                return et
        return None

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            self.error_label.setText("事件名称不能为空")
            self.error_label.setVisible(True)
            self.name_edit.setFocus()
            return
        self.accept()

    def values(self) -> dict:
        et = self._current_type()
        name = self.name_edit.text().strip()
        return {
            "event_type_id": et.get("id") if et else None,
            "name": name,
            "color": (et or {}).get("color") or theme.ACCENT,
            "notes": self.notes_edit.text().strip(),
        }


class _EditEventDialog(QDialog):
    def __init__(self, parent, ev: dict):
        super().__init__(parent)
        self.setWindowTitle("编辑事件")
        self.setMinimumWidth(400)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(ev.get("event_name_snapshot") or "")
        form.addRow("事件名称", self.name_edit)
        self.time_edit = QLineEdit(fmt_duration(ev.get("elapsed_ms") or 0))
        self.time_edit.setPlaceholderText("分:秒，例如 03:25 或 1:02:10")
        form.addRow("时间 (分:秒)", self.time_edit)
        self.notes_edit = QLineEdit(ev.get("notes") or "")
        self.notes_edit.setPlaceholderText("备注（可选）")
        form.addRow("备注", self.notes_edit)
        lay.addLayout(form)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #ff9a9a; font-weight: 600;")
        self.error_label.setVisible(False)
        lay.addWidget(self.error_label)
        btns = QDialogButtonBox()
        ok = btns.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setObjectName("primary")
        btns.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self._accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            self.error_label.setText("事件名称不能为空")
            self.error_label.setVisible(True)
            self.name_edit.setFocus()
            return
        if _parse_time_text(self.time_edit.text()) is None:
            self.error_label.setText("时间格式错误：请输入 分:秒，例如 03:25")
            self.error_label.setVisible(True)
            self.time_edit.setFocus()
            return
        self.error_label.setVisible(False)
        self.accept()

    def values(self) -> dict:
        return {
            "name": self.name_edit.text().strip(),
            "elapsed_s": _parse_time_text(self.time_edit.text()),
            "notes": self.notes_edit.text().strip(),
        }


class ReviewPage(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._sid = ""
        self._session: dict | None = None
        self._matches: list[dict] = []
        self._samples: list[dict] = []
        self._events: list[dict] = []
        self._gaps: list[dict] = []
        self._build()
        self.app.subscribe("sessions", self._on_sessions_changed)

    # ---------------- UI ----------------
    def _build(self) -> None:
        from PySide6.QtWidgets import QScrollArea
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(24, 16, 24, 12)
        lay.setSpacing(8)
        top = QHBoxLayout()
        title = QLabel("单场复盘")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(360)
        self.session_combo.currentIndexChanged.connect(self._combo_changed)
        top.addWidget(self.session_combo, 1)
        b_ref = make_button("刷新")
        b_ref.clicked.connect(lambda: self.refresh_sessions(keep=True))
        top.addWidget(b_ref)
        b_manage = make_button("管理对局")
        b_manage.clicked.connect(self._manage_matches)
        top.addWidget(b_manage)
        lay.addLayout(top)

        # 信息条：第一行 游戏名 + 时间信息 + 完整性；第二行 备注 + 操作按钮
        info_card = Card()
        irow = QHBoxLayout()
        irow.setSpacing(14)
        self.info_game = QLabel("--")
        self.info_game.setStyleSheet("font-size: 17px; font-weight: 700;")
        irow.addWidget(self.info_game)
        self.info_meta = QLabel("")
        self.info_meta.setObjectName("muted")
        irow.addWidget(self.info_meta, 1)
        self.integrity_label = QLabel("")
        self.integrity_label.setObjectName("pill")
        irow.addWidget(self.integrity_label)
        info_card.vbox.addLayout(irow)
        irow2 = QHBoxLayout()
        irow2.setSpacing(8)
        self.notes_label = QLabel("")
        self.notes_label.setObjectName("muted")
        self.notes_label.setWordWrap(True)
        irow2.addWidget(self.notes_label, 1)
        b_notes = make_button("编辑备注")
        b_notes.clicked.connect(self._edit_notes)
        irow2.addWidget(b_notes)
        b_png = make_button("导出 PNG")
        b_png.clicked.connect(self._export_png)
        irow2.addWidget(b_png)
        b_csv = make_button("导出 CSV")
        b_csv.clicked.connect(lambda: self._export_file("csv"))
        irow2.addWidget(b_csv)
        b_json = make_button("导出 JSON")
        b_json.clicked.connect(lambda: self._export_file("json"))
        irow2.addWidget(b_json)
        info_card.vbox.addLayout(irow2)
        lay.addWidget(info_card)
        # 把后续内容装进 content
        self._content_layout = lay
        lay = self._content_layout

        # 统计卡片
        grid = QGridLayout()
        grid.setSpacing(8)
        self.stat_cards: dict[str, StatCard] = {}
        cards = [
            ("avg", "平均心率"), ("max", "最高心率"), ("min", "最低心率"),
            ("points", "有效采样点"), ("missing", "数据缺失比例"), ("events", "事件数量"),
            ("base_avg", "基线平均心率"), ("end_bpm", "结束时心率"),
            ("rec_avg", "恢复期平均"), ("rec_end", "恢复期末心率"),
        ]
        for i, (key, label) in enumerate(cards):
            c = StatCard(label, "--")
            self.stat_cards[key] = c
            grid.addWidget(c, i // 5, i % 5)
        lay.addLayout(grid)

        # 图表
        chart_card = Card()
        crow = QHBoxLayout()
        crow.addWidget(QLabel("曲线视角"))
        self.view_combo = QComboBox()
        self.view_combo.setMinimumWidth(250)
        for label, key in VIEW_OPTIONS:
            self.view_combo.addItem(label, key)
        self.view_combo.currentIndexChanged.connect(self._on_view_changed)
        crow.addWidget(self.view_combo)
        self.context_cb = QCheckBox("含对局前后上下文（前30s/后60s）")
        self.context_cb.toggled.connect(self._update_chart)
        self.context_cb.setVisible(False)
        crow.addWidget(self.context_cb)
        self.show_events_cb = QCheckBox("显示事件标记")
        self.show_events_cb.setChecked(True)
        self.show_events_cb.toggled.connect(self._update_chart)
        crow.addWidget(self.show_events_cb)
        self.edit_cb = QCheckBox("拖动事件标记调整时间")
        self.edit_cb.toggled.connect(self._toggle_edit)
        crow.addWidget(self.edit_cb)
        crow.addStretch(1)
        chart_card.vbox.addLayout(crow)
        self.chart = HeartRateChart()
        self.chart.setFixedHeight(240)
        self.chart_hint = QLabel("滚轮缩放 · 左键拖动平移 · 悬停查看数值")
        self.chart_hint.setObjectName("muted")
        chart_card.vbox.addWidget(self.chart_hint)
        self.chart.eventClicked.connect(self._on_event_clicked)
        self.chart.eventMoved.connect(self._on_event_moved)
        self.chart.chartClicked.connect(self._on_chart_clicked)
        chart_card.vbox.addWidget(self.chart)
        lay.addWidget(chart_card)

        # 事件表
        ev_card = Card("事件时间轴")
        self.event_table = QTableWidget(0, 6)
        self.event_table.setHorizontalHeaderLabels(["时间", "事件", "心率", "音效", "来源", "备注"])
        self.event_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.event_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.event_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.event_table.setFixedHeight(104)
        self.event_table.itemSelectionChanged.connect(self._on_table_select)
        self.event_table.doubleClicked.connect(lambda _: self._edit_event())
        ev_card.vbox.addWidget(self.event_table)
        erow = QHBoxLayout()
        self.btn_add = make_button("在曲线上点击添加事件")
        self.btn_add.setCheckable(True)
        self.btn_add.toggled.connect(self._toggle_add)
        erow.addWidget(self.btn_add)
        self.btn_edit = make_button("编辑选中")
        self.btn_edit.clicked.connect(self._edit_event)
        erow.addWidget(self.btn_edit)
        self.btn_del = make_button("删除选中", "danger")
        self.btn_del.clicked.connect(self._delete_event)
        erow.addWidget(self.btn_del)
        self.event_info = QLabel("点击曲线上的事件标记或列表行查看详情")
        self.event_info.setObjectName("muted")
        erow.addWidget(self.event_info, 1)
        ev_card.vbox.addLayout(erow)
        lay.addWidget(ev_card)

        # 录像同步预留
        vc = Card("录像同步（预留接口）")
        vrow = QHBoxLayout()
        vrow.addWidget(QLabel("录像文件"))
        self.video_path_edit = QLineEdit()
        self.video_path_edit.setPlaceholderText("OBS 录制的视频路径（预留，可留空）")
        vrow.addWidget(self.video_path_edit, 2)
        b_browse = make_button("浏览…")
        b_browse.clicked.connect(self._browse_video)
        vrow.addWidget(b_browse)
        vrow.addWidget(QLabel("录像开始 UTC"))
        self.video_start_edit = QLineEdit()
        self.video_start_edit.setPlaceholderText("2026-12-27T10:00:00Z")
        vrow.addWidget(self.video_start_edit, 1)
        vrow.addWidget(QLabel("偏移 ms"))
        self.video_offset_spin = QSpinBox()
        self.video_offset_spin.setRange(-600000, 600000)
        vrow.addWidget(self.video_offset_spin)
        b_vsave = make_button("保存同步信息")
        b_vsave.clicked.connect(self._save_video)
        vrow.addWidget(b_vsave)
        vc.vbox.addLayout(vrow)
        lay.addWidget(vc)
        scroll.setWidget(content)
        outer.addWidget(scroll)

    # ---------------- 会话加载 ----------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_sessions(keep=True)

    def _on_sessions_changed(self, *_args) -> None:
        self.refresh_sessions(keep=True)

    def refresh_sessions(self, keep: bool = False) -> None:
        sessions = self.app.db.list_sessions()
        cur_sid = self._sid if keep else ""
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for s in sessions:
            try:
                dt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                dt = (s.get("start_time_local") or "")[:16]
            label = f"{dt}  {s.get('game_name') or '--'}" + \
                    (f" · {s['game_mode']}" if s.get("game_mode") else "") + \
                    f"  [{theme.SESSION_STATUS_LABEL.get(s.get('status'), s.get('status'))}]"
            self.session_combo.addItem(label, s["id"])
        idx = self.session_combo.findData(cur_sid)
        if idx < 0 and sessions:
            idx = 0
        if idx >= 0:
            self.session_combo.setCurrentIndex(idx)
            self.session_combo.blockSignals(False)
            self.load_session(self.session_combo.itemData(idx))
        else:
            self.session_combo.blockSignals(False)
            self._sid = ""
            self._session = None
            self.chart.set_data([], [], "all", False, None)
        self._update_buttons()

    def select_session(self, sid: str) -> None:
        self.refresh_sessions(keep=False)
        idx = self.session_combo.findData(sid)
        if idx >= 0:
            self.session_combo.setCurrentIndex(idx)
            self.load_session(sid)

    def select_match(self, mid: str) -> None:
        """在当前已加载会话中切换到指定对局的曲线视角。"""
        idx = self.view_combo.findData(f"match:{mid}")
        if idx >= 0:
            self.view_combo.setCurrentIndex(idx)
            if self.view_combo.currentIndex() == idx:
                self._refresh_view()

    def _combo_changed(self) -> None:
        sid = self.session_combo.currentData()
        if sid:
            self.load_session(sid)

    SESSION_CARD_LABELS = {
        "avg": "平均心率", "max": "最高心率", "min": "最低心率", "points": "有效采样点",
        "missing": "数据缺失比例", "events": "事件数量", "base_avg": "基线平均心率",
        "end_bpm": "结束时心率", "rec_avg": "恢复期平均", "rec_end": "恢复期末心率",
    }
    MATCH_CARD_LABELS = {
        "avg": "对局平均心率", "max": "对局最高心率", "min": "对局最低心率", "points": "有效采样点",
        "missing": "数据缺失比例", "events": "对局事件数", "base_avg": "对局时长",
        "end_bpm": "开局30秒平均", "rec_avg": "收尾30秒平均", "rec_end": "赛后60秒平均",
    }

    def _selected_match(self) -> dict | None:
        if not self._session:
            return None
        data = self.view_combo.currentData()
        if not isinstance(data, str) or not data.startswith("match:"):
            return None
        mid = data.split(":", 1)[1]
        return next((m for m in self._matches if m["id"] == mid), None)

    def _view_events(self) -> list[dict]:
        m = self._selected_match()
        if not m:
            return list(self._events)
        evs = [e for e in self._events if e.get("match_id") == m["id"]]
        evs.sort(key=lambda e: (e.get("timestamp_epoch") or 0, e.get("elapsed_ms") or 0))
        return evs

    def _event_display_ms(self, ev: dict) -> int:
        m = self._selected_match()
        if m:
            t = stats_mod.event_match_seconds(ev, m)
            return int(round((t or 0.0) * 1000))
        return int(ev.get("elapsed_ms") or 0)

    def _match_duration_ms(self, match: dict) -> int:
        start, end = stats_mod.match_bounds(match)
        return max(0, int(round((end - start) * 1000)))

    def _session_elapsed_for_epoch(self, epoch: float, fallback_ms: int) -> int:
        """把系统时间换算为会话游戏阶段 elapsed_ms（优先取最近采样点的 elapsed）。"""
        best = None
        for r in self._samples:
            if r.get("phase") != "gaming" or r.get("elapsed_ms") is None:
                continue
            d = abs(float(r.get("timestamp_epoch") or 0) - epoch)
            if best is None or d < best[0]:
                best = (d, int(r["elapsed_ms"]))
        if best and best[0] <= 5000.0:
            return best[1]
        return int(fallback_ms)

    @staticmethod
    def _fmt_clock(epoch) -> str:
        try:
            return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            return "--"

    def load_session(self, sid: str, keep_view: bool = False) -> None:
        self._sid = sid
        self._session = self.app.db.get_session(sid)
        if not self._session:
            return
        self._samples = self.app.db.get_samples(sid)
        self._events = self.app.db.list_events(sid)
        self._gaps = self.app.db.list_gaps(sid)
        self._matches = self.app.db.list_matches_asc(sid)
        prev_view = self.view_combo.currentData() if keep_view else None
        self.view_combo.blockSignals(True)
        self.view_combo.clear()
        for label, key in VIEW_OPTIONS:
            self.view_combo.addItem(label, key)
        for m in self._matches:
            start_txt = self._fmt_clock(m.get("start_epoch"))
            end_txt = self._fmt_clock(m.get("end_epoch")) if m.get("end_epoch") else "进行中"
            dur_ms = self._match_duration_ms(m)
            label = f"对局 #{m.get('match_no')} · {start_txt}-{end_txt} · {fmt_duration(dur_ms)}"
            self.view_combo.addItem(label, f"match:{m['id']}")
        idx = self.view_combo.findData(prev_view) if prev_view is not None else -1
        if idx < 0:
            idx = 0
        self.view_combo.setCurrentIndex(idx)
        self.view_combo.blockSignals(False)
        self._refresh_view()

    def _on_view_changed(self, *_args) -> None:
        if not self._session:
            return
        self._refresh_view()

    def _refresh_view(self) -> None:
        if not self._session:
            return
        s = self._session
        match = self._selected_match()
        self.context_cb.setVisible(bool(match))
        if not match:
            self.info_game.setText((s.get("game_name") or "--") +
                                   (f" · {s['game_mode']}" if s.get("game_mode") else ""))
            try:
                date_txt = datetime.fromisoformat(s.get("start_time_local") or "").strftime("%Y-%m-%d %H:%M:%S")
            except Exception:  # noqa: BLE001
                date_txt = s.get("start_time_local") or "--"
            self.info_meta.setText(
                f"{date_txt} · 时长 {fmt_duration(s.get('duration_ms') or 0)} · "
                f"事件 {len(self._events)} 条 · 对局 {len(self._matches)} 场")
            self.info_meta.setToolTip(
                f"会话 ID：{self._sid}　状态：{theme.SESSION_STATUS_LABEL.get(s.get('status'), s.get('status'))}"
                "　可在「曲线视角」选择单个对局查看")
            integ = s.get("integrity_status") or "complete"
            bg, fg = {"complete": ("#232f3e", "#c9d4e3"), "partial": ("#6b4a12", "#ffd27a"),
                      "interrupted": ("#6e2323", "#ff9a9a")}.get(integ, ("#232f3e", "#c9d4e3"))
            self.integrity_label.setText("完整性：" + theme.INTEGRITY_LABEL.get(integ, integ))
            self.integrity_label.setStyleSheet(
                f"background:{bg}; color:{fg}; border-radius:10px; padding:3px 12px;")
            self.notes_label.setText("备注：" + (s.get("notes") or "（无）"))
            for k, label in self.SESSION_CARD_LABELS.items():
                self.stat_cards[k].title_label.setText(label)
            avg, mx, mn = s.get("average_bpm"), s.get("max_bpm"), s.get("min_bpm")
            self.stat_cards["avg"].set_value(fmt_num(avg))
            self.stat_cards["max"].set_value(fmt_num(mx, 0))
            self.stat_cards["min"].set_value(fmt_num(mn, 0))
            self.stat_cards["points"].set_value(str(s.get("valid_points") or 0))
            missing_ratio = float(s.get("missing_ratio") or 0)
            self.stat_cards["missing"].set_value(f"{missing_ratio * 100:.1f}%",
                                                  theme.ORANGE if missing_ratio > 0.10 else None)
            self.stat_cards["events"].set_value(str(len(self._events)))
            self.stat_cards["base_avg"].set_value(fmt_num(s.get("baseline_avg")))
            self.stat_cards["end_bpm"].set_value(fmt_num(s.get("end_bpm"), 0))
            self.stat_cards["rec_avg"].set_value(fmt_num(s.get("recovery_avg")))
            self.stat_cards["rec_end"].set_value(fmt_num(s.get("recovery_end_bpm"), 0))
            self.video_path_edit.setText(s.get("video_path") or "")
            self.video_start_edit.setText(s.get("video_start_utc") or "")
            self.video_offset_spin.setValue(int(s.get("video_offset_ms") or 0))
        else:
            dur_ms = self._match_duration_ms(match)
            evs = self._view_events()
            self.info_game.setText(
                f"{(s.get('game_name') or '--')} · 对局 #{match.get('match_no')}")
            self.info_meta.setText(
                f"所属会话 {(s.get('start_time_local') or '')[:16].replace('T', ' ')} · "
                f"{self._fmt_clock(match.get('start_epoch'))} – "
                f"{self._fmt_clock(match.get('end_epoch')) if match.get('end_epoch') else '进行中'} · "
                f"时长 {fmt_duration(dur_ms)} · 事件 {len(evs)} 条")
            self.info_meta.setToolTip(f"会话 ID：{self._sid}　对局 ID：{match['id']}")
            active = match.get("status") == "active"
            self.integrity_label.setText("对局：" + ("进行中" if active else "已完成"))
            self.integrity_label.setStyleSheet(
                "background:#164a70; color:#8fd6ff; border-radius:10px; padding:3px 12px;" if active
                else "background:#232f3e; color:#c9d4e3; border-radius:10px; padding:3px 12px;")
            self.notes_label.setText("对局备注：" + (match.get("note") or "（无）"))
            mstats = stats_mod.compute_match_metrics(
                self.app.db, match, expected_interval_ms=self.app.cfg.data.expected_interval_ms)
            for k, label in self.MATCH_CARD_LABELS.items():
                self.stat_cards[k].title_label.setText(label)
            self.stat_cards["avg"].set_value(fmt_num(mstats.get("average_bpm")))
            self.stat_cards["max"].set_value(fmt_num(mstats.get("max_bpm"), 0))
            self.stat_cards["min"].set_value(fmt_num(mstats.get("min_bpm"), 0))
            self.stat_cards["points"].set_value(str(mstats.get("valid_points") or 0))
            mr = float(mstats.get("missing_ratio") or 0)
            self.stat_cards["missing"].set_value(f"{mr * 100:.1f}%",
                                                  theme.ORANGE if mr > 0.10 else None)
            self.stat_cards["events"].set_value(str(len(evs)))
            self.stat_cards["base_avg"].set_value(fmt_duration(mstats.get("duration_ms") or 0))
            self.stat_cards["end_bpm"].set_value(fmt_num(mstats.get("start_30s_avg"), 1))
            self.stat_cards["rec_avg"].set_value(fmt_num(mstats.get("end_30s_avg"), 1))
            self.stat_cards["rec_end"].set_value(fmt_num(mstats.get("post_60s_avg"), 1))
            self.video_path_edit.setText(s.get("video_path") or "")
            self.video_start_edit.setText(s.get("video_start_utc") or "")
            self.video_offset_spin.setValue(int(s.get("video_offset_ms") or 0))
        self._update_chart()
        self._fill_event_table()
        self._update_buttons()

    def _update_chart(self, *_args) -> None:
        if not self._session:
            return
        match = self._selected_match()
        mode = self.view_combo.currentData()
        if match:
            before = 30000 if self.context_cb.isChecked() else 0
            after = 60000 if self.context_cb.isChecked() else 0
            rows = stats_mod.samples_for_match(self.app.db, match, before, after, valid_only=False)
            samples = []
            for r in rows:
                rr = dict(r)
                rr["elapsed_ms"] = int(round(r["_match_t"] * 1000))
                rr["phase"] = "gaming"
                samples.append(rr)
            events = []
            for ev in self._view_events():
                t = stats_mod.event_match_seconds(ev, match)
                if t is None:
                    continue
                ee = dict(ev)
                ee["elapsed_ms"] = int(round(t * 1000))
                events.append(ee)
            self.chart.set_data(samples, events, mode="gaming",
                                show_events=self.show_events_cb.isChecked(), session=None,
                                gap_threshold_ms=effective_gap_threshold_ms(self.app.cfg.data))
            self.chart.set_editable(self.edit_cb.isChecked())
            return
        base_ms = max([x["elapsed_ms"] for x in self._samples if x["phase"] == "baseline"
                       and x.get("elapsed_ms") is not None] or [0])
        rec_ms = max([x["elapsed_ms"] for x in self._samples if x["phase"] == "recovery"
                      and x.get("elapsed_ms") is not None] or [0])
        self.chart.set_data(self._samples, self._events, mode=mode,
                            show_events=self.show_events_cb.isChecked(), session=self._session,
                            gap_threshold_ms=effective_gap_threshold_ms(self.app.cfg.data),
                            baseline_duration_ms=max(base_ms, int(self._session.get("baseline_duration_ms") or 0)),
                            recovery_duration_ms=max(rec_ms, int(self._session.get("recovery_duration_ms") or 0)))
        editable = self.edit_cb.isChecked() and mode in ("all", "gaming")
        self.chart.set_editable(editable)

    def _fill_event_table(self) -> None:
        evs = self._view_events()
        self.event_table.blockSignals(True)
        self.event_table.setRowCount(len(evs))
        for r, ev in enumerate(evs):
            vals = [fmt_duration(self._event_display_ms(ev)), ev["event_name_snapshot"],
                    str(ev.get("heart_rate") if ev.get("heart_rate") is not None else "--"),
                    "已播放" if ev.get("sound_played") else "未播放",
                    "快捷键" if ev.get("source") == "hotkey" else "手动",
                    ev.get("notes") or ""]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c in (0, 2, 3, 4):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it.setData(Qt.ItemDataRole.UserRole, ev["id"])
                self.event_table.setItem(r, c, it)
        self.event_table.blockSignals(False)
        self._update_buttons()

    def _can_edit_view(self) -> bool:
        if self._selected_match() is not None:
            return True
        return self.view_combo.currentData() in ("all", "gaming")

    def _update_buttons(self) -> None:
        has = bool(self._session)
        for b in (self.btn_add, self.btn_edit, self.btn_del):
            b.setEnabled(has)
        sid = self.app.engine.snapshot().session_id
        if has and sid == self._sid:
            self.event_info.setText("当前会话仍在记录中，建议结束后再修改事件")

    # ---------------- 事件交互 ----------------
    def _selected_event(self) -> dict | None:
        rows = self.event_table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.event_table.item(rows[0].row(), 0)
        eid = it.data(Qt.ItemDataRole.UserRole) if it else None
        for ev in self._view_events():
            if ev["id"] == eid:
                return ev
        return None

    def _row_of_event(self, eid: str) -> int:
        for r, ev in enumerate(self._view_events()):
            if ev["id"] == eid:
                return r
        return -1

    def _on_event_clicked(self, eid: str) -> None:
        r = self._row_of_event(eid)
        if r >= 0:
            self.event_table.selectRow(r)
        self.chart.select_event(eid)
        self._show_event_info(eid)

    def _show_event_info(self, eid: str) -> None:
        ev = next((e for e in self._view_events() if e["id"] == eid), None)
        if not ev:
            return
        ts = ""
        try:
            ts = datetime.fromtimestamp(ev["timestamp_epoch"]).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            pass
        sound = "已播放" if ev.get("sound_played") else "未播放/无音效"
        if ev.get("sound_play_timestamp"):
            sound += f"（{ev['sound_play_timestamp'][11:23]}）"
        tlabel = "对局时间" if self._selected_match() else "游戏时间"
        self.event_info.setText(
            f"选中：{ev['event_name_snapshot']} · {tlabel} {fmt_duration(self._event_display_ms(ev))} · "
            f"系统时间 {ts} · 当时心率 {ev.get('heart_rate') or '--'} BPM · 音效{sound}"
            + (f" · 备注：{ev['notes']}" if ev.get("notes") else ""))

    def _on_table_select(self) -> None:
        ev = self._selected_event()
        if ev:
            self.chart.select_event(ev["id"])
            self._show_event_info(ev["id"])

    def _toggle_edit(self, on: bool) -> None:
        if on and not self._can_edit_view():
            self.edit_cb.setChecked(False)
            QMessageBox.information(self, "提示", "请切换到“全部阶段 / 仅游戏阶段 / 某个对局”视图后再拖动事件。")
            return
        self.chart.set_editable(on)
        if on:
            self.btn_add.setChecked(False)
        self.chart_hint.setText("拖动模式：按住事件标记（竖线）左右拖动，松开后自动保存" if on
                                else "滚轮缩放 · 左键拖动平移 · 悬停查看数值")

    def _toggle_add(self, on: bool) -> None:
        if on:
            if not self._can_edit_view():
                self.btn_add.setChecked(False)
                QMessageBox.information(self, "提示", "请切换到“全部阶段 / 仅游戏阶段 / 某个对局”视图后再在曲线上添加事件。")
                return
            self.edit_cb.setChecked(False)
            self.chart.set_add_mode(True)
            self.chart_hint.setText("添加模式：在心率曲线上点击要标记的位置（仅游戏时间段）")
        else:
            self.chart.set_add_mode(False)
            self.chart_hint.setText("滚轮缩放 · 左键拖动平移 · 悬停查看数值")

    def _gaming_start_epoch(self) -> float:
        for ph in self.app.db.list_phases(self._sid):
            if ph["phase"] == "gaming":
                return float(ph["start_epoch"])
        return float((self._session or {}).get("start_epoch") or 0)

    def _epoch_for_elapsed(self, elapsed_ms: int, chart_x: float | None = None) -> float:
        if chart_x is not None:
            nearest = self.chart.nearest_sample(chart_x)
            if nearest and nearest[2]:
                return float(nearest[2])
        # 找最接近的游戏阶段采样
        best = None
        for r in self._samples:
            if r["phase"] == "gaming" and r.get("elapsed_ms") is not None:
                d = abs(r["elapsed_ms"] - elapsed_ms)
                if best is None or d < best[0]:
                    best = (d, r["timestamp_epoch"])
        if best and best[0] <= 5000:
            return float(best[1])
        return self._gaming_start_epoch() + elapsed_ms / 1000.0

    def _event_types_for_dialog(self) -> list[dict]:
        snap = (self._session or {}).get("profile_snapshot_obj") or {}
        ets = snap.get("event_types") or []
        if ets:
            return [dict(x) for x in ets]
        return self.app.db.list_event_types(self.app.active_profile_id())

    def _on_chart_clicked(self, x_s: float) -> None:
        if not self.btn_add.isChecked() or not self._session:
            return
        match = self._selected_match()
        if match:
            dur_ms = self._match_duration_ms(match)
            elapsed_ms = int(round(x_s * 1000))
            if elapsed_ms < 0 or elapsed_ms > dur_ms:
                self.event_info.setText("事件只能添加在对局时间范围内")
                return
            self.btn_add.setChecked(False)
            dlg = _AddEventDialog(self, self._event_types_for_dialog(), elapsed_ms)
            if dlg.exec() != dlg.DialogCode.Accepted:
                return
            v = dlg.values()
            epoch = float(match.get("start_epoch") or 0) + elapsed_ms / 1000.0
            nearest = self.chart.nearest_sample(x_s)
            hr = nearest[1] if nearest else None
            eid = str(uuid.uuid4())
            elapsed_session = self._session_elapsed_for_epoch(
                epoch, int((match.get("start_elapsed_ms") or 0) + elapsed_ms))
            self.app.db.insert_event({
                "id": eid, "session_id": self._sid, "match_id": match["id"],
                "event_type_id": v["event_type_id"], "event_name_snapshot": v["name"],
                "color_snapshot": v["color"], "timestamp_utc": iso_utc(epoch),
                "timestamp_epoch": epoch, "elapsed_ms": elapsed_session, "phase": "gaming",
                "heart_rate": hr, "sound_played": 0, "sound_play_timestamp": None,
                "sound_play_mono": None, "notes": v["notes"], "source": "manual",
                "created_at": iso_utc(epoch),
            })
            self._refresh_after_event_change("已添加事件到当前对局")
            r = self._row_of_event(eid)
            if r >= 0:
                self.event_table.selectRow(r)
            return
        mode = self.view_combo.currentData()
        dur_ms = int(self._session.get("duration_ms") or 0)
        if mode == "all" and x_s < 0:
            QMessageBox.information(self, "提示", "基线阶段不能添加游戏事件，请点击游戏时间段。")
            return
        elapsed_ms = int(round(x_s * 1000))
        if elapsed_ms < 0 or elapsed_ms > max(dur_ms + 1000, 1000):
            QMessageBox.information(self, "提示", "事件只能添加在游戏时间段内。")
            return
        elapsed_ms = max(0, min(elapsed_ms, dur_ms if dur_ms > 0 else elapsed_ms))
        self.btn_add.setChecked(False)
        dlg = _AddEventDialog(self, self._event_types_for_dialog(), elapsed_ms)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        v = dlg.values()
        epoch = self._epoch_for_elapsed(elapsed_ms, chart_x=x_s if mode != "all" or x_s >= 0 else None)
        nearest = self.chart.nearest_sample(x_s)
        hr = nearest[1] if nearest else None
        eid = str(uuid.uuid4())
        self.app.db.insert_event({
            "id": eid, "session_id": self._sid, "event_type_id": v["event_type_id"],
            "event_name_snapshot": v["name"], "color_snapshot": v["color"],
            "timestamp_utc": iso_utc(epoch), "timestamp_epoch": epoch,
            "elapsed_ms": elapsed_ms, "phase": "gaming", "heart_rate": hr,
            "sound_played": 0, "sound_play_timestamp": None, "sound_play_mono": None,
            "notes": v["notes"], "source": "manual",
            "created_at": iso_utc(epoch),
        })
        self._refresh_after_event_change("已添加事件")
        r = self._row_of_event(eid)
        if r >= 0:
            self.event_table.selectRow(r)

    def _on_event_moved(self, eid: str, x_s: float) -> None:
        if not self._session:
            return
        match = self._selected_match()
        if match:
            dur_ms = self._match_duration_ms(match)
            rel_ms = int(round(max(0.0, min(x_s, dur_ms / 1000.0)) * 1000))
            epoch = float(match.get("start_epoch") or 0) + rel_ms / 1000.0
            nearest = self.chart.nearest_sample(rel_ms / 1000.0)
            elapsed_session = self._session_elapsed_for_epoch(
                epoch, int((match.get("start_elapsed_ms") or 0) + rel_ms))
            fields = {"elapsed_ms": elapsed_session, "timestamp_epoch": epoch,
                      "timestamp_utc": iso_utc(epoch)}
            if nearest:
                fields["heart_rate"] = nearest[1]
            self.app.db.update_event(eid, **fields)
            self._refresh_after_event_change("事件时间已更新")
            return
        dur_ms = int(self._session.get("duration_ms") or 0)
        elapsed_ms = int(round(max(0.0, x_s) * 1000))
        if dur_ms > 0:
            elapsed_ms = min(elapsed_ms, dur_ms)
        epoch = self._epoch_for_elapsed(elapsed_ms, chart_x=x_s)
        nearest = self.chart.nearest_sample(x_s)
        fields = {"elapsed_ms": elapsed_ms, "timestamp_epoch": epoch, "timestamp_utc": iso_utc(epoch)}
        if nearest:
            fields["heart_rate"] = nearest[1]
        self.app.db.update_event(eid, **fields)
        self._refresh_after_event_change("事件时间已更新")

    def _edit_event(self) -> None:
        ev = self._selected_event()
        if not ev:
            QMessageBox.information(self, "提示", "请先在列表中选择一个事件")
            return
        match = self._selected_match()
        ev_for_dlg = dict(ev)
        if match:
            ev_for_dlg["elapsed_ms"] = self._event_display_ms(ev)
        dlg = _EditEventDialog(self, ev_for_dlg)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        v = dlg.values()
        if match:
            dur_ms = self._match_duration_ms(match)
            rel_ms = int(round(max(0.0, v["elapsed_s"]) * 1000))
            if rel_ms > dur_ms:
                r = QMessageBox.question(self, "超出对局时长",
                                         f"输入时间超过当前对局时长 {fmt_duration(dur_ms)}，仍要保存吗？")
                if r != QMessageBox.StandardButton.Yes:
                    return
            epoch = float(match.get("start_epoch") or 0) + rel_ms / 1000.0
            elapsed_session = self._session_elapsed_for_epoch(
                epoch, int((match.get("start_elapsed_ms") or 0) + rel_ms))
            self.app.db.update_event(ev["id"], event_name_snapshot=v["name"], notes=v["notes"],
                                     elapsed_ms=elapsed_session, timestamp_epoch=epoch,
                                     timestamp_utc=iso_utc(epoch))
            self._refresh_after_event_change("事件已修改")
            return
        dur_ms = int((self._session or {}).get("duration_ms") or 0)
        elapsed_ms = int(round(max(0.0, v["elapsed_s"]) * 1000))
        if dur_ms > 0 and elapsed_ms > dur_ms:
            r = QMessageBox.question(self, "超出游戏时长",
                                     f"输入时间超过本场有效游戏时长 {fmt_duration(dur_ms)}，仍要保存吗？")
            if r != QMessageBox.StandardButton.Yes:
                return
        epoch = self._epoch_for_elapsed(elapsed_ms)
        self.app.db.update_event(ev["id"], event_name_snapshot=v["name"], notes=v["notes"],
                                 elapsed_ms=elapsed_ms, timestamp_epoch=epoch, timestamp_utc=iso_utc(epoch))
        self._refresh_after_event_change("事件已修改")

    def _delete_event(self) -> None:
        ev = self._selected_event()
        if not ev:
            QMessageBox.information(self, "提示", "请先在列表中选择一个事件")
            return
        r = QMessageBox.question(self, "确认删除",
                                 f"确定删除事件“{ev['event_name_snapshot']}”吗？原始心率数据不受影响。",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r != QMessageBox.StandardButton.Yes:
            return
        self.app.db.delete_event(ev["id"])
        self._refresh_after_event_change("事件已删除")

    def _refresh_after_event_change(self, msg: str) -> None:
        sid = self._sid
        self._events = self.app.db.list_events(sid)
        self.load_session(sid, keep_view=True)
        self.event_info.setText(msg)
        self.app.emit_change("sessions")

    # ---------------- 其他操作 ----------------
    def _edit_notes(self) -> None:
        if not self._session:
            return
        from PySide6.QtWidgets import QInputDialog
        match = self._selected_match()
        if match:
            text, ok = QInputDialog.getMultiLineText(
                self, f"编辑对局 #{match.get('match_no')} 备注", "备注：", match.get("note") or "")
            if ok:
                self.app.db.update_match(match["id"], note=text.strip())
                self.load_session(self._sid, keep_view=True)
                self.app.emit_change("sessions")
            return
        text, ok = QInputDialog.getMultiLineText(self, "编辑会话备注", "备注：", self._session.get("notes") or "")
        if ok:
            self.app.db.update_session(self._sid, notes=text.strip())
            self.load_session(self._sid, keep_view=True)
            self.app.emit_change("sessions")

    def _manage_matches(self) -> None:
        if not self._session:
            return
        dlg = MatchManagerDialog(self, self.app, self._sid)
        dlg.exec()
        if dlg.changed:
            self.load_session(self._sid, keep_view=True)
            self.app.emit_change("sessions")

    def _export_png(self) -> None:
        if not self._sid:
            return
        default = str(paths.EXPORT_DIR / f"gamepulse_review_{self._sid[:8]}.png")
        path, _ = QFileDialog.getSaveFileName(self, "导出复盘图表 PNG", default, "PNG 图片 (*.png)")
        if not path:
            return
        ok = self.chart.export_png(path)
        if ok:
            QMessageBox.information(self, "导出成功", f"图表已导出到：\n{path}")
        else:
            QMessageBox.warning(self, "导出失败", "无法生成 PNG 图片")

    def _export_file(self, kind: str) -> None:
        if not self._sid:
            return
        suffix = ".csv" if kind == "csv" else ".json"
        ffilter = "CSV 文件 (*.csv)" if kind == "csv" else "JSON 文件 (*.json)"
        default = str(paths.EXPORT_DIR / f"gamepulse_{self._sid[:8]}{suffix}")
        path, _ = QFileDialog.getSaveFileName(self, "导出", default, ffilter)
        if not path:
            return
        try:
            if kind == "csv":
                exporter.export_samples_csv(self.app.db, self._sid, path)
            else:
                exporter.export_session_json(self.app.db, self._sid, path)
            QMessageBox.information(self, "导出成功", f"已导出到：\n{path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))

    def _browse_video(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "选择录像文件", "",
                                           "视频文件 (*.mp4 *.mkv *.mov *.flv *.avi);;所有文件 (*)")
        if f:
            self.video_path_edit.setText(f)

    def _save_video(self) -> None:
        if not self._sid:
            return
        video_sync.set_video_sync_link(self.app.db, self._sid,
                                       self.video_path_edit.text().strip(),
                                       self.video_start_edit.text().strip(),
                                       int(self.video_offset_spin.value()))
        QMessageBox.information(self, "已保存", "录像同步信息已保存（第一期仅保存锚点数据）。")
