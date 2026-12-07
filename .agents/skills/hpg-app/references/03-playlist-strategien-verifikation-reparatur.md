# 03 — Playlist-Strategien, Kettenwahl, Audioverifikation, Reparatur & Sets

## 1. Playlist-Laengenwunsch & Exportrotation (`hpg_core/playlist_selection.py`)

Laeuft **vor** der gewaehlten Sortierstrategie und aendert weder Scoring noch Paar-Gates:
- `validate_playlist_length(value)`: `None` oder `0` bedeutet **Alle**; `1..1000` (`MAX_PLAYLIST_LENGTH`) begrenzt die Trackzahl.
- `_eligible_unique(tracks)`: Filtert ungueltige BPM (`<= 0` / nicht endlich) und dedupliziert ueber stabile `track_id` / normalisierten Dateipfad.
- **Exportrotation (`HISTORY_VERSION = 1`):** Tracks mit laenger zurueckliegendem erfolgreichem Export (`last_exported`) erhalten hoeheres Auswahlgewicht (ohne Zuruecklegen). Eine mit `last_set` identische Trackmenge wird vermieden, sobald eine andere Teilmenge moeglich ist (`SelectionReport.avoided_previous_set`).
- **Atomare Historie:** Exporthistorie wird unter `file_lock` **ausschliesslich** aktualisiert, wenn `ExportReport.status == "success"`. Bei Hoertest-Ranking-Refresh behaelt `retain_membership` exakt die aktuelle Trackmitgliedschaft mit aktualisierten Track-Objekten bei.
- **Übergangsrotation:** Nach erfolgreicher Playlist-Publikation zählt `record_generated_transitions` die geplanten gerichteten Paare je Genre und speichert die letzte Reihenfolge atomar. Die Suche bevorzugt weniger bekannte Paare, bei Gleichstand weniger aufeinanderfolgende bekannte Paare, und vermeidet bei einer gültigen Alternative die letzte Reihenfolge.

---

## 2. Die 8 Strategien & Camelot-Vertrag (`hpg_core/playlist.py`, `playlist_strategies.py`)

### Kanonische Strategien (`playlist.STRATEGIES`)
| Strategie | Zielrichtung & Algorithmik |
|---|---|
| `Harmonic Flow` | Harmonische Verbindungen + spielbare Kandidatenkette (bis 6 Tracks exakte Vollpermutation; darueber Lookahead-Suche mit `LOOKAHEAD_TOP_K = 8`). |
| `Warm-Up` | Steigender Tempo-/Energieaufbau. |
| `Cool-Down` | Kontrolliert fallendes Tempo-/Energieniveau. |
| `Peak-Time` | Dramaturgischer Bogen mit einstellbarer Peak-Position. |
| `Energy Wave` | Wellenfoermiger Energieverlauf (`ENERGY_WAVE_FENSTER`). |
| `Genre Flow` | Kohaerente Genregruppen und kompatible Bruecken-Tracks. |
| `Consistent` | Minimale Tempo- und Energiespruenge ueber das Set. |
| `Context Flow` | Kombinierter Zielverlauf aus Energieziel, Richtung und Genrekontext. |

`STRATEGY_ALIASES` bildet Altnamen ab (`Harmonic Flow Enhanced` -> `Harmonic Flow`, `Peak-Time Enhanced` -> `Peak-Time`, `Emotional Journey` -> `Context Flow`). `SUPPORTED_STRATEGY_PARAMETERS` bestimmt exakt, welche Advanced-Parameter eine Strategie konsumiert (`apply_strategy_support` graut ungenutzte UI-Felder aus).

### `scoring_context` — Die eiserne HPG-001-Invariante
`resolve_scoring_context(mode, advanced_params)` friert genau die Parameter (inkl. Genre-Toleranzen und aktiven `candidate_preferences`) ein, die die Strategie nutzt. **Sortierung, Kettenwahl, `calculate_playlist_quality`, GUI-Tabelle, Uebergangskarten, Camelot-Rad, Timeline, Renderreserve und Reparatur MUESSEN denselben `scoring_context` verwenden.**

### Camelot-Punktetabelle (`models.camelot_relation_score` & `_calculate_compatibility_inner`)
1. **Vorgelagertes BPM-Gate:** `effective_bpm_diff(bpm_a, bpm_b)` misst **immer im Temporaum von Track A** (`|b1-b2|` direct, `|b1-b2*2|` half, `|b1-b2/2|` double; niemals gespiegelt!). Liegt `diff > bpm_tolerance`, ist der Score sofort **`0`**.
2. **Camelot-Rangordnung (erster Treffer gewinnt):**
   - Ungueltiger/fehlender Camelot-Code: `10`
   - Gleiche Tonart (`8A -> 8A`): `100`
   - Relativ Moll -> Dur (`8A -> 8B`, Energy Boost): `90`
   - Relativ Dur -> Moll (`8B -> 8A`, Energy Drop): `85`
   - Quintschritt `+-1` gleicher Modus (`8A -> 7A/9A`): **`80` (FEST — niemals mit `loose_factor` skalieren!)**
   - `+2` gleicher Modus: `75 * loose_factor`
   - `+4` gleicher Modus (nur `allow_experimental`): `70 * loose_factor`
   - `+7` gleicher Modus (nur `allow_experimental`): `65 * loose_factor`
   - Diagonal `+-1` Moduswechsel: `60 * loose_factor`
   - Rest: `max(5, 15 - strictness)`
   - `loose_factor = max(0.4, min(1.0, 1.0 - (strictness - 7) * 0.08))` (Obergrenze `1.0`, damit `+2/+4` niemals den sicheren `+-1`-Schritt `80` ueberholen!).
   - Bei `half`/`double` wird das Ergebnis mit `BPM_HALF_DOUBLE_PENALTY = 0.85` multipliziert.

---

## 3. Kandidatenkette & `PlaylistGenerationResult` (`candidate_path.py`, `playlist_results.py`)

Ein Track B in der Mitte einer Playlist `A -> B -> C` braucht `mix_in_B` aus `(A->B)` **vor** `mix_out_B` aus `(B->C)` unter Einhaltung der Blenden- und Mindestphrasengrenzen (`_candidate_link_consistent`).
- `_select_snapshot_path` loest per dynamischer Programmierung (V6-DP) die global konsistente Kandidatenkette ueber alle Nachbargrenzen; ein lokal zweitbester Kandidat gewinnt, wenn nur er den Folgeuebergang ermoeglicht.
- `_refine_order_with_chain` erlaubt Rueckwirkung der realen Kettenqualitaet auf die Track-Reihenfolge.
- Reicht fuer eine Nachbarkante kein Kandidat aus, bleibt die Grenze **ehrlich ungeplant** (`plan = None`, `rejection_reasons` bleiben bis in die GUI sichtbar — kein stiller Phantasie-Fallback!).
- **Unveraenderlicher Snapshot (`PlaylistGenerationResult`):**
  - Enthaelt `run_id`, `occurrences` (`TrackOccurrence(run_id, ordinal, track)` — trennt doppelte Vorkommen desselben Tracks sauber bei Reorder/Auswahl!), `boundaries` (`BoundaryResult`), `recommendations` (`ImmutableRecommendationSnapshot` inkl. `TransitionPlan`), `metrics`, `quality_metrics`, `scoring_context` und `candidate_choice_snapshot`.
  - Ursprüngliche `Track.mix_in_point` / `Track.mix_out_point` auf dem gecachten Track-Objekt werden **niemals** durch Paar-Entscheidungen mutiert!

---

## 4. Audioverifizierte Set-Suche, Reparatur & Portable `.hpgset`

### Audioverifikation (`hpg_core/verified_playlist.py`)
Aktiviert ueber Checkbox `Nur audiogeprüfte Übergänge (alle Strategien)` oder das Preset `Techno + Progressive House: 15, 30 und 100 Titel`:
- Sucht cue-konsistente Ketten (`MAX_SEARCH_STATES = 5000`, `MAX_SEARCH_SECONDS = 90.0`, `MAX_TOTAL_SEARCH_SECONDS = 300.0`).
- Prueft `_latest_usable_exit` pro Track vorab und verifiziert jeden geplanten Uebergang real durch Rendern im isolierten Subprozess (`_render_session`, 60 s Einzellimit): `_renders_audibly` verlangt fehlerfreien `TransitionClipSpec.from_plan`-Render (inkl. 6-ms-`BeatSyncError`-Pruefung!), endliche Samples und Spitzenpegel in `(0.01, 1.0001]`.
- Kandidatenwahl und Reorder prüfen die gewünschte Änderung im Hintergrund mit `verify_fixed_result_audio`. Erst ein erfolgreiches, aktuelles Worker-Ergebnis darf das Resultat und die Wahl übernehmen. Bei Fehler, Abbruch oder einem veralteten Ergebnis gilt der bisherige Stand weiter.
- Bei unvollstaendiger Kette zaehlt die Fehlermeldung den geprueften Starttitel ehrlich mit (`Längste Kette: 1` statt `0`, wenn zwei Starttitel existieren, aber kein Uebergang traegt).

### On-Demand Uebergangsreparatur (`hpg_core/ui/transition_repair.py`, `verified_playlist.propose_transition_repair`)
Fuer schwache oder ungeplante Grenzen (`weak_transition_count`, Schwelle `MIN_PASSEND_PERCENT` aus `theme.py`) bietet die GUI drei gezielte Reparaturaktionen unter Beibehaltung des eingefrorenen `scoring_context` und bisheriger `choices`:
1. `"insert"` — *Passenden Track einfuegen* (sucht Bruecken-Track aus `analyzed_raw_tracks` ausserhalb des aktuellen Sets).
2. `"reorder"` — *Ab hier neu sortieren* (haelt Praefix bis `index` fest, sortiert Suffix neu).
3. `"replace"` — *Ab hier neu sortieren und Titel austauschen* (Suffix + ungenutzte Bibliotheks-Tracks).
`TransitionRepairDialog` zeigt hinzugefuegte/entfernte Titel vorab schreibgeschuetzt und uebernimmt erst bei Klick auf `Übernehmen` (kooperativer Abbruch ueber `requestInterruption()`).

### Portable Sets (`.hpgset` — `hpg_core/saved_set.py`)
- `save_result(path, result)` / `load_result(path)` serialisiert `version: 1`, alle `tracks` (`track_to_dict`) und den kompletten eingefrorenen Objektgraphen (`PlaylistGenerationResult`, `TrackOccurrence`, `TransitionPlan`, `CandidateSnapshot` usw.) mit `allow_nan=False` und atomarem `NamedTemporaryFile` + `os.replace`.
- Beim Laden (`Ctrl+O`) prueft `load_result`, dass `len(result.recommendations) == len(result.tracks) - 1`, publiziert das Set atomar und wechselt ins Panel `Übergänge`.

---

## 5. Optionale lokale LLM-Schicht (`ai_engine.py`, `ai_launcher.py`, `lmstudio_runtime.py`)

- Standardmaessig beim GUI-Start **deaktiviert**. Voreinstellung in `config.py`: `AI_PROVIDER = "LM Studio"`, `AI_MODEL = "granite-4.0-h-tiny"`, `AI_MAX_TOKENS = 400`, `AI_TIMEOUT = 120.0`.
- `ai_launcher` erkennt laufende lokale `LM Studio`- (`localhost:1234`) und `Ollama`-Server (`localhost:11434`) und fuellt das Modell-Dropdown nur mit real vorhandenen Modellen.
- **Strikter Datenvertrag:** Das LLM erhaelt Text-Merkmale (kein Audio!), antwortet im strikten JSON-Schema (`sub_genre`, `moods`, `description`, advisory `mix_in_time`/`mix_out_time`) und wird nur bei exakter Provider-/Modell-/Prompt-/Schema-Provenienz gecacht. Es fliesst **niemals** in `PairCandidate.score`, `TransitionMetrics.overall_score` (`ai_bonus = 0.0`) oder die Sortierung ein.

---

## 6. Fehler-, Luecken- & Reparatur-Checkliste (Bereich 03)

Pruefe diesen Bereich bei Audits und Bugfixes gezielt auf folgende Defekte:
- [ ] **`scoring_context`-Luecke (HPG-001):** Fehlt `scoring_context` in irgendeinem Aufrufer (`calculate_playlist_quality`, Reorder, Uebergangsreparatur, Renderreserve, Camelot-Rad), sodass Anzeige und Optimierung auseinanderlaufen?
- [ ] **Ketten-Inkonsistenz (`A -> B -> C`):** Mutiert ein Codepfad `Track.mix_in_point`/`mix_out_point` direkt am Track-Objekt, oder waehlt er fuer `(A->B)` einen `t_in`, der `>= t_out` von `(B->C)` liegt?
- [ ] **Dubletten-/Reorder-Verwechslung:** Sucht ein Konsument ueber `track_id` statt `TrackOccurrence.occurrence_id`?
- [ ] **Exporthistorie zu frueh geschrieben:** Aktualisiert ein Pfad `playlist_export_history.json` schon bei `partial` oder `failed` statt ausschliesslich bei `ExportReport.status == "success"`?
- [ ] **`.hpgset`-Serialisierungsluecke:** Wurde ein neues Feld auf `PlaylistGenerationResult` / `TransitionPlan` ergaenzt, ohne `saved_set.py` (`save_result` / `load_result`) und `allow_nan=False` mitzuziehen?
- [ ] **LLM-Kontamination:** Fliesst irgendein KI-Feld (`moods`, `sub_genre`, advisory `mix_in_time`) heimlich in `overall_score` oder die Sortierung ein?
- [ ] **Reparatur-Pflicht:** Gezielt `tests/test_playlist_selection.py`, `tests/test_verified_playlist.py`, `tests/test_transition_repair.py` und `tests/test_compatibility.py` pruefen!
