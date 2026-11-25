# Cache-Diagnose vom 15.11.2026

## Befund

Die alten Analysen wurden nicht vollständig gelöscht. Im Benutzerprofil liegen
`hpg_cache_v45.db`, `hpg_cache_v46.db` und `hpg_cache_v183.db` nebeneinander.
Der aktuelle Standardpfad öffnet ausschließlich die Datenbank der Version 183.

Version 46 enthält 640 Analysen aus dem Psy-Trance-Ordner. Bei allen 640 stimmen
Dateigröße, mtime und mtime_ns weiterhin mit den aktuellen Quelldateien überein;
ctime_ns unterscheidet sich. Das beweist keine Inhaltsgleichheit. Keine Hashes
der damaligen Audiodateien sind vorhanden. Der heutige Trackvertrag verlangt
außerdem zehn in diesen Records fehlende Felder: bar_position_status,
embedding_analysis, native_beat_analysis, native_phrase_analysis,
neural_analysis, phrase_unit_candidate, phrase_unit_margin, phrase_unit_score,
phrase_unit_source und stem_analysis. Diese Records wurden nicht künstlich mit
unbelegten aktuellen Analysewerten aufgefüllt.

Die zwölf Quarantänezeilen der Version 183 wurden am 12.11. wegen
`Invalid native reader provenance` abgewiesen. Ein untersuchter Record ist
unter dem heutigen Validator wieder gültig; unter seinem alten Schlüssel und
dem aktuellen Kernschlüssel existieren bereits Cachezeilen. Die damalige
Reader-Kompatibilitätskorrektur ist im Commit 9b35cfdc enthalten. Diese zwölf
Zeilen erklären keine vollständige Wiederholung der Bibliotheksanalyse.

## Wiederkehrender Fehler und Korrektur

Bei der Bestandsaufnahme enthielten 196 gespeicherte Psy-Trance-Analysen
fehlgeschlagene optionale Stems oder Embeddings mit
`service_error:TimeoutError`. `analyze_track` führte nach einem erfolgreichen
Cache-Lookup trotzdem `needs_refresh` und anschließend die Modellinferenz aus.
Der nächste Playlist-Lauf wiederholte fehlgeschlagene Zusatzanalysen erneut.
Die Basisanalyse lag dabei bereits im Cache.

Normale Cache-Wiederverwendung startet jetzt keine optionale Modellinferenz.
Ein gezielter Zusatzmerkmals-Retry benötigt den ausdrücklichen Parameter
`refresh_cached_features=True`. Neue Dateien durchlaufen weiterhin die
bestehende Analyse. Die Prüfung geänderter Quelldateien und Signaturen sowie
die gezielte Behandlung alter Refinerfehler bleiben bestehen. Es gibt keinen
Cache-Versionssprung und keine Änderung der Modellfingerprints durch den Fix.

## Verifikation

- 448 Tests aus test_core_cache_migration.py, test_native_refiner_cache.py,
  test_deep_features.py und test_caching.py bestanden mit venv312, --no-cov und
  -n 0. Neue Regression prüft zwei wiederholte Cache-Ladevorgänge ohne Retry
  sowie den ausdrücklichen Retry als Gegenprobe.
- Drei echte Tracks mit gespeicherten Embedding-Timeouts jeweils zweimal über
  analyze_track geladen: Antinomy / Imagination (Kalki remix), Aqualize / Land
  of 2 Suns (Liquid Soul remix), Astral Projection / Y-Salem (Invisible Reality
  Remix). Alle sechs Ergebnisse hatten analysis_origin=cache. Währenddessen
  waren die Basisanalysepfade, die optionale Modellinferenz und cache_track mit
  Fehlerwächtern versehen; keiner wurde aufgerufen.
- Erster Zugriff einschließlich Rekordbox-Initialisierung: 2,453 Sekunden.
  Weitere Zugriffe: 0,313 bis 0,547 Sekunden.
- Keine App neu gestartet, keine EXE gebaut, keine alten Cache-Datenbanken oder
  Original-Audiodateien verändert. Bereits laufende Prozesse benötigen einen
  Neustart, um die Änderung zu laden.
