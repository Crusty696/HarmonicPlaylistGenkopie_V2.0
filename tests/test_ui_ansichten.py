import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea, QWidget

from hpg_core import theme
from hpg_core.models import Track
from hpg_core.set_timeline import SetTimelineEntry
from hpg_core.ui.key_overview import KeyOverview
from hpg_core.ui.phase_bar import PhaseBar
from hpg_core.ui.transition_list import TransitionList


pytestmark = pytest.mark.gui


def _track(code, bpm=125.0):
    return Track(f"{code}.wav", f"{code}.wav", camelotCode=code, bpm=bpm)


def _click(qtbot, button):
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)


def test_key_overview_shows_only_problem_pairs_and_toggles_wheel(qtbot):
    wheel = QWidget()
    overview = KeyOverview(wheel)
    qtbot.addWidget(overview)
    overview.show()
    overview.set_playlist([_track(code) for code in ("8A", "9A", "1A", "")])

    assert "1 von 3 Wechseln passen" in [label.text() for label in overview.findChildren(QLabel)]
    buttons = overview.findChildren(QPushButton)
    problems = [button for button in buttons if button.text().startswith("Titel ")]
    assert len(problems) == 2
    assert "gewagt" in problems[0].text()
    assert "unbekannt" in problems[1].text()
    with qtbot.waitSignal(overview.transition_requested, timeout=1000) as requested:
        _click(qtbot, problems[1])
    assert requested.args == [2]

    toggle = next(button for button in buttons if button.text() == "Als Camelot-Rad zeigen")
    assert not wheel.isVisible()
    _click(qtbot, toggle)
    assert wheel.isVisible()
    assert toggle.text() == "Zurück zur Übersicht"
    _click(qtbot, toggle)
    assert not wheel.isVisible()


def test_key_overview_uses_strictness_experimental_switch_and_tempo(qtbot):
    overview = KeyOverview()
    qtbot.addWidget(overview)

    def problem():
        return next(button for button in overview.findChildren(QPushButton) if button.text().startswith("Titel "))

    overview.set_playlist([_track("8A"), _track("12A")])
    assert "gewagt" in problem().text()
    overview.set_playlist([_track("8A"), _track("12A")], allow_experimental=False)
    assert "passt nicht" in problem().text()
    overview.set_playlist([_track("8A"), _track("10A")], harmonic_strictness=12)
    assert "passt nicht" in problem().text()
    overview.set_playlist([_track("8A"), _track("9A", bpm=250.0)])
    assert "gewagt" in problem().text()


def test_phase_bar_groups_consecutive_entries_by_net_duration(qtbot, monkeypatch):
    def entry(phase, duration, overlap):
        return SetTimelineEntry(_track("8A"), 0, duration, duration, overlap, False, phase)

    bar = PhaseBar()
    qtbot.addWidget(bar)
    bar.resize(600, 24)
    bar.show()
    bar.set_entries([entry("build", 80, 30), entry("build", 70, 20),
                     entry("peak", 50, 0), entry("build", 50, 0)])
    segments = bar.findChildren(QPushButton)
    qtbot.waitUntil(lambda: sum(button.width() for button in segments) == bar.width() - 4)
    assert [button.text() for button in segments] == ["Aufbau", "Höhepunkt", "Aufbau"]
    text_widths = [button.fontMetrics().horizontalAdvance(button.text()) + 12 for button in segments]
    for button, text_width in zip(segments, text_widths):
        assert button.width() >= text_width
    remaining = [button.width() - width for button, width in zip(segments, text_widths)]
    assert remaining[0] == pytest.approx(2 * remaining[1], abs=2)
    assert segments[0].toolTip() == "Aufbau: 2 Titel"
    with qtbot.waitSignal(bar.entry_requested, timeout=1000) as requested:
        _click(qtbot, segments[2])
    assert requested.args == [3]
    monkeypatch.setitem(theme.PHASE_COLORS, "build", "#123456")
    bar.refresh_theme()
    assert "#123456" in segments[0].styleSheet()
    bar.set_entries([])
    assert bar.layout().count() == 0


def test_transition_list_selection_scores_and_refresh(qtbot, monkeypatch):
    view = TransitionList()
    qtbot.addWidget(view)
    changes = []
    view.current_changed.connect(changes.append)
    long_title = "Langer Titel " * 50
    view.set_items([(long_title, "Zweiter Titel", 85), ("Zweiter Titel", "Dritter Titel", 1),
                    ("Dritter Titel", "Vierter Titel", None)])
    view.resize(240, 350)
    view.show()
    assert view.current_index() == 0
    cards = view.findChildren(QPushButton)

    def card_text(card):
        return " ".join(label.text() for label in card.findChildren(QLabel))

    assert "Übergang: Sehr gut" in card_text(cards[0])
    assert "Übergang: Riskant" in card_text(cards[1])
    assert "Kein Übergang möglich" in card_text(cards[2])
    assert long_title.rstrip() in cards[0].toolTip()
    assert cards[0].width() <= view.width()
    assert cards[0].findChildren(QLabel)[-1].geometry().bottom() < cards[0].height()
    _click(qtbot, cards[1])
    view.set_current_index(2)
    view.set_current_index(20)
    view.set_current_index(2)
    assert view.current_index() == 2
    assert changes == [0, 1, 2]
    monkeypatch.setitem(theme.COLORS, "border_active", "#123456")
    view.refresh_theme()
    assert "#123456" in cards[2].styleSheet()
    view.set_items([])
    assert view.current_index() == -1
    assert changes == [0, 1, 2, -1]


def test_transition_list_wheel_scrolls_but_never_selects(qtbot):
    view = TransitionList()
    qtbot.addWidget(view)
    view.set_items([("A", "B", None)] * 12)
    view.resize(240, 220)
    view.show()
    scroll = view.findChild(QScrollArea)
    bar = scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    for target in (scroll.viewport(), bar):
        event = QWheelEvent(QPointF(2, 2), QPointF(2, 2), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(target, event)
    # Das Rad scrollt die lange Liste (99 Uebergaenge bei 100 Titeln), waehlt aber nichts.
    assert bar.value() > 0
    assert view.current_index() == 0


def test_key_overview_wheel_scrolls_list_and_never_selects(qtbot):
    overview = KeyOverview()
    qtbot.addWidget(overview)
    codes = ["8A", "1A"] * 30
    overview.set_playlist([_track(code) for code in codes])
    overview.resize(240, 260)
    overview.show()
    bar = overview._scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    chosen = []
    overview.transition_requested.connect(chosen.append)
    for target in (overview._scroll.viewport(), bar):
        before = bar.value()
        event = QWheelEvent(QPointF(2, 2), QPointF(2, 2), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(target, event)
        assert bar.value() > before
    assert chosen == []
