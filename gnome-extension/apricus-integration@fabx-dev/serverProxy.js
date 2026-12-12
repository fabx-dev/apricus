// SPDX-License-Identifier: GPL-3.0-or-later
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const NAME = 'io.github.fabx_dev.Apricus.server';
const PATH = '/io/github/fabx_dev/Apricus/server';
const IFACE = 'io.github.fabx_dev.apricus.server';
const METHODS = new Set(['pause_playback', 'start_playback', 'stop_playback',
    'resume_playback', 'show_gui', 'panel_next', 'web_interact', 'panel_volume', 'panel_mute']);

// Dependency injection keeps owner/race/disposal tests independent of Shell.
export class ServerProxy {
    constructor(changed, transport = new BusTransport()) {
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
        if (['panel_next', 'web_interact', 'panel_volume', 'panel_mute'].includes(method) && this.status?.controls_version !== 2)
            return;
        if (this._disposed || !this._owner || this.pending || !METHODS.has(method))
            return;
        const epoch = this._epoch;
        this.pending = true;
        this._changed(this);
        this._transport.call(this._owner, method, (_reply, error) => {
            if (this._disposed || epoch !== this._epoch)
                return;
            this.pending = false;
            this.problem = error || (['panel_next', 'web_interact'].includes(method) && _reply === false) ? 'command' : null;
            this._changed(this);
            // Keep a command error visible until a later explicit refresh.
            if (!this.problem)
                this.refresh();
        }, method === 'panel_volume' ? new GLib.Variant('(i)', [value]) :
            method === 'panel_mute' ? new GLib.Variant('(b)', [value]) : null);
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
