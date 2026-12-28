"""Der letzte bestätigte Rekordbox-Treffer kann älter als die jüngste SQLite-Zeile sein."""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import analysis, caching, track_metadata
from hpg_core.ai_models import cue_service
from hpg_core.models import Track
from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData
from tests.test_cache_reuse_after_rewrite import PRODUCER, _write_wave


@pytest.fixture
def versions(tmp_path, monkeypatch):
    database = tmp_path / "isolated.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "isolated.lock"))
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: {})
    monkeypatch.setattr(track_metadata, "read_collection_metadata", lambda _: {})
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    caching.init_cache()
    source = tmp_path / "synthetic.wav"
    _write_wave(source, 9000)
    path = str(source)
    state = SimpleNamespace(online=True, title="A", signatures={}, tracks={}, path=path,
                            audio=Mock(return_value=None), fast=Mock(return_value=None))
    records = {title: RekordboxTrackData(title=title, artist="DJ", genre="Techno",
                                         bpm=120., duration=4., camelot_code="8A")
               for title in ("A", "B")}
    rb = object.__new__(RekordboxImporter)
    rb.is_available = lambda: state.online
    rb.get_track_data = lambda _: records[state.title] if state.online else None
    rb.get_beatgrid = lambda _: [dict(time=i * .5, beat=i % 4 + 1) for i in range(9)]
    rb.get_phrases = lambda _, duration=None: []
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: rb)
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", state.fast)
    monkeypatch.setattr(analysis, "_analyze_audio_path", state.audio)

    # A zuerst speichern, B zuletzt. Beide Zeilen gehören zur selben Datei.
    for title in ("A", "B"):
        state.title = title
        signature = rb.get_track_signature(path) + "|neural:" + PRODUCER
        state.signatures[title] = signature
        track = Track(path, source.name, title=title, artist="DJ", genre="Techno",
                      duration=4., bpm=120., camelotCode="8A",
                      analysis_mode="rekordbox_fast_tail", rekordbox_signature=signature)
        assert caching.cache_track(caching.generate_cache_key(path, signature), track)
        state.tracks[title] = track
    assert state.signatures["A"] != state.signatures["B"]

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as observer:
        keys = observer.execute("SELECT key FROM cache WHERE key != 'version' ORDER BY rowid")
        assert [row[0] for row in keys] == [
            caching.generate_cache_key(path, state.signatures[t]) for t in ("A", "B")]

        def read(policy):
            # Dieselbe Beobachterverbindung erkennt auch Commits mit identischen Nutzdaten.
            before = observer.execute("PRAGMA data_version").fetchone()
            result = analysis.analyze_track(path, cache_policy=policy, refresh_cached_features=False)
            if policy in ("only", "fresh"):
                assert observer.execute("PRAGMA data_version").fetchone() == before
            return result

        state.read = read
        yield state


def _confirm(state, title, policy):
    # Vor dem Einfrieren konnte ein Online-Treffer eine ältere Zeile bestätigen.
    key = caching.generate_cache_key(state.path, state.signatures[title])
    if policy == "only":
        with closing(sqlite3.connect(Path(caching.CACHE_FILE).as_uri() + "?mode=ro", uri=True)) as db:
            caching.confirm_rekordbox_hit(key, connection=db)
    else:
        track = caching.get_cached_track(key, file_path=state.path)
        caching.confirm_rekordbox_hit(key, observed=track._rb_observed)


def _confirm_a_after_b(state, policy):
    _confirm(state, "A", policy)
    for title in ("A", "B", "A"):
        state.title = title
        hit = state.read(policy)
        assert (hit.title, hit.rekordbox_signature, hit.analysis_origin) == (
            title, state.signatures["A"], "cache")
    state.fast.assert_not_called()
    state.audio.assert_not_called()


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_newest_valid_row_wins_without_confirmation(versions, policy):
    for versions.title in ("A", "B", "A"):
        assert versions.read(policy).rekordbox_signature == versions.signatures["B"]
    versions.online = False
    assert versions.read(policy).title == "B"


@pytest.mark.parametrize("online", ["reuse", "only"])
@pytest.mark.parametrize("locked", ["reuse", "only"])
def test_locked_uses_last_confirmed_hit_in_same_process(versions, online, locked):
    _confirm_a_after_b(versions, online)
    versions.online = False
    hit = versions.read(locked)
    versions.fast.assert_not_called()
    versions.audio.assert_not_called()
    assert hit is not None and hit.analysis_origin == "cache"
    assert hit.title == "A"
    assert hit.rekordbox_signature == versions.signatures["A"]


@pytest.mark.parametrize("online", [True, False])
def test_fresh_bypasses_direct_and_locked_hits(versions, online):
    _confirm_a_after_b(versions, "reuse")
    versions.online = online
    assert versions.read("fresh") is None
    expected, unused = (versions.fast, versions.audio) if online else (versions.audio, versions.fast)
    expected.assert_called_once()
    assert expected.call_args.kwargs["cache_policy"] == "fresh"
    unused.assert_not_called()


@pytest.mark.parametrize("policy", ["reuse", "only"])
def test_disabled_rekordbox_keeps_last_hit(versions, monkeypatch, policy):
    _confirm_a_after_b(versions, "reuse")
    versions.online = False
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    assert versions.read(policy).rekordbox_signature == versions.signatures["A"]
    versions.fast.assert_not_called()
    versions.audio.assert_not_called()


def _read_locked_in_child(path):
    """Frischer Interpreter kennt nur den isolierten Cache und die Quelldatei."""
    analysis.get_rekordbox_importer = lambda: SimpleNamespace(
        is_available=lambda: False, get_track_data=lambda _: None, get_track_signature=lambda _: "")
    analysis.read_collection_metadata = track_metadata.read_collection_metadata = lambda _: {}
    cue_service.core_fingerprint = lambda: PRODUCER
    analysis._analyze_audio_path = analysis._analyze_rekordbox_path = Mock(
        side_effect=AssertionError("Keine Analyse bei gesperrtem Nur-Cache-Lesen"))
    hit = analysis.analyze_track(path, cache_policy="only")
    print(json.dumps(None if hit is None else [hit.title, hit.rekordbox_signature, hit.analysis_origin]))


@pytest.mark.parametrize("save_b_again", [False, True], ids=["last-read-A", "new-write-B"])
def test_locked_after_restart_uses_latest_confirmation_or_new_write(versions, save_b_again):
    _confirm_a_after_b(versions, "reuse")
    if save_b_again:
        # Kein Online-Lesen von B nach der letzten Bestätigung von A.
        key = caching.generate_cache_key(versions.path, versions.signatures["B"])
        assert caching.cache_track(key, versions.tracks["B"])

    database = Path(caching.CACHE_FILE)
    env = dict(os.environ, HPG_CACHE_FILE=str(database),
               HPG_MIX_ANALYSER_DB=str(database.parent / "absent.db"))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as observer:
        before = observer.execute("PRAGMA data_version").fetchone()
        child = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; from tests.test_consulting_locked import _read_locked_in_child; "
             "_read_locked_in_child(sys.argv[1])", versions.path],
            cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True,
            text=True, timeout=60, check=False,
        )
        assert child.returncode == 0, child.stderr
        assert observer.execute("PRAGMA data_version").fetchone() == before
    expected = "B" if save_b_again else "A"
    assert json.loads(child.stdout.splitlines()[-1]) == [expected, versions.signatures[expected], "cache"]


def test_locked_new_write_beats_delayed_confirmation(versions, monkeypatch):
    """B wird zwischen dem SQLite-Lesen von A und dessen Bestätigung ersetzt."""
    read_track = analysis.get_cached_track
    key_b = caching.generate_cache_key(versions.path, versions.signatures["B"])
    writes = []

    def read_then_write(*args, **kwargs):
        hit = read_track(*args, **kwargs)
        assert hit.rekordbox_signature == versions.signatures["A"]
        with closing(sqlite3.connect(Path(caching.CACHE_FILE).as_uri() + "?mode=ro", uri=True)) as db:
            def b_rowid():
                return db.execute("SELECT rowid FROM cache WHERE key = ?", (key_b,)).fetchone()[0]

            before = b_rowid()
            assert caching.cache_track(key_b, versions.tracks["B"])
            writes.append((before, b_rowid()))
        return hit

    versions.title = "A"
    _confirm(versions, "A", "reuse")
    with monkeypatch.context() as patch:
        patch.setattr(analysis, "get_cached_track", read_then_write)
        assert versions.read("reuse").title == "A"
    assert len(writes) == 1 and writes[0][1] > writes[0][0]
    versions.online = False
    hit = versions.read("only")
    versions.fast.assert_not_called()
    versions.audio.assert_not_called()
    assert (hit.title, hit.rekordbox_signature) == ("B", versions.signatures["B"])


@pytest.mark.parametrize("prior_confirmation", [False, True], ids=["latest-row-B", "confirmed-A"])
def test_locked_other_process_reuse_supersedes_local_only(
        versions, monkeypatch, prior_confirmation):
    """Zwei getrennte Prozessspeicher sehen dieselbe temporäre SQLite-Datei."""
    first, second = {}, {}
    monkeypatch.setattr(caching, "_read_only_hits", first)
    versions.title = "A"
    if prior_confirmation:
        _confirm(versions, "A", "reuse")
        assert versions.read("reuse").title == "A"
    _confirm(versions, "A", "only")
    assert versions.read("only").title == "A"
    versions.online = False
    assert versions.read("only").title == "A"

    with monkeypatch.context() as other:
        other.setattr(caching, "_read_only_hits", second)
        versions.online = True
        versions.title = "B"
        _confirm(versions, "B", "reuse")
        assert versions.read("reuse").rekordbox_signature == versions.signatures["B"]
        versions.online = False
        assert versions.read("only").title == "B"

    hit = versions.read("only")
    versions.fast.assert_not_called()
    versions.audio.assert_not_called()
    assert (hit.title, hit.rekordbox_signature) == ("B", versions.signatures["B"])

@pytest.mark.parametrize("confirmation", ["only", "reuse"])
def test_external_write_after_confirmation(versions, confirmation):
    _confirm_a_after_b(versions, confirmation)
    track = versions.tracks["B"]
    signature = track.rekordbox_signature.replace("|neural:", "|mixnames:" + "b"*64 + "|neural:")
    track.rekordbox_signature = signature
    assert caching.cache_track(caching.generate_cache_key(versions.path, signature), track)
    versions.online = False
    assert versions.read("only").rekordbox_signature == signature
