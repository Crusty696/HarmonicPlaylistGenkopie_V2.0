# Harmonic Playlist Generator (HPG) v3.7.3

Windows-App auf Basis von PyQt6 zur Vorbereitung harmonischer DJ-Sets.
HPG analysiert ausgewählte Musik, bewertet Trackpaarungen und Mixpunkte,
erstellt eine Playlist und macht geplante Übergänge als Vorschau hörbar.
Die Ergebnisse lassen sich als M3U8 oder Rekordbox-XML exportieren.

Neue Playlists enthalten jeden Song einmal, auch bei der Länge „Alle“.
HPG erkennt Kopien am normalisierten Interpreten und Titel oder am identischen
dekodierten Ton. Es bevorzugt die Datei mit der am besten belegten Analyse.
Unterschiedlich benannte Remixe mit eigenem Ton bleiben getrennt. Beim
Umsortieren einer bestehenden Liste bleiben alle Einträge erhalten.

Für den direkten Start unter Windows öffne `HarmonicPlaylistGenerator.exe`
im Projektordner. Der [Start aus dem Projekt](#start-aus-dem-projekt)
verwendet die Python-Umgebung. Beide Startwege nutzen dieselben Benutzerdaten.

## Regeln und Fallen

- Arbeitsregeln: [AGENTS.md](AGENTS.md). Originalmusik nur am Quellort lesen;
  Hörbewertungen, Datenbanken und Caches schützen.
- `build.bat` installiert die Abhängigkeiten aus `requirements.txt` und baut
  die EXE in einem eigenen temporären Ordner. Erst nach erfolgreichem Starttest
  ersetzt es die EXE im Projektordner. `build/` und `dist/` bleiben erhalten.
- Ein Tag `v*.*.*` auf GitHub löst den Release-Workflow aus. Der manuell
  startbare Workflow `auto-merge-all-prs.yml` mergt offene PRs, die seine
  Prüfungen bestehen, und löscht deren Branches.

## Start aus dem Projekt

Voraussetzung: Python 3.12.1+ innerhalb der 3.12-Serie und die vorhandene
Projektumgebung `venv312`. Keine automatische Installation durch diese Anleitung.

```bat
venv312\Scripts\python.exe main.py
```

Alternativ `Start.bat` verwenden. Neue Umgebungen werden mit Python 3.12
angelegt und den Pins in [requirements.txt](requirements.txt) entsprechend
eingerichtet; Installationen benötigen im Agentenauftrag eine ausdrückliche Freigabe.

## Arbeitsablauf

HPG merkt sich die zuletzt verwendeten Filter einschließlich Richtung, BPM und
Drei-Set-Auswahl. Vor der Verwendung des HPG-Projektordners als Musikquelle
erscheint eine Rückfrage.

Unter Windows verwenden EXE, Python und Pythonw gemeinsam `%APPDATA%\HPG`.
Beim ersten Start übernimmt HPG die vorhandenen Playlisthistorien und
Übergangsbewertungen. Die ursprünglichen Dateien bleiben erhalten. Für gleiche
Übergänge zählt der höhere bisherige Zähler. Die jüngste Titelliste bestimmt
die Wiederholungssperre. Die Analysedatenbanken unter `%LOCALAPPDATA%\HPG`
bleiben davon getrennt.

1. Musikordner auswählen; Originaldateien bleiben am Quellort.
2. Analysieren oder passende vorhandene Analysen wiederverwenden. Frische
   Analyse und Cache-Nutzung sind unterschiedliche Abläufe.
3. Strategie und Toleranzen wählen, Playlist erzeugen.
4. Geplante Übergänge, Messdiagnosen und hörbare Vorschauen in der App prüfen.
   Nicht jedes Nachbarpaar besitzt automatisch einen zulässigen Übergang.
5. Playlist und freigegebene Mixpunktdaten exportieren.

### Psytrance-Offbeat (experimentell)

Unter **Filter → Psytrance-Offbeat** den Modus wählen und eine neue Playlist
erzeugen. HPG merkt sich die Einstellung. Zum Kennenlernen eignet sich
**Nur anzeigen**. Nach der Messung öffnet **Befunde** die sortierbare Liste
der untersuchten Dateien mit allen drei Abschnitten, auch für Titel außerhalb
der fertigen Playlist.

| Modus | Wirkung auf neue Playlists |
| --- | --- |
| Aus (Voreinstellung) | Keine zusätzliche Messung oder Einschränkung. |
| Nur anzeigen | Bassmuster der passenden Psytrance-Titel anzeigen. Die Auswahl bleibt unverändert. |
| Nur Offbeat | Nur Psytrance mit eindeutigem Offbeat in allen drei Abschnitten. |
| Offbeat inkl. gemischter Titel | Zusätzlich Titel mit Offbeat und einem weiteren erkannten Muster wie Rolling oder Doppel. |

Beide einschränkenden Modi schließen unklare Befunde aus. Für sie bitte die
drei Techno-Sets ausschalten. Die üblichen BPM-, Raster- und Übergangsprüfungen
gelten weiterhin. Das Umsortieren bestehender Sets erhält ihre Titel.

HPG liest je drei getrennte Abschnitte von 16 Sekunden am Quellort. Der
Modellbereich umfasst auf ganze Werte gerundet 125 bis 151 BPM. Fehlende
Messungen, unsichere Bassimpulse und ungeeignete Raster bleiben unklar.
Ein Befund beschreibt die Messstellen. Er ist kein sicheres Stilurteil
für den gesamten Titel. Der erste Lauf dauert je nach Sammlung länger.
Vollständige Messungen liegen in einer separaten Datei
`hpg_cache_v185.offbeat_v1.db` neben dem Analyse-Cache. Änderungen der
Musikdatei, des Rasters oder des Modells machen den alten Treffer ungültig.

## Analyse und Vorschau

- Tempo, Tonart/Camelot, Energie, Lautheit, Groove, Bass und Klangmerkmale.
- Beat-, Takt- und Phrasenanalyse mit geprüfter Herkunft und Audio-Rasterprüfung,
  unabhängig von der installierten Rekordbox-Version;
  DSP-Merkmalsfenster und optionale Rekordbox-Metadaten ergänzen den Ablauf.
- Lokale Mixpunkt-Kandidaten und gemeinsame Kettenwahl für benachbarte Tracks.
- Ein gemeinsames `PlaylistGenerationResult` mit `TransitionPlan`-Daten für
  Oberfläche, Vorschau und Export.
- Tempoanpassung der Vorschau über das vorhandene Pedalboard; strikte
  Kick-/Beat-Synchronprüfung bleibt erhalten.
- Optionale LLM-Metadaten über LM Studio/Ollama sind standardmäßig deaktiviert.
  Dieser Text-LLM-Pfad hört kein Audio; native Audioanalyse ist davon getrennt.

Technische Freigabe einer nativen Taktposition ist keine unabhängige musikalische
Bestätigung. Interne Scores sind keine Wahrscheinlichkeiten für einen guten Mix.

## Optionale lokale LLM-Metadaten

Die KI-Auswahl ist beim GUI-Start deaktiviert. Die Voreinstellungen in
`hpg_core/config.py` sind LM Studio, `granite-4.0-h-tiny`, maximal 400 Tokens
und 120 Sekunden Timeout (Quellenabgleich 26.10.2026). Diese Einstellungen
beweisen weder einen laufenden Server noch lokale Modellverfügbarkeit.
Providerstart und Antwortverarbeitung stehen in `hpg_core/ai_launcher.py`
und `hpg_core/ai_engine.py`. Der [Datenvertrag](docs/DATA_AND_VALIDATION_CONTRACT.md)
trennt Metadaten von Audioanalyse und musikalischer Qualität.

## Starter und Entwicklungswerkzeuge

| Datei | Zweck |
|---|---|
| `Start.bat` | App aus der Projektumgebung starten |
| `build.bat` | EXE bauen; auch von CI verwendet |
| `build_installer.bat` | Installer aus der vorhandenen EXE bauen; auch von CI verwendet |
| `Start_Hoertest.bat` | optionaler separater Hörtest-Manager |
| `manual_test.bat` | optionaler technischer Einzeltrack-Bericht; aktuellen Quellordner mit `--folder` angeben und Testcache isolieren |

Die beiden Zusatzstarter sind für den normalen App-Start nicht erforderlich.
Der native Hörtest liegt im Fenster **QUALITÄT**: dort Sätze vorbereiten,
vorhandene Sätze und Fortschritt öffnen, in der App bewerten oder optional
**Bewerten im Browser** starten. `Start_Hoertest.bat` bleibt ein optionaler
Konsolen-/Browserweg für vorhandene Sätze. Die native Vorbereitung verwendet
Quellreferenzen und RAM-Wiedergabe; Originalmusik wird nicht in den Hörtestsatz
kopiert. Automatisierte Qt-/Decoderprüfungen sind keine musikalische Abnahme.

## Strategien

8 sorting strategies — kanonische Namen aus `hpg_core/playlist.py::STRATEGIES`:

| Strategie | Zielrichtung |
|---|---|
| Harmonic Flow | harmonische Paarungen und nutzbare Übergangskette |
| Warm-Up | steigendes Tempo |
| Cool-Down | fallendes Tempo |
| Peak-Time | Verlauf mit einstellbarer Peak-Position |
| Energy Wave | wechselnder Energieverlauf |
| Genre Flow | Genregruppen und passende Verbindungen |
| Consistent | geringe Tempo-/Energiesprünge |
| Context Flow | Energieziel, Verlauf und Genrekontext |

Details: [Playlist-Entscheidungen und Mixpunkte](docs/TRACKAUSWAHL-UND-MIXPOINT-FLUSS.md).

Modulzuständigkeiten, kompatible Einstiegspunkte und die überarbeitete
Playlistansicht: [Architektur und Datenfluss](docs/ARCHITEKTUR.md).

## Formate und native Voraussetzungen

Die Dateiauswahl wird durch `SUPPORTED_AUDIO_EXTENSIONS` in `hpg_core/config.py`
festgelegt: WAV/WAVE, AIFF/AIF, MP3, FLAC/FLA, MP4/M4A/AAC, OGG und WMA.
Eine akzeptierte Endung garantiert keinen erfolgreichen Decoder für jede Datei.
Die nativen Rekordbox-Factorys besitzen einen engeren, separat geprüften Vertrag
in `hpg_core/ai_models/native_audio_reader.py`; OGG/WMA gehören nicht zu dieser
Factoryliste. Modell-/DLL-Artefakte müssen zur geprüften lokalen Umgebung passen.

## Quellen finden

| Bereich | Quelle |
|---|---|
| GUI und Worker | `main.py` |
| Analyse und Datenmodell | `hpg_core/analysis.py`, `models.py` |
| Native Modelle, Reader und Prozesse | `hpg_core/ai_models/` |
| Persistenz und Cacheversion | `hpg_core/caching.py` |
| Playlist und Mixpunktbewertung | `playlist.py`, `pair_candidates.py`, `dj_brain.py` in `hpg_core/` |
| Vorschau | `hpg_core/transition_renderer.py`, `preview_stretch.py` |
| Export | `hpg_core/exporters/` |
| Prüfungen und Hilfswerkzeuge | `tests/`, `tools/` |
| Arbeitsregeln und Fachskills | `docs/PROJECT_KNOWLEDGE.md`, `.agents/skills/` |

[Projektwissen](docs/PROJECT_KNOWLEDGE.md) enthält erhaltene Entscheidungen.
[Jüngste fachliche Übergabe](docs/CHAT_UEBERGABE_2026-10-20.md) enthält die offenen
Deep-Sky-/W- und Gesamtplaylist-Fragen. Historische Aufträge nicht automatisch starten.

## Tests und Builds

Der Abschluss-Volltest für entsprechende Produktänderungen lautet:

```bat
venv312\Scripts\python.exe -m pytest tests/ --tb=short -q
```

`pytest.ini` bestimmt Parallelisierung und Coverage; der Standard waehlt
Tests mit Marker `slow` ab. Vorhandene gültige Belege
wiederverwenden; Dokumentationsausnahmen und Schutzregeln stehen in
`docs/PROJECT_KNOWLEDGE.md`.
Testzustände isolieren, Produktivcache und vorhandene Coverage-Dateien erhalten.

`build.bat`, `HPG.spec` und `build_installer.bat` beschreiben die Buildwege.
Ein Build erfolgt erst nach Funktionsnachweisen und im beauftragten Umfang.
Die vorhandene EXE ist durch ihre bloße Existenz nicht diesem Quellstand zugeordnet;
Abnahme benötigt absoluten EXE-Pfad, SHA-256 und ausgeführten EXE-Nachweis.

## Lizenz

[MIT License](LICENSE). Veröffentlichungen und deren zugehörige Belege sind im
[Repository](https://github.com/Crusty696/HarmonicPlaylistGenkopie_V2.0) zu prüfen;
diese lokale Quellenpflege bestätigt keine aktuelle Online-Releaseversion.
