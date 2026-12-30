"""历史心率回放控制器：与 Steam 录像时间轴使用手动锚点对齐。

设计要点：
- 只读访问数据库中的心率采样与锚点，不修改原始数据，也不干预实时采集引擎。
- 回放推进完全基于 Windows 单调时钟：
      T_mono = anchor.monotonic_ns + 回放经过时间 + 微调偏移
  再用 T_mono 匹配采样行的 recv_mono（采集线程在接收瞬间记录的同一单调时钟），
  因此暂停期间（采样 phase='paused'、elapsed_ms 为空）也不会造成偏移，
  系统 UTC 时间校准也不会影响回放。
- UTC/墙上时间仅作为辅助信息保存在锚点里。
- 心率数据缺失时明确标记 missing，不插值、不伪造数值。
- 第一版不读取 Steam 播放状态：暂停、跳转、倍速变化后由用户重新校准。
"""
from __future__ import annotations

import bisect
import logging
import threading
import time
from dataclasses import dataclass
from typing import Optional

from .config import ConfigStore
from .database import Database

log = logging.getLogger(__name__)

STATE_IDLE = "idle"
STATE_AWAITING = "awaiting"
STATE_CALIBRATED = "calibrated"
STATE_PLAYING = "playing"
STATE_STALE = "stale"

STATE_LABELS = {
    STATE_IDLE: "未同步",
    STATE_AWAITING: "等待用户定位录像",
    STATE_CALIBRATED: "已完成校准",
    STATE_PLAYING: "正在播放历史心率",
    STATE_STALE: "同步已失效，需要重新校准",
}

OFFSET_LIMIT_MS = 10_000


@dataclass
class PlaybackSnapshot:
    state: str = STATE_IDLE
    state_label: str = STATE_LABELS[STATE_IDLE]
    engaged: bool = False            # True 时悬浮窗/显示切换为历史回放
    session_id: str = ""
    game_name: str = ""
    anchor_id: str = ""
    anchor_no: int = 0
    anchor_note: str = ""
    phase: str = ""                  # 当前匹配到的采样阶段
    phase_label: str = ""            # 回放模式显示用阶段名
    bpm: Optional[int] = None
    missing: bool = True
    missing_reason: str = ""
    elapsed_ms: int = 0              # 相对锚点/会话时间轴的当前回放位置
    offset_ms: int = 0
    position_mono_ns: Optional[int] = None
    countdown_remaining_ms: int = 0  # >0 表示正在倒计时，期间回放位置冻结在同步点
    countdown_total_ms: int = 0


class PlaybackController:
    def __init__(self, db: Database, cfg: ConfigStore):
        self.db = db
        self.cfg = cfg
        self._lock = threading.RLock()
        self._state = STATE_IDLE
        self._session_id = ""
        self._match_id = ""
        self._game_name = ""
        self._anchor: Optional[dict] = None
        self._samples: list[dict] = []
        self._mono: list[float] = []
        self._offset_ns = 0
        self._accum_ns = 0
        self._play_start_ns = 0
        self._countdown_end_ns = 0
        self._countdown_total_ns = 0
        self._stale_pos_ns: Optional[int] = None

    # ---------------- 会话与锚点选择 ----------------
    def set_session(self, session_id: str) -> None:
        with self._lock:
            sid = str(session_id or "")
            self._session_id = sid
            self._anchor = None
            self._reset_clock()
            self._state = STATE_IDLE
            self._stale_pos_ns = None
            self._samples = []
            self._mono = []
            self._game_name = ""
            self._match_id = ""
            if not sid:
                return
            sess = self.db.get_session(sid)
            self._game_name = (sess or {}).get("game_name", "") or ""
            try:
                rows = self.db.get_samples(sid)
            except Exception:  # noqa: BLE001
                log.exception("load samples for playback failed: %s", sid)
                rows = []
            rows = [r for r in rows if r.get("recv_mono") is not None]
            rows.sort(key=lambda r: float(r["recv_mono"]))
            self._samples = rows
            self._mono = [float(r["recv_mono"]) for r in rows]

    def set_match(self, match_id: str) -> bool:
        """按对局加载回放上下文：采样仍来自所属会话原始数据，锚点只允许该对局。"""
        with self._lock:
            match = self.db.get_match(str(match_id or ""))
            if not match:
                return False
            self.set_session(match.get("session_id") or "")
            self._match_id = match["id"]
            if match.get("game_name"):
                self._game_name = match.get("game_name") or self._game_name
            return True

    def select_anchor(self, anchor_id: Optional[str]) -> bool:
        with self._lock:
            if not self._session_id or not anchor_id:
                return False
            anchor = self.db.get_sync_anchor(str(anchor_id))
            if not anchor or anchor.get("session_id") != self._session_id:
                return False
            if self._match_id and anchor.get("match_id") != self._match_id:
                return False
            self._anchor = anchor
            self._reset_clock()
            self._state = STATE_AWAITING
            self._stale_pos_ns = None
            return True

    def selected_anchor(self) -> Optional[dict]:
        with self._lock:
            return dict(self._anchor) if self._anchor else None

    def clear_selection(self) -> None:
        with self._lock:
            self._anchor = None
            self._reset_clock()
            self._state = STATE_IDLE
            self._stale_pos_ns = None

    # ---------------- 回放控制 ----------------
    def calibrate(self, anchor_id: Optional[str] = None) -> bool:
        """把回放位置校准到所选锚点（暂停状态），并记录锚点已用于同步。"""
        with self._lock:
            if anchor_id:
                if not self.select_anchor(anchor_id):
                    return False
            if not self._anchor or not self._session_id:
                return False
            self._reset_clock()
            self._state = STATE_CALIBRATED
            self._stale_pos_ns = None
            try:
                self.db.mark_sync_anchor_used(self._anchor["id"])
            except Exception:  # noqa: BLE001
                log.exception("mark anchor used failed")
            return True

    def start_play(self) -> bool:
        with self._lock:
            if self._state == STATE_PLAYING:
                return True
            if self._state != STATE_CALIBRATED:
                return False
            try:
                secs = max(0, min(60, int(self.cfg.data.sync_countdown_seconds)))
            except Exception:  # noqa: BLE001
                secs = 5
            now_ns = time.monotonic_ns()
            if secs > 0:
                # 先倒计时；倒计时结束后才从同步点开始推进心率
                self._countdown_total_ns = secs * 1_000_000_000
                self._countdown_end_ns = now_ns + self._countdown_total_ns
                self._play_start_ns = 0
            else:
                self._countdown_total_ns = 0
                self._countdown_end_ns = 0
                self._play_start_ns = now_ns
            self._state = STATE_PLAYING
            return True

    def pause_play(self) -> bool:
        with self._lock:
            if self._state != STATE_PLAYING:
                return False
            now = time.monotonic_ns()
            if self._countdown_end_ns:
                # 倒计时中暂停：取消倒计时，停在当前位置
                self._countdown_end_ns = 0
                self._countdown_total_ns = 0
                self._play_start_ns = 0
            elif self._play_start_ns:
                self._accum_ns += max(0, now - self._play_start_ns)
                self._play_start_ns = 0
            self._state = STATE_CALIBRATED
            return True

    def stop_replay(self) -> None:
        """停止历史回放显示；保留会话/锚点选择，回到“等待定位录像”。"""
        with self._lock:
            self._reset_clock()
            self._stale_pos_ns = None
            self._state = STATE_AWAITING if self._anchor else STATE_IDLE

    def set_offset_ms(self, offset_ms: int) -> int:
        """直接设置绝对偏移（毫秒）；负数=心率位置提前，正数=延后，范围 ±10 秒。"""
        with self._lock:
            ms = max(-OFFSET_LIMIT_MS, min(OFFSET_LIMIT_MS, int(offset_ms)))
            self._offset_ns = ms * 1_000_000
            return ms

    def adjust_offset_ms(self, delta_ms: int) -> int:
        """微调回放偏移（毫秒），正数表示心率位置向前（更晚）移动。"""
        with self._lock:
            self._offset_ns += int(delta_ms) * 1_000_000
            limit = OFFSET_LIMIT_MS * 1_000_000
            self._offset_ns = max(-limit, min(limit, self._offset_ns))
            return int(round(self._offset_ns / 1_000_000))

    def reset_offset(self) -> None:
        with self._lock:
            self._offset_ns = 0

    def _reset_clock(self) -> None:
        self._offset_ns = 0
        self._accum_ns = 0
        self._play_start_ns = 0
        self._countdown_end_ns = 0
        self._countdown_total_ns = 0

    # ---------------- 状态计算 ----------------
    def is_engaged(self) -> bool:
        """是否处于回放模式（校准/播放/失效），用于接管 GP 当前显示与数据源。"""
        with self._lock:
            return self._state in (STATE_CALIBRATED, STATE_PLAYING, STATE_STALE)

    def _position_ns_locked(self, now_ns: int) -> Optional[int]:
        if not self._anchor:
            return None
        base = int(self._anchor["monotonic_ns"])
        if self._state == STATE_CALIBRATED:
            return base + self._accum_ns + self._offset_ns
        if self._state == STATE_PLAYING:
            if self._countdown_end_ns:
                # 倒计时期间位置冻结在同步点/暂停点
                return base + self._accum_ns + self._offset_ns
            return base + self._accum_ns + max(0, now_ns - self._play_start_ns) + self._offset_ns
        if self._state == STATE_STALE and self._stale_pos_ns is not None:
            return self._stale_pos_ns
        return None

    def _missing_after_ms(self) -> int:
        try:
            return max(200, int(self.cfg.data.sync_missing_after_ms))
        except Exception:  # noqa: BLE001
            return 3000

    def snapshot(self) -> PlaybackSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> PlaybackSnapshot:
        st = self._state
        label = STATE_LABELS.get(st, st)
        anchor = self._anchor
        snap = PlaybackSnapshot(
            state=st, state_label=label, engaged=False,
            session_id=self._session_id, game_name=self._game_name,
            anchor_id=(anchor or {}).get("id", ""),
            anchor_no=int((anchor or {}).get("anchor_no") or 0),
            anchor_note=(anchor or {}).get("note", "") or "",
        )
        if st in (STATE_IDLE, STATE_AWAITING) or anchor is None:
            return snap
        snap.engaged = True

        now_ns = time.monotonic_ns()
        # 倒计时结束：把回放起点锚定在倒计时结束时刻，避免界面刷新间隔造成启动延迟
        if st == STATE_PLAYING and self._countdown_end_ns:
            if now_ns >= self._countdown_end_ns:
                self._play_start_ns = self._countdown_end_ns
                self._countdown_end_ns = 0
                self._countdown_total_ns = 0
            else:
                snap.countdown_remaining_ms = int(round((self._countdown_end_ns - now_ns) / 1_000_000))
                snap.countdown_total_ms = int(round(self._countdown_total_ns / 1_000_000))
        pos_ns = self._position_ns_locked(now_ns)

        # 播放越过会话心率数据末尾 → 同步失效，需要重新校准
        if st == STATE_PLAYING and pos_ns is not None:
            if self._mono:
                end_ns = int(round(self._mono[-1] * 1e9)) + self._missing_after_ms() * 1_000_000
            else:
                end_ns = int(anchor["monotonic_ns"])
            if pos_ns > end_ns:
                if self._play_start_ns:
                    self._accum_ns += max(0, now_ns - self._play_start_ns)
                self._play_start_ns = 0
                self._state = STATE_STALE
                self._stale_pos_ns = end_ns
                st = STATE_STALE
                snap.state = st
                snap.state_label = STATE_LABELS[st]
                pos_ns = end_ns

        if pos_ns is None:
            snap.missing = True
            snap.missing_reason = "回放尚未校准"
            return snap

        snap.position_mono_ns = pos_ns
        base_ns = int(anchor["monotonic_ns"])
        delta_ms = int(round((pos_ns - base_ns) / 1_000_000))
        anchor_elapsed = anchor.get("session_elapsed_ms")
        snap.elapsed_ms = int(anchor_elapsed) + delta_ms if anchor_elapsed is not None else delta_ms
        snap.offset_ms = int(round(self._offset_ns / 1_000_000))

        # 阶段名：回放状态
        if st == STATE_PLAYING:
            snap.phase_label = "回放"
        elif st == STATE_CALIBRATED:
            snap.phase_label = "回放 · 已暂停"
        else:
            snap.phase_label = "回放 · 同步失效"

        max_age_ms = self._missing_after_ms()
        t_sec = pos_ns / 1e9
        if not self._samples:
            snap.missing = True
            snap.missing_reason = "该会话没有可用的心率采样"
            return snap
        idx = bisect.bisect_right(self._mono, t_sec) - 1
        if idx < 0:
            snap.missing = True
            snap.missing_reason = "当前时间早于该会话首条心率采样"
            return snap
        sample = self._samples[idx]
        snap.phase = sample.get("phase", "") or ""
        age_ms = (t_sec - self._mono[idx]) * 1000.0
        if age_ms > max_age_ms:
            snap.missing = True
            snap.missing_reason = f"数据缺失（最近采样在 {age_ms / 1000.0:.1f} 秒前）"
            return snap
        if sample.get("validity") != "valid" or sample.get("bpm") is None:
            snap.missing = True
            snap.missing_reason = "数据缺失（无有效心率信号）"
            return snap
        if st == STATE_STALE:
            snap.missing = True
            snap.missing_reason = "已超出会话心率数据范围，需重新校准"
            snap.phase_label = "回放 · 同步失效"
            return snap
        snap.bpm = int(sample["bpm"])
        snap.missing = False
        snap.missing_reason = ""
        return snap
