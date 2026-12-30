# GamePulse 独立打包说明

本目录用于 PyInstaller 独立打包验证（不替换现有源码运行方式）。

## 构建环境

- **构建虚拟环境**（项目外，E 盘）：`E:\APP\心率投屏工具\GamePulse-build\venv`
- **pip 缓存 / 临时目录**：`E:\APP\心率投屏工具\GamePulse-build\pip-cache`、`E:\APP\心率投屏工具\GamePulse-build\tmp`
- **产物目录**：`dist\GamePulse\`（onedir），中间文件在 `build\`
- **依赖清单**：[requirements-build.txt](../requirements-build.txt)（Python 3.12.2 / PyInstaller 6.22.3 / PySide6-Essentials 6.12.1）
- 现有开发环境 `.venv`、`.cache`、`data/` 与根目录 `GamePulse.exe` 启动器均不改动。

## 首次安装构建环境

```powershell
$env:PIP_CACHE_DIR = 'E:\APP\心率投屏工具\GamePulse-build\pip-cache'
$env:TEMP = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
$env:TMP  = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
E:\APP\心率投屏工具\GamePulse-build\venv\Scripts\python.exe -m pip install -r requirements-build.txt
```

## 构建

在项目根目录执行（PyInstaller 可能在构建期间使用 TEMP，统一指向 E 盘）：

```powershell
$env:TEMP = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
$env:TMP  = 'E:\APP\心率投屏工具\GamePulse-build\tmp'
E:\APP\心率投屏工具\GamePulse-build\venv\Scripts\python.exe -m PyInstaller `
    --noconfirm --clean packaging\GamePulse.spec
```

## 用户数据目录规则

由 `gamepulse/paths.py` 决定，优先级从高到低：

1. 环境变量 `GAMEPULSE_DATA_DIR`（测试/冒烟/显式覆盖）
2. 冻结运行时：`GAMEPULSE_PORTABLE=1` 或 exe 同级存在 `portable.flag` → 便携模式：`<exe目录>\data`
3. 冻结运行时：安装模式：`%LOCALAPPDATA%\GamePulse\data`
4. 源码运行：项目目录 `data/`

`data/` 不会被打包进发行物；首次运行自动创建。

## 回归与验证

- 源码测试：`E:\APP\心率投屏工具\GamePulse-build\venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
- 源码冒烟：`E:\APP\心率投屏工具\GamePulse-build\venv\Scripts\python.exe tools\smoke_ui.py`
- 打包版版本号由 `packaging/VERSION` 提供（当前 `2.1-PreReleases`，源码运行显示 `2.1-Beta`；两者基础版本保持一致、仅后缀区分）；打包版验证记录与结果见 `docs/PACKAGING.md`（当前优化后产物：`dist\GamePulse` 约 107.79 MiB / 253 文件）。

## 回滚

当前 v2.1-Beta 源码运行方式与 `.venv`、根目录 `GamePulse.exe` 启动器保持原样，可随时回退使用：
`git checkout v2.1-Beta` 或保留原目录文件。打包产物位于独立的 `dist\GamePulse\`，删除该目录不影响源码运行。
