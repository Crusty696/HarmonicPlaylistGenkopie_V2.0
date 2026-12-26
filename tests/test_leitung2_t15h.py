"""Anzeigewerte der Kandidatentabelle und Hilfe zur automatischen Analyse."""

from hpg_core import config
from hpg_core.ui.info_tip import tooltip_html
from hpg_core.ui.transition_display import format_seconds_centiseconds, kandidat_teilwerte_kurz


def test_teilwerte_runden_vor_dem_kuerzen():
    values = {"harmonic": 0.996, "bpm": 0.994, "energy": 1.0, "genre": 0.0, "groove": 0.75}
    assert kandidat_teilwerte_kurz(values) == "H 1.0 T .99 E 1.0 G .00 Gr .75 B - K - S - L - St -"


def test_zeitformat_behaelt_sekunden_und_minutenuebertrag():
    assert format_seconds_centiseconds(0.996) == "00:01.00"
    assert format_seconds_centiseconds(59.996) == "01:00.00"


def test_hilfe_unterscheidet_start_und_adaptive_grenze():
    text = tooltip_html("analysis_workers")
    assert f"startet mit bis zu {config.PARALLEL_AUTO_MAX_WORKERS}" in text
    assert "ab 20" in text and "Arbeitsspeicher" in text and "CPU" in text
    assert f"auf bis zu {config.PARALLEL_ADAPTIVE_MAX_WORKERS}" in text
