from concurrent.futures import Future
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import hearing_playback, parallel_analyzer, verified_playlist
from hpg_core.playlist import _build_generation_result, resolve_run_scoring_context
from hpg_core.playlist_results import TrackOccurrence
from tests.fixtures.track_factories import make_track


def test_completed_analysis_survives_delayed_progress_callback(monkeypatch):
    clock = SimpleNamespace(now=0.)
    first, second = (make_track(filePath=name, analysis_mode="librosa_full_or_tail")
                     for name in ("A.wav", "B.wav"))
    a, b = Future(), Future()
    a.set_result(first)
    executor = Mock(_processes={}, _hpg_cue_owner=None, _hpg_cache_root=None)
    executor.submit.side_effect = [a, b]
    monkeypatch.setattr(parallel_analyzer, "_create_executor", lambda *_: executor)
    monkeypatch.setattr(parallel_analyzer, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(parallel_analyzer.config, "analysis_timeout_seconds", lambda _: 1.)

    def progress(_current, _total, message):
        if message.endswith("A.wav"):
            clock.now = .9
            b.set_result(second)
            clock.now = 1.1

    analyzer = parallel_analyzer.ParallelAnalyzer(max_workers=2)
    assert analyzer.analyze_files(["A.wav", "B.wav"], progress_callback=progress) == [first, second]


def test_batch_timeout_lists_all_skipped_files(monkeypatch, caplog):
    executor = Mock(_processes={}, _hpg_cue_owner=None, _hpg_cache_root=None)
    executor.submit.side_effect = lambda *_: Future()
    clock = SimpleNamespace(now=0.)

    def wait(futures, **_kwargs):
        clock.now = .5
        return set(), futures

    monkeypatch.setattr(parallel_analyzer, "_create_executor", lambda *_: executor)
    monkeypatch.setattr(parallel_analyzer, "wait", wait)
    monkeypatch.setattr(parallel_analyzer, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(parallel_analyzer.config, "analysis_timeout_seconds", lambda _: 10.)
    monkeypatch.setattr(parallel_analyzer.config, "PARALLEL_HANG_DEADLINE_MAX", .5)

    result = parallel_analyzer.ParallelAnalyzer(max_workers=2).analyze_files(["A.wav", "B.wav", "C.wav"])

    assert result == []
    assert executor.submit.call_count == 2
    message, = [r.message for r in caplog.records if "Batch-Timeout" in r.message]
    assert all(filename in message for filename in ("A.wav", "B.wav", "C.wav"))


def test_transition_repair_recovers_pinned_candidate_outside_shortlist():
    tracks = {name: make_track(filePath=f"{name}.wav", fileName=name, bpm=bpm)
              for name, bpm in [("A", 124), ("C", 126), ("B", 130), ("X", 128)]}
    a, c, b = (tracks[name] for name in "ACB")
    a.mix_out_candidates = [replace(a.mix_out_candidates[0], t=60 / a.bpm * 32 * i) for i in range(5, 14)]
    c.mix_in_candidates = [replace(c.mix_in_candidates[0], t=60 / c.bpm * 32 * i) for i in range(3, 9)]
    occurrences = tuple(TrackOccurrence("repair", i, track) for i, track in enumerate((a, c, b)))
    context = resolve_run_scoring_context("Harmonic Flow")
    rank = verified_playlist._rank_fixed_boundaries
    shortlist = rank(occurrences[:2], 2., context, {}, max_combinations=30)[0][0]
    snapshots, maps, saved = rank(occurrences, 2., context, {}, max_combinations=30, exhaustive=True)
    short_keys = {candidate.key[:-1] for candidate in shortlist}
    assert len(shortlist) == 30
    pinned = next(candidate for candidate in snapshots[0] if candidate.key[:-1] not in short_keys)
    base = _build_generation_result(
        run_id="repair", mode="Harmonic Flow", occurrences=occurrences,
        input_tracks=3, invalid_bpm_excluded=0, bpm_tolerance=2., context=context,
        choice_snapshot={}, ranked_boundaries=(((pinned,), snapshots[1]), maps, saved),
    )
    assert base.boundaries[0].selected == pinned
    assert base.boundaries[1].selected is None

    proposal = verified_playlist.propose_transition_repair(base, 1, "insert", tracks.values())

    assert [track.fileName for track in proposal.tracks] == list("ACXB")
    assert proposal.boundaries[0].selected.key[:-1] == pinned.key[:-1]
    assert proposal.recommendations[0].plan == base.recommendations[0].plan
    assert verified_playlist.transitions_fit(proposal)


@pytest.mark.parametrize("case", ["late", "failed", "stuck", "success"])
def test_playback_checks_deadline_and_exit_before_publishing(monkeypatch, case):
    clock = SimpleNamespace(now=0.)
    process = Mock(exitcode=1 if case == "failed" else 0)
    process.is_alive.return_value = case == "stuck"

    def read():
        clock.now = 1.1 if case == "late" else .2
        return True, b"audio"

    receiver = Mock()
    receiver.poll.return_value = True
    receiver.recv.side_effect = read
    sender = Mock()
    context = Mock()
    context.Pipe.return_value = receiver, sender
    context.Process.return_value = process
    monkeypatch.setattr(hearing_playback.multiprocessing, "get_context", lambda _: context)
    monkeypatch.setattr(hearing_playback, "time", SimpleNamespace(monotonic=lambda: clock.now))
    worker = hearing_playback.HearingAudioWorker({}, timeout=1.)
    ready, errors = [], []
    worker.audio_ready.connect(ready.append)
    worker.audio_error.connect(errors.append)

    worker.run()

    if case == "stuck":
        process.kill.assert_called_once()
        assert all(call.kwargs.get("timeout") is not None for call in process.join.call_args_list)
        process.close.assert_not_called()
    if case == "success":
        assert ready == [b"audio"]
        assert errors == []
    else:
        expected = {"late": "Zeitlimit", "failed": "(1)", "stuck": "nicht beendet"}
        assert not ready
        assert any(expected[case] in error for error in errors)


def test_saved_set_retains_feature_measurements_across_model_profiles(monkeypatch, tmp_path):
    from hpg_core.ai_models import deep_features
    from hpg_core.ai_models.native_audio_reader import CONTRACT
    from hpg_core.caching import dict_to_track, track_to_dict
    from hpg_core.models import Track
    from hpg_core.playlist import generate_playlist_result
    from hpg_core.saved_set import load_result, save_result
    from tests.test_deep_features import embedding

    fingerprints = {"embedding": "b" * 64, "stems": "c" * 64}
    monkeypatch.setattr(deep_features, "config_fingerprint", lambda: fingerprints)
    measurements = embedding()
    measurements["version"] = 5
    reader = dict(reader_backend="rekordbox-mpg123", reader_contract=CONTRACT)
    measurements["data"].update(
        **reader,
        visualization=dict(status="unavailable", reason="models_unavailable",
                           coordinates=[None, None], model_hashes=[], calibrated=False),
        danceability=dict(status="unavailable", reason="models_unavailable", values=[None, None],
                          model_sha256=deep_features.ENERGY_HASH, providers=[], calibrated=False),
    )
    stems = dict(version=3, kind="stems", duration=58., fingerprint="a" * 64, status="ok", reason=None,
                 data=dict(**reader, curves={kind: [.1] * 58 for kind in ("vocals", "bass", "drums", "other")},
                           hop_s=1., sample_rate=44100, samples=58 * 44100,
                           model_sha256=deep_features.MODEL_HASHES["hdemucs.onnx"],
                           dll_sha256=deep_features.DLL_HASH, provider_request="CPU", provider_verified=False,
                           scale="stereo_rms_normalized_pcm", calibrated=False))
    track = Track(filePath="track.wav", fileName="track.wav", duration=58., bpm=120.,
                  analysis_mode="librosa_full_or_tail", embedding_analysis=measurements, stem_analysis=stems)
    result = generate_playlist_result([track], "Harmonic Flow")
    path = tmp_path / "playlist.hpgset"
    save_result(path, result)

    restored = load_result(path)

    cached = dict_to_track(track_to_dict(track))
    assert restored.tracks[0].embedding_analysis == measurements
    assert restored.tracks[0].stem_analysis == stems
    assert cached.embedding_analysis["reason"] == "stale_feature_producer"
    assert cached.stem_analysis["reason"] == "stale_feature_producer"
