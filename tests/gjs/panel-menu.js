// Execute the production menu with fake Shell actors. No desktop or bus access.
import GLib from 'gi://GLib';
import {menuModel} from '../../gnome-extension/apricus-integration@fabx-dev/panelModel.js';

function assert(value, message) {
    if (!value)
        throw new Error(message);
}
const _ = text => text;
String.prototype.format = function (...args) {
    let index = 0;
    return this.replace(/%s/g, () => args[index++]);
};
class Item {
    constructor(label) {
        this.label = {text: label, clutter_text: {}, set_style() {}};
        this.sensitive = true;
        this.visible = true;
        this.handlers = {};
    }
    setSensitive(value) { this.sensitive = value; }
    setIcon(icon) { this.icon = icon; }
    add_child(child) { (this.children ??= []).push(child); }
    setToggleState(value) { this.state = value; }
    connect(event, callback) { this.handlers[event] = callback; return 1; }
    activate() { if (this.handlers.activate) this.handlers.activate(); }
    add_child(child) { (this.children ??= []).push(child); }
}
class Button {
    constructor() {
        Button.instances.push(this);
        this.menu = {
            items: [],
            addMenuItem(item) { this.items.push(item); },
            addAction(label, action) {
                const item = new Item(label);
                item.activate = action;
                this.items.push(item);
                return item;
            },
            connect(_event, callback) { this.callback = callback; return 1; },
            disconnect() { this.callback = null; },
        };
    }
    add_child() {}
    connect() { return 1; }
    destroy() { this.destroyed = true; }
}
Button.instances = [];
const PanelMenu = {Button};
const PopupMenu = {PopupMenuItem: Item, PopupImageMenuItem: Item, PopupSwitchMenuItem: Item,
    PopupBaseMenuItem: Item, PopupSeparatorMenuItem: class {},
    PopupSubMenuMenuItem: class {
        constructor(label) {
            this.label = label; this.visible = true; this.sensitive = true;
            this.menu = {
                items: [],
                addAction(text, action) { this.items.push({label: text, activate: action}); },
                removeAll() { this.items = []; },
            };
        }
        setSensitive(value) { this.sensitive = value; }
    },
    PopupMenuSection: class {
        constructor() { this.actor = {visible: true}; this.rows = []; }
        addMenuItem(item) { this.rows.push(item); }
        removeAll() { this.rows = []; }
    }};
const Pango = {EllipsizeMode: {END: 3}};
const Slider = {Slider: class {
    constructor(value) { this.value = value; this.handlers = {}; }
    connect(event, callback) { this.handlers[event] = callback; return 1; }
}};
class Actor {
    constructor(props = {}) {
        Object.assign(this, props);
        this.children = [];
        this.handlers = {};
        this.clutter_text = {};
    }
    add_child(child) { this.children.push(child); }
    connect(event, callback) { this.handlers[event] = callback; return 1; }
    click() { this.handlers.clicked(); }
    set_style(style) { this.style = style; }
}
const St = {Icon: class extends Actor {}, Label: class extends Actor {}, BoxLayout: class extends Actor {},
    Widget: class extends Actor {}, Button: class extends Actor {}};
const Clutter = {BinLayout: class {}, Orientation: {VERTICAL: 1}, ActorAlign: {END: 1, CENTER: 2}, EVENT_STOP: true, EVENT_PROPAGATE: false,
    EventType: {BUTTON_PRESS: 4, SCROLL: 10}, ScrollDirection: {UP: 0, DOWN: 1, SMOOTH: 4}};
let failRegistration = false;
const Main = {panel: {addToStatusArea() {
    if (failRegistration)
        throw new Error('Panel registration failed');
}}};
let launched = 0;
const Gio = {
    FileIcon: {new() { return {}; }},
};
const GioUnix = {
    DesktopAppInfo: {new(id) {
        return id === 'apricus_apricus.desktop' ? {launch() { launched++; return true; }} : null;
    }},
};
const global = {create_app_launch_context() { return {}; }};
class ServerProxy {
    constructor(changed) {
        this.changed = changed;
        this.commands = [];
        this.pending = false;
        this.available = true;
        this.status = null;
    }
    command(method) { this.commands.push(method); }
    setObserving(active) { if (active) this.refresh(); }
    refresh() { this.refreshes = (this.refreshes ?? 0) + 1; }
    destroy() { this.destroyed = true; }
}
const source = `${GLib.get_current_dir()}/gnome-extension/apricus-integration@fabx-dev/panelIndicator.js`;
let [, bytes] = GLib.file_get_contents(source);
let code = new TextDecoder().decode(bytes).replace(/^import .*;\n/gm, '')
    .replace('export class ApricusPanelIndicator', 'globalThis.TestPanel = class ApricusPanelIndicator');
eval(code);
const Panel = globalThis.TestPanel;
delete globalThis.TestPanel;
const extension = {uuid: 'test-apricus', dir: {get_child() { return {}; }}};
const panel = new Panel(extension);
const proxy = panel._proxy;
const status = {state: 'playing', desired: 'playing', has_source: true,
    manual_pause: false, manual_stop: false, reasons: [], error: false};
proxy.status = status;
proxy.changed();
assert(panel._action.accessible_name === 'Pause' && panel._action.reactive, 'Playing menu');
panel._action.click();
assert(proxy.commands.pop() === 'pause_playback', 'Pause command');
proxy.status = {...status, state: 'stopped', desired: 'stopped', manual_stop: true};
proxy.changed();
assert(panel._action.accessible_name === 'Resume' && !panel._stop.reactive, 'Stopped menu');
panel._action.click();
assert(proxy.commands.pop() === 'resume_playback', 'Resume from stop command');
proxy.status = {...status, state: 'paused', desired: 'paused', reasons: ['fullscreen']};
proxy.changed();
assert(!panel._action.reactive && panel._status.text.includes('Fullscreen'), 'Automatic reason visible');
proxy.pending = true;
proxy.changed();
assert(!panel._stop.reactive && !panel._open.sensitive, 'Pending commands disabled');
proxy.pending = false;
proxy.status = null;
proxy.available = false;
proxy.changed();
assert(!panel._action.reactive && panel._open.sensitive, 'Unavailable keeps Open');
panel._open.activate();
assert(launched === 1, 'Exported Snap launcher fallback');
const callback = panel._button.menu.callback;
callback(null, true);
assert(proxy.refreshes === 1 && panel._refreshId, 'Opening refreshes status and renews lease');
callback(null, false);
assert(!panel._refreshId, 'Closing removes renewal timer');
proxy.available = true;
proxy.pending = false;
proxy.status = {...status, controls_version: 2, title: 'Clip', mode: 'MODE_PLAYLIST',
    volume: 30, muted: false, auto_muted: false, can_next: true, can_interact: false};
proxy.changed();
assert(panel._title.text === 'Clip', 'v2 title shown');
assert(panel._next.visible && panel._next.reactive, 'Next offered for a playlist');
panel._next.click();
assert(proxy.commands.pop() === 'panel_next', 'Next command');
assert(!panel._interact.visible, 'Interact hidden outside webpage mode');
proxy.status = {...proxy.status, mode: 'MODE_VIDEO', has_audio: true};
proxy.changed();
assert(panel._volumeRow.visible && panel._audio.visible, 'Volume offered when the media has audio');
proxy.status = {...proxy.status, has_audio: false};
proxy.changed();
assert(!panel._volumeRow.visible && !panel._audio.visible, 'No volume for media without audio');
proxy.status = {...proxy.status, has_audio: undefined};
proxy.changed();
assert(panel._volumeRow.visible, 'Older servers without has_audio keep the volume');
proxy.status = {...proxy.status, mode: 'MODE_PLAYLIST', can_next: true};
proxy.changed();
proxy.status = {...proxy.status, mode: 'MODE_WEBPAGE', can_next: false, can_interact: true};
proxy.changed();
assert(!panel._next.visible && panel._interact.visible && panel._interact.sensitive, 'Webpage mode menu');
panel._interact.activate();
assert(proxy.commands.pop() === 'web_interact', 'Interact command');
// Card: mode chip with playlist position, thumbnail only from a thumbnail cache.
proxy.status = {...proxy.status, mode: 'MODE_PLAYLIST', position: 2, total: 5,
    thumb: '/home/u/.cache/thumbnails/large/abc.png',
    upcoming: [{title: 'Next one', thumb: ''}, {title: 'After', thumb: '/home/u/.cache/thumbnails/large/d.png'}]};
proxy.changed();
assert(panel._mode.text === 'Playlist · 2 of 5', 'Playlist position chip');
assert(panel._cardArt.style.includes('background-image: url("file:///home/u/.cache/thumbnails/large/abc.png")'),
    'Thumbnail used as card background');
assert(panel._upcoming.rows.length === 2 && panel._upcomingSeparator.visible, 'Up next rows shown');
proxy.status = {...proxy.status, thumb: '/etc/passwd', upcoming: []};
proxy.changed();
assert(!panel._cardArt.style.includes('background-image'), 'Non-thumbnail paths are never loaded');
assert(!panel._upcomingSeparator.visible && panel._upcoming.rows.length === 0, 'Up next hidden when empty');
for (const good of ['/home/u/.cache/apricus/stream-thumbs/ab12.png', '/home/u/.cache/apricus/panel-thumbs/ab12.png']) {
    proxy.status = {...proxy.status, thumb: good, upcoming: []};
    proxy.changed();
    assert(panel._cardArt.style.includes(`url("file://${good}")`), `Own cache thumbnail used: ${good}`);
}
proxy.status = {...proxy.status, thumb: '/home/u/.cache/apricus/other/ab12.png'};
proxy.changed();
assert(!panel._cardArt.style.includes('background-image'), 'Other folders are not trusted');
// Icon reflects the state.
proxy.changed();
assert(panel._dot.visible && panel._dot.style.includes('#33d17a'), 'Playing status dot');
proxy.status = {...proxy.status, state: 'paused', desired: 'paused', manual_pause: true};
proxy.changed();
assert(panel._dot.visible && panel._dot.style.includes('#f5c211'), 'Paused status dot');
proxy.status = {...proxy.status, state: 'playing', desired: 'playing', manual_pause: false, error: true};
proxy.changed();
assert(panel._dot.visible && panel._dot.style.includes('#ff7b63'), 'Error status dot');
// Panel gestures: middle click toggles, wheel changes the volume.
proxy.status = {...status, controls_version: 2, title: 'V', mode: 'MODE_VIDEO', volume: 40, muted: false,
    auto_muted: false, can_next: false, can_interact: false, has_audio: true};
proxy.changed();
proxy.commands.length = 0;
const middle = {type: () => 4, get_button: () => 2};
assert(panel._onPanelEvent(middle) === true && proxy.commands.pop() === 'pause_playback', 'Middle click pauses');
const wheel = {type: () => 10, get_scroll_direction: () => 0, get_scroll_delta: () => [0, 0]};
proxy.commands.length = 0;
let sent;
proxy.command = (method, value) => { sent = [method, value]; };
assert(panel._onPanelEvent(wheel) === true && sent[0] === 'panel_volume' && sent[1] === 45, 'Wheel up raises volume');
assert(panel._onPanelEvent(wheel) === true && sent[1] === 50, 'Successive wheel steps accumulate before the server answers');
proxy.status = {...proxy.status, has_audio: false};
assert(panel._onPanelEvent(wheel) === false, 'No volume gesture without audio');
print('Panel gestures and card: PASS');
// A status callback that arrives after teardown has begun must not touch destroyed widgets.
{
    const late = panel._render;
    panel._destroyed = true;
    panel._action.child = null;  // what a destroyed button looks like
    late.call(panel);  // would throw without the guard
    panel._destroyed = false;
    panel._action.child = {icon_name: ''};
}

// Recent sources and temporary pause.
proxy.command = (method, value) => proxy.commands.push([method, value]);
proxy.commands.length = 0;
proxy.status = {...status, controls_version: 2, title: 'V', mode: 'MODE_VIDEO', volume: 40, muted: false,
    auto_muted: false, can_next: false, can_interact: false, has_audio: true,
    recents: [{id: 7, kind: 'web', title: 'Clock'}, {id: 9, kind: 'video', title: 'Beach.mp4'}]};
proxy.changed();
assert(panel._recentMenu.visible && panel._recentMenu.menu.items.length === 2, 'Recent submenu lists the entries');
panel._recentMenu.menu.items[1].activate();
assert(JSON.stringify(proxy.commands.pop()) === '["panel_play_recent",9]', 'Recent entry sends only its id');
assert(panel._pauseMenu.visible && panel._pauseMenu.menu.items.length === 4, 'Pause-for submenu has four choices');
panel._pauseMenu.menu.items[3].activate();
assert(JSON.stringify(proxy.commands.pop()) === '["panel_pause_for",-1]', 'Until tomorrow sends -1');
proxy.status = {...proxy.status, recents: []};
proxy.changed();
assert(!panel._recentMenu.visible, 'No recents hides the submenu');
proxy.status = {...status, state: 'paused', desired: 'paused', controls_version: 2, title: 'V', mode: 'MODE_VIDEO',
    volume: 40, muted: false, auto_muted: false, can_next: false, can_interact: false, has_audio: true,
    paused_until: Math.floor(Date.now() / 1000) + 1800};
proxy.changed();
assert(panel._status.text.startsWith('Paused until '), 'Timed pause shows its end time');
proxy.status = {...status, recents: [{id: 1, kind: 'web', title: 'x'}]};
proxy.changed();
assert(!panel._recentMenu.visible && !panel._pauseMenu.visible, 'Old server hides the new menus');
// Previous, shuffle and reload page.
proxy.commands.length = 0;
proxy.status = {...status, controls_version: 2, title: 'List', mode: 'MODE_PLAYLIST', volume: 40, muted: false,
    auto_muted: false, can_next: true, can_prev: true, shuffle: true, can_interact: false, can_reload: false};
proxy.changed();
assert(panel._prev.visible && panel._shuffle.visible && panel._next.visible, 'Playlist shows previous, shuffle and next');
panel._prev.click();
assert(proxy.commands.pop()[0] === 'panel_prev', 'Previous sends panel_prev');
assert(!panel._reload.visible, 'No reload outside web pages');
proxy.status = {...proxy.status, can_prev: false};
proxy.changed();
assert(panel._prev.reactive === false, 'Previous disabled with a single item');
proxy.status = {...status, controls_version: 2, title: 'Web', mode: 'MODE_WEBPAGE', volume: 40, muted: false,
    auto_muted: false, can_next: false, can_prev: false, shuffle: false, can_interact: true, can_reload: true};
proxy.changed();
assert(panel._reload.visible && !panel._prev.visible && !panel._shuffle.visible, 'Web page shows reload only');
print('Playlist and web extras: PASS');
print('Recent and timed pause: PASS');

// Seek bar: only for media that can be sought; steering is local, then one command.
{
    const seekStatus = {...status, controls_version: 2, title: 'Clip', mode: 'MODE_STREAM', volume: 40, muted: false,
        auto_muted: false, can_next: false, can_prev: false, can_interact: false, has_audio: true,
        state: 'paused', desired: 'paused', elapsed: 30, duration: 120, seekable: true};
    proxy.commands.length = 0;
    proxy.status = seekStatus;
    proxy.changed();
    assert(panel._seekRow.visible, 'Seek bar shown for a seekable stream');
    assert(Math.abs(panel._seek.value - 0.25) < 1e-9, 'Seek bar at 30 of 120 seconds');
    assert(panel._elapsed.text === '0:30' && panel._remaining.text === '-1:30', 'Elapsed and remaining labels');
    for (const hide of [{duration: 0}, {seekable: false}, {mode: 'MODE_WEBPAGE'}, {controls_version: 1}])
        {
            proxy.status = {...seekStatus, ...hide};
            proxy.changed();
            assert(!panel._seekRow.visible, `Seek bar hidden: ${JSON.stringify(hide)}`);
        }
    proxy.status = seekStatus;
    proxy.changed();
    // Drag: the label previews, nothing is sent until release, then one command.
    panel._seek.handlers['drag-begin']();
    panel._seek.value = 0.75;
    panel._seek.handlers['notify::value']();
    assert(panel._elapsed.text === '1:30' && panel._remaining.text === '-0:30', 'Label previews while dragging');
    assert(proxy.commands.length === 0, 'Nothing sent while dragging');
    panel._seek.handlers['drag-end']();
    assert(JSON.stringify(proxy.commands.pop()) === '["panel_seek",750]', 'Release sends the position in permille');
    // The server still reports the old position for a moment: the knob must not jump back.
    proxy.status = {...seekStatus, elapsed: 30};
    proxy.changed();
    assert(Math.abs(panel._seek.value - 0.75) < 1e-9, 'Knob stays where it was released');
    // A long video shows hours.
    proxy.status = {...seekStatus, duration: 7323, elapsed: 3723};
    panel._seekHoldUntil = 0;
    proxy.changed();
    assert(panel._elapsed.text === '1:02:03' && panel._remaining.text === '-1:00:00', 'Hours are shown for long media');
    // Playing media advances locally between status reads.
    proxy.status = {...seekStatus, state: 'playing', desired: 'playing', elapsed: 10, duration: 100};
    panel._seekHoldUntil = 0;
    proxy.changed();
    panel._seekBase.at -= 5000;
    panel._applySeek();
    assert(panel._elapsed.text === '0:15', 'Position advances locally while playing');
}
print('Seek bar: PASS');

// Coherent layout: groups in a fixed order (now playing, transport, sound, options, queue, sources, app).
{
    const items = panel._button.menu.items;
    const order = [panel._cardItem, panel._seekRow, panel._controlsItem, panel._audio, panel._volumeRow,
        panel._optionsSeparator, panel._shuffle, panel._interact, panel._reload, panel._upcomingSeparator,
        panel._upcoming, panel._sourcesSeparator, panel._recentMenu, panel._pauseMenu, panel._open]
        .map(item => items.indexOf(item));
    assert(order.every(index => index >= 0), 'Every group is in the menu');
    assert(order.every((index, i) => i === 0 || index > order[i - 1]), `Menu groups keep their order: ${order}`);
    assert(items[items.length - 1] === panel._open, 'Open Apricus stays last');
    // The two bars share one row shape: lead, slider, trail.
    assert(panel._seekRow.children.length === 3 && panel._volumeRow.children.length === 3, 'Seek and volume rows line up');
    proxy.status = {...status, controls_version: 2, title: 'V', mode: 'MODE_VIDEO', volume: 62, muted: false,
        auto_muted: false, can_next: false, can_interact: false, has_audio: true};
    proxy.changed();
    assert(panel._volumeValue.text === '62', 'Volume shows its value like the seek bar shows its time');
    proxy.status = {...proxy.status, mode: 'MODE_PLAYLIST', can_next: true, can_prev: true};
    proxy.changed();
    assert(panel._optionsSeparator.visible, 'Options group shown for playlists');
    proxy.status = {...proxy.status, mode: 'MODE_VIDEO'};
    proxy.changed();
    assert(!panel._optionsSeparator.visible, 'Options group hidden when nothing applies');
}
print('Menu layout: PASS');

panel.destroy();
assert(proxy.destroyed && panel._button.destroyed && !panel._button.menu.callback, 'Menu lifecycle cleanup');
failRegistration = true;
let failed = false;
try { new Panel(extension); } catch (_error) { failed = true; }
assert(failed && Button.instances.at(-1).destroyed, 'Partial enable cleans actor');
print('Panel menu and lifecycle: PASS');
