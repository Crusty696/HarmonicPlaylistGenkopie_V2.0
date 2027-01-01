import html as html_mod
import csv
import hashlib
import json
import logging
import math
import multiprocessing

# Diagnose-Isolation muss vor HPG-Imports stehen, die Cachepfade einfrieren.
import sys as _bootstrap_sys
if __name__ == "__main__" and len(_bootstrap_sys.argv) > 1 and _bootstrap_sys.argv[1] == "--hpg-native-smoke":
    import os as _bootstrap_os
    from pathlib import Path as _BootstrapPath
    try:
        if len(_bootstrap_sys.argv) != 3 or not _bootstrap_os.environ.get("HPG_SMOKE_ROOT"):
            raise ValueError("Native-Smoke verlangt einen frischen Report und HPG_SMOKE_ROOT")
        _smoke_requested_root = _BootstrapPath(_bootstrap_os.environ["HPG_SMOKE_ROOT"])
        if not _smoke_requested_root.is_absolute() or any(
                p.is_symlink() or p.is_junction() for p in (_smoke_requested_root, *_smoke_requested_root.parents)):
            raise ValueError("Native-Smoke-Root muss absolut und ohne Links sein")
        _smoke_root = _smoke_requested_root.resolve(strict=True)
        _smoke_report = _BootstrapPath(_bootstrap_sys.argv[2])
        _smoke_repo = _BootstrapPath(__file__).resolve().parent
        if (not _smoke_root.is_dir() or _smoke_root == _BootstrapPath(_smoke_root.anchor)
                or _smoke_root == _smoke_repo or _smoke_repo in _smoke_root.parents or any(_smoke_root.iterdir())
                or _smoke_report.exists() or _smoke_report.is_symlink()
                or not _smoke_report.is_absolute() or _smoke_report.parent != _smoke_root):
            raise ValueError("Native-Smoke-Ziel ist nicht frisch oder nicht isoliert")
    except (OSError, ValueError) as _smoke_input_error:
        if _bootstrap_sys.stderr is not None:
            print(str(_smoke_input_error), file=_bootstrap_sys.stderr)
        raise SystemExit(2)
    _smoke_state = _smoke_root / "state"
    if _smoke_state.is_symlink() or _smoke_state.is_junction():
        raise SystemExit(2)
    _smoke_state.mkdir(exist_ok=True)
    for _smoke_env, _smoke_name in (
        ("HPG_CACHE_FILE", "cache.db"), ("HPG_CANDIDATE_PREFERENCES_FILE", "preferences.json"),
        ("HPG_TOLERANCES_FILE", "tolerances.json"), ("HPG_CANDIDATE_CHOICES_FILE", "choices.json"),
    ):
        _bootstrap_os.environ[_smoke_env] = str(_smoke_state / _smoke_name)
    _bootstrap_os.environ["HPG_CACHE_DIR"] = str(_smoke_state)
    _bootstrap_os.environ["TMP"] = _bootstrap_os.environ["TEMP"] = str(_smoke_root)
    _bootstrap_os.environ["QT_QPA_PLATFORM"] = "offscreen"
    # Synthetische Diagnose und ihre Spawn-Worker lesen keine Benutzerbibliothek.
    _bootstrap_os.environ["HPG_DISABLE_REKORDBOX"] = "1"

    def _smoke_startup_exception(exception_type, exception, trace):
        # Ausschliesslich frischer Diagnosebericht; Fehler beim Schreiben bleibt Fehler.
        import traceback as _smoke_traceback
        try:
            with _smoke_report.open("x", encoding="utf-8") as _smoke_handle:
                json.dump({"format": "hpg_native_smoke", "version": 1, "ok": False, "checks": {},
                           "phase": "startup_import", "error": f"{exception_type.__name__}: {exception}",
                           "traceback": "".join(_smoke_traceback.format_exception(exception_type, exception, trace))},
                          _smoke_handle, ensure_ascii=False, indent=2)
        except Exception:
            pass

    _smoke_previous_hook = _bootstrap_sys.excepthook
    _bootstrap_sys.excepthook = _smoke_startup_exception

# Windowed Frozen-Build (console=False): sys.stdout/stderr sind None. Der
# multiprocessing-Fehlerhandler schreibt dorthin und crasht sonst mit
# "'NoneType' object has no attribute 'write'". Auf einen Null-Sink umleiten.
# MUSS vor freeze_support() stehen: im gefrorenen Worker fuehrt freeze_support()
# die Ziel-Funktion aus und beendet den Prozess per sys.exit() — Code dahinter
# wird im Worker nie erreicht, der Patch liefe sonst nur im GUI-Hauptprozess.
import sys as _sys


class _NullWriter:
    """Verwirft jede Ausgabe (kein Speicherwachstum wie StringIO)."""

    def write(self, _data):
        return len(_data) if _data else 0

    def flush(self):
        pass


if _sys.stdout is None:
    _sys.stdout = _NullWriter()
if _sys.stderr is None:
    _sys.stderr = _NullWriter()

# PyInstaller muss eingefrorene Multiprocessing-Worker vor Qt- und Audio-Imports
# in den Worker-Einstieg umleiten. Andernfalls initialisieren sie die GUI- und
# Native-Audio-Stacks und können auf Windows mit einem C-Level-Crash abbrechen.
multiprocessing.freeze_support()

import os
import re
import socket
import sys
import tempfile
import threading
import time
import uuid
import weakref
from copy import deepcopy
from collections import Counter, OrderedDict, deque
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

# Qt's private Windows redistributable can pre-empt the system C++ runtime
# in source runs. The frozen build already excludes those private copies.
if sys.platform == "win32" and not getattr(sys, "frozen", False):
    import ctypes
    try:
        _system_cpp_runtime = ctypes.WinDLL("msvcp140.dll", winmode=0x800)
    except OSError:
        # Machines without (or with a broken) system redistributable still use Qt's copy.
        pass

from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QPushButton,
    QLabel,
    QStackedWidget,
    QFileDialog,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QGroupBox,
    QSlider,
    QCheckBox,
    QTextEdit,
    QTextBrowser,
    QPlainTextEdit,
    QHeaderView,
    QAbstractItemView,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QStyledItemDelegate,
    QStyle,
    QRadioButton,
    QToolTip,
    QDialog,
    QMenu,
)
from PyQt6.QtCore import (
    Qt,
    pyqtSignal,
    QThread,
    QUrl,
    QSize,
    QRect,
    QRectF,
    QPointF,
    QTimer,
    QSettings,
    QSignalBlocker,
    QObject,
    QEvent,
    QProcess,
    QStandardPaths,
)
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PyQt6.QtGui import (
    QColor,
    QKeySequence,
    QShortcut,
    QTextCursor,
    QCursor,
    QPainter,
    QPen,
    QPolygonF,
    QBrush,
    QFont,
    QFontMetrics,
    QDesktopServices,
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput

if __name__ == "__main__":
    from hpg_core.jit_cache import ensure_private_jit_cache
    ensure_private_jit_cache()

from hpg_core.transition_renderer import TransitionClipSpec, _source_state
from hpg_core.ui.playlist_columns import PLAYLIST_COLUMNS, PlaylistColumn
from hpg_core.ui.track_details import playlist_track_details
from hpg_core.ui.playlist_table import PlaylistTable
from hpg_core.ui.navigation import SidebarWidget, ToolbarWidget, StatusBarWidget
from hpg_core.ui.result_publication import ResultPublicationMixin, merge_track_pool
from hpg_core.ui.info_tip import InfoTip, tooltip_html
from hpg_core.ui.key_overview import KeyOverview
from hpg_core.ui.phase_bar import PhaseBar
from hpg_core.ui.stepper import BoolChoice, Choice, NumberChoice, Stepper
from hpg_core.ui.theme_switcher import apply_theme, load_theme_name
from hpg_core.ui.track_filter_row import TrackFilterRow, parse_bpm_values
from hpg_core.caching import cached_folder_tracks
from hpg_core.track_filter import filter_tracks, mixed_message, mixed_worlds
from hpg_core.ui.transition_list import TransitionList
from hpg_core.rating_scale import NOTES
from hpg_core.transition_index import (
    preview_candidates, rated_candidate_count, rating_source_matches, recommendations_by_index,
    transition_rating_id,
)
from hpg_core.ui.transition_display import (
    _TEILWERT_KUERZEL as _TEILWERT_KUERZEL,
    _table_point,
    empfehlung_fuer_paar,
    format_mix_point_display,
    format_seconds_centiseconds,
    kandidat_teilwerte_kurz,
    mixpunkte_fuer_tabelle,
    resolve_transition_mix_points,
    transition_plans_fuer_timeline,
    ungeplant_begruendung,
)
from hpg_core.parallel_analyzer import ParallelAnalyzer
from hpg_core.models import get_camelot_components, seconds_to_bars
from hpg_core.playlist import (
    STRATEGIES,
    STRATEGY_ALIASES,
    StrategyConfig,
    calculate_playlist_quality,
    compute_transition_recommendations,
    compute_set_timeline,
    get_set_timing_summary,
    resolve_run_scoring_context,
    SUPPORTED_STRATEGY_PARAMETERS,
)
from hpg_core.exporters.m3u8_exporter import M3U8Exporter
from hpg_core.exporters.rekordbox_xml_exporter import RekordboxXMLExporter
from hpg_core.caching import init_cache
from hpg_core.logging_config import setup_logging
from hpg_core.theme import (
    COLORS,
    GENRE_COLORS,
    GENRE_DEFAULT,
    PHASE_COLORS,
    PHASE_LABELS,
    TRANSITION_TYPE_COLORS,
    TRANSITION_TYPE_LABELS,
    TRANSITION_TYPE_DESCRIPTIONS,
    TRANSITION_SCORE_TEXT,
    MIN_PASSEND_PERCENT,
    transition_score_style,
    html_style_block,
    FONT_FAMILY,
)
from hpg_core.error_reporter import get_error_reporter
from hpg_core.resource_limits import filter_library_tracks as apply_resource_limits
from hpg_core.genres import PSYTRANCE_WORLD, TECHNO_WORLD, resolve_track_genre
from hpg_core import offbeat
from hpg_core.ui.display_status import (
    count_heard_transitions,
    default_transition_ratings_path,
    format_genre_display,
    format_genre_with_source,
    format_search_summary,
    format_usability_line,
    genre_contradiction_world,
    genre_source_label,
    heard_note_for_transition,
    load_heard_transition_notes,
    score_hearing_notice,
    summarize_track_usability,
)
# AUDIT-FIX F1 (2026-07-24): hpg_config war nur lokal in init_ui importiert;
# refresh_ai_providers() referenzierte es als Global -> NameError beim Aktivieren
# der KI-Checkbox (Button blieb dauerhaft deaktiviert). Import jetzt auf Modulebene.
from hpg_core import config as hpg_config
from hpg_core import candidate_choices

# H1-Fix (Audit 2026-07-17): Modul-Logger — TransitionRenderWorker.run
# referenzierte `logger` ohne Definition (NameError im Fehlerpfad)
logger = logging.getLogger(__name__)

from hpg_core.run_state import RunState, AnalysisIssue, LegacyReorderRequest, ACTIVE_RUN_STATES, map_phase_progress
from hpg_core.app_workers import (
    AIAnalysisWorker, AIDetectWorker, AITestWorker, AIPullWorker,
    DependencyCheckWorker, PlaylistGenerationWorker, VerifiedPlaylistEditWorker,
    AnalysisWorker as _AnalysisWorker, TransitionRenderWorker as _TransitionRenderWorker,
)


class AnalysisWorker(_AnalysisWorker):
    """Kompatibler Einstieg mit den Diensten der Anwendung."""

    _create_analyzer = staticmethod(lambda: ParallelAnalyzer())
    _filter_tracks = staticmethod(lambda tracks: apply_resource_limits(tracks))
    _error_reporter = staticmethod(lambda: get_error_reporter())


class TransitionRenderWorker(_TransitionRenderWorker):
    """Kompatibler Einstieg für vorhandene App-Verbraucher."""

    _error_reporter = staticmethod(lambda: get_error_reporter())


GUI_SETTINGS_SCHEMA_VERSION = 1
GUI_SETTINGS_KEY = "ui_state/v1"
TRACK_FILE_PATH_ROLE = Qt.ItemDataRole.UserRole.value + 1


def _pair_reason(pairs, index):
    rec = pairs.get(index)
    return ungeplant_begruendung([rec], index if hasattr(rec, "index") else 0)


def _mixpunkt_items(index: int, track, recs) -> tuple:
    """Zwei QTableWidgetItems (Mix-In, Mix-Out) mit Quelle als Tooltip."""
    pairs = recs if isinstance(recs, dict) else recommendations_by_index(recs)
    mix_in, q_in = _table_point(pairs, index - 1, "mix_in_b", getattr(track, "mix_in_point", None))
    mix_out, q_out = _table_point(pairs, index, "mix_out_a", getattr(track, "mix_out_point", None))
    bpm = float(getattr(track, "bpm", 0.0) or 0.0)

    def bars(sek, fallback):
        if sek < 0:
            return fallback
        return seconds_to_bars(sek, bpm) if bpm > 0 else fallback

    in_item = QTableWidgetItem(format_mix_point_display(mix_in, bars(mix_in, getattr(track, "mix_in_bars", 0))))
    out_item = QTableWidgetItem(format_mix_point_display(mix_out, bars(mix_out, getattr(track, "mix_out_bars", 0))))
    in_item.setToolTip(f"Quelle: {q_in}")
    out_item.setToolTip(f"Quelle: {q_out}")
    for item, source, boundary in ((in_item, q_in, index - 1), (out_item, q_out, index)):
        if source == "Ungeplant (Analysewert)":
            item.setText(item.text() + " · Vorschlag")
            item.setToolTip(
                "Analyse-Vorschlag: für dieses Nachbarpaar nicht freigegeben.\n"
                + _pair_reason(pairs, boundary)
            )
    return in_item, out_item


# AUDIT-FIX N2 (2026-07-26): Laufende Peak-Worker werden auf Modulebene
# referenziert — bewusst NICHT als Kind des Widgets. Sonst zerstoert der
# Widget-Destruktor (START OVER / Playlist-Reorder entsorgt die Preview-
# Widgets per deleteLater) einen noch laufenden QThread:
# "QThread: Destroyed while thread is still running".
from hpg_core.ui.preview_widgets import (
    _PEAK_WORKERS,
    _PeakWorker,
    _cleanup_peak_worker,
    stop_peaks,
    WaveformWidget,
    PreviewPositionSlider,
    TransitionPreviewWidget,
)


class AdvancedParametersWidget(QWidget):
    """Widget for algorithm-specific advanced parameters."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.init_ui()

    def init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)
        left = QVBoxLayout()
        left.setSpacing(4)
        right = QVBoxLayout()
        right.setSpacing(4)
        layout.addLayout(left, 1)
        layout.addLayout(right, 1)

        self.energy_group, energy, self.energy_strategy_hint = self._group(left, "Energieverlauf")
        self.energy_direction = Choice(columns=2)
        for label, value in (("Automatisch", "Auto"), ("Aufbauen", "Build Up"),
                             ("Abbauen", "Cool Down"), ("Halten", "Maintain")):
            self.energy_direction.addItem(label, value)
        self._parameter(energy, "Richtung", "energy_direction", self.energy_direction)
        self.peak_position_slider = self._stepper(40, 80, 70, suffix=" %")
        self.peak_position_label = self._parameter(
            energy, "Höhepunkt bei", "peak_position", self.peak_position_slider
        )
        self.target_energy_enabled = BoolChoice()
        self.target_energy_enabled.toggled.connect(self._target_energy_mode_changed)
        self.energy_direction.currentIndexChanged.connect(self._target_energy_mode_changed)
        self._parameter(energy, "Feste Zielenergie", "target_energy_enabled", self.target_energy_enabled)
        self.target_energy_slider = self._stepper(0, 100, 70)
        self.target_energy_label = self._parameter(
            energy, "Zielenergie (0–100)", "target_energy", self.target_energy_slider
        )

        self.harmony_group, harmony, self.harmony_strategy_hint = self._group(left, "Harmonische Übergänge")
        self.harmonic_strictness = self._stepper(1, 10, 7, big_step=0)
        self.harmony_label = self._parameter(harmony, "Strenge (1–10)", "harmonic_strictness", self.harmonic_strictness)
        self.allow_experimental = BoolChoice(True)
        self._parameter(harmony, "Experimentelle Übergänge", "allow_experimental", self.allow_experimental)

        self.genre_group, genre, self.genre_strategy_hint = self._group(left, "Genre Flow")
        self.genre_mixing = BoolChoice(True)
        self.genre_mixing.toggled.connect(self._refresh_genre_weight_state)
        self._parameter(genre, "Genrewechsel erlauben", "genre_mixing", self.genre_mixing)
        self.genre_weight = self._stepper(0, 100, 30, suffix=" %")
        self.genre_weight_label = self._parameter(genre, "Genre-Ähnlichkeit zählt", "genre_weight", self.genre_weight)
        left.addStretch()

        self.transition_weight_group, weights, hint = self._group(right, "Was zählt bei den Mixpunkten?")
        hint.setText("Gilt für alle Strategien. Änderungen wirken ab dem nächsten Lauf.")
        self.transition_weight_sliders = {}
        self._transition_weight_values = {}
        for key, label, value in (
            ("kandidaten_groove_weight", "Groove", 26),
            ("kandidaten_bass_weight", "Bassdruck", 7),
            ("kandidaten_timbre_weight", "Klangfarbe", 4),
            ("kandidaten_mood_weight", "Stimmung", 4),
            ("kandidaten_loudness_weight", "Lautheit", 6),
        ):
            stepper = self._stepper(0, 99, value, suffix=" %")
            stepper.valueChanged.connect(
                lambda _value, key=key: self._on_transition_weight_value_changed(key)
            )
            self.transition_weight_sliders[key] = stepper
            self._parameter(weights, label, key, stepper)
        reset = QPushButton("Eigene Werte verwerfen")
        reset.clicked.connect(self._on_transition_weights_reset)
        self._parameter(weights, "", "weights_reset", reset)
        self.transition_weight_status = QLabel()
        self.transition_weight_status.setWordWrap(True)
        weights.addWidget(self.transition_weight_status)
        self.transition_weight_status.setText(
            "Änderungen wirken ab dem nächsten Lauf."
            + self._lade_transition_regler() + self._praeferenz_hinweis()
        )
        right.addStretch()

        # AI Provider Selection — Auto-Detect & Auto-Start (Ollama / LM Studio)
        # Vom ai_launcher erkannte Werte; vom Detect-Worker befuellt.
        self.detected_base_url = None
        self.detected_provider = None
        self.detected_active_model = None
        self._ai_detect_worker = None
        self._ai_detect_workers: list[AIDetectWorker] = []
        self._test_worker = None
        self._pull_worker = None

        self.provider_group = QGroupBox(self)
        provider_outer = QVBoxLayout(self.provider_group)
        provider_outer.setSpacing(8)

        self.ai_enabled_checkbox = QCheckBox("Optionale KI-Metadaten aktivieren")
        self.ai_enabled_checkbox.setChecked(False)
        self.ai_enabled_checkbox.setToolTip(
            "Optionales lokales LLM für Mood/Subgenre. Die Audioanalyse und "
            "Playlist-Erzeugung funktionieren vollständig ohne KI."
        )
        provider_outer.addWidget(self.ai_enabled_checkbox)

        # Row 1: Radios (Ollama / LM Studio)
        radio_layout = QHBoxLayout()
        self.ollama_radio = QRadioButton("Ollama")
        self.lmstudio_radio = QRadioButton("LM Studio")

        from hpg_core import config as hpg_config
        if hpg_config.AI_PROVIDER == "LM Studio":
            self.lmstudio_radio.setChecked(True)
        else:
            self.ollama_radio.setChecked(True)

        # Connect signals to automatically refresh when switching provider
        self.ollama_radio.toggled.connect(lambda checked: self.refresh_ai_providers() if checked else None)
        self.lmstudio_radio.toggled.connect(lambda checked: self.refresh_ai_providers() if checked else None)

        radio_layout.addWidget(self.ollama_radio)
        radio_layout.addWidget(self.lmstudio_radio)
        provider_outer.addLayout(radio_layout)

        # Row 2: Model Selection Label & ComboBox
        model_layout = QHBoxLayout()
        model_label = QLabel("Lokales KI-Textmodell:")
        self.model_combo = Choice()
        self.model_combo.setPlaceholderText("KI erkennen, um Modelle zu laden")
        self.model_combo.currentTextChanged.connect(self._on_model_changed)

        model_layout.addWidget(model_label)
        model_layout.addWidget(self.model_combo, 1)
        provider_outer.addLayout(model_layout)

        # Row 3: Status label
        self.ai_status_label = QLabel("KI: noch nicht geprüft")
        self.ai_status_label.setWordWrap(True)
        self.ai_status_label.setStyleSheet("font-size: 11px;")
        provider_outer.addWidget(self.ai_status_label)

        # Row 4: Buttons (AI erkennen / starten + Modell testen)
        btn_layout = QHBoxLayout()
        self.ai_refresh_btn = QPushButton("AI erkennen / starten")
        self.ai_refresh_btn.clicked.connect(self.refresh_ai_providers)

        self.test_ai_btn = QPushButton("Modell testen")
        self.test_ai_btn.clicked.connect(self.test_ai_connection)
        self.test_ai_btn.setEnabled(False) # Initial deaktiviert, bis AI bereit ist

        btn_layout.addWidget(self.ai_refresh_btn)
        btn_layout.addWidget(self.test_ai_btn)
        provider_outer.addLayout(btn_layout)

        # Tooltips für AI Provider Widget
        self.provider_group.setToolTip("Konfiguriere deinen lokalen KI-Provider (Ollama oder LM Studio) für Mood- und Subgenre-Tags aus vorhandenen Track-Metadaten.")
        self.ollama_radio.setToolTip("Nutze Ollama als lokalen KI-Dienst. Läuft sehr stabil auf AMD-Grafikkarten unter Windows.")
        self.lmstudio_radio.setToolTip("Nutze LM Studio als lokalen KI-Dienst. Perfekt für detaillierte Modellkonfigurationen.")
        self.model_combo.setToolTip("LM Studio: technische Vorauswahl nach Textfähigkeit und VRAM-Budget. Erst 'Modell testen' prüft eine echte Schemaantwort. HPG sendet Metadaten, keine Audiodateien; das ist kein Nachweis für Audioverstehen.")
        self.ai_refresh_btn.setToolTip("Sucht lokale KI-Instanzen und deren verfügbare Textmodelle.")
        self.test_ai_btn.setToolTip("Führt einen Test-Prompt aus, um die Antwortgeschwindigkeit und Richtigkeit des Modells zu prüfen.")

        self._ai_controls = [
            self.ollama_radio,
            self.lmstudio_radio,
            self.model_combo,
            self.ai_refresh_btn,
            self.test_ai_btn,
        ]
        self.ai_enabled_checkbox.toggled.connect(self._set_ai_enabled)
        self.ai_strategy_hint = QLabel()
        self.ai_strategy_hint.setWordWrap(True)
        provider_outer.insertWidget(1, self.ai_strategy_hint)
        self._set_ai_enabled(False)

        self.provider_group.hide()

    @staticmethod
    def _group(column, title):
        group = QGroupBox(title)
        group.setProperty("parameterGroup", True)
        column.addWidget(group)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(6, 3, 6, 5)
        layout.setSpacing(3)
        hint = QLabel()
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return group, layout, hint

    @staticmethod
    def _stepper(minimum, maximum, value, **options):
        control = Stepper(**options)
        control.setRange(minimum, maximum)
        control.setValue(value)
        return control

    @staticmethod
    def _parameter(layout, title, key, control):
        row = QHBoxLayout()
        row.setSpacing(4)
        label = QLabel(title)
        tip = InfoTip(key)
        control.setAccessibleName(title or control.text())
        control.setToolTip(tooltip_html(key))
        if title:
            row.addWidget(label)
            row.addWidget(tip)
            row.addStretch()
            row.addWidget(control)
        else:
            row.addWidget(control)
            row.addWidget(tip)
            row.addStretch()
        layout.addLayout(row)
        return label

    def _on_transition_weight_value_changed(self, changed_key=None) -> None:
        """Schreibt nur, wenn der Wert nicht gerade gezogen wird.

        Deckt Tastatureingabe und setValue() ab; beim Ziehen mit der Maus
        uebernimmt sliderReleased, damit nicht jede Zwischenposition auf die
        Platte geht.
        """
        if any(s.isSliderDown() for s in self.transition_weight_sliders.values()):
            return
        self._on_transition_weight_changed(changed_key)

    def _on_transition_weight_changed(self, changed_key=None) -> None:
        """Schreibt die Regler in die Override-Datei und verwirft den Cache.

        Gewichte liegen ausserhalb des Analyse-Caches — eine Aenderung kostet
        deshalb nur ein Neuberechnen der Scores, keine Neuanalyse. Die
        Kompatibilitaets-Caches in playlist.py sind ausserhalb von
        generate_playlist None und brauchen kein Zutun.
        """
        from hpg_core.tolerances import write_overrides_atomically

        # Die Slider zeigen ganze Prozent. Unveraenderte Werte bleiben intern
        # dennoch exakt (z. B. 0.264 statt 0.26), damit eine Aenderung an
        # einem Regler nicht die vier anderen unbemerkt rundet.
        gewichte = dict(self._transition_weight_values)
        if changed_key in self.transition_weight_sliders:
            gewichte[changed_key] = (
                self.transition_weight_sliders[changed_key].value() / 100.0
            )
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or not 0.0 <= float(value) < 1.0
            for value in gewichte.values()
        ):
            self.transition_weight_status.setText(
                "Kandidaten-Gewichte ungültig: Werte müssen endlich und "
                "mindestens 0 und unter 100 % sein."
                + self._lade_transition_regler()
            )
            return
        try:
            write_overrides_atomically(kandidaten_gewichte=gewichte)
        except (ValueError, OSError) as exc:
            prefix = (
                "Gewichte ungültig"
                if isinstance(exc, ValueError)
                else "Gewichte nicht gespeichert"
            )
            self.transition_weight_status.setText(
                f"{prefix}; vorheriger Stand blieb aktiv: {exc}"
                + self._lade_transition_regler()
            )
            return
        gewicht_hinweis = self._lade_transition_regler()
        self.transition_weight_status.setText(
            "Kandidaten-Toleranzbasis gespeichert — wirkt ab dem nächsten Lauf."
            + gewicht_hinweis
            + self._praeferenz_hinweis()
        )

    @staticmethod
    def _praeferenz_hinweis() -> str:
        """Hörtest-Praeferenzen (candidate_preferences.json) schlagen den
        Kandidaten-Regler je Genre — das soll der Nutzer sehen."""
        try:
            from hpg_core.candidate_preferences import load_candidate_preferences
            genres = sorted(g for g, e in load_candidate_preferences().items() if e.get("gewichte"))
        except Exception:  # noqa: BLE001 - Hinweis ist Beiwerk
            return ""
        if not genres:
            return ""
        return (" Hörtest-Override aktiv für: " + ", ".join(genres)
                + " — die editierbare Kandidaten-Toleranzbasis wirkt dort nicht.")

    def _on_transition_weights_reset(self) -> None:
        """Entfernt nur Kandidaten-Overrides; Track-Werte bleiben erhalten."""
        from hpg_core.tolerances import remove_candidate_overrides

        try:
            entfernt = remove_candidate_overrides()
        except (OSError, ValueError, TypeError) as exc:
            self.transition_weight_status.setText(
                f"Eigene Kandidaten-Werte nicht verworfen; vorheriger Stand blieb aktiv: {exc}"
            )
            return
        gewicht_hinweis = self._lade_transition_regler()
        if entfernt:
            text = (
                "Eigene Kandidaten-Toleranzbasis verworfen — die Standardbasis ist wieder aktiv; "
                "Track-Gewichte blieben unverändert."
            )
        else:
            text = "Keine eigene Kandidaten-Toleranzbasis vorhanden — Standardbasis ist aktiv."
        self.transition_weight_status.setText(
            text + gewicht_hinweis + self._praeferenz_hinweis()
        )

    def _lade_transition_regler(self) -> str:
        """Befuellt die Regler aus dem tatsaechlich wirksamen Stand.

        Ohne das zeigen die Regler ihre hartkodierten Startwerte, waehrend
        real die gelernten oder zuvor gespeicherten Gewichte gelten — der
        erste Klick wuerde dann ungewollt einen ganz anderen Zustand
        schreiben.
        """
        from hpg_core.genres import CANONICAL_GENRES
        from hpg_core.tolerances import get_tolerances

        profile = {
            genre: get_tolerances(genre)
            for genre in CANONICAL_GENRES
        }
        referenz_genre = CANONICAL_GENRES[0]
        wirksam = profile[referenz_genre]
        for schluessel, slider in self.transition_weight_sliders.items():
            exakt = float(wirksam.get(schluessel, 0.0))
            self._transition_weight_values[schluessel] = exakt
            slider.blockSignals(True)
            slider.setValue(int(round(exakt * 100)))
            slider.blockSignals(False)

        abweichendes_genre = next(
            (
                genre
                for genre in CANONICAL_GENRES[1:]
                if any(
                    not math.isclose(
                        float(profile[genre].get(schluessel, 0.0)),
                        float(wirksam.get(schluessel, 0.0)),
                        rel_tol=0.0,
                        abs_tol=1e-6,
                    )
                    for schluessel in self.transition_weight_sliders
                )
            ),
            None,
        )
        if abweichendes_genre is None:
            return ""
        return (
            " Genre-spezifische Kandidatengewichte aktiv; Regler zeigen "
            f"{referenz_genre}. Erste Abweichung: {abweichendes_genre}. Eine "
            "Änderung setzt die fünf sichtbaren Werte global; die fünf "
            "versteckten Verhältnisse bleiben je Genre erhalten."
        )

    # ----- AI Provider Auto-Detect / Auto-Start -----

    def _set_ai_enabled(self, enabled):
        for control in self._ai_controls:
            control.setEnabled(enabled)
        if not enabled:
            for worker in (
                self._ai_detect_worker,
                self._test_worker,
                self._pull_worker,
            ):
                if worker and worker.isRunning():
                    worker.requestInterruption()
            self._set_ai_hint(False)
            self.test_ai_btn.setEnabled(False)
            self.ai_status_label.setText("KI deaktiviert (deterministischer Kernlauf)")
            return
        self._set_ai_hint(True)
        self.refresh_ai_providers()

    def _set_ai_hint(self, enabled):
        """Kennzeichnet den optionalen KI-Bereich eindeutig als aktiv oder gesperrt."""
        if enabled:
            self.ai_strategy_hint.setText(
                f"<span style='color: {COLORS['accent_success']};'>● AKTIV</span> "
                "Lokale KI kann konfiguriert werden."
            )
            self.provider_group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )
        else:
            self.ai_strategy_hint.setText(
                "<span style='color: #FFD740;'>● OPTIONAL / GESPERRT</span> "
                "Aktiviere oben die KI-Metadaten, um Provider und Modell zu wählen."
            )
            self.provider_group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )

    @staticmethod
    def _strategies_for_parameter(parameter):
        """Liefert die Strategien, welche einen Parameter tatsaechlich auswerten."""
        return [
            name for name, supported in SUPPORTED_STRATEGY_PARAMETERS.items()
            if parameter in supported
        ]

    def _cleanup_ai_worker(self, attr_name, worker):
        """Gibt eine beendete AI-Hilfsinstanz frei, wenn sie noch aktuell ist."""
        if attr_name == "_ai_detect_worker":
            self._ai_detect_workers = [
                item for item in self._ai_detect_workers if item is not worker
            ]
        if getattr(self, attr_name, None) is worker:
            setattr(self, attr_name, None)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _set_strategy_control_state(self, group, hint, controls, parameter, strategy):
        """Setzt Bedienbarkeit, Farbe und begruendenden Hinweis eines Bereichs."""
        enabled = parameter in SUPPORTED_STRATEGY_PARAMETERS.get(strategy, set())
        for control in controls:
            control.setEnabled(enabled)

        compatible = ", ".join(self._strategies_for_parameter(parameter))
        if enabled:
            hint.setText(
                f"<span style='color: {COLORS['accent_success']};'>● AKTIV</span> "
                f"Wird von <b>{strategy}</b> verwendet."
            )
            group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )
        else:
            reason = (
                f"<span style='color: {COLORS['accent_warning']};'>● IN DIESER STRATEGIE GESPERRT</span> "
                f"<b>{strategy}</b> wertet diese Einstellung nicht aus. "
                f"Verfügbar mit: {compatible}."
            )
            hint.setText(reason)
            group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )

    def refresh_ai_providers(self):
        """Startet den Hintergrund-Detect-Worker (kein UI-Block)."""
        if not self.ai_enabled_checkbox.isChecked():
            return
        preferred = "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
        provider_changed = (
            self.detected_provider is not None
            and self.detected_provider != preferred
        )
        if self.detected_provider != preferred:
            # Ein Endpoint gehoert immer zum Provider, der ihn geliefert hat.
            # Bis die neue Erkennung abgeschlossen ist, darf der naechste Lauf
            # deshalb weder Provider noch URL der vorherigen Auswahl verwenden.
            self.detected_provider = None
            self.detected_base_url = None
        if provider_changed:
            # Modellnamen sind ebenfalls providerspezifisch. Ein fremder Name
            # wuerde beim Zielprovider als automatischer Downloadauftrag gelten.
            self.model_combo.blockSignals(True)
            self.model_combo.clear()
            self.model_combo.setPlaceholderText("KI erkennen, um Modelle zu laden")
            self.model_combo.blockSignals(False)
            self.detected_active_model = None
        preferred_model = (
            None
            if provider_changed
            else self.model_combo.currentText().strip() or hpg_config.AI_MODEL
        )
        if self._ai_detect_worker and self._ai_detect_worker.isRunning():
            if (
                self._ai_detect_worker.preferred == preferred
                and self._ai_detect_worker.preferred_model == preferred_model
                and not self._ai_detect_worker.isInterruptionRequested()
            ):
                return
            # Provider/Modell wurde waehrend der Erkennung geaendert. Der alte
            # Worker darf sein Ergebnis dank Source-Guard nicht mehr anwenden.
            self._ai_detect_worker.requestInterruption()

        self.ai_status_label.setText("AI: suche & starte Provider ...")
        self.ai_refresh_btn.setEnabled(False)

        worker = AIDetectWorker(
            preferred=preferred, preferred_model=preferred_model, parent=self
        )
        self._ai_detect_workers.append(worker)
        self._ai_detect_worker = worker
        worker.detected.connect(
            lambda status, source=worker: self._on_ai_detected(status, source)
        )
        worker.finished.connect(
            lambda source=worker: self._cleanup_ai_worker(
                "_ai_detect_worker", source
            )
        )
        worker.start()

    def _on_ai_detected(self, status, source_worker=None):
        """Befuellt UI mit erkanntem Provider + real installierten Modellen."""
        if (
            source_worker is not None
            and source_worker is not self._ai_detect_worker
        ):
            return
        if not self.ai_enabled_checkbox.isChecked():
            return
        self.ai_refresh_btn.setEnabled(True)

        if not status or not getattr(status, "running", False):
            self.ai_status_label.setText(
                "AI: kein Provider erreichbar (Ollama/LM Studio nicht installiert/gestartet)"
            )
            self.detected_base_url = None
            self.test_ai_btn.setEnabled(False)
            return

        self.test_ai_btn.setEnabled(True)

        # Provider-Radio passend setzen (Signale blockieren, um unendliche Worker-Loops zu vermeiden)
        self.lmstudio_radio.blockSignals(True)
        self.ollama_radio.blockSignals(True)
        if status.name == "LM Studio":
            self.lmstudio_radio.setChecked(True)
        else:
            self.ollama_radio.setChecked(True)
        self.lmstudio_radio.blockSignals(False)
        self.ollama_radio.blockSignals(False)

        if not status.models:
            self.model_combo.blockSignals(True)
            self.model_combo.clear()
            self.model_combo.setPlaceholderText("Keine verfuegbaren Modelle")
            self.model_combo.blockSignals(False)
            self.detected_base_url = status.base_url
            self.detected_provider = status.name
            self.detected_active_model = None
            self.test_ai_btn.setEnabled(False)
            self.ai_status_label.setText(
                f"KI-Server erreichbar — {status.name}: keine verfuegbaren Modelle."
            )
            return

        # Combo mit den vom lokalen Provider gemeldeten Modellen fuellen
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(status.models)
        if status.active_model and status.active_model in status.models:
            self.model_combo.setCurrentText(status.active_model)
        else:
            self.model_combo.setCurrentIndex(-1)
            self.model_combo.setPlaceholderText("Bitte ein verfügbares Modell auswählen")
        self.model_combo.blockSignals(False)

        # Erkannte Werte merken (vom AIAnalysisWorker genutzt)
        self.detected_base_url = status.base_url
        self.detected_provider = status.name
        self.detected_active_model = status.active_model or self.model_combo.currentText()
        self.test_ai_btn.setEnabled(bool(self.detected_active_model))

        # Port aus Endpoint extrahieren für Statusanzeige
        port = ""
        m = re.search(r":(\d+)/", status.base_url or "")
        if m:
            port = f" :{m.group(1)}"
        self.ai_status_label.setText(
            f"KI-Server erreichbar — {status.name}{port} · {len(status.models)} Modelle · "
            f"ausgewählt: {self.detected_active_model or 'keines – bitte Modell wählen'}. GPU und Text-Eignung ungeprüft."
        )

    def _on_model_changed(self, model_name):
        """Wird aufgerufen, wenn der Benutzer ein anderes Modell auswaehlt."""
        if not model_name:
            return
        self.detected_active_model = model_name
        provider = "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
        if not any(worker and worker.isRunning() for worker in (
            self._test_worker, self._pull_worker, self._ai_detect_worker,
        )):
            self.test_ai_btn.setEnabled(
                self.ai_enabled_checkbox.isChecked()
                and bool(self.detected_base_url)
                and self.detected_provider == provider
            )
        port = ""
        if self.detected_base_url:
            m = re.search(r":(\d+)/", self.detected_base_url)
            if m:
                port = f" :{m.group(1)}"

        num_models = self.model_combo.count()
        self.ai_status_label.setText(
            f"KI-Auswahl — {provider}{port} · {num_models} Modelle · "
            f"{self.detected_active_model}. GPU und Text-Eignung erneut prüfen."
        )

    def test_ai_connection(self):
        """Sendet eine Test-Anfrage an den ausgewaehlten Provider."""
        if not self.ai_enabled_checkbox.isChecked():
            return
        if self._test_worker and self._test_worker.isRunning():
            return
        provider = "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
        model = self.model_combo.currentText().strip()
        if not model:
            QMessageBox.warning(self, "Modell testen", "Bitte waehle zuerst ein Modell aus.")
            return

        self.test_ai_btn.setEnabled(False)
        self.ai_refresh_btn.setEnabled(False)
        self.ai_status_label.setText("AI: Testanfrage laeuft...")

        base_url = self.detected_base_url
        worker = AITestWorker(provider, model, base_url, parent=self)
        self._test_worker = worker
        worker.test_finished.connect(
            lambda success, response_text, responded_model, latency, source=worker:
            self._on_test_finished(
                success, response_text, responded_model, latency, source
            )
        )
        worker.finished.connect(
            lambda source=worker: self._cleanup_ai_worker("_test_worker", source)
        )
        worker.start()

    def _on_test_finished(
        self, success, response_text, responded_model, latency, source_worker=None
    ):
        """Verarbeitet das Ergebnis des AI-Verbindungstests."""
        if (
            source_worker is not None
            and source_worker is not self._test_worker
        ):
            return
        if not self.ai_enabled_checkbox.isChecked():
            return
        if source_worker is not None:
            selected_provider = (
                "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
            )
            current_snapshot = (
                selected_provider,
                self.model_combo.currentText().strip(),
                self.detected_base_url,
            )
            worker_snapshot = (
                source_worker.provider,
                source_worker.model,
                source_worker.base_url,
            )
            if worker_snapshot != current_snapshot:
                detect_running = (
                    self._ai_detect_worker is not None
                    and self._ai_detect_worker.isRunning()
                )
                if not detect_running:
                    self.ai_refresh_btn.setEnabled(True)
                    self.test_ai_btn.setEnabled(
                        self.ai_enabled_checkbox.isChecked()
                        and bool(current_snapshot[1])
                        and bool(self.detected_base_url)
                        and self.detected_provider == selected_provider
                    )
                return
        self.test_ai_btn.setEnabled(True)
        self.ai_refresh_btn.setEnabled(True)

        provider = "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
        port = ""
        if self.detected_base_url:
            m = re.search(r":(\d+)/", self.detected_base_url)
            if m:
                port = f" :{m.group(1)}"

        # Statustext aktualisieren
        self.ai_status_label.setText(
            (f"KI-Antwort erhalten — {provider}{port} · {responded_model}. "
             "GPU und Musikverständnis damit nicht nachgewiesen.")
            if success else f"KI-Prüfung fehlgeschlagen: {response_text}"
        )

        if success:
            QMessageBox.information(
                self,
                "AI-Verbindungstest erfolgreich",
                f"Echte Antwort vom lokalen LLM erhalten!\n\n"
                f"Provider: {provider}\n"
                f"Modell: {responded_model}\n"
                f"Antwort: \"{response_text}\"\n"
                f"Antwortzeit (Latenz): {latency:.2f} s\n\n"
                f"Du kannst jetzt mit der Playlist-Generierung beginnen!"
            )
        else:
            # Pruefen, ob das Modell auf Ollama fehlt
            is_not_found = False
            if provider == "Ollama":
                err_lower = response_text.lower()
                if "not found" in err_lower or "404" in err_lower or "does not exist" in err_lower:
                    is_not_found = True

            if is_not_found:
                reply = QMessageBox.question(
                    self,
                    "Modell herunterladen?",
                    f"Das Modell '{responded_model}' wurde auf deinem Ollama-Server nicht gefunden.\n\n"
                    f"Möchtest du, dass die App das Modell automatisch über Ollama herunterlädt (pull)?\n"
                    f"(Dies kann je nach Modellgröße und Internetgeschwindigkeit 2-10 Minuten dauern. "
                    f"Die App bleibt währenddessen bedienbar, der Fortschritt wird angezeigt.)",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._start_model_pull(responded_model)
                    return

            QMessageBox.critical(
                self,
                "AI-Verbindungstest fehlgeschlagen",
                f"Fehler beim Testen des Providers {provider}!\n\n"
                f"Fehlerbeschreibung:\n{response_text}\n\n"
                f"Dauer: {latency:.2f} s\n\n"
                f"Bitte ueberpruefe, ob {provider} gestartet ist und das Modell '{responded_model}' geladen werden kann."
            )

    def _start_model_pull(self, model):
        """Startet den Download des Modells ueber Ollama im Hintergrund."""
        if self._pull_worker and self._pull_worker.isRunning():
            return
        self.test_ai_btn.setEnabled(False)
        self.ai_refresh_btn.setEnabled(False)
        self.ai_status_label.setText(f"AI: Lade '{model}' herunter (bitte warten)...")

        worker = AIPullWorker(model, parent=self)
        self._pull_worker = worker
        worker.pull_finished.connect(
            lambda success, error_msg, source=worker: self._on_pull_finished(
                success, error_msg, source
            )
        )
        worker.finished.connect(
            lambda source=worker: self._cleanup_ai_worker("_pull_worker", source)
        )
        worker.start()

    def _on_pull_finished(self, success, error_msg, source_worker=None):
        """Verarbeitet das Ende des Model-Downloads."""
        if (
            source_worker is not None
            and source_worker is not self._pull_worker
        ):
            return
        if source_worker is not None:
            selected_provider = (
                "LM Studio" if self.lmstudio_radio.isChecked() else "Ollama"
            )
            stale_result = (
                not self.ai_enabled_checkbox.isChecked()
                or source_worker.provider != selected_provider
                or source_worker.model != self.model_combo.currentText().strip()
            )
            if stale_result:
                if not self.ai_enabled_checkbox.isChecked():
                    return
                detect_running = (
                    self._ai_detect_worker is not None
                    and self._ai_detect_worker.isRunning()
                )
                if not detect_running:
                    self.ai_refresh_btn.setEnabled(True)
                    self.test_ai_btn.setEnabled(
                        bool(self.model_combo.currentText().strip())
                        and bool(self.detected_base_url)
                        and self.detected_provider == selected_provider
                    )
                return
        self.test_ai_btn.setEnabled(True)
        self.ai_refresh_btn.setEnabled(True)
        model_name = getattr(
            source_worker or self._pull_worker, "model", "unbekannt"
        )

        if success:
            self.ai_status_label.setText("AI: Download abgeschlossen. Teste Verbindung...")
            # Nach erfolgreichem Pull automatisch erneut testen
            self.test_ai_connection()
            # Nach erfolgreichem Pull die Modellliste aktualisieren
            self.refresh_ai_providers()
            QMessageBox.information(
                self,
                "Download erfolgreich",
                f"Das Modell '{model_name}' wurde erfolgreich heruntergeladen und installiert!\n\n"
                f"Der Verbindungstest wird nun automatisch gestartet. Sobald dieser erfolgreich ist, kannst du beginnen!"
            )
        else:
            self.ai_status_label.setText("AI bereit (Fehler beim Download)")
            QMessageBox.critical(
                self,
                "Download fehlgeschlagen",
                f"Fehler beim Herunterladen des Modells über Ollama!\n\n"
                f"Details:\n{error_msg}"
            )

    def get_parameters(self):
        """Return current parameter values as dict."""
        return {
            "ai_enabled": False,
            "energy_direction": self.energy_direction.currentData(),
            "peak_position": self.peak_position_slider.value(),
            "target_energy": (
                self.target_energy_slider.value()
                if (
                    self.target_energy_enabled.isEnabled()
                    and self.target_energy_enabled.isChecked()
                )
                else None
            ),
            "harmonic_strictness": self.harmonic_strictness.value(),
            "allow_experimental": self.allow_experimental.isChecked(),
            "genre_mixing": self.genre_mixing.isChecked(),
            "genre_weight": self.genre_weight.value() / 100.0,
        }

    def apply_strategy_support(self, strategy):
        """Zeigt eindeutig, welche Einstellungen die Strategie auswertet."""
        self._active_strategy = strategy
        supported = SUPPORTED_STRATEGY_PARAMETERS.get(strategy, set())
        self._refresh_energy_control_state()
        fixed_target = (
            "target_energy" in supported
            and self.target_energy_enabled.isChecked()
        )
        direction_enabled = "energy_direction" in supported and not fixed_target
        peak_enabled = self.peak_position_slider.isEnabledTo(self)
        aktive_parameter = []
        if direction_enabled:
            aktive_parameter.append("Energierichtung")
        if peak_enabled:
            aktive_parameter.append("Position des Höhepunkts")
        if "target_energy" in supported:
            aktive_parameter.append(
                "Feste Zielenergie" if fixed_target else "Zielenergie: Auto"
            )
        if aktive_parameter:
            self.energy_strategy_hint.setText(
                f"<span style='color: {COLORS['accent_success']};'>● AKTIV</span> "
                f"<b>{strategy}</b> verwendet: {', '.join(aktive_parameter)}."
                + (
                    " Verlauf und Peak-Position werden durch das konstante Ziel ersetzt."
                    if fixed_target else ""
                )
            )
            self.energy_group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )
        else:
            compatible = sorted(set(
                self._strategies_for_parameter("energy_direction")
                + self._strategies_for_parameter("peak_position")
            ))
            self.energy_strategy_hint.setText(
                f"<span style='color: {COLORS['accent_warning']};'>● IN DIESER STRATEGIE GESPERRT</span> "
                f"<b>{strategy}</b> wertet diese Einstellung nicht aus. "
                f"Verfügbar mit: {', '.join(compatible)}."
            )
            self.energy_group.setStyleSheet(
                f"QGroupBox {{ border: 1px solid {COLORS['border']}; background: {COLORS['bg_card']}; }}"
            )
        self._set_strategy_control_state(
            self.harmony_group,
            self.harmony_strategy_hint,
            [self.harmonic_strictness, self.allow_experimental],
            "harmonic_strictness",
            strategy,
        )
        self._set_strategy_control_state(
            self.genre_group,
            self.genre_strategy_hint,
            [self.genre_mixing],
            "genre_mixing",
            strategy,
        )
        self._refresh_genre_weight_state()

    def refresh_theme(self):
        if hasattr(self, "_active_strategy"):
            self.apply_strategy_support(self._active_strategy)

    def _refresh_genre_weight_state(self):
        enabled = self.genre_mixing.isEnabledTo(self) and self.genre_mixing.isChecked()
        self.genre_weight.setEnabled(enabled)
        self.genre_weight_label.setEnabled(enabled)

    def _refresh_energy_control_state(self):
        """Bildet die echte target_energy-Wechselwirkung in der UI ab."""
        strategy = getattr(self, "_active_strategy", "")
        supported = SUPPORTED_STRATEGY_PARAMETERS.get(strategy, set())
        target_supported = "target_energy" in supported
        fixed_target = target_supported and self.target_energy_enabled.isChecked()
        self.target_energy_enabled.setEnabled(target_supported)
        self.target_energy_slider.setEnabled(fixed_target)
        self.target_energy_label.setEnabled(fixed_target)
        self.energy_direction.setEnabled(
            "energy_direction" in supported and not fixed_target
        )
        peak_enabled = ("peak_position" in supported and not fixed_target
                        and (strategy != "Context Flow" or self.energy_direction.currentData() == "Auto"))
        self.peak_position_slider.setEnabled(peak_enabled)
        self.peak_position_label.setEnabled(peak_enabled)

    def _target_energy_mode_changed(self):
        strategy = getattr(self, "_active_strategy", "")
        if strategy:
            self.apply_strategy_support(strategy)
        else:
            self._refresh_energy_control_state()


# ══════════════════════════════════════════════════════════════════
# PHASE 2: Neue Layout-Widgets (Sidebar, Toolbar, StatusBar, Panels)
# ══════════════════════════════════════════════════════════════════


class QtLogSignalEmitter(QObject):
    log_written = pyqtSignal(str, str)

class QtLoggingHandler(logging.Handler):
    def __init__(self, emitter):
        super().__init__()
        self.emitter = emitter

    def emit(self, record):
        try:
            msg = self.format(record)
            level = record.levelname
            if level in ("ERROR", "CRITICAL"):
                color = "#FF3333"
            elif level == "WARNING":
                color = "#FFCC00"
            elif level == "DEBUG":
                color = "#A0A0A0" # Dezentes Hellgrau für Traces/Debugs
            else:
                color = "#00FF66" # Hellgrün für INFO
            self.emitter.log_written.emit(msg, color)
        except Exception:
            self.handleError(record)


# Globale Variable für den Logging-Emitter
global_log_emitter = QtLogSignalEmitter()


class AnalysisProgressWidget(QWidget):
    """Widget showing a 5-step status indicator, progress bar, and a live terminal log view."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)

        # 1. 5 Steps Horizontal QFrames
        steps_layout = QHBoxLayout()
        steps_layout.setSpacing(4)

        self.steps = []
        self._step_states = ["inactive"] * 5
        step_labels = [
            "📁 DATEIEN",
            "🔊 AUDIO",
            "🎛️ SORTIERUNG",
            "📊 QUALITÄT",
            "🤖 KI-METADATEN"
        ]

        for i, text in enumerate(step_labels):
            frame = QFrame()
            frame.setFrameShape(QFrame.Shape.StyledPanel)
            frame_layout = QVBoxLayout(frame)
            frame_layout.setContentsMargins(4, 6, 4, 6)

            lbl = QLabel(text)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("font-size: 12px; font-weight: bold; color: #FFFFFF;")
            frame_layout.addWidget(lbl)

            # Default state: inactive (gray)
            frame.setStyleSheet(self._get_step_style("inactive"))

            steps_layout.addWidget(frame, 1)
            self.steps.append(frame)

        self.log_details = QDialog(self)
        self.log_details.setWindowTitle("Fortschrittsterminal")
        self.log_details.resize(620, 300)
        details = QVBoxLayout(self.log_details)
        details.addLayout(steps_layout)

        # 2. Progress Bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName("Analysefortschritt")
        self.progress_bar.setFixedHeight(12)
        self.progress_bar.setFormat("0,00 %")
        progress_row = QHBoxLayout()
        progress_row.addWidget(self.progress_bar, 1)
        self.percent_label = QLabel(self.progress_bar.format())
        self.percent_label.setMinimumWidth(78)
        progress_row.addWidget(self.percent_label)
        self.log_toggle = QPushButton("Fortschrittsterminal …")
        self.log_toggle.clicked.connect(self.log_details.show)
        progress_row.addWidget(self.log_toggle)
        layout.addLayout(progress_row)

        # 3. Live Terminal
        self.terminal = QPlainTextEdit()
        self.terminal.setReadOnly(True)
        self.terminal.setMaximumBlockCount(1000)
        details.addWidget(self.terminal, 1)
        self.refresh_theme()

    def _get_step_style(self, state):
        background = {
            "working": COLORS["accent_primary"],
            "completed": COLORS["accent_success"],
        }.get(state, COLORS["bg_card"])
        return f"QFrame {{ background: {background}; border: 1px solid {COLORS['border']}; }}"

    def set_step_status(self, step_idx, state):
        if 0 <= step_idx < len(self.steps):
            self._step_states[step_idx] = state
            frame = self.steps[step_idx]
            frame.setStyleSheet(self._get_step_style(state))
            label = frame.layout().itemAt(0).widget()
            color = COLORS["text_primary"] if state == "inactive" else COLORS["text_on_accent"]
            label.setStyleSheet(f"font-size: 10px; font-weight: bold; color: {color};")

    def refresh_theme(self):
        self.progress_bar.setStyleSheet(f"""
            QProgressBar {{
                background: {COLORS["bg_card"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 6px;
            }}
            QProgressBar::chunk {{ background: {COLORS["accent_primary"]}; }}
        """)
        self.percent_label.setStyleSheet(
            f"color: {COLORS['accent_primary']}; font-size: 16px; font-weight: bold;"
        )
        self.terminal.setStyleSheet(
            f"background: {COLORS['bg_input']}; color: {COLORS['text_primary']}; "
            'font-family: Consolas, "Courier New", monospace; font-size: 11px;'
        )
        for index, state in enumerate(self._step_states):
            self.set_step_status(index, state)

    def set_progress(self, value):
        bounded = max(0.0, min(100.0, float(value)))
        self.progress_bar.setValue(int(bounded))
        self.progress_bar.setFormat(f"{bounded:.2f}".replace(".", ",") + " %")
        self.percent_label.setText(self.progress_bar.format())

    def reset_steps(self):
        for i in range(len(self.steps)):
            self.set_step_status(i, "inactive")
        self.set_progress(0)

    def stop_active_steps(self):
        for index, state in enumerate(self._step_states):
            if state == "working":
                self.set_step_status(index, "inactive")

    def append_log(self, text, color=None):
        if color:
            escaped = html_mod.escape(str(text))
            self.terminal.appendHtml(
                f'<span style="color: {color}; white-space: pre-wrap;">{escaped}</span>'
            )
        else:
            self.terminal.appendPlainText(text)
        self.terminal.moveCursor(QTextCursor.MoveOperation.End)


class LibraryPanel(QWidget):
    """Library-Panel — Ordner-Auswahl, Strategie, Parameter."""

    folder_selected = pyqtSignal(str)
    start_analysis = pyqtSignal()
    genres_ready = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.current_folder = None
        # Höchstens ein Leser läuft. Die Identität des Auftrags unterscheidet
        # auch eine erneute Anforderung desselben Ordners nach einem Wechsel.
        self._genre_read = None
        self._genre_want = None
        self._genre_folder_only = False
        self._displayed_folder_only = False
        self._genre_timer = QTimer(self)
        self._genre_timer.setInterval(50)
        self._genre_timer.timeout.connect(self._poll_genre_read)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        folder_row = QHBoxLayout()
        self.info_label = QLabel("Musikordner hier ablegen")
        self.info_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.info_label.setWordWrap(True)
        folder_row.addWidget(self.info_label, 1)
        self.select_folder_button = QPushButton("Musikordner auswählen")
        folder_row.addWidget(self.select_folder_button)
        self.track_filter = TrackFilterRow()
        folder_row.addWidget(self.track_filter.toggle)
        self.settings_toggle = QPushButton("Einstellungen ▾")
        self.settings_toggle.setCheckable(True)
        folder_row.addWidget(self.settings_toggle)
        layout.addLayout(folder_row)

        self.settings_scroll = QWidget()
        settings = QGridLayout(self.settings_scroll)
        settings.setContentsMargins(4, 4, 4, 4)
        settings.setColumnStretch(0, 1)
        self.bpm_tolerance_slider = NumberChoice([1, 2], custom=False, prefix="±")
        self.bpm_tolerance_slider.setRange(1, 2)
        self.bpm_tolerance_slider.setValue(2)
        self.verify_audio_box = BoolChoice(checked=True)
        self.three_sets_box = BoolChoice()
        self.analysis_workers_box = NumberChoice([0, 4, 8, 12, 16])
        self.analysis_workers_box.setRange(0, os.cpu_count() or 1)
        self.analysis_workers_box.setSpecialValueText("Automatisch")
        for row, (title, key, control) in enumerate((
            ("BPM-Toleranz", "bpm_tolerance", self.bpm_tolerance_slider),
            ("Nur audiogeprüfte Übergänge (alle Strategien)", "verify_audio", self.verify_audio_box),
            ("Techno-Richtung: 15, 30 und 100 Titel", "three_sets", self.three_sets_box),
            ("Analyseprozesse", "analysis_workers", self.analysis_workers_box),
        )):
            label = QLabel(title)
            label.setWordWrap(True)
            settings.addWidget(label, row, 0)
            settings.addWidget(InfoTip(key), row, 1)
            settings.addWidget(control, row, 2)
            control.setAccessibleName(title)
            control.setToolTip(tooltip_html(key))
        self.advanced_toggle = QPushButton("Erweiterte Parameter …")
        settings.addWidget(self.advanced_toggle, 4, 0, 1, 3, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.settings_scroll)
        self.settings_scroll.hide()
        self.settings_toggle.toggled.connect(self.settings_scroll.setVisible)
        self.settings_toggle.toggled.connect(
            lambda opened: self.settings_toggle.setText("Einstellungen ▴" if opened else "Einstellungen ▾")
        )

        self.strategy_combo = Choice(columns=4)
        self.strategy_combo.addItems([
            "Harmonic Flow", "Warm-Up", "Peak-Time", "Cool-Down",
            "Energy Wave", "Genre Flow", "Consistent", "Context Flow",
        ])
        layout.addWidget(self.strategy_combo)
        self.strategy_description = QLabel()
        self.strategy_description.setWordWrap(True)
        self.strategy_combo.currentTextChanged.connect(self._update_strategy_description)
        layout.addWidget(self.strategy_description)

        length_row = QHBoxLayout()
        length_row.addWidget(QLabel("Länge"))
        self.playlist_length_box = NumberChoice([15, 30, 62, 100, 0])
        self.playlist_length_box.setRange(0, 1000)
        self.playlist_length_box.setSpecialValueText("Alle")
        self.playlist_length_box.setAccessibleName("Playlist-Länge")
        self.playlist_length_box.setToolTip(
            "Jeden Song einmal verwenden oder eine Länge von 1 bis 1000 wählen. "
            "Bei Kopien zählt die am besten analysierte Datei. Verschiedene Remixe bleiben getrennt. "
            "Bei begrenzter Länge erhalten länger nicht exportierte Titel eine höhere Auswahlchance."
        )
        length_row.addWidget(self.playlist_length_box, 1)
        self.start_button = QPushButton("Playlist generieren")
        self.start_button.setObjectName("btn_primary")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_analysis.emit)
        length_row.addWidget(self.start_button)
        layout.addLayout(length_row)

        layout.addWidget(self.track_filter)
        self.track_filter.hide()

        self._usability_summary = summarize_track_usability(())
        usability_row = QHBoxLayout()
        usability_row.setSpacing(6)
        self.usability_label = QLabel("")
        self.usability_label.setWordWrap(True)
        self.usability_label.setStyleSheet(f"QLabel {{ color: {COLORS['text_secondary']}; font-size: 11px; }}")
        self.usability_label.hide()
        usability_row.addWidget(self.usability_label, 1)
        self.blocked_details_button = QPushButton("Gesperrte Titel …")
        self.blocked_details_button.setEnabled(False)
        self.blocked_details_button.hide()
        self.blocked_details_button.clicked.connect(self._show_blocked_tracks)
        usability_row.addWidget(self.blocked_details_button)
        layout.addLayout(usability_row)

        self.progress_widget = AnalysisProgressWidget()
        layout.addWidget(self.progress_widget)
        self.advanced_params = AdvancedParametersWidget(self)
        self.advanced_params.hide()
        self._update_strategy_description()

    def _update_strategy_description(self):
        strategy = self.strategy_combo.currentText()
        descriptions = {
            "Harmonic Flow": "Harmonische Übergänge nach dem Camelot-Rad mit vorausschauender Reihenfolgeplanung.",
            "Peak-Time": "Energiehöhepunkt an der gewünschten Position mit harmonischer Glättung.",
            "Genre Flow": "Übergänge zwischen verwandten Genres mit möglichst gleichmäßiger Energie.",
            "Energy Wave": "Abwechselnde Energiephasen für einen wellenförmigen Setverlauf.",
            "Warm-Up": "Schrittweiser Aufbau von Tempo und Energie.",
            "Cool-Down": "Schrittweiser Abbau von Tempo und Energie.",
            "Consistent": "Möglichst geringe Tempo- und Energiesprünge mit harmonischer Passung.",
            "Context Flow": "Berücksichtigt Setphasen, Energieziele, Verlauf und Genreabwechslung; vermeidet gleichartige Tracks direkt hintereinander.",
        }
        self.strategy_description.setText(
            descriptions.get(strategy, "Keine Beschreibung verfügbar.")
        )
        if hasattr(self, "advanced_params"):
            self.advanced_params.apply_strategy_support(strategy)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() and os.path.isabs(url.toLocalFile())
               for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if not url.isLocalFile() or not os.path.isabs(path):
                continue
            path = os.path.normpath(path)
            if os.path.isdir(path):
                if self.set_folder_path(path):
                    event.acceptProposedAction()
                else:
                    event.ignore()
                break

    @staticmethod
    def _is_hpg_folder(path):
        folder = Path(os.path.realpath(path))
        executable = sys.executable if getattr(sys, "frozen", False) else __file__
        program = Path(os.path.realpath(executable)).parent
        return (
            folder == program or folder in program.parents
            or (folder / "HarmonicPlaylistGenerator.exe").is_file()
            or any((base / "main.py").is_file() and (base / "hpg_core" / "caching.py").is_file()
                   for base in (folder, *folder.parents))
        )

    def set_folder_path(self, path, *, folder_only=False):
        """Programmatically set folder path."""
        if os.path.isdir(path):
            if not os.access(path, os.R_OK):
                self.info_label.setText(f"Keine Leseberechtigung: {path}")
                return False
            if self._is_hpg_folder(path):
                # Die Wartung erhält ihre eigenen Ordner über die Kommandozeile.
                if sys.argv[1:2] in (["--prepare-library"], ["--verify-library-cache"]):
                    return False
                answer = QMessageBox.warning(
                    self, "HPG-Ordner als Musikordner?",
                    f"{path}\n\nDieser Pfad umfasst HPG oder gehört zum Projekt. Die Analyse durchsucht auch "
                    "alle Unterordner und kann dadurch Testdateien erfassen.\n\n"
                    "Diesen Ordner trotzdem als Musikordner verwenden?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return False
            previous = self.current_folder
            self.current_folder = path
            self.info_label.setText(path)
            self.info_label.setToolTip(path)
            self.start_button.setEnabled(True)
            self._read_genres(path, previous, folder_only)
            self.folder_selected.emit(path)
            return True
        return False

    def _read_genres(self, path, previous, folder_only=False):
        """Liest die Genres nebenher; ein langsamer Cache haelt die GUI nicht auf."""
        self._genre_folder_only = folder_only
        same = previous is not None and os.path.normcase(previous) == os.path.normcase(path)
        if not same:
            self.track_filter.set_loading()
            self._usability_summary = summarize_track_usability(())
            self.usability_label.setText("Titelstatus wird gelesen …")
            self.usability_label.show()
            self.blocked_details_button.setEnabled(False)
            self.blocked_details_button.hide()
        elif self._genre_want is not None:
            same = self._genre_want[1]
        self._genre_want = (path, same, folder_only)
        if self._genre_read is None or not self._genre_read[0].is_alive():
            self._start_genre_read(path, folder_only)
        self._genre_timer.start()

    def _start_genre_read(self, path, folder_only):
        result = []
        def read():
            tracks = cached_folder_tracks(path, folder_only=True) if folder_only else cached_folder_tracks(path)
            result.append(tracks)

        thread = threading.Thread(
            target=read, daemon=True,
        )
        self._genre_read = (thread, result, self._genre_want)
        thread.start()

    def _poll_genre_read(self):
        if self._genre_read is None or self._genre_want is None or self._genre_read[0].is_alive():
            return
        _, result, request = self._genre_read
        self._genre_read = None
        path, same, folder_only = self._genre_want
        if request is not self._genre_want:
            # Veraltete Antwort verwerfen und den letzten Wunsch lesen.
            self._start_genre_read(path, folder_only)
            return
        self._stop_genre_read()
        tracks = result[0] if result else None
        if tracks is not None or not same or folder_only != self._displayed_folder_only:
            self.track_filter.set_tracks(tracks or [], same_library=same)
            self._update_usability(tracks or [])
            self._displayed_folder_only = folder_only
        self.genres_ready.emit(path)

    def _stop_genre_read(self):
        """Offenen Wunsch verwerfen; ein laufender Scan bleibt vermerkt."""
        self._genre_timer.stop()
        self._genre_want = None

    def show_analyzed_genres(self, tracks):
        """Das Analyseergebnis ist vollstaendiger als jede Antwort aus dem Cache."""
        self._stop_genre_read()
        self.track_filter.set_tracks(tracks, same_library=True)
        self._update_usability(tracks)
        self._displayed_folder_only = False

    def _update_usability(self, tracks):
        self._usability_summary = summarize_track_usability(tracks or ())
        has_tracks = self._usability_summary.total > 0
        self.usability_label.setText(format_usability_line(self._usability_summary) if has_tracks else "")
        self.usability_label.setVisible(has_tracks)
        has_blocked = self._usability_summary.blocked > 0
        self.blocked_details_button.setEnabled(has_blocked)
        self.blocked_details_button.setVisible(has_blocked)

    def _build_blocked_tracks_dialog(self):
        summary = self._usability_summary
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Gesperrte Titel ({summary.blocked})")
        dialog.resize(1060, 500)
        dlg_layout = QVBoxLayout(dialog)
        info = QLabel(
            f"{summary.usable} nutzbar · {summary.blocked} gesperrt (von {summary.total} Titeln). "
            "Für diese Titel gibt es keine geprüften Übergänge (sie werden bei Listen fester Länge übersprungen)."
        )
        info.setWordWrap(True)
        dlg_layout.addWidget(info)
        table = QTableWidget(len(summary.blocked_items), 3, dialog)
        table.setHorizontalHeaderLabels(["Titel", "Grund", "Dateipfad"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().hide()

        class _ElideLeftDelegate(QStyledItemDelegate):
            def initStyleOption(self, option, index):
                super().initStyleOption(option, index)
                option.textElideMode = Qt.TextElideMode.ElideLeft

        table.setItemDelegateForColumn(2, _ElideLeftDelegate(table))
        for row, item in enumerate(summary.blocked_items):
            title_it = QTableWidgetItem(item.title)
            reason_it = QTableWidgetItem(item.reason)
            path_it = QTableWidgetItem(item.file_path)
            title_it.setToolTip(item.title)
            reason_it.setToolTip(item.reason)
            path_it.setToolTip(item.file_path)
            table.setItem(row, 0, title_it)
            table.setItem(row, 1, reason_it)
            table.setItem(row, 2, path_it)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(0, 210)
        table.setWordWrap(False)
        dlg_layout.addWidget(table, 1)
        close_btn = QPushButton("Schließen", dialog)
        close_btn.clicked.connect(dialog.accept)
        dlg_layout.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignRight)
        dialog._table = table
        return dialog

    def _show_blocked_tracks(self):
        self._build_blocked_tracks_dialog().exec()

    def get_advanced_parameters(self):
        return self.advanced_params.get_parameters()

    def get_current_settings(self):
        return {
            "folder": self.current_folder,
            "strategy": self.strategy_combo.currentText(),
            "playlist_length": self.playlist_length_box.value(),
            "verify_audio": self.verify_audio_box.isChecked(),
            "bpm_tolerance": float(self.bpm_tolerance_slider.value()),
            "advanced_params": self.get_advanced_parameters(),
            **self.track_filter.settings(),
        }

class EnergyBarDelegate(QStyledItemDelegate):
    """Rendert Energy-Werte als visuellen Neon-Balken (Cyberpunk DAW-Stil)."""

    def paint(self, painter, option, index):
        value = index.data()
        try:
            energy = int(value)
        except (TypeError, ValueError):
            super().paint(painter, option, index)
            return

        painter.save()

        # Hintergrund: Selektion oder Standard
        if option.state & QStyle.StateFlag.State_Selected:
            bg = QColor(COLORS["bg_selected"])
        else:
            bg = QColor(COLORS["bg_input"])
        painter.fillRect(option.rect, bg)

        # Balken-Bereich: leichte vertikale Einrueckung fuer sauberes Look
        bar_rect = option.rect.adjusted(2, 5, -2, -5)
        ratio = max(0.0, min(1.0, energy / 100.0))
        filled_width = int(bar_rect.width() * ratio)

        # Hintergrund des Balkens (dunkel)
        painter.fillRect(bar_rect, QColor(COLORS["border"]))

        # Farbkodierung je Energie-Level
        if energy >= 75:
            bar_color = QColor(COLORS["accent_primary"])  # Neon Gruen
        elif energy >= 50:
            bar_color = QColor(COLORS["accent_warning"])  # Gelb-Gold
        else:
            bar_color = QColor(COLORS["accent_secondary"])  # Neon Violett

        # Gefuellter Balken-Anteil
        filled_rect = QRect(bar_rect.x(), bar_rect.y(), filled_width, bar_rect.height())
        painter.fillRect(filled_rect, bar_color)

        # Zahl als Text zentriert darueber
        painter.setPen(QColor(COLORS["text_bright"]))
        painter.drawText(option.rect, Qt.AlignmentFlag.AlignCenter, str(energy))

        painter.restore()

    def sizeHint(self, option, index):
        return QSize(60, 24)


class TransitionScoreDelegate(QStyledItemDelegate):
    """Zeigt die Passung und öffnet geplante Übergänge zur Hörprobe."""

    preview_requested = pyqtSignal(int)
    PREVIEW_ROLE = int(Qt.ItemDataRole.UserRole) + 12

    @staticmethod
    def _preview_rect(option):
        rect = option.rect.adjusted(4, 3, -3, -3)
        rect.setWidth(20)
        return rect

    def editorEvent(self, event, model, option, index):
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
            and index.data(self.PREVIEW_ROLE)
            and self._preview_rect(option).contains(event.position().toPoint())
        ):
            self.preview_requested.emit(index.row() - 1)
            return True
        return super().editorEvent(event, model, option, index)

    def paint(self, painter, option, index):
        score = index.data(Qt.ItemDataRole.UserRole)
        if score is None:
            super().paint(painter, option, index)
            return

        try:
            score = float(score)
        except (TypeError, ValueError):
            super().paint(painter, option, index)
            return

        accent_color, _, _ = transition_score_style(score / 100.0)
        painter.save()

        cell_background = (
            COLORS["bg_selected"]
            if option.state & QStyle.StateFlag.State_Selected
            else COLORS["bg_input"]
        )
        painter.fillRect(option.rect, QColor(cell_background))
        painter.fillRect(option.rect.adjusted(3, 3, -3, -3), QColor(accent_color))

        font = QFont(option.font)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(TRANSITION_SCORE_TEXT))
        text_rect = option.rect
        if index.data(self.PREVIEW_ROLE):
            painter.drawText(self._preview_rect(option), Qt.AlignmentFlag.AlignCenter, "▶")
            text_rect = option.rect.adjusted(20, 0, 0, 0)
        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if not index.data(self.PREVIEW_ROLE):
            label = label.split(":", 1)[0]
        label = QFontMetrics(font).elidedText(
            label, Qt.TextElideMode.ElideRight, max(0, text_rect.width() - 10)
        )
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(130, 24)


class PlaylistEnergyCurve(QWidget):
    row_requested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._values = []
        self.setFixedHeight(23)
        self.setAccessibleName("Energieverlauf der Playlist")
        self.setToolTip("Energieverlauf. Klick springt zum Titel in der Playlist.")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def set_playlist(self, tracks):
        self._values = [max(0, min(100, track.energy)) for track in tracks]
        self.setVisible(len(self._values) > 1)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(COLORS["bg_card"]))
        painter.setPen(QPen(QColor(COLORS["accent_primary"]), 2))
        width = self.width() - 8
        height = self.height() - 8
        if len(self._values) > 1:
            painter.drawPolyline(QPolygonF([
                QPointF(4 + index * width / (len(self._values) - 1), 4 + (100 - value) * height / 100)
                for index, value in enumerate(self._values)
            ]))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and len(self._values) > 1:
            relative = (event.position().x() - 4) / max(1, self.width() - 8)
            self.row_requested.emit(max(0, min(len(self._values) - 1, round(relative * (len(self._values) - 1)))))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _GenreTableItem(QTableWidgetItem):
    """Sortiert nach Genre-Text ohne vorgestelltes Warnzeichen."""

    def __init__(self, text: str, sort_key: str):
        super().__init__(text)
        self._sort_key = (sort_key or "").casefold()

    def __lt__(self, other):
        if isinstance(other, _GenreTableItem):
            return self._sort_key < other._sort_key
        return self._sort_key < (other.text() or "").casefold()


class PlaylistPanel(QWidget):
    """Playlist-Tabelle mit Quality-Header und Drag-Drop."""

    export_clicked = pyqtSignal()
    preview_clicked = pyqtSignal()
    restart_clicked = pyqtSignal()
    playlist_reordered = pyqtSignal(object)
    replace_requested = pyqtSignal()
    reorder_failed = pyqtSignal(str)

    transition_preview_requested = pyqtSignal(int)

    def event(self, event):
        handled = super().event(event)
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize, QEvent.Type.Show):
            layout = self.layout()
            library = layout.itemAt(0).widget() if layout and layout.count() else None
            if isinstance(library, LibraryPanel):
                # Beim Panelwechsel wandert die Bibliothek in ein neues Layout.
                compact = (self.height() < 600 and library.settings_toggle.isChecked()
                           and library.track_filter.toggle.isChecked())
                if (layout.spacing() == 0) != compact or (library.layout().spacing() == 0) != compact:
                    margin = 0 if compact else 8
                    layout.setContentsMargins(8, margin, 8, margin)
                    layout.setSpacing(0 if compact else 4)
                    library.layout().setSpacing(0 if compact else 5)
                    library.track_filter.set_compact(compact)
                    settings = library.settings_scroll.layout()
                    settings.setContentsMargins(4, margin // 2, 4, margin // 2)
                    settings.setVerticalSpacing(0 if compact else -1)
                    # Sonst reserviert der Stapel auch den Platz der inaktiven
                    # Seiten und Qt staucht stattdessen die Einstellungszeilen.
                    table_height = 0
                    if compact:
                        table_height = max(
                            self.empty_playlist_label.minimumSizeHint().height(),
                            self.table.horizontalHeader().sizeHint().height()
                            + self.table.verticalHeader().defaultSectionSize()
                            + 2 * self.table.frameWidth(),
                        )
                    self._table_stack.setMinimumHeight(table_height)
        return handled

    def __init__(self, parent=None):
        super().__init__(parent)
        self.playlist = []
        self.current_generation_result = None
        self.quality_metrics = {}
        self.transition_recommendations = []
        self.bpm_tolerance = 2.0
        self.scoring_context = {}  # HPG-001: aktiver Scoring-Vertrag
        self.generation_result = None
        self._occurrence_ids = ()
        self._genre_contradictions: dict[int, str | None] = {}
        self._reorder_rollback_failed = False
        self._reorder_table_snapshot = None
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        # Tabelle
        self.table = PlaylistTable()
        self.table.setColumnCount(len(PLAYLIST_COLUMNS))
        self.table.setHorizontalHeaderLabels([column.title for column in PLAYLIST_COLUMNS])
        for column in PLAYLIST_COLUMNS:
            self.table.horizontalHeaderItem(column.column).setToolTip(column.tooltip)
            self.table.setColumnWidth(column.column, column.width)

        # Drag-and-Drop
        self.table.setDragDropMode(QTableWidget.DragDropMode.InternalMove)
        self.table.setDragDropOverwriteMode(False)
        self.table.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)

        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)

        # rowsMoved Signal
        self.table.model().rowsAboutToBeMoved.connect(
            self._capture_reorder_table_snapshot
        )
        self.table.model().rowsMoved.connect(self._on_rows_moved)

        self._install_table_delegates()

        self._table_stack = QStackedWidget()
        self._table_stack.addWidget(self.table)
        self.live_table = QTableWidget(0, 4)
        self.live_table.setHorizontalHeaderLabels(["#", "Titel", "Interpret", "BPM"])
        self.live_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.live_table.verticalHeader().hide()
        self.live_table.verticalHeader().setDefaultSectionSize(23)
        self.live_table.setColumnWidth(2, 125)
        self.live_table.setColumnWidth(3, 64)
        self.live_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table_stack.addWidget(self.live_table)
        self.empty_playlist_label = QLabel(
            "Noch keine Playlist vorhanden.\n"
            "Strategie und Länge wählen, dann „Playlist generieren“."
        )
        self.empty_playlist_label.setObjectName("playlistEmptyState")
        self.empty_playlist_label.setAccessibleName("Keine Playlist vorhanden")
        self.empty_playlist_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_playlist_label.setWordWrap(True)
        self.empty_playlist_label.setStyleSheet(
            f"color: {COLORS['text_secondary']}; padding: 2px 24px;"
        )
        self._table_stack.addWidget(self.empty_playlist_label)
        self._table_stack.setCurrentWidget(self.empty_playlist_label)

        view_options = QHBoxLayout()
        self.extended_columns = QCheckBox("Alle Messspalten anzeigen")
        self.extended_columns.setAccessibleName("Erweiterte Playlist-Spalten")
        self.extended_columns.toggled.connect(self._apply_column_visibility)
        self.details_toggle = QCheckBox("Details anzeigen")
        self.details_toggle.setChecked(False)
        view_options.addWidget(self.extended_columns)
        view_options.addWidget(self.details_toggle)
        self.replace_button = QPushButton("Markierte Titel austauschen")
        self.replace_button.setEnabled(False)
        self.replace_button.setToolTip(
            "Zeilen mit Strg oder Umschalt markieren. Die übrigen Titel behalten ihre Plätze.")
        self.replace_button.clicked.connect(lambda: self.replace_requested.emit())
        view_options.addWidget(self.replace_button)
        self.energy_curve = PlaylistEnergyCurve()
        self.energy_curve.row_requested.connect(self._jump_to_track)
        view_options.addWidget(self.energy_curve, 1)
        layout.addLayout(view_options)

        self.search_summary_label = QLabel("")
        self.search_summary_label.setWordWrap(True)
        self.search_summary_label.setStyleSheet(
            f"QLabel {{ color: {COLORS['text_primary']}; font-size: 11px; padding: 2px 0; }}"
        )
        self.search_summary_label.hide()
        layout.addWidget(self.search_summary_label)

        self.score_notice_label = QLabel("")
        self.score_notice_label.setWordWrap(True)
        self.score_notice_label.setStyleSheet(
            f"QLabel {{ color: {COLORS['text_secondary']}; font-size: 11px; font-style: italic; }}"
        )
        self.score_notice_label.hide()
        layout.addWidget(self.score_notice_label)

        self._table_layout = QHBoxLayout()
        self._table_layout.addWidget(self._table_stack, 3)
        self.details_text = QPlainTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setAccessibleName("Titel- und Übergangsdetails")
        self.details_text.setMinimumWidth(180)
        self.details_text.hide()
        self._table_layout.addWidget(self.details_text, 1)
        layout.addLayout(self._table_layout, 1)
        self.details_toggle.toggled.connect(self.details_text.setVisible)
        self.table.currentCellChanged.connect(self._update_track_details)
        self._apply_column_visibility(False)
        self._update_track_details()

        # Drag-Info
        self._drag_info_default = (
            "Zeilen ziehen, um die Reihenfolge zu ändern. Übergänge werden neu bewertet."
        )
        self._drag_info_style_default = (
            f"QLabel {{ color: {COLORS['text_dim']}; font-size: 10px; font-style: italic; }}"
        )
        self._drag_info = QLabel(self._drag_info_default)
        self._drag_info.setWordWrap(True)
        self._drag_info.setStyleSheet(self._drag_info_style_default)
        layout.addWidget(self._drag_info)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(8)

        self.export_button = QPushButton("Playlist exportieren")
        self.export_button.setObjectName("btn_primary")
        self.export_button.setMinimumHeight(26)
        self.export_button.setEnabled(False)
        self.export_button.setToolTip(
            "Exportiert die Playlist als M3U oder Rekordbox XML."
        )
        self.export_button.clicked.connect(self.export_clicked.emit)

        self.preview_button = QPushButton("Übergänge prüfen")
        self.preview_button.setObjectName("btn_secondary")
        self.preview_button.setMinimumHeight(26)
        self.preview_button.setEnabled(False)
        self.preview_button.setToolTip("Zeigt eine Vorschau der Uebergaenge.")
        self.preview_button.clicked.connect(self.preview_clicked.emit)

        self.restart_button = QPushButton("Neu beginnen")
        self.restart_button.setObjectName("btn_secondary")
        self.restart_button.setMinimumHeight(26)
        self.restart_button.setToolTip("Playlist verwerfen und neu beginnen.")
        self.restart_button.clicked.connect(self.restart_clicked.emit)

        btn_layout.addWidget(self.restart_button)
        btn_layout.addWidget(self.preview_button)
        btn_layout.addStretch()
        btn_layout.addWidget(self.export_button)
        layout.addLayout(btn_layout)

    def _jump_to_track(self, row):
        self.table.setCurrentCell(row, PlaylistColumn.TITLE)
        self.table.scrollToItem(self.table.item(row, PlaylistColumn.TITLE))

    def _apply_column_visibility(self, expanded):
        for column in PLAYLIST_COLUMNS:
            self.table.setColumnHidden(column.column, not (expanded or column.core))

    def restore_view_from(self, previous):
        """Ansicht übernehmen, Auswahl nur innerhalb derselben Ergebnisidentität."""
        self.extended_columns.setChecked(previous.extended_columns.isChecked())
        self.details_toggle.setChecked(previous.details_toggle.isChecked())
        if self.generation_result is None or previous.generation_result is None:
            return
        if self.generation_result.run_id != previous.generation_result.run_id:
            return
        item = previous.table.item(previous.table.currentRow(), PlaylistColumn.TITLE)
        identity = item.data(Qt.ItemDataRole.UserRole) if item else None
        if identity in self._occurrence_ids:
            self.table.setCurrentCell(
                self._occurrence_ids.index(identity),
                max(0, previous.table.currentColumn()),
            )

    def _update_track_details(self, *_args):
        row = self.table.currentRow()
        if not 0 <= row < len(self.playlist):
            self.details_text.setPlainText("Titel auswählen, um Messungen und Übergänge zu prüfen.")
            return
        item = self.table.item(row, PlaylistColumn.TITLE)
        identity = item.data(Qt.ItemDataRole.UserRole) if item else None
        try:
            index = self._occurrence_ids.index(identity)
        except ValueError:
            self.details_text.setPlainText("Auswahl wird aktualisiert.")
            return
        track = self.playlist[index]
        self.details_text.setPlainText(playlist_track_details(
            track,
            index,
            self.transition_recommendations,
            genre_contradiction=self._genre_contradictions.get(id(track)),
        ))

    def set_playlist_data(
        self,
        playlist,
        quality_metrics,
        transition_recommendations=None,
        bpm_tolerance=2.0,
        scoring_context=None,
        generation_result=None,
    ):
        """Playlist-Daten setzen und Tabelle fuellen."""
        if self._reorder_table_snapshot is not None:
            self._reorder_table_snapshot.deleteLater()
            self._reorder_table_snapshot = None
        self.playlist = playlist
        self._genre_contradictions = {
            id(track): genre_contradiction_world(track) for track in playlist
        }
        self.quality_metrics = quality_metrics
        self.bpm_tolerance = bpm_tolerance
        # HPG-001: Scoring-Kontext merken, damit Tabelle/Reorder/Quality
        # denselben Vertrag nutzen wie die Generierung
        self.scoring_context = deepcopy(scoring_context) if scoring_context is not None else {}
        self.generation_result = generation_result
        if generation_result is not None:
            self._occurrence_ids = tuple(
                occurrence.occurrence_id
                for occurrence in generation_result.occurrences
            )
            if len(self._occurrence_ids) != len(playlist):
                raise ValueError(
                    "generation_result und Playlist haben unterschiedliche Laengen"
                )
        else:
            self._occurrence_ids = tuple(
                ("legacy", index) for index in range(len(playlist))
            )
        if transition_recommendations is None:
            self.transition_recommendations = compute_transition_recommendations(
                playlist,
                bpm_tolerance=self.bpm_tolerance,
                scoring_context=self.scoring_context,
            )
        else:
            self.transition_recommendations = transition_recommendations

        if playlist:
            self.refresh_hearing_notice()
        else:
            self.score_notice_label.clear()
            self.score_notice_label.hide()

        search_summary = format_search_summary(self.generation_result)
        self.search_summary_label.setText(search_summary)
        self.search_summary_label.setVisible(bool(search_summary))

        self._populate_table()

    def refresh_hearing_notice(self):
        if not self.playlist:
            self.score_notice_label.clear()
            self.score_notice_label.hide()
            return
        heard_notes = load_heard_transition_notes()
        recs_by_idx = recommendations_by_index(self.transition_recommendations)
        active_recs = tuple(
            recs_by_idx[i]
            for i in range(max(0, len(self.playlist) - 1))
            if i in recs_by_idx
        )
        planned_count, rated_count = count_heard_transitions(active_recs, heard_notes)
        self.score_notice_label.setText(score_hearing_notice(planned_count, rated_count))
        self.score_notice_label.show()

    def _passung_tooltip(self, metrics) -> str:
        """Zeigt die zehn lokal gemessenen Faktoren des aktiven Mixpaars."""
        if metrics is None:
            return ""

        def fmt(wert, ist_prozent_0_100=False):
            if wert is None:
                return "nicht bestimmbar"
            prozent = wert if ist_prozent_0_100 else wert * 100
            return f"{prozent:.0f} %"

        zeilen = [
            "Passung im Detail:",
            f"Harmonik: {fmt(metrics.harmonic_score, ist_prozent_0_100=True)}",
            f"BPM: {fmt(metrics.bpm_smoothness)}",
            f"Energie: {fmt(metrics.energy_flow)}",
            f"Genre: {fmt(metrics.genre_compatibility)}",
            f"Groove: {fmt(metrics.groove_match)}",
            f"Bassdruck: {fmt(metrics.bass_continuity)}",
            f"Klangfarbe: {fmt(metrics.timbre_match)}",
            f"Stimmung: {fmt(metrics.mood_match)}",
            f"Lautheit: {fmt(metrics.loudness_match)}",
            f"Struktur: {fmt(metrics.structure_match)}",
        ]
        return "\n".join(zeilen)

    def _result_metrics_for_row(self, row: int):
        """Liefert nur Metriken der exakt passenden, ausfuehrbaren Result-Kante."""
        result = self.generation_result
        if result is None or row <= 0 or row >= len(self._occurrence_ids):
            return None
        boundary_index = row - 1
        boundaries = getattr(result, "boundaries", ())
        occurrences = getattr(result, "occurrences", ())
        if boundary_index >= len(boundaries) or row >= len(occurrences):
            return None
        if (
            getattr(occurrences[row - 1], "track", None)
            is not self.playlist[row - 1]
            or getattr(occurrences[row], "track", None) is not self.playlist[row]
        ):
            return None
        boundary = boundaries[boundary_index]
        if int(getattr(boundary, "index", -1)) != boundary_index:
            return None
        if (
            tuple(getattr(boundary, "from_occurrence_id", ()))
            != tuple(self._occurrence_ids[row - 1])
            or tuple(getattr(boundary, "to_occurrence_id", ()))
            != tuple(self._occurrence_ids[row])
        ):
            return None
        recommendation = getattr(boundary, "recommendation", None)
        if recommendation is None or getattr(recommendation, "plan", None) is None:
            return None
        return getattr(boundary, "metrics", None)

    @staticmethod
    def _make_transition_score_item(score):
        """Erzeugt die einheitliche Passungsanzeige fuer eine Tabellenzeile."""
        if score is None:
            item = QTableWidgetItem("—")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setToolTip("Erster Track: kein vorheriger Uebergang.")
            return item

        accent_color, _, label = transition_score_style(score / 100.0)
        item = QTableWidgetItem(f"{int(score)}% · {label}")
        item.setData(Qt.ItemDataRole.UserRole, float(score))
        item.setBackground(QColor(accent_color))
        item.setForeground(QColor(TRANSITION_SCORE_TEXT))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        item.setData(TransitionScoreDelegate.PREVIEW_ROLE, True)
        item.setToolTip(f"{label}: {int(score)}% Passung zum vorherigen Track. ▶ öffnet die Hörprobe.")
        return item

    @staticmethod
    def _make_unplanned_transition_score_item(reason="Keine Übergangsfreigabe"):
        item = PlaylistPanel._make_transition_score_item(0)
        item.setText("Kein Übergang: " + reason.splitlines()[0])
        item.setData(TransitionScoreDelegate.PREVIEW_ROLE, False)
        item.setToolTip(
            reason + "\nFür dieses Paar wurde kein ausführbarer Übergang freigegeben. "
            "Das ist keine Bewertung der Musik als schlecht."
        )
        return item

    @staticmethod
    def _make_texture_item(previous, current):
        """Unbekannte Messbasis von tatsächlich gemessenem Kontrast unterscheiden."""
        if previous is None:
            return QTableWidgetItem("—")
        fingerprints = []
        try:
            for track in (previous, current):
                values = [float(v) for v in (getattr(track, "timbre_fingerprint", []) or [])]
                used = values[1:] if len(values) > 2 else values
                if not values or not all(math.isfinite(v) for v in values) or not any(used):
                    raise ValueError("Keine verwendbare Klangfarbenmessung")
                fingerprints.append(values)
            if len(fingerprints[0]) != len(fingerprints[1]):
                raise ValueError("Unterschiedliche Messgrößen")
            from hpg_core.dj_brain import _calculate_texture_similarity
            value = _calculate_texture_similarity(*fingerprints)
            if not math.isfinite(value):
                raise ValueError("Ungültiger Vergleich")
        except (TypeError, ValueError, OverflowError):
            item = QTableWidgetItem("Klangfarbe: unbekannt")
            item.setToolTip("Klangfarbe nicht bestimmbar: gültige vergleichbare Messwerte fehlen.")
            return item
        from hpg_core.theme import get_7_scale_color, get_texture_label
        item = QTableWidgetItem(get_texture_label(value))
        item.setForeground(QColor(get_7_scale_color(value)))
        item.setToolTip(
            f"Trackweiter Klangfarbenvergleich zum vorherigen Track: {value:.3f} "
            "(Kosinus-Ähnlichkeit, −1 bis 1; 1 = gleiche Richtung der Messvektoren).\n"
            "Ähnliche Messwerte bedeuten nicht identische Musik. "
            "Tonart, lokale Mixpunkte und Synchronität werden getrennt geprüft."
        )
        return item

    @staticmethod
    def _make_ai_insights_item(track):
        """Erzeugt die AI-Spalte aus dem persistierten Track-Zustand."""
        metadata = getattr(track, "ai_metadata", {}) or {}
        moods = metadata.get("moods", [])
        if isinstance(moods, list):
            text = ", ".join(str(mood) for mood in moods)
        else:
            text = str(moods)
        sub_genre = str(metadata.get("sub_genre", "") or "").strip()
        if sub_genre:
            text = f"[{sub_genre}] {text}".strip()
        item = QTableWidgetItem(text or "-")
        description = str(metadata.get("description", "") or "")
        item.setToolTip(
            "KI-Metadaten: unverbindlich, kein aktiver Übergangsplan.\n" + description
            if description else ""
        )
        return item

    def _populate_table(self):
        self.energy_curve.set_playlist(self.playlist)
        """Tabelle mit Performance-Optimierung befuellen."""
        self.export_button.setEnabled(bool(self.playlist))
        self.preview_button.setEnabled(len(self.playlist) >= 2)
        self._table_stack.setCurrentWidget(
            self.table if self.playlist else self.empty_playlist_label
        )
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(self.playlist))

        pairs = recommendations_by_index(self.transition_recommendations)
        for i, track in enumerate(self.playlist):
            transition_score = 0
            compatibility = None
            if i > 0:
                rec = pairs.get(i - 1)
                if getattr(rec, "plan", None) is None:
                    rec = None
                if rec is not None:
                    transition_score = int(rec.compatibility_score)
                    compatibility = self._result_metrics_for_row(i)

            detected_genre = (
                getattr(track, "detected_genre", "") or ""
            ).strip()
            effective_genre = resolve_track_genre(track)
            has_detected_genre = (
                bool(detected_genre)
                and detected_genre.casefold() != "unknown"
            )
            genre_confidence = (
                (getattr(track, "genre_confidence", 0.0) or 0.0)
                if has_detected_genre
                else 0.0
            )

            items = [
                QTableWidgetItem(str(i + 1)),
                # Tag-Titel zeigen; "Unknown" ist der Platzhalter ohne Tag.
                QTableWidgetItem(
                    track.title
                    if track.title and track.title != "Unknown"
                    else track.fileName
                ),
                QTableWidgetItem(track.artist),
                QTableWidgetItem(
                    f"{int(track.duration // 60)}:{int(track.duration % 60):02d}"
                ),
                QTableWidgetItem(f"{track.bpm:.1f}"),
                QTableWidgetItem(f"{track.keyNote} {track.keyMode}"),
                QTableWidgetItem(track.camelotCode),
                QTableWidgetItem(str(track.energy)),
            ]

            occurrence_id = self._occurrence_ids[i]
            for col, item in enumerate(items):
                item.setData(Qt.ItemDataRole.UserRole, occurrence_id)
                item.setData(TRACK_FILE_PATH_ROLE, track.filePath)
                self.table.setItem(i, col, item)

            # Genre-Badge (Quelle: 'aus Datei' oder 'am Ton erkannt'; Warnzeichen bei Widerspruch)
            contradiction = self._genre_contradictions.get(id(track))
            genre_display, genre_tooltip = format_genre_display(
                effective_genre, track, contradiction
            )
            genre_sort_key = format_genre_with_source(effective_genre, track)
            bass = getattr(track, "_offbeat_result", None)
            if bass:
                label = offbeat.LABELS[bass[0]]
                genre_display = f"{genre_display} · {label}"
                genre_tooltip = f"{genre_tooltip or genre_sort_key}\nPsytrance-Offbeat (experimentell): {label}"
            genre_item = _GenreTableItem(genre_display, genre_sort_key)
            fg_color, bg_color = GENRE_COLORS.get(effective_genre, GENRE_DEFAULT)
            genre_item.setForeground(QColor(fg_color))
            genre_item.setBackground(QColor(bg_color))
            if genre_tooltip:
                genre_item.setToolTip(genre_tooltip)
            self.table.setItem(i, PlaylistColumn.GENRE, genre_item)

            # Genre Confidence
            conf_item = QTableWidgetItem(
                f"{genre_confidence * 100:.0f}%" if genre_confidence > 0 else "-"
            )
            self.table.setItem(i, PlaylistColumn.GENRE_CONFIDENCE, conf_item)

            # Mix In / Mix Out — Rang-1-Kandidat des Paars (Plan), sonst Analyse
            mix_in_item, mix_out_item = _mixpunkt_items(i, track, pairs)
            self.table.setItem(i, PlaylistColumn.MIX_IN, mix_in_item)
            self.table.setItem(i, PlaylistColumn.MIX_OUT, mix_out_item)

            # Advanced Features (Phase 3)
            bass_val = getattr(track, 'avg_bass', 0)
            bass_item = QTableWidgetItem(f"{bass_val:.0f}%")
            self.table.setItem(i, PlaylistColumn.BASS, bass_item)

            texture_item = self._make_texture_item(
                self.playlist[i - 1] if i > 0 else None, track
            )
            self.table.setItem(i, PlaylistColumn.TIMBRE, texture_item)

            # Passung zum vorherigen Track (Spalte 14)
            if i > 0 and rec is None:
                score_item = self._make_unplanned_transition_score_item(
                    _pair_reason(pairs, i - 1)
                )
            else:
                score_item = self._make_transition_score_item(
                    transition_score if i > 0 else None
                )
            tooltip = self._passung_tooltip(compatibility)
            if tooltip:
                score_item.setToolTip(tooltip)
            self.table.setItem(i, PlaylistColumn.TRANSITION, score_item)

            # KI-Metadaten gehoeren zum Track und muessen auch nach einer
            # kompletten Tabellen-Neubevoelkerung sichtbar bleiben.
            self.table.setItem(i, PlaylistColumn.AI_INSIGHTS, self._make_ai_insights_item(track))

        self.table.setUpdatesEnabled(True)
        self._update_track_details()

    def set_reorder_locked(self, locked: bool):
        """Sperrt/entsperrt das Drag&Drop-Reorder der Playlist.

        Waehrend KI-Veredelung oder Playlist-Berechnung wuerde eine manuelle
        Umsortierung mit dem laufenden Ergebnis konkurrieren. Deshalb wird das
        Sortieren gesperrt und sichtbar gekennzeichnet.
        """
        # Auch vorbereitete Ersatz-Panels erhalten vor dem Einsetzen die Laufsperre.
        self.replace_button.setEnabled(not locked and bool(self.playlist) and self.generation_result is not None)
        if locked:
            self.table.setDragDropMode(QTableWidget.DragDropMode.NoDragDrop)
            self._drag_info.setText(
                "🔒 Sortieren gesperrt — eine Berechnung laeuft noch. Die Reihenfolge "
                "wuerde sonst nach Abschluss ueberschrieben. Freigabe automatisch."
            )
            self._drag_info.setStyleSheet(
                f"QLabel {{ color: {COLORS['accent_warning']}; font-size: 10px; font-weight: bold; }}"
            )
        else:
            self.table.setDragDropMode(QTableWidget.DragDropMode.InternalMove)
            self._drag_info.setText(self._drag_info_default)
            self._drag_info.setStyleSheet(self._drag_info_style_default)

    def _install_table_delegates(self):
        self._energy_delegate = EnergyBarDelegate(self.table)
        self.table.setItemDelegateForColumn(PlaylistColumn.ENERGY, self._energy_delegate)
        self._transition_score_delegate = TransitionScoreDelegate(self.table)
        self._transition_score_delegate.preview_requested.connect(self.transition_preview_requested)
        self.table.setItemDelegateForColumn(PlaylistColumn.TRANSITION, self._transition_score_delegate)

    def _clone_reorder_table(self):
        """Erzeugt vor dem DnD einen vollstaendigen, noch unsichtbaren Snapshot."""
        source = self.table
        snapshot = PlaylistTable(source.rowCount(), source.columnCount())
        for column in range(source.columnCount()):
            header = source.horizontalHeaderItem(column)
            if header is not None:
                snapshot.setHorizontalHeaderItem(column, header.clone())
            snapshot.setColumnWidth(column, source.columnWidth(column))
            snapshot.setColumnHidden(column, source.isColumnHidden(column))
        for row in range(source.rowCount()):
            snapshot.setRowHeight(row, source.rowHeight(row))
            for column in range(source.columnCount()):
                item = source.item(row, column)
                if item is not None:
                    snapshot.setItem(row, column, item.clone())
        snapshot.setDragDropMode(source.dragDropMode())
        snapshot.setDragDropOverwriteMode(source.dragDropOverwriteMode())
        snapshot.setDefaultDropAction(source.defaultDropAction())
        snapshot.setSelectionBehavior(source.selectionBehavior())
        snapshot.setCurrentCell(source.currentRow(), source.currentColumn())
        # Bei abgelehntem Verschieben bleibt die gesamte Markierung maßgeblich.
        snapshot.clearSelection()
        for selected in source.selectedRanges():
            snapshot.setRangeSelected(selected, True)
        snapshot.horizontalHeader().setStretchLastSection(
            source.horizontalHeader().stretchLastSection()
        )
        snapshot.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        snapshot.verticalHeader().setVisible(not source.verticalHeader().isHidden())
        snapshot.verticalHeader().setDefaultSectionSize(source.verticalHeader().defaultSectionSize())
        snapshot.model().rowsAboutToBeMoved.connect(
            self._capture_reorder_table_snapshot
        )
        snapshot.model().rowsMoved.connect(self._on_rows_moved)
        snapshot.currentCellChanged.connect(self._update_track_details)
        return snapshot

    def _capture_reorder_table_snapshot(self, *_args):
        if self._reorder_table_snapshot is not None:
            self._reorder_table_snapshot.deleteLater()
        self._reorder_table_snapshot = self._clone_reorder_table()

    def _restore_reorder_table_snapshot(self):
        snapshot = self._reorder_table_snapshot
        if snapshot is None:
            raise RuntimeError(
                "Reorder-Lifecycle ungueltig: rowsMoved ohne rowsAboutToBeMoved-Snapshot"
            )
        self._reorder_table_snapshot = None
        moved_table = self.table
        self.table = snapshot
        self._install_table_delegates()
        table_index = self._table_stack.indexOf(moved_table)
        self._table_stack.insertWidget(table_index, snapshot)
        self._table_stack.setCurrentWidget(snapshot)
        self._table_stack.removeWidget(moved_table)
        self._update_track_details()
        for action in (
            moved_table.hide,
            lambda: moved_table.setParent(None),
            moved_table.deleteLater,
        ):
            try:
                action()
            except RuntimeError:
                pass

    def _restore_after_move(self):
        """Nur nach erfolgreicher Rückkehr zur alten Ansicht die neue Reihenfolge melden."""
        missing_snapshot = self._reorder_table_snapshot is None
        try:
            self._restore_reorder_table_snapshot()
        except Exception as exc:
            if missing_snapshot and self.sender() is None:
                raise
            self._reorder_rollback_failed = True
            logger.exception("Ursprüngliche Tabelle konnte nicht wiederhergestellt werden")
            self.reorder_failed.emit(str(exc))
            return False
        return True

    def _on_rows_moved(self, *args):
        """Drag-and-Drop Reorder Handler."""
        if not self.playlist:
            return

        self._reorder_rollback_failed = False
        if self.generation_result is not None:
            requested = []
            invalid_message = ""
            for row in range(self.table.rowCount()):
                item = self.table.item(row, PlaylistColumn.TITLE)
                occurrence_id = item.data(Qt.ItemDataRole.UserRole) if item else None
                if not (
                    isinstance(occurrence_id, tuple)
                    and len(occurrence_id) == 2
                ):
                    invalid_message = "Ungueltige Occurrence-ID in der Tabelle"
                    break
                requested.append(tuple(occurrence_id))
            expected = tuple(
                occurrence.occurrence_id
                for occurrence in self.generation_result.occurrences
            )
            if not invalid_message and (
                len(requested) != len(expected) or set(requested) != set(expected)
            ):
                invalid_message = "Umsortierung ist keine exakte Occurrence-Permutation"
            if not self._restore_after_move():
                return
            if invalid_message:
                self.reorder_failed.emit(invalid_message)
                return
            self.playlist_reordered.emit(tuple(requested))
            return

        track_by_id = {t.track_id: t for t in self.playlist}
        reordered_playlist = []
        for i in range(self.table.rowCount()):
            track_name_item = self.table.item(i, PlaylistColumn.TITLE)
            if track_name_item:
                row_id = os.path.normcase(
                    os.path.abspath(
                        os.path.normpath(
                            str(track_name_item.data(TRACK_FILE_PATH_ROLE) or "")
                        )
                    )
                )
                track = track_by_id.get(row_id)
                if track:
                    reordered_playlist.append(track)
        if not self._restore_after_move():
            return
        try:
            neue_quality = calculate_playlist_quality(
                reordered_playlist, self.bpm_tolerance, self.scoring_context
            )
            neue_empfehlungen = compute_transition_recommendations(
                reordered_playlist,
                bpm_tolerance=self.bpm_tolerance,
                scoring_context=self.scoring_context,
            )
        except Exception as exc:
            get_error_reporter().log_error(
                "playlist_reorder", str(exc), {"tracks": len(self.playlist)}
            )
            self.reorder_failed.emit(str(exc))
            return
        self.playlist_reordered.emit(
            LegacyReorderRequest(
                tuple(reordered_playlist),
                dict(neue_quality),
                tuple(neue_empfehlungen),
                float(self.bpm_tolerance),
                deepcopy(self.scoring_context or {}),
            )
        )

    def _update_table_after_reorder(self):
        """Nummerierung, Textur-Klangwerte und Transition-Scores fehlerfrei aktualisieren."""
        self.energy_curve.set_playlist(self.playlist)
        # Erst den neuen Paarvertrag berechnen; die Zeilen duerfen nicht mehr
        # auf Empfehlungen der alten Reihenfolge zugreifen.
        self.quality_metrics = calculate_playlist_quality(
            self.playlist, self.bpm_tolerance, self.scoring_context
        )
        self.transition_recommendations = compute_transition_recommendations(
            self.playlist,
            bpm_tolerance=self.bpm_tolerance,
            scoring_context=self.scoring_context,
        )
        pairs = recommendations_by_index(self.transition_recommendations)
        for i in range(self.table.rowCount()):
            self.table.setItem(i, PlaylistColumn.POSITION, QTableWidgetItem(str(i + 1)))

            transition_score = 0
            if i > 0 and i < len(self.playlist):
                rec = pairs.get(i - 1)
                if getattr(rec, "plan", None) is None:
                    rec = None
                if rec is not None:
                    transition_score = int(rec.compatibility_score)

            texture_item = self._make_texture_item(
                self.playlist[i - 1] if i > 0 else None, self.playlist[i]
            )
            self.table.setItem(i, PlaylistColumn.TIMBRE, texture_item)

            # Spalte 14: Passung zum vorherigen Track aktualisieren
            if i > 0 and rec is None:
                score_item = self._make_unplanned_transition_score_item(
                    _pair_reason(pairs, i - 1)
                )
            else:
                score_item = self._make_transition_score_item(
                    transition_score if i > 0 else None
                )
            self.table.setItem(i, PlaylistColumn.TRANSITION, score_item)

        # Spalten 10/11 haengen seit Teil 4 vom Paar ab (Plan des aktiven
        # Kandidaten) — nach dem Umsortieren neu setzen.
        for i, track in enumerate(self.playlist[:self.table.rowCount()]):
            mix_in_item, mix_out_item = _mixpunkt_items(i, track, pairs)
            self.table.setItem(i, PlaylistColumn.MIX_IN, mix_in_item)
            self.table.setItem(i, PlaylistColumn.MIX_OUT, mix_out_item)


def _edge_pair(edge):
    return edge.from_occurrence_id, edge.to_occurrence_id


def _note_preview(records, result, selected, signature):
    """Merkt, welche Mixpunkte eine Vorschau bestanden haben und welche nicht."""
    from hpg_core.playlist import _candidate_timing
    from hpg_core.render_selection import add_rejections
    edge, failed = result.boundaries[selected.boundary_index], getattr(selected, "failed_timings", None) or {}
    active = _candidate_timing(edge.selected) if edge.selected is not None else None
    add_rejections(records, _edge_pair(edge), signature, failed, None if active in failed else active)


def _publish_set_edit(window, result, *, preview=None):
    """Nur Änderungen desselben Sets übernehmen dessen belegte Ablehnungen."""
    from hpg_core.render_selection import current_rejections, forget_replaced_plans

    records = dict(getattr(window.mix_tips_panel, "_rejected_candidate_sources", {}))
    # Dasselbe Wörterbuch, denn die laufende Prüfung ergänzt evtl. noch den ersten Dateistand.
    states = getattr(window.mix_tips_panel, "_source_states", {})
    loaded = getattr(window.mix_tips_panel, "_loaded_plans", False)
    if loaded:
        forget_replaced_plans(records, window.current_generation_result, result)
    if preview is not None:
        selected, signature = preview
        _note_preview(records, result, selected, signature)

    current = current_rejections(result, records)
    window._publiziere_generation_result(result)
    window.mix_tips_panel._source_states = states
    window.mix_tips_panel._loaded_plans = loaded
    if current:
        window.mix_tips_panel.set_rejections({
            _edge_pair(result.boundaries[i]): record for i, record in current.items()
        })


class MixTipsPanel(QWidget):
    """Mix-Empfehlungen als Scroll-Cards."""

    preview_state_changed = pyqtSignal(bool)
    # Nutzerwahl: (Paarindex, laufstabiler Candidate-Key). Rang ist nur Anzeige.
    candidate_chosen = pyqtSignal(int, object)
    repair_requested = pyqtSignal(int, str)
    reserve_ready = pyqtSignal(object)
    transition_rating_requested = pyqtSignal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.transition_recommendations = []
        self._playlist_for_tips = []
        # Mappings: Paarindex → Karte/Preview/Schaltflaeche
        self._card_layouts: dict[int, QVBoxLayout] = {}
        self._repair_buttons: dict[int, QPushButton] = {}
        self._preview_widgets: dict[int, TransitionPreviewWidget] = {}
        self._preview_buttons: dict[int, QPushButton] = {}
        self._preview_transitions = {}
        self._generation_result = None
        self._ram_preview_cache = OrderedDict()
        self._ram_preview_sources = {}
        self._preview_queue = deque(maxlen=8)
        self._preview_batch_active = False
        self._preview_inputs_enabled = True
        self._preview_batch_cancelled = False
        self._preview_batch_successes = 0
        self._preview_batch_failures = 0
        self._preview_cache = OrderedDict()
        self._preview_cache_sources = {}
        self._preview_cache_limit = 8
        self._preview_temp_dirs: set[str] = set()
        self._pending_preview_paths: set[str] = set()
        self._preview_cleanup_timer = QTimer(self)
        self._preview_cleanup_timer.setSingleShot(True)
        self._preview_cleanup_timer.timeout.connect(self._retry_preview_cleanup)
        self._active_preview_index = None
        # Aktiver Render-Worker (kann None sein)
        self._render_worker: TransitionRenderWorker | None = None
        self._render_workers: list[TransitionRenderWorker] = []
        # Kandidatentabellen je Karte; Guard gegen Signal-Echo beim Fuellen
        self._kandidaten_tabellen: dict[int, QTableWidget] = {}
        self._candidate_choices_enabled = True
        self.init_ui()

    def init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.transition_list = TransitionList()
        self.transition_list.setFixedWidth(220)
        self.transition_list.current_changed.connect(self._show_transition)
        layout.addWidget(self.transition_list)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.scroll, 1)

        self.container = QWidget()
        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.container_layout.setContentsMargins(0, 0, 4, 0)
        self.container_layout.setSpacing(6)
        self.scroll.setWidget(self.container)
        self._detail_cards = {}
        self._pair_indices = []
        self._populate()

    def selected_transition(self):
        index = self.transition_list.current_index()
        return self._pair_indices[index] if 0 <= index < len(self._pair_indices) else None

    def select_transition(self, pair_index):
        if pair_index in self._pair_indices:
            self.transition_list.set_current_index(self._pair_indices.index(pair_index))

    def _show_transition(self, row):
        # Der offene Übergang kommt in der Hintergrundprüfung zuerst dran.
        self.focus_index = selected = self.selected_transition()
        if selected is not None:
            self._ensure_card(selected)
            if selected in self._kandidaten_tabellen:
                self._mark_checks(selected)  # Nach einem Dateitausch gelten alte Zeichen nicht mehr.
        for index, card in self._detail_cards.items():
            card.setVisible(index == selected)
        for index, preview in self._preview_widgets.items():
            if index != selected:
                preview.pause()
        self.scroll.verticalScrollBar().setValue(0)

    def set_recommendations(self, recommendations, playlist=None):
        self.transition_recommendations = recommendations
        if playlist is not None:
            self._playlist_for_tips = list(playlist)
        self._cleanup_existing_previews()
        # W4: Batch-Update
        self.scroll.setUpdatesEnabled(False)
        try:
            self._populate()
        finally:
            self.scroll.setUpdatesEnabled(True)

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()

    def _populate(self):
        self._clear_layout(self.container_layout)
        # Karten-Layout-Referenzen zuruecksetzen (neue Karten werden gleich angelegt)
        self._card_layouts = {}
        self._repair_buttons = {}
        self._kandidaten_tabellen = {}
        self._candidate_buttons = {}
        self._candidate_warnings = {}
        self._active_candidate_keys = {}
        self._rejected_candidate_sources = {}
        self._source_states = {}  # Dateistand je Pfad, für den die Mixpunkte dieser Liste gelten.
        self._loaded_plans = False  # Gespeicherte Listen können frühere Mischarten enthalten.
        self._check_notes = {}  # Je Übergang: Mixpunkt (None = alle übrigen) -> warum nicht geprüft.
        self._shown_checks = {}  # Je Übergang die zuletzt angezeigten Prüfergebnisse.
        self._check_running = False
        self._detail_cards = {}
        self._summary_labels = {}
        self._preview_placeholders = {}

        empfehlungen_nach_index = recommendations_by_index(self.transition_recommendations)
        self._card_pairs = empfehlungen_nach_index
        self._preview_transitions = {}
        if self._playlist_for_tips:
            eintraege = [
                (index, empfehlungen_nach_index.get(index))
                for index in range(max(0, len(self._playlist_for_tips) - 1))
            ]
        else:
            eintraege = sorted(empfehlungen_nach_index.items())

        previous = self.selected_transition()
        self._pair_indices = [index for index, _ in eintraege]
        self._heard_notes = load_heard_transition_notes()
        unique_tracks = {}
        for tr in self._playlist_for_tips:
            unique_tracks.setdefault(id(tr), tr)
        for rec in self.transition_recommendations or ():
            for tr in (getattr(rec, "from_track", None), getattr(rec, "to_track", None)):
                if tr is not None:
                    unique_tracks.setdefault(id(tr), tr)
        self._genre_contradictions = {
            tid: genre_contradiction_world(tr) for tid, tr in unique_tracks.items()
        }
        self._active_transition_recs = tuple(
            rec for _, rec in eintraege if rec is not None
        )
        planned_count, rated_count = count_heard_transitions(
            self._active_transition_recs, self._heard_notes
        )
        self.transition_list.set_subtitle(score_hearing_notice(planned_count, rated_count))
        self.transition_list.setVisible(bool(eintraege))
        if not eintraege:
            self.transition_list.set_items([])
            empty_label = QLabel("Noch keine Übergänge vorhanden. Zuerst eine Playlist erstellen.")
            empty_label.setStyleSheet(
                f"QLabel {{ color: {COLORS['text_secondary']}; font-style: italic; margin: 12px; }}"
            )
            self.container_layout.addWidget(empty_label)
            self.container_layout.addStretch()
            return

        list_items = []
        for card_index, rec in eintraege:
            card = QFrame()
            card.hide()
            self._detail_cards[card_index] = card
            self.container_layout.addWidget(card)
            if getattr(rec, "plan", None) is None or int(rec.compatibility_score) < MIN_PASSEND_PERCENT:
                self._register_repair_button(card, card_index)
            if rec is None:
                list_items.append((getattr(self._playlist_for_tips[card_index], "fileName", "Track A"),
                                   getattr(self._playlist_for_tips[card_index + 1], "fileName", "Track B"), None))
            else:
                list_items.append((rec.from_track.title or rec.from_track.fileName,
                                   rec.to_track.title or rec.to_track.fileName,
                                   rec.compatibility_score if getattr(rec, "plan", None) else None))
        self.transition_list.set_items(list_items)
        self.select_transition(previous)
        self._show_transition(self.transition_list.current_index())
        self.container_layout.addStretch()

    def _format_card_summary(self, card_index, rec, fit_label, sichtbarer_score, ausfuehrbar):
        status_text = fit_label if ausfuehrbar else "Kein Übergang: " + _pair_reason(self._card_pairs, card_index).splitlines()[0]
        heard_note = heard_note_for_transition(rec, getattr(self, "_heard_notes", {}))
        if ausfuehrbar:
            hearing_tag = (
                f"durch Hören bewertet (Note {heard_note}/5)"
                if heard_note is not None
                else "berechnet, nicht durch Hören bestätigt"
            )
            return (
                f"{status_text} | Score {sichtbarer_score}/100 ({hearing_tag}) | "
                f"BPM {rec.bpm_delta:+.1f} | Energie {rec.energy_delta:+d}"
            )
        return f"{status_text} | BPM {rec.bpm_delta:+.1f} | Energie {rec.energy_delta:+d}"

    def refresh_hearing_notices(self):
        self._heard_notes = load_heard_transition_notes()
        active_recs = getattr(self, "_active_transition_recs", None)
        if active_recs is None:
            active_recs = tuple(recommendations_by_index(self.transition_recommendations).values())
        planned_count, rated_count = count_heard_transitions(
            active_recs, self._heard_notes
        )
        self.transition_list.set_subtitle(score_hearing_notice(planned_count, rated_count))
        for card_index, (label, rec, fit_label, score, ausfuehrbar) in list(
            getattr(self, "_summary_labels", {}).items()
        ):
            try:
                label.setText(self._format_card_summary(card_index, rec, fit_label, score, ausfuehrbar))
            except RuntimeError:
                self._summary_labels.pop(card_index, None)

    def _ensure_card(self, card_index):
        """Teure Detailansicht erst bei Auswahl oder Vorschau aufbauen."""
        card = self._detail_cards.get(card_index)
        if card is not None and card.layout() is None:
            rec = self._card_pairs.get(card_index)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(8, 8, 8, 8)
            card_layout.setSpacing(5)
            if rec is None:
                von = getattr(self._playlist_for_tips[card_index], "fileName", "Track A")
                nach = getattr(
                    self._playlist_for_tips[card_index + 1], "fileName", "Track B"
                )
                label = QLabel(
                    f"{von} → {nach}\nKein Übergang: "
                    + _pair_reason(self._card_pairs, card_index)
                )
                label.setWordWrap(True)
                label.setStyleSheet(
                    f"QLabel {{ color: {COLORS['accent_danger']}; margin: 12px; padding: 10px; "
                    f"border: 2px solid {COLORS['accent_danger']}; }}"
                )
                card_layout.addWidget(label)
                if card_index in self._repair_buttons:
                    card_layout.addWidget(self._repair_buttons[card_index])
                return

            ausfuehrbar = getattr(rec, "plan", None) is not None
            sichtbarer_score = int(rec.compatibility_score) if ausfuehrbar else 0
            accent_color, _background, fit_label = transition_score_style(
                sichtbarer_score / 100.0
            )

            card.setObjectName("transitionCard")
            card.setStyleSheet(f"QFrame#transitionCard {{ border: 1px solid {accent_color}; "
                               f"background: {COLORS['bg_card']}; border-radius: 6px; }}")

            # Titel
            from_genre = resolve_track_genre(rec.from_track)
            to_genre = resolve_track_genre(rec.to_track)
            title_text = (
                f"{card_index + 1}. {rec.from_track.title or rec.from_track.fileName} → "
                f"{rec.to_track.title or rec.to_track.fileName}"
            )
            title = QLabel(title_text)
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            title.setStyleSheet(
                f"QLabel {{ font-size: 13px; font-weight: bold; color: {COLORS['text_bright']}; }}"
            )
            card_layout.addWidget(title)

            # Genre-Badge Zeile
            if (
                from_genre
                and from_genre != "Unknown"
                and to_genre
                and to_genre != "Unknown"
            ):
                from_color = GENRE_COLORS.get(from_genre, GENRE_DEFAULT)[0]
                to_color = GENRE_COLORS.get(to_genre, GENRE_DEFAULT)[0]
                from_contra = self._genre_contradictions.get(id(rec.from_track))
                to_contra = self._genre_contradictions.get(id(rec.to_track))
                from_genre_text, from_tip = format_genre_display(from_genre, rec.from_track, from_contra)
                to_genre_text, to_tip = format_genre_display(to_genre, rec.to_track, to_contra)
                genre_label = QLabel(
                    f'<span style="color: {from_color}; font-weight: bold;">'
                    f"{html_mod.escape(str(from_genre_text))}</span>"
                    f" -> "
                    f'<span style="color: {to_color}; font-weight: bold;">'
                    f"{html_mod.escape(str(to_genre_text))}</span>"
                )
                tips = [tip for tip, c in ((from_tip, from_contra), (to_tip, to_contra)) if c and tip]
                if tips:
                    genre_label.setToolTip("\n".join(tips))
                genre_label.setWordWrap(True)
                genre_label.setStyleSheet("QLabel { font-size: 11px; }")
                card_layout.addWidget(genre_label)

            # Risk-Summary
            summary_text = self._format_card_summary(
                card_index, rec, fit_label, sichtbarer_score, ausfuehrbar
            )
            summary = QLabel(summary_text)
            self._summary_labels[card_index] = (
                summary, rec, fit_label, sichtbarer_score, ausfuehrbar
            )
            summary.setWordWrap(True)
            summary.setStyleSheet(
                f"QLabel {{ color: {TRANSITION_SCORE_TEXT}; "
                f"background-color: {accent_color}; font-weight: 700; "
                f"padding: 5px 8px; }}"
            )
            card_layout.addWidget(summary)
            if card_index in self._repair_buttons:
                card_layout.addWidget(self._repair_buttons[card_index])

            if ausfuehrbar:
                mix_out, mix_in, overlap = resolve_transition_mix_points(rec)
                placeholder = self._preview_placeholder(mix_out, mix_in, overlap)
                self._preview_placeholders[card_index] = placeholder
                card_layout.addWidget(placeholder)

            # Transition-Typ Badge
            t_type = getattr(rec, "transition_type", "blend") if ausfuehrbar else ""
            t_label = TRANSITION_TYPE_LABELS.get(t_type, t_type)
            t_desc = TRANSITION_TYPE_DESCRIPTIONS.get(t_type, "")
            t_color = TRANSITION_TYPE_COLORS.get(t_type, COLORS["text_secondary"])
            type_badge = QLabel(
                f"Empfohlene Technik: {t_label}"
                if ausfuehrbar
                else "Keine Übergangstechnik freigegeben"
            )
            type_badge.setToolTip(t_desc)
            type_badge.setStyleSheet(
                f"QLabel {{ color: {t_color}; font-weight: 600; font-size: 12px; "
                f"background-color: {COLORS['bg_input']}; "
                f"border-radius: 0px; padding: 4px 8px; }}"
            )
            card_layout.addWidget(type_badge)

            # Der Plan der TransitionRecommendation ist der aktive, bereits
            # auf die Kandidatenwahl aufgeloeste Zeitvertrag.
            if ausfuehrbar:
                timing_text = (
                    f"Mix-Out A: {mix_out:.1f}s | Mix-In B: {mix_in:.1f}s | "
                    f"Überlappung: {overlap:.1f}s "
                    f"(Fade out {rec.fade_out_start:.1f}s -> {rec.fade_out_end:.1f}s)"
                )
            else:
                timing_text = _pair_reason(self._card_pairs, card_index)
            timing = QLabel(timing_text)
            timing.setWordWrap(True)
            timing.setStyleSheet(f"QLabel {{ color: {COLORS['text_secondary']}; }}")
            card_layout.addWidget(timing)

            # Notes in drei Kategorien aufsplitten
            notes_text = rec.notes or ""
            notes_parts = [p.strip() for p in notes_text.split(";") if p.strip()]

            dj_brain_parts = []
            desc_parts = []
            meta_parts = []

            for part in notes_parts:
                if part.startswith(
                    ("Mix:", "EQ:", "Transition:", "Übergang:", "BPM:",
                     "Key:", "Tonart:", "Energy:", "Energie:")
                ):
                    dj_brain_parts.append(part)
                elif part.startswith("!"):
                    dj_brain_parts.append(part)
                elif part.startswith(
                    (
                        "Ideal:",
                        "Gut:",
                        "Smooth:",
                        "Riskant:",
                        "Mutig:",
                        "Standard:",
                        "OK:",
                        "Struktur:",
                    )
                ):
                    dj_brain_parts.append(part)
                elif part.startswith("[") and part.endswith("]"):
                    meta_parts.append(part)
                elif any(
                    kw in part
                    for kw in (
                        "Tonart",
                        "BPM",
                        "Energie",
                        "Harmoni",
                        "Sichere",
                        "Solide",
                        "Machbar",
                        "Push",
                        "stabil",
                        "steigt",
                        "faellt",
                        "Pitch",
                        "ueberblend",
                        "nahtlos",
                        "allein",
                        "mixbar",
                        "erfahren",
                        "Clash",
                    )
                ):
                    desc_parts.append(part)
                else:
                    meta_parts.append(part)

            # DJ Brain Mix-Technik
            if dj_brain_parts:
                dj_text = " | ".join(dj_brain_parts)
                dj_label = QLabel(dj_text)
                dj_label.setWordWrap(True)
                dj_label.setStyleSheet(
                    f"QLabel {{ color: {COLORS['accent_primary']}; font-weight: 600; "
                    f"background-color: {COLORS['bg_input']}; "
                    f"border-radius: 0px; padding: 4px 8px; }}"
                )
                card_layout.addWidget(dj_label)

            # Beschreibung
            if desc_parts:
                desc_text = " | ".join(desc_parts)
                desc_label = QLabel(desc_text)
                desc_label.setWordWrap(True)
                desc_label.setStyleSheet(
                    f"QLabel {{ color: {COLORS['text_primary']}; font-size: 12px; padding: 3px 0px; }}"
                )
                card_layout.addWidget(desc_label)

            # Meta-Info
            if meta_parts:
                meta_text = " | ".join(meta_parts)
                meta_label = QLabel(meta_text)
                meta_label.setWordWrap(True)
                meta_label.setStyleSheet(
                    f"QLabel {{ color: {COLORS['text_secondary']}; font-size: 11px; }}"
                )
                card_layout.addWidget(meta_label)

            candidates = list(getattr(rec, "kandidaten", []) or [])
            if candidates:
                table = self._baue_kandidaten_tabelle(
                    card_index, candidates, int(getattr(rec, "kandidat_aktiv", 0) or 0)
                )
                self._kandidaten_tabellen[card_index] = table
                choose = QPushButton("Diesen Kandidaten übernehmen")
                choose.setEnabled(False)
                choose.clicked.connect(lambda checked, i=card_index: self._confirm_candidate(i))
                self._candidate_buttons[card_index] = choose
                candidate_header = QVBoxLayout()
                candidate_header.addWidget(QLabel("<b>Kandidaten</b>"))
                candidate_header.addWidget(choose, alignment=Qt.AlignmentFlag.AlignLeft)
                warning = QLabel()
                warning.setWordWrap(True)
                warning.resize(0, 0)  # Verborgen bekommt es vom Layout keine Größe.
                warning.setStyleSheet(f"QLabel {{ color: {COLORS['accent_danger']}; font-weight: 600; }}")
                self._candidate_warnings[card_index] = warning
                candidate_header.addWidget(warning)
                card_layout.addLayout(candidate_header)
                card_layout.addWidget(table)
                self._mark_checks(card_index)

            # Karten-Layout merken fuer spaeteres Einhaengen des PreviewWidgets
            self._card_layouts[card_index] = card_layout

            # Auch ungetrennte Dateinamen dürfen die Karte nicht verbreitern.
            # Die Kandidatentabelle behält ihren eigenen horizontalen Scrollweg.
            for label in card.findChildren(QLabel):
                label.setWordWrap(True)
                label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            if card_index in self._preview_transitions:
                self._add_preview_button(card_index)

    # ------------------------------------------------------------------
    # Kandidatentabelle (Teil 4)
    # ------------------------------------------------------------------

    @staticmethod
    def _preview_placeholder(mix_out, mix_in, overlap):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setSpacing(3)
        layout.setContentsMargins(0, 0, 0, 0)
        segments = QHBoxLayout()
        for text in (f"A · Ausgang {mix_out:.1f} s", f"⇄ Mix {overlap:.1f} s", f"B · Eingang {mix_in:.1f} s"):
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            label.setStyleSheet(f"background: {COLORS['bg_input']}; border: 1px solid {COLORS['border']};")
            segments.addWidget(label, 1)
        layout.addLayout(segments)
        waveform = QLabel("Wellenform nach dem Rendern")
        waveform.setAlignment(Qt.AlignmentFlag.AlignCenter)
        waveform.setFixedHeight(33)
        waveform.setStyleSheet(
            f"background: {COLORS['bg_input']}; color: {COLORS['text_dim']}; border-radius: 5px;"
        )
        layout.addWidget(waveform)
        return box

    KANDIDATEN_SPALTEN = ("Rang", "Prüfung", "Mix-Out A", "Mix-In B", "Blende", "Schema", "Score",
                          "Teilwerte", "Begruendung")

    def _baue_kandidaten_tabelle(self, card_index: int, kandidaten: list, aktiv: int) -> QTableWidget:
        tabelle = QTableWidget(len(kandidaten), len(self.KANDIDATEN_SPALTEN))
        tabelle.setHorizontalHeaderLabels(list(self.KANDIDATEN_SPALTEN))
        tabelle.verticalHeader().setVisible(False)
        tabelle.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tabelle.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tabelle.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tabelle.setToolTip("Zeile markieren und mit „Diesen Kandidaten übernehmen“ bestätigen.")
        tabelle.setEnabled(self._candidate_choices_enabled)
        tabelle.setStyleSheet(
            f"QTableWidget {{ background-color: {COLORS['bg_input']}; color: {COLORS['text_primary']}; "
            f"font-family: {FONT_FAMILY}; font-size: 11px; border: 0px; }}"
            f"QHeaderView::section {{ background-color: {COLORS['bg_input']}; "
            f"color: {COLORS['text_secondary']}; border: 0px; padding: 2px 4px; }}"
        )
        for zeile, k in enumerate(kandidaten):
            schema_out = (k.get("out_a", {}).get("schema") or [""])[0]
            schema_in = (k.get("in_b", {}).get("schema") or [""])[0]
            werte = (
                str(k.get("rang", zeile + 1)),
                "",
                f"{float(k.get('t_out', 0.0)):.1f} s",
                f"{float(k.get('t_in', 0.0)):.1f} s",
                f"{int(k.get('blend_bars', 0))} Takte",
                f"{schema_out} \u2192 {schema_in}",
                f"{float(k.get('score', 0.0)):.2f}",
                kandidat_teilwerte_kurz(k.get("teilwerte") or {}),
                str(k.get("begruendung", "")),
            )
            for spalte, text in enumerate(werte):
                item = QTableWidgetItem(text)
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    k.get("candidate_key", int(k.get("rang", zeile + 1))),
                )
                item.setToolTip(str(k.get("begruendung", "")))
                tabelle.setItem(zeile, spalte, item)
            if int(k.get("rang", zeile + 1)) == aktiv:
                active_item = tabelle.item(zeile, 0)
                self._active_candidate_keys[card_index] = active_item.data(Qt.ItemDataRole.UserRole)
                active_item.setText(f"{active_item.text()} ✓")
                tabelle.selectRow(zeile)
        tabelle.resizeColumnsToContents()
        tabelle.horizontalHeader().setStretchLastSection(True)
        zeilen_hoehe = tabelle.verticalHeader().defaultSectionSize()
        sichtbar = min(6, len(kandidaten))
        tabelle.setFixedHeight(tabelle.horizontalHeader().height() + zeilen_hoehe * sichtbar + 6)
        tabelle.itemSelectionChanged.connect(
            lambda requested=card_index, t=tabelle: self._on_kandidat_gewaehlt(requested, t)
        )
        return tabelle

    def _register_repair_button(self, card, index):
        if self._generation_result is None or index >= len(self._generation_result.tracks) - 1:
            return
        from hpg_core.ui.transition_repair import REPAIR_ACTIONS

        button = QPushButton("Übergang reparieren", card)
        menu = QMenu(button)
        for action, title in REPAIR_ACTIONS.items():
            menu.addAction(title).triggered.connect(
                lambda checked=False, choice=action: self.repair_requested.emit(index, choice)
            )
        button.setMenu(menu)
        button.setEnabled(self._candidate_choices_enabled)
        self._repair_buttons[index] = button

    def set_candidate_choices_enabled(self, enabled: bool) -> None:
        """Sperrt Kandidatenwahl sichtbar; Handler bleibt zusaetzlich fail-closed."""
        self._candidate_choices_enabled = bool(enabled)
        for tabelle in self._kandidaten_tabellen.values():
            tabelle.setEnabled(self._candidate_choices_enabled)
        for index in self._candidate_buttons:
            self._on_kandidat_gewaehlt(index, self._kandidaten_tabellen[index])
        for button in self._repair_buttons.values():
            button.setEnabled(self._candidate_choices_enabled)

    @staticmethod
    def _marked_candidate(table):
        rows = table.selectionModel().selectedRows()
        return rows[0].data(Qt.ItemDataRole.UserRole) if rows else None

    def _blocked_timings(self):
        from hpg_core.render_selection import current_rejections
        base = self._generation_result
        current = current_rejections(base, self._rejected_candidate_sources)
        return {_edge_pair(base.boundaries[i]): record.timings for i, record in current.items()
                if self._fits_list(record, i)}

    def _fits_list(self, record, index):
        """Ob das Ergebnis zu den Dateien gehört, mit denen diese Liste entstand."""
        paths = [t.filePath for t in self._generation_result.tracks[index:index + 2]]
        return (any(path not in self._source_states for path in paths)
                or record.sources == tuple(self._source_states[path] for path in paths))

    def _check_results(self, index, sources=None):
        """Kandidatenschlüssel mit dem Grund, None bedeutet bestanden. Ungeprüfte fehlen.

        ``sources`` ist der gerade gelesene Dateistand. Fehlt er, wird er hier gelesen.
        """
        if self._generation_result is None or not self._rejected_candidate_sources:
            return {}
        from hpg_core.playlist import _candidate_timing
        edge = self._generation_result.boundaries[index]
        record = self._rejected_candidate_sources.get(_edge_pair(edge))
        if (record is None or not self._fits_list(record, index)
                or record.sources != (sources or self._preview_source_signature(index))):
            return {}
        return {c.key: record.timings.get(timing) for c in edge.snapshots
                if (timing := _candidate_timing(c)) in record.timings or timing in record.passed}

    def failed_checks(self, index, results=None):
        """Kandidatenschlüssel mit nicht bestandener Audioprüfung und dem Grund dafür."""
        results = self._check_results(index) if results is None else results
        return {key: reason for key, reason in results.items() if reason}

    def active_failure(self, index, results=None):
        """Grund, falls der aktive Mixpunkt die Audioprüfung nicht bestanden hat, sonst None."""
        failed = self.failed_checks(index, results)
        active = self._generation_result.boundaries[index].selected if failed else None
        return failed.get(active.key) if active is not None else None

    def set_rejections(self, records):
        self._rejected_candidate_sources = records
        for index in self._kandidaten_tabellen:
            self._mark_checks(index)

    def set_check_running(self, running):
        """Ungeprüfte Kandidaten warten auf die Hintergrundprüfung oder bleiben ungeprüft."""
        self._check_running = running
        if running:
            self._check_notes = {}
        for index in self._kandidaten_tabellen:
            self._mark_checks(index, self._shown_checks.get(index))

    def note_check(self, index, timing, reason, sources):
        """Trägt ein Ergebnis der Hintergrundprüfung ein."""
        from hpg_core.render_selection import add_rejections
        records = dict(self._rejected_candidate_sources)
        add_rejections(records, _edge_pair(self._generation_result.boundaries[index]), sources,
                       {timing: reason} if reason is not None else {}, timing if reason is None else None)
        self._rejected_candidate_sources = records
        if index in self._kandidaten_tabellen:
            self._mark_checks(index, self._check_results(index, sources))

    def note_skip(self, index, timing, reason):
        """Merkt, warum die Hintergrundprüfung einen oder alle übrigen Vorschläge auslässt."""
        self._check_notes.setdefault(index, {})[timing] = reason
        if index in self._kandidaten_tabellen:
            # Ein einzelner Auslasser ändert an den übrigen Zeichen nichts.
            self._mark_checks(index, None if timing is None else self._shown_checks.get(index))

    def _mark_checks(self, index, results=None):
        """Zeigt je Kandidat das Prüfergebnis. Wählbar bleiben alle.

        Mit ``results`` liest die Anzeige keine Dateien.
        """
        from hpg_core.playlist import _candidate_timing
        from hpg_core.render_selection import plain_reason, short_reason
        results = self._check_results(index) if results is None else results
        self._shown_checks[index], table = results, self._kandidaten_tabellen[index]
        notes = self._check_notes.get(index, {})
        timings = ({c.key: _candidate_timing(c) for c in self._generation_result.boundaries[index].snapshots}
                   if notes else {})
        for row in range(table.rowCount()):
            item = table.item(row, 1)
            key = MainWindow._tuple_key(item.data(Qt.ItemDataRole.UserRole))
            if key not in results:
                note = notes.get(timings.get(key)) or notes.get(None)
                text = "⏳ wird geprüft" if self._check_running and not note else "nicht geprüft"
                hint = f"{note}." if note else "Dieser Vorschlag ist noch nicht am Ton geprüft."
            elif (reason := results[key]) is None:
                text = "✅ Bass-Schläge passen"
                hint = ("Am Ton gemessen: Die Bass-Schläge beider Titel liegen übereinander. Ob die Eins "
                        "auf der Eins liegt und ob es gut klingt, misst die App nicht. Bitte anhören.")
            else:
                text = f"⚠ {short_reason(reason)}"
                hint = (f"{plain_reason(reason)}. Du kannst den Vorschlag trotzdem übernehmen, "
                        f"bitte vorher anhören. Technisch: {reason}")
            item.setText(text)
            item.setToolTip(hint)
        table.resizeColumnToContents(1)
        reason = self.active_failure(index, results)
        label = self._candidate_warnings[index]
        label.setText(f"⚠ Achtung: {plain_reason(reason)}. Bitte selbst anhören." if reason else "")
        label.setVisible(bool(reason))

    def _on_kandidat_gewaehlt(self, card_index, table):
        key = self._marked_candidate(table)
        self._candidate_buttons[card_index].setEnabled(
            self._candidate_choices_enabled
            and key is not None
            and key != self._active_candidate_keys.get(card_index)
        )

    def _confirm_candidate(self, card_index):
        button = self._candidate_buttons[card_index]
        if button.isEnabled():
            self.candidate_chosen.emit(
                card_index, self._marked_candidate(self._kandidaten_tabellen[card_index])
            )

    def restore_candidate_selection(self, index, selected):
        table = self._kandidaten_tabellen.get(index)
        if table is None:
            return
        blocked = table.blockSignals(True)
        try:
            table.clearSelection()
            if selected is not None:
                for row in range(table.rowCount()):
                    key = table.item(row, 0).data(Qt.ItemDataRole.UserRole)
                    if MainWindow._tuple_key(key) == selected.key:
                        table.selectRow(row)
                        break
        finally:
            table.blockSignals(blocked)
        self._on_kandidat_gewaehlt(index, table)

    def verwerfe_preview(self, index: int) -> None:
        """Gerenderte Vorschau eines Paars verwerfen (der Plan hat sich geaendert)."""
        path = self._preview_cache.pop(index, None)
        self._preview_cache_sources.pop(index, None)
        self._ram_preview_cache.pop(index, None)
        self._ram_preview_sources.pop(index, None)
        widget = self._preview_widgets.pop(index, None)
        if widget is not None:
            try:
                widget.stop_and_reset()
                widget.hide()
                widget.deleteLater()
            except RuntimeError:
                pass
        if path:
            self._remove_preview_path(path)
        placeholder = self._preview_placeholders.get(index)
        if placeholder is not None:
            placeholder.show()
        button = self._preview_buttons.get(index)
        if button:
            try:
                button.setEnabled(True)
                button.setText("Vorschau bei Bedarf rendern")
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # Transition-Preview-Integration
    # ------------------------------------------------------------------

    def setup_transition_previews(self, transitions: list):
        """
        Registriert On-Demand-Previews ohne Player oder Renderjobs anzulegen.
        """
        self._cleanup_existing_previews()
        self._preview_widgets = {}
        self._preview_buttons = {}
        self._preview_transitions = recommendations_by_index(transitions)
        if self._playlist_for_tips:
            self._preview_transitions = {
                i: rec for i, rec in self._preview_transitions.items()
                if i + 1 < len(self._playlist_for_tips)
            }
        # Ohne Detailkarten kann die Vorschauleiste auch eigenständig benutzt werden.
        for index in self._preview_transitions:
            if not self._detail_cards or index in self._card_layouts:
                self._add_preview_button(index)

    def _preview_buttons_allowed(self):
        return self._preview_inputs_enabled and not (self._preview_batch_cancelled and self._render_workers)

    def _refresh_preview_buttons(self):
        enabled = self._preview_buttons_allowed()
        for index, button in self._preview_buttons.items():
            button.setEnabled(
                enabled and index != self._active_preview_index
                and index not in self._preview_queue
                and getattr(self._preview_transitions.get(index), "plan", None) is not None
            )

    def _preview_input_allowed(self):
        if not self._preview_buttons_allowed():
            return False
        window = self.window()
        return not isinstance(window, MainWindow) or (
            window.mix_tips_panel is self and not window._close_pending
            and not window._run_is_active(allow_preview=True)
        )

    def _add_preview_button(self, index):
        transition = self._preview_transitions[index]
        ausfuehrbar = getattr(transition, "plan", None) is not None
        button = QPushButton(
            "Vorschau bei Bedarf rendern"
            if ausfuehrbar
            else "Ungeplant – keine Vorschau"
        )
        button.setEnabled(ausfuehrbar and self._preview_buttons_allowed())
        button.clicked.connect(
            lambda checked=False, requested=index: self._preview_input_allowed() and self._request_preview(requested)
        )
        self._preview_buttons[index] = button
        if index in self._card_layouts:
            placeholder = self._preview_placeholders.get(index)
            layout = self._card_layouts[index]
            if placeholder is not None:
                layout.insertWidget(layout.indexOf(placeholder) + 1, button)
            else:
                layout.addWidget(button)

    def _preview_source_signature(self, index: int):
        """Quellzustand beider Preview-Dateien samt ChangeTime, ohne Voll-Hash."""
        transition = self._preview_transitions.get(index)
        states = tuple(
            _source_state(getattr(getattr(transition, side, None), "filePath", None), probe=True)
            for side in ("from_track", "to_track")
        )
        return None if None in states else states

    def _request_preview(self, index: int):
        if index not in self._preview_transitions:
            return
        if getattr(self._preview_transitions[index], "plan", None) is None:
            return
        if self._preview_batch_cancelled and self._render_workers:
            return
        if index == self._active_preview_index or index in self._preview_queue:
            return
        self._ensure_card(index)
        if index not in self._preview_widgets:
            widget = TransitionPreviewWidget(
                index, self._preview_transitions[index], self
            )
            self._preview_widgets[index] = widget
            widget.rating_requested.connect(self.transition_rating_requested)
            self._insert_preview_widget(index, widget)
        else:
            # Retry nach Fehler: bestehendes Widget wiederverwenden und die
            # alte Fehleranzeige zuruecknehmen.
            try:
                self._preview_widgets[index].clear_error()
            except RuntimeError:
                pass  # Widget bereits von Qt zerstoert
        button = self._preview_buttons.get(index)
        if button:
            button.setEnabled(False)
            button.setText("Vorschau wird vorbereitet …")
        source_signature = self._preview_source_signature(index)
        if (index in self._preview_cache and os.path.isfile(self._preview_cache[index])
                and source_signature is not None
                and self._preview_cache_sources.get(index) == source_signature):
            path = self._preview_cache.pop(index)
            self._preview_cache[index] = path
            self._on_clip_ready(index, path, source_signature=source_signature)
            return
        if index in self._preview_cache:
            stale_path = self._preview_cache.pop(index)
            self._preview_cache_sources.pop(index, None)
            widget = self._preview_widgets.get(index)
            if widget is not None:
                try:
                    widget.stop_and_reset()
                except RuntimeError:
                    pass
            self._remove_preview_path(stale_path)
        if index in self._ram_preview_cache and source_signature is not None and self._ram_preview_sources.get(index) == source_signature:
            cached = self._ram_preview_cache[index]
            self._show_ram_preview(index, *cached[:4], source_signature=source_signature,
                                   diagnostic_summary=cached[4] if len(cached) > 4 else None)
            return
        stale_ram = self._ram_preview_cache.pop(index, None)
        self._ram_preview_sources.pop(index, None)
        if stale_ram is not None:
            widget = self._preview_widgets.get(index)
            if widget is not None:
                try:
                    widget.stop_and_reset()
                except RuntimeError:
                    pass
        # Cache-Treffer oben gehoeren nicht zu einem neuen Render-Batch.
        if not self._preview_batch_active:
            self._preview_batch_active = True
            self._preview_batch_cancelled = False
            self._preview_batch_successes = 0
            self._preview_batch_failures = 0
        if index != self._active_preview_index and index not in self._preview_queue:
            if len(self._preview_queue) >= self._preview_queue.maxlen:
                self._on_clip_error(index, "Render-Warteschlange ist voll")
                return
            self._preview_queue.append(index)
        self._start_next_preview()

    def _start_next_preview(self):
        if self._render_worker is not None or not self._preview_queue:
            return
        index = self._preview_queue.popleft()
        self._active_preview_index = index
        source_signature = self._preview_source_signature(index)
        if self._generation_result is not None:
            from hpg_core.render_selection_worker import RenderSelectionWorker
            worker = RenderSelectionWorker(self._generation_result, index, self, weighted_preview=True)
        else:
            worker = TransitionRenderWorker([self._preview_transitions[index]], self)
        # Worker-Ergebnisse nur annehmen, solange die Audioquellen seit dem
        # Start unveraendert sind.
        worker.preview_source_signatures = {index: source_signature}
        self._render_workers.append(worker)
        self._render_worker = worker
        self.preview_state_changed.emit(True)
        if hasattr(worker, 'clip_ready'):
            worker.clip_ready.connect(
                lambda _local, path, requested=index, source=worker:
                self._on_clip_ready(requested, path, source)
            )
        worker.clip_error.connect(
            lambda _local, error, requested=index, source=worker:
            self._on_clip_error(requested, error, source)
        )
        worker.finished.connect(
            lambda source=worker: self._on_preview_worker_finished(source)
        )
        error = MainWindow._worker_start_error(worker)
        if error is not None:
            self._on_clip_error(index, f"Vorschau konnte nicht starten: {error}", worker)
            self._on_preview_worker_finished(worker)

    def cancel_previews(self) -> None:
        """Bricht den aktiven Render ab und setzt alle wartenden Karten zurueck."""
        self._preview_batch_cancelled = True
        self._preview_batch_active = False
        betroffene = list(self._preview_queue)
        self._preview_queue.clear()
        if self._active_preview_index is not None:
            betroffene.append(self._active_preview_index)
        for index in set(betroffene):
            button = self._preview_buttons.get(index)
            if button is None:
                continue
            try:
                button.setEnabled(self._preview_buttons_allowed())
                button.setText(
                    "Vorschau geladen"
                    if index in self._preview_cache or index in self._ram_preview_cache
                    else "Vorschau bei Bedarf rendern"
                )
            except RuntimeError:
                pass
        if self._render_workers:
            self._refresh_preview_buttons()
        if self._render_worker is not None:
            self._render_worker.request_cancel()
        else:
            self._active_preview_index = None
            self.preview_state_changed.emit(False)

    def _on_preview_worker_finished(self, source_worker=None):
        worker = source_worker or self._render_worker
        if worker is None or not any(
            item is worker for item in self._render_workers
        ):
            return
        self._render_workers = [
            item for item in self._render_workers if item is not worker
        ]
        is_current = worker is self._render_worker
        selection = getattr(worker, 'selection', None)
        reserve_payload = None
        source_changed = False
        source_index = None
        if is_current and not self._preview_batch_cancelled and selection is not None:
            index = selection.boundary_index
            expected = getattr(worker, 'preview_source_signatures', {}).get(index)
            current = self._preview_source_signature(index)
            if expected is not None and current == expected:
                reserve_payload = (worker.base_result, selection, worker.peaks,
                                   worker.duration, tuple(self._preview_queue), expected)
            else:
                source_changed = True
                source_index = index
                selection = None
        if is_current:
            self._render_worker = None
            self._active_preview_index = None
        # M3-Fix: verwaiste Temp-Dateien loeschen (fehlgeschlagene/teilweise
        # geschriebene Clips leaken sonst dauerhaft). NUR die, die NICHT als
        # fertige Preview im Cache gelandet sind.
        active_paths = set(self._preview_cache.values())
        temp_dir = worker.get_temp_dir()
        if temp_dir:
            self._preview_temp_dirs.add(temp_dir)
        for path in worker.get_temp_files():
            if path not in active_paths:
                self._remove_preview_path(path)
        if temp_dir and not any(
            os.path.dirname(path) == temp_dir for path in active_paths
        ):
            self._remove_preview_dir(temp_dir)
        worker.deleteLater()
        if source_changed and not self._preview_batch_cancelled:
            stale_path = self._preview_cache.pop(source_index, None)
            self._preview_cache_sources.pop(source_index, None)
            self._ram_preview_cache.pop(source_index, None)
            self._ram_preview_sources.pop(source_index, None)
            stale_widget = self._preview_widgets.get(source_index)
            if stale_widget is not None:
                try:
                    stale_widget.stop_and_reset()
                except RuntimeError:
                    self._preview_widgets.pop(source_index, None)
            if stale_path:
                self._remove_preview_path(stale_path)
            self._on_clip_error(
                source_index,
                "Trackquelle hat sich während des Renderns geändert; bitte erneut rendern.",
            )
        if reserve_payload is not None:
            self._preview_queue.clear()
            # Der direkte GUI-Slot installiert den Clip und startet die Folgeaufträge.
            # Bei Planwechsel führt das neue Panel den Durchlauf zu Ende.
            failures = getattr(self, "_preview_batch_failures", 0)
            self.reserve_ready.emit(reserve_payload)
            if not self._preview_batch_active:
                return
            if getattr(self, "_preview_batch_failures", 0) == failures:
                self._preview_batch_successes += 1
        elif is_current:
            self._start_next_preview()
        if (
            self._render_worker is None
            and not self._render_workers
            and not self._preview_queue
        ):
            self._preview_batch_active = False
            if self._preview_batch_cancelled:
                self._refresh_preview_buttons()
            self.preview_state_changed.emit(False)

    def _remove_preview_dir(self, directory: str) -> None:
        if directory not in self._preview_temp_dirs:
            return
        try:
            os.rmdir(directory)
        except OSError:
            return
        self._preview_temp_dirs.discard(directory)

    def _remove_preview_path(self, path: str, *, retry=True) -> None:
        if not path:
            return
        self._pending_preview_paths.discard(path)
        # Ein verspätetes Worker-Signal darf keinen wieder aktiven Clip löschen.
        key = os.path.normcase(os.path.abspath(path))
        if any(os.path.normcase(os.path.abspath(active)) == key
               for active in self._preview_cache.values()):
            return
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            self._pending_preview_paths.add(path)
            if retry and not self._preview_cleanup_timer.isActive():
                self._preview_cleanup_timer.start(250)
            return
        self._remove_preview_dir(os.path.dirname(path))

    def _retry_preview_cleanup(self):
        """Qt gibt Medienhandles auf Windows teilweise erst nach dem Stopp frei."""
        for path in tuple(self._pending_preview_paths):
            self._remove_preview_path(path, retry=False)
        if self._pending_preview_paths and self._preview_cleanup_timer.interval() < 4000:
            self._preview_cleanup_timer.start(self._preview_cleanup_timer.interval() * 4)

    def _take_pending_preview_cleanup(self, retired):
        """Offene Löschversuche über den Austausch des Ergebnis-Panels retten."""
        retired._preview_cleanup_timer.stop()
        self._preview_temp_dirs.update(retired._preview_temp_dirs)
        self._pending_preview_paths.update(retired._pending_preview_paths)
        retired._pending_preview_paths.clear()
        if self._pending_preview_paths:
            self._preview_cleanup_timer.start(250)

    def _insert_preview_widget(self, index: int, widget: TransitionPreviewWidget):
        """Haengt das Preview-Widget an das card_layout des jeweiligen Uebergangs."""
        if index in self._card_layouts:
            layout = self._card_layouts[index]
            placeholder = self._preview_placeholders.get(index)
            if placeholder is not None:
                layout.insertWidget(layout.indexOf(placeholder), widget)
                placeholder.hide()
            else:
                layout.addWidget(widget)

    def _cleanup_existing_previews(self):
        """Laufenden Worker stoppen, Widgets entfernen, Temp-Dateien loeschen."""
        self._preview_batch_cancelled = True
        self._preview_batch_active = False
        if self._render_worker is not None:
            old_worker = self._render_worker
            old_worker.request_cancel()
            self._render_worker = None
            if not old_worker.isRunning():
                self._on_preview_worker_finished(old_worker)

        # AUDIT-FIX N2: laufende Waveform-Peak-Worker sauber stoppen, BEVOR
        # die Preview-Widgets (und damit die WaveformWidgets) entsorgt werden.
        stop_peaks()

        # H2-Fix: laufende Player stoppen und Datei-Handles freigeben, BEVOR die
        # zugehoerigen WAVs geloescht werden — sonst Windows-PermissionError.
        for _widget in self._preview_widgets.values():
            try:
                _widget.stop_and_reset()
                _widget.deleteLater()
            except RuntimeError:
                pass  # Widget bereits von Qt zerstoert
        self._preview_widgets = {}
        self._preview_buttons.clear()
        self._preview_queue.clear()
        self._active_preview_index = None
        paths = self._pending_preview_paths.union(self._preview_cache.values())
        self._preview_cache.clear()
        self._preview_cleanup_timer.stop()
        for path in paths:
            self._remove_preview_path(path)
        self._preview_cache_sources.clear()
        self._ram_preview_cache.clear()
        self._ram_preview_sources.clear()
        for directory in list(self._preview_temp_dirs):
            self._remove_preview_dir(directory)
        self.preview_state_changed.emit(False)

    def _show_ram_preview(self, index, audio, peaks, duration, spec,
                          source_signature=None, *, diagnostic_summary=None):
        from hpg_core.hearing_playback import MAX_PLAYBACK_BYTES
        if len(audio) > MAX_PLAYBACK_BYTES:
            raise ValueError("Vorschau überschreitet das Speicherlimit.")
        if source_signature is None:
            source_signature = self._preview_source_signature(index)
        self._ensure_card(index)
        if index not in self._preview_widgets:
            widget = TransitionPreviewWidget(index, self._preview_transitions[index], self)
            self._preview_widgets[index] = widget
            widget.rating_requested.connect(self.transition_rating_requested)
            self._insert_preview_widget(index, widget)
        self._preview_widgets[index].set_wav_bytes(audio, peaks, duration, spec)
        self._preview_widgets[index].set_measurement_summary(diagnostic_summary)
        self._preview_widgets[index]._source_signature = source_signature
        self._ram_preview_cache[index] = (audio, peaks, duration, spec, diagnostic_summary)
        self._ram_preview_sources[index] = source_signature
        while sum(len(value[0]) for value in self._ram_preview_cache.values()) > MAX_PLAYBACK_BYTES:
            old_index = next(iter(self._ram_preview_cache))
            self.verwerfe_preview(old_index)
            if old_index == index:
                return
        button = self._preview_buttons.get(index)
        if button is not None:
            button.setEnabled(True)
            button.setText('Vorschau geladen')

    def _on_clip_ready(
        self, index: int, wav_path: str, source_worker=None, source_signature=None
    ):
        """Aufgerufen wenn ein Clip fertig gerendert ist."""
        if source_worker is not None and (
            source_worker is not self._render_worker
            or self._preview_batch_cancelled
        ):
            self._remove_preview_path(wav_path)
            return
        if source_worker is not None and hasattr(source_worker, "preview_source_signatures"):
            expected = source_worker.preview_source_signatures.get(index)
            if expected is None or self._preview_source_signature(index) != expected:
                self._remove_preview_path(wav_path)
                self._on_clip_error(
                    index,
                    "Trackquelle hat sich während des Renderns geändert; bitte erneut rendern.",
                    source_worker,
                )
                return
        if source_worker is not None and self._preview_batch_active:
            self._preview_batch_successes += 1
        # Der Clip gehoert zum Quellzustand beim Renderstart, nicht zum heutigen.
        if source_worker is not None:
            source_signature = getattr(source_worker, "preview_source_signatures", {}).get(index)
        elif source_signature is None:
            source_signature = self._preview_source_signature(index)
        self._preview_cache[index] = wav_path
        self._preview_cache_sources[index] = source_signature
        while len(self._preview_cache) > self._preview_cache_limit:
            self.verwerfe_preview(next(iter(self._preview_cache)))
        if index in self._preview_widgets:
            self._preview_widgets[index].set_wav_path(wav_path)
            self._preview_widgets[index]._source_signature = source_signature
        button = self._preview_buttons.get(index)
        if button:
            button.setText("Vorschau geladen")

    def _on_clip_error(
        self, index: int, error_msg: str, source_worker=None
    ):
        """Aufgerufen wenn Rendering eines Clips fehlgeschlagen ist.

        Das Preview-Widget bleibt stehen und zeigt den Fehler an (statt
        entsorgt zu werden) — so ist sichtbar, WELCHER Uebergang gescheitert
        ist. Ein Retry ueber den Karten-Button nutzt dasselbe Widget weiter.
        """
        if source_worker is not None and (
            source_worker is not self._render_worker
            or self._preview_batch_cancelled
        ):
            return
        if self._preview_batch_active and not self._preview_batch_cancelled:
            self._preview_batch_failures += 1
        widget = self._preview_widgets.get(index)
        if widget is not None:
            try:
                widget.stop_and_reset()
                widget.set_error(error_msg)
            except RuntimeError:
                # Widget bereits von Qt zerstoert
                self._preview_widgets.pop(index, None)
        button = self._preview_buttons.get(index)
        if button:
            button.setEnabled(True)
            button.setText(f"Vorschau erneut rendern ({error_msg})")


class TimelinePanel(QWidget):
    """Set Timing — HTML Timeline."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.tiles = QWidget()
        grid = QGridLayout(self.tiles)
        grid.setContentsMargins(0, 0, 0, 0)
        self._tile_labels = {}
        for name, row, column, span in (
            ("Gesamtzeit", 0, 0, 1), ("Zielzeit", 0, 1, 1),
            ("Abweichung", 0, 2, 1), ("Titel", 0, 3, 1),
            ("Titel am Höhepunkt", 1, 0, 2), ("Höhepunkt bei", 1, 2, 1),
            ("Ø Dauer/Titel", 1, 3, 1),
        ):
            tile = QFrame()
            tile.setObjectName("timelineTile")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(8, 4, 8, 4)
            tile_layout.setSpacing(2)
            tile_layout.addWidget(QLabel(name))
            value = QLabel()
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            tile_layout.addWidget(value)
            self._tile_labels[name] = value
            grid.addWidget(tile, row, column, 1, span)
        layout.addWidget(self.tiles)
        self.phase_hint = QLabel("Ablauf des Sets nach Energie-Phasen. Ein Klick springt zur Stelle in der Liste.")
        self.phase_hint.setWordWrap(True)
        layout.addWidget(self.phase_hint)
        self.phase_bar = PhaseBar()
        layout.addWidget(self.phase_bar)
        self.text_edit = QTextBrowser()
        self.text_edit.setOpenLinks(False)
        self.text_edit.document().setDocumentMargin(0)
        self.phase_bar.entry_requested.connect(
            lambda index: self.text_edit.scrollToAnchor(f"track-{index}")
        )
        layout.addWidget(self.text_edit, 1)
        self._timeline = None
        self._show_empty("<p>Keine Playlist vorhanden.</p>")

    def _show_empty(self, message):
        self._timeline = None
        self.tiles.hide()
        self.phase_hint.hide()
        self.phase_bar.hide()
        self.phase_bar.set_entries([])
        self.text_edit.setHtml(message)

    def refresh_theme(self):
        self.tiles.setStyleSheet(f"QFrame#timelineTile {{ background: {COLORS['bg_card']}; "
                                 f"border: 1px solid {COLORS['border']}; border-radius: 6px; }}")
        if self._timeline is not None:
            scroll = self.text_edit.verticalScrollBar().value()
            self._render_timeline(self._timeline)
            self.text_edit.verticalScrollBar().setValue(scroll)

    def set_timeline(
        self, playlist, transition_recommendations=None, scoring_context=None
    ):
        """Timeline aus Playlist berechnen und als HTML rendern."""
        if not playlist:
            self._show_empty("<p>Keine Playlist vorhanden.</p>")
            return

        plans = transition_plans_fuer_timeline(
            playlist, transition_recommendations
        )
        try:
            peak_position_pct = 0.65
            if scoring_context is not None:
                if not isinstance(scoring_context, Mapping):
                    raise ValueError("scoring_context muss ein Mapping sein")
                if "peak_position" in scoring_context:
                    peak_position = scoring_context["peak_position"]
                    if type(peak_position) is not int or not 40 <= peak_position <= 80:
                        raise ValueError(
                            "scoring_context.peak_position muss eine Ganzzahl "
                            "von 40 bis 80 sein"
                        )
                    peak_position_pct = peak_position / 100.0
            timeline = compute_set_timeline(
                playlist,
                transition_plans=plans,
                peak_position_pct=peak_position_pct,
            )
        except ValueError as exc:
            get_error_reporter().log_error(
                "timeline",
                str(exc),
                {
                    "track_count": len(playlist),
                    "planned_edges": [
                        index for index, plan in enumerate(plans) if plan is not None
                    ],
                },
            )
            self._show_empty(
                f"{html_style_block()}<h3>Set-Zeitlinie</h3>"
                "<p><b>Zeitlinie ungültig:</b> "
                f"{html_mod.escape(str(exc))}</p>"
            )
            return
        self._timeline = timeline
        self.tiles.show()
        self.phase_hint.show()
        self.phase_bar.show()
        self.phase_bar.set_entries(timeline.entries)
        self.refresh_theme()

    def _render_timeline(self, timeline):
        summary = get_set_timing_summary(timeline)
        peak = next((entry for entry in timeline.entries if entry.is_peak), None)
        overflow = summary["overflow_seconds"]
        values = {
            "Gesamtzeit": format_seconds_centiseconds(timeline.total_duration_minutes * 60),
            "Zielzeit": format_seconds_centiseconds(timeline.target_duration_minutes * 60),
            "Abweichung": ("+" if overflow > 0 else "") + format_seconds_centiseconds(overflow),
            "Titel": str(summary["track_count"]),
            "Titel am Höhepunkt": str(summary.get("peak_track", "—")),
            "Höhepunkt bei": format_seconds_centiseconds(peak.start_time) if peak else "—",
            "Ø Dauer/Titel": format_seconds_centiseconds(summary["avg_track_duration"]),
        }
        for name, value in values.items():
            self._tile_labels[name].setText(value)
            self._tile_labels[name].setToolTip(value)

        phase_colors = PHASE_COLORS
        phase_labels = PHASE_LABELS
        html = f"<div style='font-family: Segoe UI; font-size: 12px; color: {COLORS['text_primary']};'>"

        # Timeline-Details
        html += (
            "<table width='100%' cellspacing='0' cellpadding='4'>"
            f"<tr style='background: {COLORS['bg_panel']}; font-weight: bold;'>"
            "<td width='5'></td><td>#</td>"
            "<td width='35%'>Titel</td>"
            "<td style='padding: 5px 8px;'>Läuft ab</td>"
            "<td style='padding: 5px 8px;'>bis</td>"
            "<td style='padding: 5px 8px;'>Dauer</td>"
            "<td style='padding: 5px 8px;'>Blende danach</td>"
            "<td style='padding: 5px 8px;'>Phase</td>"
            "</tr>"
        )

        for i, entry in enumerate(timeline.entries):
            phase = entry.energy_phase
            color = phase_colors.get(phase, COLORS["text_secondary"])

            peak_marker = " *" if entry.is_peak else ""
            bg = (
                COLORS["bg_selected"]
                if entry.is_peak
                else (COLORS["bg_table_alt"] if i % 2 else COLORS["bg_card"])
            )

            if entry.transition_planned is True:
                overlap_str = f"{entry.overlap_with_next:.2f}s"
            elif entry.transition_planned is False:
                overlap_str = f"<span style='color: {COLORS['accent_danger']};'>nicht geplant</span>"
            else:
                overlap_str = "—"
            html += (
                f"<tr style='background: {bg};'>"
                f"<td width='5' bgcolor='{color}'></td>"
                f"<td style='padding: 4px 8px;'><a name='track-{i}'></a>{i + 1}</td>"
                f"<td style='padding: 4px 8px;'>{html_mod.escape(str(entry.track.title))}{peak_marker}</td>"
                f"<td style='padding: 4px 8px;'>{format_seconds_centiseconds(entry.start_time)}</td>"
                f"<td style='padding: 4px 8px;'>{format_seconds_centiseconds(entry.end_time)}</td>"
                f"<td style='padding: 4px 8px;'>{format_seconds_centiseconds(entry.playing_duration)}</td>"
                f"<td style='padding: 4px 8px;'>{overlap_str}</td>"
                f"<td style='padding: 4px 8px;'>"
                f"<span style='color: {color}; font-weight: bold;'>"
                f"{html_mod.escape(phase_labels.get(phase, phase.capitalize()).split(' — ', 1)[0])}</span></td>"
                f"</tr>"
            )

        html += "</table>"

        # Legende
        html += f"<p style='color: {COLORS['text_secondary']}; font-size: 11px;'>"
        html += "* = Titel am Höhepunkt | Blende danach = Übergangszeit zum nächsten Titel</p></div>"
        self.text_edit.setHtml(html)


class CamelotWheelWidget(QWidget):
    """Zeichnet das Camelot-Rad (A/B) mit dem Pfad des aktuellen Sets.

    Signature-Element des Ink-Navy-Gold-Designs: der harmonische Weg des Sets
    ist direkt auf dem Rad sichtbar — kurze Boegen = harmonisch, weite/rote
    Kanten = Sprung bzw. BPM-Clash.
    """

    def __init__(self, parent=None, bpm_tolerance: float = 6.0):
        super().__init__(parent)
        self._playlist = []
        self._bpm_tolerance = bpm_tolerance
        self._recommendations = {}
        self._nodes = set()
        self._keys = []
        self._scoring_context = {}
        self.setMinimumHeight(300)

    def set_playlist(
        self, playlist, bpm_tolerance: float = None,
        transition_recommendations=None, scoring_context=None,
    ):
        self._playlist = list(playlist or [])
        if bpm_tolerance is not None:
            self._bpm_tolerance = bpm_tolerance
        self._recommendations = recommendations_by_index(transition_recommendations)
        self._keys = [get_camelot_components(getattr(track, "camelotCode", "") or "")
                      for track in self._playlist]
        self._nodes = set(self._keys)
        self._scoring_context = dict(scoring_context or {})
        self.update()

    @staticmethod
    def _key_color(num: int) -> QColor:
        """Camelot-Position -> gedaempfte Spektralfarbe (Ink-Navy-Gold-Ton)."""
        c = QColor()
        c.setHsl(int(((num - 1) % 12) * 30), 140, 150)  # Sat ~55%, Light ~59%
        return c

    def _edge_color(self, track_a, track_b, index: int) -> QColor:
        """Farbe der Set-Kante nach Uebergangs-Qualitaet."""
        rec = self._recommendations.get(index)
        if getattr(rec, "plan", None) is not None:
            score = float(rec.compatibility_score) / 100.0
        else:
            # Ohne ausfuehrbaren TransitionPlan existiert keine belastbare
            # Kante. Ein isolierter Rank-1-Score darf den Plan nicht ersetzen.
            score = 0.0
        if score <= 0.001:
            return QColor(COLORS["accent_danger"])
        if score >= 0.6:
            return QColor(COLORS["accent_success"])
        return QColor(COLORS["accent_warning"])

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        radius = min(w, h) / 2.0 - 22
        r_a = radius * 0.62   # innerer Ring (A / Moll)
        r_b = radius          # aeusserer Ring (B / Dur)

        # Ring-Linien
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r in (r_a, r_b):
            p.drawEllipse(QPointF(cx, cy), r, r)

        import math

        def pos(num, r):
            ang = ((num - 1) / 12.0) * 2 * math.pi - math.pi / 2
            return QPointF(cx + math.cos(ang) * r, cy + math.sin(ang) * r)


        def ring(letter):
            return r_b if letter == "B" else r_a

        # 24 Knoten zeichnen
        for num in range(1, 13):
            for r, letter in ((r_a, "A"), (r_b, "B")):
                pt = pos(num, r)
                col = self._key_color(num)
                used = (num, letter) in self._nodes
                if not used:
                    col.setAlpha(90)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(col))
                rad = 6.0 if used else 4.5
                p.drawEllipse(pt, rad, rad)
            # Zahl zwischen den Ringen
            lp = pos(num, (r_a + r_b) / 2.0)
            p.setPen(QColor(COLORS["text_secondary"]))
            f = QFont()
            f.setPointSize(7)
            p.setFont(f)
            p.drawText(QRectF(lp.x() - 10, lp.y() - 8, 20, 16),
                       Qt.AlignmentFlag.AlignCenter, str(num))

        # Set-Pfad (Kanten mit Pfeil-Farbe nach Qualitaet)
        for i, ((n1, letter1), (n2, letter2)) in enumerate(zip(self._keys, self._keys[1:])):
            if not n1 or not n2:
                continue
            p1, p2 = pos(n1, ring(letter1)), pos(n2, ring(letter2))
            col = self._edge_color(self._playlist[i], self._playlist[i + 1], i)
            pen = QPen(col, 2.0)
            if col.name() == QColor(COLORS["accent_danger"]).name():
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(p1, p2)

        # Reihenfolge-Badges auf dem tatsaechlich besuchten A-/B-Knoten
        for idx, (num, letter) in enumerate(self._keys):
            if not num:
                continue
            pt = pos(num, ring(letter))
            p.setPen(QPen(self._key_color(num), 1.5))
            p.setBrush(QBrush(QColor(COLORS["bg_main"])))
            p.drawEllipse(pt, 8.5, 8.5)
            p.setPen(QColor(COLORS["text_bright"]))
            f = QFont()
            f.setPointSize(7)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRectF(pt.x() - 10, pt.y() - 9, 20, 18),
                       Qt.AlignmentFlag.AlignCenter, str(idx + 1))

        # Zentrum-Label
        p.setPen(QColor(COLORS["text_dim"]))
        f = QFont()
        f.setPointSize(7)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(cx - 40, cy - 8, 80, 16),
                   Qt.AlignmentFlag.AlignCenter, "CAMELOT")
        p.end()


class AnalyticsPanel(QWidget):
    """Tonarten, Qualitätswerte und Hörtest-Aktionen."""

    hearing_prepare_requested = pyqtSignal()
    hearing_open_requested = pyqtSignal()
    hearing_preview_requested = pyqtSignal()
    hearing_rating_requested = pyqtSignal()
    hearing_fit_requested = pyqtSignal()
    hearing_csv_fit_requested = pyqtSignal()
    hearing_server_requested = pyqtSignal()
    hearing_audit_requested = pyqtSignal()
    hearing_cancel_requested = pyqtSignal()
    hearing_discovery_requested = pyqtSignal()
    hearing_blind_requested = pyqtSignal()
    hearing_blind_check_requested = pyqtSignal()
    collection_requested = pyqtSignal()
    measurement_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(5)

        # Signature: Camelot-Rad mit Set-Pfad (Ink Navy Gold)
        self.wheel = CamelotWheelWidget()
        self.wheel.setMinimumSize(0, 0)
        top = QHBoxLayout()
        self.key_overview = KeyOverview(self.wheel)
        self.key_overview.setFixedWidth(218)
        top.addWidget(self.key_overview)
        self.report = QWidget()
        report_layout = QVBoxLayout(self.report)
        report_layout.setContentsMargins(4, 2, 4, 2)
        report_layout.setSpacing(5)
        self.meters = QWidget()
        meter_layout = QGridLayout(self.meters)
        meter_layout.setContentsMargins(0, 0, 0, 0)
        meter_layout.setVerticalSpacing(3)
        meter_layout.addWidget(QLabel("<b>Playlist-Qualität</b>"), 0, 0, 1, 3)
        self.score_notice_label = QLabel("Übergangsnoten: berechnet, nicht durch Hören bestätigt.")
        self.score_notice_label.setWordWrap(True)
        self.score_notice_label.setStyleSheet(
            f"QLabel {{ color: {COLORS['text_secondary']}; font-size: 11px; font-style: italic; }}"
        )
        meter_layout.addWidget(self.score_notice_label, 1, 0, 1, 3)
        self._meter_values = {}
        for row, (key, label) in enumerate((
            ("overall_score", "Gesamtqualität"),
            ("harmonic_flow", "Harmonischer Fluss"),
            ("energy_consistency", "Energiekonsistenz"),
            ("bpm_smoothness", "BPM-Stetigkeit"),
        ), 2):
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setAccessibleName(label)
            value = QLabel()
            meter_layout.addWidget(QLabel(label), row, 0)
            meter_layout.addWidget(bar, row, 1)
            meter_layout.addWidget(value, row, 2)
            self._meter_values[key] = bar, value
        meter_layout.setColumnStretch(1, 1)
        report_layout.addWidget(self.meters)
        self.summary = QWidget()
        summary_layout = QVBoxLayout(self.summary)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_layout.setSpacing(4)
        summary_layout.addWidget(QLabel("<b>Einzelwerte</b>"))
        facts = QGridLayout()
        facts.setSpacing(2)
        self._facts = {}
        for row, (key, label) in enumerate((
            ("avg_harmonic_score", "Durchschnittliche Harmonikbewertung"),
            ("avg_energy_jump", "Durchschnittlicher Energiesprung"),
            ("avg_bpm_jump", "Durchschnittlicher BPM-Sprung"),
        )):
            facts.addWidget(QLabel(label), row, 0)
            value = QLabel()
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            facts.addWidget(value, row, 1)
            self._facts[key] = value
        summary_layout.addLayout(facts)
        self.search_summary_label = QLabel("")
        self.search_summary_label.setWordWrap(True)
        self.search_summary_label.setStyleSheet(
            f"QLabel {{ color: {COLORS['text_primary']}; font-size: 11px; padding: 2px 0; }}"
        )
        self.search_summary_label.hide()
        summary_layout.addWidget(self.search_summary_label)
        summary_layout.addWidget(QLabel("<b>Hinweise</b>"))
        self._advice = []
        for _ in range(4):
            hint = QLabel()
            hint.setWordWrap(True)
            hint.setTextFormat(Qt.TextFormat.RichText)
            summary_layout.addWidget(hint)
            self._advice.append(hint)
        report_layout.addWidget(self.summary)
        self.empty_report = QLabel("Keine Analyse-Daten vorhanden.")
        report_layout.addWidget(self.empty_report)
        report_layout.addStretch()
        top.addWidget(self.report, 1)
        layout.addLayout(top, 1)
        self._quality_metrics = {}

        self.hearing_box = QFrame()
        hearing_box = self.hearing_box
        hearing_box.setObjectName("qualityActions")
        hearing_layout = QGridLayout(hearing_box)
        hearing_layout.setContentsMargins(5, 4, 5, 4)
        hearing_layout.setVerticalSpacing(4)
        self.collection_button = QPushButton("Sammlung verwalten")
        self.collection_button.setToolTip(
            "Musikordner inventarisieren und Änderungen prüfen. Liest Dateipfade, "
            "Größen und Änderungszeiten; führt keine Audioanalyse aus."
        )
        self.collection_button.clicked.connect(self.collection_requested)
        self.measurement_button = QPushButton("Messdiagnosen anzeigen")
        self.measurement_button.setToolTip(
            "Gespeicherte Messgründe und Fenster der aktuell analysierten Titel ansehen. "
            "Keine erneute Analyse. Fehlende Diagnosen bleiben unbekannt; dies ist kein musikalischer Qualitätsnachweis."
        )
        self.measurement_button.clicked.connect(self.measurement_requested)
        self.hearing_prepare_button = QPushButton("Hörtest erstellen")
        self.hearing_open_button = QPushButton("Satz öffnen")
        self.hearing_discovery_button = QPushButton("Sätze / Fortschritt")
        self.hearing_blind_button = QPushButton("A/B-Blindsatz vorbereiten")
        self.hearing_blind_check_button = QPushButton("A/B-Integrität prüfen")
        self.hearing_blind_check_button.setToolTip("Lokale Referenz-JSON oder portable CSV-Session samt getrenntem Schlüssel lesend prüfen. Keine Bewertung oder Statistik.")
        self.hearing_preview_button = QPushButton("Höransicht")
        self.hearing_rating_button = QPushButton("In der App bewerten")
        self.hearing_rating_button.setEnabled(False)
        self.hearing_server_button = QPushButton("Bewerten im Browser")
        self.hearing_fit_button = QPushButton("Bewertungen auswerten")
        self.hearing_csv_fit_button = QPushButton("Einzel-CSV auswerten")
        self.hearing_csv_fit_button.setToolTip("Separaten Einzel-CSV-Ordner auswerten, ohne den geöffneten Satz zu wechseln. Kein Audio-Fallback für Laden oder Bewerten.")
        self.hearing_audit_button = QPushButton("Kandidaten-Replay prüfen")
        self.hearing_cancel_button = QPushButton("Vorgang abbrechen")
        self.hearing_cancel_button.setEnabled(False)
        self.hearing_audit_button.setEnabled(False)
        self.hearing_server_button.setEnabled(False)
        self.hearing_preview_button.setEnabled(False)
        self.hearing_fit_button.setEnabled(False)
        self.hearing_prepare_button.clicked.connect(self.hearing_prepare_requested)
        self.hearing_open_button.clicked.connect(self.hearing_open_requested)
        self.hearing_discovery_button.clicked.connect(self.hearing_discovery_requested)
        self.hearing_blind_button.clicked.connect(self.hearing_blind_requested)
        self.hearing_blind_check_button.clicked.connect(self.hearing_blind_check_requested)
        self.hearing_preview_button.clicked.connect(self.hearing_preview_requested)
        self.hearing_rating_button.clicked.connect(self.hearing_rating_requested)
        self.hearing_server_button.clicked.connect(self.hearing_server_requested)
        self.hearing_fit_button.clicked.connect(self.hearing_fit_requested)
        self.hearing_csv_fit_button.clicked.connect(self.hearing_csv_fit_requested)
        self.hearing_audit_button.clicked.connect(self.hearing_audit_requested)
        self.hearing_cancel_button.clicked.connect(self.hearing_cancel_requested)
        for row, (title, buttons) in enumerate((
            ("Sammlung", (self.collection_button, self.measurement_button)),
            ("Hörtest anlegen", (self.hearing_prepare_button, self.hearing_open_button,
                                self.hearing_discovery_button, self.hearing_blind_button)),
            ("Anhören & bewerten", (self.hearing_preview_button, self.hearing_rating_button,
                                    self.hearing_server_button)),
            ("Auswerten & prüfen", (self.hearing_fit_button, self.hearing_csv_fit_button,
                                   self.hearing_audit_button, self.hearing_blind_check_button,
                                   self.hearing_cancel_button)),
        )):
            row_label = QLabel(title)
            row_label.setStyleSheet("font-size: 10px;")
            hearing_layout.addWidget(row_label, row, 0)
            controls = QHBoxLayout()
            controls.setSpacing(2)
            for button in buttons:
                button.setProperty("qualityAction", True)
                button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                controls.addWidget(button)
            controls.addStretch()
            hearing_layout.addLayout(controls, row, 1)
        hearing_layout.setColumnStretch(1, 1)
        layout.addWidget(hearing_box)
        self.hearing_status = QLabel("Hörtests vorbereiten, in der App anhören/bewerten und getrennt prüfen/auswerten.")
        self.hearing_status.setWordWrap(True)
        layout.addWidget(self.hearing_status)
        self.refresh_theme()

    def set_analytics(
        self, quality_metrics, playlist=None, bpm_tolerance=6.0,
        transition_recommendations=None, scoring_context=None,
        generation_result=None,
    ):
        """Zeigt die publizierten Qualitätsmetriken und Tonartwechsel."""
        self.wheel.set_playlist(
            playlist or [], bpm_tolerance,
            transition_recommendations, scoring_context,
        )
        context = scoring_context or {}
        self.key_overview.set_playlist(
            playlist or [], context.get("harmonic_strictness", 7),
            context.get("allow_experimental", True),
        )
        self._quality_metrics = quality_metrics
        recs_by_idx = recommendations_by_index(transition_recommendations)
        if playlist:
            self._transition_recommendations = tuple(
                recs_by_idx[i]
                for i in range(max(0, len(playlist) - 1))
                if i in recs_by_idx
            )
        else:
            self._transition_recommendations = tuple(recs_by_idx.values())
        self.refresh_hearing_notice()
        search_summary = format_search_summary(generation_result)
        self.search_summary_label.setText(search_summary)
        self.search_summary_label.setVisible(bool(search_summary))
        self.refresh_theme()

    def refresh_hearing_notice(self):
        heard_notes = load_heard_transition_notes()
        planned_count, rated_count = count_heard_transitions(
            getattr(self, "_transition_recommendations", ()), heard_notes
        )
        self.score_notice_label.setText(score_hearing_notice(planned_count, rated_count))

    def refresh_theme(self):
        self.hearing_box.setStyleSheet(f"""
            QFrame#qualityActions {{ background: {COLORS["bg_panel"]}; border-radius: 5px; }}
            QPushButton[qualityAction="true"], QPushButton[qualityAction="true"]:disabled {{
                font-family: "Segoe UI";
                font-size: 10px;
                padding: 3px 2px;
            }}
            QPushButton[qualityAction="true"]:disabled {{
                color: {COLORS["text_secondary"]};
                background: {COLORS["bg_main"]};
                border-color: {COLORS["bg_main"]};
            }}
        """)
        quality_metrics = self._quality_metrics
        self.meters.setVisible(bool(quality_metrics))
        self.summary.setVisible(bool(quality_metrics))
        self.empty_report.setVisible(not quality_metrics)
        for hint in self._advice:
            hint.setStyleSheet(f"background: {COLORS['bg_card']}; padding: 3px 5px; border-radius: 5px;")
        if not quality_metrics:
            return

        for key, (bar, value) in self._meter_values.items():
            metric = quality_metrics.get(key, 0)
            bar.setValue(round(metric * 1000))
            bar.setStyleSheet(f"QProgressBar {{ background: {COLORS['bg_card']}; border: none; }} "
                              f"QProgressBar::chunk {{ background: {COLORS['accent_primary']}; }}")
            value.setText(f"{metric * 100:.1f}".replace(".", ",") + " %")
        for key, value in self._facts.items():
            metric = quality_metrics.get(key)
            if metric is None:
                value.setText("Nicht vorhanden")
                continue
            formatted = f"{metric:.1f}".replace(".", ",")
            value.setText(formatted + ("/100" if key == "avg_harmonic_score" else ""))

        overall_score = quality_metrics.get("overall_score", 0)
        if overall_score >= 0.8:
            overall_advice = "<b>Sehr gute Playlist!</b> Harmonischer Fluss für DJ-Sets."
        elif overall_score >= 0.6:
            overall_advice = "<b>Gute Playlist.</b> Kleine Verbesserungen sind möglich."
        else:
            overall_advice = "<b>Anpassungen prüfen.</b> Andere Strategie oder BPM-Toleranz ausprobieren."

        self._advice[0].setText(overall_advice)
        self._advice[0].show()
        for hint, key, message in zip(self._advice[1:], (
            "harmonic_flow", "energy_consistency", "bpm_smoothness",
        ), (
            "Harmonische Strenge erhöhen oder „Harmonic Flow“ wählen.",
            "Für einen besseren Energieverlauf „Context Flow“ oder „Energy Wave“ wählen.",
            "BPM-Toleranz erhöhen oder „Consistent“ wählen.",
        )):
            hint.setText(message)
            hint.setVisible(quality_metrics.get(key, 0) < 0.6)


class ToolTipEventFilter(QObject):
    """
    Globaler EventFilter, der Tooltips unendlich lange (bis zu 10 Minuten) 
    anzeigt, solange die Maus still auf dem Widget verweilt.
    """
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ToolTip:
            if isinstance(obj, QWidget) and obj.toolTip():
                # Zeige den Tooltip manuell an der Cursor-Position mit 600.000 ms (10 Minuten)
                QToolTip.showText(QCursor.pos(), obj.toolTip(), obj, QRect(), 600000)
                return True
        return super().eventFilter(obj, event)


# ══════════════════════════════════════════════════════════════════
# MainWindow — Sidebar-Layout mit 5 Content-Panels
# ══════════════════════════════════════════════════════════════════


class _MainStatusBar(StatusBarWidget):
    def setToolTip(self, text):
        if text and not self.toolTip():
            self._normal_style = self.styleSheet()
        super().setToolTip(text)

    def set_status(self, text):
        if self.toolTip():
            self.setToolTip("")
            self.setStyleSheet(self._normal_style)
        super().set_status(text)


class MainWindow(ResultPublicationMixin, QMainWindow):
    _publication_widget_types = staticmethod(lambda: (
        PlaylistPanel, MixTipsPanel, TimelinePanel, AnalyticsPanel, ToolbarWidget,
    ))
    _publication_error_reporter = staticmethod(lambda: get_error_reporter())

    def __init__(self, settings=None):
        super().__init__()
        from hpg_core import __version__ as hpg_version
        self.setWindowTitle(f"Harmonic Playlist Generator v{hpg_version}")
        self.resize(1100, 750)
        self.playlist = []
        self.current_generation_result = None
        self.analyzed_raw_tracks = []
        self._repair_library = None
        self._replacement_excluded = set()
        self._published_all_tracks = False
        self._replacement_from_cache = False
        self.quality_metrics = {}
        self.current_playlist_mode = "Harmonic Flow"
        self.current_scoring_context = {}  # HPG-001: aktiver Scoring-Vertrag
        self._analysis_issues: tuple[AnalysisIssue, ...] = ()
        self.worker = None
        self.ai_worker = None
        self.playlist_worker = None
        self._verified_edit_worker = None
        self._candidate_check_worker = None
        self._candidate_check_paused = False
        self._candidate_check_done = None
        self._dependency_worker = None
        self.run_state = RunState.IDLE
        self._cancelling_preview = False
        self._run_settings = None
        self._published_settings = {}
        self._pending_genre_start = None
        self._export_blocked = False
        self._ranking_stale = False
        self._playlist_selection_report = None
        self._playlist_selection_warning = ""
        self._run_id = 0
        self._previous_analysis = None
        self._close_pending = False
        self._retired_mix_tips_panels = set()
        self._hearing_worker = None
        self._hearing_analysis_pending = None
        self._collection_dialog = None
        self._collection_training_request = None
        self._collection_exports = []
        self._hearing_pending_cohort = None
        self._hearing_action = None
        self._hearing_pending_rating = None
        self._hearing_pending_proposal = None
        self._hearing_pending_audit = None
        self._hearing_refresh_pending = False
        self._hearing_pending_discovery = None
        self._hearing_refresh_worker = None
        self._hearing_set_path = ""
        self._hearing_cache_path = ""
        self._hearing_process = None
        self._hearing_port_attempts = 0
        self._hearing_server_stop_requested = False
        self._hearing_server_retry = None
        self._hearing_server_started = False
        self._hearing_native_active = False
        self._hearing_network = QNetworkAccessManager(self)
        self._settings = (
            settings
            if settings is not None
            else QSettings("HPG", "HarmonicPlaylistGenerator")
        )
        self._restoring_ui_settings = True

        self.init_ui()
        self.connect_signals()
        self._restore_ui_settings()
        self._last_saved_ui_state = self._ui_settings_state()
        self._connect_ui_settings()
        self._restoring_ui_settings = False
        self.check_dependencies_and_warn()

    @staticmethod
    def _validated_ui_state(raw) -> dict:
        """Validiert gespeicherte Bedienwerte; ungueltige Felder fallen weg."""
        if not isinstance(raw, dict) or raw.get("version") != GUI_SETTINGS_SCHEMA_VERSION:
            return {}
        state = {}
        folder = raw.get("folder")
        if isinstance(folder, str) and os.path.isdir(folder) and os.access(folder, os.R_OK):
            state["folder"] = os.path.normpath(folder)
        strategy = raw.get("strategy")
        if isinstance(strategy, str):
            resolved_strategy = STRATEGY_ALIASES.get(strategy, strategy)
            if resolved_strategy in STRATEGIES:
                state["strategy"] = resolved_strategy

        def finite_number(name, minimum, maximum, *, integer=False):
            value = raw.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return
            # Erst begrenzen, damit auch sehr große JSON-Ganzzahlen sicher ausscheiden.
            if not minimum <= value <= maximum:
                return
            state[name] = int(value) if integer else value

        finite_number("bpm_tolerance", 1, sys.float_info.max, integer=True)
        if "bpm_tolerance" in state:
            # Migration alter GUI-Staende (frueher bis 15): kontrolliert auf
            # den realen lokalen Paarvertrag klemmen.
            state["bpm_tolerance"] = min(2, state["bpm_tolerance"])
        workers = raw.get("analysis_workers")
        if type(workers) is int and 0 <= workers <= (os.cpu_count() or 1):
            state["analysis_workers"] = workers
        finite_number("peak_position", 40, 80, integer=True)
        finite_number("target_energy", 0, 100, integer=True)
        finite_number("harmonic_strictness", 1, 10, integer=True)
        finite_number("genre_weight", 0, 100, integer=True)
        for name in ("bpm_from", "bpm_to"):
            if type(raw.get(name)) is int:
                finite_number(name, 0, 300, integer=True)
        values = raw.get("bpm_values")
        if isinstance(values, str) and len(values) <= 32767:
            try:
                parse_bpm_values(values)
            except ValueError:
                pass
            else:
                state["bpm_values"] = values
        if raw.get("offbeat_mode") in offbeat.MODES:
            state["offbeat_mode"] = raw["offbeat_mode"]
        genres = raw.get("genre_filter")
        if isinstance(genres, list):
            from hpg_core.genres import OTHER_WORLD
            state["genre_filter"] = [
                genre for genre in (TECHNO_WORLD, PSYTRANCE_WORLD, OTHER_WORLD) if genre in genres
            ]
        playlist_length = raw.get("playlist_length")
        if type(playlist_length) is int and 0 <= playlist_length <= 1000:
            state["playlist_length"] = playlist_length
        if raw.get("energy_direction") in ("Auto", "Build Up", "Cool Down", "Maintain"):
            state["energy_direction"] = raw["energy_direction"]
        for name in (
            "allow_experimental", "genre_mixing", "ai_enabled",
            "target_energy_enabled", "verify_audio", "three_sets",
        ):
            if isinstance(raw.get(name), bool):
                state[name] = raw[name]
        if raw.get("ai_provider") in ("Ollama", "LM Studio"):
            state["ai_provider"] = raw["ai_provider"]
        model = raw.get("ai_model")
        if isinstance(model, str) and len(model.strip()) <= 256:
            state["ai_model"] = model.strip()
        return state

    def _restore_ui_settings(self) -> None:
        try:
            raw = self._settings.value(GUI_SETTINGS_KEY, "")
            state = self._validated_ui_state(json.loads(raw)) if raw else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            state = {}
        panel = self.library_panel
        advanced = panel.advanced_params
        if "strategy" in state:
            panel.strategy_combo.setCurrentText(state["strategy"])
        if "bpm_tolerance" in state:
            panel.bpm_tolerance_slider.setValue(state["bpm_tolerance"])
        if "playlist_length" in state:
            panel.playlist_length_box.setValue(state["playlist_length"])
        if "bpm_values" in state:
            panel.track_filter.bpm_values.setText(state["bpm_values"])
        panel.track_filter.restore_genres(state.get("genre_filter", []))
        panel.track_filter.restore_offbeat_mode(state.get("offbeat_mode", "off"))
        if "energy_direction" in state:
            advanced.energy_direction.setCurrentIndex(advanced.energy_direction.findData(state["energy_direction"]))
        for name, control in (
            ("analysis_workers", panel.analysis_workers_box),
            ("bpm_from", panel.track_filter.bpm_from),
            ("bpm_to", panel.track_filter.bpm_to),
            ("peak_position", advanced.peak_position_slider),
            ("target_energy", advanced.target_energy_slider),
            ("harmonic_strictness", advanced.harmonic_strictness),
            ("genre_weight", advanced.genre_weight),
        ):
            if name in state:
                control.setValue(state[name])
        for name, control in (
            ("allow_experimental", advanced.allow_experimental),
            ("verify_audio", panel.verify_audio_box),
            ("three_sets", panel.three_sets_box),
            ("genre_mixing", advanced.genre_mixing),
            ("target_energy_enabled", advanced.target_energy_enabled),
        ):
            if name in state:
                control.setChecked(state[name])
        provider = state.get("ai_provider")
        if provider:
            advanced.ollama_radio.blockSignals(True)
            advanced.lmstudio_radio.blockSignals(True)
            advanced.ollama_radio.setChecked(provider == "Ollama")
            advanced.lmstudio_radio.setChecked(provider == "LM Studio")
            advanced.ollama_radio.blockSignals(False)
            advanced.lmstudio_radio.blockSignals(False)
        model = state.get("ai_model", "")
        if model:
            advanced.model_combo.addItem(model)
            advanced.model_combo.setCurrentText(model)
        if "folder" in state:
            panel.set_folder_path(state["folder"])
        self._set_playlist_strategy(panel.strategy_combo.currentText())
        advanced.apply_strategy_support(panel.strategy_combo.currentText())

    def _connect_ui_settings(self) -> None:
        panel = self.library_panel
        advanced = panel.advanced_params
        signals = (
            panel.folder_selected,
            panel.strategy_combo.currentTextChanged,
            panel.playlist_length_box.valueChanged,
            panel.bpm_tolerance_slider.valueChanged,
            panel.verify_audio_box.toggled,
            panel.three_sets_box.toggled,
            panel.track_filter.genres_changed,
            panel.track_filter.bpm_from.valueChanged,
            panel.track_filter.bpm_to.valueChanged,
            panel.track_filter.bpm_values.textChanged,
            panel.track_filter.offbeat_mode.currentIndexChanged,
            panel.analysis_workers_box.valueChanged,
            advanced.energy_direction.currentTextChanged,
            advanced.peak_position_slider.valueChanged,
            advanced.target_energy_enabled.toggled,
            advanced.target_energy_slider.valueChanged,
            advanced.harmonic_strictness.valueChanged,
            advanced.allow_experimental.toggled,
            advanced.genre_mixing.toggled,
            advanced.genre_weight.valueChanged,
            advanced.ai_enabled_checkbox.toggled,
            advanced.ollama_radio.toggled,
            advanced.lmstudio_radio.toggled,
            advanced.model_combo.currentTextChanged,
        )
        for signal in signals:
            signal.connect(self._save_ui_settings)
        panel.verify_audio_box.toggled.connect(lambda _on: self._sync_candidate_check())

    def _ui_settings_state(self) -> dict:
        panel = self.library_panel
        advanced = panel.advanced_params
        return {
            "version": GUI_SETTINGS_SCHEMA_VERSION,
            "folder": panel.current_folder or "",
            "strategy": panel.strategy_combo.currentText(),
            "playlist_length": panel.playlist_length_box.value(),
            "bpm_tolerance": panel.bpm_tolerance_slider.value(),
            "verify_audio": panel.verify_audio_box.isChecked(),
            "three_sets": panel.three_sets_box.isChecked(),
            "genre_filter": panel.track_filter.persistent_genres(),
            "bpm_from": panel.track_filter.bpm_from.value(),
            "bpm_to": panel.track_filter.bpm_to.value(),
            "bpm_values": panel.track_filter.bpm_values.text(),
            "offbeat_mode": panel.track_filter.offbeat_mode.currentData(),
            "analysis_workers": panel.analysis_workers_box.value(),
            "energy_direction": advanced.energy_direction.currentData(),
            "peak_position": advanced.peak_position_slider.value(),
            "target_energy_enabled": advanced.target_energy_enabled.isChecked(),
            "target_energy": advanced.target_energy_slider.value(),
            "harmonic_strictness": advanced.harmonic_strictness.value(),
            "allow_experimental": advanced.allow_experimental.isChecked(),
            "genre_mixing": advanced.genre_mixing.isChecked(),
            "genre_weight": advanced.genre_weight.value(),
            "ai_enabled": False,
            "ai_provider": "LM Studio" if advanced.lmstudio_radio.isChecked() else "Ollama",
            "ai_model": advanced.model_combo.currentText().strip(),
        }

    def _save_ui_settings(self, *_args) -> bool:
        if self._restoring_ui_settings:
            return False
        state = self._ui_settings_state()
        previous = getattr(self, "_last_saved_ui_state", {})
        changed = {key: value for key, value in state.items()
                   if key not in previous or previous[key] != value}
        if not changed:
            return True
        try:
            # Ein unveraendertes Fenster darf beim Schliessen keine neueren
            # Werte eines anderen Fensters/Testlaufs zurueckschreiben.
            self._settings.sync()
            raw = self._settings.value(GUI_SETTINGS_KEY, "")
            try:
                stored = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                stored = {}
            if not isinstance(stored, dict) or stored.get("version") != GUI_SETTINGS_SCHEMA_VERSION:
                stored = dict(state)
            stored.update(changed)
            self._settings.setValue(
                GUI_SETTINGS_KEY,
                json.dumps(stored, ensure_ascii=False, separators=(",", ":")),
            )
            self._settings.sync()
            status = getattr(self._settings, "status", lambda: QSettings.Status.NoError)()
            if status != QSettings.Status.NoError:
                raise OSError(f"QSettings-Status {status}")
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            get_error_reporter().log_error("gui_settings_save", str(exc), {})
            return False
        self._last_saved_ui_state = state
        return True

    def check_dependencies_and_warn(self):
        """Prueft optionale Dienste im Hintergrund und aktualisiert danach die UI."""
        if self._dependency_worker and self._dependency_worker.isRunning():
            return
        ai_provider = hpg_config.AI_PROVIDER
        url = (
            hpg_config.AI_API_URL_LMSTUDIO
            if ai_provider == "LM Studio"
            else hpg_config.AI_API_URL_OLLAMA
        )
        worker = DependencyCheckWorker(ai_provider, url, parent=self)
        self._dependency_worker = worker
        worker.checked.connect(
            lambda pedalboard_installed, ai_online, rekordbox_running,
            source=worker:
            self._on_dependencies_checked(
                pedalboard_installed, ai_online, rekordbox_running,
                ai_provider, source
            )
        )
        worker.finished.connect(
            lambda source=worker: self._cleanup_dependency_worker(source)
        )
        worker.start()

    def _cleanup_dependency_worker(self, worker):
        if self._dependency_worker is not worker:
            return
        self._dependency_worker = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_dependencies_checked(
        self, pedalboard_installed, ai_online, rekordbox_running,
        ai_provider, source_worker=None
    ):
        if (
            source_worker is not None
            and source_worker is not self._dependency_worker
        ):
            return
        warnings = []
        if not pedalboard_installed:
            warnings.append("• Pedalboard fehlt: Frequenzweichen (EQ-Swap) werden über eine SciPy-Alternative berechnet. Der echte Dynamik-Kompressor ist inaktiv.")
        # Die KI-Metadaten sind in der Oberflaeche abgeschaltet (ai_enabled immer
        # False); ein offener KI-Server ist deshalb keine Einschraenkung und
        # darf keine dauerhafte Warnung in die Statusleiste setzen.
        if rekordbox_running:
            # Rekordbox checkpointet sein WAL erst beim Beenden nach master.db.
            # Waehrend es laeuft, liest HPG einen aelteren Stand.
            warnings.append("• Rekordbox läuft: HPG liest die Datenbank erst nach dem Beenden von Rekordbox aktuell. Frisch analysierte Titel fehlen dann noch und werden neu berechnet. Für aktuelle Metadaten Rekordbox schließen.")

        if warnings:
            warn_text = "System-Hinweis: Einige Dienste sind eingeschränkt (Für Details hier hovern)"
            self.status_bar.set_status(warn_text)
            self.status_bar.setToolTip("\n".join(warnings))
            # Audit-Fix 2026-07-21: status_bar ist ein StatusBarWidget(QWidget),
            # KEIN QStatusBar -> der alte QStatusBar-Selektor matchte nie, die
            # orange Warnfarbe erschien nicht. Korrekter Widget-Typ.
            self.status_bar.setStyleSheet("StatusBarWidget { background-color: #2b1f1a; color: #ffaa00; font-weight: bold; }")

    def init_ui(self):
        # Zentrales Widget
        central = QWidget()
        central.setObjectName("mainWorkspace")
        central.setStyleSheet("""
            #mainWorkspace QWidget { font-family: "Segoe UI"; font-size: 12px; }
            #mainWorkspace QLabel { background: transparent; }
            #mainWorkspace QGroupBox[parameterGroup="true"] { margin-top: 11px; padding-top: 9px; }
            #mainWorkspace QPushButton { padding: 4px 8px; border-radius: 5px; }
        """)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Sidebar links
        self.sidebar = SidebarWidget()
        main_layout.addWidget(self.sidebar)

        # Rechte Seite: Toolbar + Content + StatusBar
        right_layout = QVBoxLayout()
        self._right_layout = right_layout
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Toolbar
        self.toolbar = ToolbarWidget()
        right_layout.addWidget(self.toolbar)
        self.toolbar.hide()

        # Content-Stack (5 Panels statt 3 Views)
        self.content_stack = QStackedWidget()
        self.content_stack.setMinimumSize(0, 0)
        self.content_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(740, 560)

        self.library_panel = LibraryPanel()
        self.playlist_panel = PlaylistPanel()
        self.mix_tips_panel = MixTipsPanel()
        self.timeline_panel = TimelinePanel()
        self.analytics_panel = AnalyticsPanel()

        self.playlist_panel.layout().insertWidget(0, self.library_panel)
        self.advanced_page = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_page)
        advanced_header = QHBoxLayout()
        back = QPushButton("← Zurück zur Playlist")
        back.clicked.connect(lambda: self.sidebar.set_active(0))
        advanced_header.addWidget(back)
        advanced_header.addWidget(QLabel("<b>Erweiterte Parameter</b>"))
        advanced_header.addStretch()
        advanced_layout.addLayout(advanced_header)
        advanced_scroll = QScrollArea()
        advanced_scroll.setWidgetResizable(True)
        advanced_scroll.setFrameShape(QFrame.Shape.NoFrame)
        advanced_scroll.setWidget(self.library_panel.advanced_params)
        self.library_panel.advanced_params.show()
        advanced_layout.addWidget(advanced_scroll, 1)
        shortcut_hint = QLabel(
            "Ctrl+G Playlist generieren · Ctrl+E Playlist exportieren · Ctrl+1 bis Ctrl+4 Ansicht wechseln"
        )
        shortcut_hint.setWordWrap(True)
        advanced_layout.addWidget(shortcut_hint)
        self.library_panel.advanced_toggle.clicked.connect(
            lambda: self.content_stack.setCurrentWidget(self.advanced_page)
        )
        self.content_stack.addWidget(self.advanced_page)
        self.content_stack.addWidget(self.playlist_panel)  # Index 1
        self.content_stack.addWidget(self.mix_tips_panel)  # Index 2
        self.content_stack.addWidget(self.timeline_panel)  # Index 3
        self.content_stack.addWidget(self.analytics_panel)  # Index 4

        self.content_stack.setCurrentWidget(self.playlist_panel)
        right_layout.addWidget(self.content_stack, 1)

        # StatusBar
        self.status_bar = _MainStatusBar()
        self.status_bar.status_label.setAccessibleDescription(self.toolbar.workflow_label.text())
        right_layout.addWidget(self.status_bar)

        main_layout.addLayout(right_layout, 1)
        self.setCentralWidget(central)
        self._theme_colors = dict(COLORS)
        self.sidebar.theme_switcher.theme_changed.connect(self._refresh_theme)

    def open_saved_set(self, path=None):
        from hpg_core.saved_set import load_result, missing_source_paths
        if self._run_is_active():
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "HPG-Set öffnen", str(Path.home() / "Music"), "HPG-Set (*.hpgset)")
        if path:
            try:
                result = load_result(path)
                self._publish_with_settings(result, {})
                self.mix_tips_panel._loaded_plans = True
                self.analyzed_raw_tracks = list(result.tracks)
                self.library_panel.track_filter.set_offbeat_results(())
                self._repair_library = tuple(result.tracks)
                self._replacement_excluded.clear()
                self._replacement_from_cache = True
                self._published_all_tracks = False
                self._analysis_issues = ()
                self._playlist_selection_report = None
                self._playlist_selection_warning = ""
                self._run_settings = None
                self._pending_genre_start = None
                self.sidebar.set_active(0)
                missing = missing_source_paths(result)
                # Publishing rebuilds the playlist panel; its default export
                # availability only checks membership. The toolbar is separate.
                # Set both from the same source-availability rule.
                can_export = bool(result.tracks) and not missing
                self._set_run_state(RunState.IDLE)
                self._set_export_enabled(can_export)
                status = (f"Gespeicherte Playlist geladen: {len(result.tracks)} Titel. "
                          "Ob ein Vorschlag am Ton geprüft ist, steht in seiner Zeile. "
                          "Keine musikalische Freigabe.")
                if missing:
                    status += f" {len(missing)} Quellen fehlen oder sind nicht lesbar; Export gesperrt."
                self.status_bar.set_status(status)
                self.status_bar.status_label.setAccessibleDescription(status)
                self.status_bar.clear_hint()
            except Exception as exc:
                QMessageBox.warning(self, "Set konnte nicht geöffnet werden", str(exc))

    def _setup_shortcuts(self):
        """Tastenkürzel fuer Generierung, Export und Sidebar-Navigation."""
        self.menuBar().addAction("HPG-Set öffnen …", lambda: self.open_saved_set()).setShortcut(QKeySequence("Ctrl+O"))
        self.menuBar().addAction(
            "Geladene Playlist neu sortieren", self.regenerate_loaded_playlist
        ).setShortcut(QKeySequence("Ctrl+R"))
        # Ctrl+G → Playlist generieren
        QShortcut(QKeySequence("Ctrl+G"), self).activated.connect(self.start_analysis)
        # Ctrl+E → Export
        QShortcut(QKeySequence("Ctrl+E"), self).activated.connect(self.export_playlist)
        for i in range(len(self.sidebar.NAV_ITEMS)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(
                lambda idx=i: self.sidebar.set_active(idx)
            )

    def connect_signals(self):
        self._setup_shortcuts()

        # Sidebar → Content-Stack
        self.sidebar.nav_changed.connect(self._on_nav_changed)

        # Logging-Signal mit dem Live-Terminal verbinden
        global_log_emitter.log_written.connect(
            self.library_panel.progress_widget.append_log
        )

        # Library-Panel
        self.library_panel.select_folder_button.clicked.connect(self.select_folder)
        self.library_panel.folder_selected.connect(self._on_folder_selected)
        self.library_panel.strategy_combo.currentTextChanged.connect(
            self._set_playlist_strategy
        )
        self.library_panel.start_analysis.connect(self._generate_or_cancel)
        self.library_panel.genres_ready.connect(self._resume_genre_start)

        # Toolbar Quick-Actions und publizierbare Ergebnis-Panels
        self._connect_publication_signals(
            self.playlist_panel, self.mix_tips_panel, self.toolbar
        )

        # StatusBar
        self.status_bar.cancel_clicked.connect(self.cancel_analysis)

        self._connect_analytics_signals(self.analytics_panel)

    def _connect_analytics_signals(self, panel):
        panel.key_overview.transition_requested.connect(self._show_transition)
        """Auch jede neu publizierte QUALITY-Ansicht muss bedienbar bleiben."""
        panel.collection_requested.connect(self._open_collection_dialog)
        panel.measurement_requested.connect(self._open_measurement_dialog)
        panel.hearing_prepare_requested.connect(
            self._prepare_hearing_set
        )
        panel.hearing_open_requested.connect(self._open_hearing_set)
        panel.hearing_discovery_requested.connect(self._discover_hearing_sets)
        panel.hearing_blind_requested.connect(self._prepare_hearing_blind)
        panel.hearing_blind_check_requested.connect(self._check_hearing_blind)
        panel.hearing_preview_requested.connect(self._open_hearing_preview)
        panel.hearing_rating_requested.connect(self._open_hearing_rating)
        panel.hearing_fit_requested.connect(self._fit_hearing_set)
        panel.hearing_csv_fit_requested.connect(self._fit_hearing_csv_set)
        panel.hearing_audit_requested.connect(lambda: self._fit_hearing_set(audit_only=True))
        panel.hearing_cancel_requested.connect(self._cancel_hearing_work)
        panel.hearing_server_requested.connect(
            self._start_hearing_server
        )

    def _open_measurement_dialog(self):
        """Nur aktuellen Analysestand anzeigen; keine Playlist als Ersatzquelle."""
        if self._close_pending:
            return
        from hpg_core.measurement_panel import MeasurementDialog
        dialog = MeasurementDialog(tuple(self.analyzed_raw_tracks), parent=self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _collection_reanalysis_busy_reason(self) -> str | None:
        """Nennt den Grund, falls waehrend eines laufenden Vorgangs nicht neu analysiert werden darf."""
        if self._close_pending:
            return "Die App wird gerade geschlossen."
        if self.worker is not None and self.worker.isRunning() or self.run_state == RunState.AUDIO:
            return "Eine Audioanalyse läuft gerade. Bitte warten, bis sie beendet ist."
        if self.playlist_worker is not None and self.playlist_worker.isRunning() or self.run_state == RunState.PLAYLIST:
            return "Eine Playlist-Suche läuft gerade. Bitte warten, bis sie beendet ist."
        if self.ai_worker is not None and self.ai_worker.isRunning() or self.run_state == RunState.AI:
            return "Eine KI-Auswertung läuft gerade. Bitte warten, bis sie beendet ist."
        if (
            (self._hearing_worker is not None and self._hearing_worker.isRunning())
            or (self._hearing_refresh_worker is not None and self._hearing_refresh_worker.isRunning())
            or self._hearing_server_started
            or (self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning)
        ):
            return "Ein Hörtest-Vorgang läuft gerade. Bitte warten, bis er beendet ist."
        if self._run_is_active(include_hearing=True):
            return "Ein anderer Vorgang läuft gerade. Bitte warten, bis er beendet ist."
        return None

    def _refresh_folder_preview_after_reanalysis(self, results=None):
        """Aktualisiert nach einer Neuanalyse nur Ordnervorschau und Statuszeile, niemals die Playlist."""
        if self._close_pending:
            return
        folder = getattr(self.library_panel, "current_folder", None)
        if folder and os.path.isdir(folder):
            folder_only = bool(getattr(self.library_panel, "_genre_folder_only", False))
            self.library_panel._read_genres(folder, folder, folder_only=folder_only)
        items = tuple(results or ())
        if items:
            replaced = sum(1 for r in items if getattr(r, "status", None) == "replaced")
            kept_old = sum(
                1 for r in items
                if getattr(r, "status", None) == "kept" and getattr(r, "before", None) is not None
            )
            not_saved = sum(
                1 for r in items
                if getattr(r, "status", None) == "kept" and getattr(r, "before", None) is None
            )
            cancelled = sum(1 for r in items if getattr(r, "status", None) == "cancelled")
            unconfirmed = sum(1 for r in items if getattr(r, "status", None) == "unconfirmed")
            parts = [f"{replaced} neu gespeichert"]
            if kept_old:
                parts.append(f"{kept_old} alte Analyse behalten")
            if not_saved:
                parts.append(f"{not_saved} nicht gespeichert")
            if cancelled:
                parts.append(f"{cancelled} abgebrochen")
            if unconfirmed:
                parts.append(f"{unconfirmed} nicht bestätigt")
            msg = "Neuanalyse: " + ", ".join(parts) + "."
            if replaced > 0 and self.playlist:
                msg += " Geöffnete Playlist unverändert – bitte über „Playlist generieren“ neu erstellen."
            self.status_bar.set_status(msg)

    def _open_collection_dialog(self):
        """Inventar separat verwalten, niemals als Audioanalyse publizieren."""
        if self._close_pending:
            return
        if self._collection_dialog is not None:
            self._collection_dialog.raise_()
            self._collection_dialog.activateWindow()
            return
        from hpg_core.collection_panel import CollectionDialog

        dialog = CollectionDialog(parent=self)
        dialog.configure_app_hooks(
            busy_reason_provider=self._collection_reanalysis_busy_reason,
            has_open_playlist_provider=lambda: bool(self.playlist),
        )
        self._collection_dialog = dialog
        self._collection_training_request = None
        dialog.training_requested.connect(
            lambda request, current=dialog: self._queue_collection_training(request, current)
        )
        dialog.reanalysis_completed.connect(self._refresh_folder_preview_after_reanalysis)
        dialog.finished.connect(lambda _result, current=dialog: self._release_collection_dialog(current))
        request = None
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            if accepted:
                request = self._collection_training_request
        finally:
            self._collection_training_request = None
            # Der Dialog selbst verschiebt done() bis zum echten Thread-Ende.
            # Bei einem unerwarteten vorzeitigen Exit behalten wir die Referenz.
            if getattr(dialog, "worker", None) is None:
                self._release_collection_dialog(dialog)
            else:
                dialog.reject()
        if request is not None:
            self._start_collection_training(request)

    def _queue_collection_training(self, request, source_dialog):
        """Im modalen Dialog nur unveränderlichen Auftrag übernehmen."""
        if (source_dialog is not self._collection_dialog or self._close_pending
                or self._collection_training_request is not None
                or type(request) is not tuple or len(request) != 5
                or source_dialog.worker is not None or not source_dialog._mapping_ready()):
            return
        from hpg_core.hearing_jobs import frozen_cohort_index

        try:
            if request[0] != frozen_cohort_index(source_dialog.index):
                return
        except (ValueError, TypeError, AttributeError):
            return
        self._collection_training_request = request

    def _start_collection_training(self, request):
        if (self._close_pending or self._run_is_active()
                or not self._hearing_selection_allowed()):
            self.analytics_panel.hearing_status.setText("Sammlungstraining nicht gestartet: ein anderer Vorgang läuft.")
            return
        from hpg_core.hearing_jobs import HearingCohortWorker

        index, track_count, pair_count, seed, mode = request
        worker = HearingCohortWorker(index, track_count, pair_count, seed, mode, self)
        self._start_hearing_worker(worker, "cohort")

    def _release_collection_dialog(self, dialog):
        """Nur die abgeschlossene eigene Instanz freigeben, niemals laufende Worker."""
        if self._collection_dialog is not dialog or getattr(dialog, "worker", None) is not None:
            return
        self._collection_dialog = None
        dialog.deleteLater()

    def _start_hearing_worker(self, worker, action):
        if (self._close_pending or self._hearing_worker is not None
                or action in {"cohort", "prepare", "apply"} and self._run_is_active()):
            return False
        self._hearing_worker = worker
        self._hearing_action = action
        self._stop_candidate_check()  # Sie läuft danach von selbst weiter.
        self._sync_replace_button()
        panel = self.analytics_panel
        for button in (
            panel.hearing_prepare_button,
            panel.hearing_open_button,
            panel.hearing_discovery_button,
            panel.hearing_blind_button,
            panel.hearing_blind_check_button,
            panel.hearing_preview_button,
            panel.hearing_rating_button,
            panel.hearing_fit_button,
            panel.hearing_csv_fit_button,
            panel.hearing_server_button,
            panel.hearing_audit_button,
        ):
            button.setEnabled(False)
        panel.hearing_cancel_button.setEnabled(callable(getattr(worker, "request_cancel", None)))
        try:
            worker.status_update.connect(
                lambda message, source=worker: self._hearing_status(message, source)
            )
            worker.completed.connect(
                lambda result, source=worker, kind=action:
                self._hearing_completed(result, kind, source)
            )
            worker.finished.connect(
                lambda source=worker: self._cleanup_hearing_worker(source)
            )
            worker.start()
        except Exception as exc:
            # Ohne Start kommt nie ein finished: Der Worker darf die App nicht sperren.
            logger.exception("Hörtest-Vorgang %s nicht gestartet", action)
            self._hearing_worker = None
            self._hearing_action = None
            self._sync_replace_button()
            self._update_hearing_buttons()
            panel.hearing_status.setText(f"Vorgang nicht gestartet: {exc}")
            return False
        return True

    def _hearing_status(self, message, source_worker=None):
        if self._close_pending or source_worker is not self._hearing_worker:
            return
        self.analytics_panel.hearing_status.setText(str(message))

    def _cleanup_hearing_worker(self, source_worker=None):
        worker = source_worker
        if self._hearing_worker is not worker:
            return
        if worker is None:
            return
        try:
            worker.wait(2000)
            worker.deleteLater()
        except RuntimeError:
            pass
        self._hearing_worker = None
        self._hearing_action = None
        self._sync_replace_button()
        self._update_hearing_buttons()

        pending_cohort = self._hearing_pending_cohort
        self._hearing_pending_cohort = None
        cancel = getattr(worker, "cancel", None)
        was_cancelled = callable(getattr(cancel, "is_set", None)) and cancel.is_set()
        if pending_cohort is not None and not was_cancelled and not self._close_pending:
            if self._run_is_active():
                self.analytics_panel.hearing_status.setText("Sammlungstraining gestoppt: anderer Analyselauf aktiv.")
            else:
                from hpg_core.hearing_managed import managed_config_from_roots
                from hpg_core.hearing_jobs import HearingPrepareWorker

                try:
                    analysis = pending_cohort["analysis"]
                    config = managed_config_from_roots(
                        tuple(Path(root) for root in analysis.selected_roots),
                        mode=pending_cohort["mode"], count=pending_cohort["pair_count"],
                        seed=pending_cohort["seed"],
                    )
                    self._start_hearing_worker(
                        HearingPrepareWorker(config, parent=self,
                                             managed_metadata=analysis.track_snapshots), "prepare"
                    )
                except (ValueError, TypeError, OSError) as exc:
                    self.analytics_panel.hearing_status.setText(f"Hörtest-Vorbereitung nicht gestartet: {exc}")

        discovered = self._hearing_pending_discovery
        self._hearing_pending_discovery = None
        if discovered is not None and not self._close_pending:
            self._show_hearing_discovery(discovered)
        pending = self._hearing_pending_rating
        self._hearing_pending_rating = None
        if pending is not None and not self._close_pending:
            self._show_hearing_rating(*pending)
        proposal = self._hearing_pending_proposal
        self._hearing_pending_proposal = None
        if proposal is not None and not self._close_pending:
            self._show_hearing_proposal(*proposal)
        audit = self._hearing_pending_audit
        self._hearing_pending_audit = None
        if audit is not None and not self._close_pending:
            self._show_hearing_audit(*audit)
        if self._hearing_refresh_pending and not self._close_pending:
            self._hearing_refresh_pending = False
            self._refresh_hearing_ranking()

    def _cancel_hearing_work(self):
        if getattr(self, "_hearing_analysis_pending", None) is not None:
            self._hearing_analysis_pending = None
            self.cancel_analysis()
            self._sync_replace_button()
            self.analytics_panel.hearing_status.setText("Hörtest-Vorbereitung abgebrochen; Analyse-Abbruch angefordert.")
            self._update_hearing_buttons()
            return
        worker = self._hearing_worker
        if worker is not None and callable(getattr(worker, "request_cancel", None)):
            accepted = worker.request_cancel()
            self.analytics_panel.hearing_status.setText(
                "Publikation bereits begonnen; Abbruch nicht angenommen. Warte auf das Ergebnis …"
                if accepted is False else
                "Abbruch angefordert; warte auf das Ende der eigenen Hintergrundarbeit …"
            )

    def _sync_hearing_run_actions(self):
        """Laufsperre nach Statuswechsel oder Threadende ohne erneute CSV-Prüfung."""
        panel = self.analytics_panel
        # Während des Abbruchs zählt die Worker-Zuständigkeit bis zum Cleanup.
        available = (self.run_state not in ACTIVE_RUN_STATES
                     and not self._hearing_server_started and self._hearing_selection_allowed()
                     and not self._run_is_active())
        panel.hearing_prepare_button.setEnabled(available)
        panel.hearing_csv_fit_button.setEnabled(available)
        panel.hearing_blind_check_button.setEnabled(available)
        path, fit, audit = getattr(self, "_hearing_set_actions", (None, False, False))
        available = available and path == self._hearing_set_path
        panel.hearing_fit_button.setEnabled(available and fit)
        panel.hearing_audit_button.setEnabled(available and audit)

    def _update_hearing_buttons(self):
        panel = getattr(self, "analytics_panel", None)
        if panel is None:
            return
        analysis_pending = getattr(self, "_hearing_analysis_pending", None) is not None
        busy = self._close_pending or self._hearing_worker is not None or analysis_pending
        remote_active = self._hearing_server_started or (
            self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning
        )
        selectable = not busy and not remote_active and not self._hearing_native_active
        panel.hearing_cancel_button.setEnabled(analysis_pending or busy and callable(getattr(self._hearing_worker, "request_cancel", None)))
        for button in (panel.hearing_open_button, panel.hearing_discovery_button, panel.hearing_blind_button):
            button.setEnabled(selectable)
        panel.hearing_rating_button.setEnabled(
            not busy and not remote_active and not self._hearing_native_active
            and bool(self._hearing_set_path) and os.path.isdir(self._hearing_set_path)
        )
        panel.hearing_preview_button.setEnabled(
            not busy and not self._hearing_native_active and bool(self._hearing_set_path)
            and os.path.isdir(self._hearing_set_path)
        )
        panel.hearing_server_button.setText("Server beenden" if remote_active else "Bewerten im Browser")
        panel.hearing_server_button.setEnabled(
            not busy and not self._hearing_native_active
            and (remote_active or bool(self._hearing_set_path) and os.path.isdir(self._hearing_set_path))
        )
        if not selectable or not self._hearing_set_path:
            self._hearing_set_actions = None, False, False
            self._sync_hearing_run_actions()
            return
        single = False
        try:
            from tools.hoertest_server import BEWERTUNG_SPALTEN, bewertungsschema
            single = bewertungsschema(Path(self._hearing_set_path) / "bewertung.csv") == BEWERTUNG_SPALTEN
        except (OSError, ValueError, csv.Error, UnicodeError):
            pass
        drama = os.path.isfile(os.path.join(self._hearing_set_path, "dramaturgie_manifest.json"))
        fit = not drama and (single or self._hearing_ratings_complete())
        audit = not drama and not single
        self._hearing_set_actions = self._hearing_set_path, fit, audit
        self._sync_hearing_run_actions()

    def _hearing_ratings_complete(self):
        ratings = os.path.join(self._hearing_set_path, "bewertung.csv")
        try:
            from hpg_core.hearing_ratings import rating_mode
            from tools.rate_transitions import (
                validiere_vollstaendige_dreinotenbewertung,
                validiere_vollstaendige_kandidatenbewertung,
            )

            with open(ratings, newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                schema = tuple(reader.fieldnames or ())
                rows = list(reader)
            mode = rating_mode(schema)
            if not rows or mode not in ("kandidaten", "dreinoten"):
                return False
            if any(
                None in row
                or not str(row.get("pair_id") or "").strip()
                or not str(row.get("clip_id") or "").strip()
                or str(row.get("gewaehlt") or "").strip() not in {"", "0", "1"}
                for row in rows
            ):
                return False
            if mode == "dreinoten":
                validiere_vollstaendige_dreinotenbewertung(rows)
            else:
                validiere_vollstaendige_kandidatenbewertung(rows)
            return True
        except (OSError, csv.Error, UnicodeError, ValueError):
            return False

    def _hearing_completed(self, result, action, source_worker=None):
        if self._close_pending or source_worker is not self._hearing_worker:
            return
        if not result.get("ok"):
            message = result.get("output", "Hörtest-Ablauf fehlgeschlagen.")
            if result.get("orphan_key"):
                message = "Privater Schlüssel blieb erhalten; keine fremde Datei gelöscht.\n" + message
            if result.get("cleanup_warning"):
                message += "\n" + result["cleanup_warning"]
            self.analytics_panel.hearing_status.setText(message)
            if not result.get("cancelled"):
                QMessageBox.warning(self, "Hörtest", message)
            return
        if action == "cohort":
            self._hearing_pending_cohort = result
            self.analytics_panel.hearing_status.setText(
                f"{len(result['analysis'].track_snapshots)} Tracks analysiert; warte auf Threadende vor Hörtest-Vorbereitung."
            )
            return
        if action == "discover":
            self._hearing_pending_discovery = result["summaries"]
            return
        if action == "blind_check":
            self.analytics_panel.hearing_status.setText(
                f"A/B-Integrität geprüft: {result['pair_count']} Paare. Referenzen und getrennter Schlüssel passen zu den aktuellen Quellen.\n"
                "Keine Bewertung oder Statistik. Nicht metadatenblind oder portabel. Keine Dateien verändert."
            )
            return
        if action == "blind_export_check":
            self.analytics_panel.hearing_status.setText(
                f"Portable A/B-Integrität geprüft: {result['pair_count']} Paare, "
                f"{result['clip_count']} Clipkopien. Schlüssel und SHA-256-Werte passen. "
                "Keine Dateien verändert; keine Bewertung oder Statistik."
            )
            return
        if action == "blind":
            self.analytics_panel.hearing_status.setText(
                "LOCAL UI BLIND vorbereitet: nur Referenzen, keine Audiokopien. Nicht metadatenblind / portabel; keine Bewertung oder Statistik.\n"
                f"Satz: {result['public_path']}\nPrivater Schlüssel: {result['key_path']}"
            )
            return
        if action == "blind_export":
            self.analytics_panel.hearing_status.setText(
                "Portabler A/B-Satz erstellt. Nur vorhandene Übergangsclips wurden unter neutralen Namen kopiert; "
                "Originaldateien blieben unverändert. Keine Bewertung oder Statistik.\n"
                f"Öffentliche Session: {result['public_path']}\nPrivater Zuordnungsschlüssel (CSV): {result['key_path']}"
            )
            return
        if action == "audit" and "proposal" in result:
            self._hearing_pending_audit = (result["proposal"], result.get("cleanup_warning", ""))
            self.analytics_panel.hearing_status.setText("Replay-Audit beendet; Fit nicht ausgeführt. Ergebnis folgt nach Threadende.")
            return
        if action == "fit" and "proposal" in result:
            self._hearing_pending_proposal = (result["proposal"], result.get("cleanup_warning", ""))
            self.analytics_panel.hearing_status.setText("Fit beendet. Vorschlag ist noch nicht produktiv übernommen.")
            return
        if action == "apply":
            state = result["apply_state"]
            self.analytics_panel.hearing_status.setText(
                f"Gewichte gespeichert: {'JA' if state['persisted'] else 'NEIN'}; effektiver Reload: {'JA' if state['effective_reload'] else 'NEIN'}.\n{state['error']}"
            )
            self._hearing_refresh_pending = state["persisted"]
            if state["persisted"] and self.playlist:
                self._set_export_enabled(False, ranking_stale=True)
            return
        if action in {"open", "rate", "readonly"}:
            session = result["session"]
            folder = result["set_path"]
            self._hearing_set_path = folder
            self._hearing_cache_path = result.get("cache_path", "")
            origin = result.get("analysis_origin", "unknown")
            origin_label = {
                "fresh": "frisch analysiert", "cache": "Cache",
                "mixed": "gemischt", "unknown": "unbekannt",
            }.get(origin, "unbekannt")
            self.analytics_panel.hearing_status.setText(
                f"Satz geladen ({session['mode']}). Analyseherkunft: {origin_label}. "
                f"Kein Render-/Audit-Nachweis.\n{folder}"
            )
            if action in {"rate", "readonly"}:
                self._hearing_pending_rating = (
                    session, folder, action == "readonly", origin
                )
            self._update_hearing_buttons()
            return
        if action == "prepare":
            self._hearing_set_path = result["set_path"]
            self._hearing_cache_path = result["cache_path"]
            self.analytics_panel.hearing_status.setText(
                (f"{result.get('output', '')}\n{self._hearing_set_path}" if result.get("prepared_only")
                 else f"Satz erstellt und am endgültigen Pfad auditiert.\n{self._hearing_set_path}")
                + ("\n" + result["cleanup_warning"] if result.get("cleanup_warning") else "")
            )
        else:
            self.analytics_panel.hearing_status.setText(result.get("output", "Auswertung abgeschlossen."))
            QMessageBox.information(
                self,
                "Hörtest-Auswertung",
                result.get("output", "Auswertung abgeschlossen. Prüfe Fit-Bericht und Freigabestatus."),
            )
        self._update_hearing_buttons()

    def _prepare_hearing_set(self):
        if not self._hearing_selection_allowed() or self._run_is_active():
            return
        from hpg_core.hearing_panel import HearingPrepareDialog

        dialog = HearingPrepareDialog(self, folder=self.library_panel.current_folder)
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if not accepted or not self._hearing_selection_allowed() or self._run_is_active():
            return
        config = dialog.config
        folder = str(config.source_roots[0])
        # Jeder Auftrag validiert Dateien/Cache erneut. Keine Wiederverwendung
        # einer alten GUI-Kopie nur aufgrund eines gleichen Ordnernamens.
        self._hearing_analysis_snapshot = None
        self._hearing_analysis_error = ""
        self._hearing_analysis_pending = None
        # Vorhandenen Analyselauf mit den aktuellen Bibliothekseinstellungen nutzen.
        # Rohtracks ohne bestaetigten Ordnerbezug werden niemals uebernommen.
        if not self.library_panel.set_folder_path(folder, folder_only=True):
            self.analytics_panel.hearing_status.setText(
                "Gewählter Musikordner nicht lesbar. Kein Hörtest vorbereitet.")
            return
        started = self.start_analysis(cache_policy="reuse", _hearing_config=config)
        if not started:
            self._hearing_analysis_pending = None
            self.analytics_panel.hearing_status.setText("Analyse nicht gestartet; kein Hörtest vorbereitet.")
            return
        self.analytics_panel.hearing_status.setText("Musikordner wird analysiert; Hörtest folgt erst nach erfolgreichem Laufabschluss.")
        self._update_hearing_buttons()

    def _capture_hearing_analysis(self, tracks, source_worker=None):
        if (source_worker is None or source_worker is not self.worker
                or getattr(self, "_hearing_analysis_pending", None) is None):
            return
        self._hearing_analysis_snapshot = None
        if self.run_state in {RunState.CANCELLING, RunState.CANCELLED} or not tracks:
            return
        from hpg_core.hearing_managed import freeze_tracks
        try:
            folder = str(Path(source_worker.folder_path).resolve(strict=True))
            self._hearing_analysis_snapshot = (
                folder, freeze_tracks(tracks, folder), self._run_id
            )
        except (ValueError, TypeError, OSError) as exc:
            self._hearing_analysis_error = str(exc)
            self.analytics_panel.hearing_status.setText(f"Kein gültiger Hörtest-Analyse-Snapshot: {exc}")

    def _resume_hearing_analysis(self, source_worker=None):
        pending = getattr(self, "_hearing_analysis_pending", None)
        if pending is None or source_worker is not pending[1]:
            return
        config, _, run_id = pending
        if self._close_pending or self._run_id != run_id:
            self._hearing_analysis_pending = None
            return
        # Der eigene Übergabeauftrag sperrt andere Bedienwege, nicht sich selbst.
        if self._hearing_worker is not None or self._run_is_active(include_hearing=False):
            QTimer.singleShot(100, lambda source=source_worker: self._resume_hearing_analysis(source))
            return
        self._hearing_analysis_pending = None
        captured = getattr(self, "_hearing_analysis_snapshot", None)
        self._hearing_analysis_snapshot = None
        same_source_folder = False
        if captured is not None:
            try:
                captured_folder = os.path.normcase(
                    str(Path(captured[0]).resolve(strict=True))
                )
                requested_folder = os.path.normcase(
                    str(Path(config.source_roots[0]).resolve(strict=True))
                )
                same_source_folder = captured_folder == requested_folder
            except (IndexError, OSError, RuntimeError, TypeError, ValueError):
                pass
        if (self.run_state != RunState.SUCCESS or captured is None
                or not same_source_folder or captured[2] != run_id):
            detail = getattr(self, "_hearing_analysis_error", "")
            self.analytics_panel.hearing_status.setText("Analyse nicht vollständig erfolgreich; kein Hörtest vorbereitet. " + detail)
            self._update_hearing_buttons()
            self._sync_replace_button()
            return
        from hpg_core.hearing_jobs import HearingPrepareWorker
        self._start_hearing_worker(HearingPrepareWorker(config, parent=self, managed_metadata=captured[1]), "prepare")

    @staticmethod
    def _hearing_start_directory():
        from hpg_core.hearing_managed import managed_root
        try:
            return str(managed_root())
        except (OSError, ValueError) as exc:
            logger.warning("Hörtest-Startordner nicht verfügbar: %s", exc)
            return ""

    def _open_hearing_set(self):
        if not self._hearing_selection_allowed():
            return
        set_path = QFileDialog.getExistingDirectory(self, "Vorhandenen Hörtest-Satz wählen", self._hearing_start_directory())
        if not set_path or not self._hearing_selection_allowed():
            return
        from hpg_core.hearing_jobs import HearingLoadWorker
        self._start_hearing_worker(HearingLoadWorker(os.path.abspath(set_path), self), "open")

    def _hearing_selection_allowed(self):
        return not self._close_pending and getattr(self, "_hearing_analysis_pending", None) is None and self._hearing_worker is None and not self._hearing_native_active and (
            self._hearing_process is None or self._hearing_process.state() == QProcess.ProcessState.NotRunning)

    def _discover_hearing_sets(self):
        if not self._hearing_selection_allowed():
            return
        root = QFileDialog.getExistingDirectory(self, "Satz-Suchordner wählen", self._hearing_start_directory())
        if root and self._hearing_selection_allowed():
            from hpg_core.hearing_jobs import HearingDiscoveryWorker
            self._start_hearing_worker(HearingDiscoveryWorker(root, self), "discover")

    def _show_hearing_discovery(self, summaries):
        if not self._hearing_selection_allowed():
            return
        from hpg_core.hearing_panel import HearingSetBrowserDialog
        from hpg_core.hearing_jobs import HearingLoadWorker
        dialog = HearingSetBrowserDialog(summaries, self)
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if accepted and dialog.selected_path is not None and self._hearing_selection_allowed():
            self._start_hearing_worker(HearingLoadWorker(dialog.selected_path, self), "open")

    def _prepare_hearing_blind(self):
        if not self._hearing_selection_allowed():
            return
        from hpg_core.hearing_panel import HearingBlindPrepareDialog
        from hpg_core.hearing_jobs import HearingBlindExportWorker, HearingBlindWorker
        dialog = HearingBlindPrepareDialog(self)
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if accepted and self._hearing_selection_allowed():
            config = dict(dialog.config)
            delivery_mode = config.pop("delivery_mode", "local_references")
            if delivery_mode == "portable_copy":
                worker = HearingBlindExportWorker(config, self)
                action = "blind_export"
            else:
                worker = HearingBlindWorker(config, self)
                action = "blind"
            self._start_hearing_worker(worker, action)

    def _check_hearing_blind(self):
        if not self._hearing_selection_allowed() or self._run_is_active():
            return
        from hpg_core.hearing_jobs import HearingBlindCheckWorker, HearingBlindExportCheckWorker
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            public_path, _ = QFileDialog.getOpenFileName(
                self, "Öffentliche A/B-Session wählen", "", "A/B-Session (*.json *.csv);;JSON (*.json);;CSV (*.csv)"
            )
            if (not public_path or self._close_pending or self._hearing_worker is not None or self._run_is_active()
                    or self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning):
                return
            portable = Path(public_path).suffix.casefold() == ".csv"
            key_filter = "CSV (*.csv)" if portable else "JSON (*.json)"
            key_path, _ = QFileDialog.getOpenFileName(
                self, "Getrennten privaten A/B-Schlüssel wählen", "", key_filter
            )
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if key_path and self._hearing_selection_allowed() and not self._run_is_active():
            worker = (HearingBlindExportCheckWorker(public_path, key_path, self) if portable
                      else HearingBlindCheckWorker(public_path, key_path, self))
            action = "blind_export_check" if portable else "blind_check"
            self._start_hearing_worker(worker, action)

    def _open_hearing_rating(self):
        if self._close_pending or self._hearing_worker is not None or not self._hearing_set_path or self._hearing_native_active:
            return
        if self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.warning(self, "Hörtest", "Zuerst den Browser-Server beenden. Nur eine Bewertungsoberfläche darf diesen Satz schreiben.")
            return
        from hpg_core.hearing_jobs import HearingLoadWorker
        self._start_hearing_worker(HearingLoadWorker(self._hearing_set_path, self), "rate")

    def _rate_transition_preview(self, transition, preview_source):
        """Bewertet Vorschau direkt; persistiert Note mit Quell-Transition-ID."""
        if self._close_pending or self._hearing_native_active or self._hearing_worker is not None:
            return
        if self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.warning(self, "Hörtest", "Zuerst den Browser-Server beenden.")
            return
        # Ältere Aufrufer übergeben nur Pfad und Audio. Der Player kennt
        # auch bei indexlosen Empfehlungen die tatsächliche Paarposition.
        if len(preview_source) == 3:
            path, audio, pair_index = preview_source
        else:
            path, audio = preview_source
            pair_index = int(getattr(transition, "index", 0))
        if audio:
            audio = bytes(audio)
        if not audio and (not path or not os.path.isfile(path)):
            QMessageBox.warning(self, "Übergang bewerten", "Gerenderte Vorschau fehlt.")
            return

        from_track, to_track = transition.from_track, transition.to_track
        try:
            from dataclasses import asdict
            render_spec = asdict(TransitionClipSpec.from_plan(
                transition.plan, from_track, to_track
            ))
            # Eine Wahl trotz nicht bestandener Prüfung wurde ohne strenge Prüfung gerendert.
            played = self.mix_tips_panel._ram_preview_cache.get(int(pair_index))
            if played is not None and not played[3].strict_beat_sync:
                render_spec["strict_beat_sync"] = False
        except (AttributeError, TypeError, ValueError) as exc:
            QMessageBox.warning(self, "Übergang bewerten", f"Renderplan nicht rekonstruierbar: {exc}")
            return

        def file_identity(value):
            """Bindet eine Bewertung an die konkrete Datei am Quellpfad."""
            try:
                stat = os.stat(value)
            except (OSError, TypeError, ValueError):
                return None
            return {
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
                "ctime_ns": int(stat.st_ctime_ns),
                "device": int(getattr(stat, "st_dev", 0)),
                "inode": int(getattr(stat, "st_ino", 0)),
            }

        def file_sha256(value):
            """Bindet dateibasierte Vorschauen an ihren konkreten Audioinhalt."""
            try:
                before = file_identity(value)
                if before is None:
                    return None
                with open(value, "rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                if file_identity(value) != before:
                    return None
                return digest
            except (OSError, TypeError, ValueError):
                return None

        from_path = str(getattr(from_track, "filePath", "") or "")
        to_path = str(getattr(to_track, "filePath", "") or "")
        from_file_identity = file_identity(from_path)
        to_file_identity = file_identity(to_path)
        from_genre = str(getattr(from_track, "genre", "") or
                         getattr(from_track, "detected_genre", "") or "")
        to_genre = str(getattr(to_track, "genre", "") or
                       getattr(to_track, "detected_genre", "") or "")
        from_bpm = getattr(from_track, "bpm", None)
        to_bpm = getattr(to_track, "bpm", None)
        scoring_context = deepcopy(
            getattr(self.playlist_panel, "scoring_context", {}) or {}
        )
        try:
            candidate_set_snapshot, candidate_snapshot, position = preview_candidates(transition)
            candidate_set_id = hashlib.sha256(
                json.dumps({
                    "from_file_identity": from_file_identity,
                    "to_file_identity": to_file_identity,
                    "from_genre": from_genre,
                    "to_genre": to_genre,
                    "from_bpm": from_bpm,
                    "to_bpm": to_bpm,
                    "scoring_context": scoring_context,
                    "candidates": candidate_set_snapshot,
                }, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    allow_nan=False).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError):
            QMessageBox.warning(self, "Übergang bewerten", "Kandidatensatz enthält ungültige Werte.")
            return
        source = {
            "from_path": from_path,
            "from_name": str(getattr(from_track, "fileName", "") or ""),
            "from_genre": from_genre,
            "from_bpm": from_bpm,
            "from_file_identity": from_file_identity,
            "to_path": to_path,
            "to_name": str(getattr(to_track, "fileName", "") or ""),
            "to_genre": to_genre,
            "to_bpm": to_bpm,
            "to_file_identity": to_file_identity,
            "transition_index": pair_index,
            "transition_type": str(getattr(transition, "transition_type", "") or ""),
            "scoring_context": scoring_context,
            "plan": repr(getattr(transition, "plan", None)),
            "render_spec": render_spec,
            "candidate_snapshot": candidate_snapshot,
            "candidate_set_id": candidate_set_id,
            "candidate_set": candidate_set_snapshot,
            "preview_sha256": (hashlib.sha256(bytes(audio)).hexdigest()
                               if audio else file_sha256(path)),
            "preview_file_identity": file_identity(path) if not audio else None,
        }
        if (source["from_file_identity"] is None or source["to_file_identity"] is None
                or source["preview_sha256"] is None):
            QMessageBox.warning(self, "Übergang bewerten", "Quelldatei eines Tracks ist nicht mehr verfügbar.")
            return
        try:
            pair_id = transition_rating_id(source)
        except (TypeError, ValueError):
            QMessageBox.warning(self, "Übergang bewerten", "Bewertungsquelle enthält ungültige Werte.")
            return
        data_path = default_transition_ratings_path()
        if data_path is None:
            QMessageBox.warning(self, "Übergang bewerten", "Bewertungsordner ist nicht verfügbar.")
            return
        from hpg_core.hearing_ratings import TRANSITION_RATINGS_FORMAT, TRANSITION_RATINGS_KEYS

        def load_records():
            if not data_path.exists():
                return {}
            def unique_pairs(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Doppelter Schlüssel in Bewertungsdatei")
                    result[key] = value
                return result

            stored = json.loads(data_path.read_text(encoding="utf-8"),
                                object_pairs_hook=unique_pairs)
            if (not isinstance(stored, dict)
                    or set(stored) != TRANSITION_RATINGS_KEYS
                    or stored.get("format") != TRANSITION_RATINGS_FORMAT
                    or not isinstance(stored.get("ratings"), dict)):
                raise ValueError("Bewertungsdatei hat unbekanntes Format")
            records = stored["ratings"]
            if pair_id in records:
                record = records[pair_id]
                saved = record.get("source") if isinstance(record, dict) else None
                if not rating_source_matches(pair_id, saved):
                    raise ValueError("Gespeicherte Bewertungsquelle passt nicht zur Vorschau.")
            return records

        def save(route, payload):
            if route != "/note" or set(payload) != {"pair_id", "note"} or payload["pair_id"] != pair_id:
                raise ValueError("Ungültiger Übergangsbewertungs-Aufruf")
            from hpg_core.caching import file_lock

            # Die separate Sperrdatei bleibt auch beim Austausch der JSON stabil.
            data_path.parent.mkdir(parents=True, exist_ok=True)
            base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
            key = os.path.normcase(str(data_path.resolve()))
            name = hashlib.sha256(os.fsencode(key)).hexdigest() + ".lock"
            with file_lock(str(base / "HPG" / "hearing_locks" / name), timeout=0.4):
                if (file_identity(from_path) != source["from_file_identity"]
                        or file_identity(to_path) != source["to_file_identity"]
                        or (not audio and (file_identity(path) != source["preview_file_identity"]
                                           or file_sha256(path) != source["preview_sha256"]))):
                    raise ValueError("Track oder Vorschau wurde seit dem Öffnen der Bewertung geändert")
                note = payload["note"]
                if note is not None and (type(note) is not int or note not in NOTES):
                    raise ValueError("Note muss 1 bis 5 sein")
                records = load_records()
                records[pair_id] = {
                    "source": source,
                    "note": "" if note is None else note,
                    "rated_at": datetime.now().astimezone().isoformat(timespec="microseconds"),
                }
                content = json.dumps({"format": TRANSITION_RATINGS_FORMAT, "ratings": records}, ensure_ascii=False, sort_keys=True, indent=2)
                fd, temp = tempfile.mkstemp(prefix=".transition_ratings_", dir=data_path.parent)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                        handle.write(content)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temp, data_path)
                finally:
                    if os.path.exists(temp):
                        os.unlink(temp)
            self._refresh_hearing_notices()

        dialog = None
        try:
            records = load_records()
            prior = records.get(pair_id, {})
            if type(prior) is not dict:
                prior = {}
            prior_note = prior.get("note")
            if type(prior_note) is not int or prior_note not in NOTES:
                prior_note = ""
            candidate_count = len(candidate_set_snapshot)
            rated_count = rated_candidate_count(records, candidate_set_id, candidate_set_snapshot)
            session = {"mode": "einzel", "groups": [{"id": pair_id, "ratings": {}, "clips": [{
                "pair_id": pair_id, "clip_id": pair_id,
                "path": Path(path) if path and not audio else None, "audio_bytes": audio,
                "ratings": {"bewertung": prior_note}, "gewaehlt": "",
            }]}]}
            from hpg_core.hearing_panel import HearingRatingDialog
            dialog = HearingRatingDialog(session, save=save, parent=self)
            title = "Übergang bewerten"
            if candidate_count:
                title = (f"Alternative {position}/{candidate_count} bewerten "
                         f"({rated_count}/{candidate_count} Alternativen bewertet)")
            dialog.setWindowTitle(f"{title}: {source['from_name']} → {source['to_name']}")
            self._hearing_native_active = True
            self._update_hearing_buttons()
            dialog.exec()
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            QMessageBox.warning(self, "Übergang bewerten", f"Bewertung nicht verfügbar: {exc}")
        finally:
            if dialog is not None:
                dialog.deleteLater()
            self._hearing_native_active = False
            self._update_hearing_buttons()

    def _refresh_hearing_notices(self):
        self.playlist_panel.refresh_hearing_notice()
        self.mix_tips_panel.refresh_hearing_notices()
        self.analytics_panel.refresh_hearing_notice()

    def _show_hearing_rating(self, session, folder, read_only=False, analysis_origin="unknown"):
        if self._close_pending or self._hearing_native_active or (self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning):
            return
        try:
            from hpg_core.hearing_panel import HearingRatingDialog
            from hpg_core.hearing_ratings import save_rating
            dialog = HearingRatingDialog(
                session, save=lambda route, payload: save_rating(folder, route, payload),
                parent=self, read_only=read_only, analysis_origin=analysis_origin,
            )
            if read_only:
                for control in [*dialog.rating_boxes.values(), *dialog.sequence_boxes.values(),
                                getattr(dialog, "best_button", None), getattr(dialog, "no_best_button", None)]:
                    if control is not None:
                        control.setEnabled(False)
                dialog.status_label.setText("Nur Höransicht. Keine Bewertungen werden verändert.")
        except (OSError, ValueError, TypeError, csv.Error, UnicodeError) as exc:
            QMessageBox.warning(self, "Hörtest", f"Bewertung nicht verfügbar: {exc}")
            return
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            dialog.exec()
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if not self._close_pending:
            self.analytics_panel.hearing_status.setText(
                getattr(dialog, "closing_rating_error", "")
                or "Native Bewertung beendet. Gespeicherte Noten bleiben erhalten; kein Audit-Nachweis."
            )

    def _open_hearing_preview(self):
        if self._close_pending or self._hearing_worker is not None or not self._hearing_set_path:
            return
        if os.path.isfile(os.path.join(self._hearing_set_path, "hearing_source_manifest.json")):
            from hpg_core.hearing_jobs import HearingLoadWorker
            self._start_hearing_worker(HearingLoadWorker(self._hearing_set_path, self), "readonly")
            return
        try:
            from hpg_core.hearing_preview import HearingPreviewDialog, load_candidate_preview

            pairs = load_candidate_preview(self._hearing_set_path)
        except (OSError, ValueError, TypeError, csv.Error, UnicodeError) as exc:
            QMessageBox.warning(self, "Höransicht", f"Kandidatensatz nicht lesbar: {exc}")
            return
        dialog = HearingPreviewDialog(pairs, self)
        dialog.exec()
        self.analytics_panel.hearing_status.setText(
            "Höransicht beendet; keine Audit-Prüfung, keine Bewertungen gespeichert."
        )

    def _fit_hearing_csv_set(self):
        if not self._hearing_selection_allowed() or self._run_is_active():
            return
        directory = QFileDialog.getExistingDirectory(self, "Einzel-CSV-Ordner auswerten – geöffneten Satz nicht wechseln")
        if directory:
            self._fit_hearing_set(directory=directory)

    def _fit_hearing_set(self, audit_only=False, *, directory=None):
        if self._close_pending or self._hearing_worker is not None or self._hearing_native_active or self._run_is_active():
            return
        if self._hearing_process is not None and self._hearing_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.warning(self, "Hörtest", "Zuerst den eigenen Browser-Server beenden, damit Ratings während der Berechnung nicht verändert werden.")
            return
        override = directory is not None
        if override and audit_only:
            QMessageBox.warning(self, "Hörtest", "Einzel-CSV-Auswertung unterstützt keinen Kandidaten-Replay-Audit.")
            return
        target = os.path.abspath(os.fspath(directory)) if override else self._hearing_set_path
        if not target:
            return
        from hpg_core.hearing_panel import HearingFitDialog
        from hpg_core.hearing_jobs import HearingCalibrationWorker
        from tools.hoertest_server import (
            BEWERTUNG_SPALTEN, BEWERTUNG_DREINOTEN_SPALTEN,
            BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN, bewertungsschema,
        )
        try:
            rating_schema = bewertungsschema(Path(target) / "bewertung.csv")
            single = rating_schema == BEWERTUNG_SPALTEN
            dreinoten_pilot = rating_schema in {
                BEWERTUNG_DREINOTEN_SPALTEN, BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN,
            }
            if override and not single:
                raise ValueError("Einzel-CSV-Auswertung verlangt exakt pair_id,clip,bewertung.")
        except (OSError, ValueError, UnicodeError, csv.Error) as exc:
            QMessageBox.warning(self, "Hörtest", f"Bewertungsschema nicht lesbar: {exc}")
            return
        dialog = HearingFitDialog(
            None if override else self._hearing_cache_path,
            audit_only=audit_only, single=single, three_note=dreinoten_pilot, parent=self,
        )
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if not accepted or not self._hearing_selection_allowed() or self._run_is_active():
            return
        if not override:
            self._hearing_cache_path = "" if dialog.cache is None else str(dialog.cache)
        worker = HearingCalibrationWorker(target, dialog.cache, fit=not audit_only,
                                          seed=dialog.seed, genres=dialog.genres, parent=self)
        self._start_hearing_worker(worker, "audit" if audit_only else "fit")

    def _show_hearing_audit(self, proposal, cleanup_warning=""):
        if not self._hearing_selection_allowed():
            return
        from hpg_core.hearing_panel import HearingAuditResultDialog
        dialog = HearingAuditResultDialog(proposal, self, cleanup_warning=cleanup_warning)
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            dialog.exec()
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if not self._close_pending:
            self.analytics_panel.hearing_status.setText(
                "Kandidaten-Replay-Audit bestanden. Fit nicht ausgeführt; keine Gewichte oder Präferenzen geändert."
            )

    def _show_hearing_proposal(self, proposal, cleanup_warning=""):
        if not self._hearing_selection_allowed():
            return
        from hpg_core.hearing_panel import HearingCalibrationResultDialog
        from hpg_core.hearing_jobs import HearingApplyWorker
        candidate_report = proposal["candidate_report"]
        dreinoten_pilot = bool(candidate_report and candidate_report["dreinoten"])
        dialog = HearingCalibrationResultDialog(
            proposal, self, cleanup_warning=cleanup_warning,
            confirm_apply=dreinoten_pilot,
        )
        self._hearing_native_active = True
        self._update_hearing_buttons()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._hearing_native_active = False
            self._update_hearing_buttons()
        if accepted and self._run_is_active():
            self.analytics_panel.hearing_status.setText(
                "Gewichte nicht übernommen: ein anderer Vorgang läuft."
            )
        elif accepted and self._hearing_selection_allowed():
            if dreinoten_pilot:
                answer = QMessageBox.question(
                    self, "Dreinoten-Pilot übernehmen",
                    "Die folgenden im Pilot-Fit bestandenen Kandidaten-Gates werden atomar in die Nutzerpräferenzen geschrieben. "
                    "Danach startet eine Playlist-Neuberechnung. Abbrechen lässt Präferenzen unverändert.\n\n"
                    + json.dumps(proposal["gate_updates"], ensure_ascii=False, indent=2),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.analytics_panel.hearing_status.setText(
                        "Dreinoten-Fitbericht geschlossen; keine Präferenzen geändert."
                    )
                    return
            if self._hearing_worker is not None or self._run_is_active():
                self.analytics_panel.hearing_status.setText(
                    "Gewichte nicht übernommen: ein anderer Vorgang läuft."
                )
                return
            self._start_hearing_worker(HearingApplyWorker(proposal, self), "apply")

    def _refresh_hearing_ranking(self):
        if self._close_pending:
            return
        if self.playlist and not self._ranking_stale:
            self._set_export_enabled(False, ranking_stale=True)
        if not self.analyzed_raw_tracks:
            if self.playlist:
                self.analytics_panel.hearing_status.setText(
                    "Gewichte gespeichert. Ohne Analysebestand bleibt das sichtbare Ranking veraltet."
                )
            return
        if self._run_is_active():
            # Neue Läufe sind während der Übernahme gesperrt, eine Hörvorschau nicht.
            self.analytics_panel.hearing_status.setText(
                "Gewichte gespeichert. Die sichtbare Playlist nutzt noch die alten Gewichte; "
                "nach dem laufenden Vorgang mit Ctrl+R neu sortieren."
            )
            return
        try:
            from hpg_core import candidate_preferences
            candidate_preferences.reset_cache()
            settings = self.library_panel.get_current_settings()
            advanced_source = settings["advanced_params"]
            if not isinstance(advanced_source, Mapping):
                raise ValueError("advanced_params muss ein Mapping sein")
            advanced_params = deepcopy(dict(advanced_source))
            ai_enabled = advanced_params.pop("ai_enabled", False)
            if type(ai_enabled) is not bool:
                raise ValueError("ai_enabled muss Boolean sein")
            StrategyConfig.from_mapping(advanced_params)
            settings["advanced_params"] = advanced_params
            settings["ai_enabled"] = ai_enabled
            settings["scoring_context"] = resolve_run_scoring_context(settings["strategy"], advanced_params)
            settings["candidate_choice_snapshot"] = candidate_choices.snapshot()
            if self.playlist:
                settings["preserve_playlist_membership"] = True
            elif isinstance(settings.get("bpm_values"), str):
                settings["bpm_values"] = parse_bpm_values(settings["bpm_values"])
        except Exception as exc:
            self.analytics_panel.hearing_status.setText(f"Gewichte gespeichert, aber Reload fehlgeschlagen; sichtbares Ranking ist veraltet: {exc}")
            self._set_export_enabled(False, ranking_stale=True)
            return
        self._remember_visible_analysis(self._run_settings)
        self._run_settings = settings
        if self.run_state == RunState.CANCELLED:
            self._set_run_state(RunState.IDLE)
        self.on_ai_worker_finished(ai_completed=False)
        if self.playlist_worker is not None:
            self._hearing_refresh_worker = self.playlist_worker
            self.analytics_panel.hearing_status.setText("Gewichte gespeichert. Playlist und Kandidaten-Ranking werden mit neuem Scoring-Kontext berechnet; Erfolg noch offen …")
        else:
            self.analytics_panel.hearing_status.setText("Gewichte gespeichert; keine Ranking-Neuberechnung gestartet. Sichtbares Ranking nicht aktualisiert.")

    def _start_hearing_server(self):
        if self._close_pending or self._hearing_native_active or self._hearing_worker is not None:
            return
        if self._hearing_server_retry is not None:
            # Der alte Timer darf auch bei einem fehlgeschlagenen manuellen
            # Neustart nicht mehr für die Freigabe der Auswahl zuständig sein.
            was_started = self._hearing_server_started
            self._reset_hearing_server_controls()
            if was_started:
                self.analytics_panel.hearing_status.setText("Hörtest-Server beendet.")
                return
        process = self._hearing_process
        if process is not None:
            if process.state() != QProcess.ProcessState.NotRunning:
                self.analytics_panel.hearing_status.setText("Beende den von HPG gestarteten Hörtest-Server...")
                self._stop_hearing_server(process)
                return
            self._hearing_server_finished(process)
        if not self._hearing_set_path:
            return
        if os.path.isfile(os.path.join(self._hearing_set_path, "hearing_source_manifest.json")):
            QMessageBox.information(self, "Hörtest", "Quellenbasierte Sätze werden direkt in der App angehört und bewertet. Der optionale Legacy-Browser-Server erwartet vorhandene Hörclips.")
            return
        cache = self._hearing_cache_path
        self._hearing_port_attempts = 0
        self._hearing_server_stop_requested = False
        self._launch_hearing_server_attempt(cache)

    def _launch_hearing_server_attempt(self, cache):
        if self._close_pending or self._hearing_native_active or self._hearing_worker is not None:
            return
        if (self._hearing_server_stop_requested or self._hearing_process is not None
                or self._hearing_analysis_pending is not None):
            return
        if self._hearing_port_attempts >= 4:
            QMessageBox.warning(self, "Hörtest", "Kein freier Loopback-Port konnte gestartet werden.")
            return
        self._hearing_port_attempts += 1
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
        except OSError as exc:
            QMessageBox.warning(self, "Hörtest", str(exc))
            return
        process = QProcess(self)
        process.setProgram(sys.executable)
        process._hpg_launch_token = uuid.uuid4().hex
        server_args = ["--dir", self._hearing_set_path, "--port", str(port),
                       "--launch-token", process._hpg_launch_token]
        if cache:
            server_args += ["--cache", cache]
        if getattr(sys, "frozen", False):
            process.setArguments(["--hpg-hearing-server", *server_args])
        else:
            process.setArguments([
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "hoertest_server.py"),
                *server_args,
            ])
        self._hearing_process = process
        process.started.connect(
            lambda p=process, url=f"http://127.0.0.1:{port}":
            self._on_hearing_server_started(p, url)
        )
        process.errorOccurred.connect(
            lambda error, p=process: self._hearing_server_failed(p, error)
        )
        process.readyReadStandardError.connect(
            lambda p=process: self._hearing_server_log(p)
        )
        process.finished.connect(
            lambda code, _status, p=process: self._hearing_server_finished(p, code)
        )
        process.start()
        self._update_hearing_buttons()

    def _on_hearing_server_started(self, process, url):
        if process is not self._hearing_process:
            return
        self._hearing_server_started = True
        self._update_hearing_buttons()
        self._probe_hearing_server(process, url, time.monotonic() + 30)

    def _probe_hearing_server(self, process, url, deadline):
        if process is not self._hearing_process or self._hearing_native_active or self._hearing_server_stop_requested:
            return
        if process.state() == QProcess.ProcessState.NotRunning:
            return
        if time.monotonic() >= deadline:
            self.analytics_panel.hearing_status.setText("Server meldete keine bestätigte Startbereitschaft; eigener Prozess wird beendet.")
            self._stop_hearing_server(process)
            return
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(1000)
        reply = self._hearing_network.get(request)
        reply.finished.connect(lambda p=process, r=reply, u=url, end=deadline: self._hearing_server_probe_done(p, r, u, end))

    def _hearing_server_probe_done(self, process, reply, url, deadline):
        try:
            ready = (
                reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
                and bytes(reply.rawHeader(b"Server")).startswith(b"HPG-Hoertest")
                and bytes(reply.rawHeader(b"Content-Type")).split(b";", 1)[0].strip() == b"text/html"
                and bytes(reply.rawHeader(b"X-HPG-Launch-Token")).decode("ascii", errors="replace") == process._hpg_launch_token
            )
        finally:
            reply.deleteLater()
        if process is not self._hearing_process or self._hearing_native_active or self._hearing_server_stop_requested:
            return
        if ready:
            self._open_hearing_url(process, url)
        else:
            QTimer.singleShot(200, lambda: self._probe_hearing_server(process, url, deadline))

    def _stop_hearing_server(self, process):
        self._hearing_server_retry = None
        self._hearing_server_stop_requested = True
        process.terminate()
        QTimer.singleShot(1500, lambda: self._kill_hearing_server_if_running(process))

    def _kill_hearing_server_if_running(self, process):
        if (process is self._hearing_process and self._hearing_server_stop_requested
                and process.state() != QProcess.ProcessState.NotRunning):
            process.kill()

    def _hearing_server_log(self, process):
        if process is not self._hearing_process:
            return
        try:
            message = bytes(process.readAllStandardError()).decode("utf-8", errors="replace").strip()
        except RuntimeError:
            return
        if message:
            self.analytics_panel.hearing_status.setText(message[-500:])

    def _open_hearing_url(self, process, url):
        if process is not self._hearing_process or process.state() == QProcess.ProcessState.NotRunning:
            self._hearing_server_failed(process)
            return
        QDesktopServices.openUrl(QUrl(url))
        self.analytics_panel.hearing_status.setText(f"Hörtest läuft lokal: {url}")

    def _reset_hearing_server_controls(self):
        self._hearing_server_retry = None
        self._hearing_server_started = False
        self._hearing_server_stop_requested = False
        self._update_hearing_buttons()

    def _schedule_hearing_server_retry(self):
        if not self._hearing_server_started:
            self.analytics_panel.hearing_server_button.setText("Bewerten im Browser")
        folder, cache = self._hearing_set_path, self._hearing_cache_path
        token = self._hearing_server_retry = object()

        def retry():
            if self._hearing_server_retry is not token:
                return
            self._hearing_server_retry = None
            if (folder, cache) == (self._hearing_set_path, self._hearing_cache_path):
                self._launch_hearing_server_attempt(cache)
            if self._hearing_process is None and self._hearing_server_retry is None and not self._close_pending:
                self._reset_hearing_server_controls()

        QTimer.singleShot(150, retry)

    def _hearing_server_failed(self, process, error=None):
        if process is not self._hearing_process:
            return
        # Auch ein laufender Prozess kann einen Lese- oder Schreibfehler melden.
        if error is not None and process.state() != QProcess.ProcessState.NotRunning:
            return
        if self._hearing_server_stop_requested:
            if process.state() == QProcess.ProcessState.NotRunning:
                self._hearing_server_finished(process)
            return
        self._hearing_process = None
        process.deleteLater()
        if self._hearing_port_attempts < 4:
            self._schedule_hearing_server_retry()
        else:
            self._reset_hearing_server_controls()
            self.analytics_panel.hearing_status.setText("Hörtest-Server konnte nicht gestartet werden.")
            QMessageBox.warning(self, "Hörtest", "Hörtest-Server konnte nicht gestartet werden.")

    def _hearing_server_finished(self, process, exit_code=0):
        if process is not self._hearing_process:
            return
        if exit_code and not self._hearing_server_stop_requested and self._hearing_port_attempts < 4:
            self._hearing_process = None
            process.deleteLater()
            self._schedule_hearing_server_retry()
            return
        self._hearing_process = None
        process.deleteLater()
        self._reset_hearing_server_controls()
        self.analytics_panel.hearing_status.setText("Hörtest-Server beendet.")

    def _on_nav_changed(self, index):
        if index != 1:
            for preview in self.mix_tips_panel._preview_widgets.values():
                preview.pause()
        self.content_stack.setCurrentIndex(index + 1)

    def _show_transition(self, index):
        self.sidebar.set_active(1)
        self.mix_tips_panel.select_transition(index)

    def _open_transition_preview(self, index):
        if not self.mix_tips_panel._preview_input_allowed():
            return
        self._show_transition(index)
        self.mix_tips_panel._request_preview(index)

    def _refresh_theme(self, _name):
        import re

        changes = {
            value.lower(): COLORS[key]
            for key, value in self._theme_colors.items()
            if value.startswith("#")
        }
        self._theme_colors = dict(COLORS)

        def recolor(source):
            return re.sub(r"#[0-9a-fA-F]{6}\b", lambda match: changes.get(
                match[0].lower(), match[0]
            ), source)

        for widget in self.findChildren(QWidget):
            style = widget.styleSheet()
            if style:
                widget.setStyleSheet(recolor(style))
            if isinstance(widget, QLabel) and widget.textFormat() != Qt.TextFormat.PlainText:
                content = widget.text()
                if content.startswith("<"):
                    widget.setText(recolor(content))
        for widget in self.findChildren(QWidget):
            refresh = getattr(widget, "refresh_theme", None)
            if refresh is not None:
                refresh()
            widget.update()
        panel = self.playlist_panel
        panel._drag_info_style_default = recolor(panel._drag_info_style_default)
        if self.status_bar.toolTip():
            self.status_bar._normal_style = recolor(self.status_bar._normal_style)

    def _on_folder_selected(self, path):
        """Folder ausgewaehlt — Toolbar aktualisieren."""
        folder_name = os.path.basename(path)
        self.toolbar.set_info(f"Ordner: {folder_name}")
        self.toolbar.set_generate_enabled(True)

    def regenerate_loaded_playlist(self):
        """Sortiert vorhandene Analysen ohne Ordnerscan oder erneute Inferenz."""
        if self._run_is_active():
            self.status_bar.set_status("Ein Lauf ist bereits aktiv.")
            return False
        if not self.analyzed_raw_tracks:
            self.status_bar.set_status("Zuerst Tracks analysieren oder ein HPG-Set öffnen.")
            return False
        try:
            settings = deepcopy(self.library_panel.get_current_settings())
            advanced = dict(settings["advanced_params"])
            advanced.pop("ai_enabled", None)
            StrategyConfig.from_mapping(advanced)
            settings["advanced_params"] = advanced
            settings["ai_enabled"] = False
            if not self.playlist:
                settings["bpm_values"] = parse_bpm_values(str(settings.get("bpm_values", "")))
            settings["scoring_context"] = resolve_run_scoring_context(settings["strategy"], advanced)
            settings["candidate_choice_snapshot"] = deepcopy(candidate_choices.snapshot())
            settings["preserve_playlist_membership"] = bool(self.playlist)
            settings["rotate_transitions"] = True
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            self.status_bar.set_status(f"Neusortieren nicht gestartet: {exc}")
            return False
        self._remember_visible_analysis(self._run_settings)
        self._run_settings = settings
        if self.run_state == RunState.CANCELLED:
            self._set_run_state(RunState.IDLE)
        self.toolbar.set_generate_enabled(False)
        self.status_bar.show_progress()
        self.on_ai_worker_finished(ai_completed=False)
        return self.playlist_worker is not None

    def _set_playlist_strategy(self, mode):
        self.current_playlist_mode = mode

    def _generate_or_cancel(self):
        if self.run_state in ACTIVE_RUN_STATES:
            self.cancel_analysis()
        else:
            self.start_analysis()

    def _set_export_enabled(self, enabled, *, ranking_stale=False):
        self._ranking_stale = ranking_stale
        self._export_blocked = not enabled
        self.toolbar.set_export_enabled(enabled)
        self.playlist_panel.export_button.setEnabled(enabled and self.run_state not in ACTIVE_RUN_STATES)

    def _set_run_state(self, state: RunState) -> None:
        """Setzt den zentralen Pipelinezustand."""
        if state == RunState.CANCELLING and self.run_state != state:
            self._cancelling_preview = self.run_state == RunState.PREVIEW
        self.run_state = state
        self._sync_hearing_run_actions()
        start = self.library_panel.start_button
        can_cancel = state in {RunState.AUDIO, RunState.AI, RunState.PLAYLIST, RunState.PREVIEW}
        start.setText("Abbrechen" if can_cancel else "Playlist generieren")
        start.setEnabled(can_cancel or (state not in ACTIVE_RUN_STATES and bool(self.library_panel.current_folder)))
        toolbar = getattr(self, "toolbar", None)
        if toolbar is not None:
            toolbar.set_run_state(state)
            self.status_bar.status_label.setAccessibleDescription(toolbar.workflow_label.text())
        # Reorder-Sperre und Slot-Guard verwenden dieselbe aktive Zustandsmenge.
        # So bietet die Tabelle keine Aktion an, die anschliessend zurueckrollt.
        panel = getattr(self, "playlist_panel", None)
        if panel is not None:
            panel.export_button.setEnabled(bool(self.playlist) and not self._export_blocked
                                           and state not in ACTIVE_RUN_STATES)
            panel.set_reorder_locked(state in ACTIVE_RUN_STATES)
            self._sync_replace_button()
        mix_tips = getattr(self, "mix_tips_panel", None)
        if mix_tips is not None:
            mix_tips.set_candidate_choices_enabled(state not in ACTIVE_RUN_STATES)
            mix_tips._preview_inputs_enabled = state not in ACTIVE_RUN_STATES or state == RunState.PREVIEW
            mix_tips._refresh_preview_buttons()
            if state in ACTIVE_RUN_STATES:
                self._stop_candidate_check()
            else:
                QTimer.singleShot(0, self._sync_candidate_check)

    def _publiziere_generation_result(self, result) -> None:
        super()._publiziere_generation_result(result)
        QTimer.singleShot(0, self._sync_candidate_check)

    def _stop_candidate_check(self):
        if self._candidate_check_worker is not None:
            self._candidate_check_worker.requestInterruption()

    def _sync_candidate_check(self):
        """Prüft die Kandidaten des offenen Sets, solange sonst nichts läuft.

        Jede andere Arbeit hat Vorrang. Danach geht es mit den noch
        ungeprüften Kandidaten weiter, fertige Ergebnisse bleiben erhalten.
        """
        base, panel = self.current_generation_result, self.mix_tips_panel
        wanted = self._requires_audio_verification()
        if self._candidate_check_worker is not None:
            if self._candidate_check_worker.base is not base or not wanted:
                self._stop_candidate_check()  # Der finished-Slot ruft wieder hierher.
            return
        if not wanted and panel._check_running:
            panel.set_check_running(False)
        if (not wanted or base is None or base is self._candidate_check_done or self._close_pending
                or self._candidate_check_paused or self.run_state in ACTIVE_RUN_STATES
                or panel._generation_result is not base):
            return
        if self._hearing_worker is not None or self._run_is_active():
            QTimer.singleShot(300, self._sync_candidate_check)  # Ein beendeter Lauf räumt noch auf.
            return
        from hpg_core.candidate_check import CandidateCheckWorker
        worker = CandidateCheckWorker(base, dict(panel._rejected_candidate_sources), panel._source_states,
                                      lambda: getattr(panel, "focus_index", None), self)

        def show(note, *found):
            if (worker is self._candidate_check_worker and panel is self.mix_tips_panel
                    and panel._generation_result is base):
                note(*found)
        worker.checked.connect(lambda *found: show(panel.note_check, *found))
        worker.skipped.connect(lambda *found: show(panel.note_skip, *found))
        worker.finished.connect(self._on_candidate_check_finished)
        self._candidate_check_worker = worker
        panel.set_check_running(True)
        worker.start(QThread.Priority.LowPriority)

    def _on_candidate_check_finished(self):
        worker, self._candidate_check_worker = self._candidate_check_worker, None
        if worker.completed and self.mix_tips_panel._generation_result is worker.base:
            self._candidate_check_done = worker.base
            self.mix_tips_panel.set_check_running(False)
        worker.deleteLater()
        self._sync_candidate_check()

    def _run_is_active(self, *, include_hearing=True, allow_preview=False) -> bool:
        """Beruecksichtigt Zustand und alle mutierenden Hauptworker."""
        worker_alive = bool(self.worker and self.worker.isRunning())
        ai_alive = bool(self.ai_worker and self.ai_worker.isRunning())
        playlist_alive = bool(
            self.playlist_worker and self.playlist_worker.isRunning()
        )
        def panel_has_running_renderer(panel) -> bool:
            if panel is None:
                return False
            workers = list(getattr(panel, "_render_workers", ()))
            current = getattr(panel, "_render_worker", None)
            if current is not None and not any(item is current for item in workers):
                workers.append(current)
            return any(item.isRunning() for item in workers)

        # Superseded und retirerte Panels behalten ihre Worker bis zum echten
        # QThread.finished-Cleanup. Auch in diesem Fenster darf kein zweiter
        # mutierender ProcessPool starten. Bereits beendete Cleanup-Objekte
        # blockieren dagegen nicht.
        own_preview = allow_preview and self.run_state == RunState.PREVIEW
        render_alive = (not own_preview and panel_has_running_renderer(
            getattr(self, "mix_tips_panel", None)
        )) or any(
            panel_has_running_renderer(panel)
            for panel in getattr(self, "_retired_mix_tips_panels", ())
        )
        return (
            (self.run_state in ACTIVE_RUN_STATES and not own_preview)
            or worker_alive or ai_alive or playlist_alive or render_alive
            or bool(self._collection_exports)
            or self._verified_edit_worker is not None
            or (include_hearing and self._hearing_analysis_pending is not None)
            or (include_hearing and self._hearing_worker is not None
                and self._hearing_action in {"cohort", "prepare", "apply"})
        )

    def _try_finish_cancelled_run(self) -> bool:
        """Terminalisiert Cancel erst nach Cleanup aller Worker-Ownership."""
        if self.run_state != RunState.CANCELLING:
            # Analyse und ausgetauschte Vorschau-Panels melden hier auch
            # ihr Threadende nach einem bereits veröffentlichten Ergebnis.
            if self.run_state not in ACTIVE_RUN_STATES:
                self._sync_hearing_run_actions()
                self._sync_replace_button()
            return False
        # isRunning()==False kann vor dem queued QThread.finished-Slot sichtbar
        # werden. Erst der Cleanup-Slot setzt die jeweilige Ownership auf None.
        if any(
            worker is not None
            for worker in (self.worker, self.ai_worker, self.playlist_worker,
                           self._verified_edit_worker)
        ):
            return False
        panel = getattr(self, "mix_tips_panel", None)
        if panel is not None and (
            getattr(panel, "_render_worker", None) is not None
            or bool(getattr(panel, "_render_workers", ()))
            or bool(getattr(panel, "_preview_queue", ()))
        ):
            return False
        # Retirierte Panels bleiben bis zu ihrem eigenen finished/Cleanup-Slot
        # in diesem Set. Eine leere Worker-Liste allein reicht davor nicht.
        if getattr(self, "_retired_mix_tips_panels", ()):
            return False
        self.library_panel.progress_widget.reset_steps()
        message = "Übergangsvorschau abgebrochen." if self._cancelling_preview else "Analyse abgebrochen."
        self._finish_run(RunState.CANCELLED, message)
        return True

    def _on_preview_state_changed(self, active: bool) -> None:
        """Spiegelt On-Demand-Rendering in RunState und Cancel-UI."""
        # Auch alte finished-Signale duerfen den bestehenden Cancel-Drain wecken.
        if not active and self.run_state == RunState.CANCELLING:
            self._try_finish_cancelled_run()
            return
        source_panel = self.sender()
        if source_panel is not None and source_panel is not self.mix_tips_panel:
            return
        if not active and self.run_state not in ACTIVE_RUN_STATES:
            self._sync_hearing_run_actions()
            self._sync_replace_button()
        if active:
            if self.run_state not in {
                RunState.AUDIO,
                RunState.AI,
                RunState.PLAYLIST,
                RunState.CANCELLING,
            }:
                self._set_run_state(RunState.PREVIEW)
                self.status_bar.show_progress()
                self.status_bar.set_progress(0)
                self.status_bar.set_status("Übergangsvorschau wird gerendert...")
            return
        if self.run_state == RunState.PREVIEW:
            panel = self.mix_tips_panel
            if panel._render_worker is not None or panel._render_workers or panel._preview_queue:
                return
            if panel._preview_batch_cancelled:
                self._finish_run(RunState.CANCELLED, "Übergangsvorschau abgebrochen.")
                return
            successes = panel._preview_batch_successes
            failures = panel._preview_batch_failures
            if successes and not failures:
                self._finish_run(RunState.SUCCESS, "Übergangsvorschau bereit.")
            elif successes:
                self._finish_run(
                    RunState.PARTIAL,
                    f"Übergangsvorschau teilweise bereit: {successes} erfolgreich, "
                    f"{failures} fehlgeschlagen.",
                )
            else:
                self._finish_run(
                    RunState.ERROR,
                    f"Keine Übergangsvorschau erstellt: {failures} fehlgeschlagen."
                    if failures else "Keine Übergangsvorschau erstellt.",
                )

    def _remember_visible_analysis(self, previous_settings, *, hearing=False):
        """Bis zur Veröffentlichung gehören Pool und Einstellungen zum bisherigen Set."""
        self._previous_analysis = (
            self._run_id, self.analyzed_raw_tracks, self._analysis_issues,
            self._playlist_selection_report, self._playlist_selection_warning, previous_settings,
        ) if self.playlist or hearing else None

    def _finish_run(self, state: RunState, status: str) -> None:
        """Stellt die UI in jedem terminalen Pfad deterministisch wieder her."""
        previous, self._previous_analysis = self._previous_analysis, None
        if state == RunState.ERROR:
            self.library_panel.progress_widget.stop_active_steps()
        if state in (RunState.ERROR, RunState.CANCELLED):
            self._hearing_analysis_snapshot = None
            status += self._flush_collection_exports()
        if (self._run_settings or {}).get("collection_set_length"):
            original = self._run_settings.pop("collection_original", None)
            if original:
                self._run_settings.update(playlist_length=original[0], verify_audio=original[1])
            self._run_settings.pop("collection_set_length", None)
            self._run_settings.pop("collection_unconfirmed", None)
            self._run_settings.pop("collection_partial", None)
            for warning in dict.fromkeys(self._run_settings.pop("collection_warnings", ())):
                status += f" {warning}"
        if previous is not None and previous[0] == self._run_id:
            (_, self.analyzed_raw_tracks, self._analysis_issues,
             self._playlist_selection_report, self._playlist_selection_warning,
             self._run_settings) = previous
        if self._hearing_refresh_worker is not None:
            self._hearing_refresh_worker = None
            self.analytics_panel.hearing_status.setText(
                f"Gewichte gespeichert; Ranking-Neuberechnung nicht erfolgreich veröffentlicht ({state.value}): {status}"
            )
            self._set_export_enabled(False, ranking_stale=True)
        panel = self.playlist_panel
        if panel._table_stack.currentWidget() is panel.live_table:
            panel._table_stack.setCurrentWidget(panel.table if panel.playlist else panel.empty_playlist_label)
        panel.energy_curve.set_playlist(panel.playlist)
        self._set_run_state(state)
        self.toolbar.set_generate_enabled(True)
        self.status_bar.hide_progress()
        self.status_bar.set_status(status)
        if getattr(self, "_exit_when_done", False) is True:
            self._exit_when_done = False
            self._exit_code = {RunState.SUCCESS: 0, RunState.PARTIAL: 2}.get(state, 1)
            QTimer.singleShot(0, self._close_and_exit)

    def _close_and_exit(self):
        """Beendet unbeaufsichtigte Wartungslaeufe, sobald alle Worker ruhen."""
        if self.close():
            QApplication.exit(self._exit_code)
        else:
            QTimer.singleShot(100, self._close_and_exit)

    def select_folder(self):
        folder_path = QFileDialog.getExistingDirectory(self, "Musikordner auswählen")
        if folder_path:
            self.library_panel.set_folder_path(folder_path)

    def _resume_genre_start(self, folder):
        pending, self._pending_genre_start = self._pending_genre_start, None
        if not pending or self._close_pending:
            return
        if os.path.normcase(pending[0]) != os.path.normcase(folder):
            self._finish_run(RunState.CANCELLED, "Ordner gewechselt. Analyse abgebrochen.")
            return
        self._set_run_state(pending[2])
        self.start_analysis(cache_policy=pending[1])

    def start_analysis(self, *_signal_args, cache_policy="reuse", _hearing_config=None,
                       _library_folders=None, _library_workers=0):
        """Analyse starten — Progress in StatusBar, aktueller Content bleibt."""
        if type(cache_policy) is not str or cache_policy not in {"reuse", "fresh", "only"}:
            raise ValueError("cache_policy muss 'reuse', 'fresh' oder 'only' sein")
        if _library_folders is not None:
            _library_folders = tuple(os.path.abspath(path) for path in _library_folders)
            if not _library_folders or not all(os.path.isdir(path) for path in _library_folders):
                raise ValueError("Alle Bibliotheksordner muessen erreichbar sein")
        elif cache_policy == "only":
            raise ValueError("Cache-Pruefung benoetigt explizite Bibliotheksordner")
        # H2-Fix: Doppelstart-Schutz — Ctrl+G umgeht den deaktivierten Button;
        # ohne Guard wuerde der laufende Worker verwaisen (zweiter ProcessPool)
        if self._run_is_active():
            self.status_bar.set_status("Analyse laeuft bereits...")
            return False

        self._pending_genre_start = None
        generate = _hearing_config is None and _library_folders is None
        if generate and self.library_panel._genre_folder_only and self.library_panel.current_folder:
            # Erst der normale Auftrag darf die Zusatzliste wieder einbeziehen.
            folder = self.library_panel.current_folder
            self.library_panel._read_genres(folder, folder)
        if generate and self.library_panel._genre_want is not None:
            # Kurze Abfragen direkt übernehmen. Bei langsamen Datenträgern
            # übernimmt nach maximal 10 ms der bestehende Qt-Timer.
            read = self.library_panel._genre_read
            if read is not None:
                read[0].join(timeout=0.01)
            self.library_panel._poll_genre_read()
        settings = self.library_panel.get_current_settings()

        if not settings["folder"] and _library_folders is None:
            QMessageBox.warning(
                self, "Kein Ordner ausgewählt", "Bitte zuerst einen Musikordner auswählen."
            )
            return False

        if generate and self.library_panel._genre_want is not None:
            self._pending_genre_start = (settings["folder"], cache_policy, self.run_state)
            self._set_run_state(RunState.AUDIO)
            self.status_bar.set_status("Richtungen werden gelesen …")
            return True
        three_sets = generate and self.library_panel.three_sets_box.isChecked()
        offbeat_mode = settings.get("offbeat_mode", "off") if generate else "off"
        restrict_bass = offbeat_mode in offbeat.FILTER_MODES
        # Ein BPM-Filter kann die normale Auswahl noch auf eine Richtung eingrenzen.
        message = ""
        if restrict_bass and (three_sets or (
                settings.get("genre_filter") and PSYTRANCE_WORLD not in settings["genre_filter"])):
            message = ("Der Offbeat-Filter gilt für Psytrance. Bitte Psytrance wählen und die drei "
                       "Techno-Sets ausschalten oder den Offbeat-Filter deaktivieren.")
        elif three_sets and settings.get("genre_filter") and TECHNO_WORLD not in settings["genre_filter"]:
            message = "Für die drei Techno-Sets bitte die Techno-Richtung wählen."
        elif (generate and not three_sets and not restrict_bass
                and not settings.get("bpm_range") and not settings.get("bpm_values")
                and (mixed := self.library_panel.track_filter.mixed_worlds())):
            message = mixed_message(mixed)
        if message:
            self.status_bar.set_status(message)
            QMessageBox.information(self, "Richtung wählen", message)
            return False

        try:
            bpm_value = settings["bpm_tolerance"]
            if (
                isinstance(bpm_value, bool)
                or not isinstance(bpm_value, (int, float))
                or not math.isfinite(float(bpm_value))
                or float(bpm_value) < 0.0
            ):
                raise ValueError("bpm_tolerance muss endlich und nichtnegativ sein")
            bpm_tolerance = float(bpm_value)
            advanced_source = settings["advanced_params"]
            if not isinstance(advanced_source, Mapping):
                raise ValueError("advanced_params muss ein Mapping sein")
            playlist_length = settings.get("playlist_length", 0)
            if type(playlist_length) is not int or not 0 <= playlist_length <= 1000:
                raise ValueError("playlist_length muss eine ganze Zahl von 0 bis 1000 sein")
            bpm_values = parse_bpm_values(str(settings.get("bpm_values", ""))) if generate else []
            advanced_params = deepcopy(dict(advanced_source))
            ai_enabled = advanced_params.pop("ai_enabled", False)
            if type(ai_enabled) is not bool:
                raise ValueError("ai_enabled muss Boolean sein")
            StrategyConfig.from_mapping(advanced_params)
            scoring_context = resolve_run_scoring_context(
                settings["strategy"], advanced_params
            )
            snapshot_source = candidate_choices.snapshot()
            if not isinstance(snapshot_source, Mapping):
                raise TypeError("Kandidatenwahl-Snapshot ist kein Mapping")
            candidate_choice_snapshot = deepcopy(dict(snapshot_source))
        except Exception as exc:
            get_error_reporter().log_error(
                "run_settings_snapshot", str(exc), {"folder": settings["folder"]}
            )
            self.status_bar.set_status(
                f"Analyse nicht gestartet: Laufparameter konnten nicht eingefroren werden: {exc}"
            )
            return False
        # Ein Lauf verwendet einen unveraenderlichen Snapshot. Aenderungen an
        # Controls waehrend der Audioanalyse gelten erst fuer den naechsten Lauf.
        advanced = self.library_panel.advanced_params
        selected_ai_provider = (
            "LM Studio" if advanced.lmstudio_radio.isChecked() else "Ollama"
        )
        detected_provider_matches = (
            advanced.detected_provider == selected_ai_provider
        )
        previous_settings = self._run_settings
        self._run_settings = deepcopy({
            "folder": settings["folder"],
            "strategy": settings["strategy"],
            "playlist_length": playlist_length,
            "verify_audio": settings.get("verify_audio", False),
            "bpm_tolerance": bpm_tolerance,
            "advanced_params": advanced_params,
            "genre_filter": settings.get("genre_filter", []),
            "offbeat_mode": "off" if three_sets else offbeat_mode,
            "bpm_values": bpm_values,
            "bpm_range": settings.get("bpm_range"),
            "ai_enabled": ai_enabled,
            "scoring_context": scoring_context,
            "candidate_choice_snapshot": candidate_choice_snapshot,
            "ai_provider": (
                advanced.detected_provider
                if detected_provider_matches
                else selected_ai_provider
            ),
            "ai_model": advanced.model_combo.currentText(),
            "ai_base_url": (
                advanced.detected_base_url if detected_provider_matches else None
            ),
        })
        settings = self._run_settings

        if three_sets:
            settings["collection_original"] = (settings["playlist_length"], settings["verify_audio"])
            settings.update(verify_audio=True, playlist_length=15,
                            collection_set_length=15)

        # Buttons deaktivieren
        self.toolbar.set_generate_enabled(False)

        # StatusBar: Progress zeigen
        self.status_bar.show_progress()
        self.status_bar.set_status("Analyse wird gestartet …")
        # Befund des Vorlaufs verwerfen — er gilt fuer einen anderen Ordner.
        self.status_bar.clear_hint()

        # Progress und Steps initialisieren
        self.library_panel.progress_widget.reset_steps()
        self.library_panel.progress_widget.set_step_status(0, "working")
        self._run_id += 1
        self._remember_visible_analysis(previous_settings, hearing=_hearing_config is not None)
        self._analysis_issues = ()
        self.analyzed_raw_tracks = []

        # Worker erstellen und starten
        self._set_run_state(RunState.AUDIO)
        self.worker = AnalysisWorker(folder_path=settings["folder"], cache_policy=cache_policy)
        if generate:
            if settings["verify_audio"]:
                from hpg_core.jit_cache import start_render_warmup
                start_render_warmup()
            self.library_panel.track_filter.set_offbeat_results(())
        if settings["offbeat_mode"] != "off":
            self.worker.offbeat_settings = {
                name: deepcopy(settings[name])
                for name in ("offbeat_mode", "genre_filter", "bpm_range", "bpm_values")
            }
        self.worker.prepare_only = _library_folders is not None
        if _library_folders is not None:
            self.worker.scan_folders = _library_folders
            logger.info("Bibliotheksvorbereitung in der App: policy=%s Ordner=%s",
                        cache_policy, _library_folders)
        worker_count = (_library_workers if _library_folders is not None
                        else self.library_panel.analysis_workers_box.value())
        if worker_count:
            self.worker._create_analyzer = lambda: ParallelAnalyzer(max_workers=worker_count)
        if _hearing_config is not None:
            # Vor Threadstart binden: auch sehr kurze/leere Scans koennen so
            # nicht vor der Hoertest-Auftragsregistrierung fertigmelden.
            self.worker.hearing_folder_only = True
            self._hearing_analysis_pending = (_hearing_config, self.worker, self._run_id)

        # Worker-Signale an StatusBar & progress_widget (skaliert auf 80%)
        self.worker.progress.connect(self._on_audio_progress)
        self.worker.phase_changed.connect(self.library_panel.progress_widget.set_step_status)
        self.worker.status_update.connect(self.status_bar.set_status)
        self.worker.rekordbox_coverage.connect(self._on_rekordbox_coverage)
        # AUDIT-FIX T1 (2026-07-24): Ergebnis ueber analysis_done; Cleanup erst
        # beim ECHTEN QThread.finished (Thread ist dann garantiert beendet).
        current_worker = self.worker
        self.worker.analysis_issues.connect(
            lambda issues, worker=current_worker: self._on_analysis_issues(
                issues, worker
            )
        )
        self.worker.analysis_done.connect(
            lambda playlist, quality, worker=current_worker:
            self.analysis_finished(playlist, quality, worker)
        )
        current_worker.finished.connect(
            lambda worker=current_worker: self._cleanup_analysis_worker(worker)
        )

        error = self._worker_start_error(current_worker)
        if error is not None:
            self.worker = None
            current_worker.deleteLater()
            self._hearing_analysis_pending = None
            self.library_panel.progress_widget.reset_steps()
            self._finish_run(RunState.ERROR, f"Analyse nicht gestartet: {error}")
            return False
        return True

    @staticmethod
    def _worker_start_error(worker):
        """Nur ein noch nie gestarteter Worker braucht einen manuellen Abschluss."""
        try:
            worker.start()
        except Exception as exc:
            logger.exception("Startfehler bei %s", type(worker).__name__)
            # Nach Threadstart bleiben auch schon wartende Qt-Signale zuständig.
            if not worker.isRunning() and not worker.isFinished():
                return exc
        return None

    def _on_analysis_issues(self, issues, source_worker=None) -> None:
        """Uebernimmt nur Befunde des aktuell aktiven Audio-Workers."""
        if source_worker is not None and source_worker is not self.worker:
            return
        try:
            normalized = tuple(
                issue
                if isinstance(issue, AnalysisIssue)
                else AnalysisIssue(*issue)
                for issue in tuple(issues or ())
            )
        except (TypeError, ValueError):
            logger.error("Ungueltiger Analysebefund-Payload wurde verworfen")
            return
        self._analysis_issues = normalized

    def _degraded_analysis_count(self) -> int:
        return sum(
            issue.code == "rekordbox_decode_degraded"
            for issue in self._analysis_issues
        )

    def _resource_limit_excluded_count(self) -> int:
        return sum(
            issue.code == "resource_limit_excluded"
            for issue in self._analysis_issues
        )

    def _invalid_analysis_count(self) -> int:
        return sum(
            issue.code in {"invalid_analysis_mode", "analysis_result_missing"}
            for issue in self._analysis_issues
        )

    def _cleanup_analysis_worker(self, source_worker=None):
        """AUDIT-FIX T1: raeumt den AnalysisWorker sicher auf, NACHDEM der
        QThread wirklich beendet ist (an QThread.finished gebunden)."""
        worker = source_worker or self.worker
        if worker is None or (source_worker is not None and worker is not self.worker):
            return
        try:
            worker.wait(2000)
        except Exception:
            pass
        worker.deleteLater()
        if worker is self.worker:
            self.worker = None
        self._try_finish_cancelled_run()
        self._resume_hearing_analysis(source_worker)

    def _on_audio_progress(self, percent):
        # Audio-Analyse nimmt die ersten 80% des Fortschritts ein
        if self.run_state not in {RunState.AUDIO, RunState.CANCELLING}:
            return
        scaled = map_phase_progress(percent, 0, 80)
        self.status_bar.set_progress(scaled)
        self.library_panel.progress_widget.set_progress(max(0, min(100, percent)) * 0.8)

    def _on_ai_progress(self, current, total, source_worker=None):
        if source_worker is not None and source_worker is not self.ai_worker:
            return
        if total > 0 and self.run_state in {RunState.AI, RunState.CANCELLING}:
            percent = int((current / total) * 100)
            # AI-Analyse nimmt die verbleibenden 20% ein
            scaled = map_phase_progress(percent, 80, 95)
            self.status_bar.set_progress(scaled)
            self.library_panel.progress_widget.set_progress(80 + 15 * min(current, total) / total)
            self.status_bar.set_status(f"KI-Anreicherung läuft … ({current}/{total} Titel)")

    def cancel_analysis(self):
        """Analyse abbrechen — cooperative shutdown."""
        if self._pending_genre_start is not None:
            self._pending_genre_start = None
            self._finish_run(RunState.CANCELLED, "Analyse abgebrochen.")
            return
        if self._hearing_worker is not None and self._hearing_action in {"cohort", "prepare"}:
            self._cancel_hearing_work()
        if not self._run_is_active(include_hearing=False):
            return
        self._set_run_state(RunState.CANCELLING)
        if self.worker and self.worker.isRunning():
            self.worker.request_cancel()
        if self.ai_worker and self.ai_worker.isRunning():
            self.ai_worker.request_cancel()
        if self.playlist_worker and self.playlist_worker.isRunning():
            self.playlist_worker.request_cancel()
        if self._verified_edit_worker is not None:
            self._verified_edit_worker.requestInterruption()
        self.mix_tips_panel.cancel_previews()

        # Ohne laufenden Renderer kann cancel_previews den Abbruch synchron abschließen.
        if self.run_state == RunState.CANCELLING:
            self.status_bar.set_status("Abbruch angefordert; laufender Schritt wird beendet...")


    def on_ai_finished(self, track_path, ai_data, source_worker=None):
        """Uebernimmt KI-Daten in den noch nicht publizierten Laufzustand."""
        if source_worker is None or source_worker is not self.ai_worker:
            return
        if self.run_state in {RunState.CANCELLING, RunState.CANCELLED}:
            return
        # Moods extrahieren
        moods = ai_data.get("moods", [])
        if isinstance(moods, list):
            mood_str = ", ".join(str(m) for m in moods)
        else:
            mood_str = str(moods)

        # Sub-Genre voranstellen falls vorhanden (z.B. "[Peak-time Techno] dark, driving")
        sub_genre = ai_data.get("sub_genre", "")
        if sub_genre:
            mood_str = f"[{sub_genre}] {mood_str}".strip()

        # Logge den Erfolg
        import logging
        import os
        logger = logging.getLogger("hpg_core.ai_engine")
        logger.info(f"AI result for '{os.path.basename(track_path)}': {mood_str}")

        # Der Worker hat Metadaten und Cache bereits ausserhalb des GUI-Threads
        # aktualisiert. Hier wird nur noch der sichtbare Zustand synchronisiert.
        # Die sichtbaren Views gehoeren bis zum atomaren finalen Publish dem
        # vorherigen Lauf. Deshalb hier ausschliesslich die Rohdaten des neuen
        # Laufs aktualisieren; Tabelle, Mixpunkte und Scores folgen gemeinsam.
        for track in self.analyzed_raw_tracks:
            if track.filePath == track_path:
                track.ai_metadata = ai_data

    def on_ai_worker_finished(
        self, source_worker=None, ai_completed=True, finalize=True
    ):
        """Startet nach KI-/Audio-Ende die Playlist-Erzeugung im QThread."""
        if source_worker is not None and source_worker is not self.ai_worker:
            return
        if self.run_state == RunState.CANCELLED:
            return
        ai_failure = getattr(source_worker, "failure_reason", "") if source_worker else ""
        if self.ai_worker:
            self.ai_worker.deleteLater()
            self.ai_worker = None
        if self.run_state == RunState.CANCELLING:
            self._try_finish_cancelled_run()
            return
        self._set_run_state(RunState.PLAYLIST)
        self.library_panel.progress_widget.set_step_status(
            4, "completed" if ai_completed else "inactive"
        )
        self.library_panel.progress_widget.set_step_status(2, "working")
        # Die Analyse endet bei 80 %; die Live-Liste laeuft von dort bis 99 %.
        # Ein Sprung auf 95 % wuerfe den Balken beim ersten Titel zurueck.
        self.library_panel.progress_widget.set_progress(80)
        self.status_bar.set_progress(80)

        settings = self._run_settings or self.library_panel.get_current_settings()
        mode = settings["strategy"]
        bpm_tolerance = settings["bpm_tolerance"]
        advanced_params = settings["advanced_params"]
        if "scoring_context" not in settings:
            settings["scoring_context"] = resolve_run_scoring_context(
                mode, advanced_params
            )
        if self.playlist_worker and self.playlist_worker.isRunning():
            self._finish_run(
                RunState.ERROR, "Fehler: Playlist-Erzeugung läuft bereits."
            )
            return

        preserve_membership = bool(settings.get("preserve_playlist_membership"))
        if not preserve_membership:
            generation_tracks = self._filtered_library(settings)
            if not generation_tracks and self.analyzed_raw_tracks:
                message = "Kein Titel passt zur BPM- und Richtungs-Auswahl."
                if settings.get("offbeat_mode") in offbeat.FILTER_MODES:
                    message = ("Kein passender Psytrance-Titel für den Offbeat-Filter. "
                               "Unter Filter die Befunde ansehen oder „Nur anzeigen“ wählen. "
                               + settings.get("offbeat_summary", ""))
                self._finish_run(
                    RunState.ERROR,
                    message,
                )
                return
            self._playlist_selection_report = None
            self._playlist_selection_warning = ""
        playlist_length = settings.get("playlist_length", 0)
        if preserve_membership:
            from hpg_core.playlist_selection import retain_membership
            try:
                generation_tracks = retain_membership(
                    self.analyzed_raw_tracks, self.playlist,
                )
            except ValueError as exc:
                self._finish_run(
                    RunState.ERROR,
                    f"Ranking-Neuberechnung abgebrochen; Trackmitgliedschaft fehlt: {exc}",
                )
                return
        # Gilt auch für ein älteres, gemischt gespeichertes Set.
        if finalize and (mixed := mixed_worlds(generation_tracks)):
            message = mixed_message(mixed)
            # Ein unbeaufsichtigter Lauf beendet sich selbst und darf nicht warten.
            unattended = getattr(self, "_exit_when_done", False) is True
            self._finish_run(RunState.ERROR, message)
            if not unattended:
                QMessageBox.information(self, "Richtung wählen", message)
            return
        worker_selection = {}
        if not preserve_membership and finalize and playlist_length:
            from hpg_core.playlist_selection import empty_history, load_history, load_last_songs
            history_path = self._playlist_history_file()
            try:
                history = load_history(history_path)
            except (OSError, ValueError) as exc:
                history = empty_history()
                self._playlist_selection_warning = (
                    "Rotationshistorie konnte nicht gelesen werden; Auswahl nutzt"
                    f" neutrale Zufallsvariation. Historie bleibt erhalten: {exc}"
                )
            recent = getattr(self, "_generated_track_times", {})
            for identity, timestamp in recent.items():
                history["last_exported"][identity] = max(timestamp, history["last_exported"].get(identity, 0))
            if recent:
                history["last_set"] = self._last_generated_ids
            try:
                previous_songs = load_last_songs(self._last_songs_file(), include_pcm=True)
            except (OSError, ValueError) as exc:
                self._finish_run(
                    RunState.ERROR,
                    f"Quote neuer Titel nicht prüfbar. Die letzte Titelliste ist nicht lesbar "
                    f"({self._last_songs_file()}): {exc}",
                )
                return
            worker_selection = {"selection_length": playlist_length, "selection_history": history,
                                "previous_songs": previous_songs}
        worker_selection["verify_audio"] = bool(settings.get("verify_audio") and finalize)
        worker_selection["keep_all"] = preserve_membership
        if finalize and (not preserve_membership or settings.get("rotate_transitions")):
            worker_selection["transition_history_path"] = self._transition_history_file()

        worker = PlaylistGenerationWorker(
            generation_tracks,
            mode=mode,
            bpm_tolerance=bpm_tolerance,
            advanced_params=advanced_params,
            scoring_context=settings["scoring_context"],
            candidate_choice_snapshot=settings.get("candidate_choice_snapshot", {}),
            ai_failure=ai_failure,
            finalize=finalize,
            parent=self,
            **worker_selection,
        )
        self.playlist_worker = worker
        if hasattr(worker, "selection_progress"):
            panel = self.playlist_panel
            live_target = len(generation_tracks)
            if playlist_length and not preserve_membership:
                live_target = min(playlist_length, live_target)
            panel.live_table.setRowCount(0)
            panel._table_stack.setCurrentWidget(panel.live_table)
            panel.energy_curve.hide()
            self.sidebar.set_active(0)
            self.status_bar.set_status(f"Vorläufige Playlist: 0 von {live_target} Titeln")
            shown_progress = [80.0]

            def show_selection(size, track):
                if worker is not self.playlist_worker or self.run_state != RunState.PLAYLIST:
                    return
                # Erst der Worker kennt die Zahl der nutzbaren Songs ohne Kopien.
                target = getattr(worker, "selection_target", None) or live_target
                panel.live_table.setRowCount(size)
                if target:
                    # Ein ersetzter Vorschau-Praefix meldet kleinere Zaehler: der Balken bleibt stehen.
                    shown_progress[0] = max(shown_progress[0], 80 + 19 * min(size, target) / target)
                    self.library_panel.progress_widget.set_progress(shown_progress[0])
                    self.status_bar.set_progress(shown_progress[0])
                if track is not None:
                    for column, value in enumerate((size, track.title or track.fileName, track.artist, f"{track.bpm:.1f}")):
                        panel.live_table.setItem(size-1, column, QTableWidgetItem(str(value)))
                    panel.live_table.scrollToBottom()
                self.status_bar.set_status(f"Vorläufige Playlist: {size} von {target} Titeln · Übergänge werden geprüft")
            worker.selection_progress.connect(show_selection)
        worker.generation_done.connect(
            lambda result, source=worker:
            self._on_playlist_generation_done(result, source)
        )
        worker.generation_failed.connect(
            lambda message, source=worker:
            self._on_playlist_generation_failed(message, source)
        )
        worker.finished.connect(
            lambda source=worker: self._cleanup_playlist_worker(source)
        )
        error = self._worker_start_error(worker)
        if error is not None:
            self.library_panel.progress_widget.reset_steps()
            self._on_playlist_generation_failed(str(error), worker)
            self._cleanup_playlist_worker(worker)

    def _on_playlist_generation_failed(self, message, source_worker=None):
        if source_worker is not None and source_worker is not self.playlist_worker:
            return
        if self.run_state in {RunState.CANCELLING, RunState.CANCELLED}:
            return
        logger.error("Playlist generation failed: %s", message)
        if source_worker is self._hearing_refresh_worker and source_worker is not None:
            self._hearing_refresh_worker = None
            self.analytics_panel.hearing_status.setText(f"Gewichte gespeichert, Ranking-Neuberechnung fehlgeschlagen: {message}")
            self._set_export_enabled(False, ranking_stale=True)
        get_error_reporter().log_error(
            "playlist_generation", str(message),
            {"tracks": len(self.analyzed_raw_tracks)},
        )
        self._finish_run(RunState.ERROR, f"Fehler bei der Playlist-Erstellung: {message}")

    def _on_playlist_generation_done(self, neues_result, source_worker=None):
        """Publiziert Worker-Ergebnis ausschliesslich im GUI-Thread."""
        if source_worker is not None and source_worker is not self.playlist_worker:
            return
        if self.run_state in {RunState.CANCELLING, RunState.CANCELLED}:
            return
        if getattr(source_worker, "selection_report", None) is not None:
            self._playlist_selection_report = source_worker.selection_report
        # Auswahl und Neuplanung koennen dieselben BPM-Ausschluesse
        # verdecken oder nochmals melden. Jeden Titel nur einmal zaehlen.
        invalid_bpm_excluded = getattr(
            getattr(neues_result, "graph_stats", None), "invalid_bpm_excluded", 0,
        )
        worker_excluded = getattr(source_worker, "invalid_bpm_excluded", None)
        if type(worker_excluded) is int:
            invalid_bpm_excluded = max(invalid_bpm_excluded, worker_excluded)
        if not neues_result.tracks:
            if invalid_bpm_excluded:
                self._finish_run(
                    RunState.ERROR,
                    f"Fehler: {invalid_bpm_excluded} Titel wegen ungültiger "
                    "BPM ausgeschlossen; kein Titel für die Playlist übrig.",
                )
            else:
                self._finish_run(
                    RunState.ERROR,
                    "Playlist-Erstellung ohne Ergebnis. Analysehinweise prüfen.",
                )
            return

        if ((self._run_settings or {}).get("preserve_playlist_membership")
                and Counter(t.track_id for t in self.playlist) != Counter(t.track_id for t in neues_result.tracks)):
            self._finish_run(RunState.ERROR, "Beim Umsortieren fehlen Titel oder wurden ersetzt. Die Playlist bleibt unverändert.")
            return


        self.library_panel.progress_widget.set_step_status(2, "completed")
        self.library_panel.progress_widget.set_step_status(3, "working")

        # 2. Der Generator liefert Reihenfolge, Metriken, Kandidatenkette,
        # Quality und N-1 Empfehlungen als einen unveraenderlichen Zustand.
        from contextlib import nullcontext
        from hpg_core.playlist_selection import SongHistoryError, checked_song_history
        try:
            fixed = bool(getattr(source_worker, "selection_length", 0))
            guard = checked_song_history(
                self._last_songs_file(), neues_result.tracks, source_worker.previous_songs,
                library=getattr(source_worker, "tracks", ()),
            ) if fixed else nullcontext()
            with guard as previous:
                self._check_delivered_audio(neues_result, source_worker)
                self._publish_with_settings(neues_result, self._run_settings)
                self._previous_analysis = None
                if fixed:
                    self._remember_songs(neues_result.tracks, locked_previous=previous)
            # Erst nach erfolgreicher Veröffentlichung den Kandidatenpool wechseln.
            # Ein neues Ranking sortiert nur die Set-Mitglieder, nicht die Bibliothek.
            if not (self._run_settings or {}).get("preserve_playlist_membership"):
                self._repair_library = getattr(source_worker, "tracks", None)
                self._replacement_excluded.clear()
                self._replacement_from_cache = False
                # Bei Ctrl+R bleibt die Herkunft des sichtbaren Sets erhalten.
                self._published_all_tracks = getattr(source_worker, "selection_length", None) == 0
        except SongHistoryError as exc:
            self._finish_run(RunState.ERROR, str(exc))
            return
        except Exception as exc:
            get_error_reporter().log_error(
                "playlist_transitions", str(exc),
                {"tracks": len(neues_result.tracks)},
            )
            self._finish_run(
                RunState.ERROR,
                f"Fehler bei der Übergangsplanung: {str(exc)}",
            )
            return

        from hpg_core.saved_set import missing_source_paths
        missing = missing_source_paths(neues_result)
        if getattr(source_worker, "selection_length", 0):
            # „Alle“ und reines Umsortieren zählen nicht als neue Liste.
            timestamp = time.time_ns()
            self._last_generated_ids = [track.track_id for track in neues_result.tracks]
            if not hasattr(self, "_generated_track_times"):
                self._generated_track_times = {}
            self._generated_track_times.update(dict.fromkeys(self._last_generated_ids, timestamp))

        transition_history_path = getattr(source_worker, "transition_history_path", None)
        rotation_warning = ""
        if isinstance(transition_history_path, Path):
            try:
                from hpg_core.playlist_selection import record_generated_transitions

                record_generated_transitions(transition_history_path, neues_result)
            except (OSError, ValueError, TimeoutError) as exc:
                rotation_warning = f" Übergänge konnten nicht für die Rotation gespeichert werden: {exc}"

        self.library_panel.progress_widget.set_step_status(3, "completed")
        if source_worker is self._hearing_refresh_worker and source_worker is not None:
            self._hearing_refresh_worker = None
            self.analytics_panel.hearing_status.setText("Gewichte gespeichert; Playlist und Kandidaten-Ranking mit neuem Scoring-Kontext berechnet und angezeigt. Kein Nachweis musikalischer Verbesserung.")
        self.library_panel.progress_widget.set_progress(100)
        self.status_bar.set_progress(100)

        # 4. Toolbar & Status aktualisieren
        overall = self.quality_metrics.get("overall_score", 0)
        self._set_export_enabled(not missing)
        mode = getattr(neues_result, "mode", None) or (
            self._run_settings or {}
        ).get("strategy", self.current_playlist_mode)
        selection_report = self._playlist_selection_report
        selection_info = ""
        if selection_report is not None:
            selection_info = (
                f" | Auswahl {selection_report.selected}/{selection_report.eligible} "
                f"(Ziel {selection_report.requested})"
            )
        self.toolbar.set_info(f"{len(self.playlist)} Titel | {mode}{selection_info}")
        audio_verified = bool(getattr(source_worker, "verify_audio", False))
        audio_evidence = getattr(source_worker, "audio_evidence", None) or {}
        fully_confirmed = bool(audio_verified and audio_evidence.get("fully_confirmed"))
        no_transition = audio_verified and len(self.playlist) < 2
        collection_confirmed = bool(
            audio_verified and (self._run_settings or {}).get("collection_set_length")
            and audio_evidence.get("technically_confirmed", False))
        quality_label = ("Fertig, kein Übergang zu prüfen" if no_transition
                         else "Technische Audiopruefung bestanden" if fully_confirmed
                         else "Alle Übergänge technisch geprüft" if collection_confirmed
                         else "Audiogates bestanden; Harmonie/Takt/Phrasen nicht vollstaendig bestaetigt" if audio_verified
                         else "Plan erstellt (Audio nicht geprueft)")
        self.status_bar.set_status(
            f"{quality_label} - {len(self.playlist)} Titel, Planqualitaet {overall:.0%}"
        )

        self.sidebar.set_active(0)

        finalize = bool(getattr(source_worker, "finalize_run", True))
        ai_failure = getattr(source_worker, "ai_failure", "")
        if finalize:
            partial_reasons = []
            if audio_verified and not (fully_confirmed or no_transition or collection_confirmed):
                if audio_evidence:
                    partial_reasons.append(
                        f"Lokale Harmonie: {audio_evidence.get('unconfirmed_harmony_windows', 0)} Fenster nicht bestaetigt, "
                        f"{audio_evidence.get('unknown_harmony_transitions', 0)} Uebergaenge ohne Messbericht; "
                        f"Taktursprung: {audio_evidence.get('unconfirmed_barphase_transitions', 0)} Uebergaenge nicht bestaetigt; "
                        f"Phrasenperiode: {audio_evidence.get('unconfirmed_phraseperiod_transitions', len(self.playlist)-1)} Uebergaenge nicht bestaetigt; "
                        f"Phrasenursprung: {audio_evidence.get('unconfirmed_phraseorigin_transitions', len(self.playlist)-1)} Uebergaenge nicht bestaetigt; "
                        f"Quellgebundener PCM-Nachweis: {audio_evidence.get('unconfirmed_source_proof_transitions', len(self.playlist)-1)} Uebergaenge unvollstaendig"
                    )
                else:
                    partial_reasons.append("Keine vollstaendigen lokalen Audio-Messnachweise vorhanden")
            if missing:
                partial_reasons.append(f"{len(missing)} Audioquellen fehlen oder sind nicht lesbar")
            excluded_sources = getattr(source_worker, "missing_source_excluded", 0)
            if type(excluded_sources) is int and excluded_sources:
                partial_reasons.append(f"{excluded_sources} fehlende Audioquellen ausgeschlossen")
            degraded_count = self._degraded_analysis_count()
            resource_excluded_count = self._resource_limit_excluded_count()
            if degraded_count:
                partial_reasons.append(
                    f"{degraded_count} Titel wegen Audio-Decodefehler ausgeschlossen "
                    "(Details im Analyse-Log)"
                )
            if resource_excluded_count:
                partial_reasons.append(
                    f"{resource_excluded_count} Titel durch Ressourcenfilter "
                    "ausgeschlossen"
                )
            if invalid_count := self._invalid_analysis_count():
                partial_reasons.append(f"{invalid_count} Titel ohne gültiges Analyseergebnis")
            if invalid_bpm_excluded:
                partial_reasons.append(
                    f"{invalid_bpm_excluded} Titel wegen ungültiger BPM ausgeschlossen"
                )
            if ai_failure:
                partial_reasons.append(f"KI-Anreicherung unvollstaendig: {ai_failure}")
            final_state = RunState.PARTIAL if partial_reasons else RunState.SUCCESS
            final_message = (
                quality_label + "; " + "; ".join(partial_reasons)
                if partial_reasons
                else f"{quality_label} - {len(self.playlist)} Titel, Planqualitaet {overall:.0%}"
            )
            if selection_report is not None:
                final_message += (
                    f" | Auswahl {selection_report.selected} von "
                    f"{selection_report.eligible} gültigen Titeln; Ziel "
                    f"{selection_report.requested}."
                )
            rotation_stats = getattr(source_worker, "transition_repeats", None)
            if isinstance(rotation_stats, tuple) and rotation_stats[0]:
                repeats, adjacent_repeats = rotation_stats
                final_message += (
                    f" | Bekannte Übergänge: {repeats}, davon direkt aufeinanderfolgende Paare: {adjacent_repeats}."
                )
            # Ein anderes Fenster kann während der Suche eine Liste veröffentlicht haben.
            if previous:
                from hpg_core.playlist_selection import expand_song_keys, song_key
                before = expand_song_keys(getattr(source_worker, "tracks", ()), previous)
                repeated = sum(song_key(track) in before for track in neues_result.tracks)
                if repeated:
                    rotation_warning += f" {repeated} von {len(neues_result.tracks)} Titeln waren schon in der letzten Liste."
                    if frozenset(previous) != source_worker.previous_songs:
                        rotation_warning += " Die letzte Liste hat sich während der Suche geändert."
                    else:
                        rotation_warning += " In der Suchzeit fand sich keine Liste nur aus neuen Titeln."
            if collection_confirmed:
                unconfirmed = self._unconfirmed_music(audio_evidence)
                final_message += self._unconfirmed_music_note(unconfirmed)
            warning = (self._playlist_selection_warning + rotation_warning).strip()
            if not (self._run_settings or {}).get("collection_set_length"):
                bass_info = (self._run_settings or {}).get("offbeat_summary")
                if bass_info:
                    final_message += f" | Psytrance · {bass_info}"
                if warning:
                    final_message += f" {warning}"
                self._finish_run(final_state, final_message)
                return

            if warning:
                self._run_settings.setdefault("collection_warnings", []).append(warning)

            if final_state == RunState.PARTIAL:
                self._run_settings["collection_partial"] = final_message
            if not collection_confirmed:
                self._finish_run(
                    RunState.PARTIAL,
                    final_message + " | Set nicht gespeichert: Die technische Prüfung ist nicht "
                    "für jeden Übergang belegt." + self._flush_collection_exports())
                return
            self._run_settings["collection_unconfirmed"] = (
                self._run_settings.get("collection_unconfirmed", Counter()) + unconfirmed)
            try:
                self._save_collection_set(neues_result)
            except Exception as exc:
                self._finish_run(RunState.ERROR, f"Set-Export fehlgeschlagen: {exc}")

    @staticmethod
    def _unconfirmed_music(evidence):
        """Anzahl der Stellen ohne musikalische Bestätigung je Merkmal."""
        return Counter({
            "Harmonie": evidence.get("unconfirmed_harmony_windows", 0)
            + evidence.get("unknown_harmony_transitions", 0),
            "Takt": evidence.get("unconfirmed_barphase_transitions", 0),
            "Phrasen": max(evidence.get("unconfirmed_phraseperiod_transitions", 0),
                           evidence.get("unconfirmed_phraseorigin_transitions", 0)),
            "Mixbereich": evidence.get("candidate_scope_incomplete_transitions", 0),
        })

    @staticmethod
    def _unconfirmed_music_note(unconfirmed):
        parts = [f"{name} {count}" for name, count in unconfirmed.items() if count]
        return f" Nicht musikalisch bestätigt (Stellen): {', '.join(parts)}." if parts else ""

    def _flush_collection_exports(self):
        exports, self._collection_exports = self._collection_exports, []
        warnings = [self._record_successful_playlist_export(report, tracks)
                    for report, tracks in exports]
        return "".join(f" {warning}" for warning in warnings if warning)

    def _save_collection_set(self, result):
        length = self._run_settings["collection_set_length"]
        if len(result.tracks) != length or result.path_stats.planned != length - 1:
            raise ValueError("Audiogeprüfte Sammlungsliste unvollständig")
        folder = Path.home() / "Music" / "HPG Gesamtsammlung"
        folder.mkdir(parents=True, exist_ok=True)
        pictures = Path.home() / "Pictures" / "HPG Gesamtsammlung"
        pictures.mkdir(parents=True, exist_ok=True)
        number = 1
        while True:
            suffix = "" if number == 1 else f" ({number})"
            name = f"{result.mode} - {length} Tracks{suffix}"
            image_prefix = f"{result.mode}-{length}{suffix}"
            if not (os.path.lexists(folder / (name + ".m3u8"))
                    or os.path.lexists(folder / (name + ".hpgset"))
                    or any(os.path.lexists(pictures / f"{image_prefix}-{i:03}.png")
                           for i in range(1, length + 1))):
                break
            number += 1
        tracks = list(result.tracks)
        report = M3U8Exporter().export(tracks, str(folder / (name + ".m3u8")), name)
        if report.status != "success":
            raise OSError("Playlist konnte nicht vollständig geschrieben werden")
        # Folgesets laden die Rotationshistorie erneut. Erst am Kettenende buchen.
        self._collection_exports.append((report, tracks))
        from hpg_core.saved_set import save_result
        save_result(folder / (name + ".hpgset"), result)
        self.content_stack.setCurrentWidget(self.playlist_panel)
        table = self.playlist_panel.table
        row = 0
        while row < length:
            table.scrollToItem(table.item(row, 1), QAbstractItemView.ScrollHint.PositionAtTop)
            if not self.grab().save(str(pictures / f"{image_prefix}-{row+1:03}.png")):
                raise OSError("Screenshot konnte nicht gespeichert werden")
            last = table.rowAt(table.viewport().height()-1)
            if last < 0 or last == length-1:
                break
            row = max(row+1, last)
        table.scrollToTop()
        following = {15: 30, 30: 100}.get(length)
        if following:
            self._run_settings.update(playlist_length=following, collection_set_length=following)

            def continue_collection():
                if not self._close_pending and self._collection_exports:
                    try:
                        self.on_ai_worker_finished(ai_completed=False)
                    except Exception as exc:
                        self._finish_run(RunState.ERROR, f"Folgeset konnte nicht starten: {exc}")

            QTimer.singleShot(0, continue_collection)
        else:
            partial = self._run_settings.pop("collection_partial", "")
            self._finish_run(
                RunState.PARTIAL if partial else RunState.SUCCESS,
                "Drei Sets gespeichert: 142 Übergänge technisch geprüft."
                + self._unconfirmed_music_note(self._run_settings.pop("collection_unconfirmed", {}))
                + (f" {partial}" if partial else "") + self._flush_collection_exports())

    def _cleanup_playlist_worker(self, source_worker=None):
        worker = source_worker or self.playlist_worker
        if worker is None or worker is not self.playlist_worker:
            return
        self.playlist_worker = None
        worker.deleteLater()
        self._try_finish_cancelled_run()

    def _on_rekordbox_coverage(self, coverage):
        """Meldet die aktuelle Rekordbox-Abdeckung unabhängig von Cachetreffern."""
        if not coverage.available or not coverage.degraded:
            return

        lines = [
            f"Für {coverage.degraded} von {coverage.total} Titeln liegen in Rekordbox "
            "keine eindeutigen Analysedaten vor."
        ]
        if coverage.without_analysis:
            lines.append("")
            lines.append(
                f"• {coverage.without_analysis} Titel stehen in der "
                "Sammlung, sind dort aber nicht analysiert. HPG kann diese "
                "Titel unabhängig von Rekordbox analysieren."
            )
            for name in coverage.examples_without_analysis:
                lines.append(f"    – {name}")
        if coverage.ambiguous:
            lines.append("")
            lines.append(
                f"• {coverage.ambiguous} Titel haben mehrdeutige "
                f"Rekordbox-Eintraege (mehrere Records mit widerspruechlichen "
                f"Werten). HPG verwirft solche Daten bewusst, statt zu raten."
            )
            for name in coverage.examples_ambiguous:
                lines.append(f"    – {name}")
        if coverage.not_in_collection:
            lines.append("")
            lines.append(
                f"{coverage.not_in_collection} weitere Titel haben keinen "
                f"Rekordbox-Eintrag mit identischem Pfad; ob sie unter einem "
                f"anderen Pfad vorhanden sind, ist offen."
            )

        self.status_bar.set_hint(
            f"Rekordbox: {coverage.degraded}/{coverage.total} ohne Daten",
            "\n".join(lines),
        )

    def analysis_finished(
        self, playlist, quality_metrics, source_worker=None
    ):
        """Audio-Analyse fertig — bereite KI-Veredelung vor, bevor die Playlist generiert wird."""
        if source_worker is None or source_worker is not self.worker:
            return
        if self.run_state == RunState.CANCELLED:
            return
        self._capture_hearing_analysis(playlist, source_worker)
        # Audio-Analyse fertig -> Fortschritt steht bei 80% (Rest ist KI-Anreicherung)
        self.status_bar.set_progress(80)
        self.library_panel.progress_widget.set_progress(80)

        # AUDIT-FIX T1 (2026-07-24): NUR die Ergebnis-/Fortschritts-Signale
        # trennen. deleteLater() passiert NICHT mehr hier (der Thread laeuft
        # noch), sondern in _cleanup_analysis_worker beim echten QThread.finished.
        if self.worker:
            try:
                self.worker.progress.disconnect()
                self.worker.status_update.disconnect()
                self.worker.analysis_issues.disconnect()
                self.worker.analysis_done.disconnect()
            except TypeError:
                pass

        if self.run_state == RunState.CANCELLING:
            self._try_finish_cancelled_run()
            return

        if (getattr(source_worker, "prepare_only", False) is not True
                and getattr(source_worker, "hearing_folder_only", False) is not True):
            errors = [f"{issue.message} ({issue.path})" for issue in self._analysis_issues
                      if issue.code == "scan_directory_error"]
            if errors:
                self.library_panel.progress_widget.reset_steps()
                self._finish_run(RunState.ERROR, "Sammlung unvollständig. " + " · ".join(errors))
                return

        # Leere Playlist? Fehler anzeigen.
        if not playlist:
            self.library_panel.progress_widget.reset_steps()
            degraded_count = self._degraded_analysis_count()
            resource_excluded_count = self._resource_limit_excluded_count()
            invalid_count = self._invalid_analysis_count()
            if degraded_count and not resource_excluded_count and not invalid_count:
                self._finish_run(
                    RunState.ERROR,
                    "Fehler: Alle "
                    f"{degraded_count} Titel wegen Audio-Decodefehler ausgeschlossen. "
                    "Details stehen im Analyse-Log.",
                )
            elif degraded_count or resource_excluded_count or invalid_count:
                reasons = []
                if invalid_count:
                    reasons.append(f"{invalid_count} Titel ohne gültiges Analyseergebnis")
                if degraded_count:
                    reasons.append(
                        f"{degraded_count} Titel wegen Audio-Decodefehler"
                    )
                if resource_excluded_count:
                    reasons.append(
                        f"{resource_excluded_count} Titel durch Ressourcenfilter"
                    )
                self._finish_run(
                    RunState.ERROR,
                    "Fehler: Kein Titel für die Playlist übrig; ausgeschlossen: "
                    + "; ".join(reasons)
                    + ".",
                )
            else:
                self._finish_run(RunState.ERROR, "Analyse ohne Ergebnisse. Hinweise prüfen und erneut starten.")
            return

        # Speichere die analysierten Roh-Tracks
        self.analyzed_raw_tracks = playlist

        if getattr(source_worker, "prepare_only", False) is True:
            self._previous_analysis = None
            unreadable = sum(getattr(issue, "code", None) == "scan_directory_error"
                             for issue in self._analysis_issues)
            missing = min(source_worker.scan_count, max(
                source_worker.scan_count - len(playlist), len(self._analysis_issues) - unreadable
            ))
            ready = source_worker.scan_count - missing
            self.library_panel.show_analyzed_genres(playlist)
            usability = summarize_track_usability(playlist)
            message = (f"Bibliothek: {ready}/{source_worker.scan_count} Titel bereit "
                       f"({usability.usable} nutzbar, {usability.blocked} gesperrt); "
                       f"{source_worker.cache_hits} aus Cache, "
                       f"{source_worker.new_analyses} neu, {missing} fehlend.")
            if unreadable:
                message += f" Nicht lesbare Ordner: {unreadable}. Bestand unvollständig."
            logger.info(message)
            self.library_panel.progress_widget.set_progress(100)
            self._finish_run(RunState.PARTIAL if missing or unreadable else RunState.SUCCESS, message)
            return

        pending = getattr(self, "_hearing_analysis_pending", None)
        if pending is not None and pending[1] is source_worker and pending[2] == self._run_id:
            # Hoertest-Vorbereitung braucht Audioanalyse, aber keinen optionalen
            # LLM-Lauf und keine neue Playlist. Die bestehende Playlist bleibt.
            expected = getattr(source_worker, "scan_count", None)
            complete = (
                not self._analysis_issues
                and (not isinstance(expected, int) or expected == len(playlist))
                and self._hearing_analysis_snapshot is not None
                and len(self._hearing_analysis_snapshot[1]) == len(playlist)
            )
            if complete:
                self.library_panel.progress_widget.set_progress(100)
            self._finish_run(
                RunState.SUCCESS if complete else RunState.ERROR,
                "Hörtest-Analyse abgeschlossen." if complete else "Hörtest-Analyse unvollständig; keine Vorbereitung.",
            )
            return

        ap = self.library_panel.advanced_params
        run_settings = self._run_settings or self.library_panel.get_current_settings()
        ai_enabled = run_settings["ai_enabled"]
        # Nur die Ordneranalyse liefert den Bestand für den Richtungsfilter.
        # Ctrl+R kann noch das Set eines anderen Ordners verwenden.
        if run_settings.get("folder") == self.library_panel.current_folder:
            self.library_panel.show_analyzed_genres(self.analyzed_raw_tracks)
            if run_settings.get("offbeat_mode", "off") != "off":
                self.library_panel.track_filter.set_offbeat_results(self.analyzed_raw_tracks)
                run_settings["offbeat_summary"] = getattr(source_worker, "offbeat_summary", "")

        # Ohne KI kann der Lauf sofort genau einmal final publiziert werden.
        # Mit KI bleibt der vorherige Zustand sichtbar; der neue Lauf wird erst
        # nach dem Worker-Ende als ein einziges Result erzeugt und publiziert.
        if not ai_enabled:
            self.on_ai_worker_finished(ai_completed=False)
            return

        # Optionale KI-Daten werden anschliessend als Overlay angereichert.
        self._set_run_state(RunState.AI)
        self.status_bar.show_progress()
        self.library_panel.progress_widget.set_progress(80)
        self.status_bar.set_progress(80)
        provider = run_settings.get("ai_provider") or ap.detected_provider or (
            "LM Studio" if ap.lmstudio_radio.isChecked() else "Ollama"
        )
        model = run_settings["ai_model"]
        base_url = run_settings["ai_base_url"]

        # Der AI-Worker analysiert alle rohen, importierten Tracks, um deren Moods/Subgenres einzusammeln!
        self.ai_worker = AIAnalysisWorker(
            self.analyzed_raw_tracks, provider=provider, model=model, base_url=base_url,
            cache_policy=getattr(source_worker, "cache_policy", "reuse"),
        )

        # Phase 5: AI MOODS in Arbeit
        self.library_panel.progress_widget.set_step_status(4, "working")

        current_ai_worker = self.ai_worker
        self.ai_worker.ai_finished.connect(
            lambda path, data, worker=current_ai_worker: self.on_ai_finished(
                path, data, worker
            )
        )
        self.ai_worker.progress.connect(
            lambda current, total, worker=current_ai_worker:
            self._on_ai_progress(current, total, worker)
        )
        # AUDIT-FIX N6/T10 (2026-07-26): Source-Guard wie bei den anderen
        # Slots — ein verwaister (bereits abgeloester) AI-Worker darf die
        # Statuszeile nicht mehr ueberschreiben.
        self.ai_worker.failed.connect(
            lambda message, worker=current_ai_worker: (
                self.status_bar.set_status(message)
                if worker is self.ai_worker
                else None
            )
        )
        self.ai_worker.finished.connect(
            lambda worker=current_ai_worker: self.on_ai_worker_finished(worker)
        )
        error = self._worker_start_error(current_ai_worker)
        if error is not None:
            current_ai_worker.failure_reason = str(error) or type(error).__name__
            self.on_ai_worker_finished(current_ai_worker, ai_completed=False)

    def _berechne_uebergaenge(self, bpm_tolerance, scoring_context, *, playlist=None):
        """Metriken, Quality und Empfehlungen ohne partiellen Modell-Commit."""
        # Lokaler Import wie in analysis_finished: Tests patchen hpg_core.playlist.*
        from hpg_core.playlist import (
            calculate_playlist_quality,
            compute_adjacent_transition_metrics,
            compute_transition_recommendations,
        )

        ziel_playlist = self.playlist if playlist is None else playlist
        transition_metrics = compute_adjacent_transition_metrics(
            ziel_playlist, bpm_tolerance, scoring_context
        )
        quality_metrics = calculate_playlist_quality(
            ziel_playlist,
            bpm_tolerance,
            scoring_context,
            transition_metrics=transition_metrics,
        )
        transition_plan = compute_transition_recommendations(
            ziel_playlist,
            bpm_tolerance,
            scoring_context=scoring_context,
            transition_metrics=transition_metrics,
        )
        return transition_metrics, quality_metrics, transition_plan


    def _on_render_reserve_ready(self, payload):
        # Alte/abgebrochene Worker-Ergebnisse dürfen den GUI-Thread nicht mit
        # einer Tuple-Form aus einer vorherigen Generation zum Absturz bringen.
        if not isinstance(payload, (tuple, list)) or len(payload) not in (5, 6):
            return
        base, selected, peaks, duration, pending = payload[:5]
        expected_signature = payload[5] if len(payload) == 6 else None
        if self._close_pending:
            self.mix_tips_panel._preview_batch_active = False
            return
        if self.current_generation_result is not base:
            return  # Eine neue Analyse/Reihenfolge macht diesen Render veraltet.
        index = selected.boundary_index
        original = panel = self.mix_tips_panel
        try:
            if expected_signature is None or panel._preview_source_signature(index) != expected_signature:
                raise ValueError("Trackquelle hat sich nach dem Rendern geändert; bitte erneut rendern.")
            if selected.playlist is not base:
                from dataclasses import replace
                old_cache = dict(panel._ram_preview_cache)
                old_sources = dict(panel._ram_preview_sources)
                _publish_set_edit(self, selected.playlist, preview=(selected, expected_signature))
                panel = self.mix_tips_panel
                if panel is not original:
                    panel._preview_batch_active = True
                    panel._preview_batch_cancelled = False
                    panel._preview_batch_successes = original._preview_batch_successes
                    panel._preview_batch_failures = original._preview_batch_failures
                for old_index, cached in old_cache.items():
                    recommendation = panel._preview_transitions.get(old_index)
                    if recommendation is None or recommendation.plan is None:
                        continue
                    spec = TransitionClipSpec.from_plan(
                        recommendation.plan, recommendation.from_track, recommendation.to_track)
                    signature = panel._preview_source_signature(old_index)
                    # Eine gewarnte Wahl wurde ohne strenge Prüfung gerendert, der Mixpunkt ist derselbe.
                    spec = replace(spec, strict_beat_sync=cached[3].strict_beat_sync)
                    if (spec == cached[3] and signature is not None
                            and old_sources.get(old_index) == signature):
                        panel._ram_preview_cache[old_index] = cached
                        panel._ram_preview_sources[old_index] = signature
                if panel._preview_source_signature(index) != expected_signature:
                    raise ValueError("Trackquelle hat sich nach dem Rendern geändert; bitte erneut rendern.")
            else:
                records = dict(panel._rejected_candidate_sources)
                _note_preview(records, base, selected, expected_signature)
                if records != panel._rejected_candidate_sources:
                    panel.set_rejections(records)
            panel._show_ram_preview(
                index, selected.audio, peaks, duration, selected.spec,
                source_signature=expected_signature,
                diagnostic_summary=getattr(selected, 'diagnostic_summary', None))
        except Exception as error:
            panel._on_clip_error(index, str(error))
            for queued in pending:
                panel._on_clip_error(queued, "Vorschau abgebrochen")
        else:
            if panel is not original:
                panel._preview_batch_successes += 1
            for queued in pending:
                panel._request_preview(queued)
        if panel is not original and not panel._render_workers and not panel._preview_queue:
            panel._preview_batch_active = False
            panel.preview_state_changed.emit(False)

    @staticmethod
    def _tuple_key(value):
        if isinstance(value, (list, tuple)):
            return tuple(MainWindow._tuple_key(item) for item in value)
        return value

    def _filtered_library(self, settings):
        tracks = self.analyzed_raw_tracks
        if settings.get("collection_set_length"):
            tracks = filter_tracks(tracks, genres=(TECHNO_WORLD,))
        candidates = filter_tracks(
            tracks, genres=settings.get("genre_filter", ()),
            bpm_values=settings.get("bpm_values", ()),
            bpm_range=settings.get("bpm_range"),
        )
        return offbeat.selection(candidates, settings.get("offbeat_mode", "off"))

    def _can_replace_marked_tracks(self):
        return (bool(self.playlist) and self.current_generation_result is not None
                and not self._close_pending and not self._run_is_active())

    def _sync_replace_button(self):
        self.playlist_panel.replace_button.setEnabled(self._can_replace_marked_tracks())

    def _replace_marked_tracks(self):
        if not self._can_replace_marked_tracks():
            return
        table = self.playlist_panel.table
        positions = tuple(sorted(i.row() for i in table.selectionModel().selectedRows()))
        if not positions or len(positions) >= len(self.playlist):
            self.status_bar.set_status("Markiere einzelne Zeilen mit Strg oder einen Bereich mit Umschalt.")
            return
        self._on_transition_repair_requested(positions, "positions")

    def _on_transition_repair_requested(self, index: int | tuple[int, ...], action: str) -> None:
        from hpg_core.ui.transition_repair import TransitionRepairDialog

        base = self.current_generation_result
        if self._close_pending or self._run_is_active() or base is None:
            return
        # Audiopruefung gilt, wenn das aktuelle Set so erzeugt wurde oder die Box jetzt aktiv ist.
        library = self._repair_library
        if library is None:
            library = tuple(self._filtered_library(self._run_settings or {}))
        if action in {"positions", "insert", "replace"} and self._replacement_from_cache:
            library = None
        try:
            previous = self._songs_before(base.tracks) if action != "reorder" else frozenset()
        except (OSError, ValueError) as exc:
            self.status_bar.set_status(f"Keine Änderung möglich. Letzte Titelliste nicht lesbar. {exc}")
            return
        dialog = TransitionRepairDialog(base, index, action, library, self,
                                        verify_audio=action == "positions" or self._requires_audio_verification())
        if action != "reorder":
            dialog.worker.excluded = frozenset(self._replacement_excluded)
            if self._replacement_from_cache:
                from hpg_core.playlist_selection import song_key
                dialog.worker.excluded |= frozenset(song_key(track) for track in base.tracks)
            dialog.worker.previous = previous
            dialog.worker.transition_history = self._transition_history()
        self._candidate_check_paused = True
        self._stop_candidate_check()
        try:
            dialog.worker.start()
            if (dialog.exec() == QDialog.DialogCode.Accepted
                    and self.current_generation_result is base and not self._close_pending
                    and not self._run_is_active()
                    and dialog.worker.proposal is not None):
                try:
                    warning = ""
                    if action == "positions" or dialog.worker.verify_audio:
                        from hpg_core.verified_playlist import _assert_current_observations
                        _assert_current_observations(dialog.worker.proposal, dialog.worker.proofs)
                        warning = self._note_failed_checks(dialog.worker.proposal, dialog.worker.proofs)
                    _publish_set_edit(self, dialog.worker.proposal)
                    if not self._ranking_stale:
                        from hpg_core.saved_set import missing_source_paths
                        self._set_export_enabled(not missing_source_paths(dialog.worker.proposal))
                    self._playlist_selection_warning = ""
                    self._remember_songs(dialog.worker.proposal.tracks, replacing=base.tracks)
                    self.analyzed_raw_tracks = merge_track_pool(
                        self.analyzed_raw_tracks, base.tracks, dialog.worker.proposal.tracks)
                    if self._repair_library is not None:
                        self._repair_library = tuple(merge_track_pool(
                            self._repair_library, base.tracks, dialog.worker.proposal.tracks))
                    self._replacement_excluded.update(dialog.worker.removed)
                    self._count_new_transitions(dialog.worker.proposal, base.tracks)
                except Exception as error:
                    QMessageBox.warning(self, "Vorschlag konnte nicht übernommen werden", str(error))
                else:
                    if dialog.worker.verify_audio:
                        message = (
                            "Vorschlag uebernommen; betroffene Audiogates geprueft. "
                            "Vollstaendige Harmonie-/Taktpruefung des Sets nicht nachgewiesen.")
                    else:
                        message = "Vorschlag uebernommen (Plan, Audio nicht geprueft)."
                    self.status_bar.set_status(message + warning + self._playlist_selection_warning)
        finally:
            if dialog.worker.isRunning():
                dialog.worker.requestInterruption()
                dialog.worker.wait()
            dialog.deleteLater()
            self._candidate_check_paused = False
            self._sync_candidate_check()

    def _requires_audio_verification(self):
        return (self.library_panel.verify_audio_box.isChecked()
                or bool((self._published_settings or self._run_settings or {}).get("verify_audio")))

    def _start_verified_playlist_edit(self, base, ordered_ids, choices, commit, selection=None):
        previous_state = self.run_state
        worker = VerifiedPlaylistEditWorker(
            base, ordered_ids, choices, selection, self,
            rejected_timings=self.mix_tips_panel._blocked_timings())
        self._verified_edit_worker = worker
        worker.finished.connect(
            lambda: self._finish_verified_playlist_edit(worker, previous_state, commit)
        )
        self._set_run_state(RunState.PLAYLIST)
        self.toolbar.set_generate_enabled(False)
        self.status_bar.show_progress()
        self.status_bar.set_status("Audioprüfung der gewünschten Änderung läuft …")
        error = self._worker_start_error(worker)
        if error is not None:
            worker.error = str(error) or type(error).__name__
            self._finish_verified_playlist_edit(worker, previous_state, commit)

    @staticmethod
    def _check_delivered_audio(result, worker):
        # Zwischen dem letzten Render und der Zustellung im GUI-Thread
        # kann selbst eine weiterhin lesbare Quelldatei ersetzt worden sein.
        observations = getattr(worker, "audio_diagnostics", None)
        if observations:
            from hpg_core.verified_playlist import _assert_current_observations
            _assert_current_observations(result, observations)

    def _finish_verified_playlist_edit(self, worker, previous_state, commit):
        if worker is not self._verified_edit_worker:
            return
        self._verified_edit_worker = None
        worker.deleteLater()
        if self._close_pending:
            return
        if self.run_state == RunState.CANCELLING:
            self._finish_run(previous_state, "Audioprüfung abgebrochen. Bisheriges Set bleibt erhalten.")
            return
        if self.run_state != RunState.PLAYLIST:
            return
        if self.current_generation_result is not worker.base:
            self._finish_run(previous_state, "Audioprüfung verworfen. Das Set wurde zwischenzeitlich geändert.")
            return
        if worker.result is None:
            get_error_reporter().log_error("verified_playlist_edit", worker.error, {})
            self._finish_run(previous_state, f"Audioprüfung fehlgeschlagen: {worker.error}")
            return
        try:
            self._check_delivered_audio(worker.result, worker)
            warning = self._note_failed_checks(worker.result, getattr(worker, "audio_diagnostics", None) or ())
            status = commit(worker.result)
        except Exception as error:
            get_error_reporter().log_error("verified_playlist_edit", str(error), {})
            self._finish_run(previous_state, f"Übernahme fehlgeschlagen: {error}")
            return
        evidence = getattr(worker, "audio_evidence", None) or {}
        published = self.current_generation_result
        committed = published is not None and published is not worker.base
        if committed and self._export_blocked and not self._ranking_stale:
            from hpg_core.saved_set import missing_source_paths
            self._set_export_enabled(not missing_source_paths(published))
        # Eine abgelehnte Wahl ändert das Set nicht und meldet nur den Grund.
        if committed and warning:
            self._finish_run(RunState.PARTIAL, status + warning)
        elif committed and not evidence.get("fully_confirmed"):
            status += (" | Nur technische Audiogates bestaetigt; "
                       "Harmonie/Takt/Phrasen nicht vollstaendig bestaetigt.")
            self._finish_run(RunState.PARTIAL, status)
        else:
            self._finish_run(previous_state, status)

    def _note_failed_checks(self, result, observations):
        """Merkt trotz Audioprüfung übernommene Mixpunkte für die Anzeige und nennt sie."""
        from hpg_core.playlist import _candidate_timing
        from hpg_core.render_selection import add_rejections, plain_reason
        notes, records = [], dict(self.mix_tips_panel._rejected_candidate_sources)
        for edge, evidence in zip(result.boundaries, observations):
            if not evidence:
                continue  # Dieser Übergang wurde nicht neu geprüft.
            reason, timing = evidence.get("rejection"), _candidate_timing(edge.selected)
            if reason is not None:
                notes.append(f"Übergang {edge.index + 1}→{edge.index + 2}: {plain_reason(reason)}")
            sources = evidence.get("source_state_before")
            if sources and None not in sources:
                add_rejections(records, _edge_pair(edge), sources,
                               {timing: reason} if reason is not None else {}, timing if reason is None else None)
        self.mix_tips_panel.set_rejections(records)
        return f" | ⚠ Achtung, {'; '.join(notes)}. Bitte selbst anhören." if notes else ""

    def _on_candidate_chosen(self, index: int, candidate_key) -> None:
        """Klick in der Kandidatentabelle: Wahl je Paar merken, Uebergaenge neu
        berechnen und verteilen (Preview, Timeline, Export folgen)."""
        if self._close_pending or self._run_is_active():
            self.status_bar.set_status(
                "Kandidatenwahl ist während eines laufenden Vorgangs gesperrt."
            )
            return
        if self.current_generation_result is not None:
            return self._on_result_candidate_chosen(index, candidate_key)

        # Kompatibilitaet fuer isolierte Altaufrufer ohne GenerationResult.
        try:
            rang = int(candidate_key)
        except (TypeError, ValueError):
            return
        recs = list(self.playlist_panel.transition_recommendations or [])
        rec = recommendations_by_index(recs).get(index)
        if rec is None:
            return
        kandidat = next((k for k in (getattr(rec, "kandidaten", []) or []) if int(k.get("rang", 0)) == int(rang)), None)
        if kandidat is None:
            return
        pfad_a, pfad_b = rec.from_track.filePath, rec.to_track.filePath
        def persist():
            return candidate_choices.merke(
                pfad_a, pfad_b,
                t_out=float(kandidat["t_out"]), t_in=float(kandidat["t_in"]),
                blend_bars=int(kandidat["blend_bars"]),
                bpm_a=float(rec.from_track.bpm),
                bpm_b=float(rec.to_track.bpm),
                overlap_sec=float(kandidat["overlap_sec"]),
            )

        def publish():
            _, neue_quality, plan = self._berechne_uebergaenge(
                self.playlist_panel.bpm_tolerance,
                deepcopy(self.playlist_panel.scoring_context),
            )
            self._verteile_uebergaenge(
                plan,
                self.playlist_panel.bpm_tolerance,
                deepcopy(self.playlist_panel.scoring_context),
                quality_metrics=neue_quality,
            )

        status = self._persist_candidate_choice(pfad_a, pfad_b, persist, publish)
        if status is not None:
            self.status_bar.set_status(status)
            return
        self.mix_tips_panel.verwerfe_preview(index)
        paar_index = int(getattr(rec, "index", index))
        self.status_bar.set_status(
            f"Kandidat Rang {rang} fuer Uebergang {paar_index + 1}\u2192{paar_index + 2} gewaehlt — "
            "Vorschau, Zeitlinie und Export folgen."
        )

    def _on_result_candidate_chosen(self, index: int, candidate_key) -> None:
        """Übernimmt die Kandidatenwahl möglichst mit den bisherigen Nachbarplänen."""
        from hpg_core.playlist import rebuild_result_for_order

        altes_result = self.current_generation_result
        boundary = next(
            (item for item in altes_result.boundaries if item.index == int(index)),
            None,
        )
        if boundary is None:
            return
        normalized_key = self._tuple_key(candidate_key)
        kandidat = next(
            (item for item in boundary.snapshots if item.key == normalized_key),
            None,
        )
        if kandidat is None:
            return
        occurrence_by_id = {
            occurrence.occurrence_id: occurrence
            for occurrence in altes_result.occurrences
        }
        from_track = occurrence_by_id[boundary.from_occurrence_id].track
        to_track = occurrence_by_id[boundary.to_occurrence_id].track
        pfad_a, pfad_b = from_track.filePath, to_track.filePath
        ordered_ids = tuple(
            occurrence.occurrence_id for occurrence in altes_result.occurrences
        )
        choice_snapshot = altes_result.candidate_choice_snapshot_dict()
        choice = {
            "t_out": kandidat.t_out,
            "t_in": kandidat.t_in,
            "blend_bars": kandidat.blend_bars,
            "bpm_a": float(from_track.bpm),
            "bpm_b": float(to_track.bpm),
            "overlap_sec": kandidat.overlap_sec,
        }
        choice_snapshot[candidate_choices.schluessel(pfad_a, pfad_b)] = {
            **choice, "version": candidate_choices._AUDIT_VERSION,
        }
        self.mix_tips_panel.restore_candidate_selection(index, boundary.selected)
        if self._requires_audio_verification():
            self._start_verified_playlist_edit(
                altes_result, ordered_ids, choice_snapshot,
                lambda result: self._commit_result_candidate_choice(
                    index, kandidat.rang, pfad_a, pfad_b, choice, lambda: result
                ),
                selection=(index, kandidat),
            )
            return
        def build():
            # Eine spielbare Kurzreserve kann außerhalb der normalen Auswahlliste liegen.
            blocked = self.mix_tips_panel._blocked_timings()
            result = rebuild_result_for_order(
                altes_result, ordered_ids, choice_snapshot=choice_snapshot,
                fixed_candidate=(index, kandidat), reserve_index=index, rejected_timings=blocked,
            )
            # fixed_candidate lässt an der gewählten Kante nur diesen Kandidaten zu.
            if result.path_stats.planned == len(result.boundaries):
                return result
            return rebuild_result_for_order(
                altes_result, ordered_ids, choice_snapshot=choice_snapshot,
                fixed_candidate=(index, kandidat), rejected_timings=blocked,
            )

        status = self._commit_result_candidate_choice(
            index, kandidat.rang, pfad_a, pfad_b, choice, build,
        )
        self.status_bar.set_status(status)

    def _commit_result_candidate_choice(self, index, rank, pfad_a, pfad_b, choice, build):
        try:
            result = build()
            boundary = result.boundaries[index]
            selected = boundary.selected
            plan = boundary.recommendation.plan
            times = (choice["t_out"], choice["t_in"])
            if (selected is None or plan is None
                    or result.path_stats.planned < self.current_generation_result.path_stats.planned
                    or (plan.mix_out_a, plan.mix_in_b) != times
                    or (selected.t_out, selected.t_in) != times
                    or selected.blend_bars != choice["blend_bars"]):
                return ("Wahl nicht übernommen. Die gewünschten Mixzeiten oder die "
                        "Taktlänge passen nicht in die Übergangskette.")
        except Exception as exc:
            get_error_reporter().log_error(
                "candidate_choice", str(exc), {"from": pfad_a, "to": pfad_b}
            )
            return f"Wahl nicht übernommen. Übergangsplan konnte nicht erstellt werden: {exc}"
        status = self._persist_candidate_choice(
            pfad_a, pfad_b,
            lambda: candidate_choices.merke(pfad_a, pfad_b, **choice),
            lambda: _publish_set_edit(self, result),
        )
        if status is not None:
            return status
        self.mix_tips_panel.verwerfe_preview(index)
        return (
            f"Kandidat Rang {rank} fuer Uebergang "
            f"{index + 1}\u2192{index + 2} gewaehlt — Vorschau, Zeitlinie und Export folgen."
        )

    @staticmethod
    def _persist_candidate_choice(pfad_a, pfad_b, persist, publish):
        rollback_state = None
        persistiert = False
        try:
            rollback_state = persist()
            persistiert = True
            publish()
        except Exception as exc:
            rollback_fehler = None
            if persistiert:
                try:
                    candidate_choices.stelle_wieder_her(rollback_state)
                except Exception as rollback_exc:
                    rollback_fehler = rollback_exc
                    get_error_reporter().log_error(
                        "candidate_choice_rollback",
                        str(rollback_exc),
                        {"from": pfad_a, "to": pfad_b},
                    )
            get_error_reporter().log_error(
                "candidate_choice", str(exc), {"from": pfad_a, "to": pfad_b}
            )
            if not persistiert:
                status = (
                    "Speichern der Kandidatenwahl fehlgeschlagen; bestehender "
                    f"Stand bleibt unveraendert: {exc}"
                )
            elif rollback_fehler is None:
                status = (
                    "Kandidatenwahl fehlgeschlagen; vorheriger gespeicherter "
                    f"Stand wurde wiederhergestellt: {exc}"
                )
            else:
                status = (
                    "Kandidatenwahl und Rollback fehlgeschlagen; gespeicherte Wahl "
                    f"bitte pruefen: {rollback_fehler}"
                )
            return status
        return None

    def _on_playlist_reorder_failed(self, message):
        """Meldet auch einen fehlgeschlagenen Tabellen-Rollback wahrheitsgetreu."""
        if self.playlist_panel._reorder_rollback_failed:
            self.status_bar.set_status(
                "Umsortieren und Wiederherstellung der Tabelle fehlgeschlagen; "
                f"Ansicht bitte neu aufbauen: {message}"
            )
            return
        self.status_bar.set_status(
            f"Umsortieren fehlgeschlagen; alte Reihenfolge wiederhergestellt: {message}"
        )

    def _on_playlist_reordered(self, alter_zustand=None):
        """Aktualisiert alle Reorder-Views atomar oder stellt den Vorzustand her."""
        if self._close_pending or self._run_is_active():
            self.status_bar.set_status(
                "Umsortieren ist waehrend eines laufenden Vorgangs gesperrt."
            )
            return
        if self.current_generation_result is not None and isinstance(
            alter_zustand, tuple
        ) and all(
            isinstance(item, tuple) and len(item) == 2
            for item in alter_zustand
        ):
            from hpg_core.playlist import rebuild_result_for_order

            altes_result = self.current_generation_result
            # Verschieben ändert keine Mitgliedschaft. Ein gemischtes Altset
            # würde daher auch in der neuen Reihenfolge gemischt bleiben.
            if mixed := mixed_worlds(altes_result.tracks):
                self.status_bar.set_status(mixed_message(mixed))
                return
            if self._requires_audio_verification():
                def commit(result):
                    _publish_set_edit(self, result)
                    return "Playlist umsortiert und am Ton geprüft."

                self._start_verified_playlist_edit(
                    altes_result, alter_zustand,
                    altes_result.candidate_choice_snapshot_dict(), commit,
                )
                return
            try:
                neues_result = rebuild_result_for_order(
                    altes_result,
                    alter_zustand,
                    choice_snapshot=altes_result.candidate_choice_snapshot_dict(),
                    rejected_timings=self.mix_tips_panel._blocked_timings(),
                )
                _publish_set_edit(self, neues_result)
            except Exception as exc:
                get_error_reporter().log_error(
                    "playlist_reorder_views",
                    str(exc),
                    {"tracks": len(altes_result.tracks)},
                )
                self.status_bar.set_status(
                    "Umsortieren fehlgeschlagen; der unveraenderte Result-Zustand "
                    f"bleibt sichtbar: {exc}"
                )
                return
            from hpg_core.verified_playlist import weak_transition_count

            schwach = weak_transition_count(neues_result)
            self.status_bar.set_status(
                "Playlist umsortiert; Mixpunkte, Vorschau, Zeitlinie und Export "
                "wurden aus demselben Result aktualisiert."
                + (
                    f" Warnung: {schwach} Übergänge sind ungeplant oder zu schwach."
                    if schwach else ""
                )
            )
            return

        if not isinstance(alter_zustand, LegacyReorderRequest):
            return
        neue_playlist = list(alter_zustand.playlist)
        neue_quality = dict(alter_zustand.quality_metrics)
        neue_plaene = list(alter_zustand.transition_recommendations)
        try:
            self._verteile_uebergaenge(
                neue_plaene,
                alter_zustand.bpm_tolerance,
                deepcopy(alter_zustand.scoring_context),
                playlist=neue_playlist,
                quality_metrics=neue_quality,
            )
        except Exception as exc:
            get_error_reporter().log_error(
                "playlist_reorder_views", str(exc), {"tracks": len(neue_playlist)}
            )
            self.status_bar.set_status(
                "Umsortieren fehlgeschlagen; der unveraenderte Ansichtszustand "
                f"bleibt sichtbar: {exc}"
            )
            return

    def _confirm_derived_export(self, path):
        """Der Speicherdialog bestaetigt nur den dort gewaehlten Dateinamen."""
        if not os.path.lexists(path):
            return True
        return QMessageBox.question(
            self, "Datei ersetzen?",
            f"Die Datei existiert bereits:\n{path}\n\nDatei ersetzen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def export_playlist(self):
        """Playlist exportieren — M3U8 oder Rekordbox XML."""
        if self._run_is_active() or self._export_blocked:
            return
        if not self.playlist:
            QMessageBox.warning(
                self,
                "Keine Playlist",
                "Noch keine Playlist zum Exportieren. Zuerst Musik analysieren.",
            )
            return

        if self.current_generation_result is not None:
            from hpg_core.saved_set import missing_source_paths
            missing = missing_source_paths(self.current_generation_result)
            if missing:
                QMessageBox.warning(self, "Quelldateien fehlen",
                                    f"{len(missing)} Quellen fehlen oder sind nicht lesbar. Export abgebrochen.")
                return
        snapshot = self._export_snapshot()
        file_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Playlist exportieren",
            f"HPG_Playlist_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            "M3U8 Playlist (*.m3u8);;Rekordbox XML (*.xml);;Alle Dateien (*.*)",
        )

        if not file_path:
            return

        try:
            file_lower = file_path.lower()
            if selected_filter.startswith("Rekordbox") or file_lower.endswith(".xml"):
                # AUDIT-FIX F2 (2026-07-24): fehlende .xml-Endung ergaenzen —
                # ohne Endung ist die Datei fuer Rekordbox' XML-Import unsichtbar.
                if not file_lower.endswith(".xml"):
                    file_path += ".xml"
                    if not self._confirm_derived_export(file_path):
                        return
                self._export_rekordbox_xml(file_path, snapshot)
            else:
                if not file_lower.endswith(".m3u8"):
                    file_path += ".m3u8"
                    if not self._confirm_derived_export(file_path):
                        return
                self._export_m3u8(file_path, snapshot)
        except Exception as e:
            QMessageBox.critical(
                self,
                "Exportfehler",
                f"Playlist konnte nicht exportiert werden:\n{str(e)}",
            )

    def _playlist_history_file(self) -> Path:
        override = os.environ.get("HPG_PLAYLIST_HISTORY_FILE")
        if override:
            return Path(override)
        app_data = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppDataLocation
        )
        if not app_data:
            raise OSError("AppData-Verzeichnis ist nicht verfuegbar")
        return Path(app_data) / "playlist_export_history.json"

    def _last_songs_file(self) -> Path:
        return self._playlist_history_file().with_name("playlist_last_songs.json")

    def _remember_songs(self, tracks, replacing=None, *, locked_previous=None) -> None:
        """Merkt die aktuelle Liste, damit die nächste neue Titel bekommt.

        Nach einem Austausch (``replacing``) zählen auch die entfernten Titel weiter
        als bekannt. Ein geladenes Set ist keine zuletzt erzeugte Liste.
        """
        if replacing is not None and (self._replacement_from_cache or self._published_all_tracks):
            return
        from hpg_core.playlist_selection import record_last_songs
        try:
            record_last_songs(self._last_songs_file(), tracks, replacing=replacing,
                              before=locked_previous,
                              _lock_held=locked_previous is not None)
        except (OSError, ValueError, TimeoutError) as exc:
            self._playlist_selection_warning += (
                f" Titelliste nicht gespeichert, die nächste Liste kann Titel wiederholen: {exc}"
            )

    def _songs_before(self, tracks) -> frozenset:
        """Songs der Liste vor dieser. Leer bei geladenen Sets, dort gibt es keine."""
        if self._replacement_from_cache or self._published_all_tracks:
            return frozenset()
        from hpg_core.playlist_selection import load_song_history, song_key
        current, before = load_song_history(self._last_songs_file())
        if {song_key(track) for track in tracks} <= set(current):
            return frozenset(before)
        return frozenset()

    def _transition_history_file(self) -> Path:
        return self._playlist_history_file().with_name("playlist_transition_history.json")

    def _transition_history(self) -> dict:
        from hpg_core.playlist_selection import load_transition_history
        try:
            return load_transition_history(self._transition_history_file())
        except (OSError, ValueError) as exc:
            logger.warning("Übergangsrotation nicht lesbar: %s", exc)
            return {}

    def _count_new_transitions(self, result, before) -> None:
        """Zählt nach einer Reparatur nur die neuen Paarungen."""
        from hpg_core.playlist_selection import record_generated_transitions
        try:
            record_generated_transitions(self._transition_history_file(), result, unchanged=before)
        except (OSError, ValueError, TimeoutError) as exc:
            warning = f"Neue Übergänge nicht für die Rotation gespeichert: {exc}"
            logger.warning("%s", warning)
            self._playlist_selection_warning += " " + warning

    def _record_successful_playlist_export(self, report, tracks=None) -> str:
        if getattr(report, "status", None) != "success":
            return ""
        try:
            from hpg_core.playlist_selection import record_successful_export
            record_successful_export(self._playlist_history_file(), self.playlist if tracks is None else tracks)
        except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning(
                "Playlist exportiert, Rotationshistorie nicht aktualisiert: %s", exc
            )
            return f"Export erfolgreich; Rotationshistorie nicht aktualisiert: {exc}"
        return ""

    def _export_playlist_name(self) -> str:
        result = self.current_generation_result
        mode = result.mode if result is not None else self.current_playlist_mode
        return f"HPG - {mode}"

    def _export_snapshot(self):
        return (list(self.playlist), self._export_playlist_name(), self.current_generation_result,
                list(self.playlist_panel.transition_recommendations))

    def _export_m3u8(self, file_path: str, snapshot=None):
        try:
            tracks, name, result, _ = snapshot or self._export_snapshot()
            exporter = M3U8Exporter()
            report = exporter.export(tracks, file_path, name)
            set_warning = ""
            if report.status == "success" and result is not None:
                from hpg_core.saved_set import save_result
                try:
                    set_path = Path(file_path).with_suffix(".hpgset")
                    if self._confirm_derived_export(set_path):
                        save_result(set_path, result)
                    else:
                        set_warning = f"Vorhandenes HPG-Set beibehalten: {set_path}"
                except (OSError, TypeError, ValueError) as exc:
                    # Die M3U8 liegt bereits auf der Platte; nur das Zusatzset fehlt.
                    logging.getLogger(__name__).warning("HPG-Set nicht gespeichert: %s", exc)
                    set_warning = f"HPG-Set (.hpgset) nicht gespeichert: {exc}"
            history_warning = self._record_successful_playlist_export(report, tracks)

            message = (
                f"M3U8-Playlist exportiert!\n\n"
                f"Speicherort: {file_path}\n"
                f"Titel: {report.tracks_written}\n"
                f"Kompatibel mit Rekordbox, Serato und Traktor."
            )
            if history_warning:
                message += f"\n\n{history_warning}"
            if set_warning:
                message += f"\n\n{set_warning}"
            if report.status == "partial" or set_warning:
                QMessageBox.warning(
                    self,
                    "Export teilweise abgeschlossen",
                    "\n\n".join([message, *(["\n".join(report.errors)] if report.errors else [])]),
                )
            else:
                QMessageBox.information(self, "Export abgeschlossen", message)
        except Exception as e:
            raise Exception(f"M3U8-Export fehlgeschlagen: {e}")

    def _export_rekordbox_xml(self, file_path: str, snapshot=None):
        try:
            snapshot = snapshot or self._export_snapshot()
            tracks, name, _, transitions = snapshot
            exporter = RekordboxXMLExporter()
            report = exporter.export(
                tracks, file_path, name, transitions=transitions,
            )
            history_warning = self._record_successful_playlist_export(report, tracks)

            message = (
                f"Speicherort: {file_path}\nTitel: {report.tracks_written}\n"
                f"Cues: {report.cues_written}\nBeatgrids: {report.beatgrids_written}"
            )
            if history_warning:
                message += f"\n\n{history_warning}"
            if report.status == "partial":
                QMessageBox.warning(
                    self,
                    "Export teilweise abgeschlossen",
                    message + "\n\n" + "\n".join(report.errors),
                )
            else:
                QMessageBox.information(self, "Export abgeschlossen", message)
        except ImportError:
            QMessageBox.critical(
                self,
                "Abhängigkeit fehlt",
                "pyrekordbox ist nicht installiert. Stattdessen wird M3U8 exportiert.",
            )
            # L2-Fix: nur die Endung ersetzen, nicht jedes ".xml" im Pfad
            m3u8_path = os.path.splitext(file_path)[0] + ".m3u8"
            if self._confirm_derived_export(m3u8_path):
                self._export_m3u8(m3u8_path, snapshot)
        except Exception as e:
            raise Exception(f"Rekordbox-XML-Export fehlgeschlagen: {e}")

    def preview_transitions(self):
        """Übergangsvorschau Dialog."""
        if not self.playlist:
            return

        if len(self.playlist) < 2:
            QMessageBox.information(
                self, "Übergangsvorschau", "Für Übergänge werden mindestens zwei Titel benötigt."
            )
            return

        recommendations = recommendations_by_index(self.playlist_panel.transition_recommendations)
        heard_notes = load_heard_transition_notes()
        active_recs = tuple(
            recommendations[i]
            for i in range(len(self.playlist) - 1)
            if i in recommendations
        )
        planned_count, rated_count = count_heard_transitions(active_recs, heard_notes)
        transitions_info = (
            "Übergangsanalyse:\n"
            f"{score_hearing_notice(planned_count, rated_count)}\n\n"
        )
        for i in range(len(self.playlist) - 1):
            current = self.playlist[i]
            next_track = self.playlist[i + 1]
            rec = recommendations.get(i)

            transitions_info += (
                f"{i + 1} -> {i + 2}: "
                f"{os.path.basename(current.fileName)} -> "
                f"{os.path.basename(next_track.fileName)}\n"
            )
            if getattr(rec, "plan", None) is not None:
                mix_out, mix_in, overlap = resolve_transition_mix_points(rec)
                transitions_info += (
                    f"   Bewertung: {rec.compatibility_score}% | "
                    f"Kandidatenrang {int(getattr(rec, 'kandidat_aktiv', 0) or 0)}\n"
                    f"   Mix-Out: {mix_out:.1f}s | Mix-In: {mix_in:.1f}s | "
                    f"Blende: {overlap:.1f}s\n"
                )
            else:
                transitions_info += (
                    "   NICHT GEPLANT | kein ausführbarer Übergangsplan\n"
                )
            transitions_info += f"   BPM: {current.bpm:.1f} -> {next_track.bpm:.1f}\n"
            transitions_info += (
                f"   Tonart: {current.camelotCode} -> {next_track.camelotCode}\n\n"
            )

        msg = QMessageBox(self)
        msg.setWindowTitle("Übergangsvorschau")
        msg.setText("Übergangsanalyse")
        msg.setDetailedText(transitions_info)
        msg.exec()

    def restart_app(self):
        """Zurueck zum Library-Panel, Playlist verwerfen."""
        if self._pending_genre_start is not None or self._verified_edit_worker is not None:
            self.cancel_analysis()
            self.status_bar.set_status("Neustart nach Abschluss des Abbruchs erneut ausloesen.")
            return
        if self.worker and self.worker.isRunning():
            self.cancel_analysis()
            self.status_bar.set_status("Neustart nach Abschluss des Abbruchs erneut ausloesen.")
            return
        if self.ai_worker and self.ai_worker.isRunning():
            self.cancel_analysis()
            self.status_bar.set_status("Neustart nach Abschluss des Abbruchs erneut ausloesen.")
            return
        if self.playlist_worker and self.playlist_worker.isRunning():
            self.cancel_analysis()
            self.status_bar.set_status("Neustart nach Abschluss des Abbruchs erneut ausloesen.")
            return
        if (self._run_is_active() or self._hearing_worker is not None
                or self._hearing_analysis_pending is not None or self.mix_tips_panel._preview_queue
                or self._hearing_native_active or self._hearing_process is not None
                or self.mix_tips_panel._render_workers or self._retired_mix_tips_panels):
            self.status_bar.set_status("Neustart nach Abschluss des laufenden Vorgangs erneut auslösen.")
            return
        advanced = self.library_panel.advanced_params
        auxiliary_workers = list(advanced._ai_detect_workers)
        auxiliary_workers.extend(
            getattr(advanced, name, None)
            for name in ("_test_worker", "_pull_worker")
        )
        for auxiliary in auxiliary_workers:
            if auxiliary and auxiliary.isRunning():
                auxiliary.requestInterruption()
                self.status_bar.set_status(
                    "Neustart nach Abschluss des Abbruchs erneut ausloesen."
                )
                return
        if self._dependency_worker and self._dependency_worker.isRunning():
            self._dependency_worker.requestInterruption()
            self.status_bar.set_status(
                "Neustart nach Abschluss des Abbruchs erneut ausloesen."
            )
            return

        if self._hearing_server_retry is not None:
            self._reset_hearing_server_controls()
        self.playlist = []
        self.current_generation_result = None
        self._repair_library = None
        self._pending_genre_start = None
        self._run_settings = None
        self._published_settings = {}
        self._previous_analysis = None
        self._hearing_analysis_snapshot = None
        self._replacement_from_cache = False
        self._published_all_tracks = False
        self._replacement_excluded.clear()
        self._analysis_issues = ()
        self._playlist_selection_report = None
        self._playlist_selection_warning = ""
        self.quality_metrics = {}
        # AUDIT-FIX F5 (2026-07-26): START OVER raeumt jetzt WIRKLICH auf.
        # Vorher blieben die alte Playlist-Tabelle, Mix-Tips-Karten (inkl.
        # lebender QMediaPlayer + Temp-WAVs), Timeline und Analytics sichtbar
        # stehen — und "PREVIEW TRANSITIONS" arbeitete auf alten Empfehlungen.
        self.analyzed_raw_tracks = []
        self.current_scoring_context = {}
        try:
            self.playlist_panel.set_playlist_data([], {})
        except Exception:
            pass
        try:
            self.mix_tips_panel._cleanup_existing_previews()
            self.mix_tips_panel.set_recommendations([], [])
        except Exception:
            pass
        try:
            self.timeline_panel.set_timeline([], [])
        except Exception:
            pass
        try:
            self.analytics_panel.set_analytics({}, [])
        except Exception:
            pass
        self._set_run_state(RunState.IDLE)
        # AUDIT-FIX N7 (2026-07-26): Auch Progress-Steps/-Badges und den
        # Playlist-Modus zuruecksetzen — sonst zeigt das Progress-Widget
        # nach START OVER noch den alten Lauf und Exporte wuerden den
        # alten Modus im Namen tragen.
        try:
            self.library_panel.progress_widget.reset_steps()
        except Exception:
            pass
        self._set_playlist_strategy(self.library_panel.strategy_combo.currentText())
        self._set_export_enabled(False)
        self.toolbar.quality_badge.hide()
        self.toolbar.set_info("Kein Ordner ausgewählt")
        self.status_bar.set_status("Bereit")
        self.sidebar.set_active(0)

    def _managed_workers_for_close(self):
        """Liefert jeden gehaltenen Worker genau einmal, inklusive Alt-Detects."""
        advanced = self.library_panel.advanced_params
        workers = [
            self.worker,
            self.ai_worker,
            self.playlist_worker,
            self._verified_edit_worker,
            self._candidate_check_worker,
            self._dependency_worker,
            getattr(self.mix_tips_panel, "_render_worker", None),
            *self.mix_tips_panel._render_workers,
            *(
                worker
                for panel in self._retired_mix_tips_panels
                for worker in panel._render_workers
            ),
            *_PEAK_WORKERS,
            *advanced._ai_detect_workers,
            advanced._test_worker,
            advanced._pull_worker,
            self._hearing_worker,
            getattr(self._collection_dialog, "worker", None),
        ]
        unique = []
        seen = set()
        for worker in workers:
            if worker is None or id(worker) in seen:
                continue
            seen.add(id(worker))
            unique.append(worker)
        return unique

    @staticmethod
    def _request_worker_stop(worker):
        request_cancel = getattr(worker, "request_cancel", None)
        if callable(request_cancel):
            request_cancel()
        else:
            worker.requestInterruption()

    def closeEvent(self, event):
        """Akzeptiert Close erst nach nachgewiesenem Ende aller Worker."""
        if self._collection_dialog is not None:
            self._collection_dialog.reject()
        if not self._close_pending:
            self._close_pending = True
            self._flush_collection_exports()
            self._save_ui_settings()

        running_workers = []
        for worker in self._managed_workers_for_close():
            try:
                if not worker.isRunning():
                    continue
                self._request_worker_stop(worker)
                if not bool(worker.wait(50)):
                    running_workers.append(worker)
                    continue
                if worker.isRunning():
                    running_workers.append(worker)
            except RuntimeError:
                continue
            except Exception as exc:
                logger.warning("Worker-Ende beim Schliessen nicht verifiziert: %s", exc)
                running_workers.append(worker)

        if running_workers:
            self._close_pending = True
            self._set_run_state(RunState.CANCELLING)
            self.status_bar.set_status("Beende laufende Hintergrundarbeit...")
            event.ignore()
            QTimer.singleShot(100, self.close)
            return

        process = self._hearing_process
        self._hearing_process = None
        if process is not None:
            try:
                self._hearing_server_stop_requested = True
                if process.state() != QProcess.ProcessState.NotRunning:
                    process.terminate()
                    if not process.waitForFinished(1000):
                        process.kill()
                        process.waitForFinished(1000)
                process.deleteLater()
            except RuntimeError:
                pass
        self.mix_tips_panel._cleanup_existing_previews()
        self.mix_tips_panel._retry_preview_cleanup()
        event.accept()


def _prepare_user_history(app):
    """Vor dem ersten Fenster alle Starter auf denselben Qt-Datenordner legen."""
    location = QStandardPaths.StandardLocation.AppDataLocation
    legacy = QStandardPaths.writableLocation(location)
    app.setApplicationName("HPG")
    app.setProperty("hpgHistoryDirectory", None)
    override = os.environ.get("HPG_PLAYLIST_HISTORY_FILE")
    if override:
        # Isolierte Läufe dürfen keine Migration im Benutzerprofil auslösen.
        app.setProperty("hpgHistoryDirectory", str(Path(override).absolute().parent))
        return
    from hpg_core.user_history import migrate_history
    target = QStandardPaths.writableLocation(location)
    if not target or Path(target).name != "HPG":
        raise OSError("Gemeinsamer HPG-Datenordner ist nicht verfügbar.")
    migrate_history(Path(target).parent, legacy_dir=Path(legacy) if legacy else None)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--hpg-native-smoke":
        from hpg_core.hearing_smoke import run as native_smoke
        sys.excepthook = _smoke_previous_hook
        raise SystemExit(native_smoke(sys.argv[2]))
    if len(sys.argv) >= 2 and sys.argv[1] == "--hpg-tool":
        if len(sys.argv) < 3:
            raise SystemExit(2)
        if sys.argv[2].replace("\\", "/").endswith("tools/rate_transitions.py"):
            from tools.rate_transitions import main as tool_main
        elif sys.argv[2].replace("\\", "/").endswith("tools/audit_candidate_set.py"):
            from tools.audit_candidate_set import main as tool_main
        else:
            raise SystemExit("Unbekanntes HPG-Hilfswerkzeug")
        raise SystemExit(tool_main(sys.argv[3:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "--hpg-hearing-server":
        from tools.hoertest_server import main as server_main
        raise SystemExit(server_main(sys.argv[2:]))

    # Logging initialisieren (MUSS vor allen anderen Modulen passieren)
    setup_logging(hpg_config.LOG_LEVEL)

    # Qt-Logging-Handler hinzufügen
    qt_handler = QtLoggingHandler(global_log_emitter)
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', datefmt='%H:%M:%S')
    qt_handler.setFormatter(formatter)
    logging.getLogger().addHandler(qt_handler)

    # MED-Fix: globales Sicherheitsnetz. Eine unbehandelte Exception in einem
    # Qt-Slot beendet unter PyQt6 sonst still den ganzen Prozess. Stattdessen mit
    # vollem Traceback loggen (via qt_handler auch in der GUI-Logansicht sichtbar),
    # damit der Fehler auffaellt und die App weiterlaeuft statt zu verschwinden.
    import traceback as _traceback

    def _global_excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logging.getLogger("hpg").critical(
            "Unbehandelte Exception:\n%s",
            "".join(_traceback.format_exception(exc_type, exc_value, exc_tb)),
        )

    sys.excepthook = _global_excepthook

    # Only clear cache if explicitly requested or on major version changes
    # Automatic clearing on every start is inefficient and can cause locking issues
    # init_cache() already handles version-based clearing safely with file locks
    init_cache()

    if len(sys.argv) >= 3 and sys.argv[1] == "--worker-smoke":
        smoke_paths = sys.argv[2:]
        smoke_tracks = ParallelAnalyzer(
            max_workers=min(len(smoke_paths), 4)
        ).analyze_files(smoke_paths)
        sys.exit(0 if len(smoke_tracks) == len(smoke_paths) else 1)

    app = QApplication(sys.argv)
    try:
        _prepare_user_history(app)
    except (OSError, ValueError) as error:
        logger.exception("Historien konnten nicht zusammengeführt werden")
        if "--exit-when-done" not in sys.argv:
            QMessageBox.critical(None, "HPG-Historien", f"Übernahme fehlgeschlagen. "
                                 f"Die bisherigen Dateien bleiben erhalten.\n{error}")
        sys.exit(1)

    # Globaler EventFilter, um Tooltips unendlich lange anzuzeigen (Kundenwunsch)
    tooltip_filter = ToolTipEventFilter(app)
    app.installEventFilter(tooltip_filter)

    # Set application style
    app.setStyle("Fusion")
    apply_theme(load_theme_name())

    # Create and show main window
    settings_file = os.environ.get("HPG_UI_SETTINGS_FILE")
    settings = QSettings(settings_file, QSettings.Format.IniFormat) if settings_file else None
    window = MainWindow(settings=settings)
    window.show()

    # Rekordbox-Version und aktive Wege sichtbar machen, nie still abschalten.
    # Erst nach dem Hauptfenster, damit die Meldung im GUI-Log ankommt
    # (gemessen ~0,2 s beim ersten Aufruf; wirft nie).
    from hpg_core.ai_models.rekordbox_runtime import log_runtime_status
    log_runtime_status(logging.getLogger("hpg.rekordbox"))

    # Wartung nutzt denselben App-Worker, ohne gespeicherte Ordnerwahl,
    # Strategie oder andere Bedienwerte fuer diesen Lauf umzuschreiben.
    if len(sys.argv) >= 2 and sys.argv[1] in {"--prepare-library", "--verify-library-cache"}:
        library_folders = tuple(arg for arg in sys.argv[2:]
                                if arg != "--exit-when-done" and not arg.startswith("--workers="))
        # Ausdrueckliche Prozesszahl nur fuer diesen Lauf (sonst automatisch).
        library_workers = 0
        for arg in sys.argv[2:]:
            if arg.startswith("--workers="):
                library_workers = min(os.cpu_count() or 1, max(0, int(arg.removeprefix("--workers="))))
        if not library_folders or not all(os.path.isdir(path) for path in library_folders):
            raise SystemExit("Bibliotheksordner fehlen oder sind nicht erreichbar")
        if "--exit-when-done" in sys.argv[2:]:
            window._exit_when_done = True
            # Nur _close_and_exit beendet die Schleife, damit der Exitcode erhalten bleibt.
            app.setQuitOnLastWindowClosed(False)
        library_policy = "only" if sys.argv[1] == "--verify-library-cache" else "reuse"

        def _start_library_maintenance():
            try:
                started = window.start_analysis(
                    cache_policy=library_policy, _library_folders=library_folders,
                    _library_workers=library_workers)
            except Exception:
                if not getattr(window, "_exit_when_done", False):
                    raise
                logger.exception("Bibliothekswartung konnte nicht gestartet werden")
                started = False
            # Ohne gestarteten Worker folgt kein Abschluss über _finish_run.
            if not started and getattr(window, "_exit_when_done", False):
                window._exit_when_done = False
                window._exit_code = 1
                QTimer.singleShot(0, window._close_and_exit)

        QTimer.singleShot(0, _start_library_maintenance)

    sys.exit(app.exec())
