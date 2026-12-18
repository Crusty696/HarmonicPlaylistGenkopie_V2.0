"""Skala und getrennte Kalibrierung für Hörübergänge."""
from dataclasses import replace
from itertools import product
from types import SimpleNamespace

import pytest

from hpg_core.groove_calibration import (BOUNDARIES, FEATURES, VERSION, LEGACY_VERSION, Calibration,
                                         evaluate, feature_grades, preference_counts)
from hpg_core.rating_scale import (NOTES, WEIGHTS, bounded_prediction, grade_from_unit,
                                   hearing_grade, unit_from_grade, weighted_grade)
from tests.test_playlist_generation_result import _candidate
from tools import groove_pilot as pilot
from tools import hoertest_server as server, rate_transitions as rate


def test_all_rating_forms_and_shortcuts_share_the_scale():
    for page in (server.SEITE, server.SEITE_KANDIDATEN, server.SEITE_DRAMATURGIE):
        assert "__NOTES__" not in page
        assert "of [1,2,3,4,5]" in page
    assert server.NOTEN is NOTES
    assert server.NOTEN_TEXT is rate.NOTEN_TEXT


@pytest.mark.parametrize("value", [0, 6, -1, False, True, "01", "3.5", "4.9", "inf", "nan"])
def test_bad_raw_ratings_not_rounded_or_treated_as_empty(value):
    assert not server._bewertungswert_gueltig(value)
    with pytest.raises(ValueError):
        server.merge_bewertungen([{"pair_id": "a"}], {"a": value})
    features = dict.fromkeys(rate.ALLE_FAKTOREN, .5)
    assert rate.verbinde_bewertungen([dict(features, pair_id="a")],
                                     [dict(pair_id="a", bewertung=value)]) == ([], 0, 1)


def test_all_125_grades_and_all_101_percentage_values():
    for values in product(NOTES, repeat=3):
        notes = dict(zip(WEIGHTS, values))
        a, b, c = values
        expected = (25*a + 35*b + 40*c) / 100
        assert hearing_grade(notes) == weighted_grade(notes) == expected
        assert grade_from_unit(unit_from_grade(expected)) == pytest.approx(expected)
    for i in range(101):
        assert grade_from_unit(i/100) == pytest.approx(1 + i/25)
    assert [bounded_prediction(v) for v in (-8, 1, 3.5, 5, 55)] == [1, 1, 3.5, 5, 5]


@pytest.mark.parametrize("value", [True, False, None, "", float("nan"), float("inf"), -float("inf")])
def test_invalid_numbers_are_never_a_grade(value):
    for fn in (bounded_prediction, grade_from_unit, unit_from_grade):
        with pytest.raises(ValueError):
            fn(value)
    with pytest.raises(ValueError):
        hearing_grade(dict.fromkeys(WEIGHTS, value))


def row(n, tracks, grade):
    return dict(digest=str(n)*64, clip=str(n), tracks=tracks, notes=dict.fromkeys(WEIGHTS, grade),
                features=dict.fromkeys(FEATURES + BOUNDARIES, grade), heuristic=3.)


def test_variant_count_does_not_multiply_a_pairs_weight():
    a, b = row(1, ["a", "b"], 1), row(2, ["c", "d"], 5)
    extra = row(3, ["b", "a"], 1)
    model = Calibration([a, b, extra])
    assert model.predict(b["features"]) == pytest.approx(Calibration([a, b]).predict(b["features"]))
    assert list(model.mean) == [3.] * 3
    assert list(Calibration([a, b, extra], legacy=True).mean) == pytest.approx([7/3]*3)


def test_no_preference_for_equal_ratings_or_cross_session_matches():
    rows = [dict(row(i, ["a", "b"], 3), session=i//3) for i in range(4)]
    scores = [dict(grade=v, prediction=p) for v, p in [(3, 4), (3, 2), (4, 3), (1, 1)]]
    assert preference_counts(rows, scores, "prediction") == dict(correct=1, wrong=1, equal_ratings=1, undecided=0)


def test_older_profile_stays_readable_but_missing_new_features_are_not_imputed():
    old = row(1, ["a", "b"], 3)
    old["features"] = dict.fromkeys(FEATURES, 3)
    assert pilot.CalibratedFeedback(dict(version=LEGACY_VERSION, rows=[old])).legacy
    with pytest.raises(ValueError, match="Messwerte"):
        pilot.CalibratedFeedback(dict(version=VERSION, rows=[old]))


def test_no_shared_track_even_in_reverse_or_second_session():
    rows = [row(1, ["a","b"], 1), row(2, ["b","a"], 2), row(3, ["c","a"], 3),
            row(4, ["d","e"], 4), row(5, ["x","y"], 5)]
    first = evaluate(rows)["clips"][0]
    assert first["training"] == 2
    for r in rows[:3]:
        r["notes"] = dict.fromkeys(WEIGHTS, 5)
    assert evaluate(rows)["clips"][0]["prediction"] == first["prediction"]
    with pytest.raises(ValueError):
        evaluate(rows[:3])
    with pytest.raises(ValueError):
        evaluate(rows + rows[:1])


def test_latest_session_does_not_train_itself():
    past = [row(1, ["a", "b"], 4), row(2, ["c", "d"], 2)]
    new = [row(3, ["a", "e"], 5), row(4, ["x", "y"], 5)]
    result = evaluate(new, training=past)
    assert result["clips"][0]["training"] == 1
    assert result["clips"][0]["predicted_grade"] == 2
    assert result["clips"][1]["training"] == 2


def test_unknown_audio_uses_same_grade_as_known_without_rank_bands(tmp_path, monkeypatch):
    raw = replace(_candidate(90., 10.), overlap_sec=32.)
    snap = pilot.CandidateSnapshot.from_pair_candidate(raw, original_ordinal=0)
    wav = tmp_path / "new.wav"
    wav.write_bytes(b"unheard")
    track = SimpleNamespace(bpm=120., filePath=str(wav))
    monkeypatch.setattr(pilot, "choose_swap", lambda *args: .5)
    monkeypatch.setattr(pilot.sf, "read", lambda *args, **kwargs: (None, 44100))
    metrics = dict(quality=.7, rhythm=.7, energy=.7, timbre=.7, pulse=.7, continuity=.7,
                   post_drop_db=0., entry=.5, handover=.7, exit=.9)
    monkeypatch.setattr(pilot, "evaluate_mix", lambda *args: metrics)
    def select(feedback):
        snaps, _, _, records = pilot.evaluate_edge(track, track, [snap], {snap.key: raw},
                                                   snap, wav, tmp_path, feedback=feedback)
        assert grade_from_unit(snaps[0].score) == pytest.approx(records[0]["selection_grade"])
        return records[0]
    direct = {pilot.fingerprint(wav): dict.fromkeys(WEIGHTS, 4)}
    trained = pilot.CalibratedFeedback(dict(version=VERSION, rows=[row(1, ["a","b"], 4)]))
    assert select(trained)["predicted_grade"] == select(direct)["hearing_grade"] == 4
    assert select(None)["selection_grade"] == select({"other": direct})["selection_grade"]
    assert select(trained)["selection_grade"] == select(None)["selection_grade"]
    assert select(trained)["selection_basis"] == "heuristic_grade"
    duplicate = tmp_path / "copy.wav"
    duplicate.write_bytes(wav.read_bytes())
    shared = pilot.CalibratedFeedback(dict(version=VERSION, rows=[row(1, [pilot.fingerprint(duplicate),"b"], 4)]))
    assert "prediction" not in select(shared)
    with pytest.raises(ValueError):
        feature_grades(.5, dict(metrics, pulse=5))
    with pytest.raises(ValueError):
        feature_grades(.5, dict(metrics, post_drop_db=-1))
    assert feature_grades(.5, metrics)["bass_retention"] == 5
