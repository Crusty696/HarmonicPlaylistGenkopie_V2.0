"""Gezielte Tests fuer die Anzeigen der Punkte 1, 4, 6 und 7 (Auftrag AGY)."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main as app_main
from hpg_core.models import Track
from hpg_core.pair_candidates import _phrase_points_usable
from hpg_core.playlist_results import (
    GraphStats,
    ImmutableMetricsSnapshot,
    ImmutableRecommendationSnapshot,
    PathStats,
    PlaylistGenerationResult,
    TrackOccurrence,
    TransitionPlan,
    TransitionRecommendation,
)
from hpg_core.ui.playlist_columns import PLAYLIST_COLUMNS, PlaylistColumn
from hpg_core.ui.track_details import playlist_track_details


def _make_track(
    idx: int,
    *,
    bpm: float = 138.0,
    genre: str = "Psy-Trance",
    detected_genre: str = "",
    genre_source: str = "id3_tag",
    usable: bool = True,
    blocked_bar: bool = False,
) -> Track:
    if usable:
        return Track(
            filePath=f"D:/Sammlung_Musik/track_{idx}.mp3",
            fileName=f"track_{idx}.mp3",
            title=f"Track {idx}",
            artist="Artist",
            bpm=bpm,
            keyNote="F",
            keyMode="Minor",
            camelotCode="4A",
            energy=70,
            duration=360.0,
            genre=genre,
            detected_genre=detected_genre or genre,
            genre_source=genre_source,
            genre_confidence=0.9,
            first_downbeat=0.0,
            first_phrase=0.0,
            downbeat_confidence=0.9,
            phrase_confidence=0.9,
            beatgrid_status="verified",
        )
    diag = {}
    if blocked_bar:
        diag = {
            "bar_position": {
                "usage_blocked": True,
                "status": "bar_conflict",
            }
        }
    return Track(
        filePath=f"D:/Sammlung_Musik/blocked_{idx}.mp3",
        fileName=f"blocked_{idx}.mp3",
        title=f"Blocked {idx}",
        artist="Artist",
        bpm=bpm,
        keyNote="F",
        keyMode="Minor",
        camelotCode="4A",
        energy=65,
        duration=360.0,
        genre=genre,
        detected_genre=detected_genre or genre,
        genre_source=genre_source,
        genre_confidence=0.8,
        first_downbeat=0.0,
        first_phrase=0.0,
        downbeat_confidence=0.0,
        phrase_confidence=0.0,
        beatgrid_status="unverifiable",
        measurement_diagnostics=diag,
    )


def _make_result(
    tracks: list[Track],
    *,
    lists_compared: int = 42,
    pairs_evaluated: int = 1200,
    search_seconds: float = 18.4,
    search_end_reason: str = "budget",
    key_violations: int = 0,
    unknown_keys: int = 0,
    strategy_met: bool | None = True,
    strategy_reason: str = "",
) -> tuple[PlaylistGenerationResult, list[TransitionRecommendation]]:
    occs = tuple(TrackOccurrence("run-1", i, t) for i, t in enumerate(tracks))
    plan = TransitionPlan(
        mix_out_a=240.0,
        mix_in_b=32.0,
        fade_out_start=240.0,
        fade_out_end=256.0,
        overlap=16.0,
        transition_type="blend",
    )
    recs_snap = []
    recs_legacy = []
    metrics = []
    for i in range(len(tracks) - 1):
        recs_snap.append(
            ImmutableRecommendationSnapshot(
                index=i,
                from_occurrence_id=occs[i].occurrence_id,
                to_occurrence_id=occs[i + 1].occurrence_id,
                fade_out_start=240.0,
                fade_out_end=256.0,
                fade_in_start=32.0,
                mix_entry=32.0,
                overlap=16.0,
                bpm_delta=0.0,
                energy_delta=2,
                compatibility_score=88,
                risk_level="low",
                notes="Guter Übergang",
                transition_type="blend",
                plan=plan,
                candidates=(),
                active_candidate_key=None,
                candidate_consistent=True,
            )
        )
        recs_legacy.append(
            TransitionRecommendation(
                index=i,
                from_track=tracks[i],
                to_track=tracks[i + 1],
                fade_out_start=240.0,
                fade_out_end=256.0,
                fade_in_start=32.0,
                mix_entry=32.0,
                overlap=16.0,
                bpm_delta=0.0,
                energy_delta=2,
                compatibility_score=88,
                risk_level="low",
                notes="Guter Übergang",
                transition_type="blend",
                plan=plan,
            )
        )
        metrics.append(
            ImmutableMetricsSnapshot(
                harmonic_score=90,
                bpm_smoothness=1.0,
                energy_flow=0.85,
                genre_compatibility=1.0,
                overall_score=0.88,
            )
        )
    result = PlaylistGenerationResult(
        run_id="run-1",
        mode="Energy Wave",
        tracks=tuple(tracks),
        occurrences=occs,
        boundaries=(),
        metrics=tuple(metrics),
        recommendations=tuple(recs_snap),
        quality=(("overall_score", 0.88), ("harmonic_flow", 0.90), ("energy_consistency", 0.82), ("bpm_smoothness", 0.98)),
        scoring_context=(),
        candidate_choice_snapshot=(),
        graph_stats=GraphStats(len(tracks), len(tracks), 0, len(tracks) - 1, len(tracks) - 1, 0, 1, 0),
        path_stats=PathStats(len(tracks) - 1, len(tracks) - 1, len(tracks) - 1, 0, 0, 0, 0, 0, 1, 0, 1, 0.88),
        bpm_tolerance=2.0,
        lists_compared=lists_compared,
        pairs_evaluated=pairs_evaluated,
        search_seconds=search_seconds,
        search_end_reason=search_end_reason,
        key_violations=key_violations,
        unknown_keys=unknown_keys,
        strategy_met=strategy_met,
        strategy_reason=strategy_reason,
    )
    return result, recs_legacy


# --- Punkt 1: Gesperrte Titel ---

def test_usability_matches_search_rule_and_no_rekordbox_call_to_action():
    from hpg_core.ui.display_status import summarize_track_usability, track_usability_reason

    ok = _make_track(1, usable=True)
    bad_bpm = _make_track(2, bpm=0.0, usable=True)
    bad_grid = _make_track(3, usable=False, blocked_bar=False)
    bad_bar = _make_track(4, usable=False, blocked_bar=True)

    assert _phrase_points_usable(ok) is True
    assert track_usability_reason(ok) is None
    assert track_usability_reason(bad_bpm) is not None
    assert _phrase_points_usable(bad_grid) is False
    assert track_usability_reason(bad_grid) is not None
    assert _phrase_points_usable(bad_bar) is False
    assert track_usability_reason(bad_bar) is not None

    summary = summarize_track_usability([ok, bad_bpm, bad_grid, bad_bar])
    assert summary.total == 4
    assert summary.usable == 1
    assert summary.blocked == 3
    assert len(summary.blocked_items) == 3
    for item in summary.blocked_items:
        assert item.reason.strip()
        assert "rekordbox" not in item.reason.lower()


def test_bar_position_comparison_rotation_reason():
    from hpg_core.ui.display_status import _bar_block_reason

    diag_rot = {"anchor": {"bar_position_comparison": {"status": "candidate_rotation", "reason": "candidate_rotation"}}}
    assert "Taktrotation" in _bar_block_reason(diag_rot)
    diag_conf = {"anchor": {"bar_position_comparison": {"status": "unknown", "reason": "rotation_disagreement"}}}
    assert "widersprüchlich" in _bar_block_reason(diag_conf)


def test_library_panel_shows_usable_and_blocked_counts(qapp):
    panel = app_main.LibraryPanel()
    tracks = [_make_track(1, usable=True), _make_track(2, usable=False)]
    panel.show_analyzed_genres(tracks)
    text = panel.usability_label.text()
    assert "1 nutzbar" in text
    assert "1 gesperrt" in text
    assert panel.blocked_details_button.isEnabled()

    dlg = panel._build_blocked_tracks_dialog()
    try:
        table = dlg._table
        path_item = table.item(0, 2)
        assert path_item.toolTip() == tracks[1].filePath
        assert dlg.width() >= 1000
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QStyleOptionViewItem
        opt = QStyleOptionViewItem()
        table.itemDelegateForColumn(2).initStyleOption(opt, table.model().index(0, 2))
        assert opt.textElideMode == Qt.TextElideMode.ElideLeft
    finally:
        dlg.deleteLater()


# --- Punkt 2: Berechnete Note vs. durch Hoeren bestaetigt ---

def test_unrated_views_show_calculated_not_heard_notice(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    tracks = [_make_track(1), _make_track(2)]
    result, recs = _make_result(tracks)

    playlist_panel = app_main.PlaylistPanel()
    playlist_panel.set_playlist_data(
        tracks, result.quality_dict(), transition_recommendations=recs, generation_result=result
    )
    assert "berechnet, nicht durch Hören bestätigt" in playlist_panel.score_notice_label.text()

    mix_panel = app_main.MixTipsPanel()
    mix_panel.set_recommendations(recs, tracks)
    assert "berechnet, nicht durch Hören bestätigt" in mix_panel.transition_list._subtitle.text()

    analytics_panel = app_main.AnalyticsPanel()
    analytics_panel.set_analytics(result.quality_dict(), tracks, 2.0, recs, {})
    assert "berechnet, nicht durch Hören bestätigt" in analytics_panel.score_notice_label.text()


def test_rated_transition_does_not_claim_unheard(qapp, tmp_path):
    from hpg_core.transition_index import transition_rating_id
    from hpg_core.ui.display_status import (
        count_heard_transitions,
        heard_note_for_transition,
        load_heard_transition_notes,
        score_hearing_notice,
    )

    tracks = [_make_track(1), _make_track(2)]
    _res, recs = _make_result(tracks)
    plan_heard = recs[0].plan
    plan_other = replace(plan_heard, mix_out_a=180.0, fade_out_start=180.0, fade_out_end=196.0)
    rec_other = replace(recs[0], plan=plan_other)

    valid_source = {
        "from_path": tracks[0].filePath,
        "to_path": tracks[1].filePath,
        "plan": repr(plan_heard),
    }
    valid_id = transition_rating_id(valid_source)
    tampered_source = {
        "from_path": tracks[0].filePath,
        "to_path": tracks[1].filePath,
        "plan": repr(plan_other),
    }

    ratings_file = tmp_path / "transition_ratings.json"
    ratings_file.write_text(
        json.dumps(
            {
                "format": "hpg_transition_ratings_v1",
                "ratings": {
                    valid_id: {"source": valid_source, "note": 5},
                    "transition:0000manipuliert": {"source": tampered_source, "note": 5},
                },
            }
        ),
        encoding="utf-8",
    )
    heard = load_heard_transition_notes(ratings_file)
    assert heard_note_for_transition(recs[0], heard) == 5
    # Anderer Plan (auch mit manipuliertem Schluessel) darf NICHT als gehoert gelten!
    assert heard_note_for_transition(rec_other, heard) is None
    assert count_heard_transitions([rec_other], heard) == (1, 0)
    notice = score_hearing_notice(1, 1)
    assert "nicht durch Hören bestätigt" not in notice
    assert "durch Hören bewertet" in notice


def test_heard_note_uses_latest_rating_across_renders(tmp_path):
    from hpg_core.transition_index import transition_rating_id
    from hpg_core.ui.display_status import load_heard_transition_notes

    records = {}
    for digest, note, when in [
        ("a", 2, "2026-12-07T04:45:05+01:00"),
        ("b", 3, "2026-12-07T05:20:00+02:00"),
        ("c", 4, "invalid"),
    ]:
        source = dict(from_path="a.wav", to_path="b.wav", plan="mix", preview_sha256=digest * 64)
        records[transition_rating_id(source)] = dict(source=source, note=note, rated_at=when)
    path = tmp_path / "ratings.json"
    for order in (records, dict(reversed(records.items()))):
        path.write_text(json.dumps({"ratings": order}), encoding="utf8")
        assert list(load_heard_transition_notes(path).values()) == [2]


def test_cached_folder_tracks_carries_usability_fields(tmp_path, monkeypatch):
    import sqlite3
    from hpg_core import caching
    from hpg_core.ui.display_status import summarize_track_usability

    f_ok = tmp_path / "ok.mp3"
    f_bad = tmp_path / "bad.mp3"
    f_ok.write_bytes(b"audio-ok")
    f_bad.write_bytes(b"audio-bad")

    t_ok = _make_track(1, usable=True)
    t_ok.filePath = str(f_ok)
    t_ok.fileName = f_ok.name
    t_bad = _make_track(2, usable=False)
    t_bad.filePath = str(f_bad)
    t_bad.fileName = f_bad.name

    db_path = tmp_path / "cache.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(db_path))
    monkeypatch.setattr(caching, "init_cache", lambda: None)
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "none.db"))

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE cache (key TEXT PRIMARY KEY, filepath TEXT, version INTEGER, data TEXT)")
        conn.execute(
            "INSERT INTO cache VALUES ('version', 'system', ?, 'metadata')",
            (caching.CACHE_VERSION,),
        )
        for tr in (t_ok, t_bad):
            k = caching.generate_cache_key(tr.filePath, "")
            conn.execute(
                "INSERT INTO cache VALUES (?, ?, ?, ?)",
                (k, tr.filePath, caching.CACHE_VERSION, json.dumps(caching.track_to_dict(tr))),
            )

    loaded = caching.cached_folder_tracks(str(tmp_path), folder_only=True)
    assert loaded is not None and len(loaded) == 2
    summary = summarize_track_usability(loaded)
    assert summary.total == 2
    assert summary.usable == 1
    assert summary.blocked == 1
    assert summary.blocked_items[0].reason != "Takt noch nicht analysiert"


def test_refresh_hearing_notices_updates_all_views_live(qapp, tmp_path, monkeypatch):
    from hpg_core.ui import display_status

    ratings_file = tmp_path / "transition_ratings.json"
    monkeypatch.setattr(display_status, "default_transition_ratings_path", lambda: ratings_file)

    tracks = [_make_track(1), _make_track(2)]
    result, recs = _make_result(tracks)

    playlist_panel = app_main.PlaylistPanel()
    playlist_panel.set_playlist_data(
        tracks, result.quality_dict(), transition_recommendations=recs, generation_result=result
    )
    mix_panel = app_main.MixTipsPanel()
    mix_panel.set_recommendations(recs, tracks)
    mix_panel._ensure_card(0)
    analytics_panel = app_main.AnalyticsPanel()
    analytics_panel.set_analytics(result.quality_dict(), tracks, 2.0, recs, {}, generation_result=result)

    assert "nicht durch Hören bestätigt" in playlist_panel.score_notice_label.text()
    assert "nicht durch Hören bestätigt" in mix_panel.transition_list._subtitle.text()
    assert "nicht durch Hören bestätigt" in analytics_panel.score_notice_label.text()

    # Jetzt Bewertung speichern und Live-Refresh ausloesen
    from hpg_core.transition_index import transition_rating_id

    rated_source = {
        "from_path": tracks[0].filePath,
        "to_path": tracks[1].filePath,
        "plan": repr(recs[0].plan),
    }
    ratings_file.write_text(
        json.dumps(
            {
                "format": "hpg_transition_ratings_v1",
                "ratings": {
                    transition_rating_id(rated_source): {
                        "source": rated_source,
                        "note": 4,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    playlist_panel.refresh_hearing_notice()
    mix_panel.refresh_hearing_notices()
    analytics_panel.refresh_hearing_notice()

    assert "alle 1 durch Hören bewertet" in playlist_panel.score_notice_label.text()
    assert "alle 1 durch Hören bewertet" in mix_panel.transition_list._subtitle.text()
    assert "alle 1 durch Hören bewertet" in analytics_panel.score_notice_label.text()
    card_texts = [lbl.text() for lbl in mix_panel._detail_cards[0].findChildren(app_main.QLabel)]
    assert any("durch Hören bewertet (Note 4/5)" in txt for txt in card_texts)


# --- Punkt 3: Genre-Herkunft (aus Datei vs. am Ton erkannt) ---

def test_genre_column_and_labels_never_say_automatisch_erkannt(qapp):
    genre_col = next(c for c in PLAYLIST_COLUMNS if c.column == PlaylistColumn.GENRE)
    assert "automatisch erkannt" not in genre_col.tooltip.lower()

    t_id3 = _make_track(1, genre="Psy-Trance", genre_source="id3_tag")
    t_audio = _make_track(2, genre="Techno", genre_source="audio_analysis")
    result, recs = _make_result([t_id3, t_audio])

    panel = app_main.PlaylistPanel()
    panel.set_playlist_data(
        [t_id3, t_audio], result.quality_dict(), transition_recommendations=recs, generation_result=result
    )
    cell_id3 = panel.table.item(0, PlaylistColumn.GENRE).text()
    cell_audio = panel.table.item(1, PlaylistColumn.GENRE).text()
    assert "aus Datei" in cell_id3
    assert "automatisch erkannt" not in cell_id3.lower()
    assert "am Ton erkannt" in cell_audio

    details_id3 = playlist_track_details(t_id3, 0, recs)
    details_audio = playlist_track_details(t_audio, 1, recs)
    assert "aus Datei" in details_id3
    assert "am Ton erkannt" in details_audio


# --- Punkt 4: Suchergebnis aus PlaylistGenerationResult ---

def test_search_summary_displays_all_codex_result_fields(qapp):
    tracks = [_make_track(1), _make_track(2)]
    result, recs = _make_result(
        tracks,
        lists_compared=37,
        pairs_evaluated=940,
        search_seconds=12.5,
        search_end_reason="budget",
        key_violations=2,
        unknown_keys=1,
        strategy_met=False,
        strategy_reason="Keine klaren Energiewellen erkannt.",
    )
    panel = app_main.PlaylistPanel()
    panel.set_playlist_data(
        tracks, result.quality_dict(), transition_recommendations=recs, generation_result=result
    )
    summary = panel.search_summary_label.text()
    assert "nicht eingehalten" in summary
    assert "Keine klaren Energiewellen erkannt." in summary
    assert ".." not in summary
    assert "2 Verstöße gegen die Tonartregel" in summary
    assert "1 Titel ohne Tonart" in summary
    assert "37 ganze Listen" in summary
    assert "12,5 s" in summary


# --- Punkt 6: Genre-Widerspruch (Datei vs. Klang) ---

def test_genre_contradiction_display_sorting_and_single_eval(qapp, monkeypatch):
    from hpg_core import genre_sound

    t_warn_psy = _make_track(1, bpm=122.0, genre="Progressive Psytrance", genre_source="id3_tag")
    t_ok_tech = _make_track(2, bpm=124.0, genre="Techno", genre_source="id3_tag")
    t_warn_tech = _make_track(3, bpm=144.0, genre="Techno", genre_source="id3_tag")

    calls = []

    def fake_contradiction(track):
        calls.append(id(track))
        if track is t_warn_psy:
            return "Techno"
        if track is t_warn_tech:
            return "Psytrance"
        return None

    monkeypatch.setattr(genre_sound, "genre_contradiction", fake_contradiction)
    result, recs = _make_result([t_warn_psy, t_ok_tech, t_warn_tech])

    panel = app_main.PlaylistPanel()
    panel.set_playlist_data(
        [t_warn_psy, t_ok_tech, t_warn_tech],
        result.quality_dict(),
        transition_recommendations=recs,
        generation_result=result,
    )

    # Einmal je Titel berechnet (3 Titel -> 3 Aufrufe)
    assert len(calls) == 3

    item_warn_psy = panel.table.item(0, PlaylistColumn.GENRE)
    item_ok_tech = panel.table.item(1, PlaylistColumn.GENRE)
    item_warn_tech = panel.table.item(2, PlaylistColumn.GENRE)

    assert item_warn_psy.text() == "⚠ Progressive Psytrance (aus Datei)"
    assert "Nach der Datei gehört der Titel zu Psytrance, der Klang ähnelt eher Techno." in item_warn_psy.toolTip()
    assert "weiter das Genre aus der Datei" in item_warn_psy.toolTip()

    assert item_ok_tech.text() == "Techno (aus Datei)"
    assert "⚠" not in item_ok_tech.text()
    assert item_warn_tech.text() == "⚠ Techno (aus Datei)"

    # Sortieren darf nicht vom Warnzeichen abhaengen:
    # Progressive Psytrance < Techno, unabhaengig von '⚠'
    assert item_warn_psy < item_ok_tech
    assert not (item_warn_tech < item_warn_psy)

    # Genre des Tracks bleibt unveraendert
    assert t_warn_psy.genre == "Progressive Psytrance"
    assert t_warn_tech.genre == "Techno"

    # Titeldetails: kein weiterer Aufruf durch cached Wert, zeigt Warnzeichen + Hinweis
    panel.table.setCurrentCell(0, PlaylistColumn.TITLE)
    details = panel.details_text.toPlainText()
    assert len(calls) == 3
    assert "⚠ Progressive Psytrance (aus Datei)" in details
    assert "Nach der Datei gehört der Titel zu Psytrance" in details

    # Uebergangskarte: zeigt Warnzeichen + Tooltip
    mix_panel = app_main.MixTipsPanel()
    mix_panel.set_recommendations(recs, [t_warn_psy, t_ok_tech, t_warn_tech])
    mix_panel._ensure_card(0)
    card = mix_panel._detail_cards[0]
    labels = [lbl.text() for lbl in card.findChildren(app_main.QLabel)]
    tooltips = [lbl.toolTip() for lbl in card.findChildren(app_main.QLabel)]
    assert any("⚠" in txt and "Progressive Psytrance (aus Datei)" in txt for txt in labels)
    assert any("Nach der Datei gehört der Titel zu Psytrance" in tip for tip in tooltips)
