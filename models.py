"""Общие модели данных."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class DownloadedTrack:
    path: Path
    title: str
    artist: str
    duration: float | None
    size: int
    webpage_url: str
    genre: str | None = None
    artwork_url: str | None = None
    description: str | None = None
    played_via: str = ""
    source: str = "soundcloud"
    preview: bool = False
    telegram_file_id: str | None = None
    cache_key: str | None = None
