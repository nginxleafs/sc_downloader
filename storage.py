import json
import logging
from pathlib import Path

from i18n import SUPPORTED_LANGUAGES, normalize_language

log = logging.getLogger(__name__)

# Файл для хранения настроек пользователей
USER_SETTINGS_FILE = Path("user_settings.json")

def load_user_settings() -> dict[int, dict]:
    """Загружает настройки пользователей из файла."""
    if not USER_SETTINGS_FILE.exists():
        return {}
    try:
        with open(USER_SETTINGS_FILE, "r", encoding="utf-8") as f:
            # Читаем ключи как int, так как json превращает их в строки
            data = json.load(f)
            return {int(k): v for k, v in data.items()}
    except (OSError, ValueError) as e:
        log.error("Ошибка загрузки user_settings: %s", e)
        return {}

def save_user_settings(settings: dict[int, dict]) -> None:
    """Сохраняет настройки пользователей в файл."""
    try:
        with open(USER_SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=4)
    except OSError as e:
        log.error("Ошибка сохранения user_settings: %s", e)


def get_user_language(user_id: int, default: str) -> str:
    """Язык пользователя из user_settings.json или язык по умолчанию."""
    lang = load_user_settings().get(user_id, {}).get("language")
    if lang in SUPPORTED_LANGUAGES:
        return lang
    return normalize_language(default)


def set_user_language(user_id: int, lang: str) -> None:
    """Сохраняет язык пользователя в user_settings.json."""
    settings = load_user_settings()
    settings.setdefault(user_id, {})["language"] = lang
    save_user_settings(settings)
