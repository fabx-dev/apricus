# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only panel status. No synchronous player IPC on the server main loop.

A menu read leases observation for 20 seconds. The panel renews only while its
menu is open; closed menus therefore incur no permanent player polling.
"""

import json
import os
import threading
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

_THUMB_CACHE_SECONDS = 5
_RECENT_CACHE_SECONDS = 5
_MAX_MEDIA_SECONDS = 7 * 86400


def parse_media_time(text):
    """(elapsed, duration, seekable) in seconds from the player's JSON, or zeros."""
    try:
        data = json.loads(text) if isinstance(text, str) else {}
        elapsed, duration, seekable = data["elapsed"], data["duration"], data["seekable"]
    except (ValueError, KeyError, TypeError):
        return 0, 0, False
    for number in (elapsed, duration):
        if type(number) is not int or not 0 <= number <= _MAX_MEDIA_SECONDS:
            return 0, 0, False
    if duration <= 0 or type(seekable) is not bool:
        return min(elapsed, _MAX_MEDIA_SECONDS), 0, False
    return min(elapsed, duration), duration, seekable


PAUSE_CHOICES = (30, 60, 120, -1)  # minutes; -1 = until tomorrow morning


def recent_entries(config):
    """Sources the panel may offer again: [(id, kind, source, title)].

    The id is a stable positive 31-bit integer derived from the source, so the
    Shell only ever names an entry the server itself listed (it never sends a
    path or an address).
    """
    import hashlib

    from apricus.commons import (
        CONFIG_KEY_STREAM_HISTORY,
        CONFIG_KEY_WEB_HISTORY,
        resolve_video_dir,
    )
    from apricus.utils import ConfigUtil, get_video_paths

    def ident(kind, source):
        digest = hashlib.sha256(f"{kind}\0{source}".encode()).digest()
        return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF

    def label(entry, fallback):
        text = entry.get("title") or entry.get("site") or fallback
        return "".join(c for c in str(text) if c.isprintable())[:160]

    online = []
    for entry in ConfigUtil._sanitize_stream_entries(config.get(CONFIG_KEY_STREAM_HISTORY) or []):
        online.append(
            (entry.get("last_used", 0), "stream", entry["url"], label(entry, entry["url"]))
        )
    for entry in ConfigUtil._sanitize_web_entries(config.get(CONFIG_KEY_WEB_HISTORY)):
        online.append((entry.get("last_used", 0), "web", entry["url"], label(entry, entry["url"])))
    online.sort(key=lambda item: item[0], reverse=True)
    items = [(ident(k, s), k, s, t) for _used, k, s, t in online[:5]]
    try:
        videos = get_video_paths(resolve_video_dir(config))
    except Exception:  # noqa: BLE001 - a bad folder must never break the status
        videos = []
    dated = []
    for path in videos:
        try:
            dated.append((os.path.getmtime(path), path))
        except OSError:
            continue
    dated.sort(reverse=True)
    for _mtime, path in dated[:4]:
        items.append((ident("video", path), "video", path, os.path.basename(path)[:160]))
    return items


def _is_remote(path):
    return isinstance(path, str) and path.startswith(("http://", "https://"))


def _thumb_cache(name):
    from apricus.stream_thumbs import ThumbCache

    return ThumbCache(os.path.join(GLib.get_user_cache_dir(), "apricus", name), ttl_vod_s=86400)


def cached_thumbnail(path):
    """Existing freedesktop thumbnail of a local file, or "".

    Only looks the cache up; it never generates anything, so it is safe on the
    server main loop. The GUI fills the cache when the library is shown.
    """
    import hashlib

    if not isinstance(path, str) or not path.startswith("/") or "\n" in path:
        return ""
    try:
        digest = hashlib.md5(  # noqa: S324 - fixed by the thumbnail spec
            GLib.filename_to_uri(path, None).encode("utf-8"), usedforsecurity=False
        ).hexdigest()
    except GLib.Error:
        return ""
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    for size in ("large", "x-large", "normal"):
        candidate = os.path.join(cache, "thumbnails", size, f"{digest}.png")
        if os.path.isfile(candidate):
            return candidate
    return ""


class BridgePanel:
    """Closed command set the Shell panel may invoke through the Snap bridge.

    The bridge has already authenticated the caller as the current
    ``org.gnome.Shell`` owner of this user, so calls run as trusted local
    calls (no D-Bus context), exactly like the GUI's own calls.
    """

    PLAIN = frozenset(
        {
            "pause_playback",
            "start_playback",
            "stop_playback",
            "resume_playback",
            "show_gui",
            "panel_next",
            "panel_prev",
            "panel_reload_page",
            "web_interact",
        }
    )

    def __init__(self, server):
        self.server = server

    def status(self):
        return self.server.GetPanelStatus()

    def command(self, name, value=0):
        if name == "panel_volume":
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError("invalid volume")
            self.server.panel_volume(value)
            return True
        if name == "panel_mute":
            if value not in (0, 1):
                raise ValueError("invalid mute value")
            self.server.panel_mute(bool(value))
            return True
        if name == "panel_seek":
            if type(value) is not int or not 0 <= value <= 1000:
                raise ValueError("invalid seek position")
            return self.server.panel_seek(value) is not False
        if name == "panel_shuffle":
            if value not in (0, 1):
                raise ValueError("invalid shuffle value")
            self.server.panel_shuffle(bool(value))
            return True
        if name == "panel_pause_for":
            if type(value) is not int or value not in PAUSE_CHOICES:
                raise ValueError("invalid pause length")
            self.server.panel_pause_for(value)
            return True
        if name == "panel_play_recent":
            if type(value) is not int or not 0 < value <= 0x7FFFFFFF:
                raise ValueError("invalid recent id")
            return self.server.panel_play_recent(value) is not False
        if name not in self.PLAIN:
            raise ValueError("unknown panel command")
        # panel_next / web_interact report whether they did anything; the
        # others return None and count as accepted.
        return getattr(self.server, name)() is not False


class PanelStatus:
    def __init__(self, server, connection, changed, clock=time.monotonic, rpc=None):
        self.server = server
        self.connection = connection
        # Strict Snap: the player is not on the session bus, so it is observed
        # through the Snap IPC instead (``rpc`` is ``async_rpc.call``).
        self.rpc = rpc
        self.changed = changed
        self.clock = clock
        self.revision = 0
        self.value = None
        self.observed = "unavailable"
        self.failed = False
        self.has_audio = True  # unknown until the player says otherwise
        self.media = (0, 0, False)  # elapsed, duration (s), seekable
        self.source = 0
        self.deadline = 0
        self.pending = None
        self.closed = False
        self._media_checked = -10
        self._media_config = {}
        self._thumbs = {}
        self._thumb_jobs = set()
        self._recents = (-10, [])
        self._publish()

    def _thumb(self, path, mode=None):
        now = self.clock()
        hit = self._thumbs.get(path)
        if hit is not None and now - hit[0] < _THUMB_CACHE_SECONDS:
            return hit[1]
        if len(self._thumbs) > 32:
            self._thumbs.clear()
        found = self._remote_thumb(path, mode) if _is_remote(path) else cached_thumbnail(path)
        self._thumbs[path] = (now, found)
        return found

    def _remote_thumb(self, url, mode):
        """Cached picture of a stream or web page; a page's is made on demand."""
        from apricus.commons import MODE_WEBPAGE

        page = mode == MODE_WEBPAGE
        try:
            found = _thumb_cache("panel-thumbs" if page else "stream-thumbs").lookup(url) or ""
        except Exception:  # noqa: BLE001 - a missing picture is never an error
            found = ""
        if not found and page and url not in self._thumb_jobs:
            self._thumb_jobs.add(url)
            threading.Thread(
                target=self._make_page_thumb, args=(url,), daemon=True, name="panel-thumb"
            ).start()
        return found

    def _make_page_thumb(self, url):
        """Shrink the page snapshot the web player already keeps into a small thumbnail."""
        try:
            import hashlib

            from apricus.commons import CONFIG_DIR
            from apricus.stream_thumbs import downscale_png

            # Same name the web player gives its page snapshot (importing the
            # player here would pin Gtk 3 in the server process).
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            snapshot = os.path.join(CONFIG_DIR, f"static-{digest}.png")
            if os.path.getsize(snapshot) > 32 * 1024 * 1024:
                return
            with open(snapshot, "rb") as handle:
                data = downscale_png(handle.read())
            if data:
                _thumb_cache("panel-thumbs").store(url, data, False)
        except Exception:  # noqa: BLE001 - no snapshot yet: try again on a later read
            pass
        finally:
            self._thumb_jobs.discard(url)

    def _recent_list(self, config):
        now = self.clock()
        checked, cached = self._recents
        if now - checked >= _RECENT_CACHE_SECONDS:
            try:
                from apricus.utils import ConfigUtil

                cached = recent_entries(ConfigUtil().load() or config)
            except Exception:  # noqa: BLE001 - never break the status for a menu extra
                cached = []
            self._recents = (now, cached)
        return cached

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
        position, total, upcoming = 0, 0, []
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
                position = index % len(queue) + 1
                total = len(queue)
                upcoming = [
                    queue[(index + step) % len(queue)]
                    for step in range(1, min(3, len(queue) - 1) + 1)
                ]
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
            "can_prev": mode == MODE_PLAYLIST
            and any(
                isinstance(q, list) and len(q) > 1 for q in (config.get("playlist") or {}).values()
            )
            and policy["desired"] == "playing",
            "shuffle": bool(config.get("playlist_shuffle", False)),
            "can_reload": mode == MODE_WEBPAGE and policy["desired"] == "playing",
            "can_interact": mode == MODE_WEBPAGE and bool(eligible) and not eligible(),
            "desired": policy["desired"],
            "state": "stopped" if stopped else self.observed,
            "manual_stop": stopped,
            "manual_pause": policy["manual_pause"],
            "reasons": policy["active_reasons"],
            "thumb": self._thumb(source, mode),
            "paused_until": int(getattr(self.server, "_pause_until", 0) or 0),
            "recents": [
                {"id": rid, "kind": kind, "title": title}
                for rid, kind, _source, title in self._recent_list(config)
            ],
            "position": position,
            "total": total,
            "upcoming": [
                {
                    "title": "".join(c for c in os.path.basename(str(path)) if c.isprintable())[
                        :160
                    ],
                    "thumb": self._thumb(path),
                }
                for path in upcoming
            ],
            "has_audio": self.has_audio,
            "elapsed": self.media[0],
            "duration": self.media[1],
            "seekable": self.media[2],
            "has_source": self.server.config.get(CONFIG_KEY_MODE, MODE_NULL) != MODE_NULL,
            "error": self.failed and not stopped,
        }
        if value != self.value:
            self.value = value
            self.revision += 1
            self.changed(self.revision)

    def read(self):
        if self.connection is None and self.rpc is None:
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
        if self.pending is not None or (self.connection is None and self.rpc is None):
            return True
        if self.connection is None:
            self._observe_rpc()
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

    def _observe_rpc(self):
        token = self.pending = Gio.Cancellable()
        web = self.server.config.get(CONFIG_KEY_MODE) == MODE_WEBPAGE

        def finish(state, failed, has_audio=True, media=(0, 0, False)):
            if self.closed or self.pending is not token:
                return
            self.pending = None
            self.observed = state if state in {"playing", "paused"} else "unavailable"
            self.failed = failed
            self.has_audio = has_audio
            self.media = media
            self._publish()

        def state_reply(value, error):
            if self.closed or self.pending is not token:
                return
            if error:
                finish("unavailable", False)
            elif web:
                finish("playing" if value else "paused", False)
            else:

                def error_reply(last, failure):
                    failed = bool(last) and not failure

                    def audio_reply(audio, audio_error):
                        # Older players lack the property: keep the controls.
                        has_audio = True if audio_error else bool(audio)

                        def media_reply(text, media_error):
                            # Older players have no progress: no seek bar.
                            media = (0, 0, False) if media_error else parse_media_time(text)
                            finish(value, failed, has_audio, media)

                        if self.closed or self.pending is not token:
                            return
                        self.rpc(DBUS_NAME_PLAYER, "media_time", [], media_reply, prop=True)

                    if self.closed or self.pending is not token:
                        return
                    self.rpc(DBUS_NAME_PLAYER, "has_audio", [], audio_reply, prop=True)

                self.rpc(DBUS_NAME_PLAYER, "last_error", [], error_reply, prop=True)

        self.rpc(
            DBUS_NAME_PLAYER,
            "is_playing" if web else "playback_state",
            [],
            state_reply,
            prop=True,
        )

    def _received(self, connection, result, token, *, web=False):
        try:
            props = connection.call_finish(result).unpack()[0]
            state = (
                ("playing" if props else "paused")
                if web
                else props.get("playback_state", "unavailable")
            )
            failed = False if web else bool(props.get("last_error", ""))
            has_audio = True if web else bool(props.get("has_audio", True))
            media = (0, 0, False) if web else parse_media_time(props.get("media_time", ""))
        except GLib.Error:
            state, failed, has_audio, media = "unavailable", False, True, (0, 0, False)
        if self.closed or self.pending is not token:
            return
        self.pending = None
        self.observed = state if state in {"playing", "paused"} else "unavailable"
        self.failed = failed
        self.has_audio = has_audio
        self.media = media
        self._publish()

    def close(self):
        self.closed = True
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        if self.pending:
            self.pending.cancel()
            self.pending = None
