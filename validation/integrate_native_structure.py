"""Complete only structure-dependent repairs using the shared app harness."""
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(os.environ.get('HPG_REPAIR_EVIDENCE')
            or str(Path(os.environ['TEMP']) / 'hpg-repair-eight-20261118'))


def load_rederive(root):
    """Laedt das externe Hilfsmodul aus dem Belegordner oder bricht verstaendlich ab."""
    if not (root / 'rederive.py').is_file():
        raise SystemExit(f'rederive.py fehlt in {root}. HPG_REPAIR_EVIDENCE auf den Ordner mit diesem Modul setzen.')
    sys.path.insert(0, str(root))
    from rederive import rederive
    return rederive


if __name__ == '__main__':
    rederive = load_rederive(ROOT)
    reports = []
    for name in sys.argv[1:] or ('SnowWhite', 'LadyBoy'):
        started = time.monotonic()
        data = json.loads((ROOT / f'{name}.anchor-fixed.json').read_text(encoding='utf8'))
        result = rederive(data, data['native_phrase_analysis'], ROOT / f'{name}.integrated.json')
        result['seconds'] = time.monotonic() - started
        reports.append(result)
        (ROOT / 'native-integration-results.json').write_text(json.dumps(reports, indent=2), encoding='utf8')
        print(json.dumps(result), flush=True)
