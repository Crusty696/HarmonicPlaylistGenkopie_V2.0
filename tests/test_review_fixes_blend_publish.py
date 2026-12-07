"""Regressionen: Umsortier-Warnung, B-Quellfenster und effektive Blenddauer im Score."""

from types import SimpleNamespace

import pytest

from hpg_core import pair_candidates as pc
from hpg_core.playlist import _clamp_transition_overlap
from hpg_core.verified_playlist import transitions_fit, weak_transition_count


@pytest.mark.parametrize(
    "recommendations,erwartet",
    [
        ((SimpleNamespace(plan=object(), compatibility_score=55),), 0),
        ((SimpleNamespace(plan=None, compatibility_score=100),), 1),
        ((SimpleNamespace(plan=object(), compatibility_score=54),), 1),
        ((), 1),
    ],
)
def test_zaehlt_ungeplante_oder_schwache_uebergaenge(recommendations, erwartet):
    result = SimpleNamespace(tracks=(object(), object()), recommendations=recommendations)

    assert weak_transition_count(result) == erwartet
    assert transitions_fit(result) is (erwartet == 0)


def test_gestrecktes_quellfenster_passt_in_rest_von_b():
    rate = pc._renderer_source_b_rate(120.0, 122.0, "direct")
    track_b = SimpleNamespace(duration=131.8)
    in_b = SimpleNamespace(t=100.0)

    assert pc._blende_passt_in_b(track_b, in_b, 31.98, rate)
    assert not pc._blende_passt_in_b(track_b, in_b, 31.98, 1.0)


@pytest.mark.parametrize("bpm_b", [122.0, 118.0])
def test_clamp_rechnet_rest_von_b_in_rendersekunden(bpm_b):
    current = SimpleNamespace(duration=600.0, bpm=120.0, sections=[])
    upcoming = SimpleNamespace(duration=131.8, bpm=bpm_b, sections=[])
    rate = pc._renderer_source_b_rate(120.0, bpm_b, "direct")

    overlap = _clamp_transition_overlap(64.0, current, upcoming, 100.0, 100.0)

    assert overlap == pytest.approx(31.8 / rate)
    assert overlap * rate <= 31.8 + 1e-9


def test_score_nutzt_effektive_blenddauer(monkeypatch):
    from tests.test_pair_candidates import _grid, _in, _out, _track

    track_a, track_b = _track(), _track("b.mp3")
    grid = _grid()
    out_a, in_b = _out(round(5 * grid, 3)), _in(round(3 * grid, 3))
    nominal = 16 * pc.seconds_per_bar(track_a.bpm)
    deckel = out_a.t + nominal - pc.QUANTIZE_TOLERANCE_SEC / 2
    monkeypatch.setattr(pc, "_outro_deckel", lambda *_args: deckel)
    gesehen = []

    def diagnose(*_args, overlap_sec=None, source_b_rate=1.0):
        gesehen.append(overlap_sec)
        return {}

    monkeypatch.setattr(pc, "_optionale_pair_diagnostics", diagnose)

    pc.score_pair(track_a, track_b, out_a, in_b, 16)

    assert gesehen == [pytest.approx(deckel - out_a.t)]


def test_native_diagnose_uses_absolute_audio_paths_without_a_cache(monkeypatch, tmp_path):
    import json
    from pathlib import Path

    from validation import diagnose_native_sequence as diagnose

    library = tmp_path / "collection"
    library.mkdir()
    audio = library / "snowwhite.wav"
    audio.touch()
    (library / "ladyboy-folder").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "missing-appdata"))
    monkeypatch.setattr(diagnose, "__file__", str(tmp_path / "diagnose_native_sequence.py"))
    monkeypatch.setattr(diagnose, "configured_mode", lambda: 2)
    monkeypatch.setattr(diagnose.sys, "argv", ["diagnose_native_sequence.py", "collection"])

    class Worker:
        def __init__(self, *_args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def call(self, payload, *, deadline):
            request = json.loads(payload)
            assert Path(request["path"]) == audio
            return json.dumps({"status": "ok", "grid": []}).encode()

    monkeypatch.setattr(diagnose, "OwnedModelProcess", Worker)
    diagnose.main()

    reports = list((tmp_path / "beat-sequence-2026-11-18").glob("raw-*.json"))
    assert len(reports) == 1
    assert Path(json.loads(reports[0].read_text(encoding="utf8"))["path"]) == audio
