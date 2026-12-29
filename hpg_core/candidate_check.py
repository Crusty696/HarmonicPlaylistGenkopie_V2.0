"""Prüft die angebotenen Kandidaten des offenen Sets im Hintergrund am Ton.

Die Messung ist dieselbe wie bei der Übernahme. Sie ändert weder Set noch
Kandidatenwahl, sondern meldet je Mixpunkt nur bestanden oder den Grund.
"""
from collections import deque
from contextlib import suppress
from itertools import count
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QThread, pyqtSignal

from .candidate_path import _check_cancel
from .transition_renderer import TransitionClipSpec, TransitionSourceError, _source_state

logger = logging.getLogger(__name__)
MAX_FAILURES = 3  # So viele Abbrüche hintereinander beenden die Prüfung.


def _plans(result, index, known, cancel_check):
    """Ungeprüfte Mixpunkte einer Kante mit ihrem Plan, dazu die nicht planbaren.

    Der gewählte Vorschlag behält seinen gespeicherten Plan. Alle anderen
    bekommen den Plan, den die Übernahme prüfen würde.
    """
    from .playlist import _build_generation_result, _candidate_timing, _rank_fixed_boundaries

    edge, pair = result.boundaries[index], result.occurrences[index:index + 2]
    context, choices = result.scoring_context_dict(), result.candidate_choice_snapshot_dict()
    offers = {_candidate_timing(c): c for c in reversed(edge.snapshots) if _candidate_timing(c) not in known}
    active, plans = result.recommendations[index].plan, {}
    if active is not None:
        timing = active.mix_out_a, active.mix_in_b, active.overlap
        if timing in offers:
            plans[timing] = active

    def rank(**options):
        ranked, maps, saved = _rank_fixed_boundaries(
            pair, result.bpm_tolerance, context, choices, cancel_check, 30, render_reserve=True, **options)
        for candidate in ranked[0]:
            timing = _candidate_timing(candidate)
            if timing not in offers or timing in plans or offers[timing].blend_bars != candidate.blend_bars:
                continue
            plan = _build_generation_result(
                run_id=result.run_id, mode=result.mode, occurrences=pair, input_tracks=2,
                invalid_bpm_excluded=0, bpm_tolerance=result.bpm_tolerance, context=context,
                choice_snapshot=choices, cancel_check=cancel_check, include_dj_notes=False,
                ranked_boundaries=(((candidate,),), maps, saved)).recommendations[0].plan
            if plan is not None:
                plans[timing] = plan

    if offers.keys() - plans.keys():
        rank(preferred={0: edge.selected} if edge.selected is not None else {})
    if offers.keys() - plans.keys():
        # Die Suche bietet auch Punkte jenseits der gekürzten Rangliste an.
        rank(exhaustive=True)
    order = dict.fromkeys(t for c in edge.snapshots if (t := _candidate_timing(c)) in offers)
    return deque((t, plans[t]) for t in order if t in plans), [t for t in order if t not in plans]


def check_offered_candidates(result, records, states, focus, report, skip, cancel_check):
    """Misst alle offenen Kandidaten, die der Kante ``focus()`` jeweils zuerst.

    ``records`` sind die bisherigen Prüfergebnisse. ``states`` hält je Datei den
    Stand fest, für den die Mixpunkte gelten. Er wird nur ergänzt, nie ersetzt.
    ``report`` erhält Kante, Mixpunkt, Grund (None = bestanden) und Dateistände,
    ``skip`` Kante, Mixpunkt (None = alle übrigen) und warum nicht gemessen wurde.
    """
    from . import verified_playlist

    # Ohne Abbruch dazwischen, sonst gälte nach einer Pause ein später getauschter Stand.
    for track in result.tracks:
        if track.filePath not in states:
            states[track.filePath] = _source_state(track.filePath, probe=True)

    waiting = dict.fromkeys(edge.index for edge in result.boundaries if edge.snapshots)

    def sources(index):
        return tuple(states[t.filePath] for t in result.tracks[index:index + 2])

    def blocked(index):
        """Grund, falls die Mixpunkte nicht zu den vorhandenen Dateien gehören."""
        now = tuple(_source_state(t.filePath, probe=True) for t in result.tracks[index:index + 2])
        if None in now:
            return "Eine Musikdatei fehlt oder ist nicht lesbar"
        if None in sources(index):
            return "Eine Musikdatei fehlte beim Öffnen der Liste"
        if now != sources(index):
            return "Eine Musikdatei wurde seit dem Erstellen der Liste geändert"
        return None

    def queue(index):
        if waiting[index] is None:
            _check_cancel(cancel_check)
            waiting[index] = deque()
            try:
                if reason := blocked(index):
                    skip(index, None, reason)
                    return waiting[index]
                edge = result.boundaries[index]
                record = records.get((edge.from_occurrence_id, edge.to_occurrence_id))
                known = (record.passed | record.timings.keys()
                         if record is not None and record.sources == sources(index) else ())
                waiting[index], unplanned = _plans(result, index, known, cancel_check)
                for timing in unplanned:
                    skip(index, timing, "Nach den heutigen Regeln lässt sich dieser Vorschlag nicht mehr planen")
            except Exception as error:
                if isinstance(error, InterruptedError) and cancel_check():
                    raise
                logger.exception("Kandidaten für Übergang %d→%d nicht planbar", index + 1, index + 2)
                skip(index, None, "Bei der Vorbereitung ist ein Fehler aufgetreten")
        return waiting[index]

    def ahead(current):
        for index in (current, *(i for i in tuple(waiting) if i != current)):
            for _, plan in tuple(queue(index)):
                yield TransitionClipSpec.from_plan(plan, *result.tracks[index:index + 2])

    failures = 0
    while waiting and failures < MAX_FAILURES:
        active = None
        try:
            with (TemporaryDirectory(prefix="hpg-candidate-check-", ignore_cleanup_errors=True) as folder,
                  verified_playlist._render_session(True, cancel_check) as session):
                render = verified_playlist._skip_dead_deck_a_windows(session)
                for number in count():
                    if not waiting:
                        break
                    # Je Messung ein eigener Pfad: Nach einem Zeitlimit schreibt der alte Prozess evtl. noch.
                    clip = Path(folder) / f"{number}.wav"
                    _check_cancel(cancel_check)
                    index = focus()
                    if index not in waiting:
                        index = next(iter(waiting))
                    if not queue(index):
                        del waiting[index]
                        continue
                    if reason := blocked(index):
                        skip(index, None, reason)
                        del waiting[index]
                        continue
                    timing, plan = waiting[index].popleft()
                    active = index, timing
                    session.upcoming = ahead(index)
                    try:
                        passed, evidence = verified_playlist._render_with_evidence(
                            render, clip, plan, *result.tracks[index:index + 2])
                    except TransitionSourceError as error:
                        logger.warning("Kandidatenprüfung für Übergang %d→%d nicht möglich: %s",
                                       index + 1, index + 2, error)
                        skip(index, None, blocked(index) or "Eine Musikdatei war nicht lesbar")
                        del waiting[index]
                        continue
                    except TimeoutError as error:
                        logger.warning("Kandidat an Übergang %d→%d nicht geprüft: %s", index + 1, index + 2, error)
                        skip(index, timing, "Die Messung hat zu lange gedauert")
                        continue
                    with suppress(OSError):  # Virenscanner halten Dateien kurz fest, der Ordner wird am Ende geräumt.
                        clip.unlink()
                    if reason := blocked(index):
                        skip(index, None, reason)
                        del waiting[index]
                        continue
                    report(index, timing, None if passed else evidence["rejection"], sources(index))
                    active, failures = None, 0
        except Exception as error:
            if isinstance(error, InterruptedError) and cancel_check():
                raise
            # Ein abgestürzter Tonprozess macht die ganze Sitzung unbrauchbar. Eine neue misst weiter.
            logger.exception("Kandidatenprüfung unterbrochen")
            failures += 1
            if active is not None:
                skip(*active, "Bei der Messung ist ein Fehler aufgetreten")
    for index in waiting:
        skip(index, None, "Die Prüfung wurde nach mehreren Fehlern beendet")
    for edge in result.boundaries:
        _check_cancel(cancel_check)
        # Fertige Zeichen verlieren ihre Gültigkeit, wenn die Datei inzwischen eine andere ist.
        if edge.snapshots and (reason := blocked(edge.index)):
            skip(edge.index, None, reason)


class CandidateCheckWorker(QThread):
    """Läuft neben der Bedienung und weicht jeder Arbeit, die David startet."""

    checked = pyqtSignal(int, object, object, object)
    skipped = pyqtSignal(int, object, str)

    def __init__(self, base, records, states, focus, parent=None):
        super().__init__(parent)
        self.base, self.records, self.states, self.focus = base, records, states, focus
        self.completed = False

    def run(self):
        try:
            check_offered_candidates(self.base, self.records, self.states, self.focus,
                                     self.checked.emit, self.skipped.emit, self.isInterruptionRequested)
        except Exception as error:
            if isinstance(error, InterruptedError) and self.isInterruptionRequested():
                return
            logger.exception("Kandidatenprüfung abgebrochen")
            for edge in self.base.boundaries:
                self.skipped.emit(edge.index, None, "Die Prüfung wurde nach einem Fehler beendet")
        self.completed = True
