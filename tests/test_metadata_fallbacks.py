"""Metadatenverträge ohne Mediendateien, Netz oder Modellaufruf."""

import pytest

from hpg_core import ai_engine, track_metadata


@pytest.mark.parametrize("name,expected", [
    ("A - B.wav", ("A", "B", "Unknown")),
    ("intro.wav", ("Unknown", "intro.wav", "Unknown")),
])
def test_missing_tags_use_filename(monkeypatch, name, expected):
    monkeypatch.setattr(track_metadata.mutagen, "File", lambda *a, **kw: None)
    monkeypatch.setattr(track_metadata, "read_collection_metadata", lambda path: {})
    assert track_metadata.extract_metadata(name) == expected


@pytest.mark.parametrize("content", ['{"x":1}', '  ```json\n{"x":1}\n```  '])
def test_plain_or_fenced_json(monkeypatch, content):
    monkeypatch.setattr(ai_engine, "validate_ai_analysis", lambda data, *args: data)
    response = {"choices": [{"message": {"content": content}}]}
    assert ai_engine.validate_ai_completion(response, None, "test", "test") == {"x": 1}
