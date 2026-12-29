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
from .transition_renderer import TransitionClipSpec, TransitionSourceError

logger = logging.getLogger(__name__)


def _plans(result, index, known, cancel_check):
    """Ungeprüfte Mixpunkte einer Kante mit dem Plan, den die Übernahme prüfen würde."""
    from .playlist import _build_generation_result, _candidate_timing, _rank_fixed_boundaries

    edge, pair = result.boundaries[index], result.occurrences[index:index + 2]
    context, choices = result.scoring_context_dict(), result.candidate_choice_snapshot_dict()
    ranked, maps, saved = _rank_fixed_boundaries(
        pair, result.bpm_tolerance, context, choices, cancel_check, 30, render_reserve=True,
        preferred={0: edge.selected} if edge.selected is not None else {})
    def by_timing(options):
        return {(_candidate_timing(c), c.blend_bars): c for c in options}

    def missing():
        return [c for c in edge.snapshots if _candidate_timing(c) not in known
                and (_candidate_timing(c), c.blend_bars) not in same]

    same = by_timing(ranked[0])
    if missing():
        # Die Suche bietet auch Punkte jenseits der gekürzten Rangliste an.
        full, full_maps, _ = _rank_fixed_boundaries(
            pair, result.bpm_tolerance, context, choices, cancel_check, 30, render_reserve=True, exhaustive=True)
        same = {**by_timing(full[0]), **same}
        maps = ({**full_maps[0], **maps[0]},)
        for offered in missing():
            logger.warning("Übergang %d→%d: Vorschlag %s nicht prüfbar, er fehlt in der Rangliste",
                           index + 1, index + 2, offered.key)
    plans, seen = deque(), set(known)
    for offered in edge.snapshots:
        timing = _candidate_timing(offered)
        candidate = same.get((timing, offered.blend_bars))
        if timing in seen or candidate is None:
            continue
        seen.add(timing)
        plan = _build_generation_result(
            run_id=result.run_id, mode=result.mode, occurrences=pair, input_tracks=2,
            invalid_bpm_excluded=0, bpm_tolerance=result.bpm_tolerance, context=context,
            choice_snapshot=choices, cancel_check=cancel_check, include_dj_notes=False,
            ranked_boundaries=(((candidate,),), maps, saved)).recommendations[0].plan
        if plan is not None:
            plans.append((timing, plan))
    return plans


def check_offered_candidates(result, known, focus, report, cancel_check):
    """Misst alle offenen Kandidaten, die der Kante ``focus()`` jeweils zuerst.

    ``known`` nennt je Kante die schon gemessenen Mixpunkte. ``report`` erhält
    Kante, Mixpunkt, Grund (None = bestanden) und die gemessenen Quellzustände.
    """
    from . import verified_playlist

    waiting = dict.fromkeys(edge.index for edge in result.boundaries if edge.snapshots)

    def queue(index):
        if waiting[index] is None:
            waiting[index] = _plans(result, index, known.get(index, ()), cancel_check)
        return waiting[index]

    def ahead(current):
        for index in (current, *(i for i in tuple(waiting) if i != current)):
            for _, plan in tuple(queue(index)):
                yield TransitionClipSpec.from_plan(plan, *result.tracks[index:index + 2])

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
            timing, plan = waiting[index].popleft()
            session.upcoming = ahead(index)
            try:
                passed, evidence = verified_playlist._render_with_evidence(
                    render, clip, plan, *result.tracks[index:index + 2])
            except TransitionSourceError as error:
                logger.warning("Kandidatenprüfung für Übergang %d→%d nicht möglich: %s", index + 1, index + 2, error)
                del waiting[index]
                continue
            except TimeoutError as error:
                logger.warning("Kandidat an Übergang %d→%d nicht geprüft: %s", index + 1, index + 2, error)
                continue
            with suppress(OSError):  # Virenscanner halten Dateien kurz fest, der Ordner wird am Ende geräumt.
                clip.unlink()
            sources = evidence.get("source_state_before")
            if sources and None not in sources:
                report(index, timing, None if passed else evidence["rejection"], sources)


class CandidateCheckWorker(QThread):
    """Läuft neben der Bedienung und weicht jeder Arbeit, die David startet."""

    checked = pyqtSignal(int, object, object, object)

    def __init__(self, base, known, focus, parent=None):
        super().__init__(parent)
        self.base, self.known, self.focus = base, known, focus
        self.completed = False

    def run(self):
        try:
            check_offered_candidates(self.base, self.known, self.focus, self.checked.emit,
                                     self.isInterruptionRequested)
        except InterruptedError:
            return
        except Exception:
            logger.exception("Kandidatenprüfung abgebrochen")
        self.completed = True
