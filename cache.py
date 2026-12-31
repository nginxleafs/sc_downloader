"""Дисковый кеш скачанных треков: повторный запрос отдаётся без сети."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from config import Settings
from models import DownloadedTrack

log = logging.getLogger(__name__)

# Сколько живёт кеш «ссылка → метаданные треков/плейлиста»
LINK_TTL = 15 * 60.0


def key_for_url(url: str, title: str | None = None) -> str:
    content = url or ""
    if title:
        content += f"|{title}"
    return "ext-" + hashlib.sha1(content.encode("utf-8")).hexdigest()[:20]


def key_for_sc_track(track_id: int) -> str:
    return f"sc-{track_id}"


class TrackCache:
    """Хранит готовые mp3 в ``CACHE_DIR/tracks``.

    ``get`` возвращает ``DownloadedTrack`` с путём прямо на файл в кеше (без
    копирования), а ``Downloader.release`` такие файлы не удаляет.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.enabled = bool(getattr(settings, "use_cache", True))
        self.dir = settings.cache_dir / "tracks"
        self.links_dir = settings.cache_dir / "links"

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self.dir / f"{key}.mp3", self.dir / f"{key}.json"

    # ---------- треки ----------

    def exists(self, key: str) -> bool:
        """Есть ли готовый файл трека в кеше."""
        if not self.enabled:
            return False
        mp3, _ = self._paths(key)
        try:
            return mp3.is_file() and mp3.stat().st_size > 0
        except OSError:
            return False

    def has_file_id(self, key: str) -> bool:
        """Есть ли у кешированного трека сохранённый telegram_file_id."""
        if not self.enabled:
            return False
        meta = self._read_meta(key)
        return bool(meta and meta.get("telegram_file_id"))

    def get(self, key: str) -> DownloadedTrack | None:
        if not self.enabled:
            return None
        mp3, meta_path = self._paths(key)
        try:
            if not mp3.is_file() or mp3.stat().st_size == 0:
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            size = mp3.stat().st_size
        except (OSError, ValueError):
            return None

        log.info("Cache: '%s' already downloaded, serving from cache", meta.get("title", key))
        return DownloadedTrack(
            path=mp3,
            title=meta.get("title") or "Без названия",
            artist=meta.get("artist") or "",
            duration=meta.get("duration"),
            size=size,
            webpage_url=meta.get("webpage_url") or "",
            genre=meta.get("genre"),
            artwork_url=meta.get("artwork_url"),
            description=meta.get("description"),
            played_via="cache",
            source=meta.get("source") or "soundcloud",
            preview=bool(meta.get("preview")),
            telegram_file_id=meta.get("telegram_file_id"),
            cache_key=key,
        )

    def put(self, key: str, downloaded: DownloadedTrack) -> None:
        if not self.enabled:
            return
        if downloaded.preview:
            return  # превью не кешируем
        mp3, meta_path = self._paths(key)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            # уникальное имя временного файла: конкурентные записи не мешают друг другу
            tmp = mp3.with_name(f"{key}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                shutil.copyfile(downloaded.path, tmp)
                tmp.replace(mp3)
            finally:
                tmp.unlink(missing_ok=True)
            self._write_meta(
                meta_path,
                {
                    "title": downloaded.title,
                    "artist": downloaded.artist,
                    "duration": downloaded.duration,
                    "size": downloaded.size,
                    "webpage_url": downloaded.webpage_url,
                    "genre": downloaded.genre,
                    "artwork_url": downloaded.artwork_url,
                    "description": downloaded.description,
                    "source": downloaded.source,
                    "preview": downloaded.preview,
                    "telegram_file_id": downloaded.telegram_file_id,
                },
            )
        except OSError as exc:
            log.debug("Cache: failed to save %s: %s", mp3, exc)
            return
        self.prune()

    def set_file_id(self, key: str, file_id: str) -> None:
        """Атомарно дописывает telegram_file_id в мету трека."""
        if not self.enabled or not file_id:
            return
        meta = self._read_meta(key)
        if meta is None:
            meta = {}
        meta["telegram_file_id"] = file_id
        _, meta_path = self._paths(key)
        try:
            self._write_meta(meta_path, meta)
        except OSError as exc:
            log.debug("Cache: failed to save file_id for %s: %s", key, exc)

    def _read_meta(self, key: str) -> dict[str, Any] | None:
        _, meta_path = self._paths(key)
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _write_meta(path: Path, meta: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)

    def prune(self) -> None:
        """Если задан CACHE_MAX_MB — удаляет самые старые треки, пока не влезет."""
        limit = self.settings.cache_max_mb * 1024 * 1024
        if limit <= 0 or not self.dir.is_dir():
            return
        files = sorted(
            (p for p in self.dir.glob("*.mp3")), key=lambda p: p.stat().st_mtime
        )
        total = sum(p.stat().st_size for p in files)
        while total > limit and files:
            old = files.pop(0)
            try:
                total -= old.stat().st_size
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                pass

    # ---------- кеш «ссылка → метаданные» ----------

    def _link_path(self, url: str) -> Path:
        digest = hashlib.sha1((url or "").encode("utf-8")).hexdigest()
        return self.links_dir / f"{digest}.json"

    def get_link(self, url: str, ttl: float = LINK_TTL) -> dict[str, Any] | None:
        """Возвращает закешированные метаданные для ссылки (или None, если протухли)."""
        if not self.enabled:
            return None
        try:
            data = json.loads(self._link_path(url).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        ts = data.get("ts")
        if not isinstance(ts, (int, float)) or time.time() - ts > ttl:
            return None
        return data

    def put_link(self, url: str, payload: dict[str, Any]) -> None:
        if not self.enabled:
            return
        data = dict(payload)
        data["ts"] = time.time()
        try:
            self._write_meta(self._link_path(url), data)
        except OSError as exc:
            log.debug("Cache: failed to save link %s: %s", url, exc)

    def purge(self) -> int:
        """Удаляет весь кеш. Возвращает число удалённых файлов."""
        count = 0
        if not self.dir.is_dir():
            return 0
        for p in self.dir.iterdir():
            if p.is_file():
                try:
                    p.unlink()
                    count += 1
                except OSError:
                    pass
        return count
