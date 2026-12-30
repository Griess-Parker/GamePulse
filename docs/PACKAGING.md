# GamePulse 独立打包与产品化验证报告（第一阶段）

> 阶段：独立打包验证（不制作安装程序、不上传 GitHub、不替换现有可运行版本）
> 版本：源码/构建版 **`v2.1-Beta`**；**独立打包版版本号 `v2.1-PreReleases`**（`packaging/VERSION`）；两者基础版本一致、仅后缀区分
> 日期：2026-12-31
> 技术路线：Python 3.12.2 + PySide6-Essentials 6.12.1 + PyInstaller 6.22.3，**onedir** 模式

---

## 1. 独立构建环境与依赖清单

| 项目 | 内容 |
|---|---|
| 构建虚拟环境 | `E:\APP\心率投屏工具\GamePulse-build\venv`（项目外，E 盘） |
| pip 缓存 / 临时目录 | `E:\APP\心率投屏工具\GamePulse-build\pip-cache`、`E:\APP\心率投屏工具\GamePulse-build\tmp` |
| Python | 3.12.2 (win64)（venv 由本机 C 盘基础 Python 创建，仅用于构建期；产物自带 `python312.dll`） |
| PyInstaller | 6.22.3（+ pyinstaller-hooks-contrib 2026.11） |
| PySide6 | **PySide6-Essentials 6.12.1**（仅 QtCore/QtGui/QtWidgets 等，不含 WebEngine/Addons/Pdf） |
| pyqtgraph | 0.14.0 |
| NumPy | 2.5.5 |
| bleak / winrt | bleak 3.1.0 + winrt-runtime 4.2.1 + 8 个 winrt 命名空间包 |
| websockets | 17.4 |
| sounddevice | 0.5.6（含 `_sounddevice_data` PortAudio） |
| keyboard | 0.13.5 |
| 其他 | shiboken6 6.12.1、cffi 2.1.1、pycparser 3.12、typing_extensions 4.16.0、colorama 0.4.6 |
| 已排除 | Pillow（全项目未导入）、PySide6 WebEngine/Addons/Pdf、pip 等 |
| 现有开发环境 | `.venv`、`.cache`、`data/`、根目录 `GamePulse.exe` 启动器、`requirements.txt` **均未改动** |
| 依赖清单文件 | `requirements-build.txt`（完整锁定，可直接重装） |

验证：使用该精简构建环境（未装 Pillow / 不带 WebEngine/Addons/Pdf）在源码模式下运行 `unittest` **59 项通过**、`tools/smoke_ui.py` **SMOKE_OK**。

---

## 2. PyInstaller spec 与构建方式

- **spec 文件**：`packaging/GamePulse.spec`（已允许入库：`.gitignore` 增加 `!packaging/GamePulse.spec`）
- **构建说明**：`packaging/README.md`
- **构建命令**（在项目根目录执行，TEMP/TMP 指向 E 盘）：

```powershell
$env:TEMP = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
$env:TMP  = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
E:\APP\心率投屏工具\GamePulse-build\venv\Scripts\python.exe -m PyInstaller `
    --noconfirm --clean packaging\GamePulse.spec
```

- **配置要点**：
  - onedir、`console=False`（`--windowed`）、EXE 图标 `assets/gamepulse.ico`、窗口标题正常。
  - 仅打包 `main.py` / `gamepulse` / `assets/gamepulse.ico`；**不打包** `data/`、`tests/`、`tools/`、`docs/`、`.git/`、`.cache/`、`.venv/`。
  - 隐藏导入：`PySide6.QtOpenGL`、`PySide6.QtOpenGLWidgets`（`pyqtgraph.Qt.OpenGLHelpers` 通过 `importlib` 动态导入；首次构建漏收已修复）。
  - 保留 `PySide6.QtSvg` / `Qt6Svg.dll`（`pyqtgraph.exporters` 导入时会加载 `SVGExporter`）。
  - 保留 `winrt` 动态加载的 `_table.pywinrt` 与 `_winrt*.pyd`（`bleak` 的 WinRT 后端）。
  - 保留 `_sounddevice_data/portaudio-binaries/libportaudio64bit.dll`。
  - 排除列表：`PIL/Pillow`、`tkinter`、`pytest`、其他 Qt 绑定（PyQt5/PyQt6/PySide2）、未使用的科学库，以及 PySide6 未用模块（WebEngine/Pdf/Qml/Quick/3D/Charts/Multimedia/Designer/Sql/Network/DBus/Bluetooth 等）；`QtOpenGL/QtOpenGLWidgets/QtSvg/QtCore/QtGui/QtWidgets` 不在排除列表。
  - 注意：首次构建曾排除 `pydoc` 导致 `pyqtgraph.parametertree` 导入失败；已恢复标准库模块，不排除标准库。
- **打包期间问题与修复记录**：
  1. `ModuleNotFoundError: PySide6.QtOpenGL` → 从 excludes 移除并把 `QtOpenGL`/`QtOpenGLWidgets` 加入 hiddenimports。
  2. `ModuleNotFoundError: pydoc` → 移除标准库排除项。
  3. 两次修复后真实 `GamePulse.exe` 正常启动（主窗口、悬浮窗、SQLite、配置、默认音效、日志均正常生成）。

---

## 3. 路径适配代码变更说明

### 3.1 `gamepulse/paths.py`

拆分三类路径：

| 变量 | 源码运行 | PyInstaller 冻结运行 |
|---|---|---|
| `EXE_DIR` | 项目根目录 | `GamePulse.exe` 所在目录 |
| `RESOURCE_DIR` | 项目根目录 | `sys._MEIPASS`（onedir 的 `_internal/`） |
| `APP_DIR` | 项目根目录 | 等于 `EXE_DIR`（兼容） |

**用户数据目录（`DATA_DIR` / `DATA_MODE`）优先级**（由纯函数 `resolve_data_dir()` 计算，便于测试）：

1. 环境变量 `GAMEPULSE_DATA_DIR` → `env`（测试/冒烟/显式覆盖）
2. 冻结运行时：`GAMEPULSE_PORTABLE=1` 或 exe 同级存在 `portable.flag` → `portable`：`<exe目录>\data`
3. 冻结运行时：默认 → `installed`：`%LOCALAPPDATA%\GamePulse\data`（无 `LOCALAPPDATA` 时回退 `~/AppData/Local/GamePulse/data`）
4. 源码运行 → `source`：项目目录 `data/`（保持原有开发习惯）

不做“路径是否可写”的猜测；升级/替换程序目录不会覆盖数据。`GAMEPULSE_DATA_DIR` 仍可用于冒烟测试隔离。

### 3.2 其他文件适配

| 文件 | 变更 |
|---|---|
| `main.py` | 图标改从 `paths.RESOURCE_DIR` 读取；`_maybe_elevate()` 冻结时用 `sys.executable`（即 `GamePulse.exe`）+ 透传参数 + `paths.EXE_DIR` 作为工作目录，源码模式保持原逻辑；异常日志路径提示改为实际 `paths.LOG_DIR` |
| `gamepulse/app.py` | `elevate_now()` 与 `main.py` 同样区分冻结/源码重启目标，不再假设 `APP_DIR/main.py` 存在 |
| `gamepulse/ui/main_window.py` | 窗口图标改为 `paths.RESOURCE_DIR / "assets" / "gamepulse.ico"` |
| `gamepulse/core/source_manager.py` | `default_hrm_exe()` 冻结时在 exe 同级/上级目录查找 `HeartRateMonitor.exe`，源码模式保持原路径 |
| `tools/smoke_ui.py` | 新增 PNG/CSV/JSON 三类导出的断言，供源码与打包自检共用 |
| `tests/test_paths.py` | 新增 6 项路径测试：源码模式、env 覆盖、安装模式、便携标识、`GAMEPULSE_PORTABLE=1`、无 LOCALAPPDATA 回退 |

**源码回归**：`Ran 59 tests, OK`（原 53 + 路径 6）；`tools/smoke_ui.py` `SMOKE_OK`。

---

## 4. 首次打包产物与实际大小

| 阶段 | 逻辑大小 | `du` 磁盘占用 | 文件数 | 说明 |
|---|---:|---:|---:|---|
| 首次功能版（补回 QtOpenGL 后） | 约 **141.0 MiB** | 143 MiB | ~372 | 含全部 Qt Essentials 插件、99 个翻译、`opengl32sw.dll` 等；功能完整 |
| **优化后（当前 `dist\GamePulse`）** | **107.79 MiB** | 109 MiB | 253 | 已通过全部自检与真实 exe 回归（含 2.1-PreReleases 版本与 120 秒/F10/Ctrl+F10 默认值、曲线缺口修复、设置页禁滚轮） |
| ZIP 分发压缩估算 | 约 **50–70 MiB** | — | — | 尚未制作 ZIP（下一阶段） |

- 当前产物目录：`dist\GamePulse\GamePulse.exe`（7.15 MiB）+ `dist\GamePulse\_internal\`（100.6 MiB）
- **发布目录中无 `data/`、无数据库/配置/日志/备份、无 `portable.flag`**；首次运行自动创建数据目录。
- 自检/测试用中间产物位于 `E:\APP\心率投屏工具\GamePulse-build\`（项目外），不进入 `dist\`。

---

## 5. 完整功能回归测试报告

### 5.1 自动化与打包运行时验证

| 测试 | 方式 | 结果 |
|---|---|---|
| 源码单元/集成测试 | 构建环境运行 `unittest`（59 项） | ✅ `Ran 59 tests, OK` |
| 源码离屏 UI 冒烟 | 构建环境运行 `tools/smoke_ui.py` | ✅ `SMOKE_OK` |
| 打包运行时完整 UI 自检 | 使用相同依赖/排除/裁剪配置构建 `GamePulseSelfTest.exe`（仅测试用，不进入发布目录），运行完整 `tools/smoke_ui.py` 流程 | ✅ `SMOKE_OK`（16.7s，退出码 0） |
| 真实 `GamePulse.exe` 端到端 | 隔离环境启动，本地模拟 WS 心率源，鼠标点击“开始记录/结束记录”，`keyboard` 库发送真实全局快捷键 F1/**F10**/F2，SQLite 断言 | ✅ `PRE_E2E_OK` |
| 模式/隔离/持久化 | 安装模式、便携模式、双用户、重启配置保留、进程模块路径扫描 | ✅ `PKG_MODES_OK` |
| BLE/WinRT 后端 | 实际 exe 以 `source_mode=ble` + 蓝牙地址启动，读取 `connection_log` | ✅ 记录 `BleakDeviceNotFoundError: Device with address ... was not found.` 并自动重连（说明 WinRT/bleak 已实际运行，非导入失败） |

### 5.2 PRD 15 项逐项对照

| # | 验证项 | 验证结果 | 方式 / 证据 |
|---:|---|---|---|
| 1 | 程序正常启动和关闭 | ✅ | 真实 exe 多次启动/`WM_CLOSE` 退出码 0；主窗口标题正确；安装/便携模式均正常 |
| 2 | 界面、图标、输入框、下拉框、文件对话框 | ✅（文件对话框未自动点击） | 打包自检渲染全部页面并截图；真实 exe 主窗口/开始/结束对话框实际点击通过；标题栏/任务栏图标正常；`QFileDialog` 为 Qt 自带原生对话框，未单独自动化点击，建议人工点一次导出路径 |
| 3 | 蓝牙设备连接与心率采集 | ⚠️ 打包后端已验证，真表待人工 | 实际 exe 调用 WinRT/bleak 连接路径并返回 `BleakDeviceNotFoundError` 重连（证明后端可用）；**连接真实 iQOO WATCH 并采集心率需主人在打包版上开启手表广播实测** |
| 4 | WebSocket 数据接收 | ✅ | 真实 exe 连接本地 `ws://127.0.0.1:8001`，收到 82–106 BPM，写入 33–39 条有效样本；打包自检 35s 全流程 WS 解析通过 |
| 5 | 实时心率曲线 | ✅ | 真实 exe 截图 `e2e_opt_gaming.png`（`E:\APP\心率投屏工具\GamePulse-build\`）显示实时曲线；自检截图 `02_home_gaming.png` 正常 |
| 6 | 全局快捷键 | ✅（全屏+管理员待人工） | 真实 exe 通过 `keyboard` 注入全局 F1/F10/F2：对局 active→completed、2 条事件（source=hotkey）、1 个锚点写入 SQLite；**全屏游戏 + UAC 管理员模式需人工实测** |
| 7 | 对局开始、结束和事件标记 | ✅ | 同上；F1 创建对局 #1 且“对局开始”事件归属该对局；F2 自动结束并记录“对局结束”事件 |
| 8 | 音效播放、试听和自定义音效加载 | ✅（听力确认待人工） | 打包自检中 `AppController` 真实加载 `sounddevice` + 捆绑的 `libportaudio64bit.dll` 并打开输出流（warmup 无异常）；默认 8 个 WAV 自动生成；事件/锚点音效触发逻辑与试听界面通过；**真实扬声器听感需人工试听一次** |
| 9 | SQLite 数据库创建、读取、写入 | ✅ | 真实 exe 自动创建 `gamepulse.db`、默认配置、会话/对局/事件/锚点/采样写入与查询通过；重启数据保留 |
| 10 | 历史记录和单场复盘 | ✅ | 打包自检完整渲染历史记录与单场复盘（全部阶段/仅游戏/赛前+赛后/对局视角、事件拖动等） |
| 11 | 多场对比及 PNG、CSV、JSON 导出 | ✅ | 自检渲染 5 个对比页签；PNG 导出 91,715 字节；CSV 215,684 字节；JSON 540,491 字节（均为打包运行时内导出） |
| 12 | 录像同步、锚点和历史心率回放 | ✅ | 自检：按对局锚点、校准、回放播放/暂停、倒计时、偏移输入、按键设置保存与冲突检测、悬浮窗回放显示全部通过 |
| 13 | 悬浮窗 | ✅（真实桌面观感待人工） | 真实 exe 启动时枚举到 `GamePulse 心率悬浮窗` 窗口；自检验证锁定/穿透、文字/图标模式、关闭第二行、回放/倒计时/赛后状态与截图 |
| 14 | 软件重启后历史数据仍然存在 | ✅ | 真实 exe 修改 `config.json` 后重启，`baseline_seconds=17` 保留；两次启动 `game_profiles` 数量一致；SQLite 仍在数据目录 |
| 15 | 程序目录与用户数据目录分离 | ✅ | 安装模式：数据写入 `LOCALAPPDATA\GamePulse\data`；便携模式（exe 同级 `portable.flag`）：数据写入 `<exe目录>\data`，`LOCALAPPDATA` 下不创建目录；源码模式仍为项目 `data/`；发布目录不含数据文件 |

### 5.3 真实 exe 端到端关键数据（优化后）

- 会话：`status=completed`、`duration_ms≈8140`、`average_bpm=93.2`、`max_bpm=106`、`valid_points=39`、`integrity_status=complete`
- 对局：`match_no=1`、`status=completed`
- 事件：2 条（`对局开始`、`对局结束`，`source=hotkey`，均归属对局 #1）
- 锚点：`anchor_no=1`、归属对局 #1、`phase=gaming`
- 进程模块：加载 160 个模块，**全部来自 `dist\GamePulse` 或 `C:\Windows`**；无 `.venv`、无 C 盘 Python、无 `GamePulse-build\venv` 路径

---

## 6. 干净 Windows 环境验证

### 6.1 已完成的隔离验证（本机）

- 使用净化环境启动：`PATH=C:\Windows\System32;C:\Windows`，不包含任何 Python/开发工具路径；不设置 `PYTHONHOME`/`PYTHONPATH`；使用全新的 `LOCALAPPDATA`/`USERPROFILE`。
- 进程模块扫描：160 个模块全部位于 `dist\GamePulse` 或 `C:\Windows`，未加载开发机 `.venv`/C 盘 Python；`python312.dll` 来自 `dist\GamePulse\_internal\python312.dll`。
- 首次运行自动创建数据目录、默认配置、8 个默认音效、SQLite 与日志。
- 两个不同 `LOCALAPPDATA` 模拟两个用户：各自创建独立数据目录，互不影响。
- 便携模式与安装模式互不污染。

### 6.2 尚未完成项（受当前环境限制）

- **没有另一台未安装 Python 的实机/虚拟机**（主人表示虚拟机稍后启用）：因此“真正干净 Windows 电脑”的最终验收仍需后续在虚拟机/另一台电脑上复测一次。
- 在干净环境复测时建议重点确认：
  1. 双击 `dist\GamePulse\GamePulse.exe` 可启动且出现主窗口/悬浮窗；
  2. 打开蓝牙连接真实手表（选内置蓝牙 → 扫描/绑定 iQOO WATCH GT 2）并采集到心率曲线；
  3. 真实扬声器试听默认音效；
  4. 全屏游戏内按 F1/F2/F10 快捷键、UAC 提权流程；
  5. 导出目录选择对话框保存 PNG/CSV/JSON。

### 6.3 系统运行库说明

- 已随包分发：VC++ 运行库（MSVCP140 / VCRUNTIME140 等）、`libcrypto-3.dll`/`libssl-3.dll`、`sqlite3.dll`、`python312.dll`、PortAudio `libportaudio64bit.dll`、Qt6 运行库与必需插件。
- 依赖系统自带：`C:\Windows\System32\icuuc.dll`（Windows 10 1903+/Windows 11 内置 ICU，Qt6Core 依赖）。若需支持更老 Windows 版本，需要额外验证 ICU 兼容性。
- 未依赖系统 Python 或各用户的 `.venv`。

---

## 7. 体积优化前后对比

| 项目 | 优化前（首次功能版） | 优化后（当前） | 减少 |
|---|---:|---:|---:|
| `dist\GamePulse` 逻辑大小 | 约 141.0 MiB | **107.78 MiB** | **约 33.2 MiB（–23.5%）** |
| `du` 磁盘占用 | 143 MiB | 109 MiB | 34 MiB |
| 文件数 | ~372 | 252 | ~120 |
| Qt translations `.qm` | 6.79 MiB（99 个） | 0 | 6.79 MiB |
| `opengl32sw.dll` | 19.68 MiB | 0 | 19.68 MiB |
| `Qt6Network.dll` | 1.67 MiB | 0 | 1.67 MiB |
| 非必要 Qt 插件（qdirect2d/qminimal、tiff/jpeg/webp/gif/svg/icns/tga/wbmp、svgicon、touch） | 约 3.47 MiB | 0 | 约 3.47 MiB |
| `_sounddevice_data` 非 win64 库 | 1.63 MiB（7 个） | 0（仅留 `libportaudio64bit.dll`） | 1.63 MiB |
| 仍保留的 Qt 组件 | — | `Qt6Core/Gui/Widgets/Svg/OpenGL/OpenGLWidgets`、`QtCore/QtGui/QtWidgets/QtSvg/QtOpenGL/QtOpenGLWidgets .pyd`、`pyside6.abi3.dll`、平台 `qwindows` + `qoffscreen`、样式 `qmodernwindowsstyle`、图标插件 `qico`、MSVC 运行库 | 以实测为准 |

**每次裁剪后的回归**：裁剪后重新构建自检包并运行完整 `SMOKE_OK`（含 PNG/CSV/JSON 导出）；重新运行真实 `GamePulse.exe` 端到端（`OPT_E2E_OK`）；重新运行安装/便携/用户隔离/模块扫描（`PKG_MODES_OK`）；重新运行 BLE 后端验证（`BLE_OPT_OK`）。

**可回退的裁剪项**：
- 若目标环境（如虚拟机/RDP/老旧显卡驱动）需要软件 OpenGL，可把 `PySide6/opengl32sw.dll` 从 build venv 恢复进 `_internal/PySide6/`（或调整 spec 白名单重新构建）。
- 若以后需要 JPG/SVG 图片或 Qt 翻译，可在 spec 白名单恢复 `qjpeg.dll`/`qsvg.dll`/`iconengines/qsvgicon.dll`/`translations/qt_zh_CN.qm` 并重新验证。

### 7.1 2.1-PreReleases / 2.1-Beta 追加修复（2026-12-31）

- 默认赛前基线/赛后恢复改为 **120 秒**，时间锚点默认快捷键改为 **F10**；旧配置中仍为旧默认（180 秒 / F11）的项一次性迁移，自定义值保留。真实打包版启动旧数据副本验证：`baseline=120 / recovery=120 / gap_threshold_ms=1000→3000 / sync_anchor_hotkey=f11→f10 / config_revision=2`。
- **回放校准默认 Ctrl+F11 → Ctrl+F10**（旧配置 `config_revision<3` 的一次性迁移；自定义值保留）；软件设置页全部 `QSpinBox`/`QDoubleSpinBox`/`QSlider` 禁用鼠标滚轮修改数值。
- **修复曲线断断续续**：根因是打包版配置里 `gap_threshold_ms=1000`，低于手表约 1.02~1.26 秒的实际采样间隔，导致每次正常抖动都被记为“接收中断”。现实际阈值取 `max(配置值, 2×名义采样间隔)`（引擎缺口判定与复盘曲线统一使用）；真实旧会话副本验证：按旧 1000ms 渲染有 37 处 NaN 断线，按新实际阈值 3000ms 仅剩 2 处阶段边界。
- **版本号规则**：源码/构建版 `2.1-Beta`，打包版 `2.1-PreReleases`（`_internal/VERSION` 来自 `packaging/VERSION`）；以后两者基础版本保持一致、仅以后缀（`-Beta` / `-PreReleases`）区分。`dist\GamePulse` 107.79 MiB / 253 文件。
- 回归：`Ran 67 tests, OK`；源码冒烟 `SMOKE_OK`；打包自检 `SMOKE_OK`（含 PNG/CSV/JSON 导出）；真实 exe 端到端与旧配置副本迁移（`config_revision 2→3`、`ctrl+f11→ctrl+f10`）验证通过。

---

## 8. 已知问题与后续风险

1. **真实蓝牙手表连接与心率采集**：打包版已实际加载 WinRT/bleak 后端并进入连接重试流程；但连接真实 iQOO WATCH GT 2 采集心率需要主人打开手表广播在打包版上实测一次。
2. **真实音频听感**：PortAudio 输出流在打包自检中成功打开（使用裁剪后仅保留的 `libportaudio64bit.dll`），默认音效已生成；建议人工在打包版试听一次（音效管理页）。
3. **全屏游戏快捷键与 UAC 提权**：自动化用 `GAMEPULSE_NO_ELEVATE=1` 跳过了 UAC；冻结模式提权代码（`main.py`/`app.py`）已改为 `sys.executable` + 透传参数 + `EXE_DIR`，但**实际 UAC 弹窗提权与全屏游戏内快捷键仍需人工验证**。
4. **文件对话框**：导出/浏览视频使用 Qt 原生文件对话框，自动化未点击；建议人工操作一次。
5. **干净机器/虚拟机验收**：尚未在无 Python 的另一台电脑或虚拟机上实测（主人计划稍后启用虚拟机）。
6. **ICU 依赖**：`Qt6Core.dll` 依赖系统 `icuuc.dll`（Win10 1903+/Win11 自带）；极老 Windows 版本需另行验证。
7. **单实例互斥量**：`Local\GamePulse_SingleInstance` 为会话级单实例；源码运行与打包运行不能同时打开两个实例。另外从应用内“以管理员身份重启”在旧实例仍持有互斥量时可能受单实例检测影响（本阶段未改动该交互，建议人工实测 UAC 重启流程）。
8. **未做代码签名/安装器**：首次运行可能触发 Windows SmartScreen；第二阶段的安装程序/签名/便携 ZIP 再处理。
9. **版本与提交**：本阶段改动未提交、未推送 GitHub（按 PRD 要求）；`dist/` 与 `build/` 均在 `.gitignore` 中。
10. **隐私**：`data/` 不属于打包输入，发布目录已验证不含任何数据库/配置/日志/备份。

---

## 9. 回滚方法

- **源码运行基准保持原样**：现有 `.venv`、`.cache`、`data/`、根目录 `GamePulse.exe` 启动器与 `main.py` 未删除/未替换；可直接继续按原方式使用源码版本。
- **回退打包相关改动**：
  - 源码路径适配仅涉及 5 个文件（`gamepulse/paths.py`、`main.py`、`gamepulse/app.py`、`gamepulse/ui/main_window.py`、`gamepulse/core/source_manager.py`），未提交前可用 `git diff` 查看；如需回到 `v2.1-Beta` 纯源码版：`git checkout v2.0-beta -- .`（注意会丢弃本地打包改动/新增文件，操作前先确认）。
  - 打包产物完全位于 `dist\GamePulse\`（以及中间文件 `build\`），删除 `dist`/`build` 不影响源码运行；构建环境在项目外 `E:\APP\心率投屏工具\GamePulse-build\`，可随时删除重建。
  - 构建环境可随时按 `requirements-build.txt` 重建。
- **回退单次裁剪**：在 `packaging/GamePulse.spec` 的 `_KEEP_PYSIDE6_FILES` / `_KEEP_PYSIDE6_PLUGINS` 白名单补回对应文件，或移除 TOC 过滤代码块并重新构建。

---

## 10. 本阶段产物清单

| 路径 | 说明 |
|---|---|
| `requirements-build.txt` | 独立构建环境完整依赖锁定 |
| `packaging/GamePulse.spec` | PyInstaller onedir 构建配置（含裁剪白名单与保留说明） |
| `packaging/README.md` | 构建步骤、数据目录规则、回滚方法 |
| `gamepulse/paths.py` 等 5 个文件 | 冻结路径适配（详见第 3 节） |
| `tests/test_paths.py` | 路径解析 6 项测试 |
| `tools/smoke_ui.py` | 增加 PNG/CSV/JSON 导出断言 |
| `dist/GamePulse/` | 可运行 onedir 打包产物（107.78 MiB，252 文件） |
| `E:\APP\心率投屏工具\GamePulse-build\` | 构建环境、构建日志、测试数据与自检截图（项目外，不入库） |
| `docs/PACKAGING.md` | 本报告 |
