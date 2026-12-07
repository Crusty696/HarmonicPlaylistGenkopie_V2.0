# 05 — Qualitaet, Sammlungsinventar, Messdiagnosen, Hoertest & Kalibrierung

Das Panel **Qualität** (`AnalyticsPanel` in `main.py`, Shortcut `Ctrl+5`) vereint die visuelle Set-Analyse (`CamelotWheelWidget` + deutscher HTML-Qualitaetsbericht) mit der gesamten Sammlungs-, Diagnose-, Hoertest-, Blindtest- und Kalibrierungsinfrastruktur (**14 verdrahtete Aktionen**).

---

## 1. Sammlungsverwaltung & Rekordbox-Zuordnung (`hpg_core/collection_*.py`)

Module: `collection_panel.py`, `collection_index.py`, `collection_rekordbox.py`, `collection_mapping_state.py`, `collection_jobs.py`.

- **Inventar ohne Audioanalyse (`CollectionDialog`):** Prueft fuer ein oder mehrere Wurzelverzeichnisse ausschliesslich Dateipfad, Groesse (Bytes) und Aenderungszeit (`ns`) im Hintergrund-Worker (`CollectionIndexWorker`). Klassifiziert Dateien in `Neu` (`new`), `Unverändert` (`unchanged`), `Geändert` (`changed`) und `Fehlend` (`missing`).
- **Geschuetzte Rekordbox-Zuordnung (`CollectionRekordboxWorker`):** Liest die konfigurierte Rekordbox-Quelle streng schreibgeschuetzt im Worker, prueft Pfadbindung, vorhandene BPM/Key, Beatgrid-Punktzahl, Phrasen und Quellsignatur und speichert/laedt den Zuordnungszustand gebunden an den aktuellen Inventar-Snapshot (`mapping_index_binding`).
- **Reproduzierbare Trainings-Kohorten:** Aus geprueftem Inventar lassen sich ueber `Tracks (2..1000)`, `Paare (1..1000)`, festen `Seed` und Satztyp (`kandidaten` / `einzel`) deterministische Analyse-Kohorten und private Hoertestsaetze erzeugen — Originaldateien bleiben immer unberuehrt am Quellort.

---

## 2. Schreibgeschuetzte Messdiagnosen (`hpg_core/measurement_panel.py`, `measurement_contract.py`)

- **Reine RAM-Sicht:** Oeffnet die gespeicherten `measurement_diagnostics` der aktuell analysierten Tracks als Tiefenkopie (`deepcopy`), validiert sie vor der Anzeige ueber `validate_measurement_diagnostics` und loest **niemals** eine Neuanalyse oder Dateizugriffe aus.
- **Sentinel-Disziplin:** `0.0` (z. B. `0.000 ms` Phasenfehler) ist ein echter Messwert; `None` und `-1` erscheinen ehrlich als `"Nicht gemessen"`.
- **Transparente Herkunfts- & Statuscodes (`_CODES`):** Uebersetzt Ankerentscheidung, Beat-/Taktstatus (`reference_verified`, `reference_candidate`, `native_candidate`, `unknown`), Modell-/Decoderstatus (`model_unavailable`, `unsupported_model`, `decode_error`), Fensterabdeckung und maximalen Phasenfehler (`ms`) in klare deutsche Diagnosetexte. Ohne analysierte Tracks meldet der Dialog explizit den Leerzustand.

---

## 3. Hoertest-Vorbereitung, Satzbrowser & Bewertung (`hpg_core/hearing_*.py`)

Module: `hearing_panel.py`, `hearing_workflow.py`, `hearing_managed.py`, `hearing_sources.py`, `hearing_discovery.py`, `hearing_playback.py`, `hearing_preview.py`, `hearing_ratings.py`, `hearing_cohorts.py`, `hearing_collection.py`, `hearing_jobs.py`.

### Die 4 Satztypen (CLI/GUI-Paritaet mit `tools/rate_transitions.py`)
1. **`Einzel`:** Einzelne geplante Uebergaenge absolut benoten (`1..5`).
2. **`Kandidaten`:** Bis zu **maximal 5 Varianten pro Trackpaar** vergleichen, einzeln benoten und optional besten Clip bestimmen.
3. **`Dreinoten-Pilot`:** Differenzierte Bewertung nach `Track-Passung` (`track_note`), `Übergangstechnik` (`technik_note`) und `Gesamtwirkung` (`gesamt_note`) inkl. Deep-Feature-Ablationsauswertung (wirkt nicht ungeprueft auf den Produkt-Score!).
4. **`Dramaturgie`:** Bewertung ganzer Set-/Strategieverlaeufe ueber die 8 Strategien (`Dramaturgie gesamt`, `Energieverlauf`, `Peak-Platzierung`, `Kohärenz`).

### Speicher- & Sicherheitsregeln fuer Hoertests
- **Quellreferenzen & RAM-Wiedergabe (`managed_config`):** Native GUI-Vorbereitung bindet genau einen gewaehlten Musikordner, kopiert **niemals** Originaltracks in den Satzordner und rendert 32s-/70s-Vorschauen bei Bedarf direkt in den RAM (`QBuffer` / `MAX_PLAYBACK_BYTES`).
- **Satzbrowser (`hearing_discovery.py`):** Durchsucht und filtert vorhandene Saetze nach Ordner, Format/Modus, Fortschritt, Status und Fehlern; wird eine ausgewaehlte Zeile weggefiltert, loescht die Tabelle die Auswahl und deaktiviert `Öffnen`.
- **Bewertungsgesetze (`NoteScale` & `hearing_ratings.py`):**
  - Notenskala `1` (*geht gar nicht*) bis `5` (*sehr gut*), einzeln loeschbar (`0`).
  - **Einzelclip:** Braucht eine absolute Note, keinen kuenstlichen „Gewinner“.
  - **Mehrere Varianten:** **Note `1` darf NIEMALS als bester Clip markiert sein!** Zudem muss immer **„kein bester Clip“** waehlbar bleiben, wenn alle Varianten schwach klingen.
  - **Symlink-/Junction-Schutz:** Vor jedem Schreibzugriff auf `bewertung.csv` / Satzmetadaten lehnt die Routine interne Symlinks und NTFS-Junctions strikt ab.
- **Optionaler Browser-/Remote-Weg (`Start_Hoertest.bat`, `tools/hoertest_server.py`, `hoertest_launcher.py`):**
  - Fuer vorhandene physische Clip-Saetze (quellenbasierte reine Referenzsaetze zeigen im Browser-Button gezielt einen Hinweis).
  - Liefert Audio zwingend mit **`Cache-Control: no-cache`** (inkl. HTTP-Range-Support), damit der Browser nie veraltete Clips abspielt.

---

## 4. A/B-Blindtest (`hpg_core/hearing_blind.py`, `tools/prepare_dj_blind_test.py`)

- **Zwei Modi im Qualitaetsbereich:**
  1. Lokale verdeckte A/B-Referenzen ohne Dateikopien.
  2. Portabler Export vorhandener Uebergangsclips: schreibt neutral benannte WAV-Dateien ohne Ueberschreiben (`no-clobber`), haelt den Zuordnungsschluessel in einer **strikt getrennten CSV-Datei**, prueft Pfad-Containment/Duplikate/Audioeigenschaften und rollt bei Abbruch oder Fehler sauber zurueck (inkl. Erhalt bestehender Fremdschluessel).
- **`A/B-Integrität prüfen`:** Validiert lokale Referenz-JSONs oder portable CSV-Sessions samt getrenntem Schluessel schreibgeschuetzt (keine automatische Entblindung oder Statistikbehauptung).

---

## 5. Replay-Audit, Statistischer Fit & Live-Apply (`hearing_calibration.py`, `candidate_preferences.py`)

Vorbereitung, Bewertung, Replay-Audit, Fit und aktive Uebernahme sind **bewusst getrennte Schritte**:

1. **Kandidaten-Replay-Audit (`hearing_audit_requested`):** Prueft reproduzierbar Datei-, Quell-, Cache- und Build-Bindung sowie Kandidaten-Snapshots, ohne einen Fit auszufuehren (zeigt eigenen Receipt-/Digest-Dialog).
2. **Einzel-CSV-Fit (`hearing_csv_fit_requested`):** Validiert `bewertung.csv` (Schema, eindeutige Paar-IDs, Noten, 1:1-Faktorbindung ohne Traversieren fremder Pfade), berechnet Koeffizienten, Streuungen und 95-%-Bootstrap-Konfidenzintervalle und kennzeichnet das Ergebnis sichtbar als **nicht aktiv uebernommenen Entwurf** (bei zu kleiner Stichprobe bleibt produktive Uebernahme gesperrt!).
3. **Kandidaten-Fit (`hearing_fit_requested`):**
   - Lernt genrespezifische `kandidaten_*_weight` und `schema_rang`-Profile (`_fit_kandidaten_genre`).
   - **Strenges Holdout-Gate:** Prueft Train-/Holdout-Groesse, Holdout-Trefferquote gegen Baseline, AUC und identifizierbare Merkmale. **Ein gescheiterter Holdout gibt NIEMALS eine Kalibrierung frei!**
   - Transportiert den vollstaendigen strukturierten Bericht inkl. kryptographischem Vorschlagsdigest in den Qt-Bestaetigungsdialog.
4. **Bestaetigtes Apply & Live-Refresh:**
   - Erst nach expliziter Nutzerbestaetigung eines bestandenen Vorschlags schreibt HPG in `candidate_preferences`.
   - Danach setzt `MainWindow` den Scoring-Cache zurueck, baut `scoring_context` und Kandidatensnapshots neu auf und aktualisiert das sichtbare Playlist-/Mixpunkt-Ranking unter Erhalt der aktuellen Playlist-Mitgliedschaft (`retain_membership`).

---

## 6. Fehler-, Luecken- & Reparatur-Checkliste (Bereich 05)

Pruefe diesen Bereich bei Audits und Bugfixes gezielt auf folgende Defekte:
- [ ] **Verdrahtungsluecke der 14 Qualitaets-Buttons:** Erreicht jeder Button in `AnalyticsPanel` seinen exakten `MainWindow`-Handler mit korrekten Parametern (inkl. Trennung zwischen `Replay-Audit` und `Fit`)?
- [ ] **Satzbrowser-Filterluecke:** Bleibt nach dem Ausblenden einer Zeile per Such-/Statusfilter die alte Auswahl aktiv oder der `Öffnen`-Button klickbar?
- [ ] **Bewertungs- & Symlink-Gesetze:** Kann Note `1` als „bester Clip“ gespeichert werden? Fehlt die Option „kein bester Clip“? Werden Symlinks oder NTFS-Junctions vor dem Schreiben in `bewertung.csv` / Satzmetadaten sicher abgewiesen?
- [ ] **Unzulaessige Fit-Freigabe:** Kann ein Einzel-CSV-Entwurf mit zu kleiner Datenlage oder ein Kandidaten-Fit mit gescheitertem Holdout-/AUC-Gate als aktive `candidate_preferences` uebernommen werden? Oder stuerzt `_show_hearing_proposal` ab, wenn `candidate_report is None` ist (z. B. beim Einzel-Fit)?
- [ ] **Fehlender Live-Refresh nach Apply:** Vergisst `MainWindow` nach dem Speichern neuer `candidate_preferences`, den Scoring-Cache zu leeren und das sichtbare Ranking unter Erhalt der Playlist-Mitgliedschaft (`retain_membership`) neu zu berechnen?
- [ ] **Browser-Cache-Falle:** Fehlt bei einer HTTP-Audio-Route in `hoertest_server.py` der Header `Cache-Control: no-cache`?
- [ ] **Reparatur-Pflicht:** Gezielt `tests/test_main_window.py`, `tests/test_hearing_workflow.py`, `tests/test_hearing_calibration.py`, `tests/test_hearing_native_integration.py` und `tests/test_prepare_dj_blind_test.py` pruefen!
