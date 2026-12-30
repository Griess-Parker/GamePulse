"""主窗口：侧边导航 + 九个页面 + 状态栏 + 未结束会话关闭提醒 + 异常中断恢复。"""
from __future__ import annotations

import logging
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from .. import paths
from . import theme
from .pages.compare import ComparePage
from .pages.events import EventsPage
from .pages.history import HistoryPage
from .pages.home import HomePage
from .pages.profiles import ProfilesPage
from .pages.review import ReviewPage
from .pages.session import SessionPage
from .pages.settings import APP_VERSION, SettingsPage
from .pages.sounds import SoundsPage
from .pages.sync import SyncPage
from .dialogs import end_session_with_prompt
from .widgets import fmt_duration

log = logging.getLogger(__name__)

NAV_ITEMS = [
    ("home", "首页 · 数据采集"),
    ("session", "当前会话"),
    ("history", "历史记录"),
    ("review", "单场复盘"),
    ("compare", "多场对比"),
    ("sync", "录像同步"),
    ("profiles", "游戏配置"),
    ("events", "事件管理"),
    ("sounds", "音效管理"),
    ("settings", "软件设置"),
]


class MainWindow(QMainWindow):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle("GamePulse · 游戏心率记录与复盘")
        icon_path = paths.RESOURCE_DIR / "assets" / "gamepulse.ico"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1360, 880)
        self.setMinimumSize(1100, 760)
        self._checked_recovery = False
        self._build()
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start(400)

    def _build(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 侧边栏 ----
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(214)
        sv = QVBoxLayout(sidebar)
        sv.setContentsMargins(14, 20, 14, 16)
        sv.setSpacing(4)
        title = QLabel("GamePulse")
        title.setObjectName("appTitle")
        sv.addWidget(title)
        sub = QLabel("游戏心率记录与复盘")
        sub.setObjectName("appSub")
        sv.addWidget(sub)
        sv.addSpacing(16)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: dict[str, QPushButton] = {}
        self._nav_base_labels: dict[str, str] = {}
        for key, label in NAV_ITEMS:
            b = QPushButton(label)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self._nav_group.addButton(b)
            self._nav_buttons[key] = b
            self._nav_base_labels[key] = label
            sv.addWidget(b)
        sv.addStretch(1)
        root.addWidget(sidebar)

        # ---- 页面 ----
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.pages: dict[str, QWidget] = {
            "home": HomePage(self.app),
            "session": SessionPage(self.app),
            "history": HistoryPage(self.app),
            "review": ReviewPage(self.app),
            "compare": ComparePage(self.app),
            "sync": SyncPage(self.app),
            "profiles": ProfilesPage(self.app),
            "events": EventsPage(self.app),
            "sounds": SoundsPage(self.app),
            "settings": SettingsPage(self.app),
        }
        for key, _ in NAV_ITEMS:
            self.stack.addWidget(self.pages[key])
        self.navigate("home")
        try:
            self.app.ensure_overlay()
        except Exception:  # noqa: BLE001
            pass

        # ---- 状态栏 ----
        sb = self.statusBar()
        self.status_left = QLabel("")
        sb.addWidget(self.status_left, 1)
        self.status_right = QLabel(f"v{APP_VERSION} · 本地离线 · 数据仅保存在本机")
        self.status_right.setObjectName("muted")
        sb.addPermanentWidget(self.status_right)

    # ---------------- 导航 ----------------
    def navigate(self, key: str, **kw) -> None:
        if key not in self.pages:
            return
        self._nav_buttons[key].setChecked(True)
        page = self.pages[key]
        self.stack.setCurrentWidget(page)
        if key == "review" and kw.get("session_id"):
            page.select_session(kw["session_id"])
            if kw.get("match_id"):
                page.select_match(kw["match_id"])
        elif key == "events" and kw.get("profile_id") is not None:
            page.select_profile(int(kw["profile_id"]))
        elif key == "compare":
            page.reload()
        elif key == "sync":
            page.refresh_matches(keep=True)
            page._sync_overlay_btn()
        elif key == "home":
            page.reload_events()

    # ---------------- 状态栏 ----------------
    def _refresh_status(self) -> None:
        st = self.app.engine.snapshot()
        pb = self.app.playback.snapshot()
        if pb.engaged:
            bpm = "--" if (pb.missing or pb.bpm is None) else str(pb.bpm)
            left = f"  {pb.phase_label} · 心率 {bpm} BPM · {fmt_duration(pb.elapsed_ms)}"
            if pb.game_name:
                left += f" · {pb.game_name}"
            if pb.missing:
                left += " · 数据缺失"
            if st.phase != "idle":
                left += " · 实时采集仍在后台运行"
            self.status_left.setText(left)
            self._update_recovery_reminder()
            return
        label = self.app.source_label()
        ws_txt = {"connected": f"{label} 已连接", "connecting": f"{label} 连接中", "reconnecting": f"{label} 重连中",
                  "disconnected": f"{label} 未连接"}.get(st.ws_state, st.ws_state)
        bpm = st.latest_valid_bpm if st.latest_valid_bpm is not None else "--"
        watch = "手表✓" if st.watch_connected else "手表✗"
        phase = theme.PHASE_LABEL.get(st.phase, st.phase)
        left = f"  {ws_txt} · {watch} · 心率 {bpm} BPM · {phase}"
        if st.phase != "idle":
            left += f" · {st.game_name} · {fmt_duration(st.elapsed_ms)}"
        else:
            prof = self.app.db.get_profile(self.app.active_profile_id())
            left += f" · 配置 {prof['game_name'] if prof else '--'}"
        self.status_left.setText(left)
        self._update_nav_dirty_dots()
        self._update_recovery_reminder()

    def _update_nav_dirty_dots(self) -> None:
        """未保存页面在侧边栏对应导航项后显示圆点。"""
        for key, btn in self._nav_buttons.items():
            page = self.pages.get(key)
            dirty = False
            fn = getattr(page, "has_unsaved_changes", None)
            if callable(fn):
                try:
                    dirty = bool(fn())
                except Exception:  # noqa: BLE001
                    dirty = False
            text = self._nav_base_labels.get(key, btn.text()) + (" ●" if dirty else "")
            if btn.text() != text:
                btn.setText(text)

    def _update_recovery_reminder(self) -> None:
        if self._checked_recovery:
            return
        self._checked_recovery = True
        rec = self.app.db.recoverable_sessions()
        if rec:
            QTimer.singleShot(300, lambda: self._handle_recovery(rec))

    def _handle_recovery(self, rec: list[dict]) -> None:
        s = rec[0]
        t = (s.get("start_time_local") or "")[:19]
        msg = QMessageBox(self)
        msg.setWindowTitle("发现未完成的会话")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(f"检测到上次异常退出时未结束的会话：\n\n游戏：{s.get('game_name') or '--'}"
                    f"（{s.get('game_mode') or '无模式'}）\n开始时间：{t}\n"
                    f"已记录有效时长：{fmt_duration(s.get('duration_ms') or 0)}\n\n"
                    f"已保存的原始心率与事件不会丢失。请选择处理方式：")
        b_resume = msg.addButton("恢复并继续记录", QMessageBox.ButtonRole.AcceptRole)
        b_final = msg.addButton("结束并保存为异常中断", QMessageBox.ButtonRole.DestructiveRole)
        b_skip = msg.addButton("稍后处理", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is b_resume:
            res = self.app.engine.recover_session(s["id"], "resume")
            if res.get("ok"):
                self.app.emit_change("sessions")
                self.navigate("home")
            else:
                QMessageBox.warning(self, "恢复失败", res.get("error", ""))
        elif clicked is b_final:
            res = self.app.engine.recover_session(s["id"], "finalize")
            if res.get("ok"):
                self.app.emit_change("sessions")
                QMessageBox.information(self, "已保存", "未完成会话已保存为“异常中断”，可在历史记录中查看复盘。")
            else:
                QMessageBox.warning(self, "保存失败", res.get("error", ""))
        if len(rec) > 1 and clicked in (b_resume, b_final):
            QTimer.singleShot(200, lambda: self._handle_recovery(rec[1:]))

    # ---------------- 关闭提醒 ----------------
    def closeEvent(self, event: QCloseEvent) -> None:
        st = self.app.engine.snapshot()
        if st.phase != "idle":
            msg = QMessageBox(self)
            msg.setWindowTitle("存在未结束的会话")
            msg.setIcon(QMessageBox.Icon.Warning)
            msg.setText(f"当前会话仍在进行中（{theme.PHASE_LABEL.get(st.phase, st.phase)}）：\n"
                        f"{st.game_name} · 已记录 {fmt_duration(st.elapsed_ms)}\n\n直接退出将保留会话为未完成状态，"
                        f"下次启动可恢复；也可以先结束并保存。")
            b_end = msg.addButton("结束并保存后退出", QMessageBox.ButtonRole.AcceptRole)
            b_keep = msg.addButton("保留会话直接退出", QMessageBox.ButtonRole.DestructiveRole)
            b_cancel = msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked is b_cancel:
                event.ignore()
                return
            if clicked is b_end:
                if st.phase == "recovery":
                    res = self.app.engine.finish_recovery()
                else:
                    res = end_session_with_prompt(self.app, self, enter_recovery=False, recovery_seconds=0)
                    if res is None:
                        event.ignore()
                        return
                if not res.get("ok"):
                    QMessageBox.warning(self, "无法结束", res.get("error", "") + "\n请重试或选择“保留会话直接退出”。")
                    event.ignore()
                    return
            # 保留会话直接退出：引擎 stop 时会把已缓冲数据落库提交
            self._status_timer.stop()
            self.app.shutdown()
            event.accept()
            return
        self._status_timer.stop()
        self.app.shutdown()
        event.accept()
