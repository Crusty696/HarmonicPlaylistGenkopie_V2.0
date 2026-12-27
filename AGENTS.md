# Harmonic Playlist Generator – Projektregeln

**TEAM-STANDARD** (Davids Anweisung 2026-12-09, hoechste Prioritaet): Wann immer moeglich arbeitet das GESAMTE Team (Claude, Codex, AGY und passende Subagenten/Skills), nicht nur ein Agent. Arbeit wird nach Dateien getrennt aufgeteilt, jeder Agent prueft die Arbeit eines anderen (Gegenpruefung). Der Lead startet das Team von sich aus, ohne dass David es jedes Mal sagt. Ausnahmen nur: triviale Einzelaenderung, oder Worker-Agent (startet keine weiteren Agenten). Grenzen bleiben: kein Push, Merge oder Loeschen ohne Davids OK; ComfyUI hat Vorrang (schwere Laeufe mit niedriger Prioritaet, einzeln).

Diese Regeln gelten für dieses Repository und seine Unterordner. Der aktuelle Nutzerauftrag bestimmt den Arbeitsumfang.

## Einstieg

- [README](README.md) für Bedienung und Start lesen. [Projektwissen](docs/PROJECT_KNOWLEDGE.md) enthält dauerhafte Nutzerverträge und verweist auf Architekturdokumentation und Prüfnachweise.
- Implementierung im aktuellen Code prüfen. Historische Berichte als datierte Belege lesen. Alte Arbeitsaufträge nur auf erneuten Auftrag fortsetzen.
- Bei Fachänderungen den passenden HPG-Skill unter `.agents/skills/` heranziehen, sofern die Sitzung ihn bereitstellt.

## Zuständigkeiten im Code

David hat Python für das gesamte HPG-Projekt auch für künftige Sitzungen ausdrücklich freigegeben (17.12.2026). Das gilt für bestehende und neue Projektmodule, Werkzeuge und Tests.

| Bereich | Einstieg |
| --- | --- |
| Oberfläche und Worker | `main.py`, `hpg_core/app_workers.py`, `hpg_core/ui/` |
| Audioanalyse, Parallelisierung und Cache | `hpg_core/analysis.py`, `hpg_core/parallel_analyzer.py`, `hpg_core/caching.py` |
| Rekordbox und native Analyse | `hpg_core/rekordbox_importer.py`, `hpg_core/ai_models/` |
| Paarbewertung, Mixpunkte und Playlist | `hpg_core/dj_brain.py`, `hpg_core/pair_candidates.py`, `hpg_core/playlist.py`, `hpg_core/playlist_strategies.py` |
| Hörprobe und Export | `hpg_core/transition_renderer.py`, `hpg_core/exporters/` |

## Projektverträge

- HPG bereitet DJ-Sets vor. Playlist, Oberfläche, Hörprobe und Export verwenden die im Playlist-Ergebnis festgehaltenen Übergangspläne. Qt-Oberflächenänderungen im Hauptthread ausführen.
- Die App muss vollständig ohne Rekordbox arbeiten (David, 27.12.2026). Rekordbox-Daten dienen nur zur Unterstützung oder zum Vergleich, nie als Voraussetzung. Einen Titel nie nur wegen fehlender Rekordbox-Daten sperren und David nie auffordern, Titel in Rekordbox zu analysieren.
- Paarbewertungen verwenden lokale Messfenster. Globale Trackwerte dürfen fehlende lokale Pflichtmessungen nicht ersetzen. Unbekannte Vocals allein dürfen kein Paar sperren. Mixpunkte individuell aus Trackstruktur und musikalischen Merkmalen bestimmen.
- Originalmusik ausschließlich am Quellort lesen und abspielen. Originale nicht kopieren, verschieben, umbenennen, löschen oder in Git aufnehmen. Hörbewertungen, Produktivdatenbanken, Cache-, Lock- und Coverage-Dateien schützen. Tests mit isoliertem Zustand ausführen.
- Vorhandene Änderungen und Benutzerartefakte bewahren. `Claude-Autopilot-v5/`, `Claude-Autopilot-v6/` und `Claude-Autopilot-v6.zip` nicht ändern, verschieben oder stagen.

## Prüfung

- Projektinterpreter `venv312\Scripts\python.exe` verwenden. App-Version und Python-Mindestversion stehen in `hpg_core/app_metadata.py`.
- Betroffene Regressionen gezielt prüfen. Der Volllauf läuft auf GitHub (`.github/workflows/tests.yml`, bei jedem Push auf `main`); Stand per `gh run list --workflow tests.yml --limit 3` lesen, bei Rot `gh run view <id> --log-failed`. Lokal `venv312\Scripts\python.exe -m pytest tests/ --tb=short -q` nur, wenn das CI ohne klare Ursache rot ist oder David es verlangt, dann mit niedriger Priorität und `-n 4`. `pytest.ini` bestimmt Parallelisierung und Coverage. Reine Markdown-Änderungen anhand Inhalt, Links und Git-Diff prüfen.
- Bei Änderungen an Audioanalyse, Cache, Playlist oder Übergängen die betroffenen Wege am aktuellen Code auch mit Davids lokaler Originalmusik prüfen. Synthetische Tests allein reichen nicht zur Abnahme. Originale nur am Quellort lesen, Testzustand isolieren. Falls der Zugriff fehlt, die fehlende Originalprüfung ausdrücklich melden.
- Bei nativen Analyseänderungen frische Analyse und Cache-Wiederverwendung getrennt prüfen. Automatisierte Tests, vollständigen App-Lauf mit Originaltracks, musikalische Bewertung sowie Build und Start der EXE separat belegen.

## GitHub-Abgleich

- Mit `git fetch origin` den Remote-Stand aktualisieren. Den lokalen Branch mit seinem Upstream vergleichen. Für einen Vergleich mit dem GitHub-Standardbranch dessen Namen am Remote prüfen.
- Commit-Abweichungen und Arbeitsbaum getrennt ausweisen. Ein reiner Standabgleich umfasst keine Veröffentlichung oder Integration.
