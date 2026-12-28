"""Cue-Aktualität über beide echten SQLite-Lesewege mit synthetischer WAV."""
import pytest

from hpg_core import analysis, caching
from hpg_core.grid_evidence import shift_cues
from hpg_core.mix_candidates import normalize_cues
from hpg_core.rekordbox_importer import RekordboxImporter
from tests.test_cache_reuse_after_rewrite import PRODUCER, in_rekordbox, titel  # noqa: F401


@pytest.fixture
def cue_cache(in_rekordbox, monkeypatch):
    # Die gemeinsame Fixture isoliert SQLite und ersetzt beide Frischpfade
    # durch Zähler, die None zurückgeben. Nur die RB-Datenquellen simulieren.
    state = in_rekordbox
    path = str(state.path)
    importer = object.__new__(RekordboxImporter)
    importer.is_available = lambda: state.available
    importer.get_track_data = lambda _: state.record if state.available else None
    importer.get_beatgrid = lambda _: [
        dict(time=i * 0.5, beat=i % 4 + 1) for i in range(9)
    ]
    importer.get_phrases = lambda _, duration=None: state.phrases
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: importer)

    def seed(cues, policy, *, offset_ms=0.0):
        state.record.cue_points = cues
        template_key = caching.generate_cache_key(path, state.signature + "|neural:" + PRODUCER)
        track = caching.get_cached_track(template_key, file_path=path)
        track.grid_time_offset_ms = offset_ms
        track.cue_points = shift_cues(
            normalize_cues(cues, duration=track.duration), offset_ms, duration=track.duration
        )
        signature = importer.get_track_signature(path)
        assert signature
        track.rekordbox_signature = signature + "|neural:" + PRODUCER
        key = caching.generate_cache_key(path, track.rekordbox_signature)
        assert caching.cache_track(key, track)

        def read(policy=policy):
            return analysis.analyze_track(path, cache_policy=policy, refresh_cached_features=False)

        baseline = read()
        assert baseline is not None and baseline.cue_points == track.cue_points
        assert not state.analyses
        return read, state.analyses

    return seed


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("name", ["CUE(AUTO)", ""], ids=["auto", "leer"])
def test_moved_cue_keeps_saved_time(cue_cache, policy, name):
    cue = {"name": name, "position": 1.0}
    read, analyses = cue_cache([cue], policy)
    cue["position"] = 1.5
    result = read()
    assert result.cue_points[0]["t"] == 1.0
    assert result.cue_points[0]["name"] == name
    assert not analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("change", ["color", "order"])
def test_cosmetic_cue_change_keeps_sqlite_hit(cue_cache, policy, change):
    cues = [{"name": "CUE(AUTO)", "position": 1.0, "color": 1},
            {"name": "", "position": 3.5, "color": 2}]
    expected = normalize_cues(cues, duration=4.0)
    assert len(expected) == 2
    read, analyses = cue_cache(cues, policy)
    if change == "color":
        cues[0]["color"] = 7
    else:
        cues.reverse()
    assert normalize_cues(cues, duration=4.0) == expected
    result = read()
    assert result is not None and result.cue_points == expected
    assert not analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_shift_preserves_saved_corrected_time(cue_cache, policy):
    cue = {"name": "CUE(AUTO)", "position": 1.0}
    read, analyses = cue_cache([cue], policy, offset_ms=25.0)
    # Die neue Rohzeit entspricht der alten korrigierten Zeit. Nach erneuter
    # Rasterkorrektur liegt der aktuelle Cue bei 1,050 s.
    cue["position"] = 1.025
    result = read()
    assert result.cue_points[0]["t"] == 1.025
    assert result.cue_points[0]["name"] == "CUE(AUTO)"
    assert not analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_equivalent_duplicate_keeps_hit(cue_cache, policy):
    cues = [{"name": "", "position": 1.25}]
    read, analyses = cue_cache(cues, policy)
    cues.append(dict(cues[0]))
    result = read()
    assert result is not None and result.cue_points == normalize_cues(cues, duration=4.0)
    assert len(result.cue_points) == 1
    assert not analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_provenance_change_keeps_saved_cues(cue_cache, policy):
    cue = {"name": "CUE(AUTO)", "position": 1.0}
    read, analyses = cue_cache([cue], policy)
    name = cue["name"]
    cue["name"] = ""
    result = read()
    assert result.cue_points[0]["t"] == 1.0
    assert result.cue_points[0]["name"] == name
    assert not analyses


def test_fresh_uses_current_imported_cue(cue_cache, monkeypatch):
    cue = {"name": "CUE(AUTO)", "position": 1.0}
    read, analyses = cue_cache([cue], "only")
    cue["position"] = 1.5
    received = []

    def capture(**kwargs):
        received.append((kwargs["cache_policy"], kwargs["rekordbox_data"].cue_points[0]["position"]))

    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", capture)
    assert read("fresh") is None
    assert received == [("fresh", 1.5)]
    assert not analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_locked_keeps_last_confirmed_cues(cue_cache, in_rekordbox, policy):
    cues = [{"name": "", "position": 0.5}, {"name": "CUE(AUTO)", "position": 3.0}]
    read, analyses = cue_cache(cues, policy)
    in_rekordbox.available = False
    result = read()
    assert result is not None and result.analysis_origin == "cache"
    assert result.cue_points == normalize_cues(cues, duration=4.0)
    assert not analyses
