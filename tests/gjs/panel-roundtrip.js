// Invoked only by tests/dbus/m5-panel.py on its private bus.
import GLib from 'gi://GLib';
import {ServerProxy} from '../../gnome-extension/apricus-integration@fabx-dev/serverProxy.js';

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
        // The fake renderer remains playing; only intent has changed.
        if (client.status.desired !== 'paused' || client.status.state !== 'playing')
            failure = 'Intent/observation contract';
        stage = 2;
        client.command('start_playback');
    } else if (stage === 2 && !client.status.manual_pause) {
        stage = 3;
        loop.quit();
    }
});
loop.run();
proxy.destroy();
if (failure || stage !== 3)
    throw new Error(failure ?? 'Roundtrip did not complete');
print('Private bus production proxy / server status / commands: PASS');
