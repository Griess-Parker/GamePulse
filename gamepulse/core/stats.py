"""会话统计分析（纯读取，不修改任何原始采样）。"""
from __future__ import annotations

import statistics
from typing import Optional

from .database import Database


def _valid(rows: list[dict], phase: Optional[str] = None) -> list[dict]:
    out = [r for r in rows if r.get("validity") == "valid" and r.get("bpm") is not None
           and (phase is None or r.get("phase") == phase)]
    out.sort(key=lambda r: (r.get("elapsed_ms") or 0, r.get("timestamp_epoch") or 0))
    return out


def _basic(rows: list[dict]) -> dict:
    if not rows:
        return {"count": 0, "avg": None, "max": None, "min": None}
    bpms = [r["bpm"] for r in rows]
    return {"count": len(bpms), "avg": round(sum(bpms) / len(bpms), 1), "max": max(bpms), "min": min(bpms)}


def median_interval_ms(rows: list[dict]) -> Optional[int]:
    diffs = []
    for a, b in zip(rows, rows[1:]):
        if a.get("elapsed_ms") is None or b.get("elapsed_ms") is None:
            continue
        d = b["elapsed_ms"] - a["elapsed_ms"]
        if 50 <= d <= 10000:
            diffs.append(d)
    if not diffs:
        return None
    return int(round(statistics.median(diffs)))


def compute_session_stats(db: Database, sid: str, expected_interval_ms: int = 1000,
                          status: Optional[str] = None) -> dict:
    """根据数据库中的原始采样计算整场统计，返回需要写回 sessions 的字段。

    - 仅使用 validity='valid' 的样本参与心率统计
    - 缺失比例 = 1 - 有效点数 / (游戏有效时长 / 名义采样间隔)，并截断在 [0,1]
    - 完整性状态：interrupted（异常中断）/ partial（缺失>10%或有中断缺口）/ complete
    """
    sess = db.get_session(sid)
    if not sess:
        raise ValueError(f"session not found: {sid}")
    rows = db.get_samples(sid)
    gaming_valid = _valid(rows, "gaming")
    base_valid = _valid(rows, "baseline")
    rec_valid = _valid(rows, "recovery")
    gaming_all = [r for r in rows if r["phase"] == "gaming"]

    g = _basic(gaming_valid)
    b = _basic(base_valid)
    r = _basic(rec_valid)

    duration_ms = int(sess.get("duration_ms") or 0)
    med = median_interval_ms(gaming_valid)
    nominal = med or expected_interval_ms or 1000
    expected = duration_ms / nominal if duration_ms > 0 else 0
    missing_ratio = 0.0
    if expected > 0:
        # 即使采样频率大于名义值也不会得到负数
        missing_ratio = max(0.0, min(1.0, 1.0 - g["count"] / expected))

    gaps = db.list_gaps(sid)
    big_gaps = [gp for gp in gaps if gp["phase"] == "gaming" and gp["duration_ms"] >= 2 * nominal]
    st = status or sess.get("status") or "completed"
    if st == "interrupted":
        integrity = "interrupted"
    elif missing_ratio > 0.10 or big_gaps:
        integrity = "partial"
    else:
        integrity = "complete"

    recovery_end_bpm = rec_valid[-1]["bpm"] if rec_valid else None
    return {
        "duration_ms": duration_ms,
        "average_bpm": g["avg"],
        "max_bpm": g["max"],
        "min_bpm": g["min"],
        "valid_points": g["count"],
        "missing_ratio": round(missing_ratio, 4),
        "median_interval_ms": med,
        "integrity_status": integrity,
        "baseline_avg": b["avg"],
        "baseline_min": b["min"],
        "baseline_max": b["max"],
        "baseline_points": b["count"],
        "recovery_avg": r["avg"],
        "recovery_end_bpm": recovery_end_bpm,
        "recovery_points": r["count"],
        "event_count": None,  # 由调用方显式统计，避免覆盖
    }


def compute_and_update_session(db: Database, sid: str, expected_interval_ms: int = 1000,
                               status: Optional[str] = None, extra: Optional[dict] = None) -> dict:
    fields = compute_session_stats(db, sid, expected_interval_ms, status)
    fields.pop("event_count", None)
    if status:
        fields["status"] = status
    if extra:
        fields.update(extra)
    db.update_session(sid, **fields)
    return fields
