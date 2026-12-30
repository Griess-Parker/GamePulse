"""SQLite 持久化层。

- WAL 模式 + 外键约束
- 写入由单个连接 + 锁保护（采集线程每 0.5 秒批量提交事务）
- 读取使用独立的只读连接，避免阻塞采集写入
- 原始采样行只增不改（事件修改不会触碰 heart_rate_samples）
"""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .. import paths

log = logging.getLogger(__name__)

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS game_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    game_mode TEXT NOT NULL DEFAULT '',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_profile_id INTEGER NOT NULL REFERENCES game_profiles(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    hotkey TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    sound_enabled INTEGER NOT NULL DEFAULT 1,
    sound_path TEXT NOT NULL DEFAULT '',
    volume REAL NOT NULL DEFAULT 0.8,
    color TEXT NOT NULL DEFAULT '#4FC3F7',
    sort_order INTEGER NOT NULL DEFAULT 0,
    bind_function TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    game_profile_id INTEGER,
    game_name TEXT NOT NULL DEFAULT '',
    game_mode TEXT NOT NULL DEFAULT '',
    start_time_utc TEXT NOT NULL DEFAULT '',
    start_time_local TEXT NOT NULL DEFAULT '',
    start_epoch REAL,
    start_mono_ns INTEGER,
    end_time_utc TEXT,
    end_time_local TEXT,
    end_epoch REAL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    average_bpm REAL,
    max_bpm INTEGER,
    min_bpm INTEGER,
    valid_points INTEGER NOT NULL DEFAULT 0,
    event_count INTEGER NOT NULL DEFAULT 0,
    integrity_status TEXT NOT NULL DEFAULT 'complete',
    missing_ratio REAL NOT NULL DEFAULT 0,
    median_interval_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'recording',
    notes TEXT NOT NULL DEFAULT '',
    profile_snapshot TEXT NOT NULL DEFAULT '{}',
    -- 基线 / 恢复统计
    baseline_avg REAL, baseline_min INTEGER, baseline_max INTEGER,
    baseline_points INTEGER NOT NULL DEFAULT 0, baseline_duration_ms INTEGER NOT NULL DEFAULT 0,
    end_bpm INTEGER,
    recovery_avg REAL, recovery_end_bpm INTEGER,
    recovery_duration_ms INTEGER NOT NULL DEFAULT 0, recovery_points INTEGER NOT NULL DEFAULT 0,
    -- 录像同步预留字段
    video_path TEXT NOT NULL DEFAULT '',
    video_start_utc TEXT NOT NULL DEFAULT '',
    video_offset_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_start ON sessions(start_epoch DESC);

-- 游戏对局（Match）：归属于一个记录会话，引用原始采样而不复制数据
CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    match_no INTEGER NOT NULL,
    game_profile_id INTEGER,
    game_name TEXT NOT NULL DEFAULT '',
    game_mode TEXT NOT NULL DEFAULT '',
    start_epoch REAL NOT NULL,
    start_utc TEXT NOT NULL DEFAULT '',
    start_local TEXT NOT NULL DEFAULT '',
    start_elapsed_ms INTEGER,
    start_mono_ns INTEGER,
    end_epoch REAL,
    end_utc TEXT,
    end_local TEXT,
    end_elapsed_ms INTEGER,
    end_mono_ns INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recording_phases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    phase TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    end_utc TEXT,
    start_epoch REAL NOT NULL,
    end_epoch REAL,
    start_elapsed_ms INTEGER,
    end_elapsed_ms INTEGER,
    duration_ms INTEGER,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_phases_session ON recording_phases(session_id, start_epoch);

CREATE TABLE IF NOT EXISTS heart_rate_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    phase TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    timestamp_local TEXT NOT NULL,
    timestamp_epoch REAL NOT NULL,
    elapsed_ms INTEGER,
    bpm INTEGER,
    raw_payload TEXT NOT NULL DEFAULT '',
    validity TEXT NOT NULL,
    recv_mono REAL
);
CREATE INDEX IF NOT EXISTS idx_samples_session ON heart_rate_samples(session_id, phase, elapsed_ms);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    match_id TEXT REFERENCES matches(id) ON DELETE SET NULL,
    event_type_id INTEGER,
    event_name_snapshot TEXT NOT NULL,
    color_snapshot TEXT NOT NULL DEFAULT '#4FC3F7',
    timestamp_utc TEXT NOT NULL,
    timestamp_epoch REAL NOT NULL,
    elapsed_ms INTEGER,
    phase TEXT NOT NULL DEFAULT 'gaming',
    heart_rate INTEGER,
    sound_played INTEGER NOT NULL DEFAULT 0,
    sound_play_timestamp TEXT,
    sound_play_mono REAL,
    notes TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'hotkey',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, elapsed_ms);

CREATE TABLE IF NOT EXISTS data_gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    phase TEXT NOT NULL,
    start_epoch REAL NOT NULL,
    end_epoch REAL NOT NULL,
    start_local TEXT NOT NULL,
    end_local TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS connection_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_utc TEXT NOT NULL,
    epoch REAL NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);

-- 录像同步锚点（与 Steam 时间轴标记对应；不改动 heart_rate_samples）
CREATE TABLE IF NOT EXISTS sync_anchors (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    match_id TEXT REFERENCES matches(id) ON DELETE SET NULL,
    anchor_no INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT '',
    session_elapsed_ms INTEGER,
    monotonic_ns INTEGER NOT NULL,
    wall_clock_epoch REAL NOT NULL,
    wall_clock_timestamp TEXT NOT NULL DEFAULT '',
    used_for_sync INTEGER NOT NULL DEFAULT 0,
    use_count INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_anchors_session ON sync_anchors(session_id, anchor_no);
"""

DEFAULT_PROFILE_NAME = "全局默认配置"

# 默认事件模板（新增游戏配置时使用：F1 开始对局 / F2 结束对局，带专用音效）
DEFAULT_EVENTS = [
    # name, hotkey, sound file, volume, color, bind_function
    ("对局开始", "f1", "match_start.wav", 0.8, "#FF5252", "match_start"),
    ("对局结束", "f2", "match_end.wav", 0.8, "#B0BEC5", "match_end"),
]


def iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        f"{int((epoch % 1) * 1000):03d}Z"


def iso_local(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="milliseconds")


def now_iso() -> str:
    return iso_utc(time.time())


class Database:
    def __init__(self, path=None, backup_dir=None):
        self.path = str(path or paths.DB_PATH)
        self.backup_dir = Path(backup_dir) if backup_dir else paths.BACKUP_DIR
        self.last_migration_backup: Optional[str] = None
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=10000")
        with self._lock:
            old_version = self._detect_schema_version()
            if old_version is not None and old_version < SCHEMA_VERSION:
                # 升级前先做完整 SQLite 备份，失败则中止升级以保护旧数据
                self._backup_before_migration(old_version)
            self._conn.executescript(SCHEMA)
            self._migrate_schema()
            self._conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),))
            self._conn.commit()
        self._seed_defaults()

    # ---------- 数据库升级 ----------
    def _detect_schema_version(self) -> Optional[int]:
        """返回已有数据库的 schema_version；全新数据库返回 None。"""
        try:
            row = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
            if row is None:
                return None
            r = self._conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
            if r is None:
                return 1
            return int(str(r[0]))
        except Exception:  # noqa: BLE001
            return 1

    def _backup_before_migration(self, old_version: int) -> None:
        self._conn.commit()
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        dest = self.backup_dir / (
            f"gamepulse_pre_v{SCHEMA_VERSION}_{time.strftime('%Y%m%d_%H%M%S')}.db")
        try:
            dst = sqlite3.connect(str(dest))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()
        except Exception:
            log.exception("pre-migration backup failed: %s", dest)
            raise
        self.last_migration_backup = str(dest)
        log.info("database schema %s -> %s: backup saved to %s",
                 old_version, SCHEMA_VERSION, dest)

    def _table_columns(self, table: str) -> set[str]:
        return {str(r[1]) for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _migrate_schema(self) -> None:
        """幂等补齐新增列与索引；只加不删，不改动已有采样数据。"""
        additions = [
            ("event_types", "bind_function", "TEXT NOT NULL DEFAULT ''"),
            ("sessions", "start_mono_ns", "INTEGER"),
            ("events", "match_id", "TEXT REFERENCES matches(id) ON DELETE SET NULL"),
            ("sync_anchors", "match_id", "TEXT REFERENCES matches(id) ON DELETE SET NULL"),
        ]
        for table, col, ddl in additions:
            cols = self._table_columns(table)
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                log.info("schema migrate: added %s.%s", table, col)
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_matches_session ON matches(session_id, match_no)")
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_no ON matches(session_id, match_no)")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_match ON events(match_id, timestamp_epoch)")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_anchors_match ON sync_anchors(match_id, anchor_no)")
        self._conn.commit()

    # ---------- 基础连接 ----------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _read(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        return c

    @contextmanager
    def reading(self):
        c = self._read()
        try:
            yield c
        finally:
            c.close()

    def execute(self, sql: str, params: Iterable[Any] = (), commit: bool = True) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            if commit:
                self._conn.commit()
            return cur

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]], commit: bool = True) -> None:
        with self._lock:
            self._conn.executemany(sql, [tuple(x) for x in seq])
            if commit:
                self._conn.commit()

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()

    def backup(self, dest_dir=None) -> str:
        dest_dir = dest_dir or paths.BACKUP_DIR
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"gamepulse_{time.strftime('%Y%m%d_%H%M%S')}.db"
        with self._lock:
            self._conn.commit()
            dst = sqlite3.connect(str(dest))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()
        return str(dest)

    # ---------- 默认数据 ----------
    def _seed_defaults(self) -> None:
        with self.reading() as c:
            has = c.execute("SELECT COUNT(*) FROM game_profiles").fetchone()[0]
        if has:
            return
        now = now_iso()
        cur = self.execute(
            "INSERT INTO game_profiles(game_name, description, game_mode, is_default, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (DEFAULT_PROFILE_NAME, "内置默认游戏配置，可直接修改", "", 1, now, now))
        pid = cur.lastrowid
        self._insert_default_events(pid)
        log.info("seeded default profile id=%s", pid)

    def _insert_default_events(self, pid: int) -> None:
        """写入默认事件模板：F1 对局开始 / F2 对局结束（绑定功能与专用音效）。"""
        for i, (name, hk, snd, vol, color, bind) in enumerate(DEFAULT_EVENTS):
            self.execute(
                "INSERT INTO event_types(game_profile_id,name,hotkey,enabled,sound_enabled,sound_path,"
                "volume,color,sort_order,bind_function) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (pid, name, hk, 1, 1, snd, vol, color, i, bind))

    # ---------- 游戏配置 ----------
    def _row(self, row) -> Optional[dict]:
        return dict(row) if row is not None else None

    def list_profiles(self) -> list[dict]:
        with self.reading() as c:
            rows = c.execute("SELECT * FROM game_profiles ORDER BY is_default DESC, id ASC").fetchall()
            return [dict(r) for r in rows]

    def get_profile(self, pid: int) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute("SELECT * FROM game_profiles WHERE id=?", (pid,)).fetchone())

    def get_default_profile(self) -> Optional[dict]:
        profiles = self.list_profiles()
        return profiles[0] if profiles else None

    def create_profile(self, game_name: str, description: str = "", game_mode: str = "",
                       copy_from: Optional[int] = None, is_default: bool = False) -> int:
        now = now_iso()
        with self._lock:
            if is_default:
                self._conn.execute("UPDATE game_profiles SET is_default=0")
            cur = self._conn.execute(
                "INSERT INTO game_profiles(game_name,description,game_mode,is_default,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?)", (game_name, description, game_mode, int(is_default), now, now))
            pid = cur.lastrowid
            if copy_from is not None:
                src = self._read()
                try:
                    ets = [dict(r) for r in src.execute(
                        "SELECT * FROM event_types WHERE game_profile_id=? ORDER BY sort_order,id",
                        (copy_from,)).fetchall()]
                finally:
                    src.close()
                for et in ets:
                    self._conn.execute(
                        "INSERT INTO event_types(game_profile_id,name,hotkey,enabled,sound_enabled,"
                        "sound_path,volume,color,sort_order,bind_function) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (pid, et["name"], et["hotkey"], et["enabled"], et["sound_enabled"],
                         et["sound_path"], et["volume"], et["color"], et["sort_order"],
                         et.get("bind_function") or ""))
            self._conn.commit()
        if copy_from is None:
            self._insert_default_events(pid)
        return pid

    def update_profile(self, pid: int, **fields: Any) -> None:
        allowed = {"game_name", "description", "game_mode", "is_default"}
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(int(v) if k == "is_default" else v)
        if not sets:
            return
        sets.append("updated_at=?")
        vals.append(now_iso())
        with self._lock:
            if fields.get("is_default"):
                self._conn.execute("UPDATE game_profiles SET is_default=0")
            vals.append(pid)
            self._conn.execute(f"UPDATE game_profiles SET {', '.join(sets)} WHERE id=?", vals)
            self._conn.commit()

    def set_default_profile(self, pid: int) -> None:
        self.update_profile(pid, is_default=1)

    def delete_profile(self, pid: int) -> None:
        with self._lock:
            row = self._conn.execute("SELECT is_default FROM game_profiles WHERE id=?", (pid,)).fetchone()
            self._conn.execute("DELETE FROM game_profiles WHERE id=?", (pid,))
            if row and row["is_default"]:
                first = self._conn.execute("SELECT id FROM game_profiles ORDER BY id LIMIT 1").fetchone()
                if first:
                    self._conn.execute("UPDATE game_profiles SET is_default=1 WHERE id=?", (first["id"],))
            self._conn.commit()

    def copy_profile(self, pid: int, new_name: str) -> int:
        src = self.get_profile(pid)
        if not src:
            raise ValueError("profile not found")
        return self.create_profile(new_name, src.get("description", ""), src.get("game_mode", ""),
                                   copy_from=pid, is_default=False)

    def export_profile(self, pid: int) -> dict:
        p = self.get_profile(pid)
        if not p:
            raise ValueError("profile not found")
        return {"format": "gamepulse-profile", "version": 1, "profile": p,
                "event_types": self.list_event_types(pid)}

    def import_profile(self, data: dict) -> int:
        if not isinstance(data, dict) or data.get("format") != "gamepulse-profile":
            raise ValueError("不是 GamePulse 游戏配置文件")
        p = data.get("profile") or {}
        name = str(p.get("game_name") or "导入配置")
        profiles = self.list_profiles()
        if any(x["game_name"] == name for x in profiles):
            name = name + " (导入)"
        now = now_iso()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO game_profiles(game_name,description,game_mode,is_default,created_at,updated_at)"
                " VALUES(?,?,?,0,?,?)",
                (name, str(p.get("description", "")), str(p.get("game_mode", "")), now, now))
            pid = cur.lastrowid
            for i, et in enumerate(data.get("event_types") or []):
                self._conn.execute(
                    "INSERT INTO event_types(game_profile_id,name,hotkey,enabled,sound_enabled,sound_path,"
                    "volume,color,sort_order,bind_function) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (pid, str(et.get("name", f"事件{i+1}")), str(et.get("hotkey", "")),
                     int(et.get("enabled", 1)), int(et.get("sound_enabled", 1)),
                     str(et.get("sound_path", "")), float(et.get("volume", 0.8)),
                     str(et.get("color", "#4FC3F7")), int(et.get("sort_order", i)),
                     str(et.get("bind_function") or "")))
            self._conn.commit()
        return pid

    # ---------- 事件类型 ----------
    def list_event_types(self, profile_id: int) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM event_types WHERE game_profile_id=? ORDER BY sort_order, id",
                (profile_id,)).fetchall()]

    def get_event_type(self, eid: int) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute("SELECT * FROM event_types WHERE id=?", (eid,)).fetchone())

    def create_event_type(self, profile_id: int, **kw: Any) -> int:
        order = kw.get("sort_order")
        if order is None:
            with self.reading() as c:
                order = c.execute("SELECT COALESCE(MAX(sort_order),-1)+1 FROM event_types WHERE game_profile_id=?",
                                  (profile_id,)).fetchone()[0]
        cur = self.execute(
            "INSERT INTO event_types(game_profile_id,name,hotkey,enabled,sound_enabled,sound_path,volume,color,"
            "sort_order,bind_function) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (profile_id, str(kw.get("name", "新事件")), str(kw.get("hotkey", "")),
             int(kw.get("enabled", 1)), int(kw.get("sound_enabled", 1)),
             str(kw.get("sound_path", "")), float(kw.get("volume", 0.8)),
             str(kw.get("color", "#4FC3F7")), int(order), str(kw.get("bind_function") or "")))
        return cur.lastrowid

    def update_event_type(self, eid: int, **kw: Any) -> None:
        allowed = {"name", "hotkey", "enabled", "sound_enabled", "sound_path", "volume", "color",
                   "sort_order", "bind_function"}
        sets, vals = [], []
        for k, v in kw.items():
            if k in allowed:
                sets.append(f"{k}=?")
                if k in ("enabled", "sound_enabled", "sort_order"):
                    v = int(v)
                elif k == "volume":
                    v = float(v)
                vals.append(v)
        if not sets:
            return
        vals.append(eid)
        self.execute(f"UPDATE event_types SET {', '.join(sets)} WHERE id=?", vals)

    def delete_event_type(self, eid: int) -> None:
        self.execute("DELETE FROM event_types WHERE id=?", (eid,))

    # ---------- 会话 ----------
    def create_session(self, sid: str, **kw: Any) -> None:
        now = now_iso()
        cols = ["id", "game_profile_id", "game_name", "game_mode", "start_time_utc", "start_time_local",
                "start_epoch", "start_mono_ns", "status", "notes", "profile_snapshot", "created_at",
                "updated_at"]
        vals = [sid, kw.get("game_profile_id"), kw.get("game_name", ""), kw.get("game_mode", ""),
                kw.get("start_time_utc", ""), kw.get("start_time_local", ""), kw.get("start_epoch"),
                kw.get("start_mono_ns"), kw.get("status", "recording"), kw.get("notes", ""),
                json.dumps(kw.get("profile_snapshot", {}), ensure_ascii=False), now, now]
        self.execute(f"INSERT INTO sessions({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)

    _SESSION_JSON_COLS = {"profile_snapshot"}

    def update_session(self, sid: str, **fields: Any) -> None:
        if not fields:
            return
        sets, vals = [], []
        for k, v in fields.items():
            if k in self._SESSION_JSON_COLS and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            sets.append(f"{k}=?")
            vals.append(v)
        sets.append("updated_at=?")
        vals.append(now_iso())
        vals.append(sid)
        self.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id=?", vals)

    def get_session(self, sid: str) -> Optional[dict]:
        with self.reading() as c:
            r = self._row(c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
        if r:
            try:
                r["profile_snapshot_obj"] = json.loads(r.get("profile_snapshot") or "{}")
            except Exception:  # noqa: BLE001
                r["profile_snapshot_obj"] = {}
        return r

    def list_sessions(self, search: str = "", game_name: str = "", limit: int = 500) -> list[dict]:
        sql = "SELECT * FROM sessions WHERE 1=1"
        params: list[Any] = []
        if search:
            sql += " AND (game_name LIKE ? OR game_mode LIKE ? OR notes LIKE ?)"
            like = f"%{search}%"
            params += [like, like, like]
        if game_name:
            sql += " AND game_name=?"
            params.append(game_name)
        sql += " ORDER BY start_epoch DESC LIMIT ?"
        params.append(limit)
        with self.reading() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def list_session_games(self) -> list[str]:
        with self.reading() as c:
            return [r[0] for r in c.execute(
                "SELECT DISTINCT game_name FROM sessions WHERE game_name<>'' ORDER BY game_name").fetchall()]

    def recoverable_sessions(self) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM sessions WHERE status IN ('recording','paused') ORDER BY start_epoch DESC").fetchall()]

    def delete_session(self, sid: str) -> None:
        """删除记录会话：级联删除所属对局、采样、事件、阶段、缺口与锚点（UI 需明确提示）。"""
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self._conn.commit()

    # ---------- 游戏对局（Match） ----------
    def create_match(self, session_id: str, start_epoch: float, *,
                     game_profile_id: Optional[int] = None, game_name: str = "",
                     game_mode: str = "", start_utc: str = "", start_local: str = "",
                     start_elapsed_ms: Optional[int] = None,
                     start_mono_ns: Optional[int] = None, note: str = "") -> dict:
        """在对局编号事务内创建进行中对局（不修改任何采样数据）。"""
        import uuid
        mid = str(uuid.uuid4())
        now = now_iso()
        su = start_utc or iso_utc(start_epoch)
        sl = start_local or iso_local(start_epoch)
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(match_no), 0) FROM matches WHERE session_id=?",
                (session_id,)).fetchone()
            no = int(row[0]) + 1
            self._conn.execute(
                "INSERT INTO matches(id,session_id,match_no,game_profile_id,game_name,game_mode,"
                "start_epoch,start_utc,start_local,start_elapsed_ms,start_mono_ns,status,note,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,'active',?,?,?)",
                (mid, session_id, no, game_profile_id, game_name, game_mode, float(start_epoch),
                 su, sl, start_elapsed_ms, start_mono_ns, note, now, now))
            self._conn.commit()
        return self.get_match(mid)  # type: ignore[return-value]

    def get_match(self, match_id: str) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone())

    def list_matches(self, session_id: Optional[str] = None, limit: int = 1000) -> list[dict]:
        sql = "SELECT * FROM matches"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id=?"
            params.append(session_id)
        sql += " ORDER BY start_epoch DESC, match_no DESC LIMIT ?"
        params.append(limit)
        with self.reading() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def list_matches_asc(self, session_id: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM matches WHERE session_id=? ORDER BY match_no, start_epoch",
                (session_id,)).fetchall()]

    def get_active_match(self, session_id: str) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute(
                "SELECT * FROM matches WHERE session_id=? AND status='active' "
                "ORDER BY start_epoch DESC LIMIT 1", (session_id,)).fetchone())

    def list_active_matches(self, session_id: Optional[str] = None) -> list[dict]:
        sql = "SELECT * FROM matches WHERE status='active'"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id=?"
            params.append(session_id)
        sql += " ORDER BY start_epoch DESC"
        with self.reading() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def update_match(self, match_id: str, **fields: Any) -> None:
        allowed = {"game_profile_id", "game_name", "game_mode", "start_epoch", "start_utc",
                   "start_local", "start_elapsed_ms", "start_mono_ns", "end_epoch", "end_utc",
                   "end_local", "end_elapsed_ms", "end_mono_ns", "status", "note"}
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return
        sets.append("updated_at=?")
        vals.append(now_iso())
        vals.append(match_id)
        self.execute(f"UPDATE matches SET {', '.join(sets)} WHERE id=?", vals)

    def end_match(self, match_id: str, end_epoch: float, *, end_utc: str = "",
                  end_local: str = "", end_elapsed_ms: Optional[int] = None,
                  end_mono_ns: Optional[int] = None) -> None:
        self.update_match(
            match_id, end_epoch=float(end_epoch), end_utc=end_utc or iso_utc(end_epoch),
            end_local=end_local or iso_local(end_epoch), end_elapsed_ms=end_elapsed_ms,
            end_mono_ns=end_mono_ns, status="completed")

    def delete_match(self, match_id: str) -> None:
        """删除对局：事件/锚点 match_id 置空（ON DELETE SET NULL），不删会话与采样。"""
        self.execute("DELETE FROM matches WHERE id=?", (match_id,))

    def count_matches_by_session(self) -> dict[str, int]:
        with self.reading() as c:
            return {str(r[0]): int(r[1]) for r in c.execute(
                "SELECT session_id, COUNT(*) FROM matches GROUP BY session_id").fetchall()}

    def assign_unassigned_to_match(self, match_id: str) -> tuple[int, int]:
        """把时间范围内未归属的旧事件/旧锚点归入指定对局，返回 (事件数, 锚点数)。"""
        m = self.get_match(match_id)
        if not m:
            return 0, 0
        start = float(m.get("start_epoch") or 0)
        end = float(m.get("end_epoch") or start)
        if end < start:
            end = start
        with self._lock:
            ce = self._conn.execute(
                "UPDATE events SET match_id=? WHERE session_id=? AND match_id IS NULL "
                "AND timestamp_epoch>=? AND timestamp_epoch<=?",
                (match_id, m["session_id"], start, end))
            n_ev = ce.rowcount or 0
            ca = self._conn.execute(
                "UPDATE sync_anchors SET match_id=? WHERE session_id=? AND match_id IS NULL "
                "AND wall_clock_epoch>=? AND wall_clock_epoch<=?",
                (match_id, m["session_id"], start, end))
            n_an = ca.rowcount or 0
            self._conn.commit()
        return n_ev, n_an

    def list_events_for_match(self, match_id: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM events WHERE match_id=? ORDER BY timestamp_epoch, elapsed_ms",
                (match_id,)).fetchall()]

    # ---------- 采样 ----------
    SAMPLE_COLS = ("session_id", "phase", "timestamp_utc", "timestamp_local", "timestamp_epoch",
                   "elapsed_ms", "bpm", "raw_payload", "validity", "recv_mono")

    def insert_samples(self, rows: list[tuple], commit: bool = True) -> None:
        if not rows:
            return
        self.executemany(
            f"INSERT INTO heart_rate_samples({','.join(self.SAMPLE_COLS)}) "
            f"VALUES({','.join('?' * len(self.SAMPLE_COLS))})", rows, commit=commit)

    def get_samples(self, sid: str, phases: Optional[Iterable[str]] = None) -> list[dict]:
        sql = "SELECT * FROM heart_rate_samples WHERE session_id=?"
        params: list[Any] = [sid]
        if phases:
            ph = list(phases)
            sql += f" AND phase IN ({','.join('?' * len(ph))})"
            params += ph
        sql += " ORDER BY timestamp_epoch, id"
        with self.reading() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def session_has_samples(self, sid: str) -> bool:
        with self.reading() as c:
            return bool(c.execute("SELECT 1 FROM heart_rate_samples WHERE session_id=? LIMIT 1", (sid,)).fetchone())

    # ---------- 阶段 ----------
    def insert_phase(self, session_id: str, phase: str, start_epoch: float,
                     start_elapsed_ms: Optional[int] = None) -> int:
        cur = self.execute(
            "INSERT INTO recording_phases(session_id,phase,start_utc,start_epoch,start_elapsed_ms)"
            " VALUES(?,?,?,?,?)", (session_id, phase, iso_utc(start_epoch), start_epoch, start_elapsed_ms))
        return cur.lastrowid

    def close_phase(self, phase_id: int, end_epoch: float, end_elapsed_ms: Optional[int] = None,
                    duration_ms: Optional[int] = None) -> None:
        self.execute(
            "UPDATE recording_phases SET end_utc=?, end_epoch=?, end_elapsed_ms=?, duration_ms=? WHERE id=?",
            (iso_utc(end_epoch), end_epoch, end_elapsed_ms, duration_ms, phase_id))

    def list_phases(self, sid: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM recording_phases WHERE session_id=? ORDER BY start_epoch, id", (sid,)).fetchall()]

    # ---------- 数据缺口 ----------
    def insert_gap(self, session_id: str, phase: str, start_epoch: float, end_epoch: float,
                   reason: str = "") -> None:
        dur = max(0, int(round((end_epoch - start_epoch) * 1000)))
        self.execute(
            "INSERT INTO data_gaps(session_id,phase,start_epoch,end_epoch,start_local,end_local,duration_ms,reason)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (session_id, phase, start_epoch, end_epoch, iso_local(start_epoch), iso_local(end_epoch), dur, reason))

    def list_gaps(self, sid: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM data_gaps WHERE session_id=? ORDER BY start_epoch", (sid,)).fetchall()]

    # ---------- 事件 ----------
    EVENT_COLS = ("id", "session_id", "match_id", "event_type_id", "event_name_snapshot", "color_snapshot",
                  "timestamp_utc", "timestamp_epoch", "elapsed_ms", "phase", "heart_rate",
                  "sound_played", "sound_play_timestamp", "sound_play_mono", "notes", "source", "created_at")

    def insert_event(self, ev: dict, commit: bool = True) -> None:
        vals = [ev.get(k) for k in self.EVENT_COLS]
        if not ev.get("created_at"):
            vals[self.EVENT_COLS.index("created_at")] = now_iso()
        self.execute(
            f"INSERT OR REPLACE INTO events({','.join(self.EVENT_COLS)}) "
            f"VALUES({','.join('?' * len(self.EVENT_COLS))})", vals, commit=commit)

    def update_event(self, eid: str, **fields: Any) -> None:
        allowed = {"match_id", "event_type_id", "event_name_snapshot", "color_snapshot", "timestamp_utc",
                   "timestamp_epoch", "elapsed_ms", "heart_rate", "notes", "source"}
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return
        vals.append(eid)
        self.execute(f"UPDATE events SET {', '.join(sets)} WHERE id=?", vals)

    def delete_event(self, eid: str) -> None:
        self.execute("DELETE FROM events WHERE id=?", (eid,))

    def get_event(self, eid: str) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone())

    def list_events(self, sid: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY elapsed_ms, timestamp_epoch", (sid,)).fetchall()]

    # ---------- 录像同步锚点 ----------
    ANCHOR_COLS = ("id", "session_id", "match_id", "anchor_no", "phase", "session_elapsed_ms",
                   "monotonic_ns", "wall_clock_epoch", "wall_clock_timestamp",
                   "used_for_sync", "use_count", "last_used_at", "note", "created_at")

    def create_sync_anchor(self, session_id: str, monotonic_ns: int, wall_clock_epoch: float,
                           phase: str = "", session_elapsed_ms: Optional[int] = None,
                           note: str = "", match_id: Optional[str] = None) -> dict:
        """在单个事务内分配会话内递增编号并插入锚点，返回锚点行。"""
        import uuid
        aid = str(uuid.uuid4())
        now_epoch = time.time()
        now_iso_s = iso_utc(now_epoch)
        with self._lock:
            if match_id:
                # 新模型：锚点编号在对局内独立递增
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(anchor_no), 0) FROM sync_anchors WHERE match_id=?",
                    (match_id,)).fetchone()
            else:
                # 旧数据/会话级锚点：保持按会话编号
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(anchor_no), 0) FROM sync_anchors WHERE session_id=? AND match_id IS NULL",
                    (session_id,)).fetchone()
            no = int(row[0]) + 1
            self._conn.execute(
                "INSERT INTO sync_anchors(id,session_id,match_id,anchor_no,phase,session_elapsed_ms,"
                "monotonic_ns,wall_clock_epoch,wall_clock_timestamp,used_for_sync,use_count,"
                "last_used_at,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,0,0,NULL,?,?)",
                (aid, session_id, match_id, no, phase, session_elapsed_ms, int(monotonic_ns),
                 float(wall_clock_epoch), now_iso_s, note, now_iso_s))
            self._conn.commit()
        return {"id": aid, "session_id": session_id, "match_id": match_id, "anchor_no": no, "phase": phase,
                "session_elapsed_ms": session_elapsed_ms, "monotonic_ns": int(monotonic_ns),
                "wall_clock_epoch": float(wall_clock_epoch),
                "wall_clock_timestamp": now_iso_s, "used_for_sync": 0, "use_count": 0,
                "last_used_at": None, "note": note, "created_at": now_iso_s}

    def list_sync_anchors(self, session_id: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM sync_anchors WHERE session_id=? ORDER BY anchor_no, created_at",
                (session_id,)).fetchall()]

    def list_sync_anchors_for_match(self, match_id: str) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM sync_anchors WHERE match_id=? ORDER BY anchor_no, created_at",
                (match_id,)).fetchall()]

    def get_sync_anchor(self, anchor_id: str) -> Optional[dict]:
        with self.reading() as c:
            return self._row(c.execute("SELECT * FROM sync_anchors WHERE id=?", (anchor_id,)).fetchone())

    def update_sync_anchor_note(self, anchor_id: str, note: str) -> None:
        self.execute("UPDATE sync_anchors SET note=? WHERE id=?", (str(note or ""), anchor_id))

    def delete_sync_anchor(self, anchor_id: str) -> None:
        self.execute("DELETE FROM sync_anchors WHERE id=?", (anchor_id,))

    def mark_sync_anchor_used(self, anchor_id: str) -> None:
        self.execute(
            "UPDATE sync_anchors SET used_for_sync=1, use_count=use_count+1, last_used_at=? WHERE id=?",
            (now_iso(), anchor_id))

    def count_zero_anchor_sessions(self) -> int:  # pragma: no cover - helper for diagnostics
        with self.reading() as c:
            return int(c.execute("SELECT COUNT(DISTINCT session_id) FROM sync_anchors").fetchone()[0])

    # ---------- 连接日志 ----------
    def add_connection_log(self, event: str, detail: str = "") -> None:
        now = time.time()
        try:
            self.execute("INSERT INTO connection_log(timestamp_utc,epoch,event,detail) VALUES(?,?,?,?)",
                         (iso_utc(now), now, event, detail))
        except Exception as exc:  # noqa: BLE001
            log.warning("connection log fail: %s", exc)

    def list_connection_log(self, limit: int = 200) -> list[dict]:
        with self.reading() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM connection_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def stats_counts(self) -> dict:
        with self.reading() as c:
            return {
                "sessions": c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "samples": c.execute("SELECT COUNT(*) FROM heart_rate_samples").fetchone()[0],
                "events": c.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            }
