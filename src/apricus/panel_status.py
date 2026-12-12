# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only panel status. No synchronous player IPC on the server main loop.

A menu read leases observation for 20 seconds. The panel renews only while its
menu is open; closed menus therefore incur no permanent player polling.
"""

import json
import os
import time
from urllib.parse import urlsplit

from gi.repository import Gio, GLib

from apricus.commons import (
    CONFIG_KEY_MODE,
    DBUS_NAME_PLAYER,
    MODE_NULL,
    MODE_PLAYLIST,
    MODE_WEBPAGE,
)


class PanelStatus:
    def __init__(self, server, connection, changed, clock=time.monotonic):
        self.server = server
        self.connection = connection
        self.changed = changed
        self.clock = clock
        self.revision = 0
        self.value = None
        self.observed = "unavailable"
        self.failed = False
        self.source = 0
        self.deadline = 0
        self.pending = None
        self.closed = False
        self._media_checked = -10
        self._media_config = {}
        self._publish()

    def _publish(self):
        policy = self.server.engine_snapshot
        stopped = policy["manual_stop"]
        config = self.server.config
        mode = config.get(CONFIG_KEY_MODE, MODE_NULL)
        if self.clock() - self._media_checked >= 2:
            self._media_checked = self.clock()
            if mode == MODE_PLAYLIST:
                from apricus.utils import ConfigUtil

                self._media_config = ConfigUtil().load()
        source = (config.get("data_source") or {}).get("Default", "")
        if mode == MODE_PLAYLIST:
            queues = config.get("playlist") or {}
            key = "Default"
            if not queues.get(key):
                key = next(
                    (k for k in sorted(queues) if isinstance(queues[k], list) and queues[k]), key
                )
            queue = queues.get(key, [])
            positions = self._media_config.get("playlist_position") or {}
            index = positions.get(key)
            if index is None:
                index = next(
                    (positions[k] for k in sorted(positions) if isinstance(positions[k], int)), 0
                )
            if not isinstance(index, int) or isinstance(index, bool):
                index = 0
            if queue:
                source = queue[index % len(queue)]
        try:
            parts = urlsplit(str(source))
            title = (
                parts.hostname
                if parts.scheme in {"http", "https"}
                else os.path.basename(parts.path)
            )
        except ValueError:
            title = ""
        title = "".join(c for c in (title or "") if c.isprintable())[:160]
        eligible = getattr(self.server, "_web_interaction_eligible", None)
        value = {
            "version": 1,
            "controls_version": 2,
            "title": title,
            "mode": mode,
            "volume": max(0, min(100, int(config.get("audio_volume", 50)))),
            "muted": bool(config.get("is_mute", False)),
            "auto_muted": bool(policy.get("wanted_mute", False))
            and not bool(config.get("is_mute", False)),
            "can_next": mode == MODE_PLAYLIST
            and any(isinstance(q, list) and q for q in (config.get("playlist") or {}).values())
            and policy["desired"] == "playing",
            "can_interact": mode == MODE_WEBPAGE and bool(eligible) and not eligible(),
            "desired": policy["desired"],
            "state": "stopped" if stopped else self.observed,
            "manual_stop": stopped,
            "manual_pause": policy["manual_pause"],
            "reasons": policy["active_reasons"],
            "has_source": self.server.config.get(CONFIG_KEY_MODE, MODE_NULL) != MODE_NULL,
            "error": self.failed and not stopped,
        }
        if value != self.value:
            self.value = value
            self.revision += 1
            self.changed(self.revision)

    def read(self):
        if self.connection is None:
            self._publish()
        elif not self.closed:
            self.deadline = self.clock() + 20
            if not self.source:
                self.source = GLib.timeout_add(250, self._tick)
            self._tick()
        return json.dumps(dict(self.value, revision=self.revision))

    def _tick(self):
        if self.closed or self.clock() >= self.deadline:
            self.source = 0
            return False
        self._publish()
        if self.server.engine_snapshot["manual_stop"] or not self.value["has_source"]:
            return True
        if self.pending is not None or self.connection is None:
            return True
        token = Gio.Cancellable()
        self.pending = token
        web = self.server.config.get(CONFIG_KEY_MODE) == MODE_WEBPAGE
        self.connection.call(
            DBUS_NAME_PLAYER,
            "/" + DBUS_NAME_PLAYER.replace(".", "/"),
            "org.freedesktop.DBus.Properties",
            "Get" if web else "GetAll",
            GLib.Variant("(ss)", ("io.github.fabx_dev.apricus.player", "is_playing"))
            if web
            else GLib.Variant("(s)", ("io.github.fabx_dev.apricus.player",)),
            GLib.VariantType.new("(v)" if web else "(a{sv})"),
            Gio.DBusCallFlags.NO_AUTO_START,
            750,
            token,
            lambda connection, result, token: self._received(connection, result, token, web=web),
            token,
        )
        return True

    def _received(self, connection, result, token, *, web=False):
        try:
            props = connection.call_finish(result).unpack()[0]
            state = (
                ("playing" if props else "paused")
                if web
                else props.get("playback_state", "unavailable")
            )
            failed = False if web else bool(props.get("last_error", ""))
        except GLib.Error:
            state, failed = "unavailable", False
        if self.closed or self.pending is not token:
            return
        self.pending = None
        self.observed = state if state in {"playing", "paused"} else "unavailable"
        self.failed = failed
        self._publish()

    def close(self):
        self.closed = True
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        if self.pending:
            self.pending.cancel()
            self.pending = None
