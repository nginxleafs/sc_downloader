import os

import pytest

from conftest import FakeHttp
from hls import _aes128_cbc_decrypt, download_hls

PLAYLIST_URL = "https://cdn.example.com/p.m3u8"


async def test_download_hls_concat_order(tmp_path):
    http = FakeHttp(
        {
            PLAYLIST_URL: "#EXTM3U\n#EXTINF:1,\ns2.ts\n#EXTINF:1,\ns1.ts\n",
            "s1.ts": b"AAA",
            "s2.ts": b"BBBB",
        }
    )
    out = await download_hls(http, PLAYLIST_URL, tmp_path / "hls", concurrency=2)
    # склейка строго в порядке плейлиста (s2, затем s1), а не в порядке завершения
    assert out.read_bytes() == b"BBBBAAA"


async def test_download_hls_byterange_sends_range_header(tmp_path):
    http = FakeHttp(
        {
            PLAYLIST_URL: (
                "#EXTM3U\n"
                "#EXT-X-BYTERANGE:3@0\n#EXTINF:1,\nall.bin\n"
                "#EXT-X-BYTERANGE:4@3\n#EXTINF:1,\nall.bin\n"
            ),
            "all.bin": b"AAABBBBC",
        }
    )
    out = await download_hls(http, PLAYLIST_URL, tmp_path / "hls", concurrency=1)
    ranges = [c["headers"].get("Range") for c in http.calls if "all.bin" in c["url"]]
    assert sorted(r for r in ranges if r) == ["bytes=0-2", "bytes=3-6"]
    assert out.read_bytes() == b"AAABBBB"


async def test_download_hls_segment_error_cancels_others(tmp_path):
    def handler(url, params, headers):
        if "bad.ts" in url:
            return 500, b"err"
        return 200, b"OK"

    http = FakeHttp(
        {
            PLAYLIST_URL: "#EXTM3U\n#EXTINF:1,\nbad.ts\n#EXTINF:1,\ngood.ts\n",
            ".ts": handler,
        }
    )
    with pytest.raises(Exception):
        await download_hls(http, PLAYLIST_URL, tmp_path / "hls", concurrency=1)


async def test_download_hls_aes128_decrypt(tmp_path):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key = b"0123456789abcdef"
    iv = b"\x00" * 15 + b"\x01"
    plaintext = b"hello hls audio " * 4
    pad = 16 - len(plaintext) % 16
    padded = plaintext + bytes([pad]) * pad
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()

    http = FakeHttp(
        {
            PLAYLIST_URL: (
                "#EXTM3U\n"
                f'#EXT-X-KEY:METHOD=AES-128,URI="k.bin",IV=0x{iv.hex()}\n'
                "#EXTINF:1,\ns1.ts\n"
            ),
            "k.bin": key,
            "s1.ts": ciphertext,
        }
    )
    out = await download_hls(http, PLAYLIST_URL, tmp_path / "hls", concurrency=1)
    assert out.read_bytes() == plaintext


async def test_aes128_decrypt_function():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key = b"k" * 16
    iv = os.urandom(16)
    data = b"abc" * 5
    pad = 16 - len(data) % 16
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = enc.update(data + bytes([pad]) * pad) + enc.finalize()
    assert await _aes128_cbc_decrypt(key, iv, ct) == data
