"""Persistente Auswahl der App-Farben."""

import os

from PyQt6.QtCore import QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QButtonGroup, QPushButton, QVBoxLayout, QWidget

from hpg_core import theme

THEME_NAMES = tuple(theme.THEME_PALETTES)
_DEFAULT_THEME = THEME_NAMES[0]
_SETTINGS_KEY = "appearance/theme"


def _settings() -> QSettings:
    settings_file = os.environ.get("HPG_UI_SETTINGS_FILE")
    if settings_file:
        return QSettings(settings_file, QSettings.Format.IniFormat)
    return QSettings("HPG", "HarmonicPlaylistGenerator")


def load_theme_name() -> str:
    """Liest die gespeicherte Farbwahl mit Navy Gold als Standard."""
    name = _settings().value(_SETTINGS_KEY, _DEFAULT_THEME, type=str)
    return name if name in THEME_NAMES else _DEFAULT_THEME


def apply_theme(name: str) -> None:
    """Setzt und speichert die Palette, im GUI-Thread bei laufender App."""
    if name not in THEME_NAMES:
        name = _DEFAULT_THEME
    theme.COLORS.update(theme.THEME_PALETTES[name])

    app = QApplication.instance()
    if isinstance(app, QApplication):
        theme.apply_dark_theme(app)

    settings = _settings()
    settings.setValue(_SETTINGS_KEY, name)
    settings.sync()


def _color_dot(color: str) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(pixmap.rect().adjusted(1, 1, -1, -1))
    return QIcon(pixmap)


class ThemeSwitcher(QWidget):
    theme_changed = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._buttons = QButtonGroup(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for name in THEME_NAMES:
            accent = theme.THEME_PALETTES[name]["accent_primary"]
            button = QPushButton(_color_dot(accent), name, self)
            button.setCheckable(True)
            self._buttons.addButton(button)
            layout.addWidget(button)
        self._buttons.buttonClicked.connect(self._choose_theme)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        colors = theme.COLORS
        stylesheet = f"""
            QPushButton {{ text-align: left; padding: 4px 1px; }}
            QPushButton:checked {{
                background-color: {colors['accent_primary_bg']};
                border-color: {colors['accent_primary']};
                color: {colors['text_bright']};
                font-weight: 700;
            }}
        """
        for button in self._buttons.buttons():
            button.setStyleSheet(stylesheet)
            if colors["accent_primary"] == theme.THEME_PALETTES[button.text()]["accent_primary"]:
                button.setChecked(True)

    def _choose_theme(self, button: QPushButton) -> None:
        name = button.text()
        if theme.COLORS["accent_primary"] == theme.THEME_PALETTES[name]["accent_primary"]:
            return
        apply_theme(name)
        self.refresh_theme()
        self.theme_changed.emit(name)
