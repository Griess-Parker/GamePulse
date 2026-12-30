"""对局（Match）引擎逻辑测试：开始/结束、绑定事件、自动结束、会话结束保护、恢复与锚点归属。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse.core.config import ConfigStore  # noqa: E402
from gamepulse.core.database import Database  # noqa: E402
from gamepulse.core.engine import RecordEngine, fire_bound_event, fire_event  # noqa: E402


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


class MatchEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_match_eng_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"),
                           backup_dir=Path(self.tmp) / "backups")
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.audio = FakeAudio()
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()
        self.extra_engines = []

    def tearDown(self):
        for e in self.extra_engines:
            try:
                e.stop()
            except Exception:  # noqa: BLE001
                pass
        self.engine.stop()
        self.db.close()

    def _start(self, baseline=0, recovery=0):
        prof = self.db.get_default_profile()
        return self.engine.start_session(prof, [], game_mode="测试模式", baseline_seconds=baseline,
                                         recovery_seconds=recovery)

    def _bound(self, func, name):
        et = dict(self.db.list_event_types(self.db.get_default_profile()["id"])[0])
        et["name"] = name
        et["bind_function"] = func
        et["sound_enabled"] = 1
        et["sound_path"] = "anchor.wav"
        return et

    def test_bound_start_end_events_and_auto_end_previous(self):
        res = self._start()
        self.assertTrue(res.get("ok"), res)
        sid = res["session_id"]
        start_et = self._bound("match_start", "对局开始")
        end_et = self._bound("match_end", "对局结束")
        normal_et = dict(self.db.list_event_types(self.db.get_default_profile()["id"])[0])
        normal_et["name"] = "高光时刻"
        normal_et["bind_function"] = ""

        # 绑定「开始对局」：创建对局 + 记录事件（属于新对局）
        fire_bound_event(self.engine, self.audio, start_et, "hotkey")
        self.assertTrue(wait_until(lambda: self.engine.snapshot().active_match is not None))
        snap = self.engine.snapshot()
        m1 = snap.active_match
        self.assertEqual(m1["match_no"], 1)
        self.assertEqual(m1["game_name"], "全局默认配置")
        self.assertEqual(m1["game_mode"], "测试模式")
        self.assertEqual(m1["status"], "active")
        self.assertGreaterEqual(snap.active_match_elapsed_ms, 0)
        evs = self.db.list_events(sid)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["event_name_snapshot"], "对局开始")
        self.assertEqual(evs[0]["match_id"], m1["id"])
        self.assertEqual(evs[0]["source"], "hotkey")
        self.assertTrue(wait_until(lambda: self.db.get_event(evs[0]["id"])["sound_played"] == 1))

        # 对局期间的普通事件自动归属当前对局
        fire_event(self.engine, self.audio, normal_et, "manual")
        self.assertTrue(wait_until(lambda: len(self.db.list_events(sid)) == 2))
        normal_ev = [e for e in self.db.list_events(sid) if e["event_name_snapshot"] == "高光时刻"][0]
        self.assertEqual(normal_ev["match_id"], m1["id"])

        # 再次开始对局：自动结束上一场并开始新一场，不静默覆盖
        fire_bound_event(self.engine, self.audio, start_et, "hotkey")
        self.assertTrue(wait_until(lambda: len(self.db.list_matches(sid)) == 2))
        self.assertTrue(wait_until(
            lambda: (self.engine.snapshot().active_match or {}).get("match_no") == 2))
        done1 = self.db.get_match(m1["id"])
        self.assertEqual(done1["status"], "completed")
        self.assertIsNotNone(done1["end_epoch"])
        self.assertIsNotNone(done1["end_mono_ns"])
        m2 = self.db.get_active_match(sid)
        self.assertEqual(m2["match_no"], 2)
        self.assertIn("自动结束上一场", self.engine.snapshot().message)
        evs = self.db.list_events(sid)
        self.assertEqual(len(evs), 3)
        second_start_ev = [e for e in evs if e["match_id"] == m2["id"]][0]
        self.assertEqual(second_start_ev["event_name_snapshot"], "对局开始")

        # 绑定「结束对局」：结束当前对局 + 记录事件（属于被结束的对局）
        fire_bound_event(self.engine, self.audio, end_et, "hotkey")
        self.assertTrue(wait_until(lambda: self.engine.snapshot().active_match is None))
        done2 = self.db.get_match(m2["id"])
        self.assertEqual(done2["status"], "completed")
        self.assertIsNotNone(done2["end_epoch"])
        evs = self.db.list_events(sid)
        self.assertEqual(len(evs), 4)
        end_ev = [e for e in evs if e["event_name_snapshot"] == "对局结束"][0]
        self.assertEqual(end_ev["match_id"], m2["id"])

        # 没有进行中对局时按结束：不执行操作、不产生事件
        fire_bound_event(self.engine, self.audio, end_et, "hotkey")
        self.assertTrue(wait_until(lambda: "没有进行中的对局" in self.engine.snapshot().message))
        self.assertEqual(len(self.db.list_events(sid)), 4)

        # 界面按钮路径（无绑定事件）：只操作对局，不产生事件
        r = self.engine.start_match()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["match"]["match_no"], 3)
        self.assertIsNotNone(self.engine.snapshot().active_match)
        r2 = self.engine.end_match()
        self.assertTrue(r2.get("ok"), r2)
        self.assertIsNone(self.engine.snapshot().active_match)
        self.assertEqual(self.db.get_match(r["match"]["id"])["status"], "completed")
        self.assertEqual(len(self.db.list_events(sid)), 4)

    def test_only_gaming_and_end_session_active_match_guard(self):
        res = self._start(baseline=180)
        self.assertTrue(res.get("ok"))
        sid = res["session_id"]
        start_et = self._bound("match_start", "对局开始")
        # 基线阶段不允许开始对局（也不记录事件）
        r = self.engine.start_match()
        self.assertFalse(r.get("ok"))
        self.assertIn("游戏记录", r.get("error", ""))
        fire_bound_event(self.engine, self.audio, start_et, "hotkey")
        self.assertTrue(wait_until(lambda: "只有游戏记录中阶段" in self.engine.snapshot().message))
        self.assertEqual(self.db.list_matches(sid), [])
        self.assertEqual(self.db.list_events(sid), [])

        self.assertTrue(self.engine.skip_baseline().get("ok"))
        self.assertTrue(self.engine.start_match().get("ok"))
        active = self.engine.snapshot().active_match
        self.assertIsNotNone(active)

        # 结束会话时有进行中对局：未确认自动结束则拒绝并返回 code
        r = self.engine.end_session(False, 0)
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "active_match")
        self.assertEqual(r["active_match"]["id"], active["id"])
        self.assertEqual(self.db.get_match(active["id"])["status"], "active")

        # 先结束对局，再结束会话成功
        self.assertTrue(self.engine.end_match().get("ok"))
        r = self.engine.end_session(False, 0)
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r.get("phase"), "idle")
        self.assertEqual(self.db.get_match(active["id"])["status"], "completed")

        # 自动结束并继续：一次调用结束对局并结束会话
        res2 = self.engine.start_session(self.db.get_default_profile(), [], game_mode="自动",
                                         baseline_seconds=0, recovery_seconds=0)
        sid2 = res2["session_id"]
        self.assertTrue(self.engine.start_match().get("ok"))
        m = self.engine.snapshot().active_match
        r = self.engine.end_session(False, 0, auto_end_active_match=True)
        self.assertTrue(r.get("ok"), r)
        done = self.db.get_match(m["id"])
        self.assertEqual(done["status"], "completed")
        self.assertIsNotNone(done["end_epoch"])
        self.assertIsNone(self.engine.snapshot().active_match)
        self.assertEqual(self.db.get_session(sid2)["status"], "completed")

    def test_recovery_keeps_active_match_and_finalize_closes_it(self):
        res = self._start()
        sid = res["session_id"]
        self.assertTrue(self.engine.start_match().get("ok"))
        mid = self.engine.snapshot().active_match["id"]
        self.engine.stop()  # 模拟异常退出：会话与对局均保留在数据库

        a = self.audio
        eng2 = RecordEngine(self.db, self.cfg, a)
        self.extra_engines.append(eng2)
        eng2.start()
        r = eng2.recover_session(sid, "resume")
        self.assertTrue(r.get("ok"), r)
        snap = eng2.snapshot()
        self.assertEqual(snap.phase, "paused")
        self.assertIsNotNone(snap.active_match)
        self.assertEqual(snap.active_match["id"], mid)
        self.assertTrue(eng2.resume().get("ok"))
        r = eng2.end_match()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(self.db.get_match(mid)["status"], "completed")
        eng2.stop()

        # finalize 异常中断：未结束对局自动截到会话末尾
        self.engine = RecordEngine(self.db, self.cfg, a)
        self.extra_engines.append(self.engine)
        self.engine.start()
        res2 = self.engine.start_session(self.db.get_default_profile(), [], game_mode="异常",
                                         baseline_seconds=0, recovery_seconds=0)
        sid2 = res2["session_id"]
        self.assertTrue(self.engine.start_match().get("ok"))
        mid2 = self.engine.snapshot().active_match["id"]
        self.engine.stop()
        eng3 = RecordEngine(self.db, self.cfg, a)
        self.extra_engines.append(eng3)
        eng3.start()
        r = eng3.recover_session(sid2, "finalize")
        self.assertTrue(r.get("ok"), r)
        done = self.db.get_match(mid2)
        self.assertEqual(done["status"], "completed")
        self.assertIsNotNone(done["end_epoch"])
        self.assertEqual(self.db.get_session(sid2)["status"], "interrupted")
        eng3.stop()

    def test_anchor_requires_active_match_and_numbering_per_match(self):
        res = self._start()
        sid = res["session_id"]
        self.engine.post_anchor_request(time.monotonic_ns(), time.time())
        self.assertTrue(wait_until(lambda: "没有进行中的对局" in self.engine.snapshot().message))
        self.assertEqual(self.db.list_sync_anchors(sid), [])

        self.assertTrue(self.engine.start_match().get("ok"))
        m1 = self.engine.snapshot().active_match["id"]
        for _ in range(2):
            self.engine.post_anchor_request(time.monotonic_ns(), time.time())
        self.assertTrue(wait_until(lambda: len(self.db.list_sync_anchors_for_match(m1)) == 2))
        a1 = self.db.list_sync_anchors_for_match(m1)
        self.assertEqual([a["anchor_no"] for a in a1], [1, 2])
        self.assertTrue(all(a["match_id"] == m1 for a in a1))

        self.assertTrue(self.engine.start_match().get("ok"))  # 自动结束 m1 并开始 m2
        m2 = self.engine.snapshot().active_match["id"]
        self.assertNotEqual(m1, m2)
        self.engine.post_anchor_request(time.monotonic_ns(), time.time())
        self.assertTrue(wait_until(lambda: len(self.db.list_sync_anchors_for_match(m2)) == 1))
        a2 = self.db.list_sync_anchors_for_match(m2)
        self.assertEqual(a2[0]["anchor_no"], 1)  # 对局内编号独立
        self.assertEqual(a2[0]["match_id"], m2)
        self.assertEqual(len(self.db.list_sync_anchors_for_match(m1)), 2)


if __name__ == "__main__":
    unittest.main()
