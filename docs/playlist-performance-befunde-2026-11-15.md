# Playlist-Erstellung: belegte Ursachen und offene Grenzen

Stand: 15.11.2026. Diese Liste beschreibt den untersuchten Erstellungspfad,
keine behauptete fehlerfreie Gesamtabnahme des Repositories.

## Drei in diesem Lauf geänderte Ursachen

1. **Doppelte Finalisierung bei aktivierter Audioprüfung.**
   `PlaylistGenerationWorker.run` erzeugte zunächst ein vollständiges Result
   einschließlich lokaler Kettenverfeinerung, Empfehlungen und Qualität. Danach
   erzeugte `generate_verified_set` unabhängig davon ein weiteres Result.
   Jetzt liefert derselbe Strategiepfad vor der Audioprüfung nur die Reihenfolge.
   Erst die verifizierte Suche finalisiert das publizierte Ergebnis.
2. **Audio-Decodierung für verworfene lokale Tauschvarianten.**
   `_refine_order_with_chain` bewertete auch hypothetische Kanten mit strenger
   Audiofensterprüfung. Jetzt läuft die lokale Suche im bereits vorhandenen
   vorläufigen Bewertungsmodus. Danach werden sämtliche Kanten der ausgewählten
   Reihenfolge außerhalb dieses Modus streng neu geprüft. Vorläufige und strenge
   Bewertungs-Caches bleiben getrennt. Bei höchstens zwei Tracks gibt es keine
   hypothetische Tauschphase.
3. **Erneute Mixpunktberechnung für bereits festgelegte Übergänge.**
   `_recommendation_snapshot` ließ für DJ-Hinweise die Mixpunkte erneut berechnen
   und überschrieb sie danach mit dem bereits gewählten Kandidaten. Jetzt erhält
   die Hinweisfunktion direkt dessen Punkte. Prüfkandidaten der Audiokettensuche
   benötigen keine DJ-Hinweise; das fertige Result erhält sie weiterhin.

Die Änderungen gelten für den gemeinsamen Backend-Pfad aller acht Strategien.
`main.py`, Theme und QSettings wurden in diesem Lauf nicht verändert. Kein
App-Neustart, keine GUI-Bedienung, kein neues Fenster.

## Bibliotheksumfang

`main.py:on_ai_worker_finished` übergibt im normalen Erstellungslauf bereits die
gesamte analysierte Bibliothek. Die begrenzte Auswahl bleibt im Worker; dessen
Alternativsuche erhält weiterhin die vollständige Bibliothek und darf weitere
Titel daraus verwenden. Vorhandene absichtlich gewählte Bibliotheksfilter und
die Funktion zum Neusortieren einer bestehenden Mitgliedschaft bleiben erhalten.

Die frühere Beschränkung auf die ersten 25 Dateien mit 128 BPM/4A stammte aus
meinem Testskript. Sie war kein belegter Produktionsfilter. Der neue
Backend-Regressionsfall prüft ausdrücklich, dass die volle Bibliothek bis zur
Alternativsuche erhalten bleibt, auch wenn zunächst nur 25 Titel ausgewählt sind.

## Bekannte offene Funktionslücke

Die verifizierte Ersatzsuche bevorzugt die Reihenfolge der Strategie. Beim
Ersetzen oder Umordnen erzwingt sie nicht sämtliche strategieabhängigen
Tempo-/Energiekurven-Invarianten. Die technische Übergangsprüfung allein beweist
deshalb keine exakte musikalische Dramaturgie aller acht Strategien.

## Verifikation und Aussagegrenzen

- 606 gezielte Tests bestanden in 12,89 Sekunden, darunter alle acht Strategien,
  Live-Fortschrittsweitergabe, strenge Kandidatengates, Cachetrennung und die
  neue Finalisierung ohne verworfene Pläne. Bericht:
  `validation/playlist-performance-backend-tests.txt`.
- Der erste Lauf hatte vier Abweichungen: drei Testannahmen zur Anzahl von
  Rankingaufrufen und ein Testersatz ohne das neue optionale Mixpunktargument.
  Die Tests unterscheiden jetzt vorläufige und strenge Rankings und prüfen,
  dass streng exakt die endgültigen Kanten geprüft werden.
- Neue Regressionen verwenden synthetische Tracks und kontrollierte Adapter.
  Sie sind kein Originalaudio-Geschwindigkeitsbeweis.
- Die gesonderte Originalcache-Prüfung verwendet den echten
  `PlaylistGenerationWorker`, alle gültigen quellgebundenen Cacheeinträge,
  Playlist-Länge 25 und echte Audioprüfung. Keine Trackanalyse, kein GUI-Fenster.
  Einzelberichte unter `validation/real-library-application-worker/` sind erst
  nach Ende des jeweiligen Falls belastbar.
- Die laufende App hat die neuen Quelldateien noch nicht geladen. Kein
  Geschwindigkeitsversprechen für diese laufende Instanz.
- Die früheren neun fehlerhaften Worker-/Export-Testfixtures wurden im früheren
  Lauf korrigiert. Sie sind nicht neun hier erneut bestätigte Produktionsbugs.
- Eine vollständige Anzahl aller noch vorhandenen Bugs im gesamten Projekt ist
  unbekannt. Der ältere Auditbericht vom 10.11.2026 gilt für einen früheren
  Quellstand und ersetzt diese Prüfung nicht.
