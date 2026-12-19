# 01 — Audioanalyse, Rekordbox, Native Modelle & Cache

## 1. Analyse-Einstieg & Zwei-Pfade-Architektur (`hpg_core/analysis.py`, `analysis_pipeline.py`)

`analyze_track(file_path, ..., cache_policy="reuse")` ist der zentrale Einstieg pro Datei:
1. **Sicherheits- & Ressourcengrenzen (`hpg_core/config.py`):**
   - Akzeptierte Endungen (`SUPPORTED_AUDIO_EXTENSIONS`): `.wav`, `.wave`, `.aiff`, `.aif`, `.mp3`, `.flac`, `.fla`, `.mp4`, `.m4a`, `.aac`, `.ogg`, `.wma` (akzeptierte Endung garantiert keinen erfolgreichen Decoder fuer defekte Dateien, z. B. kaputte Xing-Header!).
   - `SECURITY_MAX_FILE_SIZE = 500 MB` (Lossless-AIFF/WAV ab ~10 Min > 100 MB).
   - `SECURITY_MAX_TRACK_DURATION = 7200 s` (2 Stunden), `SECURITY_MAX_PLAYLIST_SIZE = 1000`.
2. **Cache-Lookup VOR dem Audio-Laden:**
   - `cache_policy="reuse"`: Berechnet Rekordbox-Signatur + `core_fingerprint`, sucht in SQLite und prueft bei Miss ggf. kompatible Migration ueber `get_legacy_cached_core` (nur bei identischer Quelle, Rekordbox-Herkunft, Kernidentitaet und Schema).
   - `cache_policy="fresh"`: Umgeht Lesen, Migration und Schreiben des persistenten Track-Caches komplett!
3. **Zwei Analysepfade mit identischem Abschluss (`analysis_pipeline.py`):**
   - **Rekordbox-Fast-Path (`_analyze_rekordbox_path`):** Wenn exakter Quellpfad in `master.db` zugeordnet ist und brauchbare Werte liefert. Laedt `LIBROSA_FAST_PATH_DURATION = 360 s` plus separates Endfenster `LIBROSA_TAIL_DURATION = 180 s`.
   - **Reiner Audio-Pfad (`_analyze_audio_path`):** Laedt `LIBROSA_MAX_DURATION = 600 s` plus `LIBROSA_TAIL_DURATION = 180 s`.
   - **Gemeinsames Merkmalsfenster (`FEATURE_WINDOW_DURATION = min(360, LIBROSA_FAST_PATH_DURATION)`):** Beide Pfade berechnen globale Track-Merkmale ueber exakt `360 s`, damit Fast-Path- und Vollpfad-Tracks im Scoring fair vergleichbar bleiben (gesichert durch `TestMerkmalsfensterKopplung`, niemals per `assert` wegen `-O`/Frozen-Build).
   - **Endfenster & Coverage (`outro_covered`):** Verhindert, dass bei langen Tracks (> 6 Min bzw. > 10 Min) das Outro blind aus dem Anfang extrapoliert wird. Mix-Out-Kandidaten und XML-Mix-Out-Cues erfordern `outro_covered == True`.

---

## 2. DSP-Merkmale, LUFS, Tempo & Beatgrid-Pruefung

- **LUFS (`EBU R128` via `pyloudnorm`):** Wird **separat ueber das vollstaendige native Mehrkanalsignal** gemessen (nicht am Mono-22050-Hz-Librosa-Puffer!) oder traegt einen expliziten `lufs_status` (`measured`, `skipped`, `invalid`). Blockberechnung rundet ab, damit kein letzter 400-ms-Block `NaN` erzeugt.
- **Tonart & Konfidenz:** `key_to_camelot` + `key_confidence` (`KEY_CONFIDENCE_UNCERTAIN = 0.5`).
- **Tempo & Halftime/Doubletime (`tempo_refinement.py`, `config.py`):**
  - ID3-/Tag-BPM wird gegen das Audiosignal auf Halftime/Doubletime und 2/3-Fehltagging geprueft (`BPM_HALFTIME_MAX_RESULT = 185.0`).
  - Faellt die modellgestuetzte Tempokorrektur auf `baseline / model_unavailable` zurueck (z. B. wenn der gepinnte Rekordbox-Binary-Adapter fehlt), koennen falsch getaggte Halftime-AIFFs (z. B. Psytrance mit 69–97 BPM im Tag) auf dem Basiswert bleiben — Diagnose stets in `measurement_diagnostics` pruefen!
- **Downbeat, Phasenfaltung & 6-ms-Rasterpruefung (`hpg_core/downbeat.py`):**
  - Nullphasiger Tiefpass + beat-synchrone Faltung bestimmt `first_downbeat` und `downbeat_confidence`.
  - **Strikte Rasterpruefung (`EXACT_BEAT_SYNC_TOLERANCE_SECONDS = 0.006` -> `6 ms`):** Prueft mindestens `BEATGRID_MIN_WINDOWS` getrennte Messfenster gegen die reale Audio-Kickphase. Bei Abweichung > 6 ms wird `grid.status = "mismatch"` gesetzt!
  - Ohne verifiziertes/zulässiges Beatgrid (`bar_position_status == "unknown"` / `mismatch`) entstehen keine Phrasen-Mixpunkt-Kandidaten und `mix_in_point = mix_out_point = -1.0` (`MIX_POINT_UNSET`), selbst wenn der Track ansonsten als „analysiert“ im Cache landet!
- **Anker-Hierarchie (`models.py`, `config.py`):**
  - `first_downbeat`: Erster Takt-1-Anker in Sekunden.
  - `phrase_anchor`: Nachgelagerter Phrasenanker; weicht nur bei `phrase_confidence >= PHRASE_CONFIDENCE_MIN (0.25)` ab, sonst Fallback auf `first_downbeat`. Phrasen-Voting faltet bei zirkularer Selbstkorrelation `>= 0.70` auf reale 8-Bar-Perioden.
  - `bar_position_status`: Unterscheidet `reference_verified`, `reference_candidate`, `native_candidate` (sichtbar markiert, **keine** unabhaengige musikalische Bestaetigung; `Confidence == 1.0` allein gibt nichts frei!) und `unknown`.

---

## 3. Rekordbox-Import & Native KI-/Modell-Pipeline (`rekordbox_*.py`, `ai_models/`)

### Rekordbox-Datenbank & ANLZ (`rekordbox_importer.py`, `rekordbox_readonly.py`, `rekordbox_phrases.py`)
- **Streng schreibgeschuetzt:** Liest `master.db` (z. B. `D:\PIONEER\Master\master.db` oder `%APPDATA%\Pioneer\rekordbox`) sowie `ANLZ*.DAT` / `ANLZ*.EXT` (`PQTZ`-Beatgrid, `PSSI`-Phrasen, benannte Memory-/Hot-Cues).
- **WICHTIGE WAL-Falle:** Ist Rekordbox gleichzeitig geoeffnet (`master.db-wal` aktiv), verweigert der schreibgeschuetzte HPG-Reader sicherheitshalber den Zugriff! Vor HPG-Analysen mit Rekordbox-Fast-Path muss Rekordbox regulär geschlossen sein.
- **Exakte Pfadbindung:** Import-Zuordnung erfolgt ueber den normalisierten Quellpfad (`exact_path`), nicht blind ueber doppelte Dateinamen in anderen Unterordnern.
- **PSSI-Phrasen:** Werden in beiden Pfaden nur bei `beatgrid_source == "rekordbox"` und verifiziertem Grid uebernommen. Unbekannte neuere pyrekordbox-Tags (wie `PVDI`) liefern eine Warnung, blockieren PQTZ/PSSI aber nicht.

### Native Rekordbox-Modelle & Laufzeit (`hpg_core/ai_models/`)
- **Unabhaengig von der Rekordbox-Version (seit 19.12.2026):** HPG laedt keine Rekordbox-EXE oder -DLL mehr. Aus der Installation kommen nur Modelldateien.
  - `model_store.py` kopiert sie hash-geprueft nach `%LOCALAPPDATA%\HPG\rekordbox_models` (Override `HPG_MODEL_STORE_DIR`, `off` schaltet ab). Nach einem Rekordbox-Update arbeitet HPG mit dieser Kopie weiter.
  - `rekordbox_runtime.py` waehlt die numerisch hoechste installierte Version; `HPG_REKORDBOX_ROOT` hat Vorrang. `log_runtime_status` meldet den Modellstand beim Start.
  - `native_beat_analysis` und `native_phrase_analysis` stehen bei neuen Analysen immer auf `disabled`. Alte `HPG_NATIVE_*`-Schalter erzeugen nur einen Loghinweis. Alte `ok`-Snapshots gelten nur mit vollstaendiger Herkunft (`native_provenance.py`).
- **Audio Reader (`native_audio_reader.py`, `reader_contract.py`):**
  - Dekodiert nur mit SoundFile, SoXR und audioread. Manche MP3-Metadaten nennen mehr Frames, als der Decoder liefert: Frames durch Lesen bis zum leeren Block zaehlen, nicht per `info.frames` oder `sf.blocks`.
- **Prozessisolation & Zusatzmodelle (`process_runtime.py`, `deep_feature_runtime.py`, `directml_device.py`):**
  - Gemeinsamer Modellprozess ist per Windows-Job-Limit auf `MODEL_PROCESS_MEMORY_LIMIT_BYTES = 4 GiB` gedeckelt.
  - `native_track_beats.py`: prueft nur noch gespeicherte Snapshots (`validate_snapshot`, `has_verified_grid`).
  - `deep_feature_runtime.attach`: An beiden Analyse-/Refresh-Stellen verdrahtet. Aktivierung ueber Umgebungsvariablen `HPG_EMBEDDINGS=1` (180 s Budget, laeuft vor Stems) und `HPG_STEMS=1` (`MAX_STEM_TIMEOUT_SECONDS`). Standardmaessig aus!

---

## 4. Parallele Ausfuehrung & Timeouts (`hpg_core/parallel_analyzer.py`)

- `PARALLEL_AUTO_MAX_WORKERS = 4`: Auf Windows fuehren mehr als 4 parallele native Decoder / Librosa-Worker bei grossen Lossless-AIFF/WAV-Dateien zu C-Level-Speicherabstuerzen (`BrokenProcessPool`). Explizite Nutzervorgabe in der GUI ueberschreibt den Auto-Deckel.
- `PARALLEL_ANALYSIS_TIMEOUT = 180 s` Basis pro Track (inkl. kaltem Numba-JIT). `analysis_timeout_seconds(worker_count)` addiert serielle Broker-Budgets fuer aktive Zusatzmodelle bis maximal `PARALLEL_HANG_DEADLINE_MAX - 30 s` (`PARALLEL_HANG_DEADLINE_MAX = 1470 s`).
- Paralleler Spawn-Initializer nutzt 60 s Frist und isolierten Numba-Cache.
- **Diagnose-Hinweis:** Stirbt ein `ProcessPoolExecutor` abrupt (`BrokenProcessPool`), gehoert das gerade abgefragte `future.result()` oft zu einer *anderen* Datei als der eigentliche C-Crash-Ausloeser! Einzeldatei isoliert mit 1 Worker und privatem Cache gegenpruefen.

---

## 5. SQLite-Cache & Persistenzvertrag (`hpg_core/caching.py`, `cache_validation.py`)

- **Aktuelle Version:** `CACHE_VERSION = 184` in `hpg_core/caching.py`. Standarddatei `%LOCALAPPDATA%\HPG\hpg_cache_v184.db`, überschreibbar via `HPG_CACHE_FILE`. Das Schema enthält `grid_phase_method` und `grid_time_offset_ms`.
- **Wann `CACHE_VERSION` erhoeht werden MUSS:** Bei jeder Aenderung, die gespeicherte `Track`-Felder, Anker, Phrasenraster, Sektionen oder Mixpunkt-Kandidaten numerisch oder strukturell veraendert — sonst maskieren Alt-Eintraege den Fix stillschweigend! Alte `.db`-Dateien bleiben auf der Platte erhalten (niemals loeschen).
- **Reine Validierung (`cache_validation.py`):** Prueft Schema, endliche Zahlen, `BEATGRID_SOURCES`, `BEATGRID_STATUSES`, Phraseneinheiten und `MIX_POINT_UNSET = -1.0` (`0.0` ist ein gueltiger Zeitpunkt!), ohne selbst eine SQLite-Verbindung zu oeffnen.
- **Nebenlaeufigkeit & Quarantaene:** SQLite laeuft im `WAL`-Modus + prozessuebergreifendem `file_lock`. Korrupte Einzelzeilen werden bei Lese-/Validierungsfehlern quarantänisiert, statt den gesamten Lauf abzubrechen.

---

## 6. Fehler-, Luecken- & Reparatur-Checkliste (Bereich 01)

Pruefe diesen Bereich bei Audits und Bugfixes gezielt auf folgende Defekte:
- [ ] **Fast-Path vs. Vollpfad-Asymmetrie:** Wird ein neues Merkmal, eine Coverage-Markierung oder eine Diagnose nur in `_analyze_audio_path`, aber nicht in `_analyze_rekordbox_path` (oder umgekehrt) gefuellt?
- [ ] **Alt-Cache-Migration (`get_legacy_cached_core`):** Uebernimmt die Migration alte Zeilen, obwohl sich `core_fingerprint`, Rekordbox-Herkunft oder ein Pflichtfeld geaendert hat?
- [ ] **Stille Decoder-/Header-Fehler:** Liefert eine kaputte Datei (z. B. MP3 mit falschem Xing-Header, vorzeitigem EOF) stumme Null-Arrays oder verschwindet sie nur als `[FAILED]` in einer `INFO`-Logzeile ohne sauberen Fehlerstatus?
- [ ] **Halftime-/Doubletime-Luecke ohne Modell:** Bleiben Psytrance-/DnB-Tracks mit 65–99 BPM im ID3/AIFF-Tag bei `model_unavailable` unkorrigiert, oder wird ein falscher Tag ungeprueft uebernommen?
- [ ] **WAL-/Lock-Behandlung:** Scheitert der Rekordbox-Reader bei offenem Rekordbox (`master.db-wal`) sauber und verständlich auf den Audio-Fallback zurück, ohne den Analysepool zum Absturz zu bringen?
- [ ] **Reparatur-Pflicht:** Nach jedem Fix an Analysewerten `tests/test_core_cache_migration.py`, `tests/test_cue_service.py` und `CACHE_VERSION` in `hpg_core/caching.py` pruefen!
