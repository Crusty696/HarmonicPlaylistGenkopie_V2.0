"""Persistenzvertrag der nativen Phrasenzusatzanalyse.

Der Erzeuger (Rekordbox-EXE) ist ausgebaut: HPG ruft weder rekordbox.exe noch
andere Rekordbox-Binaerdateien auf. Neue Ergebnisse tragen deshalb immer den
Status 'skipped' oder 'disabled' ohne Phrasen. Die Pruefung gespeicherter
Ergebnisse bleibt als reine Python-Pruefung erhalten. Ein 'ok'-Ergebnis gilt nur
mit der vollstaendigen Herkunft des frueheren 7.2.19-Laufs (native_provenance,
Textvergleich); sonst ist es ungueltig und wird wie ein abgeschalteter Weg
behandelt.
"""
from __future__ import annotations

import math

from . import native_provenance as provenance
from .native_key import native_key_index
from .reader_contract import READER_BACKENDS


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def valid_native_flags(flags):
    """Gespeicherte Flags: drei 0/1-Werte, die letzten beiden gleich."""
    return (type(flags) in (tuple, list) and len(flags) == 3
            and all(type(flag) is int and flag in (0, 1) for flag in flags)
            and flags[1] == flags[2])


def _normalize_grid_origin(times, positions, *, bpm):
    """Ergänzt Takte vor dem ersten Treffer bis zum nativen Offsetbereich.

    Der native Generator nimmt nur einen gerundeten Startoffset unter einer
    Beatperiode an. Ein verifiziertes Grid kann wegen Stille, Rundung oder
    eines späten ersten Treffers davor liegen. Fehlende Ticks werden rückwärts
    aus derselben Periode und Taktphase abgeleitet; vorhandene Gridpunkte
    bleiben erhalten.
    """
    if (not times or not positions or not _finite_number(bpm) or bpm <= 0
            or type(times[0]) not in (int, float) or not math.isfinite(times[0])
            or type(positions[0]) is not int or not 1 <= positions[0] <= 4):
        return times, positions, 0
    period = 60.0 / bpm
    bpm_hundredths = int(math.floor(bpm * 100 + .5))
    native_period_ms = 6000000.0 / bpm_hundredths
    prepend_count = max(0, int(math.floor(times[0] / period)))
    while prepend_count <= 120001:
        candidate_offset = times[0] - prepend_count * period
        offset_ms = int(math.floor(candidate_offset * 1000 + .5))
        if 0 <= offset_ms < native_period_ms:
            break
        prepend_count += 1
    if prepend_count > 120001:
        return times, positions, 0
    if prepend_count == 0:
        return times, positions, 0
    prefix_times = [times[0] - step * period
                    for step in range(prepend_count, 0, -1)]
    if prefix_times and -.006 <= prefix_times[0] < 0:
        prefix_times[0] = 0.0
    prefix_positions = [(positions[0] - step - 1) % 4 + 1
                        for step in range(prepend_count, 0, -1)]
    return prefix_times + times, prefix_positions + positions, prepend_count


def analyze_track_phrases(path, *, imported_phrases, key_note='', key_mode='', **unused):
    """Liefert den Zusatzstatus der nativen Phrasen; es gibt keinen Erzeuger mehr.

    Importierte PSSI-Phrasen behalten Vorrang ('skipped'). Sonst ist der native
    Weg abgeschaltet ('disabled'). path und die uebrigen Rasterangaben bleiben
    nur wegen der unveraenderten Aufrufer im Namensraum und werden nicht gelesen.
    """
    key_index = native_key_index(key_note, key_mode)
    key_source = ('hpg_key_native_table' if key_index is not None
                  else 'native_unknown_fallback_zero')
    snapshot = dict(version=7, status='skipped', reason='imported_phrases_preferred',
        source='rekordbox_native_phrase_generator', contract=None,
        executable_sha256=None, phrases=[], input_grid={},
        terminal_boundary_source='native_terminal_beat', key_source=key_source,
        reader_backend=None, native_flags=None)
    if not imported_phrases:
        snapshot.update(status='disabled', reason='disabled_by_configuration')
    return snapshot


def validate_snapshot(value, *, duration, grid_verified, usage_blocked):
    """Persistenzvertrag ohne Ausführung oder Laden nativen Codes.

    contract und executable_sha256 sind gespeicherte Herkunftsangaben alter
    Laeufe (Text) oder leer; sie werden nicht gegen Binaerdateien geprueft.
    """
    if value == {}:
        return
    fields = {'version', 'status', 'reason', 'source', 'contract', 'executable_sha256',
              'phrases', 'input_grid', 'terminal_boundary_source', 'key_source', 'reader_backend',
              'native_flags'}
    if (type(value) is not dict or set(value) != fields
            or type(value['version']) is not int or value['version'] != 7
            or value['source'] != 'rekordbox_native_phrase_generator'
            or any(value[key] is not None and type(value[key]) is not str
                   for key in ('contract', 'executable_sha256'))
            or value['terminal_boundary_source'] != 'native_terminal_beat'
            or value['key_source'] not in ('native_unknown_fallback_zero', 'hpg_key_native_table')
            or (value['native_flags'] is not None
                and not valid_native_flags(value['native_flags']))
            or type(value['phrases']) is not list or type(value['input_grid']) is not dict):
        raise ValueError('Invalid native phrase snapshot')
    if value['status'] != 'ok':
        if (value['status'] not in ('disabled', 'skipped', 'unavailable')
                or type(value['reason']) is not str or not value['reason']
                or value['phrases'] or value['input_grid'] or value['reader_backend'] is not None):
            raise ValueError('Invalid native phrase failure')
        return
    if (value['contract'] != provenance.PHRASE_CONTRACT
            or value['executable_sha256'] != provenance.EXECUTABLE_SHA256):
        raise ValueError('Native phrases lack complete provenance')
    if (value['native_flags'] is None or value['native_flags'][0]
            or value['reason'] is not None or not grid_verified or usage_blocked
            or value['reader_backend'] not in READER_BACKENDS):
        raise ValueError('Native phrases require usable verified grid')
    from ..rekordbox_phrases import phrase_label
    phrases, grid = value['phrases'], value['input_grid']
    keys = {'bpm_hundredths', 'offset_ms', 'bar_position', 'key_index', 'basis',
            'beat_count', 'first_tick_s', 'last_tick_s', 'terminal_beat',
            'origin_extension_beats', 'source_beat_count'}
    if (set(grid) != keys or grid['basis'] not in
            ('verified_rekordbox_grid', 'hpg_verified_constant_grid',
             'native_verified_audio_grid')
            or any(type(grid[key]) is not int for key in
                ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index', 'beat_count', 'terminal_beat',
                 'origin_extension_beats', 'source_beat_count'))
            or not 1 <= grid['bpm_hundredths'] <= 100000
            or not 0 <= grid['offset_ms'] <= 6000000 / grid['bpm_hundredths']
            or not 1 <= grid['bar_position'] <= 4 or not 0 <= grid['key_index'] < 24
            or (value['key_source'] == 'native_unknown_fallback_zero' and grid['key_index'] != 0)
            or not 32 <= grid['beat_count'] <= 120001
            or not 32 <= grid['source_beat_count'] <= grid['beat_count']
            or grid['origin_extension_beats'] != grid['beat_count'] - grid['source_beat_count']
            or not 1 < grid['terminal_beat'] <= grid['beat_count'] + 1
            or any(not _finite_number(grid[key])
                   for key in ('first_tick_s', 'last_tick_s'))
            or not 0 <= grid['first_tick_s'] < grid['last_tick_s'] <= duration
            or not 1 <= len(phrases) <= 65535):
        raise ValueError('Invalid native phrase input grid')
    previous = None
    period = 6000. / grid['bpm_hundredths']
    if (abs(grid['offset_ms']/1000 - grid['first_tick_s']) > .006
            or abs(grid['offset_ms']/1000 + (grid['beat_count']-1)*period - grid['last_tick_s']) > .006):
        raise ValueError('Native phrase grid geometry mismatch')
    for phrase in phrases:
        if (type(phrase) is not dict or set(phrase) != {'start_s', 'end_s', 'kind', 'mood', 'fill', 'label'}
                or any(not _finite_number(phrase[k]) for k in ('start_s', 'end_s'))
                or not 0 <= phrase['start_s'] < phrase['end_s'] <= duration
                or (previous is not None and phrase['start_s'] != previous)
                or type(phrase['kind']) is not int or not 1 <= phrase['kind'] <= 10
                or type(phrase['mood']) is not int or phrase['mood'] not in (1, 2, 3)
                or type(phrase['fill']) is not int or phrase['fill'] not in (0, 1)
                or phrase['label'] != phrase_label(phrase['mood'], phrase['kind'])):
            raise ValueError('Invalid native phrase interval')
        beat_index = round((phrase['start_s'] - grid['offset_ms']/1000) / period)
        if (not 0 <= beat_index < grid['beat_count']
                or abs(phrase['start_s'] - (grid['offset_ms']/1000 + beat_index*period)) > .006):
            raise ValueError('Native phrase outside input grid')
        previous = phrase['end_s']
    terminal_s = grid['offset_ms']/1000 + (grid['terminal_beat']-1)*period
    if abs(previous - terminal_s) > .006:
        raise ValueError('Native phrase terminal policy mismatch')
