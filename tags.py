"""Запись ID3-тегов и обложки в mp3 через mutagen (единая логика для всего проекта)."""
from __future__ import annotations

import asyncio
import logging
import urllib.request
from pathlib import Path

from net import HttpClient

log = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _write_tags(
    path: Path,
    *,
    title: str | None,
    artist: str | None,
    artwork_url: str | None = None,
    genre: str | None = None,
    url: str | None = None,
    image: bytes | None = None,
) -> None:
    """Синхронно пишет теги, ссылку (COMM) и обложку (APIC) через mutagen."""
    try:
        from mutagen.id3 import APIC, COMM, ID3, ID3NoHeaderError, TCON, TIT2, TPE1
    except ImportError:
        return
    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        tags = ID3()

    tags.delall("TIT2")
    tags.delall("TPE1")
    tags.delall("TCON")
    tags.delall("COMM")
    tags.add(TIT2(encoding=3, text=title or "Unknown"))
    if artist:
        tags.add(TPE1(encoding=3, text=artist))
    if genre:
        tags.add(TCON(encoding=3, text=genre))
    if url:
        tags.add(COMM(encoding=3, lang="eng", desc="URL", text=url))
    if image:
        mime = "image/png" if (artwork_url or "").lower().split("?")[0].endswith(".png") else "image/jpeg"
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=image))
    tags.save(str(path))


def _fetch_image_sync(url: str) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read()
    except Exception:  # noqa: BLE001
        return None


async def _fetch_image(url: str, http: HttpClient | None) -> bytes | None:
    if http is not None:
        try:
            data = await http.get_bytes(
                url, headers={"User-Agent": BROWSER_UA, "Accept": "image/*,*/*"}, timeout=10.0
            )
            if data:
                return data
        except Exception:  # noqa: BLE001
            return None
    try:
        return await asyncio.to_thread(_fetch_image_sync, url)
    except Exception:  # noqa: BLE001
        return None


async def tag_mp3(
    path: Path,
    *,
    title: str | None,
    artist: str | None,
    artwork_url: str | None = None,
    genre: str | None = None,
    url: str | None = None,
    http: HttpClient | None = None,
) -> None:
    """Пишет ID3-теги (название, исполнитель, жанр, ссылка) и обложку в mp3."""
    image: bytes | None = None
    if artwork_url:
        image = await _fetch_image(artwork_url, http)
    try:
        await asyncio.to_thread(
            _write_tags,
            Path(path),
            title=title,
            artist=artist,
            artwork_url=artwork_url,
            genre=genre,
            url=url,
            image=image,
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("Не удалось записать теги в %s: %s", path, exc)
