"""Panel observation is read-only, bounded and distinct from desired policy."""

import json
from unittest.mock import Mock, patch

from gi.repository import GLib

from apricus.panel_status import PanelStatus
from apricus.policy import PlaybackPolicyEngine


def fixture():
    type_ = type("Server", (), {"engine_snapshot": property(lambda self: self.policy.snapshot())})
    server = type_()
    server.policy = PlaybackPolicyEngine()
    server.config = {"mode": "MODE_VIDEO"}
    changed, connection = Mock(), Mock()
    clock = Mock(return_value=0)
    return server, connection, changed, clock


def test_observed_state_reasons_revision_and_lease():
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    with patch("apricus.panel_status.GLib.timeout_add", return_value=42) as timer:
        initial = json.loads(status.read())
        assert initial["state"] == "unavailable"
        assert initial["desired"] == "playing"
        timer.assert_called_once()
        token = status.pending
        connection.call_finish.return_value = GLib.Variant(
            "(a{sv})", ({"playback_state": GLib.Variant("s", "playing")},)
        )
        status._received(connection, None, token)
        assert status.value["state"] == "playing"
        server.policy.request_manual_pause()
        status._tick()
        assert status.value["desired"] == "paused"
        assert status.value["state"] == "playing"  # Fade not completed.
        previous = status.revision
        server.policy.reason_active_changed("fullscreen", True)
        status._tick()
        assert status.revision > previous  # Reason-only change must notify.
        assert "fullscreen" in status.value["reasons"]
        assert status.value["manual_pause"]
        clock.return_value = 21
        assert status._tick() is False
        assert status.source == 0


def test_stop_and_late_callback_cleanup():
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    with patch("apricus.panel_status.GLib.timeout_add", return_value=42):
        status.read()
    token = status.pending
    server.policy.request_manual_stop()
    status._publish()
    assert status.value["state"] == "stopped"
    with patch("apricus.panel_status.GLib.source_remove") as remove:
        status.close()
        remove.assert_called_once_with(42)
    previous = status.revision
    connection.call_finish.return_value = GLib.Variant(
        "(a{sv})", ({"playback_state": GLib.Variant("s", "playing")},)
    )
    status._received(connection, None, token)
    assert status.revision == previous
    assert status.pending is None


def test_player_failure_is_sanitized_and_does_not_expose_media():
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    with patch("apricus.panel_status.GLib.timeout_add", return_value=42):
        status.read()
    connection.call_finish.return_value = GLib.Variant(
        "(a{sv})", ({"last_error": GLib.Variant("s", "/private/video.mp4 failed")},)
    )
    status._received(connection, None, status.pending)
    assert status.value["error"] is True
    assert "/private" not in json.dumps(status.value)
    connection.call_finish.side_effect = GLib.Error("gone")
    status._tick()
    status._received(connection, None, status.pending)
    assert status.value["state"] == "unavailable"
    assert status.value["error"] is False


def test_web_reads_boolean_without_broken_legacy_getall_contract():
    server, connection, changed, clock = fixture()
    server.config["mode"] = "MODE_WEBPAGE"
    status = PanelStatus(server, connection, changed, clock)
    with patch("apricus.panel_status.GLib.timeout_add", return_value=42):
        status.read()
    args = connection.call.call_args.args
    assert args[3] == "Get"
    assert args[4].unpack()[1] == "is_playing"
    connection.call_finish.return_value = GLib.Variant("(v)", (GLib.Variant("b", False),))
    status._received(connection, None, status.pending, web=True)
    assert status.value["state"] == "paused"


def test_direct_observation_reads_has_audio_from_the_player():
    for props, expected in (
        (
            {"playback_state": GLib.Variant("s", "playing"), "has_audio": GLib.Variant("b", False)},
            False,
        ),
        (
            {"playback_state": GLib.Variant("s", "playing"), "has_audio": GLib.Variant("b", True)},
            True,
        ),
        # Players without the property keep the controls.
        ({"playback_state": GLib.Variant("s", "playing")}, True),
    ):
        server, connection, changed, clock = fixture()
        status = PanelStatus(server, connection, changed, clock)
        with patch("apricus.panel_status.GLib.timeout_add", return_value=42):
            status.read()
        token = status.pending
        connection.call_finish.return_value = GLib.Variant("(a{sv})", (props,))
        status._received(connection, None, token)
        assert status.value["has_audio"] is expected
        with patch("apricus.panel_status.GLib.source_remove"):
            status.close()


def test_payload_carries_thumbnail_position_and_upcoming(tmp_path, monkeypatch):
    import hashlib

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    videos = [f"/v/clip{i}.mp4" for i in range(5)]
    large = tmp_path / "thumbnails" / "large"
    large.mkdir(parents=True)
    digest = hashlib.md5(  # noqa: S324
        GLib.filename_to_uri(videos[2], None).encode(), usedforsecurity=False
    ).hexdigest()
    (large / f"{digest}.png").write_bytes(b"png")
    server, connection, changed, clock = fixture()
    server.config = {
        "mode": "MODE_PLAYLIST",
        "playlist": {"Default": videos},
    }
    status = PanelStatus(server, None, changed, clock)
    status._media_config = {"playlist_position": {"Default": 3}}
    status._media_checked = 10**9  # keep the injected position
    status._publish()
    value = status.value
    assert (value["position"], value["total"]) == (4, 5)
    assert value["title"] == "clip3.mp4"
    assert [u["title"] for u in value["upcoming"]] == ["clip4.mp4", "clip0.mp4", "clip1.mp4"]
    assert value["thumb"] == ""  # clip3 has no cached thumbnail
    status._media_config = {"playlist_position": {"Default": 2}}
    status._thumbs.clear()
    status._publish()
    assert status.value["thumb"] == str(large / f"{digest}.png")
    assert status.value["upcoming"][0]["thumb"] == ""
    # Single video: no playlist fields, web pages never expose a thumbnail path.
    server.config = {"mode": "MODE_WEBPAGE", "data_source": {"Default": "https://example.com/x"}}
    status._publish()
    assert status.value["thumb"] == "" and status.value["total"] == 0
    assert status.value["upcoming"] == []


def test_cached_thumbnail_rejects_odd_paths(tmp_path, monkeypatch):
    from apricus.panel_status import cached_thumbnail

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    for bad in ("", None, "relative.mp4", "https://x/y.mp4", "/a\nb.mp4", 42):
        assert cached_thumbnail(bad) == ""


def test_recent_entries_ids_and_sources(tmp_path):
    from apricus.panel_status import recent_entries

    video_dir = tmp_path / "vids"
    video_dir.mkdir()
    for name in ("a.mp4", "b.mp4"):
        (video_dir / name).write_bytes(b"x")
    config = {
        "video_dir": str(video_dir),
        "stream_history": [
            {"url": "https://youtu.be/AAAAAAAAAAA", "title": "Live", "kind": "page", "last_used": 5}
        ],
        "web_history": [{"url": "https://example.com/p", "title": "Page", "last_used": 9}],
    }
    entries = recent_entries(config)
    kinds = [k for _i, k, _s, _t in entries]
    assert kinds[:2] == ["web", "stream"], kinds  # most recently used first
    assert kinds.count("video") == 2
    ids = [i for i, *_ in entries]
    assert len(set(ids)) == len(ids) and all(0 < i <= 0x7FFFFFFF for i in ids)
    assert ids == [i for i, *_ in recent_entries(config)]  # stable
    assert recent_entries({"video_dir": str(tmp_path / "nope")}) == []


def test_bridge_panel_validates_new_commands():
    import pytest

    from apricus.panel_status import BridgePanel

    calls = []
    server = Mock()
    server.panel_pause_for = lambda m: calls.append(("pause", m))
    server.panel_play_recent = lambda i: calls.append(("recent", i)) or True
    panel = BridgePanel(server)
    assert panel.command("panel_pause_for", 30) is True
    assert panel.command("panel_pause_for", -1) is True
    for bad in (0, 45, 1000, True, "30"):
        with pytest.raises(ValueError):
            panel.command("panel_pause_for", bad)
    assert panel.command("panel_play_recent", 123) is True
    for bad in (0, -5, 0x80000000, True, "1"):
        with pytest.raises(ValueError):
            panel.command("panel_play_recent", bad)
    assert calls == [("pause", 30), ("pause", -1), ("recent", 123)]


def _pause_server(monkeypatch):
    from apricus import server

    obj = server.ApricusServer.__new__(server.ApricusServer)
    obj.policy = PlaybackPolicyEngine()
    obj.config = {}
    log = []
    obj.pause_playback = lambda *a, **k: (obj._clear_pause_timer(), log.append("pause"))
    obj.start_playback = lambda *a, **k: (obj._clear_pause_timer(), log.append("start"))
    timers = {}
    monkeypatch.setattr(
        server.GLib,
        "timeout_add_seconds",
        lambda secs, cb: timers.setdefault("cb", (secs, cb)) and 77,
    )
    removed = []
    monkeypatch.setattr(server.GLib, "source_remove", lambda tid: removed.append(tid))
    return obj, log, timers, removed


def test_pause_for_pauses_then_resumes_itself(monkeypatch):
    obj, log, timers, _removed = _pause_server(monkeypatch)
    obj.panel_pause_for(30)
    assert log == ["pause"]
    secs, callback = timers["cb"]
    assert secs == 1800 and obj._pause_until > 0
    assert callback() is False  # timer fires once
    assert log == ["pause", "start"] and obj._pause_until == 0


def test_pause_for_is_cancelled_by_manual_commands(monkeypatch):
    obj, log, _timers, removed = _pause_server(monkeypatch)
    obj.panel_pause_for(60)
    obj._clear_pause_timer()  # what pause/start/stop do first
    assert removed == [77] and obj._pause_until == 0
    # An expiry that raced with a manual resume does nothing.
    obj._pause_expired()
    assert log == ["pause"]


def test_pause_for_rejects_unknown_lengths_and_respects_stop(monkeypatch):
    import pytest

    obj, log, timers, _removed = _pause_server(monkeypatch)
    with pytest.raises(ValueError):
        obj.panel_pause_for(45)
    obj.policy.request_manual_stop()
    obj.panel_pause_for(30)
    assert log == [] and "cb" not in timers  # a stopped wallpaper is not paused
    obj.policy = PlaybackPolicyEngine()
    obj.panel_pause_for(-1)  # until tomorrow morning: a positive delay
    assert timers["cb"][0] >= 1 and obj._pause_until > 0


def test_play_recent_only_applies_listed_sources(monkeypatch, tmp_path):
    from apricus import panel_status, server

    obj = server.ApricusServer.__new__(server.ApricusServer)
    obj.config = {}
    applied = []
    obj.video = lambda p: applied.append(("video", p))
    obj.stream = lambda u: applied.append(("stream", u))
    obj.webpage = lambda u: applied.append(("web", u))
    listed = [
        (11, "video", "/v/a.mp4", "a"),
        (22, "stream", "https://s/x", "x"),
        (33, "web", "https://w/y", "y"),
    ]
    monkeypatch.setattr(panel_status, "recent_entries", lambda config: listed)
    monkeypatch.setattr("apricus.utils.ConfigUtil.load", lambda self: {})
    assert obj.panel_play_recent(22) is True
    assert obj.panel_play_recent(33) is True
    assert obj.panel_play_recent(11) is True
    assert obj.panel_play_recent(999) is False  # not something the server listed
    assert applied == [("stream", "https://s/x"), ("web", "https://w/y"), ("video", "/v/a.mp4")]


def test_bridge_panel_new_playlist_and_web_commands():
    import pytest

    from apricus.panel_status import BridgePanel

    calls = []
    server = Mock()
    server.panel_prev = lambda: calls.append("prev") or True
    server.panel_reload_page = lambda: calls.append("reload") or False
    server.panel_shuffle = lambda on: calls.append(("shuffle", on))
    panel = BridgePanel(server)
    assert panel.command("panel_prev") is True
    assert panel.command("panel_reload_page") is False  # nothing to reload
    assert panel.command("panel_shuffle", 1) is True
    assert panel.command("panel_shuffle", 0) is True
    for bad in (2, -1, "1"):
        with pytest.raises(ValueError):
            panel.command("panel_shuffle", bad)
    assert calls == ["prev", "reload", ("shuffle", True), ("shuffle", False)]


def test_panel_player_commands_only_in_the_right_mode(monkeypatch):
    from apricus import server as srv
    from apricus.commons import MODE_PLAYLIST, MODE_VIDEO, MODE_WEBPAGE

    obj = srv.ApricusServer.__new__(srv.ApricusServer)
    obj.policy = PlaybackPolicyEngine()
    sent = []
    monkeypatch.setattr(
        "apricus.async_rpc.call", lambda name, method, args, cb: sent.append(method)
    )
    obj.config = {"mode": MODE_PLAYLIST}
    assert obj.panel_prev() is True and obj.panel_next() is True
    assert obj.panel_reload_page() is False  # not a web page
    obj.config = {"mode": MODE_WEBPAGE}
    assert obj.panel_reload_page() is True and obj.panel_prev() is False
    obj.config = {"mode": MODE_VIDEO}
    assert obj.panel_prev() is False and obj.panel_reload_page() is False
    assert sent == ["prev_item", "next_item", "reload_page"]


def test_panel_shuffle_saves_and_reshuffles_a_running_playlist(monkeypatch):
    from apricus import server as srv
    from apricus.commons import MODE_PLAYLIST, MODE_VIDEO

    obj = srv.ApricusServer.__new__(srv.ApricusServer)
    saved = []
    reloaded = []
    state = {"mode": MODE_PLAYLIST, "playlist_shuffle": False}
    obj._load_config = lambda: setattr(obj, "config", dict(state))
    obj._save_config = lambda: saved.append(dict(obj.config))
    obj.reload = lambda: reloaded.append(True)
    obj.panel_shuffle(True)
    assert saved[-1]["playlist_shuffle"] is True and reloaded == [True]
    state["mode"] = MODE_VIDEO
    obj.panel_shuffle(False)
    assert saved[-1]["playlist_shuffle"] is False and reloaded == [True]  # no player churn


def test_video_player_steps_back_through_the_queue(monkeypatch):
    from apricus.player import video_player

    class Window:
        _queue = ["a", "b", "c"]
        _queue_index = 0

    window = Window()
    player = video_player.VideoPlayer.__new__(video_player.VideoPlayer)
    monkeypatch.setattr(
        video_player.VideoPlayer, "mode", property(lambda _s: video_player.MODE_PLAYLIST)
    )
    player.windows = {}
    player._should_playback_start = lambda: True
    played = []
    player._play_queue_item = lambda *a, **k: played.append(a)
    monkeypatch.setattr(
        video_player, "ConfigUtil", type("C", (), {"load": lambda self: {}})
    )  # not stopped
    player._on_media_end(window, step=-1)
    assert window._queue_index == 2  # wraps to the end
    player._on_media_end(window)
    assert window._queue_index == 0


def _png(width=1200, height=800):
    from gi.repository import GdkPixbuf

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, width, height)
    pixbuf.fill(0x336699FF)
    ok, buf = pixbuf.save_to_bufferv("png", [], [])
    assert ok
    return bytes(buf)


def test_stream_thumbnail_comes_from_the_stream_cache(monkeypatch, tmp_path):
    from apricus.panel_status import _thumb_cache

    monkeypatch.setattr("apricus.panel_status.GLib.get_user_cache_dir", lambda: str(tmp_path))
    url = "https://www.youtube.com/watch?v=AAAAAAAAAAA"
    stored = _thumb_cache("stream-thumbs").store(url, _png(), False)
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    found = status._thumb(url, "MODE_STREAM")
    assert found == stored and "/stream-thumbs/" in found
    assert status._thumb("https://example.org/none", "MODE_STREAM") == ""


def test_page_thumbnail_is_made_from_the_page_snapshot(monkeypatch, tmp_path):
    import hashlib

    from apricus.panel_status import _thumb_cache

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr("apricus.commons.CONFIG_DIR", str(config_dir))
    monkeypatch.setattr("apricus.panel_status.GLib.get_user_cache_dir", lambda: str(tmp_path / "c"))
    url = "https://example.org/clock"
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    (config_dir / f"static-{digest}.png").write_bytes(_png(2560, 1440))
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    status._thumb_jobs.add(url)
    status._make_page_thumb(url)  # the worker thread's body, run inline
    assert url not in status._thumb_jobs
    found = _thumb_cache("panel-thumbs").lookup(url)
    assert found and "/panel-thumbs/" in found
    from apricus.stream_thumbs import decode_size

    assert decode_size(open(found, "rb").read())[0] <= 640  # a thumbnail, not the 2K snapshot
    # No snapshot yet: nothing is made and nothing breaks.
    status._thumb_jobs.add("https://example.org/other")
    status._make_page_thumb("https://example.org/other")
    assert _thumb_cache("panel-thumbs").lookup("https://example.org/other") is None


def test_parse_media_time_is_strict():
    from apricus.panel_status import parse_media_time

    ok = '{"elapsed": 30, "duration": 120, "seekable": true}'
    assert parse_media_time(ok) == (30, 120, True)
    assert parse_media_time('{"elapsed": 500, "duration": 120, "seekable": true}') == (
        120,
        120,
        True,
    )
    assert parse_media_time('{"elapsed": 5, "duration": 0, "seekable": false}') == (
        5,
        0,
        False,
    )  # live
    for bad in (
        "",
        "x",
        "[]",
        "{}",
        '{"elapsed": -1, "duration": 9, "seekable": true}',
        '{"elapsed": 1, "duration": 9999999, "seekable": true}',
        '{"elapsed": "1", "duration": 9, "seekable": true}',
        None,
        5,
    ):
        assert parse_media_time(bad) == (0, 0, False), bad
    assert parse_media_time('{"elapsed": 1, "duration": 9, "seekable": 1}') == (1, 0, False)


def test_bridge_panel_seek_is_a_bounded_integer():
    import pytest

    from apricus.panel_status import BridgePanel

    seen = []
    server = Mock()
    server.panel_seek = lambda v: seen.append(v) or (v != 7)
    panel = BridgePanel(server)
    assert panel.command("panel_seek", 0) is True and panel.command("panel_seek", 1000) is True
    assert panel.command("panel_seek", 7) is False
    for bad in (-1, 1001, True, "5", 2.5):
        with pytest.raises(ValueError):
            panel.command("panel_seek", bad)
    assert seen == [0, 1000, 7]


def test_panel_seek_only_for_playable_video_modes(monkeypatch):
    import pytest

    from apricus import server as srv
    from apricus.commons import MODE_STREAM, MODE_VIDEO, MODE_WEBPAGE

    obj = srv.ApricusServer.__new__(srv.ApricusServer)
    obj.policy = PlaybackPolicyEngine()
    sent = []
    monkeypatch.setattr(
        "apricus.async_rpc.call", lambda name, method, args, cb: sent.append((method, args))
    )
    obj.config = {"mode": MODE_STREAM}
    assert obj.panel_seek(500) is True
    obj.config = {"mode": MODE_VIDEO}
    assert obj.panel_seek(0) is True
    obj.config = {"mode": MODE_WEBPAGE}
    assert obj.panel_seek(500) is False
    obj.config = {"mode": MODE_VIDEO}
    with pytest.raises(ValueError):
        obj.panel_seek(1001)
    obj.policy.request_manual_stop()
    assert obj.panel_seek(500) is False  # nothing is playing while stopped
    assert sent == [("seek_to", [500]), ("seek_to", [0])]


def test_status_reports_progress_from_the_player_properties():
    server, connection, changed, clock = fixture()
    status = PanelStatus(server, connection, changed, clock)
    token = object()
    status.pending = token
    props = {
        "playback_state": GLib.Variant("s", "playing"),
        "media_time": GLib.Variant("s", '{"elapsed": 61, "duration": 300, "seekable": true}'),
    }
    connection.call_finish.return_value = GLib.Variant("(a{sv})", (props,))
    status._received(connection, None, token)
    value = json.loads(status.read())
    assert (value["elapsed"], value["duration"], value["seekable"]) == (61, 300, True)
    # An older player without the property: no progress, nothing breaks.
    status.pending = token = object()
    connection.call_finish.return_value = GLib.Variant(
        "(a{sv})", ({"playback_state": GLib.Variant("s", "playing")},)
    )
    status._received(connection, None, token)
    value = json.loads(status.read())
    assert (value["elapsed"], value["duration"], value["seekable"]) == (0, 0, False)


def test_video_player_media_time_and_seek_use_the_first_timed_window():
    from apricus.player import video_player

    class Window:
        def __init__(self, timing):
            self.timing, self.sought = timing, []

        def media_time(self):
            return self.timing

        def seek_fraction(self, fraction):
            self.sought.append(fraction)

    player = video_player.VideoPlayer.__new__(video_player.VideoPlayer)
    live, vod = Window((4000, 0, False)), Window((61500, 300000, True))
    player.windows = {"a": live, "b": vod}
    assert json.loads(player.media_time) == {"elapsed": 61, "duration": 300, "seekable": True}
    player.windows = {"a": live}
    assert json.loads(player.media_time)["duration"] == 0
    player.windows = {"a": live, "b": vod}
    player.seek_to(250)
    player.seek_to(1001)
    player.seek_to(True)
    assert live.sought == [0.25] and vod.sought == [0.25]


def test_snap_observation_chain_reads_progress():
    server, connection, changed, clock = fixture()
    answers = {
        "playback_state": ("playing", None),
        "last_error": ("", None),
        "has_audio": (True, None),
        "media_time": ('{"elapsed": 12, "duration": 90, "seekable": true}', None),
    }
    asked = []

    def rpc(_name, attr, _args, callback, prop=False):
        asked.append(attr)
        callback(*answers[attr])

    status = PanelStatus(server, None, changed, clock, rpc=rpc)
    status._observe_rpc()
    assert asked == ["playback_state", "last_error", "has_audio", "media_time"]
    assert status.media == (12, 90, True)
    # An older player rejects the property: the bar is simply absent.
    answers["media_time"] = (None, "unknown property")
    status._observe_rpc()
    assert status.media == (0, 0, False) and status.observed == "playing"
