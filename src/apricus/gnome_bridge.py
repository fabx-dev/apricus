# Copyright (C) 2026 fabx-dev
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded Shell → GUI status channel; deliberately not a player control API.

Ownership authenticates the current Shell connection, not an extension or a
binary cryptographically. Other code within Shell shares that identity.
"""

import json
import logging
import os
import secrets
import time

NAME = "io.github.fabxdev.Apricus.GnomeBridge"
PATH = "/io/github/fabxdev/Apricus/GnomeBridge"
INTERFACE = NAME + "1"
SHELL_NAME = "org.gnome.Shell"
# The extension runs inside gnome-shell, so it shares the Shell's unique bus
# connection. A Flatpak cannot see org.gnome.Shell (that would need broad
# talk access), but it may talk to the extension's own name.
EXTENSION_NAME = "org.gnome.Shell.Extensions.ApricusIntegration"
LEASE_SECONDS = 90
RENEW_SECONDS = 30
logger = logging.getLogger(__name__)


def boot_time():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class Registration:
    """Pure state machine. Clock includes suspend; client timestamps are ignored."""

    def __init__(self, changed=lambda: None, clock=boot_time, monotonic=time.monotonic):
        self.changed = changed
        self.clock = clock
        self.monotonic = monotonic
        self.offset = clock() - monotonic()
        self.seen = False
        self.generation = ""
        self.sender = None
        self.sequence = 0
        self.deadline = 0
        self.state = "unknown"
        self.snapshot = {}
        self.reason = "not_registered"

    def invalidate(self, reason):
        self.generation = ""
        self.sender = None
        self.deadline = 0
        self.snapshot = {}
        self.state = "unknown"
        self.reason = reason
        self.changed()

    def check(self):
        offset = self.clock() - self.monotonic()
        if abs(offset - self.offset) > 2:
            self.offset = offset
            self.invalidate("resume")
        elif self.deadline and self.clock() >= self.deadline:
            self.invalidate("lease_expired")

    @staticmethod
    def validate_snapshot(loaded, operational, adopted):
        if type(loaded) is not bool or type(operational) is not bool:
            raise ValueError("invalid flags")
        if type(adopted) is not int or not 0 <= adopted <= 4096:
            raise ValueError("invalid adopted count")
        if not loaded:
            raise ValueError("inconsistent snapshot")
        return {"loaded": loaded, "operational": operational, "adopted": adopted}

    def register(self, sender, version, sequence, loaded, operational, adopted):
        if version != 1 or sequence != 1:
            raise ValueError("unsupported version or initial sequence")
        snapshot = self.validate_snapshot(loaded, operational, adopted)
        self.check()
        self.seen = True
        self.sender = sender
        self.generation = secrets.token_hex(16)
        self.sequence = sequence
        self.snapshot = snapshot
        self.state = "active" if operational else "loaded"
        self.reason = "registered"
        self.deadline = self.clock() + LEASE_SECONDS
        self.changed()
        return self.generation

    def update(self, sender, generation, sequence, loaded, operational, adopted):
        snapshot = self.validate_snapshot(loaded, operational, adopted)
        self._match(sender, generation, sequence)
        self.sequence = sequence
        self.snapshot = snapshot
        self.state = "active" if operational else "loaded"
        self.reason = "updated"
        self.deadline = self.clock() + LEASE_SECONDS
        self.changed()

    def unregister(self, sender, generation, sequence):
        self._match(sender, generation, sequence)
        self.sequence = sequence
        self.snapshot = {"loaded": False, "operational": False, "adopted": 0}
        self.generation = ""
        self.sender = None
        self.state = "disabled"
        self.reason = "unregistered"
        # Explicit disable is also bounded; it is not a perpetual assertion.
        self.deadline = self.clock() + LEASE_SECONDS
        self.changed()

    def _match(self, sender, generation, sequence):
        self.check()
        if not self.generation or self.sender != sender or generation != self.generation:
            raise ValueError("registration expired or replaced")
        if not self.sequence < sequence <= 0xFFFFFFFF:
            raise ValueError("duplicate or out-of-order sequence")

    def status(self):
        self.check()
        if not self.seen:
            return None
        return self.state, {
            "bridge": True,
            **self.snapshot,
            "reason": self.reason,
            "lease_seconds": LEASE_SECONDS,
        }


class WindowRegistration:
    """Window-state frames carried by the status bridge channel.

    Same trust model as Registration (sender == current Shell owner,
    credential-checked per call), but independent generation/sequence/lease:
    status snapshots and window frames evolve on different cadences.
    Payload is aggregate truth only (two booleans + sequence), never window
    identities. Frames are absolute, so a new generation simply rebaselines.
    """

    def __init__(self, changed=lambda: None, clock=boot_time, monotonic=time.monotonic):
        self.changed = changed
        self.clock = clock
        self.monotonic = monotonic
        self.offset = clock() - monotonic()
        self.seen = False
        self.generation = ""
        self.sender = None
        self.sequence = 0
        self.fullscreen = False
        self.maximized = False
        self.deadline = 0
        self.reason = "not_registered"
        # Last lapsed generation: a fresh authenticated frame after quiet
        # is proof of life, so frame() can rebaseline without a
        # reject→vanish→re-register round trip (which would freeze policy
        # for seconds on the next event after >90 s of silence).
        self._expired = None

    def invalidate(self, reason):
        self.generation = ""
        self.sender = None
        self.sequence = 0
        self.fullscreen = False
        self.maximized = False
        self.deadline = 0
        self.reason = reason
        self.changed()

    def check(self):
        offset = self.clock() - self.monotonic()
        if abs(offset - self.offset) > 2:
            self.offset = offset
            self._expired = None
            self.invalidate("resume")
        elif self.deadline and self.clock() >= self.deadline:
            if self.generation:
                self._expired = (self.sender, self.generation, self.sequence)
            self.invalidate("lease_expired")

    @staticmethod
    def validate_frame(fullscreen, maximized):
        if type(fullscreen) is not bool or type(maximized) is not bool:
            raise ValueError("invalid window frame flags")
        return {"fullscreen": fullscreen, "maximized": maximized}

    def register(self, sender, version, sequence, fullscreen, maximized):
        if version != 1 or sequence < 1:
            raise ValueError("unsupported version or initial sequence")
        frame = self.validate_frame(fullscreen, maximized)
        self.check()
        self.seen = True
        self.sender = sender
        self.generation = secrets.token_hex(16)
        self._expired = None
        self.sequence = sequence
        self.fullscreen = frame["fullscreen"]
        self.maximized = frame["maximized"]
        self.deadline = self.clock() + LEASE_SECONDS
        self.reason = "registered"
        self.changed()
        return self.generation

    def frame(self, sender, generation, sequence, fullscreen, maximized):
        frame = self.validate_frame(fullscreen, maximized)
        try:
            self._match(sender, generation, sequence)
        except ValueError:
            if not self._recover(sender, generation, sequence):
                raise
        self.sequence = sequence
        self.fullscreen = frame["fullscreen"]
        self.maximized = frame["maximized"]
        self.deadline = self.clock() + LEASE_SECONDS
        self.reason = "updated"
        self.changed()

    def _recover(self, sender, generation, sequence):
        """Rebaseline after a quiet-period lease lapse without rejecting.

        A fresh, owner-verified frame carrying the just-lapsed generation
        with a newer sequence is proof of life: re-arm the same generation
        instead of forcing a reject→vanish→re-register round trip (which
        would freeze policy for seconds on the first event after silence).
        Anything else (unknown generation, stale sequence, explicit
        unregister, suspend/resume) still fails closed.
        """
        if self._expired is None:
            return False
        old_sender, old_generation, old_seq = self._expired
        if sender != old_sender or generation != old_generation:
            return False
        if not old_seq < sequence <= 0xFFFFFFFF:
            return False
        self.sender = sender
        self.generation = generation
        self._expired = None
        self.reason = "re-registered"
        return True

    def unregister(self, sender, generation, sequence):
        self._match(sender, generation, sequence)
        self._expired = None
        self.invalidate("unregistered")
        # Explicit disable is bounded like the status channel: it is not a
        # perpetual assertion, only the end of this generation.
        self.deadline = self.clock() + LEASE_SECONDS

    def _match(self, sender, generation, sequence):
        self.check()
        if not self.generation or self.sender != sender or generation != self.generation:
            raise ValueError("registration expired or replaced")
        if not self.sequence < sequence <= 0xFFFFFFFF:
            raise ValueError("duplicate or out-of-order sequence")

    def current(self):
        self.check()
        if not self.seen or not self.generation:
            return None
        return {
            "generation": self.generation,
            "sequence": self.sequence,
            "fullscreen": self.fullscreen,
            "maximized": self.maximized,
        }


XML = f"""<node><interface name="{INTERFACE}">
 <method name="Register">
  <arg type="u" direction="in" name="version"/>
  <arg type="u" direction="in" name="sequence"/>
  <arg type="b" direction="in" name="loaded"/>
  <arg type="b" direction="in" name="operational"/>
  <arg type="u" direction="in" name="adopted"/>
  <arg type="s" direction="out" name="generation"/>
  <arg type="u" direction="out" name="lease"/>
  <arg type="u" direction="out" name="renew"/>
 </method>
 <method name="Update">
  <arg type="s" direction="in" name="generation"/>
  <arg type="u" direction="in" name="sequence"/>
  <arg type="b" direction="in" name="loaded"/>
  <arg type="b" direction="in" name="operational"/>
  <arg type="u" direction="in" name="adopted"/>
 </method>
 <method name="Unregister">
  <arg type="s" direction="in" name="generation"/>
  <arg type="u" direction="in" name="sequence"/>
 </method>
 <method name="WindowRegister">
  <arg type="u" direction="in" name="version"/>
  <arg type="u" direction="in" name="sequence"/>
  <arg type="b" direction="in" name="fullscreen"/>
  <arg type="b" direction="in" name="maximized"/>
  <arg type="s" direction="out" name="generation"/>
  <arg type="u" direction="out" name="lease"/>
  <arg type="u" direction="out" name="renew"/>
 </method>
 <method name="WindowState">
  <arg type="s" direction="in" name="generation"/>
  <arg type="u" direction="in" name="sequence"/>
  <arg type="b" direction="in" name="fullscreen"/>
  <arg type="b" direction="in" name="maximized"/>
 </method>
 <method name="WindowUnregister">
  <arg type="s" direction="in" name="generation"/>
  <arg type="u" direction="in" name="sequence"/>
 </method>
 <method name="InteractionOpen"><arg type="s" direction="out" name="generation"/></method>
 <method name="InteractionWatch">
  <arg type="s" direction="in" name="generation"/>
  <arg type="u" direction="in" name="revision"/>
  <arg type="u" direction="out" name="revision"/>
  <arg type="s" direction="out" name="request"/>
 </method>
 <method name="InteractionAck">
  <arg type="s" direction="in" name="generation"/>
  <arg type="s" direction="in" name="token"/>
  <arg type="s" direction="in" name="phase"/>
  <arg type="b" direction="in" name="ok"/>
  <arg type="b" direction="out" name="accepted"/>
 </method>
 <method name="InteractionClose"><arg type="s" direction="in" name="generation"/></method>
 <method name="PanelStatus"><arg type="s" direction="out" name="status"/></method>
 <method name="PanelCommand">
  <arg type="s" direction="in" name="command"/>
  <arg type="i" direction="in" name="value"/>
  <arg type="b" direction="out" name="accepted"/>
 </method>
</interface></node>"""


class Bridge:
    sandboxed = False
    trusted_name = SHELL_NAME

    def __init__(self, changed, on_window_frame=None, on_window_lost=None):
        from gi.repository import Gio, GLib

        self.Gio, self.GLib = Gio, GLib
        from apricus.utils import is_flatpak

        # Whose unique connection every caller must match, and whether its
        # credentials can be queried (the Flatpak bus proxy hides them).
        self.sandboxed = is_flatpak()
        self.trusted_name = EXTENSION_NAME if self.sandboxed else SHELL_NAME
        self.registration = Registration(changed)
        self.window_registration = WindowRegistration(lambda: self._window_changed())
        self._on_window_frame = on_window_frame
        self._on_window_lost = on_window_lost
        self._window_notified = None
        self.bus = None
        self.object_id = 0
        self.subscription = 0
        self.pending = 0
        self.senders = set()
        self.epoch = 0
        self.closed = False
        self.closed_id = 0
        from apricus.interaction import InteractionMailbox

        self.interaction_mailbox = InteractionMailbox()
        self.interaction = None
        self.interaction_generation = ""
        self.panel = None
        self.node = Gio.DBusNodeInfo.new_for_xml(XML)
        self.name_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            NAME,
            Gio.BusNameOwnerFlags.DO_NOT_QUEUE,
            self._bus_acquired,
            lambda *_: logger.info("[GnomeBridge] listening %s", NAME),
            lambda *_: self._invalidate("service_unavailable"),
        )
        # Local lease/suspend clock watchdog, no D-Bus polling. Expiry is
        # checked on every read/message too; worst timer lateness ~1 second.
        self.timer = GLib.timeout_add_seconds(1, self._tick)

    def _tick(self):
        self.registration.check()
        return True

    def _window_changed(self):
        current = self.window_registration.current()
        if current is None:
            notified, self._window_notified = self._window_notified, None
            if notified is not None and self._on_window_lost is not None:
                try:
                    self._on_window_lost(notified)
                except Exception:  # noqa: BLE001 - listener failure must not break the bridge
                    logger.debug("[GnomeBridge] window-lost listener failed")
            return
        self._window_notified = current["generation"]
        if self._on_window_frame is not None:
            try:
                self._on_window_frame(
                    current["fullscreen"],
                    current["maximized"],
                    current["sequence"],
                    current["generation"],
                )
            except Exception:  # noqa: BLE001 - listener failure must not break the bridge
                logger.debug("[GnomeBridge] window-frame listener failed")

    def window_push_active(self):
        """True while a live window-push generation exists."""
        return self.window_registration.current() is not None

    def _invalidate(self, reason):
        self.epoch += 1
        self.registration.invalidate(reason)
        self.window_registration.invalidate(reason)
        self.interaction_mailbox.close()
        self.interaction_generation = ""
        if self.interaction is not None:
            self.interaction.integration(False)

    def _bus_acquired(self, bus, _name):
        self.bus = bus
        self.closed_id = bus.connect("closed", lambda *_: self._invalidate("bus_closed"))
        self.subscription = bus.signal_subscribe(
            "org.freedesktop.DBus",
            "org.freedesktop.DBus",
            "NameOwnerChanged",
            "/org/freedesktop/DBus",
            self.trusted_name,
            self.Gio.DBusSignalFlags.NONE,
            lambda *_: self._invalidate("shell_owner_changed"),
        )
        self.object_id = bus.register_object(PATH, self.node.interfaces[0], self._call, None, None)

    def _query(self, method, argument, callback):
        self.bus.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            method,
            self.GLib.Variant("(s)", (argument,)),
            None,
            self.Gio.DBusCallFlags.NONE,
            2000,
            None,
            callback,
        )

    def _call(self, bus, sender, _path, _interface, method, parameters, invocation):
        # Small typed API; no strings except the fixed-size opaque generation.
        # The re-entrancy key is (sender, method): the status and window-push
        # channels share one sender over async D-Bus, so scoping by sender
        # alone would falsely reject a legitimate concurrent frame.
        args = parameters.unpack()
        key = (sender, method)
        if (
            self.closed
            or self.pending >= 8
            or key in self.senders
            or any(isinstance(arg, str) and len(arg) > 32 for arg in args)
        ):
            invocation.return_dbus_error(INTERFACE + ".Rejected", "busy or invalid request")
            return
        self.pending += 1
        self.senders.add(key)
        epoch = self.epoch
        suspend_offset = boot_time() - time.monotonic()
        finished = False

        def finish(error=None):
            nonlocal finished
            if finished:
                return
            finished = True
            self.pending -= 1
            self.senders.discard(key)
            if error:
                invocation.return_dbus_error(INTERFACE + ".Rejected", str(error))

        def apply(bus, result):
            try:
                owner = bus.call_finish(result).unpack()[0]
                if abs(boot_time() - time.monotonic() - suspend_offset) > 2:
                    self._invalidate("resume")
                    raise ValueError("request crossed suspend; re-register")
                if self.closed or epoch != self.epoch or owner != sender:
                    raise ValueError("ownership changed")
                state = self.registration
                if method == "Register":
                    generation = state.register(sender, *args)
                    reply = self.GLib.Variant("(suu)", (generation, LEASE_SECONDS, RENEW_SECONDS))
                elif method == "Update":
                    state.update(sender, *args)
                    reply = self.GLib.Variant("()", ())
                elif method == "Unregister":
                    state.unregister(sender, *args)
                    reply = self.GLib.Variant("()", ())
                elif method in ("WindowRegister", "WindowState", "WindowUnregister"):
                    reply = self._window_call(sender, method, args)
                elif method == "InteractionOpen":
                    if self.interaction is None:
                        raise ValueError("interaction unavailable")
                    self.interaction_mailbox.close()
                    self.interaction.integration(False)
                    self.interaction_generation = secrets.token_hex(16)
                    reply = self.GLib.Variant("(s)", (self.interaction_generation,))
                elif method == "InteractionWatch":
                    if (
                        self.interaction is None
                        or not args[0]
                        or args[0] != self.interaction_generation
                    ):
                        raise ValueError("expired interaction channel")
                    self.interaction.integration(True)
                    finish()  # The single held read is outside authentication/reentrancy slots.
                    self.interaction_mailbox.watch(
                        args[1],
                        lambda revision, request: invocation.return_value(
                            self.GLib.Variant("(us)", (revision, json.dumps(request)))
                        ),
                        lambda reason: invocation.return_dbus_error(INTERFACE + ".Closed", reason),
                    )
                    return
                elif method == "InteractionAck":
                    accepted = (
                        self.interaction is not None
                        and bool(args[0])
                        and args[0] == self.interaction_generation
                        and self.interaction.acknowledge(*args[1:])
                    )
                    reply = self.GLib.Variant("(b)", (accepted,))
                elif method == "InteractionClose":
                    if not args[0] or args[0] != self.interaction_generation:
                        raise ValueError("expired interaction channel")
                    self.interaction_mailbox.close()
                    self.interaction_generation = ""
                    if self.interaction is not None:
                        self.interaction.integration(False)
                    reply = self.GLib.Variant("()", ())
                elif method in ("PanelStatus", "PanelCommand"):
                    panel = getattr(self, "panel", None)
                    if panel is None:
                        raise ValueError("panel unavailable")
                    if method == "PanelStatus":
                        reply = self.GLib.Variant("(s)", (panel.status(),))
                    else:
                        reply = self.GLib.Variant("(b)", (bool(panel.command(*args)),))
                else:
                    raise ValueError("unknown method")
                logger.debug("[GnomeBridge] accepted %s sender=%s", method, sender)
                invocation.return_value(reply)
                finish()
            except Exception as error:
                finish(error)

        def credentials(bus, result):
            try:
                data = bus.call_finish(result).unpack()[0]
                uid, pid = data.get("UnixUserID"), data.get("ProcessID")
                if uid != os.getuid() or not isinstance(pid, int) or pid <= 0:
                    raise ValueError("unverifiable Shell credentials")
                logger.debug("[GnomeBridge] sender=%s uid=%s pid=%s", sender, uid, pid)
                self._query("GetNameOwner", self.trusted_name, apply)
            except Exception as error:
                finish(error)

        def owner_checked(bus, result):
            try:
                owner = bus.call_finish(result).unpack()[0]
                if owner != sender or self.closed or epoch != self.epoch:
                    raise ValueError(f"sender is not current {self.trusted_name} owner")
                if self.sandboxed:
                    # The session bus is per user and the proxy hides credentials.
                    self._query("GetNameOwner", self.trusted_name, apply)
                    return
                # sender == owner: credentials belong to precisely that unique
                # connection, not a PID/UUID supplied by the client.
                self._query("GetConnectionCredentials", sender, credentials)
            except Exception as error:
                finish(error)

        try:
            self._query("GetNameOwner", self.trusted_name, owner_checked)
        except Exception as error:
            finish(error)

    def _window_call(self, sender, method, args):
        state = self.window_registration
        if method == "WindowRegister":
            generation = state.register(sender, *args)
            return self.GLib.Variant("(suu)", (generation, LEASE_SECONDS, RENEW_SECONDS))
        if method == "WindowState":
            state.frame(sender, *args)
            return self.GLib.Variant("()", ())
        state.unregister(sender, *args)
        return self.GLib.Variant("()", ())

    def stop(self):
        self.closed = True
        self._invalidate("stopped")
        if self.timer:
            self.GLib.source_remove(self.timer)
            self.timer = 0
        if self.bus:
            if self.subscription:
                self.bus.signal_unsubscribe(self.subscription)
            if self.object_id:
                self.bus.unregister_object(self.object_id)
            if self.closed_id:
                self.bus.disconnect(self.closed_id)
        self.Gio.bus_unown_name(self.name_id)

    def set_interaction(self, interaction):
        self.interaction = interaction

    def set_panel(self, panel):
        """Panel access for the Shell panel; every call is Shell-authenticated."""
        self.panel = panel

    def publish_interaction(self, request):
        self.interaction_mailbox.update(request)


_bridge = None


def start(changed, on_window_frame=None, on_window_lost=None):
    """Server-owned on GNOME Wayland (Flatpak holds --own-name for the bridge)."""
    global _bridge
    from apricus.utils import is_gnome, is_wayland

    if _bridge is None and is_gnome() and is_wayland():
        try:
            _bridge = Bridge(changed, on_window_frame, on_window_lost)
        except Exception:
            logger.exception("[GnomeBridge] unavailable; host receipt fallback")
    return _bridge


def status():
    return _bridge.registration.status() if _bridge else None


def stop():
    global _bridge
    if _bridge:
        _bridge.stop()
        _bridge = None
