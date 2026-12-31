from types import SimpleNamespace


from cache import key_for_sc_track
from conftest import make_settings
from downloader import Downloader
from handlers import _album_item, _deliver
from models import DownloadedTrack


class FakeMessage:
    """Минимальная замена aiogram Message для проверки отправки аудио."""

    def __init__(self, fail_file_id: bool = False):
        self.audio_calls: list[dict] = []
        self.media_group_calls: list[list] = []
        self._fail_file_id = fail_file_id

    async def answer_audio(self, audio, **kwargs):
        if self._fail_file_id and isinstance(audio, str):
            from aiogram.exceptions import TelegramBadRequest
            from aiogram.methods.base import Request

            raise TelegramBadRequest(
                method=Request(method="sendAudio", data={}, files={}),
                message="Bad Request: wrong file identifier/HTTP URL specified",
            )
        self.audio_calls.append({"audio": audio, **kwargs})
        file_id = audio if isinstance(audio, str) else "NEW_FILE_ID"
        return SimpleNamespace(audio=SimpleNamespace(file_id=file_id))

    async def answer_media_group(self, media):
        self.media_group_calls.append(media)
        return [SimpleNamespace(audio=SimpleNamespace(file_id=f"FID{i}")) for i in range(len(media))]


def _downloaded(tmp_path, **kwargs) -> DownloadedTrack:
    p = tmp_path / "track.mp3"
    p.write_bytes(b"x" * 10)
    base = dict(
        path=p,
        title="T",
        artist="A",
        duration=10.0,
        size=10,
        webpage_url="https://soundcloud.com/a/b",
        cache_key="k",
    )
    base.update(kwargs)
    return DownloadedTrack(**base)


async def test_deliver_uses_file_id_when_present(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    msg = FakeMessage()
    d = _downloaded(tmp_path, telegram_file_id="OLD_FILE_ID")
    await _deliver(msg, d, None, downloader=downloader)
    call = msg.audio_calls[0]
    assert call["audio"] == "OLD_FILE_ID"
    assert "thumbnail" not in call


async def test_deliver_uses_fs_input_file_when_no_file_id(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    msg = FakeMessage()
    d = _downloaded(tmp_path)
    downloader.cache.put("k", d)
    await _deliver(msg, d, None, downloader=downloader)
    call = msg.audio_calls[0]
    assert not isinstance(call["audio"], str)  # FSInputFile
    # file_id сохраняется в кеш
    assert downloader.cache.get("k").telegram_file_id == "NEW_FILE_ID"


async def test_deliver_falls_back_when_file_id_invalid(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    msg = FakeMessage(fail_file_id=True)
    d = _downloaded(tmp_path, telegram_file_id="BROKEN")
    await _deliver(msg, d, None, downloader=downloader)
    # первая попытка по file_id упала, затем отправка файлом
    assert len(msg.audio_calls) == 1
    assert not isinstance(msg.audio_calls[0]["audio"], str)
    assert d.telegram_file_id == "NEW_FILE_ID"


def test_album_item_uses_file_id(tmp_path):
    d = _downloaded(tmp_path, telegram_file_id="FID")
    item = _album_item(d, None)
    assert item.media == "FID"

    d2 = _downloaded(tmp_path)
    item2 = _album_item(d2, None)
    assert not isinstance(item2.media, str)


async def test_deliver_remembers_file_id_in_cache(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    cache = downloader.cache
    cache.dir.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "src.mp3"
    src.write_bytes(b"x" * 10)
    d = DownloadedTrack(
        path=src, title="T", artist="A", duration=1.0, size=10, webpage_url="u", cache_key="ck"
    )
    cache.put("ck", d)
    msg = FakeMessage()
    await _deliver(msg, d, None, downloader=downloader)
    assert cache.get("ck").telegram_file_id == "NEW_FILE_ID"


def test_release_does_not_delete_cache_file(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    cache = downloader.cache
    cache.dir.mkdir(parents=True, exist_ok=True)
    mp3 = cache.dir / "sc-1.mp3"
    mp3.write_bytes(b"x" * 10)
    d = DownloadedTrack(path=mp3, title="T", artist="A", duration=1.0, size=10, webpage_url="u")
    downloader.release(d)
    assert mp3.exists()

    tmp_file = tmp_path / "work" / "track.mp3"
    tmp_file.parent.mkdir()
    tmp_file.write_bytes(b"x")
    d2 = DownloadedTrack(path=tmp_file, title="T", artist="A", duration=1.0, size=1, webpage_url="u")
    downloader.release(d2)
    assert not tmp_file.parent.exists()


class FakeSc:
    def __init__(self):
        self.build_calls = 0
        self.fetch_calls = 0

    async def resolve(self, url):
        return {"kind": "track", "id": 77, "title": "Cached", "user": {"username": "U"},
                "duration": 1000, "permalink_url": url}

    async def build_track(self, data):
        self.build_calls += 1
        raise AssertionError("build_track не должен вызываться при полном кеше")

    async def fetch_playlist_tracks(self, playlist, limit=0):
        self.fetch_calls += 1
        raise AssertionError("hydrate_tracks не должен вызываться при полном кеше")

    def make_track(self, data):
        raise AssertionError("не должен вызываться")


async def test_resolve_uses_cache_without_soundcloud_calls(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    # кладём трек 77 в кеш и запись «ссылка → метаданные»
    cache = downloader.cache
    cache.dir.mkdir(parents=True, exist_ok=True)
    (cache.dir / "sc-77.mp3").write_bytes(b"x" * 10)
    cache.set_file_id("sc-77", "FID77")
    url = "https://soundcloud.com/u/cached"
    cache.put_link(url, {"tracks": [{
        "id": 77, "title": "Cached", "artist": "U", "duration": 1.0,
        "webpage_url": url, "artwork_url": None, "genre": None, "description": None,
    }]})

    sc = FakeSc()
    downloader._soundcloud = sc  # type: ignore[assignment]

    fast = await downloader.cached_resolve(url)
    assert fast is not None and fast.tracks[0].id == 77
    resolved = await downloader.resolve(url)
    assert resolved.tracks[0].id == 77
    assert sc.build_calls == 0


async def test_resolve_track_checks_cache_after_resolve(tmp_path):
    """resolve вызван, но файл в кеше → build_track/refresh_streams не вызываются."""
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    cache = downloader.cache
    cache.dir.mkdir(parents=True, exist_ok=True)
    cache.put(key_for_sc_track(77), _downloaded(tmp_path))

    class Sc(FakeSc):
        async def resolve(self, url):
            return {"kind": "track", "id": 77, "title": "Cached", "user": {"username": "U"},
                    "duration": 1000, "permalink_url": url}

    downloader._soundcloud = Sc()  # type: ignore[assignment]
    url = "https://soundcloud.com/u/cached"
    resolved = await downloader.resolve(url)
    assert resolved.tracks[0].id == 77
    assert downloader._soundcloud.build_calls == 0


async def test_resolve_playlist_all_cached_no_hydrate(tmp_path):
    settings = make_settings(tmp_path)
    downloader = Downloader(settings)
    cache = downloader.cache
    cache.dir.mkdir(parents=True, exist_ok=True)
    for tid in (1, 2):
        (cache.dir / f"sc-{tid}.mp3").write_bytes(b"x")
    url = "https://soundcloud.com/u/sets/p"
    cache.put_link(url, {
        "tracks": [
            {"id": 1, "title": "A", "artist": "U"},
            {"id": 2, "title": "B", "artist": "U"},
        ],
        "playlist_title": "P",
        "playlist_artwork": None,
    })
    resolved = await downloader.resolve(url)
    assert [t.id for t in resolved.tracks] == [1, 2]
    assert resolved.playlist_title == "P"
