# 02 — Genres, Phrasenraster, Mixpunkte & Paar-Kandidaten

## 1. Genre-System — Single Source of Truth (`hpg_core/genres.py`, `genre_classifier.py`, `tolerances.py`)

Alle Genre-Tabellen liegen zentral in `hpg_core/genres.py` und werden bereits **beim Modulimport** durch `_validate_genre_tables()` auf Vollstaendigkeit, Symmetrie und Gewichtssummen `== 1.0` geprueft (Fehlschlag wirft sofort `ValueError` / `ImportError`).

### Die 9 kanonischen Genres (`CANONICAL_GENRES`)
1. `Psytrance` (135–150 BPM, Center 142)
2. `Tech House` (124–135 BPM, Center 128)
3. `Progressive`
4. `Melodic Techno`
5. `Techno`
6. `Deep House`
7. `Trance`
8. `Drum & Bass` (160–180 BPM; unter `DNB_MINIMUM_BPM = 160.0` wirkt `DNB_LOW_BPM_PENALTY = 0.5` gegen Halftime-Fehlklassifikation)
9. `Minimal`

### Pflicht-Tabellen bei jeder Genre-Aenderung
Wer ein Genre ergaenzt, umbenennt oder neu abstimmt, muss **alle** gekoppelten Strukturen in `genres.py` konsistent pflegen:
- `CANONICAL_GENRES`
- `GENRE_PROFILES` (Audio-Merkmalsfenster fuer `classify_genre`, Akzeptanz ab `GENRE_CONFIDENCE_THRESHOLD = 0.4`)
- `GENRE_MIX_PROFILES` (Blend-Laengen, bevorzugte Uebergangstechniken, Intro-/Outro-Verhalten)
- `GENRE_COMPATIBILITY` (Paar-Matrix zwischen allen Genres)
- `ID3_GENRE_MAP` (Mapping externer Tag-Strings z. B. aus Beatport/Rekordbox auf `CANONICAL_GENRES`)
- `GENRE_PHRASE_UNITS` (Standard-Phrasenlaenge in **Bars**: typisch `8` oder `16`)
- `_TOLERANCE_DEFAULTS` (8 Track-Gewichte `*_weight` mit Summe `1.0` + 10 Kandidaten-Gewichte `kandidaten_*_weight` mit Summe `1.0`)

`resolve_track_genre(track)` bevorzugt `detected_genre` vor ID3-`genre`, sonst `"Unknown"`.

---

## 2. Phrasenraster & Mixpunkt-Gesetze (`hpg_core/dj_brain.py`, `mix_candidates.py`, `models.py`)

### Musikalische Leitlinie
Ein DJ mixt **nicht** starr Intro auf Outro (das zerstoert Tanzflaechen-Energie). Mix-In liegt dort, wo Track B tragfaehig einsetzt oder sauber ueberblendbar ist; Mix-Out liegt vor dem Ausduennen/Outro von Track A, immer exakt auf dem Phrasenraster.

### Phraseneinheit in Takten (`Bars`, NICHT Beats!)
- Erlaubte Werte (`models.SUPPORTED_PHRASE_UNITS`): **`8`, `16` oder `32` Bars** (`METER = 4` Beats/Bar).
- **`effective_track_phrase_unit(track)` ist die einzige Wahrheit** fuer Einzeltrack-Mixpunkte (`_find_mix_in_point` / `_find_mix_out_point`), Intro-/Outro-Guards, Kandidatenraster und Playlist-Kettenkonsistenz:
  - Gilt aus `track.phrase_unit` **nur**, wenn `phrase_unit_source` in `{"audio_novelty", "configured"}` liegt und der Wert in `{8, 16, 32}` ist.
  - Bei `phrase_unit_source == "genre_prior"`, fehlender Herkunft oder ungueltigem Wert faellt die Logik auf das Genreprofil (`GENRE_PHRASE_UNITS`) zurueck. Ungueltige Einheiten erzeugen **keine** Track-Kandidaten und qualifizieren **keine** manuellen Cues!

### Quantisierung & Track-Invarianten
- **Sentinel-Vertrag:** `MIX_POINT_UNSET = -1.0`. **`0.0` ist ein gueltiger Zeitpunkt** — niemals `if not track.mix_in_point:` schreiben! Immer explizit gegen `< 0` bzw. `MIX_POINT_UNSET` pruefen.
- **Quantisierung (`quantize_to_grid`):** Nutzt `QUANTIZE_TOLERANCE_SEC`, damit eine um wenige Millisekunden gerundete Sektionsgrenze bei `"ceil"`/`"floor"` nicht um eine volle Phrase (z. B. +27 s mitten in den Drop) wegspringt.
- **Mindestabstand im Track:** Aktiver Vertrag verlangt **mindestens 2 Phrasen Abstand** zwischen `mix_in` und `mix_out` (`0 <= mix_in < mix_out <= duration`, geprueft in `analysis._valid_final_mix_pair` und `mix_candidates.passes_track_gates`).

---

## 3. Lokale Mixpunkt-Kandidaten (`hpg_core/mix_candidates.py`)

Innerhalb von `analyze_track` erzeugt `build_track_candidates` pro Seite (`mix_in_candidates`, `mix_out_candidates`) nach Deduplizierung (`CUE_DEDUPE_SEC = 2.0`) **3 bis 8 Kandidaten** (`KANDIDATEN_MIN_JE_SEITE = 3`, `KANDIDATEN_MAX_JE_SEITE = 8`).

- **Quellen (`SCHEMA_PRIORITAET`):** Verifizierte native Phrasen, verifizierte Rekordbox-PSSI-Phrasen, benannte Rekordbox-Cues (mit aktivem Intro-/Outro-Guard!), Energiesprung-Sektionsgrenzen (`ENERGIE_NEUHEIT_MIN = 20`) und Analyzer-Mixpunkte.
- **Lokales Messfenster (`KANDIDATEN_FENSTER_PHRASEN = 1`):** Jeder Kandidat speichert seine individuell im Fenster `+-1` Phrase um `t` gemessenen lokalen Audio-Merkmale (`KANDIDATEN_AUDIO_SR = 22050` fuer Spektral-/Groove-Werte, native Mehrkanal-Messung fuer lokales LUFS):
  - `camelot_lokal`, `lufs_lokal`, `bass_rms_dbfs`, `kick_aktiv` (`<= 160 Hz` > `-35 dBFS` & On-Beat >= `0.40`), `syncopation_lokal`, `percussive_ratio`, `avg_mids_lokal`, `avg_highs_lokal`, `brightness_lokal`, `vocal_prob_lokal`, `energy_trend` (`ENERGIE_TREND_SCHWELLE = 10`), `section_label`, `pssi_mood`.
- **Verbot globaler Ersatzwerte:** Fehlt eine erforderliche lokale Fenstermessung, darf **niemals** stillschweigend der globale Track-Mittelwert unterschoben werden!

---

## 4. Paar-Kandidaten, Harte Gates & 10-Faktoren-Bewertung (`hpg_core/pair_candidates.py`)

Ein Uebergang ist gerichtet (`A -> B != B -> A`). `rank_pair_candidates` kombiniert gültige Out-Kandidaten von A mit In-Kandidaten von B und moeglichen Blend-Laengen (`blend_bars_options`, mindestens `MIN_TRANSITION_BARS = 8`, bei Half/Double max. `PAAR_HALF_DOUBLE_MAX_BARS = 16`, Overlap `<= MAX_TRANSITION_OVERLAP_SECONDS = 64.0 s`).

### Harte Paar-Gates (Fail-Closed)
1. **BPM- & Pitch-Gate:** Effektive BPM-Differenz im Raum von Track A (`effective_bpm_diff`) `<= bpm_tolerance` (App-Standard `PAAR_BPM_MAX = 2.0`) und relativer Pitch-Bedarf `<= PAAR_PITCH_MAX (0.04)`.
2. **Raster-, Coverage- & Regionen-Gate:** Track A benoetigt `outro_covered`, gültiges Phrasenraster auf beiden Seiten, Mix-Out vor dem unbrauchbaren Rest-Outro, volle Blendenlaenge innerhalb bekannter Mix-Regionen und ohne native Taktkonflikte.
3. **10 lokale Pflichtfaktoren in `[0.0, 1.0]`:**
   `rank_pair_candidates` verwirft jede Kombination sofort, wenn einer der **10 lokalen Teilwerte** fehlt (`None`), `NaN`/`inf` ist oder ausserhalb `[0, 1]` liegt:
   - `harmonic` (lokaler Camelot-Score normiert)
   - `bpm` (`exp(-diff / PAAR_BPM_SKALA)`)
   - `energy` (Richtung & lokaler `energy_trend`)
   - `genre` (`GENRE_COMPATIBILITY`)
   - `groove` (lokales Groove-Muster, `SYNCOPATION_DELTA_MAX = 0.3`, `PERCUSSIVE_HOCH = 0.7`, `KICK_KONFLIKT_ABZUG = 0.15`; Mindestgate `PAAR_MIN_LOCAL_GROOVE = 0.50`)
   - `bass` (`BASS_RMS_DELTA_MAX_DB = 7.0`, Subbass/Punch-Nahtstelle)
   - `timbre` (`avg_mids_lokal` & `avg_highs_lokal`, `MIDS_HIGHS_DELTA_MAX = 5.0`)
   - `mood` (lokale Helligkeit + optionaler `PSSI_MOOD_ABZUG = 0.10`)
   - `loudness` (lokales LUFS-Delta, `LUFS_DELTA_MAX_DB = 3.0`)
   - `structure` (`STRUKTUR_LABEL_BONUS = 0.10` z. B. Outro/Down -> Chorus/Drop, Phrasenpassung)
4. **Vocal-Sonderregel (`scoring_primitives.py`):** Sind Vocals auf beiden Seiten bekannt und kollidieren, greift der gemeinsame Vocal-Abzug; **unbekannte Vocals allein duerfen niemals ein Paar sperren!**
5. **Lokales Gesamtscore-Gate:** Kombinationen unter `PAAR_MIN_LOCAL_SCORE = 0.70` scheiden aus.

### Gewichtshierarchie der 10 `kandidaten_*_weight`
1. **Hoertest-Praeferenz (`candidate_preferences.py`):** Existiert fuer das aufgeloeste Genre von Track A ein freigegebenes Fit-Profil aus dem Hoertest, hat dieses **absoluten Vorrang** (die GUI weist in der Statuszeile darauf hin, dass manuelle Regler fuer dieses Genre nicht greifen).
2. **Toleranz-Overrides (`tolerances.write_override_kandidaten`):** Die 5 sichtbaren GUI-Regler (`Groove`, `Bassdruck`, `Klangfarbe`, `Stimmung`, `Lautheit`) schreiben `kandidaten_*_weight` und skalieren die uebrigen 5 Faktoren proportional auf Summe `1.0`.
3. **Startwerte (`genres._TOLERANCE_DEFAULTS`):** `groove .264`, `harmonic .140`, `bpm .106`, `energy .106`, `genre .106`, `bass .070`, `loudness .060`, `structure .060`, `timbre .044`, `mood .044` (klar als Startwerte definiert, keine Ground Truth).

---

## 5. Fehler-, Luecken- & Reparatur-Checkliste (Bereich 02)

Pruefe diesen Bereich bei Audits und Bugfixes gezielt auf folgende Defekte:
- [ ] **`0.0`-Sentinel-Bug:** Steht irgendwo `if not mix_in` oder `mix_in or fallback` statt `mix_in < 0` (`MIX_POINT_UNSET == -1.0`)? (`0.0 s` ist ein gueltiger Zeitpunkt!)
- [ ] **Phrasenraster-Drift:** Nutzt irgendein Helfer `track.phrase_unit` roh (auch bei `phrase_unit_source == "genre_prior"`) statt `effective_track_phrase_unit(track)`? Oder rechnet eine Stelle mit Beats statt **Bars (`8/16/32`)**?
- [ ] **Quantisierungs-Sprung an Sektionsgrenzen:** Fehlt `QUANTIZE_TOLERANCE_SEC` bei `ceil`/`floor`, sodass gerundete Grenzen um eine volle Phrase in den Drop/Breakdown rutschen?
- [ ] **Globale Ersatzwerte in lokalen Kandidaten:** Wird bei fehlendem lokalem Fensterwert (`lufs_lokal`, `avg_mids_lokal`, `bass_rms_dbfs`, `camelot_lokal`) verbotenerweise auf globale Track-Felder zurueckgegriffen, statt den Kandidaten fail-closed abzuweisen?
- [ ] **Vocal-Gate-Verletzung:** Sperrt `vocal_prob_lokal is None` / unbekannter Vocal-Status faelschlich ein Paar (Vertragsbruch!)?
- [ ] **Reparatur-Pflicht:** Bei Genre-/Gewichtsaenderungen `_validate_genre_tables()`, `tests/test_scoring_contract.py` und `tests/test_pair_rejection_diagnostics.py` ausfuehren!
