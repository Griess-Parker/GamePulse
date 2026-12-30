# GamePulse × Steam 录像时间轴同步（第一版）

> 自 `v1.2-beta` 起提供；开发前的 F11 钩子测试与设计记录见本文件。

## 1. 功能概述

在原始游戏过程中，**Steam 默认按 F11 添加标记**，而 **GamePulse 默认按 F10 创建同步锚点**（两者可在各自设置中修改，互不拦截）：

- **Steam**：按 Steam 自己的快捷键（默认 F11）在后台录制时间轴上添加标记（由 Steam 处理）。
- **GamePulse**：按锚点快捷键（默认 **F10**）保存一个心率会话同步锚点（只旁听键盘，不拦截、不模拟按键）。

事后在 Steam 中定位到标记并暂停录像，在 GamePulse「录像同步」页选择对应锚点并校准，
两边一起开始播放后，GamePulse 悬浮窗 / 回放页按历史心率同步推进；可用 OBS 同时录制 Steam 录像与悬浮窗。
第一版为纯手动锚点同步，不读取 Steam 私有接口、录制数据库、不注入游戏、不做 OCR。

## 2. 时间基准与数据兼容性

### 现有心率采样
- `heart_rate_samples` 已自带 `recv_mono`（采集线程收到数据包瞬间记录的 `time.monotonic()`，REAL 秒）。
- 实测本机全部旧采样 `recv_mono` 均非空；暂停期间采样仍以 `phase='paused'`、`elapsed_ms=NULL` 落库，`recv_mono` 同样存在。
- **不修改 `heart_rate_samples` 表结构与原始数据**，旧数据可直接用于回放。

### 同步锚点
历史回放推进完全基于 Windows 单调时钟：

```
T_mono = anchor.monotonic_ns + 回放经过时间 + 微调偏移
```

用 `T_mono` 匹配采样行的 `recv_mono`。因此：
- 暂停期间会话 `elapsed_ms` 不推进，但录像时间连续，按单调时钟查采样不会产生偏移；
- 系统 UTC 时间被校准/跳变不影响回放；
- UTC / 墙上时间仅作为辅助信息保存在锚点中（`wall_clock_epoch` / `wall_clock_timestamp`）。

### 数据库变更
- `SCHEMA_VERSION`：`1 → 2`。
- 新增表（`CREATE TABLE IF NOT EXISTS`，旧库打开时自动创建，不触碰旧表）：

```sql
CREATE TABLE IF NOT EXISTS sync_anchors (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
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
```

- 锚点按会话独立编号（`#1、#2…`）；删除锚点不影响任何心率采样；删除会话级联删除其锚点。
- 迁移验证：用本机真实数据库副本测试，`schema_version 1→2`，会话 6 条 / 采样 16438 条前后完全一致。

## 3. 快捷键与共存

| 快捷键 | 阶段 | 行为 |
|---|---|---|
| `F10`（默认；可在「录像同步 → 按键设置」或 `sync_anchor_hotkey` 修改） | 对局进行中 | 必须存在进行中的对局（Match），否则提示“当前没有进行中的对局，无法创建同步锚点（请先开始对局）”；锚点归属当前对局，编号在对局内独立递增。 |
| `Ctrl+F10`（默认；`sync_calibrate_hotkey` 可修改） | 回放阶段 | 把当前所选锚点校准为回放零点；避免向 Steam 发送标记产生无用记录。 |

> 首页「当前事件」末尾始终显示「时间锚点 [当前快捷键]」按钮（点击等效快捷键，来源记为“手动”）；创建锚点后「最近事件 / 锚点」会追加一条紫色记录。锚点音效默认 `anchor.wav`，仅在会话进行中且非回放模式播放，失败不影响锚点落库。

- 两个热键均在「录像同步 → 按键设置」中修改（按键录入自定义 / 重置默认，显式保存 / 撤销）；同处可配置锚点音效（启用开关、选择/浏览 WAV、试听、音量），保存后立即重注册全局热键并检测冲突。
- 两个热键均为**边沿触发**：长按只在首次按下触发一次，主键松开后重新允许；已用模拟连续 5 次按下验证只触发 1 次。
- **冲突处理**：若已有事件快捷键与同步快捷键相同，事件被跳过并报告冲突（事件管理页也会显示警告），保证同步快捷键可用；两个同步快捷键互相冲突时后一个跳过。
- **共存验证结果**（本机 Win32 底层钩子测试）：
  - GamePulse 使用的 `keyboard.add_hotkey(..., suppress=False)` 与独立 Win32 `WH_KEYBOARD_LL` 钩子同时收到 F11 按下/松开事件，说明不吞噬按键；
  - 真实 Steam 后台录制标记需在游戏中按一次 F11 人工确认（GamePulse 无法读取 Steam 标记，界面也不会显示“Steam 已添加标记”之类未经验证的状态）。
  - **诊断提示**：若 GP 已创建锚点但 Steam 没有标记，检查 Steam 设置 → 游戏录制 的快捷键是否为 F11、录制/叠加层是否开启；游戏以管理员运行时 GP 也需管理员权限；独占全屏可能拦截叠加层，建议改为无边框窗口。该清单显示在录像同步页顶部提示的悬浮提示中。

## 4. 回放流程与状态

1. Steam 打开游戏录制 → 定位到之前 F11 标记 → **暂停录像**；
2. GamePulse「录像同步」页选择历史对局 → 选中该对局的锚点 → 点击「同步到当前回放位置」（或 `Ctrl+F10`）；
3. 点击 GamePulse 的「开始播放」：控制栏的「倒计时」数字框默认 5 秒（可改为 0~60 秒，0 为立即开始）；
   - 倒计时期间悬浮窗用**绿色字体**显示剩余秒数（第二行“回放倒计时 · 准备播放录像”），回放位置冻结在同步点；
   - 倒计时归零时 GamePulse 从同步点开始推进历史心率（起点精确锚定在倒计时结束时刻，不受界面刷新间隔影响）；
   - 此时立即在 Steam 手动播放录像即可大致对齐（只有一个播放键需要按，不需要同时操作两边）；
4. 若声音/画面略有偏移，用 `-0.5s / -0.1s / +0.1s / +0.5s` 微调，或直接在「偏移」数字框输入秒数回车（负数=心率提前、正数=延后，例如 Steam 点击标记后从标记前 5 秒开始播放时输入 `-5`；范围 ±10 秒，输入为绝对偏移）；
5. 暂停、跳转、倍速变化后无法自动感知，需重新校准（倒计时中可按「暂停」或「停止回放」取消倒计时）。

五种状态：`未同步` → `等待用户定位录像` → `已完成校准` → `正在播放历史心率` → `同步已失效，需要重新校准`（播放越过会话末尾自动进入失效）。

### 缺失数据处理
- 取当前时间点之前最近一条 `recv_mono` 采样；若距当前超过 `sync_missing_after_ms`（默认 3000ms）、采样无效或会话无采样，则显示 `--` 与“数据缺失”原因。
- 不插值、不伪造数值；悬浮窗在回放模式下以灰蓝色 `--` 明确显示缺失。

### 与实时采集的关系
- 回放只接管 GamePulse **当前显示**（悬浮窗 / 录像同步页 / 状态栏）与显示数据源；底层 `RecordEngine`、BLE/WS 数据源继续运行，不会被停止或改写。
- 回放模式（校准/播放/失效）下按锚点快捷键（默认 F10）不创建锚点；开始新的实时会话时会停止回放显示，画面回到实时心率。
- 正在进行的记录会话与未结束对局不列入“历史对局”下拉列表（仅已完成/异常中断会话中的对局）；锚点按对局隔离显示。

## 5. 修改文件清单

| 文件 | 说明 |
|---|---|
| `gamepulse/core/database.py` | schema v2，新增 `sync_anchors` 表及锚点 CRUD / 标记已用 / 级联方法 |
| `gamepulse/core/engine.py` | 锚点请求入队与创建（会话时间轴坐标、`monotonic_ns`、空闲拒绝、成功/失败提示） |
| `gamepulse/core/hotkeys.py` | 特殊热键边沿触发防重复、同步快捷键注册与冲突检测、`find_special_conflicts` |
| `gamepulse/core/playback.py`（新增） | 历史回放控制器：五态状态机、单调时钟推进、微调偏移、缺失判定、采样匹配 |
| `gamepulse/core/config.py` | 新增 `sync_anchor_hotkey`、`sync_calibrate_hotkey`、`sync_missing_after_ms`、`sync_anchor_sound_enabled`、`sync_anchor_sound_path`、`sync_anchor_volume`、`sync_countdown_seconds` |
| `gamepulse/app.py` | 实例化回放控制器，接入特殊热键回调（F10 锚点 / Ctrl+F10 校准 / 回放时忽略锚点热键） |
| `gamepulse/ui/pages/sync.py`（新增） | 「录像同步」页面：按对局选择、对局锚点列表（删除/备注/已用于同步）、回放控制、微调、五态与缺失显示、悬浮窗开关、「按键设置」卡片（快捷键自定义/重置、音效/试听/音量、保存/撤销） |
| `gamepulse/core/audio.py` | 新增内置默认音效 `anchor.wav`（默认音效列表 5→6 个） |
| `gamepulse/ui/pages/home.py` | 当前事件末尾追加时间锚点按钮；最近事件/锚点合并显示；监听 `profile_active` 修复切换配置不刷新事件；监听 `sync_settings` 更新按钮快捷键 |
| `gamepulse/ui/overlay.py` | 回放模式接管显示：历史心率、回放阶段、缺失状态；正常实时显示保持原样 |
| `gamepulse/ui/main_window.py` | 侧栏新增第 10 页「录像同步」；状态栏回放指示 |
| `gamepulse/ui/pages/events.py` | 事件快捷键与同步快捷键冲突提示 |
| `gamepulse/ui/pages/home.py` | 开始新会话时结束回放显示（不影响实时采集） |
| `tests/test_sync.py`（新增） | 迁移、锚点 CRUD/级联、引擎锚点、回放状态机/暂停/缺失/微调、快捷键冲突 |
| `tools/smoke_ui.py` | 录像同步页截图、锚点校准/播放/悬浮窗回放冒烟 |

## 6. 测试结果

- 自动化测试：全量 `Ran 50 tests, OK`（其中 `tests/test_sync.py` 11 项；其余为记录会话/对局重构新增测试）。
- UI 冒烟：`SMOKE_OK`（windows 真实字体渲染）；新增截图 `10b_sync_calibrated.png`、`10c_sync_playing.png`、`17_overlay_replay.png`、`18_overlay_countdown.png`；回归覆盖首页切换配置事件刷新、时间锚点按钮与最近记录、按键设置保存/冲突/恢复默认、锚点音效调用、微调数字输入、倒计时期间位置冻结与倒计时结束开始推进。
- 边沿触发验证：长按锚点/校准热键（当时测试使用旧默认 F11 / Ctrl+F11）各只触发 1 次，第二次单按可再次触发；F11 冲突事件被跳过且同步快捷键注册成功。
- 真实数据库副本迁移：通过（16438 条采样无损）。
- **待人工联调**：在 Steam 后台录制中按 F11，确认 Steam 时间轴出现标记且 GamePulse 同时生成锚点；随后按第四节流程用 OBS 录一段短片确认音画/心率同步与长时间漂移。

## 7. 已知限制与后续优化

1. GamePulse 无法读取 Steam 播放/暂停/倍速/跳转状态；发生后需重新校准，或按需停止回放。
2. 手动校准存在从看标记到点击之间的反应误差；当前用 ±0.1s / ±0.5s 微调弥补，未做自动偏移拟合。
3. 一个 Steam 标记对应一个 GP 锚点依赖用户按相同顺序对应；GP 无法验证 Steam 是否成功添加标记。
4. 锚点时间轴展示沿用会话时间坐标（基线为负、恢复期接在游戏后）；暂停期间会话坐标不推进，但心率定位按单调时钟仍准确。
5. 后续可考虑：音轨提示音自动对齐、多锚点线性拟合漂移、录制文件关联。
