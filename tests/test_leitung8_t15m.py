"""Längenwechsel mit echter Auswahl und gespeicherter Vorgängerliste, ohne Audio."""
import random

import main
from hpg_core.models import Track
from hpg_core.playlist_selection import load_last_songs, select_tracks, song_key, song_pool
from tests.test_reparatur_oberflaeche import repair, window
from tests.test_transition_repair import make_set


def test_fixed_rotation_across_replacement_and_all(window, repair, monkeypatch, tmp_path):
    library = []
    for i in range(120):
        path = tmp_path / f"synthetic-{i}.wav"
        path.touch()
        library.append(Track(str(path), path.name, artist="DJ", title=f"Song {i}", bpm=128.0))

    # Der echte Startpfad liest die Vorgängerliste. Nur Auswahl und Veröffentlichung
    # synchron ausführen, ohne Thread, strategische Sortierung oder Audioprüfung.
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", lambda self: None)
    history = window._last_songs_file()

    def generate(length, known, pool):
        window.analyzed_raw_tracks = list(pool)
        window._run_settings = dict(strategy="Harmonic Flow", bpm_tolerance=2.0,
                                    advanced_params={}, playlist_length=length, verify_audio=False)
        window.on_ai_worker_finished()
        worker = window.playlist_worker
        assert worker.selection_length == length
        assert worker.previous_songs == (known if length else set())
        # Alte Titel absichtlich bevorzugen, damit die Quote tatsächlich begrenzt.
        selected, worker.selection_report = select_tracks(
            song_pool(worker.tracks) if length else worker.tracks,
            worker.selection_length, worker.selection_history, previous=worker.previous_songs,
            rng=random.Random(12), compatibility=lambda _, b: 100 if song_key(b) in known else 0,
        )
        result = make_set(*selected)
        window._on_playlist_generation_done(result, worker)
        window._cleanup_playlist_worker(worker)
        assert window.current_generation_result is result
        keys = set(map(song_key, window.playlist))
        assert len(keys) == len(window.playlist) == (length or len(pool))
        if length:
            assert set(load_last_songs(history)) == keys
            assert set(load_last_songs(history, before=True)) == known
        return keys

    first = generate(30, set(), library)
    short = generate(15, first, library)
    assert len(short - first) >= 8
    medium = generate(62, short, library)
    assert len(medium - short) >= 31

    old = list(window.playlist)
    extra = next(t for t in library if song_key(t) not in medium | short)
    proposal = make_set(extra, *old[1:])
    dialog = repair.apply(proposal, "positions", (0,))
    assert dialog.return_value.worker.previous == short
    assert window.current_generation_result is proposal
    known = medium | {song_key(extra)}
    assert set(load_last_songs(history)) == known  # Auch der entfernte Titel bleibt bekannt.
    assert window._songs_before(proposal.tracks) == short

    large = generate(100, known, library)
    assert len(large - known) >= 50
    snapshot = history.read_bytes()
    # Alle enthält ausschließlich bekannte Titel. Der nächste feste Lauf muss
    # trotzdem die vollständige 100er-Liste als Vergleich verwenden.
    subset = window.playlist[:15]
    assert generate(0, large, subset) == set(map(song_key, subset))
    assert history.read_bytes() == snapshot
    again = generate(15, large, library)
    assert len(again - large) >= 8
