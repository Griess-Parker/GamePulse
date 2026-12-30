"""默认值/旧配置迁移与中断阈值防抖测试。"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse.core.config import ConfigStore, effective_gap_threshold_ms  # noqa: E402
from gamepulse.core.database import Database  # noqa: E402
from gamepulse.core.engine import RecordEngine  # noqa: E402
from gamepulse.core.protocol import parse_message  # noqa: E402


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


class ConfigDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_cfg_", dir=_TMP_ROOT)
        self.path = Path(self.tmp) / "config.json"

    def test_new_config_defaults(self):
        cfg = ConfigStore(self.path)
        self.assertEqual(cfg.data.baseline_seconds, 120)
        self.assertEqual(cfg.data.recovery_seconds, 120)
        self.assertEqual(cfg.data.sync_anchor_hotkey, "f10")
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+f10")
        self.assertEqual(cfg.data.gap_threshold_ms, 3000)
        self.assertEqual(cfg.data.config_revision, 3)

    def test_old_defaults_are_migrated(self):
        self.path.write_text(json.dumps({
            "baseline_seconds": 180, "recovery_seconds": 180,
            "sync_anchor_hotkey": "f11", "gap_threshold_ms": 1000,
            "expected_interval_ms": 1000,
        }), encoding="utf-8")
        cfg = ConfigStore(self.path)
        self.assertEqual(cfg.data.baseline_seconds, 120)
        self.assertEqual(cfg.data.recovery_seconds, 120)
        self.assertEqual(cfg.data.sync_anchor_hotkey, "f10")
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+f10")
        self.assertEqual(cfg.data.gap_threshold_ms, 3000)
        self.assertEqual(cfg.data.config_revision, 3)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["baseline_seconds"], 120)
        self.assertEqual(saved["recovery_seconds"], 120)
        self.assertEqual(saved["sync_anchor_hotkey"], "f10")
        self.assertEqual(saved["gap_threshold_ms"], 3000)
        self.assertEqual(saved["sync_calibrate_hotkey"], "ctrl+f10")
        self.assertEqual(saved["config_revision"], 3)

    def test_custom_old_values_preserved(self):
        self.path.write_text(json.dumps({
            "baseline_seconds": 60, "recovery_seconds": 90,
            "sync_anchor_hotkey": "f9", "sync_calibrate_hotkey": "ctrl+shift+k",
            "gap_threshold_ms": 5000, "expected_interval_ms": 1000,
        }), encoding="utf-8")
        cfg = ConfigStore(self.path)
        self.assertEqual(cfg.data.baseline_seconds, 60)
        self.assertEqual(cfg.data.recovery_seconds, 90)
        self.assertEqual(cfg.data.sync_anchor_hotkey, "f9")
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+shift+k")
        self.assertEqual(cfg.data.gap_threshold_ms, 5000)
        self.assertEqual(cfg.data.config_revision, 3)

    def test_revision2_calibrate_migrated(self):
        self.path.write_text(json.dumps({
            "config_revision": 2, "baseline_seconds": 120, "recovery_seconds": 120,
            "sync_anchor_hotkey": "f10", "sync_calibrate_hotkey": "ctrl+f11",
            "gap_threshold_ms": 3000,
        }), encoding="utf-8")
        cfg = ConfigStore(self.path)
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+f10")
        self.assertEqual(cfg.data.config_revision, 3)

    def test_new_revision_not_migrated(self):
        self.path.write_text(json.dumps({
            "config_revision": 3, "baseline_seconds": 180, "recovery_seconds": 180,
            "sync_anchor_hotkey": "f11", "sync_calibrate_hotkey": "ctrl+f11",
            "gap_threshold_ms": 1000,
        }), encoding="utf-8")
        cfg = ConfigStore(self.path)
        self.assertEqual(cfg.data.baseline_seconds, 180)
        self.assertEqual(cfg.data.sync_anchor_hotkey, "f11")
        self.assertEqual(cfg.data.sync_calibrate_hotkey, "ctrl+f11")
        self.assertEqual(cfg.data.gap_threshold_ms, 1000)

    def test_effective_gap_threshold_floor(self):
        f = lambda gap, exp: effective_gap_threshold_ms(
            SimpleNamespace(gap_threshold_ms=gap, expected_interval_ms=exp))
        self.assertEqual(f(1000, 1000), 2000)
        self.assertEqual(f(3000, 1000), 3000)
        self.assertEqual(f(1000, 1500), 3000)
        self.assertEqual(f(5000, 500), 5000)
        # 缺损字段时使用保守默认
        self.assertEqual(effective_gap_threshold_ms(SimpleNamespace()), 2000)


class EngineGapThresholdTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_gap_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"),
                           backup_dir=Path(self.tmp) / "backups")
        self.cfg = ConfigStore(Path(self.tmp) / "config.json")
        self.cfg.data.gap_threshold_ms = 1000
        self.cfg.data.expected_interval_ms = 1000
        self.audio = FakeAudio()
        self.engine = RecordEngine(self.db, self.cfg, self.audio)
        self.engine.start()

    def tearDown(self):
        try:
            self.engine.stop()
        except Exception:  # noqa: BLE001
            pass
        self.db.close()

    def test_ble_jitter_not_treated_as_gap(self):
        prof = self.db.get_default_profile()
        res = self.engine.start_session(prof, [], game_mode="测试", baseline_seconds=0,
                                        recovery_seconds=0)
        self.assertTrue(res.get("ok"), res)
        sid = res["session_id"]
        self.assertTrue(wait_until(lambda: self.engine.snapshot().phase == "gaming"))
        msg = parse_message('{"heart_rate": 80, "connected": true, "status": "connected"}')
        t0 = time.monotonic()
        e0 = time.time()
        # 配置阈值 1000ms，但实际生效下限 2000ms：1.02s / 1.14s 的采样抖动不应记为中断
        for i, off in enumerate((0.0, 1.02, 2.16)):
            self.engine.post_ws_message(msg, t0 + off, e0 + off)
        self.assertTrue(wait_until(lambda: self.engine.snapshot().valid_count >= 3))
        time.sleep(0.15)
        self.assertEqual(self.db.list_gaps(sid), [])
        # 2.84s 的真实中断仍应被记录
        self.engine.post_ws_message(msg, t0 + 5.0, e0 + 5.0)
        self.assertTrue(wait_until(lambda: self.engine.snapshot().valid_count >= 4))
        gaps = self.db.list_gaps(sid)
        self.assertEqual(len(gaps), 1, gaps)
        self.assertGreaterEqual(gaps[0]["duration_ms"], 2500)


if __name__ == "__main__":
    unittest.main()
