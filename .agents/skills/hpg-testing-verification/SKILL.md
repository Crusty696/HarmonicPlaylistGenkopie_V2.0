---
name: hpg-testing-verification
description: Use when running or writing HPG tests, or before claiming HPG work is done — pytest-Aufruf und Interpreter, Test-Baseline, Coverage-Gate, conftest-Fixtures und Assert-Helfer, verify_*.py, e2e_check.py, tools/-Validierungsskripte.
---

# HPG Testing & Verification

## Projektinterpreter und Abschlussbefehl

```bat
.\venv312\Scripts\python.exe -m pytest tests/ --tb=short -q
```

Python 3.12 gemäß `hpg_core/app_metadata.py`, kein System-Python oder 3.13+.
Gezielte Entwicklungstests dürfen `--no-cov` verwenden; sie sind kein Volltest.
Ausnahmen für reine Dokumentation und gültige vorhandene Belege stehen in `docs/PROJECT_KNOWLEDGE.md`.

## Nachweise wiederverwenden

Keine feste historische Testzahl als aktuellen Stand uebernehmen. Vor einem
neuen Lauf vorhandene Ergebnisse und deren Hash-/Eingabebindung pruefen.
`docs/PROJECT_KNOWLEDGE.md` hat Vorrang: reine Dokumentationsaenderungen brauchen keinen neuen
Build, Volltest oder Audioanalyselauf. Isolierte Erwartungskorrekturen und
gezielte Nachtests getrennt vom vorherigen Gesamtlauf dokumentieren.
Quellenwegweiser: docs/PROJECT_KNOWLEDGE.md.

## Was pytest.ini erzwingt

`--strict-markers --strict-config -ra --durations=10 --cov=hpg_core --cov=main
--cov-fail-under=70 -n auto -m "not slow"`

Der konfigurierte Abschlusslauf waehlt `slow` ab. Fuer einen ausdruecklichen
Lauf einschliesslich dieser Marker ist `-m ""` noetig; Umfang vorher begruenden.

- `-n auto` (xdist) ist der Standard aus pytest.ini, auch fuer den
  Abschlusslauf. `tools/check_coverage.py` ist ein gesonderter serieller
  Diagnoseweg; dessen abweichende Auswahl und Optionen getrennt ausweisen.
- `error::UserWarning:hpg_core.*` — eine `UserWarning` aus `hpg_core` ist ein
  **Testfehler**, kein Rauschen.
- `--no-cov` nur fuer schnelle Einzellaeufe waehrend der Entwicklung, nie als
  Abschlussbeleg.
- Marker sind strikt: `unit`, `integration`, `performance_test`, `acceptance`,
  `regression`, `slow`, `requires_audio`, `gui`, `exporter`. Ein Tippfehler
  bricht die Sammlung ab.

## Fixtures und Helfer (tests/conftest.py)

- Audio: `click_128bpm`, `click_120bpm`, `silence_10s`, `noise_10s`,
  `structured_audio_128bpm`, `a_minor_chord`, `c_major_chord`
- Tracks: `house_track`, `techno_track`, `dnb_track`, `minimal_track`,
  `dj_set_8tracks`, `dj_set_3tracks`, `all_camelot_tracks`
- Invarianten: `assert_mix_points_valid` [tests/conftest.py], `assert_phrase_aligned` [tests/conftest.py]
- `tests/performance_fixtures.py` liefert vor-analysierte Tracks **ohne**
  Audio-Generierung — fuer alles, was keine echte Analyse braucht

Neue Mixpoint-Tests immer ueber die beiden Assert-Helfer fuehren, nicht mit
eigenen Toleranzen.

## Cache-Isolation

Tests duerfen nie die Produktiv-DB anfassen. `HPG_CACHE_FILE` bzw.
`HPG_CACHE_DIR` setzen (siehe `tests/test_cache_isolation.py`).

## Verifikation jenseits von pytest

| Skript | Prueft |
|---|---|
| `e2e_check.py` | echtes Audio: Analyse zu Playlist zu Empfehlungen zu Render, mit Invarianten (Peak, Pegel, Grid) |
| `tools/check_coverage.py` | Coverage ohne xdist |
| `tools/validation_run.py` | reale Library gegen Ground Truth |
| `tools/bpm_accuracy_check.py`, `tools/batch_genre_check.py` | Feature-Genauigkeit |
| `tools/run_ground_truth_predictions.py`, `tools/evaluate_ground_truth.py` | reproduzierbare Predictions gegen Labels |
| `tools/prepare_dj_blind_test.py` | anonymisierte A/B-Clips fuer Hoertests |
| `tools/release_manifest.py` | SHA256 + Commit, verweigert dirty Worktree |

Die historischen Welle-1/2/4-Einmalskripte wurden am 26.10. extern gesichert.
Aktuelle Regressionen liegen in `tests/`, unter anderem Mixpoint-, BPM-,
Kompatibilitaets- und Renderer-Tests; keine vollstaendige Gleichwertigkeit behaupten.

`e2e_check.py` sucht Audio unter `tests/`, `validation/` und
`HPG_TEST_AUDIO_DIR`. Ohne echte Dateien laeuft es ins Leere — das ist kein
Erfolg.

Hilfsskripte aus `tools/` muessen den Parent-Pfad zu `sys.path` haengen.

## Historischer Hoertest-Kandidatenmodus (Teil 3, 2026-08-22)

Die folgende Beschreibung ist ein Altformat, keine aktuelle Handlungsanweisung.
Heute Quellreferenzen, RAM-Wiedergabe und `hpg_core/hearing_*` sowie die aktuelle
CLI pruefen. Keine Audio-Kopien/persistierten Clips aus dieser Altbeschreibung
erzeugen. Fuer aktuelle offene App-Nachweise die Uebergabe vom 20.10. lesen.

Spec Abschnitt 3; Erhaltene Anforderungen: `docs/PROJECT_KNOWLEDGE.md`.
- `tools/rate_transitions.py prepare --modus kandidaten --anzahl N --out <Satz>`:
  je Paar (Gates wie heute) alle `PairCandidate`s als Clip `<pair_id>_k<n>.wav`
  (`rendere_kandidat`: Zeitpunkte + Blende des Kandidaten, `pro_eq_swap`, 8 s
  Vor-/Nachlauf; Blende ueber `MAX_TRANSITION_OVERLAP_SECONDS` oder Restlaenge
  faellt weg). Dateien: `bewertung.csv` (`pair_id, clip_id, note, gewaehlt,
  zeit`), `merkmale.csv` (`MERKMALE_KANDIDATEN_SPALTEN`: zehn Teilwerte, score,
  Schema/Provenienz/Confidence, Blende, bpm/genre/key-Kontext), `reihenfolge.json`
  (Seed je Paar), `LIESMICH-kandidaten.txt`. `--modus einzel` (Default) =
  heutiger Satz, unveraendert.
- `tools/hoertest_server.py --dir <Satz>`: erkennt den Kandidatensatz an der
  Spalte `clip_id` (kein Schalter); Seite je Paar, Note 1-5 + "bester" (Taste B),
  POST `/note` `{pair_id, clip_id, note|null}`, POST `/bester` `{pair_id, clip_id}`,
  Zeitstempel; `/daten` liefert je Clip NUR `clip_id, clip, note, gewaehlt,
  crossfade_sek` (verdeckt). Mobil: Server samt Satz kopieren, Kontext kommt
  aus `merkmale.csv`, wenn kein Cache da ist.
- `tools/rate_transitions.py fit --modus kandidaten --dir <Satz> [--cache <db>]`
  (`--genre` wird hier ignoriert): Zielgroesse 1
  Note (L2-Logistik), Zielgroesse 2 Paarvergleich (Bradley-Terry, Differenzen
  Sieger-Verlierer ohne Spiegelung, unstandardisiert), nur **identifizierbare**
  Merkmale (Innerhalb-Paar-Streuung >= `PAAR_STREUUNG_MIN`) werden neu
  gewichtet, Holdout nach Tracks (`HOLDOUT_ANTEIL` 0.30 der Tracks, ~51 % der
  Clips), AUC/Trefferquote vs. Zufallsbasis; `uebernahme_erlaubt` entscheidet:
  ja -> `hpg_core/data/candidate_preferences.json`, nein ->
  `<Satzname>_fit/candidate_preferences_entwurf.json` neben dem Satz + Grund.
- `hpg_core/candidate_preferences.py`: Lader (mitgeliefert + Override
  `%LOCALAPPDATA%\HPG\candidate_preferences.json` / `HPG_CANDIDATE_PREFERENCES_FILE`);
  `pair_candidates.score_pair` nimmt die Praeferenz-Gewichte, wenn kein
  explizites `tolerances` uebergeben wird. Tests sind per Autouse-Fixture in
  `tests/conftest.py` davon entkoppelt.
- Seit Teil 4 scort `prepare --modus kandidaten` mit `bass_swap_geplant=True`
  (pro_eq_swap ist ein Bass-Swap: kein `KICK_KONFLIKT_ABZUG` in der CSV).
- Hoerproben selbst (Menschen) stehen auf der Checkliste im Handoff Teil 3/4.
- App-Regression: `tools/playlist_kandidaten_messen.py --cache [--ohne-kandidaten]`.
- Objektive E2E-Pruefung der Kandidaten in der App (Preview = Plan, Wahl
  persistiert/folgt, Ketten-Neustarts, Regler-Wirkung, XML MIX IN/OUT = Plan,
  HPG-K-Cues) auf echten Cache-Daten: `tools/e2e_kandidaten_app.py --out <Ordner>`
  (schreibt Wahl/Regler nur in Dateien unter --out). Ersetzt nicht das Hoeren.

## Was ein Abschluss belegt

Den Nachweisumfang vor dem Lauf aus dem Auftrag und `docs/PROJECT_KNOWLEDGE.md` ableiten.
Bei Produktänderungen gelten Abschluss-Volltest und Coverage-Gate sowie die
betroffenen nativen Abläufe; bei reiner Dokumentation gelten die dortigen Ausnahmen.
Gezielte Nachtests getrennt vom Volltest nennen. Ein fehlgeschlagener Volltest
bleibt fehlgeschlagen. Syntaxprüfung oder grüne Tests sind keine musikalische Abnahme.
Frische Originaltrack-Analyse, Cache-Reuse, App-Nutzung und Hörurteil einzeln berichten.

## Common Mistakes

- System-Python statt `venv312`.
- Testzahl aus einem Markdown zitieren.
- `--no-cov` benutzen und dann Coverage behaupten.
- Neue Datei in `tools/` ohne `sys.path`-Anpassung.
- Gruene Suite als Beweis fuer musikalische Qualitaet lesen — dafuer gibt es
  den Blindtest.
