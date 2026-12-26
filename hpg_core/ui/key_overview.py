"""Tonartenwechsel einer Playlist und optionales Camelot-Rad."""

from collections.abc import Sequence

from PyQt6.QtCore import QEvent, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QScrollArea, QToolTip, QVBoxLayout, QWidget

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
        self._segments: list[tuple[str, str]] = []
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
        self._strip = QLabel()
        self._strip.setFixedHeight(12)
        self._strip.setMinimumWidth(1)  # Sonst haelt das gemalte Bild das Fenster breit.
        self._strip.installEventFilter(self)
        self._strip.hide()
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
        for widget, _ in self._problems:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._segments.clear()
        self._problems.clear()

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
            self._segments.append((level, summary))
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

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._segments:
            self._render_strip()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._strip and event.type() == QEvent.Type.ToolTip:
            if self._segments:
                width = self._strip.width()
                if width > 0:
                    count = len(self._segments)
                    gap = 2.0 if count < 50 else 0.0
                    step = (width - gap * max(0, count - 1)) / count + gap
                    x = float(event.pos().x())
                    index = min(count - 1, max(0, int(x / step) if step > 0 else 0))
                    QToolTip.showText(event.globalPos(), self._segments[index][1], self._strip)
                    return True
        return super().eventFilter(watched, event)

    def _render_strip(self) -> None:
        if not self._segments:
            self._strip.clear()
            return
        colors = theme.COLORS
        count = len(self._segments)
        width = self._strip.width()
        if width <= 0:
            width = max(210, self.width() - 8)
        height = 12
        pixmap = QPixmap(width, height)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setPen(Qt.PenStyle.NoPen)
        # Schwelle wie HEAD: 2 px Abstand bei <= 50 Titeln (<= 49 Wechseln), sonst 0 px.
        gap = 2.0 if count < 50 else 0.0
        total_gap = gap * max(0, count - 1)
        seg_w = max(0.0, (width - total_gap) / count)
        for index, (level, _) in enumerate(self._segments):
            x = index * (seg_w + gap)
            w = max(1.0, seg_w) if gap == 0.0 else seg_w
            color = QColor(colors[_LEVEL_COLORS[level]])
            painter.setBrush(color)
            radius_x = min(2.0, w / 2.0)
            painter.drawRoundedRect(QRectF(x, 0.0, w, float(height)), radius_x, 2.0)
        painter.end()
        self._strip.setPixmap(pixmap)

    def refresh_theme(self) -> None:
        colors = theme.COLORS
        for label in (self._subtitle, self._hint):
            label.setStyleSheet(f"color: {colors['text_secondary']};")
        self._render_strip()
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
