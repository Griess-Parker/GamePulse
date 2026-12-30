"""Match（独立对局）数据结构、v2→v3 迁移与兼容性测试。"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP_ROOT = os.path.join(_ROOT, ".cache", "test_tmp")
os.makedirs(_TMP_ROOT, exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse.core.database import Database, iso_local, iso_utc  # noqa: E402

V2_SCHEMA = """
CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO schema_meta(key,value) VALUES('schema_version','2');
CREATE TABLE game_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT, game_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '', game_mode TEXT NOT NULL DEFAULT '',
    is_default INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE event_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_profile_id INTEGER NOT NULL REFERENCES game_profiles(id) ON DELETE CASCADE,
    name TEXT NOT NULL, hotkey TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
    sound_enabled INTEGER NOT NULL DEFAULT 1, sound_path TEXT NOT NULL DEFAULT '',
    volume REAL NOT NULL DEFAULT 0.8, color TEXT NOT NULL DEFAULT '#4FC3F7',
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, game_profile_id INTEGER, game_name TEXT NOT NULL DEFAULT '',
    game_mode TEXT NOT NULL DEFAULT '', start_time_utc TEXT NOT NULL DEFAULT '',
    start_time_local TEXT NOT NULL DEFAULT '', start_epoch REAL, end_time_utc TEXT,
    end_time_local TEXT, end_epoch REAL, duration_ms INTEGER NOT NULL DEFAULT 0,
    average_bpm REAL, max_bpm INTEGER, min_bpm INTEGER, valid_points INTEGER NOT NULL DEFAULT 0,
    event_count INTEGER NOT NULL DEFAULT 0, integrity_status TEXT NOT NULL DEFAULT 'complete',
    missing_ratio REAL NOT NULL DEFAULT 0, median_interval_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'recording', notes TEXT NOT NULL DEFAULT '',
    profile_snapshot TEXT NOT NULL DEFAULT '{}',
    baseline_avg REAL, baseline_min INTEGER, baseline_max INTEGER,
    baseline_points INTEGER NOT NULL DEFAULT 0, baseline_duration_ms INTEGER NOT NULL DEFAULT 0,
    end_bpm INTEGER, recovery_avg REAL, recovery_end_bpm INTEGER,
    recovery_duration_ms INTEGER NOT NULL DEFAULT 0, recovery_points INTEGER NOT NULL DEFAULT 0,
    video_path TEXT NOT NULL DEFAULT '', video_start_utc TEXT NOT NULL DEFAULT '',
    video_offset_ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE heart_rate_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    phase TEXT NOT NULL, timestamp_utc TEXT NOT NULL, timestamp_local TEXT NOT NULL,
    timestamp_epoch REAL NOT NULL, elapsed_ms INTEGER, bpm INTEGER,
    raw_payload TEXT NOT NULL DEFAULT '', validity TEXT NOT NULL, recv_mono REAL
);
CREATE TABLE events (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_type_id INTEGER, event_name_snapshot TEXT NOT NULL,
    color_snapshot TEXT NOT NULL DEFAULT '#4FC3F7', timestamp_utc TEXT NOT NULL,
    timestamp_epoch REAL NOT NULL, elapsed_ms INTEGER, phase TEXT NOT NULL DEFAULT 'gaming',
    heart_rate INTEGER, sound_played INTEGER NOT NULL DEFAULT 0, sound_play_timestamp TEXT,
    sound_play_mono REAL, notes TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'hotkey',
    created_at TEXT NOT NULL
);
CREATE TABLE sync_anchors (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    anchor_no INTEGER NOT NULL, phase TEXT NOT NULL DEFAULT '', session_elapsed_ms INTEGER,
    monotonic_ns INTEGER NOT NULL, wall_clock_epoch REAL NOT NULL,
    wall_clock_timestamp TEXT NOT NULL DEFAULT '', used_for_sync INTEGER NOT NULL DEFAULT 0,
    use_count INTEGER NOT NULL DEFAULT 0, last_used_at TEXT, note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def _seed_v2(path: str) -> None:
    c = sqlite3.connect(path)
    c.executescript(V2_SCHEMA)
    now = "2026-12-30T10:00:00.000Z"
    c.execute("INSERT INTO game_profiles(id,game_name,created_at,updated_at) VALUES(1,'旧游戏',?,?)",
              (now, now))
    c.execute("INSERT INTO event_types(id,game_profile_id,name,hotkey,enabled,color,sort_order) "
              "VALUES(1,1,'对局开始','f1',1,'#FF5252',0)")
    c.execute("INSERT INTO sessions(id,game_profile_id,game_name,start_epoch,start_time_utc,"
              "start_time_local,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
              ("old-s1", 1, "旧游戏", 1800000000.0, iso_utc(1800000000.0),
               iso_local(1800000000.0), "completed", now, now))
    c.execute("INSERT INTO heart_rate_samples(session_id,phase,timestamp_utc,timestamp_local,"
              "timestamp_epoch,elapsed_ms,bpm,raw_payload,validity,recv_mono) "
              "VALUES(?,?,?,?,?,?,?,?,?,?)",
              ("old-s1", "gaming", iso_utc(1800000001.0), iso_local(1800000001.0),
               1800000001.0, 1000, 88, "{}", "valid", 100.0))
    c.execute("INSERT INTO events(id,session_id,event_name_snapshot,color_snapshot,timestamp_utc,"
              "timestamp_epoch,elapsed_ms,phase,source,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
              ("old-e1", "old-s1", "击杀", "#FF5252", iso_utc(1800000001.0), 1800000001.0,
               1000, "gaming", "hotkey", now))
    c.execute("INSERT INTO sync_anchors(id,session_id,anchor_no,phase,session_elapsed_ms,"
              "monotonic_ns,wall_clock_epoch,wall_clock_timestamp,created_at) "
              "VALUES(?,?,?,?,?,?,?,?,?)",
              ("old-a1", "old-s1", 1, "gaming", 1000, 100000000000, 1800000001.0, now, now))
    c.commit()
    c.close()


class MigrationV2ToV3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_match_mig_", dir=_TMP_ROOT)
        self.path = os.path.join(self.tmp, "gamepulse.db")
        self.bdir = Path(self.tmp) / "backups"
        _seed_v2(self.path)

    def test_backup_and_migration_preserve_old_data(self):
        db = Database(self.path, backup_dir=self.bdir)
        try:
            self.assertIsNotNone(db.last_migration_backup)
            backup = Path(db.last_migration_backup)
            self.assertTrue(backup.exists())
            self.assertEqual(backup.parent, self.bdir)
            # 备份文件保留升级前结构与数据
            bc = sqlite3.connect(str(backup))
            self.assertEqual(bc.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0], "2")
            self.assertEqual(bc.execute("SELECT COUNT(*) FROM heart_rate_samples").fetchone()[0], 1)
            bc.close()

            with db.reading() as c:
                self.assertEqual(c.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0], "3")
                self.assertIsNotNone(c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='matches'").fetchone())
                et_cols = {r[1] for r in c.execute("PRAGMA table_info(event_types)")}
                ev_cols = {r[1] for r in c.execute("PRAGMA table_info(events)")}
                an_cols = {r[1] for r in c.execute("PRAGMA table_info(sync_anchors)")}
                se_cols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
            self.assertIn("bind_function", et_cols)
            self.assertIn("match_id", ev_cols)
            self.assertIn("match_id", an_cols)
            self.assertIn("start_mono_ns", se_cols)

            ets = db.list_event_types(1)
            self.assertEqual(ets[0]["name"], "对局开始")
            self.assertEqual(ets[0]["bind_function"], "")
            ev = db.get_event("old-e1")
            self.assertEqual(ev["event_name_snapshot"], "击杀")
            self.assertIsNone(ev["match_id"])
            an = db.get_sync_anchor("old-a1")
            self.assertIsNone(an["match_id"])
            self.assertEqual(len(db.get_samples("old-s1")), 1)
            self.assertEqual(db.list_matches("old-s1"), [])
            sess = db.get_session("old-s1")
            self.assertEqual(sess["game_name"], "旧游戏")
            self.assertIsNone(sess["start_mono_ns"])
        finally:
            db.close()

    def test_migration_idempotent_no_extra_backup(self):
        db = Database(self.path, backup_dir=self.bdir)
        n1 = len(list(self.bdir.glob("*.db")))
        db.close()
        db2 = Database(self.path, backup_dir=self.bdir)
        try:
            n2 = len(list(self.bdir.glob("*.db")))
            self.assertEqual(n1, 1)
            self.assertEqual(n2, 1)
            self.assertIsNone(db2.last_migration_backup)
        finally:
            db2.close()


class MatchDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gp_match_db_", dir=_TMP_ROOT)
        self.db = Database(os.path.join(self.tmp, "gamepulse.db"), backup_dir=Path(self.tmp) / "backups")

    def tearDown(self):
        self.db.close()

    def _mk_session(self, sid="s1", game="测试游戏"):
        self.db.create_session(sid, game_name=game, start_time_utc=iso_utc(1800000000.0),
                               start_time_local=iso_local(1800000000.0),
                               start_epoch=1800000000.0, start_mono_ns=123456789)
        epoch = 1800000001.0
        self.db.insert_samples([(sid, "gaming", iso_utc(epoch), iso_local(epoch), epoch,
                                 1000, 88, "{}", "valid", 100.0)])
        return sid

    def test_session_start_mono_and_match_crud(self):
        self._mk_session("s1")
        sess = self.db.get_session("s1")
        self.assertEqual(sess["start_mono_ns"], 123456789)
        prof = self.db.get_default_profile()
        m1 = self.db.create_match("s1", 1800001000.0, game_profile_id=prof["id"], game_name="测试游戏",
                                  game_mode="排位", start_elapsed_ms=0, start_mono_ns=111)
        self.assertEqual(m1["match_no"], 1)
        self.assertEqual(m1["status"], "active")
        self.assertEqual(m1["note"], "")
        self.assertEqual(m1["game_profile_id"], prof["id"])
        self.assertEqual(m1["game_name"], "测试游戏")
        self.assertEqual(m1["game_mode"], "排位")
        self.assertEqual(m1["start_mono_ns"], 111)
        self.assertTrue(m1["start_utc"])
        self.assertTrue(m1["start_local"])
        self.assertEqual(self.db.get_active_match("s1")["id"], m1["id"])

        self.db.end_match(m1["id"], 1800001090.0, end_elapsed_ms=90000, end_mono_ns=222)
        done = self.db.get_match(m1["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["end_epoch"], 1800001090.0)
        self.assertEqual(done["end_mono_ns"], 222)
        self.assertTrue(done["end_utc"])
        self.assertIsNone(self.db.get_active_match("s1"))

        m2 = self.db.create_match("s1", 1800001200.0, game_name="测试游戏", start_elapsed_ms=200000,
                                  start_mono_ns=333)
        self.assertEqual(m2["match_no"], 2)
        self.assertEqual(self.db.get_active_match("s1")["id"], m2["id"])
        self.db.update_match(m2["id"], note="翻盘局")
        self.assertEqual(self.db.get_match(m2["id"])["note"], "翻盘局")
        self.assertEqual([m["match_no"] for m in self.db.list_matches_asc("s1")], [1, 2])
        self.assertEqual(self.db.list_matches("s1")[0]["id"], m2["id"])

        # 不同会话编号独立
        self._mk_session("s2", "另一游戏")
        m3 = self.db.create_match("s2", 1800001300.0, game_name="另一游戏")
        self.assertEqual(m3["match_no"], 1)
        self.assertEqual(len(self.db.list_matches()), 3)

    def test_match_id_on_events_anchors_and_delete_policies(self):
        self._mk_session("s1")
        m1 = self.db.create_match("s1", 1800001000.0, game_name="测试游戏")
        self.db.insert_event({
            "id": "e1", "session_id": "s1", "match_id": m1["id"], "event_name_snapshot": "击杀",
            "color_snapshot": "#FF5252", "timestamp_utc": iso_utc(1800001001.0),
            "timestamp_epoch": 1800001001.0, "elapsed_ms": 1000, "phase": "gaming",
            "heart_rate": 99, "source": "hotkey", "created_at": iso_utc(1800001001.0)})
        a1 = self.db.create_sync_anchor("s1", int(1001.0 * 1e9), 1800001001.0, phase="gaming",
                                        session_elapsed_ms=1000, match_id=m1["id"])
        self.assertEqual(a1["match_id"], m1["id"])
        self.assertEqual(len(self.db.list_sync_anchors_for_match(m1["id"])), 1)
        self.assertEqual(self.db.get_event("e1")["match_id"], m1["id"])
        self.db.update_event("e1", match_id=None)
        self.assertIsNone(self.db.get_event("e1")["match_id"])
        self.db.update_event("e1", match_id=m1["id"])

        # 删除对局：事件/锚点保留并解除关联，不删会话与采样
        self.db.delete_match(m1["id"])
        self.assertIsNone(self.db.get_match(m1["id"]))
        ev = self.db.get_event("e1")
        self.assertIsNotNone(ev)
        self.assertIsNone(ev["match_id"])
        an = self.db.get_sync_anchor(a1["id"])
        self.assertIsNotNone(an)
        self.assertIsNone(an["match_id"])
        self.assertEqual(len(self.db.list_sync_anchors_for_match(m1["id"])), 0)
        self.assertEqual(len(self.db.get_samples("s1")), 1)
        self.assertIsNotNone(self.db.get_session("s1"))

        # 删除会话：级联删除对局、事件、锚点、采样
        m2 = self.db.create_match("s1", 1800002000.0, game_name="测试游戏")
        self.db.delete_session("s1")
        self.assertIsNone(self.db.get_match(m2["id"]))
        self.assertIsNone(self.db.get_event("e1"))
        self.assertIsNone(self.db.get_sync_anchor(a1["id"]))
        self.assertEqual(self.db.get_samples("s1"), [])
        self.assertEqual(self.db.list_matches("s1"), [])

    def test_event_type_bind_function_and_profile_copy_export_import(self):
        prof = self.db.get_default_profile()
        eid = self.db.list_event_types(prof["id"])[0]["id"]
        self.db.update_event_type(eid, bind_function="match_start")
        self.assertEqual(self.db.get_event_type(eid)["bind_function"], "match_start")
        new_id = self.db.create_event_type(prof["id"], name="结束对局", hotkey="f2",
                                           bind_function="match_end")
        self.assertEqual(self.db.get_event_type(new_id)["bind_function"], "match_end")

        exported = self.db.export_profile(prof["id"])
        self.assertEqual(exported["event_types"][0]["bind_function"], "match_start")
        copy_pid = self.db.copy_profile(prof["id"], "复制配置")
        copy_ets = self.db.list_event_types(copy_pid)
        self.assertEqual(copy_ets[0]["bind_function"], "match_start")
        self.assertEqual(copy_ets[-1]["bind_function"], "match_end")
        imported_pid = self.db.import_profile(exported)
        imported = self.db.list_event_types(imported_pid)
        self.assertEqual(imported[0]["bind_function"], "match_start")
        # 兼容旧导出（没有 bind_function 字段）
        exported["event_types"][0].pop("bind_function", None)
        old_import_pid = self.db.import_profile(exported)
        self.assertEqual(self.db.list_event_types(old_import_pid)[0]["bind_function"], "")


if __name__ == "__main__":
    unittest.main()
