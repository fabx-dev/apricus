"""BridgePanel command allowlist and Snap-side player observation."""

import json
from types import SimpleNamespace

import pytest

from apricus.panel_status import BridgePanel, PanelStatus


class Server:
    def __init__(self):
        self.calls = []

    def GetPanelStatus(self):
        return '{"ok": true}'

    def panel_volume(self, value):
        self.calls.append(("panel_volume", value))

    def panel_mute(self, muted):
        self.calls.append(("panel_mute", muted))

    def panel_next(self):
        self.calls.append(("panel_next",))
        return False

    def pause_playback(self):
        self.calls.append(("pause_playback",))

    def quit(self):
        self.calls.append(("quit",))


def test_bridge_panel_runs_only_the_closed_command_set():
    server = Server()
    panel = BridgePanel(server)
    assert panel.status() == '{"ok": true}'
    assert panel.command("pause_playback") is True
    assert panel.command("panel_volume", 40) is True
    assert panel.command("panel_mute", 1) is True
    assert panel.command("panel_next") is False
    assert server.calls == [
        ("pause_playback",),
        ("panel_volume", 40),
        ("panel_mute", True),
        ("panel_next",),
    ]
    for name in ("quit", "reload", "stream", "_authorize", "GetPanelStatus", ""):
        with pytest.raises(ValueError):
            panel.command(name)
    assert ("quit",) not in server.calls


@pytest.mark.parametrize("volume", [-1, 101, True, "5", 2**31])
def test_bridge_panel_rejects_bad_volume(volume):
    with pytest.raises(ValueError):
        BridgePanel(Server()).command("panel_volume", volume)


def test_bridge_panel_rejects_bad_mute():
    with pytest.raises(ValueError):
        BridgePanel(Server()).command("panel_mute", 2)


def policy_server(mode="MODE_VIDEO"):
    return SimpleNamespace(
        engine_snapshot={
            "manual_stop": False,
            "manual_pause": False,
            "desired": "playing",
            "active_reasons": [],
            "wanted_mute": False,
        },
        config={"mode": mode, "data_source": {"Default": "https://example.test/v"}},
    )


def test_snap_observes_the_player_over_ipc():
    calls = []

    def rpc(bus_name, attr, args, callback, *, prop=False):
        calls.append((attr, prop))
        callback("playing" if attr == "playback_state" else "", None)

    status = PanelStatus(policy_server(), None, lambda _revision: None, rpc=rpc)
    value = json.loads(status.read())
    status.close()
    assert [attr for attr, _prop in calls[:2]] == ["playback_state", "last_error"]
    assert all(prop for _attr, prop in calls)
    assert value["state"] == "playing"
    assert value["error"] is False


def test_snap_observation_reports_player_error_and_missing_player():
    def failing(bus_name, attr, args, callback, *, prop=False):
        callback(None, "refused")

    status = PanelStatus(policy_server(), None, lambda _revision: None, rpc=failing)
    assert json.loads(status.read())["state"] == "unavailable"
    status.close()

    def errored(bus_name, attr, args, callback, *, prop=False):
        callback("paused" if attr == "playback_state" else "decode failed", None)

    status = PanelStatus(policy_server(), None, lambda _revision: None, rpc=errored)
    value = json.loads(status.read())
    status.close()
    assert value["state"] == "paused"
    assert value["error"] is True


def test_snap_observation_reports_whether_the_media_has_audio():
    def player(has_audio, *, old=False):
        def rpc(bus_name, attr, args, callback, *, prop=False):
            if attr == "has_audio":
                callback(None, "unknown property") if old else callback(has_audio, None)
            else:
                callback("playing" if attr == "playback_state" else "", None)

        return rpc

    for rpc, expected in (
        (player(True), True),
        (player(False), False),
        # A player that predates the property keeps the volume controls.
        (player(False, old=True), True),
    ):
        status = PanelStatus(policy_server(), None, lambda _revision: None, rpc=rpc)
        value = json.loads(status.read())
        status.close()
        assert value["has_audio"] is expected
