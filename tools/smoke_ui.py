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


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False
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
    # 为演示会话建立一场对局（覆盖游戏阶段），并把该范围内事件归入对局
    m = db.create_match(sid, gstart, game_profile_id=profile_id, game_name=game_name,
                        game_mode=mode, start_elapsed_ms=base_dur * 1000,
                        start_mono_ns=int((MONO_BASE + base_dur) * 1e9))
    end_epoch = gstart + dur_s
    db.end_match(m["id"], end_epoch, end_elapsed_ms=int(round((end_epoch - start_epoch) * 1000)),
                 end_mono_ns=int((MONO_BASE + base_dur + dur_s) * 1e9))
    db.assign_unassigned_to_match(m["id"])
    return sid, m["id"]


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
sid1, mid1 = seed_history(ctl.db, pid, ets, "示例射击游戏", "示例模式A", now - 86400 * 2, 900,
                          base=62, peak=134,
                          events_spec=[(45, 0, "首杀"), (120, 1), (300, 2, "翻盘关键团"), (301, 3), (520, 0),
                                       (780, 4, "空袭标记")])
sid2, mid2 = seed_history(ctl.db, pid, ets, "示例射击游戏", "示例模式B", now - 86400, 720, base=64, peak=142,
                          gap_at=(200, 210), events_spec=[(60, 0), (240, 3), (500, 2), (650, 1)])
sid3, mid3 = seed_history(ctl.db, pid, ets, "示例竞速游戏", "示例模式C", now - 3600 * 5, 600, base=66, peak=151,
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
# 新增游戏配置的默认事件：F1 对局开始 / F2 对局结束（绑定功能 + 专用音效）
_def_ets = ctl.db.list_event_types(_test_pid)
assert [e["name"] for e in _def_ets] == ["对局开始", "对局结束"], [e["name"] for e in _def_ets]
assert [(e["hotkey"], e["bind_function"], e["sound_path"], e["enabled"]) for e in _def_ets] == [
    ("f1", "match_start", "match_start.wav", 1),
    ("f2", "match_end", "match_end.wav", 1),
], _def_ets
ctl.db.create_event_type(_test_pid, name="切换测试事件", hotkey="f6", enabled=1, color="#4FC3F7")
p_home.reload_profiles()
_i = p_home.profile_combo.findData(_test_pid)
assert _i >= 0
p_home.profile_combo.setCurrentIndex(_i)
app.processEvents()
_names = [et["name"] for _, et in p_home._event_buttons]
assert _names == ["对局开始", "对局结束", "切换测试事件"], _names
print("new profile default events ok")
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
        fire_event(ctl.engine, fake_audio, ets[1], "manual")
        p_home._start_match()  # 通过首页按钮开始对局
        assert wait_until(lambda: ctl.engine.snapshot().active_match is not None), "match not started"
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
assert p_home._anchor_button is not None and "F10" in p_home._anchor_button.text()
_st = ctl.engine.snapshot()
assert len(_st.recent_anchors) >= 1, _st.recent_anchors
assert p_home.recent_list.count() >= 1
_recent_texts = [p_home.recent_list.item(i).text() for i in range(p_home.recent_list.count())]
assert any("锚点 #1" in x for x in _recent_texts), _recent_texts
assert any(("[对局 #1 · 锚点 #" in x) for x in _recent_texts), _recent_texts
assert any(("[对局 #1]" in x and "锚点" not in x) for x in _recent_texts), _recent_texts
assert any(("[会话]" in x) for x in _recent_texts), _recent_texts
print("home anchor button/recent ok:", _recent_texts[:3])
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
# 悬浮窗状态行：简化图标模式 / 关闭 / 赛前后倒计时
ctl.cfg.update(overlay_locked=False, overlay_extra_mode="icon")
ctl.apply_overlay_settings()
app.processEvents()
time.sleep(0.35)
app.processEvents()
assert ov._extra_text().startswith("▶"), ov._extra_text()
ov.grab().save(os.path.join(SHOTS, "19_overlay_icon_gaming.png"))
ov._phase = "baseline"; ov._baseline_rem_ms = 45000
assert ov._extra_text() == "⏳ 00:45", ov._extra_text()
ov._phase = "recovery"; ov._recovery_rem_ms = 90000
assert ov._extra_text() == "⏳ 01:30", ov._extra_text()
ov._phase = "gaming"; ov._elapsed_ms = 65000
assert ov._extra_text() == "▶ 01:05", ov._extra_text()
print("overlay icon mode ok extra=", ov._extra_text().encode("unicode_escape").decode())
ctl.cfg.update(overlay_show_extra=False)
ctl.apply_overlay_settings()
ov._phase = "gaming"
assert ov._extra_text() == "", ov._extra_text()
ctl.cfg.update(overlay_show_extra=True, overlay_extra_mode="text")
ctl.apply_overlay_settings()
app.processEvents()
ctl.set_overlay_enabled(False)
app.processEvents()
assert not ov.isVisible()
win.navigate("session")
app.processEvents()
sp = win.pages["session"]
sp.refresh()
app.processEvents()
assert sp._active is True
assert sp.match_table.rowCount() == 1, sp.match_table.rowCount()
assert sp.match_table.item(0, 5).text() == "进行中"
assert sp.event_table.rowCount() == 3, sp.event_table.rowCount()
_eidx = sp.event_filter_combo.findData("session")
assert _eidx >= 0
sp.event_filter_combo.setCurrentIndex(_eidx)
app.processEvents()
sp.refresh()
app.processEvents()
assert sp.event_table.rowCount() == 2, sp.event_table.rowCount()
assert all(sp.event_table.item(r, 2).text() == "会话" for r in range(2))
_allidx = sp.event_filter_combo.findData("all")
sp.event_filter_combo.setCurrentIndex(_allidx)
app.processEvents()
sp.refresh()
app.processEvents()
assert any(sp.event_table.item(r, 2).text() == "对局 #1" for r in range(sp.event_table.rowCount()))
_tl_types = [sp.timeline_table.item(r, 1).text() for r in range(sp.timeline_table.rowCount())]
for _need in ("阶段", "对局", "事件", "锚点"):
    assert _need in _tl_types, _tl_types
for _b in ("btn_pause", "btn_resume", "btn_end", "btn_match_start", "btn_match_end"):
    assert not hasattr(sp, _b), _b
assert sp.stat_cards["avg"].value_label.text() != "--", sp.stat_cards["avg"].value_label.text()
sp.match_table.selectRow(0)
app.processEvents()
assert sp.match_note_edit.isEnabled()
sp.match_note_edit.setText("冒烟对局备注")
sp._save_match_note()
app.processEvents()
_am = ctl.engine.snapshot().active_match
assert ctl.db.get_match(_am["id"])["note"] == "冒烟对局备注"
shot(win, "03_session_gaming.png")
sp._review_match()
app.processEvents()
_rp0 = win.pages["review"]
assert _rp0._selected_match() and _rp0._selected_match()["id"] == _am["id"], "review did not select match"
print("session workbench ok: matches=1 events=3 timeline=", _tl_types, "stats avg=", sp.stat_cards["avg"].value_label.text())
# 审核页面（历史数据）
win.navigate("review", session_id=sid1)
app.processEvents()
shot(win, "04_review_all.png")
rp = win.pages["review"]
rp.view_combo.setCurrentIndex(1)
app.processEvents()
shot(win, "05_review_gaming.png")
# 曲线视角选项：删除“游戏 + 恢复”，赛前/赛后合并为一项
_view_labels = [rp.view_combo.itemText(i) for i in range(rp.view_combo.count())]
assert not any(("游戏 + 恢复" in x or "仅赛前基线" in x or "仅赛后恢复" in x) for x in _view_labels), _view_labels
assert "赛前+赛后" in _view_labels, _view_labels
assert not any("合并" in x for x in _view_labels), _view_labels
_br_idx = rp.view_combo.findData("baseline_recovery")
assert _br_idx >= 0, _view_labels
rp.view_combo.setCurrentIndex(_br_idx)
app.processEvents()
assert rp.view_combo.currentData() == "baseline_recovery"
shot(win, "05b_review_base_recovery.png")
rp.view_combo.setCurrentIndex(1)
app.processEvents()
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
# CSV / JSON 导出（打包运行时也需验证）
from gamepulse.core import exporter as _exporter  # noqa: E402
csv_path = os.path.join(SHOTS, "export_review.csv")
json_path = os.path.join(SHOTS, "export_review.json")
_exporter.export_samples_csv(ctl.db, sid1, csv_path)
_exporter.export_session_json(ctl.db, sid1, json_path)
assert os.path.getsize(csv_path) > 0 and os.path.getsize(json_path) > 0
print("csv/json export ok", os.path.getsize(csv_path), os.path.getsize(json_path))
# 曲线视角切换到单个对局
_midx = rp.view_combo.findData(f"match:{mid1}")
assert _midx >= 0, "match view not found in review"
rp.view_combo.setCurrentIndex(_midx)
app.processEvents()
assert rp._selected_match() and rp._selected_match()["id"] == mid1
assert rp.event_table.rowCount() == 6, rp.event_table.rowCount()
shot(win, "04b_review_match.png")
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
_cp = win.pages["compare"]
assert _cp.match_table.rowCount() >= 2, _cp.match_table.rowCount()
_cp.tabs.setCurrentIndex(4)
app.processEvents()
shot(win, "10a_compare_metrics.png")
# ---- 录像同步页面：锚点 + 校准 + 回放（含悬浮窗回放模式）----
ctl.db.create_sync_anchor(sid1, int((MONO_BASE + 90 + 300) * 1e9), now - 86400 * 2 + 390,
                          phase="gaming", session_elapsed_ms=300000, note="开局团战", match_id=mid1)
ctl.db.create_sync_anchor(sid1, int((MONO_BASE + 90 + 620) * 1e9), now - 86400 * 2 + 710,
                          phase="gaming", session_elapsed_ms=620000, match_id=mid1)
ctl.emit_change("sessions")
win.navigate("sync")
app.processEvents()
sp = win.pages["sync"]
idx = sp.match_combo.findData(mid1)
assert idx >= 0, "sync match not found"
sp.match_combo.setCurrentIndex(idx)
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
assert sp.anchor_hk_edit.text() == "F10", sp.anchor_hk_edit.text()
assert sp.cal_hk_edit.text() == "CTRL+F10", sp.cal_hk_edit.text()
assert sp.anchor_sound_combo.currentData() == "anchor.wav"
assert sp.anchor_sound_cb.isChecked()
sp.anchor_hk_edit.setText("F12")
app.processEvents()
assert sp.has_unsaved_changes()
win._update_nav_dirty_dots()
assert "●" in win._nav_buttons["sync"].text(), win._nav_buttons["sync"].text()
sp._save_key_settings()
app.processEvents()
win._update_nav_dirty_dots()
assert "●" not in win._nav_buttons["sync"].text(), win._nav_buttons["sync"].text()
assert ctl.cfg.data.sync_anchor_hotkey == "f12"
assert "F12" in p_home._anchor_button.text(), p_home._anchor_button.text()
sp.cal_hk_edit.setText("F12")
sp._save_key_settings()
app.processEvents()
assert ctl.cfg.data.sync_calibrate_hotkey == "ctrl+f10"
assert sp.key_status.isVisible() and sp.key_status.text()
sp.cal_hk_edit.setText("CTRL+F10")  # 先解除与锚点快捷键的重复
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
assert ctl.cfg.data.sync_anchor_hotkey == "f10"
assert ctl.cfg.data.sync_calibrate_hotkey == "ctrl+f10"
assert ctl.cfg.data.sync_anchor_sound_enabled is True
assert ctl.cfg.data.sync_anchor_sound_path == "anchor.wav"
assert "F10" in p_home._anchor_button.text()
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
_pp = win.pages["profiles"]
_ptexts = [b.text() for b in _pp.findChildren(type(win._nav_buttons["home"]))]
if "编辑" not in _ptexts:
    from PySide6.QtWidgets import QPushButton as _QPB
    _ptexts = [b.text() for b in _pp.findChildren(_QPB)]
assert "编辑" in _ptexts, _ptexts
assert not any("编辑此配置" in t for t in _ptexts), _ptexts
_pp.name_edit.setText(_pp.name_edit.text() + " ")
app.processEvents()
win._update_nav_dirty_dots()
assert "●" in win._nav_buttons["profiles"].text(), win._nav_buttons["profiles"].text()
_pp._load_current()
app.processEvents()
win._update_nav_dirty_dots()
assert "●" not in win._nav_buttons["profiles"].text(), win._nav_buttons["profiles"].text()
print("sidebar dirty dots + profiles edit label ok")
win.navigate("events")
app.processEvents()
shot(win, "12_events.png")
# 回归：事件管理每行绑定功能下拉，保存/重复检测/恢复
ep = win.pages["events"]
assert ep.table.cellWidget(0, 3) is not None
_c0 = ep.table.cellWidget(0, 3)
_c0.setCurrentIndex(_c0.findData(""))
app.processEvents()
assert ep._dirty and not ep._duplicate_bind_messages()
win._update_nav_dirty_dots()
assert "●" in win._nav_buttons["events"].text(), win._nav_buttons["events"].text()
assert ep._save_draft()
app.processEvents()
win._update_nav_dirty_dots()
assert "●" not in win._nav_buttons["events"].text(), win._nav_buttons["events"].text()
_et0_id = ep._draft[0]["id"]
assert ctl.db.get_event_type(_et0_id)["bind_function"] == ""
_c0 = ep.table.cellWidget(0, 3)
_c0.setCurrentIndex(_c0.findData("match_start"))
app.processEvents()
assert ep._save_draft()
app.processEvents()
assert ctl.db.get_event_type(_et0_id)["bind_function"] == "match_start"
_c0 = ep.table.cellWidget(0, 3)
_c1 = ep.table.cellWidget(1, 3)
_c0.setCurrentIndex(_c0.findData("match_start"))
_c1.setCurrentIndex(_c1.findData("match_start"))
app.processEvents()
assert ep._duplicate_bind_messages(), "duplicate bind should be detected"
ep._reload_draft()
app.processEvents()
print("events bind function ok")
shot(win, "12_events.png")
win.navigate("sounds")
app.processEvents()
shot(win, "13_sounds.png")
win.navigate("settings")
app.processEvents()
shot(win, "14_settings.png")
_setp = win.pages["settings"]
assert _setp.overlay_extra_mode_combo.count() == 2
assert _setp.overlay_extra_mode_combo.findData("text") >= 0
assert _setp.overlay_extra_mode_combo.findData("icon") >= 0
print("overlay settings mode controls ok")

# ---- 结束录制 → 恢复期 → 自动完成 ----
p_home._end_match()
assert wait_until(lambda: ctl.engine.snapshot().active_match is None), "match not ended"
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
# 空闲时当前会话页为空状态，不展示已保存会话（避免与历史记录/单场复盘重复）
win.navigate("session")
app.processEvents()
_sp_idle = win.pages["session"]
_sp_idle.refresh()
app.processEvents()
assert _sp_idle._active is False, _sp_idle._active
assert _sp_idle.game_label.text() == "当前没有进行中的会话"
assert _sp_idle.match_table.rowCount() == 0 and _sp_idle.timeline_table.rowCount() == 0
assert _sp_idle.event_table.rowCount() == 0
assert not _sp_idle.notes_edit.isEnabled()
assert not _sp_idle.btn_manage.isEnabled() and not _sp_idle.btn_review.isEnabled()
shot(win, "03b_session_idle.png")
print("session idle empty ok")
win.navigate("review", session_id=st.last_session_summary.get("session_id"))
app.processEvents()
shot(win, "15_review_new_session.png")
ctl.emit_change("sessions")

# 旧会话补建对局（MatchManagerDialog 逻辑，无对局旧会话）
from gamepulse.core.database import Database as _Db  # noqa: F401
from gamepulse.ui.dialogs import MatchManagerDialog  # noqa: E402
_old_sid = str(uuid.uuid4())
_old_start = now - 7200
ctl.db.create_session(_old_sid, game_profile_id=pid, game_name="旧会话游戏", game_mode="旧模式",
                      start_time_utc=iso_utc(_old_start), start_time_local=iso_local(_old_start),
                      start_epoch=_old_start, end_epoch=_old_start + 60, status="completed",
                      duration_ms=60000)
_old_rows = []
for _i in range(60):
    _e = _old_start + _i
    _old_rows.append((_old_sid, "gaming", iso_utc(_e), iso_local(_e), _e, _i * 1000,
                      90 + (_i % 10), "{}", "valid", 0.0))
ctl.db.insert_samples(_old_rows)
ctl.db.insert_event({
    "id": str(uuid.uuid4()), "session_id": _old_sid, "event_type_id": ets[0]["id"],
    "event_name_snapshot": "旧事件", "color_snapshot": ets[0]["color"],
    "timestamp_utc": iso_utc(_old_start + 20), "timestamp_epoch": _old_start + 20,
    "elapsed_ms": 20000, "phase": "gaming", "heart_rate": 95, "sound_played": 0,
    "sound_play_timestamp": None, "sound_play_mono": None, "notes": "", "source": "hotkey",
    "created_at": iso_utc(_old_start + 20)})
_dlg = MatchManagerDialog(win, ctl, _old_sid)
assert _dlg.table.rowCount() == 0
_dlg.start_edit.setText("00:10")
_dlg.end_edit.setText("00:40")
_dlg.note_edit.setText("补建对局")
_dlg._add_match()
app.processEvents()
assert _dlg.changed and _dlg.table.rowCount() == 1, _dlg.table.rowCount()
_om = ctl.db.list_matches_asc(_old_sid)
assert len(_om) == 1 and _om[0]["note"] == "补建对局"
_oev = ctl.db.list_events(_old_sid)[0]
assert _oev["match_id"] == _om[0]["id"], _oev["match_id"]
_dlg.close()
print("old session backfill match ok")
ctl.emit_change("sessions")

# 关闭
ctl.shutdown()
print("SMOKE_OK")
