import glob
import hashlib
import logging
import os
import pathlib
import re
import sys
from collections import deque

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2
from pydbus import SessionBus

from apricus.backends import create_wallpaper_backend
from apricus.commons import (
    CONFIG_DIR,
    CONFIG_KEY_DATA_SOURCE,
    CONFIG_KEY_MODE,
    CONFIG_KEY_MUTE,
    CONFIG_KEY_STATIC_WALLPAPER,
    CONFIG_KEY_VOLUME,
    DBUS_NAME_PLAYER,
    LOGGER_NAME,
    MODE_WEBPAGE,
)
from apricus.menu import build_menu
from apricus.player.base_player import BasePlayer
from apricus.utils import ConfigUtil, _authorize, public_http_url, setup_logging

logger = logging.getLogger(LOGGER_NAME)


def setup_render_device():
    """
    WebKitGTK's DMA-BUF renderer cannot allocate GBM buffers on the NVIDIA
    driver ("Failed to create GBM buffer: Invalid argument"), which leaves the
    webpage blank. When an NVIDIA GPU is present, steer WebKit to a Mesa
    render node instead, or fall back to shared-memory buffers on NVIDIA-only
    systems. Must be called before the first WebView is created.
    """
    if os.environ.get("SNAP"):
        os.environ.setdefault("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1")
        # Inside strict Snap confinement the WebKitGTK child processes
        # (WebKitNetworkProcess/WebKitWebProcess) live in gnome-platform and
        # are exposed via the snap.yaml layout binds. Force software
        # compositing so a missing GPU render node never leaves a white page.
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
        os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    if os.environ.get("SNAP"):
        os.environ.setdefault("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1")
    overrides = (
        "WEBKIT_WEB_RENDER_DEVICE_FILE",
        "WEBKIT_DMABUF_RENDERER_FORCE_SHM",
        "WEBKIT_DISABLE_DMABUF_RENDERER",
    )
    if any(var in os.environ for var in overrides):
        return
    drivers = {}
    for node in sorted(glob.glob("/dev/dri/renderD*")):
        driver = os.path.realpath(f"/sys/class/drm/{os.path.basename(node)}/device/driver")
        drivers[node] = os.path.basename(driver)
    if "nvidia" not in drivers.values():
        return
    for node, driver in drivers.items():
        if driver != "nvidia":
            logger.info(f"[WebPlayer] Using render device {node} ({driver})")
            os.environ["WEBKIT_WEB_RENDER_DEVICE_FILE"] = node
            return
    logger.info("[WebPlayer] NVIDIA-only system, using SHM buffers for WebKit")
    os.environ["WEBKIT_DMABUF_RENDERER_FORCE_SHM"] = "1"


class WebWindow(Gtk.ApplicationWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_accept_focus(False)
        # Transparent until the first paint: the desktop wallpaper behind
        # (user photo or cached static frame) stays visible instead of the
        # theme-gray flash. The page paints over it once loaded.
        try:
            screen = self.get_screen()
            rgba = screen.get_rgba_visual() if screen is not None else None
            if rgba is not None:
                self.set_visual(rgba)
            self.set_app_paintable(True)
        except Exception:  # noqa: BLE001 - fall back to theme background
            pass
        # Hardened defaults: a wallpaper must not read local files on behalf
        # of remote pages (nor vice versa). JavaScript stays on: most
        # wallpaper pages need it.
        settings = WebKit2.Settings(
            allow_file_access_from_file_urls=False,
            allow_universal_access_from_file_urls=False,
            enable_media_stream=False,
            enable_webaudio=False,
        )
        self.__webview = WebKit2.WebView.new_with_settings(settings)
        try:
            self.__webview.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        except Exception:  # noqa: BLE001 - older WebKitGTK without the API
            pass
        self.add(self.__webview)
        self.__webview.show()

        self.menu = None
        self._is_remote = False
        self._snapshot_cb = None
        self._load_token = 0
        self.__webview.connect("button-press-event", self._on_button_press_event)
        self.__webview.connect("permission-request", self._on_permission_request)
        self.__webview.connect("decide-policy", self._on_decide_policy)
        self.__webview.connect("load-changed", self._on_load_changed)
        self.__webview.connect("load-failed", self._on_load_failed)
        try:
            self.__webview.connect("web-process-terminated", self._on_web_process_terminated)
        except TypeError:
            pass

    @staticmethod
    def _on_permission_request(_webview, request):
        request.deny()
        return True

    def _on_decide_policy(self, _webview, decision, decision_type):
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        if decision_type == WebKit2.PolicyDecisionType.NAVIGATION_ACTION and self._is_remote:
            try:
                uri = decision.get_navigation_action().get_request().get_uri() or ""
            except Exception:  # noqa: BLE001
                uri = ""
            if uri.startswith("file://") or (
                uri.startswith(("http://", "https://")) and not public_http_url(uri)
            ):
                logger.warning("[WebPlayer] Blocked navigation to non-public URI")
                decision.ignore()
                return True
        return False

    def load_uri(self, uri, snapshot_cb=None):
        self._is_remote = uri.startswith(("http://", "https://"))
        self._snapshot_cb = snapshot_cb
        self._load_token += 1
        logger.info(f"[WebPlayer] Loading {uri[:80]}")
        self.__webview.load_uri(uri)

    def _on_load_failed(self, _webview, _event, uri, error):
        try:
            msg = error.message if hasattr(error, "message") else str(error)
        except Exception:  # noqa: BLE001
            msg = "unknown"
        logger.warning(f"[WebPlayer] Load failed for {uri[:80]}: {msg}")
        return False

    def _on_web_process_terminated(self, _webview, reason):
        app = self.get_application()
        active = getattr(app, "_web_interaction_window", None)
        if active is not None and active[1] is self:
            # A dead web process has already lost its DOM. Do not leave an
            # interactive frozen surface up, or silently reload beneath it.
            app._cancel_web_interaction()
            logger.warning("[WebPlayer] interactive web process terminated; surface hidden")
            return False
        logger.warning(f"[WebPlayer] Web process terminated ({reason}); reloading")
        self._load_token += 1
        GLib.timeout_add_seconds(2, self._reload_after_crash)
        return False

    def _reload_after_crash(self):
        try:
            self.__webview.reload()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[WebPlayer] reload after crash failed: {e}")
        return False

    def _on_load_changed(self, _webview, load_event):
        if load_event != WebKit2.LoadEvent.FINISHED:
            return
        # Page painted (all monitors, not just snapshotted ones): re-assert
        # bottom stacking in case the WebKit surface mapping restacked us.
        try:
            app = self.get_application()
            request_lower = getattr(app, "request_lower", None)
            if request_lower is not None:
                request_lower()
        except Exception:  # noqa: BLE001 - stacking is best-effort
            pass
        if self._snapshot_cb is None:
            return
        token = self._load_token
        for delay_ms in (1500, 4500):
            GLib.timeout_add(delay_ms, self._request_snapshot, token)

    def _request_snapshot(self, token):
        if token != self._load_token or self._snapshot_cb is None:
            return False
        try:
            self.__webview.get_snapshot(
                WebKit2.SnapshotRegion.VISIBLE,
                WebKit2.SnapshotOptions.NONE,
                None,
                self._on_snapshot_ready,
                token,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[WebPlayer] snapshot request failed: {e}")
        return False

    def _on_snapshot_ready(self, webview, result, token):
        if token != self._load_token or self._snapshot_cb is None:
            return
        try:
            surface = webview.get_snapshot_finish(result)
            if surface is None:
                return
            w, h = surface.get_width(), surface.get_height()
            if w <= 0 or h <= 0:
                return
            pixbuf = Gdk.pixbuf_get_from_surface(surface, 0, 0, w, h)
            if pixbuf is not None:
                self._snapshot_cb(pixbuf)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[WebPlayer] snapshot finish failed: {e}")

    def set_is_mute(self, is_mute):
        self.__webview.set_is_muted(is_mute)

    def reload(self):
        self.__webview.reload()

    def set_frozen(self, frozen):
        """Visually freeze the page without touching the web process.

        A hidden widget stops compositing new frames (rAF-driven animation
        halts on hide); the transparent window then reveals the applied
        static frame underneath — the same visual language as STOPPED,
        without tearing the renderer down. JS timers may continue, same
        cost class as paused VLC allocations.
        """
        if frozen:
            self.__webview.hide()
        else:
            self.__webview.show()

    def _on_button_press_event(self, widget, event):
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 3:
            if not self.menu:
                self.menu = build_menu(MODE_WEBPAGE)
            self.menu.popup_at_pointer()
            return True
        return False


class WebPlayer(BasePlayer):
    """
    <node>
    <interface name='io.github.fabx_dev.apricus.player'>
        <property name="mode" type="s" access="read"/>
        <property name="data_source" type="s" access="readwrite"/>
        <property name="volume" type="i" access="readwrite"/>
        <property name="is_mute" type="b" access="readwrite"/>
        <property name="is_playing" type="b" access="read"/>
        <method name='reload_config'/>
        <method name='pause_playback'/>
        <method name='start_playback'/>
        <method name='reload_page'/>
        <method name='web_interaction_prepare'>
            <arg type='s' name='token' direction='in'/>
            <arg type='u' name='pid' direction='in'/>
            <arg type='s' name='descriptor' direction='out'/>
        </method>
        <method name='web_interaction_restore'>
            <arg type='s' name='token' direction='in'/>
            <arg type='b' name='safe' direction='in'/>
            <arg type='u' name='pid' direction='in'/>
            <arg type='b' name='restored' direction='out'/>
        </method>
        <method name='quit_player'>
            <arg type='b' name='restore_wallpaper' direction='in'/>
        </method>
    </interface>
    </node>
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.config = None
        self._paused = False
        self.wallpaper = create_wallpaper_backend()
        self.reload_config()

    @staticmethod
    def _static_cache_path(source):
        digest = hashlib.sha256((source or "").encode("utf-8")).hexdigest()[:16]
        return os.path.join(CONFIG_DIR, f"static-{digest}.png")

    def _save_web_snapshot(self, raw_source, pixbuf):
        latest = ConfigUtil().load()
        if latest.get("is_stopped", False):
            return
        if (
            latest.get(CONFIG_KEY_MODE) != MODE_WEBPAGE
            or raw_source not in (latest.get(CONFIG_KEY_DATA_SOURCE) or {}).values()
        ):
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            cached = self._static_cache_path(raw_source)
            tmp = f"{cached}.tmp.png"
            pixbuf.savev(tmp, "png", [], [])
            os.replace(tmp, cached)
            if latest.get(CONFIG_KEY_STATIC_WALLPAPER, True) and self.wallpaper.supports_static:
                self.wallpaper.apply_static(cached)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[WebPlayer] static save failed: {e}")

    def web_interaction_prepare(self, token, pid, dbus_context=None):
        """Prepare our existing primary window; never navigate or remap it."""
        import json

        _authorize("web_interaction_prepare", dbus_context)
        if (
            pid != os.getpid()
            or not isinstance(token, str)
            or not re.fullmatch(r"[0-9a-f]{32}", token)
        ):
            raise ValueError("invalid interaction identity")
        if token in getattr(self, "_interaction_cancelled", ()):
            raise ValueError("cancelled interaction")
        active = getattr(self, "_web_interaction_window", None)
        if active:
            if active[0] == token:
                return json.dumps({"pid": pid, "title": active[1].get_title()})
            raise ValueError("interaction already active")
        if (
            self._paused
            or getattr(self, "_closing", False)
            or ConfigUtil().load().get("is_stopped", False)
        ):
            raise ValueError("wallpaper paused or stopped")
        window = next(
            (w for m, w in self.windows.items() if m.is_primary() and w is not None), None
        )
        if window is None:
            window = next((w for w in self.windows.values() if w is not None), None)
        if window is None or not window.get_visible() or not window.get_realized():
            raise ValueError("live web window unavailable")
        view = window._WebWindow__webview
        if not view.get_visible() or not view.get_uri():
            raise ValueError("webview frozen or unavailable")
        state = window.get_window().get_state()
        saved = {
            "title": window.get_title(),
            "focus": window.get_accept_focus(),
            "decorated": window.get_decorated(),
            "below": bool(state & Gdk.WindowState.BELOW),
            "above": bool(state & Gdk.WindowState.ABOVE),
        }
        self._web_interaction_window = (token, window, saved)
        window._apricus_interaction_token = token
        try:
            window.set_decorated(False)
            window.set_title(f"Apricus Web [{token}]")
            window.set_keep_below(False)
            window.set_accept_focus(True)
            view.grab_focus()
            Gdk.Display.get_default().flush()
        except Exception:
            self.web_interaction_restore(token, False, pid)
            raise
        return json.dumps({"pid": pid, "title": window.get_title()})

    def web_interaction_restore(self, token, safe, pid, dbus_context=None):
        _authorize("web_interaction_restore", dbus_context)
        if (
            pid != os.getpid()
            or not isinstance(token, str)
            or not re.fullmatch(r"[0-9a-f]{32}", token)
            or type(safe) is not bool
        ):
            raise ValueError("invalid interaction identity")
        if not hasattr(self, "_interaction_cancelled"):
            self._interaction_cancelled = deque(maxlen=32)
        if token not in self._interaction_cancelled:
            self._interaction_cancelled.append(token)
        active = getattr(self, "_web_interaction_window", None)
        if active is None or active[0] != token:
            return True
        self._web_interaction_window = None
        _, window, saved = active
        window._apricus_interaction_token = None
        if not safe:
            # No Shell acknowledgement: remove only our surface from input/
            # rendering. Keep its widget and WebView alive; never reload it.
            window.hide()
            window._apricus_quarantined = True
            self._interaction_quarantined = True
        try:
            window.set_accept_focus(saved["focus"])
            window.set_keep_above(saved["above"])
            window.set_keep_below(saved["below"])
            window.set_decorated(saved["decorated"])
            # The original Gtk.ApplicationWindow may be untitled (None).
            # Gtk3's GI method rejects None although its GObject property
            # accepts it. Preserve the exact original value without hiding
            # a successfully restored window or reloading its WebView.
            window.props.title = saved["title"]
            Gdk.Display.get_default().flush()
        except Exception:
            window.hide()
            window._apricus_quarantined = True
            self._interaction_quarantined = True
            return False
        return True

    def _cancel_web_interaction(self):
        active = getattr(self, "_web_interaction_window", None)
        if active is not None:
            from apricus.async_rpc import call
            from apricus.commons import DBUS_NAME_SERVER

            token = active[0]
            self.web_interaction_restore(token, False, os.getpid())
            call(DBUS_NAME_SERVER, "web_interaction_cancel", [token], lambda *_: None)

    def _recreate_wallpaper_windows(self):
        # Shell enable() already scans existing role-marked windows. Recreating
        # a WebWindow here would throw away DOM/session state and reload it.
        self._cancel_web_interaction()
        self._on_size_changed()

    def quit_player(self, restore_wallpaper=True, dbus_context=None):
        _authorize("player.quit", dbus_context)
        self._cancel_web_interaction()
        super().quit_player(restore_wallpaper, dbus_context)

    def new_window(self, gdk_monitor):
        return WebWindow(application=self)

    def do_activate(self):
        self._preapply_cached_static()
        super().do_activate()
        self.data_source = self.config[CONFIG_KEY_DATA_SOURCE]["Default"]
        if self._paused:
            self.pause_playback()
        ready = getattr(self, "_policy_ready", None)
        if ready is not None:
            ready.set()
            self._policy_ready = None

    def _preapply_cached_static(self):
        """Paint the cached frame before windows map.

        The WebViews start transparent, so the layer behind them should
        already show the last page frame (or the user's photo on first
        boot) instead of whatever was there before.
        """
        try:
            if not self.config.get(CONFIG_KEY_STATIC_WALLPAPER, True):
                return
            if not self.wallpaper.supports_static:
                return
            raw = (self.config.get(CONFIG_KEY_DATA_SOURCE) or {}).get("Default", "")
            if not raw:
                return
            cached = self._static_cache_path(raw)
            if os.path.isfile(cached):
                self.wallpaper.apply_static(cached)
        except Exception as e:  # noqa: BLE001 - best effort only
            logger.debug(f"[WebPlayer] static pre-apply skipped: {e}")

    @property
    def mode(self):
        return self.config[CONFIG_KEY_MODE]

    @property
    def data_source(self):
        return self.config[CONFIG_KEY_DATA_SOURCE]

    @data_source.setter
    def data_source(self, data_source: str):
        self.config[CONFIG_KEY_DATA_SOURCE]["Default"] = data_source
        if self.mode != MODE_WEBPAGE:
            raise ValueError("Invalid mode")

        sources = self.config[CONFIG_KEY_DATA_SOURCE]
        key_of = {}
        if self.windows:
            from apricus.monitor import assign_keys

            keyed = assign_keys(
                [
                    {
                        "name": m.get_model(),
                        "x": m.get_geometry().x,
                        "y": m.get_geometry().y,
                    }
                    for m in self.windows
                ]
            )
            for gdk_monitor, info in zip(self.windows, keyed, strict=True):
                key_of[id(gdk_monitor)] = info["key"]

        for monitor, window in self.windows.items():
            mkey = key_of.get(id(monitor), monitor.get_model())
            raw_source = sources.get(mkey) or sources.get(monitor.get_model()) or data_source
            if not raw_source:
                continue
            source = raw_source
            if source.startswith(("http://", "https://")):
                if not public_http_url(source):
                    logger.warning("[WebPlayer] Refusing non-public URL")
                    continue
            else:
                path_str = source[7:] if source.startswith("file://") else source
                resolved = pathlib.Path(path_str).resolve()
                if not resolved.is_file() or resolved.suffix.lower() not in (".html", ".htm"):
                    logger.warning("[WebPlayer] Refusing non-HTML local file")
                    continue
                source = resolved.as_uri()
            is_primary = monitor.is_primary()
            cb = (
                (lambda pb, src=raw_source: self._save_web_snapshot(src, pb))
                if is_primary
                else None
            )
            window.load_uri(source, snapshot_cb=cb)
            if not is_primary:
                window.set_is_mute(True)
            elif (
                self.config.get(CONFIG_KEY_STATIC_WALLPAPER, True)
                and self.wallpaper.supports_static
            ):
                cached = self._static_cache_path(raw_source)
                if os.path.isfile(cached):
                    self.wallpaper.apply_static(cached)
        self.volume = self.config[CONFIG_KEY_VOLUME]
        self.is_mute = self.config[CONFIG_KEY_MUTE]

    @property
    def volume(self):
        return self.config[CONFIG_KEY_VOLUME]

    @volume.setter
    def volume(self, volume):
        # TODO: How to set volume of webview?
        self.config[CONFIG_KEY_VOLUME] = volume

    @property
    def is_mute(self):
        return self.config[CONFIG_KEY_MUTE]

    @is_mute.setter
    def is_mute(self, is_mute):
        self.config[CONFIG_KEY_MUTE] = is_mute
        for monitor, window in self.windows.items():
            if monitor.is_primary():
                window.set_is_mute(is_mute)

    @property
    def is_playing(self):
        return not self._paused

    def pause_playback(self, dbus_context=None):
        _authorize("player.pause_playback", dbus_context)
        self._cancel_web_interaction()
        self._paused = True
        for window in self.windows.values():
            if window is not None:
                window.set_frozen(True)

    def start_playback(self, dbus_context=None):
        _authorize("player.start_playback", dbus_context)
        if getattr(self, "_closing", False) or ConfigUtil().load().get("is_stopped", False):
            return
        self._paused = False
        for window in self.windows.values():
            if window is not None:
                window.set_frozen(False)

    def reload_config(self, dbus_context=None):
        _authorize("player.reload_config", dbus_context)
        self.config = ConfigUtil().load()

    def reload_page(self, dbus_context=None):
        """Reload the page in every wallpaper window (panel \"Reload page\")."""
        _authorize("player.reload_page", dbus_context)
        for window in list(self.windows.values()):
            if window is not None:
                window.reload()


def main(ready=None, initially_paused=False):
    setup_logging()
    setup_render_device()
    app = WebPlayer()
    app._paused = initially_paused
    app._policy_ready = ready
    import signal

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: app.quit_player(False))
    try:
        from apricus.utils import is_snap

        if is_snap():
            from apricus.snap_ipc import publish_service

            publish_service(DBUS_NAME_PLAYER, app)
        else:
            bus = SessionBus()
            bus.publish(DBUS_NAME_PLAYER, app)
    except RuntimeError as e:
        logger.error(e)
    app.run(sys.argv)


if __name__ == "__main__":
    main()
