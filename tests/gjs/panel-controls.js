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

// Volume has its own channel: it never flips the menu to pending and only the
// newest value is kept while one is in flight.
{
    const vt = {...transport, requests: [], events: []};
    vt.call = function(owner, method, callback, args) {
        this.events.push(method);
        this.requests.push({owner, method, callback, args});
    };
    let vpaints = 0;
    const vp = new ServerProxy(() => vpaints++, vt);
    vt.owner(':1.20');
    vt.requests.shift().callback(JSON.stringify({...base, controls_version: 2, title: 't', mode: 'MODE_VIDEO',
        volume: 40, muted: false, auto_muted: false, can_next: false, can_interact: false}), null);
    vp.command('panel_volume', 10);
    assert(!vp.pending, 'Volume does not set pending');
    assert(vt.requests.length === 1 && vt.requests[0].method === 'panel_volume', 'First volume sent');
    vp.command('panel_volume', 20);
    vp.command('panel_volume', 30);
    assert(vt.requests.length === 1, 'Volume in flight is not stacked');
    vt.requests.shift().callback(null, null);
    assert(vt.requests.length === 1 && vt.requests[0].args.deepUnpack()[0] === 30,
        'Only the newest queued volume is sent next');
    vt.requests.shift().callback(null, null);
    assert(vt.requests.length === 1 && vt.requests[0].method !== 'panel_volume',
        'Status is re-read once the volume settles');
}

// Presentation fields: optional, typed and bounded; thumbnails only from a thumbnail cache.
{
    const full = {...base, controls_version: 2, title: 't', mode: 'MODE_PLAYLIST', volume: 40, muted: false,
        auto_muted: false, can_next: true, can_interact: false};
    function load(extra) {
        const t = {...transport, requests: [], events: []};
        t.call = function(owner, method, callback) { this.requests.push({owner, method, callback}); };
        const px = new ServerProxy(() => {}, t);
        t.owner(':1.30');
        t.requests.shift().callback(JSON.stringify({...full, ...extra}), null);
        return px;
    }
    assert(load({}).status !== null, 'Older server without media fields is accepted');
    assert(load({thumb: '/home/u/.cache/thumbnails/large/a.png', position: 2, total: 5,
        upcoming: [{title: 'x', thumb: ''}]}).status !== null, 'Valid media fields accepted');
    for (const dir of ['stream-thumbs', 'panel-thumbs'])
        assert(load({thumb: `/home/u/.cache/apricus/${dir}/a.png`}).status !== null, `Accepted: ${dir}`);
    for (const bad of [{thumb: '/etc/passwd'}, {thumb: '/home/u/.cache/thumbnails/../x.png'},
        {thumb: 'file:///x/thumbnails/a.png'}, {thumb: 5}, {position: -1}, {total: 1.5},
        {upcoming: 'x'}, {upcoming: [{title: 3}]}, {upcoming: [1, 2, 3, 4].map(n => ({title: `${n}`}))},
        {upcoming: [{title: 'a', thumb: '/tmp/x.png'}]}, {thumb: '/home/u/.cache/apricus/elsewhere/a.png'}])
        assert(load(bad).status === null, `Rejected: ${JSON.stringify(bad)}`);
}
// Recent sources and timed pause: strict fields, closed command arguments.
{
    const full = {...base, controls_version: 2, title: 't', mode: 'MODE_VIDEO', volume: 40, muted: false,
        auto_muted: false, can_next: false, can_interact: false};
    function loadWith(extra) {
        const t = {...transport, requests: [], events: []};
        t.call = function(owner, method, callback) { this.requests.push({owner, method, callback}); };
        const px = new ServerProxy(() => {}, t);
        t.owner(':1.31');
        t.requests.shift().callback(JSON.stringify({...full, ...extra}), null);
        return [px, t];
    }
    assert(loadWith({recents: [{id: 5, kind: 'web', title: 'x'}], paused_until: 1700000000})[0].status !== null,
        'Valid recents and paused_until accepted');
    for (const bad of [{recents: 'x'}, {recents: [{id: 0, kind: 'web', title: 'x'}]},
        {recents: [{id: 1, kind: 'file', title: 'x'}]}, {recents: [{id: 1, kind: 'web', title: 3}]},
        {recents: [{id: 2 ** 31, kind: 'web', title: 'x'}]},
        {recents: Array.from({length: 13}, (_v, i) => ({id: i + 1, kind: 'web', title: 'x'}))},
        {paused_until: -1}, {paused_until: 'soon'}])
        assert(loadWith(bad)[0].status === null, `Rejected: ${JSON.stringify(bad)}`);
    for (const bad of [{can_prev: 'yes'}, {shuffle: 1}, {can_reload: null}])
        assert(loadWith(bad)[0].status === null, `Rejected: ${JSON.stringify(bad)}`);
    assert(loadWith({can_prev: true, shuffle: false, can_reload: false})[0].status !== null, 'New booleans accepted');
    for (const bad of [{elapsed: -1}, {duration: 604801}, {elapsed: 1.5}, {seekable: 'yes'}, {duration: '9'}])
        assert(loadWith(bad)[0].status === null, `Rejected: ${JSON.stringify(bad)}`);
    assert(loadWith({elapsed: 5, duration: 90, seekable: true})[0].status !== null, 'Progress fields accepted');
    {
        const [sp, st] = loadWith({});
        for (const bad of [-1, 1001, 1.5, '5', null]) {
            sp.command('panel_seek', bad);
            assert(st.requests.length === 0, `Seek refused: ${bad}`);
        }
        sp.command('panel_seek', 500);
        sp.command('panel_seek', 600);
        sp.command('panel_seek', 700);
        assert(st.requests.length === 1 && st.requests[0].method === 'panel_seek', 'One seek in flight');
        assert(sp.pending === false, 'Seeking does not flip the menu to updating');
        st.requests.shift().callback(null, null);
        assert(st.requests[0].method === 'panel_seek', 'Only the newest queued position follows');
    }
    const [px, t] = loadWith({});
    px.command('panel_shuffle', 1);
    assert(t.requests.length === 0, 'Shuffle needs a boolean');
    for (const [method, value] of [['panel_pause_for', 45], ['panel_pause_for', '30'], ['panel_play_recent', 0],
        ['panel_play_recent', -3], ['panel_play_recent', 1.5], ['panel_play_recent', 2 ** 31]]) {
        px.command(method, value);
        assert(t.requests.length === 0, `Command refused: ${method} ${value}`);
    }
    px.command('panel_pause_for', 60);
    assert(t.requests.length === 1 && t.requests[0].method === 'panel_pause_for', 'Valid pause length is sent');
}
print('Panel model and proxy: PASS');
