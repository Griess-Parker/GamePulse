# GamePulse 测试与验收记录（v1.0）

环境：Windows 11 / Python 3.12 / PySide6 6.12 + PyQtGraph 0.14 + bleak 3.1 + sounddevice 0.5
说明：开发过程中内部迭代编号已全部并入首个正式发布版本 **1.0**；本文件中的设备地址、会话名称等个人信息均已脱敏。

## 1. 自动化测试（全部通过）

命令：`.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"` → **Ran 24 tests, OK**

| 测试文件 / 测试类 | 覆盖点 |
|---|---|
| `test_core.py` · ProtocolTests | 实测 `disconnected` 消息→no_signal；`connected+heart_rate`→valid；越界 bpm→invalid；非法 JSON/空消息/非对象→parse_error；可选 timestamp 字段解析 |
| `test_core.py` · HotkeyUtilTests | 快捷键标准化、冲突检测（仅启用事件）、合法性校验（组合键通过 `keyboard.parse_hotkey`） |
| `test_core.py` · EngineIntegrationTests | 完整流程：开始→采样→同时刻多事件（音效成功/失败）→暂停（暂停样本不计入）→恢复→3 秒缺口→结束→恢复期→自动完成；统计（平均/最高/最低/有效点数/恢复均值/恢复末值/结束心率）、缺失与完整性 partial、缺口落库、CSV/JSON 数据、录像同步锚点；基线→游戏自动切换；音效失败仍记录事件；非游戏阶段忽略事件；连接状态日志；异常退出后恢复继续记录 |
| `test_ws_client.py` · WsReconnectTests | 本地模拟 WebSocket 服务端：连接→收消息→服务端断开→客户端自动重连（reconnecting/connected 状态序列）；`running()` 状态正确 |
| `test_ble.py` · BleMeasurementTests | 实测帧 `00 58`→88；16 位心率；接触位；能量消耗 + RR 间期换算；截断/空包→parse_error 不崩溃 |
| `test_core.py` · DatabaseTests | 配置 CRUD/复制/设默认/导出导入；快照隔离（修改事件模板不影响已存快照） |

## 2. 真实环境集成检查

| 项目 | 结果 |
|---|---|
| HeartRateMonitor WebSocket（8001） | 默认关闭，改为 `"websocket_server": {"enabled": true}` 并重启后正常监听 ✅ |
| WsClient 连接真实服务 | connecting → connected → 主动断开；离线帧解析为 `no_signal`，在线帧 `{"heart_rate": 80, "connected": true, "status": "connected"}` 解析为 valid，约 1Hz ✅ |
| 真实应用启动 | 数据源连接成功；F1–F5 全局热键注册成功；日志、数据库、音效、配置目录均在 `data/` 生成 ✅ |
| 音频设备与播放 | 枚举 MME / WASAPI 多设备；默认优先 WASAPI（典型延迟约 22ms，MME 约 107ms）；WAV 播放 `on_start` 回调成功触发（首次冷启动约 0.19s，之后 0–15ms；程序启动时预热流） ✅ |
| 内置蓝牙直连 | `tools/ble_probe.py`：扫描到支持 0x180D 的测试手表；GATT 含 180D / 2A37(notify) / 2A38 / 2A39；15 秒 15 帧（平均 0.998s，`00 58`→88）；断开 0.11s、重连 0.88s 恢复推送；单连接限制确认 ✅ |
| BLE 端到端记录 | 自动模式约 3.8 秒经 BLE 连上；录得会话：5.5 秒有效时长 / 5 有效点 / 平均 83.0 / 最高 86 / 1 事件（音效时间回填）/ 2 秒恢复期 2 点；`raw_payload` 为 `ble-hrs` JSON ✅ |
| BLE 真实应用启动 | `source=ble state=connected watch=True bpm=88`，F1–F5 注册成功 ✅ |
| 数据源自动 / 回退（本地模拟 WS 服务） | auto 0.1 秒选中 WS 收心率 ✅；强制 BLE 不可达地址 + WS 在服务约 2.7 秒回退 WS ✅；WS 断流约 16 秒切回 BLE ✅ |
| 蓝牙失败（无 WS 服务） | 保持 BLE 自动重试并提示“蓝牙未找到手表…”，不空转 WS 重连，`running()` 不报错 ✅ |
| 蓝牙扫描 API | `BleClient.scan(6s)` 正确识别目标手表 `has_hr=True` 并优先排序 ✅ |
| OBS 录制捕获提示音 | 软件侧提供倒计时录制测试与设备切换，并提示不能仅凭“已播放”判断；需使用者在自己的 OBS 音频配置下回放确认 |

## 3. 界面冒烟测试

命令：`$env:QT_QPA_PLATFORM="windows"; .venv\Scripts\python.exe tools\smoke_ui.py` → **SMOKE_OK**（生成截图到 `tools/shots/`，已 gitignore）

- 逐页渲染无异常：首页（空闲 / 游戏中）、当前会话、单场复盘（全部阶段 / 仅游戏阶段）、历史记录、多场对比（曲线 / 柱状图 / 恢复 / 日期趋势）、游戏配置、事件管理、音效管理、软件设置。
- 模拟实时记录、事件、暂停恢复、结束与恢复期自动完成；新会话进入复盘页。
- 事件拖动移动后数据库 `elapsed_ms` 正确更新；图表 PNG 导出成功。
- 心率悬浮窗：显示（`❤ 88` + 第二行状态）、锁定点击穿透、隐藏、字号实时伸缩（18/24/30/48px 对应 144×60 / 144×67 / 156×77 / 222×107）均验证通过。
- 事件管理暂存→保存→热键重注册、撤销、切换配置保护流程验证通过（新建/编辑对话框实例化回归检查）。
- 鼠标悬停游标标签：中间 / 右侧位置 label 边界均落在 ViewBox 内，不被裁切。

## 4. 数据安全与异常处理核对

| 要求 | 实现 |
|---|---|
| 断线自动重连 | WsClient / BleClient 独立线程 + 指数退避 + 连接日志 ✅ |
| 重连不伪造数据 | 无消息即无样本；缺口写入 `data_gaps`，图表断开显示 ✅ |
| 记录中断时间 | `data_gaps` 表 + 原因（接收中断/结束前无有效数据） ✅ |
| 意外关闭恢复 | 启动检测 recording/paused 会话，弹窗恢复为暂停或保存为 interrupted ✅ |
| 事务写入 / 定期提交 | WAL + 每 0.5s 批量事务提交 + 每 2s 更新会话进度；退出前 flush ✅ |
| 采集与界面隔离 | 数据源线程 → 队列 → RecordEngine 线程；UI 只读快照/只读连接 ✅ |
| 音效不阻塞采集 | 热键回调仅入队；PortAudio 回调只混音；播放失败不影响事件 ✅ |
| 关闭前提醒未结束会话 | 结束并保存 / 保留会话退出 / 取消 ✅ |
| 数据库备份 | 历史记录与设置页“备份数据库”，SQLite backup API 写到 `data/backups` ✅ |
| 不上传个人数据 | 无任何网络上传代码；仅连接本机 `127.0.0.1` ✅ |
| 关键异常写日志 | RotatingFileHandler 写入 `data/logs/gamepulse.log`，全局 excepthook 记录并弹窗提示 ✅ |

## 5. 已知限制 / 后续项

1. 部分手表同一时刻仅允许一个 BLE 中心连接：内置蓝牙模式请关闭 HeartRateMonitor；自动模式在 HRM 正在服务时优先用 WS 规避冲突。
2. 手表长时间未连接会自动关闭心率广播：需在手表上重新开启，GamePulse 会自动重连（约十几秒内）。
3. 独占全屏（Exclusive Fullscreen）下置顶悬浮窗无法覆盖游戏画面，建议使用无边框窗口模式。
4. 若目标游戏以管理员身份运行，GamePulse 也需管理员权限才能接收全局快捷键（启动时默认自动请求 UAC，可在设置关闭）。
5. 音效输出到 OBS 的捕获需使用者按 README 实测一次；默认 WASAPI 设备与 OBS 监听不一致时可在“音效管理”切换设备。
6. 托管 HeartRateMonitor 进程功能已实现（WS 模式可勾选自动启动 / 关闭），但 HRM 自身需连接手表后才会有数据；日常推荐直接使用内置蓝牙。
7. 未打包单文件 exe（直接 `run_gamepulse.bat` 启动）；Excel 导出为可选项，未实现（CSV/JSON/PNG 已实现）。
8. 录像同步为预留接口：字段 + 数据结构 + 时间映射函数已就绪，未实现视频播放与音轨识别。

## 6. 优化与修复摘要（并入 v1.0）

- 修复事件编辑弹窗中 `self.event` 遮蔽 `QDialog.event()` 导致的崩溃（改名为 `_event_data`）。
- 事件管理改为“暂存 → 显式保存 / 撤销”，与游戏配置页一致，切换配置有未保存提醒。
- 悬浮窗字号改用像素（14~96px，默认 30px，可实时预览），去掉空闲第二行文字并收紧自适应边框。
- 悬停游标标签锚点改为顶部对齐并在右边缘自动翻转。
- BLE 链路：加入保活读取（每 4s 读取 0x2A38）与通知静默看门狗（>12s 主动重连）；连接超时默认 8s，重连退避上限 4s；WS 无心率 15s 自动切回蓝牙；蓝牙失败仅在实测 WS 在服务时回退。
- 修复 WS 回退后 `WsClient` 缺少 `running()` 导致的崩溃。

## 7. 录像同步功能（v1.2-beta，待实机 Steam 联调）

- 新增 `tests/test_sync.py`（8 项）：v1→v2 迁移不丢采样、锚点 CRUD/级联/删除不影响采样、游戏/暂停/基线阶段锚点、回放状态机与微调、暂停采样参与回放、缺口/无效/无采样缺失提示、快捷键冲突；全量 **Ran 35 tests, OK**（含默认锚点音效与配置持久化、偏移绝对输入与范围钳制、开始倒计时与暂停取消）。
- UI 冒烟（offscreen 与 windows）：新增录像同步页（校准/播放截图）与悬浮窗回放模式验证，**SMOKE_OK**。
- 真实数据库副本迁移：schema 1→2，16438 条采样、6 场会话数量与数据不变。
- F11 共存（Win32 钩子层）：`suppress=False` 不吞噬按键，独立低层钩子与 keyboard 热键同时收到 F11；长按重复问题已通过边沿触发修复（连续 5 次按下只触发 1 次）。
- **待人工确认**：Steam 后台录制中按 F11 是否实际出现时间轴标记，以及 OBS 录制回放同步效果。详见 `docs/SYNC.md`。

## 8. 记录会话与独立对局管理重构（v1.3-beta）

- 新增 `tests/test_matches.py`（5 项）：v2→v3 迁移与自动备份/幂等、对局 CRUD、事件/锚点关联与删除策略、`bind_function` 导出导入兼容。
- 新增 `tests/test_match_engine.py`（4 项）：绑定开始/结束事件（同时记录事件、自动结束上一场）、仅游戏阶段与结束会话保护（三选一）、异常恢复保留/收尾、F11 锚点需对局且按对局编号。
- 新增 `tests/test_match_review.py`（6 项）：对局统计范围/上下文不计统计、扩展指标、旧事件/锚点补建归入与删除解除关联、回放按对局隔离锚点。
- 全量测试：**`Ran 50 tests, OK`**；新建配置默认事件（F1 对局开始 / F2 对局结束 + 绑定 + 专用音效）已由自动化与冒烟断言覆盖。
- 真实数据库副本迁移：schema 2→3、备份成功、16741 条采样哈希一致、旧事件 44 条/锚点 24 条保留且 `match_id` 为空、旧会话不自动生成对局。
- UI 冒烟 `SMOKE_OK`：对局统计/复盘对局视角（`04b_review_match.png`）、历史记录记录会话列（`06_history.png`）、多场对比先会话后回合与指标（`07`~`10a_compare_*.png`）、录像同步按对局（`10b_sync_calibrated.png`）、事件管理绑定功能保存/重复检测、旧会话补建对局。
- 新增冒烟：音效库 8 个默认音效与操作列完整显示、悬浮窗简化图标模式（`19_overlay_icon_gaming.png`；验证 ▶/⏳ 与赛前/赛后倒计时文本、第二行关闭）、复盘“赛前+赛后”视角（`05b_review_base_recovery.png`）与旧视角项移除、设置页状态行模式控件、侧边栏未保存圆点（事件/游戏配置/录像同步）、游戏配置“编辑”按钮文案。
- 实机人工回归待做：真实对局按键（绑定 F1/F2 等）连续多局、结束后从历史/复盘/对比/同步全链路走一遍。

## 9. 首页 / 当前会话职责调整（v2.0-beta）

- 新增 `tests/test_session_workbench.py`（3 项）：首页最近事件/锚点归属标签（对局事件/会话事件/对局锚点/旧会话锚点）；当前会话空闲空状态且无实时控制按钮；进行中会话的概览统计、本次对局列表与备注保存、进入对局复盘传对局 ID、会话事件归属与筛选、完整时间线（阶段+对局+事件+锚点）、会话备注、结束会话后回到空状态。
- 全量自动化：**`Ran 53 tests, OK`**（原 50 项 + 新增 3 项）。
- 离屏 UI 冒烟 **`SMOKE_OK`**：新增截图 `03_session_gaming.png`（当前会话工作台）、`03b_session_idle.png`（空闲空状态）；首页 `02_home_gaming.png` 验证归属标签；验证当前会话页不含暂停/恢复/结束/开始对局/结束对局等实时控制按钮，空闲时不显示刚结束会话。
- 无数据库 schema 变更；采集、回放、对比、录像同步、导出逻辑未改动。

## 10. 独立打包与路径适配（v2.0-beta 之后，本地验证，未推送）

- 新增 `tests/test_paths.py`（6 项）：源码模式、`GAMEPULSE_DATA_DIR` 覆盖、安装模式 `%LOCALAPPDATA%\GamePulse\data`、便携模式 `portable.flag`、`GAMEPULSE_PORTABLE=1`、无 LOCALAPPDATA 回退；全量 **`Ran 59 tests, OK`**。
- 路径适配：`gamepulse/paths.py`（`RESOURCE_DIR`/`EXE_DIR`/`DATA_DIR` 分离）、`main.py`、`gamepulse/app.py`（冻结提权重启）、`gamepulse/ui/main_window.py`（图标资源）、`gamepulse/core/source_manager.py`（托管 HRM 路径）。
- 独立构建环境：`E:\APP\心率投屏工具\GamePulse-build\venv`（Python 3.12.2 / PyInstaller 6.22.3 / PySide6-Essentials 6.12.1，不含 WebEngine/Addons/Pdf/Pillow），依赖清单 `requirements-build.txt`，spec `packaging/GamePulse.spec`。
- 首次 onedir 打包（补回 `PySide6.QtOpenGL`/`QtOpenGLWidgets` 隐藏导入与 `pydoc` 标准库后）正常启动；打包运行时自检 `SMOKE_OK`（覆盖全部页面、对局/事件/锚点、复盘、多场对比、录像同步与回放、悬浮窗、PNG/CSV/JSON 导出）。
- 真实 `dist/GamePulse/GamePulse.exe` 端到端（本地模拟 WS + 真实全局快捷键 F1/F11/F2 + 界面开始/结束）：`OPT_E2E_OK`，会话 `completed`、平均 93.2 BPM、39 有效点、2 事件、1 锚点 1 对局全部落库。
- 模式/隔离/持久化：`PKG_MODES_OK`（安装模式、便携模式、双用户隔离、重启配置保留、160 个加载模块全部位于 dist 或 C:\Windows）。
- BLE/WinRT：打包版实际以蓝牙地址启动，`connection_log` 记录 `BleakDeviceNotFoundError` 与自动重连（`BLE_OPT_OK`）；真实手表连接待人工实测。
- 体积优化：约 141.0 MiB → **107.78 MiB（252 文件，du 109 MiB）**；移除 Qt 翻译、`opengl32sw.dll`、`Qt6Network.dll`、非必要 Qt 插件与非 win64 PortAudio 库；裁剪后重跑自检 `SMOKE_OK`、真实 exe E2E、模式/隔离、BLE、PNG/CSV/JSON 导出全部通过。
- 待人工/后续：真实 BLE 手表采集、真实音频听感、全屏全局快捷键与 UAC 提权、文件对话框点击；主人稍后启用虚拟机做最终干净 Windows 验收。详见 `docs/PACKAGING.md`。

## 11. 默认值调整、曲线误判断层修复、设置页防误触与 2.1-Beta / 2.1-PreReleases（2026-12-31，本地）

- 默认值：赛前基线/赛后恢复默认 120 秒；时间锚点默认 F10；回放校准默认 **Ctrl+F10**。旧配置一次性迁移（基线/恢复 180→120、锚点 F11→F10、校准 Ctrl+F11→Ctrl+F10、低于 2×采样间隔的 gap_threshold_ms→3000、写入 `config_revision=3`），自定义值保留。软件设置页所有 `QSpinBox`/`QDoubleSpinBox`/`QSlider` 禁用鼠标滚轮修改数值。
- 曲线断续根因：旧配置 `gap_threshold_ms=1000` 小于约 1Hz BLE 采样间隔（实测 0.84~1.26s），每次抖动都被记成“接收中断”，生成大量缺口阴影并打断曲线。修复：实际阈值 `max(配置值, 2×名义采样间隔)` 同时用于引擎缺口判定与复盘曲线；设置页阈值下限 2000ms 并加说明。真实旧会话副本验证：旧 1000ms 渲染 37 处 NaN 断线，新 3000ms 仅 2 处阶段边界。
- 新增 `tests/test_config_gap.py`（7 项）与设置页禁滚轮测试，全量 **`Ran 67 tests, OK`**；源码冒烟 `SMOKE_OK`；打包版重打为 **2.1-PreReleases**（源码/构建版 **2.1-Beta**），打包自检 `SMOKE_OK`、真实 exe 端到端回归与旧配置副本迁移验证（详见 `docs/PACKAGING.md`）。
