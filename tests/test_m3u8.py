from hls import parse_m3u8

BASE = "https://cdn.example.com/path/playlist.m3u8"


def test_simple_playlist_order_and_durations():
    text = """
#EXTM3U
#EXTINF:4.0,
seg1.ts
#EXTINF:5.5,
seg2.ts
"""
    pl = parse_m3u8(text, BASE)
    assert [s.url for s in pl.segments] == [
        "https://cdn.example.com/path/seg1.ts",
        "https://cdn.example.com/path/seg2.ts",
    ]
    assert [s.duration for s in pl.segments] == [4.0, 5.5]
    assert pl.is_master is False


def test_master_playlist_bandwidth_sorted_desc():
    text = """
#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=100000
low.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=500000
high.m3u8
"""
    pl = parse_m3u8(text, BASE)
    assert pl.is_master is True
    assert pl.variant_urls == [
        "https://cdn.example.com/path/high.m3u8",
        "https://cdn.example.com/path/low.m3u8",
    ]


def test_ext_x_key_with_iv():
    text = """
#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x00000000000000000000000000000001
#EXTINF:4.0,
seg.ts
"""
    pl = parse_m3u8(text, BASE)
    seg = pl.segments[0]
    assert pl.encrypted is True
    assert seg.key_uri == "https://cdn.example.com/path/key.bin"
    assert seg.key_iv == (1).to_bytes(16, "big")


def test_ext_x_key_without_iv_and_method_none():
    text = """
#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="k.bin"
#EXTINF:4.0,
s1.ts
#EXT-X-KEY:METHOD=NONE
#EXTINF:4.0,
s2.ts
"""
    pl = parse_m3u8(text, BASE)
    assert pl.segments[0].key_uri.endswith("k.bin")
    assert pl.segments[0].key_iv is None
    assert pl.segments[1].key_uri is None


def test_ext_x_map():
    text = """
#EXTM3U
#EXT-X-MAP:URI="init.mp4"
#EXTINF:4.0,
s1.ts
"""
    pl = parse_m3u8(text, BASE)
    assert pl.segments[0].map_uri == "https://cdn.example.com/path/init.mp4"


def test_byterange_explicit_and_implicit_offset():
    text = """
#EXTM3U
#EXT-X-BYTERANGE:100@0
#EXTINF:4.0,
all.ts
#EXT-X-BYTERANGE:200@100
#EXTINF:4.0,
all.ts
#EXT-X-BYTERANGE:300
#EXTINF:4.0,
all.ts
"""
    pl = parse_m3u8(text, BASE)
    segs = pl.segments
    assert "#range=" not in segs[0].url
    assert (segs[0].range_offset, segs[0].range_length) == (0, 100)
    assert (segs[1].range_offset, segs[1].range_length) == (100, 200)
    # без @offset — смещение продолжает предыдущий диапазон того же файла
    assert (segs[2].range_offset, segs[2].range_length) == (300, 300)
    assert segs[0].url == segs[1].url == segs[2].url == "https://cdn.example.com/path/all.ts"


def test_byterange_implicit_first_offset_is_zero():
    text = """
#EXTM3U
#EXT-X-BYTERANGE:50
#EXTINF:4.0,
a.ts
"""
    pl = parse_m3u8(text, BASE)
    assert (pl.segments[0].range_offset, pl.segments[0].range_length) == (0, 50)
