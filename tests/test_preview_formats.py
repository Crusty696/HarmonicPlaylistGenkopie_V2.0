"""Blindfolge mit rein synthetischen Metadaten, ohne Player oder Audio."""

import csv
import json

import pytest

from hpg_core.hearing_preview import load_candidate_preview
from hpg_core.transition_index import rated_candidate_count
from tools import hoertest_server as hs


@pytest.mark.parametrize("bad_rank", [True, 1.0, [], {}, "1", 3])
def test_preview_counts_only_distinct_rated_candidates(bad_rank):
    def rating(rank, note=3, group="current"):
        return {"note": note, "source": {
            "candidate_set_id": group, "candidate_snapshot": {"rank": rank},
        }}

    records = {
        "bad": rating(bad_rank), "foreign": rating(1, group="old"),
        "invalid": rating(1, True), "zero": rating(1, 0), "high": rating(1, 6),
        "first": rating(2, 1), "again": rating(2, 5),
    }
    assert rated_candidate_count(records, "current", [{"rank": 1}, {"rank": 2}]) == 1


@pytest.mark.parametrize("schema", [
    hs.BEWERTUNG_KANDIDATEN_SPALTEN,
    hs.BEWERTUNG_KANDIDATEN_CLUSTER_SPALTEN,
    hs.BEWERTUNG_DREINOTEN_SPALTEN,
    hs.BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN,
    ("pair_id", "clip_id", "fremd"),
])
@pytest.mark.parametrize("count", [1, 2])
def test_blind_order_across_rating_formats(tmp_path, schema, count):
    clips = tmp_path / "clips"
    clips.mkdir()
    ids = ["001_k1", "001_k2"][:count]
    with (tmp_path / "bewertung.csv").open("w", newline="", encoding="utf-8") as ratings, (
        tmp_path / "merkmale.csv"
    ).open("w", newline="", encoding="utf-8") as features:
        writer = csv.DictWriter(ratings, fieldnames=schema)
        writer.writeheader()
        paths = csv.writer(features)
        paths.writerow(("pair_id", "clip_id", "clip"))
        for cid in ids:
            (clips / f"{cid}.wav").touch()
            writer.writerow({"pair_id": "001", "clip_id": cid})
            paths.writerow(("001", cid, f"clips/{cid}.wav"))
    (tmp_path / "reihenfolge.json").write_text(
        json.dumps({"001": {"clips": ids[::-1]}}), encoding="utf-8"
    )
    if "fremd" in schema:
        with pytest.raises(ValueError, match="Bewertungsspaltenfolge"):
            load_candidate_preview(tmp_path)
    else:
        pairs = load_candidate_preview(tmp_path)
        assert [[p.stem for p in pair] for pair in pairs] == [ids[::-1]]
