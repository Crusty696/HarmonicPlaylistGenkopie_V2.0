"""Die portable Setkopie darf nur Wahlen zwischen Setmitgliedern enthalten."""
import json
from copy import deepcopy

import pytest
from PyQt6.QtWidgets import QMessageBox

from hpg_core import candidate_choices as choices
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.saved_set import load_result, save_result
from tests.test_leitung6_t15n import window
from tests.test_leitung20_t15m import _track
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("legacy", [False, True], ids=["neue_liste", "altset_reexport"])
def test_export_limits_saved_choices_to_set_members(window, tmp_path, monkeypatch, legacy):
    monkeypatch.setattr(choices, "_cache", None)
    tracks = {name: _track(tmp_path, name, 126., "Techno") for name in "ABCXY"}
    base = make_set(*(tracks[name] for name in "ABC"))
    selected = base.boundaries[0].selected
    keys = {}
    for pair in ("AB", "BA", "AC", "AX", "XY"):
        first, second = (tracks[name].filePath for name in pair)
        keys[pair] = choices.schluessel(first, second)
        choices.merke(first, second, t_out=selected.t_out, t_in=selected.t_in,
                      blend_bars=selected.blend_bars, bpm_a=126., bpm_b=126.,
                      overlap_sec=selected.overlap_sec)
    profile = tmp_path / "choices.json"
    original = profile.read_bytes()
    snapshot = choices.snapshot()
    assert set(snapshot) == set(keys.values())
    expected = {keys[pair]: snapshot[keys[pair]] for pair in ("AB", "BA", "AC")}
    result = rebuild_result_for_order(base, [o.occurrence_id for o in base.occurrences], snapshot)
    assert result.candidate_choice_snapshot_dict() == snapshot

    if legacy:
        # Selbst nach der Exportkorrektur ein V1-Set mit Fremdpaaren nachstellen.
        source = tmp_path / "bestand.hpgset"
        save_result(source, result)
        data = json.loads(source.read_text(encoding="utf-8"))
        entries = data["result"]["fields"]["candidate_choice_snapshot"]["items"]
        internal = {entry["items"][0]: entry for entry in entries}
        for pair in ("AX", "XY"):
            if keys[pair] not in internal:
                extra = deepcopy(internal[keys["AB"]])
                extra["items"][0] = keys[pair]
                entries.append(extra)
        source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = source.read_bytes()
        window.open_saved_set(str(source))
    else:
        window._publish_with_settings(result, {})

    visible = window.current_generation_result
    embedded = visible.candidate_choice_snapshot_dict()
    assert set(embedded) == set(keys.values())
    target = tmp_path / "weitergabe.m3u8"
    window._export_m3u8(str(target))
    QMessageBox.warning.assert_not_called()
    exported = target.with_suffix(".hpgset")
    text = exported.read_text(encoding="utf-8")
    loaded = load_result(exported)
    assert [track.title for track in loaded.tracks] == list("ABC")
    assert loaded.recommendations == visible.recommendations
    assert window.current_generation_result is visible
    assert visible.candidate_choice_snapshot_dict() == embedded
    assert result.candidate_choice_snapshot_dict() == snapshot
    assert profile.read_bytes() == original and choices.snapshot() == snapshot
    if legacy:
        assert source.read_bytes() == before
    actual = loaded.candidate_choice_snapshot_dict()
    assert {key: actual[key] for key in expected} == expected
    # Ein Windows-Pfad steht im JSON mit verdoppelten Rückwärtsschrägstrichen.
    leaked = [name for name in "XY" if json.dumps(tracks[name].track_id, ensure_ascii=False)[1:-1] in text]
    assert not leaked, f"Fremdpfade im .hpgset-Dateitext: {leaked}"
    assert actual == expected


def test_tuple_choices_keep_reverse_and_nonadjacent_members(tmp_path, monkeypatch):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    tracks = {name: _track(tmp_path, name, 126., "Techno") for name in "ABCXY"}
    base = make_set(*(tracks[name] for name in "ABC"))
    pairs = {pair: tuple(tracks[name].track_id for name in pair)
             for pair in ("AB", "BA", "AC", "AX", "XB", "XY")}
    snapshot = {key: {"marker": pair} for pair, key in pairs.items()}
    result = rebuild_result_for_order(base, [o.occurrence_id for o in base.occurrences], snapshot)
    path = tmp_path / "tuple.hpgset"
    save_result(path, result)
    loaded = load_result(path)
    assert result.candidate_choice_snapshot_dict() == snapshot
    assert loaded.candidate_choice_snapshot_dict() == {
        pairs[pair]: {"marker": pair} for pair in ("AB", "BA", "AC")
    }


@pytest.mark.parametrize("triple", [False, True], ids=["leer", "AB-Wahl-AX"])
def test_reexport_omits_malformed_legacy_choice_entry(tmp_path, monkeypatch, triple):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    a, b = (_track(tmp_path, name, 126., "Techno") for name in "AB")
    base = make_set(a, b)
    selected = base.boundaries[0].selected
    valid = {choices.schluessel(a.filePath, b.filePath): {
        "t_out": selected.t_out, "t_in": selected.t_in, "blend_bars": selected.blend_bars,
    }}
    result = rebuild_result_for_order(base, [o.occurrence_id for o in base.occurrences], valid)
    source = tmp_path / "alt.hpgset"
    save_result(source, result)
    data = json.loads(source.read_text(encoding="utf-8"))
    entries = data["result"]["fields"]["candidate_choice_snapshot"]["items"]
    foreign = choices.schluessel(a.filePath, str(tmp_path / "X.wav"))
    malformed = [*deepcopy(entries[0]["items"]), foreign] if triple else []
    entries.insert(0, {"seq": "tuple", "items": malformed})
    source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    before = source.read_bytes()
    old = load_result(source)
    invalid = (*result.candidate_choice_snapshot[0], foreign) if triple else ()
    assert old.candidate_choice_snapshot == (invalid, *result.candidate_choice_snapshot)

    target = tmp_path / "kopie.hpgset"
    save_result(target, old)
    assert json.dumps(foreign, ensure_ascii=False) not in target.read_text(encoding="utf-8")
    loaded = load_result(target)
    assert loaded.candidate_choice_snapshot == result.candidate_choice_snapshot
    assert loaded.candidate_choice_snapshot_dict() == valid
    assert source.read_bytes() == before
    assert old.candidate_choice_snapshot == (invalid, *result.candidate_choice_snapshot)
