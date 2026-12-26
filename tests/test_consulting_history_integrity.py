"""Eine beschädigte Historie darf weder als Erststart gelten noch ersetzt werden."""
import pytest

from hpg_core.playlist_selection import load_last_songs, record_last_songs


@pytest.mark.parametrize("raw", [
    b'{"version":1,"songs":[]}',
    b'{"version":1,"songs":[" "]}',
    b'{"version":1,"songs":["a"],"before":false}',
    b'{"version":1,"songs":["a"],"before":[null]}',
    b'{"version":1,"songs":["a"],"songs":["b"]}',
    b'{"version":true,"songs":["a"]}',
    b'{"version":2,"songs":["a"]}',
    b'{"songs":["a"]}',
    b'',
    b'\xff',
])
def test_broken_document_is_preserved(tmp_path, raw):
    path = tmp_path / "history.json"
    path.write_bytes(raw)
    for before in (False, True):
        with pytest.raises(ValueError, match="nicht lesbar"):
            load_last_songs(path, before=before)
    with pytest.raises(ValueError, match="nicht lesbar"):
        record_last_songs(path, (), keep=("b",))
    assert path.read_bytes() == raw
