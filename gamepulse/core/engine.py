"""记录引擎：所有采样/事件/阶段状态在单一后台线程中顺序处理。

线程模型：
    WS 线程  ──queue──▶  RecordEngine 线程 ──transaction──▶ SQLite(写连接)
    keyboard 线程(快捷键) ──queue──▶  RecordEngine 线程
    音频回调线程 ──queue──▶  RecordEngine 线程（回填音效实际开始时间）
    UI 线程  ──snapshot() 只读──  显示状态；控制命令通过 _call() 同步等待结果

单调时钟（time.monotonic）负责所有会话内相对时间，系统时间调整不影响时间轴。
"""
from __future__ import annotations

import copy
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from . import stats as stats_mod
from .config import ConfigStore, effective_gap_threshold_ms
from .database import Database, iso_local, iso_utc
from .protocol import ParsedMessage
from .ws_client import STATE_DISCONNECTED  # noqa: F401

log = logging.getLogger(__name__)

PHASE_IDLE = "idle"
PHASE_BASELINE = "baseline"
PHASE_GAMING = "gaming"
PHASE_PAUSED = "paused"
PHASE_RECOVERY = "recovery"

RECORDING_PHASES = (PHASE_BASELINE, PHASE_GAMING, PHASE_PAUSED, PHASE_RECOVERY)


@dataclass
class EngineState:
    phase: str = PHASE_IDLE
    session_id: str = ""
    game_name: str = ""
    game_mode: str = ""
    ws_state: str = "disconnected"
    ws_detail: str = ""
    watch_connected: bool = False
    latest_bpm: Optional[int] = None
    latest_valid_bpm: Optional[int] = None
    last_recv_epoch: Optional[float] = None
    last_recv_mono: Optional[float] = None
    elapsed_ms: int = 0
    baseline_rem_ms: int = 0
    baseline_total_ms: int = 0
    recovery_rem_ms: int = 0
    recovery_total_ms: int = 0
    events_recent: list = field(default_factory=list)
    recent_anchors: list = field(default_factory=list)   # 最近创建的同步锚点（首页事件记录展示）
    live_points: list = field(default_factory=list)   # [(elapsed_s, bpm)] 当前游戏阶段
    valid_count: int = 0
    gap_count: int = 0
    message: str = ""
    last_session_summary: Optional[dict] = None
    last_anchor: Optional[dict] = None
    active_match: Optional[dict] = None
    active_match_elapsed_ms: int = 0


class RecordEngine:
    def __init__(self, db: Database, cfg: ConfigStore, audio=None):
        self.db = db
        self.cfg = cfg
        self.audio = audio
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._state = EngineState()
        self._state_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

        # ---- 当前会话内部状态（仅引擎线程访问）----
        self._sid = ""
        self._phase = PHASE_IDLE
        self._session_start_epoch = 0.0
        self._session_start_mono_ns = 0
        self._game_profile_id: Optional[int] = None
        self._game_name = ""
        self._game_mode = ""
        self._active_match: Optional[dict] = None
        self._base_start_mono = 0.0
        self._base_total_ms = 0
        self._base_phase_id: Optional[int] = None
        self._active_acc_ms = 0            # 已累计的游戏有效时长
        self._last_resume_mono = 0.0
        self._game_phase_id: Optional[int] = None
        self._game_phase_start_elapsed = 0
        self._game_duration_ms = 0
        self._pause_start_mono = 0.0
        self._pause_start_epoch = 0.0
        self._pause_phase_id: Optional[int] = None
        self._rec_start_mono = 0.0
        self._rec_total_ms = 0
        self._rec_phase_id: Optional[int] = None
        self._pending_rows: list[tuple] = []
        self._last_commit_mono = 0.0
        self._last_session_update_mono = 0.0
        self._last_valid_mono: Optional[float] = None
        self._last_valid_epoch: Optional[float] = None
        self._last_ws_mono = 0.0
        self._sound_starts: dict[str, tuple[float, float]] = {}
        self._events_recent: list[dict] = []
        self._recent_anchors: list[dict] = []
        self._live_points: list[tuple[float, int]] = []
        self._valid_count = 0
        self._gap_count = 0
        self._latest_valid_bpm: Optional[int] = None

    # ================= 生命周期 =================
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gamepulse-engine", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 4.0) -> None:
        self._stop.set()
        try:
            self._q.put(("_wake",))
        except Exception:  # noqa: BLE001
            pass
        t = self._thread
        if t and t.is_alive():
            t.join(timeout)
        self._thread = None

    def _run(self) -> None:
        log.info("engine thread started")
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                item = None
            try:
                if item is not None:
                    self._dispatch(item)
                    # 尽量排空队列再去处理定时任务
                    for _ in range(200):
                        try:
                            self._dispatch(self._q.get_nowait())
                        except queue.Empty:
                            break
                self._tick(time.monotonic(), time.time())
            except Exception:  # noqa: BLE001
                log.exception("engine loop error")
        try:
            self._flush_samples()
            self.db.commit()
        except Exception:  # noqa: BLE001
            log.exception("engine final flush error")
        log.info("engine thread stopped")

    # ================= 外部投递入口（任意线程，快速返回）=================
    def post_ws_message(self, parsed: ParsedMessage, mono: float, utc: float) -> None:
        self._q.put(("sample", parsed, mono, utc))

    def post_ws_state(self, state: str, detail: str) -> None:
        self._q.put(("ws_state", state, detail, time.time()))

    def post_event(self, et: dict, uid: str, mono: float, utc: float,
                   sound_requested: bool, source: str = "hotkey") -> None:
        self._q.put(("event", dict(et), uid, mono, utc, sound_requested, source))

    def post_sound_started(self, uid: str, mono: float, utc: float) -> None:
        self._q.put(("sound_started", uid, mono, utc))

    def post_message(self, text: str) -> None:
        self._q.put(("ui_msg", text))

    def post_bound_action(self, et: dict, uid: str, mono_ns: int, utc: float,
                          sound_requested: bool, source: str = "hotkey") -> None:
        """绑定功能的事件行（开始/结束对局）：捕获时间戳后入队，由引擎原子执行功能并记事件。"""
        self._q.put(("bound_action", dict(et), uid, int(mono_ns), float(utc),
                     bool(sound_requested), str(source)))

    def post_anchor_request(self, mono_ns: int, utc: float, source: str = "hotkey") -> None:
        """快捷键/界面调用：尽快入队，由引擎线程按单调时钟计算会话时间并落库。"""
        self._q.put(("anchor", int(mono_ns), float(utc), str(source)))

    def has_active_session(self) -> bool:
        """轻量查询（不拷贝快照）：当前是否在会话记录阶段。"""
        return self._phase != PHASE_IDLE and bool(self._sid)

    # ================= 控制命令（同步） =================
    def _call(self, name: str, **kwargs) -> Any:
        holder: dict[str, Any] = {}
        ev = threading.Event()
        self._q.put(("cmd", name, kwargs, holder, ev))
        if not ev.wait(10.0):
            return {"ok": False, "error": "引擎响应超时"}
        return holder.get("result", {"ok": False, "error": "无结果"})

    def start_session(self, profile: dict, event_types: list[dict], game_mode: str = "",
                      baseline_seconds: int = 0, recovery_seconds: int = 0,
                      notes: str = "") -> dict:
        return self._call("start_session", profile=profile, event_types=event_types,
                          game_mode=game_mode, baseline_seconds=baseline_seconds,
                          recovery_seconds=recovery_seconds, notes=notes)

    def pause(self) -> dict:
        return self._call("pause")

    def resume(self) -> dict:
        return self._call("resume")

    def end_session(self, enter_recovery: bool = False, recovery_seconds: int = 0,
                    auto_end_active_match: bool = False) -> dict:
        return self._call("end_session", enter_recovery=enter_recovery,
                          recovery_seconds=recovery_seconds,
                          auto_end_active_match=bool(auto_end_active_match))

    def start_match(self) -> dict:
        return self._call("start_match")

    def end_match(self) -> dict:
        return self._call("end_match")

    def finish_recovery(self) -> dict:
        return self._call("finish_recovery")

    def skip_baseline(self) -> dict:
        return self._call("skip_baseline")

    def recover_session(self, sid: str, mode: str) -> dict:
        return self._call("recover_session", sid=sid, mode=mode)

    def snapshot(self) -> EngineState:
        with self._state_lock:
            return copy.deepcopy(self._state)

    def is_gaming(self) -> bool:
        return self._phase == PHASE_GAMING

    def current_phase(self) -> str:
        return self._phase

    # ================= 分发 =================
    def _dispatch(self, item: tuple) -> None:
        kind = item[0]
        if kind == "sample":
            self._on_sample(item[1], item[2], item[3])
        elif kind == "ws_state":
            self._on_ws_state(item[1], item[2], item[3])
        elif kind == "event":
            self._on_event(item[1], item[2], item[3], item[4], item[5], item[6])
        elif kind == "sound_started":
            self._on_sound_started(item[1], item[2], item[3])
        elif kind == "ui_msg":
            self._set(message=str(item[1]))
        elif kind == "bound_action":
            self._on_bound_action(item[1], item[2], item[3], item[4], item[5], item[6])
        elif kind == "anchor":
            self._on_anchor(item[1], item[2], item[3] if len(item) > 3 else "hotkey")
        elif kind == "cmd":
            self._on_command(item[1], item[2], item[3], item[4])
        elif kind == "_wake":
            pass

    def _on_command(self, name: str, kw: dict, holder: dict, ev: threading.Event) -> None:
        try:
            fn = getattr(self, f"_cmd_{name}", None)
            if fn is None:
                res = {"ok": False, "error": f"未知命令 {name}"}
            else:
                res = fn(**kw)
        except Exception as exc:  # noqa: BLE001
            log.exception("command %s failed", name)
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        holder["result"] = res
        ev.set()

    # ================= WebSocket 状态 =================
    def _on_ws_state(self, state: str, detail: str, epoch: float) -> None:
        self._state.ws_state = state
        self._state.ws_detail = detail
        self.db.add_connection_log(state, detail)
        if state == "connected":
            self._last_ws_mono = time.monotonic()
            self._set(ws_state=state, ws_detail=detail)
        else:
            self._state.watch_connected = False
            self._set(ws_state=state, ws_detail=detail)

    # ================= 采样 =================
    def _on_sample(self, parsed: ParsedMessage, mono: float, utc: float) -> None:
        st = self._state
        st.last_recv_epoch = utc
        st.last_recv_mono = mono
        if parsed.connected is not None:
            st.watch_connected = bool(parsed.connected)
        if parsed.is_valid:
            st.latest_bpm = parsed.heart_rate
            self._latest_valid_bpm = parsed.heart_rate
            st.latest_valid_bpm = parsed.heart_rate
        else:
            st.latest_bpm = None

        phase = self._phase
        if phase not in RECORDING_PHASES or not self._sid:
            return

        if phase == PHASE_BASELINE:
            elapsed = int(round((mono - self._base_start_mono) * 1000))
        elif phase == PHASE_GAMING:
            elapsed = self._gaming_elapsed_ms(mono)
        elif phase == PHASE_PAUSED:
            elapsed = None
        else:  # recovery
            elapsed = int(round((mono - self._rec_start_mono) * 1000))

        self._pending_rows.append((
            self._sid, phase, iso_utc(utc), iso_local(utc), utc, elapsed,
            parsed.heart_rate, parsed.raw[:4000], parsed.validity, mono))

        if parsed.is_valid:
            if phase in (PHASE_BASELINE, PHASE_GAMING, PHASE_RECOVERY):
                if self._last_valid_mono is not None:
                    gap_ms = (mono - self._last_valid_mono) * 1000.0
                    if gap_ms > effective_gap_threshold_ms(self.cfg.data) and self._last_valid_epoch is not None:
                        self.db.insert_gap(self._sid, phase, self._last_valid_epoch, utc,
                                           reason="接收中断")
                        self._gap_count += 1
                self._last_valid_mono = mono
                self._last_valid_epoch = utc
            if phase == PHASE_GAMING:
                self._valid_count += 1
                p = (round((elapsed or 0) / 1000.0, 3), int(parsed.heart_rate))
                self._live_points.append(p)
                if len(self._live_points) > 1800:
                    self._live_points = self._live_points[-1800:]
                st.live_points = self._live_points

    def _gaming_elapsed_ms(self, mono: float) -> int:
        if self._phase == PHASE_GAMING:
            return self._active_acc_ms + int(round((mono - self._last_resume_mono) * 1000))
        if self._phase == PHASE_PAUSED:
            return self._active_acc_ms
        if self._phase == PHASE_RECOVERY:
            return self._game_duration_ms
        return 0

    # ================= 录像同步锚点 =================
    @staticmethod
    def _fmt_anchor_time(ms: Optional[int]) -> str:
        if ms is None:
            return "--:--"
        sign = "-" if ms < 0 else ""
        total = abs(int(ms)) // 1000
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m:02d}:{s:02d}"

    def _anchor_session_elapsed_ms(self, mono: float) -> Optional[int]:
        """锚点对应的会话时间轴坐标（秒级换算，仅作展示辅助）。

        gaming: 有效游戏时间（暂停不推进）；baseline: 负值（-基线剩余到 0）；
        paused: 当前累计有效时间；recovery: 游戏结束时长 + 恢复经过时间。
        """
        if self._phase == PHASE_GAMING:
            return int(self._gaming_elapsed_ms(mono))
        if self._phase == PHASE_BASELINE:
            el = int(round((mono - self._base_start_mono) * 1000))
            return el - int(self._base_total_ms)
        if self._phase == PHASE_PAUSED:
            return int(self._active_acc_ms)
        if self._phase == PHASE_RECOVERY:
            el = int(round((mono - self._rec_start_mono) * 1000))
            return int(self._game_duration_ms) + el
        return None

    def _on_anchor(self, mono_ns: int, utc: float, source: str = "hotkey") -> None:
        """创建同步锚点：在当前心率会话/对局中保存时钟锚点（不修改原始心率数据）。"""
        if self._phase == PHASE_IDLE or not self._sid:
            log.info("anchor ignored: no active session")
            self._set(message="未开始心率会话，无法创建同步锚点")
            return
        if not self._active_match:
            log.info("anchor ignored: no active match")
            self._set(message="当前没有进行中的对局，无法创建同步锚点（请先开始对局）")
            return
        mono = mono_ns / 1e9
        elapsed = self._anchor_session_elapsed_ms(mono)
        try:
            anchor = self.db.create_sync_anchor(
                self._sid, mono_ns, utc, phase=self._phase, session_elapsed_ms=elapsed,
                match_id=self._active_match["id"])
        except Exception:  # noqa: BLE001
            log.exception("create sync anchor failed")
            self._set(message="创建同步锚点失败，请检查日志")
            return
        self.db.add_connection_log("sync_anchor", f"{self._sid}#{anchor['anchor_no']}")
        recent = {
            "id": anchor["id"],
            "name": f"同步锚点 #{anchor['anchor_no']}",
            "elapsed_ms": elapsed,
            "epoch": utc,
            "color": "#B388FF",
            "heart_rate": self._latest_valid_bpm,
            "source": source if source in ("hotkey", "manual") else "hotkey",
            "anchor_no": anchor["anchor_no"],
            "match_id": anchor.get("match_id"),
            "match_no": self._active_match.get("match_no"),
            "is_anchor": True,
        }
        self._recent_anchors.append(recent)
        if len(self._recent_anchors) > 30:
            self._recent_anchors = self._recent_anchors[-30:]
        self._set(
            message=f"已创建同步锚点 #{anchor['anchor_no']}（{self._fmt_anchor_time(elapsed)}）"
                    f" · GP 已记录，Steam 标记请以 Steam 界面为准",
            last_anchor=anchor, recent_anchors=list(self._recent_anchors))
        log.info("sync anchor created: session=%s no=%s phase=%s elapsed_ms=%s mono_ns=%s",
                 self._sid, anchor["anchor_no"], self._phase, elapsed, mono_ns)

    # ================= 游戏对局（Match） =================
    def _continuous_elapsed_ms(self, utc: float) -> Optional[int]:
        """连续会话时间（含暂停/休息，按会话开始起的墙上时间计算），仅作展示/排序。"""
        if self._session_start_epoch:
            return max(0, int(round((utc - self._session_start_epoch) * 1000)))
        return None

    def _do_end_match(self, mono_ns: int, utc: float) -> Optional[dict]:
        if not self._active_match:
            self._set(message="当前没有进行中的对局，无法结束对局")
            log.info("end match ignored: no active match")
            return None
        match = self._active_match
        try:
            self.db.end_match(
                match["id"], utc, end_utc=iso_utc(utc), end_local=iso_local(utc),
                end_elapsed_ms=self._continuous_elapsed_ms(utc), end_mono_ns=int(mono_ns))
        except Exception:  # noqa: BLE001
            log.exception("end match failed")
            self._set(message="结束对局失败，请检查日志")
            return None
        self._active_match = None
        self.db.add_connection_log("match_end", f"{self._sid}#{match.get('match_no')}")
        duration_ms = max(0, int(round((utc - float(match.get("start_epoch") or utc)) * 1000)))
        self._sync_state(mono_ns / 1e9, utc)
        self._set(message=f"已结束对局 #{match.get('match_no')}（{self._fmt_anchor_time(duration_ms)}）")
        log.info("match ended: session=%s match=%s no=%s duration_ms=%s",
                 self._sid, match["id"], match.get("match_no"), duration_ms)
        return {"ok": True, "match": match, "duration_ms": duration_ms}

    def _do_start_match(self, mono_ns: int, utc: float) -> Optional[dict]:
        if self._phase == PHASE_IDLE or not self._sid:
            self._set(message="未开始心率会话，请先启动心率采集")
            log.info("start match ignored: no active session")
            return None
        if self._phase != PHASE_GAMING:
            self._set(message="只有游戏记录中阶段才能开始对局")
            log.info("start match ignored: phase=%s", self._phase)
            return None
        ended = None
        if self._active_match:
            # 已有进行中对局：直接自动结束上一场并开始新一场（不静默覆盖）
            ended = self._do_end_match(mono_ns, utc)
            if not ended or self._active_match is not None:
                return None
        try:
            match = self.db.create_match(
                self._sid, utc, game_profile_id=self._game_profile_id,
                game_name=self._game_name, game_mode=self._game_mode,
                start_utc=iso_utc(utc), start_local=iso_local(utc),
                start_elapsed_ms=self._continuous_elapsed_ms(utc),
                start_mono_ns=int(mono_ns), note="")
        except Exception:  # noqa: BLE001
            log.exception("start match failed")
            self._set(message="开始对局失败，请检查日志")
            return None
        self._active_match = match
        self.db.add_connection_log("match_start", f"{self._sid}#{match['match_no']}")
        self._sync_state(mono_ns / 1e9, utc)
        if ended:
            msg = (f"已自动结束上一场对局 #{ended['match'].get('match_no')}，"
                   f"并开始对局 #{match['match_no']}")
        else:
            msg = f"已开始对局 #{match['match_no']}"
        self._set(message=msg)
        log.info("match started: session=%s match=%s no=%s", self._sid, match["id"], match["match_no"])
        return {"ok": True, "match": match, "auto_ended": ended["match"] if ended else None}

    def _cmd_start_match(self) -> dict:
        mono_ns = time.monotonic_ns()
        utc = time.time()
        res = self._do_start_match(mono_ns, utc)
        if not res:
            return {"ok": False, "error": self._state.message or "无法开始对局"}
        return res

    def _cmd_end_match(self) -> dict:
        if self._phase != PHASE_GAMING:
            self._set(message="只有游戏记录中阶段才能结束对局")
            return {"ok": False, "error": "只有游戏记录中阶段才能结束对局"}
        mono_ns = time.monotonic_ns()
        utc = time.time()
        res = self._do_end_match(mono_ns, utc)
        if not res:
            return {"ok": False, "error": self._state.message or "无法结束对局"}
        return res

    # ================= 事件 =================
    def _record_event(self, et: dict, uid: str, mono: float, utc: float,
                      sound_requested: bool, source: str,
                      match_id: Optional[str] = None,
                      match_no: Optional[int] = None) -> None:
        elapsed = self._gaming_elapsed_ms(mono)
        ev = {
            "id": uid,
            "session_id": self._sid,
            "match_id": match_id,
            "event_type_id": et.get("id"),
            "event_name_snapshot": et.get("name", "事件"),
            "color_snapshot": et.get("color", "#4FC3F7"),
            "timestamp_utc": iso_utc(utc),
            "timestamp_epoch": utc,
            "elapsed_ms": elapsed,
            "phase": PHASE_GAMING,
            "heart_rate": self._latest_valid_bpm,
            "sound_played": 0,
            "sound_play_timestamp": None,
            "sound_play_mono": None,
            "notes": "",
            "source": source,
        }
        pending_sound = self._sound_starts.pop(uid, None)
        if pending_sound and sound_requested:
            ev["sound_played"] = 1
            ev["sound_play_mono"] = pending_sound[0]
            ev["sound_play_timestamp"] = iso_utc(pending_sound[1])
        self.db.insert_event(ev)
        self._events_recent.append({
            "id": uid, "name": ev["event_name_snapshot"], "elapsed_ms": elapsed,
            "epoch": utc, "color": ev["color_snapshot"], "heart_rate": ev["heart_rate"],
            "source": source, "match_id": match_id, "match_no": match_no,
        })
        if len(self._events_recent) > 30:
            self._events_recent = self._events_recent[-30:]
        self._state.events_recent = self._events_recent

    def _on_event(self, et: dict, uid: str, mono: float, utc: float,
                  sound_requested: bool, source: str) -> None:
        if self._phase != PHASE_GAMING or not self._sid:
            log.info("event ignored, phase=%s", self._phase)
            return
        match_id = self._active_match["id"] if self._active_match else None
        match_no = self._active_match.get("match_no") if self._active_match else None
        self._record_event(et, uid, mono, utc, sound_requested, source,
                           match_id=match_id, match_no=match_no)

    def _on_bound_action(self, et: dict, uid: str, mono_ns: int, utc: float,
                         sound_requested: bool, source: str) -> None:
        """事件行绑定的对局功能：执行动作，同时把该行作为普通事件记录。"""
        func = et.get("bind_function") or ""
        if self._phase == PHASE_IDLE or not self._sid:
            self._set(message="未开始心率会话，请先启动心率采集")
            log.info("bound action ignored: no active session, func=%s", func)
            return
        if self._phase != PHASE_GAMING:
            self._set(message="只有游戏记录中阶段才能执行对局操作")
            log.info("bound action ignored: phase=%s func=%s", self._phase, func)
            return
        mono = mono_ns / 1e9
        if func == "match_start":
            res = self._do_start_match(mono_ns, utc)
            if not res or not res.get("ok"):
                return
            self._record_event(et, uid, mono, utc, sound_requested, source,
                               match_id=res["match"]["id"],
                               match_no=res["match"].get("match_no"))
        elif func == "match_end":
            res = self._do_end_match(mono_ns, utc)
            if not res or not res.get("ok"):
                return
            self._record_event(et, uid, mono, utc, sound_requested, source,
                               match_id=res["match"]["id"],
                               match_no=res["match"].get("match_no"))
        else:
            match_id = self._active_match["id"] if self._active_match else None
            match_no = self._active_match.get("match_no") if self._active_match else None
            self._record_event(et, uid, mono, utc, sound_requested, source,
                               match_id=match_id, match_no=match_no)

    def _on_sound_started(self, uid: str, mono: float, utc: float) -> None:
        ev = self.db.get_event(uid)
        if ev is None:
            self._sound_starts[uid] = (mono, utc)
            if len(self._sound_starts) > 200:
                self._sound_starts.clear()
            return
        self.db.update_event(uid, sound_played=1, sound_play_mono=mono,
                             sound_play_timestamp=iso_utc(utc))

    # ================= 命令实现 =================
    def _cmd_start_session(self, profile: dict, event_types: list[dict], game_mode: str = "",
                           baseline_seconds: int = 0, recovery_seconds: int = 0,
                           notes: str = "") -> dict:
        if self._phase != PHASE_IDLE:
            return {"ok": False, "error": "已有正在进行的会话"}
        mono, utc = time.monotonic(), time.time()
        sid = str(uuid.uuid4())
        snapshot = {"profile": {k: v for k, v in profile.items() if k != "profile_snapshot_obj"},
                    "event_types": [dict(x) for x in event_types]}
        self.db.create_session(
            sid, game_profile_id=profile.get("id"), game_name=profile.get("game_name", ""),
            game_mode=game_mode, start_time_utc=iso_utc(utc), start_time_local=iso_local(utc),
            start_epoch=utc, start_mono_ns=int(round(mono * 1e9)), status="recording",
            notes=notes, profile_snapshot=snapshot)
        self._reset_runtime()
        self._sid = sid
        self._session_start_epoch = utc
        self._session_start_mono_ns = int(round(mono * 1e9))
        self._game_profile_id = profile.get("id")
        self._game_name = profile.get("game_name", "")
        self._game_mode = game_mode
        self._last_commit_mono = mono
        self._last_session_update_mono = mono
        if int(baseline_seconds) > 0:
            self._phase = PHASE_BASELINE
            self._base_total_ms = int(baseline_seconds) * 1000
            self._base_start_mono = mono
            self._base_phase_id = self.db.insert_phase(sid, PHASE_BASELINE, utc, 0)
            msg = f"赛前基线记录中（{int(baseline_seconds)} 秒）"
        else:
            self._begin_gaming(mono, utc)
            msg = "游戏记录已开始"
        self._sync_state(mono, utc)
        self._set(message=msg, events_recent=[], recent_anchors=[], last_session_summary=None,
                  active_match=None, active_match_elapsed_ms=0)
        self.db.add_connection_log("session_start", sid)
        return {"ok": True, "session_id": sid, "phase": self._phase}

    def _cmd_pause(self) -> dict:
        if self._phase != PHASE_GAMING:
            return {"ok": False, "error": "只有游戏记录阶段可以暂停"}
        mono, utc = time.monotonic(), time.time()
        self._active_acc_ms = self._gaming_elapsed_ms(mono)
        self._game_duration_ms = self._active_acc_ms
        if self._game_phase_id is not None:
            self.db.close_phase(self._game_phase_id, utc, self._active_acc_ms,
                                self._active_acc_ms - self._game_phase_start_elapsed)
            self._game_phase_id = None
        self._pause_phase_id = self.db.insert_phase(self._sid, PHASE_PAUSED, utc, self._active_acc_ms)
        self._pause_start_mono = mono
        self._pause_start_epoch = utc
        self._phase = PHASE_PAUSED
        self._reset_gap_tracker()
        self.db.update_session(self._sid, duration_ms=self._active_acc_ms, status="paused")
        self._flush_samples()
        self._sync_state(mono, utc)
        self._set(message="已暂停（暂停时间不计入有效游戏时长）")
        return {"ok": True, "elapsed_ms": self._active_acc_ms}

    def _cmd_resume(self) -> dict:
        if self._phase != PHASE_PAUSED:
            return {"ok": False, "error": "当前未处于暂停状态"}
        mono, utc = time.monotonic(), time.time()
        if self._pause_phase_id is not None:
            self.db.close_phase(self._pause_phase_id, utc, self._active_acc_ms,
                                int(round((mono - self._pause_start_mono) * 1000)))
            self._pause_phase_id = None
        self._game_phase_id = self.db.insert_phase(self._sid, PHASE_GAMING, utc, self._active_acc_ms)
        self._game_phase_start_elapsed = self._active_acc_ms
        self._last_resume_mono = mono
        self._phase = PHASE_GAMING
        self._reset_gap_tracker()
        self.db.update_session(self._sid, status="recording")
        self._sync_state(mono, utc)
        self._set(message="已恢复记录")
        return {"ok": True, "elapsed_ms": self._active_acc_ms}

    def _cmd_end_session(self, enter_recovery: bool = False, recovery_seconds: int = 0,
                         auto_end_active_match: bool = False) -> dict:
        if self._phase not in (PHASE_GAMING, PHASE_PAUSED):
            return {"ok": False, "error": "当前没有可结束的游戏记录"}
        mono, utc = time.monotonic(), time.time()
        if self._active_match and not auto_end_active_match:
            return {"ok": False, "error": "当前对局进行中，请先结束对局或确认自动结束",
                    "code": "active_match", "active_match": self._active_match}
        if self._active_match:
            ended = self._do_end_match(int(round(mono * 1e9)), utc)
            if not ended:
                return {"ok": False, "error": "自动结束当前对局失败，请重试"}
        if self._phase == PHASE_PAUSED:
            if self._pause_phase_id is not None:
                self.db.close_phase(self._pause_phase_id, utc, self._active_acc_ms,
                                    int(round((mono - self._pause_start_mono) * 1000)))
                self._pause_phase_id = None
            active = self._active_acc_ms
        else:
            active = self._gaming_elapsed_ms(mono)
            if self._game_phase_id is not None:
                self.db.close_phase(self._game_phase_id, utc, active,
                                    active - self._game_phase_start_elapsed)
                self._game_phase_id = None
            # 结束前的尾部中断
            if self._last_valid_mono is not None and self._last_valid_epoch is not None:
                if (mono - self._last_valid_mono) * 1000.0 > effective_gap_threshold_ms(self.cfg.data):
                    self.db.insert_gap(self._sid, PHASE_GAMING, self._last_valid_epoch, utc,
                                       reason="结束前无有效数据")
                    self._gap_count += 1
        self._active_acc_ms = active
        self._game_duration_ms = active
        self._flush_samples()
        self.db.update_session(self._sid, duration_ms=active, end_bpm=self._latest_valid_bpm)
        self.db.add_connection_log("session_end_record", self._sid)
        if enter_recovery and int(recovery_seconds) > 0:
            self._rec_total_ms = int(recovery_seconds) * 1000
            self._rec_start_mono = mono
            self._rec_phase_id = self.db.insert_phase(self._sid, PHASE_RECOVERY, utc, 0)
            self._phase = PHASE_RECOVERY
            self._reset_gap_tracker()
            self._sync_state(mono, utc)
            self._set(message=f"赛后恢复期监测中（{int(recovery_seconds)} 秒）")
            return {"ok": True, "phase": PHASE_RECOVERY, "game_duration_ms": active}
        return self._finalize(mono, utc)

    def _cmd_finish_recovery(self) -> dict:
        if self._phase != PHASE_RECOVERY:
            if self._phase == PHASE_IDLE and self._state.last_session_summary:
                return {"ok": True, "session_id": self._state.last_session_summary.get("session_id")}
            return {"ok": False, "error": "当前不在恢复期"}
        return self._finalize(time.monotonic(), time.time())

    def _cmd_skip_baseline(self) -> dict:
        if self._phase != PHASE_BASELINE:
            return {"ok": False, "error": "当前不在基线阶段"}
        mono, utc = time.monotonic(), time.time()
        self._begin_gaming(mono, utc)
        self._sync_state(mono, utc)
        return {"ok": True, "phase": self._phase}

    def _cmd_recover_session(self, sid: str, mode: str) -> dict:
        if self._phase != PHASE_IDLE:
            return {"ok": False, "error": "请先结束当前会话再恢复历史会话"}
        row = self.db.get_session(sid)
        if not row:
            return {"ok": False, "error": "会话不存在"}
        monoch = time.monotonic()
        utc = time.time()
        phases = self.db.list_phases(sid)
        samples = [s for s in self.db.get_samples(sid, ["gaming"]) if s.get("elapsed_ms") is not None]
        last_elapsed = max([s["elapsed_ms"] for s in samples], default=0)
        # 计算已完成的有效游戏时长
        acc = 0
        open_gaming_phase = None
        for ph in phases:
            if ph["phase"] == PHASE_GAMING:
                if ph.get("duration_ms") is not None:
                    acc += int(ph["duration_ms"])
                else:
                    open_gaming_phase = ph
                    acc += max(0, last_elapsed - int(ph.get("start_elapsed_ms") or 0))
        acc = max(acc, int(row.get("duration_ms") or 0), last_elapsed)

        if mode == "finalize":
            # 关闭未完成对局（截到会话末尾）
            for m in self.db.list_active_matches(sid):
                self.db.end_match(m["id"], utc, end_utc=iso_utc(utc), end_local=iso_local(utc),
                                  end_elapsed_ms=max(0, int(round((utc - float(row.get("start_epoch") or utc)) * 1000))),
                                  end_mono_ns=None)
            # 关闭所有未结束阶段
            for ph in phases:
                if ph.get("end_utc") is None:
                    self.db.close_phase(ph["id"], utc, ph.get("start_elapsed_ms"),
                                        max(0, last_elapsed - int(ph.get("start_elapsed_ms") or 0)))
            ev_count = len(self.db.list_events(sid))
            res = stats_mod.compute_and_update_session(
                self.db, sid, expected_interval_ms=self.cfg.data.expected_interval_ms,
                status="interrupted",
                extra={"end_time_utc": iso_utc(utc), "end_time_local": iso_local(utc),
                       "end_epoch": utc, "duration_ms": acc, "event_count": ev_count})
            self.db.add_connection_log("session_recovered_finalize", sid)
            return {"ok": True, "session_id": sid, "mode": "finalize", "stats": res}

        # mode == resume：把会话恢复为“暂停”状态，用户再点恢复才计入新时间
        for ph in phases:
            if ph.get("end_utc") is None:
                self.db.close_phase(ph["id"], utc, ph.get("start_elapsed_ms"),
                                    max(0, last_elapsed - int(ph.get("start_elapsed_ms") or 0)))
        self._reset_runtime()
        self._sid = sid
        self._session_start_epoch = row.get("start_epoch") or utc
        self._session_start_mono_ns = int(row.get("start_mono_ns") or 0)
        self._game_profile_id = row.get("game_profile_id")
        self._game_name = row.get("game_name", "")
        self._game_mode = row.get("game_mode", "")
        self._active_match = self.db.get_active_match(sid)
        self._active_acc_ms = int(acc)
        self._game_duration_ms = int(acc)
        self._phase = PHASE_PAUSED
        self._pause_start_mono = monoch
        self._pause_start_epoch = utc
        self._pause_phase_id = self.db.insert_phase(sid, PHASE_PAUSED, utc, self._active_acc_ms)
        self._pending_rows = []
        self._last_commit_mono = monoch
        self._last_session_update_mono = monoch
        self.db.update_session(sid, status="paused", duration_ms=self._active_acc_ms)
        self.db.add_connection_log("session_recovered_resume", sid)

        # 恢复最近事件列表（带对局归属，供首页标注）
        match_nos = {m["id"]: m.get("match_no") for m in self.db.list_matches_asc(sid)}
        recent = []
        for ev in self.db.list_events(sid)[-30:]:
            recent.append({"id": ev["id"], "name": ev["event_name_snapshot"],
                           "elapsed_ms": ev["elapsed_ms"], "epoch": ev["timestamp_epoch"],
                           "color": ev["color_snapshot"], "heart_rate": ev["heart_rate"],
                           "source": ev["source"], "match_id": ev.get("match_id"),
                           "match_no": match_nos.get(ev.get("match_id"))})
        self._events_recent = recent
        # 恢复已创建的同步锚点（首页事件记录展示）
        anchor_recent = []
        for a in self.db.list_sync_anchors(sid)[-30:]:
            anchor_recent.append({
                "id": a["id"], "name": f"同步锚点 #{a['anchor_no']}",
                "elapsed_ms": a.get("session_elapsed_ms"), "epoch": a.get("wall_clock_epoch") or 0.0,
                "color": "#B388FF", "heart_rate": None, "source": "hotkey",
                "anchor_no": a.get("anchor_no"), "match_id": a.get("match_id"),
                "match_no": match_nos.get(a.get("match_id")), "is_anchor": True,
            })
        self._recent_anchors = anchor_recent
        # 恢复实时曲线
        pts = []
        for s in samples[-1800:]:
            if s.get("validity") == "valid" and s.get("bpm") is not None:
                pts.append((round((s["elapsed_ms"] or 0) / 1000.0, 3), int(s["bpm"])))
        self._live_points = pts
        self._sync_state(monoch, utc)
        self._set(message="已恢复未完成会话（当前为暂停状态，点击“恢复”继续记录）",
                  events_recent=recent, recent_anchors=list(anchor_recent))
        return {"ok": True, "session_id": sid, "mode": "resume", "phase": PHASE_PAUSED}

    # ================= 阶段与结束 =================
    def _begin_gaming(self, mono: float, utc: float) -> None:
        if self._phase == PHASE_BASELINE and self._base_phase_id is not None:
            dur = int(round((mono - self._base_start_mono) * 1000))
            self.db.close_phase(self._base_phase_id, utc, dur, dur)
            self.db.update_session(self._sid, baseline_duration_ms=dur)
            self._base_phase_id = None
        self._phase = PHASE_GAMING
        self._active_acc_ms = 0
        self._last_resume_mono = mono
        self._game_duration_ms = 0
        self._game_phase_id = self.db.insert_phase(self._sid, PHASE_GAMING, utc, 0)
        self._game_phase_start_elapsed = 0
        self._reset_gap_tracker()

    def _finalize(self, mono: float, utc: float) -> dict:
        sid = self._sid
        if self._active_match:
            self._do_end_match(int(round(mono * 1e9)), utc)
        if self._phase == PHASE_RECOVERY and self._rec_phase_id is not None:
            dur = int(round((mono - self._rec_start_mono) * 1000))
            self.db.close_phase(self._rec_phase_id, utc, dur, dur)
            self._rec_phase_id = None
            rec_dur = dur
        else:
            rec_dur = 0
        if self._phase == PHASE_RECOVERY:
            if self._last_valid_mono is not None and self._last_valid_epoch is not None:
                if (mono - self._last_valid_mono) * 1000.0 > effective_gap_threshold_ms(self.cfg.data):
                    self.db.insert_gap(sid, PHASE_RECOVERY, self._last_valid_epoch, utc,
                                       reason="恢复期结束前无有效数据")
        self._flush_samples()
        ev_count = len(self.db.list_events(sid))
        extra = {
            "end_time_utc": iso_utc(utc), "end_time_local": iso_local(utc), "end_epoch": utc,
            "event_count": ev_count, "duration_ms": self._game_duration_ms,
            "recovery_duration_ms": rec_dur,
        }
        res = stats_mod.compute_and_update_session(
            self.db, sid, expected_interval_ms=self.cfg.data.expected_interval_ms,
            status="completed", extra=extra)
        summary = {"session_id": sid, "stats": res, "game_name": self._game_name,
                   "game_mode": self._game_mode, "event_count": ev_count}
        self.db.add_connection_log("session_completed", sid)
        self._reset_runtime()
        self._sync_state(mono, utc)
        self._set(phase=PHASE_IDLE, session_id="", game_name="", game_mode="", elapsed_ms=0,
                  baseline_rem_ms=0, recovery_rem_ms=0, live_points=[],
                  message="会话已完成并保存，可前往历史记录复盘",
                  last_session_summary=summary)
        return {"ok": True, "phase": PHASE_IDLE, **summary}

    def _reset_runtime(self) -> None:
        self._sid = ""
        self._phase = PHASE_IDLE
        self._session_start_epoch = 0.0
        self._session_start_mono_ns = 0
        self._game_profile_id = None
        self._game_name = ""
        self._game_mode = ""
        self._active_match = None
        self._base_start_mono = 0.0
        self._base_total_ms = 0
        self._base_phase_id = None
        self._active_acc_ms = 0
        self._last_resume_mono = 0.0
        self._game_phase_id = None
        self._game_phase_start_elapsed = 0
        self._game_duration_ms = 0
        self._pause_start_mono = 0.0
        self._pause_phase_id = None
        self._rec_start_mono = 0.0
        self._rec_total_ms = 0
        self._rec_phase_id = None
        self._last_valid_mono = None
        self._last_valid_epoch = None
        self._sound_starts = {}
        self._events_recent = []
        self._recent_anchors = []
        self._live_points = []
        self._valid_count = 0
        self._gap_count = 0
        self._state.events_recent = []
        self._state.recent_anchors = []
        self._state.live_points = []
        self._state.valid_count = 0
        self._state.gap_count = 0
        self._state.last_anchor = None
        self._state.active_match = None
        self._state.active_match_elapsed_ms = 0

    def _reset_gap_tracker(self) -> None:
        self._last_valid_mono = None
        self._last_valid_epoch = None

    # ================= 定时任务 =================
    def _tick(self, mono: float, utc: float) -> None:
        if self._phase == PHASE_BASELINE:
            if (mono - self._base_start_mono) * 1000 >= self._base_total_ms:
                self._begin_gaming(mono, utc)
                self._set(message="基线完成，游戏记录已开始")
        elif self._phase == PHASE_RECOVERY:
            if (mono - self._rec_start_mono) * 1000 >= self._rec_total_ms:
                self._finalize(mono, utc)
                return
        if self._pending_rows and (mono - self._last_commit_mono) >= 0.5:
            self._flush_samples()
        if self._phase in (PHASE_GAMING, PHASE_PAUSED) and self._sid and \
                (mono - self._last_session_update_mono) >= 2.0:
            self._last_session_update_mono = mono
            try:
                dur = self._gaming_elapsed_ms(mono) if self._phase == PHASE_GAMING else self._active_acc_ms
                self.db.update_session(self._sid, duration_ms=dur)
            except Exception:  # noqa: BLE001
                log.exception("periodic session update failed")
        if self._phase in RECORDING_PHASES:
            self._sync_state(mono, utc)

    def _flush_samples(self) -> None:
        if self._pending_rows:
            rows = self._pending_rows
            self._pending_rows = []
            self.db.insert_samples(rows, commit=True)
        else:
            self.db.commit()
        self._last_commit_mono = time.monotonic()

    def _sync_state(self, mono: float, utc: float) -> None:
        st = self._state
        st.phase = self._phase
        st.session_id = self._sid
        st.game_name = self._game_name
        st.game_mode = self._game_mode
        if self._phase == PHASE_BASELINE:
            el = int(round((mono - self._base_start_mono) * 1000))
            st.baseline_total_ms = self._base_total_ms
            st.baseline_rem_ms = max(0, self._base_total_ms - el)
            st.elapsed_ms = 0
        else:
            st.baseline_rem_ms = 0
            st.baseline_total_ms = 0
            st.elapsed_ms = self._gaming_elapsed_ms(mono)
        if self._phase == PHASE_RECOVERY:
            el = int(round((mono - self._rec_start_mono) * 1000))
            st.recovery_total_ms = self._rec_total_ms
            st.recovery_rem_ms = max(0, self._rec_total_ms - el)
        else:
            st.recovery_rem_ms = 0
            st.recovery_total_ms = 0
        st.events_recent = self._events_recent
        st.recent_anchors = self._recent_anchors
        st.live_points = self._live_points
        st.valid_count = self._valid_count
        st.gap_count = self._gap_count
        st.latest_valid_bpm = self._latest_valid_bpm
        st.active_match = copy.deepcopy(self._active_match) if self._active_match else None
        if self._active_match:
            try:
                st.active_match_elapsed_ms = max(
                    0, int(round((utc - float(self._active_match.get("start_epoch") or utc)) * 1000)))
            except Exception:  # noqa: BLE001
                st.active_match_elapsed_ms = 0
        else:
            st.active_match_elapsed_ms = 0

    def _update_fields(self, **kw: Any) -> None:
        with self._state_lock:
            for k, v in kw.items():
                if hasattr(self._state, k):
                    setattr(self._state, k, v)

    def _set(self, **kw: Any) -> None:
        with self._state_lock:
            for k, v in kw.items():
                if hasattr(self._state, k):
                    setattr(self._state, k, copy.deepcopy(v) if isinstance(v, (list, dict)) else v)


def fire_event(engine: RecordEngine, audio, et: dict, source: str = "hotkey") -> Optional[str]:
    """快捷键或界面按钮触发事件的统一入口（任意线程可调用，立即返回）。

    1. 立即捕获单调节点与系统时间
    2. 若启用音效则非阻塞入队播放（失败不影响事件记录）
    3. 事件投递到记录引擎保存
    """
    if et.get("enabled") is False or et.get("enabled") == 0:
        return None
    if not engine.is_gaming():
        return None
    uid = str(uuid.uuid4())
    mono = time.monotonic()
    utc = time.time()
    sound_ok = False
    if audio is not None and et.get("sound_enabled") and et.get("sound_path"):
        try:
            sound_ok, _err = audio.play(et.get("sound_path", ""), float(et.get("volume", 0.8)),
                                        uid=uid, on_start=engine.post_sound_started)
        except Exception:  # noqa: BLE001
            log.exception("audio play exception")
            sound_ok = False
    engine.post_event(et, uid, mono, utc, sound_ok, source)
    return uid


def fire_bound_event(engine: RecordEngine, audio, et: dict, source: str = "hotkey") -> Optional[str]:
    """事件行绑定对局功能时的入口：执行对局动作并同时记录该事件。

    即使当前不在游戏阶段也投递给引擎，由引擎给出提示（空闲/基线/暂停/恢复）。
    """
    if et.get("enabled") is False or et.get("enabled") == 0:
        return None
    if not (et.get("bind_function") or ""):
        return fire_event(engine, audio, et, source)
    uid = str(uuid.uuid4())
    mono_ns = time.monotonic_ns()
    utc = time.time()
    sound_ok = False
    if engine.is_gaming() and audio is not None and et.get("sound_enabled") and et.get("sound_path"):
        try:
            sound_ok, _err = audio.play(et.get("sound_path", ""), float(et.get("volume", 0.8)),
                                        uid=uid, on_start=engine.post_sound_started)
        except Exception:  # noqa: BLE001
            log.exception("audio play exception")
            sound_ok = False
    engine.post_bound_action(et, uid, mono_ns, utc, sound_ok, source)
    return uid
