"""BPM- und Genre-Auswahl fuer die Playlist."""
from __future__ import annotations

import re

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from ..track_filter import genre_options, mixed_worlds
from .stepper import _ButtonControl

_COLUMNS = 5


def parse_bpm_values(text: str) -> list[float]:
    """"140, 142.5 150" -> [140.0, 142.5, 150.0]; Unlesbares wirft ValueError."""
    values = []
    for part in re.split(r"[;,\s]+", text.strip()):
        if part:
            value = float(part)
            if not 20 <= value <= 300:
                raise ValueError(part)
            values.append(value)
    return values


class TrackFilterRow(_ButtonControl):
    """Leere Auswahl schraenkt nichts ein.

    Die Zeile ist eingeklappt; ``toggle`` setzt der Aufrufer an eine freie
    Stelle. Der Knopf nennt die aktiven Filter auch im eingeklappten Zustand.
    """

    genres_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._buttons: dict[str, QPushButton] = {}
        # Auswahl, die waehrend des Lesens eines neuen Ordners keine Knoepfe hat.
        self._remembered: set[str] = set()
        self._restored: set[str] = set()
        self._mixed: list[str] = []
        self.toggle = QPushButton()
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self.setVisible)
        self.toggle.toggled.connect(self._update_toggle)
        layout = self._make_layout(QVBoxLayout)

        bpm = QHBoxLayout()
        bpm.addWidget(QLabel("BPM von"))
        self.bpm_from = self._spin("BPM von")
        bpm.addWidget(self.bpm_from)
        bpm.addWidget(QLabel("bis"))
        self.bpm_to = self._spin("BPM bis")
        bpm.addWidget(self.bpm_to)
        bpm.addWidget(QLabel("und/oder feste Werte"))
        self.bpm_values = QLineEdit()
        self.bpm_values.setPlaceholderText("z. B. 140, 145")
        self.bpm_values.setToolTip("Werte mit Komma oder Leerzeichen trennen. Dezimalpunkt verwenden, z. B. 142.5.")
        self.bpm_values.setAccessibleName("Feste BPM-Werte")
        self.bpm_values.setMaximumWidth(180)
        bpm.addWidget(self.bpm_values)
        self.hint = QLabel()
        bpm.addWidget(self.hint, 1)
        layout.addLayout(bpm)
        self.bpm_values.textChanged.connect(self._check_values)
        self.bpm_values.textChanged.connect(self._update_toggle)
        self.bpm_from.valueChanged.connect(self._update_toggle)
        self.bpm_to.valueChanged.connect(self._update_toggle)

        self.genre_label = QLabel()
        layout.addWidget(self.genre_label)
        self._grid = QGridLayout()
        self._grid.setSpacing(4)
        layout.addLayout(self._grid)
        self.set_tracks(())

    def _spin(self, name):
        box = QSpinBox()
        box.setRange(0, 300)
        box.setSpecialValueText("egal")
        box.setAccessibleName(name)
        return box

    def _update_toggle(self, *_):
        genres = self.selected_genres()
        parts = []
        if genres:
            parts.append(genres[0] if len(genres) == 1 else f"{len(genres)} Richtungen")
        values = self.bpm_values.text().strip()
        if self.bpm_from.value() or self.bpm_to.value() or values:
            parts.append("BPM")
        arrow = "▴" if self.toggle.isChecked() else "▾"
        summary = f": {' + '.join(parts)}" if parts else ""
        self.toggle.setText(f"Filter{summary.replace('&', '&&')} {arrow}")
        details = []
        if genres:
            details.append("Richtung: " + ", ".join(genres))
        if self.bpm_from.value() or self.bpm_to.value():
            details.append(f"BPM von {self.bpm_from.value() or 'egal'} bis {self.bpm_to.value() or 'egal'}")
        if values:
            details.append("Feste BPM: " + values)
        self.toggle.setToolTip("\n".join(details) or "Titel nach BPM und Richtung auswählen")

    def _check_values(self):
        try:
            parse_bpm_values(self.bpm_values.text())
        except ValueError:
            self.hint.setText("Feste Werte bitte als Zahlen, z. B. 140, 142.5")
        else:
            self.hint.clear()

    def _clear_buttons(self):
        for button in self._buttons.values():
            self._grid.removeWidget(button)
            button.setParent(None)
            button.deleteLater()
        self._buttons = {}

    def set_loading(self) -> None:
        """Neuer Ordner: keine Genres des alten zeigen, Auswahl merken."""
        self._remembered |= set(self.selected_genres())
        self._mixed = []
        self._clear_buttons()
        self.genre_label.setText("Richtung: wird gelesen … (bis dahin alle)")
        self._update_toggle()

    def restore_genres(self, genres: list[str]) -> None:
        """Die erste Cacheantwort darf eine gespeicherte Richtung nicht abwählen."""
        self._restored = set(genres)

    def persistent_genres(self) -> list[str]:
        """Auch während eines Ordnerwechsels die noch ausstehende Wahl sichern."""
        return sorted(self._restored | self._remembered | set(self.selected_genres()))

    def set_tracks(self, tracks, *, same_library: bool = False) -> None:
        """Knoepfe je Richtung bauen; die Auswahl bleibt erhalten.

        ``same_library``: dieselbe Sammlung ist nur vollstaendiger bekannt.
        """
        previous = self.persistent_genres()
        selected = set(self.selected_genres()) | self._restored
        keep = selected.copy() if same_library else self._restored
        self._restored = set()
        if not same_library:
            selected |= self._remembered
            if not tracks:
                # Ohne Cachetreffer ist noch offen, welche Richtungen vorkommen.
                keep = selected
        self._remembered = set()
        self._clear_buttons()
        self._mixed = mixed_worlds(tracks)
        options = genre_options(tracks, keep=keep)
        for index, (name, count) in enumerate(options):
            button = QPushButton(f"{name.replace('&', '&&')}  {count}")
            button.setCheckable(True)
            button.setChecked(name in selected)
            button.toggled.connect(self._update_toggle)
            button.toggled.connect(lambda _checked: self.genres_changed.emit())
            self._grid.addWidget(button, *divmod(index, _COLUMNS))
            self._buttons[name] = button
        self.genre_label.setText(
            "Richtung (Techno und Psytrance werden nie gemischt)" if self._buttons
            else "Richtung: erscheint, sobald die Sammlung analysiert ist (bis dahin alle)"
        )
        self._update_toggle()
        if self.persistent_genres() != previous:
            self.genres_changed.emit()

    def selected_genres(self) -> list[str]:
        return [name for name, button in self._buttons.items() if button.isChecked()]

    def mixed_worlds(self) -> list[str]:
        """Bereits bekannte Richtungen des naechsten Laufs, wenn es mehrere sind."""
        chosen = self.selected_genres()
        if not chosen:
            return self._mixed
        return chosen if len(chosen) > 1 else []

    def settings(self) -> dict:
        """Auswahl fuer den naechsten Lauf."""
        low, high = self.bpm_from.value(), self.bpm_to.value()
        if low and high and low > high:
            low, high = high, low
        return {
            "genre_filter": self.selected_genres(),
            # Roh weitergeben: geprueft wird beim Start, mit Fehlermeldung.
            "bpm_values": self.bpm_values.text(),
            "bpm_range": (low, high or 999) if low or high else None,
        }
