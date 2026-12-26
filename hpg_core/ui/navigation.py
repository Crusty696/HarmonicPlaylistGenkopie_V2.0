"""Gemeinsame Navigation, Aktionen und Laufstatus der Anwendung."""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QPushButton, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar, QSizePolicy
from ..theme import COLORS, FONT_FAMILY, score_color
from ..run_state import RunState, RUN_STATE_GUIDANCE

from .theme_switcher import ThemeSwitcher


class SidebarWidget(QWidget):
    nav_changed = pyqtSignal(int)

    NAV_ITEMS = ("Playlist", "Übergänge", "Zeitlinie", "Qualität")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(148)
        self.current_index = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 8, 6, 6)
        layout.setSpacing(4)
        layout.addWidget(QLabel("<b>HPG</b>"))
        self.buttons = []
        for index, label in enumerate(self.NAV_ITEMS):
            button = QPushButton(label)
            button.setCheckable(True)
            button.clicked.connect(lambda checked, index=index: self.set_active(index))
            layout.addWidget(button)
            self.buttons.append(button)
        layout.addStretch()
        layout.addWidget(QLabel("Farben"))
        self.theme_switcher = ThemeSwitcher()
        layout.addWidget(self.theme_switcher)
        self.refresh_theme()

    def set_active(self, index):
        if 0 <= index < len(self.buttons):
            self.current_index = index
            self.refresh_theme()
            self.nav_changed.emit(index)

    def refresh_theme(self):
        self.setStyleSheet(f"SidebarWidget {{ background: {COLORS['bg_sidebar']}; "
                           f"border-right: 1px solid {COLORS['border']}; }}")
        for index, button in enumerate(self.buttons):
            selected = index == self.current_index
            button.setChecked(selected)
            button.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 4px 8px; "
                f"background: {COLORS['bg_main' if selected else 'bg_sidebar']}; "
                f"color: {COLORS['accent_primary' if selected else 'text_primary']}; }}"
            )


class ToolbarWidget(QWidget):
    """Obere Toolbar — App-Titel, Infos, Quick-Actions."""

    generate_clicked = pyqtSignal()
    export_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(64)
        self.init_ui()

    def init_ui(self):
        self.setStyleSheet(f"""
            ToolbarWidget {{
                background-color: {COLORS["bg_toolbar"]};
                border-bottom: 1px solid {COLORS["border"]};
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(16)

        # Links: App-Titel
        from hpg_core import __version__ as hpg_version
        self.title_label = QLabel(f"HPG v{hpg_version}")
        self.title_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["accent_primary"]};
                font-family: {FONT_FAMILY};
                font-size: 14px;
                font-weight: bold;
            }}
        """)
        layout.addWidget(self.title_label)

        # Mitte: Dynamische Info
        self.info_label = QLabel("Kein Ordner ausgewählt")
        self.info_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["text_secondary"]};
                font-family: {FONT_FAMILY};
                font-size: 11px;
            }}
        """)
        workflow_layout = QVBoxLayout()
        workflow_layout.setSpacing(2)
        workflow_layout.addWidget(self.info_label)
        self.workflow_label = QLabel(RUN_STATE_GUIDANCE[RunState.IDLE])
        self.workflow_label.setWordWrap(True)
        self.workflow_label.setAccessibleName("Aktueller Arbeitsschritt und nächste Aktion")
        workflow_layout.addWidget(self.workflow_label)
        layout.addLayout(workflow_layout, 1)

        # Quality-Badge (anfangs versteckt)
        self.quality_badge = QLabel("")
        self.quality_badge.setFixedHeight(24)
        self.quality_badge.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["text_bright"]};
                font-family: {FONT_FAMILY};
                font-size: 11px;
                font-weight: 600;
                padding: 2px 10px;
                border-radius: 0px;
            }}
        """)
        self.quality_badge.hide()
        layout.addWidget(self.quality_badge)

        # Quick-Buttons
        self.generate_btn = QPushButton("GENERIEREN")
        self.generate_btn.setObjectName("btn_primary")
        self.generate_btn.setFixedHeight(28)
        self.generate_btn.setEnabled(False)
        self.generate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_btn.clicked.connect(self.generate_clicked.emit)
        self.generate_btn.setToolTip("Playlist generieren (Strg+G)")
        layout.addWidget(self.generate_btn)

        self.export_btn = QPushButton("EXPORTIEREN")
        self.export_btn.setObjectName("btn_secondary")
        self.export_btn.setFixedHeight(28)
        self.export_btn.setEnabled(False)
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.clicked.connect(self.export_clicked.emit)
        self.export_btn.setToolTip("Playlist exportieren (Strg+E)")
        layout.addWidget(self.export_btn)

    def set_info(self, text):
        self.info_label.setText(text)

    def set_run_state(self, state):
        self.workflow_label.setText(RUN_STATE_GUIDANCE.get(state, "Status unbekannt"))

    def set_quality(self, score):
        """Quality-Badge mit dynamischer Farbe anzeigen."""
        color = score_color(score)
        self.quality_badge.setText(f"Q: {score:.0%}")
        self.quality_badge.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["text_bright"]};
                font-family: {FONT_FAMILY};
                font-size: 11px;
                font-weight: 600;
                padding: 2px 10px;
                border-radius: 0px;
                background-color: {color};
            }}
        """)
        self.quality_badge.show()

    def set_generate_enabled(self, enabled):
        self.generate_btn.setEnabled(enabled)

    def set_export_enabled(self, enabled):
        self.export_btn.setEnabled(enabled)


class StatusBarWidget(QWidget):
    """Untere Status-Leiste — Progress, Status-Text, Cancel."""

    cancel_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self.init_ui()

    def init_ui(self):
        self.setStyleSheet(f"""
            StatusBarWidget {{
                background-color: {COLORS["bg_sidebar"]};
                border-top: 1px solid {COLORS["border"]};
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)

        # Status-Text
        self.status_label = QLabel("Bereit")
        self.status_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["text_secondary"]};
                font-family: {FONT_FAMILY};
                font-size: 11px;
            }}
        """)
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status_label, 1)

        # Hinweis-Label: bleibt stehen, auch wenn set_status() den Statustext
        # ueberschreibt. Fuer Befunde, die den Lauf nicht abbrechen, aber das
        # Ergebnis erklaeren (z. B. unanalysierte Rekordbox-Tracks).
        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS["accent_warning"]};
                font-family: {FONT_FAMILY};
                font-size: 11px;
                font-weight: bold;
            }}
        """)
        self.hint_label.setWordWrap(True)
        self.hint_label.setMaximumWidth(240)
        self.hint_label.hide()
        layout.addWidget(self.hint_label)

        # Progress-Bar (konstant sichtbar)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(100)
        self.progress_bar.setFixedHeight(22)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0.00%")
        self.progress_bar.setStyleSheet(f"""
            QProgressBar {{
                background-color: {COLORS["bg_card"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
                text-align: center;
                color: {COLORS["text_bright"]};
                font-family: {FONT_FAMILY};
                font-size: 12px;
                font-weight: bold;
            }}
            QProgressBar::chunk {{
                background-color: {COLORS["accent_primary"]};
            }}
        """)
        layout.addWidget(self.progress_bar)
        self.progress_bar.hide()

        # Cancel-Button (anfangs versteckt)
        self.cancel_btn = QPushButton("ABBRUCH")
        self.cancel_btn.setObjectName("btn_danger")
        self.cancel_btn.setFixedHeight(20)
        self.cancel_btn.setFixedWidth(60)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.cancel_clicked.emit)
        self.cancel_btn.hide()
        layout.addWidget(self.cancel_btn)

    def set_status(self, text):
        self.status_label.setText(text)
        self.status_label.setToolTip(text)

    def set_hint(self, text, tooltip=""):
        """Dauerhafter Hinweis neben dem Statustext."""
        self.hint_label.setText(text)
        self.hint_label.setToolTip(tooltip or text)
        self.hint_label.setVisible(bool(text))

    def clear_hint(self):
        self.hint_label.clear()
        self.hint_label.setToolTip("")
        self.hint_label.hide()

    def set_progress(self, value):
        bounded = max(0, min(100, int(value)))
        self.progress_bar.setValue(bounded)
        self.progress_bar.setFormat(f"{bounded}%")

    def show_progress(self):
        """Analyse gestartet — Progress und Cancel sichtbar."""
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0%")
        self.progress_bar.show()
        self.cancel_btn.show()

    def hide_progress(self):
        """Analyse beendet — Progress und Cancel verstecken."""
        self.progress_bar.hide()
        self.cancel_btn.hide()
