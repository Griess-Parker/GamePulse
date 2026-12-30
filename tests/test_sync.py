"""录像同步（Steam 时间轴锚点 + 单调时钟历史回放）测试。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse.core.config import ConfigStore  # noqa: E402
from gamepulse.core.database import Database, iso_local, iso_utc  # noqa: E402
from gamepulse.core.engine import RecordEngine  # noqa: E402
from gamepulse.core.hotkeys import find_special_conflicts  # noqa: E402
from gamepulse.core.playback import (STATE_AWAITING, STATE_CALIBRATED,  # noqa: E402
                                     STATE_IDLE, STATE_PLAYING, STATE_STALE,
                                     PlaybackController)


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _sample_row(sid, phase, mono_s, bpm, elapsed_ms, validity="valid"):
    epoch = 1800000000.0 + mono_s
    return (sid, phase, iso_utc(epoch), iso_local(epoch), epoch, elapsed_ms, bpm,
            '{"test":1}', validity, mono_s)


class DatabaseAnchorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_sync_db_", dir=_TMP_ROOT)
        self.path = os.path.join(self.tmp, "gamepulse.db")

    def test_migration_from_v1_keeps_samples_and_creates_table(self):
        db = Database(self.path)
        db.create_session("s1", game_name="旧会话", start_time_utc=iso_utc(1800000000.0),
                          start_time_local=iso_local(1800000000.0), start_epoch=1800000000.0)
        db.insert_samples([_sample_row("s1", "gaming", 1000.0, 88, 0)])
        # 模拟旧版 v1 数据库：没有 sync_anchors 表
        db.execute("DROP TABLE sync_anchors")
        db.execute("UPDATE schema_meta SET value='1' WHERE key='schema_version'")
        db.close()

        db2 = Database(self.path, backup_dir=Path(self.tmp) / "backups")
        try:
            with db2.reading() as c:
                ver = c.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
                n_samples = c.execute("SELECT COUNT(*) FROM heart_rate_samples").fetchone()[0]
                tbl = c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='sync_anchors'").fetchone()
                mtbl = c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='matches'").fetchone()
            self.assertEqual(str(ver), "3")
            self.assertEqual(n_samples, 1)
            self.assertIsNotNone(tbl)
            self.assertIsNotNone(mtbl)
            self.assertEqual(len(db2.get_samples("s1")), 1)
            self.assertIsNotNone(db2.last_migration_backup)
            self.assertTrue(Path(db2.last_migration_backup).exists())
        finally:
            db2.close()

    def test_anchor_crud_and_cascade(self):
        db = Database(self.path)
        try:
            for sid in ("s1", "s2"):
                db.create_session(sid, game_name="游戏", start_time_utc=iso_utc(1800000000.0),
                                  start_time_local=iso_local(1800000000.0), start_epoch=1800000000.0)
                db.insert_samples([_sample_row(sid, "gaming", 1000.0, 88, 0)])
            a1 = db.create_sync_anchor("s1", 123456789012345, 1800000000.5, phase="gaming",
                                       session_elapsed_ms=5000)
            a2 = db.create_sync_anchor("s1", 123456789912345, 1800000006.0, phase="paused",
                                       session_elapsed_ms=5000)
            b1 = db.create_sync_anchor("s2", 999, 1800000001.0, phase="gaming", session_elapsed_ms=0)
            self.assertEqual(a1["anchor_no"], 1)
            self.assertEqual(a2["anchor_no"], 2)
            self.assertEqual(b1["anchor_no"], 1)  # 会话间编号独立
            self.assertEqual(a1["monotonic_ns"], 123456789012345)
            self.assertEqual(a1["wall_clock_epoch"], 1800000000.5)
            self.assertEqual(a1["used_for_sync"], 0)

            db.update_sync_anchor_note(a1["id"], "开局")
            self.assertEqual(db.get_sync_anchor(a1["id"])["note"], "开局")
            db.mark_sync_anchor_used(a1["id"])
            db.mark_sync_anchor_used(a1["id"])
            used = db.get_sync_anchor(a1["id"])
            self.assertEqual(used["used_for_sync"], 1)
            self.assertEqual(used["use_count"], 2)
            self.assertIsNotNone(used["last_used_at"])

            # 删除锚点不影响心率采样
            db.delete_sync_anchor(a1["id"])
            self.assertIsNone(db.get_sync_anchor(a1["id"]))
            self.assertEqual(len(db.get_samples("s1")), 1)
            self.assertEqual([a["anchor_no"] for a in db.list_sync_anchors("s1")], [2])

            # 删除会话级联删除其锚点与采样
            db.delete_session("s1")
            self.assertEqual(db.list_sync_anchors("s1"), [])
            self.assertEqual(db.get_samples("s1"), [])
            self.assertEqual(len(db.list_sync_anchors("s2")), 1)
        finally:
            db.close()


class EngineAnchorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_sync_eng_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"))
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.engine = RecordEngine(self.db, self.cfg)
        self.engine.start()

    def tearDown(self):
        self.engine.stop()
        self.db.close()

    def _count_anchors(self):
        with self.db.reading() as c:
            return c.execute("SELECT COUNT(*) FROM sync_anchors").fetchone()[0]

    def test_idle_anchor_rejected(self):
        self.engine.post_anchor_request(time.monotonic_ns(), time.time())
        self.assertTrue(wait_until(lambda: "未开始心率会话" in self.engine.snapshot().message))
        self.assertEqual(self._count_anchors(), 0)

    def test_anchor_in_gaming_and_paused(self):
        prof = self.db.get_default_profile()
        res = self.engine.start_session(prof, [], game_mode="测试", baseline_seconds=0,
                                        recovery_seconds=0)
        self.assertTrue(res.get("ok"))
        sid = res["session_id"]
        mr = self.engine.start_match()
        self.assertTrue(mr.get("ok"), mr)
        match_id = mr["match"]["id"]
        time.sleep(0.05)
        mono1 = time.monotonic_ns()
        utc1 = time.time()
        self.engine.post_anchor_request(mono1, utc1)
        self.assertTrue(wait_until(lambda: len(self.db.list_sync_anchors(sid)) == 1))
        a1 = self.db.list_sync_anchors(sid)[0]
        self.assertEqual(a1["anchor_no"], 1)
        self.assertEqual(a1["phase"], "gaming")
        self.assertEqual(a1["monotonic_ns"], mono1)
        self.assertAlmostEqual(a1["wall_clock_epoch"], utc1, places=6)
        self.assertGreaterEqual(a1["session_elapsed_ms"], 0)
        self.assertEqual(a1["used_for_sync"], 0)
        self.assertEqual(a1["match_id"], match_id)

        self.assertTrue(self.engine.pause().get("ok"))
        mono2 = time.monotonic_ns()
        self.engine.post_anchor_request(mono2, time.time())
        self.assertTrue(wait_until(lambda: len(self.db.list_sync_anchors(sid)) == 2))
        rows = self.db.list_sync_anchors(sid)
        self.assertEqual(rows[1]["anchor_no"], 2)
        self.assertEqual(rows[1]["phase"], "paused")
        self.assertEqual(rows[1]["match_id"], match_id)
        self.assertGreaterEqual(rows[1]["session_elapsed_ms"], a1["session_elapsed_ms"])
        self.assertEqual(rows[1]["monotonic_ns"], mono2)
        snap = self.engine.snapshot()
        self.assertEqual(snap.last_anchor["anchor_no"], 2)
        # 首页事件记录展示：最近锚点（含编号、时间、心率、来源）
        self.assertEqual(len(snap.recent_anchors), 2)
        self.assertEqual(snap.recent_anchors[0]["name"], "同步锚点 #1")
        self.assertTrue(snap.recent_anchors[0]["is_anchor"])
        self.assertEqual(snap.recent_anchors[1]["anchor_no"], 2)
        self.assertIn(snap.recent_anchors[1]["source"], ("hotkey", "manual"))
        self.assertEqual(len(self.db.get_samples(sid)), 0)  # 未伪造采样数据

    def test_anchor_requires_active_match_in_baseline(self):
        prof = self.db.get_default_profile()
        res = self.engine.start_session(prof, [], game_mode="基线", baseline_seconds=180,
                                        recovery_seconds=0)
        self.assertTrue(res.get("ok"))
        sid = res["session_id"]
        time.sleep(0.03)
        self.assertFalse(self.engine.start_match().get("ok"))
        self.engine.post_anchor_request(time.monotonic_ns(), time.time())
        self.assertTrue(wait_until(lambda: "没有进行中的对局" in self.engine.snapshot().message))
        self.assertEqual(len(self.db.list_sync_anchors(sid)), 0)


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_sync_pb_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"))
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.cfg.update(sync_missing_after_ms=3000, sync_countdown_seconds=0)
        self.fake = {"ns": int(1002.2 * 1e9)}
        self.patcher = mock.patch("gamepulse.core.playback.time.monotonic_ns",
                                  side_effect=lambda: self.fake["ns"])
        self.patcher.start()
        self.pc = PlaybackController(self.db, self.cfg)

    def tearDown(self):
        self.patcher.stop()
        self.db.close()

    def _mk_session(self, sid, rows):
        self.db.create_session(sid, game_name="测试游戏", start_time_utc=iso_utc(1800000000.0),
                               start_time_local=iso_local(1800000000.0), start_epoch=1800000000.0)
        self.db.insert_samples(rows)

    def test_paused_samples_and_monotonic_playback(self):
        rows = [
            _sample_row("s1", "gaming", 1000.0, 70, 0),
            _sample_row("s1", "gaming", 1001.0, 71, 1000),
            _sample_row("s1", "gaming", 1002.0, 72, 2000),
            _sample_row("s1", "paused", 1002.5, 75, None),
            _sample_row("s1", "gaming", 1004.5, 73, 3000),
            _sample_row("s1", "gaming", 1005.5, 74, 4000),
        ]
        self._mk_session("s1", rows)
        anchor = self.db.create_sync_anchor(
            "s1", int(1002.2 * 1e9), 1800001002.2, phase="gaming", session_elapsed_ms=2000)
        self.pc.set_session("s1")
        self.assertFalse(self.pc.select_anchor("missing"))
        self.assertTrue(self.pc.select_anchor(anchor["id"]))
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_AWAITING)
        self.assertFalse(snap.engaged)

        self.assertTrue(self.pc.calibrate())
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_CALIBRATED)
        self.assertTrue(snap.engaged)
        self.assertEqual(snap.bpm, 72)
        self.assertFalse(snap.missing)
        self.assertEqual(snap.elapsed_ms, 2000)
        self.assertEqual(self.db.get_sync_anchor(anchor["id"])["used_for_sync"], 1)

        self.assertTrue(self.pc.start_play())
        self.fake["ns"] = int(1002.5 * 1e9)   # 暂停阶段的采样也应参与回放
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_PLAYING)
        self.assertEqual(snap.bpm, 75)
        self.assertEqual(snap.phase, "paused")

        self.assertEqual(self.pc.adjust_offset_ms(-500), -500)
        self.fake["ns"] = int(1003.0 * 1e9)   # 有效位置 1002.5
        snap = self.pc.snapshot()
        self.assertEqual(snap.bpm, 75)
        self.assertEqual(snap.offset_ms, -500)

        self.assertEqual(self.pc.adjust_offset_ms(100), -400)
        self.fake["ns"] = int(1005.4 * 1e9)   # 有效位置 1005.0 → 最近 1004.5 bpm 73
        snap = self.pc.snapshot()
        self.assertEqual(snap.bpm, 73)
        self.assertEqual(snap.offset_ms, -400)

        # 暂停回放：位置冻结；底层实时时钟继续走
        self.assertTrue(self.pc.pause_play())
        paused_pos = self.pc.snapshot().position_mono_ns
        self.fake["ns"] += 0  # fake time 变化不应影响已暂停位置
        self.fake["ns"] = int(1010.0 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_CALIBRATED)
        self.assertEqual(snap.position_mono_ns, paused_pos)

        # 重新继续直到越过末尾 → 同步失效
        self.assertTrue(self.pc.start_play())
        self.fake["ns"] = int(1020.0 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_STALE)
        self.assertTrue(snap.missing)
        self.assertIsNone(snap.bpm)
        self.assertIn("失效", snap.state_label)
        self.assertFalse(self.pc.start_play())  # 失效后必须重新校准

        # 重新校准恢复
        self.assertTrue(self.pc.calibrate())
        self.assertEqual(self.pc.snapshot().state, STATE_CALIBRATED)
        self.assertEqual(self.pc.snapshot().bpm, 72)

        # 停止回放回到等待定位，不再接管显示
        self.pc.stop_replay()
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_AWAITING)
        self.assertFalse(snap.engaged)

    def test_countdown_before_playback(self):
        rows = [
            _sample_row("cd", "gaming", 6000.0, 80, 0),
            _sample_row("cd", "gaming", 6001.0, 81, 1000),
            _sample_row("cd", "gaming", 6002.0, 82, 2000),
        ]
        self._mk_session("cd", rows)
        a = self.db.create_sync_anchor("cd", int(6000.5 * 1e9), 1800006000.5,
                                       phase="gaming", session_elapsed_ms=500)
        self.fake["ns"] = int(6000.5 * 1e9)
        self.cfg.update(sync_countdown_seconds=2)
        self.pc.set_session("cd")
        self.pc.select_anchor(a["id"])
        self.pc.calibrate()
        self.assertTrue(self.pc.start_play())
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_PLAYING)
        self.assertGreater(snap.countdown_remaining_ms, 0)
        self.assertLessEqual(snap.countdown_remaining_ms, 2000)
        self.assertEqual(snap.countdown_total_ms, 2000)
        self.assertEqual(snap.position_mono_ns, int(6000.5 * 1e9))
        self.assertEqual(snap.bpm, 80)
        self.assertEqual(snap.elapsed_ms, 500)  # 倒计时期间位置不动

        self.fake["ns"] = int(6001.5 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.countdown_remaining_ms, 1000)
        self.assertEqual(snap.position_mono_ns, int(6000.5 * 1e9))
        self.assertEqual(snap.bpm, 80)

        # 倒计时结束：心率从同步点重新开始推进（结束 0.2 秒后只前进了 0.2 秒）
        self.fake["ns"] = int(6002.7 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.countdown_remaining_ms, 0)
        self.assertEqual(snap.position_mono_ns, int(6000.7 * 1e9))
        self.assertEqual(snap.bpm, 80)
        self.assertEqual(snap.elapsed_ms, 700)

        # 倒计时中暂停：取消倒计时并停在同步点
        self.pc.calibrate()
        self.fake["ns"] = int(7000.0 * 1e9)
        self.pc._anchor["monotonic_ns"] = int(6000.5 * 1e9)
        self.assertTrue(self.pc.start_play())
        self.fake["ns"] = int(7000.5 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.countdown_remaining_ms, 1500)
        self.assertTrue(self.pc.pause_play())
        snap = self.pc.snapshot()
        self.assertEqual(snap.state, STATE_CALIBRATED)
        self.assertEqual(snap.countdown_remaining_ms, 0)
        self.assertEqual(snap.position_mono_ns, int(6000.5 * 1e9))

        # 倒计时设为 0：立即开始推进
        self.cfg.update(sync_countdown_seconds=0)
        self.assertTrue(self.pc.start_play())
        self.fake["ns"] = int(7000.5 * 1e9)
        snap = self.pc.snapshot()
        self.assertEqual(snap.countdown_remaining_ms, 0)
        self.assertEqual(snap.position_mono_ns, int(6000.5 * 1e9))

    def test_absolute_offset_input_and_clamp(self):
        rows = [
            _sample_row("abs", "gaming", 5000.0, 80, 0),
            _sample_row("abs", "gaming", 5005.0, 90, 5000),
        ]
        self._mk_session("abs", rows)
        a = self.db.create_sync_anchor("abs", int(5005.0 * 1e9), 1800005005.0,
                                       phase="gaming", session_elapsed_ms=5000)
        self.fake["ns"] = int(5005.0 * 1e9)
        self.pc.set_session("abs")
        self.pc.select_anchor(a["id"])
        self.pc.calibrate()
        self.assertEqual(self.pc.snapshot().bpm, 90)
        # 直接输入 -5 秒：心率位置回到 5 秒前
        self.assertEqual(self.pc.set_offset_ms(-5000), -5000)
        snap = self.pc.snapshot()
        self.assertEqual(snap.offset_ms, -5000)
        self.assertEqual(snap.bpm, 80)
        self.assertEqual(snap.position_mono_ns, int(5000.0 * 1e9))
        # 重复设置同一绝对偏移保持幂等（不是累加）
        self.assertEqual(self.pc.set_offset_ms(-5000), -5000)
        self.assertEqual(self.pc.snapshot().offset_ms, -5000)
        # 超范围自动钳制到 ±10 秒
        self.assertEqual(self.pc.set_offset_ms(999_999), 10000)
        self.assertEqual(self.pc.snapshot().offset_ms, 10000)
        self.assertEqual(self.pc.set_offset_ms(-999_999), -10000)
        self.assertEqual(self.pc.snapshot().offset_ms, -10000)
        self.assertEqual(self.pc.set_offset_ms(0), 0)
        self.assertEqual(self.pc.snapshot().bpm, 90)

    def test_gap_and_invalid_data_show_missing_not_fabricated(self):
        rows = [
            _sample_row("gap", "gaming", 2000.0, 80, 0),
            _sample_row("gap", "gaming", 2010.0, 90, 10000),
        ]
        self._mk_session("gap", rows)
        anchor = self.db.create_sync_anchor("gap", int(2001.0 * 1e9), 1800002001.0,
                                            phase="gaming", session_elapsed_ms=1000)
        self.pc.set_session("gap")
        self.pc.select_anchor(anchor["id"])
        self.fake["ns"] = int(2001.0 * 1e9)
        self.pc.calibrate()
        self.pc.start_play()
        self.fake["ns"] = int(2002.5 * 1e9)  # 最近采样 2.5s 前 < 3s
        snap = self.pc.snapshot()
        self.assertEqual(snap.bpm, 80)
        self.assertFalse(snap.missing)
        self.fake["ns"] = int(2003.3 * 1e9)  # 3.3s > 3s → 数据缺失
        snap = self.pc.snapshot()
        self.assertIsNone(snap.bpm)
        self.assertTrue(snap.missing)
        self.assertIn("数据缺失", snap.missing_reason)

        inv_rows = [_sample_row("inv", "gaming", 3000.0, None, 0, validity="no_signal")]
        self._mk_session("inv", inv_rows)
        a2 = self.db.create_sync_anchor("inv", int(3000.1 * 1e9), 1800003000.1,
                                        phase="gaming", session_elapsed_ms=100)
        self.pc.set_session("inv")
        self.pc.select_anchor(a2["id"])
        self.pc.calibrate()
        snap = self.pc.snapshot()
        self.assertTrue(snap.missing)
        self.assertIsNone(snap.bpm)
        self.assertIn("无有效", snap.missing_reason)

        # 无采样会话
        self.db.create_session("empty", game_name="空", start_time_utc=iso_utc(1800000000.0),
                               start_time_local=iso_local(1800000000.0), start_epoch=1800000000.0)
        a3 = self.db.create_sync_anchor("empty", int(4000.0 * 1e9), 1800004000.0,
                                        phase="gaming", session_elapsed_ms=0)
        self.pc.set_session("empty")
        self.pc.select_anchor(a3["id"])
        self.pc.calibrate()
        snap = self.pc.snapshot()
        self.assertTrue(snap.missing)
        self.assertIn("没有可用", snap.missing_reason)
        self.assertEqual(self.pc.snapshot().state, STATE_CALIBRATED)
        self.assertNotEqual(self.pc.snapshot().state, STATE_IDLE)


class AnchorSoundConfigTests(unittest.TestCase):
    def test_default_anchor_sound_and_config(self):
        from gamepulse.core.audio import DEFAULT_SOUND_FILES, build_default_sounds
        for name in ("anchor.wav", "match_start.wav", "match_end.wav"):
            self.assertIn(name, DEFAULT_SOUND_FILES)
        sounds = build_default_sounds()
        for name in ("anchor.wav", "match_start.wav", "match_end.wav"):
            self.assertIn(name, sounds)
            self.assertGreater(len(sounds[name]), 100)
        # 开始/结束音效必须能明显区分（时长与波形不同）
        self.assertNotEqual(len(sounds["match_start.wav"]), len(sounds["match_end.wav"]))
        self.assertNotEqual(sounds["match_start.wav"][:200].tolist(),
                            sounds["match_end.wav"][:200].tolist())
        tmp = tempfile.mkdtemp(prefix="gp_sync_cfg_", dir=_TMP_ROOT)
        cfg = ConfigStore(Path(tmp) / "config.json")
        self.assertEqual(cfg.data.sync_anchor_hotkey, "f10")
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+f10")
        self.assertTrue(cfg.data.sync_anchor_sound_enabled)
        self.assertEqual(cfg.data.sync_anchor_sound_path, "anchor.wav")
        self.assertAlmostEqual(cfg.data.sync_anchor_volume, 0.8)
        self.assertEqual(cfg.data.sync_countdown_seconds, 5)
        cfg.update(sync_anchor_sound_enabled=False, sync_anchor_sound_path="mark.wav",
                   sync_anchor_volume=0.55, sync_anchor_hotkey="f12", sync_countdown_seconds=3)
        cfg2 = ConfigStore(Path(tmp) / "config.json")
        self.assertFalse(cfg2.data.sync_anchor_sound_enabled)
        self.assertEqual(cfg2.data.sync_anchor_sound_path, "mark.wav")
        self.assertAlmostEqual(cfg2.data.sync_anchor_volume, 0.55)
        self.assertEqual(cfg2.data.sync_anchor_hotkey, "f12")
        self.assertEqual(cfg2.data.sync_countdown_seconds, 3)


class SpecialHotkeyConflictTests(unittest.TestCase):
    def test_special_conflicts(self):
        ets = [
            {"id": 1, "name": "截图", "hotkey": "F11", "enabled": 1},
            {"id": 2, "name": "校准", "hotkey": "ctrl+f11", "enabled": 1},
            {"id": 3, "name": "禁用", "hotkey": "f11", "enabled": 0},
        ]
        msgs = find_special_conflicts(
            ets, {"anchor": "f11", "calibrate": "ctrl+f11"})
        self.assertEqual(len(msgs), 2)
        self.assertTrue(any("截图" in m and "同步锚点" in m for m in msgs))
        self.assertTrue(any("校准" in m and "回放校准" in m for m in msgs))
        self.assertEqual(find_special_conflicts(ets, {"anchor": "f12"}), [])


if __name__ == "__main__":
    unittest.main()
