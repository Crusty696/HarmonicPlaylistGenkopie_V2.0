"""Explizite Wiederverwendung belegter Zusatzmerkmale bei DSP-Neuanalyse.

Nur Metadaten lesen. Kein automatischer Import alter Track-Caches; Herkunft,
Quellinhalt, Modellkonfiguration und Produzentencode muessen gleich bleiben.
Bei angeforderter Wiederverwendung nie still einen teuren Ersatzlauf starten.
"""
import hashlib
import json
import os
from pathlib import Path


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def load(track, fingerprint):
    directory = os.environ.get('HPG_FEATURE_REUSE_REPORT', '').strip()
    if not directory:
        return None
    root = Path(directory)
    report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
    path = Path(track.filePath).resolve(strict=True)
    source = report['sources'][str(path)]
    if (source.get('unchanged') is not True
            or source['before_sha256'] != source['after_sha256']
            or digest(path) != source['before_sha256']):
        raise ValueError('Feature reuse source changed')
    project = Path(__file__).resolve().parents[2]
    # Der Fingerprint und die explizite Wiederverwendung binden denselben
    # vollständigen Produzentensatz, unabhängig vom gewählten Decoderpfad.
    from .deep_features import (PRODUCER_FILES_BY_KIND,
                                source_duration_tolerance, validate)
    if type(fingerprint) is not str:
        raise ValueError('Invalid feature fingerprint contract')
    code_hashes = report.get('code_sha256')
    stale_code = type(code_hashes) is not dict or any(
        code_hashes.get(name.replace('/', '\\'), code_hashes.get(name)) != digest(project / name)
        for name in PRODUCER_FILES_BY_KIND['embedding'])
    for snapshot in root.glob('track-*.json'):
        data = json.loads(snapshot.read_text(encoding='utf-8'))
        if Path(data['filePath']).resolve() != path:
            continue
        value = data['embedding_analysis']
        validate(value, kind='embedding', duration=track.duration,
                 duration_tolerance=source_duration_tolerance(path))
        if value.get('status') == 'ok' and value.get('version') != 5:
            raise ValueError('Feature snapshot lacks reader provenance')
        if stale_code or value.get('status') != 'ok' or value['fingerprint'] != fingerprint:
            raise ValueError('No feature snapshot matches current producers')
        return {'embedding_analysis': value}
    raise ValueError('Feature reuse snapshot missing')
