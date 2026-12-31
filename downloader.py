"""Оркестратор загрузки: ссылка → трек → поток → файл mp3 с тегами."""
from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings
from catalog import CatalogCollection, CatalogLink, CatalogTrack, fetch_catalog
from cache import TrackCache, key_for_sc_track, key_for_url
from errors import (
    DRMProtectedError,
    DownloadFailedError,
    DownloaderError,
    FileTooBigError,
    GeoBlockedError,
    TooLongError,
)
from hls import HLS_HEADERS, download_file, download_hls
from models import DownloadedTrack
from net import HttpClient
from soundcloud import SoundCloud, Track, extract_soundcloud_urls
from sources import BROWSER_UA, SearchResult, SourceSearch
from tags import tag_mp3

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ResolvedRequest:
    """Результат разбора ссылки: треки и, возможно, название/обложка плейлиста."""
    tracks: list[Track]
    playlist_title: str | None = None
    playlist_artwork: str | None = None


def _track_from_meta(meta: dict[str, Any]) -> Track | None:
    """Лёгкий Track по метаданным из кеша (без сетевых запросов)."""
    try:
        track_id = int(meta["id"])
    except (KeyError, TypeError, ValueError):
        return None
    return Track(
        id=track_id,
        title=meta.get("title") or "Без названия",
        uploader=meta.get("artist") or meta.get("uploader") or "",
        uploader_url="",
        webpage_url=meta.get("webpage_url") or f"https://soundcloud.com/tracks/{track_id}",
        duration=meta.get("duration"),
        artwork_url=meta.get("artwork_url"),
        genre=meta.get("genre"),
        description=meta.get("description"),
        secret_token=None,
        track_authorization=None,
        streamable=True,
        policy=None,
    )


def _track_meta(track: Track) -> dict[str, Any]:
    return {
        "id": track.id,
        "title": track.title,
        "artist": track.uploader,
        "duration": track.duration,
        "artwork_url": track.artwork_url,
        "genre": track.genre,
        "description": track.description,
        "webpage_url": track.webpage_url,
    }


def _downloaded_meta(downloaded: DownloadedTrack, track_id: int) -> dict[str, Any]:
    return {
        "id": track_id,
        "title": downloaded.title,
        "artist": downloaded.artist,
        "duration": downloaded.duration,
        "artwork_url": downloaded.artwork_url,
        "genre": downloaded.genre,
        "description": downloaded.description,
        "webpage_url": downloaded.webpage_url,
    }


def _playlist_cover(playlist: dict[str, Any], tracks: list[Track]) -> str | None:
    """Обложка плейлиста: его artwork, иначе аватар автора, иначе обложка первого трека."""
    cover = playlist.get("artwork_url")
    if not cover:
        user = playlist.get("user") or {}
        avatar = user.get("avatar_url")
        if avatar and "default_avatar" not in avatar:
            cover = avatar
    if not cover:
        for t in tracks:
            if t.artwork_url:
                cover = t.artwork_url
                break
    return cover


class Downloader:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._sem = asyncio.Semaphore(settings.concurrency)
        self._http: HttpClient | None = None
        self._soundcloud: SoundCloud | None = None
        self._sources: SourceSearch | None = None
        self.cache = TrackCache(settings)

    async def start(self) -> None:
        if self._http is None:
            self._http = HttpClient(
                timeout=self.settings.request_timeout, proxy=self.settings.proxy
            )
            await self._http.__aenter__()
        if self._soundcloud is None:
            self._soundcloud = SoundCloud(self.settings, self._http)
        if self._sources is None:
            self._sources = SourceSearch(self.settings, self._http, self._soundcloud)
        self.settings.download_dir.mkdir(parents=True, exist_ok=True)
        # лимит размера кеша применяем сразу при старте, а не после следующей записи
        self.cache.prune()

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.__aexit__()
            self._http = None
        self._soundcloud = None
        self._sources = None

    @property
    def http(self) -> HttpClient:
        if self._http is None:
            raise RuntimeError("Downloader is not running")
        return self._http

    def _sc(self) -> SoundCloud:
        if self._soundcloud is None:
            raise RuntimeError("Downloader is not running")
        return self._soundcloud

    def _src(self) -> SourceSearch:
        if self._sources is None:
            raise RuntimeError("Downloader is not running")
        return self._sources

    # ------------------------------------------------------------------ resolve

    def _resolved_from_link(self, entry: dict[str, Any]) -> ResolvedRequest | None:
        """Собирает ResolvedRequest по записи кеша ссылок, если все файлы ещё в кеше."""
        tracks: list[Track] = []
        for meta in entry.get("tracks") or []:
            if not isinstance(meta, dict):
                return None
            track = _track_from_meta(meta)
            if track is None or not self.cache.exists(key_for_sc_track(track.id)):
                return None
            tracks.append(track)
        if not tracks:
            return None
        return ResolvedRequest(
            tracks,
            entry.get("playlist_title"),
            playlist_artwork=entry.get("playlist_artwork"),
        )

    async def cached_resolve(self, text: str) -> ResolvedRequest | None:
        """Быстрый путь: ссылка и все её треки уже есть в кеше — сеть не нужна."""
        urls = extract_soundcloud_urls(text)
        if not urls:
            return None

        def _check() -> ResolvedRequest | None:
            entry = self.cache.get_link(urls[0])
            if not entry:
                return None
            return self._resolved_from_link(entry)

        try:
            return await asyncio.to_thread(_check)
        except Exception as exc:  # noqa: BLE001
            log.debug("Link cache unavailable (%s): %s", urls[0], exc)
            return None

    async def resolve(self, text: str) -> ResolvedRequest:
        urls = extract_soundcloud_urls(text)
        if not urls:
            raise DownloadFailedError("err_not_a_link")
        url = urls[0]
        fast = await self.cached_resolve(url)
        if fast is not None:
            log.info("Cache: link '%s' resolved without SoundCloud requests", url)
            return fast

        sc = self._sc()
        data = await sc.resolve(url)
        kind = data.get("kind")

        if kind == "track":
            try:
                track_id = int(data.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            # файл уже скачан — не дёргаем build_track/refresh_streams (перебор client_id)
            if track_id:
                cached = self.cache.get(key_for_sc_track(track_id))
                if cached is not None:
                    meta = _downloaded_meta(cached, track_id)
                    self.cache.put_link(url, {"tracks": [meta]})
                    track = _track_from_meta(meta)
                    if track is not None:
                        return ResolvedRequest([track])
            track = await sc.build_track(data)
            self._validate_track(track)
            self.cache.put_link(url, {"tracks": [_track_meta(track)]})
            return ResolvedRequest([track])

        if kind in ("playlist", "playlist-with-tracks"):
            playlist = data
            raw_tracks = await sc.fetch_playlist_tracks(playlist, self.settings.max_playlist_tracks)
            tracks: list[Track] = []
            for raw in raw_tracks:
                try:
                    # без сетевых запросов: потоки разбираются лениво при скачивании
                    tracks.append(sc.make_track(raw))
                except (KeyError, TypeError, ValueError) as exc:
                    log.info("Playlist track skipped: %s", exc)
            if not tracks:
                raise DownloadFailedError("err_empty_playlist")
            cover = _playlist_cover(playlist, tracks)
            title = playlist.get("title") or ""
            self.cache.put_link(
                url,
                {
                    "tracks": [_track_meta(t) for t in tracks],
                    "playlist_title": title,
                    "playlist_artwork": cover,
                },
            )
            return ResolvedRequest(
                tracks,
                title,
                playlist_artwork=cover,
            )

        if kind == "user":
            raise DownloadFailedError(
                "err_user_profile"
            )
        raise DownloadFailedError("err_unsupported_link")

    def _validate_track(self, track: Track) -> None:
        if not track.streamable and track.policy == "BLOCK":
            raise GeoBlockedError("err_geo_blocked")
        if track.duration and track.duration > self.settings.max_duration:
            mins = int(self.settings.max_duration // 60)
            raise TooLongError("err_too_long", minutes=mins)

    # ------------------------------------------------------------------ download

    async def download_track(self, track: Track) -> DownloadedTrack:
        self._validate_track(track)
        key = key_for_sc_track(track.id)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        async with self._sem:
            result = await self._download_track_inner(track)
        result.cache_key = key
        self.cache.put(key, result)
        return result

    async def _download_track_inner(self, track: Track) -> DownloadedTrack:
        sc = self._sc()
        work_dir = self.settings.download_dir / f"{track.id}-{uuid.uuid4().hex[:8]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            audio_path, used = await self._fetch_audio(sc, track, work_dir)
            mp3_path = await self._to_mp3(audio_path, work_dir, track)
            await self._embed_tags(mp3_path, track)
            # размер проверяем после вставки обложки/тегов — файл мог подрасти
            size = mp3_path.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError("err_file_too_big", size=f"{size / 1024 / 1024:.1f}", limit=f"{self.settings.max_file_size / 1024 / 1024:.0f}")
            result = DownloadedTrack(
                path=mp3_path,
                title=track.title,
                artist=track.uploader,
                duration=track.duration,
                size=size,
                webpage_url=track.webpage_url,
                genre=track.genre,
                artwork_url=track.artwork_url,
                description=track.description,
                played_via=used,
            )
            return result
        except BaseException:
            # чистим только при ошибке — успешный файл удаляется в release()
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    async def _fetch_audio(
        self, sc: SoundCloud, track: Track, work_dir: Path
    ) -> tuple[Path, str]:
        candidates = [s for s in track.streams if not s.is_drm and not s.is_preview]
        if not candidates:
            # Потоки из плейлиста разбираются лениво: перебираем client_id прямо сейчас.
            if await sc.refresh_streams(track):
                candidates = [s for s in track.streams if not s.is_drm and not s.is_preview]
        if not candidates:
            drm = [s for s in track.streams if s.is_drm]
            if drm:
                raise DRMProtectedError(
                    "err_drm"
                )
            raise DownloadFailedError("err_no_streams")

        errors: list[str] = []
        for stream in candidates[:6]:
            try:
                url = await sc.get_stream_url(track, stream)
            except DownloaderError as exc:
                errors.append(f"{stream.preset}: {exc}")
                continue

            try:
                if stream.is_progressive:
                    raw = work_dir / "source.bin"
                    await download_file(self.http, url, raw, headers=HLS_HEADERS)
                    return raw, f"http/{stream.preset}"
                else:
                    raw = await download_hls(
                        self.http, url, work_dir / "hls",
                        concurrency=self.settings.segment_concurrency,
                    )
                    return raw, f"hls/{stream.preset}"
            except Exception as exc:  # noqa: BLE001
                log.warning("Stream %s failed to download: %s", stream.preset, exc)
                errors.append(f"{stream.preset}: {exc}")

        raise DownloadFailedError(
            "err_stream_failed", details="; ".join(errors[:3])
        )

    async def _to_mp3(self, source: Path, work_dir: Path, track: Track) -> Path:
        if not self.settings.ffmpeg:
            raise DownloadFailedError("err_ffmpeg_missing")
        out = work_dir / "track.mp3"
        # определим, не является ли файл уже mp3 — тогда просто копируем/ремюксим без потерь
        cmd = [
            self.settings.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source),
            "-vn", "-map_metadata", "-1",
            "-codec:a", "libmp3lame", "-b:a", "192k", "-q:a", "2",
            "-id3v2_version", "3",
            str(out),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            # fallback: копируем как есть, если уже mp3
            if source.suffix.lower() == ".mp3" or _looks_like_mp3(source):
                shutil.copyfile(source, out)
                return out
            raise DownloadFailedError(
                "err_ffmpeg_convert", details=stderr.decode("utf-8", "replace")[:200]
            )
        return out

    async def _embed_tags(self, path: Path, track: Track) -> None:
        """Пишет ID3-теги и обложку через mutagen (единый модуль tags)."""
        await tag_mp3(
            path,
            title=track.title or "Unknown",
            artist=track.uploader,
            artwork_url=track.artwork_url,
            genre=track.genre,
            url=track.webpage_url,
            http=self.http,
        )

    def release(self, downloaded: DownloadedTrack) -> None:
        """Удаляет временную папку с результатом загрузки.

        Файлы, лежащие в кеше, не трогаем — кеш чистится только через ``prune``/``purge``.
        """
        try:
            if downloaded.path.is_relative_to(self.cache.dir):
                return
        except Exception:  # noqa: BLE001
            return
        shutil.rmtree(downloaded.path.parent, ignore_errors=True)

    # ------------------------------------------------------------------ внешние источники

    async def search(
        self,
        query: str,
        expected_duration: float | None = None,
        limit: int = 8,
        only_downloadable: bool = False,
    ) -> list[SearchResult]:
        """Поиск по имени на всех поддерживаемых источниках."""
        return await self._src().search(
            query,
            expected_duration=expected_duration,
            limit=limit,
            only_downloadable=only_downloadable,
        )

    async def download_external(self, result: SearchResult) -> DownloadedTrack:
        """Скачивает результат поиска через внешний источник (yt-dlp → mp3)."""
        key = key_for_url(result.url, result.title)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        async with self._sem:
            downloaded = await self._src().download(result)
        downloaded.cache_key = key
        self.cache.put(key, downloaded)
        return downloaded

    async def resolve_catalog(self, link: CatalogLink) -> CatalogCollection:
        """Список треков по ссылке Spotify / Deezer / Apple Music (без скачивания)."""
        return await fetch_catalog(self.http, link, limit=self.settings.max_playlist_tracks)

    async def download_catalog_track(self, track: CatalogTrack) -> DownloadedTrack:
        """Трек из каталога: ищем его на скачиваемых источниках и скачиваем там."""
        key = key_for_sc_track(track.id)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        for query in _alternative_queries(track):
            alt, _candidates = await self.find_alternative(
                query, expected_duration=track.duration, use_cache=True, track_title=track.title
            )
            if alt is not None:
                self.apply_source_metadata(alt, track)
                alt.cache_key = key
                self.cache.put(key, alt)
                return alt
        raise DownloadFailedError("err_catalog_not_found", title=track.display_name)

    async def download_track_or_alternative(self, track: Track) -> DownloadedTrack:
        """Скачивает трек SoundCloud; если он под DRM/недоступен — ищет на других источниках."""
        try:
            return await self.download_track(track)
        except (TooLongError, FileTooBigError):
            raise
        except DownloaderError as exc:
            log.info("Track %s not directly available (%s), searching for an alternative", track.id, exc)
            # кеш по «альтернативному» ключу: id-шник трека SoundCloud, даже если
            # файл пришёл с YouTube
            alt_key = key_for_sc_track(track.id)
            cached = self.cache.get(alt_key)
            if cached is not None:
                return cached
            for query in _alternative_queries(track):
                alt, _candidates = await self.find_alternative(
                    query, expected_duration=track.duration, use_cache=True,
                    # Передаем название трека для более точного кеша
                    track_title=track.title
                )
                if alt is not None:
                    self.apply_source_metadata(alt, track)
                    alt.cache_key = alt_key
                    self.cache.put(alt_key, alt)
                    return alt
            raise

    def apply_source_metadata(self, downloaded: DownloadedTrack, track: Track) -> None:
        """Заменяет «мусорные» метаданные внешней альтернативы (название канала YouTube)
        на чистые поля трека SoundCloud: название, исполнитель, обложка."""
        if track.title and track.title != "Без названия":
            downloaded.title = track.title
        if track.uploader:
            downloaded.artist = track.uploader
        if track.artwork_url:
            downloaded.artwork_url = track.artwork_url
        if track.duration:
            downloaded.duration = track.duration
        # файл из кеша уже с тегами — не трогаем общий файл кеша
        if downloaded.path.is_relative_to(self.cache.dir):
            return
        # перезаписываем ID3-теги файла (yt-dlp проставил туда канал YouTube)
        try:
            from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1

            try:
                tags = ID3(str(downloaded.path))
            except ID3NoHeaderError:
                return
            tags.delall("TIT2")
            tags.delall("TPE1")
            tags.add(TIT2(encoding=3, text=downloaded.title or "Unknown"))
            if downloaded.artist:
                tags.add(TPE1(encoding=3, text=downloaded.artist))
            tags.save(str(downloaded.path))
        except Exception as exc:  # noqa: BLE001
            log.debug("Failed to rewrite ID3 tags for %s: %s", downloaded.path, exc)

    async def fetch_bytes(self, url: str, timeout: float = 20.0) -> bytes:
        """Скачивает небольшой файл (например, обложку) обычным HTTP-запросом."""
        return await self.http.get_bytes(
            url, headers={"User-Agent": BROWSER_UA, "Accept": "image/*,*/*"}, timeout=timeout
        )

    async def find_alternative(
        self, query: str, expected_duration: float | None = None, use_cache: bool = True,
        track_title: str | None = None
    ) -> tuple[DownloadedTrack | None, list[SearchResult]]:
        """Пробует найти и скачать трек на других источниках.

        Возвращает (скачанное или None, список кандидатов).
        """
        candidates = await self.search(
            query, expected_duration=expected_duration, limit=6, only_downloadable=True
        )
        # лучшие сначала; SoundCloud-перезаливы предпочитаем при равном счёте,
        # потому что они скачиваются нашим собственным клиентом без yt-dlp
        ordered = sorted(candidates, key=lambda r: (-r.score, r.source != "soundcloud"))
        for cand in ordered[:4]:
            if use_cache:
                cached = self.cache.get(key_for_url(cand.url, title=track_title or cand.title))
                if cached is not None:
                    return cached, candidates
            try:
                downloaded = await self.download_external(cand)
                return downloaded, candidates
            except DownloaderError as exc:
                log.info("Candidate %s (%s) failed to download: %s", cand.url, cand.source, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                log.warning("Candidate %s crashed: %s", cand.url, exc)
                continue
        return None, candidates


def _alternative_queries(track: Track) -> list[str]:
    """Варианты поискового запроса для подмены недоступного трека."""
    title = (track.title or "").strip()
    uploader = (track.uploader or "").strip()
    if not title or title == "Без названия":
        return []
    queries: list[str] = []
    if uploader:
        queries.append(f"{uploader} {title}")
    queries.append(title)
    # если в названии уже есть исполнитель — без дублирования
    if uploader and uploader.lower() in title.lower():
        queries = [title]
    seen: set[str] = set()
    return [q for q in queries if q and not (q.lower() in seen or seen.add(q.lower()))]


def _looks_like_mp3(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(3)
    except OSError:
        return False
    if len(head) >= 3 and head[:3] == b"ID3":
        return True
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
