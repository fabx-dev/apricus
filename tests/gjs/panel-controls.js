// No compositor, desktop mutation or real bus names.
import {ServerProxy} from '../../gnome-extension/apricus-integration@fabx-dev/serverProxy.js';
import {menuModel} from '../../gnome-extension/apricus-integration@fabx-dev/panelModel.js';

function assert(value, message) {
    if (!value)
        throw new Error(message);
}
const base = {version: 1, revision: 1, desired: 'playing', state: 'playing',
    reasons: [], manual_pause: false, manual_stop: false, has_source: true, error: false};
assert(menuModel(base).method === 'pause_playback', 'Playing maps to pause');
assert(menuModel({...base, manual_pause: true, desired: 'paused', state: 'paused'}).method ===
    'start_playback', 'Manual pause maps to start');
assert(menuModel({...base, manual_stop: true, desired: 'stopped', state: 'stopped'}).method ===
    'resume_playback', 'Stop maps to explicit resume');
assert(menuModel({...base, reasons: ['fullscreen'], desired: 'paused', state: 'paused'}).method ===
    null, 'Automatic pause cannot be overridden');
assert(menuModel({...base, manual_pause: true, reasons: ['fullscreen'], desired: 'paused'}).method ===
    'start_playback', 'Manual latch may be cleared without clearing automatic reason');
assert(!menuModel({...base, has_source: false}).stop, 'No source cannot stop');
assert(!menuModel(base, true).method, 'Pending prevents repeat commands');
assert(menuModel({...base, state: 'paused'}).transitioning, 'Observed state is distinct');

const transport = {
    requests: [], events: [], canceled: 0, unsubscribed: 0,
    watch(callback) { this.owner = callback; return () => this.events.push('unwatch'); },
    subscribe(_owner, callback) {
        this.invalidated = callback;
        this.events.push('subscribe');
        return () => this.unsubscribed++;
    },
    cancel() { this.canceled++; },
    call(owner, method, callback) {
        this.events.push(method);
        this.requests.push({owner, method, callback});
    },
};
let paints = 0;
const proxy = new ServerProxy(() => paints++, transport);
transport.owner(':1.10');
assert(transport.events[0] === 'subscribe', 'Subscribe before snapshot');
const first = transport.requests.shift();
proxy.setObserving(true);
const second = transport.requests.shift();
second.callback(JSON.stringify({...base, revision: 2}), null);
first.callback(JSON.stringify(base), null);
assert(proxy.status.revision === 2, 'Ignore old read completion');
proxy.setObserving(false);
transport.invalidated();
assert(!transport.requests.length, 'Closed menu does not renew observation from signals');
proxy.setObserving(true);
transport.requests.shift().callback(JSON.stringify({...base, revision: 2}), null);
proxy.command('pause_playback');
assert(proxy.pending, 'Pending command');
proxy.command('stop_playback');
assert(transport.requests.length === 1, 'No repeated clicks');
const oldCommand = transport.requests.shift();
transport.owner(':1.11');
oldCommand.callback(null, null);
assert(proxy.status === null && !proxy.pending, 'Old owner cannot complete command');
const current = transport.requests.shift();
current.callback(JSON.stringify(base), null);
proxy.command('stop_playback');
transport.requests.shift().callback(null, new Error('timeout'));
assert(!proxy.pending && proxy.problem === 'command', 'Timeout restores menu with error');
proxy.refresh();
transport.requests.shift().callback('invalid-json', null);
assert(proxy.status === null && proxy.problem === 'status', 'Incompatible status disables controls');
transport.owner(null);
assert(!proxy.available && proxy.status === null, 'Owner loss clears actionable state');
transport.owner(':1.12');
const late = transport.requests.shift();
proxy.destroy();
const before = paints;
late.callback(JSON.stringify(base), null);
transport.owner(':1.13');
assert(paints === before && transport.unsubscribed === 3, 'Destroy ignores late callbacks');
print('Panel model and proxy: PASS');
