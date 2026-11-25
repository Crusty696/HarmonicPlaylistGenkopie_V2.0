"""Open HPG with source-validated cached tracks, without scanning or inference."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    args = parser.parse_args()
    from hpg_core import caching
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QApplication
    from main import MainWindow, apply_dark_theme

    paths = [row['path'] for row in json.loads(args.manifest.read_text(encoding='utf8'))]
    if len(paths) != len(set(paths)):
        raise ValueError('Cohort contains duplicate paths')
    tracks = []
    with sqlite3.connect(Path(caching.CACHE_FILE).as_uri() + '?mode=ro', uri=True) as conn:
        for path in paths:
            row = conn.execute('SELECT key, data FROM cache WHERE filepath=? AND version=? '
                               'ORDER BY rowid DESC LIMIT 1', (path, caching.CACHE_VERSION)).fetchone()
            if row is None:
                raise ValueError(f'Cached track missing: {path}')
            data = json.loads(row[1])
            if caching.generate_cache_key(path, data['rekordbox_signature']) != row[0]:
                raise ValueError(f'Cached source changed: {path}')
            tracks.append(caching.dict_to_track(data))
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    apply_dark_theme(app)
    settings = QSettings(str(args.manifest.parent / 'native-25-settings.ini'), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.setWindowTitle(f'HPG – {len(tracks)} Cache-Tracks – Liveprüfung')
    window.analyzed_raw_tracks = tracks
    window.library_panel.strategy_combo.setCurrentText('Peak-Time')
    window.library_panel.playlist_length_box.setValue(len(tracks))
    window.library_panel.verify_audio_box.setChecked(True)
    window.status_bar.set_status(f'{len(tracks)} Cache-Tracks geladen. Ctrl+R startet die Playlist ohne Neuanalyse.')
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
