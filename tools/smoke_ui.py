"""离屏 UI 冒烟测试：构造演示数据、逐页渲染截图、模拟记录流程并校验事件编辑。"""
import math
import os
import shutil
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMOKE_DATA = os.path.join(ROOT, ".cache", "smoke_data")
if os.path.isdir(SMOKE_DATA):
    shutil.rmtree(SMOKE_DATA)
os.environ["GAMEPULSE_DATA_DIR"] = SMOKE_DATA
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from gamepulse.app import AppController  # noqa: E402
from gamepulse.core import stats as stats_mod  # noqa: E402
from gamepulse.core.database import iso_local, iso_utc  # noqa: E402
from gamepulse.core.engine import fire_event  # noqa: E402
from gamepulse.core.protocol import parse_message  # noqa: E402
from gamepulse.ui.main_window import MainWindow  # noqa: E402
from gamepulse.ui.theme import QSS  # noqa: E402

SHOTS = os.path.join(ROOT, "tools", "shots")
MONO_BASE = time.monotonic() - 5000.0
os.makedirs(SHOTS, exist_ok=True)


class FakeAudio:
    def __init__(self):
        self.played = []

    def play(self, path, volume=0.8, uid="", on_start=None):
        self.played.append((path, volume, uid))
        if on_start:
            on_start(uid, time.monotonic(), time.time())
        return True, ""


def seed_history(db, profile_id, ets, game_name, mode, start_epoch, dur_s, base, peak, rec=True,
                 gap_at=None, events_spec=()):
    sid = str(uuid.uuid4())
    db.create_session(sid, game_profile_id=profile_id, game_name=game_name, game_mode=mode,
                      start_time_utc=iso_utc(start_epoch), start_time_local=iso_local(start_epoch),
                      start_epoch=start_epoch, status="completed",
                      profile_snapshot={"profile": {"game_name": game_name}, "event_types": ets})
    rows = []
    # 基线 90s
    base_dur = 90
    if base:
        base_pid = db.insert_phase(sid, "baseline", start_epoch, 0)
        for i in range(base_dur):
            e = start_epoch + i
            bpm = base + int(2 * math.sin(i / 9.0))
            raw = '{"heart_rate": %d, "connected": true, "status": "connected"}' % bpm
            rows.append((sid, "baseline", iso_utc(e), iso_local(e), e, i * 1000, bpm, raw, "valid", MONO_BASE + i))
        db.close_phase(base_pid, start_epoch + base_dur, base_dur * 1000, base_dur * 1000)
        db.update_session(sid, baseline_duration_ms=base_dur * 1000)
    gstart = start_epoch + base_dur
    game_pid = db.insert_phase(sid, "gaming", gstart, 0)
    n = int(dur_s)
    for i in range(n):
        e = gstart + i
        if gap_at and gap_at[0] <= i < gap_at[1]:
            continue
        frac = i / max(1, n - 1)
        if frac < 0.15:
            bpm = base + int((peak - base) * frac / 0.15 * 0.8)
        elif frac < 0.85:
            bpm = int(peak - 12 + 10 * math.sin(i / 6.0) + 4 * math.sin(i / 2.3))
        else:
            bpm = int(peak - (peak - (base + 25)) * (frac - 0.85) / 0.15)
        bpm = max(45, bpm)
        raw = '{"heart_rate": %d, "connected": true, "status": "connected"}' % bpm
        rows.append((sid, "gaming", iso_utc(e), iso_local(e), e, i * 1000, bpm, raw, "valid", MONO_BASE + base_dur + i))
    db.close_phase(game_pid, gstart + dur_s, dur_s * 1000, dur_s * 1000)
    if gap_at:
        db.insert_gap(sid, "gaming", gstart + gap_at[0], gstart + gap_at[1], reason="演示缺口")
    for spec in events_spec:
        et = ets[spec[1] % len(ets)]
        es = gstart + spec[0]
        db.insert_event({
            "id": str(uuid.uuid4()), "session_id": sid, "event_type_id": et["id"],
            "event_name_snapshot": et["name"], "color_snapshot": et["color"],
            "timestamp_utc": iso_utc(es), "timestamp_epoch": es, "elapsed_ms": spec[0] * 1000,
            "phase": "gaming", "heart_rate": peak - 5, "sound_played": 1,
            "sound_play_timestamp": iso_utc(es + 0.012), "sound_play_mono": 0.0,
            "notes": spec[2] if len(spec) > 2 else "", "source": "hotkey", "created_at": iso_utc(es)})
    extra = {"end_time_utc": iso_utc(gstart + dur_s), "end_time_local": iso_local(gstart + dur_s),
             "end_epoch": gstart + dur_s, "event_count": len(events_spec), "end_bpm": peak - 20,
             "duration_ms": dur_s * 1000}
    if rec:
        rstart = gstart + dur_s
        rec_pid = db.insert_phase(sid, "recovery", rstart, 0)
        rdur = 120
        for i in range(rdur):
            e = rstart + i
            bpm = int((peak - 15) - ((peak - 15) - base) * (i / rdur) ** 0.6)
            raw = '{"heart_rate": %d, "connected": true, "status": "connected"}' % bpm
            rows.append((sid, "recovery", iso_utc(e), iso_local(e), e, i * 1000, bpm, raw, "valid", MONO_BASE + base_dur + dur_s + i))
        db.close_phase(rec_pid, rstart + rdur, rdur * 1000, rdur * 1000)
        extra["recovery_duration_ms"] = rdur * 1000
    db.insert_samples(rows, commit=True)
    stats_mod.compute_and_update_session(db, sid, 1000, "completed", extra)
    return sid


def shot(win, name):
    win.repaint()
    app.processEvents()
    time.sleep(0.05)
    app.processEvents()
    p = os.path.join(SHOTS, name)
    ok = win.grab().save(p)
    print("shot", name, ok, os.path.getsize(p) if os.path.exists(p) else 0)


app = QApplication(sys.argv)
app.setStyleSheet(QSS)
ctl = AppController()
fake_audio = FakeAudio()
win = MainWindow(ctl)
ctl.main_window = win
win.show()
app.processEvents()
win._checked_recovery = True

# 回归检查：事件编辑对话框（新建/编辑）可正常实例化（防止属性遮蔽 Qt 方法）
from gamepulse.ui.dialogs import EventEditDialog  # noqa: E402
_dlg_new = EventEditDialog(win, fake_audio)
assert _dlg_new.values()["name"] == ""
_dlg_new.close()
_dlg_edit = EventEditDialog(win, fake_audio,
                            event=ctl.db.list_event_types(ctl.active_profile_id())[0])
assert _dlg_edit.values()["hotkey"]
_dlg_edit.close()
print("event dialogs ok")

# ---- 种子历史数据 ----
profiles = ctl.db.list_profiles()
pid = profiles[0]["id"]
ets = ctl.db.list_event_types(pid)
now = time.time()
sid1 = seed_history(ctl.db, pid, ets, "示例射击游戏", "示例模式A", now - 86400 * 2, 900,
                    base=62, peak=134,
                    events_spec=[(45, 0, "首杀"), (120, 1), (300, 2, "翻盘关键团"), (301, 3), (520, 0),
                                 (780, 4, "空袭标记")])
sid2 = seed_history(ctl.db, pid, ets, "示例射击游戏", "示例模式B", now - 86400, 720, base=64, peak=142,
                    gap_at=(200, 210), events_spec=[(60, 0), (240, 3), (500, 2), (650, 1)])
sid3 = seed_history(ctl.db, pid, ets, "示例竞速游戏", "示例模式C", now - 3600 * 5, 600, base=66, peak=151,
                    rec=False, events_spec=[(30, 0), (150, 0), (330, 2), (480, 3, "决赛圈")])
ctl.emit_change("sessions")
p_home = win.pages["home"]
p_home.reload_events()
p_home.reload_profiles()
win.navigate("home")
app.processEvents()
shot(win, "01_home_idle.png")
# 回归：在首页切换游戏配置后，“当前事件”按钮必须同步为该配置的启用事件
_test_pid = ctl.db.create_profile("冒烟切换配置", "测试", "")
ctl.db.create_event_type(_test_pid, name="切换测试事件", hotkey="f6", enabled=1, color="#4FC3F7")
p_home.reload_profiles()
_i = p_home.profile_combo.findData(_test_pid)
assert _i >= 0
p_home.profile_combo.setCurrentIndex(_i)
app.processEvents()
_names = [et["name"] for _, et in p_home._event_buttons]
assert _names == ["切换测试事件"], _names
p_home.profile_combo.setCurrentIndex(p_home.profile_combo.findData(pid))
app.processEvents()
_expected = [e["name"] for e in ctl.db.list_event_types(pid) if e.get("enabled")]
_names = [et["name"] for _, et in p_home._event_buttons]
assert _names == _expected, (_names, _expected)
ctl.db.delete_profile(_test_pid)
p_home.reload_profiles()
p_home.reload_events()
app.processEvents()
print("profile switch event buttons ok")

# ---- 模拟实时记录 ----
ctl.cfg.data.baseline_seconds = 2
ctl.cfg.data.recovery_seconds = 1
ctl.engine.cfg.data.baseline_seconds = 0
p = profiles[0]
r = ctl.engine.start_session(p, ets, "演示模式", baseline_seconds=0, recovery_seconds=1, notes="UI 冒烟测试")
assert r["ok"], r
time.sleep(0.05)
bps = [72, 75, 78, 80, 84, 95, 110, 126, 118, 104, 92, 88]
for i, b in enumerate(bps):
    raw = '{"heart_rate": %d, "connected": true, "status": "connected"}' % b
    m = parse_message(raw)
    ctl.engine.post_ws_message(m, time.monotonic(), time.time())
    if i == 4:
        fire_event(ctl.engine, fake_audio, ets[0], "manual")
        fire_event(ctl.engine, fake_audio, ets[2], "manual")
        # 首页时间锚点按钮：截获音频调用，验证播放的是锚点音效且不真的出声
        _orig_play = ctl.audio.play
        _anchor_sound_calls = []

        def _rec_play(path, volume=0.8, uid="", on_start=None):
            _anchor_sound_calls.append((path, round(float(volume), 2)))
            return True, ""

        ctl.audio.play = _rec_play
        p_home._manual_anchor()
        ctl.audio.play = _orig_play
        assert _anchor_sound_calls and _anchor_sound_calls[-1][0] == "anchor.wav", _anchor_sound_calls
        assert abs(_anchor_sound_calls[-1][1] - 0.8) < 0.01, _anchor_sound_calls
        print("anchor sound hook ok:", _anchor_sound_calls[-1])
    if i == 7:
        ctl.engine.pause()
        ctl.engine.resume()
        fire_event(ctl.engine, fake_audio, ets[1], "manual")
    time.sleep(0.12)
win.navigate("home")
app.processEvents()
p_home.refresh()
app.processEvents()
assert p_home._anchor_button is not None and "F11" in p_home._anchor_button.text()
_st = ctl.engine.snapshot()
assert len(_st.recent_anchors) >= 1, _st.recent_anchors
assert p_home.recent_list.count() >= 1
assert any("同步锚点" in p_home.recent_list.item(i).text()
           for i in range(p_home.recent_list.count()))
print("home anchor button/recent ok")
shot(win, "02_home_gaming.png")
# 悬浮窗冒烟检查（显示/锁定/抓图/隐藏）
ctl.set_overlay_enabled(True)
app.processEvents()
time.sleep(0.35)
app.processEvents()
ov = ctl.overlay
assert ov is not None and ov.isVisible(), "overlay not visible"
ctl.cfg.update(overlay_locked=True)
ctl.apply_overlay_settings()
app.processEvents()
assert ov._locked is True
ov.grab().save(os.path.join(SHOTS, "16_overlay.png"))
print("overlay ok size=", ov.size(), "pos=", ov.pos(), "locked=", ov._locked)
ctl.cfg.update(overlay_locked=False)
ctl.apply_overlay_settings()
ctl.set_overlay_enabled(False)
app.processEvents()
assert not ov.isVisible()
win.navigate("session")
app.processEvents()
shot(win, "03_session_gaming.png")
# 审核页面（历史数据）
win.navigate("review", session_id=sid1)
app.processEvents()
shot(win, "04_review_all.png")
rp = win.pages["review"]
rp.view_combo.setCurrentIndex(1)
app.processEvents()
shot(win, "05_review_gaming.png")
# 拖动事件测试
evs = ctl.db.list_events(sid1)
rp._on_event_moved(evs[0]["id"], 100.0)
app.processEvents()
ev_after = ctl.db.get_event(evs[0]["id"])
assert abs(ev_after["elapsed_ms"] - 100000) < 50, ev_after
print("drag-move ok:", ev_after["elapsed_ms"])
# PNG 导出测试
png_path = os.path.join(SHOTS, "export_review.png")
assert rp.chart.export_png(png_path), "png export failed"
print("png export ok", os.path.getsize(png_path))
win.navigate("history")
app.processEvents()
shot(win, "06_history.png")
win.navigate("compare")
app.processEvents()
shot(win, "07_compare_curves.png")
win.pages["compare"].tabs.setCurrentIndex(1)
app.processEvents()
shot(win, "08_compare_bars.png")
win.pages["compare"].tabs.setCurrentIndex(2)
app.processEvents()
shot(win, "09_compare_recovery.png")
win.pages["compare"].tabs.setCurrentIndex(3)
app.processEvents()
shot(win, "10_compare_trend.png")
# ---- 录像同步页面：锚点 + 校准 + 回放（含悬浮窗回放模式）----
ctl.db.create_sync_anchor(sid1, int((MONO_BASE + 90 + 300) * 1e9), now - 86400 * 2 + 390,
                          phase="gaming", session_elapsed_ms=300000, note="开局团战")
ctl.db.create_sync_anchor(sid1, int((MONO_BASE + 90 + 620) * 1e9), now - 86400 * 2 + 710,
                          phase="gaming", session_elapsed_ms=620000)
ctl.emit_change("sessions")
win.navigate("sync")
app.processEvents()
sp = win.pages["sync"]
idx = sp.session_combo.findData(sid1)
assert idx >= 0, "sync session not found"
sp.session_combo.setCurrentIndex(idx)
app.processEvents()
assert sp.anchor_table.rowCount() == 2, sp.anchor_table.rowCount()
sp.anchor_table.selectRow(0)
app.processEvents()
sp._on_calibrate()
app.processEvents()
time.sleep(0.15)
app.processEvents()
assert ctl.playback.snapshot().state == "calibrated"
shot(win, "10b_sync_calibrated.png")
sp.countdown_spin.setValue(0)  # 先测立即开始（倒计时单独测）
app.processEvents()
assert ctl.cfg.data.sync_countdown_seconds == 0
sp._on_start()
time.sleep(0.35)
app.processEvents()
assert ctl.playback.snapshot().state == "playing"
shot(win, "10c_sync_playing.png")
ctl.set_overlay_enabled(True)
app.processEvents()
time.sleep(0.4)
app.processEvents()
ov = ctl.overlay
assert ov is not None and ov.isVisible(), "overlay not visible in replay"
assert ov._source == "replay", ov._source
ov.grab().save(os.path.join(SHOTS, "17_overlay_replay.png"))
print("overlay replay ok text=", (ov._last_main_text or "").encode("unicode_escape").decode(), "|", (ov._last_extra_text or "").encode("unicode_escape").decode())
ctl.set_overlay_enabled(False)
app.processEvents()
# 微调数字框：直接输入 -5 秒并按绝对偏移生效
sp.offset_spin.setValue(-5.0)
app.processEvents()
assert ctl.playback.snapshot().offset_ms == -5000, ctl.playback.snapshot().offset_ms
sp.offset_spin.setValue(0.0)
app.processEvents()
assert ctl.playback.snapshot().offset_ms == 0, ctl.playback.snapshot().offset_ms
print("offset numeric input ok")
sp._on_stop()
app.processEvents()
assert not ctl.playback.snapshot().engaged
# 按键设置：默认值、自定义保存、冲突提示、恢复默认
assert sp.anchor_hk_edit.text() == "F11", sp.anchor_hk_edit.text()
assert sp.cal_hk_edit.text() == "CTRL+F11", sp.cal_hk_edit.text()
assert sp.anchor_sound_combo.currentData() == "anchor.wav"
assert sp.anchor_sound_cb.isChecked()
sp.anchor_hk_edit.setText("F12")
sp._save_key_settings()
app.processEvents()
assert ctl.cfg.data.sync_anchor_hotkey == "f12"
assert "F12" in p_home._anchor_button.text(), p_home._anchor_button.text()
sp.cal_hk_edit.setText("F12")
sp._save_key_settings()
app.processEvents()
assert ctl.cfg.data.sync_calibrate_hotkey == "ctrl+f11"
assert sp.key_status.isVisible() and sp.key_status.text()
sp.cal_hk_edit.setText("CTRL+F11")  # 先解除与锚点快捷键的重复
sp.anchor_sound_cb.setChecked(False)
sp.anchor_sound_combo.setCurrentIndex(sp.anchor_sound_combo.findData("mark.wav"))
sp.anchor_vol_slider.setValue(55)
sp._save_key_settings()
app.processEvents()
assert ctl.cfg.data.sync_anchor_sound_enabled is False
assert ctl.cfg.data.sync_anchor_sound_path == "mark.wav"
assert abs(ctl.cfg.data.sync_anchor_volume - 0.55) < 0.01
sp.anchor_sound_cb.setChecked(True)
sp.anchor_sound_combo.setCurrentIndex(sp.anchor_sound_combo.findData("anchor.wav"))
sp.anchor_vol_slider.setValue(80)
sp._restore_default_hk("anchor")
sp._restore_default_hk("calibrate")
sp._save_key_settings()
app.processEvents()
assert ctl.cfg.data.sync_anchor_hotkey == "f11"
assert ctl.cfg.data.sync_calibrate_hotkey == "ctrl+f11"
assert ctl.cfg.data.sync_anchor_sound_enabled is True
assert ctl.cfg.data.sync_anchor_sound_path == "anchor.wav"
assert "F11" in p_home._anchor_button.text()
print("sync key settings ok")
# 倒计时：开始播放后悬浮窗显示绿色倒计时，倒计时结束才从同步点推进
sp.countdown_spin.setValue(2)
app.processEvents()
assert ctl.cfg.data.sync_countdown_seconds == 2
sp._on_calibrate()
app.processEvents()
sp._on_start()
app.processEvents()
time.sleep(0.15)
app.processEvents()
pb_cd = ctl.playback.snapshot()
assert pb_cd.state == "playing" and pb_cd.countdown_remaining_ms > 0, pb_cd
cd_pos = pb_cd.position_mono_ns
assert "倒计时" in sp.state_pill.text(), sp.state_pill.text()
ctl.set_overlay_enabled(True)
app.processEvents()
time.sleep(0.35)
app.processEvents()
ov = ctl.overlay
assert ov is not None and ov.isVisible() and ov._source == "replay"
assert ov._countdown_left in (1, 2), ov._countdown_left
ov.grab().save(os.path.join(SHOTS, "18_overlay_countdown.png"))
print("countdown overlay ok left=", ov._countdown_left,
      "main=", (ov._last_main_text or "").encode("unicode_escape").decode())
time.sleep(0.25)
app.processEvents()
pb_cd2 = ctl.playback.snapshot()
assert pb_cd2.position_mono_ns == cd_pos, (pb_cd2.position_mono_ns, cd_pos)
time.sleep(1.8)
app.processEvents()
pb_cd3 = ctl.playback.snapshot()
assert pb_cd3.countdown_remaining_ms == 0 and pb_cd3.state == "playing", pb_cd3
assert pb_cd3.position_mono_ns != cd_pos
ctl.set_overlay_enabled(False)
app.processEvents()
sp._on_stop()
app.processEvents()
sp.countdown_spin.setValue(5)
assert ctl.cfg.data.sync_countdown_seconds == 5
print("countdown playback ok")
win.navigate("profiles")
app.processEvents()
shot(win, "11_profiles.png")
win.navigate("events")
app.processEvents()
shot(win, "12_events.png")
win.navigate("sounds")
app.processEvents()
shot(win, "13_sounds.png")
win.navigate("settings")
app.processEvents()
shot(win, "14_settings.png")

# ---- 结束录制 → 恢复期 → 自动完成 ----
res = ctl.engine.end_session(enter_recovery=True, recovery_seconds=1)
assert res["ok"], res
for b in (80, 74):
    m = parse_message('{"heart_rate": %d, "connected": true, "status": "connected"}' % b)
    ctl.engine.post_ws_message(m, time.monotonic(), time.time())
    time.sleep(0.1)
time.sleep(1.4)
st = ctl.engine.snapshot()
assert st.phase == "idle", st.phase
print("session finalized:", st.last_session_summary.get("session_id"))
win.navigate("review", session_id=st.last_session_summary["session_id"])
app.processEvents()
shot(win, "15_review_new_session.png")
ctl.emit_change("sessions")

# 关闭
ctl.shutdown()
print("SMOKE_OK")
