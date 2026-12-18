# Psytrance – Blindvergleich mit Dreiergruppen

Der Pilot ist ein separates Werkzeug. Die normale Playlist-Erstellung bleibt unverändert.
Er sucht für die feste Reihenfolge A → B → C gemeinsam zwei spielbare Übergänge.
Jede Hörprobe enthält genau einen Übergang zwischen zwei Tracks. Auf den Vergleich
für A → B folgt der Vergleich für B → C. Aus 20 vollständigen Gruppen entstehen
40 Vergleiche mit jeweils zwei einzeln bewertbaren Dateien.

## Bewerten

In HPG unter **Qualität → Satz öffnen** den Ausgabeordner wählen und
**In der App bewerten** öffnen. Beide Varianten je Vergleich vollständig anhören.
Bei der Tracknote die Auswahl der zwei Titel, bei der Technik den Übergang und
bei der Gesamtnote den Höreindruck der einzelnen Datei bewerten. Gleiche Noten sind möglich.
Eine Favoritenwahl ist optional und hat keinen Einfluss auf die Notenwertung.
Die Reihenfolge der Varianten ist verdeckt. Der Schlüssel bleibt getrennt vom Testsatz.

## Einzelnoten und persönliche Auswahl

Die Auswertung erfasst vollständig bewertete Dateien einzeln in `clip_stats`.
Für vollständige Vergleiche zeigt `pair_stats` jede Dimension separat. Die
zusätzliche Wertung verwendet wie die historische Vorauswahl in
`tools/rate_transitions.py` 25 % Track, 35 % Technik und 40 % Gesamt.
Das ist eine Annahme für den Piloten. Bei Gesamtnote 1 oder 2 scheidet die
betroffene Datei aus der persönlichen Auswahl aus. Sind beide so bewertet,
lautet die Empfehlung `neither`, auch wenn eine Datei mehr Punkte hat.
Fehlende Noten zählen weder als Null noch als Unentschieden.

Bei einem neuen Vergleich mit eigener Arbeitskopie der vorbereiteten Kohorte
kann `compare` zusätzlich `--ratings SATZ --ratings-key SCHLUESSEL` verwenden.
Für ältere Einzelproben ohne Hash der Renderdatei kommt `--legacy-run LAUFORDNER`
hinzu. Darin liegen die Unterordner der Dreiergruppen. Im übergeordneten
Verzeichnis liegen die Kontrollclips und `cohort.json`. Die Rekonstruktion
muss dieselben Prüfsummen wie die gehörten Dateien ergeben. Gemeinsame Noten
alter Doppelproben sind hierfür ungeeignet.

Nur identische Renderdateien mit eindeutigen vollständigen Noten erhalten ein
persönliches Urteil. Widersprüchliche Wiederholungen bleiben unberücksichtigt.
Alle Noten liegen zwischen 1 (schwach) und 5 (sehr gut). Hat jeder verbliebene
Schnitt eines Paars eine Hörnote, entscheidet die gewichtete Hörnote. Sonst
vergleicht HPG alle verbliebenen Schnitte dieses Paars technisch. Eine
unbewertete Variante erhält keinen pauschalen Abschlag.
Die Kette muss spielbar bleiben. Personalisierte Läufe sind von der unabhängigen
Abnahme ausgeschlossen. Sie belegen keine Trefferquote auf unbekannten Paaren.

## Kalibrierung und Gegenprüfung

Mit dem Projektinterpreter im Projektverzeichnis ausführen. Pro Satz
den passenden privaten Renderlauf angeben, den neuesten Satz zuletzt.

```powershell
venv312\Scripts\python.exe -m tools.calibrate_groove --session SATZ1 KEY1 LAUF1 --session SATZ2 KEY2 LAUF2 --output PROFIL.json
```

Das Werkzeug verifiziert die Hördateien, ordnet sie anhand der Prüfsummen
den Renderings zu und misst deren Audiodaten neu. Es speichert Modus und Satz
getrennt. Das Profil enthält private Noten und Prüfsummen und gehört außerhalb
des Hörordners. Der Ausgabepfad muss frei sein. Für einen neuen Vergleich
`compare` mit `--calibration PROFIL.json` aufrufen. Ohne diesen Parameter
liest der Pilot zuerst `calibration-v3.json` und andernfalls
`calibration.json` aus dem Arbeitsordner. Mit `--control SATZ` kann
`tools.calibrate_groove` einen separaten Dreinotensatz mit Kandidatenmanifest,
Pro-EQ-Übergängen und acht Sekunden Vor- und Nachlauf prüfen. Er wird
ausschließlich für die Kontrolle gemessen. Für ihn wird die heutige
Dateiprüfsumme erfasst, eine historische Prüfsumme liegt nicht immer vor.

Version 3 vergleicht je bis zu zwei Takte vor und nach Einstieg, Basswechsel
und Ausstieg. Sie misst Veränderungen der Gesamt-, Bass- und Höhenenergie
sowie der Bassakzente innerhalb eines Schlags. Alle Schnitte eines Titelpaars
haben gemeinsam das Gewicht eines einzigen Paars. Das ältere Modell bleibt
als Vergleich in `previous_grade` erhalten. `preferences` wertet nur Varianten
derselben Richtung im selben Satz gegeneinander aus und zählt gleiche Urteile
getrennt. Ein kleinerer Notenfehler garantiert keine bessere Rangfolge.

Für jede Vorhersage entfallen alle Trainingsbeispiele mit einem der beiden
Trackinhalte (SHA-256 der Quelldateien). Anders codierte Fassungen können
abweichende Prüfsummen haben. Eine Ridge-Regression schätzt Track, Technik
und Gesamt getrennt. Bei der Auswertung vergleicht `mae` die mittlere absolute
Abweichung von der gewichteten Hörnote mit dem jeweiligen Trainingsmittel
und dem auf 1 bis 5 übertragenen technischen Rohwert. `latest` verwendet
ausschließlich frühere Sätze als Training. Die Prognose bleibt diagnostisch.
Eine ungemessene Dimension bekommt keine Ersatznote.

`feature_grades` zeigt technische Teilwerte mit einheitlicher Richtung auf
1 bis 5. Der Bassverlust wird mit demselben exponentiellen Verlauf wie in
der Groove-Messung bewertet. BPM, Sekunden, dB und LUFS bleiben Messgrößen.
Der interne Algorithmus verwendet normierte Faktoren. Für die
Playlist-Schnittstelle wird die Auswahlnote mit (Note − 1) / 4 zurückgerechnet.

## Unabhängige Gruppenabnahme

Die Summe der beiden Gesamtnoten je Variante entscheidet pro Dreiergruppe.
Identische Dateien tragen keine Differenz bei. Gleiche Summen zählen als Gleichstand.
Alte Sätze behalten ihre gemeinsame Note. Das vorgeschlagene Pilotziel sind mindestens
15 Siege bei 20 Gruppen, vollständige Noten und keine zusätzlich verlorene Kette.
Ein positives Ergebnis ist keine automatische Freigabe für andere Genres oder Sets.

## Reproduzieren

Aus dem Projektordner mit einem lesbaren, konsistenten HPG-Cache ohne offenes WAL
und einem neuen privaten Arbeitsordner arbeiten. Die drei Pfade unten sind Beispiele.
Den Rechner nur mit einem Renderlauf gleichzeitig belasten. Unter Windows den
rechenintensiven Prozess mit niedriger Priorität ausführen.

```powershell
$py = ".\venv312\Scripts\python.exe"
$cache = "D:\HPG\Analyse.db"
$work = "D:\HPG\Privat\Versuch01"
$out = "D:\HPG\Hoertest01"
& $py -m tools.groove_pilot prepare --cache $cache --work $work
& $py -m tools.groove_pilot compare --cache $cache --work $work --output $out
& $py -m tools.groove_blind $out "$work\key.json"
```

**prepare** wählt mit festem Seed 20 Gruppen ohne wiederholte Dateipfade aus dem
erreichbaren Psytrance-Bestand. Die Nachbarsuche bevorzugt nahe Tempi bis 2 BPM
Differenz und prüft höchstens 60 Nachbarn pro Mitteltrack. Als Kontrolle dient die
beste gemeinsam spielbare Standardplanung bei fester Reihenfolge ohne persönliche
Kandidatenwahl. Nur im Kontrolllauf erfolgreich gerenderte Gruppen gelangen in
`cohort.json`. Das misst Verbesserungen auf bereits spielbaren Ketten. Es misst
keine zusätzliche Abdeckung der gesamten Bibliothek. Die Arbeitsdateien enthalten
private Quellpfade und dürfen nicht veröffentlicht werden.

**compare** fixiert die bestehende Kontrollkette. Aus der vollständigen Auswahl
zulässiger Pläne prüft der Pilot nach Verfügbarkeit einen geänderten Einstieg,
einen geänderten Ausstieg und eine Kombination mit beiden Änderungen. Er ergänzt
alternative Längen bis zu sechs Schnitten je Übergang. Zusätzlich zur
Mitte prüft es je Blende einen Basswechsel an einer lokalen Strukturgrenze oder
ersatzweise an einem inneren Takt. Für Psytrance bleibt `pro_eq_swap` gesetzt.
Alle Varianten nutzen den strikten Renderer mit 8 Sekunden Vorlauf und 16 Sekunden
Nachlauf. Fehler der Kickprüfung bleiben Ausschlussgründe. Ein solcher Fehler
betrifft alle Basswechsel desselben Schnitts, da die Prüfung vor dem EQ erfolgt.

Die Heuristik verbindet den vorhandenen lokalen Paarwert mit der Bewertung des
gerenderten Audios über das geometrische Mittel. Sie misst Bassakzente um den
Wechsel, Puls, Höhenanteil, Pegellücken und Bassverlust nach der Blende.
Über Vorlauf, Blende und Nachlauf messen gleitende Halbtakte zusätzlich, ob
der Basspuls erhalten bleibt. Die Rhythmusprüfung erfolgt vor dem Pegelausgleich
des Hörsatzes, der einzelne Einbrüche abschwächen kann.

Die Auswahl prüft jede Alternative gegen die Referenz. Sie setzt nacheinander
jeden einzelnen Messwert und den lokalen Paarwert auf den Referenzwert zurück.
Der niedrigste Wert aus Original und diesen Gegenproben muss die Referenz um
mehr als 0,01 je geänderter Einstellung auf der Skala 0 bis 1 übertreffen.
Einstieg, Ausstieg, Dauer und Basswechsel zählen je einmal. Die Toleranz ist eine vorläufige
Pilotannahme. Sie ist keine statistisch belegte Hörschwelle. Im Bericht stehen
der ungekürzte Wert in `raw_grade`, der niedrigste Wert in `robust_grade`,
der um die Toleranz verminderte Wert in `heuristic_grade` und die
Entscheidung in `decision`. Die Auswahlnote `selection_grade` nennt ihre
Grundlage in `selection_basis`. Prognosen heißen `predicted_grade`.
Nur die Referenz und robuste Alternativen gelangen
in die Kettenauswahl. Der bestehende Kettenalgorithmus berücksichtigt auch den
Abstand zwischen Einstieg und Ausstieg in B. Die Wahl ist auf die geprüften
Varianten begrenzt. Die Analyse behauptet keine sichere Erkennung von Melodien.

Pro Gruppe liegen Messwerte, Ablehnungen, beide ausgewählten Pläne und Prüfsummen
in `report.json` im privaten Laufordner. `pilot.hpgset` enthält die ausgewählte
Kette. Das Neuplanen in der normalen App nutzt wieder die Standardlogik.
Alle Übergänge im Hörsatz erhalten dasselbe integrierte Lautheitsziel.
Es liegt bei höchstens −14 LUFS und sinkt für den ganzen Satz so weit,
dass die höchste Sample-Spitze unter 96 % bleibt. Ab sechs Sekunden Länge
gleicht eine geglättete Stereokurve langsame Änderungen um höchstens ±3 dB
aus (Drei-Sekunden-Fenster). Einzelproben ohne Vergleich erhalten nur den
festen Lautheitsabgleich und kurze Randrampen. Es wird keine Trennpause eingefügt.
Die Auswertung prüft Schlüssel und Clip-Hashes. Frühere Bewertungen bleiben getrennt.

## Fachliche Grundlage und Grenzen

[Kim et al. (ISMIR 2020)](https://mir-aidj.github.io/djmix-analysis/) untersuchen
Musikstruktur, Cue-Punkte und Dauer in DJ-Mixen. [Vande Veire und De Bie (2018)](https://doi.org/10.1186/s13636-018-0134-8)
beschreiben das Zusammenspiel von Phrasierung, Schnitt und frequenzabhängiger
Blende für Drum and Bass. Die Gewichtung und die Gegenproben sind eigene
Hypothesen für den Psytrance-Piloten. Eine unveränderte Referenz zählt als
Gleichstand. Bei mehr als fünf identischen Kontrollgruppen sind 15 Siege in
20 Gruppen unmöglich. Die Zahl der Änderungen allein belegt keinen Hörgewinn.
