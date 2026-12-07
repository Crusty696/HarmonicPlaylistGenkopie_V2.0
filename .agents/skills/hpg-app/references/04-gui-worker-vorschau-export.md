# 04 — PyQt6-GUI, Worker-Lebenszyklus, Vorschau-Renderer & Export

## 1. PyQt6-Architektur & Die 4 QThread-Gesetze (`main.py`, `app_workers.py`, `run_state.py`, `ui/`)

### Aufgabenteilung
- `main.py`: `MainWindow` (erbt `ResultPublicationMixin`), konkrete Panels (`LibraryPanel`, `PlaylistPanel`, `MixTipsPanel`, `TimelinePanel`, `AnalyticsPanel`), `TransitionPreviewWidget`, `WaveformWidget`, Dienstbindung der Worker-Fassaden.
- `hpg_core/app_workers.py`: Fensterlose Worker-Implementierungen (`AnalysisWorker`, `PlaylistGenerationWorker`, `AIAnalysisWorker`, `TransitionRenderWorker` u. a.) — importieren niemals `main` zurueck!
- `hpg_core/ui/`:
  - `navigation.py`: `SidebarWidget` (`LIB`, `PL`, `MIX`, `TL`, `QA`), gemeinsame Toolbar & Statusleiste.
  - `result_publication.py`: `ResultPublicationMixin` fuer atomares **Prepare -> Commit** (waehrend einer laufenden Neuanalyse bleibt das letzte gueltig publizierte `PlaylistGenerationResult` sichtbar und exportierbar, bis das neue Ergebnis komplett steht!).
  - `playlist_columns.py`: Einzige Quelle aller **16 Tabellenspalten** (`PlaylistColumn` `0..15`, 7 Kernspalten `core=True`, 9 Zusatzspalten per Toggle `Alle Messspalten anzeigen`). Nie numerische Spaltenindizes hartkodieren!
  - `track_details.py`: Schreibgeschuetzter rechter Detailbereich („Titel auswählen“ / „Titel- und Übergangsdetails“), gebunden an die konkrete `TrackOccurrence`.
- `hpg_core/theme.py`: Einzige Quelle fuer `COLORS`, `GENRE_COLORS`, `TRANSITION_SCORE_STYLES`, `MIN_PASSEND_PERCENT` und `FONT_FAMILY` (keine Hex-Farben in `main.py` hartkodieren!). Alle sichtbaren UI-Texte, Statushinweise, Tooltips und Fehlermeldungen sind konsistent deutsch mit echten Umlauten.

### Die 4 eisernen Worker-Gesetze
1. **Eigenes Ergebnissignal verwenden (niemals `finished` ueberschreiben!):** `QThread.finished` gehoert Qt. Eigene Signale heissen z. B. `analysis_done`, `generation_done`, `render_done`. Wer `finished` ueberschreibt, loest `"QThread: Destroyed while thread is still running"` aus.
2. **Cleanup immer an `QThread.finished` binden:** `worker.finished.connect(lambda w=worker: self._cleanup_...(w))` mit `worker.wait(2000)` + `worker.deleteLater()` + Referenz auf `None`. Auch `_PEAK_WORKERS` (`WaveformWidget`) immer per `stop_peaks(wait_ms)` in Preview-Cleanup und `closeEvent` sauber beenden!
3. **`source_worker`-Guard in jedem Slot:** Jeder Callback prueft `if source_worker is not self.worker: return` (bzw. aktuelle `run_id`), damit spaete Signale abgebrochener Alt-Worker nie den neuen Lauf ueberschreiben.
4. **Kooperativer Abbruch + zentraler Terminalpfad:** `request_cancel()` setzt Cancel-Flag -> Worker wirft `InterruptedError` (nie `terminate()` im Normalbetrieb). Alle Endzustaende (`SUCCESS`, `PARTIAL`, `ERROR`, `CANCELLED`) laufen ueber `_finish_run` (`hpg_core/run_state.py`: `IDLE`, `AUDIO` [0–80 %], `AI` [80–95 %], `PLAYLIST`, `PREVIEW`, `CANCELLING`). Drag-&-Drop-Reorder ist nur waehrend `RunState.AI` gesperrt.

---

## 2. Vorschau-Renderer, Time-Stretch & Renderreserve (`transition_spec.py`, `transition_renderer.py`, `preview_stretch.py`, `render_selection.py`)

### Einziger Timing-Vertrag: `TransitionClipSpec.from_plan`
- `hpg_core/transition_spec.py` baut aus `TransitionPlan` + Track A + Track B die validierte `TransitionClipSpec`, ohne Audio zu laden. Der Renderer berechnet **niemals** eigene konkurrierende Mixpunkte!
- Ausfuehrung erfolgt **immer prozessisoliert** (`ProcessPoolExecutor` / Subprozess-Wrapper), damit C-Decoder/Pedalboard weder die GUI einfrieren noch bei Fehlern den Hauptprozess reissen.

### DSP-Kette & Musikalische Qualitaetsregeln (`transition_renderer.py`, `preview_stretch.py`)
1. **Time-Stretch (`preview_stretch.py`):** Nutzt `pedalboard` mit gemischtem Transientenmodus, langem FFT-Fenster und exakter Kanalpegel-Rueckskalierung auf das Zieltempo von Track A (inkl. Half/Double-Relation).
2. **Strikte 6-ms-Kick-/Beat-Synchronpruefung (`BeatSyncError`):**
   - Nach Stretch und Phasenausrichtung prueft der Renderer die tatsaechliche akustische Kick-/Beatphase in Anfang, Mitte und Ende der Blende.
   - Bei beidseitig verifizierten Beatphasen misst HPG lokale Kicks je Deck am bekannten Raster, auch wenn keine zweite unabhaengige Takt-1-Bestaetigung vorliegt; die **6-ms-Obergrenze** bleibt kompromisslos bestehen! Drift, Doppelschlaege oder Galoppieren werfen `BeatSyncError` (kein stilles Durchwinken unsynchroner Previews).
3. **9 Uebergangstechniken (`predict_transition_type`):**
   `pro_eq_swap`, `bass_swap`, `smooth_blend`, `breakdown_bridge`, `drop_cut`, `filter_ride`, `halftime_switch`, `echo_out`, `cold_cut`.
   - **Psytrance-Gesetz:** Fuer Psytrance gilt ausnahmslos der **3-Band-EQ-Swap (`pro_eq_swap`)** — niemals `filter_ride` (toetet bei 800 Hz den Bass) und niemals `echo_out` (60 % Pegelbruch). Bass, Mitten und Hoehen muessen pegeltreu uebergeben werden.
4. **Lueckenlose Lautheitsglaettung ueber volle Cliplänge:**
   - Vorlauf (Track A), Blende und Nachlauf (Track B) werden als zusammenhaengender Mix gemessen (keine Normalisierung an isolierten 8-s-Schnipseln!).
   - Kontinuierliche Lautheitsregelung (`_level_mix_loudness`, Regelbereich `+-8.0 dB`, Silence-Gate `-32 dBFS`) + True-Peak-/Limiter-Schutz haelt den gesamten Verlauf homogen auf **`-14.0 LUFS`**.

### Begrenzte Renderreserve (`hpg_core/render_selection.py`, `render_selection_worker.py`)
- Scheitert der aktive Standardplan beim Anhoeren **ausschliesslich** an `BeatSyncError` (IO-/Cancel-Fehler brechen sofort ab!), prueft `render_with_reserve` im RAM bis zu `MAX_RESERVE_COMBINATIONS = 30` qualifizierte Alternativkandidaten desselben Paars.
- **Ketten-Schutzregel:** Eine Reserve-Alternative wird **verworfen**, wenn sie irgendeinen bereits geplanten Nachbaruebergang der Playlist opfern wuerde!
- **Atomare Rueckgabe (`RenderSelection`):** Liefert das RAM-Audio **zusammen mit dem komplett neu aufgebauten `PlaylistGenerationResult`** — die GUI darf niemals neues Audio abspielen und gleichzeitig alte Mixpunkte in Tabelle/Karte stehen lassen!

---

## 3. Playlist-Export (`hpg_core/exporters/`)

Beide Exporter liefern ein strukturiertes `ExportReport` (`status`: `"success"`, `"partial"`, `"failed"`, Zähler & Warnungen). Bei leerer Playlist (`0` Tracks) sind Export-Aktionen in der GUI deaktiviert.

### M3U8-Exporter (`m3u8_exporter.py`)
- Schreibt `#EXTM3U` mit `#EXTINF` und den **unveraenderten Original-Quellpfaden** (UTF-8). Kopiert niemals Audiodateien.

### Rekordbox-XML-Exporter (`rekordbox_xml_exporter.py`)
Kompatibel mit Rekordbox 5.x / 6.x / 7.x (`pyrekordbox.rbxml`), bildet Camelot exakt ueber `CAMELOT_TO_REKORDBOX` (`1A..12A`, `1B..12B`) ab:
- **Cues aus aktivem `TransitionPlan`:** Schreibt geplante Mix-In- und Mix-Out-Zeiten sowohl als **Hot Cues (A/B)** als auch als **Memory Cues**, ergaenzt um validierte Sektions-Memory-Cues (Drop/Breakdown).
- **Einzelpruefung von Plan-Cues:** Liegt ein allgemeiner Standard-Cue ausserhalb eines PSSI-Rasters, verwirft das **nicht** einen gueltig geplanten `TransitionPlan`-Cue auf derselben Grenze — Plan-Cues werden einzeln validiert!
- **Coverage-Schutz:** Ein Mix-Out-Cue wird nur exportiert, wenn `track.outro_covered == True`.
- **Strenge `TEMPO`-Beatgrid-Freigabe:** Ein `TEMPO`-Element (Originalanker + Original-BPM) wird nur geschrieben bei:
  1. Unveraendertem, ueber `exact_path` abgeglichenem und in `>= BEATGRID_MIN_WINDOWS` Audiofenstern innerhalb `6 ms` bestaetigtem Rekordbox-Referenzanker **ohne** Taktrotations-Gegenkandidat in irgendeinem Einzelfenster (`_verified_imported_reference`), **oder**
  2. Verifiziertem, fuer Export freigegebenem nativen Beatgrid-Snapshot.
- Fehlt einem Titel das sichere Export-Beatgrid oder werden einzelne Standard-Cues abgewiesen, schreibt der Exporter die gueltigen Playlist-Referenzen und Plan-Cues und meldet ehrlich **`ExportReport.status == "partial"`** (XML-Erfolg beweist allein noch keinen hoerbar synchronen Audio-Uebergang!).

---

## 4. Fehler-, Luecken- & Reparatur-Checkliste (Bereich 04)

Pruefe diesen Bereich bei Audits und Bugfixes gezielt auf folgende Defekte:
- [ ] **Worker-Lifecycle-Luecke:** Ueberschreibt ein Worker `finished`? Fehlt der `source_worker`-Guard im Slot? Laufen `_PEAK_WORKERS` oder ein Subprozess-Executor bei Cancel / `closeEvent` weiter? Endet ein Fehlerpfad nicht in `_finish_run`?
- [ ] **UI-Leerzustand & Aktionssperren:** Sind Buttons bei `0` Tracks (Export) oder `< 2` Tracks (Uebergangspruefung/Reparatur) noch aktiv? Fehlt initial vor dem ersten Lauf der deutsche Leerhinweis in Playlist, Übergänge oder Zeitlinie?
- [ ] **Renderreserve-Desynchronisation:** Uebernimmt ein Aufrufer von `render_with_reserve` nur die `audio`-Bytes, ohne das mitgelieferte neue `RenderSelection.playlist` (`PlaylistGenerationResult`) atomar in Tabelle/Karten zu publizieren? Oder opfert die Reserve einen bereits geplanten Nachbaruebergang?
- [ ] **Psytrance- & 6-ms-DSP-Gesetz:** Kann fuer Psytrance jemals `filter_ride` oder `echo_out` statt `pro_eq_swap` aktiv werden? Wird irgendwo ein Phasenfehler `> 6 ms` ohne `BeatSyncError` durchgelassen?
- [ ] **XML-Export-Integritaet:** Verwirft ein ungültiger allgemeiner Standard-Cue fälschlich einen gültigen `TransitionPlan`-Cue? Wird ein `TEMPO`-Beatgrid trotz Rotationskandidat in einem Einzelfenster oder ein Mix-Out-Cue trotz `outro_covered == False` exportiert?
- [ ] **Reparatur-Pflicht:** Gezielt `tests/test_run_lifecycle.py`, `tests/test_main_workers.py`, `tests/test_transition_renderer.py` und `tests/test_rekordbox_xml_exporter.py` ausfuehren!
