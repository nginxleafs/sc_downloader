import json
import time

from cache import TrackCache, key_for_sc_track, key_for_url
from conftest import make_settings
from models import DownloadedTrack


def _track(tmp_path, size=100, **kwargs) -> DownloadedTrack:
    p = tmp_path / f"src-{id(kwargs)}.mp3"
    p.write_bytes(b"x" * size)
    base = dict(
        path=p,
        title="Title",
        artist="Artist",
        duration=123.0,
        size=size,
        webpage_url="https://soundcloud.com/a/b",
        artwork_url="https://img/a.jpg",
    )
    base.update(kwargs)
    return DownloadedTrack(**base)


def test_put_get_returns_file_in_cache_dir_without_copy(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    cache.put(key_for_sc_track(1), _track(tmp_path))
    got = cache.get(key_for_sc_track(1))
    assert got is not None
    assert got.path == cache.dir / "sc-1.mp3"
    assert got.path.is_file()
    assert got.cache_key == "sc-1"
    assert got.title == "Title" and got.artist == "Artist"


def test_file_id_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    key = key_for_url("https://x/y")
    cache.put(key, _track(tmp_path, telegram_file_id="FILE1"))
    assert cache.get(key).telegram_file_id == "FILE1"
    cache.set_file_id(key, "FILE2")
    assert cache.get(key).telegram_file_id == "FILE2"
    meta = json.loads((cache.dir / f"{key}.json").read_text(encoding="utf-8"))
    assert meta["telegram_file_id"] == "FILE2"


def test_preview_not_cached(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    cache.put("k", _track(tmp_path, preview=True))
    assert cache.get("k") is None


def test_broken_json_returns_none(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    cache.dir.mkdir(parents=True, exist_ok=True)
    (cache.dir / "bad.mp3").write_bytes(b"123")
    (cache.dir / "bad.json").write_text("{not json", encoding="utf-8")
    assert cache.get("bad") is None


def test_size_taken_from_actual_file(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    key = "k"
    cache.put(key, _track(tmp_path, size=100))
    # подменяем мету с неверным размером
    meta_path = cache.dir / f"{key}.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["size"] = 999999
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert cache.get(key).size == 100


def test_prune_by_max_mb(tmp_path):
    settings = make_settings(tmp_path, cache_max_mb=1)
    cache = TrackCache(settings)
    cache.dir.mkdir(parents=True, exist_ok=True)
    # три файла по ~0.6 МБ: после prune должен остаться лимит <= 1 МБ
    for i in range(3):
        p = tmp_path / f"big{i}.mp3"
        p.write_bytes(b"x" * (600 * 1024))
        mtime = time.time() - (10 - i) * 100
        import os

        os.utime(p, (mtime, mtime))
        cache.put(f"k{i}", DownloadedTrack(
            path=p, title=f"t{i}", artist="a", duration=1.0, size=p.stat().st_size,
            webpage_url="u",
        ))
    remaining = list(cache.dir.glob("*.mp3"))
    assert len(remaining) == 1
    assert sum(p.stat().st_size for p in remaining) <= 1024 * 1024


def test_link_cache_ttl(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    url = "https://soundcloud.com/a/b"
    cache.put_link(url, {"tracks": [{"id": 1}]})
    assert cache.get_link(url)["tracks"][0]["id"] == 1
    assert cache.get_link(url, ttl=-1.0) is None
    assert cache.get_link("https://soundcloud.com/other") is None


def test_exists_and_has_file_id(tmp_path):
    settings = make_settings(tmp_path)
    cache = TrackCache(settings)
    assert not cache.exists("k")
    cache.put("k", _track(tmp_path))
    assert cache.exists("k")
    assert not cache.has_file_id("k")
    cache.set_file_id("k", "FID")
    assert cache.has_file_id("k")


def test_disabled_cache(tmp_path):
    settings = make_settings(tmp_path, use_cache=False)
    cache = TrackCache(settings)
    cache.put("k", _track(tmp_path))
    assert cache.get("k") is None
    assert isinstance(cache.get_link("x"), type(None))
