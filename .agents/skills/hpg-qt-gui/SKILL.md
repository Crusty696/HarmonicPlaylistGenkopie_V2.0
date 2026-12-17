---
name: hpg-qt-gui
description: Use when working on the HPG PyQt6 GUI in main.py — QThread-Worker, pyqtSignals, RunState, Worker-Lifecycle und "Destroyed while thread is still running", Panels/Delegates/Tabellenspalten, Theme-Farben, Shortcuts, Fortschrittsanzeige oder UI-Freezes.
---

# HPG Qt / GUI

## Architektur

`main.py` enthält MainWindow, Panels und Dienstbindungen; Worker liegen in `hpg_core/app_workers.py`.
Weitere GUI-Komponenten stehen unter anderem in `hpg_core/measurement_panel.py`;
die Oberflaeche ist nicht ausschliesslich in main.py implementiert. Navigation, Spalten und Ergebnisveröffentlichung liegen in `hpg_core/ui/`.

Fuenf Panels in einem `QStackedWidget`, umgeschaltet von `SidebarWidget`
[hpg_core/ui/navigation.py]: Bibliothek(0), Playlist(1), Übergänge(2), Zeitlinie(3), Qualität(4).
Shortcuts: `Ctrl+G` generieren, `Ctrl+E` exportieren, `Ctrl+1..5` Panel
`_setup_shortcuts` [main.py].

## Die eine Thread-Regel

**Business-Logik im QThread, UI-Update ausschliesslich per `pyqtSignal`.**
Kein Widget-Zugriff aus `run()`, kein manuelles Marshalling.

Workerimplementierungen liegen in `hpg_core/app_workers.py`; die kompatiblen
`AnalysisWorker`- und `TransitionRenderWorker`-Fassaden in `main.py` binden
die App-Dienste. KI-/Abhängigkeitsworker werden von dort importiert.
Peak-Worker bleiben beim Wellenform-Widget.

## Worker-Muster (vier Pflichtteile)

```python
class MyWorker(QThread):
    progress = pyqtSignal(int)
    work_done = pyqtSignal(list, dict)   # NIE "finished" nennen

    def run(self):
        try:
            ...
            self.work_done.emit(result, meta)
        except Exception as e:
            self.work_done.emit([], {})   # Worker werfen nie nach oben
```

1. **Eigener Ergebnis-Name.** `AnalysisWorker` heisst das Signal
   `analysis_done` [hpg_core/app_workers.py]. `finished` ist von `QThread` belegt; ueberschreibt
   man es, meldet nichts mehr das echte Thread-Ende und `deleteLater()` trifft
   einen noch laufenden Thread ("QThread: Destroyed while thread is still
   running").
2. **Cleanup an `QThread.finished` haengen**, nicht ans Ergebnis-Signal:
   `worker.finished.connect(lambda w=worker: self._cleanup(w))`, dort
   `worker.wait(2000)` + `worker.deleteLater()` + Referenz auf `None`
   `_cleanup_analysis_worker` [main.py].
3. **Source-Guard in jedem Slot.** Jeder Callback nimmt `source_worker=None`
   und kehrt sofort zurueck, wenn `source_worker is not self.worker`. Ohne das
   ueberschreibt ein verwaister Alt-Worker die Statuszeile des neuen Laufs.
4. **Kooperativer Cancel**: `request_cancel()` setzt ein Flag, `run()` prueft
   es und wirft `InterruptedError`. Nie `terminate()` als Normalweg.

## RunState — die einzige Wahrheit

`RunState` [hpg_core/run_state.py]: IDLE · AUDIO · AI · PLAYLIST · PREVIEW · CANCELLING ·
SUCCESS · PARTIAL · ERROR · CANCELLED. `ACTIVE_RUN_STATES` [hpg_core/run_state.py] = AUDIO,
AI, PLAYLIST, PREVIEW, CANCELLING.

- `_set_run_state` [main.py] koppelt die Reorder-Sperre an den Zustand (nur
  waehrend `AI` gesperrt)
- `_run_is_active` [main.py] prueft Zustand **und** alle mutierenden Worker
  inklusive `mix_tips_panel._render_worker`. `_on_preview_state_changed`
  setzt `RunState.PREVIEW`; den Worker-Check fuer laufende Arbeit erhalten
- `_finish_run` [main.py] stellt in **jedem** terminalen Pfad dieselbe UI her

Neue Terminalpfade immer ueber `_finish_run` fuehren.

## Fortschritt

Audio-Analyse = 0-80 %, KI = 80-95 %, Rest Playlist/Preview. Mapping ueber
`map_phase_progress(percent, start, end)` [hpg_core/run_state.py]. Die Slots pruefen den
`run_state`, bevor sie den Balken anfassen. Updates sind auf 100 ms gedrosselt.

## Peak-Worker / Wellenform

`_PEAK_WORKERS` ist ein Modul-Set; `stop_peaks(wait_ms)` [hpg_core/ui/preview_widgets.py] macht
`requestInterruption()` + `wait()` und faengt `RuntimeError` (C++-Objekt schon
weg). Aufgerufen aus `_cleanup_existing_previews` und `closeEvent`. Ein
laufender QThread darf **nie** per GC/`deleteLater` sterben.

## Panels und Tabelle

`PlaylistPanel` [main.py] bezieht seine 16 Spalten aus
`hpg_core/ui/playlist_columns.py`: `PlaylistColumn` definiert Identitäten,
`PLAYLIST_COLUMNS` Titel, Tooltips, Breiten und die kompakte Auswahl.
Neue Spalten dort definieren und Befüllung, Reorder sowie passende Delegates
anpassen. Keine zweite Spaltenliste oder numerische Indizes in der GUI pflegen.
Übergangskarten müssen bei langen Dateinamen innerhalb der Ansichtsbreite
bleiben; ausschließlich die Kandidatentabelle darf intern horizontal scrollen.

Farben und Labels kommen aus `hpg_core/theme.py` (`COLORS`, `GENRE_COLORS`,
`PHASE_*`, `TRANSITION_TYPE_*`, `TRANSITION_SCORE_STYLES`,
`transition_score_style`, `score_color`, `get_7_scale_color`). Keine
Hex-Farben in `main.py` hartkodieren.

## Fehler sichtbar machen

`get_error_reporter().log_error(...)` in Worker-Exception-Pfaden; Sink ist
`logs/error_report.json`, Rotation 200 Eintraege. Ein globaler `excepthook`
[main.py] faengt den Rest.

## Common Mistakes

- UI aus `run()` anfassen.
- Ergebnis-Signal `finished` nennen.
- Cleanup ans Ergebnis-Signal statt an `QThread.finished` haengen.
- Source-Guard vergessen -> Statuszeile flackert zwischen Laeufen.
- Grosse WAV-Datei im GUI-Thread lesen -> sichtbarer Freeze; in den Worker.
- Neue Spalte nur an einer Stelle eintragen.

## Kandidaten in der GUI (Teil 4, gebaut 2026-08-22)

- `MixTipsPanel`: je Karte `QTableWidget` "Kandidaten" (Spalten Rang, Mix-Out A,
  Mix-In B, Blende, Schema, Score, Teilwerte, Begruendung; `KANDIDATEN_SPALTEN`),
  aktive Zeile = `rec.kandidat_aktiv`; Auswahl sendet
  `candidate_chosen(card_index, rang)` (Guard `_tabelle_fuellt`);
  `verwerfe_preview(index)` loescht den gerenderten Clip eines Paars.
- `MainWindow._berechne_uebergaenge(bpm, ctx)` (Metriken, Quality, Empfehlungen;
  lokaler Import aus `hpg_core.playlist`, Tests patchen dort) und
  `_verteile_uebergaenge(plan, bpm, ctx)` (Panels, Toolbar); `analysis_finished`
  ruft beide, `_on_playlist_reordered` ist unveraendert.
  `_on_candidate_chosen(index, rang)`: `candidate_choices.merke` → Preview
  verwerfen → neu berechnen → verteilen; Status in `status_bar`.
- Tabelle Mix-In/Mix-Out: `mixpunkte_fuer_tabelle(index, track, recs)` (Modul-
  Helfer) in `_populate_table` und `on_ai_finished`; Tooltip nennt die Quelle.
- Regler: `kandidaten_loudness_weight` ("Lautheit (Kandidaten)") schreibt ueber
  `tolerances.write_override_kandidaten`; Statuszeile nennt Genres mit aktiver
  Hoertest-Praeferenz (dort wirkt der Regler nicht).
- BPM-Slider Default 2, Label "±2"; `current_bpm_tolerance = 2.0`.
- Export: `_export_rekordbox_xml` uebergibt `transitions=...transition_recommendations`.
