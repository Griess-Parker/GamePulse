"""对局统计范围、上下文、旧会话补建对局与按对局隔离的录像回放测试。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse.core import stats as stats_mod  # noqa: E402
from gamepulse.core.config import ConfigStore  # noqa: E402
from gamepulse.core.database import Database, iso_local, iso_utc  # noqa: E402
from gamepulse.core.playback import PlaybackController  # noqa: E402


def _sample(sid, mono, bpm, epoch_base=1800000000.0, phase="gaming", validity="valid"):
    epoch = epoch_base + (mono - 1000.0)
    return (sid, phase, iso_utc(epoch), iso_local(epoch), epoch, int((mono - 1000.0) * 1000),
            bpm, "{}", validity, mono)


class MatchStatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_match_stats_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"),
                           backup_dir=Path(self.tmp) / "backups")
        self.db.create_session("s1", game_name="测试游戏", game_mode="排位",
                               start_time_utc=iso_utc(1800000000.0),
                               start_time_local=iso_local(1800000000.0),
                               start_epoch=1800000000.0)
        rows = [
            _sample("s1", 1000.0, 60), _sample("s1", 1001.0, 61), _sample("s1", 1002.0, 62),
            _sample("s1", 1003.0, 100), _sample("s1", 1004.0, 110), _sample("s1", 1005.0, 120),
            _sample("s1", 1006.0, 130), _sample("s1", 1007.0, 140),
            _sample("s1", 1008.0, 80), _sample("s1", 1009.0, 70), _sample("s1", 1060.0, 71),
            _sample("s1", 1004.5, 999, validity="no_signal"),
        ]
        self.db.insert_samples(rows)
        m = self.db.create_match("s1", 1800000003.0, game_profile_id=1, game_name="测试游戏",
                                 game_mode="排位", start_elapsed_ms=3000, start_mono_ns=1003_000_000_000)
        self.db.end_match(m["id"], 1800000007.0, end_elapsed_ms=7000, end_mono_ns=1007_000_000_000)
        self.match = self.db.get_match(m["id"])

    def tearDown(self):
        self.db.close()

    def test_match_stats_only_use_in_range_valid_samples(self):
        st = stats_mod.compute_match_stats(self.db, self.match)
        self.assertEqual(st["duration_ms"], 4000)
        self.assertEqual(st["valid_points"], 5)
        self.assertEqual(st["average_bpm"], 120.0)
        self.assertEqual(st["max_bpm"], 140)
        self.assertEqual(st["min_bpm"], 100)
        self.assertEqual(st["std_bpm"], 14.1)
        self.assertLess(st["missing_ratio"], 0.01)  # 5 个有效点在名义 1Hz 下不缺失

    def test_context_samples_not_counted_in_stats(self):
        rows = stats_mod.samples_for_match(self.db, self.match, before_ms=30000, after_ms=60000)
        ts = [round(r["_match_t"], 1) for r in rows]
        self.assertIn(-3.0, ts)
        self.assertIn(57.0, ts)
        self.assertIn(0.0, ts)
        st = stats_mod.compute_match_stats(self.db, self.match)
        self.assertEqual(st["valid_points"], 5)  # 上下文样本不计入统计
        # 只取对局范围（无上下文）时数据点恰为 5 个有效样本
        only = stats_mod.samples_for_match(self.db, self.match, 0, 0)
        self.assertEqual(len(only), 5)
        self.assertTrue(all(0.0 <= r["_match_t"] <= 4.0 for r in only))

    def test_extended_metrics_and_event_relative_time(self):
        mt = stats_mod.compute_match_metrics(self.db, self.match, threshold_bpm=120)
        self.assertEqual(mt["threshold_bpm"], 120)
        self.assertEqual(mt["above_threshold_ms"], 2000)  # 130、140 两秒
        self.assertEqual(mt["start_30s_avg"], 120.0)
        self.assertEqual(mt["end_30s_avg"], 120.0)
        self.assertAlmostEqual(mt["post_60s_avg"], round((80 + 70 + 71) / 3, 1), places=1)
        self.assertAlmostEqual(mt["recovery_drop"], round(120 - (80 + 70 + 71) / 3, 1), places=1)
        ev = {"timestamp_epoch": 1800000004.0}
        self.assertEqual(stats_mod.event_match_seconds(ev, self.match), 1.0)

    def test_backfill_assign_unassigned_events_anchors_and_counts(self):
        self.db.insert_event({
            "id": "ev-old", "session_id": "s1", "event_type_id": 1,
            "event_name_snapshot": "旧事件", "color_snapshot": "#FF5252",
            "timestamp_utc": iso_utc(1800000004.0), "timestamp_epoch": 1800000004.0,
            "elapsed_ms": 4000, "phase": "gaming", "heart_rate": 110, "source": "hotkey",
            "created_at": iso_utc(1800000004.0)})
        self.db.insert_event({
            "id": "ev-out", "session_id": "s1", "event_type_id": 1,
            "event_name_snapshot": "范围外事件", "color_snapshot": "#FF5252",
            "timestamp_utc": iso_utc(1800000020.0), "timestamp_epoch": 1800000020.0,
            "elapsed_ms": 20000, "phase": "gaming", "heart_rate": 110, "source": "hotkey",
            "created_at": iso_utc(1800000020.0)})
        a_in = self.db.create_sync_anchor("s1", 1004_000_000_000, 1800000004.5, phase="gaming",
                                          session_elapsed_ms=4000, note="旧锚点")
        a_out = self.db.create_sync_anchor("s1", 1020_000_000_000, 1800000020.0, phase="gaming",
                                           session_elapsed_ms=20000)
        n_ev, n_an = self.db.assign_unassigned_to_match(self.match["id"])
        self.assertEqual((n_ev, n_an), (1, 1))
        self.assertEqual(self.db.get_event("ev-old")["match_id"], self.match["id"])
        self.assertIsNone(self.db.get_event("ev-out")["match_id"])
        self.assertEqual(self.db.get_sync_anchor(a_in["id"])["match_id"], self.match["id"])
        self.assertIsNone(self.db.get_sync_anchor(a_out["id"])["match_id"])
        self.assertEqual(len(self.db.list_events_for_match(self.match["id"])), 1)
        self.assertEqual(len(self.db.list_sync_anchors_for_match(self.match["id"])), 1)
        self.assertEqual(self.db.count_matches_by_session(), {"s1": 1})


class PlaybackMatchScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_match_pb_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"),
                           backup_dir=Path(self.tmp) / "backups")
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.cfg.update(sync_countdown_seconds=0)
        self.db.create_session("s1", game_name="测试游戏", start_time_utc=iso_utc(1800000000.0),
                               start_time_local=iso_local(1800000000.0), start_epoch=1800000000.0)
        rows = [_sample("s1", 1000.0 + i, 80 + i) for i in range(11)]
        self.db.insert_samples(rows)
        m1 = self.db.create_match("s1", 1800000000.0, game_name="测试游戏",
                                  start_elapsed_ms=0, start_mono_ns=1000_000_000_000)
        self.db.end_match(m1["id"], 1800000004.0, end_elapsed_ms=4000, end_mono_ns=1004_000_000_000)
        m2 = self.db.create_match("s1", 1800000005.0, game_name="测试游戏",
                                  start_elapsed_ms=5000, start_mono_ns=1005_000_000_000)
        self.db.end_match(m2["id"], 1800000009.0, end_elapsed_ms=9000, end_mono_ns=1009_000_000_000)
        self.m1 = self.db.get_match(m1["id"])
        self.m2 = self.db.get_match(m2["id"])
        self.a1 = self.db.create_sync_anchor("s1", 1002_000_000_000, 1800000002.0, phase="gaming",
                                             session_elapsed_ms=2000, match_id=self.m1["id"])
        self.a2 = self.db.create_sync_anchor("s1", 1006_000_000_000, 1800000006.0, phase="gaming",
                                             session_elapsed_ms=6000, match_id=self.m2["id"])
        # 对局内锚点编号各自独立
        self.assertEqual(self.a1["anchor_no"], 1)
        self.assertEqual(self.a2["anchor_no"], 1)
        self.pc = PlaybackController(self.db, self.cfg)

    def tearDown(self):
        self.db.close()

    def test_set_match_isolates_anchors_and_playback(self):
        self.assertTrue(self.pc.set_match(self.m1["id"]))
        self.assertFalse(self.pc.select_anchor(self.a2["id"]))  # 其他对局锚点不可选
        self.assertTrue(self.pc.select_anchor(self.a1["id"]))
        self.assertTrue(self.pc.calibrate())
        snap = self.pc.snapshot()
        self.assertEqual(snap.bpm, 82)
        self.assertEqual(snap.state, "calibrated")

        self.assertTrue(self.pc.set_match(self.m2["id"]))
        self.assertEqual(self.pc.snapshot().state, "idle")  # 切换对局清除旧选择
        self.assertFalse(self.pc.select_anchor(self.a1["id"]))
        self.assertTrue(self.pc.select_anchor(self.a2["id"]))
        self.assertTrue(self.pc.calibrate())
        self.assertEqual(self.pc.snapshot().bpm, 86)

    def test_old_session_without_matches_cannot_set_match(self):
        self.assertFalse(self.pc.set_match("not-exist"))
        self.assertFalse(self.pc.set_match(""))


if __name__ == "__main__":
    unittest.main()
