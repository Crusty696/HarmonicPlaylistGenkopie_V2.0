"""Direkte Vorschau-Bewertung darf keine Audiodatei erzeugen."""

from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json
from pathlib import Path
import pytest


def _normalize_transition_ratings_for_golden(document):
    normalized = json.loads(json.dumps(document, allow_nan=False))
    record = next(iter(normalized["ratings"].values()))
    normalized["ratings"] = {"$PAIR_ID": record}
    record["rated_at"] = "$RATED_AT"
    source = record["source"]
    source["from_path"] = Path(source["from_path"]).name
    source["to_path"] = Path(source["to_path"]).name
    source["from_file_identity"] = "$FILE_IDENTITY"
    source["to_file_identity"] = "$FILE_IDENTITY"
    source["candidate_set_id"] = "$CANDIDATE_SET_ID"
    for field in ("track_a_path", "track_b_path"):
        source["render_spec"][field] = Path(source["render_spec"][field]).name
    return normalized


def test_main_passes_preview_bytes_to_rating_without_temporary_audio(monkeypatch, tmp_path):
    import main
    from hpg_core import hearing_panel
    from hpg_core.transition_renderer import TransitionClipSpec

    source_a, source_b = tmp_path / "a.wav", tmp_path / "b.wav"
    source_a.write_bytes(b"Quellidentitaet A")
    source_b.write_bytes(b"Quellidentitaet B")
    track_a = SimpleNamespace(filePath=str(source_a), fileName="a.wav", bpm=120.)
    track_b = SimpleNamespace(filePath=str(source_b), fileName="b.wav", bpm=120.)
    transition = SimpleNamespace(from_track=track_a, to_track=track_b, plan=None)
    spec = TransitionClipSpec(track_a_path=str(source_a), track_b_path=str(source_b),
                              mix_out_sec=60., mix_in_sec=30., crossfade_sec=16.)
    monkeypatch.setattr(main.TransitionClipSpec, "from_plan", lambda *_: spec)
    monkeypatch.setattr(main.QStandardPaths, "writableLocation", lambda *_: str(tmp_path))
    monkeypatch.setattr(main.tempfile, "mkstemp",
                        Mock(side_effect=AssertionError("Keine temporaere Audiodatei")))
    captured = []
    released = []

    class Dialog:
        def __init__(self, session, **kwargs):
            captured.append(session)

        def setWindowTitle(self, title):
            pass

        def exec(self):
            pass

        def deleteLater(self):
            released.append(self)

    monkeypatch.setattr(hearing_panel, "HearingRatingDialog", Dialog)
    window = SimpleNamespace(
        _close_pending=False, _hearing_native_active=False, _hearing_worker=None,
        _hearing_process=None, playlist_panel=SimpleNamespace(scoring_context={}),
        mix_tips_panel=SimpleNamespace(_ram_preview_cache={}),
        _update_hearing_buttons=Mock(), _refresh_hearing_notices=Mock())
    audio = b"RAM-Vorschau"

    main.MainWindow._rate_transition_preview(window, transition, (None, audio))

    clip = captured[0]["groups"][0]["clips"][0]
    assert clip["audio_bytes"] == audio
    assert clip["path"] is None
    assert not window._hearing_native_active
    assert len(released) == 1
    main.tempfile.mkstemp.assert_not_called()


def test_rating_dialog_keeps_preview_in_ram_and_blocks_rating_after_player_error(qtbot, monkeypatch):
    from PyQt6.QtMultimedia import QMediaPlayer
    from hpg_core.hearing_panel import HearingRatingDialog

    # Qt-Lebenszyklus real; Codec und Ausgabe sind fuer diesen Vertrag irrelevant.
    monkeypatch.setattr(QMediaPlayer, "setSourceDevice", lambda *_: None)
    monkeypatch.setattr(HearingRatingDialog, "_start_render",
                        Mock(side_effect=AssertionError("Fertige Vorschau nicht erneut rendern")))
    audio = b"Bereits gerenderte RAM-Vorschau"
    session = {"mode": "einzel", "groups": [{"id": "p1", "ratings": {}, "clips": [{
        "pair_id": "p1", "clip_id": "c1", "path": None, "audio_bytes": audio,
        "ratings": {"bewertung": ""}, "gewaehlt": "",
    }]}]}
    saved = []
    dialog = HearingRatingDialog(session, save=lambda *args: saved.append(args))
    qtbot.addWidget(dialog)
    assert bytes(dialog._audio_buffer.data()) == audio
    assert dialog.play_button.isEnabled()
    assert dialog._rating_allowed()
    dialog.rating_boxes["bewertung"].setCurrentIndex(4)
    assert saved == [("/note", {"pair_id": "p1", "note": 4})]

    dialog._playback_error(QMediaPlayer.Error.FormatError, "kontrollierter Decoderfehler")

    assert dialog._audio_buffer is None
    assert not dialog._rating_allowed()
    assert not dialog.rating_boxes["bewertung"].isEnabled()
    dialog.close()


@pytest.mark.parametrize("ranks,active,expected", [
    ([True], 1, None), ([1, 1], 1, None), ([2], 1, None), ([1], True, None),
    ([5], 5, "Alternative 1/1"), ([2, 7], 7, "Alternative 2/2"),
    ([], 0, "Übergang bewerten:"),
])
def test_preview_rank_and_position(monkeypatch, tmp_path, ranks, active, expected):
    import main
    from hpg_core import hearing_panel
    from hpg_core.transition_renderer import TransitionClipSpec

    a, b = tmp_path / "a", tmp_path / "b"
    a.touch()
    b.touch()
    transition = SimpleNamespace(
        from_track=SimpleNamespace(filePath=str(a)), to_track=SimpleNamespace(filePath=str(b)),
        plan=None, kandidat_aktiv=active, kandidaten=[{"rang": r} for r in ranks],
    )
    spec = TransitionClipSpec(str(a), str(b), 60., 30., 16.)
    monkeypatch.setattr(main.TransitionClipSpec, "from_plan", lambda *_: spec)
    monkeypatch.setattr(main.QStandardPaths, "writableLocation", lambda *_: str(tmp_path))
    warning = Mock()
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    dialog = Mock()
    monkeypatch.setattr(hearing_panel, "HearingRatingDialog", dialog)
    window = SimpleNamespace(_close_pending=False, _hearing_native_active=False,
        _hearing_worker=None, _hearing_process=None,
        playlist_panel=SimpleNamespace(scoring_context={}),
        mix_tips_panel=SimpleNamespace(_ram_preview_cache={}), _update_hearing_buttons=Mock(),
        _refresh_hearing_notices=Mock())
    main.MainWindow._rate_transition_preview(window, transition, (None, b"preview"))
    if expected is None:
        dialog.assert_not_called()
        assert "Kandidatensatz" in warning.call_args.args[-1]
        window._refresh_hearing_notices.assert_not_called()
    else:
        warning.assert_not_called()
        title = dialog.return_value.setWindowTitle.call_args.args[0]
        assert title.startswith(expected)
        if ranks:
            save = dialog.call_args.kwargs["save"]
            clip = dialog.call_args.args[0]["groups"][0]["clips"][0]
            save("/note", {"pair_id": clip["pair_id"], "note": 4})
            window._refresh_hearing_notices.assert_called_once()
            saved = json.loads((tmp_path / "transition_ratings.json").read_text(encoding="utf-8"))
            source = saved["ratings"][clip["pair_id"]]["source"]
            assert source["candidate_snapshot"]["rank"] == active
            return
        window._refresh_hearing_notices.assert_not_called()
    assert not (tmp_path / "transition_ratings.json").exists()


@pytest.mark.artifact_contract
@pytest.mark.parametrize("pair_index", [None, 2])
def test_ram_rating_persists_metadata_reopens_and_rejects_changed_source(monkeypatch, tmp_path, pair_index):
    import main
    from hpg_core import hearing_panel
    from hpg_core.transition_renderer import TransitionClipSpec

    source_a, source_b = tmp_path / "a.wav", tmp_path / "b.wav"
    source_a.write_bytes(b"Testquelle A")
    source_b.write_bytes(b"Testquelle B")
    tracks = [SimpleNamespace(filePath=str(path), fileName=path.name, bpm=120.)
              for path in (source_a, source_b)]
    transition = SimpleNamespace(from_track=tracks[0], to_track=tracks[1], plan=None)
    spec = TransitionClipSpec(str(source_a), str(source_b), 60., 30., 16.)
    monkeypatch.setattr(main.TransitionClipSpec, "from_plan", lambda *_: spec)
    monkeypatch.setattr(main.QStandardPaths, "writableLocation", lambda *_: str(tmp_path))
    monkeypatch.setattr(main.QMessageBox, "warning",
                        lambda *args: pytest.fail(str(args[-1])))
    opened = []
    audio = b"Nur Testdaten fuer den RAM-Hash"

    class Dialog:
        def __init__(self, session, save, **kwargs):
            self.clip = session["groups"][0]["clips"][0]
            self.save = save
            opened.append(self)

        def setWindowTitle(self, title):
            pass

        def exec(self):
            payload = {"pair_id": self.clip["pair_id"], "note": 4}
            if len(opened) == 1:
                assert self.clip["ratings"]["bewertung"] == ""
                self.save("/note", payload)
                self.save("/note", {**payload, "note": 3})
            elif len(opened) == 2:
                assert self.clip["ratings"]["bewertung"] == 3
            else:
                assert self.clip["ratings"]["bewertung"] == 3
                source_a.write_bytes(b"Nur die synthetische Testquelle wird geaendert")
                with pytest.raises(ValueError, match="seit dem Öffnen"):
                    self.save("/note", payload)

        def deleteLater(self):
            pass

    monkeypatch.setattr(hearing_panel, "HearingRatingDialog", Dialog)
    window = SimpleNamespace(_close_pending=False, _hearing_native_active=False,
        _hearing_worker=None, _hearing_process=None,
        playlist_panel=SimpleNamespace(scoring_context={}),
        mix_tips_panel=SimpleNamespace(_ram_preview_cache={}), _update_hearing_buttons=Mock(),
        _refresh_hearing_notices=Mock())
    preview = (None, audio) if pair_index is None else (None, audio, pair_index)
    main.MainWindow._rate_transition_preview(window, transition, preview)
    assert window._refresh_hearing_notices.call_count == 2
    ratings = tmp_path / "transition_ratings.json"
    saved_bytes = ratings.read_bytes()
    main.MainWindow._rate_transition_preview(window, transition, preview)
    assert window._refresh_hearing_notices.call_count == 2

    assert ratings.read_bytes() == saved_bytes
    persisted = json.loads(saved_bytes)
    assert set(persisted) == {"format", "ratings"}
    assert persisted["format"] == "hpg_transition_ratings_v1"
    golden = json.loads(
        (Path(__file__).parent / "fixtures" / "transition_ratings_content.json").read_text(
            encoding="utf-8"
        )
    )
    normalized = _normalize_transition_ratings_for_golden(persisted)
    source = normalized["ratings"]["$PAIR_ID"]["source"]
    assert source["transition_index"] == (0 if pair_index is None else pair_index)
    # Die Referenzdatei stammt vom ersten Paar. Alle übrigen Felder müssen
    # auch beim späteren Paar identisch bleiben.
    source["transition_index"] = 0
    canonical = json.dumps(
        normalized, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == golden["sha256"]
    records = persisted["ratings"]
    assert len(records) == 1
    entry = next(iter(records.values()))
    assert entry["note"] == 3
    assert entry["source"]["preview_sha256"] == hashlib.sha256(audio).hexdigest()
    assert entry["source"]["render_spec"]["mix_out_sec"] == 60.
    assert {path.name for path in tmp_path.iterdir()} == {"a.wav", "b.wav", ratings.name}
    assert audio.decode() not in saved_bytes.decode()

    # Fremde Bindung unter demselben Schlüssel darf beim Speichern nicht verloren gehen.
    entry["source"]["transition_index"] = 99
    ratings.write_text(json.dumps(persisted), encoding="utf-8")
    changed = ratings.read_bytes()
    warning = Mock()
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    main.MainWindow._rate_transition_preview(window, transition, preview)
    assert len(opened) == 2
    assert "Bewertungsquelle" in warning.call_args.args[-1]
    assert ratings.read_bytes() == changed
    with pytest.raises(ValueError, match="Bewertungsquelle"):
        opened[1].save("/note", {"pair_id": opened[1].clip["pair_id"], "note": 5})
    assert window._refresh_hearing_notices.call_count == 2
    assert ratings.read_bytes() == changed
    ratings.write_bytes(saved_bytes)
    main.MainWindow._rate_transition_preview(window, transition, preview)
    assert len(opened) == 3
    assert window._refresh_hearing_notices.call_count == 2
    assert ratings.read_bytes() == saved_bytes


@pytest.mark.artifact_contract
def test_transition_ratings_report_validates_input_and_emits_read_only_json(tmp_path, capsys):
    from tools import rate_transitions

    ratings = tmp_path / "transition_ratings.json"
    ratings.write_text(json.dumps({"format": "hpg_transition_ratings_v1", "ratings": {}}),
                       encoding="utf-8")
    original = ratings.read_bytes()

    assert rate_transitions.main([
        "transition-ratings-report", "--file", str(ratings), "--seed", "7"
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source"] == "transition_ratings.json"
    assert report["ratings_file_sha256"] == hashlib.sha256(original).hexdigest()
    golden = json.loads(
        (Path(__file__).parent / "fixtures" / "transition_ratings_report_content.json").read_text(
            encoding="utf-8"
        )
    )
    normalized_report = report | {"ratings_file": "$RATINGS_FILE"}
    canonical = json.dumps(
        normalized_report, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == golden["sha256"]
    assert report["weights_applied"] is False
    assert report["complete_candidate_sets"] == 0
    assert ratings.read_bytes() == original

    ratings.write_text(json.dumps({"format": "hpg_transition_ratings_v1",
                                   "ratings": {}, "unexpected": True}),
                       encoding="utf-8")
    assert rate_transitions.main([
        "transition-ratings-report", "--file", str(ratings)
    ]) == 2
    error = capsys.readouterr()
    assert "hat kein bekanntes Schema" in error.err
    assert error.out == ""

    ratings.write_text(
        '{"format":"hpg_transition_ratings_v1","ratings":{},"ratings":{}}',
        encoding="utf-8",
    )
    assert rate_transitions.main([
        "transition-ratings-report", "--file", str(ratings)
    ]) == 2
    error = capsys.readouterr()
    assert "doppelten JSON-Schluessel 'ratings'" in error.err
    assert error.out == ""
