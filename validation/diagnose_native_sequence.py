"""Read-only reproduction of three failed native beat components."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hpg_core.ai_models.process_runtime import OwnedModelProcess
from hpg_core.ai_models.native_phrase_worker import _source_identity
from hpg_core.ai_models.native_beat_selection import configured_mode


def library_folder(arguments):
    """Bibliotheksordner aus Argument oder HPG_DIAG_LIBRARY."""
    value = arguments[0] if arguments else os.environ.get('HPG_DIAG_LIBRARY', '')
    if not value or not Path(value).is_dir():
        raise SystemExit('Bibliotheksordner fehlt: als erstes Argument oder in HPG_DIAG_LIBRARY angeben.')
    return Path(value)


def main():
    library = library_folder(sys.argv[1:])
    output =Path(__file__).parent / 'beat-sequence-2026-11-18'
    output.mkdir(exist_ok=True)
    database = Path(os.environ['LOCALAPPDATA']) / 'HPG/hpg_cache_v183.db'
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as connection:
        tracks = [json.loads(row[0]) for row in connection.execute("select data from cache where key!='version'")]
    targets = {str(path): None for path in library.iterdir() if any(name in path.name.lower() for name in ('snowwhite', 'first_of_all', 'ladyboy'))}
    print('TARGETS', len(targets), flush=True)
    for index, (path, track) in enumerate(targets.items()):
        started = time.monotonic()
        request = dict(path=path, source_identity=_source_identity(Path(path)), configuration=configured_mode())
        with OwnedModelProcess('hpg_core.ai_models.native_beat_pipeline_worker', 'handle') as owner:
            raw = json.loads(owner.call(json.dumps(request).encode(), deadline=time.monotonic() + 180))
        (output / f'raw-{index}.json').write_text(json.dumps(dict(path=path, response=raw)), encoding='utf8')
        invalid = []
        previous = None
        for position, row in enumerate(raw.get('grid', [])):
            if (any(type(value) is not int for value in row.values()) or not 0 <= row['pos'] < raw['frames'] or not 1 <= row['numBar'] <= 4 or not 0 < row['bpm'] <= 100000 or previous and (row['pos'] <= previous['pos'] or row['numBar'] != previous['numBar'] % 4 + 1)):
                invalid.append(dict(index=position, previous=previous, row=row, frames=raw['frames']))
            previous = row
        print(json.dumps(dict(path=path, seconds=time.monotonic()-started, invalid=invalid, status=raw.get('status'), reason=raw.get('reason'))), flush=True)


if __name__ == '__main__':
    main()
