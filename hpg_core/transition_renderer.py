"""
hpg_core/transition_renderer.py

Rendert einen Transition-Preview-Clip als WAV-Datei.
Verwendet: scipy.signal (EQ-Filter) + soundfile (I/O) + numpy (Mix)
Keine neuen pip-Abhaengigkeiten noetig — scipy und soundfile sind bereits
implizite Abhaengigkeiten von librosa.

Aufbau eines gerenderten Clips:
    [pre_roll]  |  [crossfade]  |  [post_roll]
    Nur Track A    Beide gemischt  Nur Track B
"""

import hashlib
import io
import os
import logging
import math
import tempfile

import numpy as np
import soundfile as sf
from scipy.signal import butter, correlate, correlation_lags, sosfiltfilt
import librosa

from .config import METER, SUPPORTED_AUDIO_EXTENSIONS
from .jit_cache import ensure_private_jit_cache
from .downbeat import (
    EXACT_BEAT_SYNC_TOLERANCE_SECONDS,
)

from .transition_spec import (
    TransitionClipSpec,
    EqCrossfadeConfig,
    validate_transition_clip_spec,
    FILTER_RIDE_HP_HZ,
    SMOOTH_BLEND_LP_HZ,
    BREAKDOWN_HP_HZ,
    PRO_EQ_HIGH_HZ,
    SUPPORTED_TRANSITION_TYPES,  # noqa: F401 (Re-Export)
)

logger = logging.getLogger(__name__)

# EQ-Cutoffs der Transition-Typen (L2-Fix: zentral statt hartkodiert im Code)
FILTER_RAMP_SECONDS = 0.05   # Kurze Rampe gegen harte Filter-Schalter

# Relative Kreuzkorrelation hat keine absolute Attack-Latenz der
# Downbeat-Faltung. 6 ms liegt konservativ unter der publizierten mittleren
# Klick-Zeitaufloesung von 6,43 ms (DOI 10.1590/S2179-64912012000200014).
KICK_SYNC_MAX_ERROR_SECONDS = EXACT_BEAT_SYNC_TOLERANCE_SECONDS
KICK_SYNC_MIN_CORRELATION = 0.20
KICK_SYNC_LOWPASS_HZ = 150.0
KICK_SYNC_WINDOW_BEATS = 4
KICK_SYNC_MIN_BEATS_PER_REGION = 1
MAX_SOLO_LOUDNESS_DELTA_LU = 0.5
MAX_BLEND_LOUDNESS_DEVIATION_LU = 2.0


class TransitionRejectedError(RuntimeError):
    """Der Übergang besteht die Audioprüfung nicht. Ein anderer Kandidat ist erlaubt."""


class BeatSyncError(TransitionRejectedError):
    """Der Preview-Renderer kann die verlangte Kick-Synchronitaet nicht belegen."""


class ReferenceDeckABeatSyncError(BeatSyncError):
    """Das Blendfenster von Deck A besteht die Referenz-Kickprüfung nicht."""


def _reference_branch(spec):
    """Exactly the independent reference branch, never the relative fallback."""
    if not getattr(spec, "strict_beat_sync", False) or spec.bpm_a <= 0:
        return False
    if not (spec.downbeat_reliable_a and spec.downbeat_reliable_b):
        return False
    return (spec.bar_phase_reliable_a and spec.bar_phase_reliable_b
            or spec.beatgrid_status_a == spec.beatgrid_status_b == "verified")


def _source_state(path, *, probe=False):
    """Stable source snapshot; missing/unsupported state disables cross-render memo.

    ``probe`` samples the content instead where the volume has no ChangeTime
    (e.g. FAT), so previews stay usable there without a full file hash.
    """
    from .caching import _file_snapshot, cache_path_identity
    try:
        canonical = cache_path_identity(os.path.realpath(path))
        with open(path, "rb") as handle:
            snap = _file_snapshot(handle)
            if os.name == "nt" and snap[-1] is None:
                if not probe:
                    return None
                digest = hashlib.sha256()
                for step in range(8):
                    handle.seek(max(0, snap[2] - 65536) * step // 7)
                    digest.update(handle.read(65536))
                snap += (digest.hexdigest(),)
        return canonical, snap
    except (OSError, ValueError, TypeError):
        return None


def deck_a_window_key(spec):
    """Reference geometry only; caller also binds stable source identity."""
    if not _reference_branch(spec):
        return None
    grid = (60.0 / spec.bpm_a) * METER
    if _half_double_relation(spec.bpm_a, spec.bpm_b) == "half":
        grid *= 2.0
    start = max(0.0, spec.mix_out_sec - spec.pre_roll_sec)
    pre_frames = int(round(max(0., spec.mix_out_sec-start) * spec.target_sr))
    cf_frames = int(spec.crossfade_sec * spec.target_sr)
    reference = (spec.first_downbeat_a - spec.mix_out_sec) % grid
    period, window, starts = _reference_window_layout(cf_frames, spec.target_sr, spec.bpm_a)
    return (spec.track_a_path, start, spec.pre_roll_sec + spec.crossfade_sec,
            spec.mix_out_sec, pre_frames, cf_frames, spec.bpm_a, reference,
            spec.phase_method_a, spec.target_sr, period, window, starts)


class TransitionLoudnessError(TransitionRejectedError):
    """Die gerenderte Lautheit liegt außerhalb der zulässigen Grenzen."""


class TransitionHarmonyError(TransitionRejectedError):
    """Clear local harmonic conflict or missing measurement in a strict blend."""


class TransitionCoverageError(TransitionRejectedError):
    """Die Audiodatei endet vor dem Ende der geplanten Blende."""


class TransitionSourceError(RuntimeError):
    """Eine Quelldatei fehlt, hat sich geändert oder wäre das Schreibziel."""


def _protect_sources(spec, output):
    """Auch relative Namen, Hardlinks und geöffnete Quelldateien erkennen."""
    if isinstance(output, io.BytesIO):
        return
    if isinstance(output, (str, bytes, os.PathLike)):
        target = os.path.normcase(os.path.realpath(os.fsdecode(output)))
        for source in (spec.track_a_path, spec.track_b_path):
            if target == os.path.normcase(os.path.realpath(os.fsdecode(source))):
                raise TransitionSourceError("Ausgabeziel ist eine Quelldatei des Übergangs.")
        try:
            target_stat = os.stat(output)
        except FileNotFoundError:
            return
    else:
        target_stat = os.fstat(output if isinstance(output, int) else output.fileno())
    for source in (spec.track_a_path, spec.track_b_path):
        if os.path.samestat(target_stat, os.stat(source)):
            raise TransitionSourceError("Ausgabeziel ist eine Quelldatei des Übergangs.")


_LOCAL_TONAL_CACHE = {}
_LOCAL_TONAL_CACHE_LIMIT = 192


def _measure_local_key(audio, sr):
    """Measure raw and HPSS harmonic chroma on the exact blend window.

    The existing HPG HPSS RMS-ratio and key-confidence estimators remain
    separate measurements. A separated confident key is not manufactured by
    boosting raw confidence. Cache only small evidence keyed by exact PCM,
    never a track title, stale cache key or an audio sample array.
    """
    ensure_private_jit_cache()
    from hashlib import sha256
    from .analysis import get_key_with_confidence, key_confidence_score
    from .models import CAMELOT_MAP, camelot_relation_score
    from .config import PERCUSSIVE_HOCH
    from scipy.signal import resample_poly
    mono = np.asarray(audio, dtype=np.float32).mean(axis=1)
    if len(mono) < sr or not np.isfinite(mono).all() or np.max(np.abs(mono)) < 1e-5:
        return dict(key=None, confidence=None, signal_status="unmeasurable")
    if sr > 24000:
        mono = resample_poly(mono, 1, 2)
        sr = sr / 2
    cache_key = (float(sr), mono.dtype.str, len(mono), sha256(mono.tobytes()).digest())
    cached = _LOCAL_TONAL_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    # One bounded STFT per deck/window. HPSS uses the production librosa
    # separation and RMS ratio (same definition as analyze_rhythm_complexity).
    # No model, GPU or full-track decode; only these actual blend samples.
    spectrum = librosa.stft(mono, n_fft=2048, hop_length=512)
    harmonic, percussive = librosa.decompose.hpss(spectrum)
    h = librosa.istft(harmonic, hop_length=512, length=len(mono))
    p = librosa.istft(percussive, hop_length=512, length=len(mono))
    harmonic_rms = float(np.sqrt(np.mean(np.square(h), dtype=np.float64)))
    percussive_rms = float(np.sqrt(np.mean(np.square(p), dtype=np.float64)))
    percussive_ratio = percussive_rms / (harmonic_rms + percussive_rms + 1e-6)

    def estimate(matrix):
        power = np.square(np.abs(matrix))
        if not np.isfinite(power).all() or np.max(power) <= 1e-12:
            return None, None
        chroma = librosa.feature.chroma_stft(S=power, sr=sr, n_fft=2048, hop_length=512)
        note, mode, strength, margin, other_note, other_mode = get_key_with_confidence(np.mean(chroma, axis=1))
        confidence = key_confidence_score(strength, margin, note, mode, other_note, other_mode)
        return CAMELOT_MAP.get((note, mode)), confidence

    raw_key, raw_confidence = estimate(spectrum)
    harmonic_key, harmonic_confidence = estimate(harmonic)
    raw_harmonic_relation = None
    if raw_key and harmonic_key:
        raw_harmonic_relation = camelot_relation_score(raw_key, harmonic_key, harmonic_strictness=7, allow_experimental=True)
    coherent = not (raw_confidence is not None and raw_confidence >= .8
                    and raw_harmonic_relation is not None and raw_harmonic_relation <= 15)
    high_harmonic = harmonic_key is not None and harmonic_confidence is not None and harmonic_confidence >= .8
    signal_status = ("harmonic_measured" if high_harmonic and coherent else
                     "percussive_dominant_unconfirmed" if percussive_ratio >= PERCUSSIVE_HOCH else
                     "tonality_unconfirmed")
    # Decision uses the actual separated-chroma confidence, not the maximum
    # of two estimates. High-confidence disagreement remains uncertain.
    effective_key = harmonic_key if high_harmonic and coherent else None
    effective_confidence = harmonic_confidence if effective_key is not None else None
    result = dict(key=effective_key, confidence=effective_confidence,
                  signal_status=signal_status, raw_key=raw_key, raw_confidence=raw_confidence,
                  harmonic_key=harmonic_key, harmonic_confidence=harmonic_confidence,
                  raw_harmonic_relation=raw_harmonic_relation, harmonic_rms=harmonic_rms,
                  percussive_rms=percussive_rms, percussive_ratio=percussive_ratio)
    if len(_LOCAL_TONAL_CACHE) >= _LOCAL_TONAL_CACHE_LIMIT:
        _LOCAL_TONAL_CACHE.pop(next(iter(_LOCAL_TONAL_CACHE)))
    _LOCAL_TONAL_CACHE[cache_key] = dict(result)
    return result


def measure_blend_harmony(a, b, sr, bpm, frames):
    """Measure every actual blend interval on tempo-aligned decks.

    Four-bar local windows with a merged short tail cover the complete blend.
    The existing key-confidence estimator is a heuristic, not ground truth.
    Low-confidence/percussive windows remain explicitly unconfirmed. Only
    clear mutually confident incompatible keys are vetoed, not unknown keys.
    """
    from .models import camelot_relation_score
    if frames <= 0 or len(a) < frames or len(b) < frames or bpm <= 0:
        raise TransitionHarmonyError('Unvollstaendiger Blendbereich fuer lokale Harmoniepruefung')
    width = max(1, round(4 * METER * 60.0 / bpm * sr))
    boundaries = list(range(0, frames, width)) + [frames]
    if len(boundaries) > 2 and boundaries[-1] - boundaries[-2] < sr:
        del boundaries[-2]
    report = []
    for start, end in zip(boundaries, boundaries[1:]):
        try:
            evidence_a = _measure_local_key(a[start:end], sr)
            evidence_b = _measure_local_key(b[start:end], sr)
            ka, ca = evidence_a.get("key"), evidence_a.get("confidence")
            kb, cb = evidence_b.get("key"), evidence_b.get("confidence")
        except Exception as exc:
            raise TransitionHarmonyError(f'Lokale Harmoniemessung ab {start/sr:.3f}s fehlgeschlagen') from exc
        confidence_ok = ka is not None and kb is not None and ca is not None and cb is not None and min(ca, cb) >= .8
        relation = camelot_relation_score(ka, kb, harmonic_strictness=7, allow_experimental=True) if confidence_ok else None
        signal_states = (evidence_a["signal_status"], evidence_b["signal_status"])
        status = ('conflict' if relation is not None and relation <= 15 else
                  'measured_compatible' if relation is not None else
                  'unmeasurable' if 'unmeasurable' in signal_states else
                  'percussive_dominant_unconfirmed' if 'percussive_dominant_unconfirmed' in signal_states else
                  'unconfirmed')
        report.append(dict(start_s=start/sr, end_s=end/sr, key_a=ka, key_b=kb,
                           confidence_a=ca, confidence_b=cb, relation=relation,status=status,
                           deck_a=evidence_a, deck_b=evidence_b))
    return report


def _source_grid_b(bar_sec_b, relation, output_grid_sec):
    """Gemeinsames Taktraster auf der unveränderten Zeitachse von Deck B."""
    if bar_sec_b <= 0:
        return output_grid_sec
    return bar_sec_b * (2.0 if relation == "double" else 1.0)


# ---------------------------------------------------------------------------
# Oeffentliche Hauptfunktion
# ---------------------------------------------------------------------------

def render_transition_clip(spec: TransitionClipSpec, output_path: str, *, diagnostics: dict | None = None,
                           weighted_harmony_scope: str = "off", keep_cue: bool = False) -> str:
    """
    Rendert den Transition-Clip und speichert ihn als 16-bit PCM WAV.

    ``keep_cue`` hält den geplanten Einsatz von B auch ohne strenge Prüfung.

    Lade-Strategie:
      Track A: start = mix_out_sec - pre_roll_sec,  dauer = pre_roll_sec + crossfade_sec
      Track B: Mix-In mit Vorlauf und einem an die Stretch-Rate angepassten Fenster.

    Gibt den output_path zurueck.
    """
    validate_transition_clip_spec(spec)
    _protect_sources(spec, output_path)
    ensure_private_jit_cache()
    if weighted_harmony_scope not in ("off", "unconfirmed"):
        raise ValueError("Unbekannter Umfang der gewichteten Harmonie-Diagnose")
    if weighted_harmony_scope != "off" and diagnostics is None:
        raise ValueError("Gewichtete Harmonie-Diagnose braucht einen Diagnose-Ausgang")
    sr = spec.target_sr
    # Der 64-s-Vertrag wird vor dem Rendering validiert. Die Dauer darf hier
    # nicht geklemmt werden, sonst wuerden Kandidat, Plan und Audio abweichen.
    cf_sec = float(spec.crossfade_sec)
    pre_roll = max(0.0, spec.pre_roll_sec)
    post_roll = max(0.0, spec.post_roll_sec)

    # Segmente berechnen
    a_start = max(0.0, spec.mix_out_sec - pre_roll)
    a_dur   = pre_roll + cf_sec
    # AUDIT-FIX N-02 (2026-07-26): Track B mit 1 Takt VORLAUF laden. Das
    # C1-Bar-Alignment verschiebt B um bis zu einen Takt — ohne Vorlauf wurden
    # dabei bis zu 2 Beats vom ANFANG von seg_b verworfen: genau der Phrasen-/
    # Drop-Einsatz, auf den die Analyse den Mix-In gelegt hat. Mit Vorlauf
    # schneidet der Alignment-Cut nur in den Vorlauf, nie in den Einsatz.
    half_double = _half_double_relation(spec.bpm_a, spec.bpm_b)
    bar_sec_a = (60.0 / spec.bpm_a) * METER if spec.bpm_a > 0 else 0.0
    bar_sec_b = (60.0 / spec.bpm_b) * METER if spec.bpm_b > 0 else 0.0
    common_bar_sec = max(bar_sec_a, bar_sec_b)
    bar_lead_sec = common_bar_sec if half_double else bar_sec_b
    b_start = max(0.0, spec.mix_in_sec - bar_lead_sec)
    b_lead_sec = spec.mix_in_sec - b_start  # tatsaechlich geladener Vorlauf
    adjust_tempo = spec.bpm_a > 0 and spec.bpm_b > 0 and abs(spec.bpm_a - spec.bpm_b) > 0.05
    rate = 1.0
    if adjust_tempo:
        target_bpm_b = spec.bpm_b
        # Half/Double-Erkennung relativ zum Zieltempo, zentral fuer Ladefenster
        # und Phasenraster.
        if half_double == "half":
            target_bpm_b = spec.bpm_b * 2.0
            logger.info(f"Halftime-Switch erkannt fuer Track B: Virtuelle BPM verdoppelt von {spec.bpm_b:.1f} auf {target_bpm_b:.1f}")
        elif half_double == "double":
            target_bpm_b = spec.bpm_b / 2.0
            logger.info(f"Doubletime-Switch erkannt fuer Track B: Virtuelle BPM halbiert von {spec.bpm_b:.1f} auf {target_bpm_b:.1f}")

        # AUDIT-FIX R-01 (2026-07-24): Rate war invertiert.
        # Tempoanpassung: rate > 1.0 = SCHNELLER, rate < 1.0 = LANGSAMER.
        # Track B (target_bpm_b) soll auf das Tempo von Track A (bpm_a) gebracht werden:
        # rate = bpm_a / target_bpm_b  (B langsamer als A -> rate > 1 -> B wird beschleunigt).
        # Die Phasen-Umrechnung in known_b (phase_b / applied_stretch_rate) folgt bereits
        # dieser librosa-Semantik (t_out = t_in / rate) und bleibt unveraendert.
        # `tempo_ratio` ist der Vertragsabgleich zwischen TransitionPlan und
        # Spec (validate_transition_clip_spec erzwingt bpm_b / bpm_a) -- KEIN
        # Stretch-Faktor. Der Stretch-Faktor kommt aus `target_bpm_b`, weil nur
        # dieses Half/Double kennt und `tempo_ratio` es per Definition nicht
        # kennen darf. Solange hier `1.0 / tempo_ratio` stand, war die
        # Half/Double-Erkennung im App-Pfad wirkungslos: 140 -> 70 BPM ergab
        # Rate 2.0 statt 1.0, wurde auf 1.08 geklemmt und endete bei
        # strict_beat_sync als BeatSyncError -- also gar kein Preview.
        raw_rate = float(spec.bpm_a / target_bpm_b)

        # AUDIT-FIX C4 (2026-07-26): Clamp von +-15% auf +-8% gesenkt.
        # DJ-realistisch sind +-6-8% Pitchfader; +-15% ohne Key-Lock waren
        # ~2,4 Halbtoene Verstimmung — das Camelot-Scoring stimmt dann nicht
        # mehr mit dem Gehoerten ueberein. (Phase-Vocoder ohne Key-Lock:
        # 8% ~ 1,3 Halbtoene, an der Grenze des Tolerablen fuer Previews.)
        rate = max(0.92, min(1.08, raw_rate))
        # H3-Fix: geclampter Stretch bedeutet, dass der Preview NICHT
        # tempo-synchron laeuft — das muss sichtbar geloggt werden
        if abs(rate - raw_rate) > 1e-6:
            logger.warning(
                f"Time-Stretch geclamped (benoetigt Rate {raw_rate:.3f}, erlaubt 0.92-1.08): "
                f"Preview laeuft NICHT tempo-synchron ({spec.bpm_b:.1f} vs {spec.bpm_a:.1f} BPM)"
            )
            if spec.strict_beat_sync:
                raise BeatSyncError("Erforderliches Zieltempo liegt ausserhalb des Stretch-Bereichs")

    output_grid_sec = bar_sec_a * (2.0 if half_double == "half" else 1.0)
    align_on_bar = (spec.downbeat_reliable_a and spec.downbeat_reliable_b
                    and spec.bar_phase_reliable_a and spec.bar_phase_reliable_b)
    alignment_period = output_grid_sec if align_on_bar else bar_sec_a / METER
    alignment_reserve = alignment_period / 2.0 if b_lead_sec == 0.0 else 0.0
    if spec.strict_beat_sync:
        alignment_reserve += bar_sec_a / (METER * 4)
    # Beim Beschleunigen liefert eine Quellsekunde weniger als eine Ausgabesekunde.
    # Bei einem fehlgeschlagenen optionalen Stretch reicht das Fenster auch ohne ihn.
    b_dur = b_lead_sec + (cf_sec + post_roll + alignment_reserve) * max(1.0, rate)
    if rate != 1.0 or alignment_reserve:
        from .ai_models.native_audio_reader import MAX_SECONDS
        b_dur = min(MAX_SECONDS - b_start, b_dur + 2.0 / sr)
    # Exact same A decoder and pre-roll/resampler context as the final render.
    # A's reference phase is independent of B audio in this eligible branch.
    cf_frames = int(cf_sec * sr)
    pre_frames = int(round(max(0.0, spec.mix_out_sec - a_start) * sr))
    post_frames = int(post_roll * sr)
    reference_a_preflight = None
    capture_proof = diagnostics is not None and spec.strict_beat_sync
    source_state_before = _source_state(spec.track_a_path) if _reference_branch(spec) or capture_proof else None
    source_b_before = _source_state(spec.track_b_path) if capture_proof else None
    seg_a = _load_segment(spec.track_a_path, a_start, a_dur, sr)
    a_decoded_frames = len(seg_a)
    if source_state_before is not None and _reference_branch(spec):
        if _source_state(spec.track_a_path) != source_state_before:
            raise TransitionSourceError('Audioquelle waehrend A-Messung geaendert')
        if len(seg_a) < pre_frames + cf_frames:
            raise TransitionCoverageError('Originalaudio deckt die geplante Blende nicht vollstaendig ab')
        if spec.phase_method_a in ('bass_fold', 'native_attack_v1') and spec.phase_method_b in ('bass_fold', 'native_attack_v1'):
            reference_a = (spec.first_downbeat_a - spec.mix_out_sec) % output_grid_sec
            a_crop = seg_a[pre_frames:pre_frames + cf_frames]
            reference_a_preflight = _preflight_reference_a(
                a_crop, sr, spec.bpm_a, cf_frames, reference_a, spec.phase_method_a,
                source_state_before, deck_a_window_key(spec),
            )
            if diagnostics is not None:
                diagnostics['deck_a_preflight'] = {
                    'stage': 'independent_reference_A', 'checked_windows': len(reference_a_preflight['phases']),
                    'cached': reference_a_preflight['cached'], 'status': 'passed_A_only',
                }
    seg_b = _load_segment(spec.track_b_path, b_start, b_dur, sr)
    b_decoded_frames = len(seg_b)

    applied_stretch_rate = 1.0
    if adjust_tempo:
        try:
            if abs(rate - 1.0) < 1e-9:
                # Half/Double: das virtuelle Zieltempo trifft Track A bereits.
                # Unverändertes Audio benötigt keinen Stretch-Roundtrip.
                applied_stretch_rate = 1.0
                logger.info(f"Kein Time-Stretching noetig: Track B ({spec.bpm_b:.1f} BPM) trifft ueber das virtuelle Zieltempo {target_bpm_b:.1f} BPM bereits Track A ({spec.bpm_a:.1f} BPM)")
            else:
                from .preview_stretch import stretch
                seg_b = stretch(seg_b, sr, rate)
                applied_stretch_rate = rate
                logger.info(f"BPM Time-Stretching angewendet: Track B ({spec.bpm_b:.1f} BPM -> {target_bpm_b:.1f} BPM) auf Track A ({spec.bpm_a:.1f} BPM) angepasst (Rate={rate:.4f})")
        except Exception as ts_err:
            if isinstance(ts_err, BeatSyncError):
                raise
            if spec.strict_beat_sync:
                raise BeatSyncError("BPM-Time-Stretching fehlgeschlagen") from ts_err
            logger.warning(f"BPM Time-Stretching fehlgeschlagen: {ts_err}")

    # H2-Fix: Beat-Phase-Alignment — Track B wird um den Phasenversatz
    # (< 1 Beat) verschoben, damit die Kicks im Crossfade uebereinander liegen.
    # Downbeat-Feature 2026-07-17: sind die ersten Downbeats beider Tracks
    # bekannt, wird der Versatz EXAKT aus den Beatgrids berechnet statt zur
    # Renderzeit geschaetzt (schneller und praeziser).
    # AUDIT-FIX N-02 (2026-07-26): der geladene Vorlauf (b_lead_sec) skaliert
    # beim Time-Stretch mit 1/rate; das Alignment konsumiert ihn per Cut.
    b_lead_frames = int(round(b_lead_sec / applied_stretch_rate * sr))
    # Ausgabe- und Quellraster getrennt halten: Stretch skaliert Zeiten mit 1/rate.
    # Auch bei begrenztem oder ausgefallenem Stretch bleibt das Quellraster
    # unverändert. Erst die ermittelte Phase wird in Ausgabezeit umgerechnet.
    source_grid_b_sec = _source_grid_b(bar_sec_b, half_double, output_grid_sec)
    reference_phases = None
    b_stretched_frames = len(seg_b)
    if spec.bpm_a > 0 and len(seg_a) > pre_frames:
        try:
            known_a = known_b = None
            bar_aligned = False
            if spec.downbeat_reliable_a and spec.downbeat_reliable_b:
                # AUDIT-FIX C1 (2026-07-26): Phase innerhalb des TAKTS (Bar)
                # statt innerhalb des Beats — das Alignment setzt Beat 1 von B
                # auf Beat 1 von A, nicht nur Kick auf Kick.
                # AUDIT-FIX D-03 (2026-08-14): Die Takt-Ebene setzt voraus,
                # dass BEIDE Anker aus einem Referenz-Beatgrid stammen. Die
                # Eigenschaetzung liefert die Beat-Phase praezise, die
                # Takt-Phase aber nur in 10 von 19 gemessenen Faellen richtig
                # — auf ihr zu takten waere eine unbelegte Behauptung.
                bar_aligned = align_on_bar
                known_a = (spec.first_downbeat_a - spec.mix_out_sec) % output_grid_sec
                # N-02: Phase relativ zum SEGMENT-Anfang (b_start, inkl.
                # Vorlauf) — konsistent mit dem Schaetz-Pfad, der die Phase
                # ebenfalls ab Segment-Anfang misst. Ohne Clamp ist das
                # modulo-identisch zur alten Rechnung ab mix_in_sec.
                phase_b = (spec.first_downbeat_b - b_start) % source_grid_b_sec
                # Track B wurde ggf. gestretcht: Zeitpunkte skalieren mit 1/rate
                known_b = phase_b / applied_stretch_rate
            before_alignment_frames = len(seg_b)
            seg_b = _align_beat_phase(
                seg_a[pre_frames:], seg_b, spec.bpm_a, sr,
                known_first_beat_a=known_a, known_first_beat_b=known_b,
                lead_frames=b_lead_frames, bar_aligned=bar_aligned,
                preserve_cue=spec.strict_beat_sync or keep_cue,
                bar_grid_frames=(
                    int(round(output_grid_sec * sr)) if half_double else None
                ),
            )
            # Die lokale Prüfung braucht eine Beatphase. Unabhängige
            # Taktbestätigung ist nur für die Ausrichtung auf Schlag 1 nötig.
            if bar_aligned or (
                known_a is not None and known_b is not None
                and spec.beatgrid_status_a == spec.beatgrid_status_b == "verified"
            ):
                reference_phases = (known_a, known_b - (before_alignment_frames-len(seg_b))/sr)
        except Exception as align_err:
            if spec.strict_beat_sync:
                raise BeatSyncError("Beat-Phase-Alignment fehlgeschlagen") from align_err
            logger.warning(f"Beat-Phase-Alignment fehlgeschlagen: {align_err}")
            # N-02: Vorlauf trotzdem entfernen, sonst laege der Crossfade
            # einen Takt zu frueh im Material von Track B
            seg_b = seg_b[min(b_lead_frames, len(seg_b)):]
    elif b_lead_frames > 0:
        # Kein Alignment moeglich -> Vorlauf verwerfen (altes Verhalten)
        seg_b = seg_b[min(b_lead_frames, len(seg_b)):]

    b_alignment_cut = b_stretched_frames - len(seg_b)
    phase_evidence = {} if capture_proof else None
    # The overlap itself must contain decoded source samples; padding a short
    # source must never make a strict blend look verified.
    if spec.strict_beat_sync and (len(seg_a) < pre_frames + cf_frames or len(seg_b) < cf_frames):
        raise TransitionCoverageError('Originalaudio deckt die geplante Blende nicht vollstaendig ab')
    # Sicherstellen dass Segmente lang genug sind (Null-Padding falls noetig)
    seg_a = _ensure_len(seg_a, pre_frames + cf_frames)
    seg_b = _ensure_len(seg_b, cf_frames + post_frames)

    if spec.strict_beat_sync:
        if reference_a_preflight is not None and _source_state(spec.track_a_path) != source_state_before:
            raise TransitionSourceError('Audioquelle waehrend A-Messung geaendert')
        seg_b = _synchronize_and_verify_kicks(
            seg_a[pre_frames:pre_frames + cf_frames], seg_b, sr, spec.bpm_a,
            cf_frames, reference_phases=reference_phases,
            reference_methods=(spec.phase_method_a, spec.phase_method_b),
            preserve_cue=True, reference_a_preflight=reference_a_preflight, phase_evidence=phase_evidence,
        )
    local_proof = None
    if capture_proof:
        # Hash only exact aligned real blend PCM seen by the strict checks.
        # Source time mapping is nominal under decoder seek/resampling and
        # time stretch; do not advertise sample-exact original correspondence.
        def describe_blend(crop, source_before, start, duration, cut, decoded_frames, stretch_rate, cue):
            shape, dtype, digest = _pcm_reference_digest(crop)
            return {
                "source_before": source_before,
                "pcm_sha256": digest.hex(), "pcm_shape": list(shape), "pcm_dtype": dtype,
                "sample_rate": sr, "overlap_frames": cf_frames,
                "decode_request_start_s": start, "decode_request_duration_s": duration,
                "decoded_target_rate_frames": decoded_frames,
                "alignment_cut_frames": cut, "applied_stretch_rate": stretch_rate,
                "nominal_cue_s": cue,
                "nominal_source_range_s": [start + cut/sr*stretch_rate,
                    start + (cut+cf_frames)/sr*stretch_rate],
                "mapping_basis": "nominal_decoder_request_and_applied_rate_not_sample_exact_source",
            }
        local_proof = {
            "basis": "strict_aligned_pre_gain_eq_target_rate_pcm",
            "a": describe_blend(seg_a[pre_frames:pre_frames+cf_frames], source_state_before,
                a_start, a_dur, pre_frames, a_decoded_frames, 1.0, spec.mix_out_sec),
            "b": describe_blend(seg_b[:cf_frames], source_b_before,
                b_start, b_dur, b_alignment_cut, b_decoded_frames, applied_stretch_rate, spec.mix_in_sec),
            "kick_measurement": phase_evidence,
        }
        local_proof["b"]["stretched_target_rate_frames"] = b_stretched_frames
        local_proof["b"]["requested_lead_s"] = b_lead_sec
        local_proof["b"]["nominal_lead_frames"] = b_lead_frames
    harmony_windows = []
    # Bei harten Schnitten erklingen die Decks nur 3 ms zusammen.
    hard_cut = spec.transition_type in {"cold_cut", "halftime_switch"}
    if spec.strict_beat_sync and not hard_cut:
        harmony_windows = measure_blend_harmony(seg_a[pre_frames:pre_frames + cf_frames], seg_b, sr, spec.bpm_a, cf_frames)
        if diagnostics is not None:
            diagnostics["local_blend_harmony"] = harmony_windows
            diagnostics["harmony_basis"] = "raw_aligned_pre_gain_eq"
        for window in harmony_windows:
            if window['status'] == 'unmeasurable':
                raise TransitionHarmonyError(f"Lokale Harmonie ab {window['start_s']:.3f}s nicht messbar")
            if window['status'] == 'conflict':
                raise TransitionHarmonyError(
                    f"Lokaler Konflikt ab {window['start_s']:.3f}s: {window['key_a']} / {window['key_b']}"
                )
        logger.info('Lokale Blendharmonie: %d/%d Fenster mit sicherer Relation; Rest unbestaetigt',
                    sum(w['status'] == 'measured_compatible' for w in harmony_windows), len(harmony_windows))
    seg_b = seg_b[:cf_frames + post_frames]

    # Lautheits-Normalisierung: absolute Pegel ausschliesslich aus dem
    # tatsaechlichen Preview-Segment bestimmen.
    # AUDIT-FIX R-07 (2026-07-26): Wenn echte Track-LUFS aus der Analyse
    # vorliegen (pyloudnorm, K-gewichtet nach BS.1770), wird der Gain direkt
    # daraus berechnet — der ungewichtete RMS des Renderers unterschied sich
    # je nach Spektrum um 2-4 LUFS (basslastiger Techno vs. heller Trance),
    # genau der Lautheitssprung, den das Feature verhindern soll.
    # 2026-08-21: Referenz fuer den Gain sind die SOLO-Teile — Vorlauf (nur A
    # hoerbar) und Nachlauf (nur B hoerbar), nicht mehr das ganze Segment.
    # Hat ein Track in der Blende einen Breakdown, zog die Segment-RMS das
    # ganze Segment hoch und der Solo-Teil landete mehrere dB ueber dem
    # Ziel; zwischen Vorlauf und Nachlauf entstand ein Pegelsprung, den der
    # Hoerer als Render-Fehler wahrnimmt. Der Block steht deshalb hinter dem
    # Beat-Alignment, wo die Solo-Teile bekannt sind (Alignment ist
    # pegelunabhaengig: onset-basiert, relativ).
    if spec.normalize_rms:
        # Benutzerentscheidung David (2026-09-19): Der ganze Mix ueber die volle Laenge
        # muss gemessen und analysiert werden. Normalisierung von Seg A und Seg B nicht
        # an einem kurzen 8s-Schnipsel (Intro/Breakdown), sondern am gesamten aktiven Segment.
        seg_a = _rms_normalize(seg_a, spec.normalize_target_db)
        seg_b = _rms_normalize(seg_b, spec.normalize_target_db)
        seg_a, seg_b = _apply_lufs_delta(
            seg_a,
            seg_b,
            _measure_segment_loudness(seg_a, sr),
            _measure_segment_loudness(seg_b, sr)
        )

    # Clip zusammenbauen
    part_pre  = seg_a[:pre_frames]             # Nur Track A vor dem Mix
    a_cf      = seg_a[pre_frames:]             # Track A im Crossfade-Bereich
    b_cf      = seg_b[:cf_frames]              # Track B im Crossfade-Bereich

    config = EqCrossfadeConfig(
        cf_frames=cf_frames,
        sr=sr,
        bass_cutoff_hz=spec.bass_cutoff_hz,
        transition_type=spec.transition_type,
        bpm_a=float(spec.bpm_a or 120.0),
        bass_swap_fraction=spec.bass_swap_fraction,
    )
    if weighted_harmony_scope == "off":
        part_cf = _apply_eq_crossfade(a_cf, b_cf, config)
    elif spec.transition_type != "pro_eq_swap" or min(len(a_cf), len(b_cf)) < 64:
        diagnostics["weighted_blend_harmony"] = {
            "scope": weighted_harmony_scope, "status": "unavailable_for_transition_type_or_length",
            "stage": "actual_eq_weighted_pre_global_dynamics", "musical_clearance": False,
        }
        part_cf = _apply_eq_crossfade(a_cf, b_cf, config)
    elif not harmony_windows:
        diagnostics["weighted_blend_harmony"] = {
            "scope": weighted_harmony_scope, "status": "unavailable_no_strict_raw_evidence",
            "stage": "actual_eq_weighted_pre_global_dynamics", "musical_clearance": False,
        }
        part_cf = _apply_eq_crossfade(a_cf, b_cf, config)
    else:
        def observe_weighted(mixed, eq_bands, eq_envelopes, phase_boundaries):
            try:
                diagnostics["weighted_blend_harmony"] = _weighted_blend_diagnostics(
                    config, mixed, eq_bands, eq_envelopes, phase_boundaries,
                    harmony_windows, weighted_harmony_scope,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                # Optional inspection cannot silently certify or change audio.
                diagnostics["weighted_blend_harmony"] = {
                    "scope": weighted_harmony_scope, "status": "unavailable_measurement_failed",
                    "stage": "actual_eq_weighted_pre_global_dynamics", "musical_clearance": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
        part_cf = _apply_eq_crossfade(a_cf, b_cf, config, weighted_observer=observe_weighted)
    part_post = seg_b[cf_frames:]              # Nur Track B nach dem Mix

    # Zusammenfuegen
    mixed = np.concatenate([part_pre, part_cf, part_post], axis=0)

    # AUDIT-FIX (2026-09-19): Konstante Lautheitsglaettung ueber den gesamten Mix (EBU R128).
    # Verhindert Lautstaerkespruenge (+dB) und Loecher (-dB) zwischen Vorlauf, Blende und Nachlauf.
    # Befund 2: Nur ausfuehren wenn normalize_rms aktiv ist.
    if spec.normalize_rms and mixed.size:
        mixed = _level_mix_loudness(
            mixed, sr, target_db=float(spec.normalize_target_db)
        )

    # Optionaler Compressor (pedalboard) fuer gleichmaessigere Lautheit im Mix
    # Glaettet residuale Schwankungen die RMS-Norm nicht vollstaendig behebt
    if spec.use_compressor:
        mixed = _apply_compressor(mixed, sr)

    # AUDIT-FIX R-03 (2026-07-24): Echter Soft-Limiter mit tanh-Kennlinie statt
    # globaler Peak-Normalisierung. Vorher senkte ein EINZELNER Transient den
    # KOMPLETTEN Clip (Pre-Roll + Crossfade + Post-Roll) linear ab -> die
    # -14-dBRMS-Normalisierung wurde durch einen Sample-Peak zunichte gemacht
    # und A/B-Previews waren nicht mehr lautheitskonsistent. Jetzt: nur die
    # ueberschreitenden Samples weich begrenzen, der Rest bleibt unveraendert.
    if mixed.size:
        mixed = _apply_soft_limiter(mixed)
        if spec.normalize_rms:
            mixed = _balance_rendered_loudness(
                mixed, sr, pre_frames, cf_frames, strict=spec.strict_beat_sync,
            )

    if local_proof is not None:
        a_before_write = _source_state(spec.track_a_path)
        b_before_write = _source_state(spec.track_b_path)
        for before, current in ((source_state_before, a_before_write), (source_b_before, b_before_write)):
            if before is not None and current != before:
                raise TransitionSourceError("Audioquelle waehrend Uebergangsmessung geaendert oder nicht mehr verfuegbar")

    # Das Ziel kann während der Audiomessung ausgetauscht worden sein.
    _protect_sources(spec, output_path)
    sf.write(output_path, mixed.astype(np.float32), samplerate=sr, subtype='PCM_16')
    if local_proof is not None:
        a_after = _source_state(spec.track_a_path)
        b_after = _source_state(spec.track_b_path)
        for side, before, after in (("a", source_state_before, a_after), ("b", source_b_before, b_after)):
            if before is not None and after != before:
                raise TransitionSourceError("Audioquelle waehrend Uebergangsmessung geaendert oder nicht mehr verfuegbar")
            local_proof[side]["source_after"] = after
        local_proof["source_binding"] = ("current" if
            source_state_before is not None and source_state_before == a_after
            and source_b_before is not None and source_b_before == b_after
            else "unconfirmed")
        local_proof["technical_audio_gate_passed"] = bool(phase_evidence and (harmony_windows or hard_cut))
        diagnostics["local_proof"] = local_proof
    return output_path


def _render_clip_subprocess_wrapper(args):
    """
    Hilfsfunktion zum Rendern eines Transition-Clips in einem separaten Prozess.
    Muss auf Modulebene in DIESEM Modul liegen (nicht in main.py/__main__):
    im PyInstaller-Frozen-Build dispatcht multiprocessing.freeze_support() den
    spawn-Child bereits am Anfang von main.py — die dortigen Modulfunktionen sind
    dann noch nicht definiert, und der Pickle-Lookup ueber __main__ schlaegt fehl
    (AttributeError). Aus hpg_core.transition_renderer laedt der Child sauber
    ohne Qt/Audio-Stack.
    """
    spec, out_path, *options = args
    if options and options[0]:
        diagnostics = {}
        render_transition_clip(spec, out_path, diagnostics=diagnostics)
        return {"path": out_path, "diagnostics": diagnostics}
    render_transition_clip(spec, out_path)
    return out_path


def _kick_envelope(segment: np.ndarray, sr: int) -> np.ndarray | None:
    """Nullphasige Tiefbass-Huellkurve fuer relative A/B-Lagmessung."""
    if sr <= 0 or segment is None or len(segment) < sr:
        return None
    mono = np.asarray(segment, dtype=np.float64)
    if mono.ndim == 2:
        mono = np.mean(mono, axis=1)
    if KICK_SYNC_LOWPASS_HZ >= sr / 2.0:
        return None
    sos = butter(4, KICK_SYNC_LOWPASS_HZ / (sr / 2.0), btype="low", output="sos")
    env = np.abs(sosfiltfilt(sos, mono))
    smooth = max(3, int(round(0.005 * sr)) | 1)
    kernel = np.ones(smooth, dtype=np.float64) / smooth
    env = np.convolve(env, kernel, mode="same")
    env -= float(np.mean(env))
    if float(np.std(env)) < 1e-7 or float(np.max(np.abs(env))) < 1e-6:
        return None
    return env


def _relative_kick_lag(
    ref_segment: np.ndarray, segment_b: np.ndarray, sr: int, bpm: float
) -> tuple[float, float] | None:
    """Liefert (B-minus-A-Lag in Sekunden, normierte Korrelation)."""
    env_a = _kick_envelope(ref_segment, sr)
    env_b = _kick_envelope(segment_b, sr)
    if env_a is None or env_b is None:
        return None
    length = min(len(env_a), len(env_b))
    env_a, env_b = env_a[:length], env_b[:length]
    corr = correlate(env_b, env_a, mode="full", method="fft")
    lags = correlation_lags(length, length, mode="full")
    max_lag = max(1, int(round((60.0 / bpm) * 0.25 * sr)))
    allowed = np.abs(lags) <= max_lag
    if not np.any(allowed):
        return None
    local = corr[allowed]
    local_lags = lags[allowed]
    index = int(np.argmax(local))
    denominator = float(np.linalg.norm(env_a) * np.linalg.norm(env_b))
    coefficient = float(local[index] / denominator) if denominator > 1e-12 else 0.0
    if coefficient < KICK_SYNC_MIN_CORRELATION:
        return None
    return float(local_lags[index]) / sr, coefficient


def _kick_lags_across_overlap(
    ref_segment: np.ndarray,
    segment_b: np.ndarray,
    sr: int,
    bpm: float,
    cf_frames: int,
) -> tuple[float | None, float | None, float | None]:
    """Misst relative Kicklage in Anfang, Mitte und Ende der Blende."""
    if bpm <= 0 or cf_frames <= 0:
        return (None, None, None)
    beat_frames = max(1, int(round(60.0 / bpm * sr)))
    window_frames = min(KICK_SYNC_WINDOW_BEATS * beat_frames, cf_frames // 3)
    if window_frames < KICK_SYNC_MIN_BEATS_PER_REGION * beat_frames:
        return (None, None, None)
    starts = (0, max(0, (cf_frames - window_frames) // 2), cf_frames - window_frames)
    lags: list[float | None] = []
    for start in starts:
        stop = start + window_frames
        measured = _relative_kick_lag(
            ref_segment[start:stop], segment_b[start:stop], sr, bpm
        )
        lags.append(measured[0] if measured is not None else None)
    return tuple(lags)


def _shift_segment(segment: np.ndarray, frames: int) -> np.ndarray:
    """Positive Frames schneiden B vor, negative verzoegern B mit Stille."""
    if frames > 0:
        return segment[min(frames, len(segment)):]
    if frames < 0:
        padding = np.zeros((-frames, segment.shape[1]), dtype=segment.dtype)
        return np.concatenate([padding, segment], axis=0)
    return segment


def _fehlende_kickregionen(lags) -> str:
    """Benannt nur vorhandene None-Messungen, keine vermutete Ursache."""
    if len(lags) != 3:
        return "ungueltiges Messformat"
    return ", ".join(
        name for name, value in zip(("Anfang", "Mitte", "Ende"), lags)
        if value is None
    )


def _synchronize_and_verify_kicks(
    ref_segment: np.ndarray,
    segment_b: np.ndarray,
    sr: int,
    bpm: float,
    cf_frames: int,
    *, reference_phases=None, reference_methods=('bass_fold', 'bass_fold'), preserve_cue=False, reference_a_preflight=None, phase_evidence=None,
) -> np.ndarray:
    """Korrigiert globalen Kickversatz und lehnt Restfehler/Drift hart ab."""
    if reference_phases is not None:
        return _synchronize_reference_kicks(ref_segment, segment_b, sr, bpm,
                                            cf_frames, reference_phases, reference_methods, preserve_cue=preserve_cue,
                                            reference_a_preflight=reference_a_preflight, phase_evidence=phase_evidence)
    before = _kick_lags_across_overlap(ref_segment, segment_b, sr, bpm, cf_frames)
    if len(before) != 3 or any(value is None for value in before):
        raise BeatSyncError(
            "Kickphase nicht in Anfang, Mitte und Ende messbar; "
            f"vor Korrektur: {_fehlende_kickregionen(before)}"
        )
    measured_before = [float(value) for value in before if value is not None]
    # A playlist plan's audible cue must stay exact. With preserve_cue we
    # verify the original onset (not a silently shifted source position).
    if preserve_cue and max(abs(value) for value in measured_before) > KICK_SYNC_MAX_ERROR_SECONDS:
        raise BeatSyncError('Geplanter Mix-In verfehlt die Kickphase um mehr als 6 ms')
    correction_frames = 0 if preserve_cue else int(round(float(np.median(measured_before)) * sr))
    corrected = segment_b
    measured_after = measured_before
    if correction_frames:
        corrected = _ensure_len(_shift_segment(segment_b, correction_frames), len(segment_b))
        after = _kick_lags_across_overlap(ref_segment, corrected, sr, bpm, cf_frames)
        if len(after) != 3 or any(value is None for value in after):
            raise BeatSyncError(
                "Kickphase nach Korrektur nicht in allen Regionen messbar; "
                f"nach Korrektur: {_fehlende_kickregionen(after)}"
            )
        measured_after = [float(value) for value in after]
    if max(abs(value) for value in measured_after) > KICK_SYNC_MAX_ERROR_SECONDS:
        raise BeatSyncError(
            "Kickphasen driften nach Korrektur um mehr als 6 ms auseinander"
        )
    # Drei Stichproben uebersehen lokale Abweichungen innerhalb langer
    # Blenden. Nach der globalen Korrektur deshalb lueckenlos nachmessen.
    window = min(KICK_SYNC_WINDOW_BEATS * max(1, int(round(60.0 / bpm * sr))),
                 cf_frames // 3)
    starts = list(range(0, cf_frames - window + 1, window))
    if starts[-1] != cf_frames - window:
        starts.append(cf_frames - window)
    evidence_windows = [] if phase_evidence is not None else None
    for start in starts:
        stop = start + window
        measured = _relative_kick_lag(ref_segment[start:stop], corrected[start:stop], sr, bpm)
        if measured is None or not np.isfinite(measured[0]):
            raise BeatSyncError(f'Kickphase im Blendenabschnitt ab {start / sr:.3f} s nicht messbar')
        if abs(measured[0]) > KICK_SYNC_MAX_ERROR_SECONDS:
            raise BeatSyncError(f'Kickphasenfehler im Blendenabschnitt ab {start / sr:.3f} s ueber 6 ms')
        if evidence_windows is not None:
            evidence_windows.append({"start_frame": start, "frames": window,
                "relative_lag_s": float(measured[0]), "correlation": float(measured[1])})
    if phase_evidence is not None:
        phase_evidence.update({"basis": "relative_lowpass_envelope",
            "window_frames": window, "period_s": 60./bpm, "tolerance_s": KICK_SYNC_MAX_ERROR_SECONDS,
            "correction_frames": correction_frames, "windows": evidence_windows})
    return corrected


def _measure_reference_window(mono, sr, period, expected, method):
    if method == 'native_attack_v1':
        from .ai_models.native_audio_phase import measure
        return measure(mono, sr, period, expected, minimum_beats=4)
    from .downbeat import _beat_phase_from_fold
    return _beat_phase_from_fold(mono, sr, period, expected_phase=expected, minimum_beats=4)


# Store only measurement summaries keyed to exact decoded PCM. No audio
# arrays or raw byte buffers survive the call. Different source contexts,
# blend lengths, methods, periods and window geometry cannot alias.
_REFERENCE_A_CACHE = {}
_REFERENCE_A_CACHE_LIMIT = 128


def _reference_window_layout(frames, sr, bpm):
    period = 60. / bpm
    window = math.ceil(4 * period * sr)
    if frames < window:
        raise BeatSyncError('Referenz-Kickprüfung hat zu wenig Audio oder ungültige Phasen')
    starts = list(range(0, frames-window+1, window))
    if starts[-1] != frames-window:
        starts.append(frames-window)
    return period, window, tuple(starts)


def _reference_difference(x, y, period):
    return (x-y+period/2) % period-period/2


def _measure_reference_deck(segment, sr, period, window, starts, reference, method, *, deck_a=False):
    from .downbeat import BEATGRID_MIN_FOLD_LOCK
    deck = 'A' if deck_a else 'B'
    error = ReferenceDeckABeatSyncError if deck_a else BeatSyncError
    values = []
    for start in starts:
        expected = (reference-start/sr) % period
        mono = np.asarray(segment[start:start+window]).mean(axis=1)
        phase, lock = _measure_reference_window(mono, sr, period, expected, method)
        if phase is None or lock < BEATGRID_MIN_FOLD_LOCK:
            raise error(f'Referenz-Kickphase ab {start/sr:.3f} s nicht messbar (Deck {deck})')
        if abs(_reference_difference(phase, expected, period)) > KICK_SYNC_MAX_ERROR_SECONDS:
            raise error(f'Referenz-Kickphase ab {start/sr:.3f} s über 6 ms (Deck {deck})')
        values.append(phase)
    return tuple(values)


def _pcm_reference_digest(segment):
    from hashlib import sha256
    arr = np.ascontiguousarray(segment)
    return arr.shape, arr.dtype.str, sha256(memoryview(arr).cast('B')).digest()


def _preflight_reference_a(segment, sr, bpm, frames, reference, method, source_state, geometry):
    if not math.isfinite(reference):
        raise BeatSyncError('Referenz-Kickprüfung hat zu wenig Audio oder ungültige Phasen')
    period, window, starts = _reference_window_layout(frames, sr, bpm)
    pcm = _pcm_reference_digest(segment)
    phase_key = (pcm, sr, period, window, starts, reference, method)
    key = (source_state, geometry, phase_key)
    cached = _REFERENCE_A_CACHE.get(key)
    if cached is None:
        phases = _measure_reference_deck(segment, sr, period, window, starts, reference, method, deck_a=True)
        if len(_REFERENCE_A_CACHE) >= _REFERENCE_A_CACHE_LIMIT:
            _REFERENCE_A_CACHE.pop(next(iter(_REFERENCE_A_CACHE)))
        _REFERENCE_A_CACHE[key] = phases
    else:
        phases = cached
    return {'key': phase_key, 'phases': phases, 'cached': cached is not None}


def _synchronize_reference_kicks(a, b, sr, bpm, frames, phases, methods=('bass_fold', 'bass_fold'), *, preserve_cue=False, reference_a_preflight=None, phase_evidence=None):
    """Known reference checks with optional exact-content A evidence."""
    if len(methods) != 2 or any(m not in ('bass_fold', 'native_attack_v1') for m in methods):
        raise BeatSyncError('Unbekannte Referenz-Phasenmessung')
    if len(phases) != 2 or not all(math.isfinite(x) for x in phases):
        raise BeatSyncError('Referenz-Kickprüfung hat zu wenig Audio oder ungültige Phasen')
    period, window, starts = _reference_window_layout(frames, sr, bpm)
    if reference_a_preflight is not None:
        actual_key = (_pcm_reference_digest(a), sr, period, window, starts, phases[0], methods[0])
        phases_a = reference_a_preflight['phases'] if reference_a_preflight['key'] == actual_key else None
    else:
        phases_a = None
    if phases_a is None:
        phases_a = _measure_reference_deck(a, sr, period, window, starts, phases[0], methods[0], deck_a=True)
    phases_b = _measure_reference_deck(b, sr, period, window, starts, phases[1], methods[1])
    shift = 0 if preserve_cue else round(float(np.median([_reference_difference(y, x, period) for x, y in zip(phases_a, phases_b)]))*sr)
    if shift == 0:
        # Exact same source, crop, reference, PCM and window layout: measuring
        # the unchanged B again cannot add independent evidence. Still compare
        # every relative A/B phase below. Nonzero legacy correction remeasures.
        corrected = b
        after = phases_b
    else:
        corrected = _ensure_len(_shift_segment(b, shift), len(b))
        after = _measure_reference_deck(corrected, sr, period, window, starts, phases[1]-shift/sr, methods[1])
    if any(abs(_reference_difference(y, x, period)) > KICK_SYNC_MAX_ERROR_SECONDS for x, y in zip(phases_a, after)):
        raise BeatSyncError('Relative Referenz-Kickphasen überschreiten 6 ms')
    if phase_evidence is not None:
        phase_evidence.update({"basis": "independent_reference_phase",
            "window_frames": window, "period_s": period, "tolerance_s": KICK_SYNC_MAX_ERROR_SECONDS,
            "methods": list(methods), "correction_frames": shift,
            "windows": [
                {"start_frame": start, "frames": window,
                 "phase_a_s": float(x), "phase_b_s": float(y),
                 "reference_a_s": float((phases[0]-start/sr)%period),
                 "reference_b_s": float((phases[1]-shift/sr-start/sr)%period),
                 "relative_lag_s": float(_reference_difference(y, x, period))}
                for start, x, y in zip(starts, phases_a, after)]})
    return corrected


def _estimate_first_beat(seg: np.ndarray, sr: int, bpm: float) -> float:
    """Schaetzt den Zeitpunkt (Sekunden) des ersten Beats im Segment (max. 8s Fenster)."""
    mono = seg.mean(axis=1)
    window = mono[: int(min(len(mono), sr * 8))]
    if len(window) < sr:
        return 0.0
    _, beats = librosa.beat.beat_track(y=window, sr=sr, start_bpm=bpm, trim=False)
    beats = np.atleast_1d(beats)
    if beats.size == 0:
        return 0.0
    return float(librosa.frames_to_time(beats[0], sr=sr))


def _align_beat_phase(ref_seg: np.ndarray, seg_b: np.ndarray,
                      bpm: float, sr: int,
                      known_first_beat_a: float | None = None,
                      known_first_beat_b: float | None = None,
                      lead_frames: int = 0,
                      bar_aligned: bool = False,
                      bar_grid_frames: int | None = None,
                      *, preserve_cue: bool = False) -> np.ndarray:
    """
    Verschiebt seg_b, sodass sein Beat-Raster auf das von ref_seg (Track A im
    Crossfade-Bereich) faellt.

    Downbeat-Feature 2026-07-17: sind die ersten Beat-Zeitpunkte beider
    Segmente aus den Beatgrids bekannt, entfaellt die (teurere und
    unsicherere) Laufzeit-Schaetzung via librosa.beat.beat_track.

    AUDIT-FIX N-02 (2026-07-26): seg_b wird jetzt mit `lead_frames` Vorlauf
    (1 Takt vor dem Mix-In) uebergeben. Der Alignment-Cut waehlt den
    GROESSTEN Schnitt <= lead_frames mit korrekter Phase — er schneidet also
    nur in den Vorlauf, nie in den eigentlichen Einsatz (Phrasen-/Drop-Start
    bei lead_frames). Vorher wurden bis zu grid_len/2 Samples (2 Beats auf
    dem Takt-Pfad) vom Einsatz selbst verworfen. Das zurueckgegebene Segment
    beginnt am (alignierten) Crossfade-Start; der Vorlauf ist konsumiert.

    Ohne Vorlauf (lead_frames == 0, Mix-In am Track-Anfang) bleibt das alte
    Verhalten: naechstgelegene Verschiebung, nach vorne = Cut, nach hinten =
    Null-Padding (< 1/2 Grid, unhoerbar da im Fade-In).

    AUDIT-FIX D-03 (2026-08-14): `bar_aligned` entscheidet ueber die
    Gitterweite des Exakt-Pfads — Takt (METER Beats) nur mit beidseitigem
    Referenz-Beatgrid, sonst Beat. Die uebergebenen Phasen sind in beiden
    Faellen dieselben Takt-Phasen; modulo beat_len ergibt daraus die
    Beat-Phase.
    """
    lead_frames = max(0, min(int(lead_frames), len(seg_b)))
    if bpm <= 0 or len(ref_seg) < sr or len(seg_b) < sr:
        return seg_b[lead_frames:]
    if preserve_cue:
        # The plan and the exported cue name the same source position. Never
        # select an earlier period to repair a few ms of phase error. Strict
        # DSP verifies the nominal blend and performs only local correction.
        if bar_aligned and known_first_beat_a is not None and known_first_beat_b is not None:
            period = (bar_grid_frames / sr if bar_grid_frames is not None else METER * 60.0 / bpm)
            delta = (known_first_beat_b - lead_frames / sr - known_first_beat_a + period / 2) % period - period / 2
            if abs(delta) > KICK_SYNC_MAX_ERROR_SECONDS + 1.0 / sr:
                raise BeatSyncError('Musikalischer Mix-In liegt nicht auf der bestaetigten Taktphase')
        return seg_b[lead_frames:]
    beat_len = int(round(60.0 / bpm * sr))
    if beat_len <= 0:
        return seg_b[lead_frames:]

    # AUDIT-FIX C1 (2026-07-26): Auf dem EXAKT-Pfad mit Referenz-Beatgrid wird
    # auf TAKT-Phase aligned (Modulo Bar-Laenge) statt nur auf Beat-Phase.
    # Vorher konnte die Kick zwar auf der Kick sitzen, aber Beat 1 von B auf
    # Beat 3 von A — der Snare-Backbeat und die Taktstruktur lagen versetzt.
    # Der Laufzeit-Schaetz-Pfad (8-s-Fenster) bleibt auf Beat-Ebene: eine
    # Verschiebung um ganze Takte auf Basis einer unsicheren Schaetzung waere
    # riskanter als der Beat-Fehler, den sie korrigieren soll. Dasselbe gilt
    # seit D-03 fuer bekannte Anker aus der EIGENSCHAETZUNG (bar_aligned=False).
    if known_first_beat_a is not None and known_first_beat_b is not None:
        t_a = float(known_first_beat_a)
        t_b = float(known_first_beat_b)
        # D-03: Takt-Phase nur mit beidseitigem Referenz-Beatgrid, sonst
        # Beat-Phase. Die uebergebenen Phasen sind Takt-Phasen; modulo
        # beat_len ergibt daraus korrekt die Beat-Phase.
        grid_len = (
            int(bar_grid_frames)
            if bar_aligned and bar_grid_frames is not None
            else beat_len * METER if bar_aligned else beat_len
        )
    else:
        t_a = _estimate_first_beat(ref_seg, sr, bpm)
        t_b = _estimate_first_beat(seg_b, sr, bpm)
        grid_len = beat_len
    # t_a/t_b sind Grid-Phasen relativ zum jeweiligen SEGMENT-Anfang.
    # Gesuchter Schnitt: cut == (t_b - t_a) (mod grid_len), damit die Phase
    # des Ergebnis-Anfangs auf dem Raster von A liegt.
    raw = int(round((t_b - t_a) * sr))
    if lead_frames > 0:
        # Mixkandidaten sind auf Millisekunden gerundet, Gridphasen dagegen
        # samplegenau. Ein kleiner positiver Rundungsrest darf nicht durch
        # floor-Division einen ganzen Takt aus dem Vorlauf zur Blende machen.
        # Nominalen Einsatz behalten; die nachfolgende strikte Audioprüfung
        # misst/korrigiert den Rest weiterhin. Zwei Samples decken die beiden
        # zusätzlichen Frame-Rundungen ab, keine neue musikalische Toleranz.
        nearest = raw + grid_len * round((lead_frames - raw) / grid_len)
        rounding_frames = int(math.ceil(.001 * sr)) + 2
        if abs(nearest - lead_frames) <= rounding_frames:
            return seg_b[lead_frames:]
        # N-02: groesster phasengleicher Schnitt <= lead_frames — der Einsatz
        # (bei lead_frames) bleibt vollstaendig erhalten und landet maximal
        # grid_len-1 Samples hinter dem Crossfade-Start.
        cut = raw + grid_len * ((lead_frames - raw) // grid_len)
    else:
        # Alt-Verhalten ohne Vorlauf: naechstgelegene Verschiebung (+-1/2 Grid)
        offset = raw % grid_len
        cut = offset if offset <= grid_len // 2 else offset - grid_len

    if cut >= 0:
        shifted = seg_b[cut:]
    else:
        shifted = np.concatenate(
            [np.zeros((-cut, seg_b.shape[1]), dtype=seg_b.dtype), seg_b], axis=0
        )
    shift_info = lead_frames - cut  # Verschiebung relativ zum nominalen Start
    if shift_info != 0:
        logger.info(
            f"Beat-Phase-Alignment: Track B um {shift_info / sr * 1000:.0f}ms verschoben"
        )
    return shifted


def make_temp_output_path(index: int) -> str:
    """Erstellt einen temporaeren Pfad fuer eine Preview-WAV-Datei."""
    tmp_dir = tempfile.gettempdir()
    return os.path.join(tmp_dir, f"hpg_preview_{index:03d}.wav")


# ---------------------------------------------------------------------------
# Hilfsfunktionen (intern)
# ---------------------------------------------------------------------------

def _half_double_relation(bpm_a: float, bpm_b: float) -> str | None:
    """Liefert die erkannte Half/Double-Beziehung relativ zu Track A."""
    if bpm_a <= 0 or bpm_b <= 0:
        return None
    # Gleiche Grenze wie das Paar-Gate (Pitchbedarf <= 4 %): genau 4 % gehoert dazu,
    # sonst nimmt das Gate ein Paar an, das der strikte Renderer vor dem Laden verwirft.
    tolerance = bpm_a * 0.04 + 1e-9
    if abs(bpm_b * 2.0 - bpm_a) <= tolerance:
        return "half"
    if abs(bpm_b / 2.0 - bpm_a) <= tolerance:
        return "double"
    return None

def _load_segment(path: str, start_sec: float, duration_sec: float,
                  target_sr: int = 44100) -> np.ndarray:
    """
    Laedt nur den benoetigten Abschnitt einer Audio-Datei.

    Unterstützte Formate verwenden den gemeinsamen Reader. Ein Readerfehler
    wird weitergegeben, damit Analyse und Vorschau nicht still Decoder mischen.

    Gibt immer ein (frames, 2) float32 Array zurueck.
    Mono wird auf Stereo verdoppelt.
    """
    path = str(path)
    from .ai_models.native_audio_reader import MAX_SECONDS, NativeAudioStream, NativeContractError
    if os.path.splitext(path)[1].lower() in SUPPORTED_AUDIO_EXTENSIONS:
        if (type(start_sec) not in (int, float) or type(duration_sec) not in (int, float)
                or not math.isfinite(start_sec) or not math.isfinite(duration_sec)
                or start_sec < 0 or duration_sec <= 0
                or start_sec + duration_sec > MAX_SECONDS):
            raise ValueError("Renderfenster außerhalb des gemeinsamen Readerlimits")
        # Der gemeinsame native Reader lehnt Offsets hinter dem Dateiende ab.
        # Für Renderfenster gilt weiterhin der Renderer-Vertrag: dort gibt es
        # schlicht kein Segment. Vor dem nativen Decoderstart prüfen, damit ein
        # ungültiger Mixpunkt weder einen Readerfehler auslöst noch native
        # Decoderressourcen unnötig anlegt.
        if start_sec > 0:
            try:
                info = sf.info(path)
                if (info.samplerate > 0 and info.frames >= 0
                        and start_sec * info.samplerate >= info.frames):
                    logger.warning(
                        f"Segment-Start {start_sec:.1f}s liegt hinter dem Dateiende — "
                        f"leeres Segment fuer {os.path.basename(path)} (Mix-Punkt pruefen)"
                    )
                    return np.zeros((0, 2), dtype=np.float32)
            except (OSError, RuntimeError, ValueError, sf.LibsndfileError):
                # Formate ohne SoundFile-Metadaten laufen weiter über den
                # zuständigen nativen Reader; dessen Fehler bleibt sichtbar.
                pass
        try:
            with NativeAudioStream(path, duration=duration_sec, offset=start_sec) as stream:
                audio = stream.read(stream.frames, dtype='float32', always_2d=True)
                sr_loaded = stream.samplerate
        except (NativeContractError, OSError, sf.LibsndfileError) as error:
            raise TransitionSourceError(f"Konnte Datei nicht laden: {path!r} — {error}") from error
    else:
        # Erhaltener HPG-Pfad für nicht in der Anwendung unterstützte Endungen.
        try:
            with sf.SoundFile(path) as f:
                sr_file = f.samplerate
                start_frame = int(start_sec * sr_file)
                num_frames = int(duration_sec * sr_file)
                if start_frame >= f.frames:
                    logger.warning(
                        f"Segment-Start {start_sec:.1f}s liegt hinter dem Dateiende — "
                        f"stilles Segment fuer {os.path.basename(path)} (Mix-Punkt pruefen)"
                    )
                    return np.zeros((0, 2), dtype=np.float32)
                f.seek(max(0, start_frame))
                audio = f.read(num_frames, dtype='float32', always_2d=True)
                sr_loaded = sr_file
        except (sf.LibsndfileError, RuntimeError, OSError, ValueError):
            try:
                import librosa
                from .audio_decoder import configure_audioread_ffmpeg
                configure_audioread_ffmpeg()
                y, sr_loaded = librosa.load(
                    path, sr=None, mono=False, offset=start_sec, duration=duration_sec
                )
                if y.ndim == 1:
                    y = np.stack([y, y], axis=0)
                audio = y.T.astype(np.float32)
            except Exception as e:
                raise TransitionSourceError(f"Konnte Datei nicht laden: {path!r} — {e}") from e

    # Kanal-Normalisierung: immer (frames, 2)
    if audio.ndim == 1:
        audio = audio[:, np.newaxis]
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)     # Mono → Stereo duplizieren
    elif audio.shape[1] > 2:
        audio = audio[:, :2]                    # Surround → Stereo beschraenken

    # Sample-Rate-Konvertierung wenn noetig (Ausnahme, meist 44100)
    if sr_loaded != target_sr:
        import librosa
        # librosa.resample erwartet (channels, frames)
        audio = librosa.resample(audio.T, orig_sr=sr_loaded, target_sr=target_sr).T

    return audio.astype(np.float32)


def _ensure_len(arr: np.ndarray, n: int) -> np.ndarray:
    """
    Stellt sicher dass arr mindestens n Frames hat.
    Zu kurze Arrays werden mit Null-Frames aufgefuellt (Stille am Ende).
    """
    if len(arr) >= n:
        return arr[:n]
    pad = np.zeros((n - len(arr), 2), dtype=np.float32)
    return np.concatenate([arr, pad])


def _make_sos(cutoff_hz: float, sr: int, btype: str, order: int = 4) -> np.ndarray:
    """
    Erstellt einen Butterworth-Filter als Second-Order-Sections (SOS).
    Butterworth = maximale Flachheit im Durchlassbereich, kein Ripple.
    """
    return butter(order, cutoff_hz, btype=btype, fs=sr, output='sos')


def _apply_filter_ramp(
    unfiltered: np.ndarray,
    filtered: np.ndarray,
    sr: int,
) -> np.ndarray:
    """Blendt den Filtereinsatz am Crossfade-Anfang kurz und sicher ein."""
    ramp_frames = min(
        len(unfiltered),
        len(filtered),
        max(1, int(round(FILTER_RAMP_SECONDS * sr))),
    )
    if ramp_frames < 2:
        return unfiltered.astype(np.float32, copy=True)

    filter_env = np.ones((len(unfiltered), 1), dtype=np.float32)
    filter_env[:ramp_frames] = np.linspace(
        0.0, 1.0, ramp_frames, dtype=np.float32
    )[:, np.newaxis]
    return (
        unfiltered * (1.0 - filter_env) + filtered * filter_env
    ).astype(np.float32)


MIN_ACTIVE_FRAMES = 100  # darunter gilt ein Ausschnitt nicht als belastbare Referenz


def _active_rms(seg: np.ndarray) -> tuple[float, int]:
    """RMS der aktiven Frames (obere 80 % Energie — ignoriert stille Passagen).

    Rueckgabe: (RMS, Zahl der aktiven Frames). Bleiben weniger als
    MIN_ACTIVE_FRAMES aktive Frames uebrig, wird ueber das ganze Segment
    gemessen; der Aufrufer entscheidet anhand der Zahl, ob das als Referenz
    taugt. Leere Eingabe -> (0.0, 0).
    """
    if len(seg) == 0:
        return 0.0, 0
    energy = np.mean(seg**2, axis=1)
    threshold = np.percentile(energy, 20)
    active = seg[energy > threshold]
    n_active = len(active)
    if n_active < MIN_ACTIVE_FRAMES:
        active = seg
    return float(np.sqrt(np.mean(active**2))), n_active


def _rms_normalize(
    seg: np.ndarray,
    target_rms_db: float = -14.0,
    reference: np.ndarray | None = None,
) -> np.ndarray:
    """
    Normalisiert ein Audio-Segment auf einen Ziel-RMS-Pegel.

    ``reference``: optionaler Ausschnitt (z.B. der Solo-Teil des Segments),
    aus dem der Gain bestimmt wird; angewendet wird er auf das ganze Segment.
    Ist die Referenz leer, still oder zu kurz (< MIN_ACTIVE_FRAMES aktive
    Frames), gilt der
    Segment-Pfad wie ohne Referenz — das Segment darf nie unnormalisiert
    bleiben, nur weil der Solo-Teil aus Null-Padding besteht.

    Berechnet RMS nur anhand aktiver Frames (obere 80% Energie) um stille
    Intro/Outro-Bereiche zu ignorieren. Gain wird auf +12dB/-20dB begrenzt.

    Hintergrund: EBU R128 definiert -14 LUFS als Streaming-Norm (Spotify, YouTube).
    Durch Normalisierung auf -14 dBRMS klingen unterschiedlich gemasterte Tracks
    im Crossfade gleichmaessig — kein ploetzlicher Lautheitssprung.
    """
    # C2-Fix: leeres Segment (z.B. _load_segment gibt (0,2) wenn der Mix-Punkt
    # hinter dem Dateiende liegt) wuerde np.percentile crashen — unveraendert
    # zurueckgeben, das Null-Padding erfolgt spaeter in _ensure_len.
    if len(seg) == 0:
        return seg

    current_rms = 0.0
    if reference is not None:
        ref_rms, n_active = _active_rms(reference)
        if n_active >= MIN_ACTIVE_FRAMES:
            current_rms = ref_rms
    if current_rms < 1e-6:
        # Keine brauchbare Referenz (fehlt, leer, still, zu kurz) -> Segment-Pfad
        current_rms, _ = _active_rms(seg)
    if current_rms < 1e-6:
        return seg  # Stilles Segment unveraendert lassen

    target_rms_linear = 10 ** (target_rms_db / 20.0)
    gain = target_rms_linear / current_rms

    # Gain clampen: max. +12 dB (4.0x) / -20 dB (0.1x) — verhindert aggressive Eingriffe
    gain = float(np.clip(gain, 0.1, 4.0))
    return (seg * gain).astype(np.float32)


def _measure_segment_loudness(seg: np.ndarray, sr: int) -> float:
    """Integrated Loudness eines bereits normalisierten Segments (BS.1770).

    Returns:
        LUFS (negativ) oder 0.0 als "unbekannt"-Sentinel — mit 0.0 wird
        _apply_lufs_delta zum No-Op, was hier die sichere Variante ist:
        die RMS-Normalisierung allein trifft die Lautheit bereits auf ~0.6 dB.
    """
    if seg is None or len(seg) == 0 or sr <= 0:
        return 0.0
    try:
        import pyloudnorm as pyln

        data = np.asarray(seg, dtype=np.float64)
        if data.ndim == 1:
            data = data[:, None]
        meter = pyln.Meter(sr, filter_class="DeMan")
        if len(data) < int(meter.block_size * sr):
            return 0.0
        value = float(meter.integrated_loudness(data))
        if not np.isfinite(value) or value >= 0.0 or value < -70.0:
            return 0.0
        return value
    except Exception as error:  # pyloudnorm fehlt oder Messung scheitert
        logger.debug("Segment-Loudness nicht messbar: %s", error)
        return 0.0


def _apply_lufs_delta(
    seg_a: np.ndarray,
    seg_b: np.ndarray,
    lufs_a: float,
    lufs_b: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Korrigiert nur den relativen LUFS-Abstand nach der Segment-RMS-Norm."""
    if not (np.isfinite(lufs_a) and np.isfinite(lufs_b)):
        return seg_a, seg_b
    if lufs_a >= 0.0 or lufs_b >= 0.0:
        return seg_a, seg_b

    delta_db = float(np.clip(lufs_a - lufs_b, -6.0, 6.0))
    half_gain = float(10.0 ** (delta_db / 40.0))
    return (
        (seg_a / half_gain).astype(np.float32),
        (seg_b * half_gain).astype(np.float32),
    )


def _balance_rendered_loudness(audio, sr, pre_frames, crossfade_frames, *, strict):
    """Gleicht die Solo-Decks ab und misst überlappende Fenster der fertigen Blende."""
    blend_end = pre_frames + crossfade_frames
    if min(pre_frames, len(audio) - blend_end) < math.ceil(0.4 * sr):
        return audio  # Direkte Render-Aufrufer können reine Blenden anfordern.
    a_lufs = _measure_segment_loudness(audio[:pre_frames], sr)
    b_lufs = _measure_segment_loudness(audio[blend_end:], sr)
    if not a_lufs or not b_lufs:
        if strict:
            raise TransitionLoudnessError("Lautheit im Vor- oder Nachlauf nicht messbar.")
        return audio

    if abs(a_lufs - b_lufs) > MAX_SOLO_LOUDNESS_DELTA_LU:
        target = min(a_lufs, b_lufs)
        gain_a, gain_b = (10.0 ** ((target - value) / 20.0) for value in (a_lufs, b_lufs))
        audio = audio.copy()
        audio[:pre_frames] *= gain_a
        audio[blend_end:] *= gain_b
        audio[pre_frames:blend_end] *= np.linspace(
            gain_a, gain_b, crossfade_frames, dtype=np.float32,
        )[:, None]
        a_lufs = _measure_segment_loudness(audio[:pre_frames], sr)
        b_lufs = _measure_segment_loudness(audio[blend_end:], sr)
        if strict and (not a_lufs or not b_lufs or abs(a_lufs - b_lufs) > MAX_SOLO_LOUDNESS_DELTA_LU):
            raise TransitionLoudnessError("Lautheitsunterschied zwischen A und B überschreitet 0,5 LU.")

    target = (a_lufs + b_lufs) / 2.0
    window = min(crossfade_frames, round(2.5 * sr))
    if window < math.ceil(0.4 * sr):
        return audio
    last = crossfade_frames - window
    starts = list(range(0, last, window // 2)) + [last]
    frame = np.arange(crossfade_frames)
    centers = [0, *(start + window / 2 for start in starts), crossfade_frames - 1]
    blend = audio[pre_frames:blend_end]
    for attempt in range(4):
        levels = [_measure_segment_loudness(blend[start:start + window], sr) for start in starts]
        if not all(levels) or all(abs(level - target) <= MAX_BLEND_LOUDNESS_DEVIATION_LU for level in levels):
            break
        if attempt == 3:
            break
        gain_db = np.clip([target - level for level in levels], -4.0, 4.0)
        gain = 10.0 ** (np.interp(frame, centers, [0.0, *gain_db, 0.0]) / 20.0)
        # Dieselbe Gain-Kurve auf beide Kanäle anwenden und Spitzen erhalten.
        peaks = np.max(np.abs(blend), axis=1)
        headroom = 0.98 / np.maximum(peaks, 1e-6)
        blend = blend * np.minimum(gain, np.maximum(1.0, headroom)).astype(np.float32)[:, None]

    if strict and (not all(levels) or any(abs(level - target) > MAX_BLEND_LOUDNESS_DEVIATION_LU for level in levels)):
        raise TransitionLoudnessError("Die Blende enthält einen Lautheitsabfall oder eine Spitze über 2 LU.")
    if not np.shares_memory(blend, audio):
        audio = audio.copy()
        audio[pre_frames:blend_end] = blend
    return audio


def _level_mix_loudness(
    audio: np.ndarray,
    sr: int,
    target_db: float = -14.0,
) -> np.ndarray:
    """Glaettet Lautheitssprünge und -löcher kontinuierlich ueber den gesamten Mix.

    Befund 1: Silence-/Noise-Gate bei -32 dBFS (kein Pumping auf Breakdowns).
              Gain-Hub geklemmt auf +-8.0 dB.
              Strikte Stereo-Kanalkopplung (skalare Gain-Kurve).
    Befund 2: Nur bei aktivem normalize_rms aufgerufen.
    """
    if audio is None or len(audio) == 0 or sr <= 0:
        return audio

    win_len = int(2.5 * sr)
    hop = int(0.25 * sr)
    n_frames = len(audio)

    if n_frames < win_len:
        rms, _ = _active_rms(audio)
        if rms > 1e-4:
            curr_db = 20.0 * np.log10(rms)
            if curr_db > -32.0:
                diff_db = float(np.clip(target_db - curr_db, -8.0, 8.0))
                gain = float(10.0 ** (diff_db / 20.0))
                # Transienten erhalten statt sie erst im Limiter abzuschneiden.
                peak = float(np.max(np.abs(audio)))
                if peak > 0.0:
                    gain = min(gain, 0.95 / peak)
                return (audio * gain).astype(np.float32)
        return audio

    envelope = np.zeros(n_frames, dtype=np.float32)
    weights = np.zeros(n_frames, dtype=np.float32)
    # Positive Randgewichte in Zaehler UND Nenner erhalten den Gain bis zum Rand.
    w = np.hamming(win_len).astype(np.float32)
    window_starts = list(range(0, n_frames - win_len + 1, hop))
    final_start = n_frames - win_len
    if window_starts[-1] != final_start:
        window_starts.append(final_start)

    for start in window_starts:
        end = start + win_len
        chunk = audio[start:end]

        rms, _ = _active_rms(chunk)
        if rms > 1e-4:
            curr_db = float(20.0 * np.log10(rms))
        else:
            curr_db = -70.0

        # Silence-Gate: Passagen unter -32 dBFS nicht pumpen
        if curr_db > -32.0:
            diff_db = float(np.clip(target_db - curr_db, -8.0, 8.0))
            gain = float(10.0 ** (diff_db / 20.0))
        else:
            gain = 1.0

        # Jedes Fenster begrenzt seinen Gain anhand beider Kanaele. Die
        # positive gewichtete Mittelung bleibt dadurch auch zwischen den
        # Fenstern unter der Limiter-Schwelle; Stereo bleibt gekoppelt.
        peak = float(np.max(np.abs(chunk)))
        if peak > 0.0:
            gain = min(gain, 0.95 / peak)
        envelope[start:end] += gain * w
        weights[start:end] += w

    gain_curve = (envelope / weights)[:, np.newaxis]
    return (audio * gain_curve).astype(np.float32)


def _apply_soft_limiter(
    mixed: np.ndarray, threshold: float = 0.95
) -> np.ndarray:
    """Begrenzt Peaks kanalgekoppelt und bereinigt ungueltige Samples."""
    limited = np.nan_to_num(mixed, nan=0.0, posinf=1.0, neginf=-1.0).astype(
        np.float32, copy=True
    )
    if limited.size == 0:
        return limited
    frame_peak = np.max(np.abs(limited), axis=1, keepdims=True)
    over = frame_peak > threshold
    excess = (frame_peak - threshold) / (1.0 - threshold + 1e-9)
    limited_peak = threshold + (1.0 - threshold) * np.tanh(excess)
    scale = np.ones_like(frame_peak, dtype=np.float32)
    scale[over] = limited_peak[over] / np.maximum(frame_peak[over], 1e-12)
    return limited * scale


_pedalboard_warned = False


def _apply_compressor(mixed: np.ndarray, sr: int) -> np.ndarray:
    """
    Wendet einen sanften pedalboard-Compressor an.

    2:1 Ratio + -12 dBFS Threshold = nicht destruktiv, Transienten bleiben erhalten.
    Fallback auf Eingangssignal wenn pedalboard nicht installiert ist.

    Testwert (2026-02-28 PoC): reduziert Lautheitssprung von ~2 dB auf ~0.1 dB
    nach vorheriger RMS-Normalisierung.
    """
    global _pedalboard_warned
    try:
        from pedalboard import Pedalboard, Compressor  # type: ignore[import]
    except ImportError:
        if not _pedalboard_warned:
            logger.warning(
                "Optional library 'pedalboard' is not installed. High-end transition compression is disabled. "
                "You can install it using 'pip install pedalboard' to enable smooth multi-band compression."
            )
            _pedalboard_warned = True
        return mixed

    # pedalboard erwartet ein zusammenhaengendes float32-Array im Layout
    # (channels, frames). mixed.T ist nur ein nicht zusammenhaengender View;
    # dessen native Verarbeitung kann auf Windows mit einer Access Violation
    # enden, statt einen Python-Fehler zu liefern.
    stereo = np.ascontiguousarray(mixed.T, dtype=np.float32)
    board = Pedalboard([
        Compressor(
            threshold_db=-12.0,  # Erst ab -12 dBFS komprimieren
            ratio=2.0,           # 2:1 = sanfte Kompression
            attack_ms=20.0,      # Langer Attack = Transienten bleiben erhalten
            release_ms=200.0,    # Normaler Release
        ),
    ])
    compressed = board(stereo, sr).T  # Zurueck zu (frames, channels)
    return compressed.astype(np.float32)


def _bass_handover_envelopes(
    bass_a: np.ndarray, bass_b: np.ndarray, config: EqCrossfadeConfig,
) -> tuple[int, np.ndarray, np.ndarray]:
    """Gemeinsame Bassuebergabe mit 50-ms-Rampe und stetigem Pegelruecklauf."""
    half = (int(round(config.bass_swap_fraction * config.cf_frames))
            if config.bass_swap_fraction is not None
            else config.cf_frames // 2)
    half = min(max(0, half), config.cf_frames - 1)
    ramp = max(1, int(0.05 * config.sr))
    ramp_end = min(half + ramp, config.cf_frames)
    n_ramp = ramp_end - half
    bass_a_env = np.ones((config.cf_frames, 1), dtype=np.float32)
    bass_b_env = np.zeros((config.cf_frames, 1), dtype=np.float32)

    # Befund 3: Bass-Pegel-Angleichung mit stetigem Ruecklauf gegen 1.0
    rms_bass_a = float(np.sqrt(np.mean(bass_a[:half] ** 2))) if half > 0 else 0.0
    rms_bass_b = float(np.sqrt(np.mean(bass_b[half:] ** 2))) if half < config.cf_frames else 0.0
    target_bass_gain = 1.0
    if rms_bass_a > 1e-4 and rms_bass_b > 1e-4:
        target_bass_gain = float(np.clip(rms_bass_a / rms_bass_b, 0.63, 1.58))

    if n_ramp > 0:
        bass_a_env[half:ramp_end] = np.linspace(1.0, 0.0, n_ramp, dtype=np.float32)[:, np.newaxis]
        bass_b_env[half:ramp_end] = np.linspace(0.0, target_bass_gain, n_ramp, dtype=np.float32)[:, np.newaxis]
    bass_a_env[ramp_end:] = 0.0
    tail_len = config.cf_frames - ramp_end
    if tail_len > 0:
        bass_b_env[ramp_end:] = np.linspace(target_bass_gain, 1.0, tail_len, dtype=np.float32)[:, np.newaxis]
    else:
        bass_b_env[ramp_end:] = 1.0
    return half, bass_a_env, bass_b_env


def _weighted_signal_level(signal):
    rms = float(np.sqrt(np.mean(np.square(signal, dtype=np.float64))))
    peak = float(np.max(np.abs(signal)))
    return {"rms": rms, "peak": peak,
            "dbfs_rms": 20 * math.log10(rms) if rms > 0 else None,
            "exact_zero": peak == 0.0}


def _weighted_blend_diagnostics(config, mixed, bands, envelopes, phase_boundaries,
                                raw_windows, scope):
    """Inspect actual EQ contributions without changing the mixed signal.

    This is exact pre-global sum evidence, not independent perceptual audibility
    or a new harmonic acceptance gate. Never promote uncertain raw harmony.
    """
    from .models import camelot_relation_score
    sr, frames = config.sr, config.cf_frames
    wanted = []
    for raw in raw_windows:
        if raw['status'] != 'measured_compatible':
            wanted.append((round(raw['start_s'] * sr), round(raw['end_s'] * sr)))
    base = {"scope": scope, "stage": "actual_eq_weighted_pre_global_dynamics",
            "musical_clearance": False, "independent_tuning": "not_measured",
            "total_frames": frames, "requested_frames": sum(b-a for a,b in wanted)}
    if not wanted:
        return dict(base, status="not_needed_no_raw_uncertain_windows", covered_frames=0, windows=[])
    if any(not (0 <= lo < hi <= frames) for lo, hi in wanted) or len(mixed) != frames:
        raise ValueError("Ungültiger gewichteter Diagnosebereich")
    step = max(1, round(2 * METER * 60.0 / config.bpm_a * sr))
    special = {0, frames, *phase_boundaries, *(i for pair in wanted for i in pair)}
    cuts = sorted(special | {i for i in range(step,frames,step)
                             if all(abs(i-j)>2 for j in special)})
    report = []
    covered = 0
    maximum_error = 0.0
    for lo, hi in zip(cuts, cuts[1:]):
        if hi <= lo or not any(lo >= a and hi <= b for a,b in wanted):
            continue
        def contribution(side):
            out, levels = None, {}
            for band in ('bass','mids','highs'):
                part = bands[side][band][lo:hi] * envelopes[side][band][lo:hi]
                levels[band] = _weighted_signal_level(part)
                out = part.copy() if out is None else out + part
            return out, levels
        a, levels_a = contribution('a')
        b, levels_b = contribution('b')
        expected = mixed[lo:hi]
        reconstructed = (a+b).astype(expected.dtype)
        error = float(np.max(np.abs(reconstructed - expected)))
        bound = float(np.finfo(expected.dtype).eps*8*max(1.0,float(np.max(np.abs(expected)))))
        if not math.isfinite(error) or error > bound:
            raise ValueError("Gewichtete Beiträge stimmen nicht mit EQ-Summe überein")
        maximum_error=max(maximum_error,error)
        covered += hi-lo
        def inspect(signal):
            level = _weighted_signal_level(signal)
            if level['exact_zero']:
                return {"level":level, "status":"exact_zero", "tonal":None}
            if len(signal) < sr:
                return {"level":level, "status":"too_short_for_tonal_estimate", "tonal":None}
            tonal = _measure_local_key(signal,sr)
            return {"level":level, "status":tonal['signal_status'], "tonal":tonal}
        ma, mb = inspect(a), inspect(b)
        ra, rb = ma['level']['rms'], mb['level']['rms']
        ta, tb = ma['tonal'], mb['tonal']
        relation=None
        if ta and tb and ta.get('key') and tb.get('key'):
            relation=camelot_relation_score(ta['key'],tb['key'],harmonic_strictness=7,allow_experimental=True)
        status = ('one_deck_absent_exact' if ra==0 or rb==0 else
                  'weighted_possible_clash' if relation is not None and relation<=15 else
                  'weighted_candidate_relation_unconfirmed' if relation is not None else
                  'weighted_percussive_dominance_unconfirmed' if 'percussive_dominant_unconfirmed' in (ma['status'],mb['status']) else
                  'dual_contribution_unconfirmed')
        report.append(dict(start_s=lo/sr,end_s=hi/sr,frames=hi-lo,deck_a=ma,deck_b=mb,
                           a_bands=levels_a,b_bands=levels_b,
                           relative_b_minus_a_db=20*math.log10(rb/ra) if ra>0 and rb>0 else None,
                           candidate_relation=relation,status=status,
                           reconstruction_max_abs_error=error,reconstruction_roundoff_bound=bound))
    if covered != base['requested_frames']:
        raise ValueError("Gewichtete Diagnose deckt nicht den angeforderten Bereich ab")
    return dict(base,status="diagnostic_only_unconfirmed",covered_frames=covered,
                max_abs_reconstruction_error=maximum_error,windows=report)


def _apply_eq_crossfade(
    seg_a: np.ndarray,       # (cf_frames, 2) float32 — Track A im Crossfade
    seg_b: np.ndarray,       # (cf_frames, 2) float32 — Track B im Crossfade
    config: EqCrossfadeConfig,
    *, weighted_observer=None,
) -> np.ndarray:
    """
    Wendet hochpraezise, echt verdrahtete EQ- und DSP-Effekte fuer DJ-Übergänge an.

    Fade-Envelopes:
      fo (fade_out): Track A verschwindet
      fi (fade_in):  Track B erscheint

    AUDIT-FIX C3 (2026-07-24): EQUAL-POWER (cos/sin) statt linear. Ein linearer
    Crossfade erzeugt bei nicht perfekt korrelierten Signalen in der Mitte ein
    hoerbares ~-3-dB-Lautheitsloch. Die Equal-Power-Kurven halten die
    Summenleistung fo^2 + fi^2 == 1 konstant. Betrifft die Hoehen im bass_swap,
    filter_ride/smooth_blend/breakdown_bridge und den Fallback-Crossfade.
    """
    _t = np.linspace(0.0, 1.0, config.cf_frames, dtype=np.float32)
    fo = np.cos(_t * (np.pi / 2.0)).astype(np.float32)[:, np.newaxis]
    fi = np.sin(_t * (np.pi / 2.0)).astype(np.float32)[:, np.newaxis]
    t_type = str(config.transition_type).lower()

    # Audit-Fix 2026-07-21: sosfiltfilt verlangt Segmentlaenge > padlen (~30-60
    # Samples). Bei extrem kurzem Crossfade (< ~1.5ms) crasht der Filter mit
    # "input vector x must be greater than padlen". Filtertypen erhalten dann
    # einen linearen Fallback; Cuttypen brauchen keinen Filter und bleiben als
    # Cut verdrahtet, auch bei sehr kurzen Übergängen.
    min_frames = min(len(seg_a), len(seg_b))
    if min_frames < 64 and t_type not in {"cold_cut", "drop_cut", "halftime_switch"}:
        return (seg_a * fo + seg_b * fi).astype(np.float32)

    if t_type == "bass_swap":
        # Bass (Tief) und Hoehen separat faden (klassischer EQ-Bass-Swap)
        sos_lp = _make_sos(config.bass_cutoff_hz, config.sr, 'low')
        sos_hp = _make_sos(config.bass_cutoff_hz, config.sr, 'high')

        highs_a = sosfiltfilt(sos_hp, seg_a, axis=0)
        highs_b = sosfiltfilt(sos_hp, seg_b, axis=0)
        bass_a  = sosfiltfilt(sos_lp, seg_a, axis=0)
        bass_b  = sosfiltfilt(sos_lp, seg_b, axis=0)

        # AUDIT-FIX R-09 (2026-07-24): Die hier vorher stehende Zeile
        # `mixed = highs_a * fo + highs_b * fi` erzeugte ein komplettes
        # Crossfade-langes Array, das 16 Zeilen weiter sofort ueberschrieben
        # wurde — reine Verschwendung, entfernt.

        # M6-Fix: echter Bass-Handover — harter Swap am Crossfade-Mittelpunkt
        # mit kurzer 50ms-Rampe gegen Klicks.
        half, bass_a_env, bass_b_env = _bass_handover_envelopes(bass_a, bass_b, config)
        mixed = bass_a * bass_a_env + bass_b * bass_b_env + highs_a * fo + highs_b * fi

    elif t_type == "pro_eq_swap":
        # 3-Band Linkwitz-Riley EQ Simulation mit Zero-Phase Filtering (sosfiltfilt)
        fc1 = config.bass_cutoff_hz
        fc2 = PRO_EQ_HIGH_HZ

        # Filter design
        sos_lp_low  = _make_sos(fc1, config.sr, 'low', order=2)
        sos_hp_high = _make_sos(fc2, config.sr, 'high', order=2)

        # AUDIT-FIX R-05 (2026-07-24): Mitten aus Rest bilden (seg - bass - highs)
        # statt zwei zusaetzlicher Filterpassagen (sos_hp_mid + sos_lp_mid) —
        # spart pro Track 2 von 4 Filterlaeufen und 2 float64-Vollkopien.
        bass_a = sosfiltfilt(sos_lp_low, seg_a, axis=0)
        highs_a = sosfiltfilt(sos_hp_high, seg_a, axis=0)
        mids_a = seg_a - bass_a - highs_a

        bass_b = sosfiltfilt(sos_lp_low, seg_b, axis=0)
        highs_b = sosfiltfilt(sos_hp_high, seg_b, axis=0)
        mids_b = seg_b - bass_b - highs_b

        # Envelopes
        # Lows (Bass-Swap auf der Haelfte mit 50ms Rampe)
        half, bass_a_env, bass_b_env = _bass_handover_envelopes(bass_a, bass_b, config)

        # Mids: Equal-Power (cos/sin) ueber den gesamten Crossfade mit Pegel-Angleichung
        rms_mids_a = float(np.sqrt(np.mean(mids_a[:half] ** 2))) if half > 0 else 0.0
        rms_mids_b = float(np.sqrt(np.mean(mids_b[half:] ** 2))) if half < config.cf_frames else 0.0
        target_mids_gain = 1.0
        if rms_mids_a > 1e-4 and rms_mids_b > 1e-4:
            target_mids_gain = float(np.clip(rms_mids_a / rms_mids_b, 0.63, 1.58))
        mids_a_env = fo
        mids_b_env = fi * np.linspace(target_mids_gain, 1.0, config.cf_frames, dtype=np.float32)[:, np.newaxis]

        # Highs (Asymmetrischer Tausch: A voll bis 1/4, B voll ab 3/4 mit Pegel-Angleichung)
        rms_highs_a = float(np.sqrt(np.mean(highs_a[:half] ** 2))) if half > 0 else 0.0
        rms_highs_b = float(np.sqrt(np.mean(highs_b[half:] ** 2))) if half < config.cf_frames else 0.0
        target_highs_gain = 1.0
        if rms_highs_a > 1e-4 and rms_highs_b > 1e-4:
            target_highs_gain = float(np.clip(rms_highs_a / rms_highs_b, 0.63, 1.58))

        quarter = config.cf_frames // 4
        three_quarters = 3 * quarter
        len_in = max(1, three_quarters - quarter)
        # Fade-Fortschritt 0..1 innerhalb des Fensters [1/4 .. 3/4]
        prog = np.linspace(0.0, 1.0, len_in, dtype=np.float32)[:, np.newaxis]

        highs_a_env = np.ones((config.cf_frames, 1), dtype=np.float32)
        highs_b_env = np.zeros((config.cf_frames, 1), dtype=np.float32)
        highs_a_env[quarter:three_quarters] = np.cos(prog * (np.pi / 2.0))
        highs_a_env[three_quarters:] = 0.0
        highs_b_env[quarter:three_quarters] = (
            np.sin(prog * (np.pi / 2.0)) * np.linspace(target_highs_gain, 1.0, len_in, dtype=np.float32)[:, np.newaxis]
        )
        highs_b_env[three_quarters:] = 1.0

        # Rekonstruktion
        mixed = (bass_a * bass_a_env + bass_b * bass_b_env +
                 mids_a * mids_a_env + mids_b * mids_b_env +
                 highs_a * highs_a_env + highs_b * highs_b_env)

    elif t_type == "filter_ride" or t_type == "smooth_blend":
        # Hochpass- bzw. Tiefpass-Filterung zur Vermeidung von Frequenzüberlagerungen
        if t_type == "filter_ride":
            # Hochpass auf Track A simuliert einen Filter-Sweep beim Ausblenden
            sos_hp_a = _make_sos(FILTER_RIDE_HP_HZ, config.sr, 'high')
            filtered_a = sosfiltfilt(sos_hp_a, seg_a, axis=0)
            filtered_a = _apply_filter_ramp(seg_a, filtered_a, config.sr)
            mixed = filtered_a * fo + seg_b * fi
        else:
            # smooth_blend: Tiefpass auf Track A waehrend Track B einfadet
            sos_lp_a = _make_sos(SMOOTH_BLEND_LP_HZ, config.sr, 'low')
            filtered_a = sosfiltfilt(sos_lp_a, seg_a, axis=0)
            filtered_a = _apply_filter_ramp(seg_a, filtered_a, config.sr)
            mixed = filtered_a * fo + seg_b * fi

    elif t_type in {"cold_cut", "halftime_switch"}:
        # Harter Cut in der Mitte — AUDIT-FIX R-06 (2026-07-24): mit 3ms
        # Mikro-Fade um die Schnittstelle gegen den sonst garantierten Klick
        # (Amplitudensprung A->B = breitbandiger Impuls). Half/Double wird nach
        # dem bereits angewendeten Tempo-Stretch hier als Taktwechsel geschnitten;
        # ein Equal-Power-Blend würde die Kick überlagern.
        half = config.cf_frames // 2
        mixed = np.zeros_like(seg_a)
        mixed[:half] = seg_a[:half]
        mixed[half:] = seg_b[half:]
        mf = min(int(0.003 * config.sr), half, config.cf_frames - half)
        if mf > 0:
            ramp = np.linspace(1.0, 0.0, mf, dtype=np.float32)[:, np.newaxis]
            mixed[half - mf:half] = (
                seg_a[half - mf:half] * ramp + seg_b[half - mf:half] * (1.0 - ramp)
            )

    elif t_type == "drop_cut":
        # Track A blendet bis zur Mitte aus, dann bricht Track B ein.
        # AUDIT-FIX R-06: kurzer Mikro-Fade am Einsatzpunkt von B gegen Klick.
        half = config.cf_frames // 2
        fo_half = np.linspace(1.0, 0.0, half, dtype=np.float32)[:, np.newaxis]
        mixed = np.zeros_like(seg_a)
        mixed[:half] = seg_a[:half] * fo_half
        mixed[half:] = seg_b[half:]
        mf = min(int(0.003 * config.sr), config.cf_frames - half)
        if mf > 0:
            ramp_in = np.linspace(0.0, 1.0, mf, dtype=np.float32)[:, np.newaxis]
            mixed[half:half + mf] = seg_b[half:half + mf] * ramp_in

    elif t_type == "echo_out":
        # Track A bekommt ein Echo-Delay-Feedback, waehrend Track B einfadet.
        mixed = seg_b * fi

        # AUDIT-FIX R-04 (2026-07-24): Delay ist jetzt BEAT-synchron zu Track A
        # (vorher fix 0.5 s = bei 120 BPM ein ganzer Beat, bei 138 BPM 65 ms
        # Drift pro Reflexion -> hoerbares Flamming). Ein Beat = 60/bpm.
        beat_sec = 60.0 / config.bpm_a if config.bpm_a > 0 else 0.5
        delay_samples = max(1, int(beat_sec * config.sr))
        echo_signal = seg_a.copy()

        # 3 Echo-Reflektionen mit Daempfung (Feedback)
        for i in range(1, 4):
            shift = i * delay_samples
            if shift < len(echo_signal):
                echo_signal[shift:] += seg_a[:-shift] * (0.45 ** i)

        # AUDIT-FIX R-04: Pegel normieren — die kohaerente Summe erreichte bis
        # 1.74x (1 + 0.45 + 0.2 + 0.09) und loeste bei -14 dBRMS Clipping aus.
        echo_signal *= (1.0 / 1.74)
        mixed += echo_signal * fo

    elif t_type == "breakdown_bridge":
        # Bass aus Track A sofort komplett rausfiltern, um Platz fuer Track B zu machen
        sos_hp = _make_sos(BREAKDOWN_HP_HZ, config.sr, 'high')
        highs_a = sosfiltfilt(sos_hp, seg_a, axis=0)
        highs_a = _apply_filter_ramp(seg_a, highs_a, config.sr)
        mixed = highs_a * fo + seg_b * fi

    else:
        # Standard-Fallback bei unkonfigurierten Typen: linearer Crossfade
        mixed = seg_a * fo + seg_b * fi

    result = mixed.astype(np.float32)
    if weighted_observer is not None and t_type == "pro_eq_swap":
        # Reuse this actual EQ's arrays and exact gain envelopes; no second
        # filter/render or whole-deck copy. Observer never modifies audio.
        weighted_observer(
            result,
            {'a':{'bass':bass_a,'mids':mids_a,'highs':highs_a},
             'b':{'bass':bass_b,'mids':mids_b,'highs':highs_b}},
            {'a':{'bass':bass_a_env,'mids':mids_a_env,'highs':highs_a_env},
             'b':{'bass':bass_b_env,'mids':mids_b_env,'highs':highs_b_env}},
            (quarter, half, min(half+max(1,int(.05*config.sr)),config.cf_frames), three_quarters),
        )
    return result


# ---------------------------------------------------------------------------
# Direkt ausfuehrbar fuer schnellen Smoke-Test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("transition_renderer — Smoke-Test mit synthetischen Daten")

    # Synthetischen Stereo-Sinus erzeugen und als WAV schreiben
    test_sr = 44100
    duration = 60.0  # 1 Minute pro Test-Track
    t = np.linspace(0, duration, int(test_sr * duration), endpoint=False)
    track_a_data = (np.sin(2 * np.pi * 440 * t) * 0.5).astype(np.float32)
    track_b_data = (np.sin(2 * np.pi * 528 * t) * 0.5).astype(np.float32)
    track_a_stereo = np.stack([track_a_data, track_a_data], axis=1)
    track_b_stereo = np.stack([track_b_data, track_b_data], axis=1)

    with tempfile.TemporaryDirectory(prefix="hpg-renderer-smoke-") as tmp:
        path_a = os.path.join(tmp, "hpg_test_track_a.wav")
        path_b = os.path.join(tmp, "hpg_test_track_b.wav")
        out_path = os.path.join(tmp, "hpg_smoke_test_preview.wav")

        sf.write(path_a, track_a_stereo, test_sr, subtype='PCM_16')
        sf.write(path_b, track_b_stereo, test_sr, subtype='PCM_16')

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 40.0,
            mix_in_sec      = 5.0,
            crossfade_sec   = 16.0,
            transition_type = "bass_swap",
            pre_roll_sec    = 10.0,
            post_roll_sec   = 10.0,
        )

        result = render_transition_clip(spec, out_path)
        file_info = sf.info(result)
        print(f"  Output: {result}")
        print(f"  Dauer:  {file_info.duration:.1f}s")
        print(f"  Kanaele: {file_info.channels}")
        print(f"  Sample-Rate: {file_info.samplerate} Hz")

        expected_dur = spec.pre_roll_sec + spec.crossfade_sec + spec.post_roll_sec
        assert abs(file_info.duration - expected_dur) < 0.5, \
            f"Erwartete Dauer {expected_dur}s, bekommen {file_info.duration:.1f}s"
        print(f"  Smoke-Test BESTANDEN (Erwartete Dauer: ~{expected_dur:.0f}s)")
