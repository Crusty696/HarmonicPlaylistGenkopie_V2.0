from hpg_core import config, parallel_analyzer as analyzer

GB = 1_000_000_000


def test_free_ram_raises_the_target_one_step_at_a_time():
    assert analyzer.adaptive_worker_target(4, 20 * GB, 12, 4) == 5


def test_target_stays_at_the_ceiling():
    assert analyzer.adaptive_worker_target(12, 40 * GB, 12, 4) == 12


def test_scarce_ram_lowers_the_target_but_never_below_the_start_value():
    low = config.PARALLEL_ADAPTIVE_RAM_RESERVE - 1
    assert analyzer.adaptive_worker_target(6, low, 12, 4) == 5
    assert analyzer.adaptive_worker_target(4, low, 12, 4) == 4


def test_target_holds_when_ram_is_only_just_above_the_reserve():
    just = config.PARALLEL_ADAPTIVE_RAM_RESERVE + 1
    assert analyzer.adaptive_worker_target(6, just, 12, 4) == 6


def test_unknown_ram_keeps_the_current_target():
    assert analyzer.adaptive_worker_target(4, None, 12, 4) == 4


def test_free_ram_is_readable_on_windows():
    assert analyzer._free_ram_bytes() > 0
