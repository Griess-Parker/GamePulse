"""应用路径约定。所有用户数据保存在项目目录下 data/ 中，完全本地。"""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("GAMEPULSE_DATA_DIR", APP_DIR / "data"))
DB_PATH = DATA_DIR / "gamepulse.db"
CONFIG_PATH = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"
SOUNDS_DIR = DATA_DIR / "sounds"
BACKUP_DIR = DATA_DIR / "backups"
EXPORT_DIR = DATA_DIR / "exports"


def ensure_dirs() -> None:
    for p in (DATA_DIR, LOG_DIR, SOUNDS_DIR, BACKUP_DIR, EXPORT_DIR):
        p.mkdir(parents=True, exist_ok=True)
