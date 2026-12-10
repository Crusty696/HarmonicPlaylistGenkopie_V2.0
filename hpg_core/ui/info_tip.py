"""Help button for the playlist and analysis settings."""

from html import escape

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QPushButton, QToolTip

from .. import theme
from .parameter_help import HELP


def tooltip_html(key) -> str:
    what, how, why, extra = HELP[key]
    colors = theme.COLORS
    sections = "".join(
        f"<p><b>{label}:</b> {escape(text)}</p>"
        for label, text in (("Was", what), ("So stellst du ein", how), ("Wozu", why))
    )
    if extra:
        sections += f'<p style="color: {colors["text_secondary"]};">{escape(extra)}</p>'
    return f'<div style="width: 320px; white-space: normal;">{sections}</div>'


class InfoTip(QPushButton):
    def __init__(self, key, parent=None):
        super().__init__("?", parent)
        self._key = key
        self.setAccessibleName("Hilfe zur Einstellung")
        self.setAccessibleDescription("\n".join(text for text in HELP[key] if text))
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.setFixedSize(20, 20)
        self.clicked.connect(self._show_help)
        self.refresh_theme()

    def refresh_theme(self):
        colors = theme.COLORS
        self.setStyleSheet(f"""
            QPushButton {{
                background: {colors["bg_card"]};
                color: {colors["text_secondary"]};
                border: 1px solid {colors["text_secondary"]};
                border-radius: 10px;
                padding: 0;
                font-size: 11px;
            }}
            QPushButton:hover, QPushButton:focus {{
                color: {colors["accent_primary"]};
                border-color: {colors["accent_primary"]};
            }}
        """)
        self.setToolTip(tooltip_html(self._key))

    def _show_help(self):
        QToolTip.showText(self.mapToGlobal(self.rect().bottomRight()), self.toolTip(), self)
