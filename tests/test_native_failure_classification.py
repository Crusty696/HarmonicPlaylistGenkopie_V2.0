"""Gemeinsamer Abschluss mit nativer Ablehnung; der native Beatweg selbst ist entfernt."""
import logging
from types import SimpleNamespace

import pytest

from hpg_core import analysis
from hpg_core.analysis_pipeline import finalize_track

REJECTED = dict(status='unavailable',
                reason='ValueError: NativeContractError: Stable model window still contradicts full sequence')


@pytest.mark.parametrize('policy,transient,expected_writes', [
    ('reuse', False, 1),
    ('fresh', False, 0),
    ('reuse', True, 0),
])
def test_common_finalizer_keeps_valid_fallback_without_retrying_native_rejection(
        policy, transient, expected_writes):
    track = SimpleNamespace(
        filePath='source.aiff', native_beat_analysis=dict(REJECTED),
        native_phrase_analysis=dict(status='skipped', reason='unverified_or_blocked_grid'),
        neural_analysis=dict(windows=[], beat_windows=[]),
    )
    writes = []

    def persist(key, value):
        writes.append((key, value))
        return True

    result = finalize_track(
        track, cache_policy=policy, cache_key='isolated-test-key', analysis_degraded=False,
        anchor_transient=transient, attach_features=lambda value: None,
        transient_failure=analysis.cue_service.transient_failure,
        persist=persist, logger=logging.getLogger(__name__),
    )

    assert result is track
    assert len(writes) == expected_writes
    assert track.native_beat_analysis['status'] == 'unavailable'
    assert track.native_phrase_analysis['status'] == 'skipped'
    assert track.analysis_origin == 'fresh'
