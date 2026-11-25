# Strategie-Abnahme mit Originaltracks, 15.11.2026

## Neun zuvor rote Tests

Reproduziert: 9 fehlgeschlagen, 211 bestanden, 1 langsamer Fall abgewählt.
Die Fehler betrafen veraltete Testdaten nach Einführung der verpflichtenden
Kettenprüfung und des .hpgset-Exports:

- Fünf Lifecycle-Fälle hatten Result-Doppel ohne `recommendations`.
- Ein Auswahlfall lieferte nackte Track-Objekte ohne planbare Mixkandidaten.
- Zwei Reorder-Rollback-Fälle versuchten schon vor der eigentlichen
  Fehler-Injektion, ungeplante Übergänge zu veröffentlichen.
- Ein Exportfall bot nur `mode`, obwohl der neue Set-Export einen vollständigen
  Result benötigt.

Korrektur: Lifecycle-Doppel erfüllen den geprüften Kantenvertrag; Auswahl und
Rollback nutzen die bestehenden Track-Factories mit planbaren Kandidaten.
Der Exportfall erzeugt einen echten GenerationResult und prüft zusätzlich,
dass die .hpgset-Datei geschrieben wird. Keine Produktionsprüfung wurde
gelockert. Ergebnis: alle 220 ausgewählten Worker-/GUI-Tests bestanden.

Zusätzlich bestanden 481 Fälle für Strategie-Ergebnisse, Auswahl, Live-Anzeige,
Qt-Verkabelung und die neue Neusortieraktion. Somit 701 gezielte Tests grün;
kein vollständiger Testlauf des gesamten Repositories behauptet.

## Tatsächliche Originalaudio-Läufe

Werkzeug: tools/check_real_strategy_live.py. Vollständige JSON-Evidenz und die
acht erzeugten .hpgset-Dateien liegen in
validation/live-strategies-2026-11-15/.

Vier vorhandene MP3-Dateien wurden anhand aktueller Cache-Quellschlüssel und
einer kleinen planbaren Kohorte ausgewählt. Auswahlvorbereitung: 79,828 s;
darunter 240 gerichtete Paarprüfungen. Diese Vorbereitung zählt nicht zu den
unten angegebenen Laufzeiten einzelner Strategien.

Originaltracks: Ad Brown / Ben Coda – Rinse & Repeat (Magitman Remix),
Avrosse – Disco Shit (Avrosse's 2013 Remake), Glitter – Forget (Original Mix),
Lish – Alpha Groove (Original Mix). Exakte Pfade, Dateigrößen, mtime_ns und
SHA256 stehen in cohort.json.

Jede Strategie lief über den echten PlaylistGenerationWorker mit
verify_audio=True. Keine simulierten Scores, keine ersetzten Renderer. Pro
Result wurden drei Übergänge tatsächlich gerendert und technisch geprüft.

| Strategie | Sekunden | Geplante und gerenderte Übergänge | Ergebnis |
| --- | ---: | ---: | --- |
| Harmonic Flow | 13,875 | 3 | bestanden |
| Warm-Up | 9,532 | 3 | bestanden |
| Cool-Down | 9,594 | 3 | bestanden |
| Peak-Time | 7,906 | 3 | bestanden |
| Energy Wave | 7,109 | 3 | bestanden |
| Genre Flow | 6,875 | 3 | bestanden |
| Consistent | 7,422 | 3 | bestanden |
| Context Flow | 8,922 | 3 | bestanden |

SHA256, Größe und mtime der vier Quelldateien blieben unverändert. Alle acht
Result-Dateien enthalten die tatsächlich erzeugten Übergangspläne.

Aussagegrenze: kleine, gezielt planbare Vier-Track-Kohorte; kein Beleg für jede
beliebige Bibliothek oder für musikalische Qualität. Kein menschlicher Hörtest.

## Warum der Bibliothekslauf lange dauerte

Der echte Lauf von 15:12:12 bis zum Abbruch um 16:01:56 erledigte 110 von 1.400
Dateien: 70 Cache-Treffer und 40 neue Analysen. Die ersten 58 Cache-Treffer
waren bis 15:12:23 erledigt. Die lange Wartezeit lag danach in der noch
unvollständigen Bibliotheksanalyse, nicht im bloßen Anzeigen der Playlist.

Neue Analysen enthalten standardmäßig die optionalen Stems und Embeddings.
Der Modell-Broker bearbeitet Verbindungen in einer seriellen Schleife, während
CPU-Analyseworker parallel laufen. Ein höherer Workerwert löst diesen Engpass
nicht automatisch. Die vorhandene automatische Stem-Laufzeitpolitik erlaubt
je nach Trackdauer 240 bis 900 Sekunden; diese Grenze ist kein gemessener
Zeitverbrauch jedes Tracks. Eine genaue Profilierung jedes einzelnen
Analysemoduls wurde hier nicht durchgeführt.

Neue Menüaktion: „Geladene Playlist neu sortieren“, Ctrl+R. Sie verwendet die
bereits geladenen Trackanalysen und den aktuell gewählten Strategiekontext,
ohne Ordnerscan und Trackinferenz. Bei vorhandener Playlist bleibt die
Mitgliedschaft erhalten. Für neue Tracks bleibt der normale Bibliothekslauf
zuständig. Falls Audioprüfung aktiviert ist, werden beim Neusortieren weiterhin
Übergangsclips gerendert.

## Native App-Prüfung

Aktuelle App mit main.py über venv312/Scripts/pythonw.exe gestartet. Das echte
Peak-Time.hpgset wurde im normalen Öffnen-Dialog geladen; die App zeigte vier
Titel und drei geplante Übergänge.

Nach Wiederherstellung des minimierten Fensters durch den Nutzer wurde die
Option „Nur audiogeprüfte Übergänge“ eingeschaltet und per Ctrl+R die echte
Peak-Time-Neusortierung gestartet. Screenshot und Accessibility-Zustand zeigten
die vorläufige Vier-Track-Reihenfolge, danach beim gerenderten Kettenaufbau
„Vorläufige Playlist: 2 von 4 Titeln“ mit Alpha Groove und Forget. Anschließend
erschien „Fertig — 4 Titel, Qualität 78%“ mit allen vier echten Tracks in der
normalen Ergebnistabelle. Die native Live-Anzeige ist damit beobachtet und
bestätigt. Keine Bibliotheksanalyse wurde für diesen Ctrl+R-Lauf gestartet.
Die App bleibt mit dem fertigen Ergebnis geöffnet.
