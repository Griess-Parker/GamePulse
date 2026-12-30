# -*- mode: python ; coding: utf-8 -*-
"""GamePulse PyInstaller onedir 构建配置（第一阶段：功能完整优先，后续再逐项裁剪）。

用法（在项目根目录，使用独立构建环境）：
  E:\\APP\\心率投屏工具\\GamePulse-build\\venv\\Scripts\\python.exe -m PyInstaller ^
      --noconfirm --clean packaging\\GamePulse.spec

输出：dist\\GamePulse\\GamePulse.exe + dist\\GamePulse\\_internal\\

说明：
- 发行包只包含源码、运行依赖与 assets/gamepulse.ico；不包含 data/tests/tools/docs/.git/.cache/.venv。
- 运行依赖使用 PySide6-Essentials（不含 WebEngine/Addons/Pdf），未使用 Pillow。
- 用户数据目录由 gamepulse/paths.py 决定：默认 %LOCALAPPDATA%\\GamePulse\\data；
  exe 同级放 portable.flag（或设置 GAMEPULSE_PORTABLE=1）切换为便携模式（exe 目录下 data/）。
- 本配置文件 v2.0-beta 阶段首次打包使用：保留功能完整所需模块，体积优化在验证通过后单独进行。
"""
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - PyInstaller 注入 SPECPATH

# 首次打包：排除确定未使用的大模块/开发模块；QtSvg/QtPrintSupport 必须保留
# （pyqtgraph.exporters 在导入时会同时导入 SVGExporter / PrintExporter）。
EXCLUDES = [
    # 未使用的可选/开发依赖
    "PIL", "Pillow",
    "tkinter", "_tkinter",
    "pytest", "_pytest",
    # 其他 Qt 绑定
    "PyQt5", "PyQt6", "PySide2",
    # 未使用的科学/图形库
    "matplotlib", "scipy", "pandas", "h5py", "numba", "cupy", "OpenGL",
    # PySide6 中本应用未使用的模块（Essentials 中若未被导入则不会打包；显式排除以防钩子误收）
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtHttpServer",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtPdfQuick",
    "PySide6.QtQml", "PySide6.QtQmlModels", "PySide6.QtQmlWorkerScript", "PySide6.QtQmlCore",
    "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtQuickTest", "PySide6.QtQuickLayouts", "PySide6.QtQuickShapes",
    "PySide6.Qt3DAnimation", "PySide6.Qt3DCore", "PySide6.Qt3DExtras", "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtGraphs", "PySide6.QtGraphsWidgets", "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSpatialAudio",
    "PySide6.QtDesigner", "PySide6.QtTest", "PySide6.QtUiTools",
    "PySide6.QtSql", "PySide6.QtNetwork", "PySide6.QtNetworkAuth",
    "PySide6.QtDBus", "PySide6.QtXml",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtSerialBus",
    "PySide6.QtStateMachine", "PySide6.QtScxml", "PySide6.QtRemoteObjects",
    "PySide6.QtTextToSpeech", "PySide6.QtHelp", "PySide6.QtConcurrent",
    "PySide6.QtAxContainer", "PySide6.QtLabsStyleKit", "PySide6.QtWebView",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "assets" / "gamepulse.ico"), "assets"),
        # 打包版版本号（与源码仓库 VERSION=2.0-beta 区分；设置/状态栏读取）
        (str(ROOT / "packaging" / "VERSION"), "."),
    ],
    # pyqtgraph.Qt.OpenGLHelpers 通过 importlib 动态导入 QtOpenGL / QtOpenGLWidgets（PlotCurveItem 导入时即执行）
    hiddenimports=[
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# ---- 体积优化（在首次功能验证通过后启用）：只保留实际需要的 Qt 组件与 64 位 PortAudio ----
# 保留依据：gamepulse 只导入 QtCore/QtGui/QtWidgets + pyqtgraph(OpenGLHelpers/exporters -> QtOpenGL/QtOpenGLWidgets/QtSvg)；
# 插件只保留 Windows 平台、原生样式、ICO 图标（另保留 qoffscreen 供离屏自检/无显示环境兜底）。
# 已通过打包运行时自检与真实 GamePulse.exe 端到端回归验证：
#   - 移除 translations（应用未使用 QTranslator）
#   - 移除 opengl32sw.dll（QWidget 光栅绘制不创建 OpenGL 上下文；如遇极端无驱动环境可按需恢复）
#   - 移除 Qt6Network.dll（未使用 Qt 网络模块；websockets 为纯 Python 实现）
#   - 移除非必要 Qt 插件（qdirect2d/qminimal、tiff/jpeg/webp/gif/svg/icns/tga/wbmp、svgicon、touch）
#   - 移除 _sounddevice_data 中非 win64 的 PortAudio 库（仅保留 libportaudio64bit.dll）
_KEEP_PYSIDE6_FILES = {
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Svg.dll",
    "Qt6OpenGL.dll", "Qt6OpenGLWidgets.dll",
    "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "QtSvg.pyd",
    "QtOpenGL.pyd", "QtOpenGLWidgets.pyd", "pyside6.abi3.dll",
    "MSVCP140.dll", "MSVCP140_1.dll", "MSVCP140_2.dll", "MSVCP140_codecvt_ids.dll",
    "VCRUNTIME140.dll", "VCRUNTIME140_1.dll",
}
_KEEP_PYSIDE6_PLUGINS = {
    "plugins/platforms/qwindows.dll",
    "plugins/platforms/qoffscreen.dll",
    "plugins/styles/qmodernwindowsstyle.dll",
    "plugins/imageformats/qico.dll",
}


def _keep_bundled(entry):
    name = entry[0].replace("\\", "/")
    low = name.lower()
    if low.startswith("pyside6/"):
        rest = name.split("/", 1)[1]
        return rest in _KEEP_PYSIDE6_FILES or rest in _KEEP_PYSIDE6_PLUGINS
    if low.startswith("_sounddevice_data/portaudio-binaries/"):
        return name.rsplit("/", 1)[-1] == "libportaudio64bit.dll"
    return True


a.binaries = [e for e in a.binaries if _keep_bundled(e)]
a.datas = [e for e in a.datas if _keep_bundled(e)]

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GamePulse",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "gamepulse.ico"),
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GamePulse",
)
