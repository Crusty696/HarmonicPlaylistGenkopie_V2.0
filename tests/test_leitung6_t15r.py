"""Eine automatische Renderreserve ist keine gespeicherte Nutzerwahl."""

from unittest.mock import Mock

import pytest

from hpg_core.candidate_choices import schluessel
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.render_selection import render_with_reserve
from hpg_core.saved_set import load_result, save_result
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_reparatur_auswahl import titles
from tests.test_transition_repair import make_set


def _wahl(base, position):
    a, b = base.tracks[position:position + 2]
    c = base.boundaries[position].selected
    return schluessel(a.filePath, b.filePath), dict(
        version=2, t_out=c.t_out, t_in=c.t_in, blend_bars=c.blend_bars,
        bpm_a=a.bpm, bpm_b=b.bpm, overlap_sec=c.overlap_sec,
    )


@pytest.mark.parametrize("count", [2, 4])
@pytest.mark.parametrize("saved", [False, True])
def test_reserve_bewahrt_wahl_und_zaehler_auch_im_set(tmp_path, count, saved):
    tracks = titles(*([126] * count))
    for track in tracks:
        track.bar_position_status = "audio_estimate"
        track.beatgrid_max_phase_error_ms = 1.0
        track.analysis_mode = "librosa_full_or_tail"
        for point in track.mix_in_candidates + track.mix_out_candidates:
            point.provenance = "synthetic"
            point.confidence = 1.0
            point.timbre_fingerprint_lokal = [1.0] * 13
        for section in track.sections:
            section["start_bar"] = round(section["start_time"] * track.bpm / 240)
            section["end_bar"] = round(section["end_time"] * track.bpm / 240)
    base = make_set(*tracks)
    index = 0 if count == 2 else 1
    # Eine eigene Wahl an der gerenderten Kante bliebe bestehen. Hier geht es um die Automatik.
    choices = dict(_wahl(base, i) for i in range(count - 1) if i != index) if saved else {}
    base = rebuild_result_for_order(base, [o.occurrence_id for o in base.occurrences], choices)
    assert base.path_stats.saved_honored == len(choices)
    render = Mock(side_effect=[TransitionLoudnessError("Pegel"), b"RAM"])
    selected = render_with_reserve(base, index, [], lambda: None, render=render,
                                   preserve_neighbors=True)
    result = selected.playlist
    assert result.boundaries[index].selected != base.boundaries[index].selected
    assert result.candidate_choice_snapshot == base.candidate_choice_snapshot
    path = tmp_path / "reserve.hpgset"
    save_result(path, result)
    for current in (result, load_result(path)):
        assert current.candidate_choice_snapshot_dict() == choices
        assert current.graph_stats.saved_present == current.path_stats.saved_present == len(choices)
        assert current.path_stats.saved_honored == len(choices)
        assert current.graph_stats.candidate_snapshots == sum(len(e.snapshots) for e in current.boundaries)
        for i, edge in enumerate(current.boundaries):
            if i != index:
                assert edge == base.boundaries[i]
            assert edge.recommendation == current.recommendations[i]
            assert edge.recommendation.active_candidate_key == edge.selected.key
            assert edge.selected in edge.snapshots == edge.recommendation.candidates
            assert dict(edge.selected.flags)["gespeicherte_wahl"] is (saved and i != index)
            if i == index:
                assert not any(dict(c.flags)["gespeicherte_wahl"] for c in edge.snapshots)
                assert selected.spec.crossfade_sec == edge.selected.overlap_sec


def test_reserve_darf_echte_wahl_tatsaechlich_erfuellen():
    from hpg_core.playlist import _build_generation_result

    base = make_set(*titles(126, 126))
    choices = dict([_wahl(base, 0)])
    other = next(c for c in base.boundaries[0].snapshots if c != base.boundaries[0].selected)
    pinned = _build_generation_result(
        run_id=base.run_id, mode=base.mode, occurrences=base.occurrences,
        input_tracks=2, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
        context=base.scoring_context_dict(), choice_snapshot=choices, preferred={0: other})
    assert pinned.path_stats.saved_honored == 0
    render = Mock(side_effect=[TransitionLoudnessError("Pegel"), b"RAM"])
    result = render_with_reserve(pinned, 0, [], lambda: None, render=render).playlist
    assert result.candidate_choice_snapshot_dict() == choices
    assert result.path_stats.saved_honored == 1
    assert dict(result.boundaries[0].selected.flags)["gespeicherte_wahl"]


@pytest.mark.parametrize("invalid", [False, True])
def test_kurzreserve_ausserhalb_der_liste_bewahrt_auditwerte(invalid):
    from hpg_core.config import MIN_TRANSITION_BARS
    from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll

    x, y = round(5 * _grid(), 3), round(3 * _grid(), 3)
    a = _track_mit_kandidaten("a.mp3", outs=[_voll(x)])
    b = _track_mit_kandidaten("b.mp3", ins=[_voll(y)])
    for track in (a, b):
        track.phrases = [dict(start_s=0., end_s=track.duration, label="Chorus", mood=1)]
        track.phrase_grid = [0., y, x]
        track.beatgrid_source = "rekordbox"
    base = make_set(a, b)
    key, choice = _wahl(base, 0)
    if invalid:
        choice["bpm_a"] += 1
    base = rebuild_result_for_order(base, [o.occurrence_id for o in base.occurrences], {key: choice})
    assert all(c.blend_bars != MIN_TRANSITION_BARS for c in base.boundaries[0].snapshots)

    def short_only(spec, sources, keep_cue=False):
        if not keep_cue and spec["crossfade_sec"] > MIN_TRANSITION_BARS * 240 / a.bpm + 1e-6:
            raise TransitionLoudnessError("Pegel")
        return b"RAM"

    result = render_with_reserve(base, 0, [], lambda: None, render=short_only).playlist
    if not invalid:
        assert result is base  # Die eigene Wahl gilt trotz Audioprüfung.
        return
    edge = result.boundaries[0]
    assert edge.selected.blend_bars == MIN_TRANSITION_BARS
    assert result.candidate_choice_snapshot_dict() == {key: choice}
    assert result.path_stats.saved_present == 1 and result.path_stats.saved_honored == 0
    flags = dict(edge.selected.flags)
    assert not flags["gespeicherte_wahl"]
    assert flags["gespeicherte_wahl_ungueltig"] is invalid
    if invalid:
        assert flags["gespeicherte_wahl_grund"] == "bpm_a_abweichung"
