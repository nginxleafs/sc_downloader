from conftest import FakeHttp, make_settings
from soundcloud import ClientIdError, SoundCloud


class FakePool:
    def __init__(self, rounds):
        self.rounds = rounds
        self.reset_calls = 0
        self.bad: list[str] = []
        self.good: list[str] = []

    def reset_discovery(self):
        self.reset_calls += 1
        self.bad.clear()

    async def all_ids(self, http):
        return list(self.rounds[min(self.reset_calls, len(self.rounds) - 1)])

    def mark_bad(self, client_id):
        self.bad.append(client_id)

    def mark_good(self, client_id):
        self.good.append(client_id)

    def good_ids(self):
        return list(self.good)


def _http(valid_ids):
    def handler(url, params, headers):
        cid = (params or {}).get("client_id")
        if cid in valid_ids:
            return 200, {"kind": "track", "id": 1, "title": "T"}
        return 401, {"error": "unauthorized"}

    return FakeHttp({"resolve": handler})


async def test_resolve_skips_401_and_uses_valid_id():
    settings = make_settings(__import__("pathlib").Path("/tmp"))
    sc = SoundCloud(settings, _http({"good"}))
    sc.pool = FakePool([["bad1", "bad2", "good"]])
    data = await sc.resolve("https://soundcloud.com/a/b")
    assert data["kind"] == "track"
    assert data["_client_id"] == "good"
    assert sc.pool.good == ["good"]


async def test_resolve_second_attempt_after_reset_discovery():
    settings = make_settings(__import__("pathlib").Path("/tmp"))
    http = _http({"fresh"})
    sc = SoundCloud(settings, http)
    # первый проход: оба id отклонены; после reset_discovery появляется fresh
    sc.pool = FakePool([["bad1", "bad2"], ["bad1", "bad2", "fresh"]])
    data = await sc.resolve("https://soundcloud.com/a/b")
    assert data["_client_id"] == "fresh"
    assert sc.pool.reset_calls == 1


async def test_resolve_raises_client_id_error_when_all_rejected():
    settings = make_settings(__import__("pathlib").Path("/tmp"))
    sc = SoundCloud(settings, _http(set()))
    sc.pool = FakePool([["bad1", "bad2"]])
    try:
        await sc.resolve("https://soundcloud.com/a/b")
    except ClientIdError:
        pass
    else:
        raise AssertionError("ожидался ClientIdError")


async def test_get_stream_url_404_raises_download_failed():
    from errors import DownloadFailedError

    settings = make_settings(__import__("pathlib").Path("/tmp"))
    http = FakeHttp({"transcoding": (404, {"error": "gone"})})

    class Pool:
        def good_ids(self):
            return []

        async def all_ids(self, h):
            return []

    sc = SoundCloud(settings, http)
    sc.pool = Pool()
    track = sc.make_track({"id": 1, "title": "T", "media": {"transcodings": [{
        "url": "https://api-v2.soundcloud.com/transcoding",
        "preset": "aac_160k",
        "format": {"protocol": "hls"},
    }]}})
    stream = track.streams[0]
    try:
        await sc.get_stream_url(track, stream)
    except DownloadFailedError:
        pass
    except NameError as exc:  # регрессия C-1
        raise AssertionError(f"NameError вместо DownloadFailedError: {exc}")
    else:
        raise AssertionError("ожидался DownloadFailedError")
