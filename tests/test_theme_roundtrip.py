"""Farbwechsel: MainWindow._refresh_theme ersetzt Hexwerte nach Wert.

Haben zwei Farbrollen derselben Palette denselben Wert, aber in einer anderen
Palette verschiedene Werte, vertauscht der Wechsel sie (Neongruen -> Navy Gold
machte bg_card zu bg_toolbar, accent_secondary zu accent_success).
"""
import itertools

import pytest

from hpg_core import theme


def _wrong_targets(source: str, target: str) -> list[str]:
    changes = {}
    for key, value in theme.THEME_PALETTES[source].items():
        if value.startswith("#"):
            changes[value.lower()] = theme.THEME_PALETTES[target][key]
    return [
        f"{key}: soll {theme.THEME_PALETTES[target][key]}, wird {changes[value.lower()]}"
        for key, value in theme.THEME_PALETTES[source].items()
        if value.startswith("#")
        and changes[value.lower()] != theme.THEME_PALETTES[target][key]
    ]


@pytest.mark.parametrize("source,target", list(itertools.permutations(theme.THEME_PALETTES, 2)))
def test_every_colour_role_survives_a_switch(source, target):
    assert _wrong_targets(source, target) == []


@pytest.mark.parametrize("name", list(theme.THEME_PALETTES))
def test_palettes_cover_the_same_roles(name):
    assert set(theme.THEME_PALETTES[name]) == set(theme.THEME_PALETTES["Navy Gold"])
