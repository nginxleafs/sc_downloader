"""Поиск и скачивание музыки с внешних источников.

Два класса источников:

  * **скачиваемые целиком** — SoundCloud (перезаливы, наш API-клиент), Audius
    (полный поток 320 kbps), Rutube / Dailymotion / YouTube (через yt-dlp);
  * **каталоги** — Spotify, Deezer, iTunes. Из них напрямую можно получить только
    30-секундное превью, зато метаданные точные. Когда пользователь выбирает
    результат из каталога, бот сначала ищет полную версию по «исполнитель + название»
    на скачиваемых источниках, и только если не нашёл — отдаёт превью.

Все файлы конвертируются в mp3 192 kbps через ffmpeg и получают ID3-теги.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import shutil
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yt_dlp

from config import Settings
from errors import DownloaderError, FileTooBigError
from models import DownloadedTrack
from net import HttpClient
from soundcloud import SoundCloud
from tags import tag_mp3

log = logging.getLogger(__name__)

SOURCE_LABELS = {
    "soundcloud": "SoundCloud",
    "audius": "Audius",
    "rutube": "Rutube",
    "dailymotion": "Dailymotion",
    "youtube": "YouTube",
    "spotify": "Spotify",
    "deezer": "Deezer",
    "itunes": "Apple Music",
}
SOURCE_EMOJI = {
    "soundcloud": "☁️",
    "audius": "🟠",
    "rutube": "🟣",
    "dailymotion": "🎬",
    "youtube": "▶️",
    "spotify": "🟢",
    "deezer": "🎵",
    "itunes": "🍎",
}

# Источники, откуда можно скачать трек целиком
DOWNLOADABLE_SOURCES = {"soundcloud", "audius", "rutube", "dailymotion", "youtube"}
# Каталоги: точные метаданные + превью 30 с
CATALOG_SOURCES = {"spotify", "deezer", "itunes"}

# Spotify: anonymous-токен берётся со страницы embed, поиск идёт через
# persisted query «searchSuggestions» (тот же запрос, что делает веб-плеер).
SPOTIFY_SEARCH_HASH = "384b40abf8539c17d0627bc004f87b92b98bead65ff7173f68895633c66b1c06"
SPOTIFY_PATHFINDER = "https://api-partner.spotify.com/pathfinder/v1/query"
SPOTIFY_TOKEN_PAGE = "https://open.spotify.com/embed/track/4cOdK2wGLETKBW3PvgPWqT"

AUDIUS_API = "https://api.audius.co/v1"
AUDIUS_APP_NAME = "sc_downloader_bot"

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(slots=True)
class SearchResult:
    source: str
    url: str
    title: str
    artist: str = ""
    duration: float | None = None
    thumbnail: str | None = None
    score: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)

    @property
    def emoji(self) -> str:
        return SOURCE_EMOJI.get(self.source, "🔊")

    @property
    def is_downloadable(self) -> bool:
        return self.source in DOWNLOADABLE_SOURCES

    @property
    def is_catalog(self) -> bool:
        return self.source in CATALOG_SOURCES


# ------------------------------------------------------------------ нормализация

# Простая транслитерация кириллицы: позволяет сравнивать «kino» ↔ «кино»
_TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _translit(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if "Ѐ" <= ch <= "ӿ":
            out.append(_TRANSLIT_MAP.get(ch.lower(), ch))
        else:
            out.append(ch)
    return "".join(out)


def _norm(text: str | None) -> str:
    """Нормализация для сравнения: юникод (кириллица и пр.) сохраняется."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).casefold()
    s = re.sub(r"[\W_]+", " ", s, flags=re.UNICODE).strip()
    return s


def _score_pair(q: str, t: str, duration: float | None, expected_duration: float | None) -> float:
    sim = difflib.SequenceMatcher(None, q, t).ratio()
    q_tokens = [w for w in q.split() if len(w) > 1]
    overlap = sum(1 for w in q_tokens if w in t) / max(1, len(q_tokens))
    score = 0.55 * sim + 0.45 * overlap
    if q and q in t:
        score = max(score, 0.85)
    if expected_duration and duration:
        diff = abs(duration - expected_duration)
        if diff <= 5:
            score += 0.30
        elif diff <= 15:
            score += 0.15
        elif diff <= 30:
            score += 0.05
        elif diff > 120:
            score -= 0.30
    return score


def score_result(query: str, title: str, duration: float | None, expected_duration: float | None) -> float:
    q = _norm(query)
    t = _norm(title)
    if not q or not t:
        return 0.0
    score = _score_pair(q, t, duration, expected_duration)
    # для смешанных запросов (kino ↔ кино) сравниваем ещё и транслит
    q_t = _norm(_translit(q))
    t_t = _norm(_translit(t))
    if q_t != q or t_t != t:
        if q_t and t_t:
            score = max(score, _score_pair(q_t, t_t, duration, expected_duration))
    return max(0.0, min(1.5, score))


class SourceSearch:
    """Поиск и скачивание с внешних источников."""

    def __init__(self, settings: Settings, http: HttpClient, sc: SoundCloud):
        self.settings = settings
        self.http = http
        self.sc = sc
        # yt-dlp: ограничиваем число одновременных запусков (каждый создаёт свой YoutubeDL)
        self._ytdlp_lock = asyncio.Semaphore(max(1, settings.concurrency))
        # кеш anonymous-токена Spotify
        self._sp_token: str | None = None
        self._sp_token_exp: float = 0.0  # unix ms
        self._sp_lock = asyncio.Lock()

    # -------------------------------------------------------------- поиск

    async def search(
        self,
        query: str,
        expected_duration: float | None = None,
        limit: int = 8,
        only_downloadable: bool = False,
    ) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        # (корутина, таймаут в секундах): медленный источник не должен вешать поиск целиком
        searchers: list[tuple[Any, float]] = [
            (self._search_soundcloud(query), 15.0),
            (self._search_audius(query), 15.0),
            (self._search_rutube(query), 15.0),
            (self._search_dailymotion(query), 15.0),
            (self._search_youtube(query), 20.0),
        ]
        if not only_downloadable:
            searchers += [
                (self._search_spotify(query), 15.0),
                (self._search_deezer(query), 15.0),
                (self._search_itunes(query), 15.0),
            ]

        async def _run(coro: Any, timeout: float) -> list[SearchResult]:
            try:
                return await asyncio.wait_for(coro, timeout=timeout)
            except asyncio.TimeoutError:
                log.debug("Поиск: источник не ответил за %.0f с", timeout)
                return []
            except Exception as exc:  # noqa: BLE001
                log.debug("Поиск: источник упал: %s", exc)
                return []

        raw_lists = await asyncio.gather(*(_run(c, t) for c, t in searchers))

        merged: list[SearchResult] = []
        seen: set[str] = set()
        for chunk in raw_lists:
            if isinstance(chunk, Exception):
                log.debug("Поиск: источник упал: %s", chunk)
                continue
            for r in chunk:
                if r.url in seen:
                    continue
                seen.add(r.url)
                merged.append(r)

        max_dur = self.settings.max_duration
        scored: list[SearchResult] = []
        for r in merged:
            if r.duration and r.duration > max_dur:
                continue
            if expected_duration and r.duration:
                if abs(r.duration - expected_duration) > max(90.0, expected_duration * 0.35):
                    continue
            # сравниваем запрос и с названием, и с «исполнитель + название»:
            # у каталогов (Spotify/Deezer/iTunes) название часто без исполнителя
            r.score = max(
                score_result(query, r.title, r.duration, expected_duration),
                score_result(
                    query, f"{r.artist} {r.title}", r.duration, expected_duration
                ) if r.artist else 0.0,
            )
            if r.score < 0.45:
                continue
            scored.append(r)

        # лучшие сверху; при равном счёте — сначала скачиваемые источники
        scored.sort(key=lambda r: (-r.score, not r.is_downloadable, -len(r.title)))

        # Разнообразие: не даём одному источнику забить весь список
        # (например, у Dailymotion десятки одинаковых роликов).
        per_source: dict[str, int] = {}
        picked: list[SearchResult] = []
        rest: list[SearchResult] = []
        for r in scored:
            if per_source.get(r.source, 0) < 2:
                per_source[r.source] = per_source.get(r.source, 0) + 1
                picked.append(r)
            else:
                rest.append(r)
        for r in rest:
            if len(picked) >= limit:
                break
            picked.append(r)
        picked = picked[:limit]
        picked.sort(key=lambda r: (-r.score, not r.is_downloadable, -len(r.title)))
        return picked

    async def _search_soundcloud(self, query: str) -> list[SearchResult]:
        try:
            tracks = await self.sc.search_tracks(query, limit=10)
        except Exception as exc:  # noqa: BLE001
            log.debug("SoundCloud search error: %s", exc)
            return []
        out: list[SearchResult] = []
        for raw in tracks:
            # transcodings в ответе поиска часто пусты/только DRM — не фильтруем по ним,
            # потоки подберёт build_track/refresh_streams при скачивании
            if raw.get("streamable") is False or raw.get("policy") == "BLOCK":
                continue
            duration = (raw.get("duration") or raw.get("full_duration") or 0) / 1000 or None
            out.append(
                SearchResult(
                    source="soundcloud",
                    url=raw.get("permalink_url") or f"https://soundcloud.com/tracks/{raw.get('id')}",
                    title=raw.get("title") or "Без названия",
                    artist=(raw.get("user") or {}).get("username") or "",
                    duration=duration,
                    thumbnail=raw.get("artwork_url"),
                    extra={"raw": raw},
                )
            )
        return out

    async def _search_audius(self, query: str) -> list[SearchResult]:
        try:
            status, data = await self.http.get_json(
                f"{AUDIUS_API}/tracks/search",
                params={"query": query, "app_name": AUDIUS_APP_NAME, "limit": 10},
                raise_for_status=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Audius search error: %s", exc)
            return []
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[SearchResult] = []
        for t in data.get("data") or []:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            art = t.get("artwork") or {}
            thumb = art.get("480x480") or art.get("150x150") if isinstance(art, dict) else None
            user = t.get("user") or {}
            out.append(
                SearchResult(
                    source="audius",
                    url=f"https://audius.co{t.get('permalink') or '/' + str(t.get('id'))}",
                    title=t.get("title") or "",
                    artist=user.get("name") or user.get("handle") or "",
                    duration=_to_float(t.get("duration")),
                    thumbnail=thumb,
                    extra={"audius_id": t.get("id")},
                )
            )
        return out

    async def _search_rutube(self, query: str) -> list[SearchResult]:
        try:
            status, data = await self.http.get_json(
                "https://rutube.ru/api/search/video/",
                params={"query": query},
                raise_for_status=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Rutube search error: %s", exc)
            return []
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[SearchResult] = []
        for item in (data.get("results") or [])[:15]:
            if not isinstance(item, dict) or item.get("is_deleted") or item.get("is_hidden"):
                continue
            url = item.get("video_url")
            if not url:
                continue
            author = item.get("author") or {}
            out.append(
                SearchResult(
                    source="rutube",
                    url=url,
                    title=item.get("title") or "",
                    artist=author.get("name") or "",
                    duration=_to_float(item.get("duration")),
                    thumbnail=item.get("thumbnail_url"),
                )
            )
        return out

    async def _search_dailymotion(self, query: str) -> list[SearchResult]:
        try:
            status, data = await self.http.get_json(
                "https://api.dailymotion.com/videos",
                params={
                    "search": query,
                    "fields": "id,title,duration,url,thumbnail_360_url,owner.screenname",
                    "limit": 15,
                    "explicit": "false",
                },
                raise_for_status=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Dailymotion search error: %s", exc)
            return []
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[SearchResult] = []
        for item in data.get("list") or []:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            out.append(
                SearchResult(
                    source="dailymotion",
                    url=item["url"],
                    title=item.get("title") or "",
                    artist=item.get("owner.screenname") or "",
                    duration=_to_float(item.get("duration")),
                    thumbnail=item.get("thumbnail_360_url"),
                )
            )
        return out

    async def _search_youtube(self, query: str) -> list[SearchResult]:
        async with self._ytdlp_lock:
            entries = await asyncio.to_thread(self._ytdlp_search, query, 10)
        out: list[SearchResult] = []
        for e in entries:
            vid = e.get("id")
            if not vid:
                continue
            url = e.get("webpage_url") or e.get("url") or f"https://www.youtube.com/watch?v={vid}"
            out.append(
                SearchResult(
                    source="youtube",
                    url=url,
                    title=e.get("title") or "",
                    artist=e.get("uploader") or e.get("channel") or "",
                    duration=_to_float(e.get("duration")),
                    thumbnail=e.get("thumbnails", [{}])[-1].get("url") if e.get("thumbnails") else None,
                )
            )
        return out

    # -------------------------------------------------------------- Spotify

    async def _get_spotify_token(self, force: bool = False) -> str | None:
        """Anonymous-токен Spotify из страницы embed (живёт ~1 час)."""
        async with self._sp_lock:
            now_ms = time.time() * 1000
            if not force and self._sp_token and now_ms < self._sp_token_exp - 60_000:
                return self._sp_token
            try:
                status, html = await self.http.get_text(
                    SPOTIFY_TOKEN_PAGE, headers={"User-Agent": BROWSER_UA}
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("Spotify token page error: %s", exc)
                return self._sp_token
            if status != 200:
                return self._sp_token
            m = re.search(
                r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S
            )
            if not m:
                return self._sp_token
            try:
                data = json.loads(m.group(1))
                session = (
                    data.get("props", {})
                    .get("pageProps", {})
                    .get("state", {})
                    .get("settings", {})
                    .get("session")
                    or {}
                )
            except Exception:  # noqa: BLE001
                return self._sp_token
            token = session.get("accessToken")
            exp = session.get("accessTokenExpirationTimestampMs") or 0
            if token:
                self._sp_token = token
                self._sp_token_exp = float(exp or (now_ms + 1800_000))
                log.info("Spotify: получен anonymous-токен (живёт %d с)", int((self._sp_token_exp - now_ms) / 1000))
            return self._sp_token

    async def _search_spotify(self, query: str) -> list[SearchResult]:
        token = await self._get_spotify_token()
        if not token:
            return []
        variables = json.dumps({"query": query, "limit": 10}, ensure_ascii=False)
        extensions = json.dumps(
            {"persistedQuery": {"version": 1, "sha256Hash": SPOTIFY_SEARCH_HASH}}
        )
        params = {"operationName": "searchSuggestions", "variables": variables, "extensions": extensions}
        data: Any = None
        for attempt in (0, 1):
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Origin": "https://open.spotify.com",
                "Referer": "https://open.spotify.com/",
                "User-Agent": BROWSER_UA,
            }
            try:
                status, data = await self.http.get_json(
                    SPOTIFY_PATHFINDER, params=params, headers=headers, raise_for_status=False
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("Spotify search error: %s", exc)
                return []
            if status == 200 and isinstance(data, dict):
                break
            if status in (401, 403) and attempt == 0:
                token = await self._get_spotify_token(force=True)
                if not token:
                    return []
                continue
            return []
        else:
            return []

        out: list[SearchResult] = []
        search_v2 = (data.get("data") or {}).get("searchV2") or {}
        items = (search_v2.get("topResultsV2") or {}).get("itemsV2") or []
        for it in items:
            d = (it.get("item") or {}).get("data") or {}
            if d.get("__typename") != "Track":
                continue
            sid = d.get("id")
            title = d.get("name")
            if not sid or not title:
                continue
            artists = [
                (a.get("profile") or {}).get("name")
                for a in (d.get("artists") or {}).get("items") or []
            ]
            artists = [a for a in artists if a]
            dur_ms = (d.get("duration") or {}).get("totalMilliseconds")
            thumb = None
            try:
                sources = d["albumOfTrack"]["coverArt"]["sources"]
                if sources:
                    thumb = max(sources, key=lambda s: s.get("width") or 0).get("url")
            except Exception:  # noqa: BLE001
                pass
            out.append(
                SearchResult(
                    source="spotify",
                    url=f"https://open.spotify.com/track/{sid}",
                    title=title,
                    artist=", ".join(artists),
                    duration=_to_float(dur_ms / 1000) if dur_ms else None,
                    thumbnail=thumb,
                    extra={"spotify_id": sid},
                )
            )
        return out

    async def _spotify_track_preview(self, track_id: str) -> str | None:
        """Ссылка на 30-секундное превью из embed-страницы трека."""
        try:
            status, html = await self.http.get_text(
                f"https://open.spotify.com/embed/track/{track_id}",
                headers={"User-Agent": BROWSER_UA},
            )
        except Exception:  # noqa: BLE001
            return None
        if status != 200:
            return None
        m = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S
        )
        if not m:
            return None
        try:
            data = json.loads(m.group(1))
            entity = data["props"]["pageProps"]["state"]["data"]["entity"]
            return (entity.get("audioPreview") or {}).get("url")
        except Exception:  # noqa: BLE001
            return None

    # -------------------------------------------------------------- Deezer

    async def _search_deezer(self, query: str) -> list[SearchResult]:
        try:
            status, data = await self.http.get_json(
                "https://api.deezer.com/search",
                params={"q": query, "limit": 15},
                raise_for_status=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Deezer search error: %s", exc)
            return []
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[SearchResult] = []
        for t in data.get("data") or []:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            artist = (t.get("artist") or {}).get("name") or ""
            cover = (t.get("album") or {}).get("cover_medium")
            out.append(
                SearchResult(
                    source="deezer",
                    url=t.get("link") or f"https://www.deezer.com/track/{t['id']}",
                    title=t.get("title") or "",
                    artist=artist,
                    duration=_to_float(t.get("duration")),
                    thumbnail=cover,
                    extra={"deezer_id": t.get("id"), "preview_url": t.get("preview")},
                )
            )
        return out

    async def _deezer_preview(self, track_id: Any) -> str | None:
        try:
            status, data = await self.http.get_json(
                f"https://api.deezer.com/track/{track_id}", raise_for_status=False
            )
        except Exception:  # noqa: BLE001
            return None
        if status == 200 and isinstance(data, dict):
            return data.get("preview")
        return None

    # -------------------------------------------------------------- iTunes / Apple Music

    async def _search_itunes(self, query: str) -> list[SearchResult]:
        try:
            status, data = await self.http.get_json(
                "https://itunes.apple.com/search",
                params={"term": query, "entity": "song", "limit": 15},
                raise_for_status=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("iTunes search error: %s", exc)
            return []
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[SearchResult] = []
        for t in data.get("results") or []:
            if not isinstance(t, dict) or t.get("kind") != "song":
                continue
            tid = t.get("trackId")
            if not tid:
                continue
            ms = t.get("trackTimeMillis")
            out.append(
                SearchResult(
                    source="itunes",
                    url=t.get("trackViewUrl") or f"https://music.apple.com/song/{tid}",
                    title=t.get("trackName") or "",
                    artist=t.get("artistName") or "",
                    duration=_to_float(ms / 1000) if ms else None,
                    thumbnail=t.get("artworkUrl100"),
                    extra={"itunes_id": tid, "preview_url": t.get("previewUrl")},
                )
            )
        return out

    async def _itunes_preview(self, track_id: Any) -> str | None:
        try:
            status, data = await self.http.get_json(
                "https://itunes.apple.com/lookup",
                params={"id": track_id, "entity": "song"},
                raise_for_status=False,
            )
        except Exception:  # noqa: BLE001
            return None
        if status == 200 and isinstance(data, dict):
            for r in data.get("results") or []:
                if isinstance(r, dict) and r.get("previewUrl"):
                    return r["previewUrl"]
        return None

    # -------------------------------------------------------------- скачивание

    async def download(self, result: SearchResult) -> DownloadedTrack:
        """Скачивает результат поиска и конвертирует в mp3."""
        if result.source == "soundcloud" and result.extra.get("raw"):
            return await self._download_soundcloud(result)
        if result.source == "audius" and result.extra.get("audius_id"):
            return await self._download_audius(result)
        if result.is_catalog:
            return await self._download_catalog(result)
        return await self._download_ytdlp(result)

    async def _download_catalog(self, result: SearchResult) -> DownloadedTrack:
        """Каталог (Spotify/Deezer/iTunes): ищем полную версию на скачиваемых источниках,
        иначе отдаём 30-секундное превью."""
        query = f"{result.artist} {result.title}".strip()
        try:
            candidates = await self.search(
                query, expected_duration=result.duration, limit=8, only_downloadable=True
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Каталог → поиск полной версии: %s", exc)
            candidates = []

        for cand in candidates:
            if cand.score < 0.45:
                continue
            if abs(cand.score - max(c.score for c in candidates)) > 0.45:
                break
            try:
                track = await self.download(cand)
            except DownloaderError as exc:
                log.info("Каталог %s: кандидат %s не скачался: %s", result.source, cand.url, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                log.warning("Каталог %s: кандидат %s упал: %s", result.source, cand.url, exc)
                continue
            track.title = track.title or result.title
            # пользователь выбрал Spotify/Deezer — источником показываем его,
            # а фактический канал скачивания сохраняем в played_via
            track.played_via = f"{result.source}<-{track.source}"
            track.source = result.source
            return track

        # полной версии не нашли — отдаём превью
        preview_url = await self._catalog_preview_url(result)
        if not preview_url:
            raise DownloaderError(
                f"{result.label}: полная версия не найдена, а превью недоступно."
            )
        work_dir = self.settings.download_dir / f"prev-{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            raw = work_dir / "preview.bin"
            await self._http_download(preview_url, raw, timeout=60.0)
            mp3 = await self._ffmpeg_to_mp3(raw, work_dir / "track.mp3")
            await tag_mp3(
                mp3,
                title=result.title,
                artist=result.artist,
                artwork_url=result.thumbnail,
                http=self.http,
            )
            size = mp3.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError("Превью больше лимита файла.")
            return DownloadedTrack(
                path=mp3,
                title=result.title,
                artist=result.artist,
                duration=30.0,
                size=size,
                webpage_url=result.url,
                description=None,
                artwork_url=result.thumbnail,
                played_via=f"{result.source}-preview",
                source=result.source,
                preview=True,
            )
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    async def _catalog_preview_url(self, result: SearchResult) -> str | None:
        url = result.extra.get("preview_url")
        if result.source == "spotify":
            sid = result.extra.get("spotify_id")
            if sid:
                url = await self._spotify_track_preview(sid)
        elif result.source == "deezer":
            did = result.extra.get("deezer_id")
            if did:
                url = await self._deezer_preview(did) or url
        elif result.source == "itunes":
            tid = result.extra.get("itunes_id")
            if tid:
                url = await self._itunes_preview(tid) or url
        return url

    async def _download_audius(self, result: SearchResult) -> DownloadedTrack:
        """Audius отдаёт полный трек (обычно 320 kbps mp3) напрямую."""
        audius_id = result.extra.get("audius_id")
        work_dir = self.settings.download_dir / f"aud-{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            raw = work_dir / "source.bin"
            await self._http_download(
                f"{AUDIUS_API}/tracks/{audius_id}/stream",
                raw,
                params={"app_name": AUDIUS_APP_NAME},
                timeout=120.0,
                headers={"User-Agent": BROWSER_UA},
            )
            mp3 = await self._ffmpeg_to_mp3(raw, work_dir / "track.mp3")
            await tag_mp3(
                mp3,
                title=result.title,
                artist=result.artist,
                artwork_url=result.thumbnail,
                http=self.http,
            )
            size = mp3.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError(
                    f"Файл {size / 1024 / 1024:.1f} МБ больше лимита "
                    f"{self.settings.max_file_size / 1024 / 1024:.0f} МБ."
                )
            return DownloadedTrack(
                path=mp3,
                title=result.title,
                artist=result.artist,
                duration=result.duration,
                size=size,
                webpage_url=result.url,
                artwork_url=result.thumbnail,
                played_via="audius",
                source="audius",
            )
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    async def _download_ytdlp(self, result: SearchResult) -> DownloadedTrack:
        work_dir = self.settings.download_dir / f"ext-{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            async with self._ytdlp_lock:
                info = await asyncio.to_thread(self._ytdlp_download, result.url, work_dir)
            mp3s = sorted(work_dir.glob("*.mp3"), key=lambda p: p.stat().st_size, reverse=True)
            if not mp3s:
                raise DownloaderError(f"{result.label}: не удалось получить mp3.")
            path = mp3s[0]
            size = path.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError(
                    f"Файл {size / 1024 / 1024:.1f} МБ больше лимита "
                    f"{self.settings.max_file_size / 1024 / 1024:.0f} МБ."
                )
            duration = _to_float(info.get("duration")) or result.duration
            title = info.get("title") or result.title
            artist = (
                info.get("artist")
                or info.get("uploader")
                or info.get("channel")
                or result.artist
                or ""
            )
            return DownloadedTrack(
                path=path,
                title=title,
                artist=artist,
                duration=duration,
                size=size,
                webpage_url=info.get("webpage_url") or result.url,
                description=info.get("description"),
                played_via=result.source,
                source=result.source,
            )
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    async def _download_soundcloud(self, result: SearchResult) -> DownloadedTrack:
        """Скачивает SoundCloud-результат поиска нашим штатным клиентом."""

        raw = result.extra.get("raw") or {}
        work_dir = self.settings.download_dir / f"ext-{uuid.uuid4().hex[:10]}"
        try:
            track = await self.sc.build_track(raw)
            if not any(not s.is_drm and not s.is_preview for s in track.streams):
                raise DownloaderError("Поток недоступен (DRM).")
            audio_path, _used = await self._fetch_soundcloud_audio(track, work_dir)
            mp3 = await self._ffmpeg_to_mp3(audio_path, work_dir / "track.mp3")
            await tag_mp3(
                mp3,
                title=track.title,
                artist=track.uploader,
                artwork_url=track.artwork_url,
                genre=track.genre,
                url=track.webpage_url,
                http=self.http,
            )
            size = mp3.stat().st_size
            if size > self.settings.max_file_size:
                raise FileTooBigError(
                    f"Файл {size / 1024 / 1024:.1f} МБ больше лимита "
                    f"{self.settings.max_file_size / 1024 / 1024:.0f} МБ."
                )
            return DownloadedTrack(
                path=mp3,
                title=track.title,
                artist=track.uploader,
                duration=track.duration,
                size=size,
                webpage_url=track.webpage_url,
                genre=track.genre,
                artwork_url=track.artwork_url,
                description=track.description,
                played_via="soundcloud",
                source="soundcloud",
            )
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

    async def _fetch_soundcloud_audio(self, track, work_dir: Path):
        """Скачивает аудио трека через HLS или прямой поток (как в Downloader)."""
        from hls import HLS_HEADERS, download_file, download_hls

        candidates = [s for s in track.streams if not s.is_drm and not s.is_preview]
        if not candidates:
            raise DownloaderError("У трека нет доступных потоков.")
        last_err: Exception | None = None
        for stream in candidates[:4]:
            try:
                url = await self.sc.get_stream_url(track, stream)
                if stream.is_progressive:
                    raw = work_dir / "source.bin"
                    await download_file(self.http, url, raw, headers=HLS_HEADERS)
                    return raw, stream.preset
                raw = await download_hls(
                    self.http, url, work_dir / "hls",
                    concurrency=self.settings.segment_concurrency,
                )
                return raw, stream.preset
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                continue
        raise DownloaderError(f"Не удалось скачать поток: {last_err}")

    async def _http_download(
        self,
        url: str,
        dest: Path,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 120.0,
    ) -> int:
        # потоково, с проверкой лимита по ходу загрузки
        return await self.http.download_to_file(
            url,
            dest,
            params=params,
            headers=headers or {"User-Agent": BROWSER_UA},
            max_size=self.settings.max_file_size,
            timeout=timeout,
        )

    async def _ffmpeg_to_mp3(self, source: Path, out: Path) -> Path:
        from downloader import _looks_like_mp3

        if not self.settings.ffmpeg:
            if _looks_like_mp3(source):
                shutil.copyfile(source, out)
                return out
            raise DownloaderError("ffmpeg не найден.")
        cmd = [
            self.settings.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-vn", "-map_metadata", "-1",
            "-codec:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "3", str(out),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            if _looks_like_mp3(source):
                shutil.copyfile(source, out)
                return out
            raise DownloaderError(
                "ffmpeg не смог сконвертировать: " + stderr.decode("utf-8", "replace")[:200]
            )
        return out

    def _ytdlp_download(self, url: str, work_dir: Path) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "nocolor": True,
            "format": "bestaudio/best",
            "outtmpl": str(work_dir / "%(id)s.%(ext)s"),
            "noplaylist": True,
            "socket_timeout": 25,
            "retries": 2,
            "extractor_retries": 1,
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
                {"key": "FFmpegMetadata", "add_metadata": True},
            ],
            "extractor_args": {"youtube": {"player_client": ["default", "web_safari", "tv"]}},
        }
        if self.settings.ffmpeg:
            opts["ffmpeg_location"] = self.settings.ffmpeg
        if self.settings.proxy:
            opts["proxy"] = self.settings.proxy
        if self.settings.ytdlp_cookies:
            opts["cookiefile"] = self.settings.ytdlp_cookies
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except yt_dlp.utils.DownloadError as exc:
            raise DownloaderError(_short_ytdlp_error(str(exc))) from exc
        except Exception as exc:  # noqa: BLE001
            raise DownloaderError(f"yt-dlp: {exc}") from exc
        return info or {}

    def _ytdlp_search(self, query: str, n: int) -> list[dict[str, Any]]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "nocolor": True,
            "extract_flat": True,
            "skip_download": True,
            "playlistend": n,
            "socket_timeout": 15,
            "retries": 1,
            "extractor_retries": 1,
        }
        if self.settings.proxy:
            opts["proxy"] = self.settings.proxy
        if self.settings.ytdlp_cookies:
            opts["cookiefile"] = self.settings.ytdlp_cookies
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{n}:{query}", download=False)
        except Exception as exc:  # noqa: BLE001
            log.debug("YouTube search error: %s", exc)
            return []
        entries = (info or {}).get("entries") or []
        return [e for e in entries if isinstance(e, dict)]


def _to_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        v = float(value)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _short_ytdlp_error(msg: str) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg)
    if "Sign in to confirm" in msg:
        return "источник требует вход/куки (YouTube); попробуйте другой вариант."
    if "Unsupported URL" in msg:
        return "yt-dlp не поддерживает эту ссылку."
    return msg[:200]
