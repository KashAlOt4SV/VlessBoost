"""VEIL's opaque native desktop palette. No full-window effects or web view."""
BG = "#090e15"
PANEL = "#15191f"
BLUE = "#82baff"
MUTED = "#b0b9c5"
GREEN = "#6ee7bd"

STYLE = """
QMainWindow, QDialog { background: #090e15; }
QWidget { color: #e9eff8; font-family: 'Segoe UI'; font-size: 15px; }
QLabel { background: transparent; }
QLabel[kind='eyebrow'] { color: #82baff; font-size: 10px; font-weight: 600; letter-spacing: 2px; }
QLabel[kind='muted'] { color: #b0b9c5; font-size: 13px; }
QLabel[kind='title'] { font-size: 27px; font-weight: 600; letter-spacing: -0.6px; }
QLabel[kind='section'] { font-size: 18px; font-weight: 600; }
QLabel[kind='metric'] { font-size: 30px; font-weight: 500; }
QLabel[kind='badge'] { color: #9ac8ff; background: #192b40; border: 1px solid #25405c; border-radius: 5px; padding: 5px 9px; font-size: 10px; }
QFrame#card { background: #15191f; border: 1px solid #353c46; border-radius: 12px; }
QPushButton { background: #192331; border: 1px solid #2a3b50; border-radius: 7px; padding: 9px 15px; font-weight: 500; }
QPushButton:hover { background: #22354b; border-color: #52789d; }
QPushButton:checked {background: #0074ef; color: white;}
QPushButton:pressed { background: #152131; border-color: #82baff; }
QPushButton:focus-visible { border: 1px solid #82baff; }
QPushButton:disabled { color: #657186; background: #131c26; border-color: #353c46; }
QPushButton[primary='true'] { color: white; background: #0074ef; border: 1px solid #008cff; }
QPushButton[primary='true']:hover { background: #158aff; }
QPushButton[primary='true']:pressed { background: #065fcc; }
QPushButton[primary='true']:disabled { background: #304968; border-color: #304968; color: #8b9caf; }
QFrame#dock { background: #161c24; border-radius: 22px; }
QFrame#highlight { background: #1d3352; border-radius: 14px; }
QPushButton[nav='true'], QPushButton#profile, QPushButton#editRoutes,
QPushButton#windowControl, QPushButton#closeWindow {
    border: none; padding: 0; background: transparent; color: #d6dfec; font-weight: 400;
}
QPushButton[nav='true']:checked, QPushButton[nav='true']:hover, QPushButton#profile { color: white; }
QPushButton#profile:hover, QPushButton#editRoutes { color: #89cdff; }
QPushButton#editRoutes:hover {color: white;}
QPushButton#windowControl:hover { background: #22354b; }
QPushButton#closeWindow:hover { background: #b42640; }
QPushButton[nav='true']:focus-visible, QPushButton#editRoutes:focus-visible { border: 1px solid #82baff; }
QLineEdit, QPlainTextEdit { background: #0b1118; border: 1px solid #283748; border-radius: 7px; padding: 10px; selection-background-color: #284e78; }
QLineEdit:focus, QPlainTextEdit:focus { border-color: #6ca7eb; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 3px 0; }
QScrollBar::handle:vertical { background: #2b3c50; border-radius: 3px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QTableWidget { background: #15191f; alternate-background-color: #131d28; border: 1px solid #353c46; border-radius: 10px; gridline-color: #353c46; selection-background-color: #1d3047; }
QTableWidget::item { padding: 8px 14px; border-bottom: 1px solid #303741; }
QHeaderView::section { background: #15191f; color: #b0b9c5; border: none; border-bottom: 1px solid #353c46; padding: 12px 14px; text-align: left; font-size: 14px; }
QComboBox { background: #192331; border: 1px solid #2a3b50; border-radius: 6px; padding: 8px 14px; }
QComboBox QAbstractItemView { background: #192331; selection-background-color: #284e78; }
QToolTip { color: #e9eff8; background: #1b2939; border: 1px solid #39516c; padding: 5px; }
QMenu { background: #15191f; border: 1px solid #30435a; padding: 5px; }
QMenu::item { padding: 8px 24px; }
QMenu::item:selected { background: #22354b; }
"""
