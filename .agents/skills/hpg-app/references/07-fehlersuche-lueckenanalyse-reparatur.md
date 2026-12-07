# 07 — Playbook: Systematische Fehlersuche, Lueckenanalyse & Chirurgische Reparatur

Dieses Playbook steuert den kompletten Ablauf, wenn in HPG **Probleme, Bugs, Logikdefekte, stille Fehler, fehlende Absicherungen oder funktionale Luecken** gefunden und danach **sauber repariert, geschlossen und abgesichert** werden sollen.

---

## 1. Wie man HPG systematisch nach Fehlern & Luecken durchkaemmt

Verlasse dich niemals auf Dateianzahl oder blosse Syntaxpruefung (`compileall` beweist nur Python-Syntax!). Pruefe Code zeilenweise entlang echter Ausfuehrungspfade:

### A. 10 Hochrisiko-Muster fuer die Code-Inspektion (aktiv danach suchen!)
1. **Falscher Truthy-Check auf Zeitwerte / Messwerte:**
   - *Suche nach:* `if not mix_in`, `if not anchor`, `val or fallback` bei Floats/Ints.
   - *Defekt:* `0.0` Sekunden oder `0.0 ms` Phasenfehler ist ein **gueltiger Messwert**! Nur `< 0` (`MIX_POINT_UNSET == -1.0`) oder `is None` bedeutet „nicht gesetzt / nicht gemessen“.
2. **Nicht-endliche Zahlen (`NaN` / `inf`) in DSP, Scoring oder JSON:**
   - *Suche nach:* Divisionen durch Fensterenergie/Dauer, `np.mean` auf leeren Slices, `json.dump` ohne `allow_nan=False`, fehlendes `math.isfinite(...)` vor Vergleichen (`NaN > x` ist immer `False` und umgeht naive Gates!).
3. **Einheiten-Verwechslung (Bars vs. Beats vs. Sekunden vs. Frames):**
   - *Pruefe:* `phrase_unit` ist **immer Takte (`8/16/32` Bars)**, niemals Beats! `seconds_per_bar(bpm) = 60.0 / bpm * METER (4)`. Sample-Indizes immer mit der konkreten Puffer-Samplerate (`22050` vs. nativ `44100/48000`) umrechnen.
4. **Stille Fehlerunterdrueckung (`except Exception: pass` / `return []`):**
   - *Pruefe:* Wird der Fehler geloggt / an `get_error_reporter().log_error(...)` gemeldet / als expliziter `status` (`error`, `partial`, `decode_error`) nach oben gereicht? Oder sieht der Nutzer ein leeres Ergebnis, das wie „0 Treffer“ wirkt?
5. **Asynchrone Geister-Updates (Stale Worker / Projektwechsel):**
   - *Pruefe:* Was passiert, wenn der Nutzer waehrend Analyse, KI-Lauf, Preview-Render, Übergangsreparatur oder Hörtest-Fit auf **Abbrechen** klickt, einen neuen Ordner waehlt oder das Dialogfenster schliesst (`reject` / `closeEvent`)? Ueberschreibt ein verspaetetes Signal den neuen Zustand? Bleibt ein `ProcessPoolExecutor` oder `_PeakWorker` am Leben?
6. **UI-Aktionszustaende bei Randfaellen (`0` Tracks, `1` Track, Filterung):**
   - *Pruefe:*
     - `0` Tracks: Export, Neu-Sortieren und Uebergangspruefung muessen `disabled` sein; Panels muessen klaren deutschen Leerhinweis zeigen.
     - `1` Track: Export erlaubt (`1` Titel), aber `0` Uebergaenge -> Uebergangspruefung/Reparatur `disabled`, `saved_set.load_result` (`len(recommendations) == len(tracks) - 1 == 0`) beachten!
     - Tabellenfilter (z. B. Satzbrowser): blendet der Filter die aktuell selektierte Zeile aus, muss die Selektion geloescht und `Öffnen` deaktiviert werden!
7. **Dubletten-Blindheit in Playlists:**
   - *Pruefe:* Identifiziert GUI/Reorder/Export einen Eintrag ueber `track.filePath` / `track_id` statt ueber **`TrackOccurrence.occurrence_id`**? Falls derselbe Track zweimal im Set vorkommt oder verschoben wird, beschreibt eine reine Track-ID-Suche den falschen Uebergang!
8. **Teil-Erfolg ohne Rollback oder ehrlichen `partial`-Status:**
   - *Pruefe:* Wenn Schritt 2 von 3 fehlschlaegt (z. B. beim portablen Blindtest-Export, beim `.hpgset`-Speichern oder bei der Exporthistorie), bleiben dann halbgeschriebene Dateien zurueck oder wird eine bestehende gueltige Datei zerstoert? Atomares Schreiben (`NamedTemporaryFile` + `os.replace`) und Rollback pruefen!
9. **Pfad-Normalisierung & Symlink-/Junction-Ausbruch:**
   - *Pruefe:* Nutzt Pfadvergleich auf Windows konsequent `os.path.normcase(os.path.abspath(os.path.normpath(...)))`? Lehnen Verzeichnis-Scanner und Metadaten-Schreiber Symlinks/Junctions aus dem Zielordner heraus konsequent ab?
10. **Abweichung zwischen Fast-Path und Vollanalyse / CLI und GUI:**
    - *Pruefe:* Wird ein neues Feld oder Gate nur in `_analyze_audio_path` gesetzt, aber in `_analyze_rekordbox_path` (oder bei `get_legacy_cached_core`-Migration!) vergessen? Erzeugen CLI-Producer und nativer GUI-Service im Hoertest exakt dieselben Schemas?

---

## 2. Kopplungs-Matrix: Beim Reparieren KEINE Folgeluecken aufreissen!

Bevor ein Fix als fertig gilt, pruefe anhand dieser Tabelle alle gekoppelten Stellen im Projekt:

| Wenn du DAS aenderst / reparierst … | … MUSST du zwingend AUCH diese Stellen pruefen & nachziehen! |
|---|---|
| **Gespeicherte `Track`-Felder, Anker, Phrasenraster, Sektionen oder Kandidatenwerte** | 1) `hpg_core/models.py` (`Track` Defaults), 2) `hpg_core/caching.py` (`track_to_dict`, `dict_to_track`, `CACHE_VERSION` erhoehen?, `core_fingerprint`, `get_legacy_cached_core`), 3) `hpg_core/cache_validation.py`, 4) beide Pfade in `analysis.py` (`_analyze_rekordbox_path` & `_analyze_audio_path`). |
| **Phrasenlaenge oder Mixpunkt-Quantisierung** | `dj_brain.effective_track_phrase_unit`, `_find_mix_in_point`, `_find_mix_out_point`, Intro-/Outro-Guards, `mix_candidates.passes_track_gates`, `analysis._valid_final_mix_pair`, `pair_candidates._auf_gitter`, `rekordbox_xml_exporter.py`. |
| **Neues oder geaendertes Genre / Gewicht** | Alle 7 Tabellen in `hpg_core/genres.py` (`CANONICAL_GENRES`, `GENRE_PROFILES`, `GENRE_MIX_PROFILES`, `GENRE_COMPATIBILITY`, `ID3_GENRE_MAP`, `GENRE_PHRASE_UNITS`, `_TOLERANCE_DEFAULTS` mit Summe `1.0`) + `tolerances.py`. |
| **Strategie-Parameter oder Paar-/Track-Scoring** | `playlist.STRATEGIES`, `SUPPORTED_STRATEGY_PARAMETERS`, `resolve_scoring_context` und **alle** Konsumenten (Sortierung, `_refine_order_with_chain`, `calculate_playlist_quality`, `PlaylistPanel`, `MixTipsPanel`, `CamelotWheelWidget`, `render_with_reserve`, `propose_transition_repair`). |
| **Neuer Zustand / Feld auf `PlaylistGenerationResult` oder `TransitionPlan`** | `playlist_results.py` (unveraenderliche Snapshots), `saved_set.py` (`_TYPES` Serialisierung/Deserialisierung fuer `.hpgset`!), `transition_spec.py` (`TransitionClipSpec.from_plan`), `ui/result_publication.py`. |
| **Neue oder geaenderte Spalte in der Playlist-Tabelle** | `hpg_core/ui/playlist_columns.py` (`PlaylistColumn` + `PLAYLIST_COLUMNS`), `PlaylistPanel._populate_table`, Reorder-Mapping, `on_ai_finished`, passende Delegates (`EnergyBarDelegate`, `TransitionScoreDelegate`). |
| **Neuer `QThread`-Worker oder Dialog mit Hintergrundarbeit** | Eigenes Ergebnissignal (nie `finished`), Cleanup an `QThread.finished` (`wait` + `deleteLater`), `source_worker`-Guard, kooperativer Cancel (`request_cancel` / `requestInterruption`), Einbindung in `MainWindow._run_is_active` & `closeEvent` & `_finish_run`. |
| **Neues Modul, JSON-Datendatei oder CLI-Tool unter `hpg_core/` / `tools/`** | `HPG.spec` (Hidden-Imports / Data-Files / Source-Fingerprint-Mapping in `tools/release_manifest.py`) -> sofort mit `tests/test_release_metadata.py` gegenpruefen! |
| **Versionsnummer der App** | Synchron in `hpg_core/app_metadata.py`, `README.md`, `installer.iss` und `version_info.txt` -> mit `tests/test_release_metadata.py` pruefen. |

---

## 3. Standard-Protokoll fuer Befunde & Reparaturen

### Schritt 1: Befund-Liste strukturieren (nach Schweregrad)
Ordne gefundene Probleme vor oder waehrend der Bearbeitung klar ein:
- **KRITISCH (Datenverlust / Crash / Falscher Audio-Export / Sicherheitsluecke):** z. B. `BrokenProcessPool`/Qt-Crash, falsche Export-Cues/Beatgrids, Ueberschreiben geschuetzter Dateien, Durchwinken unsynchroner Uebergaenge (> `6 ms`), Symlink-Bypass.
- **HOCH (Funktionale Luecke / Stiller Logikfehler / Vertragsbruch):** z. B. `scoring_context`-Drift, `0.0`-Sentinel-Bug, fehlender Worker-Cancel/Guard, falscher Leerzustand, unvollstaendige Kopplung zwischen Fast-Path und Vollpfad.
- **MITTEL (Diagnose-/UX-Luecke / unklarer Fehlerpfad):** z. B. verschluckter Ablehnungsgrund, gemischtsprachige Fehlermeldung, fehlender Tooltip/Statushinweis, totes UI-Element.

### Schritt 2: Reproduktionstest schreiben (VOR der Code-Aenderung!)
```powershell
$env:LOCALAPPDATA = $env:TEMP
venv312\Scripts\python.exe -m pytest tests/test_<ziel>.py -k "<neuer_repro_test>" -n 0 --no-cov --tb=short -q
```
- Bestaetige, dass der neue Test exakt wegen des gefundenen Fehlers / der offenen Luecke **fehlschlaegt**!
- Wenn zwei Validierungen gleichzeitig fehlschlagen: trenne sie in zwei isolierte Test-Fixtures, bevor du Fehlerprioritaeten aenderst.

### Schritt 3: Minimal-invasiver Fix + Lueckenschluss
- Aendere genau die kleinste kausale Ursache plus ihre Pflicht-Kopplungen aus Abschnitt 2.
- Schreibe vollstaendigen, produktionsreifen Code ohne Auslassungen oder unfertige Platzhalter.

### Schritt 4: Drei-Stufen-Verifikation nach dem Edit
1. **Positiv- & Negativkontrolle:** Neuer Reproduktionstest + Negativfall bestehen (`Exitcode 0`).
2. **Nachbar-Regressionen & Release-Gates:** Alle thematisch angrenzenden Testmodule (plus `tests/test_release_metadata.py` bei Struktur-/Spec-/Versionsbezug) mit `$env:LOCALAPPDATA = $env:TEMP` und `-n 0 --no-cov` ausfuehren.
3. **Arbeitsbaum- & Schutzcheck:** `git diff --check` auf Whitespace/Konflikte pruefen; sicherstellen, dass `.coverage`, Produktiv-Caches und vorbestehende fremde Aenderungen unberuehrt geblieben sind.
