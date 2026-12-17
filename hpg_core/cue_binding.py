"""Bindet lokale Cue-Scores an ihre Quelle, Modellversion und Phrasen."""

import hashlib
import json
import math
import os


def _cue_phrase_identities(phrases):
    """Phrase-Kandidatenidentität in Originalreihenfolge, ohne Zeitrundung."""
    try:
        result = []
        for index, phrase in enumerate(phrases):
            start, end = phrase['start_s'], phrase['end_s']
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end):
                return None
            categories = tuple(phrase[key] for key in ('kind', 'mood', 'fill'))
            if any(type(value) is not int for value in categories):
                return None
            result.append((index, start, end, *categories))
        return tuple(result)
    except (TypeError, KeyError):
        return None


def _bind_cue_scores(phrases, source_signature, verified):
    from .ai_models.cue_predictor import MODEL_HASHES, PREPROCESS_VERSION
    identity = _cue_phrase_identities(phrases)
    return dict(phrases=identity, source_signature=source_signature,
                model_hashes=dict(MODEL_HASHES), preprocess_version=PREPROCESS_VERSION,
                valid=verified is True and identity is not None
                      and type(source_signature) is str and bool(source_signature))


def _cue_source_signature(file_path, rekordbox_signature):
    """Bindet Cue-Ergebnisse an Dateiänderungen und optionalen RB-Import."""
    try:
        path = os.path.normcase(os.path.abspath(os.path.normpath(str(file_path))))
        stat = os.stat(path)
        identity = (path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                    stat.st_dev, stat.st_ino, str(rekordbox_signature or ''))
        return hashlib.sha256(json.dumps(identity, ensure_ascii=True,
            separators=(',', ':')).encode('utf8')).hexdigest()
    except (OSError, TypeError, ValueError):
        return ''


def _cue_candidates_for_structure(*, phrases, pssi_grid_usable,
                                  native_phrase_analysis, phrase_phase_usable,
                                  pssi_grid_verified):
    """Wählt verifizierte Cue-Modellkandidaten mit PSSI-Vorrang.

    Native Phrase-Ausgaben sind zulässig, wenn ihr Grid bereits für die
    Phrasenphase freigegeben wurde. Ungeprüfte Kandidaten öffnen keinen
    Modellkontext.
    """
    if pssi_grid_usable and pssi_grid_verified and phrases:
        return phrases, True
    if (phrase_phase_usable and type(native_phrase_analysis) is dict
            and native_phrase_analysis.get('status') == 'ok'):
        candidates = native_phrase_analysis.get('phrases')
        if type(candidates) is list and candidates:
            return candidates, True
    return None, False


def _bound_cue_scores(phrases, source_signature, binding, windows):
    """Nur eindeutige gebundene Phrase-Erfolge nutzen; Ausfälle bleiben neutral."""
    from .ai_models.cue_predictor import MODEL_HASHES, PREPROCESS_VERSION, CUE_SCORE_SOURCE
    identity = _cue_phrase_identities(phrases)
    if (not binding or binding.get('valid') is not True or identity is None
            or binding.get('phrases') != identity or binding.get('source_signature') != source_signature
            or binding.get('model_hashes') != MODEL_HASHES or binding.get('preprocess_version') != PREPROCESS_VERSION):
        return {}
    from collections import Counter
    counts = Counter(item[1:] for item in identity)
    successes, ambiguous = {}, set()
    for window in windows:
        if window.get('status') != 'evaluated':
            continue
        seen = set()
        for result in window.get('results', []):
            index = result.get('index')
            if type(index) is not int or not 0 <= index < len(identity):
                continue
            if index in seen:
                ambiguous.add(index)
            seen.add(index)
            if result.get('status') != 'ok':
                continue
            score = result.get('raw_score')
            if (counts[identity[index][1:]] != 1 or type(score) not in (int, float)
                    or not math.isfinite(score) or result.get('model_hashes') != binding['model_hashes']
                    or result.get('preprocess_version') != binding['preprocess_version']
                    or result.get('source') != CUE_SCORE_SOURCE):
                ambiguous.add(index)
                continue
            if index in successes and successes[index] != score:
                ambiguous.add(index)
            successes[index] = float(score)
    return {index: score for index, score in successes.items() if index not in ambiguous}
