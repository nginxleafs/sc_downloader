"""Ссылки Spotify / Deezer / Apple Music: разбор ссылок и список треков (без сети)."""
import json

import pytest

from catalog import (
    CatalogTrack,
    find_catalog_link,
    fetch_catalog,
    synthetic_track_id,
)
from errors import DownloadFailedError


@pytest.mark.parametrize(
    "text, source, kind, ident",
    [
        ("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=abc", "spotify", "track", "4cOdK2wGLETKBW3PvgPWqT"),
        ("https://open.spotify.com/intl-ru/album/4LH4d3cOWNNsVw41Gqt2kv", "spotify", "album", "4LH4d3cOWNNsVw41Gqt2kv"),
        ("https://www.deezer.com/ru/playlist/16157731623", "deezer", "playlist", "16157731623"),
        ("https://www.deezer.com/track/3135556", "deezer", "track", "3135556"),
        ("https://music.apple.com/us/album/discovery/302127", "itunes", "album", "302127"),
        ("https://music.apple.com/us/album/better-together/1440857781?i=1440857786", "itunes", "song", "1440857786"),
    ],
)
def test_find_catalog_link(text, source, kind, ident):
    link = find_catalog_link(f"послушай {text} классно")
    assert link is not None
    assert (link.source, link.kind, link.ident) == (source, kind, ident)


def test_no_catalog_link_in_plain_text_or_soundcloud():
    assert find_catalog_link("Kino Группа крови") is None
    assert find_catalog_link("https://soundcloud.com/artist/track") is None


def test_synthetic_id_is_stable_and_negative():
    a = synthetic_track_id("spotify", "abc")
    assert a == synthetic_track_id("spotify", "abc")
    assert a < 0
    assert a != synthetic_track_id("deezer", "abc")


class FakeHttp:
    """Отдаёт заготовленные ответы по подстроке URL."""

    def __init__(self, texts=None, jsons=None):
        self.texts = texts or {}
        self.jsons = jsons or {}

    async def get_text(self, url, **_):
        for key, body in self.texts.items():
            if key in url:
                return 200, body
        return 404, ""

    async def get_json(self, url, **_):
        for key, body in self.jsons.items():
            if key in url:
                return 200, body
        return 404, None


def _spotify_page(entity):
    data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


@pytest.mark.asyncio
async def test_spotify_playlist_parses_tracks_and_nbsp():
    entity = {
        "name": "Mix",
        "trackList": [
            {"uri": "spotify:track:T1", "title": "One", "subtitle": "A,\xa0B", "duration": 180000},
            {"uri": "spotify:episode:E1", "title": "skip me", "subtitle": "", "duration": 1},
        ],
    }
    http = FakeHttp(texts={"open.spotify.com/embed/playlist/": _spotify_page(entity)})
    link = find_catalog_link("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
    coll = await fetch_catalog(http, link)
    assert coll.title == "Mix"
    assert len(coll.tracks) == 1
    track = coll.tracks[0]
    assert isinstance(track, CatalogTrack)
    assert track.display_name == "A, B — One"
    assert track.duration == 180.0
    assert track.id == synthetic_track_id("spotify", "T1")


@pytest.mark.asyncio
async def test_spotify_failed_page_raises_user_error():
    link = find_catalog_link("https://open.spotify.com/album/4LH4d3cOWNNsVw41Gqt2kv")
    with pytest.raises(DownloadFailedError) as info:
        await fetch_catalog(FakeHttp(), link)
    assert info.value.key == "err_catalog_fetch"


@pytest.mark.asyncio
async def test_deezer_album_follows_pagination_and_limit():
    first = {
        "id": 1, "title": "Disc", "cover_xl": "cover.jpg",
        "tracks": {"data": [{"id": 10 + i, "title": f"t{i}", "duration": 60, "artist": {"name": "X"}} for i in range(2)],
                   "next": "https://api.deezer.com/album/1/tracks?index=2"},
    }
    second = {"data": [{"id": 10 + i, "title": f"t{i}", "duration": 60, "artist": {"name": "X"}} for i in range(2, 4)]}
    # страница с index=2 — более специфичный ключ, поэтому первым
    http = FakeHttp(jsons={"index=2": second, "api.deezer.com/album/1": first})
    link = find_catalog_link("https://www.deezer.com/album/1")
    coll = await fetch_catalog(http, link)
    assert [t.title for t in coll.tracks] == ["t0", "t1", "t2", "t3"]
    assert coll.artwork_url == "cover.jpg"
    limited = await fetch_catalog(http, link, limit=3)
    assert len(limited.tracks) == 3


@pytest.mark.asyncio
async def test_apple_playlist_is_unsupported():
    link = find_catalog_link("https://music.apple.com/us/playlist/x/pl.u-abc123")
    with pytest.raises(DownloadFailedError) as info:
        await fetch_catalog(FakeHttp(), link)
    assert info.value.key == "err_catalog_unsupported"


@pytest.mark.asyncio
async def test_itunes_album_skips_non_songs():
    data = {"results": [
        {"wrapperType": "collection", "collectionName": "Album", "artworkUrl100": "x/100x100bb.jpg"},
        {"wrapperType": "track", "kind": "song", "trackId": 5, "trackName": "Song", "artistName": "Band",
         "trackTimeMillis": 200000, "artworkUrl100": "x/100x100bb.jpg"},
        {"wrapperType": "track", "kind": "music-video", "trackId": 6, "trackName": "Clip", "artistName": "Band"},
    ]}
    http = FakeHttp(jsons={"itunes.apple.com/lookup": data})
    coll = await fetch_catalog(http, find_catalog_link("https://music.apple.com/us/album/a/1"))
    assert coll.title == "Album"
    assert [t.title for t in coll.tracks] == ["Song"]
    assert coll.tracks[0].artwork_url.endswith("600x600bb.jpg")
