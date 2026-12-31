from conftest import FakeHttp, make_settings
from soundcloud import SoundCloud, _parse_transcodings


def _raw(transcodings=None, **extra):
    data = {
        "id": 42,
        "title": "Track",
        "user": {"username": "Artist", "permalink_url": "https://soundcloud.com/artist"},
        "duration": 120000,
        "permalink_url": "https://soundcloud.com/artist/track",
    }
    if transcodings is not None:
        data["media"] = {"transcodings": transcodings}
    data.update(extra)
    return data


def _tc(protocol, preset="aac_160k", url_suffix="hls", **extra):
    return {
        "url": f"https://api-v2.soundcloud.com/media/soundcloud:tracks:1/{url_suffix}",
        "preset": preset,
        "format": {"protocol": protocol, "mime_type": "audio/mpeg"},
        **extra,
    }


def test_parse_transcodings_drm_and_preview_flags():
    streams = _parse_transcodings(
        _raw(
            [
                _tc("hls", "aac_160k", "abc/cbc-encrypted-hls"),
                _tc("hls", "aac_96k", "preview/abc"),
                _tc("progressive", "mp3_128k", "progressive"),
            ]
        )
    )
    assert len(streams) == 3
    by_preset = {s.preset: s for s in streams}
    assert by_preset["aac_160k"].is_drm is True
    assert by_preset["aac_96k"].is_preview is True
    assert by_preset["mp3_128k"].is_drm is False
    assert by_preset["mp3_128k"].is_progressive is True


def test_parse_transcodings_sorted_by_score():
    streams = _parse_transcodings(
        _raw(
            [
                _tc("hls", "aac_64k"),
                _tc("hls", "aac_256k"),
                _tc("hls", "aac_160k"),
            ]
        )
    )
    from soundcloud import _sorted

    ordered = [s.preset for s in _sorted(streams)]
    assert ordered == ["aac_256k", "aac_160k", "aac_64k"]


async def test_build_track_calls_refresh_streams_on_empty_streams():
    settings = make_settings(__import__("pathlib").Path("/tmp"))
    sc = SoundCloud(settings, FakeHttp())
    called = {"n": 0}

    async def fake_refresh(track):
        called["n"] += 1
        return False

    sc.refresh_streams = fake_refresh  # type: ignore[method-assign]
    track = await sc.build_track(_raw(transcodings=[]))
    assert called["n"] == 1
    assert track.id == 42


async def test_build_track_skips_refresh_when_playable_stream_exists():
    settings = make_settings(__import__("pathlib").Path("/tmp"))
    sc = SoundCloud(settings, FakeHttp())
    called = {"n": 0}

    async def fake_refresh(track):
        called["n"] += 1
        return True

    sc.refresh_streams = fake_refresh  # type: ignore[method-assign]
    await sc.build_track(_raw(transcodings=[_tc("hls", "aac_160k", "plain-hls")]))
    assert called["n"] == 0
