"""GamePulse 入口：python main.py"""
from __future__ import annotations

import json
import logging
import os
import sys
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from gamepulse import paths
from gamepulse.app import AppController, is_admin
from gamepulse.ui.main_window import MainWindow
from gamepulse.ui.theme import QSS

log = logging.getLogger(__name__)

APP_USER_MODEL_ID = "GamePulse.Desktop.1"
ICON_PATH = paths.APP_DIR / "assets" / "gamepulse.ico"


def _set_windows_app_id() -> None:
    """让任务栏/开始菜单使用本程序自己的图标与分组，而不是 pythonw 的图标。"""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001
        pass


def _maybe_elevate() -> None:
    """启动时按设置自动请求管理员权限（全屏/管理员游戏下全局快捷键需要）。

    成功发起提权后当前普通权限进程退出，由管理员进程继续启动；
    用户取消 UAC 或设置关闭时继续以普通权限运行。
    """
    if sys.platform != "win32" or is_admin():
        return
    if "--no-elevate" in sys.argv or os.environ.get("GAMEPULSE_NO_ELEVATE") == "1":
        return
    want = True
    try:
        if paths.CONFIG_PATH.exists():
            raw = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
            want = bool(raw.get("run_as_admin", True))
    except Exception:  # noqa: BLE001
        want = True
    if not want:
        return
    try:
        import ctypes
        params = f'"{os.path.abspath(__file__)}"'
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params,
                                                 str(paths.APP_DIR), 1)
        if int(rc) > 32:
            sys.exit(0)
    except Exception:  # noqa: BLE001
        pass


def _excepthook(exc_type, exc, tb):
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    logging.getLogger("gamepulse").error("uncaught exception:\n%s", text)
    try:
        QMessageBox.critical(None, "发生未处理的异常", f"{exc_type.__name__}: {exc}\n\n详细信息已写入 data/logs/gamepulse.log")
    except Exception:
        pass


def main() -> int:
    sys.excepthook = _excepthook
    _maybe_elevate()
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("GamePulse")
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    app.setStyleSheet(QSS)
    controller = AppController()
    window = MainWindow(controller)
    controller.main_window = window
    window.show()
    QTimer.singleShot(400, controller.startup_auto_connect)
    code = app.exec()
    return code


if __name__ == "__main__":
    sys.exit(main())
