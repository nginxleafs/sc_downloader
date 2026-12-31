"""Ошибки загрузчика, которые бот показывает пользователю.

Сообщение задаётся ключом из i18n.CATALOG и параметрами. Для пользователя текст
строится через ``exc.text(lang)``, а ``str(exc)`` — на английском (для логов).
"""
from __future__ import annotations

from i18n import t


class DownloaderError(Exception):
    """Базовая ошибка с сообщением для пользователя (ключ из i18n)."""

    def __init__(self, key: str, **params: object):
        super().__init__(key)
        self.key = key
        self.params = params

    def text(self, lang: str | None) -> str:
        return t(self.key, lang, **self.params)

    def __str__(self) -> str:
        return t(self.key, "en", **self.params)


class InvalidUrlError(DownloaderError):
    """Ссылка не похожа на ссылку SoundCloud."""


class NotFoundError(DownloaderError):
    """Трек не найден или удалён."""


class PrivateTrackError(DownloaderError):
    """Приватный трек, нет доступа."""


class GeoBlockedError(DownloaderError):
    """Трек заблокирован в регионе."""


class DRMProtectedError(DownloaderError):
    """Поток зашифрован, обход не удался."""


class RateLimitError(DownloaderError):
    """SoundCloud временно ограничил запросы."""


class TooLongError(DownloaderError):
    """Трек длиннее разрешённого."""


class FileTooBigError(DownloaderError):
    """Файл больше лимита Telegram."""


class DownloadSizeError(FileTooBigError):
    """Скачиваемый файл превысил лимит размера (проверяется по ходу загрузки)."""

    def __init__(self, size: int, limit: int):
        super().__init__("err_size_exceeded", size=size, limit=limit)
        self.size = size
        self.limit = limit


class DownloadFailedError(DownloaderError):
    """Не удалось скачать/сконвертировать."""


def error_text(exc: BaseException, lang: str | None) -> str:
    """Текст ошибки для пользователя на языке ``lang``."""
    if isinstance(exc, DownloaderError):
        return exc.text(lang)
    return str(exc)
