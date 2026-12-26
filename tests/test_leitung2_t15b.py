"""Pfadgrenzen und strikte Fehlerweitergabe der Zusatzliste."""
import os

import pytest

from hpg_core.library_sources import inside_scan_root, listed_audio_files


def test_root_with_trailing_separator(tmp_path):
    root = str(tmp_path) + os.sep
    assert inside_scan_root(root, str(tmp_path / "child" / "track.wav"))
    assert inside_scan_root(root, str(tmp_path))
    assert not inside_scan_root(root, str(tmp_path) + "-other" + os.sep + "track.wav")


@pytest.mark.skipif(os.name != "nt", reason="Windows-Pfadregeln")
@pytest.mark.parametrize("root,resolved,expected", [
    ("C:\\", "C:\\track.wav", True),
    ("C:\\Music\\", "c:\\MUSIC\\track.wav", True),
    ("C:\\Music\\", "C:\\Music2\\track.wav", False),
    ("C:\\Music\\", "D:\\Music\\track.wav", False),
    ("\\\\server\\share\\", "\\\\server\\share\\track.wav", True),
    ("\\\\server\\share", "\\\\server\\share\\track.wav", True),
    ("\\\\server\\share", "\\\\server\\share", True),
    ("\\\\server\\share\\", "\\\\server\\share", True),
    ("\\\\server\\share", "\\\\server\\other\\track.wav", False),
])
def test_windows_scan_boundary(root, resolved, expected):
    assert inside_scan_root(root, resolved) is expected


def test_bad_utf8_is_not_silently_ignored(tmp_path):
    source = tmp_path / "hpg-zusatztracks.txt"
    source.write_bytes(b"# comment\nC:\\M\xfcsik\\track.wav\n")
    with pytest.raises(UnicodeDecodeError):
        list(listed_audio_files(tmp_path))


def test_utf8_bom_and_unicode_path(tmp_path):
    extra = tmp_path / "Überblick.wav"
    extra.touch()
    (tmp_path / "hpg-zusatztracks.txt").write_text(
        f"# Ergänzung\n{extra}\n", encoding="utf-8-sig")
    assert list(listed_audio_files(tmp_path)) == [str(extra)]
