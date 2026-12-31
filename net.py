"""HTTP-клиент с ретраями, ротацией параметров и защитой от 429."""
from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

USER_AGENTS = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
)

RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504, 522, 524}


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str = "", headers: dict | None = None):
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
        self.url = url
        self.body = body
        self.headers = headers or {}


class HttpClient:
    """Тонкая обёртка над aiohttp.Session с ретраями.

    Умеет:
      * повторять запрос при сетевых ошибках и 5xx/429 с экспоненциальной паузой;
      * отдавать ``Retry-After`` как есть (SoundCloud присылает его в секундах);
      * отдавать прокси из настроек.
    """

    def __init__(self, timeout: float = 30.0, proxy: str | None = None, max_retries: int = 3):
        self.timeout = timeout
        self.proxy = proxy
        self.max_retries = max_retries
        self._session: aiohttp.ClientSession | None = None
        self._user_agent = random.choice(USER_AGENTS)

    async def __aenter__(self) -> "HttpClient":
        connector = aiohttp.TCPConnector(limit=32, limit_per_host=8, ttl_dns_cache=300)
        timeout = aiohttp.ClientTimeout(total=self.timeout, connect=min(15.0, self.timeout))
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers={
                "User-Agent": self._user_agent,
                "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
                "Accept": "*/*",
            },
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            raise RuntimeError("HttpClient используется вне async with")
        return self._session

    def _retry_delay(self, attempt: int, response: aiohttp.ClientResponse | None = None) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return min(60.0, max(0.5, float(retry_after)))
                except ValueError:
                    pass
        return min(30.0, (2 ** attempt) + random.random() * 0.5)

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        data: Any = None,
        timeout: float | None = None,
        retry_statuses: set[int] | None = None,
        raise_for_status: bool = True,
    ) -> tuple[int, bytes, dict[str, str]]:
        """Выполняет запрос и возвращает (status, body, headers).

        При raise_for_status=False ошибки 4xx возвращаются как есть — это нужно
        SoundCloud API, где 401/403/404 имеют разный смысл.
        """
        statuses = retry_statuses if retry_statuses is not None else RETRY_STATUSES
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                req_timeout = aiohttp.ClientTimeout(total=timeout) if timeout else None
                async with self.session.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    json=json,
                    data=data,
                    proxy=self.proxy,
                    timeout=req_timeout,
                ) as resp:
                    body = await resp.read()
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    if resp.status in statuses and attempt < self.max_retries:
                        delay = self._retry_delay(attempt, resp)
                        log.warning(
                            "HTTP %s %s -> %s, повтор через %.1fс (%d/%d)",
                            method, url.split("?")[0][-80:], resp.status, delay,
                            attempt + 1, self.max_retries,
                        )
                        await asyncio.sleep(delay)
                        continue
                    if raise_for_status and resp.status >= 400:
                        raise HttpError(resp.status, url, body[:500].decode("utf-8", "replace"), hdrs)
                    return resp.status, body, hdrs
            except HttpError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = self._retry_delay(attempt)
                    log.warning(
                        "Сетевая ошибка %s (%s), повтор через %.1fс (%d/%d)",
                        url.split("?")[0][-80:], exc.__class__.__name__, delay,
                        attempt + 1, self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise
        if last_exc:
            raise last_exc
        raise HttpError(0, url)

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> tuple[int, Any]:
        import json as _json

        status, body, _ = await self.request(
            "GET", url, params=params, headers=headers, raise_for_status=raise_for_status
        )
        if not body:
            return status, None
        try:
            return status, _json.loads(body)
        except ValueError:
            return status, None

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        status, body, _ = await self.request("GET", url, params=params, headers=headers)
        return status, body.decode("utf-8", "replace")

    async def get_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> bytes:
        _, body, _ = await self.request("GET", url, headers=headers, timeout=timeout)
        return body
