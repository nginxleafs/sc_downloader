from soundcloud import extract_soundcloud_urls, is_soundcloud_url


def test_track_url():
    text = "https://soundcloud.com/artist/track"
    assert extract_soundcloud_urls(text) == [text]


def test_playlist_set_url():
    text = "https://soundcloud.com/artist/sets/my-set"
    assert extract_soundcloud_urls(text) == [text]


def test_private_url():
    text = "https://soundcloud.com/artist/track/s-XXXX"
    assert extract_soundcloud_urls(text) == [text]


def test_mobile_subdomains():
    urls = extract_soundcloud_urls(
        "https://m.soundcloud.com/a/b и https://mobile.soundcloud.com/c/d"
    )
    assert urls == ["https://m.soundcloud.com/a/b", "https://mobile.soundcloud.com/c/d"]


def test_trailing_punctuation_stripped():
    text = "Слушай https://soundcloud.com/artist/track)."
    assert extract_soundcloud_urls(text) == ["https://soundcloud.com/artist/track"]


def test_duplicates_removed():
    text = "https://soundcloud.com/a/b https://soundcloud.com/a/b"
    assert extract_soundcloud_urls(text) == ["https://soundcloud.com/a/b"]


def test_non_soundcloud_ignored():
    assert extract_soundcloud_urls("https://youtube.com/watch?v=123") == []
    assert extract_soundcloud_urls("") == []
    assert extract_soundcloud_urls(None) == []


def test_is_soundcloud_url():
    assert is_soundcloud_url("look https://soundcloud.com/a/b")
    assert not is_soundcloud_url("hello world")
