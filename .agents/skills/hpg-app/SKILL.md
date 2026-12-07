---
name: hpg-app
description: Vollstaendiger Diagnose-, Lueckenanalyse- und Reparatur-Skill fuer den Harmonic Playlist Generator (HPG v3.7.2) ueber alle Bereiche, Module und Funktionen. Verwenden zum Finden von Bugs, Logikfehlern, funktionalen Luecken, stillen Fehlern, Race Conditions, Cache-/State-Drifts und Vertragsbruechen sowie zum anschliessenden reproduzierbaren Reparieren, Lueckenschliessen und Absichern per Regressionstest in allen HPG-Subsystemen (Audioanalyse, Rekordbox/ANLZ/PSSI, native Modelle, SQLite-Cache, Genres, Phrasenraster, Mixpunkt-Kandidaten, Paar-Gates, 8 Strategien, Exportrotation, Audioverifikation, Uebergangsreparatur, PyQt6-GUI/Worker, Renderer/Pedalboard/Renderreserve, .hpgset, M3U8/XML-Export, Sammlung, Messdiagnosen, Hoertest/Blindtest/Fit, Build).
---

# Harmonic Playlist Generator (HPG v3.7.2) — Fehler-/Luecken-Detektor & Reparatur-Skill

## 1. Mission dieses Skills: Finden -> Beweisen -> Schliessen -> Absichern

Dieser Skill stattet den Agenten mit dem **vollstaendigen Soll-Vertrag und Architekturwissen aller HPG-Bereiche** aus, um:
1. **Probleme, Bugs, Logikdefekte, stille Fehler, Edge-Cases und funktionale Luecken** systematisch im Code und Laufzeitverhalten aufzuspueren,
2. jede Abweichung zwischen **Soll-Vertrag** und **Ist-Code** exakt zu lokalisieren und reproduzierbar nachzuweisen,
3. **Ursachen chirurgisch zu reparieren und offene Luecken vollstaendig zu schliessen** (inklusive aller gekoppelten Nachbarstellen, ohne neue Regressionen aufzureissen),
4. jeden Fix mit **Positiv- und Negativkontrolle** im isolierten `venv312`-Testlauf zu verifizieren.

---

## 2. Verbindlicher 5-Phasen-Workflow (Finden & Reparieren)

Arbeite bei jeder Pruefung, Fehlersuche oder Reparatur strikt diese 5 Phasen ab:

### Phase 1: End-to-End-Spur aufnehmen (kein isoliertes Raten!)
Lies vor jeder Bewertung oder Aenderung den gesamten Datenpfad der betroffenen Funktion von Anfang bis Ende:
`Eingabe/UI-Trigger -> Validierung -> Worker/Subprozess -> Cache/Persistenz -> Kernlogik/Plan -> GUI-Publikation -> Abbruch/Resume -> Vorschau/Export`.
Pruefe immer `git status`, um vorbestehende lokale Aenderungen zu schuetzen.

### Phase 2: Systematische Fehler- & Lueckenjagd gegen die 7 HPG-Soll-Vertraege
Pruefe jeden gelesenen Codepfad aktiv auf diese 7 Haupt-Fehlerklassen:
1. **Plan- & Kontext-Drift (HPG-001):** Nutzt irgendeine Stelle (Tabelle, Detailpanel, Karte, Timeline, Camelot-Rad, Preview, Renderreserve, `.hpgset`, Export, Reparatur) eigene Berechnungen statt exakt `PlaylistGenerationResult`, `TransitionPlan` (`TransitionClipSpec.from_plan`), `TrackOccurrence` und `resolve_scoring_context`?
2. **Sentinel-, Einheiten- & NaN-Fallen:** Wird `0.0` faelschlich mit `if not val:` als fehlend behandelt (`MIX_POINT_UNSET = -1.0`, `0.0` ist gueltig!)? Werden Phrasen als Beats statt **Bars (`8/16/32`)** gerechnet? Schluepfen `None`, `NaN` oder `inf` an Grenzen vorbei?
3. **Globale Schummelmessungen & Fachvertragsbrueche:** Werden fehlende lokale Kandidaten-Fensterwerte (`+-1` Phrase) still durch globale Trackwerte ersetzt? Sperren unbekannte Vocals allein ein Paar (verboten!)? Fehlt bei Psytrance `pro_eq_swap`? Wird die `6 ms`-Kick-/Rastergrenze umgangen oder ohne `outro_covered` ein Mix-Out-Cue exportiert?
4. **Stille Fehler & UI-/State-Luecken:** Werden Exceptions geschluckt ohne Log/`error_reporter`/Benutzerhinweis? Stehen Fehler nur als `[FAILED]` in `INFO`-Zeilen? Bleiben Buttons im Leerzustand (`0` bzw. `<2` Tracks), waehrend laufender Worker oder nach weggefilterter Tabellenauswahl klickbar? Fehlt ein Rollback bei Teilabbruch?
5. **Qt-Thread-, Race- & Lifecycle-Defekte:** Greift `QThread.run()` auf Widgets zu? Heisst ein eigenes Signal `finished`? Haengt Cleanup nicht an `QThread.finished`? Fehlt der `source_worker`-/`run_id`-Guard im Slot? Sterben `_PEAK_WORKERS` unkontrolliert? Endet ein Pfad nicht in `_finish_run`?
6. **Cache-, Persistenz- & Stale-Data-Luecken:** Wurde Analyse-/Mixpunkt-Logik geaendert, ohne `CACHE_VERSION` bzw. `core_fingerprint` zu pruefen? Vermischt ein Pfad `cache_policy="fresh"` und `"reuse"`? Ueberschreibt ein Test Produktiv-DBs oder `.coverage`? Spielt der Browser gecachtes Audio ohne `Cache-Control: no-cache`?
7. **Sicherheits- & Dateischutz-Luecken:** Kopiert, verschiebt oder aendert ein Pfad Originalmusik? Fehlen Realpath-/Containment-Checks gegen Symlinks/Junctions (z. B. beim Scannen, Blindtest-Export oder `bewertung.csv`-Schreiben)?

### Phase 3: Befund festhalten & vor dem Edit reproduzieren
Dokumentiere jeden gefundenen Fehler oder jede Luecke präzise:
- **Ort:** `Datei:Zeile` + betroffene Funktion/Klasse
- **Trigger:** Konkrete Eingabe / Zustandskombination, die das Problem ausloest
- **Soll vs. Ist:** Welcher HPG-Vertrag verletzt wird bzw. welche Funktion/Absicherung fehlt
- **Reproduktion:** Schreibe zuerst einen minimalen, fehlschlagenden Test oder Diagnose-Nachweis (in Sandboxes: `$env:LOCALAPPDATA = $env:TEMP` + `-n 0 --no-cov`). Bei zwei gekoppelten Fehlern: in getrennten Fixtures isolieren!

### Phase 4: Chirurgisch reparieren & gekoppelte Luecken mitschliessen
- **Ursache statt Symptom fixen:** Niemals Analyse-/Scoring-Fehler in der GUI kaschieren.
- **Kopplungs-Pflicht pruefen:** Schliesse bei jedem Fix sofort alle gekoppelten Stellen mit (siehe Kopplungsmatrix in [07-fehlersuche-lueckenanalyse-reparatur.md](references/07-fehlersuche-lueckenanalyse-reparatur.md)): z. B. Fast-Path + Vollpfad gemeinsam, alle 7 Genre-Tabellen, `PlaylistColumn`-Enum + Table + Reorder + Details, `CACHE_VERSION`, `HPG.spec`.
- **Keine Platzhalter, kein Ueberschreiben fremder Artefakte:** Schutz fuer Produktiv-Caches, Rekordbox-DB, Hoerdaten, `.coverage` und `Claude-Autopilot-*`.

### Phase 5: Verifizieren & Nachweisebenen ehrlich trennen
1. Reproduktionstest muss jetzt gruen sein (**Positivkontrolle**).
2. Ungueltige/defekte Nachbareingaben muessen weiter sauber abgewiesen werden (**Negativkontrolle**).
3. Betroffene Modul-Regressionen in `venv312\Scripts\python.exe` ausfuehren; Vollsuite (`venv312\Scripts\python.exe -m pytest tests/ --tb=short -q`) bei entsprechendem Produktabschluss.
4. Im Bericht strikt trennen: `Code/Pytest verifiziert` != `Originaltrack-App-Lauf` != `Frozen-EXE-Smoke` != `Menschliche Hoerabnahme`.

---

## 3. Gesamt-Datenfluss & Kritische Pruefpunkte der App

```text
[1] Quelle & Inventar (LibraryPanel / collection_panel.py)
    Pruefpunkt: Symlink-/Junction-Abwehr, Deckel <= 1000 Tracks, Originale streng read-only
        │
        ▼
[2] Parallele Track-Analyse (AnalysisWorker -> ParallelAnalyzer, Auto-Max 4 Worker)
    pro Datei -> hpg_core/analysis.py :: analyze_track(cache_policy="reuse"|"fresh")
      ├─ Pruefpunkt Cache: Rekordbox-Signatur + core_fingerprint -> SQLite (CACHE_VERSION aus caching.py)
      ├─ Pruefpunkt Paritaet: Fast-Path (360s + 180s Tail) vs. Vollpfad (600s + 180s Tail),
      │  gemeinsames FEATURE_WINDOW_DURATION = 360s, Mehrkanal-LUFS separat, outro_covered!
      ├─ Pruefpunkt Raster: Native Modelle (ai_models/) + 6-ms-Audio-Pruefung (downbeat.py)
      └─ Pruefpunkt Kandidaten: 8/16/32 Bars, MIX_POINT_UNSET = -1.0, >= 2 Phrasen Abstand,
         3..8 lokale MixCandidates je Seite (+-1 Phrase lokal, keine globalen Ersatzwerte!)
        │
        ▼
[3] Vorselektion, Strategie & Kette (PlaylistGenerationWorker -> playlist.py)
    ├─ playlist_selection.py: Laenge (Alle / 1..1000), Exportrotation der Titel und Historie gerichteter Übergänge
    ├─ 8 Strategien + resolve_scoring_context (HPG-001) + 10 lokale Paar-Faktoren (Fail-Closed)
    ├─ candidate_path.py (DP-Kette: Mix-In B vereinbar mit Mix-Out B) + _refine_order_with_chain
    └─ Optional verify_audio: verified_playlist.py (echter Subprozess-Render + 6-ms-Check)
        │
        ▼
[4] Einzige Wahrheit: PlaylistGenerationResult (playlist_results.py)
    TrackOccurrence (Dubletten-/Reorder-fest) + BoundaryResult + TransitionPlan + SetTimeline
        │
        ├─► GUI atomar (ResultPublicationMixin: altes Set bleibt bis Commit intakt!)
        ├─► KI-Text-Layer (AIAnalysisWorker: Default AUS, kein Audio, ai_bonus == 0.0!)
        ├─► Uebergangsreparatur (ui/transition_repair.py: insert / reorder / replace)
        ├─► Vorschau & Reserve (TransitionClipSpec.from_plan -> Pedalboard + 6-ms-Gate + -14 LUFS;
        │   render_with_reserve bis 30 Alternativen nur bei BeatSyncError, opfert nie Nachbarn!)
        ├─► Portable Sets (.hpgset via saved_set.py: atomar, allow_nan=False)
        └─► Export (M3U8 Originalpfade | Rekordbox-XML: Plan-Cues einzeln + geprueftes TEMPO)
```

---

## 4. Alle 5 GUI-Bereiche, Aktionen & Modul-Zustaendigkeiten

| Bereich (`SidebarWidget`) | Hauptklassen & Module | Typische Fehler- & Luecken-Hotspots |
|---|---|---|
| **0 · Bibliothek** (`Ctrl+1`) | `LibraryPanel`, `AdvancedParametersWidget`, `AnalysisProgressWidget` (`main.py`, `app_workers.py`, `tolerances.py`) | Ungenutzte Strategieparameter nicht ausgegraut; `candidate_preferences`-Vorrang vs. 5 Regler unklar; `verify_audio`/Preset-Kopplung; Worker-Abbruch & Fortschrittsdrosselung. |
| **1 · Playlist** (`Ctrl+2`) | `PlaylistPanel` (`main.py`), `ui/playlist_columns.py` (16 Spalten), `ui/track_details.py`, `ui/transition_repair.py` | Leerzustand-Buttons (`0` / `<2` Tracks); Reorder mit Dubletten ohne `TrackOccurrence`; Spaltenindex hartkodiert; ungeplante Grenzen ohne sichtbare `rejection_reasons`. |
| **2 · Übergänge** (`Ctrl+3`) | `MixTipsPanel`, `TransitionPreviewWidget`, `WaveformWidget` (`main.py`), `transition_renderer.py`, `render_selection.py` | Horizontales Ueberlaufen bei langen Dateinamen; `_tabelle_fuellt`-Signalrekursion; verwaiste `_PEAK_WORKERS`; Reserve-Audio uebernommen ohne `PlaylistGenerationResult`-Update. |
| **3 · Zeitlinie** (`Ctrl+4`) | `TimelinePanel` (`main.py`), `set_timeline.py` | Overlap-Abzug weicht von `TransitionPlan` ab; Leerzustand fehlt initial; Phasenberechnung bei 1-Track-Playlist. |
| **4 · Qualität** (`Ctrl+5`) | `AnalyticsPanel`, `CamelotWheelWidget` (`main.py`), `collection_*.py`, `measurement_*.py`, `hearing_*.py` (15 Module) | 14 Action-Signale -> `MainWindow`-Handler; Symlink-Schutz vor Rating-Write; Note 1 als „Bester“; Fit-Freigabe trotz Holdout-Fail; fehlender Ranking-Refresh nach Apply. |

**Menues & Shortcuts:** `Ctrl+O` (`.hpgset` laden), `Ctrl+R` (neu sortieren), `Ctrl+G` (Start), `Ctrl+E` (Export).

---

## 5. Pflicht-Referenzen fuer Tiefenpruefung & Reparatur (`references/`)

Lies fuer den betroffenen Bereich immer **zuerst das Audit-/Reparatur-Playbook (`07`)** plus die passende **Fachreferenz (`01`–`06`)** inklusive ihrer Bereichs-Fehlercheckliste:

- **[references/07-fehlersuche-lueckenanalyse-reparatur.md](references/07-fehlersuche-lueckenanalyse-reparatur.md)** — **START HIER BEI AUDITS & FIXES:** Konkrete Suchmuster fuer Bugs/tote Pfade/Luecken, die HPG-Kopplungsmatrix („Wenn X geaendert wird, muss Y/Z mitgezogen werden“), Befund-Schema und Schritt-fuer-Schritt-Reparaturprotokoll.
- **[references/01-analyse-rekordbox-native-cache.md](references/01-analyse-rekordbox-native-cache.md)** — Analysepfade, LUFS/Coverage, 6-ms-Grid, Rekordbox/WAL, Native-Modelle, `ParallelAnalyzer`, `CACHE_VERSION` + **Fehler-/Luecken-Checkliste Analyse & Cache**.
- **[references/02-genres-mixpunkte-kandidaten.md](references/02-genres-mixpunkte-kandidaten.md)** — Genre-SSoT, `8/16/32`-Bar-Raster, Mixpunkt-Guards, lokale Kandidaten, Paar-Gates & 10 Faktoren + **Fehler-/Luecken-Checkliste Mixpunkte & Scoring-Gates**.
- **[references/03-playlist-strategien-verifikation-reparatur.md](references/03-playlist-strategien-verifikation-reparatur.md)** — Exportrotation, 8 Strategien, Camelot, `scoring_context`, DP-Kette, `verified_playlist`, Reparatur, `.hpgset` & LLM + **Fehler-/Luecken-Checkliste Playlist & Sets**.
- **[references/04-gui-worker-vorschau-export.md](references/04-gui-worker-vorschau-export.md)** — QThread-Gesetze, `RunState`, atomare Publikation, Renderer/Pedalboard, `pro_eq_swap`, Renderreserve, M3U8/XML + **Fehler-/Luecken-Checkliste GUI, Audio-Preview & Export**.
- **[references/05-qualitaet-hoertest-sammlung-diagnose.md](references/05-qualitaet-hoertest-sammlung-diagnose.md)** — Sammlungsinventar, RAM-Messdiagnosen, 4 Hoertest-Modi, Blindtest, Audit/Fit/Holdout & Apply + **Fehler-/Luecken-Checkliste Qualitaet & Kalibrierung**.
- **[references/06-tests-debugging-build-veritas.md](references/06-tests-debugging-build-veritas.md)** — `venv312`-Pytest, Sandbox-/Cache-Isolation, Laufzeit-Diagnosetabelle, `PyInstaller 6.21.0`, Smoke-Gates & VERITAS.
