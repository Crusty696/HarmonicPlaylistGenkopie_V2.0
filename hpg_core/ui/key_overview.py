"""Tonartenwechsel einer Playlist und optionales Camelot-Rad."""

from collections.abc import Sequence

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from hpg_core import theme
from hpg_core.config import BPM_HALF_DOUBLE_PENALTY
from hpg_core.models import Track, camelot_relation_score, effective_bpm_diff, get_camelot_components


_LEVEL_COLORS = {
    "passt": "accent_success",
    "gewagt": "accent_warning",
    "passt nicht": "accent_danger",
    "unbekannt": "text_secondary",
}


class KeyOverview(QWidget):
    transition_requested = pyqtSignal(int)

    def __init__(self, wheel: QWidget | None = None):
        super().__init__()
        self._wheel = wheel
        self._segments: list[tuple[QFrame, str]] = []
        self._problems: list[tuple[QPushButton, str]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._overview = QWidget()
        overview = QVBoxLayout(self._overview)
        overview.setContentsMargins(4, 4, 4, 4)
        overview.addWidget(QLabel("<b>Passen die Tonarten?</b>"))
        self._subtitle = QLabel("Passt die Tonart nicht, klingt die Blende schief.")
        self._subtitle.setWordWrap(True)
        overview.addWidget(self._subtitle)
        self._count = QLabel("Noch keine Playlist.")
        self._count.setStyleSheet("font-size: 16px; font-weight: bold;")
        overview.addWidget(self._count)
        self._strip = QWidget()
        self._strip.setFixedHeight(12)
        self._strip.hide()
        self._strip_layout = QHBoxLayout(self._strip)
        self._strip_layout.setContentsMargins(0, 0, 0, 0)
        overview.addWidget(self._strip)
        self._hint = QLabel()
        self._hint.setWordWrap(True)
        self._hint.hide()
        overview.addWidget(self._hint)

        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self._problem_layout = QVBoxLayout(content)
        self._problem_layout.setContentsMargins(0, 0, 0, 0)
        self._problem_layout.setSpacing(4)
        self._problem_layout.addStretch()
        self._scroll.setWidget(content)
        overview.addWidget(self._scroll, 1)
        layout.addWidget(self._overview, 1)

        if wheel is not None:
            layout.addWidget(wheel, 1)
            wheel.hide()
            self._toggle = QPushButton("Als Camelot-Rad zeigen")
            self._toggle.setCheckable(True)
            self._toggle.toggled.connect(self._show_wheel)
            layout.addWidget(self._toggle)
        self.refresh_theme()

    def set_playlist(self, playlist: Sequence[Track], harmonic_strictness: int = 7,
                     allow_experimental: bool = True) -> None:
        for widget, _ in self._segments + self._problems:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._segments.clear()
        self._problems.clear()
        self._strip_layout.setSpacing(2 if len(playlist) <= 50 else 0)

        for index, (track_a, track_b) in enumerate(zip(playlist, playlist[1:])):
            code_a, code_b = (
                code if get_camelot_components(code)[0] else "unbekannt"
                for code in (track_a.camelotCode, track_b.camelotCode)
            )
            level = "unbekannt"
            if "unbekannt" not in (code_a, code_b):
                _, relation = effective_bpm_diff(track_a.bpm, track_b.bpm)
                score = camelot_relation_score(
                    code_a, code_b, harmonic_strictness=harmonic_strictness,
                    allow_experimental=allow_experimental,
                    penalty=1.0 if relation == "direct" else BPM_HALF_DOUBLE_PENALTY,
                )
                level = "passt" if score >= 80 else "gewagt" if score >= 60 else "passt nicht"

            summary = f"Titel {index + 1} → {index + 2} · {level}"
            segment = QFrame()
            segment.setToolTip(summary)
            self._strip_layout.addWidget(segment, 1)
            self._segments.append((segment, level))
            if level != "passt":
                problem = QPushButton(f"{summary}\nTonart {code_a} → {code_b}")
                problem.clicked.connect(lambda checked=False, i=index: self.transition_requested.emit(i))
                self._problem_layout.insertWidget(self._problem_layout.count() - 1, problem)
                self._problems.append((problem, level))

        total = len(self._segments)
        good = total - len(self._problems)
        self._count.setText(f"{good} von {total} Wechseln passen" if total else "Noch keine Playlist.")
        self._hint.setText(
            "Hier lohnt sich Reinhören (Klick öffnet den Übergang):"
            if self._problems else "Alle Wechsel passen."
        )
        self._hint.setVisible(bool(total))
        self._strip.setVisible(bool(total))
        self.refresh_theme()

    def refresh_theme(self) -> None:
        colors = theme.COLORS
        for label in (self._subtitle, self._hint):
            label.setStyleSheet(f"color: {colors['text_secondary']};")
        for segment, level in self._segments:
            segment.setStyleSheet(f"background-color: {colors[_LEVEL_COLORS[level]]}; border-radius: 2px;")
        for problem, level in self._problems:
            color = colors[_LEVEL_COLORS[level]]
            problem.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 4px 8px; color: {colors['text_primary']}; "
                f"border: 1px solid {colors['border']}; border-left: 5px solid {color}; "
                f"background-color: {colors['bg_main']}; }}"
                f"QPushButton:hover {{ background-color: {colors['bg_hover']}; }}"
                f"QPushButton:focus {{ border-color: {colors['border_active']}; border-left-color: {color}; }}"
            )
        if self._wheel is not None:
            self._wheel.update()

    def _show_wheel(self, show: bool) -> None:
        self._overview.setVisible(not show)
        self._wheel.setVisible(show)
        self._toggle.setText("Zurück zur Übersicht" if show else "Als Camelot-Rad zeigen")
