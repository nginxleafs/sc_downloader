"""Скачивание аудио: прямые ссылки и HLS (с ручным разбором плейлистов как запасной путь)."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from errors import DownloadSizeError  # noqa: F401  (реэкспорт для обратной совместимости)
from net import HttpClient

log = logging.getLogger(__name__)

HLS_HEADERS = {
    "Origin": "https://soundcloud.com",
    "Referer": "https://soundcloud.com/",
    "Accept": "*/*",
}


@dataclass(slots=True)
class HlsSegment:
    url: str
    duration: float = 0.0
    key_uri: str | None = None
    key_iv: bytes | None = None
    map_uri: str | None = None
    range_offset: int | None = None
    range_length: int | None = None


@dataclass(slots=True)
class HlsPlaylist:
    segments: list[HlsSegment] = field(default_factory=list)
    keys: dict[str, str] = field(default_factory=dict)  # uri -> method
    encrypted: bool = False
    is_master: bool = False
    variant_urls: list[str] = field(default_factory=list)


async def fetch_playlist(http: HttpClient, url: str, depth: int = 0) -> HlsPlaylist:
    """Загружает m3u8 и разворачивает master-плейлист до медиа-плейлиста."""
    _, text = await http.get_text(url, headers=HLS_HEADERS)
    pl = parse_m3u8(text, url)
    if pl.is_master and pl.variant_urls and depth < 2:
        # выбираем вариант с максимальным BANDWIDTH (список уже отсортирован)
        for variant in pl.variant_urls:
            try:
                return await fetch_playlist(http, variant, depth + 1)
            except Exception as exc:  # noqa: BLE001
                log.warning("Вариант HLS не открылся (%s): %s", variant[:80], exc)
    return pl


def parse_m3u8(text: str, base_url: str) -> HlsPlaylist:
    pl = HlsPlaylist()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    pending_key: str | None = None
    pending_iv: bytes | None = None
    pending_duration = 0.0
    pending_byterange: tuple[int, int | None] | None = None
    map_uri: str | None = None
    variants: list[tuple[int, str]] = []
    # конец последнего диапазона для каждого файла — для BYTERANGE без @offset
    last_range_end: dict[str, int] = {}

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF"):
            bw = 0
            m = re.search(r"BANDWIDTH=(\d+)", line)
            if m:
                bw = int(m.group(1))
            if i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                variants.append((bw, urljoin(base_url, lines[i + 1])))
                i += 1
        elif line.startswith("#EXT-X-KEY"):
            method = _attr(line, "METHOD") or "NONE"
            uri = _attr(line, "URI")
            iv_hex = _attr(line, "IV")
            if method.upper() == "NONE":
                pending_key = None
                pending_iv = None
            else:
                pl.encrypted = True
                pending_key = urljoin(base_url, uri) if uri else None
                pending_iv = _parse_iv(iv_hex)
        elif line.startswith("#EXT-X-MAP"):
            uri = _attr(line, "URI")
            if uri:
                map_uri = urljoin(base_url, uri)
        elif line.startswith("#EXT-X-BYTERANGE"):
            m = re.match(r"#EXT-X-BYTERANGE:(\d+)(?:@(\d+))?", line)
            if m:
                length = int(m.group(1))
                offset = int(m.group(2)) if m.group(2) is not None else None
                pending_byterange = (length, offset)
        elif line.startswith("#EXTINF"):
            m = re.match(r"#EXTINF:([\d.]+)", line)
            if m:
                pending_duration = float(m.group(1))
        elif not line.startswith("#"):
            url = urljoin(base_url, line)
            range_offset: int | None = None
            range_length: int | None = None
            if pending_byterange:
                length, offset = pending_byterange
                if offset is None:
                    offset = last_range_end.get(url, 0)
                range_offset = offset
                range_length = length
                last_range_end[url] = offset + length
                pending_byterange = None
            pl.segments.append(
                HlsSegment(
                    url=url,
                    duration=pending_duration,
                    key_uri=pending_key,
                    key_iv=pending_iv,
                    map_uri=map_uri,
                    range_offset=range_offset,
                    range_length=range_length,
                )
            )
            pending_duration = 0.0
        i += 1

    if variants:
        pl.is_master = True
        variants.sort(key=lambda x: x[0], reverse=True)
        pl.variant_urls = [u for _, u in variants]
    return pl


def _attr(line: str, name: str) -> str | None:
    m = re.search(rf'{name}="([^"]*)"', line)
    if m:
        return m.group(1)
    m = re.search(rf"{name}=([^,]+)", line)
    return m.group(1).strip() if m else None


def _parse_iv(iv: str | None) -> bytes | None:
    if not iv:
        return None
    iv = iv.strip().lower()
    if iv.startswith("0x"):
        iv = iv[2:]
    try:
        return bytes.fromhex(iv.zfill(32))
    except ValueError:
        return None


# ---------------------------------------------------------------- скачивание


async def download_file(
    http: HttpClient,
    url: str,
    dest: Path,
    *,
    headers: dict[str, str] | None = None,
    max_size: int | None = None,
    progress: callable | None = None,
) -> int:
    """Скачивает один файл по прямой ссылке (потоково, с лимитом). Возвращает размер."""
    size = await http.download_to_file(
        url,
        dest,
        headers=headers or HLS_HEADERS,
        max_size=max_size,
        timeout=max(http.timeout, 120.0),
    )
    if progress:
        progress(size, size)
    return size


async def download_hls(
    http: HttpClient,
    playlist_url: str,
    dest_dir: Path,
    *,
    concurrency: int = 4,
) -> Path:
    """Скачивает HLS-поток сегментами и возвращает путь к склеенному файлу.

    Поддерживает обычные (незашифрованные) плейлисты и AES-128.
    """
    pl = await fetch_playlist(http, playlist_url)
    if not pl.segments:
        raise RuntimeError("В HLS-плейлисте нет сегментов")

    dest_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(concurrency)

    # ключи для AES-128 (если есть)
    key_cache: dict[str, bytes] = {}
    for seg in pl.segments:
        if seg.key_uri and seg.key_uri not in key_cache:
            key_cache[seg.key_uri] = await http.get_bytes(seg.key_uri, headers=HLS_HEADERS)

    async def fetch(idx: int, seg: HlsSegment) -> Path:
        async with sem:
            path = dest_dir / f"seg_{idx:05d}.bin"
            headers = dict(HLS_HEADERS)
            if seg.range_length:
                start = seg.range_offset or 0
                headers["Range"] = f"bytes={start}-{start + seg.range_length - 1}"
            body = await http.get_bytes(
                seg.url, headers=headers, timeout=max(http.timeout, 120.0)
            )
            if seg.key_uri:
                iv = seg.key_iv or _seq_iv(idx)
                body = await _aes128_cbc_decrypt(key_cache[seg.key_uri], iv, body)
            path.write_bytes(body)
            return path

    tasks = [asyncio.create_task(fetch(i, s)) for i, s in enumerate(pl.segments)]
    paths: list[Path] = []
    try:
        for coro in asyncio.as_completed(tasks):
            paths.append(await coro)
    except BaseException:
        for t in tasks:
            t.cancel()
        raise

    # порядок важен: берём пути в порядке индексов
    parts = [dest_dir / f"seg_{i:05d}.bin" for i in range(len(pl.segments))]
    out = dest_dir / "concat.bin"
    with out.open("wb") as fh:
        if pl.segments[0].map_uri:
            init = await http.get_bytes(pl.segments[0].map_uri, headers=HLS_HEADERS)
            fh.write(init)
        for p in parts:
            if p.exists():
                fh.write(p.read_bytes())
    for p in parts:
        p.unlink(missing_ok=True)
    return out


def _seq_iv(seq: int) -> bytes:
    return seq.to_bytes(16, "big")


async def _aes128_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-128-CBC с PKCS7. Использует cryptography, openssl или ffmpeg — что найдётся."""
    if len(key) != 16:
        raise RuntimeError("Неверная длина ключа AES-128")
    # 1) cryptography
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # type: ignore

        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        out = dec.update(data) + dec.finalize()
        return _unpad(out)
    except ImportError:
        pass
    # 2) openssl — без блокировки event loop
    import shutil

    if shutil.which("openssl"):
        proc = await asyncio.create_subprocess_exec(
            "openssl", "enc", "-d", "-aes-128-cbc",
            "-K", key.hex(), "-iv", iv.hex(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate(input=data)
        if proc.returncode == 0:
            return _unpad(stdout)
    raise RuntimeError("Нет доступного AES-128 декриптора (установите cryptography или openssl)")


def _unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return data
