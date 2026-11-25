"""Exclusive end-of-file rows must not become audible beat positions."""
from types import SimpleNamespace

import pytest

from hpg_core.ai_models.native_grid_processor import NativeGridProcessor


@pytest.mark.parametrize('last_pos,expected', [(1000, [100, 500]), (999, [100, 500, 999]), (1001, [100, 500, 1001])])
def test_refiner_only_omits_exact_final_endpoint(last_pos, expected):
    final = [dict(pos=pos, numBar=i + 1, bpm=12000) for i, pos in enumerate((100, 500, last_pos))]

    def function(address, *signature):
        def call(*args):
            if address == 0x11db800:
                return True
            if address == 0x11db860:
                return 12000
            if address == 0x11db890:
                return len(final)
            if address == 0x11db8c0:
                for index, row in enumerate(final):
                    for key, value in row.items():
                        setattr(args[1][index], key, value)
        return call

    processor = NativeGridProcessor.__new__(NativeGridProcessor)
    processor.image = SimpleNamespace(function=function)
    processor.storage = None
    processor.frames = 1000
    processor.initial_count = 2
    processor.initial_bpm = 12000
    rows, bpm = processor.refine(final[:2], 12000, False)
    assert [row['pos'] for row in rows] == expected
    assert bpm == 12000
