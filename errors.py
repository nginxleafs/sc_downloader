"""Ошибки загрузчика, которые бот показывает пользователю."""
from __future__ import annotations


class DownloaderError(Exception):
    """Базовая ошибка с сообщением для пользователя."""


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
        super().__init__(f"Размер {size} превышает лимит {limit}")
        self.size = size
        self.limit = limit


class DownloadFailedError(DownloaderError):
    """Не удалось скачать/сконвертировать."""
