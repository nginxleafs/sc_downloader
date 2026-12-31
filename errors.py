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


class DownloadFailedError(DownloaderError):
    """Не удалось скачать/сконвертировать."""
