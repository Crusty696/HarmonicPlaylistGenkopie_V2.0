"""Übergangs- und Cue-Verträge ohne Fenster, Musikdateien oder Modelllauf."""
from types import SimpleNamespace

import pytest


def test_unindexed_recommendations_keep_positional_gaps_across_views():
    import main

    first = SimpleNamespace(plan=SimpleNamespace(mix_out_a=156.0, mix_in_b=12.0))
    gap = SimpleNamespace(plan=None, notes="Kein gemeinsames Raster")
    last = SimpleNamespace(plan=SimpleNamespace(mix_out_a=204.0, mix_in_b=32.0))
    recs = [first, gap, last]
    track = SimpleNamespace(mix_in_point=4.0, mix_out_point=189.0)

    assert main.transition_plans_fuer_timeline([None] * 4, recs) == [first.plan, None, last.plan]
    assert main.mixpunkte_fuer_tabelle(1, track, recs) == (
        12.0, "Übergangsplan", 189.0, "Ungeplant (Analysewert)"
    )
    assert main.mixpunkte_fuer_tabelle(2, track, recs) == (
        4.0, "Ungeplant (Analysewert)", 204.0, "Übergangsplan"
    )
    assert main.empfehlung_fuer_paar(recs, 1) is None
    assert main.ungeplant_begruendung(recs, 1) == gap.notes
    assert main.empfehlung_fuer_paar(recs, 2) is last


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("planned", [True, False])
def test_explicit_boundary_overrides_positional_plan_in_either_order(index, planned):
    import main
    from hpg_core.exporters.rekordbox_xml_exporter import RekordboxXMLExporter

    implicit = SimpleNamespace(plan=SimpleNamespace(mix_out_a=142.0, mix_in_b=16.0))
    plan = SimpleNamespace(mix_out_a=210.0, mix_in_b=24.0) if planned else None
    explicit = SimpleNamespace(index=index, plan=plan, notes="Taktphase ungeklärt")
    recs = [implicit, explicit] if index == 0 else [explicit, implicit]
    track = SimpleNamespace(mix_in_point=6.0, mix_out_point=180.0)
    expected = [None, None]
    expected[index] = plan

    assert main.transition_plans_fuer_timeline([None] * 3, recs) == expected
    assert main.empfehlung_fuer_paar(recs, index) is (explicit if planned else None)
    assert main.empfehlung_fuer_paar(recs, 1 - index) is None
    label = "Übergangsplan" if planned else "Ungeplant (Analysewert)"
    assert main.mixpunkte_fuer_tabelle(index, track, recs)[2:] == (210.0 if planned else 180.0, label)
    assert main.mixpunkte_fuer_tabelle(index + 1, track, recs)[:2] == (24.0 if planned else 6.0, label)
    cues = RekordboxXMLExporter._kandidaten_punkte([None] * 3, recs)
    if planned:
        assert cues[index]["mix_out"] == 210.0
        assert cues[index + 1]["mix_in"] == 24.0
    else:
        assert cues[index] == {"suppress_mix_out": True}
        assert cues[index + 1] == {"suppress_mix_in": True}
        assert main.ungeplant_begruendung(recs, index) == explicit.notes


@pytest.mark.parametrize("reverse", [True, False])
def test_conflicting_explicit_indices_keep_cues_suppressed(reverse):
    from hpg_core.exporters.rekordbox_xml_exporter import RekordboxXMLExporter
    from hpg_core.ui.transition_display import transition_plans_fuer_timeline

    plan = SimpleNamespace(mix_out_a=120., mix_in_b=40.)
    recs = [SimpleNamespace(index=0, plan=None), SimpleNamespace(index="0", plan=plan)]
    if reverse:
        recs.reverse()
    assert transition_plans_fuer_timeline([None, None], recs) == [None]
    assert RekordboxXMLExporter._kandidaten_punkte([None, None], recs) == {
        0: {"suppress_mix_out": True}, 1: {"suppress_mix_in": True},
    }


@pytest.mark.parametrize("index", [False, -1, None, 0.5, "invalid", "9" * 5000],
                         ids=["bool", "negative", "none", "fraction", "text", "oversized"])
def test_invalid_explicit_index_never_falls_back_to_position(index):
    from hpg_core.ui.transition_display import transition_plans_fuer_timeline
    assert transition_plans_fuer_timeline(
        [None, None], [SimpleNamespace(index=index, plan=object())]) == [None]


def test_unplanned_boundary_disables_conflicting_preview(qtbot):
    import main

    panel = main.MixTipsPanel()
    qtbot.addWidget(panel)
    explicit = SimpleNamespace(index=1, plan=None)
    panel.setup_transition_previews([explicit, SimpleNamespace(plan=object())])
    assert panel._preview_transitions == {1: explicit}
    assert not panel._preview_buttons[1].isEnabled()


def test_orphaned_recommendation_has_no_card_or_preview(qtbot):
    import main

    panel = main.MixTipsPanel()
    qtbot.addWidget(panel)
    tracks = [SimpleNamespace(fileName=name) for name in ("a", "b", "c")]
    recs = [SimpleNamespace(index=2, plan=object())]
    panel.set_recommendations(recs, tracks)
    panel.setup_transition_previews(recs)
    assert panel._pair_indices == [0, 1]
    assert not panel._preview_buttons


def test_reversed_recommendations_keep_zero_entry_and_unplanned_exit_separate():
    import main

    track = SimpleNamespace(mix_in_point=24.0, mix_out_point=180.0)
    plan = SimpleNamespace(mix_out_a=120.0, mix_in_b=0.0, overlap=16.0)
    incoming = SimpleNamespace(index=0, plan=plan, kandidat_aktiv=2)
    outgoing = SimpleNamespace(index=1, plan=None, notes="  Kickphase fehlt  ")
    recommendations = [outgoing, incoming]

    assert main.mixpunkte_fuer_tabelle(1, track, recommendations) == (
        0.0, "Übergangsplan · Kandidatenrang 2", 180.0, "Ungeplant (Analysewert)"
    )
    assert main.transition_plans_fuer_timeline([None, track, None], recommendations) == [plan, None]
    assert main.empfehlung_fuer_paar(recommendations, 0) is incoming
    assert main.resolve_transition_mix_points(incoming) == (120.0, 0.0, 16.0)
    assert main.empfehlung_fuer_paar(recommendations, 1) is None
    assert main.ungeplant_begruendung(recommendations, 1) == "Kickphase fehlt"


def test_boolean_index_and_nonfinite_score_leave_valid_neighbor_intact():
    from hpg_core import analysis
    from hpg_core.ai_models import cue_predictor

    phrases = [
        dict(start_s=start, end_s=start + 16, kind=1, mood=1, fill=0)
        for start in (0, 16)
    ]
    binding = analysis._bind_cue_scores(phrases, "source", True)
    metadata = dict(
        status="ok", source=cue_predictor.CUE_SCORE_SOURCE,
        model_hashes=dict(cue_predictor.MODEL_HASHES),
        preprocess_version=cue_predictor.PREPROCESS_VERSION,
    )
    window = dict(status="evaluated", results=[
        dict(metadata, index=0, raw_score=float("nan")),
        dict(metadata, index=True, raw_score=0.95),
        dict(metadata, index=1, raw_score=0.25),
    ])
    assert analysis._bound_cue_scores(phrases, "source", binding, [window]) == {1: 0.25}
