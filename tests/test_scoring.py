import pytest

from sources import _norm, score_result


def test_norm_cyrillic_preserved():
    assert _norm("Кино — Группа крови") == "кино группа крови"


def test_norm_latin_and_punctuation():
    assert _norm("Hello, World!") == "hello world"
    assert _norm("  AC/DC  ") == "ac dc"


def test_norm_empty():
    assert _norm(None) == ""
    assert _norm("") == ""
    assert _norm("!!!") == ""


def test_score_cyrillic_found():
    assert score_result("Кино Группа крови", "Группа крови", None, None) > 0.45


def test_score_exact_match():
    score = score_result("Test Track", "Test Track", None, None)
    assert score >= 0.99


def test_score_containment_bonus():
    assert score_result("группа крови", "Кино группа крови", None, None) >= 0.85


def test_score_empty():
    assert score_result("", "t", None, None) == 0.0
    assert score_result("q", "", None, None) == 0.0


def test_score_duration_bonus():
    base = score_result("song", "song", None, None)
    with_dur = score_result("song", "song", 200.0, 202.0)
    assert with_dur == pytest.approx(base + 0.30)


def test_score_translit_mixed_query():
    # kino ↔ кино: учитываем транслит
    assert score_result("kino gruppa krovi", "Кино Группа крови", None, None) > 0.8
