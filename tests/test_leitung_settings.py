"""Ein defekter Wert darf gültige Einstellungen beim Start nicht verdrängen."""
import json

import pytest
from PyQt6.QtCore import QSettings

import main
from tests.test_main_workers import _window


@pytest.mark.parametrize("name,value", [
    ("energy_direction", ["Maintain"]),
    ("energy_direction", {}),
    ("ai_provider", ["Ollama"]),
    ("ai_provider", {}),
    ("peak_position", 10**400),
    ("target_energy", -(10**400)),
    ("genre_weight", 10**400),
    ("harmonic_strictness", -(10**400)),
    ("bpm_tolerance", 10**400),
])
def test_valid_controls_survive_unusable_setting(qtbot, monkeypatch, tmp_path, name, value):
    settings = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    state = {"version": main.GUI_SETTINGS_SCHEMA_VERSION, "strategy": "Cool-Down",
             "playlist_length": 62, "verify_audio": True, name: value}
    settings.setValue(main.GUI_SETTINGS_KEY, json.dumps(state))
    settings.sync()
    w = _window(qtbot, monkeypatch, settings)
    assert w.library_panel.playlist_length_box.value() == 62
    assert w.library_panel.strategy_combo.currentText() == "Cool-Down"
    assert w.library_panel.verify_audio_box.isChecked()
    assert name not in w._validated_ui_state(state)
