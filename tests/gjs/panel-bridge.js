// Invoked only by tests/dbus/panel-bridge.py on its private bus.
// Plays the Shell: owns org.gnome.Shell, then drives the production ServerProxy
// through the Snap bridge (the direct server name is deliberately absent).
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {ServerProxy} from '../../gnome-extension/apricus-integration@fabx-dev/serverProxy.js';

Gio.DBus.session.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus',
    'org.freedesktop.DBus', 'RequestName', new GLib.Variant('(su)', ['org.gnome.Shell', 4]),
    null, Gio.DBusCallFlags.NONE, 3000, null);

const loop = new GLib.MainLoop(null, false);
let stage = 0;
let failure = null;
const proxy = new ServerProxy(client => {
    if (!client.status || client.pending)
        return;
    if (client.problem) {
        failure = client.problem;
        loop.quit();
        return;
    }
    if (stage === 0) {
        stage = 1;
        client.setObserving(true);
        client.command('pause_playback');
    } else if (stage === 1 && client.status.manual_pause) {
        if (client.status.desired !== 'paused' || client.status.state !== 'playing')
            failure = 'Intent/observation contract';
        stage = 2;
        client.command('start_playback');
    } else if (stage === 2 && !client.status.manual_pause) {
        stage = 3;
        loop.quit();
    }
});
GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 8, () => {
    failure = failure ?? 'Timed out';
    loop.quit();
    return GLib.SOURCE_REMOVE;
});
loop.run();
const transport = proxy._transport;
const kind = transport._kind;
proxy.destroy();
if (failure || stage !== 3)
    throw new Error(failure ?? 'Bridge roundtrip did not complete');
if (kind !== 'bridge')
    throw new Error(`Expected the Snap bridge transport, got ${kind}`);
print('Snap bridge production proxy / server status / commands: PASS');
