"""深色主题与通用样式。"""

BG = "#0f141a"
PANEL = "#161d26"
PANEL2 = "#1d2633"
PANEL3 = "#232f3e"
BORDER = "#2a3646"
TEXT = "#e6edf3"
MUTED = "#8b9bb0"
ACCENT = "#3fb6ff"
GREEN = "#2ecc71"
ORANGE = "#f5a623"
RED = "#ff5252"
PURPLE = "#b388ff"
YELLOW = "#ffd54f"

PHASE_LABEL = {
    "idle": "空闲",
    "baseline": "赛前基线",
    "gaming": "游戏记录中",
    "paused": "已暂停",
    "recovery": "赛后恢复",
}
PHASE_COLOR = {
    "baseline": PURPLE,
    "gaming": GREEN,
    "paused": ORANGE,
    "recovery": ACCENT,
}
INTEGRITY_LABEL = {
    "complete": "完整",
    "partial": "部分缺失",
    "interrupted": "异常中断",
}
SESSION_STATUS_LABEL = {
    "recording": "记录中",
    "paused": "已暂停",
    "completed": "已完成",
    "interrupted": "异常中断",
}

QSS = f"""
* {{ font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif; font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#central {{ background: {BG}; }}
QWidget#sidebar {{ background: {PANEL}; border-right: 1px solid {BORDER}; }}
QLabel#appTitle {{ font-size: 22px; font-weight: 700; color: {TEXT}; }}
QLabel#appSub {{ font-size: 11px; color: {MUTED}; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: 700; color: {TEXT}; }}
QLabel#sectionTitle {{ font-size: 14px; font-weight: 600; color: {TEXT}; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#bigBpm {{ font-size: 92px; font-weight: 800; color: {ACCENT}; }}
QLabel#bpmUnit {{ font-size: 18px; color: {MUTED}; }}
QLabel#timer {{ font-size: 34px; font-weight: 700; color: {TEXT}; font-family: "Consolas", "Microsoft YaHei UI"; }}
QLabel#statValue {{ font-size: 21px; font-weight: 700; color: {TEXT}; }}
QLabel#statLabel {{ font-size: 11px; color: {MUTED}; }}
QLabel#pill {{ border-radius: 10px; padding: 3px 12px; font-size: 12px; font-weight: 600; }}
QFrame#card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#subCard {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 8px; }}
QPushButton {{
    background: {PANEL3}; border: 1px solid {BORDER}; border-radius: 6px;
    padding: 7px 14px; color: {TEXT};
}}
QPushButton:hover {{ background: #2c3a4d; border-color: #3a4c63; }}
QPushButton:pressed {{ background: #18212c; }}
QPushButton:disabled {{ color: #5b6b7d; background: #182029; border-color: #222d3a; }}
QPushButton#primary {{ background: #1677c8; border-color: #2490e6; font-weight: 600; }}
QPushButton#primary:hover {{ background: #1c88e0; }}
QPushButton#primary:disabled {{ background: #16222e; border-color: #223242; color: #5b6b7d; }}
QPushButton#danger {{ background: #7a2626; border-color: #a83636; }}
QPushButton#danger:hover {{ background: #983030; }}
QPushButton#danger:disabled {{ background: #16222e; border-color: #223242; color: #5b6b7d; }}
QPushButton#success {{ background: #1d7a4a; border-color: #28a065; font-weight: 600; }}
QPushButton#success:disabled {{ background: #16222e; border-color: #223242; color: #5b6b7d; }}
QPushButton#warning {{ background: #8a5a12; border-color: #b87a1e; }}
QPushButton#warning:disabled {{ background: #16222e; border-color: #223242; color: #5b6b7d; }}
QPushButton#nav {{
    text-align: left; padding: 10px 16px; border: none; border-radius: 6px;
    background: transparent; color: #b7c5d6; font-size: 14px;
}}
QPushButton#nav:hover {{ background: {PANEL2}; }}
QPushButton#nav:checked {{ background: #1b3a55; color: #ffffff; font-weight: 600; }}
QPushButton#eventBtn {{
    padding: 10px 16px; font-size: 14px; font-weight: 600; border-radius: 8px;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: #0d131a; border: 1px solid {BORDER}; border-radius: 6px;
    padding: 6px 8px; selection-background-color: #1e5f96;
}}
QLineEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {BORDER}; selection-background-color: #1e5f96; }}
QTableWidget, QListWidget, QTreeWidget {{
    background: {PANEL}; alternate-background-color: {PANEL2}; border: 1px solid {BORDER};
    border-radius: 8px; gridline-color: #223041; selection-background-color: #1b3a55;
    selection-color: #ffffff;
}}
QHeaderView::section {{ background: {PANEL2}; color: {MUTED}; padding: 6px; border: none;
    border-bottom: 1px solid {BORDER}; font-weight: 600; }}
QTableCornerButton::section {{ background: {PANEL2}; border: none; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 8px; background: {PANEL}; }}
QTabBar::tab {{ background: {PANEL2}; padding: 7px 16px; margin-right: 2px;
    border-top-left-radius: 6px; border-top-right-radius: 6px; color: {MUTED}; }}
QTabBar::tab:selected {{ background: {PANEL}; color: {TEXT}; }}
QCheckBox {{ spacing: 6px; }}
QProgressBar {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 5px; height: 12px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {ACCENT}; width: 14px; margin: -6px 0; border-radius: 7px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #33445a; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: #33445a; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QToolTip {{ background: {PANEL3}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 8px; margin-top: 12px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QSplitter::handle {{ background: {BORDER}; }}
"""
