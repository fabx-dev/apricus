"""Private-bus integration: production GnomeBridge, real PanelStatus, GJS proxy.

Run only with: dbus-run-session -- .venv/bin/python tests/dbus/panel-bridge.py
No display, renderer, media or user configuration is touched.
"""

import os
import subprocess
import sys
from pathlib import Path

from gi.repository import GLib

from apricus.gnome_bridge import Bridge
from apricus.panel_status import BridgePanel, PanelStatus
from apricus.policy import PlaybackPolicyEngine
from apricus.server import ApricusServer

assert os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "Private bus required"
repo = Path(__file__).resolve().parents[2]
server = ApricusServer.__new__(ApricusServer)
server.policy = PlaybackPolicyEngine()
server.config = {"mode": "MODE_VIDEO"}
server._sync_policy_persist = lambda **_kwargs: None
server._apply_policy_output = lambda _output, **_kwargs: None
server._panel_status = PanelStatus(server, None, lambda _revision: None)
server._panel_status.observed = "playing"
server._panel_status._publish()
bridge = Bridge(lambda: None)
bridge.set_panel(BridgePanel(server))
loop = GLib.MainLoop()
child = subprocess.Popen(["gjs", "-m", str(repo / "tests/gjs/panel-bridge.js")], cwd=repo)
timed_out = False


def deadline():
    global timed_out
    timed_out = True
    child.kill()
    loop.quit()
    return False


def completed():
    server._panel_status._publish()
    if child.poll() is not None:
        loop.quit()
        return False
    return True


timeout_id = GLib.timeout_add_seconds(12, deadline)
tick = GLib.timeout_add(50, completed)
loop.run()
if not timed_out:
    GLib.source_remove(timeout_id)
else:
    GLib.source_remove(tick)
child.wait(timeout=5)
bridge.stop()
server._panel_status.close()
assert not timed_out, "GJS bridge roundtrip timed out"
sys.exit(child.returncode)
