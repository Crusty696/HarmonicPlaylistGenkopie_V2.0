"""Zeitleiste mit anklickbaren Blöcken für benachbarte Energiephasen."""

from collections.abc import Sequence
from itertools import groupby

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QSizePolicy, QWidget

from hpg_core import theme
from hpg_core.set_timeline import SetTimelineEntry


class PhaseBar(QWidget):
    entry_requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._bar = QHBoxLayout(self)
        self._bar.setContentsMargins(0, 0, 0, 0)
        self._bar.setSpacing(2)
        self._buttons: list[tuple[QPushButton, str, float, str]] = []

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 22)

    def set_entries(self, entries: Sequence[SetTimelineEntry]) -> None:
        for button, _, _, _ in self._buttons:
            button.hide()
            button.setParent(None)
            button.deleteLater()
        self._buttons.clear()

        blocks = []
        for phase, group in groupby(enumerate(entries), key=lambda pair: pair[1].energy_phase):
            block = list(group)
            duration = sum(max(0.0, entry.playing_duration - entry.overlap_with_next) for _, entry in block)
            blocks.append((phase, block[0][0], len(block), duration))

        for phase, first, count, duration in blocks:
            name = theme.PHASE_LABELS.get(phase, "Unbekannte Phase").partition(" — ")[0]
            button = QPushButton(name)
            button.setFixedHeight(22)
            button.setToolTip(f"{name}: {count} Titel")
            button.clicked.connect(lambda checked=False, index=first: self.entry_requested.emit(index))
            self._bar.addWidget(button)
            self._buttons.append((button, phase, duration, name))
        self.refresh_theme()

    def refresh_theme(self) -> None:
        colors = theme.COLORS
        for button, phase, _, _ in self._buttons:
            color = theme.PHASE_COLORS.get(phase, colors["bg_card"])
            button.setStyleSheet(
                f"QPushButton {{ background-color: {color}; color: {theme.TRANSITION_SCORE_TEXT}; "
                "border: 1px solid transparent; border-radius: 4px; padding: 0 4px; "
                "font-size: 11px; font-weight: bold; }"
                f"QPushButton:hover, QPushButton:focus {{ border-color: {colors['text_primary']}; }}"
            )

        self._resize_blocks(self.width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_blocks(event.size().width())

    def _resize_blocks(self, width):
        self.setMinimumWidth(0)
        if not self._buttons:
            return

        spacing_total = self._bar.spacing() * (len(self._buttons) - 1)
        minimums = [button.fontMetrics().horizontalAdvance(name) + 12
                    for button, _, _, name in self._buttons]
        minimum_width = sum(minimums) + spacing_total
        total = sum(duration for _, _, duration, _ in self._buttons)
        if width <= 0 or width >= minimum_width:
            extra = max(0, width - minimum_width)
            allocated = 0
            cumulative = 0.0
            for (button, _, duration, name), minimum in zip(self._buttons, minimums):
                button.setText(name)
                cumulative += duration / total if total else 1 / len(minimums)
                next_allocation = round(extra * cumulative)
                button.setFixedWidth(minimum + next_allocation - allocated)
                allocated = next_allocation
            return

        available = max(0, width - spacing_total)
        count = len(self._buttons)
        base = 1 if available >= count else 0
        extra = available - base * count
        allocated = 0
        cumulative = 0.0
        for button, _, duration, name in self._buttons:
            cumulative += duration / total if total else 1 / count
            next_allocation = round(extra * cumulative)
            btn_width = max(base, base + next_allocation - allocated)
            allocated = next_allocation
            button.setFixedWidth(btn_width)
            if btn_width >= 16:
                elided = button.fontMetrics().elidedText(
                    name, Qt.TextElideMode.ElideRight, max(0, btn_width - 10)
                )
                button.setText(elided)
            else:
                button.setText("")
