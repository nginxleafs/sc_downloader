"""Клиент SoundCloud API v2: поиск рабочего client_id, resolve ссылок, выбор потока.

SoundCloud отдаёт разный набор потоков в зависимости от client_id:
  * обычный (браузерный) client_id — может вернуть только DRM-потоки
    (cbc-encrypted-hls / ctr-encrypted-hls), которые без FairPlay не расшифровать;
  * клиентские id мобильного приложения — обычно отдают обычный HLS/MP3.

Поэтому мы держим пул client_id и для каждого трека сами выбираем тот id,
который даёт незашифрованный поток. Если браузерный id «заблокировали» —
сообщение всё равно скачается через другой id из пула.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import Settings
from errors import (
    DRMProtectedError,
    DownloaderError,
    GeoBlockedError,
    NotFoundError,
    PrivateTrackError,
    RateLimitError,
)
from net import HttpClient, HttpError

log = logging.getLogger(__name__)

API_BASE = "https://api-v2.soundcloud.com/"
WEB_BASE = "https://soundcloud.com/"

# Публичные client_id из открытых источников — используются как запасной вариант,
# если извлечь свежий из сайта не удалось или браузерный отдаёт только DRM.
FALLBACK_CLIENT_IDS: tuple[str, ...] = (
    "iZIs9mchVcX5lhVRyQGGH76nY2yJw3Mo",  # мобильное приложение (Android)
    "a3e059563d7fd3372b504847a8faa3a2",
    "02gUJC0hH2ct1EGOcYXQIzRFU91c72Ea",
)

DRM_PROTOCOLS = {"cbc-encrypted-hls", "ctr-encrypted-hls", "encrypted-hls", "hls-aes"}


class ClientIdError(DownloaderError):
    """Не удалось получить ни одного рабочего client_id."""


@dataclass(slots=True)
class StreamCandidate:
    transcoding_url: str
    protocol: str          # http | hls | progressive
    preset: str            # aac_160k, aac_96k, abr_sq, mp3_160k ...
    mime_type: str
    quality: str
    is_drm: bool
    is_preview: bool
    score: float

    @property
    def is_progressive(self) -> bool:
        return self.protocol in ("http", "progressive")


@dataclass(slots=True)
class Track:
    id: int
    title: str
    uploader: str
    uploader_url: str
    webpage_url: str
    duration: float | None
    artwork_url: str | None
    genre: str | None
    description: str | None
    secret_token: str | None
    track_authorization: str | None
    streamable: bool
    policy: str | None
    kind: str = "track"
    streams: list[StreamCandidate] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def display_name(self) -> str:
        return f"{self.uploader} — {self.title}" if self.uploader else self.title


@dataclass(slots=True)
class Playlist:
    id: int
    title: str
    tracks: list[dict[str, Any]]


class ClientIdPool:
    """Хранит найденные client_id, проверяет их и кеширует на диск."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._cache_file = settings.cache_dir / "soundcloud" / "client_id.json"
        self._lock = asyncio.Lock()
        self._good: list[str] = []
        self._bad: set[str] = set()
        self._discovered = False

    # ---------- кеш ----------

    def _load_cache(self) -> list[str]:
        try:
            data = json.loads(self._cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, dict):
            data = data.get("client_ids") or data.get("data") or []
        if isinstance(data, str):
            data = [data]
        return [x for x in data if isinstance(x, str) and x]

    def _save_cache(self, ids: list[str]) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(
                json.dumps({"client_ids": ids, "updated_at": int(time.time())}), encoding="utf-8"
            )
        except OSError as exc:
            log.debug("Не удалось сохранить кеш client_id: %s", exc)

    # ---------- поиск ----------

    async def _scrape_client_ids(self, http: HttpClient) -> list[str]:
        """Достаёт client_id из JS-бандлов soundcloud.com."""
        found: list[str] = []
        try:
            status, html = await http.get_text(WEB_BASE)
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось открыть главную SoundCloud: %s", exc)
            return found

        # 1) иногда client_id лежит прямо в HTML
        for m in re.finditer(r'client_id["\']?\s*[:=]\s*["\']([0-9a-zA-Z]{32})["\']', html):
            found.append(m.group(1))

        # 2) основной путь — вытащить из скриптов (проверяем в обратном порядке:
        #    главный бандл обычно идёт последним)
        srcs = re.findall(r'<script[^>]+src="([^"]+)"', html)
        srcs = [s for s in srcs if "sndcdn" in s or "soundcloud.com" in s]
        for src in reversed(srcs):
            if len(found) >= 3:
                break
            try:
                _, script = await http.get_text(src)
            except Exception:  # noqa: BLE001
                continue
            for m in re.finditer(r'client_id\s*[:=]\s*"([0-9a-zA-Z]{32})"', script):
                found.append(m.group(1))
            if not found:
                for m in re.finditer(r'"([0-9a-zA-Z]{32})"', script):
                    # берём только если рядом есть слово client
                    pass
        # убираем дубли, сохраняя порядок
        seen: set[str] = set()
        uniq = [x for x in found if not (x in seen or seen.add(x))]
        if uniq:
            log.info("Найдено client_id из сайта: %d", len(uniq))
        return uniq

    async def _candidates(self, http: HttpClient) -> list[str]:
        """Все возможные client_id в порядке приоритета."""
        result: list[str] = []
        if self._settings.sc_client_id:
            result.append(self._settings.sc_client_id)
        result.extend(self._load_cache())
        result.extend(FALLBACK_CLIENT_IDS)
        result.extend(self._settings.extra_client_ids)

        if not self._discovered:
            self._discovered = True
            found = await self._scrape_client_ids(http)
            if found:
                self._save_cache(found)
                # свежие id — в начало, после явно заданного пользователем
                head = [self._settings.sc_client_id] if self._settings.sc_client_id else []
                merged = head + found + [x for x in result if x not in found and x not in head]
                result = merged

        seen: set[str] = set()
        return [x for x in result if x and not (x in seen or seen.add(x))]

    def good_ids(self) -> list[str]:
        return [x for x in self._good if x not in self._bad]

    def reset_discovery(self) -> None:
        """Сбрасывает кеш неудачных id и разрешает заново поискать client_id на сайте."""
        self._discovered = False
        self._bad.clear()

    async def all_ids(self, http: HttpClient) -> list[str]:
        """Рабочие id — первыми, затем все остальные кандидаты."""
        good = self.good_ids()
        candidates = await self._candidates(http)
        return good + [x for x in candidates if x not in good]

    def mark_bad(self, client_id: str) -> None:
        self._bad.add(client_id)
        if client_id in self._good:
            self._good.remove(client_id)

    def mark_good(self, client_id: str) -> None:
        if client_id not in self._good and client_id not in self._bad:
            self._good.append(client_id)


class SoundCloud:
    """Высокоуровневый клиент SoundCloud."""

    def __init__(self, settings: Settings, http: HttpClient):
        self.settings = settings
        self.http = http
        self.pool = ClientIdPool(settings)

    # ---------- низкоуровневые запросы ----------

    async def _api_get(self, path: str, client_id: str, **params: Any) -> tuple[int, Any]:
        params["client_id"] = client_id
        url = path if path.startswith("http") else API_BASE + path
        return await self.http.get_json(url, params=params, raise_for_status=False)

    @staticmethod
    def _classify(status: int, data: Any, url: str) -> None:
        """Превращает ответ API в понятную пользователю ошибку."""
        if status == 200:
            return
        if status in (401, 403):
            body = json.dumps(data, ensure_ascii=False) if data is not None else ""
            raise _InvalidClientId(body)
        if status == 404:
            raise NotFoundError("Трек не найден — возможно, он удалён или ссылка неверна.")
        if status == 429:
            raise RateLimitError("SoundCloud временно ограничил запросы. Попробуйте через минуту.")
        raise DownloaderError(f"SoundCloud вернул ошибку {status}.")

    # ---------- resolve ----------

    async def resolve(self, url: str) -> dict[str, Any]:
        """Разрешает ссылку SoundCloud в JSON объекта (track / playlist / user)."""
        last_error: Exception | None = None
        tried: set[str] = set()

        for attempt in range(2):
            if attempt:
                # все id из предыдущего круга не подошли — заново ищем client_id на сайте
                self.pool.reset_discovery()
            ids = await self.pool.all_ids(self.http)
            ids = [x for x in ids if x not in tried] or ids
            if not ids:
                break

            for cid in ids:
                if cid in tried:
                    continue
                tried.add(cid)
                try:
                    status, data = await self._api_get("resolve", cid, url=url)
                except HttpError as exc:
                    last_error = exc
                    log.debug("resolve сетевой сбой (%s): %s", cid[:6], exc)
                    continue
                if status == 200 and isinstance(data, dict):
                    self.pool.mark_good(cid)
                    data["_client_id"] = cid
                    return data
                if status in (401, 403):
                    log.info("client_id %s… отклонён (%s), пробуем следующий", cid[:8], status)
                    self.pool.mark_bad(cid)
                    continue
                self._classify(status, data, url)
            if len(tried) >= 8:
                break

        if last_error:
            raise DownloaderError(f"Не удалось связаться с SoundCloud: {last_error}")
        raise ClientIdError(
            "SoundCloud не принимает ни один из доступных client_id. "
            "Укажите актуальный SC_CLIENT_ID в .env (32 символа)."
        )

    # ---------- треки ----------

    async def get_track(self, track_id: int, client_id: str, secret_token: str | None = None) -> tuple[int, Any]:
        params: dict[str, Any] = {}
        if secret_token:
            params["secret_token"] = secret_token
        return await self._api_get(f"tracks/{track_id}", client_id, **params)

    def make_track(self, data: dict[str, Any]) -> Track:
        """Собирает Track из сырого JSON без сетевых запросов.

        Потоки берутся из ``media.transcodings`` этого же JSON. Если там только DRM —
        полноценный подбор client_id делает :meth:`refresh_streams`.
        """
        streams = _sorted(_parse_transcodings(data))
        secret = data.get("secret_token")
        track = Track(
            id=int(data["id"]),
            title=data.get("title") or "Без названия",
            uploader=(data.get("user") or {}).get("username") or "",
            uploader_url=(data.get("user") or {}).get("permalink_url") or "",
            webpage_url=data.get("permalink_url") or f"{WEB_BASE}{data['id']}",
            duration=(data.get("duration") or data.get("full_duration") or 0) / 1000 or None,
            artwork_url=data.get("artwork_url") or (data.get("user") or {}).get("avatar_url"),
            genre=data.get("genre") or None,
            description=data.get("description") or None,
            secret_token=secret,
            track_authorization=data.get("track_authorization"),
            streamable=bool(data.get("streamable", True)),
            policy=data.get("policy"),
            kind="track",
            streams=streams,
            raw=data,
        )
        cid = data.get("_stream_client_id") or data.get("_client_id")
        if cid:
            track.raw["_client_id"] = cid
        return track

    async def refresh_streams(self, track: Track) -> bool:
        """Перебирает client_id в поисках незашифрованного потока.

        Возвращает True, если после перебора есть пригодный (не DRM, не превью) поток.
        Используется лениво: для плейлистов потоки разрешаются только в момент скачивания.
        """
        streams, used_cid = await self._collect_streams(track.raw)
        track.streams = streams
        if used_cid:
            track.raw["_client_id"] = used_cid
        return any(not s.is_drm and not s.is_preview for s in track.streams)

    async def build_track(self, data: dict[str, Any]) -> Track:
        """Собирает Track и (если нужно) подбирает client_id с незашифрованным потоком."""
        track = self.make_track(data)
        if track.streams and all(s.is_drm for s in track.streams):
            await self.refresh_streams(track)
        return track

    async def _collect_streams(self, data: dict[str, Any]) -> tuple[list[StreamCandidate], str | None]:
        """Перебирает client_id, пока не найдёт хоть один не-DRM поток."""
        track_id = int(data["id"])
        secret = data.get("secret_token")

        # сначала пробуем тот client_id, что уже разрезолвил ссылку
        ordered: list[str] = []
        cid_from_raw = data.get("_client_id")
        if cid_from_raw:
            ordered.append(cid_from_raw)
        ordered += await self.pool.all_ids(self.http)

        seen: set[str] = set()
        ordered = [x for x in ordered if not (x in seen or seen.add(x))]

        best_drm: list[StreamCandidate] = []
        best_any: list[StreamCandidate] = []
        fallback_cid: str | None = None

        # 1) пробуем потоки из уже полученного resolve-ответа (без лишних запросов)
        initial = _parse_transcodings(data)
        if any(not s.is_drm for s in initial):
            if not cid_from_raw:
                cid_from_raw = (self.pool.good_ids() or ordered or [None])[0]
                data["_client_id"] = cid_from_raw
            data["_stream_client_id"] = cid_from_raw
            return _sorted(initial), cid_from_raw

        best_drm = initial
        fallback_cid = cid_from_raw

        # 2) перебираем остальные client_id — вдруг один из них отдаст обычный HLS
        for cid in ordered:
            if cid == cid_from_raw:
                continue
            try:
                status, fresh = await self.get_track(track_id, cid, secret)
            except HttpError:
                continue
            if status in (401, 403):
                log.debug("client_id %s… отклонён при запросе трека", cid[:8])
                self.pool.mark_bad(cid)
                continue
            if status != 200 or not isinstance(fresh, dict):
                continue
            self.pool.mark_good(cid)
            candidates = _parse_transcodings(fresh)
            if any(not s.is_drm for s in candidates):
                # нашли client_id, который отдаёт незашифрованный поток
                log.info(
                    "Трек %s: client_id %s… отдаёт незашифрованный поток",
                    track_id, cid[:8],
                )
                data["_stream_client_id"] = cid
                return _sorted(candidates), cid
            if len(candidates) > len(best_drm):
                best_drm = candidates
                fallback_cid = cid
                data["_stream_client_id"] = cid

        if best_drm:
            return _sorted(best_drm), fallback_cid
        return [], fallback_cid
    # ---------- ссылка на поток ----------

    async def get_stream_url(self, track: Track, stream: StreamCandidate) -> str:
        """Получает по transcoding-URL подписанную ссылку на медиа."""
        params: dict[str, Any] = {}
        cid = (
            track.raw.get("_stream_client_id")
            or track.raw.get("_client_id")
            or (self.pool.good_ids() or [None])[0]
        )
        if cid:
            params["client_id"] = cid
        if track.track_authorization:
            params["track_authorization"] = track.track_authorization
        if track.secret_token:
            params["secret_token"] = track.secret_token

        status, data = await self.http.get_json(
            stream.transcoding_url, params=params, raise_for_status=False
        )
        if status == 200 and isinstance(data, dict) and data.get("url"):
            return data["url"]

        # пробуем ещё раз с другим client_id (в том числе из всего пула)
        for alt in await self.pool.all_ids(self.http):
            if alt == cid:
                continue
            params["client_id"] = alt
            try:
                status, data = await self.http.get_json(
                    stream.transcoding_url, params=params, raise_for_status=False
                )
            except HttpError:
                continue
            if status == 200 and isinstance(data, dict) and data.get("url"):
                self.pool.mark_good(alt)
                return data["url"]
            if status in (401, 403):
                self.pool.mark_bad(alt)

        if status in (401, 403):
            raise DownloaderError("SoundCloud отклонил запрос ссылки на поток (доступ ограничен).")
        if status == 404:
            raise DownloadFailedError("Поток больше недоступен — попробуйте ещё раз.")
        if status == 429:
            raise RateLimitError("SoundCloud временно ограничил запросы. Попробуйте через минуту.")
        raise DownloaderError("SoundCloud не выдал ссылку на поток.")
    # ---------- поиск ----------

    async def search_tracks(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Поиск треков через API v2. Возвращает сырые JSON-объекты треков."""
        ids = await self.pool.all_ids(self.http)
        last_error: Exception | None = None
        for cid in ids[:6]:
            try:
                status, data = await self._api_get(
                    "search/tracks", cid, q=query, limit=limit, offset=0, linked_partitioning=1
                )
            except HttpError as exc:
                last_error = exc
                continue
            if status == 200 and isinstance(data, dict):
                self.pool.mark_good(cid)
                return [t for t in (data.get("collection") or []) if isinstance(t, dict)]
            if status in (401, 403):
                self.pool.mark_bad(cid)
                continue
            break
        if last_error:
            raise DownloaderError(f"Поиск SoundCloud недоступен: {last_error}")
        return []

    # ---------- плейлисты ----------

    async def fetch_playlist_tracks(self, playlist: dict[str, Any], limit: int = 0) -> list[dict[str, Any]]:
        """Треки плейлиста в исходном порядке.

        SoundCloud часто отдаёт в ``playlist.tracks`` «заглушки» — только ``id``
        (без title/user/media) для всех треков, кроме первых нескольких.
        Такие записи догружаем пачкой через ``tracks?ids=...``.

        ``limit <= 0`` — без ограничения (весь плейлист).
        """
        tracks = [t for t in (playlist.get("tracks") or []) if isinstance(t, dict) and t.get("id")]
        if limit and limit > 0:
            tracks = tracks[:limit]
        if not tracks:
            return []
        return await self.hydrate_tracks(tracks, playlist.get("_client_id"))

    async def hydrate_tracks(
        self, tracks: list[dict[str, Any]], client_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Догружает полные данные для треков-заглушек (без title/media), сохраняя порядок."""
        stubs = [
            t for t in tracks
            if isinstance(t, dict) and t.get("id") and (not t.get("title") or not t.get("media"))
        ]
        if not stubs:
            return tracks

        ids = [str(t["id"]) for t in stubs]
        full: dict[str, dict[str, Any]] = {}

        # сервер принимает не больше ~50 id за запрос
        chunks = [ids[i:i + 50] for i in range(0, len(ids), 50)]
        cids: list[str] = []
        if client_id:
            cids.append(client_id)
        cids += [c for c in await self.pool.all_ids(self.http) if c not in cids]

        for chunk in chunks:
            loaded = False
            for cid in cids:
                try:
                    status, data = await self._api_get("tracks", cid, ids=",".join(chunk))
                except HttpError as exc:
                    log.debug("hydrate: сетевой сбой (%s): %s", cid[:8], exc)
                    continue
                if status == 200 and isinstance(data, list):
                    self.pool.mark_good(cid)
                    for t in data:
                        if isinstance(t, dict) and t.get("id"):
                            t["_client_id"] = cid
                            full[str(t["id"])] = t
                    loaded = True
                    break
                if status in (401, 403):
                    self.pool.mark_bad(cid)
                    continue
                break
            if not loaded:
                log.info("hydrate: не удалось догрузить пачку из %d треков", len(chunk))

        if full:
            log.info("Плейлист: догружено %d из %d треков-заглушек", len(full), len(stubs))
        return [full.get(str(t.get("id")), t) if isinstance(t, dict) else t for t in tracks]


class _InvalidClientId(Exception):
    """Внутренний сигнал: client_id не подходит."""


def _parse_transcodings(data: dict[str, Any]) -> list[StreamCandidate]:
    result: list[StreamCandidate] = []
    media = data.get("media") or {}
    for t in media.get("transcodings") or []:
        if not isinstance(t, dict):
            continue
        url = t.get("url")
        preset = t.get("preset") or ""
        fmt = t.get("format") or {}
        protocol = fmt.get("protocol") or "http"
        mime = fmt.get("mime_type") or ""
        if not url or not preset:
            continue
        is_drm = protocol in DRM_PROTOCOLS or "encrypted-hls" in url
        is_hls = protocol == "hls" or "/hls" in url
        is_preview = bool(t.get("snipped")) or "/preview/" in url
        candidate = StreamCandidate(
            transcoding_url=url,
            protocol="hls" if is_hls else ("progressive" if protocol == "progressive" else "http"),
            preset=preset,
            mime_type=mime,
            quality=t.get("quality") or "",
            is_drm=is_drm,
            is_preview=is_preview,
            score=_stream_score(preset, protocol, is_drm, is_preview, t.get("quality") or ""),
        )
        result.append(candidate)
    return result


_PRESET_RANK = {
    "aac_256k": 100,
    "aac_160k": 90,
    "mp3_160k": 85,
    "aac_96k": 70,
    "mp3_128k": 65,
    "abr_hq": 60,
    "abr_sq": 50,
    "abr_ok": 40,
    "opus_160k": 55,
    "aac_64k": 30,
    "abr_lq": 20,
}


def _stream_score(preset: str, protocol: str, is_drm: bool, is_preview: bool, quality: str) -> float:
    score = float(_PRESET_RANK.get(preset, 35))
    if is_drm:
        score -= 1000
    if is_preview:
        score -= 100
    if protocol == "progressive" or protocol == "http":
        score += 5  # один файл, без склейки сегментов
    if quality == "hq":
        score += 15
    return score


def _sorted(candidates: list[StreamCandidate]) -> list[StreamCandidate]:
    return sorted(candidates, key=lambda c: c.score, reverse=True)


# ---------- разбор ссылок ----------

SC_URL_RE = re.compile(
    r"https?://(?:(?:www|m|mobile)\.)?soundcloud\.com/[^\s<>\"']+|"
    r"https?://(?:api|api-v2)\.soundcloud\.com/[^\s<>\"']+",
    re.IGNORECASE,
)


def extract_soundcloud_urls(text: str) -> list[str]:
    urls = [m.group(0).rstrip(".,;:)") for m in SC_URL_RE.finditer(text or "")]
    seen: set[str] = set()
    return [u for u in urls if not (u in seen or seen.add(u))]


def is_soundcloud_url(text: str) -> bool:
    return bool(SC_URL_RE.search(text or ""))
