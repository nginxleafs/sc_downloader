"""Локализация: каталог полный, язык выбирается и сохраняется, ошибки переводятся."""
import json

import pytest

import storage
from errors import DownloadFailedError, DownloadSizeError, error_text
from i18n import CATALOG, DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, normalize_language, t


def test_every_key_has_every_language():
    for key, variants in CATALOG.items():
        assert set(variants) == set(SUPPORTED_LANGUAGES), key


def test_normalize_language_falls_back_to_default():
    assert normalize_language("RU") == "ru"
    assert normalize_language("ru-RU") == "ru"
    assert normalize_language("de") == DEFAULT_LANGUAGE
    assert normalize_language(None) == DEFAULT_LANGUAGE


def test_t_returns_requested_language_and_formats_params():
    assert t("download_failed", "ru") == "❌ Не удалось скачать трек."
    assert t("download_failed", "en") == "❌ Could not download the track."
    assert t("start_limits", "en", mb=50, minutes=60) == "Limit: up to 50 MB and 60 min per track."
    # неизвестный ключ — возвращается как есть, без падения
    assert t("no_such_key", "ru") == "no_such_key"


def test_downloader_error_is_translated_and_str_stays_english():
    exc = DownloadFailedError("err_no_streams")
    assert exc.text("ru") == "У трека нет доступных потоков."
    assert exc.text("en") == "The track has no available streams."
    assert str(exc) == "The track has no available streams."


def test_error_with_params_is_translated():
    exc = DownloadSizeError(60 * 1024 * 1024, 50 * 1024 * 1024)
    assert "превышает" in error_text(exc, "ru")
    assert "exceeds" in error_text(exc, "en")


def test_error_text_for_plain_exception_is_str():
    assert error_text(RuntimeError("boom"), "ru") == "boom"


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "user_settings.json"
    monkeypatch.setattr(storage, "USER_SETTINGS_FILE", path)
    return path


def test_user_language_roundtrip(settings_file):
    assert storage.get_user_language(42, "en") == "en"
    storage.set_user_language(42, "ru")
    assert storage.get_user_language(42, "en") == "ru"
    # ключи сохраняются как строки в json, но читаются обратно как int-ключи
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    assert data == {"42": {"language": "ru"}}
    storage.set_user_language(7, "en")
    assert storage.get_user_language(7, "ru") == "en"
    assert storage.get_user_language(42, "en") == "ru"


def test_user_language_ignores_unsupported_value(settings_file):
    settings_file.write_text(json.dumps({"5": {"language": "xx"}}), encoding="utf-8")
    assert storage.get_user_language(5, "ru") == "ru"
