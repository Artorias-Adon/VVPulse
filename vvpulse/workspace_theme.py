"""Studio paint tokens. Apply the sheet only to Studio-owned surfaces, never providers."""

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication


@dataclass(frozen=True, slots=True)
class Theme:
    dark: bool = False
    canvas: str = "#f5f8fb"
    dots: str = "#d7e1ec"
    paper: str = "#ffffff"
    inset: str = "#f0f5f9"
    line: str = "#dce5ec"
    edge: str = "#bccddb"
    ink: str = "#163451"
    text: str = "#254765"
    muted: str = "#597186"
    accent: str = "#007c73"
    action: str = "#007e76"
    focus: str = "#0a9a90"
    selected: str = "#ddf5f1"
    active: str = "#143b59"
    wire: str = "#5b809c"
    info: str = "#336487"
    tag: str = "#e8f3fa"
    warning: str = "#a75b00"


LIGHT = Theme()
DARK = Theme(
    dark=True, canvas="#101c2b", dots="#2b4056", paper="#19293b", inset="#213549",
    line="#2c4258", edge="#405973", ink="#edf5fc", text="#dcebf7", muted="#a3bcd1",
    accent="#65e1cd", action="#007c75", focus="#36ccba", selected="#154847",
    active="#194866", wire="#779cbb", info="#9ed4fb", tag="#26455e", warning="#ffbd65",
)


def current_theme(choice):
    if choice == "system":
        return DARK if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT
    return DARK if choice == "dark" else LIGHT


def surface(t, compact):
    """One local style for each part of the shell, including floating panes."""
    pad = 3 if compact else 6
    size = 13 if compact else 14
    return f"""
        QWidget#surface, QFrame#surface, QDockWidget, QStatusBar {{
            color: {t.ink}; background: {t.paper};
        }}
        QWidget#rule {{ background: {t.line}; }}
        QLabel {{ background: transparent; color: {t.text}; font-size: {size}px; }}
        QLabel#heading {{ color: {t.ink}; font-size: 15px; font-weight: 600; }}
        QLabel#note {{ color: {t.muted}; font-size: 12px; }}
        QLabel#mode {{ color: {t.accent}; background: {t.selected}; font-size: 12px;
            border-radius: 4px; padding: 2px 8px; }}
        QLabel#brand {{ color: {t.ink}; font-size: 17px; font-weight: 700; }}
        QLabel#hero {{ color: {t.ink}; font-size: 27px; font-weight: 700; }}
        QLabel#hint {{ color: {t.muted}; font-size: 13px; }}
        QLabel#status {{ color: {t.warning}; font-size: 13px; }}
        QMenuBar {{ color: {t.text}; background: transparent; font-size: {size}px; }}
        QMenuBar::item {{ padding: 5px 8px; border-radius: 4px; }}
        QMenuBar::item:selected {{ background: {t.inset}; }}
        QMenu {{ background: {t.paper}; color: {t.text}; font-size: {size}px;
            border: 1px solid {t.edge}; padding: 5px; }}
        QMenu::item {{ padding: {pad}px 30px {pad}px 24px; border-radius: 3px; }}
        QMenu::item:selected {{ color: {t.accent}; background: {t.selected}; }}
        QMenu::separator {{ background: {t.line}; height: 1px; margin: 5px; }}
        QPushButton {{ color: {t.text}; background: transparent; border: 1px solid transparent;
            font-size: {size}px; border-radius: 5px; padding: {pad}px 8px; min-height: 18px; }}
        QPushButton#icon {{ padding: {pad}px 5px; }}
        QPushButton#tiny {{ font-size: 12px; padding: 2px 5px; min-height: 16px; }}
        QPushButton#outline {{ border-color: {t.edge}; padding: {pad+3}px 14px; }}
        QPushButton#search {{ color: {t.muted}; background: {t.inset}; font-size: 13px;
            text-align: left; padding: {pad}px 10px; }}
        QPushButton:hover, QPushButton#search:hover, QPushButton#outline:hover {{
            background: {t.inset}; color: {t.ink}; border-color: {t.line};
        }}
        QPushButton:focus, QPushButton#outline:focus {{ border-color: {t.focus}; }}
        QPushButton:checked {{ color: {t.accent}; background: {t.selected}; }}
        QPushButton#primary {{ color: white; background: {t.action}; font-weight: 600;
            padding: {pad+3}px 14px; }}
        QPushButton#primary:hover, QPushButton#primary:focus {{ background: #006a64; border-color: #47dfc9; }}
        QMenu::item:disabled, QPushButton:disabled {{ color: {t.muted}; }}
        QLineEdit, QComboBox {{ color: {t.text}; background: {t.inset};
            border: 1px solid {t.line}; border-radius: 5px; padding: {pad}px 7px;
            font-size: {size}px; selection-color: {t.accent}; selection-background-color: {t.selected}; }}
        QLineEdit:focus, QComboBox:focus {{ border-color: {t.focus}; }}
        QComboBox QAbstractItemView {{ background: {t.paper}; color: {t.ink};
            selection-background-color: {t.selected}; selection-color: {t.accent}; }}
        QAbstractScrollArea, QListView {{ background: {t.paper}; color: {t.text};
            outline: none; border: 0; }}
        QScrollBar:vertical {{ background: {t.paper}; width: 9px; margin: 1px; }}
        QScrollBar::handle:vertical {{ background: {t.edge}; min-height: 20px; border-radius: 4px; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
        QStatusBar::item {{ border: none; }}
        QStatusBar {{ border-top: 1px solid {t.line}; }}
        QDockWidget {{ border: 1px solid {t.line}; }}
    """
