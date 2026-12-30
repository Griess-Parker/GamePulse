"""应用路径约定：程序资源目录与用户数据目录分离，兼容源码运行与 PyInstaller 冻结运行。

用户数据目录优先级（从高到低）：
1. 环境变量 GAMEPULSE_DATA_DIR（测试/冒烟/高级用户显式覆盖）
2. 冻结运行时：GAMEPULSE_PORTABLE=1 或 exe 同级存在 portable.flag → 便携模式（exe 目录下 data/）
3. 冻结运行时：安装模式 → %LOCALAPPDATA%\\GamePulse\\data
4. 源码运行：项目目录下 data/（保持开发习惯）

不做“路径是否可写”的猜测；升级/替换程序目录不会覆盖用户数据。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
PORTABLE_MARKER = "portable.flag"

if FROZEN:
    EXE_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", EXE_DIR)).resolve()
    APP_DIR = EXE_DIR
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    EXE_DIR = APP_DIR
    RESOURCE_DIR = APP_DIR


def resolve_data_dir(*, frozen: bool, exe_dir: Path, app_dir: Path,
                     env_data: str | None = None, env_portable: str | None = None,
                     portable_marker: bool = False,
                     localappdata: str | None = None) -> tuple[Path, str]:
    """计算用户数据目录及模式（env / portable / installed / source）。"""
    if env_data:
        return Path(env_data).expanduser(), "env"
    if frozen:
        if env_portable == "1" or portable_marker:
            return exe_dir / "data", "portable"
        base = Path(localappdata) if localappdata else Path.home() / "AppData" / "Local"
        return base / "GamePulse" / "data", "installed"
    return app_dir / "data", "source"


DATA_DIR, DATA_MODE = resolve_data_dir(
    frozen=FROZEN,
    exe_dir=EXE_DIR,
    app_dir=APP_DIR,
    env_data=os.environ.get("GAMEPULSE_DATA_DIR"),
    env_portable=os.environ.get("GAMEPULSE_PORTABLE"),
    portable_marker=(EXE_DIR / PORTABLE_MARKER).is_file() if FROZEN else False,
    localappdata=os.environ.get("LOCALAPPDATA"),
)

DB_PATH = DATA_DIR / "gamepulse.db"
CONFIG_PATH = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"
SOUNDS_DIR = DATA_DIR / "sounds"
BACKUP_DIR = DATA_DIR / "backups"
EXPORT_DIR = DATA_DIR / "exports"


def ensure_dirs() -> None:
    for p in (DATA_DIR, LOG_DIR, SOUNDS_DIR, BACKUP_DIR, EXPORT_DIR):
        p.mkdir(parents=True, exist_ok=True)
