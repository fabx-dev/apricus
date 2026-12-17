import ctypes
import hashlib
import json
import logging
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import vlc
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
from pydbus import SessionBus

from apricus import mediacache, perf
from apricus.backends import create_wallpaper_backend
from apricus.commons import (
    CONFIG_DIR,
    CONFIG_KEY_DATA_SOURCE,
    CONFIG_KEY_FADE_DURATION_SEC,
    CONFIG_KEY_FADE_INTERVAL,
    CONFIG_KEY_MODE,
    CONFIG_KEY_MUTE,
    CONFIG_KEY_PLAYLIST,
    CONFIG_KEY_PLAYLIST_POS,
    CONFIG_KEY_RENDERER,
    CONFIG_KEY_SHUFFLE,
    CONFIG_KEY_STATIC_WALLPAPER,
    CONFIG_KEY_STREAM_QUALITY,
    CONFIG_KEY_VOLUME,
    DBUS_NAME_PLAYER,
    LOGGER_NAME,
    MODE_PLAYLIST,
    MODE_STREAM,
    MODE_VIDEO,
    RENDERER_AUTO,
    VOUT_MODULES,
)
from apricus.gnome_shell import integration_active
from apricus.menu import build_menu
from apricus.player.base_player import BasePlayer
from apricus.utils import (
    ConfigUtil,
    _authorize,
    is_gnome,
    is_wayland,
    setup_logging,
)
from apricus.yt_utils import get_best_audio, get_formats, select_stream_video
from apricus.yt_utils import youtube_dl as yt_dlp

logger = logging.getLogger(LOGGER_NAME)


def stream_expiry(*urls):
    """Earliest explicit signed-URL expiry, or None (never guess a TTL)."""
    stamps = []
    for url in urls:
        parts = urlsplit(url)
        values = parse_qs(parts.query).get("expire", [])
        path = parts.path.split("/")
        values += [path[i + 1] for i, part in enumerate(path[:-1]) if part == "expire"]
        for value in values:
            try:
                stamps.append(int(value))
            except ValueError:
                pass
    return min(stamps) if stamps else None


def _vlc_options(disable_audio: bool, vout):
    """VLC instance options for one player window (pure logic, tested).

    *vout* is ``None`` (VLC default) or a canonical module name from
    :data:`VOUT_MODULES`. Use :func:`resolve_renderer_vout` to compute it.
    NOTE: under LibVLC 3 the value is currently inert for embedded
    playback (see docs/notes/vlc3-vout-investigation.md); it is still
    passed in canonical form so a future libvlc gets a valid name.
    Keeping the option building here lets tests pin the exact flags per
    renderer without a display.
    """
    if disable_audio:
        options = [
            "--no-disable-screensaver",
            "--no-interact",
            "--no-audio",
            "--aout=none",
        ]
    else:
        options = ["--no-disable-screensaver", "--no-interact", "--aout=pulse"]
    if vout in VOUT_MODULES.values():
        options.append(f"--vout={vout}")
    return options


# APRICUS_VOUT accepts canonical module names and historic UI ids / VLC
# shortcut spellings (hyphen vs underscore).
_ENV_VOUT_ALIASES = {
    "gl": "opengl",
    "opengl": "opengl",
    "xcb": "xcb_x11",
    "x11": "xcb_x11",
    "xcb_x11": "xcb_x11",
    "xcb-x11": "xcb_x11",
    "xv": "xcb_xv",
    "xvideo": "xcb_xv",
    "xcb_xv": "xcb_xv",
    "xcb-xv": "xcb_xv",
}


def _canonical_vout(name):
    """Canonical VLC module name, or None when unknown/unset."""
    if not name:
        return None
    name = str(name).strip().lower()
    if name in VOUT_MODULES.values():
        return name
    return _ENV_VOUT_ALIASES.get(name)


def resolve_renderer_vout(explicit=RENDERER_AUTO):
    """Decide the VLC video output module name, or None for VLC default.

    Precedence: ``APRICUS_VOUT`` env override > saved *explicit* selection
    > automatic policy. The automatic policy selects ``opengl`` when the GNOME
    Shell integration is active, ``xcb_x11`` on GNOME Wayland without it,
    and leaves VLC's default elsewhere (Xorg keeps hardware presentation).
    Unknown values fall back to automatic with a warning: raw strings are
    never passed to VLC.

    NOTE (verdict C, see docs/notes/vlc3-vout-investigation.md): under
    LibVLC 3 the media player shadows the "vout" variable with its own
    empty one, so every renderer currently yields VLC's automatic pick
    for embedded playback. Values are still canonical so a future
    libvlc gets a valid module name.
    """
    env = _canonical_vout(os.environ.get("APRICUS_VOUT", ""))
    if env is not None:
        return env
    if os.environ.get("APRICUS_VOUT", "").strip():
        logger.warning(f"[Player] ignoring unknown APRICUS_VOUT={os.environ.get('APRICUS_VOUT')!r}")
    if explicit in ("gl", "xcb", "xv"):
        return VOUT_MODULES[explicit]
    if explicit != RENDERER_AUTO:
        logger.warning(f"[Player] ignoring unknown renderer {explicit!r}, using automatic")
    try:
        if integration_active():
            return VOUT_MODULES["gl"]
    except Exception:  # noqa: BLE001 - detection is best-effort
        logger.debug("[Player] integration check failed, using session default")
    if is_gnome() and is_wayland():
        return VOUT_MODULES["xcb"]
    return None


class Fade:
    def __init__(self):
        self.timer = None
        self.is_active = False
        self.generation = 0

    def start(
        self,
        cur,
        target,
        step,
        fade_interval,
        update_callback: callable = None,
        complete_callback: callable = None,
    ):
        # Cancel any existing timer first
        self.cancel()
        self.is_active = True
        self._fade_step(
            cur, target, step, fade_interval, update_callback, complete_callback, self.generation
        )

    def _fade_step(
        self, cur, target, step, fade_interval, update_callback, complete_callback, generation
    ):
        if not self.is_active or generation != self.generation:
            return False
        self.timer = None

        new_cur = cur + step
        if step == 0 or (step < 0 and new_cur <= target) or (step > 0 and new_cur >= target):
            new_cur = target
            self.is_active = False
            if update_callback:
                update_callback(int(new_cur))
            if complete_callback:
                complete_callback()
        else:
            if update_callback:
                update_callback(int(new_cur))
            # Transport IPC already runs on the GTK main loop. Keep fade
            # completion there too: an old worker must never pause a new play.
            self.timer = GLib.timeout_add(
                max(1, round(fade_interval * 1000)),
                self._fade_step,
                new_cur,
                target,
                step,
                fade_interval,
                update_callback,
                complete_callback,
                generation,
            )
        return False

    def cancel(self):
        self.is_active = False
        self.generation += 1
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None


class VLCWidget(Gtk.DrawingArea):
    """
    Simple VLC widget.
    Its player can be controlled through the 'player' attribute, which
    is a vlc.MediaPlayer() instance.
    """

    __gtype_name__ = "VLCWidget"

    def __init__(self, width, height, disable_audio=False, renderer=RENDERER_AUTO):
        Gtk.DrawingArea.__init__(self)

        # Spawn a VLC instance and create a new media player to embed.
        # Some options need to be specified when instantiating VLC.
        # --no-disable-screensaver: Allow screensaver.
        # --aout=pulse: Force PulseAudio output. VLC's PipeWire audio-output
        #   plugin segfaults (pw_thread_loop_lock) when multiple instances are
        #   active, e.g. one per monitor. See the Flatpak, which uses Pulse too.
        # Video output (--vout): resolved by resolve_renderer_vout() from the
        # saved selection, APRICUS_VOUT and the automatic policy.
        # NOTE (verdict C, see docs/notes/vlc3-vout-investigation.md):
        # under LibVLC 3 this value is inert for embedded playback via
        # set_xwindow — the media player shadows the "vout" variable
        # with its own empty one, so the vout-display probe always runs
        # with filter "any" and VLC uses its automatic pick. The option
        # is still passed in canonical form for forward compatibility.
        # Icons stay above video via the GNOME Shell companion extension
        # (background-layer adoption), not via the vout choice.
        # Playlist mode never needs audio: opening/closing the audio output
        # on every transition locks up PipeWire, so it is disabled entirely.
        # Option building lives in _vlc_options() (unit-tested).
        vout = resolve_renderer_vout(renderer)
        vlc_options = _vlc_options(disable_audio, vout)
        self.instance = vlc.Instance(vlc_options)
        self.player = self.instance.media_player_new()

        def handle_embed(*args):
            self.player.set_xwindow(self.get_window().get_xid())
            return True

        # Embed and set size.
        self.connect("realize", handle_embed)
        self.set_size_request(width, height)

    def cleanup(self):
        """Cleanup VLC resources to prevent memory leaks"""
        try:
            if self.player:
                self.player.stop()
                self.player.release()
                self.player = None
            if self.instance:
                self.instance.release()
                self.instance = None
        except Exception as e:
            logger.warning(f"[VLCWidget] Cleanup error: {e}")


class PlayerWindow(Gtk.ApplicationWindow):
    def __init__(
        self, name, width, height, *args, mode=MODE_VIDEO, renderer=RENDERER_AUTO, **kwargs
    ):
        super().__init__(*args, **kwargs)
        # Keyboard/mouse input is handled by VLC flags below (both disabled):
        # never take keyboard focus so clicks can't raise us over DING.
        try:
            self.set_accept_focus(False)
        except Exception:  # noqa: BLE001
            pass
        # Setup a VLC widget given the provided width and height.
        self.width = width
        self.height = height
        self.name = name
        self._mode = mode
        self.__vlc_widget = VLCWidget(
            width, height, disable_audio=(mode == MODE_PLAYLIST), renderer=renderer
        )
        # Opaque black until the first frame lands: otherwise the theme
        # background flashes through on every video switch.
        self.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(0, 0, 0, 1))
        # Cover image painted over the video area until the real first frame
        # lands (pure GtkImage overlay: no cairo callbacks involved).
        self.__overlay = Gtk.Overlay()
        self.__cover_image = Gtk.Image()
        self.__cover_image.set_no_show_all(True)
        self.__overlay.add(self.__vlc_widget)
        self.__overlay.add_overlay(self.__cover_image)
        self.__overlay.set_overlay_pass_through(self.__cover_image, True)
        # Playlist state (used only in MODE_PLAYLIST).
        self._queue = []
        self._queue_index = 0
        self._transitioning = False
        self.add(self.__overlay)
        self.__vlc_widget.show()
        self.__overlay.show()

        # These are to allow us to right click. VLC can't hijack mouse input, and probably not key inputs either in
        # Case we want to add keyboard shortcuts later on.
        self.__vlc_widget.player.video_set_mouse_input(False)
        self.__vlc_widget.player.video_set_key_input(False)

        # A timer that handling fade-in/out
        self.fade = Fade()

        # One-shot first-frame timing (Fase 1b baseline). The same media
        # player instance survives media changes, so attach once here.
        self._first_frame_reported = False
        # Last VLC failure for the current media (None when healthy).
        # libvlc reports input errors only via events; without this,
        # is_playing() stays true on a dead stream and the GUI shows
        # nothing. Reset on every set_media(), like the frame flag.
        self._play_error = None
        self.__vlc_widget.player.event_manager().event_attach(
            vlc.EventType.MediaPlayerTimeChanged, self._on_first_time_changed
        )
        self.__vlc_widget.player.event_manager().event_attach(
            vlc.EventType.MediaPlayerEncounteredError, self._on_media_error
        )
        self.__vlc_widget.player.event_manager().event_attach(
            vlc.EventType.MediaPlayerPlaying, self._on_stream_playing
        )

        self.menu = None
        self.connect("button-press-event", self._on_button_press_event)

    def play(self):
        player = self.__vlc_widget.player
        if self._mode == MODE_STREAM:
            self._stream_wants_play = True
            if getattr(self, "_stream_restart", False):
                # VLC 3 stops a non-pausable input but retains its dead input
                # thread. play()/set_pause(0) then return success without
                # creating an input. stop() releases that thread; retain the
                # same media, slave and process (no yt-dlp request).
                self._stream_epoch = getattr(self, "_stream_epoch", 0) + 1
                player.stop()
                self._stream_restart = False
                self._play_error = None
                self._first_frame_reported = False
        if player.play() == -1:
            self._play_error = "error"
            if self._mode == MODE_STREAM:
                self._stream_restart = True

    def _on_stream_playing(self, _event):
        if self._mode == MODE_STREAM:
            GLib.idle_add(self._restore_stream_time, getattr(self, "_stream_epoch", 0))

    def _restore_stream_time(self, epoch):
        if epoch != getattr(self, "_stream_epoch", 0):
            return False
        if not getattr(self, "_stream_wants_play", False):
            self.pause()
            return False
        stamp = getattr(self, "_stream_resume_time", None)
        if stamp is not None:
            self._stream_resume_time = None
            player = self.__vlc_widget.player
            if player.is_seekable():
                player.set_time(stamp)
        return False

    def stop(self):
        self.fade.cancel()
        self._stream_wants_play = False
        self._stream_epoch = getattr(self, "_stream_epoch", 0) + 1
        try:
            self.__vlc_widget.player.stop()
        except Exception as e:
            logger.warning(f"[PlayerWindow] stop failed: {e}")

    def attach_end_reached(self, callback):
        """Call callback() on the GTK main thread when the media ends."""

        def _cb(_event):
            GLib.idle_add(callback)

        self.__vlc_widget.player.event_manager().event_attach(
            vlc.EventType.MediaPlayerEndReached, _cb
        )

    def play_fade(self, target, fade_duration_sec, fade_interval):
        self.fade.cancel()
        self.play()
        cur = 0
        step = (target - cur) / (fade_duration_sec / fade_interval)
        self.fade.cancel()
        self.fade.start(
            cur=cur,
            target=target,
            step=step,
            fade_interval=fade_interval,
            update_callback=self.set_volume,
        )

    def is_playing(self):
        return self.__vlc_widget.player.is_playing()

    def pause(self):
        # Immediate pause by product decision: no pre-pause fade. A fade-out
        # would keep presenting video for its whole duration after the click.
        # Cancel any in-flight volume ramp (e.g. a resume fade-in) so no
        # stale step touches the mixer after the stop.
        self.fade.cancel()
        if getattr(self, "_mode", None) == MODE_STREAM:
            self._stream_wants_play = False
            player = self.__vlc_widget.player
            if self.is_playing() and not player.can_pause():
                self._stream_restart = True
                stamp = player.get_time()
                if getattr(self, "_stream_resume_time", None) is None:
                    self._stream_resume_time = (
                        stamp if stamp >= 0 and player.is_seekable() else None
                    )
        if self.is_playing():
            self.__vlc_widget.player.pause()

    def volume_fade(self, target, fade_duration_sec, fade_interval):
        cur = self.get_volume()
        step = (target - cur) / (fade_duration_sec / fade_interval)
        self.fade.cancel()
        self.fade.start(
            cur=cur,
            target=target,
            step=step,
            fade_interval=fade_interval,
            update_callback=self.set_volume,
        )

    def media_new(self, *args):
        return self.__vlc_widget.instance.media_new(*args)

    def set_media(self, *args):
        self.fade.cancel()
        self._stream_wants_play = False
        self._stream_epoch = getattr(self, "_stream_epoch", 0) + 1
        # set_media joins the old input. Reset its verdict only afterwards,
        # so a final old-input error cannot poison the replacement.
        self.__vlc_widget.player.set_media(*args)
        self._stream_restart = False
        self._stream_resume_time = None
        # New media, new verdict: drop the previous error/frame state so a
        # stale failure can never mask the fresh attempt (and vice versa).
        self._play_error = None
        self._first_frame_reported = False

    def _on_media_error(self, _event):
        # libvlc gives no message payload: record the fact, never the URL
        # (stream URLs carry expiring signatures — keep them out of logs).
        if self._play_error is None:
            self._play_error = "error"
            logger.warning(f"[Player:{self.name}] Playback failed ({self._mode})")
        if self._mode == MODE_STREAM:
            self._stream_restart = True

    def playback_error(self):
        """Human-readable failure for the current media, or None.

        Returns None when healthy, after voluntary stop(), and before any
        media is set. Never contains URLs or tokens.
        """
        if self._play_error is None:
            return None
        if self._first_frame_reported:
            return "Playback failed"
        return "Playback failed before the first frame was shown"

    def set_volume(self, *args):
        self.__vlc_widget.player.audio_set_volume(*args)

    def get_volume(self):
        return self.__vlc_widget.player.audio_get_volume()

    def set_mute(self, is_mute):
        return self.__vlc_widget.player.audio_set_mute(is_mute)

    def has_audio(self):
        """True when libVLC found at least one audio track in the current media."""
        try:
            return self.__vlc_widget.player.audio_get_track_count() > 0
        except Exception:  # noqa: BLE001 - status only, never break playback
            return False

    def get_position(self):
        return self.__vlc_widget.player.get_position()

    def media_time(self):
        """(elapsed_ms, length_ms, seekable) of the current media, status only."""
        try:
            player = self.__vlc_widget.player
            elapsed = int(player.get_time())
            length = int(player.get_length())
            seekable = bool(player.is_seekable())
        except Exception:  # noqa: BLE001 - never break playback for a progress bar
            return 0, 0, False
        if elapsed < 0 or length <= 0:
            return max(elapsed, 0), 0, False  # a live stream has no length
        return min(elapsed, length), length, seekable

    def seek_fraction(self, fraction):
        """Jump to ``fraction`` (0..1) of the media when it can be sought."""
        if self.media_time()[2]:
            self.__vlc_widget.player.set_position(max(0.0, min(1.0, fraction)))

    def set_position(self, *args):
        self.__vlc_widget.player.set_position(*args)

    def snapshot(self, *args):
        return self.__vlc_widget.player.video_take_snapshot(*args)

    def centercrop(self, video_width=None, video_height=None):
        # Getting dimension from libvlc is not reliable enough (need to consider timing)
        if (video_width, video_height) == (None, None):
            video_width, video_height = self.__vlc_widget.player.video_get_size()
            if video_width == 0 or video_height == 0:
                logger.warning("[CenterCrop] video_get_size is not ready yet")
                return
        logger.debug(f"[CenterCrop] Dimension {video_width}x{video_height}")
        window_ratio = self.width / self.height
        video_ratio = video_width / video_height
        if window_ratio == video_ratio:
            return
        elif video_ratio < window_ratio:
            # If window is wider than video
            # For example video ratio (4:3)=1.33..., window ratio (16:9)=1.77...
            crop_height = video_width / window_ratio
            top_offset = (video_height - crop_height) / 2
            crop_geometry = (
                f"{int(video_width)}x{int(crop_height + top_offset)}+0+{int(top_offset)}"
            )

        else:
            # If video is wider than window
            crop_width = video_height * window_ratio
            left_offset = (video_width - crop_width) / 2
            crop_geometry = (
                f"{int(crop_width + left_offset)}x{int(video_height)}+{int(left_offset)}+0"
            )

        # Crop geometry WxH+L+T: Width x Height + Left Offset + top Offset
        logger.debug(f"[CenterCrop] Crop geometry: {crop_geometry}")
        self.__vlc_widget.player.video_set_crop_geometry(crop_geometry)

    def add_audio_track(self, audio):
        self.__vlc_widget.player.add_slave(vlc.MediaSlaveType(1), audio, True)

    def set_cover(self, image_path):
        """Show a cached frame until the real first frame lands."""
        self._cover_token = getattr(self, "_cover_token", 0) + 1
        token = self._cover_token
        try:
            w = self.get_allocated_width() or self.width
            h = self.get_allocated_height() or self.height
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(image_path, w, h, True)
        except (GLib.Error, OSError):
            return
        self.__cover_image.set_from_pixbuf(pixbuf)
        self.__cover_image.show()
        GLib.timeout_add_seconds(5, self._clear_cover_timeout, token)

    def _clear_cover_timeout(self, token):
        if token == getattr(self, "_cover_token", None):
            self.__cover_image.hide()
        return False

    def _on_first_time_changed(self, _event):
        self.__cover_image.hide()
        if self._first_frame_reported:
            return
        self._first_frame_reported = True
        perf.mark(f"player: first frame [{self.name}]")
        # First pixels are on screen now (covers playlist transitions and
        # hot-switches too): re-assert bottom stacking in case VLC's video
        # subwindow mapping restacked us over DING. Thread-safe via idle.
        try:
            app = self.get_application()
            request_lower = getattr(app, "request_lower", None)
            if request_lower is not None:
                request_lower()
        except Exception:  # noqa: BLE001 - stacking is best-effort
            pass

    def _on_button_press_event(self, widget, event):
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 3:
            if not self.menu:
                self.menu = build_menu(self._mode)
            self.menu.popup_at_pointer()
            return True
        return False

    def get_name(self):
        return self.name

    def cleanup(self):
        """Cleanup resources to prevent memory leaks"""
        self.fade.cancel()
        if self.__vlc_widget:
            self.__vlc_widget.cleanup()


class VideoPlayer(BasePlayer):
    """
    <node>
    <interface name='io.github.fabx_dev.apricus.player'>
        <method name='next_item'/>
        <method name='prev_item'/>
        <method name='seek_to'><arg type='i' name='permille' direction='in'/></method>
        <property name="media_time" type="s" access="read"/>
        <property name="stream_status" type="s" access="read"/>
        <property name="mode" type="s" access="read"/>
        <property name="data_source" type="a{ss}" access="readwrite"/>
        <property name="volume" type="i" access="readwrite"/>
        <property name="is_mute" type="b" access="readwrite"/>
        <property name="is_playing" type="b" access="read"/>
        <property name="playback_state" type="s" access="read"/>
        <property name="has_audio" type="b" access="read"/>
        <property name="is_paused_by_user" type="b" access="readwrite"/>
        <property name="last_error" type="s" access="read"/>
        <method name='preview_static'>
            <arg type='s' name='video_path' direction='in'/>
        </method>
        <method name='refresh_static'>
        </method>
        <method name='switch_media'>
            <arg type='s' name='mode' direction='in'/>
        </method>
        <method name='reload_config'/>
        <method name='pause_playback'/>
        <method name='start_playback'/>
        <method name='quit_player'>
            <arg type='b' name='restore_wallpaper' direction='in'/>
        </method>
    </interface>
    </node>
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Initialize X11 threads so VLC can use hardware decoding.
        # `libX11.so.6` fix for Fedora 33
        x11 = None
        for lib in ["libX11.so", "libX11.so.6"]:
            try:
                x11 = ctypes.cdll.LoadLibrary(lib)
            except OSError:
                pass
            if x11 is not None:
                x11.XInitThreads()
                break

        self.config = None
        self.reload_config()

        # DE-specific behavior (wallpaper + window state) lives in backends.
        self.wallpaper = create_wallpaper_backend()

        # DE-specific wallpaper behavior lives in backends; window-state
        # sensing moved to the server (single policy decider).
        self.is_paused_by_user = False
        # Last stream-resolution failure (yt-dlp/format selection), surfaced
        # via playback_error()/last_error so the GUI banner fires instead of
        # leaving a silent black monitor. Reset on every _apply_source().
        self._resolve_error = None
        # Monotonic timestamp (seconds) of the last media (re)start, used to
        # report "no frames yet" when playback runs but nothing is ever
        # displayed (e.g. an unusable video output). None disables the check.
        self._media_started_at = None
        GLib.idle_add(self._deferred_capture_original)

    def _deferred_capture_original(self):
        self.wallpaper.capture_original()
        return False

    def new_window(self, gdk_monitor):
        rect = gdk_monitor.get_geometry()
        renderer = (self.config or {}).get(CONFIG_KEY_RENDERER, RENDERER_AUTO)
        return PlayerWindow(
            gdk_monitor.get_model(),
            rect.width,
            rect.height,
            application=self,
            mode=self.mode,
            renderer=renderer,
        )

    def do_activate(self):
        super().do_activate()
        self.data_source = self.config[CONFIG_KEY_DATA_SOURCE]
        ready = getattr(self, "_policy_ready", None)
        if ready is not None:
            ready.set()
            self._policy_ready = None

    def _on_monitor_added(self, _, gdk_monitor, *args):
        super()._on_monitor_added(_, gdk_monitor, *args)
        self.monitor_sync()

    def _should_playback_start(self):
        # Local veto only. Pause/maximize/fullscreen policy is decided by the
        # server's PlaybackPolicyEngine (which mirrors the manual latch into
        # is_paused_by_user); the player never auto-starts on its own.
        return not self.is_paused_by_user

    @property
    def mode(self):
        return self.config[CONFIG_KEY_MODE]

    @property
    def data_source(self):
        return self.config[CONFIG_KEY_DATA_SOURCE]

    @staticmethod
    def _source_for(data_source, key, model):
        """Resolve (source, matched_key) for a monitor.

        Priority: stable `key`, then legacy bare `model` (pre-migration
        configs), then `Default`. Empty strings count as unset.
        """
        for candidate in (key, model):
            if candidate in data_source and len(data_source[candidate]) != 0:
                return data_source[candidate], candidate
        return data_source.get("Default", ""), "Default"

    @data_source.setter
    def data_source(self, data_source):
        self.config[CONFIG_KEY_DATA_SOURCE] = data_source
        self._apply_source(data_source)

    def switch_media(self, mode, dbus_context=None):
        """Hot-switch source inside the live player (no respawn)."""
        _authorize("player.switch_media", dbus_context)
        self._source_generation = getattr(self, "_source_generation", 0) + 1
        self._source_switch_pending = True
        GLib.idle_add(self._switch_media_main, mode, self._source_generation)

    def _switch_media_main(self, mode, generation=None):
        if generation is not None and generation != self._source_generation:
            return False
        effective_mute = self.is_mute
        self.reload_config()
        self.config[CONFIG_KEY_MUTE] = effective_mute
        self._source_switch_pending = False
        self._apply_source(self.config[CONFIG_KEY_DATA_SOURCE])
        perf.mark(f"player: switched [{mode}]")
        return False

    # Seconds without a first frame before playback_error() reports
    # "No video frames received yet". Generous on purpose: slow streams may
    # legitimately take a while; this guards mode transitions.
    FIRST_FRAME_TIMEOUT_SEC = 20

    def _apply_source(self, data_source):
        self._stream_refresh_epoch = getattr(self, "_stream_refresh_epoch", 0) + 1
        self._stream_refreshing = set()
        for window in self.windows.values():
            window._mode = self.mode
            window._stream_dimensions = None
        self._static_token = getattr(self, "_static_token", 0) + 1
        self._static_in_flight = None
        # New media, new verdict: drop the previous resolution failure so a
        # stale error can never mask the fresh attempt (and vice versa).
        self._resolve_error = None
        self._media_started_at = time.monotonic()

        # Stable config keys for live monitors (unique models keep the bare
        # model; duplicates get Model#i). Order matches self.windows.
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

        if self.mode == MODE_VIDEO:
            # Video dimensions come from the sidecar cache: a stat() on hit,
            # a single ffprobe per new/changed video on miss.
            video_width, video_height = {}, {}
            for monitor, video in data_source.items():
                # fallback to Default video
                if len(video) == 0:
                    video = data_source["Default"]
                width, height, _duration = mediacache.probe_video(video)
                video_width[monitor] = width
                video_height[monitor] = height

            for monitor, window in self.windows.items():
                mkey = key_of.get(id(monitor), monitor.get_model())
                source, srckey = self._source_for(data_source, mkey, monitor.get_model())
                logger.info(f"Setting source {source} to {mkey}")
                media = window.media_new(source)
                """
                This loops the media itself. Using -R / --repeat and/or -L / --loop don't seem to work. However,
                based on reading, this probably only repeats 65535 times, which is still a lot of time, but might
                cause the program to stop playback if it's left on for a very long time.
                """
                media.add_option("input-repeat=65535")
                # Prevent awful ear-rape with multiple instances.
                if not monitor.is_primary():
                    media.add_option("no-audio")
                if self.wallpaper.supports_static:
                    cover = self._static_cache_path(source)
                    if os.path.isfile(cover):
                        window.set_cover(cover)
                window.stop()
                window.set_media(media)
                # No set_position(0.0): a freshly set media starts at 0, and the
                # extra seek costs a demuxer round-trip on the startup path.
                dims = (video_width.get(srckey), video_height.get(srckey))
                if dims == (None, None):
                    dims = (video_width.get("Default"), video_height.get("Default"))
                window.centercrop(*dims)

        elif self.mode == MODE_STREAM:
            by_source = {}
            for monitor, window in self.windows.items():
                mkey = key_of.get(id(monitor), monitor.get_model())
                source, _srckey = self._source_for(data_source, mkey, monitor.get_model())
                by_source.setdefault(source, []).append((monitor, window))
            epoch = self._stream_refresh_epoch
            quality = self.config.get(CONFIG_KEY_STREAM_QUALITY, "auto")
            for source, targets in by_source.items():
                if not source:
                    continue
                for _monitor, window in targets:
                    window._stream_starting = True
                target_height = max(m.get_geometry().height for m, _ in targets)

                def prepare(source=source, targets=targets, target_height=target_height):
                    from apricus.stream_session import resolve_stream

                    result, error = None, None
                    try:
                        result = resolve_stream(source, target_height, quality)
                    except Exception as failure:
                        from apricus.stream_session import describe_failure

                        logger.warning("[Stream] Preparation error: %s", describe_failure(failure))
                        error = "Could not prepare the video. Please try again."
                    GLib.idle_add(
                        self._install_prepared_stream, epoch, source, targets, result, error
                    )

                threading.Thread(target=prepare, daemon=True, name="stream-startup").start()
        elif self.mode == MODE_PLAYLIST:
            playlist = self.config.get(CONFIG_KEY_PLAYLIST) or {}
            shuffle = bool(self.config.get(CONFIG_KEY_SHUFFLE))
            for monitor, window in self.windows.items():
                mkey = key_of.get(id(monitor), monitor.get_model())
                queue = self._queue_for(playlist, mkey, monitor.get_model())
                if shuffle:
                    queue = random.sample(queue, len(queue))
                if not queue:
                    logger.warning(f"[Playlist] No videos for {mkey}, monitor stays blank")
                    window._queue = []
                    window.stop()
                    window.set_media(None)
                    continue
                window._queue = queue
                # Resume where the queue left off (persisted across player
                # respawns); shuffles restart.
                saved_pos = self.config.get(CONFIG_KEY_PLAYLIST_POS) or {}
                if shuffle:
                    window._queue_index = 0
                else:
                    window._queue_index = self._restored_queue_index(
                        saved_pos, mkey, monitor.get_model(), len(queue)
                    )
                window._transitioning = False
                if not getattr(window, "_end_attached", False):
                    window.attach_end_reached(lambda w=window: self._on_selected_media_end(w))
                    window._end_attached = True
                # Prepare the selected media even while paused; only the
                # explicit playback actuator below may start it.
                self._play_queue_item(window, mkey, monitor.get_model(), start=False)
        else:
            raise ValueError("Invalid mode")

        if self.mode != MODE_STREAM:
            from apricus.stream_session import activate_sources

            activate_sources([])
        self.volume = self.config[CONFIG_KEY_VOLUME]
        self.is_mute = self.config[CONFIG_KEY_MUTE]
        self.start_playback()

        if self.config[CONFIG_KEY_STATIC_WALLPAPER] and self.mode == MODE_VIDEO:
            self.set_static_wallpaper()
        elif self.config[CONFIG_KEY_STATIC_WALLPAPER] and self.mode == MODE_STREAM:
            # Streams have no local frame: pin the stream thumbnail as the
            # static underneath (previously streams pruned it -> blue).
            default_source = (data_source or {}).get("Default", "")
            if default_source.startswith(("http://", "https://")):
                threading.Thread(
                    target=self._generate_stream_static,
                    args=(default_source, self._static_token, self._static_selection()),
                    daemon=True,
                ).start()
        elif self.config[CONFIG_KEY_STATIC_WALLPAPER] and self.mode == MODE_PLAYLIST:
            # Static frame from the first queued video only; per-transition
            # refreshes would thrash ffmpeg on every video change.
            first = self._first_queued_video()
            if first:
                self.set_static_wallpaper(first)
            else:
                self.wallpaper.prune_cache(self._live_cache_paths())
        else:
            self.wallpaper.prune_cache(self._live_cache_paths())

    def _install_prepared_stream(self, epoch, source, targets, result, error):
        if (
            epoch != getattr(self, "_stream_refresh_epoch", None)
            or getattr(self, "_closing", False)
            or getattr(self, "_source_switch_pending", False)
            or self.mode != MODE_STREAM
        ):
            return False
        for _monitor, window in targets:
            window._stream_starting = False
        if error or result is None:
            from apricus.stream_session import activate_sources

            activate_sources(getattr(w, "_stream_source", "") for w in self.windows.values())
            self._resolve_error = error or "Video preparation failed."
            logger.warning("[Stream] Preparation failed; retaining previous wallpaper")
            return False
        video, width, height, audio, cache_state = result
        self._resolve_error = None
        self._media_started_at = time.monotonic()
        for monitor, window in targets:
            if window not in self.windows.values():
                continue
            media = window.media_new(video)
            if cache_state != "saving":
                media.add_option("input-repeat=65535")
            if not getattr(window, "_end_attached", False):
                window.attach_end_reached(lambda w=window: self._on_selected_media_end(w))
                window._end_attached = True
            if not monitor.is_primary():
                media.add_option("no-audio")
            window.stop()
            window.set_media(media)
            window._stream_dimensions = (width, height)
            window._stream_source = source
            window._stream_cache_state = cache_state
            window._stream_expiry = stream_expiry(video, audio)
            if monitor.is_primary() and audio and audio != video:
                window.add_audio_track(audio)
            window.centercrop(width, height)
        from apricus.stream_session import activate_sources

        activate_sources(getattr(w, "_stream_source", "") for w in self.windows.values())
        logger.info("[Stream] Selected %sx%s; mode=%s", width, height, cache_state)
        self.volume = self.config[CONFIG_KEY_VOLUME]
        self.is_mute = self.config[CONFIG_KEY_MUTE]
        # The latest manual/automatic veto always wins after asynchronous work.
        if self._should_playback_start():
            self.start_playback()
        return False

    @staticmethod
    def _queue_for(playlist, key, model):
        """Resolve the play queue for a monitor: stable key, legacy model,
        then Default. Non-list or missing entries count as empty."""
        for candidate in (key, model, "Default"):
            queue = playlist.get(candidate)
            if isinstance(queue, list) and queue:
                return list(queue)
        return []

    def _first_queued_video(self):
        playlist = self.config.get(CONFIG_KEY_PLAYLIST) or {}
        for queue in [playlist.get("Default")] + [q for k, q in playlist.items() if k != "Default"]:
            if isinstance(queue, list) and queue:
                return queue[0]
        return None

    def _play_queue_item(self, window, mkey=None, model=None, *, start=True):
        """Install the selected queue item; optional start obeys the local veto.

        Selection/loading is independent of PAUSE. Source setup passes
        start=False and uses start_playback once after all monitors are ready.
        """
        if getattr(self, "_closing", False) or ConfigUtil().load().get("is_stopped", False):
            return
        if getattr(window, "_transitioning", False):
            logger.debug("[Playlist] Transition already in progress, skipping")
            return
        queue = getattr(window, "_queue", [])
        if not queue:
            return
        window._transitioning = True
        try:
            video = queue[window._queue_index % len(queue)]
            logger.info(f"Setting playlist source {video} to {window.get_name()}")
            width, height, _duration = mediacache.probe_video(video)
            media = window.media_new(video)
            media.add_option("no-audio")
            window.stop()
            window.set_media(media)
            window.centercrop(width, height)
            self._media_started_at = time.monotonic()
            self._save_queue_index(mkey or model, window._queue_index, model)
            if start and self._should_playback_start():
                window.play()
        finally:
            window._transitioning = False

    @property
    def stream_status(self):
        items = []
        if self.mode == MODE_STREAM:
            for window in self.windows.values():
                dimensions = getattr(window, "_stream_dimensions", None)
                source = getattr(window, "_stream_source", None)
                if dimensions and source:
                    width, height = dimensions
                    items.append(
                        {
                            "source_id": hashlib.sha256(source.encode()).hexdigest(),
                            "width": width,
                            "height": height,
                            "cache": getattr(window, "_stream_cache_state", "streaming"),
                        }
                    )
        return json.dumps({"items": items})

    def next_item(self):
        """Advance all monitor queues through the existing policy-aware path."""
        for window in list(self.windows.values()):
            self._on_media_end(window)

    @property
    def media_time(self):
        """JSON ``{"elapsed", "duration", "seekable"}`` in seconds, for the panel."""
        try:
            for window in self.windows.values():
                elapsed, length, seekable = window.media_time()
                if length > 0:
                    return json.dumps(
                        {
                            "elapsed": elapsed // 1000,
                            "duration": length // 1000,
                            "seekable": seekable,
                        }
                    )
        except Exception:  # noqa: BLE001 - status only
            pass
        return json.dumps({"elapsed": 0, "duration": 0, "seekable": False})

    def seek_to(self, permille):
        """Seek every monitor to ``permille``/1000 of its media (panel seek bar)."""
        if not isinstance(permille, int) or isinstance(permille, bool) or not 0 <= permille <= 1000:
            return
        for window in list(self.windows.values()):
            window.seek_fraction(permille / 1000)

    def prev_item(self):
        """Step every monitor queue back through the same policy-aware path."""
        for window in list(self.windows.values()):
            self._on_media_end(window, step=-1)

    def _on_selected_media_end(self, window):
        if self.mode == MODE_PLAYLIST:
            return self._on_media_end(window)
        if self.mode != MODE_STREAM or getattr(window, "_stream_cache_state", None) != "saving":
            return False
        epoch = self._stream_refresh_epoch
        source = window._stream_source
        width, height = window._stream_dimensions

        def lookup():
            from apricus.stream_session import cache_request

            result = None
            try:
                result = cache_request(
                    {"op": "lookup", "source": source, "quality": "auto", "target": height}
                )
            except Exception:
                pass
            GLib.idle_add(self._use_verified_cache_loop, epoch, source, window, result)

        threading.Thread(target=lookup, daemon=True, name="stream-cache-loop").start()
        return False

    def _use_verified_cache_loop(self, epoch, source, window, result):
        if (
            epoch != getattr(self, "_stream_refresh_epoch", None)
            or getattr(self, "_closing", False)
            or getattr(self, "_source_switch_pending", False)
            or self.mode != MODE_STREAM
            or window not in self.windows.values()
            or source != getattr(window, "_stream_source", None)
        ):
            return False
        expected = getattr(window, "_stream_dimensions", None)
        if (
            not result
            or not result.get("uri", "").startswith("file:")
            or (result.get("width"), result.get("height")) != expected
        ):
            window._play_error = "error"
            return False
        media = window.media_new(result["uri"])
        media.add_option("input-repeat=65535")
        primary = next((m.is_primary() for m, w in self.windows.items() if w is window), False)
        if not primary:
            media.add_option("no-audio")
        window.set_media(media)
        window._stream_cache_state = "cached"
        window._stream_expiry = None
        if primary:
            window.set_mute(self.is_mute)
            window.set_volume(self.volume)
        if self._should_playback_start():
            window.play_fade(
                target=self.volume,
                fade_duration_sec=self.config[CONFIG_KEY_FADE_DURATION_SEC],
                fade_interval=self.config[CONFIG_KEY_FADE_INTERVAL],
            )
        logger.info("[Stream] Next loop reads verified local cache %sx%s", *expected)
        return False

    def _on_media_end(self, window, step=1):
        """Move the queue by ``step``. Invoked on the GTK main thread via idle_add."""
        if getattr(self, "_closing", False) or ConfigUtil().load().get("is_stopped", False):
            return False
        if self.mode != MODE_PLAYLIST:
            return False
        if not self._should_playback_start() or getattr(self, "_source_switch_pending", False):
            return False
        queue = getattr(window, "_queue", [])
        if not queue:
            return False
        window._queue_index = (window._queue_index + step) % len(queue)
        monitor = next((m for m, w in self.windows.items() if w is window), None)
        if monitor is not None:
            try:
                model = monitor.get_model()
            except Exception:  # noqa: BLE001 - best effort only
                model = ""
            self._play_queue_item(window, self._stable_monitor_key(monitor), model)
        else:
            self._play_queue_item(window)
        return False

    @staticmethod
    def _restored_queue_index(saved, key, model, length):
        """Resume position for a playlist, clamped into the current queue."""
        if not isinstance(length, int) or length <= 0:
            return 0
        try:
            position = (saved or {}).get(key, (saved or {}).get(model, 0))
        except AttributeError:
            return 0
        if not isinstance(position, int) or isinstance(position, bool) or position < 0:
            return 0
        return position % length

    def _stable_monitor_key(self, monitor):
        """Stable per-monitor key for persisting playlist position."""
        try:
            from apricus.monitor import assign_keys

            infos = []
            monitors = []
            for m in self.windows:
                infos.append(
                    {
                        "name": m.get_model(),
                        "x": m.get_geometry().x,
                        "y": m.get_geometry().y,
                    }
                )
                monitors.append(m)
            for m, info in zip(monitors, assign_keys(infos), strict=True):
                if m is monitor:
                    return info["key"]
            return monitor.get_model()
        except Exception:  # noqa: BLE001 - best effort, fall back to model
            try:
                return monitor.get_model()
            except Exception:  # noqa: BLE001 - last resort
                return "Default"

    def _save_queue_index(self, key, index, model=None):
        """Persist the current playlist position (survives respawns)."""
        if not key:
            return
        try:
            expected = self._queue_for(self.config.get(CONFIG_KEY_PLAYLIST) or {}, key, model)
            positions = ConfigUtil().save_playlist_position(key, index, expected, model=model)
            if positions is not None:
                self.config[CONFIG_KEY_PLAYLIST_POS] = positions
        except Exception as e:  # noqa: BLE001 - static frame matters more
            logger.debug(f"[Playlist] position save skipped: {e}")

    @property
    def volume(self):
        return self.config[CONFIG_KEY_VOLUME]

    @volume.setter
    def volume(self, volume):
        self.config[CONFIG_KEY_VOLUME] = volume
        if self.mode == MODE_PLAYLIST:
            return  # playlist players have no audio backend
        for monitor in self.windows:
            if monitor.is_primary():
                self.windows[monitor].set_volume(volume)

    @property
    def is_mute(self):
        return self.config[CONFIG_KEY_MUTE]

    @is_mute.setter
    def is_mute(self, is_mute):
        self.config[CONFIG_KEY_MUTE] = is_mute
        if self.mode == MODE_PLAYLIST:
            return  # playlist players have no audio backend
        for monitor, window in self.windows.items():
            if monitor.is_primary():
                window.set_mute(is_mute)

    @property
    def is_playing(self):
        return not self.is_paused_by_user

    def playback_error(self):
        """First failure for the current media, if any (None else).

        Stream-resolution failures (yt-dlp/format selection) come first:
        they leave no media on the windows, so no window error exists yet.
        Lets the GUI report a dead stream instead of trusting is_playing,
        which only mirrors the user-pause flag. See PlayerWindow.
        """
        if getattr(self, "_resolve_error", None):
            return self._resolve_error
        first_frame_seen = False
        for window in self.windows.values():
            err = window.playback_error()
            if err is not None:
                return err
            if getattr(window, "_first_frame_reported", False):
                first_frame_seen = True
        if (
            not first_frame_seen
            and getattr(self, "_media_started_at", None) is not None
            and (time.monotonic() - self._media_started_at) > self.FIRST_FRAME_TIMEOUT_SEC
            and self._is_actually_playing()
        ):
            # Decoding claims to play but shows nothing: broken output,
            # not a pause (paused players report is_playing() False) and
            # not startup buffering (deadline is generous on purpose).
            # A first frame arriving later clears this automatically.
            return "No video frames received yet"
        return None

    def _is_actually_playing(self):
        """True when libVLC itself reports playback on any window.

        Unlike ``is_playing`` (the user-pause flag), this is False for
        manual pauses, screen-lock pauses and auto-pause on maximize, so
        the no-frames verdict never fires when no frames are expected.
        """
        try:
            return any(w.is_playing() for w in self.windows.values())
        except Exception:  # noqa: BLE001 - never break error reporting
            return False

    @property
    def last_error(self):
        return self.playback_error() or ""

    def pause_playback(self, dbus_context=None):
        _authorize("player.pause_playback", dbus_context)
        self._stream_resume_wanted = False
        # Immediate actuation by product decision: pausing VLC first and
        # fading afterwards would still present video for the fade duration.
        for _monitor, window in self.windows.items():
            window.pause()

    def start_playback(self, dbus_context=None):
        _authorize("player.start_playback", dbus_context)
        self._stream_resume_wanted = True
        if getattr(self, "_closing", False) or ConfigUtil().load().get("is_stopped", False):
            return
        if getattr(self, "_source_switch_pending", False):
            return  # Deferred source setup will apply the latest local veto.
        if self._should_playback_start():
            for _monitor, window in self.windows.items():
                if self.mode == MODE_PLAYLIST and not getattr(window, "_queue", []):
                    continue  # No selected media on this monitor.
                if self.mode == MODE_STREAM and self._refresh_stream_if_needed(window):
                    continue
                window.play_fade(
                    target=self.volume,
                    fade_duration_sec=self.config[CONFIG_KEY_FADE_DURATION_SEC],
                    fade_interval=self.config[CONFIG_KEY_FADE_INTERVAL],
                )

    def _refresh_stream_if_needed(self, window):
        if getattr(window, "_stream_starting", False):
            return False
        expiry = getattr(window, "_stream_expiry", None)
        source = getattr(window, "_stream_source", None)
        if getattr(window, "_stream_cache_state", None) in {"saving", "cached"}:
            # Local input/loop/resume reuses the selected transfer. Never resolve
            # a different quality or launch a second upstream download here.
            return False
        pending = getattr(self, "_stream_refreshing", set())
        if source in pending:
            return True
        expired = expiry is not None and expiry <= time.time()
        failed = getattr(window, "_play_error", None) is not None
        if not (getattr(window, "_stream_restart", False) and source and (expired or failed)):
            return False
        targets = [
            (m, w) for m, w in self.windows.items() if getattr(w, "_stream_source", None) == source
        ]
        height = max(m.get_geometry().height for m, _ in targets)
        epoch = getattr(self, "_stream_refresh_epoch", 0)
        self._stream_refreshing = pending
        pending.add(source)

        def resolve():
            try:
                formats = get_formats(source, fresh=True)
                result = (
                    *select_stream_video(
                        formats, height, self.config.get(CONFIG_KEY_STREAM_QUALITY, "auto")
                    ),
                    get_best_audio(formats),
                )
            except Exception:  # noqa: BLE001 - report safely; retry only on a new Play
                result = None
            GLib.idle_add(self._finish_stream_refresh, epoch, source, targets, result)

        threading.Thread(target=resolve, daemon=True, name="stream-refresh").start()
        return True

    def _finish_stream_refresh(self, epoch, source, targets, result):
        if (
            epoch != getattr(self, "_stream_refresh_epoch", 0)
            or getattr(self, "_closing", False)
            or getattr(self, "_source_switch_pending", False)
            or self.mode != MODE_STREAM
        ):
            return False
        self._stream_refreshing.discard(source)
        if result is None:
            for _, window in targets:
                window._play_error = "error"
            logger.warning("[Stream] Resume resolution failed; explicit Play can retry")
            return False
        video, width, height, audio = result
        for monitor, window in targets:
            stamp = getattr(window, "_stream_resume_time", None)
            window.stop()
            media = window.media_new(video)
            media.add_option("input-repeat=65535")
            if not monitor.is_primary():
                media.add_option("no-audio")
            window.set_media(media)
            if monitor.is_primary() and audio != video:
                window.add_audio_track(audio)
            window._stream_dimensions = (width, height)
            window._stream_expiry = stream_expiry(video, audio)
            window._stream_resume_time = stamp
            window.centercrop(width, height)
        # A pause/STOP/source replacement while resolving must win. No worker
        # touches VLC, GTK or policy; all completion is serialized on GLib.
        if getattr(self, "_stream_resume_wanted", False):
            self.start_playback()
        return False

    def monitor_sync(self):
        primary_monitor = None
        for monitor, _window in self.windows.items():
            if monitor.is_primary():
                primary_monitor = monitor
                break
        if primary_monitor:
            primary_window = self.windows[primary_monitor]
            primary_pos = primary_window.get_position()
            primary_playing = primary_window.is_playing()
            for monitor, window in self.windows.items():
                if monitor == primary_monitor:
                    continue
                # `set_position()` requires the playback to be enabled before calling.
                window.play()
                window.set_position(primary_pos)
                if not primary_playing:
                    window.pause()

    @staticmethod
    def _static_cache_path(video_path):
        """Deterministic cache file for a video (stable across restarts)."""
        digest = hashlib.sha1(os.path.abspath(video_path).encode()).hexdigest()[:16]
        return os.path.join(CONFIG_DIR, f"static-{digest}.png")

    @property
    def playback_state(self):
        return "playing" if self._is_actually_playing() else "paused"

    @property
    def has_audio(self):
        """Whether the current media carries audio (playlist players have none)."""
        try:
            return any(w.has_audio() for w in self.windows.values())
        except Exception:  # noqa: BLE001 - status only
            return False

    def _static_run(self, *args, **kwargs):
        # Created on the main thread before scheduling a worker.
        return self._static_jobs.run(*args, **kwargs)

    def _prepare_static_jobs(self):
        from apricus.child_jobs import ChildJobs

        if not hasattr(self, "_static_jobs"):
            self._static_jobs = ChildJobs()

    def _static_probe(self, args, **kwargs):
        result = self._static_run(args, stdout=subprocess.PIPE, **kwargs)
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, args)
        return result.stdout

    @staticmethod
    def _static_selection(config=None):
        import json

        latest = config if config is not None else ConfigUtil().load()
        return json.dumps(
            {key: latest.get(key) for key in ("mode", "data_source", "playlist")},
            sort_keys=True,
        )

    def _publish_generated(self, temporary, cached, token, selection=None):
        # Commit the cache AND apply it on the main loop under the same epoch
        # check. A late worker cannot overwrite a newer frame's cache either.
        def commit():
            try:
                latest = ConfigUtil().load()
                if (
                    token == getattr(self, "_static_token", 0)
                    and not getattr(self, "_closing", False)
                    and self.config.get(CONFIG_KEY_STATIC_WALLPAPER, True)
                    and not latest.get("is_stopped", False)
                    and latest.get(CONFIG_KEY_STATIC_WALLPAPER, True)
                    and (selection is None or selection == self._static_selection(latest))
                ):
                    os.replace(temporary, cached)
                    self._apply_static_wallpaper(cached)
            except OSError as error:
                logger.debug("[StaticWallpaper] commit skipped: %s", error)
            finally:
                try:
                    os.remove(temporary)
                except FileNotFoundError:
                    pass
            return False

        GLib.idle_add(commit)

    def set_static_wallpaper(self, video=None):
        self._prepare_static_jobs()
        if not self.wallpaper.supports_static:
            return
        video = video or self.data_source["Default"]
        if getattr(self, "_static_in_flight", None) == video:
            # A generation for this exact video is already running (e.g. a
            # repeated toggle): don't stack another ffmpeg behind it.
            perf.mark("player: static generation already running")
            return
        cached = self._static_cache_path(video)
        if os.path.isfile(cached):
            # Instant path: show last frame immediately, no ffmpeg involved.
            perf.mark("player: static cache hit")
            self._apply_static_wallpaper(cached)
        else:
            perf.mark("player: static cache miss")
        # Refresh the frame in background unless fast login startup.
        if os.environ.get("APRICUS_FAST") == "1":
            perf.mark("player: static refresh skipped (fast mode)")
            return
        self._static_token = getattr(self, "_static_token", 0) + 1
        self._static_in_flight = video
        thread = threading.Thread(
            target=self._generate_static_wallpaper,
            args=(video, cached, self._static_token, self._static_selection()),
            daemon=True,
        )
        thread.start()

    @staticmethod
    def _static_ffmpeg_cmd(video, ss, tmp_path):
        # Force 8-bit output: 10-bit sources (e.g. yuv420p10le) otherwise
        # produce 16-bit PNGs that Mutter refuses as wallpaper (blue fallback).
        return [
            "ffmpeg",
            "-y",
            "-ss",
            ss,
            "-i",
            video,
            "-vframes",
            "1",
            "-pix_fmt",
            "rgb24",
            tmp_path,
        ]

    def _generate_static_wallpaper(self, video, cached, token, selection=None):
        _width, _height, duration = mediacache.probe_video(video, check_output=self._static_probe)
        if duration is None:
            duration = 0
        # Find the golden ratio
        ss = time.strftime("%H:%M:%S", time.gmtime(duration / 3.14))
        # Keep a proper image extension so ffmpeg infers the muxer.
        tmp_path = f"{cached}.{token}.tmp.png"
        try:
            ret = self._static_run(
                self._static_ffmpeg_cmd(video, ss, tmp_path),
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                timeout=60,
            )
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("[StaticWallpaper] ffmpeg timed out")
            self._release_static_in_flight(video, token)
            return
        if ret.returncode != 0 or not os.path.isfile(tmp_path):
            logger.warning("[StaticWallpaper] frame extraction failed")
            self._release_static_in_flight(video, token)
            return
        self._release_static_in_flight(video, token)
        self._publish_generated(tmp_path, cached, token, selection)

    def _release_static_in_flight(self, video, token):
        """Clear the generation guard, unless a newer request superseded it."""
        if (
            token == getattr(self, "_static_token", None)
            and getattr(self, "_static_in_flight", None) == video
        ):
            self._static_in_flight = None

    def _apply_static_wallpaper(self, static_wallpaper_path):
        latest = ConfigUtil().load()
        if (
            getattr(self, "_closing", False)
            or not self.config.get(CONFIG_KEY_STATIC_WALLPAPER, True)
            or latest.get("is_stopped", False)
            or not latest.get(CONFIG_KEY_STATIC_WALLPAPER, True)
        ):
            return False
        self._last_static_path = static_wallpaper_path
        self.wallpaper.apply_static(static_wallpaper_path)
        return False

    def _generate_stream_static(self, url, token=None, selection=None):
        """Pin a downloaded thumbnail as static for streams (background)."""
        if token is None:
            token = getattr(self, "_static_token", 0)
        from apricus.stream_thumbs import check_magic, decode_size
        from apricus.utils import public_http_url, valid_http_url
        from apricus.yt_utils import base_options

        if not valid_http_url(url):
            return
        if not public_http_url(url):
            logger.debug("[StaticWallpaper] refusing non-public URL")
            return
        try:
            from apricus.yt_utils import get_cached_meta, save_cached_meta

            meta = get_cached_meta(url)
            if meta is None:
                with yt_dlp.YoutubeDL(base_options(quiet=True)) as ydl:
                    meta = ydl.extract_info(url, download=False) or {}
                save_cached_meta(url, meta)
            thumb_url = meta.get("thumbnail")
            data = None
            if thumb_url and thumb_url.startswith("https://"):
                from apricus.utils import fetch_public

                data, _status, content_type, _reason = fetch_public(
                    thumb_url, timeout=15, max_bytes=2 * 1024 * 1024
                )
                if data is None or "image" not in content_type:
                    data = None
                elif not check_magic(data) or decode_size(data) is None:
                    data = None
            if data is None:
                # Direct video URLs have no thumbnail metadata: extract a
                # frame like local files do (8-bit forced by the helper).
                import re

                if not re.search(r"\.(mp4|webm|mov)(\?|#|$)", (url or "").lower()):
                    return
                data = self._extract_remote_frame(url)
                if data is None:
                    return
            cached = self._static_cache_path(url)
            fd, tmp_path = tempfile.mkstemp(suffix=".tmp.png", prefix=cached + ".")
            os.close(fd)
            loader = GdkPixbuf.PixbufLoader.new()
            loader.write_bytes(GLib.Bytes(data))
            loader.close()
            pixbuf = loader.get_pixbuf()
            if pixbuf is None:
                return
            try:
                pixbuf.savev(tmp_path, "png", [], [])
            except Exception:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
        except Exception as e:  # noqa: BLE001 - static stays as-is
            logger.debug(f"[StaticWallpaper] stream static failed: {e}")
            return
        self._publish_generated(tmp_path, cached, token, selection)

    def _extract_remote_frame(self, url):
        """Single 8-bit frame from a direct video URL, or None."""
        from apricus.utils import public_http_url, valid_http_url

        if not valid_http_url(url):
            return None
        if not public_http_url(url):
            return None
        fd, tmp = tempfile.mkstemp(suffix=".png", prefix="apricus-static-")
        os.close(fd)
        try:
            ret = self._static_run(
                VideoPlayer._static_ffmpeg_cmd(url, "00:00:03", tmp),
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                timeout=60,
            )
            if ret.returncode != 0 or not os.path.isfile(tmp):
                return None
            with open(tmp, "rb") as f:
                return f.read()
        except (subprocess.TimeoutExpired, OSError) as e:
            logger.debug(f"[StaticWallpaper] remote frame failed: {e}")
            return None
        finally:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    def preview_static(self, video_path, dbus_context=None):
        """Apply the cached static frame for an upcoming video, if present.

        Called by the server *before* the current player quits, so a video
        switch shows the new frame instead of the previous one. Cache misses
        are ignored: the new player refreshes in background as usual.
        For stream URLs the thumbnail is fetched in background instead.
        """
        if not self.wallpaper.supports_static or not video_path:
            return False
        _authorize("player.preview_static", dbus_context)
        self._prepare_static_jobs()
        self._static_token = getattr(self, "_static_token", 0) + 1
        cached = self._static_cache_path(video_path)
        if os.path.isfile(cached):
            self._apply_static_wallpaper(cached)
            perf.mark("player: static preview applied")
            return True
        if video_path.startswith(("http://", "https://")):
            threading.Thread(
                target=self._generate_stream_static,
                args=(video_path, self._static_token, self._static_selection()),
                daemon=True,
            ).start()
        return False

    def refresh_static(self, dbus_context=None):
        """Generate and apply the static frame for the current content.

        Invoked when the user enables the static-wallpaper flag mid-playback,
        so the frame applies without re-applying the video or restarting the
        player. Generation runs in the usual background thread (a repeated
        call for the same video while one is running is ignored); playback
        itself is untouched — only the final wallpaper.apply_static runs on
        the main loop. Returns True when a generation was started or a
        cached frame applied synchronously.
        """
        _authorize("player.refresh_static", dbus_context)
        self._prepare_static_jobs()
        if not self.wallpaper.supports_static:
            return False
        if self.mode == MODE_STREAM:
            source = (self.data_source or {}).get("Default", "")
            if not source:
                return False
            if source.startswith(("http://", "https://")):
                cached = self._static_cache_path(source)
                if os.path.isfile(cached):
                    self._apply_static_wallpaper(cached)
                    return True
                threading.Thread(
                    target=self._generate_stream_static,
                    args=(source, getattr(self, "_static_token", 0), self._static_selection()),
                    daemon=True,
                ).start()
                return True
            self.set_static_wallpaper(source)
            return True
        if self.mode == MODE_PLAYLIST:
            first = self._first_queued_video()
            if not first:
                return False
            self.set_static_wallpaper(first)
            return True
        if self.mode == MODE_VIDEO:
            self.set_static_wallpaper()
            return True
        return False

    def _live_cache_paths(self):
        # Static caches for the currently configured videos (instant
        # wallpaper on next login). Legacy random-named caches match
        # nothing and go. The currently applied static is always kept so
        # pruning can never pull the wallpaper from under a live desktop.
        keep = set()
        current = getattr(self, "_last_static_path", None)
        if current:
            keep.add(os.path.abspath(current))
        try:
            for video in self.data_source.values():
                if video:
                    keep.add(os.path.abspath(self._static_cache_path(video)))
        except AttributeError:
            pass
        return keep

    def reload_config(self, dbus_context=None):
        _authorize("player.reload_config", dbus_context)
        self._static_token = getattr(self, "_static_token", 0) + 1
        self._static_in_flight = None
        self._prepare_static_jobs()
        self.config = ConfigUtil().load()

    def quit_player(self, restore_wallpaper=True, dbus_context=None):
        _authorize("player.quit", dbus_context)
        self._closing = True
        self._static_token = getattr(self, "_static_token", 0) + 1
        if hasattr(self, "_static_jobs"):
            self._static_jobs.close()
        # NOTE: we intentionally do NOT restore the pre-Apricus wallpaper:
        # the last static frame stays as the desktop background across
        # logins, so re-entering the session never shows a bare default.
        if not ConfigUtil().load().get("is_stopped", False):
            self.wallpaper.prune_cache(self._live_cache_paths())

        # Cleanup all windows
        for _monitor, window in self.windows.items():
            if window:
                window.cleanup()

        super().quit_player()


def main(ready=None, initially_paused=False):
    # Dump Python tracebacks on C-level crashes (segfaults in VLC/Gtk).
    # Invaluable for diagnosing silent player deaths; always on, negligible cost.
    import faulthandler
    import os

    faulthandler.enable()
    setup_logging()
    logger.info(f"[Player] pid={os.getpid()}")
    app = VideoPlayer()
    # Bootstrap actuator command from the server, not a second policy decision.
    # Set before activation/source setup so its autoplay path respects PAUSE.
    app.is_paused_by_user = initially_paused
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
