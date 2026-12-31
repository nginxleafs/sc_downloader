"""Ссылки на каталоги: Spotify, Deezer, Apple Music (трек, альбом, плейлист).

Файлы с этих сервисов напрямую не скачиваются (DRM, нет публичного API для потоков).
Поэтому ссылка разбирается в список треков (название, исполнитель, длительность),
а каждый трек потом ищется и скачивается на скачиваемых источниках — той же логикой,
что и подмена DRM-треков SoundCloud (см. Downloader.download_catalog_track).

Источники метаданных:
  * Spotify — страница embed (`__NEXT_DATA__`) с анонимной сессией. Web API с этим
    токеном отвечает 429, поэтому плейлисты обрезаются тем, что отдаёт embed (~50–100 треков).
  * Deezer — публичное API api.deezer.com (с пагинацией).
  * Apple Music — публичный iTunes Lookup API. Плейлисты Apple Music он не отдаёт.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from errors import DownloadFailedError
from net import HttpClient

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_SPOTIFY_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z]{2}/)?(track|album|playlist)/([A-Za-z0-9]{10,32})"
)
_DEEZER_RE = re.compile(
    r"https?://(?:www\.)?deezer\.com/(?:[a-z]{2}/)?(track|album|playlist)/(\d+)"
)
_APPLE_RE = re.compile(
    r"https?://music\.apple\.com/[a-z]{2}/(album|song|playlist)/(?:[^\s/?#]+/)?"
    r"([A-Za-z0-9.]+)(\?[^\s#]*)?"
)
_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)
DEEZER_MAX_PAGES = 40  # страница Deezer — до 100 треков, страхуемся от бесконечной пагинации

SOURCE_TITLES = {"spotify": "Spotify", "deezer": "Deezer", "itunes": "Apple Music"}


@dataclass(frozen=True, slots=True)
class CatalogLink:
    source: str  # spotify | deezer | itunes
    kind: str    # track | album | playlist
    ident: str
    url: str


@dataclass(slots=True)
class CatalogTrack:
    """Трек из каталога. Имена полей совпадают с Track, чтобы его понимали загрузчики."""

    id: int                      # стабильный отрицательный id: не пересекается с SoundCloud
    source: str
    title: str
    uploader: str
    duration: float | None
    url: str
    artwork_url: str | None = None

    @property
    def display_name(self) -> str:
        return f"{self.uploader} — {self.title}" if self.uploader else self.title


@dataclass(slots=True)
class CatalogCollection:
    title: str
    tracks: list[CatalogTrack]
    artwork_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def synthetic_track_id(source: str, ident: str) -> int:
    """Стабильный id трека каталога (отрицательный, чтобы не совпасть с id SoundCloud)."""
    digest = hashlib.sha1(f"{source}:{ident}".encode("utf-8")).hexdigest()[:12]
    return -int(digest, 16)


def find_catalog_link(text: str) -> CatalogLink | None:
    """Первая ссылка Spotify / Deezer / Apple Music в тексте, либо None."""
    m = _SPOTIFY_RE.search(text)
    if m:
        kind, ident = m.group(1), m.group(2)
        return CatalogLink("spotify", kind, ident, m.group(0))
    m = _DEEZER_RE.search(text)
    if m:
        kind, ident = m.group(1), m.group(2)
        return CatalogLink("deezer", kind, ident, m.group(0))
    m = _APPLE_RE.search(text)
    if m:
        kind, ident, query = m.group(1), m.group(2), m.group(3) or ""
        # ссылка на один трек внутри альбома: .../album/name/ALBUM?i=TRACK
        song_id = parse_qs(urlsplit(query).query).get("i", [""])[0] if query else ""
        if kind == "album" and song_id.isdigit():
            return CatalogLink("itunes", "song", song_id, m.group(0))
        return CatalogLink("itunes", kind, ident, m.group(0))
    return None


def _clean(text: Any) -> str:
    # \xa0 и пробелы из embed-страниц Spotify («A,\xa0B») приводим к обычным
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _seconds(ms: Any) -> float | None:
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return None
    return value / 1000 if value > 0 else None


async def fetch_catalog(http: HttpClient, link: CatalogLink, limit: int = 0) -> CatalogCollection:
    """Разбирает ссылку в список треков. ``limit`` (0 — без ограничения) режет плейлист."""
    if link.source == "itunes" and link.kind == "playlist":
        raise DownloadFailedError("err_catalog_unsupported", source="Apple Music")
    try:
        if link.source == "spotify":
            collection = await _spotify(http, link)
        elif link.source == "deezer":
            collection = await _deezer(http, link, limit)
        else:
            collection = await _itunes(http, link)
    except DownloadFailedError:
        raise
    except Exception as exc:  # noqa: BLE001 — сеть/разбор: одна понятная ошибка для пользователя
        raise DownloadFailedError(
            "err_catalog_fetch", source=SOURCE_TITLES.get(link.source, link.source)
        ) from exc

    collection.tracks = [t for t in collection.tracks if t.title]
    if limit > 0:
        collection.tracks = collection.tracks[:limit]
    if not collection.tracks:
        raise DownloadFailedError("err_catalog_empty")
    return collection


# ------------------------------------------------------------------ Spotify


async def _spotify(http: HttpClient, link: CatalogLink) -> CatalogCollection:
    status, html = await http.get_text(
        f"https://open.spotify.com/embed/{link.kind}/{link.ident}",
        headers={"User-Agent": BROWSER_UA},
    )
    match = _NEXT_DATA_RE.search(html) if status == 200 else None
    if match is None:
        raise DownloadFailedError("err_catalog_fetch", source="Spotify")
    entity = json.loads(match.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    title = _clean(entity.get("name") or entity.get("title"))

    if link.kind == "track":
        artists = ", ".join(_clean(a.get("name")) for a in entity.get("artists") or [] if a.get("name"))
        track = CatalogTrack(
            id=synthetic_track_id("spotify", link.ident),
            source="spotify",
            title=_clean(entity.get("title") or title),
            uploader=artists,
            duration=_seconds(entity.get("duration")),
            url=link.url,
        )
        return CatalogCollection(title=track.display_name, tracks=[track])

    tracks: list[CatalogTrack] = []
    for raw in entity.get("trackList") or []:
        uri = str(raw.get("uri") or "")
        if ":track:" not in uri:
            continue
        tid = uri.rsplit(":", 1)[-1]
        tracks.append(
            CatalogTrack(
                id=synthetic_track_id("spotify", tid),
                source="spotify",
                title=_clean(raw.get("title")),
                uploader=_clean(raw.get("subtitle")),
                duration=_seconds(raw.get("duration")),
                url=f"https://open.spotify.com/track/{tid}",
            )
        )
    return CatalogCollection(title=title, tracks=tracks)


# ------------------------------------------------------------------ Deezer


def _deezer_track(raw: dict[str, Any], cover: str | None) -> CatalogTrack | None:
    if not isinstance(raw, dict) or raw.get("id") in (None, ""):
        return None
    return CatalogTrack(
        id=synthetic_track_id("deezer", str(raw["id"])),
        source="deezer",
        title=_clean(raw.get("title")),
        uploader=_clean((raw.get("artist") or {}).get("name")),
        duration=_to_seconds(raw.get("duration")),
        url=raw.get("link") or f"https://www.deezer.com/track/{raw['id']}",
        artwork_url=cover,
    )


def _to_seconds(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


async def _deezer(http: HttpClient, link: CatalogLink, limit: int) -> CatalogCollection:
    base = f"https://api.deezer.com/{link.kind}/{link.ident}"
    status, data = await http.get_json(base, raise_for_status=False)
    if status != 200 or not isinstance(data, dict) or data.get("error"):
        raise DownloadFailedError("err_catalog_fetch", source="Deezer")

    if link.kind == "track":
        cover = ((data.get("album") or {}).get("cover_xl")) or None
        track = _deezer_track(data, cover)
        if track is None:
            raise DownloadFailedError("err_catalog_fetch", source="Deezer")
        return CatalogCollection(title=track.display_name, tracks=[track], artwork_url=cover)

    cover = data.get("cover_xl") or data.get("picture_xl")
    page = data.get("tracks") or {}
    raw_items: list[Any] = list(page.get("data") or [])
    next_url = page.get("next")
    pages = 0
    # tracks у альбома/плейлиста отдаётся страницами; идём дальше, пока не набрали limit
    while next_url and pages < DEEZER_MAX_PAGES and (limit <= 0 or len(raw_items) < limit):
        status, chunk = await http.get_json(next_url, raise_for_status=False)
        if status != 200 or not isinstance(chunk, dict):
            break
        raw_items.extend(chunk.get("data") or [])
        next_url = chunk.get("next")
        pages += 1

    tracks = []
    for raw in raw_items:
        track = _deezer_track(raw, cover)
        if track is not None:
            tracks.append(track)
    return CatalogCollection(title=_clean(data.get("title")), tracks=tracks, artwork_url=cover)


# ------------------------------------------------------------------ Apple Music (iTunes Lookup)


def _hires(url: str | None) -> str | None:
    return url.replace("100x100bb", "600x600bb") if url else None


async def _itunes(http: HttpClient, link: CatalogLink) -> CatalogCollection:
    status, data = await http.get_json(
        "https://itunes.apple.com/lookup",
        params={"id": link.ident, "entity": "song"},
        raise_for_status=False,
    )
    results = [r for r in (data or {}).get("results", []) if isinstance(r, dict)] if status == 200 else []
    songs = [r for r in results if r.get("wrapperType") == "track" and r.get("kind") == "song"]
    collection_info = next((r for r in results if r.get("wrapperType") == "collection"), None)
    if not songs:
        raise DownloadFailedError("err_catalog_fetch", source="Apple Music")

    tracks: list[CatalogTrack] = []
    for s in songs:
        tid = str(s.get("trackId") or "")
        if not tid:
            continue
        millis = s.get("trackTimeMillis")
        tracks.append(
            CatalogTrack(
                id=synthetic_track_id("itunes", tid),
                source="itunes",
                title=_clean(s.get("trackName")),
                uploader=_clean(s.get("artistName")),
                duration=_seconds(millis),
                url=s.get("trackViewUrl") or f"https://music.apple.com/song/{tid}",
                artwork_url=_hires(s.get("artworkUrl100")),
            )
        )

    if link.kind == "song":
        title = tracks[0].display_name if tracks else ""
        return CatalogCollection(title=title, tracks=tracks[:1], artwork_url=tracks[0].artwork_url if tracks else None)
    info = collection_info or {}
    return CatalogCollection(
        title=_clean(info.get("collectionName")),
        tracks=tracks,
        artwork_url=_hires(info.get("artworkUrl100")),
    )
