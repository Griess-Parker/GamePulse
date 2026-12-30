"""当前会话工作台与首页最近事件归属测试（离屏 Qt）。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from gamepulse.core.config import ConfigStore  # noqa: E402
from gamepulse.core.database import Database, iso_local, iso_utc  # noqa: E402
from gamepulse.core.engine import RecordEngine, fire_event  # noqa: E402
from gamepulse.ui.pages.home import HomePage  # noqa: E402
from gamepulse.ui.pages.session import SessionPage  # noqa: E402

_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class FakeAudio:
    def __init__(self):
        self.played = []

    def play(self, sound_path, volume=0.8, uid="", on_start=None):
        self.played.append((sound_path, volume, uid))
        if on_start:
            on_start(uid, time.monotonic(), time.time())
        return True, ""


class FakeApp:
    def __init__(self, db, cfg, engine):
        self.db = db
        self.cfg = cfg
        self.engine = engine
        self.opened_review = []
        self.emitted = []

    def subscribe(self, *_args, **_kwargs):
        pass

    def emit_change(self, topic, **kw):
        self.emitted.append((topic, kw))

    def open_review(self, sid, match_id=None):
        self.opened_review.append((sid, match_id))


class SettingsNoWheelTests(unittest.TestCase):
    def test_settings_numeric_widgets_ignore_wheel(self):
        get_app()
        from gamepulse.ui.pages.settings import (_NoWheelDoubleSpinBox, _NoWheelSlider,
                                                 _NoWheelSpinBox)

        class DummyWheelEvent:
            def __init__(self):
                self.ignored = False

            def ignore(self):
                self.ignored = True

        for w in (_NoWheelSpinBox(), _NoWheelDoubleSpinBox(),
                  _NoWheelSlider(Qt.Orientation.Horizontal)):
            ev = DummyWheelEvent()
            w.wheelEvent(ev)
            self.assertTrue(ev.ignored, type(w).__name__)


class RecentLabelTests(unittest.TestCase):
    def test_home_recent_item_owner_labels(self):
        base = {"epoch": 1800000000.0, "heart_rate": 128, "source": "hotkey"}
        t = HomePage._recent_item_text({**base, "name": "击杀", "match_no": 2})
        self.assertIn("[对局 #2]", t)
        self.assertIn("击杀", t)
        t = HomePage._recent_item_text({**base, "name": "喝水", "match_no": None})
        self.assertIn("[会话]", t)
        t = HomePage._recent_item_text({**base, "is_anchor": True, "anchor_no": 1, "match_no": 2})
        self.assertIn("[对局 #2 · 锚点 #1]", t)
        t = HomePage._recent_item_text({**base, "is_anchor": True, "anchor_no": 3, "match_no": None})
        self.assertIn("[会话锚点 #3]", t)


class SessionWorkbenchTests(unittest.TestCase):
    def setUp(self):
        get_app()
        self.tmp = tempfile.mkdtemp(prefix="gp_session_page_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"),
                           backup_dir=Path(self.tmp) / "backups")
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.audio = FakeAudio()
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()
        self.fake = FakeApp(self.db, self.cfg, self.engine)
        self.page = SessionPage(self.fake)
        self.page._timer.stop()

    def tearDown(self):
        try:
            self.page._timer.stop()
            self.page.close()
            self.page.deleteLater()
            get_app().processEvents()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.engine.stop()
        except Exception:  # noqa: BLE001
            pass
        self.db.close()

    def _normal_event(self, name="高光"):
        et = dict(self.db.list_event_types(self.db.get_default_profile()["id"])[0])
        et["name"] = name
        et["bind_function"] = ""
        et["sound_enabled"] = 0
        return et

    def test_idle_page_is_empty_and_has_no_session_controls(self):
        self.page.refresh()
        self.assertIs(self.page._active, False)
        self.assertEqual(self.page.game_label.text(), "当前没有进行中的会话")
        self.assertEqual(self.page.match_table.rowCount(), 0)
        self.assertEqual(self.page.timeline_table.rowCount(), 0)
        self.assertEqual(self.page.event_table.rowCount(), 0)
        self.assertFalse(self.page.notes_edit.isEnabled())
        self.assertFalse(self.page.btn_manage.isEnabled())
        self.assertFalse(self.page.btn_review.isEnabled())
        # 实时控制按钮不再出现在当前会话页
        for attr in ("btn_pause", "btn_resume", "btn_skip", "btn_end", "btn_finish",
                     "btn_match_start", "btn_match_end"):
            self.assertFalse(hasattr(self.page, attr), attr)

    def test_active_session_workbench_contents(self):
        ets = self.db.list_event_types(self.db.get_default_profile()["id"])
        prof = self.db.get_default_profile()
        res = self.engine.start_session(prof, ets, game_mode="排位", baseline_seconds=0,
                                        recovery_seconds=0, notes="初始备注")
        self.assertTrue(res.get("ok"), res)
        sid = res["session_id"]
        normal = self._normal_event()

        # 对局前事件 → 会话事件
        fire_event(self.engine, self.audio, normal, "manual")
        self.assertTrue(wait_until(lambda: len(self.engine.snapshot().events_recent) == 1))
        ev_sess = self.engine.snapshot().events_recent[-1]
        self.assertIsNone(ev_sess.get("match_id"))
        self.assertIsNone(ev_sess.get("match_no"))

        # 开始对局 → 对局事件与锚点都带对局归属
        self.assertTrue(self.engine.start_match().get("ok"))
        match = self.engine.snapshot().active_match
        self.assertIsNotNone(match)
        fire_event(self.engine, self.audio, normal, "hotkey")
        self.assertTrue(wait_until(lambda: len(self.engine.snapshot().events_recent) == 2))
        ev_match = self.engine.snapshot().events_recent[-1]
        self.assertEqual(ev_match.get("match_id"), match["id"])
        self.assertEqual(ev_match.get("match_no"), 1)

        self.engine.post_anchor_request(time.monotonic_ns(), time.time(), "manual")
        self.assertTrue(wait_until(lambda: len(self.engine.snapshot().recent_anchors) == 1))
        anchor = self.engine.snapshot().recent_anchors[-1]
        self.assertEqual(anchor.get("match_id"), match["id"])
        self.assertEqual(anchor.get("match_no"), 1)

        # 写入两条有效游戏采样，让概览统计有数据
        sess = self.db.get_session(sid)
        start = float(sess["start_epoch"])
        mono = time.monotonic()
        rows = [
            (sid, "gaming", iso_utc(start + 1.0), iso_local(start + 1.0), start + 1.0, 1000,
             80, "{}", "valid", mono - 0.2),
            (sid, "gaming", iso_utc(start + 2.0), iso_local(start + 2.0), start + 2.0, 2000,
             100, "{}", "valid", mono - 0.1),
        ]
        self.db.insert_samples(rows, commit=True)

        self.page.refresh()
        self.assertIs(self.page._active, True)
        self.assertIn("排位", self.page.game_label.text())
        self.assertEqual(self.page.stat_cards["avg"].value_label.text(), "90.0")
        self.assertEqual(self.page.stat_cards["max"].value_label.text(), "100")
        self.assertEqual(self.page.stat_cards["min"].value_label.text(), "80")
        self.assertEqual(self.page.stat_cards["points"].value_label.text(), "2")
        self.assertEqual(self.page.stat_cards["events"].value_label.text(), "2")
        self.assertEqual(self.page.stat_cards["matches"].value_label.text(), "1")

        # 本次对局列表
        self.assertEqual(self.page.match_table.rowCount(), 1)
        self.assertEqual(self.page.match_table.item(0, 0).text(), "#1")
        self.assertEqual(self.page.match_table.item(0, 1).text(), prof["game_name"])
        self.assertEqual(self.page.match_table.item(0, 5).text(), "进行中")
        self.page.match_table.selectRow(0)
        get_app().processEvents()
        self.assertTrue(self.page.match_note_edit.isEnabled())
        self.assertTrue(self.page.btn_review_match.isEnabled())
        self.page.match_note_edit.setText("第一局很稳")
        self.page._save_match_note()
        self.assertEqual(self.db.get_match(match["id"])["note"], "第一局很稳")

        # 进入单场复盘：带对局 ID
        self.page._review_match()
        self.assertEqual(self.fake.opened_review[-1], (sid, match["id"]))

        # 会话事件归属与筛选
        self.assertEqual(self.page.event_table.rowCount(), 2)
        owners = {self.page.event_table.item(r, 1).text(): self.page.event_table.item(r, 2).text()
                  for r in range(self.page.event_table.rowCount())}
        self.assertEqual(owners.get("高光"), "对局 #1")
        idx_sess = self.page.event_filter_combo.findData("session")
        self.assertGreaterEqual(idx_sess, 0)
        self.page.event_filter_combo.setCurrentIndex(idx_sess)
        get_app().processEvents()
        self.page.refresh()
        self.assertEqual(self.page.event_table.rowCount(), 1)
        self.assertEqual(self.page.event_table.item(0, 2).text(), "会话")
        idx_all = self.page.event_filter_combo.findData("all")
        self.page.event_filter_combo.setCurrentIndex(idx_all)
        get_app().processEvents()
        self.page.refresh()
        self.assertEqual(self.page.event_table.rowCount(), 2)

        # 完整时间线：阶段 + 对局 + 事件 + 锚点
        types = [self.page.timeline_table.item(r, 1).text()
                 for r in range(self.page.timeline_table.rowCount())]
        self.assertIn("阶段", types)
        self.assertIn("对局", types)
        self.assertIn("事件", types)
        self.assertIn("锚点", types)
        self.assertEqual(types.count("事件"), 2)
        self.assertEqual(types.count("锚点"), 1)

        # 会话备注
        self.page.notes_edit.setPlainText("赛后总结：节奏不错")
        self.page._save_notes()
        self.assertEqual(self.db.get_session(sid)["notes"], "赛后总结：节奏不错")
        self.assertEqual(self.page.note_status.text(), "已保存")

        # 结束对局后：状态变为已完成，时间线出现对局结束节点
        self.assertTrue(self.engine.end_match().get("ok"))
        self.page.refresh()
        self.assertEqual(self.page.match_table.item(0, 5).text(), "已完成")
        types = [self.page.timeline_table.item(r, 1).text()
                 for r in range(self.page.timeline_table.rowCount())]
        self.assertEqual(types.count("对局"), 2)

        # 结束会话后回到空闲：不显示刚结束的会话
        end = self.engine.end_session()
        self.assertTrue(end.get("ok"), end)
        self.page.refresh()
        self.assertIs(self.page._active, False)
        self.assertEqual(self.page.game_label.text(), "当前没有进行中的会话")
        self.assertEqual(self.page.match_table.rowCount(), 0)
        self.assertEqual(self.page.timeline_table.rowCount(), 0)
        self.assertEqual(self.page.event_table.rowCount(), 0)
        self.assertFalse(self.page.notes_edit.isEnabled())


if __name__ == "__main__":
    unittest.main()
