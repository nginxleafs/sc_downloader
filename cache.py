"""Дисковый кеш скачанных треков: повторный запрос отдаётся без сети."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import uuid
from pathlib import Path

from config import Settings
from models import DownloadedTrack

log = logging.getLogger(__name__)


def key_for_url(url: str) -> str:
    return "ext-" + hashlib.sha1((url or "").encode("utf-8")).hexdigest()[:20]


def key_for_sc_track(track_id: int) -> str:
    return f"sc-{track_id}"


class TrackCache:
    """Хранит готовые mp3 в ``CACHE_DIR/tracks``.

    ``get`` возвращает копию файла в свежей рабочей папке (так же, как обычная
    загрузка), чтобы остальной код мог удалять её через ``Downloader.release``.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.enabled = bool(getattr(settings, "use_cache", True))
        self.dir = settings.cache_dir / "tracks"

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self.dir / f"{key}.mp3", self.dir / f"{key}.json"

    def get(self, key: str) -> DownloadedTrack | None:
        if not self.enabled:
            return None
        mp3, meta_path = self._paths(key)
        try:
            if not mp3.is_file() or mp3.stat().st_size == 0:
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

        work_dir = self.settings.download_dir / f"cache-{key}-{uuid.uuid4().hex[:6]}"
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            dest = work_dir / "track.mp3"
            shutil.copyfile(mp3, dest)
        except OSError as exc:
            log.debug("Кеш: не удалось скопировать %s: %s", mp3, exc)
            shutil.rmtree(work_dir, ignore_errors=True)
            return None

        log.info("Кеш: «%s» уже скачан, отдаю из кеша", meta.get("title", key))
        return DownloadedTrack(
            path=dest,
            title=meta.get("title") or "Без названия",
            artist=meta.get("artist") or "",
            duration=meta.get("duration"),
            size=meta.get("size") or dest.stat().st_size,
            webpage_url=meta.get("webpage_url") or "",
            genre=meta.get("genre"),
            artwork_url=meta.get("artwork_url"),
            description=meta.get("description"),
            played_via="cache",
            source=meta.get("source") or "soundcloud",
            preview=bool(meta.get("preview")),
        )

    def put(self, key: str, downloaded: DownloadedTrack) -> None:
        if not self.enabled:
            return
        if downloaded.preview:
            return  # превью не кешируем
        mp3, meta_path = self._paths(key)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = mp3.with_suffix(".tmp")
            shutil.copyfile(downloaded.path, tmp)
            tmp.replace(mp3)
            meta_path.write_text(
                json.dumps(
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
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            log.debug("Кеш: не удалось сохранить %s: %s", mp3, exc)
            return
        self._prune()

    def _prune(self) -> None:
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
