from pathlib import Path

from conftest import FakeHttp, make_settings
from sources import SourceSearch


class FakeSc:
    def __init__(self, tracks):
        self.tracks = tracks

    async def search_tracks(self, query, limit=10):
        return self.tracks


async def test_search_soundcloud_keeps_track_without_transcodings():
    """Регрессия UI-2: трек без media.transcodings всё равно попадает в результаты."""
    raw = {
        "id": 1,
        "title": "Song",
        "user": {"username": "Artist"},
        "duration": 100000,
        "permalink_url": "https://soundcloud.com/artist/song",
        # media отсутствует вовсе
    }
    src = SourceSearch(make_settings(Path("/tmp")), FakeHttp(), FakeSc([raw]))
    results = await src._search_soundcloud("song")
    assert len(results) == 1
    assert results[0].source == "soundcloud"
    assert results[0].title == "Song"
    assert results[0].extra["raw"] is raw


async def test_search_soundcloud_skips_blocked_and_unstreamable():
    tracks = [
        {"id": 1, "title": "Blocked", "policy": "BLOCK", "permalink_url": "https://soundcloud.com/a/1"},
        {"id": 2, "title": "NoStream", "streamable": False, "permalink_url": "https://soundcloud.com/a/2"},
        {"id": 3, "title": "OK", "streamable": True, "permalink_url": "https://soundcloud.com/a/3"},
    ]
    src = SourceSearch(make_settings(Path("/tmp")), FakeHttp(), FakeSc(tracks))
    results = await src._search_soundcloud("q")
    assert [r.title for r in results] == ["OK"]
