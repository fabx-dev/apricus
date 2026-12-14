// SPDX-License-Identifier: GPL-3.0-or-later
import Clutter from 'gi://Clutter';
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

// Fixed width: the menu must not grow or shrink when the status text changes.
const CARD_STYLE = 'width: 22em; height: 9.5em; border-radius: 14px; padding: 8px; ' +
    'background-color: #2b3040;';
const CARD_INFO_STYLE = 'background-color: rgba(0,0,0,0.55); border-radius: 10px; padding: 6px 10px;';
const TIME_STYLE = 'font-size: 0.85em; min-width: 3.2em; color: rgba(255,255,255,0.75);';
const SEEK_MODES = ['MODE_VIDEO', 'MODE_STREAM', 'MODE_PLAYLIST'];

function formatTime(seconds) {
    // The small epsilon absorbs float error from fraction * duration.
    const total = Math.max(0, Math.floor(seconds + 1e-6));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = String(total % 60).padStart(2, '0');
    return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}
const MODE_LABEL = {MODE_VIDEO: 'Video', MODE_STREAM: 'Streaming', MODE_PLAYLIST: 'Playlist',
    MODE_WEBPAGE: 'Web page'};

// Only absolute local thumbnails from a thumbnail cache (freedesktop, or Apricus's own
// stream and page caches) are ever used as a
// background; anything else is ignored (the card keeps its plain colour).
function safeThumb(path) {
    return typeof path === 'string' && path.length <= 1024 && path.startsWith('/') &&
        /\/(thumbnails|stream-thumbs|panel-thumbs)\//.test(path) && path.endsWith('.png') &&
        !path.split('/').includes('..');
}
function artStyle(base, path) {
    return safeThumb(path) ?
        `${base} background-image: url("file://${encodeURI(path)}"); background-size: cover; background-position: center;` :
        base;
}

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
        this._icon = new St.Icon({
            gicon: Gio.FileIcon.new(extension.dir.get_child('apricus-symbolic.svg')),
            style_class: 'system-status-icon',
        });
        // Status dot on the corner of the icon: green playing, yellow paused, red error.
        this._dot = new St.Widget({visible: false, x_align: Clutter.ActorAlign.END,
            y_align: Clutter.ActorAlign.END, translation_x: 3, translation_y: 3});
        this._iconBox = new St.Widget({layout_manager: new Clutter.BinLayout()});
        this._iconBox.add_child(this._icon);
        this._iconBox.add_child(this._dot);
        this._button.add_child(this._iconBox);
        this._button.connect('captured-event', (_actor, event) => this._onPanelEvent(event));
        // Now-playing card: thumbnail background, mode chip, title, status.
        this._cardItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        this._cardArt = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true, style: CARD_STYLE});
        this._cardArt.add_child(new St.Widget({y_expand: true}));
        const info = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true, style: CARD_INFO_STYLE});
        this._mode = new St.Label({text: '', style: 'font-size: 0.8em; color: rgba(255,255,255,0.75);'});
        this._title = new St.Label({text: 'Apricus', style: 'font-weight: bold; font-size: 1.15em; color: white;'});
        this._title.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._status = new St.Label({text: '', style: 'font-size: 0.9em; color: rgba(255,255,255,0.85);'});
        this._status.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        info.add_child(this._mode);
        info.add_child(this._title);
        info.add_child(this._status);
        this._cardArt.add_child(info);
        this._cardItem.add_child(this._cardArt);
        this._button.menu.addMenuItem(this._cardItem);
        // Seek bar: only for media that can be sought (not live streams).
        this._seekRow = new PopupMenu.PopupBaseMenuItem({activate: false});
        this._elapsed = new St.Label({text: '0:00', y_align: Clutter.ActorAlign.CENTER, style: TIME_STYLE});
        this._seek = new Slider.Slider(0);
        this._seek.accessible_name = _('Position');
        this._seek.x_expand = true;
        this._remaining = new St.Label({text: '-0:00', y_align: Clutter.ActorAlign.CENTER,
            style: `${TIME_STYLE} text-align: right;`});
        for (const child of [this._elapsed, this._seek, this._remaining])
            this._seekRow.add_child(child);
        this._seekDragging = false;
        this._seekHoldUntil = 0;
        this._seekBase = null;
        this._seek.connect('drag-begin', () => {
            this._seekDragging = true;
        });
        this._seek.connect('drag-end', () => {
            this._seekDragging = false;
            this._commitSeek();
        });
        this._seek.connect('notify::value', () => {
            if (this._rendering)
                return;
            this._showSeekTime(this._seek.value);
            if (this._seekDragging)
                return;
            // Keyboard or a plain click on the bar: send after a short pause.
            if (this._seekTimer)
                GLib.source_remove(this._seekTimer);
            this._seekTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
                this._seekTimer = 0;
                this._commitSeek();
                return GLib.SOURCE_REMOVE;
            });
        });
        this._seekRow.visible = false;
        this._button.menu.addMenuItem(this._seekRow);
        // Round transport buttons.
        this._controlsItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        this._controls = new St.BoxLayout({x_expand: true, x_align: Clutter.ActorAlign.CENTER,
            style: 'spacing: 14px; padding: 4px 0;'});
        this._stop = this._circle(_('Stop'), 'media-playback-stop-symbolic',
            () => this._proxy.command('stop_playback'));
        this._action = this._circle(_('Resume'), 'media-playback-start-symbolic', () => {
            const model = menuModel(this._proxy.status, this._proxy.pending);
            if (model.method)
                this._proxy.command(model.method);
        }, true);
        this._prev = this._circle(_('Previous'), 'media-skip-backward-symbolic',
            () => this._proxy.command('panel_prev'));
        this._next = this._circle(_('Next'), 'media-skip-forward-symbolic',
            () => this._proxy.command('panel_next'));
        for (const button of [this._prev, this._stop, this._action, this._next])
            this._controls.add_child(button);
        this._controlsItem.add_child(this._controls);
        this._button.menu.addMenuItem(this._controlsItem);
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
        // Same row shape as the seek bar: fixed lead, slider, fixed trail, so the two bars line up.
        const lead = new St.BoxLayout({style: 'min-width: 3.2em;'});
        lead.add_child(this._volumeIcon);
        this._volumeRow.add_child(lead);
        this._slider = new Slider.Slider(0);
        this._slider.accessible_name = _('Volume');
        this._slider.x_expand = true;
        this._volumeRow.add_child(this._slider);
        this._volumeValue = new St.Label({text: '', y_align: Clutter.ActorAlign.CENTER,
            style: `${TIME_STYLE} text-align: right;`});
        this._volumeRow.add_child(this._volumeValue);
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
            this._volumeValue.text = `${Math.round(this._slider.value * 100)}`;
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
        // Mode-specific options: shuffle for playlists, interact and reload for web pages.
        this._optionsSeparator = new PopupMenu.PopupSeparatorMenuItem();
        this._button.menu.addMenuItem(this._optionsSeparator);
        this._shuffle = new PopupMenu.PopupSwitchMenuItem(_('Shuffle'), false);
        this._button.menu.addMenuItem(this._shuffle);
        this._shuffle.connect('toggled', (_item, enabled) => {
            if (!this._rendering)
                this._proxy.command('panel_shuffle', enabled);
        });
        this._interact = this._addAction(_('Interact with webpage'), 'web-browser-symbolic',
            () => this._proxy.command('web_interact'));
        this._reload = this._addAction(_('Reload page'), 'view-refresh-symbolic',
            () => this._proxy.command('panel_reload_page'));
        this._upcomingSeparator = new PopupMenu.PopupSeparatorMenuItem(_('Up next'));
        this._button.menu.addMenuItem(this._upcomingSeparator);
        this._upcoming = new PopupMenu.PopupMenuSection();
        this._button.menu.addMenuItem(this._upcoming);
        this._upcomingShown = null;
        this._sourcesSeparator = new PopupMenu.PopupSeparatorMenuItem();
        this._button.menu.addMenuItem(this._sourcesSeparator);
        this._recentMenu = new PopupMenu.PopupSubMenuMenuItem(_('Recent'));
        this._button.menu.addMenuItem(this._recentMenu);
        this._recentShown = null;
        this._pauseMenu = new PopupMenu.PopupSubMenuMenuItem(_('Pause for…'));
        for (const [label, minutes] of [[_('30 minutes'), 30], [_('1 hour'), 60], [_('2 hours'), 120],
            [_('Until tomorrow'), -1]])
            this._pauseMenu.menu.addAction(label, () => this._proxy.command('panel_pause_for', minutes));
        this._button.menu.addMenuItem(this._pauseMenu);
        this._button.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._open = this._addAction(_('Open Apricus'), 'preferences-system-symbolic', () => this._openApp());
        this._proxy = new ServerProxy(() => this._render());
        this._menuId = this._button.menu.connect('open-state-changed', (_menu, open) => {
            this._stopRefresh();
            this._proxy.setObserving(open);
            if (open) {
                this._seekTickId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
                    this._applySeek();
                    return GLib.SOURCE_CONTINUE;
                });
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

    _now() {
        return GLib.get_monotonic_time() / 1000;
    }

    _renderSeek(status, enhanced) {
        const duration = status?.duration ?? 0;
        const show = Boolean(enhanced && status.seekable === true && duration > 0 &&
            SEEK_MODES.includes(status.mode));
        this._seekRow.visible = show;
        if (!show) {
            this._seekBase = null;
            return;
        }
        // Keep the local position while the user is steering or just steered:
        // the server's value lags behind and would make the knob jump back.
        if (!this._seekDragging && this._now() >= this._seekHoldUntil)
            this._seekBase = {elapsed: status.elapsed ?? 0, duration, at: this._now(),
                playing: status.state === 'playing' && status.desired !== 'paused'};
        this._applySeek();
    }

    _applySeek() {
        const base = this._seekBase;
        if (!base || this._seekDragging || !this._seekRow.visible)
            return;
        const advance = base.playing ? (this._now() - base.at) / 1000 : 0;
        const elapsed = Math.min(base.duration, base.elapsed + advance);
        const was = this._rendering;
        this._rendering = true;
        this._seek.value = elapsed / base.duration;
        this._rendering = was;
        this._showSeekTime(elapsed / base.duration);
    }

    _showSeekTime(fraction) {
        const duration = this._seekBase?.duration ?? 0;
        const elapsed = fraction * duration;
        this._elapsed.text = formatTime(elapsed);
        this._remaining.text = `-${formatTime(duration - elapsed)}`;
    }

    _commitSeek() {
        if (!this._seekBase)
            return;
        const fraction = Math.max(0, Math.min(1, this._seek.value));
        // Rebase locally and hold the server's value off for a moment.
        this._seekBase = {...this._seekBase, elapsed: fraction * this._seekBase.duration, at: this._now()};
        this._seekHoldUntil = this._now() + 2500;
        this._proxy.command('panel_seek', Math.round(fraction * 1000));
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

    _circle(label, icon, callback, primary = false) {
        const size = 18;
        const button = new St.Button({
            style_class: 'icon-button',
            style: primary ? 'background-color: #e95420; color: white; padding: 11px;' : 'padding: 11px;',
            can_focus: true, reactive: true, track_hover: true,
            accessible_name: label,
            child: new St.Icon({icon_name: icon, icon_size: size}),
        });
        button.connect('clicked', callback);
        return button;
    }

    _setEnabled(button, enabled) {
        button.reactive = Boolean(enabled);
        button.can_focus = Boolean(enabled);
        button.opacity = enabled ? 255 : 90;
    }

    _onPanelEvent(event) {
        const type = event.type();
        if (type === Clutter.EventType.BUTTON_PRESS && event.get_button() === 2) {
            // Middle click: pause or resume without opening the menu.
            const model = menuModel(this._proxy.status, this._proxy.pending);
            if (model.method)
                this._proxy.command(model.method);
            return Clutter.EVENT_STOP;
        }
        if (type === Clutter.EventType.SCROLL) {
            const status = this._proxy.status;
            if (!(status?.controls_version === 2 && ['MODE_VIDEO', 'MODE_STREAM'].includes(status.mode) &&
                status.has_audio !== false))
                return Clutter.EVENT_PROPAGATE;
            let step = 0;
            const direction = event.get_scroll_direction();
            if (direction === Clutter.ScrollDirection.UP)
                step = 5;
            else if (direction === Clutter.ScrollDirection.DOWN)
                step = -5;
            else if (direction === Clutter.ScrollDirection.SMOOTH)
                step = event.get_scroll_delta()[1] < 0 ? 5 : -5;
            if (!step)
                return Clutter.EVENT_PROPAGATE;
            const volume = Math.max(0, Math.min(100, (this._pendingScrollVolume ?? status.volume) + step));
            this._pendingScrollVolume = volume;
            this._proxy.command('panel_volume', volume);
            if (this._scrollReset)
                GLib.source_remove(this._scrollReset);
            this._scrollReset = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 800, () => {
                this._scrollReset = 0;
                this._pendingScrollVolume = null;
                return GLib.SOURCE_REMOVE;
            });
            return Clutter.EVENT_STOP;
        }
        return Clutter.EVENT_PROPAGATE;
    }

    _renderRecents(items) {
        const key = JSON.stringify(items);
        if (key === this._recentShown)
            return;
        this._recentShown = key;
        this._recentMenu.menu.removeAll();
        for (const entry of items)
            this._recentMenu.menu.addAction(entry.title || _('Untitled'),
                () => this._proxy.command('panel_play_recent', entry.id));
    }

    _renderUpcoming(items) {
        const key = JSON.stringify(items);
        if (key === this._upcomingShown)
            return;
        this._upcomingShown = key;
        this._upcoming.removeAll();
        for (const entry of items) {
            const row = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
            const box = new St.BoxLayout({x_expand: true, style: 'spacing: 10px;'});
            box.add_child(new St.Widget({
                style: artStyle('width: 3.2em; height: 1.8em; border-radius: 6px; background-color: #3a3f4f;',
                    entry.thumb),
            }));
            const label = new St.Label({text: entry.title, y_align: Clutter.ActorAlign.CENTER,
                x_expand: true});
            label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
            box.add_child(label);
            row.add_child(box);
            this._upcoming.addMenuItem(row);
        }
    }

    _addAction(label, icon, callback) {
        const item = new PopupMenu.PopupImageMenuItem(label, icon);
        item.connect('activate', callback);
        this._button.menu.addMenuItem(item);
        return item;
    }

    _render() {
        // A late status callback can arrive after teardown has begun.
        if (!this._proxy || this._destroyed)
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
        if (proxy.status?.paused_until > 0 && model.state === 'paused') {
            const until = GLib.DateTime.new_from_unix_local(proxy.status.paused_until);
            text = _('Paused until %s').format(until.format('%H:%M'));
        }
        if (proxy.problem)
            text = proxy.problem === 'command' ? _('Command failed; try again') : _('Status unavailable; open Apricus');
        if (proxy.pending)
            text = _('Updating playback…');
        this._status.text = text;
        this._button.accessible_name = `Apricus: ${text}`;
        this._action.accessible_name = model.action === 'pause' ? _('Pause') : _('Resume');
        this._action.child.icon_name = model.action === 'pause' ?
            'media-playback-pause-symbolic' : 'media-playback-start-symbolic';
        this._icon.opacity = ['stopped', 'unavailable'].includes(model.state) ? 120 : 255;
        const dot = {playing: '#33d17a', paused: '#f5c211', error: '#ff7b63'}[model.state];
        this._dot.visible = Boolean(dot);
        if (dot)
            this._dot.set_style(`width: 6px; height: 6px; border-radius: 5px; background-color: ${dot}; ` +
                'border: 1px solid rgba(0, 0, 0, 0.85);');
        const status = proxy.status;
        const enhanced = status?.controls_version === 2;
        const audio = enhanced && ['MODE_VIDEO', 'MODE_STREAM'].includes(status.mode) &&
            status.has_audio !== false;
        this._title.text = status?.title || 'Apricus';
        let chip = MODE_LABEL[status?.mode] ? _(MODE_LABEL[status.mode]) : '';
        if (status?.mode === 'MODE_PLAYLIST' && status.position && status.total)
            chip = _('Playlist · %s of %s').format(status.position, status.total);
        this._mode.text = chip;
        this._cardArt.set_style(artStyle(CARD_STYLE, status?.thumb));
        const upcoming = enhanced && status.mode === 'MODE_PLAYLIST' ? (status.upcoming ?? []) : [];
        this._upcomingSeparator.visible = upcoming.length > 0;
        (this._upcoming.actor ?? this._upcoming.box).visible = upcoming.length > 0;
        this._renderUpcoming(upcoming);
        const recents = enhanced ? (status.recents ?? []) : [];
        this._recentMenu.visible = recents.length > 0;
        this._renderRecents(recents);
        this._recentMenu.setSensitive(!proxy.pending);
        this._pauseMenu.visible = enhanced && Boolean(status.has_source);
        this._sourcesSeparator.visible = this._recentMenu.visible || this._pauseMenu.visible;
        this._pauseMenu.setSensitive(model.stop && !proxy.pending);
        this._prev.visible = enhanced && status.mode === 'MODE_PLAYLIST';
        this._setEnabled(this._prev, Boolean(status?.can_prev) && !proxy.pending);
        this._shuffle.visible = enhanced && status.mode === 'MODE_PLAYLIST';
        this._next.visible = enhanced && status.mode === 'MODE_PLAYLIST';
        this._setEnabled(this._next, Boolean(status?.can_next) && !proxy.pending);
        this._audioSeparator.visible = audio;
        this._audio.visible = audio;
        this._volumeRow.visible = audio;
        this._renderSeek(status, enhanced);
        this._rendering = true;
        this._shuffle.setToggleState(Boolean(status?.shuffle));
        this._shuffle.setSensitive(!proxy.pending);
        this._audio.label.text = status?.auto_muted ? _('Audio (automatically muted)') : _('Audio');
        this._audio.setToggleState(!status?.muted);
        this._audio.setSensitive(audio && !proxy.pending);
        // Never move the knob under the user's finger: the server value lags
        // behind the drag and would make it jump back.
        if (!this._volumeTimer && !this._dragging) {
            this._slider.value = (status?.volume ?? 50) / 100;
            this._volumeValue.text = `${status?.volume ?? 50}`;
        }
        this._slider.reactive = audio;
        this._slider.can_focus = audio;
        this._volumeIcon.icon_name = status?.muted || status?.auto_muted ?
            'audio-volume-muted-symbolic' : 'audio-volume-high-symbolic';
        this._slider.accessible_name = status?.auto_muted ? _('Volume (automatically muted)') : _('Volume');
        this._rendering = false;
        this._optionsSeparator.visible = enhanced && ['MODE_PLAYLIST', 'MODE_WEBPAGE'].includes(status.mode);
        this._interact.visible = enhanced && status.mode === 'MODE_WEBPAGE';
        this._reload.visible = enhanced && status.mode === 'MODE_WEBPAGE';
        this._reload.setSensitive(Boolean(status?.can_reload) && !proxy.pending);
        this._interact.setSensitive(Boolean(status?.can_interact) && !proxy.pending);
        this._setEnabled(this._action, Boolean(model.method));
        this._setEnabled(this._stop, model.stop);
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
            this._status.text = _('Unable to open Apricus');
        }
    }

    _stopRefresh() {
        if (this._seekTickId)
            GLib.source_remove(this._seekTickId);
        this._seekTickId = 0;
        if (this._refreshId)
            GLib.source_remove(this._refreshId);
        this._refreshId = 0;
    }

    destroy() {
        this._destroyed = true;
        this._stopRefresh();
        if (this._volumeTimer)
            GLib.source_remove(this._volumeTimer);
        this._volumeTimer = 0;
        if (this._seekTimer)
            GLib.source_remove(this._seekTimer);
        this._seekTimer = 0;
        if (this._scrollReset)
            GLib.source_remove(this._scrollReset);
        this._scrollReset = 0;
        this._proxy?.destroy();
        this._proxy = null;
        if (this._menuId)
            this._button.menu.disconnect(this._menuId);
        this._button?.destroy();
    }
}
