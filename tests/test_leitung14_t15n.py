"""Positionsgleiche Track-Verweise beim Laden und beim erneuten Export."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from hpg_core.models import Track
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.saved_set import load_result, missing_source_paths, save_result
from tests.test_leitung6_t15n import window
from tests.test_transition_repair import make_set


@pytest.fixture
def tracks(tmp_path, monkeypatch):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    result = {}
    for name in "ABC":
        path = tmp_path / f"{name}.wav"
        path.touch()
        result[name] = Track(str(path), path.name, duration=120., bpm=128.,
                             analysis_mode="librosa_full_or_tail")
    return result


def _broken_set(tmp_path, tracks, case):
    path = tmp_path / "broken.hpgset"
    a, b = tracks["A"], tracks["B"]
    save_result(path, make_set(a) if case == "foreign" else make_set(a, b))
    data = json.loads(path.read_text(encoding="utf8"))
    occurrences = data["result"]["fields"]["occurrences"]["items"]
    if case == "foreign":
        data["tracks"].append(dict(data["tracks"][0], filePath=b.filePath, fileName=b.fileName))
        occurrences[0]["fields"]["track"] = {"track": 1}
    elif case == "swapped":
        for index, item in enumerate(occurrences):
            item["fields"]["track"] = {"track": 1 - index}
    elif case == "short":
        occurrences.pop()
    else:
        occurrences[0]["fields"]["track"] = {"track": 99}
    path.write_text(json.dumps(data), encoding="utf8")
    return path


@pytest.mark.parametrize("case", ["foreign", "swapped", "short", "out_of_range"])
def test_loader_rejects_inconsistent_occurrences(tmp_path, tracks, case):
    path = _broken_set(tmp_path, tracks, case)
    with pytest.raises(ValueError):
        load_result(path)


def test_bad_set_never_replaces_visible_set_or_its_export(window, tmp_path, tracks, monkeypatch):
    original = tmp_path / "previous.hpgset"
    save_result(original, make_set(tracks["C"]))
    window.open_saved_set(str(original))
    previous = window.current_generation_result
    assert previous is not None and previous.tracks == (tracks["C"],)
    QMessageBox.warning.assert_not_called()
    broken = _broken_set(tmp_path, tracks, "foreign")
    before = broken.read_bytes()
    publish = Mock(wraps=window._publish_with_settings)
    monkeypatch.setattr(window, "_publish_with_settings", publish)
    monkeypatch.setattr(QMessageBox, "critical", Mock())
    target = tmp_path / "new.m3u8"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), "M3U8"))
    window.open_saved_set(str(broken))
    window.export_playlist()
    assert broken.read_bytes() == before
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    names = [Path(line).name for line in lines if line and not line.startswith("#")]
    assert names == ["C.wav"], (names, QMessageBox.critical.call_args,
                                target.with_suffix(".hpgset").exists())
    publish.assert_not_called()
    assert window.current_generation_result is previous
    QMessageBox.warning.assert_called_once()
    assert QMessageBox.warning.call_args.args[1] == "Set konnte nicht geöffnet werden"
    QMessageBox.critical.assert_not_called()
    assert load_result(target.with_suffix(".hpgset")).tracks == previous.tracks


@pytest.mark.parametrize("case", ["reordered", "repeat", "offline"])
def test_valid_occurrences_survive_round_trip(window, tmp_path, tracks, case):
    base = make_set(*(tracks[k] for k in ("ABA" if case == "repeat" else "ABC")))
    if case == "reordered":
        base = rebuild_result_for_order(base, [base.occurrences[i].occurrence_id for i in (2, 0, 1)], {})
    path = tmp_path / "valid.hpgset"
    save_result(path, base)
    if case == "offline":
        Path(tracks["B"].filePath).rename(tmp_path / "offline")
    window.open_saved_set(str(path))
    QMessageBox.warning.assert_not_called()
    loaded = window.current_generation_result
    assert loaded.tracks == base.tracks
    assert [o.occurrence_id for o in loaded.occurrences] == [o.occurrence_id for o in base.occurrences]
    assert all(o.track is t for o, t in zip(loaded.occurrences, loaded.tracks, strict=True))
    assert missing_source_paths(loaded) == ((tracks["B"].filePath,) if case == "offline" else ())
    assert window.playlist_panel.export_button.isEnabled() == (case != "offline")
    assert window.toolbar.export_btn.isEnabled() == (case != "offline")
