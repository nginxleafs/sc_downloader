import os

import pytest

import config
from config import Settings, load_dotenv


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    mono_env = {}
    for k in list(os.environ):
        if k.startswith(("BOT_TOKEN", "CACHE_", "ALLOWED_", "USER_COOLDOWN", "SC_", "MAX_", "CONCURRENCY")):
            mono_env[k] = os.environ.pop(k)
    yield
    for k in list(os.environ):
        if k not in mono_env and k.startswith(("BOT_TOKEN", "CACHE_", "ALLOWED_", "USER_COOLDOWN", "SC_", "MAX_", "CONCURRENCY")):
            os.environ.pop(k, None)
    os.environ.update(mono_env)


def test_load_dotenv_quotes_export_comments(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "# comment\n"
        'BOT_TOKEN="123:abc"\n'
        "export SC_CLIENT_ID=deadbeef\n"
        "CACHE_ENABLED='0'\n"
        "not a pair\n"
        "MAX_DURATION_MINUTES=10 # inline\n",
        encoding="utf-8",
    )
    load_dotenv(env)
    assert os.environ["BOT_TOKEN"] == "123:abc"
    assert os.environ["SC_CLIENT_ID"] == "deadbeef"
    assert os.environ["CACHE_ENABLED"] == "0"
    assert os.environ["MAX_DURATION_MINUTES"] == "10 # inline"


def test_load_dotenv_does_not_override_existing(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "existing")
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=fromfile\n", encoding="utf-8")
    load_dotenv(env)
    assert os.environ["BOT_TOKEN"] == "existing"


def test_load_dotenv_missing_file(tmp_path):
    load_dotenv(tmp_path / "nope.env")  # не должно падать


def test_defaults():
    s = Settings.from_env()
    assert s.cache_max_mb == 2048
    assert s.use_cache is True
    assert s.allowed_user_ids == frozenset()
    assert s.user_cooldown == 3.0
    assert "BOT_TOKEN is not set" in " ".join(s.problems())


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("CACHE_MAX_MB", "100")
    monkeypatch.setenv("CACHE_ENABLED", "false")
    monkeypatch.setenv("ALLOWED_USER_IDS", "1, 2,bad")
    monkeypatch.setenv("USER_COOLDOWN_SECONDS", "0.5")
    monkeypatch.setenv("BOT_TOKEN", "t")
    s = Settings.from_env()
    assert s.cache_max_mb == 100
    assert s.use_cache is False
    assert s.allowed_user_ids == frozenset({1, 2})
    assert s.user_cooldown == 0.5
    # при заданном токене остаётся только проблема с ffmpeg (если его нет)
    assert all("BOT_TOKEN" not in p for p in s.problems())


def test_problems_missing_cookies(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "t")
    monkeypatch.setenv("YTDLP_COOKIES", str(tmp_path / "missing.txt"))
    monkeypatch.setattr(config.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    s = Settings.from_env()
    probs = s.problems()
    assert any("YTDLP_COOKIES" in p for p in probs)
