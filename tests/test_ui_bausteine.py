from html.parser import HTMLParser
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QDialog, QGridLayout, QLabel, QPushButton, QSpinBox

from hpg_core import theme
from hpg_core.ui.info_tip import InfoTip, tooltip_html
from hpg_core.ui.parameter_help import HELP
from hpg_core.ui.stepper import Choice, NumberChoice, Stepper


pytestmark = pytest.mark.gui


def _button(widget, text):
    return next(button for button in widget.findChildren(QPushButton) if button.text() == text)


def _wheel(widget):
    event = QWheelEvent(
        QPointF(1, 1), QPointF(1, 1), QPoint(), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(widget, event)


def test_stepper_clicks_clamp_and_emit_without_slider_release(qtbot):
    stepper = Stepper(suffix=" %")
    qtbot.addWidget(stepper)
    stepper.setRange(0, 9)
    stepper.setValue(4)
    changes, releases = [], []
    stepper.valueChanged.connect(changes.append)
    stepper.sliderReleased.connect(lambda: releases.append(True))
    qtbot.mouseClick(_button(stepper, "+5"), Qt.MouseButton.LeftButton)
    assert stepper.findChild(QLabel).text() == "9 %"
    assert not _button(stepper, "+").isEnabled()
    _wheel(_button(stepper, "−5"))
    qtbot.mouseClick(_button(stepper, "−"), Qt.MouseButton.LeftButton)
    assert changes == [9, 8]
    assert stepper.value() == 8
    assert (stepper.minimum(), stepper.maximum()) == (0, 9)
    assert not stepper.isSliderDown()
    assert releases == []


def test_stepper_small_steps_and_range_change(qtbot):
    stepper = Stepper(big_step=0)
    qtbot.addWidget(stepper)
    assert [b.text() for b in stepper.findChildren(QPushButton)] == ["−", "+"]
    with qtbot.waitSignal(stepper.valueChanged, timeout=100) as signal:
        stepper.setRange(7, 5)
    assert signal.args == [7]
    assert (stepper.minimum(), stepper.maximum(), stepper.value()) == (7, 7, 7)


def test_choice_buttons_data_and_signal_semantics(qtbot):
    choice = Choice(columns=2)
    qtbot.addWidget(choice)
    changes, texts = [], []
    choice.currentIndexChanged.connect(changes.append)
    choice.currentTextChanged.connect(texts.append)
    choice.addItem("Automatisch", {"name": "Auto"})
    choice.addItem("Automatisch", "Alias")
    choice.addItems(["Halten", "Abbauen"])
    assert choice.count() == 4
    assert choice.findData({"name": "Auto"}) == 0
    assert choice.findText("automatisch") == -1
    assert choice.findText("Automatisch") == 0
    assert choice.itemData(1) == "Alias"
    assert choice.itemText(2) == "Halten"
    assert isinstance(choice.layout(), QGridLayout)
    assert choice.layout().itemAtPosition(1, 0).widget().text() == "Halten"
    choice.setCurrentIndex(1)
    choice.setItemData(2, "Bleibt gleich", Qt.ItemDataRole.ToolTipRole)
    assert _button(choice, "Halten").toolTip() == "Bleibt gleich"
    qtbot.mouseClick(_button(choice, "Halten"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(_button(choice, "Halten"), Qt.MouseButton.LeftButton)
    _wheel(_button(choice, "Abbauen"))
    assert choice.currentText() == "Halten"
    assert choice.currentData() is None
    assert changes == [0, 1, 2]
    assert texts == ["Automatisch", "Halten"]
    assert _button(choice, "Halten").isChecked()


def test_choice_placeholder_and_model_reload(qtbot):
    choice = Choice()
    qtbot.addWidget(choice)
    choice.setPlaceholderText("Bitte auswählen")
    choice.addItems(["Modell A", "Modell B"])
    assert (choice.currentIndex(), choice.currentText()) == (-1, "")
    choice.setCurrentText("Modell B")
    choice.setCurrentText("Unbekannt")
    assert choice.currentText() == "Modell B"
    choice.blockSignals(True)
    with qtbot.assertNotEmitted(choice.currentTextChanged):
        choice.clear()
        choice.addItem("Modell C")
    choice.blockSignals(False)
    assert choice.currentIndex() == -1
    assert choice.count() == 1
    with qtbot.waitSignal(choice.currentTextChanged, timeout=100):
        choice.setCurrentText("Modell C")


def test_number_choice_presets_and_special_minimum(qtbot):
    choice = NumberChoice([0, 4, 8, 16], custom=False)
    qtbot.addWidget(choice)
    choice.setRange(0, 8)
    choice.setSpecialValueText("Automatisch")
    assert choice.specialValueText() == "Automatisch"
    assert _button(choice, "Automatisch").isChecked()
    assert not _button(choice, "16").isEnabled()
    with qtbot.waitSignal(choice.valueChanged, timeout=100) as signal:
        qtbot.mouseClick(_button(choice, "8"), Qt.MouseButton.LeftButton)
    assert signal.args == [8]
    _wheel(_button(choice, "4"))
    assert choice.value() == 8
    choice.setValue(5)
    assert choice.value() == 5
    assert choice.findChild(QLabel).text() == "5"


def test_number_choice_dialog_accepts_and_cancels(qtbot, monkeypatch):
    choice = NumberChoice([0, 15, 30])
    qtbot.addWidget(choice)
    choice.setRange(0, 1000)

    def enter_value(dialog):
        editor = dialog.findChild(QSpinBox)
        assert (editor.minimum(), editor.maximum()) == (0, 1000)
        editor.setValue(37)
        _wheel(editor)
        assert editor.value() == 37
        return QDialog.DialogCode.Accepted

    from PyQt6.QtWidgets import QInputDialog

    monkeypatch.setattr(QInputDialog, "exec", enter_value)
    with qtbot.waitSignal(choice.valueChanged, timeout=100) as signal:
        qtbot.mouseClick(_button(choice, "Eigene …"), Qt.MouseButton.LeftButton)
    assert signal.args == [37]
    assert choice.findChild(QLabel).text() == "37"
    monkeypatch.setattr(QInputDialog, "exec", lambda dialog: QDialog.DialogCode.Rejected)
    with qtbot.assertNotEmitted(choice.valueChanged):
        qtbot.mouseClick(_button(choice, "Eigene …"), Qt.MouseButton.LeftButton)
    assert choice.value() == 37


def test_help_preserves_every_prototype_attribute():
    keys = (
        "bpm_tolerance", "verify_audio", "three_sets", "analysis_workers",
        "energy_direction", "peak_position", "target_energy_enabled", "target_energy",
        "harmonic_strictness", "allow_experimental", "genre_mixing", "genre_weight",
        "kandidaten_groove_weight", "kandidaten_bass_weight", "kandidaten_timbre_weight",
        "kandidaten_mood_weight", "kandidaten_loudness_weight", "weights_reset",
    )
    entries = []

    class HelpParser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if tag == "i" and attributes.get("class") == "info":
                entries.append(tuple(attributes[f"data-{field}"] for field in ("was", "wie", "wozu", "extra")))

    # Nur „Wie“ weicht ab. Die Audioprüfung ist ab Start eingeschaltet.
    # Vier Prozesse sind die Startgrenze, ab 20 Dateien sind bis zu zwölf möglich.
    old_how = {
        "verify_audio": "Ein für das endgültige Set. Der Lauf dauert dann deutlich länger.",
        "analysis_workers": "Automatisch nimmt höchstens 4. Mehr ist schneller, braucht aber mehr Arbeitsspeicher.",
    }
    current = {
        "verify_audio": (
            "Jeder Übergang wird zur Probe gerendert; passt er nicht, wird eine Alternative gesucht.",
            "Ab Start eingeschaltet. Ausgeschaltet geht es schneller, die Übergänge sind dann aber nur berechnet.",
            "Damit nur Übergänge in der Playlist stehen, die auch als Audio funktionieren.",
            "",
        ),
        "analysis_workers": (
            "Wie viele Titel gleichzeitig analysiert werden.",
            "Die Automatik startet mit bis zu 4 Prozessen. Sie kann die Zahl ab 20 Dateien "
            "je nach CPU und freiem Arbeitsspeicher auf bis zu 12 erhöhen.",
            "Hochstellen bei großen Sammlungen, wenn der PC sonst nichts zu tun hat.",
            "",
        ),
    }
    for key, expected in current.items():
        assert HELP[key] == expected

    prototype = Path(__file__).resolve().parents[1] / ".team/gui-entwurf.html"
    if prototype.is_file():
        HelpParser().feed(prototype.read_text(encoding="utf-8"))
        original = dict(zip(keys, entries, strict=True))
        for key, (what, _, why, extra) in current.items():
            assert original[key] == (what, old_how[key], why, extra)
        assert HELP == original | current
    assert set(HELP) == set(keys)
    assert all(len(entry) == 4 and all(entry[:3]) for entry in HELP.values())


def test_tooltip_content_and_theme_refresh(qtbot, monkeypatch):
    tip = InfoTip("kandidaten_groove_weight")
    widgets = [tip, Stepper(), Choice(), NumberChoice([0])]
    for widget in widgets:
        qtbot.addWidget(widget)
    assert tip.text() == "?"
    assert tip.toolTip() == tooltip_html("kandidaten_groove_weight")
    for part in ("Was", "So stellst du ein", "Wozu", *HELP["kandidaten_groove_weight"]):
        assert part in tip.toolTip()
    monkeypatch.setitem(theme.COLORS, "accent_primary", "#123456")
    for widget in widgets:
        widget.refresh_theme()
        assert "#123456" in widget.styleSheet()
