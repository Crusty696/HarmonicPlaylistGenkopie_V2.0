"""M7: Welche Peak-Vorgabe erreicht die Zeitleiste über eine Setdatei?"""
from dataclasses import replace

import pytest

import main
from hpg_core.models import Track
from hpg_core.playlist import generate_playlist_result
from hpg_core.saved_set import load_result, save_result
from tests.test_main_workers import _window


@pytest.mark.parametrize("mode", ["Peak-Time", "Context Flow"])
def test_peak_roundtrip_preserves_result_context(tmp_path, mode):
    track = Track(str(tmp_path / "a.wav"), "a.wav", duration=120., bpm=128.,
                  analysis_mode="librosa_full_or_tail")
    for peak in (40, 80):
        result = generate_playlist_result(
            [track], mode, advanced_params={"peak_position": peak}, candidate_choice_snapshot={}
        )
        path = tmp_path / f"set-{peak}.hpgset"
        save_result(path, result)
        loaded = load_result(path)
        assert loaded == result
        assert "peak_position" not in loaded.scoring_context_dict()


def test_open_set_uses_explicit_peak_over_previous_settings(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch)
    track = Track(str(tmp_path / "a.wav"), "a.wav", duration=120., bpm=128.,
                  analysis_mode="librosa_full_or_tail")
    result = generate_playlist_result([track], "Peak-Time", candidate_choice_snapshot={})
    # Kontrollfall für eine Setdatei, die den konkreten Wert bereits mitbringt.
    explicit = replace(result, scoring_context=(*result.scoring_context, ("peak_position", 40)))
    path = tmp_path / "explicit.hpgset"
    save_result(path, explicit)
    window._published_settings = {"strategy": "Peak-Time", "advanced_params": {"peak_position": 80}}
    observed = []
    compute = main.compute_set_timeline

    def capture(*args, **kwargs):
        observed.append(kwargs["peak_position_pct"])
        return compute(*args, **kwargs)

    monkeypatch.setattr(main, "compute_set_timeline", capture)
    monkeypatch.setattr(main.QMessageBox, "warning", lambda *args: pytest.fail(str(args[-1])))
    window.open_saved_set(str(path))
    assert window.current_generation_result == explicit
    assert observed == [0.40]
