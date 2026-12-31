from types import SimpleNamespace

from handlers import (
    SearchSession,
    _clip_esc,
    _esc,
    _is_file_id_error,
    _safe_filename,
    _search_results_keyboard,
    _user_key,
)
from sources import SearchResult


def test_esc():
    assert _esc("a & b <c>") == "a &amp; b &lt;c&gt;"
    assert _esc(None) == ""
    assert _esc("") == ""


def test_clip_esc_cuts_before_escaping():
    text = "a&b&c&d&e&f"
    out = _clip_esc(text, 5)
    # обрезаем до "a&b&…" и только потом экранируем — сущность не разрезана
    assert out == "a&amp;b&amp;…"
    assert out.count("&amp;") == 2
    assert "&am;" not in out

    # длинный текст: результат — валидные сущности
    out2 = _clip_esc("&" * 100, 60)
    assert out2 == "&amp;" * 58 + "…" or ("&am;" not in out2 and out2.endswith("…"))


def test_clip_esc_short_text():
    assert _clip_esc("ok", 10) == "ok"
    assert _clip_esc(None, 10) == ""
    assert _clip_esc("a<b", 10) == "a&lt;b"


def test_safe_filename():
    assert _safe_filename(None) == "track"
    assert _safe_filename('a/b:c*d?"e') == "a_b_c_d_e"
    assert len(_safe_filename("x" * 200)) == 80
    assert _safe_filename("  . ") == "track"


def test_user_key_message_and_callback():
    msg = SimpleNamespace(from_user=SimpleNamespace(id=7), chat=SimpleNamespace(id=100))
    assert _user_key(msg) == "100:7"

    cb = SimpleNamespace(
        from_user=SimpleNamespace(id=7),
        message=SimpleNamespace(chat=SimpleNamespace(id=100)),
    )
    assert _user_key(cb) == "100:7"

    cb_no_msg = SimpleNamespace(from_user=SimpleNamespace(id=7), message=None)
    assert _user_key(cb_no_msg) == "0:7"


def test_search_keyboard_has_sid_in_callback_data():
    results = [
        SearchResult(source="soundcloud", url="u1", title="One", artist="A"),
        SearchResult(source="audius", url="u2", title="Two", artist="B"),
    ]
    kb = _search_results_keyboard(results, "abc12345")
    datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert "pick:abc12345:0" in datas
    assert "pick:abc12345:1" in datas
    # кнопки «Другой запрос» нет: последняя строка — результат поиска
    assert "search:start" not in datas
    assert datas[-1] == "pick:abc12345:1"


def test_search_session_sid_unique():
    a = SearchSession()
    b = SearchSession()
    assert a.sid and b.sid and a.sid != b.sid
    assert len(a.sid) == 8


def test_is_file_id_error():
    assert _is_file_id_error(Exception("Bad Request: wrong file identifier/HTTP URL specified"))
    assert _is_file_id_error(Exception("Bad Request: file_id is invalid"))
    assert not _is_file_id_error(Exception("Bad Request: chat not found"))
