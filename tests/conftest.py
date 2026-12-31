"""Общие фикстуры и фейки для тестов (без реальной сети)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402
from errors import DownloadSizeError  # noqa: E402
from net import HttpError  # noqa: E402


def make_settings(tmp_path: Path, **overrides) -> Settings:
    """Settings с временными каталогами и разумными тестовыми значениями."""
    defaults = dict(
        bot_token="test-token",
        sc_client_id=None,
        extra_client_ids=[],
        proxy=None,
        ytdlp_cookies=None,
        download_dir=tmp_path / "downloads",
        cache_dir=tmp_path / "cache",
        ffmpeg=None,
        max_file_size=10 * 1024 * 1024,
        max_duration=3600,
        max_playlist_tracks=0,
        concurrency=2,
        segment_concurrency=2,
        request_timeout=5.0,
        log_level="DEBUG",
        use_cache=True,
        cache_max_mb=2048,
        allowed_user_ids=frozenset(),
        user_cooldown=0.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


class FakeHttp:
    """Фейковый HttpClient: маршруты по подстроке URL, запоминает вызовы.

    Значение маршрута: bytes/str/dict/list (статус 200), кортеж (status, body[, headers])
    или callable(url, params, headers) -> то же самое.
    """

    def __init__(self, routes: dict | None = None, timeout: float = 10.0):
        self.routes: dict = dict(routes or {})
        self.timeout = timeout
        self.proxy = None
        self.max_retries = 0
        self.calls: list[dict] = []

    def add(self, key: str, value) -> None:
        self.routes[key] = value

    def _match(self, url: str):
        for key, value in self.routes.items():
            if key in url:
                return value
        raise AssertionError(f"Неожиданный HTTP-запрос: {url}")

    @staticmethod
    def _normalize(val) -> tuple[int, bytes, dict]:
        headers: dict = {}
        if isinstance(val, tuple):
            status, body = val[0], val[1]
            if len(val) > 2 and isinstance(val[2], dict):
                headers = val[2]
        else:
            status, body = 200, val
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        elif body is None:
            body = b""
        return status, body, headers

    def _respond(self, method: str, url: str, params, headers):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
            }
        )
        val = self._match(url)
        if callable(val):
            val = val(url, params, headers)
        return self._normalize(val)

    async def request(
        self,
        method: str,
        url: str,
        *,
        params=None,
        headers=None,
        json=None,
        data=None,
        timeout=None,
        retry_statuses=None,
        raise_for_status=True,
    ):
        status, body, hdrs = self._respond(method, url, params, headers)
        # фейковый сервер честно применяет Range: отдаёт запрошенный кусок
        rng = (headers or {}).get("Range") or (headers or {}).get("range")
        if status == 200 and rng and isinstance(rng, str) and rng.startswith("bytes="):
            m = re.match(r"bytes=(\d+)-(\d+)", rng)
            if m:
                start, end = int(m.group(1)), int(m.group(2))
                body = body[start:end + 1]
        if raise_for_status and status >= 400:
            raise HttpError(status, url, body[:500].decode("utf-8", "replace"), hdrs)
        return status, body, hdrs

    async def get_json(self, url, *, params=None, headers=None, raise_for_status=True):
        status, body, _ = await self.request(
            "GET", url, params=params, headers=headers, raise_for_status=raise_for_status
        )
        if not body:
            return status, None
        try:
            return status, json.loads(body)
        except ValueError:
            return status, None

    async def get_text(self, url, *, params=None, headers=None):
        status, body, _ = await self.request("GET", url, params=params, headers=headers)
        return status, body.decode("utf-8", "replace")

    async def get_bytes(self, url, *, headers=None, timeout=None):
        _, body, _ = await self.request("GET", url, headers=headers)
        return body

    async def download_to_file(
        self,
        url,
        dest,
        *,
        params=None,
        headers=None,
        max_size=None,
        timeout=None,
        retry_statuses=None,
    ):
        _, body, _ = await self.request("GET", url, params=params, headers=headers)
        if max_size and len(body) > max_size:
            raise DownloadSizeError(len(body), max_size)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return len(body)


@pytest.fixture
def fake_http() -> FakeHttp:
    return FakeHttp()
