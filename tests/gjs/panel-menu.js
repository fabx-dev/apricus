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
    setToggleState(value) { this.state = value; }
    connect(event, callback) { this.handlers[event] = callback; return 1; }
    activate() { if (this.handlers.activate) this.handlers.activate(); }
    add_child() {}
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
    destroy() { this.destroyed = true; }
}
Button.instances = [];
const PanelMenu = {Button};
const PopupMenu = {PopupMenuItem: Item, PopupImageMenuItem: Item, PopupSwitchMenuItem: Item,
    PopupBaseMenuItem: Item, PopupSeparatorMenuItem: class {}};
const Pango = {EllipsizeMode: {END: 3}};
const Slider = {Slider: class {
    constructor(value) { this.value = value; this.handlers = {}; }
    connect(event, callback) { this.handlers[event] = callback; return 1; }
}};
const St = {Icon: class {}};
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
assert(panel._action.label.text === 'Pause' && panel._action.sensitive, 'Playing menu');
panel._action.activate();
assert(proxy.commands.pop() === 'pause_playback', 'Pause command');
proxy.status = {...status, state: 'stopped', desired: 'stopped', manual_stop: true};
proxy.changed();
assert(panel._action.label.text === 'Resume' && !panel._stop.sensitive, 'Stopped menu');
panel._action.activate();
assert(proxy.commands.pop() === 'resume_playback', 'Resume from stop command');
proxy.status = {...status, state: 'paused', desired: 'paused', reasons: ['fullscreen']};
proxy.changed();
assert(!panel._action.sensitive && panel._status.label.text.includes('Fullscreen'), 'Automatic reason visible');
proxy.pending = true;
proxy.changed();
assert(!panel._stop.sensitive && !panel._open.sensitive, 'Pending commands disabled');
proxy.pending = false;
proxy.status = null;
proxy.available = false;
proxy.changed();
assert(!panel._action.sensitive && panel._open.sensitive, 'Unavailable keeps Open');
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
assert(panel._title.label.text === 'Clip', 'v2 title shown');
assert(panel._next.visible && panel._next.sensitive, 'Next offered for a playlist');
panel._next.activate();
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
panel.destroy();
assert(proxy.destroyed && panel._button.destroyed && !panel._button.menu.callback, 'Menu lifecycle cleanup');
failRegistration = true;
let failed = false;
try { new Panel(extension); } catch (_error) { failed = true; }
assert(failed && Button.instances.at(-1).destroyed, 'Partial enable cleans actor');
print('Panel menu and lifecycle: PASS');
