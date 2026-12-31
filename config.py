"""Настройки бота и загрузчика.

Все параметры берутся из переменных окружения; файл .env рядом с main.py
подхватывается автоматически. Обязателен только BOT_TOKEN.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from i18n import normalize_language

ROOT_DIR = Path(__file__).resolve().parent


def load_dotenv(path: Path | None = None) -> None:
    """Загружает пары KEY=VALUE из .env в os.environ (не перезатирая уже заданные)."""
    env_path = path or (ROOT_DIR / ".env")
    if not env_path.is_file():
        return
    try:
        content = env_path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _get(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _get_int(name: str, default: int) -> int:
    raw = _get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    raw = _get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(slots=True)
class Settings:
    bot_token: str
    sc_client_id: str | None
    extra_client_ids: list[str]
    proxy: str | None
    ytdlp_cookies: str | None
    download_dir: Path
    cache_dir: Path
    ffmpeg: str | None
    max_file_size: int
    max_duration: int
    max_playlist_tracks: int
    concurrency: int
    segment_concurrency: int
    request_timeout: float
    log_level: str
    use_cache: bool = True
    cache_max_mb: int = 2048
    allowed_user_ids: frozenset[int] = frozenset()
    user_cooldown: float = 3.0
    language: str = "en"

    @classmethod
    def from_env(cls) -> "Settings":
        token = _get("BOT_TOKEN") or _get("TELEGRAM_BOT_TOKEN") or _get("TG_BOT_TOKEN") or ""
        extra = [x.strip() for x in (_get("SC_EXTRA_CLIENT_IDS") or "").split(",") if x.strip()]
        ffmpeg = _get("FFMPEG_PATH") or shutil.which("ffmpeg") or shutil.which("avconv")
        download_dir = Path(_get("DOWNLOAD_DIR") or (Path(tempfile.gettempdir()) / "sc_downloader"))
        cache_dir = Path(_get("CACHE_DIR") or (ROOT_DIR / ".cache"))
        allowed: set[int] = set()
        for chunk in (_get("ALLOWED_USER_IDS") or "").split(","):
            chunk = chunk.strip()
            if chunk:
                try:
                    allowed.add(int(chunk))
                except ValueError:
                    pass
        return cls(
            bot_token=token,
            sc_client_id=_get("SC_CLIENT_ID"),
            extra_client_ids=extra,
            proxy=_get("PROXY") or _get("HTTPS_PROXY") or _get("HTTP_PROXY"),
            ytdlp_cookies=_get("YTDLP_COOKIES"),
            download_dir=download_dir,
            cache_dir=cache_dir,
            ffmpeg=ffmpeg,
            max_file_size=_get_int("MAX_FILE_SIZE_MB", 50) * 1024 * 1024,
            max_duration=_get_int("MAX_DURATION_MINUTES", 60) * 60,
            max_playlist_tracks=max(0, _get_int("MAX_PLAYLIST_TRACKS", 0)),
            concurrency=max(1, _get_int("CONCURRENCY", 3)),
            segment_concurrency=max(1, _get_int("SEGMENT_CONCURRENCY", 4)),
            request_timeout=_get_float("REQUEST_TIMEOUT", 30.0),
            log_level=(_get("LOG_LEVEL") or "INFO").upper(),
            use_cache=(_get("CACHE_ENABLED") or "1").lower() not in ("0", "false", "no", "off"),
            cache_max_mb=max(0, _get_int("CACHE_MAX_MB", 2048)),
            allowed_user_ids=frozenset(allowed),
            user_cooldown=max(0.0, _get_float("USER_COOLDOWN_SECONDS", 3.0)),
            language=normalize_language(_get("LANGUAGE")),
        )

    def problems(self) -> list[str]:
        issues: list[str] = []
        if not self.bot_token:
            issues.append(
                "BOT_TOKEN не задан. Откройте .env и впишите BOT_TOKEN=<токен от @BotFather>."
            )
        if not self.ffmpeg:
            issues.append(
                "ffmpeg не найден. Установите ffmpeg (или укажите FFMPEG_PATH в .env) — "
                "без него нельзя собрать mp3."
            )
        if self.ytdlp_cookies and not Path(self.ytdlp_cookies).is_file():
            issues.append(
                f"YTDLP_COOKIES указывает на несуществующий файл: {self.ytdlp_cookies}"
            )
        return issues
