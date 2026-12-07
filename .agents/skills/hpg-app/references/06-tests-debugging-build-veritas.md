# 06 — Tests, Debugging, Build/Packaging & VERITAS-Audit

## 1. Test- & Verifikationsvertrag (`pytest.ini`, `tests/`, `tools/`)

### Pflichtumgebung & Aufrufe
- **Einziger zulaessiger Interpreter:** `venv312\Scripts\python.exe` (Python `3.12.1+`; niemals Python 3.13+ verwenden, da `numba` damit inkompatibel ist).
- **Gezielter schneller Entwicklungslauf (immer zuerst bei Einzel-Edits!):**
  ```powershell
  venv312\Scripts\python.exe -m pytest tests/test_<modul>.py -n 0 --no-cov --tb=short -q
  ```
  *Grund:* `pytest.ini` aktiviert standardmaessig `-n auto` (xdist) und `--cov-fail-under=70` ueber das gesamte `hpg_core` + `main`! Ein einzelnes Testmodul ohne `--no-cov` faellt sonst am globalen 70-%-Coverage-Gate mit Exitcode 1 durch und wuerde eine vorhandene `.coverage`-Datei ueberschreiben.
  *Sandbox-Hinweis (`tests/conftest.py`):* `conftest.py` isoliert `HPG_CACHE_FILE` und `HPG_PLAYLIST_HISTORY_FILE`. Es prüft lesend den SHA256-Fingerprint der Standard-Cache-Datei für die aktuelle `CACHE_VERSION`. Für einen isolierten Lauf `LOCALAPPDATA` auf ein eigenes temporäres Verzeichnis setzen.
- **Schneller Quellsyntax-Check:**
  ```powershell
  venv312\Scripts\python.exe -m compileall -q main.py hpg_core tools
  ```
- **Vollsuite (nur wenn fuer Produktcode-Abschluss erforderlich oder beauftragt; nie mehrfach parallel starten!):**
  ```powershell
  venv312\Scripts\python.exe -m pytest tests/ --tb=short -q
  ```
  *(Nutzt automatisch `-n auto`, Coverage-Gate `>= 70 %` und `-m "not slow"` aus `pytest.ini`).*
- **Isolierter Refaktor-Prueflauf (schuetzt Produktiv-Coverage-Dateien):** `tools/run_refactor_checks.ps1` (optional mit `-Full`).

### Schutzregeln bei allen Tests & Manuallaeufen
- Immer temporäre Verzeichnisse (`tmp_path`), isoliertes `HPG_CACHE_FILE` und isolierte AppData-Profile nutzen!
- Produktiv-DBs (`%LOCALAPPDATA%\HPG\hpg_cache_v*.db`), vorhandene `.coverage`-Dateien, Exporthistorie, Hoertest-Ordner und reale Musiksammlungen niemals modifizieren.
- Bei Originaltrack-Tests (`manual_test.bat --folder ...` oder `tools/verify_*.py`) stets Metadaten zuerst pruefen und grosse DJ-Set-WAVs nur gezielt streamen.

---

## 2. Praxis-Debugging: Typische Fehlerbilder & Sofortdiagnose

| Symptom | Wahre Ursache im Code | Exakter Pruef-/Loesungsweg |
|---|---|---|
| **Code-Aenderung an Analyse/Mixpunkten zeigt 0 Wirkung** | SQLite-Cache liefert alte `Track`-Zeile vor `analyze_track`, oder `candidate_preferences` ueberschreibt GUI-Regler | Fuer Test `cache_policy="fresh"` oder eigenes `HPG_CACHE_FILE` nutzen; bei verifizierter Schema-/Wertänderung `CACHE_VERSION` in `hpg_core/caching.py` begruendet erhoehen. Statuszeile auf aktive Genre-Praeferenz pruefen. |
| **Rekordbox-Daten fehlen trotz vorhandener `master.db`** | 1) Rekordbox laeuft parallel (`master.db-wal` aktiv -> schreibgeschuetzter Reader sperrt Zugriff!) oder 2) Pfad weicht ab (`exact_path`-Bindung statt Basename) | Rekordbox regulaer schliessen, sodass `-wal` abgebaut ist; Pfadzuordnung im Dialog `Sammlung verwalten -> Rekordbox zuordnen` pruefen. |
| **`native_beat_analysis=disabled` / `unsupported_rekordbox_executable`** | Lokal ist eine andere Rekordbox-Version (z. B. `7.3.0`) installiert als die gepinnte `7.2.19`-EXE-SHA256 in `rekordbox_runtime.py` | Erwartetes Sicherheitsverhalten! Nicht den Hash-Check kaputtpatchen; `HPG_REKORDBOX_ROOT` pruefen oder neuen Binary-Adapter separat verifizieren (`hpg-deep-analysis-artifacts`). |
| **Track ist „Neu analysiert“, hat aber Mix-In/Out `-1.0` und 0 Kandidaten** | Audio-Rasterpruefung (`downbeat.py`) meldete `mismatch` (> `6 ms` Phasenfehler in den Messfenstern) -> `bar_position_status="unknown"` sperrt Phrasen & Mixkandidaten | In `Qualität -> Messdiagnosen anzeigen` `Max. Phasenfehler (ms)` und `Beat-/Taktstatus` ablesen. |
| **Track fehlt im Cache ohne `WARNING`/`ERROR` im Log** | Einzelne Analysefehler (z. B. MP3 mit defektem Xing-Header, vorzeitiges Dateiende) stehen als `[FAILED]` in einer `INFO`-Zeile von `logs/hpg.log` | In `logs/hpg.log` immer auch nach `[FAILED]` suchen, nicht nur nach `ERROR`/`WARNING`, plus `logs/error_report.json` pruefen! |
| **`BrokenProcessPool` mitten im grossen Bibliotheks-Scan** | C-Level-Absturz in einem der 4 Worker bei grossen/defekten Dateien; das abgefragte `future` gehoert oft zu einer Nachbardatei! | Lauf im normalen `reuse`-Modus fortsetzen (fertige Zeilen sind in SQLite-WAL sicher); verdächtige Datei isoliert mit 1 Worker testen. Workerzahl nie unbedacht > 4 drehen. |
| **Vorschau bricht ab / wird abgelehnt** | `BeatSyncError`: verbleibende Kickdrift > `6 ms` oder fehlende Kickmessung in Mitte/Ende der Blende | `render_with_reserve` prueft bis zu 30 Alternativen; scheitern alle, ist das Paar an dieser Stelle technisch nicht 6-ms-synchron mixbar (ehrlicher Befund statt schlechter Mix!). |
| **`QThread: Destroyed while thread is still running` / flackernde Statusleiste** | Eigenes Signal `finished` genannt, Cleanup nicht an `QThread.finished` gehaengt, `_PEAK_WORKERS` vergessen oder `source_worker`-Guard fehlt | Die 4 QThread-Gesetze aus `04-gui-worker-vorschau-export.md` strikt einhalten (`tests/test_run_lifecycle.py` ausfuehren!). |
| **`Windows fatal exception: code 0x8001010d` in `pytest-qt`** | Bekanntes sporadisches COM-/Qt-Eventloop-Signal unter `qtbot`/Drag-Tests auf Windows | Assertions und Worker-Ersatz pruefen; mit `-n 0 --no-cov` isoliert reproduzieren. |

---

## 3. Build, Frozen-EXE & Installer (`build.bat`, `HPG.spec`, `installer.iss`)

- **Versions-Synchronitaet (4 Stellen muessen identisch sein — aktuell `3.7.2`):**
  1. `hpg_core/app_metadata.py` (`APP_VERSION`)
  2. `README.md` (Titelzeile)
  3. `installer.iss` (`AppVersion` & Ausgabedateiname)
  4. `version_info.txt`
  Geprueft durch `tests/test_release_metadata.py` (38 statische Release-/Spec-/Fingerprint-Gates).
- **PyInstaller-Pinning:** `build.bat` erzwingt Python `3.12.1+` und `PyInstaller == 6.21.0`.
- **Ausfallschutz:** `build.bat` loescht eine vorhandene `HarmonicPlaylistGenerator.exe` im Projektstamm **nicht** vorab, sondern ersetzt sie erst nach erfolgreichem Build und verifiziertem Move (fuer reine Verifikations-Builds immer einen isolierten Scratch-Ordner nutzen, wenn der Hauptstamm geschuetzt bleiben soll!).
- **Ehrlicher EXE-Abnahmenachweis:**
  Eine vorhandene `.exe` auf der Platte beweist ohne Hash-Abgleich gar nichts! Jede Build-Abnahme erfordert:
  1. Absoluten EXE-Pfad + berechneten **SHA-256** der EXE,
  2. Aktuellen Quellfingerprint (`tools/release_manifest.py`),
  3. Ausgefuehrten Native-Smoke: `HarmonicPlaylistGenerator.exe --hpg-native-smoke` (`ok=true`: Imports/Formulare, Spawn-Worker, RAM-Render, CSV-Fit-Probe),
  4. Sichtbaren GUI-Start im isolierten Profil (`MainWindowHandle` mit Fenstertitel; `.github/scripts/test_installer_runtime.ps1`).

---

## 4. Forensik-Audit & Wissenspflege (`tools/audit/`, `.agents/agents/`)

- **VERITAS (`tools/audit/veritas.py`):** Nur bei ausdruecklichem Auftrag fuer Voll-, Delta- oder Release-Audits (drei unabhaengige Read-only-Paesse + getrennter Verifikator + deterministischer Merge; Wissenssync nur ueber `tools/audit/sync_knowledge.py` gegen die Allowlist in `sync_targets.json`). Historische zurueckgezogene Läufe (wie `2026-09-03` mit `UNGUELTIG.md`) niemals als aktuelle Fehlerquelle verwenden!
- **Unabhaengiger Waechter (`hpg-waechter` in `.agents/agents/`):** Schreibgeschuetzte Gegenpruefung auf Anforderung (`tools/validate_waechter_verdict.py`), kein automatisches Vorab-Commitgate.

---

## 5. Fehler-, Luecken- & Reparatur-Checkliste (Tests, Packaging & Release)

Pruefe Testsuite und Build-Pipeline gezielt auf diese Luecken:
- [ ] **Ueberschriebene / tote Tests:** Gibt es in einer Testdatei zwei `def test_...`-Funktionen mit identischem Namen (die zweite ueberschreibt die erste beim Import lautlos!)?
- [ ] **Schein-Tests (Mock-Selbstgespraeche):** Testet ein Test nur seinen eigenen Mock, statt den echten Produktions-Wrapper/Validator/Exporter aufzurufen?
- [ ] **PyInstaller-Paketierungsluecke (`HPG.spec`):** Fehlt ein neu angelegtes Modul aus `hpg_core/` oder `tools/` (z. B. `tools.prepare_dj_blind_test`) in `HPG.spec` oder im Quellfingerprint (`tools/release_manifest.py`), sodass der Quellcode laeuft, aber die Frozen-EXE versagt?
- [ ] **Falscher Build-Beweis:** Wird eine alte `HarmonicPlaylistGenerator.exe` getestet, deren Quellfingerprint / SHA-256 gar nicht zum aktuellen `HEAD` passt? Immer SHA-256 + Quellfingerprint + `--hpg-native-smoke` gegenpruefen!
