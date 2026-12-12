"""Private-bus integration: production server transport and async GJS proxy.

Run only with: dbus-run-session -- .venv/bin/python tests/dbus/m5-panel.py
No server initialization, display, media or user configuration is touched.
"""

import os
import subprocess
import sys
from pathlib import Path

from gi.repository import GLib
from pydbus import SessionBus

from apricus.commons import DBUS_NAME_SERVER
from apricus.panel_status import PanelStatus
from apricus.policy import PlaybackPolicyEngine
from apricus.server import ApricusServer, _DBusServer

assert os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "Private bus required"
repo = Path(__file__).resolve().parents[2]
server = ApricusServer.__new__(ApricusServer)
server.policy = PlaybackPolicyEngine()
server.config = {"mode": "MODE_VIDEO"}
server._sync_policy_persist = lambda **_kwargs: None
server._apply_policy_output = lambda _output, **_kwargs: None
view = _DBusServer(server)
bus = SessionBus()
publication = bus.publish(DBUS_NAME_SERVER, view)
server._panel_status = PanelStatus(server, None, view.PanelStatusChanged)
# Simulated renderer, never instantiate VLC. Production status distinguishes
# this observation from policy intent; the real transport and XML are retained.
server._panel_status.observed = "playing"
server._panel_status._publish()
loop = GLib.MainLoop()
child = subprocess.Popen(
    ["gjs", "-m", str(repo / "tests/gjs/panel-roundtrip.js")],
    cwd=repo,
)
timed_out = False


def deadline():
    global timed_out
    timed_out = True
    child.kill()
    loop.quit()
    return False


def completed():
    # Publish read-only changes even without a renderer/bus connection.
    server._panel_status._publish()
    if child.poll() is not None:
        loop.quit()
        return False
    return True


timeout_id = GLib.timeout_add_seconds(10, deadline)
tick = GLib.timeout_add(50, completed)
loop.run()
if not timed_out:
    GLib.source_remove(timeout_id)
else:
    GLib.source_remove(tick)
child.wait(timeout=5)
server._panel_status.close()
publication.unpublish()
assert not timed_out, "GJS roundtrip timed out"
sys.exit(child.returncode)
