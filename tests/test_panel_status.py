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
