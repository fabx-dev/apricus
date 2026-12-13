// SPDX-License-Identifier: GPL-3.0-or-later
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import St from 'gi://St';
import Pango from 'gi://Pango';
import * as Slider from 'resource:///org/gnome/shell/ui/slider.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';
import {ServerProxy} from './serverProxy.js';
import {menuModel} from './panelModel.js';

export class ApricusPanelIndicator {
    constructor(extension) {
        try {
            this._build(extension);
        } catch (error) {
            this.destroy();
            throw error;
        }
    }

    _build(extension) {
        this._button = new PanelMenu.Button(0.0, 'Apricus');
        this._button.add_child(new St.Icon({
            gicon: Gio.FileIcon.new(extension.dir.get_child('apricus-symbolic.svg')),
            style_class: 'system-status-icon',
        }));
        this._title = new PopupMenu.PopupImageMenuItem('Apricus', 'video-x-generic-symbolic',
            {reactive: false, can_focus: false});
        this._title.label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._title.label.set_style('max-width: 280px; font-weight: bold;');
        this._button.menu.addMenuItem(this._title);
        this._status = new PopupMenu.PopupMenuItem('', {reactive: false, can_focus: false});
        this._status.label.set_style('max-width: 320px;');
        this._button.menu.addMenuItem(this._status);
        this._button.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._action = this._addAction(_('Resume'), 'media-playback-start-symbolic', () => {
            const model = menuModel(this._proxy.status, this._proxy.pending);
            if (model.method)
                this._proxy.command(model.method);
        });
        this._stop = this._addAction(_('Stop'), 'media-playback-stop-symbolic',
            () => this._proxy.command('stop_playback'));
        this._next = this._addAction(_('Next'), 'media-skip-forward-symbolic',
            () => this._proxy.command('panel_next'));
        this._audioSeparator = new PopupMenu.PopupSeparatorMenuItem();
        this._button.menu.addMenuItem(this._audioSeparator);
        this._audio = new PopupMenu.PopupSwitchMenuItem(_('Audio'), true);
        this._button.menu.addMenuItem(this._audio);
        this._audio.connect('toggled', (_item, enabled) => {
            if (!this._rendering)
                this._proxy.command('panel_mute', !enabled);
        });
        this._volumeRow = new PopupMenu.PopupBaseMenuItem({activate: false});
        this._volumeIcon = new St.Icon({icon_name: 'audio-volume-high-symbolic',
            style_class: 'popup-menu-icon'});
        this._volumeRow.add_child(this._volumeIcon);
        this._slider = new Slider.Slider(0);
        this._slider.accessible_name = _('Volume');
        this._slider.x_expand = true;
        this._volumeRow.add_child(this._slider);
        this._dragging = false;
        this._slider.connect('drag-begin', () => {
            this._dragging = true;
        });
        this._slider.connect('drag-end', () => {
            this._dragging = false;
            this._flushVolume();
        });
        this._slider.connect('notify::value', () => {
            if (this._rendering)
                return;
            if (this._volumeTimer)
                GLib.source_remove(this._volumeTimer);
            const generation = this._proxy.generation;
            this._volumeGeneration = generation;
            this._volumeTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 120, () => {
                this._volumeTimer = 0;
                this._sendVolumeNow();
                return GLib.SOURCE_REMOVE;
            });
        });
        this._button.menu.addMenuItem(this._volumeRow);
        this._webSeparator = new PopupMenu.PopupSeparatorMenuItem();
        this._button.menu.addMenuItem(this._webSeparator);
        this._interact = this._addAction(_('Interact with webpage'), 'web-browser-symbolic',
            () => this._proxy.command('web_interact'));
        this._button.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._open = this._addAction(_('Open Apricus'), 'preferences-system-symbolic', () => this._openApp());
        this._proxy = new ServerProxy(() => this._render());
        this._menuId = this._button.menu.connect('open-state-changed', (_menu, open) => {
            this._stopRefresh();
            this._proxy.setObserving(open);
            if (open) {
                // Renew the server's short observation lease only while open.
                this._refreshId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 10, () => {
                    this._proxy.refresh();
                    return GLib.SOURCE_CONTINUE;
                });
            }
        });
        Main.panel.addToStatusArea(`${extension.uuid}-controls`, this._button);
        this._render();
    }

    _sendVolumeNow() {
        if (this._volumeGeneration === this._proxy.generation)
            this._proxy.command('panel_volume', Math.round(this._slider.value * 100));
    }

    _flushVolume() {
        // Released: apply the final position at once instead of waiting.
        if (!this._volumeTimer)
            return;
        GLib.source_remove(this._volumeTimer);
        this._volumeTimer = 0;
        this._sendVolumeNow();
    }

    _addAction(label, icon, callback) {
        const item = new PopupMenu.PopupImageMenuItem(label, icon);
        item.connect('activate', callback);
        this._button.menu.addMenuItem(item);
        return item;
    }

    _render() {
        if (!this._proxy)
            return;
        const proxy = this._proxy;
        const model = menuModel(proxy.status, proxy.pending);
        const states = {playing: _('Playing'), paused: _('Paused'),
            stopped: _('Stopped'), unavailable: _('Apricus unavailable'), error: _('Playback error')};
        const reasons = {fullscreen: _('Fullscreen'), maximized: _('Maximized window'),
            screen_locked: _('Screen locked'), extension_lost: _('Extension disconnected')};
        let text = states[model.state];
        if (proxy.status && !proxy.status.has_source)
            text = _('No wallpaper selected');
        else if (model.reasons.length && proxy.status?.desired === 'paused')
            text = _('Paused automatically: %s').format(model.reasons.map(r => reasons[r]).join(', '));
        else if (model.transitioning)
            text = _('Updating playback…');
        if (proxy.problem)
            text = proxy.problem === 'command' ? _('Command failed; try again') : _('Status unavailable; open Apricus');
        if (proxy.pending)
            text = _('Updating playback…');
        this._status.label.text = text;
        this._button.accessible_name = `Apricus: ${text}`;
        this._action.label.text = model.action === 'pause' ? _('Pause') : _('Resume');
        this._action.setIcon(model.action === 'pause' ? 'media-playback-pause-symbolic' : 'media-playback-start-symbolic');
        const status = proxy.status;
        const enhanced = status?.controls_version === 2;
        const audio = enhanced && ['MODE_VIDEO', 'MODE_STREAM'].includes(status.mode) &&
            status.has_audio !== false;
        this._title.label.text = status?.title || 'Apricus';
        this._title.setIcon(status?.mode === 'MODE_WEBPAGE' ? 'web-browser-symbolic' :
            status?.mode === 'MODE_PLAYLIST' ? 'view-list-symbolic' : 'video-x-generic-symbolic');
        this._next.visible = enhanced && status.mode === 'MODE_PLAYLIST';
        this._next.setSensitive(Boolean(status?.can_next) && !proxy.pending);
        this._audioSeparator.visible = audio;
        this._audio.visible = audio;
        this._volumeRow.visible = audio;
        this._rendering = true;
        this._audio.label.text = status?.auto_muted ? _('Audio (automatically muted)') : _('Audio');
        this._audio.setToggleState(!status?.muted);
        this._audio.setSensitive(audio && !proxy.pending);
        // Never move the knob under the user's finger: the server value lags
        // behind the drag and would make it jump back.
        if (!this._volumeTimer && !this._dragging)
            this._slider.value = (status?.volume ?? 50) / 100;
        this._slider.reactive = audio;
        this._slider.can_focus = audio;
        this._volumeIcon.icon_name = status?.muted || status?.auto_muted ?
            'audio-volume-muted-symbolic' : 'audio-volume-high-symbolic';
        this._slider.accessible_name = status?.auto_muted ? _('Volume (automatically muted)') : _('Volume');
        this._rendering = false;
        this._webSeparator.visible = enhanced && status.mode === 'MODE_WEBPAGE';
        this._interact.visible = enhanced && status.mode === 'MODE_WEBPAGE';
        this._interact.setSensitive(Boolean(status?.can_interact) && !proxy.pending);
        this._action.setSensitive(Boolean(model.method));
        this._stop.setSensitive(model.stop);
        this._open.setSensitive(!proxy.pending);
    }

    _openApp() {
        if (this._proxy.available) {
            this._proxy.command('show_gui');
            return;
        }
        // Native/Flatpak use the same ID; snapd prefixes exported launchers.
        const app = ['io.github.fabx_dev.Apricus.desktop',
            'apricus_apricus.desktop'].map(id => GioUnix.DesktopAppInfo.new(id)).find(Boolean);
        try {
            if (!app || !app.launch([], global.create_app_launch_context(0, -1)))
                throw new Error('Launcher unavailable');
        } catch (_error) {
            this._status.label.text = _('Unable to open Apricus');
        }
    }

    _stopRefresh() {
        if (this._refreshId)
            GLib.source_remove(this._refreshId);
        this._refreshId = 0;
    }

    destroy() {
        this._stopRefresh();
        if (this._volumeTimer)
            GLib.source_remove(this._volumeTimer);
        this._volumeTimer = 0;
        this._proxy?.destroy();
        this._proxy = null;
        if (this._menuId)
            this._button.menu.disconnect(this._menuId);
        this._button?.destroy();
    }
}
