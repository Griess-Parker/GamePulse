"""核心层单元/集成测试（不依赖真实手表与图形界面）。"""
import os
import sys
import tempfile
import time
import unittest

_TMP_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
_TMP = tempfile.mkdtemp(prefix="gp_core_", dir=_TMP_ROOT)
os.environ["GAMEPULSE_DATA_DIR"] = _TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamepulse import paths  # noqa: E402
from gamepulse.core.config import ConfigStore  # noqa: E402
from gamepulse.core.database import Database, iso_local, iso_utc  # noqa: E402
from gamepulse.core.engine import RecordEngine, fire_event  # noqa: E402
from gamepulse.core.exporter import (build_session_json, export_samples_csv,  # noqa: E402
                                     export_session_json)
from gamepulse.core.hotkeys import find_conflicts, is_valid_hotkey, normalize_hotkey  # noqa: E402
from gamepulse.core.protocol import (VALIDITY_INVALID, VALIDITY_NO_SIGNAL, VALIDITY_PARSE_ERROR,  # noqa: E402
                                     VALIDITY_VALID, parse_message)
from gamepulse.core.video_sync import get_video_sync_link, map_epoch_to_video_ms  # noqa: E402


class FakeAudio:
    def __init__(self):
        self.played = []
        self.should_fail = False

    def play(self, sound_path, volume=0.8, uid="", on_start=None):
        if self.should_fail:
            return False, "fail"
        self.played.append((sound_path, volume, uid))
        if on_start:
            on_start(uid, time.monotonic(), time.time())
        return True, ""


def wait_until(cond, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class ProtocolTests(unittest.TestCase):
    def test_disconnected_verified_message(self):
        m = parse_message('{"heart_rate": 0, "connected": false, "status": "disconnected"}')
        self.assertEqual(m.validity, VALIDITY_NO_SIGNAL)
        self.assertIsNone(m.heart_rate)
        self.assertFalse(m.connected)
        self.assertEqual(m.status, "disconnected")

    def test_connected_valid(self):
        m = parse_message('{"heart_rate": 88, "connected": true, "status": "connected"}')
        self.assertEqual(m.validity, VALIDITY_VALID)
        self.assertEqual(m.heart_rate, 88)
        self.assertTrue(m.is_valid)

    def test_out_of_range_invalid(self):
        m = parse_message('{"heart_rate": 300, "connected": true, "status": "connected"}')
        self.assertEqual(m.validity, VALIDITY_INVALID)
        self.assertEqual(m.heart_rate, 300)

    def test_broken_json(self):
        for raw in ("not json", "", "[1,2]", "{", b"\xff\xfe"):
            m = parse_message(raw)
            self.assertIn(m.validity, (VALIDITY_PARSE_ERROR, VALIDITY_INVALID))

    def test_optional_timestamp(self):
        m = parse_message('{"heart_rate": 70, "connected": true, "status": "connected", "timestamp": 1700000000}')
        self.assertAlmostEqual(m.device_timestamp_utc, 1700000000.0)


class HotkeyUtilTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_hotkey(" Shift + Ctrl + K "), "ctrl+shift+k")
        self.assertEqual(normalize_hotkey("F1"), "f1")
        self.assertEqual(normalize_hotkey("win+alt+a"), "alt+windows+a")

    def test_conflicts(self):
        ets = [{"id": 1, "name": "a", "hotkey": "Ctrl+K", "enabled": 1},
               {"id": 2, "name": "b", "hotkey": "ctrl+k", "enabled": 1},
               {"id": 3, "name": "c", "hotkey": "f2", "enabled": 0},
               {"id": 4, "name": "d", "hotkey": "f2", "enabled": 1}]
        c = find_conflicts(ets)
        self.assertEqual(c.get(2), 1)
        self.assertNotIn(4, c)

    def test_validation(self):
        self.assertTrue(is_valid_hotkey("f1")[0])
        self.assertTrue(is_valid_hotkey("ctrl+shift+k")[0])
        self.assertFalse(is_valid_hotkey("ctrl")[0])
        self.assertFalse(is_valid_hotkey("")[0])


class EngineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.dbpath = os.path.join(_TMP, f"t_{self._id()}.db")
        self.db = Database(self.dbpath)
        self.cfg = ConfigStore(paths.DATA_DIR / "config.json")
        self.cfg.data.expected_interval_ms = 1000
        self.cfg.data.gap_threshold_ms = 3000
        self.audio = FakeAudio()
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()
        self.profile = self.db.get_default_profile()
        self.ets = self.db.list_event_types(self.profile["id"])
        # 默认模板为 F1/F2 对局开始/结束；集成测试需要第三个普通事件
        if len(self.ets) < 3:
            self.db.create_event_type(self.profile["id"], name="测试事件", hotkey="f6",
                                      sound_path="kill.wav", volume=0.8, color="#4FC3F7")
            self.ets = self.db.list_event_types(self.profile["id"])

    def _id(self):
        return self.id().split(".")[-1]

    def tearDown(self):
        self.engine.stop()
        self.db.close()

    def send(self, bpm, connected=True, t_utc=None):
        t_utc = t_utc or time.time()
        raw = '{"heart_rate": %d, "connected": %s, "status": "%s"}' % (
            bpm, "true" if connected else "false", "connected" if connected else "disconnected")
        m = parse_message(raw, t_utc)
        self.engine.post_ws_message(m, time.monotonic(), t_utc)

    def wait_flush(self, s=0.7):
        time.sleep(s)

    def test_full_session_with_pause_events_gap_and_recovery(self):
        r = self.engine.start_session(self.profile, self.ets, "排位", baseline_seconds=0, notes="测试")
        self.assertTrue(r["ok"])
        sid = r["session_id"]
        self.assertTrue(wait_until(lambda: self.engine.snapshot().phase == "gaming"))
        for bpm in (80, 82, 84, 86):
            self.send(bpm)
            time.sleep(0.1)
        # 触发事件（含音效成功与失败）
        fire_event(self.engine, self.audio, self.ets[0], "hotkey")
        # 同一时刻连续多个事件
        uid2 = fire_event(self.engine, self.audio, self.ets[1], "hotkey")
        uid3 = fire_event(self.engine, self.audio, self.ets[2], "hotkey")
        self.assertIsNotNone(uid3)
        # 暂停期间数据不进入游戏统计
        self.assertTrue(self.engine.pause()["ok"])
        self.send(200)
        time.sleep(0.1)
        self.assertTrue(self.engine.resume()["ok"])
        self.send(90)
        time.sleep(3.2)  # 制造一个 >3s 的缺口
        self.send(95)
        time.sleep(0.2)
        self.assertTrue(self.engine.pause()["ok"])
        r = self.engine.end_session(enter_recovery=True, recovery_seconds=1)
        self.assertTrue(r["ok"])
        self.assertEqual(r["phase"], "recovery")
        self.send(70)
        self.assertTrue(wait_until(lambda: self.engine.snapshot().phase == "idle", timeout=4.0))
        time.sleep(0.2)
        sess = self.db.get_session(sid)
        self.assertEqual(sess["status"], "completed")
        self.assertGreater(sess["duration_ms"], 3000)
        self.assertEqual(sess["valid_points"], 6)  # 80,82,84,86,90,95；暂停中的 200 不计
        self.assertEqual(sess["max_bpm"], 95)
        self.assertEqual(sess["min_bpm"], 80)
        self.assertEqual(sess["event_count"], 3)
        self.assertIsNotNone(sess["average_bpm"])
        self.assertIsNotNone(sess["recovery_avg"])
        self.assertEqual(sess["recovery_points"], 1)
        self.assertEqual(sess["end_bpm"], 95)
        evs = self.db.list_events(sid)
        self.assertEqual(len(evs), 3)
        # 同时刻事件各自独立保存
        self.assertEqual(len({e["id"] for e in evs}), 3)
        self.assertTrue(all(e["sound_played"] == 1 for e in evs))
        self.assertTrue(all(e["sound_play_timestamp"] for e in evs))
        # 暂停样本以 paused 阶段保存且不计入
        rows = self.db.get_samples(sid)
        paused = [x for x in rows if x["phase"] == "paused"]
        self.assertEqual(len(paused), 1)
        self.assertIsNone(paused[0]["elapsed_ms"])
        gaming = [x for x in rows if x["phase"] == "gaming" and x["validity"] == "valid"]
        self.assertEqual([x["bpm"] for x in gaming], [80, 82, 84, 86, 90, 95])
        # 缺口已记录
        gaps = self.db.list_gaps(sid)
        self.assertEqual(len(gaps), 1)
        self.assertGreaterEqual(gaps[0]["duration_ms"], 3000)
        self.assertEqual(sess["integrity_status"], "partial")
        # 导出
        csv_path = export_samples_csv(self.db, sid, paths.EXPORT_DIR / "t.csv")
        self.assertTrue(os.path.exists(csv_path))
        json_path = export_session_json(self.db, sid, paths.EXPORT_DIR / "t.json")
        data = build_session_json(self.db, sid)
        self.assertEqual(data["format"], "gamepulse-session")
        self.assertEqual(len(data["samples"]), len(rows))
        self.assertEqual(len(data["events"]), 3)
        link = get_video_sync_link(self.db, sid)
        self.assertEqual(len(link.markers), 3)
        self.assertIsNone(map_epoch_to_video_ms(link, time.time()))

    def test_baseline_then_gaming_and_audio_failure_still_records(self):
        r = self.engine.start_session(self.profile, self.ets, "休闲", baseline_seconds=1)
        sid = r["session_id"]
        self.assertEqual(self.engine.snapshot().phase, "baseline")
        self.send(60)
        time.sleep(0.2)
        self.assertTrue(wait_until(lambda: self.engine.snapshot().phase == "gaming", timeout=2.5))
        self.audio.should_fail = True
        fire_event(self.engine, self.audio, self.ets[0], "hotkey")
        self.send(100)
        time.sleep(0.2)
        self.audio.should_fail = False
        r2 = self.engine.end_session(enter_recovery=False)
        self.assertTrue(r2["ok"])
        sess = self.db.get_session(sid)
        self.assertEqual(sess["baseline_points"], 1)
        self.assertEqual(sess["baseline_avg"], 60)
        ev = self.db.list_events(sid)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["sound_played"], 0)

    def test_event_ignored_outside_gaming(self):
        self.assertIsNone(fire_event(self.engine, self.audio, self.ets[0]))
        self.assertEqual(len(self.audio.played), 0)

    def test_connection_state_logged(self):
        self.engine.post_ws_state("connected", "ws://x")
        self.engine.post_ws_state("reconnecting", "timeout")
        time.sleep(0.2)
        st = self.engine.snapshot()
        self.assertEqual(st.ws_state, "reconnecting")
        logs = self.db.list_connection_log(10)
        self.assertGreaterEqual(len(logs), 2)

    def test_recovery_from_crash(self):
        r = self.engine.start_session(self.profile, self.ets, baseline_seconds=0)
        sid = r["session_id"]
        self.send(75)
        self.send(77)
        time.sleep(0.7)
        self.engine.stop()  # 模拟异常退出，不结束会话
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()
        rec = self.db.recoverable_sessions()
        self.assertEqual(len(rec), 1)
        rr = self.engine.recover_session(sid, "resume")
        self.assertTrue(rr["ok"])
        self.assertEqual(self.engine.snapshot().phase, "paused")
        self.assertTrue(self.engine.resume()["ok"])
        self.send(85)
        time.sleep(0.2)
        out = self.engine.end_session(enter_recovery=False)
        self.assertTrue(out["ok"])
        sess = self.db.get_session(sid)
        self.assertEqual(sess["valid_points"], 3)
        self.assertEqual(sess["status"], "completed")


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(os.path.join(_TMP, f"db_{self.id().split('.')[-1]}.db"))

    def tearDown(self):
        self.db.close()

    def test_profile_crud_import_export(self):
        pid = self.db.create_profile("射击游戏", "fps", copy_from=self.db.get_default_profile()["id"])
        ets = self.db.list_event_types(pid)
        self.assertEqual(len(ets), 2)
        self.db.update_event_type(ets[0]["id"], name="爆头", hotkey="ctrl+1", color="#FF0000")
        self.assertEqual(self.db.get_event_type(ets[0]["id"])["name"], "爆头")
        exp = self.db.export_profile(pid)
        npid = self.db.import_profile(exp)
        self.assertTrue(self.db.get_profile(npid)["game_name"].startswith("射击游戏"))
        npid2 = self.db.import_profile(exp)
        self.assertTrue(self.db.get_profile(npid2)["game_name"].endswith("(导入)"))
        self.db.set_default_profile(pid)
        self.assertEqual(self.db.get_default_profile()["id"], pid)
        cid = self.db.copy_profile(pid, "射击-副本")
        self.assertEqual(len(self.db.list_event_types(cid)), 2)
        self.db.delete_profile(pid)
        self.assertIsNotNone(self.db.get_default_profile())

    def test_snapshot_isolated_from_template_change(self):
        pid = self.db.get_default_profile()["id"]
        ets = self.db.list_event_types(pid)
        snap = __import__("json").dumps({"event_types": ets}, ensure_ascii=False)
        self.db.update_event_type(ets[0]["id"], name="改名后", color="#000000")
        self.assertIn('"name": "对局开始"', snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
