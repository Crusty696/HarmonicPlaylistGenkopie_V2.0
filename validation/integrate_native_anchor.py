"""Repair dependent anchor/phrase fields using the app's real resolvers."""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hpg_core import analysis as a, caching
from hpg_core.downbeat import BeatgridValidation, BeatgridWindowDiagnostic
from hpg_core.ai_models.native_phrase_adapter import analyze_track_phrases


def prepare_context(context, track):
    """Uebernimmt native BPM nur aus angenommenen Ergebnissen mit Validierung."""
    accepted = bool(context.get('accepted'))
    context['accepted'] = accepted
    validation = context.get('validation')
    if accepted and validation is None:
        raise ValueError('accepted native context without validation')
    if validation is not None:
        validation['window_diagnostics'] = tuple(BeatgridWindowDiagnostic(**row) for row in validation['window_diagnostics'])
        context['validation'] = BeatgridValidation(**validation)
    if accepted:
        track.bpm = context['analysis']['bpm']
    return context


def main():
    root =Path(os.environ.get('HPG_REPAIR_EVIDENCE', str(Path(os.environ['TEMP']) / 'hpg-repair-eight-20261118')))
    importer = a.get_rekordbox_importer()
    for name in sys.argv[1:] or ('SnowWhite', 'First', 'LadyBoy'):
        started = time.monotonic()
        track = caching.dict_to_track(json.loads((root / ('First.complete.json' if name == 'First' else f'{name}.json')).read_text(encoding='utf8')))
        context = json.loads((root / f'{name}.native-context.json').read_text(encoding='utf8'))
        old_bpm = track.bpm
        context = prepare_context(context, track)
        data =importer.get_track_data(track.filePath)
        grid = importer.get_beatgrid(track.filePath) if data else []
        limit = a.LIBROSA_FAST_PATH_DURATION if track.analysis_mode.startswith('rekordbox') else a.LIBROSA_MAX_DURATION
        y, sr = a._load_analysis_audio(track.filePath, duration=limit)
        if track.bpm != old_bpm:
            genre = a.classify_genre(y, sr, track.bpm, track.bass_intensity, track.genre)
            track.detected_genre = genre.genre
            track.genre_confidence = genre.confidence
            track.genre_source = genre.source
            track.danceability = a.calculate_danceability(y[:int(a.FEATURE_WINDOW_DURATION * sr)], sr, track.bpm)
        phrase_unit = a.GENRE_PHRASE_UNITS.get(track.detected_genre, 8)
        if track.bpm != old_bpm:
            track.phrase_unit = phrase_unit
        windows = track.neural_analysis.get('beat_windows', [])
        values = a._resolve_track_anchor(track.filePath, track.duration, track.bpm, y, sr, grid, windows,
            reference_bpm=data.bpm if data else None, phrase_unit=phrase_unit,
            reference_path_match=getattr(data, 'path_match', 'unknown'), native_context=context)
        anchor, confidence, source, validation, downbeat, details, decision, phrase_estimate = values
        track.first_downbeat, track.downbeat_confidence, track.beatgrid_source = anchor, confidence, source
        blocked = a.bar_position_usage_blocked(decision)
        track.bar_position_status = a._classify_bar_position_status(source, confidence, context['accepted'], blocked, decision.get('bar_position_comparison'))
        usable = validation.status == 'verified' and (confidence >= a.DOWNBEAT_RELIABLE_MIN or context['accepted'])
        phase_usable = a._phrase_phase_usable(source, track.bar_position_status, blocked, usable)
        pssi = source == 'rekordbox' and validation.status == 'verified' and not blocked
        track.phrases = importer.get_phrases(track.filePath, duration=track.duration) if pssi and data else []
        if usable and not blocked:
            track.first_phrase, track.phrase_confidence = phrase_estimate or a.estimate_first_phrase(y, sr, track.bpm, anchor, phrase_unit)
        else:
            track.first_phrase, track.phrase_confidence = a.MIX_POINT_UNSET, 0.
        track.beatgrid_status = validation.status
        track.beatgrid_windows_checked = validation.windows_checked
        track.beatgrid_max_phase_error_ms = validation.max_phase_error_ms
        track.native_beat_analysis = context.get('analysis')
        track.native_phrase_analysis = analyze_track_phrases(track.filePath,
            bpm=track.bpm, duration=track.duration, first_downbeat=anchor,
            grid_usable=usable and phase_usable, usage_blocked=blocked,
            imported_phrases=track.phrases, reference_grid=grid, grid_source=source,
            native_beat_analysis=context['analysis'] if context['accepted'] else None,
            key_note=track.keyNote, key_mode=track.keyMode)
        track.measurement_diagnostics = a.measurement_snapshot(downbeat, validation,
            decode_failures=details.get('decode_failures', ()), anchor_decision=decision,
            phrase_unit_diagnostic=track.measurement_diagnostics['phrase_unit'],
            native_grid_diagnostic=context.get('decision'))
        # Intermediate: structure/cue fields are deliberately rederived before persistence.
        result = dict(vars(track))
        (root / f'{name}.anchor-fixed.json').write_text(json.dumps(result), encoding='utf8')
        print(json.dumps(dict(name=name, seconds=time.monotonic()-started, bpm=track.bpm,
            anchor=anchor, grid=track.beatgrid_status, bar=track.bar_position_status,
            native=context.get('decision'), phrases=track.native_phrase_analysis.get('status'))), flush=True)


if __name__ == '__main__':
    main()
