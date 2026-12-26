"""Kurzzeitig fehlender Datensatz bei weiterhin verfügbarem Rekordbox-Importer."""
import pytest

from hpg_core import analysis
from tests.test_cache_reuse_after_rewrite import in_rekordbox, titel  # noqa: F401
from tests.test_consulting_cues import cue_cache  # noqa: F401


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_transient_missing_record_cannot_confirm_stale_auto_cue(
    cue_cache, in_rekordbox, monkeypatch, policy
):
    cue = {"name": "CUE(AUTO)", "position": 1.0}
    read, analyses = cue_cache([cue], policy)
    importer = analysis.get_rekordbox_importer()
    path = str(in_rekordbox.path)
    original_signature = importer.get_track_signature(path)
    cue["position"] = 1.5
    assert original_signature and importer.get_track_signature(path) == original_signature

    # Nur der erste Abruf scheitert. Die echte Signaturfunktion kann beim
    # erneuten Abruf schon wieder den aktuellen Datensatz lesen.
    get_data = importer.get_track_data
    lookups = []

    def transient_lookup(file_path):
        record = get_data(file_path) if lookups else None
        lookups.append(record)
        return record

    monkeypatch.setattr(importer, "get_track_data", transient_lookup)
    result = read()
    assert importer.is_available() and lookups[0] is None
    assert result is None, (len(lookups), result.cue_points)
    if policy == "only":
        assert not analyses
