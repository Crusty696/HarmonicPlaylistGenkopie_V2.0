"""Tests fuer update-sichere Rekordbox-Pfaderkennung und gepinnte EXE-Pruefung."""
import hashlib
from pathlib import Path

from hpg_core.ai_models import native_phrase_adapter, native_track_beats, rekordbox_runtime


def test_discover_rekordbox_root_picks_highest_installed_version(monkeypatch, tmp_path):
    monkeypatch.delenv('HPG_REKORDBOX_ROOT', raising=False)
    for version in ('rekordbox 7.2.20', 'rekordbox 7.2.9', 'rekordbox 7.3.1'):
        folder = tmp_path / version
        folder.mkdir()
        (folder / 'rekordbox.exe').write_bytes(b'exe')
    missing_default = tmp_path / 'rekordbox 7.2.19'

    found = rekordbox_runtime.discover_rekordbox_root(
        install_base=tmp_path,
        default_root=missing_default,
    )

    assert found == tmp_path / 'rekordbox 7.3.1'


def test_pinned_native_exe_available_checks_sha256(tmp_path):
    exe = tmp_path / 'rekordbox.exe'
    payload = b'rekordbox-7.2.20-binary'
    exe.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    assert rekordbox_runtime.pinned_native_exe_available(exe, digest) is True
    assert rekordbox_runtime.pinned_native_exe_available(exe, '0' * 64) is False
    assert rekordbox_runtime.pinned_native_exe_available(tmp_path / 'missing.exe', digest) is False


def test_native_adapters_auto_disable_on_unpinned_exe_and_respect_env_override(monkeypatch, tmp_path):
    newer_exe = tmp_path / 'rekordbox.exe'
    newer_exe.write_bytes(b'newer-rekordbox-version')
    monkeypatch.setattr(native_phrase_adapter, 'EXE', newer_exe)
    monkeypatch.setattr('hpg_core.ai_models.native_phrase_worker.EXE', newer_exe)
    monkeypatch.delenv('HPG_NATIVE_BEAT', raising=False)
    monkeypatch.delenv('HPG_NATIVE_PHRASE', raising=False)

    assert native_track_beats.enabled() is False
    assert native_phrase_adapter.enabled() is False

    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    assert native_track_beats.enabled() is True
    assert native_phrase_adapter.enabled() is True
