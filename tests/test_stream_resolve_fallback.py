"""resolve_stream must survive renditions that cannot be remuxed into the cache.

ffmpeg 6.1 (Ubuntu 24.04, the Snap base) cannot copy HLS into Matroska, so
every HLS rendition fails the cache transfer while a progressive https one
works. The old loop retried the next HLS rendition, failed again and left the
previous wallpaper on screen.
"""

import pytest

from apricus import stream_session

SOURCE = "https://youtu.be/HbH-k6Us7UQ"


def _fmt(url, height, protocol):
    return {
        "url": url,
        "height": height,
        "width": height * 16 // 9,
        "protocol": protocol,
        "vcodec": "avc1",
        "acodec": "mp4a",
        "ext": "mp4",
        "http_headers": {},
    }


@pytest.fixture
def formats(monkeypatch):
    items = [
        _fmt("https://cdn/hls1080", 1080, "m3u8_native"),
        _fmt("https://cdn/hls720", 720, "m3u8_native"),
        _fmt("https://cdn/p360.mp4", 360, "https"),
    ]
    monkeypatch.setattr(stream_session, "get_formats", lambda *a, **k: items)
    monkeypatch.setattr(
        stream_session,
        "select_stream_video",
        lambda fmts, target, quality: (
            max(fmts, key=lambda f: f["height"])["url"],
            max(fmts, key=lambda f: f["height"])["width"],
            max(fmts, key=lambda f: f["height"])["height"],
        ),
    )
    return items


def _rpc(fail_when, calls):
    def rpc(request):
        if request["op"] == "lookup":
            return {}
        calls.append(request["video"])
        if fail_when(request["video"]):
            raise RuntimeError("Incomplete media")
        return {"uri": "file:///cache/v.mkv", "cached": False}

    return rpc


def test_failed_hls_skips_every_hls_rendition_and_uses_progressive(formats, monkeypatch):
    monkeypatch.setattr(stream_session, "wait_local", lambda *a, **k: None)
    calls = []
    result = stream_session.resolve_stream(
        SOURCE, 1080, "auto", rpc=_rpc(lambda v: "hls" in v, calls), use_session=False
    )
    assert calls == ["https://cdn/hls1080", "https://cdn/p360.mp4"]
    assert result[0] == "file:///cache/v.mkv"
    assert result[4] == "saving"


def test_when_nothing_can_be_cached_the_stream_plays_directly(formats, monkeypatch):
    monkeypatch.setattr(stream_session, "wait_local", lambda *a, **k: None)
    calls = []
    result = stream_session.resolve_stream(
        SOURCE, 1080, "auto", rpc=_rpc(lambda v: True, calls), use_session=False
    )
    assert result[0] == "https://cdn/hls1080"
    assert result[1:3] == (1920, 1080)
    assert result[4] == "streaming"


def test_nothing_to_play_still_raises(monkeypatch):
    monkeypatch.setattr(stream_session, "get_formats", lambda *a, **k: [])
    with pytest.raises(RuntimeError):
        stream_session.resolve_stream(SOURCE, 1080, "auto", rpc=lambda r: {}, use_session=False)


def test_describe_failure_never_includes_messages():
    try:
        try:
            raise OSError("https://rr1.googlevideo.com/videoplayback?sig=SECRET")
        except OSError as inner:
            raise RuntimeError("Incomplete media") from inner
    except RuntimeError as error:
        text = stream_session.describe_failure(error)
    assert text == "RuntimeError <- OSError"
    assert "SECRET" not in text and "googlevideo" not in text


def test_stale_session_does_not_abort_startup(formats, monkeypatch):
    """A prepared session whose local job now answers 503 must not fail startup."""
    from urllib.error import HTTPError

    def wait_local(uri, timeout):
        if uri == "http://127.0.0.1:1/stale":
            raise HTTPError(uri, 503, "gone", {}, None)

    monkeypatch.setattr(stream_session, "wait_local", wait_local)
    calls = []

    def rpc(request):
        if request["op"] == "session":
            return {"result": ["http://127.0.0.1:1/stale", 1920, 1080, "x", "saving"]}
        return _rpc(lambda v: "hls" in v, calls)(request)

    result = stream_session.resolve_stream(SOURCE, 1080, "auto", rpc=rpc)
    assert result[0] == "file:///cache/v.mkv"
    assert calls == ["https://cdn/hls1080", "https://cdn/p360.mp4"]


def test_stale_cache_entry_does_not_abort_startup(formats, monkeypatch):
    from urllib.error import HTTPError

    def wait_local(uri, timeout):
        if uri == "http://127.0.0.1:1/old":
            raise HTTPError(uri, 404, "gone", {}, None)

    monkeypatch.setattr(stream_session, "wait_local", wait_local)
    calls = []

    def rpc(request):
        if request["op"] == "lookup":
            return {"uri": "http://127.0.0.1:1/old", "width": 1920, "height": 1080}
        return _rpc(lambda v: False, calls)(request)

    result = stream_session.resolve_stream(SOURCE, 1080, "auto", rpc=rpc, use_session=False)
    assert result[4] == "saving"


def test_hls_transfer_uses_mpegts_and_others_keep_matroska():
    from types import SimpleNamespace

    from apricus.stream_cache import Transfer

    manager = SimpleNamespace(
        store=SimpleNamespace(file=lambda key, res: __import__("pathlib").Path("/c/x.mkv"))
    )
    hls = Transfer(manager, "k", "1920x1080", "https://cdn/v", None, "auto", hls=True).command()
    plain = Transfer(manager, "k", "1920x1080", "https://cdn/v", None, "auto").command()
    assert hls[hls.index("-f") + 1] == "mpegts" and "-cluster_time_limit" not in hls
    assert plain[plain.index("-f") + 1] == "matroska" and "-cluster_time_limit" in plain
