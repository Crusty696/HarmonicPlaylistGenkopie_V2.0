# -*- coding: utf-8 -*-
"""
HPG Manueller Test - Interaktiver DJ-Report
Analysiert beliebige Tracks aus dem beatport-Ordner.

Aufruf:
  python manual_test.py                          # Zeigt Track-Liste + Eingabe
  python manual_test.py <pfad>                   # Analysiert direkt einen Pfad
  python manual_test.py --folder <ordner>        # Anderer Ordner
"""

import sys
import math
import os
import argparse
from pathlib import Path

# UTF-8 Ausgabe fuer Windows erzwingen
if __name__ == "__main__" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))

from hpg_core.config import SUPPORTED_AUDIO_EXTENSIONS  # noqa: E402
from hpg_core.analysis import analyze_track  # noqa: E402

# ── Konfiguration ────────────────────────────────────────────────────────────
DEFAULT_FOLDER = r"D:\beatport_tracks_2025-08"
AUDIO_EXTENSIONS = frozenset(SUPPORTED_AUDIO_EXTENSIONS)

OK = "[OK] "
WARN = "[!]  "
ERR = "[X]  "
SEP = "=" * 65


# ── Hilfsfunktionen ──────────────────────────────────────────────────────────


def list_tracks(folder: str) -> list[Path]:
    """Gibt sortierte Liste aller Audio-Dateien im Ordner zurueck."""
    p = Path(folder)
    if not p.exists():
        print(f"{ERR}Ordner nicht gefunden: {folder}")
        return []
    tracks = sorted(
        [f for f in p.iterdir() if f.suffix.lower() in AUDIO_EXTENSIONS],
        key=lambda x: x.name.lower(),
    )
    return tracks


def print_track_list(tracks: list[Path]) -> None:
    """Gibt nummerierte Track-Liste aus."""
    print(f"\n{SEP}")
    print(f"  VERFUEGBARE TRACKS ({len(tracks)} Dateien)")
    print(SEP)
    for i, t in enumerate(tracks, 1):
        print(f"  {i:3d}. {t.name}")
    print(SEP)


def dj_report(track_path: str) -> bool:
    """Analysiert einen Track und gibt den vollstaendigen DJ-Report aus."""
    print(f"\n{SEP}")
    print("  DJ TEST AGENT - TRACK REPORT")
    print(SEP)
    print(f"  Datei: {Path(track_path).name}")
    print(f"{SEP}\n")

    print("[1] Analysiere Track...")
    track = analyze_track(track_path)
    if not track:
        print(f"  {ERR}Track konnte nicht analysiert werden!")
        return False

    # Basis-Info
    print(f"  Titel   : {track.title or track.fileName}")
    print(f"  Artist  : {track.artist or 'Unbekannt'}")
    print(f"  BPM     : {track.bpm:.2f}")
    print(f"  Key     : {track.keyNote} {track.keyMode} ({track.camelotCode})")
    print(f"  Genre   : {track.genre}")
    print(f"  Energy  : {track.energy:.1f}")
    print(f"  Bass    : {track.bass_intensity:.1f}")
    print(f"  Dauer   : {track.duration:.1f}s ({track.duration / 60:.1f} min)")

    # Phrasing-Grundlagen
    if not isinstance(track.bpm, (int, float)) or not math.isfinite(track.bpm) or track.bpm <= 0:
        print(f"  {ERR}Ungueltiger BPM-Wert ({track.bpm!r}) - Phrasing-Analyse nicht moeglich!")
        return False
    seconds_per_bar = (60.0 / track.bpm) * 4
    phrase_unit = max(1, int(getattr(track, "phrase_unit", 8) or 8))
    raw_anchor = getattr(track, "phrase_anchor", None)
    phrase_anchor = (
        float(raw_anchor)
        if isinstance(raw_anchor, (int, float)) and not isinstance(raw_anchor, bool) and math.isfinite(raw_anchor)
        else None
    )
    seconds_per_phrase = seconds_per_bar * phrase_unit

    print(f"\n[2] Phrasing-Analyse (BPM={track.bpm:.1f})")
    print(f"  Sekunden/Bar    : {seconds_per_bar:.2f}s")
    print(f"  Sekunden/Phrase : {seconds_per_phrase:.2f}s ({phrase_unit} Bars)")
    if phrase_anchor is None:
        print("  Phrasen-Anker   : n/a (unbekannt)")
    else:
        print(f"  Phrasen-Anker   : {phrase_anchor:.2f}s")

    # Mix-Punkte
    mix_in = track.mix_in_point
    mix_out = track.mix_out_point
    print("\n[3] Mix-Punkte")
    print(f"  Mix-In  : {mix_in:.1f}s  ({mix_in / seconds_per_bar:.1f} Bars)")
    print(f"  Mix-Out : {mix_out:.1f}s  ({mix_out / seconds_per_bar:.1f} Bars)")
    print(f"  Overlap : {mix_out - mix_in:.1f}s Platz zum Mixen")

    # Alignment-Checks
    bars_at_mix_in = mix_in / seconds_per_bar
    bars_at_mix_out = mix_out / seconds_per_bar
    outro_bars = (track.duration - mix_out) / seconds_per_bar

    print("\n[4] Phrase-Alignment Check")
    if phrase_anchor is None:
        phrase_deviation = None
        print(f"  Mix-In bei Bar  : {bars_at_mix_in:.1f}  ({phrase_unit}-Bar-Phrase: n/a)")
        print(f"  Phrasen-Abw.    : {WARN}Phrasen-Anker unbekannt (Alignment nicht pruefbar)")
    else:
        phrase_at_mix_in = (mix_in - phrase_anchor) / seconds_per_phrase
        phrase_deviation = (
            abs(phrase_at_mix_in - round(phrase_at_mix_in)) * seconds_per_phrase
        )
        print(
            f"  Mix-In bei Bar  : {bars_at_mix_in:.1f}  "
            f"({phrase_unit}-Bar-Phrase: {phrase_at_mix_in:.2f})"
        )

        # Phrasen-Raster Bewertung
        phrase_status = (
            OK if phrase_deviation < 0.5 else (WARN if phrase_deviation < 2.0 else ERR)
        )
        if phrase_deviation < 0.5:
            phrase_label = f"Exakt auf {phrase_unit}-Bar-Phrasengrenze"
        elif phrase_deviation < 2.0:
            phrase_label = f"Leichte Phrasen-Abweichung ({phrase_deviation:.1f}s)"
        else:
            phrase_label = f"NICHT auf {phrase_unit}-Bar-Phrasengrenze! ({phrase_deviation:.1f}s)"
        print(f"  Phrasen-Abw.    : {phrase_deviation:.1f}s  {phrase_status}{phrase_label}")

    # Outro
    print(f"  Mix-Out bei Bar : {bars_at_mix_out:.1f}")
    outro_status = OK if outro_bars >= 8 else (WARN if outro_bars >= 4 else ERR)
    outro_label = (
        "Genug Outro"
        if outro_bars >= 8
        else ("Wenig Outro" if outro_bars >= 4 else "ZU WENIG Outro!")
    )
    print(f"  Outro-Platz     : {outro_bars:.1f} Bars  {outro_status}{outro_label}")

    # Mix-In Timing
    early_candidate = (
        0 <= bars_at_mix_in < 4
        and getattr(track, "beatgrid_status", None) == "verified"
        and phrase_deviation is not None and phrase_deviation < 0.5
        and any(
            isinstance(candidate, dict) and candidate.get("t") == mix_in
            for candidate in getattr(track, "mix_in_candidates", ())
        )
    )
    if early_candidate:
        print(f"  Mix-In Timing   : {WARN}Frueher Phraseneinstieg, wenig Vorlauf")
    elif bars_at_mix_in < 4:
        print(f"  Mix-In Timing   : {ERR}Zu frueh (< 4 Bars)")
    elif bars_at_mix_in < 8:
        print(f"  Mix-In Timing   : {WARN}Kurz (< 8 Bars)")
    else:
        print(f"  Mix-In Timing   : {OK}OK ({bars_at_mix_in:.0f} Bars Intro)")

    # Track-Struktur
    print(f"\n[5] Track-Struktur ({len(track.sections)} Sektionen)")
    for s in track.sections:
        if isinstance(s, dict):
            start = s.get("start_time", s.get("start", 0))
            end = s.get("end_time", s.get("end", 0))
            lbl = s.get("label", "?")
            energy = s.get("avg_energy", 0.0)
        else:
            start = s.start_time
            end = s.end_time
            lbl = s.label
            energy = s.avg_energy
        d = end - start
        print(
            f"  {lbl:12s} : {start:6.1f}s - {end:6.1f}s  "
            f"({d:.1f}s = {d / seconds_per_bar:.1f} Bars, Energy: {energy:.2f})"
        )

    # Genre-Info
    detected_genre = getattr(track, "detected_genre", None)
    display_genre = (
        track.genre
        if track.genre and track.genre != "Unknown"
        else (detected_genre or "Unknown")
    )
    print("\n[6] Genre-Info")
    print(
        f"  Genre     : {display_genre}  (ID3: {track.genre}, Audio: {detected_genre or 'n/a'})"
    )
    print(f"  Konfidenz : {getattr(track, 'genre_confidence', 'n/a')}")
    print(f"  Quelle    : {getattr(track, 'genre_source', 'n/a')}")

    # Fazit
    issues = []
    warnings = []

    if phrase_deviation is None:
        warnings.append("Phrasen-Anker unbekannt (Phrase-Alignment nicht geprueft)")
    elif phrase_deviation >= 2.0:
        issues.append(f"Mix-In nicht auf {phrase_unit}-Bar-Phrase ({phrase_deviation:.1f}s Abweichung)")
    if outro_bars < 4:
        issues.append(f"Zu wenig Outro ({outro_bars:.1f} Bars)")
    elif outro_bars < 8:
        warnings.append(f"Wenig Outro ({outro_bars:.1f} Bars)")
    if early_candidate:
        warnings.append(f"Frueher Phraseneinstieg ({bars_at_mix_in:.1f} Bars Vorlauf)")
    elif bars_at_mix_in < 4:
        issues.append(f"Mix-In zu frueh ({bars_at_mix_in:.0f} Bars)")
    elif bars_at_mix_in < 8:
        warnings.append(f"Kurzes Intro ({bars_at_mix_in:.0f} Bars)")
    if mix_out - mix_in < 30:
        issues.append(f"Enger Mix-Bereich ({mix_out - mix_in:.0f}s)")
    if display_genre == "Unknown":
        warnings.append("Genre nicht erkannt")

    print(f"\n{SEP}")
    print("FAZIT:")
    if not issues and not warnings:
        print(f"  {OK}Track ist DJ-tauglich - alle Checks bestanden!")
    else:
        if issues:
            print(f"  {ERR}{len(issues)} Problem(e):")
            for i in issues:
                print(f"       - {i}")
        if warnings:
            print(f"  {WARN}{len(warnings)} Warnung(en):")
            for w in warnings:
                print(f"       - {w}")
    print(SEP)
    return not issues


# ── Hauptprogramm ────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HPG Manueller DJ-Test",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "track",
        nargs="?",
        help="Direkter Track-Pfad zum Analysieren (optional)",
    )
    parser.add_argument(
        "--folder",
        "-f",
        default=DEFAULT_FOLDER,
        help=f"Track-Ordner (Standard: {DEFAULT_FOLDER})",
    )
    args = parser.parse_args()

    # Modus 1: Direkter Pfad als Argument
    if args.track:
        if not os.path.exists(args.track):
            print(f"{ERR}Datei nicht gefunden: {args.track}")
            sys.exit(1)
        return 0 if dj_report(args.track) else 1

    # Modus 2: Interaktive Auswahl
    tracks = list_tracks(args.folder)
    if not tracks:
        return 1

    print_track_list(tracks)

    while True:
        try:
            print("\nNummer eingeben (oder 'q' zum Beenden, 'l' fuer Liste):")
            raw = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBeendet.")
            break

        if raw.lower() in ("q", "quit", "exit"):
            print("Beendet.")
            break

        if raw.lower() in ("l", "list", "liste"):
            print_track_list(tracks)
            continue

        try:
            idx = int(raw)
            if 1 <= idx <= len(tracks):
                dj_report(str(tracks[idx - 1]))
            else:
                print(f"  {WARN}Ungueltige Nummer. Bitte 1-{len(tracks)} eingeben.")
        except ValueError:
            print(f"  {WARN}Bitte eine Zahl eingeben.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
