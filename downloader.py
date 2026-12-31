"""Оркестратор загрузки: ссылка → трек → поток → файл mp3 с тегами."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings
from cache import TrackCache, key_for_sc_track, key_for_url
from errors import (
    DRMProtectedError,
    DownloadFailedError,
    DownloaderError,
    FileTooBigError,
    GeoBlockedError,
    NotFoundError,
    PrivateTrackError,
    RateLimitError,
    TooLongError,
)
from hls import HLS_HEADERS, download_file, download_hls
from models import DownloadedTrack
from net import HttpClient
from soundcloud import Playlist, SoundCloud, StreamCandidate, Track, extract_soundcloud_urls
from sources import BROWSER_UA, SearchResult, SourceSearch

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ResolvedRequest:
    """Результат разбора ссылки: треки и, возможно, название/обложка плейлиста."""
    tracks: list[Track]
    playlist_title: str | None = None
    playlist_artwork: str | None = None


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

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.__aexit__()
            self._http = None
        self._soundcloud = None
        self._sources = None

    @property
    def http(self) -> HttpClient:
        if self._http is None:
            raise RuntimeError("Downloader не запущен")
        return self._http

    def _sc(self) -> SoundCloud:
        if self._soundcloud is None:
            raise RuntimeError("Downloader не запущен")
        return self._soundcloud

    def _src(self) -> SourceSearch:
        if self._sources is None:
            raise RuntimeError("Downloader не запущен")
        return self._sources

    # ------------------------------------------------------------------ resolve

    async def resolve(self, text: str) -> ResolvedRequest:
        urls = extract_soundcloud_urls(text)
        if not urls:
            raise DownloadFailedError("Не вижу ссылку на SoundCloud.")
        sc = self._sc()
        data = await sc.resolve(urls[0])
        kind = data.get("kind")

        if kind == "track":
            track = await sc.build_track(data)
            self._validate_track(track)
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
                    log.info("Трек из плейлиста пропущен: %s", exc)
            if not tracks:
                raise DownloadFailedError("В плейлисте нет доступных треков.")
            cover = _playlist_cover(playlist, tracks)
            return ResolvedRequest(
                tracks,
                playlist.get("title") or "Плейлист",
                playlist_artwork=cover,
            )

        if kind == "user":
            raise DownloadFailedError(
                "Ссылки на профиль пока не поддерживаются — пришлите ссылку на трек или плейлист."
            )
        raise DownloadFailedError("Эта ссылка SoundCloud не поддерживается.")

    def _validate_track(self, track: Track) -> None:
        if not track.streamable and track.policy == "BLOCK":
            raise GeoBlockedError("Трек недоступен для прослушивания.")
        if track.duration and track.duration > self.settings.max_duration:
            mins = int(self.settings.max_duration // 60)
            raise TooLongError(f"Трек длиннее {mins} мин — такое не отправляю.")

    # ------------------------------------------------------------------ download

    async def download_track(self, track: Track) -> DownloadedTrack:
        self._validate_track(track)
        cached = self.cache.get(key_for_sc_track(track.id))
        if cached is not None:
            return cached
        async with self._sem:
            result = await self._download_track_inner(track)
        self.cache.put(key_for_sc_track(track.id), result)
        return result

    async def _download_track_inner(self, track: Track) -> DownloadedTrack:
        sc = self._sc()
        work_dir = self.settings.download_dir / f"{track.id}-{uuid.uuid4().hex[:8]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            audio_path, used = await self._fetch_audio(sc, track, work_dir)
            mp3_path = await self._to_mp3(audio_path, work_dir, track)
            size = mp3_path.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError(
                    f"Файл {size / 1024 / 1024:.1f} МБ больше лимита "
                    f"{self.settings.max_file_size / 1024 / 1024:.0f} МБ."
                )
            await self._embed_tags(mp3_path, track)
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
                    "Трек отдаётся только в защищённом потоке (DRM) и не поддаётся обычному скачиванию."
                )
            raise DownloadFailedError("У трека нет доступных потоков.")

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
                log.warning("Поток %s не скачался: %s", stream.preset, exc)
                errors.append(f"{stream.preset}: {exc}")

        raise DownloadFailedError(
            "Не удалось скачать поток. " + ("; ".join(errors[:3]) if errors else "")
        )

    async def _to_mp3(self, source: Path, work_dir: Path, track: Track) -> Path:
        if not self.settings.ffmpeg:
            raise DownloadFailedError("ffmpeg не найден — нечем конвертировать в mp3.")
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
                "ffmpeg не смог сконвертировать файл: " + stderr.decode("utf-8", "replace")[:200]
            )
        return out

    async def _embed_tags(self, path: Path, track: Track) -> None:
        """Пишет ID3-теги и обложку через mutagen (без ffmpeg, если он не нужен)."""
        try:
            from mutagen.id3 import APIC, ID3, TIT2, TPE1, TALB, TCON, COMM, ID3NoHeaderError
        except ImportError:
            return

        def _write() -> None:
            try:
                tags = ID3(str(path))
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("TIT2")
            tags.delall("TPE1")
            tags.delall("TCON")
            tags.add(TIT2(encoding=3, text=track.title or "Unknown"))
            if track.uploader:
                tags.add(TPE1(encoding=3, text=track.uploader))
            if track.genre:
                tags.add(TCON(encoding=3, text=track.genre))
            tags.add(COMM(encoding=3, lang="eng", desc="URL", text=track.webpage_url or ""))
            if track.artwork_url:
                try:
                    import urllib.request

                    with urllib.request.urlopen(track.artwork_url, timeout=10) as resp:
                        img = resp.read()
                    if img:
                        mime = "image/png" if track.artwork_url.lower().endswith(".png") else "image/jpeg"
                        tags.delall("APIC")
                        tags.add(APIC(
                            encoding=3, mime=mime, type=3, desc="Cover", data=img
                        ))
                except Exception:  # noqa: BLE001
                    pass
            tags.save(str(path))

        await asyncio.to_thread(_write)

    @staticmethod
    def release(downloaded: DownloadedTrack) -> None:
        """Удаляет временную папку с результатом загрузки."""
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
        cached = self.cache.get(key_for_url(result.url))
        if cached is not None:
            return cached
        async with self._sem:
            downloaded = await self._src().download(result)
        self.cache.put(key_for_url(result.url), downloaded)
        return downloaded

    async def download_track_or_alternative(self, track: Track) -> DownloadedTrack:
        """Скачивает трек SoundCloud; если он под DRM/недоступен — ищет на других источниках."""
        try:
            return await self.download_track(track)
        except (TooLongError, FileTooBigError):
            raise
        except DownloaderError as exc:
            log.info("Трек %s недоступен напрямую (%s), ищу альтернативу", track.id, exc)
            # кеш по «альтернативному» ключу: id-шник трека SoundCloud, даже если
            # файл пришёл с YouTube
            alt_key = key_for_sc_track(track.id)
            cached = self.cache.get(alt_key)
            if cached is not None:
                return cached
            for query in _alternative_queries(track):
                alt, _candidates = await self.find_alternative(
                    query, expected_duration=track.duration, use_cache=True
                )
                if alt is not None:
                    self.apply_source_metadata(alt, track)
                    self.cache.put(alt_key, alt)
                    return alt
            raise

    @staticmethod
    def apply_source_metadata(downloaded: DownloadedTrack, track: Track) -> None:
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
            log.debug("Не удалось перезаписать ID3-теги для %s: %s", downloaded.path, exc)

    async def fetch_bytes(self, url: str, timeout: float = 20.0) -> bytes:
        """Скачивает небольшой файл (например, обложку) обычным HTTP-запросом."""
        return await self.http.get_bytes(
            url, headers={"User-Agent": BROWSER_UA, "Accept": "image/*,*/*"}, timeout=timeout
        )

    async def find_alternative(
        self, query: str, expected_duration: float | None = None, use_cache: bool = True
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
                cached = self.cache.get(key_for_url(cand.url))
                if cached is not None:
                    return cached, candidates
            try:
                downloaded = await self.download_external(cand)
                return downloaded, candidates
            except DownloaderError as exc:
                log.info("Кандидат %s (%s) не скачался: %s", cand.url, cand.source, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                log.warning("Кандидат %s упал: %s", cand.url, exc)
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
        return head[:3] == b"ID3" or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    except OSError:
        return False
