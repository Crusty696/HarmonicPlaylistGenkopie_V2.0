# Strategie-Funktionsprüfung vom 15.11.2026

## Prüfumfang und Aussagegrenze

Gezielte Prüfung der acht Strategien und ihrer GUI-/Worker-Anbindung.
Kein Vollaudit sämtlicher HPG-Funktionen und kein musikalischer Hörtest.
Geprüfte Pfade: main.py (LibraryPanel, start_analysis, on_ai_worker_finished,
Live-Tabelle, _finish_run, _save_collection_set), hpg_core/app_workers.py
(PlaylistGenerationWorker), playlist.py (Strategiekarte, Parametervertrag,
generate_playlist_result, lokale Verfeinerung), playlist_strategies.py
(alle Sortierverfahren), playlist_selection.py, verified_playlist.py und
ui/result_publication.py (Veröffentlichung).

## Gefundene Einschränkungen und Änderungen

| Funktion | Vorher | Jetzt |
| --- | --- | --- |
| Live-Tabelle | GUI nur bei Harmonic Flow mit Audioprüfung; normale Sortierer ohne Fortschrittsmeldungen | Alle acht Strategien melden tatsächliche vorläufige Entscheidungen und spätere Umstellungen |
| Audioprüfung | GUI reicht Option nur für Harmonic Flow mit fester Länge weiter; Worker überspringt dann die gewählte Strategie und verwendet den Harmonic-Flow-Standard der Alternativsuche | Gewählte Strategie wird zuerst ausgeführt; Audioprüfung ist für alle Strategien und für Länge Alle angeschlossen |
| Übergangsbewertung bei begrenzter Trackauswahl | Compatibility-/Transition-Callbacks nur für Harmonic Flow | Gemeinsame Bewertungsbasis für alle acht Strategien vor deren eigener Sortierung |
| Drei Sets mit 15/30/100 Tracks | Überschreibt Strategie und Scoring-Kontext mit Harmonic Flow | Behält gewählte Strategie und Kontext, aktiviert weiterhin Audioprüfung |
| Drei-Set-Dateinamen | Immer Harmonic Flow; Screenshots ohne Strategiename | Playlist-, Set- und Screenshot-Namen enthalten die gewählte Strategie |

Fortschritt ist keine Animation nach Abschluss: die Verfahren melden die
tatsächlich ausgewählten Tracks. Globale Optimierungen kleiner Pools melden
ihre Reihenfolge erst nach deren Berechnung; schnelle Entscheidungen können
auf dem Bildschirm nahezu gleichzeitig erscheinen. Keine künstliche Wartezeit
wurde eingebaut. Die Bibliotheksanalyse muss weiterhin vor der Auswahl der
Playlist abgeschlossen werden.

Live-Änderungen ersetzen keinen veröffentlichten Result-Zustand. Bei einer
Umstellung werden betroffene vorläufige Zeilen zurückgenommen und neu gefüllt.
Abbruch stellt die vorherige Ergebnisansicht wieder her. Meldungen eines alten
Workers werden ignoriert. Export und Qualitätswerte beziehen sich weiterhin
auf das vollständig veröffentlichte Ergebnis.

## Bewusst unterschiedliche Strategieregler

Dies sind Unterschiede der Sortierziele, keine exklusiven GUI-Grundfunktionen.
Quelle: SUPPORTED_STRATEGY_PARAMETERS in hpg_core/playlist.py.

| Strategie | Sichtbar unterstützte zusätzliche Strategieparameter |
| --- | --- |
| Harmonic Flow | Harmonische Strenge, experimentelle Übergänge |
| Warm-Up | Keine zusätzlichen Regler; BPM aufsteigend, Übergangsziel bei Gleichstand |
| Cool-Down | Keine zusätzlichen Regler; BPM absteigend, Übergangsziel bei Gleichstand |
| Peak-Time | Peak-Position, harmonische Strenge, experimentelle Übergänge |
| Energy Wave | Keine zusätzlichen Regler; eigene Wellenlogik |
| Genre Flow | Genrewechsel, Genregewicht |
| Consistent | Harmonische Strenge, experimentelle Übergänge |
| Context Flow | Energierichtung, Zielenergie, Peak-Position, harmonische Strenge, experimentelle Übergänge, Genrewechsel, Genregewicht |

Harmonic Flow verwendet eine eigene globale beziehungsweise Lookahead-Suche.
Die lokale spätere Verfeinerung erlaubt dort freie Vertauschungen; bei den
anderen Strategien gelten Einschränkungen zum Schutz ihres Sortierziels.
Genre Flow fällt bei deaktiviertem Genrewechsel oder Gewicht null ausdrücklich
auf Harmonic Flow zurück. Diese vorhandenen Strategieeigenschaften wurden
nicht vereinheitlicht.

Übergangsvorschau, Timeline, Qualitätsanzeige und Export teilen bereits den
gemeinsamen Result-Pfad; dort wurde keine Harmonic-Flow-Zugangssperre gefunden.
Diese Aussage ist ein Codebefund, keine separate native Abnahme jedes Exports
und jeder Audiovorschau unter allen acht Strategien.

## Weiter bestehende Grenzen

- Die gemeinsame Alternativsuche prüft Übergangspläne und gegebenenfalls Audio.
  Sie bevorzugt die von der Strategie vorgeschlagene Reihenfolge, erzwingt aber
  beim Ersetzen von Tracks nicht jede Tempo-/Energiekurven-Invariante. Deshalb
  ist eine exakt erhaltene dramaturgische Kurve nach Ersatzsuche nicht bewiesen.
- Eine aktivierte Audioprüfung garantiert keine verfügbare passende Kette.
  Fehlt eine, darf der Lauf fehlschlagen. Fehlerhafte Übergänge werden nicht
  durch die Live-Anzeige gültig.
- Die im Hintergrund laufende ältere App hat die Quellcodeänderungen noch nicht
  geladen. Ein späterer Neustart ist erforderlich.

## Verifikation

- 417 Tests für Live-Fortschritt, Strategien, Context Flow, Generation-Result
  und verifizierte Suche bestanden; davon 66 neue Fortschrittsfälle.
- Danach 32 zusätzliche Qt-GUI-Fälle bestanden: alle acht Strategien, feste
  Länge und Alle, Audioprüfung an/aus, Zeilenwachstum, Rücknahme, Ersatz,
  ignorierte alte Worker-Meldungen und Wiederherstellung nach Abbruch.
- Acht zusätzliche Qt-Fälle bestätigen, dass der Drei-Set-Modus jede gewählte
  Strategie und deren Scoring-Kontext beibehält.
- Die neuen Fälle verwenden synthetische Tracks; Audioprüfungs-Routing und
  GUI-Worker werden teilweise durch kontrollierte Testobjekte ersetzt.
  Kein nativer Originalaudio-Lauf aller acht Strategien durchgeführt.
- Die breitere Worker-/Auswahlprüfung lief bis 243 ausgewählte Fälle, zeigte
  dieselben neun bereits zuvor beobachteten Worker-/Export-Testfehler und
  endete zusätzlich mit der Schutzmeldung:
  `Produktivcache hpg_cache_v183.db wurde waehrend der Tests veraendert`.
  Parallel schrieb die echte, zuvor gestartete Bibliotheksanalyse weiterhin
  neue Ergebnisse. Dieser Lauf wird ausdrücklich nicht als bestanden gewertet.
  Tests setzen einen eigenen Cachepfad; die Schutzmeldung allein beweist nicht,
  welcher Prozess die Änderung verursachte.
