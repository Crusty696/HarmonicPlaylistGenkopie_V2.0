"""Vorschau-Player und Wellenform mit gemeinsam verwalteten Peak-Workern."""
import logging
import time
import weakref

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from ..media_player import release_player_source, stop_player
from ..theme import COLORS, TRANSITION_TYPE_LABELS
from ..transition_renderer import TransitionClipSpec
from .transition_display import resolve_transition_mix_points

# Die Referenzen müssen das Löschen der zugehörigen Widgets überdauern.
_PEAK_WORKERS: set = set()


def _cleanup_peak_worker(worker):
    """Entfernt und entsorgt einen Peak-Worker genau einmal."""
    if worker not in _PEAK_WORKERS:
        return
    _PEAK_WORKERS.discard(worker)
    try:
        worker.deleteLater()
    except RuntimeError:
        pass


def stop_peaks(wait_ms: int = 0) -> bool:
    """Stoppt alle laufenden Waveform-Peak-Worker sauber.

    Wird aus MixTipsPanel._cleanup_existing_previews() aufgerufen (deckt
    START OVER, Reorder und MainWindow.closeEvent ab). Worker, die nicht
    rechtzeitig enden, bleiben referenziert — ein laufender QThread darf
    nie per GC/deleteLater zerstoert werden.
    """
    deadline = time.monotonic() + max(0, int(wait_ms)) / 1000.0
    for worker in list(_PEAK_WORKERS):
        try:
            worker.requestInterruption()
        except RuntimeError:
            # C++-Objekt bereits durch deleteLater() zerstoert
            _PEAK_WORKERS.discard(worker)
    for worker in list(_PEAK_WORKERS):
        try:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if worker.wait(remaining_ms):
                _cleanup_peak_worker(worker)
        except RuntimeError:
            _PEAK_WORKERS.discard(worker)
    return not _PEAK_WORKERS


class _PeakWorker(QThread):
    """Dekodiert eine Preview-WAV und berechnet die Peak-Huellkurve.

    AUDIT-FIX T2 (2026-07-26): laeuft im Thread, weil das Einlesen der
    Preview-WAV (bis ~124 s, ~22 MB) den GUI-Thread sichtbar blockierte.
    Die Klasse liegt auf Modulebene wie alle anderen Worker der App —
    frueher wurde sie in WaveformWidget.load() definiert und damit bei
    JEDEM Aufruf als neues Klassenobjekt (eigenes pyqtSignal, eigenes
    QMetaObject) erzeugt.
    """

    done = pyqtSignal(object, float)  # (peaks|None, total_sec)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self._path = path

    def run(self):
        try:
            # AUDIT-FIX N2: kooperativ abbrechbar — stop_peaks() bzw.
            # ein neuer load() setzt requestInterruption().
            if self.isInterruptionRequested():
                return
            import soundfile as sf
            import numpy as np
            data, sr = sf.read(self._path, dtype="float32", always_2d=True)
            # Nach dem (nicht unterbrechbaren) Dekodieren erneut pruefen
            if self.isInterruptionRequested():
                return
            mono = data.mean(axis=1)
            total = len(mono) / sr if sr else 0.0
            n_bars = 700
            chunk = max(1, len(mono) // n_bars)
            peaks = [float(np.abs(mono[i:i + chunk]).max())
                     for i in range(0, len(mono), chunk)]
            peak_max = max(peaks) if peaks else 1.0
            norm = [p / peak_max for p in peaks] if peak_max > 0 else peaks
            if self.isInterruptionRequested():
                return
            self.done.emit(norm, total)
        except Exception as exc:
            # AUDIT-FIX F9: nicht mehr stumm schlucken
            logging.getLogger(__name__).warning(
                "Waveform-Peaks konnten nicht geladen werden: %s", exc
            )
            if not self.isInterruptionRequested():
                self.done.emit(None, 0.0)


class WaveformWidget(QWidget):
    """Zeichnet den gerenderten Transition-Clip als Wellenform.

    Deck-Element des Ink-Navy-Gold-Designs: die Crossfade-Region ist gold
    hervorgehoben, ein Playhead folgt der Wiedergabe. So sieht der DJ, WO
    gemischt wird.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._peaks = None       # Liste 0..1
        self._pos = 0.0          # Playhead 0..1
        self._cf_start = None    # Crossfade-Start 0..1
        self._cf_end = None
        # AUDIT-FIX N3: Generation-Counter — nur das Ergebnis der jeweils
        # letzten load()-Anfrage wird uebernommen (stale Worker ignoriert).
        self._peak_generation = 0
        # Text solange keine Peaks vorliegen (Ladehinweis oder Fehlermeldung)
        self._placeholder = "Wellenform wird geladen …"
        self.setMinimumHeight(58)

    def set_placeholder(self, text: str):
        """Text setzen, der statt der Wellenform gezeigt wird (z. B. Fehler)."""
        self._peaks = None
        self._cf_start = self._cf_end = None
        self._placeholder = text
        self.update()

    def load(self, wav_path: str, crossfade_sec: float, preroll_sec: float = 30.0):
        """Laedt Clip, berechnet Peak-Huellkurve + Crossfade-Bereich.

        AUDIT-FIX T2 (2026-07-26): Das Einlesen der Preview-WAV (bis ~124 s,
        ~22 MB) lief im GUI-Thread und blockierte die UI bei jedem Preview
        sichtbar. Jetzt laeuft das Dekodieren + die Peak-Berechnung in einem
        kurzen QThread; das Widget zeigt solange "Wellenform wird geladen …".
        """
        self._peaks = None
        self._cf_start = self._cf_end = None
        self._placeholder = "Wellenform wird geladen …"
        self.update()

        # AUDIT-FIX N1 (2026-07-26): Alten Worker nur noch unterbrechen —
        # KEIN isRunning()-Guard mehr. Der lief auf einer per deleteLater()
        # bereits zerstoerten C++-Instanz und crashte beim zweiten load()
        # mit RuntimeError. Stale-Ergebnisse blockt jetzt der
        # Generation-Counter (N3), nicht der isRunning-Check.
        self._peak_generation += 1
        generation = self._peak_generation
        old = getattr(self, "_peak_worker", None)
        if old is not None:
            try:
                old.requestInterruption()
            except RuntimeError:
                pass  # C++-Objekt bereits durch deleteLater() zerstoert
            self._peak_worker = None

        def _apply(peaks, total, _cf=crossfade_sec, _pre=preroll_sec,
                   _gen=generation):
            # AUDIT-FIX N3: nur Ergebnisse der aktuellen Generation
            # uebernehmen — ein alter Worker darf frisch berechnete
            # Peaks nicht mehr ueberschreiben.
            if _gen != self._peak_generation:
                return
            try:
                if peaks and total > 0:
                    self._peaks = peaks
                    self._cf_start = min(1.0, _pre / total)
                    self._cf_end = min(1.0, (_pre + _cf) / total)
                else:
                    self._peaks = None
                    self._cf_start = self._cf_end = None
                    self._placeholder = "Wellenform konnte nicht geladen werden."
                self.update()
            except RuntimeError:
                pass  # Widget wurde inzwischen von Qt zerstoert

        # AUDIT-FIX N2: Worker OHNE Widget-Parent erzeugen und auf
        # Modulebene referenzieren — sonst zerstoert der Widget-Destruktor
        # (START OVER / Reorder) einen laufenden QThread.
        worker = _PeakWorker(wav_path)
        self._peak_worker = worker
        _PEAK_WORKERS.add(worker)
        worker.done.connect(_apply)
        worker.finished.connect(lambda w=worker: _cleanup_peak_worker(w))
        worker.start()

    def set_position(self, pos_ms: int, dur_ms: int):
        self._pos = (pos_ms / dur_ms) if dur_ms else 0.0
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(COLORS["bg_input"]))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawRect(0, 0, w - 1, h - 1)
        if not self._peaks:
            p.setPen(QColor(COLORS["text_dim"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       self._placeholder)
            p.end()
            return
        mid = h / 2.0
        # Crossfade-Region hinterlegen
        if self._cf_start is not None:
            x0 = self._cf_start * w
            x1 = self._cf_end * w
            cf = QColor(COLORS["accent_primary"])
            cf.setAlpha(28)
            p.fillRect(QRectF(x0, 0, x1 - x0, h), cf)
        n = len(self._peaks)
        steel = QColor(COLORS["accent_secondary"])
        gold = QColor(COLORS["accent_primary"])
        for i, v in enumerate(self._peaks):
            x = i / n * w
            bh = v * (h - 8)
            frac = i / n
            in_cf = (self._cf_start is not None
                     and self._cf_start <= frac <= self._cf_end)
            p.setPen(QPen(gold if in_cf else steel, 1))
            p.drawLine(QPointF(x, mid - bh / 2), QPointF(x, mid + bh / 2))
        # Playhead
        px = self._pos * w
        p.setPen(QPen(QColor(COLORS["text_bright"]), 1.5))
        p.drawLine(QPointF(px, 0), QPointF(px, h))
        p.end()


class PreviewPositionSlider(QSlider):
    def wheelEvent(self, event):
        event.ignore()


class TransitionPreviewWidget(QWidget):
    """
    Player-Widget fuer einen einzelnen Transitions-Preview-Clip.
    Zeigt: Play/Stop-Button, Fortschritts-Slider, Zeitanzeige,
    Wellenform mit Crossfade-Region sowie genaue Mix-Punkte.
    Ist deaktiviert bis set_wav_path() aufgerufen wird.
    """

    rating_requested = pyqtSignal(object, object)

    def __init__(self, index: int, transition, parent=None):
        super().__init__(parent)
        # Layouts hängen den Player später unter die Übergangskarte um.
        # Die Quellprüfung gehört weiterhin dem ursprünglichen MixTipsPanel.
        self._preview_owner = weakref.ref(parent) if parent is not None else lambda: None
        self._index = index
        self._tr = transition
        self._wav_path: str | None = None
        self._audio_buffer = None
        self._error_msg: str | None = None
        self._source_signature = None
        # M5-Fix: mit Qt-Parent erzeugen, damit Player/Output an der Widget-
        # Hierarchie haengen und bei deleteLater() mitzerstoert werden (sonst
        # haelt das offene Datei-Handle laenger als das Widget -> Windows-Lock).
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_out)
        self._audio_out.setVolume(0.85)

        self._setup_ui()
        self._connect_signals()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        # 1. Titel-Label
        self._base_title = f"▶ Hör-Vorschau Übergang {self._index + 1}"
        self._title_label = QLabel(self._base_title)
        self._title_label.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {COLORS['text_secondary']};")
        layout.addWidget(self._title_label)
        self._measurement_label = QLabel()
        self._measurement_label.setWordWrap(True)
        layout.addWidget(self._measurement_label)
        self.set_measurement_summary(None)

        # 2. Segmentierter Balken
        from_track = self._tr.from_track
        to_track = self._tr.to_track

        mix_out, mix_in, crossfade = resolve_transition_mix_points(self._tr)
        out_text = f"{mix_out:.1f}s" if mix_out >= 0 else "nicht gesetzt"
        in_text = f"{mix_in:.1f}s" if mix_in >= 0 else "nicht gesetzt"

        t_type = getattr(self._tr, "transition_type", "blend")
        t_label = TRANSITION_TYPE_LABELS.get(t_type, t_type)
        if mix_out >= 0 and mix_in >= 0:
            pre = min(mix_out, TransitionClipSpec.pre_roll_sec)
            mix_end = pre + crossfade
            widths = (
                max(1, int(pre * 10)),
                max(1, int(crossfade * 10)),
                max(1, int(TransitionClipSpec.post_roll_sec * 10)),
            )
            mix_text = f"⇄ MIX ({crossfade:.1f}s)\n{t_label}"
            tooltip_a = f"Spielt bis Sekunde {mix_end:.1f} der Vorschau.\nÜbergang startet bei Sekunde {mix_out:.1f} des Originaltitels A."
            tooltip_mix = f"Mischbereich (Crossfade) für {crossfade:.1f} Sekunden.\nSpielt von {pre:.1f}s bis {mix_end:.1f}s in dieser Vorschau."
            tooltip_b = f"Spielt ab Sekunde {pre:.1f} der Vorschau bis zum Ende.\nÜbergang startet bei Sekunde {mix_in:.1f} des Originaltitels B."
            timeline = (
                "Vorschau: " + (f"0–{pre:.1f}s nur Titel A | " if pre else "")
                + f"{pre:.1f}–{mix_end:.1f}s Mischung ({t_label}) | ab {mix_end:.1f}s nur Titel B"
            )
        else:
            # Ohne beide Mixpunkte gibt es keine belastbare Vorschauzeitachse.
            pre = TransitionClipSpec.pre_roll_sec
            widths = 1, 1, 1
            mix_text = f"⇄ MIX\n{t_label}"
            tooltip_a = f"Ausgang: {out_text}"
            tooltip_b = f"Eingang: {in_text}"
            timeline = tooltip_mix = "Vorschauzeit unbekannt. Mindestens ein Mixpunkt ist nicht gesetzt."

        def truncate_filename(name, max_len=18):
            if len(name) <= max_len:
                return name
            return name[:max_len-3] + "..."

        from_name = truncate_filename(from_track.fileName)
        to_name = truncate_filename(to_track.fileName)

        self.segments_layout = QHBoxLayout()
        self.segments_layout.setSpacing(2)
        self.segments_layout.setContentsMargins(0, 2, 0, 2)

        # Ink-Navy-Gold: A = Stahlblau, MIX = Gold, B = gedaempftes Gruen
        seg_style = (
            "QLabel {{ background-color: {bg}; color: {fg}; font-size: 10px; "
            "font-weight: bold; border: 1px solid {bd}; border-radius: 3px; "
            "padding: 4px 6px; }}"
        )
        self.lbl_a = QLabel(f"A: {from_name}\n(Ausgang: {out_text})")
        self.lbl_a.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_a.setStyleSheet(seg_style.format(
            bg=COLORS["accent_secondary_bg"], fg=COLORS["accent_secondary"],
            bd=COLORS["accent_secondary"]))
        self.lbl_a.setToolTip(f"Titel A: {from_track.fileName}\n{tooltip_a}")

        self.lbl_mix = QLabel(mix_text)
        self.lbl_mix.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_mix.setStyleSheet(seg_style.format(
            bg=COLORS["accent_primary_bg"], fg=COLORS["accent_primary"],
            bd=COLORS["accent_primary"]))
        self.lbl_mix.setToolTip(tooltip_mix)

        self.lbl_b = QLabel(f"B: {to_name}\n(Eingang: {in_text})")
        self.lbl_b.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_b.setStyleSheet(seg_style.format(
            bg=COLORS["bg_panel"], fg=COLORS["accent_success"], bd=COLORS["accent_success"]))
        self.lbl_b.setToolTip(f"Titel B: {to_track.fileName}\n{tooltip_b}")

        # Vor dem ersten möglichen Einsatz kann der Vorlauf kürzer sein.
        for label in (self.lbl_a, self.lbl_mix, self.lbl_b):
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.segments_layout.addWidget(self.lbl_a, widths[0])
        self.segments_layout.addWidget(self.lbl_mix, widths[1])
        self.segments_layout.addWidget(self.lbl_b, widths[2])

        layout.addLayout(self.segments_layout)

        # Deck-Wellenform des gerenderten Clips (Crossfade gold hervorgehoben)
        self._crossfade_sec = crossfade
        self._preroll_sec = float(pre)
        self._waveform = WaveformWidget()
        layout.addWidget(self._waveform)

        # 3. Kontrollzeile: Play-Button + Slider + Zeit
        ctrl_layout = QHBoxLayout()
        ctrl_layout.setSpacing(6)

        self._play_btn = QPushButton("▶")
        self._play_btn.setFixedSize(28, 28)
        self._play_btn.setEnabled(False)  # Erst aktivieren wenn clip_ready
        self._play_btn.setToolTip("Vorschau abspielen / pausieren")
        self._stop_btn = QPushButton("Stopp")
        self._stop_btn.setToolTip("Vorschau stoppen und zum Anfang zurückkehren")
        self._stop_btn.setEnabled(False)

        self._slider = PreviewPositionSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(0, 1000)
        self._slider.setValue(0)
        self._slider.setEnabled(False)

        self._time_label = QLabel("—")
        self._time_label.setMinimumWidth(90)
        self._time_label.setStyleSheet(f"font-size: 11px; color: {COLORS['text_secondary']};")

        ctrl_layout.addWidget(self._play_btn)
        ctrl_layout.addWidget(self._stop_btn)
        ctrl_layout.addWidget(self._slider, 1)
        ctrl_layout.addWidget(self._time_label)

        layout.addLayout(ctrl_layout)

        # 4. Info-Struktur-Zeile
        self._info_timeline_label = QLabel(timeline)
        self._info_timeline_label.setWordWrap(True)
        self._info_timeline_label.setStyleSheet(f"font-size: 10px; color: {COLORS['text_secondary']}; font-style: italic;")
        layout.addWidget(self._info_timeline_label)
        self._rate_button = QPushButton("Übergang bewerten")
        self._rate_button.setEnabled(False)
        self._rate_button.clicked.connect(self._request_rating)
        layout.addWidget(self._rate_button)

    def _connect_signals(self):
        self._play_btn.clicked.connect(self._toggle_play)
        self._stop_btn.clicked.connect(self._stop_preview)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.playbackStateChanged.connect(self._on_state_changed)
        self._player.errorOccurred.connect(self._on_error)
        self._slider.valueChanged.connect(self._seek_from_slider)

    def set_measurement_summary(self, summary):
        text = []
        if not summary:
            self._measurement_label.setText('Lokale Audio-/Harmoniediagnose nicht gemessen.')
            return
        if summary.get('technical_source_pcm_checked'):
            text.append('Lokale technische Audio-Prüfung bestanden (Quellen und PCM der Mischfenster).')
        else:
            text.append('Lokaler technischer Nachweis unvollständig.')
        raw = summary.get('raw_counts')
        if raw is not None:
            compatible = raw.get('measured_compatible', 0)
            text.append(f'Rohharmonie: {compatible} bestätigt kompatibel, {sum(raw.values())-compatible} unbestätigt.')
        else:
            text.append('Rohharmonie nicht gemessen.')
        weighted = summary.get('weighted_counts')
        if weighted is not None:
            labels = {'dual_contribution_unconfirmed':'beide Decks, ungeklärt',
                      'weighted_possible_clash':'möglicher Konflikt',
                      'weighted_candidate_relation_unconfirmed':'mögliche Relation, unbestätigt',
                      'weighted_percussive_dominance_unconfirmed':'perkussive Dominanz, unbestätigt',
                      'one_deck_absent_exact':'ein Deck exakt nicht vorhanden'}
            counts = ', '.join(f'{n} {labels.get(k, k)}' for k,n in sorted(weighted.items()))
            text.append(f'EQ-gewichtete Diagnose: {counts or "keine offenen Rohfenster"}; {summary["covered_frames"]}/{summary["requested_frames"]} angeforderte Samples erfasst.')
        else:
            text.append('EQ-gewichtete Diagnose nicht verfügbar.')
        text.append('Keine musikalische Freigabe; keine unabhängige Stimmungsmessung.')
        self._measurement_label.setText('\n'.join(text))

    def set_wav_path(self, path: str):
        """Aufgerufen wenn TransitionRenderWorker clip_ready emittiert."""
        self.clear_error()
        self.set_measurement_summary(None)
        self._wav_path = path
        self._rate_button.setEnabled(True)
        # Alte Quelle ohne GIL abbauen; setSource() auf geladenem Player
        # stoppt sonst mit gehaltener GIL (Deadlock-Risiko, siehe Helfer).
        release_player_source(self._player)
        self._player.setSource(QUrl.fromLocalFile(path))
        self._play_btn.setEnabled(True)
        self._slider.setEnabled(True)
        self._time_label.setText("0:00 / –:––")
        # Deck-Wellenform aus dem gerenderten Clip laden
        self._waveform.load(
            path,
            getattr(self, "_crossfade_sec", 0.0),
            getattr(self, "_preroll_sec", TransitionClipSpec.pre_roll_sec),
        )

    def set_wav_bytes(self, audio, peaks, duration, spec):
        """RAM-Quelle und bereits im Renderprozess berechnete Wellenform."""
        from PyQt6.QtCore import QBuffer, QIODevice
        self.stop_and_reset()
        self.clear_error()
        self._audio_buffer = QBuffer(self)
        self._audio_buffer.setData(audio)
        self._audio_buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self._rate_button.setEnabled(True)
        self._player.setSourceDevice(self._audio_buffer, QUrl('memory:preview.wav'))
        self._play_btn.setEnabled(True)
        self._slider.setEnabled(True)
        self._time_label.setText('0:00 / –:––')
        self._waveform._peak_generation += 1
        self._waveform._peaks = peaks
        pre = min(float(spec.mix_out_sec), float(spec.pre_roll_sec))
        self._waveform._cf_start = min(1., pre/duration) if duration > 0 else 0.
        self._waveform._cf_end = min(1., (pre+spec.crossfade_sec)/duration) if duration > 0 else 0.
        self._waveform.update()

    def set_error(self, msg: str):
        """Fehlermeldung anzeigen, Play-Button bleibt deaktiviert.

        Wird von MixTipsPanel._on_clip_error() aufgerufen. Das Widget bleibt
        stehen, damit der Nutzer sieht, WELCHER Uebergang fehlgeschlagen ist;
        ein Retry ueber den Karten-Button setzt es per clear_error() zurueck.
        """
        self.set_measurement_summary(None)
        self._error_msg = msg
        self._wav_path = None
        self._source_signature = None
        self._rate_button.setEnabled(False)
        self._play_btn.setEnabled(False)
        self._slider.setEnabled(False)
        with QSignalBlocker(self._slider):
            self._slider.setValue(0)
        self._time_label.setText("Fehler")
        # Basistitel verwenden — sonst haengt jeder Fehlversuch ein ⚠ mehr an.
        self._title_label.setText(f"{self._base_title} ⚠ Render fehlgeschlagen")
        self._title_label.setToolTip(msg)
        self._waveform.set_placeholder(f"Render fehlgeschlagen: {msg}")

    def clear_error(self):
        """Fehleranzeige zuruecknehmen (neuer Render-Versuch laeuft)."""
        if getattr(self, "_error_msg", None) is None:
            return
        self._error_msg = None
        self._title_label.setText(self._base_title)
        self._title_label.setToolTip("")
        self._time_label.setText("—")
        self._waveform.set_placeholder("Wellenform wird geladen …")

    def _validate_source(self) -> bool:
        parent = self._preview_owner()
        signature_reader = getattr(parent, "_preview_source_signature", None)
        current_signature = (signature_reader(self._index)
                            if callable(signature_reader) else None)
        if (self._source_signature is None
                or current_signature != self._source_signature):
            self.stop_and_reset()
            self.set_error(
                "Trackquelle hat sich seit dem Rendern geändert; bitte erneut rendern."
            )
            return False
        return True

    def _request_rating(self):
        if not self._validate_source():
            return
        audio = bytes(self._audio_buffer.data()) if self._audio_buffer is not None else None
        self.rating_requested.emit(self._tr, (self._wav_path, audio, self._index))

    def _toggle_play(self):
        if (self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
                and not self._validate_source()):
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self._play_btn.setText("▶")
        else:
            self._player.play()
            self._play_btn.setText("⏸")

    def _on_position_changed(self, pos_ms: int):
        dur_ms = self._player.duration()
        if dur_ms > 0:
            # Positionsmeldung anzeigen, ohne erneut einen Seek auszulösen.
            self._slider.blockSignals(True)
            self._slider.setValue(int(pos_ms * 1000 / dur_ms))
            self._slider.blockSignals(False)
        self._waveform.set_position(pos_ms, dur_ms)
        pos_s = pos_ms // 1000
        self._time_label.setText(f"{pos_s // 60}:{pos_s % 60:02d} / {self._fmt_dur()}")

    def _on_duration_changed(self, dur_ms: int):
        self._time_label.setText(f"0:00 / {self._fmt_dur()}")

    def _fmt_dur(self) -> str:
        d = self._player.duration() // 1000
        return f"{d // 60}:{d % 60:02d}"

    def _on_state_changed(self, state):
        self._stop_btn.setEnabled(state != QMediaPlayer.PlaybackState.StoppedState)
        if state == QMediaPlayer.PlaybackState.PausedState:
            self._play_btn.setText("▶")
        if state == QMediaPlayer.PlaybackState.StoppedState:
            self._play_btn.setText("▶")
            self._slider.blockSignals(True)
            self._slider.setValue(0)
            self._slider.blockSignals(False)

    def _on_error(self, error, error_string: str):
        detail = (error_string or "").strip() or str(error)
        logging.getLogger(__name__).warning(
            "Vorschau-Wiedergabefehler bei Uebergang %d: %s",
            self._index + 1, detail,
        )
        self._stop_btn.setEnabled(False)
        self._play_btn.setEnabled(False)
        self._slider.setEnabled(False)
        self._rate_button.setEnabled(False)
        self._time_label.setText("Fehler")
        self._time_label.setToolTip(detail)
        self._waveform.set_placeholder(f"Wiedergabefehler: {detail}")

    def _seek_from_slider(self, value: int):
        dur_ms = self._player.duration()
        if dur_ms > 0:
            self._player.setPosition(int(value * dur_ms / 1000))

    def pause(self):
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()

    def _stop_preview(self):
        """Zum Anfang zurückkehren, ohne den geladenen Audiopuffer freizugeben."""
        stop_player(self._player)
        self._on_position_changed(0)

    def stop_and_reset(self):
        """Playback stoppen, Datei-Handle freigeben und Slider zuruecksetzen."""
        # H2-Fix: Source loesen, damit das offene WAV-Handle freigegeben wird —
        # sonst schlaegt os.remove() unter Windows mit PermissionError fehl und
        # die Temp-Datei bleibt liegen (der Aufrufer loescht direkt danach).
        # Ohne gehaltene GIL, sonst Deadlock mit dem FFmpeg-Backend-Thread.
        self.set_measurement_summary(None)
        release_player_source(self._player)
        buffer = getattr(self, '_audio_buffer', None)
        if buffer is not None:
            buffer.close()
            buffer.deleteLater()
            self._audio_buffer = None
        self._wav_path = None
        self._source_signature = None
        self._play_btn.setText("▶")
        self._play_btn.setEnabled(False)
        self._stop_btn.setEnabled(False)
        self._slider.setEnabled(False)
        with QSignalBlocker(self._slider):
            self._slider.setValue(0)
        self._rate_button.setEnabled(False)
        self._time_label.setText("—")
        self._time_label.setToolTip("")
        self._waveform.set_placeholder("Vorschau nicht geladen")
