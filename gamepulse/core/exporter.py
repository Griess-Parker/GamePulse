"""数据导出：CSV（原始采样）/ JSON（完整会话）/ 批量汇总 CSV。"""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path
from typing import Iterable, Optional

from .database import Database, iso_utc

SAMPLE_ENCODING = "utf-8-sig"


def export_samples_csv(db: Database, sid: str, path: str | Path, phases: Optional[Iterable[str]] = None) -> str:
    rows = db.get_samples(sid, phases)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding=SAMPLE_ENCODING) as f:
        w = csv.writer(f)
        w.writerow(["session_id", "phase", "timestamp_utc", "timestamp_local", "elapsed_ms",
                    "elapsed_s", "bpm", "validity", "raw_payload"])
        for r in rows:
            el = r.get("elapsed_ms")
            w.writerow([r["session_id"], r["phase"], r["timestamp_utc"], r["timestamp_local"],
                        "" if el is None else el, "" if el is None else round(el / 1000.0, 3),
                        "" if r.get("bpm") is None else r["bpm"], r["validity"],
                        r.get("raw_payload", "")])
    return str(path)


def build_session_json(db: Database, sid: str) -> dict:
    sess = db.get_session(sid)
    if not sess:
        raise ValueError(f"session not found: {sid}")
    samples = db.get_samples(sid)
    events = db.list_events(sid)
    phases = db.list_phases(sid)
    gaps = db.list_gaps(sid)
    return {
        "format": "gamepulse-session",
        "version": 1,
        "exported_at_utc": iso_utc(time.time()),
        "session": sess,
        "phases": phases,
        "samples": samples,
        "events": events,
        "gaps": gaps,
        "video_sync": {
            "video_path": sess.get("video_path", ""),
            "video_start_utc": sess.get("video_start_utc", ""),
            "video_offset_ms": sess.get("video_offset_ms", 0),
            "event_sync_markers": [
                {"event_id": e["id"], "event_name": e["event_name_snapshot"],
                 "timestamp_utc": e["timestamp_utc"], "timestamp_epoch": e["timestamp_epoch"],
                 "elapsed_ms": e["elapsed_ms"], "sound_played": e["sound_played"],
                 "sound_play_timestamp": e["sound_play_timestamp"]}
                for e in events
            ],
        },
    }


def export_session_json(db: Database, sid: str, path: str | Path) -> str:
    data = build_session_json(db, sid)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def export_sessions_summary_csv(sessions: list[dict], path: str | Path) -> str:
    cols = ["id", "game_name", "game_mode", "start_time_local", "duration_ms", "average_bpm",
            "max_bpm", "min_bpm", "valid_points", "event_count", "missing_ratio",
            "integrity_status", "status", "baseline_avg", "end_bpm", "recovery_avg",
            "recovery_end_bpm", "notes"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding=SAMPLE_ENCODING) as f:
        w = csv.writer(f)
        w.writerow(cols + ["duration_s"])
        for s in sessions:
            dur = s.get("duration_ms") or 0
            w.writerow([s.get(c, "") for c in cols] + [round(dur / 1000.0, 1)])
    return str(path)
