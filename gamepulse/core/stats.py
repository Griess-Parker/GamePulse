"""会话统计分析（纯读取，不修改任何原始采样）。"""
from __future__ import annotations

import statistics
import time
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


# ---------------------------------------------------------------- 对局（Match）统计
def session_record_duration_ms(sess: dict) -> int:
    """记录会话的总记录时长（含基线/休息/恢复，按起止时间）；进行中的会话算到当前。"""
    try:
        start = float(sess.get("start_epoch") or 0)
        end = sess.get("end_epoch")
        if end is not None:
            end_f = float(end)
        elif sess.get("status") in ("recording", "paused") and start:
            end_f = time.time()
        else:
            end_f = None
        if start and end_f and end_f >= start:
            return int(round((end_f - start) * 1000))
    except Exception:  # noqa: BLE001
        pass
    return int(sess.get("duration_ms") or 0)


def match_bounds(match: dict, now_mono: Optional[float] = None,
                 now_epoch: Optional[float] = None) -> tuple[float, float]:
    """返回对局起止时间：优先使用单调时钟（新对局），旧补建对局回退墙上时间。"""
    sm = match.get("start_mono_ns")
    if sm is not None:
        start = float(sm) / 1e9
        em = match.get("end_mono_ns")
        if em is not None:
            end = float(em) / 1e9
        else:
            end = float(now_mono) if now_mono is not None else time.monotonic()
        return start, max(start, end)
    start = float(match.get("start_epoch") or 0)
    ee = match.get("end_epoch")
    if ee is not None:
        end = float(ee)
    else:
        end = float(now_epoch) if now_epoch is not None else time.time()
    return start, max(start, end)


def _sample_clock(sample: dict, match: dict) -> Optional[float]:
    if match.get("start_mono_ns") is not None:
        v = sample.get("recv_mono")
        return float(v) if v is not None else None
    v = sample.get("timestamp_epoch")
    return float(v) if v is not None else None


def samples_for_match(db: Database, match: dict, before_ms: int = 0, after_ms: int = 0,
                      valid_only: bool = True, now_mono: Optional[float] = None,
                      now_epoch: Optional[float] = None) -> list[dict]:
    """返回对局时间范围内的采样（附带 `_match_t` 相对对局开始的秒数，可为负/超过时长=上下文）。"""
    start, end = match_bounds(match, now_mono=now_mono, now_epoch=now_epoch)
    lo = start - max(0, int(before_ms)) / 1000.0
    hi = end + max(0, int(after_ms)) / 1000.0
    out: list[dict] = []
    for r in db.get_samples(match["session_id"]):
        if valid_only and not (r.get("validity") == "valid" and r.get("bpm") is not None):
            continue
        t = _sample_clock(r, match)
        if t is None or t < lo or t > hi:
            continue
        rr = dict(r)
        rr["_match_t"] = t - start
        out.append(rr)
    out.sort(key=lambda r: r["_match_t"])
    return out


def event_match_seconds(ev: dict, match: dict) -> Optional[float]:
    """事件相对对局开始的秒数（按墙上时间差，与对局起止 epoch 对齐）。"""
    try:
        return float(ev.get("timestamp_epoch")) - float(match.get("start_epoch"))
    except Exception:  # noqa: BLE001
        return None


def compute_match_stats(db: Database, match: dict, expected_interval_ms: int = 1000,
                        now_mono: Optional[float] = None,
                        now_epoch: Optional[float] = None) -> dict:
    """对局统计：只使用对局起止范围内的有效心率样本，不修改原始数据。"""
    start, end = match_bounds(match, now_mono=now_mono, now_epoch=now_epoch)
    duration_ms = max(0, int(round((end - start) * 1000)))
    rows = samples_for_match(db, match, 0, 0, valid_only=True,
                             now_mono=now_mono, now_epoch=now_epoch)
    basic = _basic(rows)
    times_ms = [int(round(r["_match_t"] * 1000)) for r in rows]
    diffs = [b - a for a, b in zip(times_ms, times_ms[1:]) if 50 <= (b - a) <= 10000]
    med = int(round(statistics.median(diffs))) if diffs else None
    nominal = med or expected_interval_ms or 1000
    expected = duration_ms / nominal if duration_ms > 0 else 0
    missing_ratio = 0.0
    if expected > 0:
        missing_ratio = max(0.0, min(1.0, 1.0 - basic["count"] / expected))
    return {
        "duration_ms": duration_ms,
        "average_bpm": basic["avg"],
        "max_bpm": basic["max"],
        "min_bpm": basic["min"],
        "valid_points": basic["count"],
        "missing_ratio": round(missing_ratio, 4),
        "median_interval_ms": med,
        "std_bpm": round(statistics.pstdev([r["bpm"] for r in rows]), 1) if len(rows) >= 2 else 0.0,
    }


def compute_match_metrics(db: Database, match: dict, threshold_bpm: int = 140,
                          expected_interval_ms: int = 1000, now_mono: Optional[float] = None,
                          now_epoch: Optional[float] = None) -> dict:
    """扩展比较指标：平均/最高/最低/波动/高于阈值时长/开局30s/收尾30s/赛后60s恢复。"""
    stats = compute_match_stats(db, match, expected_interval_ms, now_mono=now_mono,
                                now_epoch=now_epoch)
    rows = samples_for_match(db, match, 0, 0, valid_only=True,
                             now_mono=now_mono, now_epoch=now_epoch)
    dur_s = stats["duration_ms"] / 1000.0
    nominal_ms = stats["median_interval_ms"] or expected_interval_ms or 1000
    above = [r for r in rows if int(r["bpm"]) > int(threshold_bpm)]
    above_ms = (min(stats["duration_ms"], len(above) * nominal_ms)
                if stats["duration_ms"] else len(above) * nominal_ms)
    first = [r["bpm"] for r in rows if r["_match_t"] <= 30.0]
    last = [r["bpm"] for r in rows if dur_s > 0 and r["_match_t"] >= max(0.0, dur_s - 30.0)]
    post = samples_for_match(db, match, 0, 60000, valid_only=True,
                             now_mono=now_mono, now_epoch=now_epoch)
    end_t = dur_s
    post_rows = [r for r in post if r["_match_t"] > end_t + 0.5]
    start_avg = round(sum(first) / len(first), 1) if first else None
    end_avg = round(sum(last) / len(last), 1) if last else None
    post_avg = round(sum(r["bpm"] for r in post_rows) / len(post_rows), 1) if post_rows else None
    stats.update({
        "threshold_bpm": int(threshold_bpm),
        "above_threshold_ms": int(above_ms),
        "start_30s_avg": start_avg,
        "end_30s_avg": end_avg,
        "post_60s_avg": post_avg,
        "recovery_drop": round(end_avg - post_avg, 1)
        if (end_avg is not None and post_avg is not None) else None,
    })
    return stats
