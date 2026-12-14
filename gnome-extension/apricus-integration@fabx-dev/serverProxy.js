// SPDX-License-Identifier: GPL-3.0-or-later
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const NAME = 'io.github.fabx_dev.Apricus.server';
const PATH = '/io/github/fabx_dev/Apricus/server';
const IFACE = 'io.github.fabx_dev.apricus.server';
// Strict Snap cannot publish the server name on the host bus; the server owns
// this Snap-declared bridge name instead and answers the same panel calls.
const BRIDGE_NAME = 'io.github.fabxdev.Apricus.GnomeBridge';
const BRIDGE_PATH = '/io/github/fabxdev/Apricus/GnomeBridge';
const BRIDGE_IFACE = `${BRIDGE_NAME}1`;
const POLL_SECONDS = 2;
const METHODS = new Set(['pause_playback', 'start_playback', 'stop_playback',
    'resume_playback', 'show_gui', 'panel_next', 'web_interact', 'panel_volume', 'panel_mute',
    'panel_pause_for', 'panel_play_recent', 'panel_prev', 'panel_shuffle', 'panel_reload_page', 'panel_seek']);
const MAX_MEDIA_SECONDS = 7 * 86400;
const PAUSE_CHOICES = [30, 60, 120, -1];

// Dependency injection keeps owner/race/disposal tests independent of Shell.
// Optional presentation fields: absent on an older server, strictly typed and
// bounded when present. Thumbnail paths are only ever read as local images.
const THUMB = /^\/[^\0\n]*\/(thumbnails|stream-thumbs|panel-thumbs)\/[^\0\n]*\.png$/;
function validThumb(value) {
    return value === undefined || value === '' ||
        (typeof value === 'string' && value.length <= 1024 && THUMB.test(value) &&
            !value.split('/').includes('..'));
}
function validMedia(status) {
    const count = value => value === undefined || (Number.isInteger(value) && value >= 0 && value <= 100000);
    for (const key of ['elapsed', 'duration']) {
        if (status[key] !== undefined && !(Number.isInteger(status[key]) && status[key] >= 0 &&
            status[key] <= MAX_MEDIA_SECONDS))
            return false;
    }
    for (const key of ['can_prev', 'shuffle', 'can_reload', 'seekable']) {
        if (status[key] !== undefined && typeof status[key] !== 'boolean')
            return false;
    }
    if (!validThumb(status.thumb) || !count(status.position) || !count(status.total))
        return false;
    if (status.paused_until !== undefined && !(Number.isInteger(status.paused_until) &&
        status.paused_until >= 0 && status.paused_until <= 4102444800))
        return false;
    if (status.recents !== undefined && !(Array.isArray(status.recents) && status.recents.length <= 12 &&
        status.recents.every(item => item && Number.isInteger(item.id) && item.id > 0 &&
            item.id <= 0x7fffffff && ['video', 'stream', 'web'].includes(item.kind) &&
            typeof item.title === 'string' && Array.from(item.title).length <= 160)))
        return false;
    if (status.upcoming === undefined)
        return true;
    return Array.isArray(status.upcoming) && status.upcoming.length <= 3 &&
        status.upcoming.every(item => item && typeof item.title === 'string' &&
            Array.from(item.title).length <= 160 && validThumb(item.thumb));
}

export class ServerProxy {
    constructor(changed, transport = new AutoTransport()) {
        this._changed = changed;
        this._transport = transport;
        this._epoch = 0;
        this._serial = 0;
        this._revision = -1;
        this._disposed = false;
        this.pending = false;
        this._observing = false;
        this.status = null;
        this.problem = null;
        this._unwatch = transport.watch(owner => this._ownerChanged(owner));
    }

    _ownerChanged(owner) {
        if (this._disposed)
            return;
        this._epoch++;
        this._owner = owner;
        this._revision = -1;
        this.status = null;
        this.pending = false;
        this.problem = null;
        this._unsubscribe?.();
        this._unsubscribe = null;
        this._transport.cancel();
        if (owner) {
            // Subscribe before the initial read; always address the unique owner.
            this._unsubscribe = this._transport.subscribe(owner, () => {
                if (this._observing)
                    this.refresh();
            });
            this.refresh();
        }
        this._changed(this);
    }

    setObserving(active) {
        this._observing = active;
        this._transport.observe?.(active);
        if (active)
            this.refresh();
    }

    refresh() {
        if (this._disposed || !this._owner)
            return;
        const epoch = this._epoch;
        const serial = ++this._serial;
        this._transport.call(this._owner, 'GetPanelStatus', (reply, error) => {
            if (this._disposed || epoch !== this._epoch || serial !== this._serial)
                return;
            try {
                if (error)
                    throw error;
                if (typeof reply !== 'string' || reply.length > 16384)
                    throw new Error('Invalid status');
                const status = JSON.parse(reply);
                if (status.version !== 1 || !Number.isSafeInteger(status.revision) ||
                    !['playing', 'paused', 'stopped', 'unavailable'].includes(status.state) ||
                    !['playing', 'paused', 'stopped'].includes(status.desired) ||
                    !Array.isArray(status.reasons) || status.reasons.length > 32 ||
                    !status.reasons.every(reason => typeof reason === 'string') ||
                    typeof status.error !== 'boolean' ||
                    typeof status.manual_pause !== 'boolean' ||
                    typeof status.manual_stop !== 'boolean' ||
                    typeof status.has_source !== 'boolean')
                    throw new Error('Unsupported status');
                if (status.controls_version === 2 && (
                    typeof status.title !== 'string' || Array.from(status.title).length > 160 ||
                    !['MODE_NULL', 'MODE_VIDEO', 'MODE_STREAM', 'MODE_PLAYLIST', 'MODE_WEBPAGE'].includes(status.mode) ||
                    !Number.isInteger(status.volume) || status.volume < 0 || status.volume > 100 ||
                    !['muted', 'auto_muted', 'can_next', 'can_interact'].every(key => typeof status[key] === 'boolean')))
                    throw new Error('Invalid controls');
                if (status.controls_version === 2 && !validMedia(status))
                    throw new Error('Invalid media');
                if (status.revision < this._revision)
                    return;
                this._revision = status.revision;
                this.status = status;
                this.problem = null;
            } catch (_error) {
                this.status = null;
                this.problem = 'status';
            }
            this._changed(this);
        });
    }

    command(method, value = null) {
        if (method === 'panel_volume' && (!Number.isInteger(value) || value < 0 || value > 100))
            return;
        if (method === 'panel_mute' && typeof value !== 'boolean')
            return;
        if (method === 'panel_shuffle' && typeof value !== 'boolean')
            return;
        if (method === 'panel_seek' && !(Number.isInteger(value) && value >= 0 && value <= 1000))
            return;
        if (method === 'panel_pause_for' && !PAUSE_CHOICES.includes(value))
            return;
        if (method === 'panel_play_recent' && !(Number.isInteger(value) && value > 0 && value <= 0x7fffffff))
            return;
        if (['panel_next', 'web_interact', 'panel_volume', 'panel_mute', 'panel_pause_for',
            'panel_play_recent', 'panel_prev', 'panel_shuffle', 'panel_reload_page', 'panel_seek'].includes(method) &&
            this.status?.controls_version !== 2)
            return;
        if (method === 'panel_seek') {
            this._sendSeek(value);
            return;
        }
        if (method === 'panel_volume') {
            this._sendVolume(value);
            return;
        }
        if (this._disposed || !this._owner || this.pending || !METHODS.has(method))
            return;
        const epoch = this._epoch;
        this.pending = true;
        this._changed(this);
        this._transport.call(this._owner, method, (_reply, error) => {
            if (this._disposed || epoch !== this._epoch)
                return;
            this.pending = false;
            this.problem = error || (['panel_next', 'panel_prev', 'panel_reload_page', 'web_interact', 'panel_play_recent']
                .includes(method) && _reply === false) ? 'command' : null;
            this._changed(this);
            // Keep a command error visible until a later explicit refresh.
            if (!this.problem)
                this.refresh();
        }, method === 'panel_volume' || method === 'panel_pause_for' || method === 'panel_play_recent' ||
            method === 'panel_seek' ?
            new GLib.Variant('(i)', [value]) :
            method === 'panel_mute' ? new GLib.Variant('(b)', [value]) : null);
    }

    // Volume is sent on its own channel: dragging the slider must not flip the
    // whole menu to "updating", and the last position must never be dropped
    // because an earlier value is still in flight (only the newest is queued).
    _sendSeek(value) {
        // Like the volume: its own channel, so seeking never flips the menu to
        // "Updating playback…", and only the newest position waits its turn.
        if (this._disposed || !this._owner)
            return;
        if (this._seekBusy) {
            this._seekNext = value;
            return;
        }
        const epoch = this._epoch;
        this._seekBusy = true;
        this._transport.call(this._owner, 'panel_seek', (_reply, error) => {
            this._seekBusy = false;
            const next = this._seekNext;
            this._seekNext = null;
            if (this._disposed || epoch !== this._epoch)
                return;
            if (next !== null && next !== undefined) {
                this._sendSeek(next);
                return;
            }
            if (error) {
                this.problem = 'command';
                this._changed(this);
                return;
            }
            this.refresh();
        }, new GLib.Variant('(i)', [value]));
    }

    _sendVolume(value) {
        if (this._disposed || !this._owner || !METHODS.has('panel_volume'))
            return;
        if (this._volumeBusy) {
            this._volumeNext = value;
            return;
        }
        const epoch = this._epoch;
        this._volumeBusy = true;
        this._transport.call(this._owner, 'panel_volume', (_reply, error) => {
            if (this._disposed || epoch !== this._epoch) {
                this._volumeBusy = false;
                this._volumeNext = null;
                return;
            }
            this._volumeBusy = false;
            const next = this._volumeNext;
            this._volumeNext = null;
            if (next !== null && next !== undefined) {
                this._sendVolume(next);
                return;
            }
            if (error) {
                this.problem = 'command';
                this._changed(this);
                return;
            }
            this.refresh();
        }, new GLib.Variant('(i)', [value]));
    }

    get generation() {
        return this._epoch;
    }

    get available() {
        return Boolean(this._owner);
    }

    destroy() {
        this._disposed = true;
        this._epoch++;
        this._unsubscribe?.();
        this._unwatch?.();
        this._transport.cancel();
    }
}

// Prefers the direct server name (deb/rpm/Flatpak); falls back to the Snap
// bridge. The proxy sees one owner at a time and re-reads on every change.
class AutoTransport {
    constructor(direct = new BusTransport(), bridge = new BridgeTransport()) {
        this._direct = direct;
        this._bridge = bridge;
        this._owners = {direct: null, bridge: null};
        this._kind = null;
        this._owner = null;
    }

    watch(callback) {
        const update = () => {
            const kind = this._owners.direct ? 'direct' : this._owners.bridge ? 'bridge' : null;
            const owner = kind ? this._owners[kind] : null;
            if (kind === this._kind && owner === this._owner)
                return;
            this._kind = kind;
            this._owner = owner;
            callback(owner);
        };
        const stopDirect = this._direct.watch(owner => {
            this._owners.direct = owner;
            update();
        });
        const stopBridge = this._bridge.watch(owner => {
            this._owners.bridge = owner;
            update();
        });
        return () => {
            stopDirect();
            stopBridge();
        };
    }

    _active() {
        return this._kind === 'bridge' ? this._bridge : this._direct;
    }

    subscribe(owner, callback) {
        return this._active().subscribe(owner, callback);
    }

    call(owner, method, callback, parameters = null) {
        this._active().call(owner, method, callback, parameters);
    }

    observe(active) {
        this._bridge.observe(active);
    }

    cancel() {
        this._direct.cancel();
        this._bridge.cancel();
    }
}

class BridgeTransport {
    constructor() {
        this._requests = new Set();
        this._observing = false;
        this._listener = null;
        this._timer = 0;
        this._statusWaiters = null;
    }

    watch(callback) {
        const id = Gio.bus_watch_name(Gio.BusType.SESSION, BRIDGE_NAME,
            Gio.BusNameWatcherFlags.NONE,
            (connection, _name, owner) => {
                this._connection = connection;
                callback(owner);
            }, () => callback(null));
        return () => {
            Gio.bus_unwatch_name(id);
            this._stopTimer();
        };
    }

    // The bridge has no change signal: poll, but only while a menu is open.
    subscribe(_owner, callback) {
        this._listener = callback;
        this._schedule();
        return () => {
            this._listener = null;
            this._stopTimer();
        };
    }

    observe(active) {
        this._observing = active;
        this._schedule();
    }

    _schedule() {
        if (!(this._observing && this._listener)) {
            this._stopTimer();
            return;
        }
        if (!this._timer) {
            this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, POLL_SECONDS, () => {
                this._listener?.();
                return GLib.SOURCE_CONTINUE;
            });
        }
    }

    _stopTimer() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
    }

    call(owner, method, callback, parameters = null) {
        if (method === 'GetPanelStatus') {
            // The bridge rejects a second in-flight call of the same method:
            // concurrent readers share one reply instead of racing.
            if (this._statusWaiters) {
                this._statusWaiters.push(callback);
                return;
            }
            this._statusWaiters = [callback];
            this._send(owner, 'PanelStatus', null, '(s)', (reply, error) => {
                const waiters = this._statusWaiters;
                this._statusWaiters = null;
                for (const waiter of waiters ?? [])
                    waiter(reply, error);
            });
            return;
        }
        const raw = parameters ? parameters.deepUnpack()[0] : 0;
        const value = typeof raw === 'boolean' ? (raw ? 1 : 0) : raw;
        this._send(owner, 'PanelCommand', new GLib.Variant('(si)', [method, value]), '(b)',
            callback);
    }

    _send(owner, bridgeMethod, parameters, replyType, callback) {
        const cancellable = new Gio.Cancellable();
        this._requests.add(cancellable);
        this._connection.call(owner, BRIDGE_PATH, BRIDGE_IFACE, bridgeMethod, parameters,
            new GLib.VariantType(replyType), Gio.DBusCallFlags.NO_AUTO_START, 5000, cancellable,
            (connection, result) => {
                this._requests.delete(cancellable);
                try {
                    callback(connection.call_finish(result).deepUnpack()[0], null);
                } catch (error) {
                    callback(null, error);
                }
            });
    }

    cancel() {
        for (const request of this._requests)
            request.cancel();
        this._requests.clear();
        this._statusWaiters = null;
    }
}

class BusTransport {
    constructor() {
        this._requests = new Set();
    }

    watch(callback) {
        const id = Gio.bus_watch_name(Gio.BusType.SESSION, NAME,
            Gio.BusNameWatcherFlags.NONE,
            (connection, _name, owner) => {
                this._connection = connection;
                callback(owner);
            }, () => callback(null));
        return () => Gio.bus_unwatch_name(id);
    }

    subscribe(owner, callback) {
        const connection = this._connection;
        const id = connection.signal_subscribe(owner, IFACE, 'PanelStatusChanged',
            PATH, null, Gio.DBusSignalFlags.NONE, callback);
        return () => connection.signal_unsubscribe(id);
    }

    call(owner, method, callback, parameters = null) {
        const cancellable = new Gio.Cancellable();
        this._requests.add(cancellable);
        this._connection.call(owner, PATH, IFACE, method, parameters,
            method === 'GetPanelStatus' ? new GLib.VariantType('(s)') : null,
            Gio.DBusCallFlags.NO_AUTO_START, 5000, cancellable,
            (connection, result) => {
                this._requests.delete(cancellable);
                try {
                    const reply = connection.call_finish(result).deepUnpack();
                    callback(reply[0], null);
                } catch (error) {
                    callback(null, error);
                }
            });
    }

    cancel() {
        for (const request of this._requests)
            request.cancel();
        this._requests.clear();
    }
}
