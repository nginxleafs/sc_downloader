from pathlib import Path

from downloader import _looks_like_mp3


def _write(tmp_path: Path, data: bytes) -> Path:
    p = tmp_path / "f.bin"
    p.write_bytes(data)
    return p


def test_empty_file(tmp_path):
    assert _looks_like_mp3(_write(tmp_path, b"")) is False


def test_one_byte(tmp_path):
    assert _looks_like_mp3(_write(tmp_path, b"\xff")) is False


def test_id3_header(tmp_path):
    assert _looks_like_mp3(_write(tmp_path, b"ID3\x04\x00")) is True


def test_mp3_frame_sync(tmp_path):
    assert _looks_like_mp3(_write(tmp_path, b"\xff\xfb\x90\x00")) is True


def test_text_file(tmp_path):
    assert _looks_like_mp3(_write(tmp_path, b"hello world")) is False


def test_missing_file(tmp_path):
    assert _looks_like_mp3(tmp_path / "nope.mp3") is False
