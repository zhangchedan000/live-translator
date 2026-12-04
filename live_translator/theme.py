"""界面的配色和样式。深色主题：开播时长时间盯着看不刺眼，状态颜色也更醒目。"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF

BG = "#12141a"
SURFACE = "#1b1e27"
SURFACE_2 = "#242836"
BORDER = "#313647"
TEXT = "#e8eaf1"
MUTED = "#8f97aa"
ACCENT = "#5b8cff"
ACCENT_HOVER = "#7aa2ff"
SUCCESS = "#35c27a"
WARNING = "#f2a93b"
DANGER = "#f0625d"
GIFT = "#c59bff"
QUESTION_BG = "#3d3413"
QUESTION_TEXT = "#ffe49a"

STATE_COLORS = {
    "idle": MUTED,
    "stopped": MUTED,
    "connecting": WARNING,
    "reconnecting": WARNING,
    "warning": WARNING,
    "live": SUCCESS,
    "fatal": DANGER,
}


def _draw_icon(name: str, painter_fn, size: int = 16) -> str:
    """把小图标画成图片存到临时目录，样式表里引用。"""
    from . import config

    folder = config.cache_dir() / "ui"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.png"
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter_fn(painter, size)
    painter.end()
    pixmap.save(str(path))
    return path.as_posix()


def _arrow(painter: QPainter, size: int) -> None:
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(MUTED))
    painter.drawPolygon(QPolygonF([QPointF(4, 6), QPointF(12, 6), QPointF(8, 11)]))


def _check(painter: QPainter, size: int) -> None:
    pen = QPen(QColor("#ffffff"))
    pen.setWidthF(2.2)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(QPolygonF([QPointF(3.5, 8.5), QPointF(6.8, 11.5), QPointF(12.5, 4.8)]))


def base_font() -> QFont:
    font = QFont()
    font.setFamilies(["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "PingFang SC", "Noto Sans CJK SC"])
    font.setPointSize(10)
    return font


def stylesheet() -> str:
    arrow = _draw_icon("arrow", _arrow)
    check = _draw_icon("check", _check)
    return f"""
* {{ outline: none; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget {{ color: {TEXT}; }}
QLabel {{ background: transparent; }}
QLabel#appTitle {{ font-size: 15pt; font-weight: 700; }}
QLabel#appVersion, QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 9pt; font-weight: 600; }}
QLabel#fieldLabel {{ color: {MUTED}; font-size: 9pt; }}
QLabel#statusText {{ font-size: 11pt; font-weight: 600; }}
QLabel#timer {{ color: {MUTED}; font-family: Consolas, "Cascadia Mono", monospace; font-size: 11pt; }}
QLabel#partial {{ color: {MUTED}; font-size: 12pt; padding: 2px 4px; }}
QLabel#pill {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 12px; padding: 3px 12px; font-size: 9pt; }}

QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#subcard {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#banner {{ background: #3a2f12; border: 1px solid #6b5416; border-radius: 8px; }}
QFrame#banner QLabel {{ color: #ffd98a; }}
QFrame#alarm {{ background: #4a1820; border: 1px solid #b3394a; border-radius: 8px; }}
QFrame#alarm QLabel {{ color: #ffc2c9; font-weight: 700; }}

QTabWidget::pane {{ border: none; top: 6px; }}
QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; padding: 8px 18px; margin-right: 4px;
    border: none; border-bottom: 2px solid transparent; font-size: 11pt;
}}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; font-weight: 600; }}

QPushButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 7px;
    padding: 7px 14px; color: {TEXT};
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: #5d6475; border-color: #272b38; }}
QPushButton#primary {{
    background: {ACCENT}; border: none; color: white; font-size: 13pt; font-weight: 700;
    padding: 12px 20px; border-radius: 9px;
}}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#primary[running="true"] {{ background: {DANGER}; }}
QPushButton#primary[running="true"]:hover {{ background: #f47c78; }}
QPushButton#primary:disabled {{ background: {SURFACE_2}; color: {MUTED}; }}
QPushButton#toggle {{ font-size: 11pt; padding: 12px 16px; border-radius: 9px; }}
QPushButton#toggle:checked {{ background: {WARNING}; border-color: {WARNING}; color: #1c1404; font-weight: 700; }}
QPushButton#accent {{ background: {ACCENT}; border: none; color: white; font-weight: 600; }}
QPushButton#accent:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#accent[running="true"] {{ background: {SURFACE_2}; border: 1px solid {BORDER}; color: {TEXT}; font-weight: 400; }}
QPushButton#bannerButton {{ background: {WARNING}; border: none; color: #1c1404; font-weight: 700; }}
QPushButton#bannerButton:hover {{ background: #ffc060; }}

QLineEdit, QComboBox {{
    background: {BG}; border: 1px solid {BORDER}; border-radius: 7px; padding: 7px 10px;
    selection-background-color: {ACCENT}; selection-color: white; min-height: 18px;
}}
QLineEdit:focus, QComboBox:focus, QComboBox:on {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: #6b7284; background: #171a22; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{arrow}"); width: 16px; height: 16px; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; selection-background-color: {ACCENT};
    selection-color: white; padding: 4px; outline: none;
}}

QTextEdit, QTextBrowser {{
    background: {BG}; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px;
    selection-background-color: {ACCENT}; selection-color: white; font-size: 12pt;
}}

QLabel#readAloud {{
    background: {BG}; border: 1px dashed {BORDER}; border-radius: 8px; padding: 10px 12px; font-size: 12pt;
}}
QListWidget#pending {{
    background: {QUESTION_BG}; border: 1px solid #6b5416; border-radius: 8px; padding: 4px; color: {QUESTION_TEXT};
    font-size: 11pt;
}}
QListWidget#pending::item {{ padding: 5px 6px; border-radius: 5px; }}
QListWidget#pending::item:hover {{ background: #55481a; }}
QListWidget#pending::item:selected {{ background: #55481a; color: {QUESTION_TEXT}; }}

QTableWidget {{
    background: {BG}; border: 1px solid {BORDER}; border-radius: 8px; gridline-color: {BORDER};
    selection-background-color: #2a3c6b; selection-color: {TEXT}; alternate-background-color: #161922;
}}
QTableWidget::item {{ padding: 6px 8px; }}
QTableWidget QLineEdit {{ border-radius: 0; padding: 2px 6px; }}
QHeaderView::section {{
    background: {SURFACE_2}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
    padding: 8px; font-weight: 600;
}}
QTableCornerButton::section {{ background: {SURFACE_2}; border: none; }}

QProgressBar {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 5px; max-height: 8px; min-height: 8px; }}
QProgressBar::chunk {{ background: {SUCCESS}; border-radius: 4px; }}

QSlider::groove:horizontal {{ height: 6px; background: {BORDER}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; background: white; }}

QRadioButton, QCheckBox {{ spacing: 8px; background: transparent; }}
QRadioButton {{ font-size: 11pt; font-weight: 600; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 10px; border: 2px solid {BORDER}; background: {BG}; }}
QRadioButton::indicator:hover {{ border-color: {ACCENT}; }}
QRadioButton::indicator:checked {{ border: 5px solid {ACCENT}; background: white; width: 10px; height: 10px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 2px solid {BORDER}; background: {BG}; }}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url("{check}"); }}

QScrollArea {{ background: transparent; border: none; }}
QWidget#scrollPage {{ background: {BG}; }}
QScrollArea#phraseStrip, QScrollArea#phraseStrip > QWidget, QWidget#phraseHolder {{ background: transparent; border: none; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 10px; }}
QSplitter::handle:vertical {{ height: 10px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #454c62; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px 8px; }}
QMessageBox {{ background: {SURFACE}; }}
QMessageBox QLabel {{ color: {TEXT}; font-size: 10pt; }}
"""


def icon_path():
    """软件图标。打包后在程序目录里，开发时在仓库的 assets 里。"""
    import sys
    from pathlib import Path

    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "assets" / "icon.png"


def apply(app) -> None:
    from PySide6.QtGui import QIcon

    if icon_path().exists():
        app.setWindowIcon(QIcon(str(icon_path())))
    app.setStyle("Fusion")
    app.setFont(base_font())
    app.setStyleSheet(stylesheet())
