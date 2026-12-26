"""Native, verdeckte Hoertest-Bewertung ohne Browser-Abhaengigkeit."""

import csv
from pathlib import Path

from PyQt6.QtCore import QBuffer, QIODevice, QUrl, Qt, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSpinBox, QVBoxLayout, QPlainTextEdit, QWidget, QScrollArea,
    QTableWidget, QTableWidgetItem, QAbstractItemView, QFrame, QGridLayout,
    QSlider,
)
from hpg_core.media_player import release_player_source
from hpg_core.rating_scale import NOTES
from hpg_core.theme import COLORS


NOTE_LABELS = {
    "bewertung": "Gesamtnote", "note": "Gesamtnote",
    "track_note": "Track-Passung", "technik_note": "Übergangstechnik",
    "gesamt_note": "Gesamtwirkung", "dramaturgie_gesamt": "Dramaturgie gesamt",
    "energieverlauf": "Energieverlauf", "peak_platzierung": "Peak-Platzierung",
    "kohaerenz": "Kohärenz",
}


class NoteScale(QWidget):
    """Sichtbare Notenbuttons mit der bisherigen Index-Schnittstelle."""

    currentIndexChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._index = 0
        self.buttons = {}
        self.setStyleSheet(
            f"QPushButton:checked {{ background-color: {COLORS['accent_primary']}; "
            f"color: {COLORS['bg_main']}; border: 1px solid {COLORS['accent_primary']}; font-weight: 700; }}"
            f"QPushButton:checked:disabled {{ background-color: {COLORS['accent_primary_bg']}; "
            f"color: {COLORS['accent_primary']}; border: 1px solid {COLORS['accent_primary']}; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        for note in NOTES:
            button = QPushButton(str(note))
            button.setCheckable(True)
            button.setToolTip("1 – geht gar nicht" if note == 1 else "5 – sehr gut" if note == 5 else str(note))
            button.setAccessibleName(f"Note {note}")
            button.clicked.connect(lambda _checked=False, value=note: self.setCurrentIndex(value))
            row.addWidget(button)
            self.buttons[note] = button
        self.clear_button = QPushButton("Löschen")
        self.clear_button.setToolTip("Nur diese Note löschen")
        self.clear_button.clicked.connect(lambda: self.setCurrentIndex(0))
        row.addWidget(self.clear_button)

    def currentIndex(self):
        return self._index

    def setCurrentIndex(self, index):
        index = int(index)
        if not 0 <= index <= 5:
            raise ValueError("Note muss zwischen 0 und 5 liegen")
        changed = index != self._index
        self._index = index
        for note, button in self.buttons.items():
            button.setChecked(note == index)
        if changed:
            self.currentIndexChanged.emit(index)


class HearingTimeline(QWidget):
    """Schematische Zeitaufteilung aus dem Plan, keine gemessene Wellenform."""

    sections = ("A", "Anfang", "Mitte", "Ende", "B")

    def __init__(self, spec, parent=None):
        super().__init__(parent)
        self.durations = ()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        if not spec:
            row.addWidget(QLabel("Zeitaufteilung nicht verfügbar"))
            return
        def field(name):
            return float(spec[name] if isinstance(spec, dict) else getattr(spec, name))
        try:
            pre = min(max(0.0, field("mix_out_sec")), max(0.0, field("pre_roll_sec")))
            fade = field("crossfade_sec")
            post = max(0.0, field("post_roll_sec"))
        except (AttributeError, KeyError, TypeError, ValueError):
            row.addWidget(QLabel("Zeitaufteilung nicht verfügbar"))
            return
        self.durations = (pre, fade / 3, fade / 3, fade / 3, post)
        colors = ("accent_secondary", "accent_success", "accent_warning", "accent_danger", "accent_primary")
        for section, duration, color in zip(self.sections, self.durations, colors):
            label = QLabel(section)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumHeight(28)
            label.setToolTip(f"{section}: {duration:.2f} s · Zeitaufteilung aus Übergangsplan")
            label.setStyleSheet(f"background: {COLORS[color]}; color: {COLORS['bg_main']}; border-radius: 3px;")
            row.addWidget(label, max(1, int(round(duration * 1000))))
        self.setToolTip("Zeitaufteilung aus Übergangsplan: A vor der Blende, drei gleiche Blendenabschnitte, B nach der Blende.")


class HearingPrepareDialog(QDialog):
    """Alle fachlich wirksamen Producer-Optionen ohne CLI-Eingabe."""

    def __init__(self, parent=None, *, folder=""):
        super().__init__(parent)
        from tools import rate_transitions as rate
        from hpg_core.genres import CANONICAL_GENRES

        self.setWindowTitle("Hörtest vorbereiten – Originaldateien nur lesen")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.mode_box = QComboBox()
        self.mode_box.addItems(["Einzel", "Kandidaten", "Dreinoten-Pilot", "Dramaturgie"])
        form.addRow("Satztyp", self.mode_box)
        self.folder_edit = QLineEdit(str(folder or ""))
        self.folder_edit.setToolTip("Nur diesen Musikordner verwenden. Fehlende Analyse wird mit der vorhandenen Analyse gestartet. Originaldateien bleiben am Quellort.")
        source_button = QPushButton("Musikordner wählen")
        source_button.setToolTip("Einen Musikordner wählen; Analyse-Snapshot und Satzordner werden automatisch privat angelegt.")
        source_button.clicked.connect(self._add_source_root)
        form.addRow("Original-Musikordner (nur lesen)", self.folder_edit)
        form.addRow("", source_button)
        def integer(low, high, value):
            box = QSpinBox()
            box.setRange(low, high)
            box.setValue(value)
            return box
        self.count_box = integer(1, rate.MAX_ANZAHL, 20)
        self.bpm_box = QDoubleSpinBox()
        self.bpm_box.setRange(0.01, rate.PAAR_BPM_MAX)
        self.bpm_box.setDecimals(2)
        self.bpm_box.setValue(rate.STANDARD_BPM_TOLERANZ)
        self.energy_box = QComboBox()
        self.energy_box.addItems(["auto", "up", "down", "maintain"])
        self.harmonic_box = integer(1, 10, 7)
        self.experimental_box = QCheckBox("Experimentelle Harmonie-Beziehungen erlauben")
        self.experimental_box.setChecked(True)
        self.seed_box = integer(-2147483647, 2147483647, rate.STANDARD_SEED)
        self.genre_box = QComboBox()
        self.genre_box.addItems(["Alle", *CANONICAL_GENRES])
        self.versions_box = integer(1, 5, rate.STANDARD_MAX_VERSIONEN_PRO_PAAR)
        self.tracks_once_box = QCheckBox("Jeden Track im Durchgang höchstens einmal")
        self.profile_edit = QLineEdit()
        self.profile_browse = QPushButton("Datei wählen")
        self.profile_browse.clicked.connect(self._choose_selection_profile)
        profile_row = QWidget()
        profile_layout = QHBoxLayout(profile_row)
        profile_layout.setContentsMargins(0, 0, 0, 0)
        profile_layout.addWidget(self.profile_edit)
        profile_layout.addWidget(self.profile_browse)
        self.workers_box = integer(1, 4, 1)
        self.transition_box = QComboBox()
        self.transition_box.addItems(["kontrolliert", "produktion"])
        self.sequence_tracks_box = integer(rate.MIN_SEQUENZ_TRACKS, rate.MAX_ANZAHL, rate.STANDARD_SEQUENZ_TRACKS)
        self.transitions_box = integer(rate.MIN_DRAMATURGIE_UEBERGAENGE, rate.MAX_ANZAHL, rate.STANDARD_UEBERGAENGE_PRO_VARIANTE)
        advanced = QWidget()
        advanced_form = QFormLayout(advanced)
        self.advanced_button = QPushButton("Erweiterte Optionen")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolTip("Zusätzliche Auswahlparameter anzeigen. Werte gelten nur für den jeweils aktivierten Satztyp.")
        self.advanced_button.toggled.connect(advanced.setVisible)
        advanced.setVisible(False)
        form.addRow(self.advanced_button)
        form.addRow(advanced)
        tips = (
            "Der Satz wird nur veröffentlicht, wenn die gewählte Zahl gültiger Übergangspaare vollständig erreicht wird.",
            "Maximal erlaubter Tempoabstand für die Paar-Auswahl.",
            "Gewünschter Energieverlauf; auto verwendet die Producer-Vorgabe.",
            "Strenge der harmonischen Auswahl für Kandidaten (1 bis 10).",
            "Zusätzliche experimentelle harmonische Beziehungen zulassen.",
            "Reproduzierbare Zufallsauswahl bei gleichen Eingaben.",
            "Paar-Auswahl auf das gewählte Genre beschränken; Alle deaktiviert den Filter.",
            "Höchstens fünf bewertbare Varianten pro Paar.",
            "Jeden Track höchstens einmal im Durchgang auswählen.",
            "Optionales Auswahlprofil für Kandidaten; leer verwendet die Producer-Vorgabe.",
            "Anzahl paralleler Suchprozesse für Kandidaten (1 bis 4).",
            "Kontrollierte Übergänge oder Übergangstypen aus der Produktionslogik.",
            "Anzahl Tracks im Dramaturgie-Pool.",
            "Anzahl Übergänge je Dramaturgie-Variante.",
        )
        for index, (label, widget) in enumerate((
            ("Anzahl Übergangspaare", self.count_box), ("BPM-Toleranz", self.bpm_box),
            ("Energie-Richtung", self.energy_box), ("Harmonie-Strenge", self.harmonic_box),
            ("Experimentell", self.experimental_box), ("Zufallsseed", self.seed_box),
            ("Nur gleiche Genres", self.genre_box), ("Versionen pro Paar", self.versions_box),
            ("Track-Auswahl", self.tracks_once_box), ("Auswahlprofil (optional)", profile_row),
            ("Suchprozesse", self.workers_box), ("Übergangstyp-Modus", self.transition_box),
            ("Tracks im Dramaturgie-Pool", self.sequence_tracks_box),
            ("Übergänge pro Dramaturgie-Variante", self.transitions_box),
        )):
            widget.setToolTip(tips[index])
            advanced_form.addRow(label, widget)
        self.mode_box.setToolTip(
            "Einzel: eine Note, keine Gewichtsübernahme.\n"
            "Kandidaten: Variantenvergleich.\n"
            "Dreinoten: drei Dimensionen. Die Auswertung braucht mindestens 30 unabhängige "
            "Trackpaare und fünf Prüfgruppen.\n"
            "Dramaturgie: Sequenzbewertung der größten Musikrichtung, keine Gewichtsübernahme."
        )
        form_widget = QWidget()
        form_widget.setLayout(form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(form_widget)
        layout.addWidget(scroll)
        self.resize(740, 760)
        layout.addWidget(QLabel("Nur Metadaten speichern. Übergänge bei Bedarf anhören. Vorbereitung ist kein Render-/Audit-Nachweis."))
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept_config)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.mode_box.currentIndexChanged.connect(self._mode_changed)
        self.mode_box.setCurrentIndex(1)
        self._mode_changed()

    def _add_source_root(self):
        path = QFileDialog.getExistingDirectory(self, "Original-Musikordner zum Lesen freigeben", self.folder_edit.text())
        if path:
            self.folder_edit.setText(path)

    def _choose_selection_profile(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Auswahlprofil wählen", self.profile_edit.text(), "JSON-Dateien (*.json)"
        )
        if path:
            self.profile_edit.setText(path)

    def _mode_changed(self, _index=None):
        candidate = self.mode_box.currentIndex() in (1, 2)
        dramaturgy = self.mode_box.currentIndex() == 3
        for widget in (self.count_box, self.seed_box, self.energy_box, self.genre_box):
            widget.setEnabled(not dramaturgy)
        for widget in (self.harmonic_box, self.experimental_box, self.versions_box, self.tracks_once_box,
                       self.profile_edit, self.profile_browse, self.workers_box, self.transition_box):
            widget.setEnabled(candidate)
        self.sequence_tracks_box.setEnabled(dramaturgy)
        self.transitions_box.setEnabled(dramaturgy)

    def values(self):
        index = self.mode_box.currentIndex()
        mode = ("einzel", "kandidaten", "kandidaten", "dramaturgie")[index]
        values = {"mode": mode, "bpm_tolerance": self.bpm_box.value()}
        if mode != "dramaturgie":
            values.update(count=self.count_box.value(), seed=self.seed_box.value(), energy_direction=None if self.energy_box.currentText() == "auto" else self.energy_box.currentText(), only_genre=None if self.genre_box.currentIndex() == 0 else self.genre_box.currentText())
        if mode == "kandidaten":
            values.update(harmonic_strictness=self.harmonic_box.value(), allow_experimental=self.experimental_box.isChecked(), max_versions_per_pair=self.versions_box.value(), three_notes=index == 2, tracks_once=self.tracks_once_box.isChecked(), selection_profile=self.profile_edit.text().strip() or None, workers=self.workers_box.value(), transition_type_mode=self.transition_box.currentText())
        else:
            values["three_notes"] = False
        if mode == "dramaturgie":
            values.update(sequence_tracks=self.sequence_tracks_box.value(), transitions_per_variant=self.transitions_box.value())
        return values

    def _accept_config(self):
        try:
            from hpg_core.hearing_managed import managed_config
            values = self.values()
            if values.get("selection_profile"):
                from tools.rate_transitions import lade_auswahlprofil
                values["selection_profile"] = Path(values["selection_profile"])
                lade_auswahlprofil(values["selection_profile"])
            if values.get("energy_direction") is None:
                values["energy_direction"] = "auto"
            if not self.folder_edit.text().strip():
                raise ValueError("Einen Original-Musikordner wählen")
            self.config = managed_config(self.folder_edit.text().strip(), **values)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.error_label.setText(str(exc))
            return
        self.accept()


class HearingRatingDialog(QDialog):
    """Speichert jede Eingabe durch den gemeinsamen Bewertungsservice."""

    def __init__(self, session, save, parent=None, *, read_only=False,
                 analysis_origin="unknown"):
        super().__init__(parent)
        if session.get("mode") not in {"einzel", "kandidaten", "dreinoten", "dramaturgie"}:
            raise ValueError("Unbekannter Bewertungsmodus")
        if not session.get("groups") or any(not group.get("clips") for group in session["groups"]):
            raise ValueError("Keine bewertbaren Hörproben")
        self.session = session
        self.save = save
        self.read_only = bool(read_only)
        if analysis_origin not in {"fresh", "cache", "mixed", "unknown"}:
            analysis_origin = "unknown"
        self.analysis_origin = analysis_origin
        self.pair_index = self.clip_index = 0
        self._loading = False
        self._audio_worker = None
        self._source_check_worker = None
        self._pending_source_action = None
        self._sequence_advance_pending = False
        self._render_generation = 0
        self._audio_generation = None
        self._audio_buffer = None
        self._pending_render = False
        self._closing_result = None
        self.closing_rating_error = ""
        self._current_render_ready = False
        self._rendered_clips = set()
        self._failed_file_clips = set()
        self.rating_boxes = {}
        self.sequence_boxes = {}
        self.variant_cards = []
        self._cards_pair_index = None
        self._cards_generation = 0
        self._player_duration = 0
        self.setWindowTitle("Hörtest – in der App bewerten")
        self.resize(1100, 700)
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.player.setAudioOutput(self.audio_output)
        self.player.errorOccurred.connect(self._playback_error)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.durationChanged.connect(self._update_player_duration)
        self.player.positionChanged.connect(self._update_player_position)
        self.player.playbackStateChanged.connect(self._update_playback_state)
        self.finished.connect(self._stop_player)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Verdeckte Bewertung. Strukturprüfung ist keine Audit-Prüfung."))
        origin_label = {
            "fresh": "frisch analysiert", "cache": "Cache",
            "mixed": "gemischt", "unknown": "unbekannt",
        }[self.analysis_origin]
        layout.addWidget(QLabel(f"Analyseherkunft der Trackdaten: {origin_label}."))
        self.pair_label = QLabel()
        self.clip_label = QLabel()
        self.progress_label = QLabel()
        layout.addWidget(self.pair_label)
        layout.addWidget(self.clip_label)
        layout.addWidget(self.progress_label)
        row = QHBoxLayout()
        self.previous_clip_button = QPushButton("Vorherige Variante")
        self.next_clip_button = QPushButton("Nächste Variante")
        for button in (self.previous_clip_button, self.next_clip_button):
            row.addWidget(button)
        layout.addLayout(row)
        mode = session["mode"]
        self._dimensions = ("bewertung",) if mode == "einzel" else (
            ("note",) if mode == "kandidaten" else
            ("track_note", "technik_note", "gesamt_note")
        )
        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        layout.addWidget(self.cards_scroll, 1)
        if mode in {"kandidaten", "dreinoten"}:
            choices = QHBoxLayout()
            self.no_best_button = QPushButton("Keine beste Variante")
            self.no_best_button.clicked.connect(lambda: self._choose(False))
            choices.addWidget(self.no_best_button)
            layout.addLayout(choices)
            self.choice_label = QLabel()
            layout.addWidget(self.choice_label)
        if mode == "dramaturgie":
            sequence_form = QFormLayout()
            for dimension in ("dramaturgie_gesamt", "energieverlauf", "peak_platzierung", "kohaerenz"):
                box = self._note_box()
                self.sequence_boxes[dimension] = box
                sequence_form.addRow(NOTE_LABELS[dimension], box)
                box.currentIndexChanged.connect(lambda index, name=dimension: self._rate(name, index, sequence=True))
            layout.addWidget(QLabel("Bewertung der gesamten Sequenz"))
            layout.addLayout(sequence_form)
            self.sequence_play_button = QPushButton("Sequenz ab hier abspielen")
            self.sequence_play_button.clicked.connect(self._play_sequence)
            layout.addWidget(self.sequence_play_button)
        self._sequence_playing = False
        pair_row = QHBoxLayout()
        self.previous_pair_button = QPushButton("Vorheriges Paar / Sequenz")
        self.next_pair_button = QPushButton("Nächstes Paar / Sequenz")
        pair_row.addWidget(self.previous_pair_button)
        pair_row.addWidget(self.next_pair_button)
        layout.addLayout(pair_row)
        self.status_label = QLabel("Vorhandene Noten geladen. Änderungen werden sofort gespeichert.")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.previous_clip_button.clicked.connect(lambda: self._move_clip(-1))
        self.next_clip_button.clicked.connect(lambda: self._move_clip(1))
        self.previous_pair_button.clicked.connect(lambda: self._move_pair(-1))
        self.next_pair_button.clicked.connect(lambda: self._move_pair(1))
        self._show_clip()

    @staticmethod
    def _note_box():
        return NoteScale()

    def _ensure_cards(self):
        if self._cards_pair_index != self.pair_index:
            old = self.cards_scroll.takeWidget()
            if old is not None:
                old.deleteLater()
            self.variant_cards = []
            self._cards_generation += 1
            card_token = self._cards_generation
            container = QWidget()
            grid = QGridLayout(container)
            pair = self.pair_index
            for index, clip in enumerate(self._group()["clips"]):
                card = QFrame()
                card.setObjectName("hearingVariantCard")
                column = QVBoxLayout(card)
                card.title_label = QLabel(f"Variante {index + 1}")
                column.addWidget(card.title_label)
                card.play_button = QPushButton("Abspielen / Pause")
                card.play_button.clicked.connect(lambda _checked=False, p=pair, c=index, t=card_token: self._card_play(p, c, t))
                column.addWidget(card.play_button)
                card.position_label = QLabel("0:00 / —")
                column.addWidget(card.position_label)
                card.position_slider = QSlider(Qt.Orientation.Horizontal)
                card.seek_slider = card.position_slider
                card.position_slider.setRange(0, 0)
                card.position_slider.setEnabled(False)
                card.position_slider.sliderMoved.connect(lambda position, p=pair, c=index, t=card_token: self._card_seek(p, c, position, t))
                column.addWidget(card.position_slider)
                card.timeline = HearingTimeline(clip.get("spec"))
                column.addWidget(card.timeline)
                column.addWidget(QLabel("1 = geht gar nicht · 5 = sehr gut"))
                card.rating_boxes = {}
                for dimension in self._dimensions:
                    column.addWidget(QLabel(NOTE_LABELS[dimension]))
                    box = self._note_box()
                    card.rating_boxes[dimension] = box
                    box.currentIndexChanged.connect(lambda value, p=pair, c=index, name=dimension, t=card_token: self._card_rate(p, c, name, value, t))
                    column.addWidget(box)
                if self.session["mode"] in {"kandidaten", "dreinoten"}:
                    card.best_button = QPushButton("Diese Variante ist die beste")
                    card.best_button.clicked.connect(lambda _checked=False, p=pair, c=index, t=card_token: self._card_choose(p, c, t))
                    column.addWidget(card.best_button)
                card.choice_label = QLabel()
                column.addWidget(card.choice_label)
                column.addStretch()
                grid.addWidget(card, index // 2, index % 2)
                self.variant_cards.append(card)
            self.cards_scroll.setWidget(container)
            self._cards_pair_index = pair
        active = self.variant_cards[self.clip_index]
        self.rating_boxes = active.rating_boxes
        self.play_button = active.play_button
        if hasattr(active, "best_button"):
            self.best_button = active.best_button

    def _card_play(self, pair, clip, card_token=None):
        if (pair != self.pair_index or self._closing_result is not None
                or card_token is not None and card_token != self._cards_generation):
            return
        if self._source_check_worker is not None:
            self._discard_sequence_advance()
            if clip == self.clip_index:
                # Der Knopf ist waehrend der Pruefung aktiv: Er haelt Clip und Sequenz an.
                self._sequence_playing = False
                self.player.pause()
            return
        if clip != self.clip_index:
            self._sequence_playing = False
            self.clip_index = clip
            self._show_clip()
        self._toggle_playback()

    def _card_rate(self, pair, clip, dimension, index, card_token=None):
        if card_token is not None and card_token != self._cards_generation:
            return
        if pair != self.pair_index or clip != self.clip_index:
            self._refresh_ratings()
            return
        self._rate(dimension, index)

    def _card_choose(self, pair, clip, card_token=None):
        if pair == self.pair_index and clip == self.clip_index and (card_token is None or card_token == self._cards_generation):
            self._choose(True)

    def _card_seek(self, pair, clip, position, card_token=None):
        if pair == self.pair_index and clip == self.clip_index and (card_token is None or card_token == self._cards_generation) and self._rating_allowed() and self._player_duration > 0:
            self.player.setPosition(max(0, min(int(position), self._player_duration)))

    @staticmethod
    def _time_label(milliseconds):
        seconds = max(0, int(milliseconds) // 1000)
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _update_player_duration(self, duration):
        self._player_duration = max(0, int(duration))
        if not self.variant_cards:
            return
        card = self.variant_cards[self.clip_index]
        card.position_slider.setRange(0, self._player_duration)
        card.position_slider.setEnabled(self._player_duration > 0 and self._rating_allowed())
        self._update_player_position(self.player.position())

    def _update_player_position(self, position):
        if not self.variant_cards:
            return
        card = self.variant_cards[self.clip_index]
        if (self._clip_key() in self._failed_file_clips and position > 0
                and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                and self.player.error() == QMediaPlayer.Error.NoError):
            self._failed_file_clips.remove(self._clip_key())
            self._refresh_ratings()
            self.status_label.setText("Wiedergabe fortgesetzt.")
        if not card.position_slider.isSliderDown():
            card.position_slider.setValue(int(position))
        card.position_label.setText(f"{self._time_label(position)} / {self._time_label(self._player_duration)}")

    def _update_playback_state(self, state):
        if not self.variant_cards:
            return
        for index, card in enumerate(self.variant_cards):
            card.play_button.setText("Pause" if index == self.clip_index and state == QMediaPlayer.PlaybackState.PlayingState else "Abspielen")

    def _playback_error(self, _error, message):
        # Ein positives Ergebnis der laufenden Quellenprüfung darf eine
        # inzwischen nicht mehr beurteilbare Variante nicht nachträglich bewerten.
        self._pending_source_action = None
        self._sequence_advance_pending = False
        self._sequence_playing = False
        self._current_render_ready = False
        self._rendered_clips.discard(self._clip_key())
        self._player_duration = 0
        if self._clip().get("spec") or self._clip().get("audio_bytes"):
            release_player_source(self.player)
            self._release_audio_buffer()
        else:
            self._failed_file_clips.add(self._clip_key())
        self._refresh_ratings()
        self.status_label.setText(
            f"Audio nicht abspielbar: {message}. Keine neue Bewertung möglich; vorhandene Noten bleiben unverändert."
        )

    def _release_audio_buffer(self):
        buffer, self._audio_buffer = self._audio_buffer, None
        if buffer is not None:
            buffer.close()
            buffer.deleteLater()

    def _group(self):
        return self.session["groups"][self.pair_index]

    def _clip(self):
        return self._group()["clips"][self.clip_index]

    def _clip_key(self):
        return self.pair_index, self.clip_index

    def _rating_allowed(self):
        return (self._source_check_worker is None
                and self._clip_key() not in self._failed_file_clips
                and (not (self._clip().get("spec") or self._clip().get("audio_bytes"))
                     or self._current_render_ready))

    def _check_sources_before_rating(self, clips, action):
        """Prueft grosse Originaldateien vor dem Rating in einem Worker."""
        sources = {
            (source["path"], source["size_bytes"], source["sha256"], source.get("root")): source
            for clip in clips
            for source in clip.get("sources", ())
        }
        if not sources:
            action()
            return True
        if self._source_check_worker is not None:
            return False
        from .hearing_jobs import HearingSourceCheckWorker
        worker = HearingSourceCheckWorker(tuple(sources.values()), parent=self)
        self._source_check_worker = worker
        self._pending_source_action = (self._clip_key(), action)
        try:
            worker.completed.connect(
                lambda result, source=worker: self._source_check_done(source, result)
            )
            worker.finished.connect(
                lambda source=worker: self._source_check_finished(source)
            )
            self.status_label.setText("Prüfe Originaldateien im Hintergrund vor dem Speichern …")
            self._refresh_ratings()
            worker.start()
        except Exception as exc:
            self._pending_source_action = None
            self._source_check_finished(worker)
            self.status_label.setText(f"Quellenprüfung konnte nicht starten: {exc}")
        return False

    def _source_check_done(self, worker, result):
        if worker is not self._source_check_worker:
            return
        pending, self._pending_source_action = self._pending_source_action, None
        if not result.get("ok"):
            for index in range(len(self._group()["clips"])):
                self._rendered_clips.discard((self.pair_index, index))
            self._current_render_ready = False
            # Auch beim erneuten Abspielen muss die Quelle neu geprüft werden.
            self._pending_render = False
            self._player_duration = 0
            self._stop_player()
            self._refresh_ratings()
            self.status_label.setText(
                f"Originalquelle seit dem Rendern geändert; Bewertung verworfen: "
                f"{result.get('output', 'Prüfung fehlgeschlagen')}"
            )
            if self._closing_result is not None and pending is not None:
                self.closing_rating_error = self.status_label.text()
            return
        if pending is None:
            return
        if pending[0] != self._clip_key():
            self.status_label.setText("Auswahl während der Quellenprüfung geändert; Bewertung nicht gespeichert.")
            return
        pending[1]()

    def _source_check_finished(self, worker):
        if worker is not self._source_check_worker:
            return
        self._source_check_worker = None
        worker.deleteLater()
        if self._closing_result is not None:
            self._finish_closing()
            return
        self._refresh_ratings()
        if self._sequence_advance_pending:
            self._advance_sequence()

    def _group_rendered(self):
        return all(
            (self.pair_index, index) not in self._failed_file_clips
            and (not (clip.get("spec") or clip.get("audio_bytes"))
                 or (self.pair_index, index) in self._rendered_clips)
            for index, clip in enumerate(self._group()["clips"])
        )

    def _show_clip(self):
        self._render_generation += 1
        self._sequence_advance_pending = False
        self._current_render_ready = False
        self._player_duration = 0
        release_player_source(self.player)
        self._release_audio_buffer()
        if self._audio_worker is not None:
            self._audio_worker.request_cancel()
            self.status_label.clear()
        self._pending_render = False
        self._ensure_cards()
        path = self._clip().get("path")
        audio = self._clip().get("audio_bytes")
        if audio:
            self._current_render_ready = self._install_audio_buffer(audio)
            if self._current_render_ready:
                self._rendered_clips.add(self._clip_key())
        else:
            self.player.setSource(QUrl.fromLocalFile(str(path)) if path and not self._clip().get("spec") else QUrl())
        self.play_button.setEnabled(bool(path) or bool(audio) or bool(self._clip().get("spec")))
        self._refresh_ratings()

    def _refresh_ratings(self):
        """Noten aktualisieren, ohne laufende Wiedergabe zu unterbrechen."""
        self._loading = True
        try:
            kind = "Sequenz" if self.session["mode"] == "dramaturgie" else "Paar"
            self.pair_label.setText(f"{kind} {self.pair_index + 1}/{len(self.session['groups'])}")
            self.clip_label.setText(f"Variante {self.clip_index + 1}/{len(self._group()['clips'])}")
            for index, card in enumerate(self.variant_cards):
                clip = self._group()["clips"][index]
                active = index == self.clip_index
                border = COLORS["border_active"] if active else COLORS["border"]
                card.setStyleSheet(f"QFrame#hearingVariantCard {{ background: {COLORS['bg_card']}; border: 1px solid {border}; border-radius: 8px; }}")
                card.title_label.setText(f"Variante {index + 1}" + (" · aktiv" if active else ""))
                for name, box in card.rating_boxes.items():
                    box.setCurrentIndex(int(clip["ratings"].get(name) or 0))
                    box.setEnabled(active and not self.read_only and self._rating_allowed())
                card.play_button.setEnabled(bool(clip.get("path")) or bool(clip.get("spec"))
                                            or bool(clip.get("audio_bytes")))
                if not active:
                    card.position_slider.setEnabled(False)
                    card.position_slider.setRange(0, 0)
                    card.position_label.setText("0:00 / —")
                else:
                    card.position_slider.setEnabled(self._player_duration > 0 and self._rating_allowed())
                card.choice_label.setText("Als beste gewählt" if clip.get("gewaehlt") == "1" else "")
                if hasattr(card, "best_button"):
                    card.best_button.setEnabled(active and not self.read_only and self._rating_allowed() and self._group_rendered() and
                        (self.session["mode"] == "dreinoten" or int(clip["ratings"].get("note") or 0) >= 2))
            clips = [clip for group in self.session["groups"] for clip in group["clips"]]
            complete = sum(all(clip["ratings"].get(name) for name in self._dimensions) for clip in clips)
            self.progress_label.setText(f"Bewertet: {complete}/{len(clips)} Varianten vollständig")
            checking_sources = self._source_check_worker is not None
            for button in (
                self.previous_clip_button, self.next_clip_button,
                self.previous_pair_button, self.next_pair_button,
            ):
                button.setEnabled(not checking_sources)
            self._update_playback_state(self.player.playbackState())
            for name, box in self.sequence_boxes.items():
                box.setCurrentIndex(int(self._group()["ratings"].get(name) or 0))
                box.setEnabled(
                    not self.read_only and self._source_check_worker is None
                    and self._group_rendered()
                )
            if hasattr(self, "choice_label"):
                chosen = self._clip().get("gewaehlt", "")
                self.choice_label.setText("Als beste gewählt" if chosen == "1" else (
                    "Keine beste Variante gewählt" if all(c.get("gewaehlt") == "0" for c in self._group()["clips"]) else "Diese Variante ist nicht als beste gewählt"
                ))
                self.best_button.setEnabled(
                    not self.read_only and self._rating_allowed() and self._group_rendered() and
                    (self.session["mode"] == "dreinoten" or int(self._clip()["ratings"].get("note") or 0) >= 2)
                )
                self.no_best_button.setEnabled(not self.read_only and self._rating_allowed() and self._group_rendered())
        finally:
            self._loading = False

    def _persist(self, route, payload):
        try:
            self.save(route, payload)
        except (OSError, ValueError, RuntimeError, csv.Error) as exc:
            self.status_label.setText(f"Nicht gespeichert: {exc}")
            if self._closing_result is not None:
                self.closing_rating_error = self.status_label.text()
            self._discard_sequence_advance()
            self._refresh_ratings()
            return False
        self.status_label.setText("Bewertung gespeichert.")
        return True

    def _rate(self, dimension, index, sequence=False):
        if self._loading:
            return
        if self.read_only:
            self._refresh_ratings()
            return
        if not (self._group_rendered() if sequence else self._rating_allowed()):
            self.status_label.setText("Erst nach erfolgreichem Rendern bewerten. Vorhandene Noten bleiben unverändert.")
            self._refresh_ratings()
            return
        clips_to_check = self._group()["clips"] if sequence else (self._clip(),)
        note = index if index else None
        clip, group = self._clip(), self._group()
        if sequence:
            route, payload = "/dramaturgie-note", {"variant_id": group["id"], "dimension": dimension, "note": note}
        elif self.session["mode"] == "dramaturgie":
            route, payload = "/transition-note", {"transition_id": clip["pair_id"], "dimension": dimension, "note": note}
        else:
            route, payload = "/note", {"pair_id": clip["pair_id"], "note": note}
            if self.session["mode"] != "einzel":
                payload.update(clip_id=clip["clip_id"], dimension=dimension)
        def save_rating():
            if self._persist(route, payload):
                target = group["ratings"] if sequence else clip["ratings"]
                target[dimension] = str(note) if note is not None else ""
                if dimension == "note" and note in (None, 1) and clip.get("gewaehlt") == "1":
                    clip["gewaehlt"] = ""
                self._refresh_ratings()

        self._check_sources_before_rating(clips_to_check, save_rating)

    def _choose(self, best):
        if self.read_only:
            self._refresh_ratings()
            return
        if not self._rating_allowed() or not self._group_rendered():
            self.status_label.setText("Bestwahl erst nach erfolgreichem Rendern aller Varianten möglich.")
            self._refresh_ratings()
            return
        payload = {"pair_id": self._clip()["pair_id"], "clip_id": self._clip()["clip_id"] if best else ""}
        group = self._group()
        selected_clip = self._clip()

        def save_choice():
            if self._persist("/bester", payload):
                for clip in group["clips"]:
                    clip["gewaehlt"] = ("1" if clip is selected_clip else "") if best else "0"
                self._refresh_ratings()

        self._check_sources_before_rating(group["clips"], save_choice)

    def _move_clip(self, step):
        if self._source_check_worker is not None:
            self._discard_sequence_advance()
            return
        self._sequence_playing = False
        self.clip_index = (self.clip_index + step) % len(self._group()["clips"])
        self._show_clip()

    def _move_pair(self, step):
        if self._source_check_worker is not None:
            self._discard_sequence_advance()
            return
        self._sequence_playing = False
        self.pair_index = (self.pair_index + step) % len(self.session["groups"])
        self.clip_index = 0
        self._show_clip()

    def _toggle_playback(self):
        self._sequence_playing = False
        if self._clip().get("audio_bytes") and self._audio_buffer is None:
            self._show_clip()
            if self._audio_buffer is None:
                return
        if self._clip().get("spec") and self._audio_buffer is None:
            self._start_render()
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _play_sequence(self):
        self._sequence_advance_pending = False
        self._sequence_playing = True
        if self._clip().get("audio_bytes") and self._audio_buffer is None:
            self._show_clip()
            if self._audio_buffer is None:
                self._sequence_playing = False
                return
        if self._clip().get("spec") and self._audio_buffer is None:
            self._start_render()
        else:
            self.player.play()

    def _media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._sequence_playing:
            if self.clip_index + 1 >= len(self._group()["clips"]):
                self._sequence_playing = False
                self.status_label.setText("Sequenz vollständig abgespielt.")
            elif self._source_check_worker is not None:
                # Ein Wechsel jetzt wuerde die noch ungespeicherte Note verwerfen.
                self._sequence_advance_pending = True
            else:
                self._advance_sequence()

    def _advance_sequence(self):
        self.clip_index += 1
        self._show_clip()
        if self._clip().get("spec") and not self._clip().get("audio_bytes"):
            self._start_render()
        else:
            self.player.play()

    def _discard_sequence_advance(self):
        """Beendet die Sequenz, falls ihr Wechsel auf die Quellenprüfung wartet."""
        if self._sequence_advance_pending:
            self._sequence_advance_pending = False
            self._sequence_playing = False

    def _stop_player(self, _result=None):
        self._render_generation += 1
        self._sequence_advance_pending = False
        self._sequence_playing = False
        release_player_source(self.player)
        self._release_audio_buffer()

    def _start_render(self):
        if self._closing_result is not None:
            return
        if self._audio_worker is not None:
            if self._audio_generation == self._render_generation:
                return
            self._pending_render = True
            return
        from hpg_core.hearing_playback import HearingAudioWorker

        clip = self._clip()
        self._current_render_ready = False
        self._rendered_clips.discard(self._clip_key())
        self._refresh_ratings()
        source = HearingAudioWorker(clip["spec"], clip.get("sources", ()), parent=self)
        self._audio_worker = source
        self._render_generation += 1
        token = self._render_generation
        self._audio_generation = token
        self.status_label.setText("Übergang wird bei Bedarf im Speicher gerendert …")
        try:
            source.audio_ready.connect(lambda data, worker=source, key=token: self._render_ready(data, worker, key))
            source.audio_error.connect(lambda error, worker=source, key=token: self._render_error(error, worker, key))
            source.finished.connect(lambda worker=source: self._render_finished(worker))
            source.start()
        except Exception as exc:
            self._sequence_playing = False
            self._render_error(f"Start fehlgeschlagen: {exc}", source, token)
            self._render_finished(source)

    def _install_audio_buffer(self, data):
        """Uebernimmt fertiges Audio ohne temporaere Datei oder erneutes Rendern."""
        buffer = QBuffer(self)
        buffer.setData(data)
        if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
            buffer.deleteLater()
            self.status_label.setText("RAM-Audiopuffer konnte nicht geöffnet werden")
            return False
        self._audio_buffer = buffer
        self.player.setSourceDevice(self._audio_buffer, QUrl("memory:preview.wav"))
        # Auch ein synchroner Playerfehler darf den Status nicht wieder freigeben.
        return self._audio_buffer is buffer

    def _render_ready(self, data, worker, token):
        if worker is not self._audio_worker or token != self._render_generation or self._closing_result is not None:
            return
        if not self._install_audio_buffer(data):
            self._render_error("RAM-Audiopuffer konnte nicht geöffnet werden", worker, token)
            return
        self._current_render_ready = True
        self._rendered_clips.add(self._clip_key())
        self._refresh_ratings()
        self.player.play()
        self.status_label.setText("Übergang bereit. Nur im Speicher; kein Audit-Nachweis.")

    def _render_error(self, error, worker, token):
        if worker is self._audio_worker and token == self._render_generation and self._closing_result is None:
            self._current_render_ready = False
            self._rendered_clips.discard(self._clip_key())
            release_player_source(self.player)
            self._release_audio_buffer()
            self._refresh_ratings()
            self.status_label.setText(
                f"Übergang nicht abspielbar: {error}. Keine neue Bewertung möglich; vorhandene Noten bleiben unverändert."
            )

    def _render_finished(self, worker):
        if worker is not self._audio_worker:
            return
        self._audio_worker = None
        worker.deleteLater()
        if self._closing_result is not None:
            self._finish_closing()
        elif self._pending_render:
            self._pending_render = False
            self._start_render()

    def done(self, result):
        self._current_render_ready = False
        self._rendered_clips.clear()
        if self._source_check_worker is None and self._audio_worker is None:
            super().done(result)
            return
        self._closing_result = result
        self._pending_render = False
        self._stop_player()
        if self._audio_worker is not None:
            self._audio_worker.request_cancel()
            self.status_label.setText("Beende eigenen Renderprozess …")
        # Eine bereits abgegebene Bewertung braucht noch das Prüfergebnis.
        if self._source_check_worker is not None and self._pending_source_action is None:
            self._source_check_worker.requestInterruption()
            self.status_label.setText("Beende Quellenprüfung …")

    def _finish_closing(self):
        """Nach jedem Threadende: erst der letzte beendete Worker schließt."""
        if self._source_check_worker is None and self._audio_worker is None:
            super().done(self._closing_result)

    def closeEvent(self, event):
        if (self._audio_worker is not None
                or self._source_check_worker is not None):
            self.done(QDialog.DialogCode.Rejected)
            event.ignore()
            return
        self._stop_player()
        super().closeEvent(event)


class HearingSetBrowserDialog(QDialog):
    """Fortschritt ist keine Quellen-/Auditpruefung; Oeffnen validiert separat."""

    def __init__(self, summaries, parent=None):
        super().__init__(parent)
        self.summaries = tuple(summaries)
        self.selected_path = None
        self.setWindowTitle("Hörtest-Sätze – Fortschritt / Fortsetzen")
        self.resize(950, 480)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Gewählter Ordner, direkte Unterordner und verwaltete Sätze. Kein Quellen- oder Auditnachweis.\nÖffnen prüft den gewählten Satz vollständig im Hintergrund."))
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Sätze nach Ordner, Typ, Fortschritt, Status oder Fehler suchen")
        self.search_edit.setClearButtonEnabled(True)
        layout.addWidget(self.search_edit)
        self.table = QTableWidget(len(self.summaries), 5)
        self.table.setHorizontalHeaderLabels(["Ordner", "Typ", "Bewertungen", "Status", "Fehler"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for i, summary in enumerate(self.summaries):
            values = (str(summary.path), summary.type, f"{summary.rated}/{summary.total}", summary.status, " | ".join(summary.errors))
            for j, value in enumerate(values):
                self.table.setItem(i, j, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        self.open_button = buttons.button(QDialogButtonBox.StandardButton.Open)
        self.open_button.setEnabled(False)
        self.search_edit.textChanged.connect(self._apply_search)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.cellDoubleClicked.connect(lambda *_args: self._open_selected())
        buttons.accepted.connect(self._open_selected)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _apply_search(self, text):
        needle = text.strip().casefold()
        selected_row = self.table.currentRow()
        visible = []
        for row in range(self.table.rowCount()):
            content = " ".join(
                self.table.item(row, column).text()
                for column in range(self.table.columnCount())
                if self.table.item(row, column) is not None
            ).casefold()
            matches = not needle or needle in content
            visible.append(matches)
            self.table.setRowHidden(row, not matches)
        if selected_row >= 0 and not visible[selected_row]:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self._selection()

    def _selection(self):
        row = self.table.currentRow()
        enabled = (0 <= row < len(self.summaries) and not self.table.isRowHidden(row)
                   and self.summaries[row].status not in {"error", "empty"})
        self.open_button.setEnabled(enabled)

    def _open_selected(self):
        self._selection()
        if self.open_button.isEnabled():
            self.selected_path = self.summaries[self.table.currentRow()].path
            self.accept()


class HearingBlindPrepareDialog(QDialog):
    """Lokale Referenzen oder portable, neutral benannte Clipkopien erstellen."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("A/B-Blindsatz vorbereiten")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.delivery_box = QComboBox()
        self.delivery_box.addItems(("Lokale Referenzen", "Portable neutrale Clipkopien"))
        self.delivery_box.setToolTip(
            "Lokale Referenzen behalten Quellpfade und benötigen dieselben Dateien. "
            "Portable Clipkopien schreiben neutrale WAVs in den neuen Sessionordner."
        )
        form.addRow("Ausgabeart", self.delivery_box)
        self.edits = {}
        labels = {"manifest": "A/B-Manifest CSV", "output_dir": "Neuer Satzordner", "key_path": "Privater Zuordnungsschlüssel",
                  "source_root": "Erlaubter Quellordner"}
        for key, label in labels.items():
            edit = QLineEdit()
            self.edits[key] = edit
            row = QHBoxLayout()
            row.addWidget(edit)
            button = QPushButton("Wählen")
            button.clicked.connect(lambda _checked=False, name=key: self._browse(name))
            row.addWidget(button)
            form.addRow(label, row)
        self.seed_enabled = QCheckBox("Reproduzierbarer Seed")
        self.seed_box = QSpinBox()
        self.seed_box.setRange(-2147483647, 2147483647)
        self.seed_box.setValue(20260820)
        self.seed_box.setEnabled(False)
        self.seed_enabled.toggled.connect(self.seed_box.setEnabled)
        form.addRow(self.seed_enabled, self.seed_box)
        layout.addLayout(form)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.delivery_box.currentIndexChanged.connect(self._update_notice)
        self._update_notice()
        layout.addWidget(self.notice)
        self.error_label = QLabel()
        layout.addWidget(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept_config)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self, key):
        if key == "source_root":
            path = QFileDialog.getExistingDirectory(self, "Quellordner wählen")
        elif key == "manifest":
            path, _ = QFileDialog.getOpenFileName(self, "Manifest wählen", "", "CSV (*.csv)")
        else:
            if key == "key_path":
                file_filter = "CSV (*.csv)" if self.delivery_box.currentIndex() == 1 else "JSON (*.json)"
            else:
                file_filter = "Alle (*)"
            path, _ = QFileDialog.getSaveFileName(self, "Neues Ziel wählen", "", file_filter)
        if path:
            self.edits[key].setText(path)

    def _update_notice(self, _index=None):
        if self.delivery_box.currentIndex() == 1:
            self.notice.setText(
                "PORTABLER A/B-SATZ: Kopiert nur die im Manifest gelisteten "
                "Übergangsclips unter neutralen WAV-Namen. Originaltracks und "
                "Quellclips bleiben unverändert. Der Zuordnungsschlüssel ist eine "
                "separate CSV-Datei außerhalb des Satzordners. Die Audios können "
                "weiterhin anhand ihres Klangs erkennbar sein. Keine Bewertung oder "
                "Statistik. Der Kopiervorgang läuft im Hintergrund und kann bis "
                "zur atomaren Veröffentlichung abgebrochen werden."
            )
        else:
            self.notice.setText(
                "LOCAL UI BLIND: Nur neutrale IDs; Originalpfade bleiben in den "
                "Metadaten sichtbar. Nicht metadatenblind, nicht portabel. "
                "Keine Audiokopien, keine Bewertung oder Statistik. Schlüssel muss "
                "außerhalb des Satzordners liegen. Ein Prozessabsturz zwischen den "
                "Publikationen kann einen verwaisten privaten Schlüssel hinterlassen."
            )

    def _accept_config(self):
        if any(not edit.text().strip() or not Path(edit.text().strip()).is_absolute() for edit in self.edits.values()):
            self.error_label.setText("Alle vier vollständigen Pfade angeben.")
            return
        key_suffix = ".csv" if self.delivery_box.currentIndex() == 1 else ".json"
        if Path(self.edits["key_path"].text().strip()).suffix.casefold() != key_suffix:
            self.error_label.setText(f"Der private Schlüssel braucht die Endung {key_suffix}.")
            return
        self.config = {key: Path(edit.text().strip()) for key, edit in self.edits.items()}
        self.config["seed"] = self.seed_box.value() if self.seed_enabled.isChecked() else None
        self.config["delivery_mode"] = "portable_copy" if self.delivery_box.currentIndex() == 1 else "local_references"
        self.accept()


class HearingFitDialog(QDialog):
    """Fit-Optionen und Cache explizit waehlen; noch keine Gewichte aktivieren."""

    def __init__(self, cache="", *, audit_only=False, single=False, three_note=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Hörtest prüfen" if audit_only else "Bewertungen auswerten – nur Vorschlag")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.cache_edit = QLineEdit("" if cache is None else str(cache))
        self.cache_edit.setToolTip("Zum Satz gehörender Analyse-Snapshot. Bei alten Sätzen manuell wählen; niemals den aktuellen Cache ersatzweise verwenden.")
        row = QHBoxLayout()
        row.addWidget(self.cache_edit)
        browse = QPushButton("Cache wählen")
        browse.setToolTip("Nur den ursprünglichen Cache dieses alten Satzes wählen. Der Replay-Audit prüft die Bindung.")
        def choose():
            selected, _ = QFileDialog.getOpenFileName(self, "Zum Satz gehörenden Cache wählen", "", "SQLite (*.db)")
            if selected:
                self.cache_edit.setText(selected)
        browse.clicked.connect(choose)
        row.addWidget(browse)
        advanced = QWidget()
        advanced_form = QFormLayout(advanced)
        advanced_form.addRow("Analyse-Cache (Einzel: optional)" if single and not audit_only else "Analyse-Cache", row)
        advanced.setVisible(False)
        toggle = QPushButton("Erweiterte Optionen / ältere Sätze")
        toggle.setCheckable(True)
        toggle.setToolTip("Manuellen Cache und zusätzliche Fit-Optionen anzeigen.")
        toggle.toggled.connect(advanced.setVisible)
        form.addRow(toggle)
        form.addRow(advanced)
        self.seed_box = QSpinBox()
        self.seed_box.setRange(-2147483647, 2147483647)
        self.seed_box.setValue(20260820)
        self.genres_edit = QLineEdit()
        self.genres_edit.setPlaceholderText("Einzel-Fit: kanonische Genres, komma-getrennt; leer = alle")
        self.seed_box.setToolTip("Zufallsseed für reproduzierbaren Fit bei identischen Eingaben; im reinen Audit ohne Wirkung.")
        self.genres_edit.setToolTip("Nur Einzel-Fit: kanonische Genres komma-getrennt; leer wertet alle aus. Kandidaten ignorieren diesen Filter.")
        advanced_form.addRow("Fit-Seed", self.seed_box)
        advanced_form.addRow("Einzel-Fit-Genres", self.genres_edit)
        self.seed_box.setEnabled(not audit_only)
        self.genres_edit.setEnabled(not audit_only and single)
        layout.addLayout(form)
        mode_text = (
            "Dreinoten-Pilot: Bewertungsfelder aus dem gespeicherten Satzschema erkannt. "
            "Kandidaten-Gewichte werden nur nach bestandenem Gate und separater Zweitbestätigung übernommen."
            if three_note and not audit_only else
            "Dreinoten-Satz: Replay-Audit ist nicht anwendbar; dieser Lauf erstellt nur einen Fit-Vorschlag."
            if three_note else
            "Kandidaten: exakter Replay-Audit. Einzel: eigener Fit. Dramaturgie: kein Fit."
        )
        layout.addWidget(QLabel(mode_text + "\nBerechnung verändert keine aktiven Nutzergewichte."))
        self.error_label = QLabel()
        layout.addWidget(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        def accept_valid():
            from .genres import CANONICAL_GENRES
            cache_text = self.cache_edit.text().strip()
            self.cache = Path(cache_text) if cache_text else None
            self.genres = tuple(g.strip() for g in self.genres_edit.text().split(",") if g.strip()) if single else ()
            if (self.cache is None and (not single or audit_only)
                    or self.cache is not None and not self.cache.is_file()
                    or any(g not in CANONICAL_GENRES for g in self.genres)):
                self.error_label.setText("Vorhandenen Cache und gültige kanonische Genres wählen.")
                return
            self.seed = self.seed_box.value()
            self.accept()
        buttons.accepted.connect(accept_valid)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class HearingAuditResultDialog(QDialog):
    """Zeigt den Kandidaten-Replay ohne Fit oder produktive Uebernahme."""

    def __init__(self, proposal, parent=None, cleanup_warning=""):
        super().__init__(parent)
        import json
        from .hearing_calibration import validate_proposal
        validate_proposal(proposal)
        if (proposal["binding"]["mode"] != "kandidaten"
                or proposal["audit_passed"] is not True
                or proposal["fit_status"] != "not_requested"):
            raise ValueError("Auditdialog benoetigt nur einen bestandenen Replay ohne Fit")
        self.proposal = proposal
        self.setWindowTitle("Kandidaten-Replay-Audit – Fit nicht ausgeführt")
        self.resize(850, 620)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "REPLAY-AUDIT BESTANDEN · FIT NICHT AUSGEFÜHRT · KEINE PRÄFERENZEN GEÄNDERT"
        ))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        binding = proposal["binding"]
        receipt = proposal["audit"]
        text.setPlainText(
            "Audit-Befund\n"
            "Replay gegen aktuellen Renderer und gebundene Quellen bestanden.\n"
            "Dieser Lauf hat keinen Fit berechnet und keine Präferenzen übernommen.\n\n"
            f"Satzmodus: {binding['mode']}\nSatz: {binding['set_path']}\n"
            f"Cache: {binding['cache_path']}\nCache-Bindung: {json.dumps(binding['cache'], ensure_ascii=False, sort_keys=True)}\n"
            f"Build-Bindung: {json.dumps(binding['build'], ensure_ascii=False, sort_keys=True)}\n"
            f"Dateifingerprints: {json.dumps(binding['files'], ensure_ascii=False, sort_keys=True, indent=2)}\n"
            f"Quellfingerprints: {json.dumps(binding['sources'], ensure_ascii=False, sort_keys=True, indent=2)}\n"
            f"Audit-Receipt: {json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2)}\n"
            f"Vorschlagsdigest: {proposal['proposal_sha256']}"
        )
        layout.addWidget(text)
        status = cleanup_warning or "Temporäre RAM-Replay-Ressourcen wurden nach Prozessende bereinigt."
        note = QLabel(status)
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.accept)
        layout.addWidget(buttons)


class HearingCalibrationResultDialog(QDialog):
    """Zeigt reale Gates und Vorschlag; aktive Uebernahme separat bestaetigen."""

    def __init__(self, proposal, parent=None, cleanup_warning="", *, confirm_apply=False):
        super().__init__(parent)
        import json
        from .hearing_calibration import validate_proposal
        validate_proposal(proposal)
        self.proposal = proposal
        self.confirm_apply = bool(confirm_apply)
        self.setWindowTitle("Kalibrierungsergebnis – Übernahme bestätigen" if confirm_apply else "Kalibrierungsergebnis – noch nicht aktiv übernommen")
        self.resize(850, 620)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"Replay-Audit: {'bestanden' if proposal['audit_passed'] else 'nicht durchgeführt'} | Fit: {proposal['fit_status']}\n"
            f"Gatebestandene Genres: {', '.join(proposal['gate_updates']) or 'keine'} | Produktive Übernahme: NEIN"
        ))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        if proposal["candidate_report"] is not None:
            text.setPlainText(self._candidate_report_summary(proposal["candidate_report"]))
            text.appendPlainText("\nVOLLSTÄNDIGER MASCHINENLESBARER FITBERICHT\n")
            text.appendPlainText(json.dumps(proposal["candidate_report"], ensure_ascii=False, indent=2))
            text.appendPlainText("\nBINDUNG, AUDIT UND VORSCHLAGSINTEGRITÄT\n")
            text.appendPlainText(json.dumps({key: proposal[key] for key in (
                "binding", "audit_passed", "audit", "fit_status", "gate_updates", "proposal_sha256",
            )}, ensure_ascii=False, indent=2))
            if self.confirm_apply:
                text.appendPlainText("\nBESTÄTIGUNG: Diese konkreten gated Dreinoten-Gewichte werden atomar übernommen:\n")
                text.appendPlainText(json.dumps(proposal["gate_updates"], ensure_ascii=False, indent=2))
        elif proposal["single_proposal"] is not None:
            text.setPlainText(self._single_proposal_summary(proposal["single_proposal"]))
            text.appendPlainText("\nVOLLSTÄNDIGER GEWICHTE-ENTWURF\n")
            text.appendPlainText(json.dumps(proposal["single_proposal"], ensure_ascii=False, indent=2))
            text.appendPlainText("\nBINDUNG UND VORSCHLAGSINTEGRITÄT\n")
            text.appendPlainText(json.dumps({key: proposal[key] for key in (
                "binding", "fit_status", "proposal_sha256",
            )}, ensure_ascii=False, indent=2))
        else:
            text.setPlainText(json.dumps(proposal, ensure_ascii=False, indent=2))
        layout.addWidget(text)
        row = QHBoxLayout()
        self.apply_button = QPushButton(
            "Gated Dreinoten-Gewichte übernehmen und neu berechnen"
            if self.confirm_apply else "Diese Gewichte übernehmen und Playlist neu berechnen"
        )
        self.apply_button.setEnabled(bool(proposal["gate_updates"]) and proposal["fit_status"] == "passed" and proposal["audit_passed"])
        self.apply_button.clicked.connect(self.accept)
        row.addWidget(self.apply_button)
        export = QPushButton("Bericht / Vorschlag speichern")
        export.clicked.connect(self._export)
        row.addWidget(export)
        close = QPushButton("Bericht schließen" if self.confirm_apply else "Ohne Übernahme schließen")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)
        self.status_label = QLabel(cleanup_warning or "Temporäres Replay-Audio ist entfernt. Audit bleibt ein Nachweis des damaligen temporären Snapshots.")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

    @staticmethod
    def _candidate_report_summary(report):
        import json
        lines = ["KANDIDATEN-FIT: Ergebnis und Freigabe je Genre"]
        diagnoses = report["diagnose"].get("genres", {})
        updates = report["gate_updates"]
        for genre in sorted(set(diagnoses) | set(updates)):
            detail = diagnoses.get(genre, {})
            status = "ÜBERNOMMEN" if detail.get("uebernommen") else "ABGELEHNT / KEINE ÄNDERUNG"
            if genre in updates:
                status = "FREIGEGEBEN – Vorschlag, noch nicht aktiv"
            lines.extend((
                f"\n{genre}: {status}",
                f"  Begründung: {detail.get('grund') or detail.get('hinweis') or 'kein freigegebener Update-Block'}",
                f"  Train-/Holdout-Tracks: {detail.get('train_tracks', 'n/a')} / {detail.get('holdout_tracks', 'n/a')}",
                f"  Holdout-Treffer/Baseline: {detail.get('trefferquote_holdout', 'n/a')} / {detail.get('zufallsbasis_holdout', 'n/a')}",
                f"  Holdout-AUC: {detail.get('auc_holdout', 'n/a')}",
                f"  Identifizierbare Merkmale: {', '.join(detail.get('identifizierbar', ())) or 'keine'}",
                f"  Nicht identifizierbar: {', '.join(detail.get('nicht_identifizierbar', ())) or 'keine'}",
                f"  Konfidenzintervalle: {json.dumps(detail.get('intervalle_paarvergleich', {}), ensure_ascii=False, sort_keys=True)}",
                f"  Neue Gewichte: {json.dumps(report['gewichte_je_genre'].get(genre, {}), ensure_ascii=False, sort_keys=True)}",
                f"  Schema-Rang: {json.dumps(report['rangfolge'].get(genre), ensure_ascii=False)}",
                f"  Gate-Update: {json.dumps(updates.get(genre, {}), ensure_ascii=False, sort_keys=True)}",
            ))
        if not diagnoses and not updates:
            lines.append("\nKeine Genre-Auswertung vorhanden; siehe Bericht und Auditdetails unten.")
        lines.append(f"\nGesamtdaten: {json.dumps(report['counts'], ensure_ascii=False, sort_keys=True)}")
        if report["dreinoten"]:
            deep = report["diagnose"].get("deep_feature_calibration", {})
            lines.extend((
                "\nDREINOTEN-/DEEP-FEATURE-ABBLATION",
                f"  Gesamtstatus: {deep.get('status', 'nicht vorhanden')}",
                f"  Grund: {deep.get('reason', 'keine Diagnose')}",
                f"  Labels/Clips: {deep.get('labeled_clips', 'n/a')} / {deep.get('clips', 'n/a')}",
                f"  deklarierte Cluster: {deep.get('declared_mix_clusters', 'n/a')}",
                f"  Produkt-Score beeinflusst: {'JA' if deep.get('affects_score') else 'NEIN'}",
            ))
            for group, detail in sorted(deep.get("track_holdout_ablation", {}).items()):
                baseline = detail.get("baseline_auc", "n/a")
                augmented = detail.get("augmented_auc", "n/a")
                delta = detail.get("auc_delta", "n/a")
                lines.extend((
                    f"\n  Featuregruppe {group}: {detail.get('status', 'unbekannt')}",
                    f"    Begründung: {detail.get('reason', 'keine')}",
                    f"    Train-/Holdout-Clips: {detail.get('train_clips', 'n/a')} / {detail.get('holdout_clips', 'n/a')}",
                    f"    Train-/Holdout-Cluster: {detail.get('train_clusters', 'n/a')} / {detail.get('holdout_clusters', 'n/a')}",
                    f"    AUC Baseline/erweitert/Delta: {baseline} / {augmented} / {delta}",
                    f"    Baseline-Merkmale: {', '.join(detail.get('baseline_features', ())) or 'keine'}",
                    f"    Deep-Merkmale: {', '.join(detail.get('deep_features', ())) or 'keine'}",
                    f"    Produkt-Score beeinflusst: {'JA' if detail.get('affects_score') else 'NEIN'}",
                ))
        return "\n".join(lines)

    @staticmethod
    def _single_proposal_summary(proposal):
        import json
        details = proposal.get("_diagnose", {})
        approved = details.get("belastbar") is True
        lines = [
            "EINZEL-FIT: Gewichtsentwurf – NICHT aktiv übernommen",
            f"Bewertungen: {details.get('anzahl_bewertungen', 'n/a')} gesamt; "
            f"{details.get('anzahl_gut', 'n/a')} gut; "
            f"{details.get('anzahl_nicht_gut', 'n/a')} nicht gut",
            f"Datenlage: {'belastbar laut Fit-Gate' if approved else 'nicht als belastbar freigegeben'}",
            f"Begründung: {details.get('hinweis', 'keine Diagnose vorhanden')}",
            f"Aktive Merkmale: {', '.join(details.get('aktive_merkmale', ())) or 'keine'}",
            f"Merkmalsstreuung: {json.dumps(details.get('merkmals_streuung', {}), ensure_ascii=False, sort_keys=True)}",
            f"Koeffizienten: {json.dumps(details.get('koeffizienten', {}), ensure_ascii=False, sort_keys=True)}",
            f"95-%-Bootstrapintervalle: {json.dumps(details.get('intervalle', {}), ensure_ascii=False, sort_keys=True)}",
            f"Bootstrap-Ziehungen: {details.get('bootstrap_ziehungen', 'n/a')}",
            "Dieser Bericht ist ein Entwurf. Aktive App-Gewichte blieben unverändert.",
        ]
        return "\n".join(lines)

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Kalibrierungsbericht speichern", "kalibrierung.json", "JSON (*.json)")
        if not path:
            return
        try:
            from .hearing_calibration import export_proposal
            target = export_proposal(self.proposal, path)
        except (OSError, ValueError) as exc:
            self.status_label.setText(f"Bericht nicht gespeichert: {exc}")
            return
        self.status_label.setText(f"Bericht gespeichert: {target}")
