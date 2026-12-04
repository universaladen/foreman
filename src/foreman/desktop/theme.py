"""The look of the app. Colours come from the system palette, so light and dark both work."""

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = "#3b7ddd"
_MUTED_WEIGHT = 0.62
"""How much of the text colour (against the background) secondary text keeps."""


def muted_color(palette: QPalette) -> str:
    """Secondary text: the normal text colour, faded towards the background.

    Qt's own ``mid`` colour is too close to the background in dark mode to read.
    """
    text = palette.color(QPalette.ColorRole.WindowText)
    ground = palette.color(QPalette.ColorRole.Window)
    mixed = QColor(
        *(
            round(_MUTED_WEIGHT * a + (1 - _MUTED_WEIGHT) * b)
            for a, b in zip(
                (text.red(), text.green(), text.blue()),
                (ground.red(), ground.green(), ground.blue()),
                strict=True,
            )
        )
    )
    return mixed.name()


def stylesheet(muted: str) -> str:
    return f"""
QWidget {{ font-size: 13px; }}
QFrame#side {{ background: palette(base); border-right: 1px solid palette(midlight); }}
QListWidget#nav {{
    background: transparent; border: none; border-radius: 0; padding-top: 12px; outline: 0;
}}
QListWidget#nav::item {{ padding: 11px 18px; margin: 2px 10px; border-radius: 8px; }}
QListWidget#nav::item:hover {{ background: palette(alternate-base); }}
QListWidget#nav::item:selected {{ background: {ACCENT}; color: white; }}
QLabel#brand {{ font-size: 17px; font-weight: 700; padding: 18px 24px 6px 24px; }}
QLabel[role="title"] {{ font-size: 24px; font-weight: 600; }}
QLabel[role="section"] {{ font-size: 14px; font-weight: 600; padding-top: 6px; }}
QLabel[role="muted"] {{ color: {muted}; }}
QLabel[role="headline"] {{ font-size: 17px; font-weight: 600; }}
QLabel[role="figure"] {{ font-size: 26px; font-weight: 600; }}
QFrame[role="card"] {{
    background: palette(base); border: 1px solid palette(midlight); border-radius: 10px;
}}
QPushButton {{
    padding: 6px 16px; border: 1px solid palette(mid); border-radius: 6px;
    background: palette(button);
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:disabled {{
    color: {muted}; background: transparent; border: 1px dashed palette(midlight);
}}
QPushButton[primary="true"] {{ background: {ACCENT}; color: white; border-color: {ACCENT}; }}
QPushButton[primary="true"]:disabled {{
    color: {muted}; background: transparent; border: 1px dashed palette(midlight);
}}
QTableWidget, QListWidget, QTextEdit, QPlainTextEdit, QLineEdit, QComboBox {{
    border: 1px solid palette(midlight); border-radius: 6px; background: palette(base);
    selection-background-color: {ACCENT}; selection-color: white;
}}
QTableWidget::item {{ padding: 4px 6px; }}
QSpinBox {{ padding: 3px 6px; }}
QLineEdit {{ padding: 5px 8px; }}
QComboBox {{ padding: 4px 8px; }}
QHeaderView::section {{
    padding: 7px 8px; border: none; border-bottom: 1px solid palette(midlight);
    background: palette(window); font-weight: 600;
}}
QProgressBar {{
    border: none; border-radius: 5px; background: palette(midlight);
    height: 10px; text-align: center;
}}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
QStatusBar {{ border-top: 1px solid palette(midlight); }}
QTabBar::tab {{ padding: 8px 16px; }}
QTabBar::tab:selected {{ border-bottom: 2px solid {ACCENT}; }}
"""


def _restyle(app: QApplication) -> None:
    app.setStyleSheet(stylesheet(muted_color(app.palette())))


def apply(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    _restyle(app)
    # Follow the system when it switches between light and dark while the app is open.
    app.styleHints().colorSchemeChanged.connect(lambda _scheme: _restyle(app))
