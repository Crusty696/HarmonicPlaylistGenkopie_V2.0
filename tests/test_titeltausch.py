"""Markierte Titel austauschen: gleiche Richtung, neue Songs, Rest bleibt stehen."""
import json
import sqlite3
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from hpg_core import analysis, caching, verified_playlist as verified
from hpg_core.ai_models import cue_service
from hpg_core.playlist_replacement import replace_positions
from hpg_core.playlist_selection import song_key, transition_history_key
from hpg_core.replacement_library import load_replacement_library
from tests.test_reparatur_suche import _generate, _tracks


@pytest.fixture
def rendered(monkeypatch):
    monkeypatch.setattr("pathlib.Path.is_file", lambda path: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_skip_dead_deck_a_windows", lambda render: render)
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (
        True, {"source_proof_status": "source_and_pcm_bound"}))
    monkeypatch.setattr(verified, "_assert_current_observations", lambda *_: None)


def _names(result):
    return [track.fileName for track in result.tracks]


@pytest.mark.parametrize("slots", [{0}, {1}, {3}, {1, 2}])
def test_replacement_changes_only_the_marked_places(rendered, slots):
    tracks = _tracks("abcdefgh")
    base = _generate(tracks, 4)
    changed, proofs, removed = replace_positions(base, slots, tracks)
    assert len(proofs) == 3 and verified.transitions_fit(changed)
    before, after = _names(base), _names(changed)
    assert {i for i in range(4) if before[i] != after[i]} == slots
    assert not {after[i] for i in slots} & set(before)
    assert removed == {song_key(base.tracks[i]) for i in slots}


def test_replacement_never_returns_removed_titles_or_another_direction(rendered):
    tracks = _tracks("abcdef")
    base = _generate(tracks, 3)
    unused = [track for track in tracks if track.fileName not in _names(base)]
    other = unused[1]
    other.genre = "Techno" if base.tracks[0].genre != "Techno" else "Psytrance"
    changed, _proofs, _removed = replace_positions(
        base, {1}, tracks, excluded={song_key(unused[0])})
    assert _names(changed)[1] == unused[2].fileName
    with pytest.raises(ValueError, match="Das bisherige Set bleibt erhalten"):
        replace_positions(base, {1}, tracks, excluded={song_key(unused[0]), song_key(unused[2])})


def test_library_offers_the_whole_direction_from_the_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: "kern")
    genres = {"set": "Techno", "melodic": "Melodic Techno", "house": "Progressive House",
              "goa": "Psytrance", "trance": "Trance"}
    tracks = {}
    with sqlite3.connect(tmp_path / "cache.db") as con:
        con.execute("CREATE TABLE cache (key TEXT PRIMARY KEY, filepath TEXT, version INTEGER, data TEXT)")
        for name, genre in genres.items():
            path = tmp_path / f"{name}.wav"
            path.write_bytes(b"x")
            tracks[str(path)] = SimpleNamespace(
                track_id=name, filePath=str(path), fileName=path.name, genre=genre,
                detected_genre="", bpm=128.)
            con.execute("INSERT INTO cache VALUES (?, ?, ?, ?)", (
                caching.generate_cache_key(str(path), "s|neural:kern"), str(path), caching.CACHE_VERSION,
                json.dumps(dict(genre=genre, bpm=128., rekordbox_signature="s|neural:kern"))))
    monkeypatch.setattr(caching, "_cache_marker_is_current", lambda marker: True)
    monkeypatch.setattr(analysis, "analyze_track", lambda path, cache_policy: tracks[path])
    base = SimpleNamespace(tracks=[tracks[str(tmp_path / "set.wav")]])
    found = load_replacement_library(base)
    assert {track.track_id for track in found} == {"set", "melodic", "house"}


def test_replacement_keeps_half_of_the_set_new(rendered):
    tracks = _tracks("abcdefgh")
    base = _generate(tracks, 4)
    names = _names(base)
    unused = [track for track in tracks if track.fileName not in names]
    # Zwei Titel des Sets und alle freien außer einem standen schon in der Liste davor.
    before = {song_key(base.tracks[0]), song_key(base.tracks[1]), *(song_key(t) for t in unused[1:])}
    changed, _proofs, _removed = replace_positions(base, {3}, tracks, previous=before)
    assert _names(changed)[3] == unused[0].fileName
    with pytest.raises(ValueError, match="Nur 1 weitere Titel"):
        replace_positions(base, {2, 3}, tracks, previous=before)
    # Ein alter Titel darf einen alten ersetzen.
    swapped, _proofs, _removed = replace_positions(base, {0, 3}, tracks, previous=before)
    assert sum(song_key(track) in before for track in swapped.tracks) == 2


def test_replacement_prefers_unused_pairs(rendered):
    tracks = _tracks("abcdef")
    base = _generate(tracks, 3)
    free = [track for track in tracks if track.fileName not in _names(base)]
    first, _proofs, _removed = replace_positions(base, {2}, tracks)
    used = {transition_history_key(base.tracks[1], first.tracks[2]): 1}
    second, _proofs, _removed = replace_positions(base, {2}, tracks, transition_history=used)
    assert second.tracks[2].fileName != first.tracks[2].fileName
    everything = {transition_history_key(base.tracks[1], track): 1 for track in free}
    third, _proofs, _removed = replace_positions(base, {2}, tracks, transition_history=everything)
    assert verified.transitions_fit(third)


def test_plan_is_found_again_when_only_its_label_differs(rendered, monkeypatch):
    from hpg_core import playlist_replacement
    tracks = _tracks("abcdefgh")
    base = _generate(tracks, 4)
    real = playlist_replacement._rank_fixed_boundaries

    def relabelled(*args, **kwargs):
        snapshots, maps, saved = real(*args, **kwargs)
        renamed = tuple(replace(c, out_schemas=("anders",), key=(*c.key[:4], ("anders",), *c.key[5:])) for c in snapshots[0])
        lookup = {new.key: maps[0][old.key] for new, old in zip(renamed, snapshots[0])}
        return (renamed,), (lookup,), saved

    monkeypatch.setattr(playlist_replacement, "_rank_fixed_boundaries", relabelled)
    changed, _proofs, _removed = replace_positions(base, {3}, tracks)
    assert [rec.plan for rec in changed.recommendations[:2]] == [rec.plan for rec in base.recommendations[:2]]


def test_replacement_keeps_an_unchanged_transition_that_fails_the_audio_check(rendered, monkeypatch):
    """Eine gewarnte Wahl anderswo in der Liste darf den Austausch nicht verhindern."""
    tracks = _tracks("abcdefgh")
    base = _generate(tracks, 4)
    kept = base.tracks[0].filePath

    def render(_render, _clip, _plan, first, _second):
        if first.filePath == kept:
            return False, {"rejection": "nicht messbar"}
        return True, {"source_proof_status": "source_and_pcm_bound"}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    changed, proofs, _ = replace_positions(base, {3}, tracks)
    assert _names(changed)[:3] == _names(base)[:3] and _names(changed)[3] != _names(base)[3]
    assert changed.recommendations[0].plan == base.recommendations[0].plan
    assert [proof.get("rejection") for proof in proofs] == ["nicht messbar", None, None]
    with pytest.raises(ValueError, match="Das bisherige Set bleibt erhalten"):
        replace_positions(base, {1}, tracks)
