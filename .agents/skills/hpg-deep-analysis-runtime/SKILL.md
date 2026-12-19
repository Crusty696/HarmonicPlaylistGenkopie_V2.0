---
name: hpg-deep-analysis-runtime
description: Plant und prüft HPG-Modellinferenz über DirectML und CPU samt Prozessgrenzen, Abbruch, Speicher, Datenabdeckung und gemeinsamem Vertrag beider Analysepfade.
---

# HPG Inferenzlaufzeit

Lies `hpg-orientation`, `hpg-parallel-performance` und den belegten
Artefaktvertrag aus `hpg-deep-analysis-artifacts`.
Ohne vollständigen Input-/Outputvertrag nur Forschung, keine Produktanbindung.

## Umgebung und Provider

Bestandsversionen und Paketkonflikte zuerst aus venv312 und Requirements lesen.
Paketmatrix der Spezifikation ist eine zu prüfende Ausgangsangabe.
Für Experimente eine separate Python-3.12-Umgebung und festen Paketstand vorsehen.
Produkt-venv und Requirements nicht nebenbei aktualisieren. Installation/Inferenz
müssen zum aktuellen Auftrag gehören; reine Vorbereitung führt sie nicht aus.

Prüfe DirectML anhand der zur installierten Runtime passenden Primärdokumentation.
Erfasse Sessionoptionen, Provideroptionen, tatsächlich verwendete Provider und
CPU-Fallback. Provider-Verfügbarkeit allein beweist keine GPU-Ausführung.
CPU- und DirectML-Läufe getrennt mit gleichen Eingaben messen; Toleranzen vorab
aus dem numerischen Vertrag ableiten. Für andere Formate deren tatsächliche Runtime
verwenden; TensorFlow nicht ohne Laufnachweis als DirectML-fähig bezeichnen.
Keine CUDA-/NVIDIA-Abhängigkeit einführen.

## Prozess- und Datenvertrag

Vor Eingriff in den Pool Initializer, Spawn-Verhalten, Abbruch und Shutdown lesen.
Sessions/Native-Handles nicht pro Track neu laden oder zwischen Prozessen teilen,
ohne den Lebenszyklus explizit festzulegen. Keine unbegrenzte Sessionvermehrung pro Worker.
RAM/VRAM-Budget, Parallelitätsgrenze, Batching, Timeout, Cancel und Teardown definieren.
Native ABI-Probes isolieren; kein Qt-Hauptthread-Block.

Für jedes Ergebnis Modellhash, Vorverarbeitungsversion, Quelle, Provider,
Zeitursprung, Zeitraster, Coverage, Fehlerstatus und Unsicherheit definieren.
Head/Tail-Lücken nicht interpolieren oder als gemessen darstellen.
Stems und Hör-Audio nur flüchtig im Speicher; keine Originalaudio-Kopien.
Fehlendes Modell/Provider, Timeout, NaN, ungültige Dimensionen und unvollständige
Abdeckung müssen diagnostizierbar bleiben und den bestehenden DSP-Fallback erhalten.

## Produktintegration erst als geprüfte Scheibe

Fast-Path und Vollpfad auf denselben Ergebnisvertrag abbilden.
Mit `hpg-analyse` Einhängestellen, mit `hpg-cache` Sentinels/Pflichtfelder/
Serialisierung/Invalidierung abstimmen. Kein vorgezogener Cache-Bump.
Modellwerte überschreiben verifizierte Referenzen nicht anhand maximaler Confidence.
Arbitration separat festlegen und testen. Synchronsperren unverändert lassen.

Nachweise getrennt liefern: Sessionaufbau, echte Inferenz, Fehlerfallback,
Cancel/Timeout, Ressourcennutzung, beide Analysepfade, Cache-Roundtrip.
Ein erfolgreicher Nulltensor-Smoke-Test beweist keine Audioqualität.



## Nativer Phrasenpfad: entfernt (19.12.2026)
Der Aufruf der Rekordbox-EXE fuer Phrasen und Beats ist ausgebaut, damit HPG
nicht von einer Rekordbox-Version abhaengt. Nicht wieder einfuehren.
`native_phrase_adapter.py` und `native_track_beats.py` validieren nur noch alte
Snapshots. Phrasen kommen aus importiertem PSSI oder der eigenen Audioanalyse.
Modelle liefert `model_store.py` als hash-gepruefte Kopie.
