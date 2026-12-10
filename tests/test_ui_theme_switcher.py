import pytest
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QPushButton

from hpg_core import theme


NAVY = "Navy Gold"
NEON = "Schwarz Neongrün"
CORAL = "Schiefer Koralle"
PALETTE_KEYS = (
    "bg_main", "bg_card", "border", "text_primary", "text_secondary",
    "accent_primary", "text_on_accent", "accent_success", "accent_warning",
    "bg_playing", "bg_flash", "waveform",
)


@pytest.fixture
def switcher(qapp, monkeypatch, tmp_path):
    from hpg_core.ui import theme_switcher

    monkeypatch.setenv("HPG_UI_SETTINGS_FILE", str(tmp_path / "ui.ini"))
    colors = theme.COLORS.copy()
    palette = qapp.palette()
    stylesheet = qapp.styleSheet()
    yield theme_switcher
    theme.COLORS.clear()
    theme.COLORS.update(colors)
    qapp.setPalette(palette)
    qapp.setStyleSheet(stylesheet)


def test_missing_or_unknown_choice_defaults_to_navy(switcher, monkeypatch, tmp_path):
    assert switcher.THEME_NAMES == (NAVY, NEON, CORAL)
    assert switcher.load_theme_name() == NAVY
    switcher.apply_theme(CORAL)
    assert switcher.load_theme_name() == CORAL
    monkeypatch.setenv("HPG_UI_SETTINGS_FILE", str(tmp_path / "other.ini"))
    assert switcher.load_theme_name() == NAVY
    switcher.apply_theme("Unbekannt")
    assert switcher.load_theme_name() == NAVY
    assert theme.COLORS["bg_main"] == "#0c1430"


@pytest.mark.parametrize(("name", "expected"), [
    (NAVY, "#0c1430 #141d3a #26314f #e3e6ee #8592b0 #d6ac44 #14120a #7bb091 #e0b34a #2a2410 #6b5720 #33426f"),
    (NEON, "#000000 #0e0f0e #262b26 #e8ece8 #8d968d #39ff14 #041400 #5fd0ff #ffb03a #0f2a0a #1d5c10 #2c332c"),
    (CORAL, "#10161c #18212a #2b3946 #e5ebf0 #8c9dac #ff7a70 #240603 #7cc9a0 #f2c14e #33201f #6b302c #34475a"),
])
def test_apply_updates_existing_reference_palette_and_stylesheet(switcher, qapp, name, expected):
    colors = theme.COLORS
    switcher.apply_theme(name)
    assert theme.COLORS is colors
    assert [colors[key] for key in PALETTE_KEYS] == expected.split()
    assert qapp.palette().color(QPalette.ColorRole.Window).name() == colors["bg_main"]
    assert qapp.palette().color(QPalette.ColorRole.Highlight).name() == colors["accent_primary"]
    assert qapp.styleSheet() == theme.get_app_stylesheet()
    assert f'background-color: {colors["accent_primary"]};' in qapp.styleSheet()
    # Text auf der Auswahlfarbe: eigene Rolle, in jeder Palette einen Hexwert von text_on_accent entfernt.
    foreground = colors["text_on_primary_control"]
    assert qapp.palette().color(QPalette.ColorRole.HighlightedText).name() == foreground


def test_switching_back_restores_navy_colors_and_stylesheet(switcher, qapp):
    original_colors = theme.COLORS.copy()
    original_stylesheet = theme.get_app_stylesheet()
    switcher.apply_theme(NEON)
    switcher.apply_theme(CORAL)
    switcher.apply_theme(NAVY)
    assert theme.COLORS == original_colors
    assert qapp.styleSheet() == original_stylesheet
    assert theme.COLORS["bg_panel"] == "#0f1832"
    assert "color: #000000;" in qapp.styleSheet().split("QPushButton#btn_primary {")[1]


def test_switcher_applies_and_signals_choice(switcher, qtbot, tmp_path):
    widget = switcher.ThemeSwitcher()
    qtbot.addWidget(widget)
    buttons = widget.findChildren(QPushButton)
    assert [button.text() for button in buttons] == list(switcher.THEME_NAMES)
    assert all(not button.icon().isNull() for button in buttons)
    assert [button.isChecked() for button in buttons] == [True, False, False]

    with qtbot.waitSignal(widget.theme_changed, check_params_cb=lambda name: name == NEON):
        qtbot.mouseClick(buttons[1], Qt.MouseButton.LeftButton)
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    assert NEON in [settings.value(key) for key in settings.allKeys()]
    assert [button.isChecked() for button in buttons] == [False, True, False]

    switcher.apply_theme(CORAL)
    widget.refresh_theme()
    assert [button.isChecked() for button in buttons] == [False, False, True]
    assert theme.COLORS["accent_primary"] in buttons[2].styleSheet()
