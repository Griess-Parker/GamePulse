# GamePulse · 游戏心率记录与复盘系统

> 当前版本：**v2.1-Beta**（源码/构建版；对应打包版 **v2.1-PreReleases**；上一测试版 [v2.0-beta](https://github.com/Griess-Parker/GamePulse/tree/v2.0-beta)，可回退版本与历史见 [CHANGELOG.md](CHANGELOG.md) 及 Git 标签）

GamePulse 是一款 Windows 桌面应用（Python + PySide6），在游戏过程中记录智能手表的实时心率，
并在游戏结束后提供完整的心率曲线复盘、事件时间轴、多场数据对比与导出。

- **内置蓝牙（BLE）直连**：通过 `bleak` 直接连接支持标准 BLE 心率广播的手表（Heart Rate Service `0x180D` / Measurement `0x2A37`，约 1Hz）。
- **HeartRateMonitor WebSocket**：也支持读取原版 HeartRateMonitor 的本地 WebSocket（`ws://127.0.0.1:8001`），两种方式可自由切换。
- **Steam 录像时间轴同步（v1.2-beta 新增，见 [docs/SYNC.md](docs/SYNC.md)）**：记录阶段按 F10（可自定义，Steam 自身标记仍按 Steam 的 F11）保留 GP 单调时钟锚点；回放阶段在 Steam 定位标记并暂停后校准，GP 悬浮窗按历史心率同步播放（支持绿色倒计时、偏移数字框 / ±0.1s / ±0.5s 微调与缺失提示）。
- **记录会话与独立对局（Match）分离（v1.3-beta 新增，见 [docs/MATCH.md](docs/MATCH.md)）**：一次连续采集为一个记录会话，期间可手动开始/结束多场独立对局；事件、统计、复盘、多场对比与录像同步锚点均按对局组织，原始心率采样保持连续、完整、不复制。
- **首页与当前会话职责分离（v2.0-beta 新增）**：首页定位为实时控制中心，当前会话定位为本次记录会话管理工作台（会话概览与统计、本次对局列表、完整会话时间线、会话事件归属筛选、会话备注、对局管理与复盘入口）；首页最近事件/锚点带 `[对局 #N]` / `[会话]` 归属标签。
- **默认参数与防误触（v2.1-Beta 新增）**：赛前基线/赛后恢复默认 **120 秒**；时间锚点默认 **F10**、回放校准默认 **Ctrl+F10**；软件设置页数值控件禁用鼠标滚轮；修复约 1Hz 采样抖动被误判为数据中断导致曲线断续的问题（实际阈值不低于 2×名义采样间隔）。
- **本地优先**：全部数据仅保存在本机 `data/` 目录，不联网、不上传。

## 快速开始

环境：Windows 10/11、Python 3.12；电脑具备蓝牙（使用内置蓝牙直连时）。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

启动方式：

- **双击项目根目录的 `GamePulse.exe`**（带应用图标、无控制台窗口，推荐；开始菜单快捷方式同样指向它）；
- 调试时命令行运行：`.venv\Scripts\python.exe main.py` 可查看日志输出；或运行 `GamePulse.exe --console`。
- 重复启动会提示“已在运行中”，不会打开第二个实例。

### 使用步骤

1. **开启手表心率广播**：在手表设置中开启「心率广播 / 心率共享」。手表会以标准 BLE 心率服务广播（约 1 秒一次）。部分手表长时间未连接会自动关闭心率广播，在手表上重新开启即可，GamePulse 会自动重连，无需重启软件。
2. **选择数据源**（首页下拉框或「软件设置 → 心率数据源」）：
   - **自动（智能，默认）**：若本机 HeartRateMonitor WebSocket 正在提供已连接手表的心率则使用 WS；否则使用内置蓝牙直连；蓝牙不可用且 WS 在服务时自动回退。
   - **内置蓝牙（BLE）**：GamePulse 直接连接手表，不需要启动 HeartRateMonitor。**同一块手表通常只允许一个程序连接**，使用内置蓝牙时请关闭 HeartRateMonitor（开发测试用的 iQOO WATCH GT2 即为此限制）。
   - **HeartRateMonitor（WS）**：沿用原方式；可勾选“WS 模式下由 GamePulse 自动启动 / 关闭 HeartRateMonitor.exe”。HeartRateMonitor 的 `config.json` 需保持：
     ```json
     "websocket_server": { "enabled": true, "port": "8001" }
     ```
   - 内置蓝牙首次使用请在「软件设置 → 心率数据源 → 扫描蓝牙设备」中扫描并选中手表（❤ 标记表示广播了心率服务），保存后生效。
3. 首页确认数据源显示“已连接”、手表显示“手表已连接”后点击 **开始记录**：
   - 选择游戏配置、填写游戏模式；
   - 可选赛前基线（默认 120 秒，填 0 跳过）→ 基线结束自动进入游戏记录；
   - 游戏中使用 `F1～F5`（全局快捷键）或点击首页事件按钮标记事件；
   - 在「事件管理」把某行「绑定功能」设为「开始对局 / 结束对局」后，按该行快捷键（或点首页「开始/结束对局」按钮）即可连续标记多场对局；开始新对局会自动结束上一场（仅游戏记录阶段可用）；
   - 可随时 **暂停 / 恢复**（暂停时长不计入有效游戏时长）；有进行中对局时结束记录会提示先结束/自动结束/取消；
   - 点击 **结束记录** 后选择“进入赛后恢复期监测”（默认 120 秒）或直接完成复盘。
4. 结束后的会话与对局出现在 **历史记录（记录会话）/ 单场复盘（完整会话或曲线视角切换某个对局）/ 多场对比（先选会话再选回合）/ 录像同步（按对局）** 中，可随时查看与导出；旧会话可在「管理对局」中手动补建对局。

> **全屏游戏快捷键**：如果游戏以管理员身份运行，Windows 会拦截普通权限程序的全局键盘输入。GamePulse 启动时默认自动请求管理员权限（UAC，可在「软件设置 → 全局快捷键权限」关闭或点“以管理员身份重启”）。独占全屏（Exclusive Fullscreen）模式建议改为无边框窗口运行，以配合心率悬浮窗。截图演示与完整使用说明以软件内为准。

## 页面与功能

| 页面 | 功能 |
|---|---|
| 首页 · 数据采集 | **实时控制中心**：数据源模式切换与连接状态/地址修改/连接断开/自动重连；实时心率大字；当前会话计时与阶段进度；开始/暂停/恢复/结束/跳过基线/完成恢复；当前对局编号/状态/时长与「开始对局 / 结束对局」按钮；当前配置事件按钮 + 全局「时间锚点」按钮；近 2 分钟实时曲线；最近事件 / 锚点（带归属标签：`[对局 #N]` / `[会话]` / `[对局 #N · 锚点 #K]`）；心率悬浮窗快捷开关 |
| 当前会话 | **本次记录会话管理工作台**（实时控制统一在首页）：会话概览（游戏/状态/开始时间/总记录时长/有效游戏时长/阶段说明）与整体统计（平均/最高/最低/有效点/缺失比例/事件数/对局数/完整性）；**本次对局列表**（对局 #/游戏名称/开始/结束/持续时长/状态/备注；保存对局备注、进入该对局复盘、管理对局入口）；**完整会话时间线**（阶段、对局起止、事件、锚点按时间排序）；**会话事件**（归属列 + 全部/仅会话事件/各对局筛选）；会话备注保存；空闲时为空状态 |
| 历史记录 · 记录会话 | 搜索/按游戏筛选；开始时间/游戏/总记录时长/平均/最高/最低/有效点/对局数/事件数/缺失率/完整性/状态；管理对局（查看/删除/备注/旧会话补建对局）；打开会话复盘；导出 CSV/JSON/摘要；删除（明确提示级联删除对局/采样/事件/锚点）；一键备份数据库 |
| 单场复盘 | 保留会话选择查看完整会话；「曲线视角」可切换全部阶段 / 仅游戏 / 赛前+赛后，或选择某个对局（回合）只看该对局（对局统计、对局事件、可选前30s/后60s上下文不计统计）；缩放/悬停；曲线上添加/拖动/编辑事件（对局视图自动归属该对局）；编辑会话/对局备注；导出 PNG（当前视图）/CSV/JSON；录像同步字段预留 |
| 多场对比 | **先选会话、再选回合（对局）**，支持跨会话/跨日期/跨游戏；对局相对时间 / 归一化进度心率曲线；平均/最高/最低柱状图；开局30s/收尾30s/赛后60s平均柱状图；赛后恢复曲线；日期趋势；指标明细（波动、高于阈值时长、开局/收尾/赛后恢复下降），阈值可设 |
| 录像同步 | 选择历史对局与对应对局锚点（对局内独立编号，删除/备注/已用于同步）；Steam 定位标记并暂停后校准回放；开始/暂停/停止历史心率；±0.1s/±0.5s 微调及偏移秒数直接输入；开始前绿色悬浮窗倒计时（默认 5 秒可改）；五种同步状态与数据缺失提示；悬浮窗回放模式；**按键设置**（锚点/校准快捷键自定义、锚点音效开关/文件/试听/音量） |
| 游戏配置 | 配置 CRUD、复制（含事件模板）、设为默认、导入/导出 JSON；配置名 + 默认游戏模式 + 说明 |
| 事件管理 | 事件 CRUD：名称、全局快捷键（录入/清除）、**绑定功能（无 / 开始对局 / 结束对局，同一功能只能绑定一行）**、启用开关、音效开关/文件、独立音量、颜色、上下排序、试听；快捷键合法性与冲突检测；改动暂存后显式保存（未保存时侧边栏“事件管理”后显示圆点）；修改不影响历史会话（历史保存快照）；新建游戏配置默认带 F1 对局开始（match_start.wav）/ F2 对局结束（match_end.wav） |
| 音效管理 | 音频输出设备枚举/切换（默认优先 WASAPI 低延迟）；内置 8 个默认音效试听/恢复默认（含录像同步锚点、对局开始/结束专用提示音）；**音效录制测试**（倒计时后播放，配合 OBS 回放确认音轨能录到提示音） |
| 心率悬浮窗 | 首页右上角“心率悬浮窗”一键开关；置顶、半透明、无边框，可拖动（未锁定）/右键菜单（锁定点击穿透、隐藏、重置位置）；软件设置里可调字号（px）、颜色、不透明度、显示格式（{bpm} {phase} {time} {game}）；第二行状态可关闭 / 文字说明（阶段·时间·游戏）/ 简化图标（赛前⏳、游戏中▶、暂停⏸、赛后⏳ + 时间，赛前/赛后显示倒计时），实时预览并自动保存 |
| 软件设置 | **心率数据源**（自动 / 内置蓝牙 / HeartRateMonitor WS、蓝牙设备扫描绑定、回退开关、托管 HRM 进程）；**全局快捷键权限**（管理员状态显示、以管理员身份重启、启动时自动请求管理员权限）；**心率悬浮窗设置**；WebSocket 地址、自动连接、重连退避；默认基线/恢复时长；中断阈值与名义采样间隔；音效缓冲；数据目录/导出目录/日志目录打开、数据库备份；连接日志 |

## 独立打包（验证中）

当前提供 PyInstaller onedir 独立打包验证（不替换源码运行方式、不要求目标电脑安装 Python）：

- 构建依赖：`requirements-build.txt`
- 打包配置：`packaging/GamePulse.spec`
- 构建说明：`packaging/README.md`
- 验证报告：`docs/PACKAGING.md`
- 产物：`dist/GamePulse/GamePulse.exe`（约 108 MiB，打包版版本号 `2.1-PreReleases`；首次运行自动创建用户数据目录）

用户数据目录：冻结版默认 `%LOCALAPPDATA%\GamePulse\data`；在 `GamePulse.exe` 同级放置空文件 `portable.flag`（或设置 `GAMEPULSE_PORTABLE=1`）可切换为便携模式（`<exe目录>\data`）；源码运行仍使用项目目录 `data/`，环境变量 `GAMEPULSE_DATA_DIR` 可显式覆盖。

## 数据与架构

```
GamePulse.exe                启动器（带图标，调用 .venv\Scripts\pythonw.exe 运行 main.py；源码 tools/launcher/）
main.py                      入口（单实例、自动 UAC 提权、图标、AppUserModelID）
gamepulse/
  app.py                     AppController：装配模块、数据源/快捷键/悬浮窗/页面导航/关闭清理
  paths.py                   路径约定（全部落在项目 data/ 下）
  core/
    protocol.py              WS JSON 与 BLE 0x2A37 心率解析与有效性判定
    ws_client.py             独立线程 asyncio WebSocket 客户端，指数退避自动重连
    ble_client.py            独立线程 bleak BLE 直连客户端（扫描/连接 0x180D/订阅 0x2A37/保活看门狗/重连）
    source_manager.py        数据源管理：自动 / 蓝牙 / WS / 回退 WS / 监督切换 / 托管 HRM 进程
    engine.py                RecordEngine 单后台线程：采样/事件/阶段状态机、时间轴、落库批量提交
    database.py              SQLite（WAL）schema 与读写封装
    stats.py                 会话统计/缺失率/完整性
    hotkeys.py               keyboard 全局快捷键注册、冲突检测、按键录入、同步快捷键边沿触发
    playback.py              Steam 录像时间轴历史心率回放控制器（单调时钟匹配采样）
    audio.py                 sounddevice 低延迟回调混音引擎 + 默认音效合成
    exporter.py              CSV / JSON / 摘要导出
    video_sync.py            录像同步预留接口（数据模型、时间映射）
    config.py                data/config.json 设置
  ui/                        PySide6 深色主题、图表组件、悬浮窗、9 个页面与对话框
assets/                      应用图标
data/                        运行后生成（已 gitignore）：gamepulse.db、config.json、logs/、sounds/、backups/、exports/
docs/PROTOCOL.md             WebSocket 协议实测记录
docs/BLE_PROTOCOL.md         内置蓝牙直连协议实测（GATT 服务 / 0x2A37 格式 / 单连接限制）
docs/SYNC.md                 Steam 录像时间轴同步：锚点表/单调时钟回放/快捷键/测试与已知限制
docs/MATCH.md                记录会话与独立对局（Match）管理重构：数据模型/迁移/对局快捷键/页面改造/测试
docs/TEST_REPORT.md          测试与验收记录
tools/                       协议探针（probe_ws.ps1 / ble_probe.py）、UI 冒烟脚本（smoke_ui.py）、启动器源码与构建脚本（launcher/、build_launcher.ps1）
tests/                       单元 / 集成测试
```

线程模型：数据源线程 → 队列 → RecordEngine 记录线程（同时负责 SQLite 写入与 0.5 秒批量事务提交）；
快捷键钩子线程只捕获时间戳 + 非阻塞入队 + 音效入队；音频回调线程在首次混入时回填 `sound_play_timestamp`；
界面线程只读引擎快照、`heart_rate_samples` 表只增不改。单调时钟 `time.monotonic()` 计算会话内相对时间。

## 数据完整性要点

- 原始采样不修改、不平滑、不插值；无效/无信号消息照实以 `validity=no_signal/invalid/parse_error` 落库并保留 `raw_payload`。
- 数据中断（相邻有效点间隔 > 阈值）写入 `data_gaps`，复盘图中灰色断口、曲线断开显示，缺失比例按名义间隔估算。
- 暂停期间数据以 `phase=paused` 单独保存，不计入有效游戏时长与统计。
- 崩溃/断电后重启会提示“发现未完成的会话”，可恢复为暂停状态继续记录，或保存为“异常中断”。
- 关闭窗口时若有进行中会话会提醒：结束并保存后退出 / 保留会话直接退出（下次恢复）/ 取消。
- 会话保存触发时的 `profile_snapshot`（配置与事件列表），之后修改模板不影响历史复盘事件。
- 事件音效失败不影响事件记录（`sound_played` 如实记录）；`sound_play_timestamp` / `sound_play_mono` 为音频回调实际开始播放时刻。
- 蓝牙链路：每 4 秒读取可读特征保活；心率通知静默超过 12 秒判定中断并主动重连；连接超时默认 8 秒、重连退避 1→2→4 秒；手表重新广播后自动连回。

## 录像同步（预留）

- `sessions` 表已有 `video_path / video_start_utc / video_offset_ms` 字段，单场复盘页可填写保存。
- `events` 表保存事件系统时间、会话相对时间、音效实际播放时间、唯一 ID 作为 OBS 音轨对齐锚点。
- `gamepulse/core/video_sync.py` 定义了 `VideoSyncLink / EventSyncMarker / VideoSyncProvider` 及
  `map_epoch_to_video_ms()`；后续实现 Provider（音轨提示音识别、视频播放联动、游标同步）即可接入，不影响采集层。
- JSON 导出包含 `video_sync.event_sync_markers`，便于离线分析。

## 音效与 OBS 同步验证

1. OBS 添加“应用程序音频采集 / 桌面音频”，选择与 GamePulse 相同的输出设备；
2. 打开 GamePulse → 音效管理 → 音效录制测试，先在 OBS 开始录制，点击“开始录制测试”；
3. 倒计时结束播放提示音后停止录制并回放，确认 OBS 音轨能录到该提示音（软件显示“已播放”不等于 OBS 捕获成功，必须回放验证）；
4. 若录不到：检查 OBS 音频监视、Windows 声音输出设备是否一致；可在“音效管理”切换输出设备后重试。

## 测试

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
$env:QT_QPA_PLATFORM="windows"; .venv\Scripts\python.exe tools\smoke_ui.py   # 生成截图到 tools/shots/
```

详细结果见 `docs/TEST_REPORT.md`，协议记录见 `docs/PROTOCOL.md`、`docs/BLE_PROTOCOL.md`。

## 技术选型说明

- 技术栈：Python 3.12 + PySide6 + PyQtGraph + SQLite + websockets + bleak + keyboard + sounddevice + NumPy。
- 未使用 Pandas：统计仅需均值/极值/中位数，纯 Python 实现避免额外依赖。
- 音频播放选用 `sounddevice` 回调混音（而非 QMediaPlayer/QSoundEffect）：回调中只混音、不阻塞、每事件独立音量、可叠加，
  并能获得实际开始播放时刻；默认优先 WASAPI 输出（典型设备延迟约 20~40ms，MME 约 100ms）。
- 启动器 `GamePulse.exe` 由 C# 编译（内嵌应用图标，约 120KB），只负责以项目目录为工作目录启动
  `.venv\Scripts\pythonw.exe main.py`，不打包 Python 依赖：更新源码即时生效；首次使用按上文安装 `.venv` 即可。
  源码见 `tools/launcher/GamePulseLauncher.cs`，可用 `tools/build_launcher.ps1` 重新编译（使用 Windows 自带的 .NET Framework 编译器）。

## 版本管理与回退

- 源码/构建版测试标签使用 **`vX.Y-Beta`** 格式（如 `v2.1-Beta`；历史标签 `v1.0-beta`～`v2.0-beta` 保留），打包版版本号使用 **`vX.Y-PreReleases`**（如 `v2.1-PreReleases`），两者基础版本保持同步；稳定版本再去掉后缀发布；
- 回退到某个旧版本：`git checkout v1.0-beta` 或直接在 GitHub Releases 页面下载对应版本的源码压缩包（当前仅有 `v1.0-beta` 一个预发布）；
- 新版本仅在明确告知时打新标签并推送，**旧标签与旧版本永久保留**，不覆盖、不删除。
