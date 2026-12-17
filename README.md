<p align="center"><img src="res/apricus-banner.jpg" width="100%" alt="Apricus: live wallpapers for GNOME. The video library and the top-bar panel over a lake wallpaper."></p>

<h1 align="center">Apricus</h1>

<p align="center"><strong>Live wallpaper for the GNOME desktop on Linux — local videos, playlists, streams and web pages.</strong></p>
<p align="center"><em>Apricus (lat.) — sunny, warmed by the sun.</em></p>

<p align="center">
  <a href="https://github.com/fabx-dev/apricus/releases"><img src="https://img.shields.io/github/v/release/fabx-dev/apricus?label=release&color=blue" alt="Latest Release"></a>
  <a href="https://github.com/fabx-dev/apricus/actions/workflows/ci.yml"><img src="https://github.com/fabx-dev/apricus/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://snapcraft.io/apricus"><img alt="Snap Store" src="https://snapcraft.io/apricus/badge.svg" /></a>
  <br>
  <a href="COPYING"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue" alt="License: GPL-3.0-or-later"></a>
  <img src="https://img.shields.io/badge/GTK4%20%2B%20Libadwaita-GNOME-4A86CF?logo=gnome&logoColor=white" alt="GTK4 + Libadwaita">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
</p>

---

Apricus turns your GNOME desktop background into a living canvas: a local clip, a looping playlist, a live stream, or an interactive web page. It is a community fork of [Hidamari](https://github.com/jeffshee/hidamari), rebuilt around a GTK4 + Libadwaita control center, a server-owned playback policy engine, and a GNOME Shell integration that adds window awareness and a control panel in the top bar on Wayland.

Why Apricus:

- Native GTK4 control center with Library, Playlist, Now Playing, Streaming, Web Page and Settings workspaces.
- A control panel in the GNOME top bar: now-playing card with thumbnail, transport, volume, recent sources and a timed pause.
- Playback Policy Engine: manual Pause and Stop persist and are never cleared by automation; playback resumes only when the current policy permits it.
- Window awareness on GNOME Wayland: pause or mute when a window is fullscreen or maximized, applied immediately.
- Per-monitor wallpaper selection, static-frame login continuity, and six interface languages (English, Italian, German, French, Spanish, Japanese).

---

## Features

- **Local video wallpapers** from your video folder, with asynchronous thumbnails and per-monitor selection.
- **Looping playlists**: rows with thumbnail, title and length, drag and drop (or Alt+Up/Down) to reorder, shuffle, undo, and an explicit **Apply** that tells you when the queue has unapplied changes.
- **Streams**: YouTube, Twitch, live and direct video links, with a 10-second preview, favorites and recent history. Native packages bundle Deno and yt-dlp; some YouTube videos may not play reliably (see [Compatibility](#compatibility-and-limitations)).
- **Video quality and local cache** for YouTube: choose Automatic, 720p, 1080p or the highest available; the last two videos are saved automatically, at each quality used. Live streams are not saved.
- **Web pages**: any URL or local `.html` file as wallpaper, with favorites, recent history and an Inspiration gallery. **Interact with webpage** lets you use the running page and then hand it back to the desktop.
- **Multi-monitor**: deterministic per-monitor selection, including identical models.
- **Now Playing**: live status, Play/Pause and Stop, volume and mute (when the media has audio), media details and the videos coming up next.
- **Policy automation**: pause or mute when a window is fullscreen or maximized, configurable in Settings.
- **Static wallpaper**: keep the last video frame as the desktop background when the video is not running.
- **Start at login**: optionally start the wallpaper service when you log in, without opening the control center.
- **GNOME Shell integration**: the companion extension `apricus-integration@fabx-dev` keeps the wallpaper below desktop icons and application windows, reports window state to the policy engine and provides the top-bar panel.

### Top-bar panel

With the GNOME extension enabled, an Apricus icon appears in the top bar. A small dot shows the state (green playing, yellow paused, red error).

<p align="center"><img src="res/apricus-2-panel.png" width="380" alt="The Apricus top-bar menu open: now-playing card with thumbnail, playback controls, shuffle, the videos up next, recent sources and timed pause (Italian interface)."></p>

- **Now-playing card** with the thumbnail of the current video, stream or web page, its title and the source type (for playlists, the position in the queue).
- **Round controls**: Previous, Stop, Pause/Resume and Next (the playlist ones only for playlists).
- **Volume** and **Audio** switch, only shown when the media has an audio track.
- **Shuffle** for playlists, **Interact with webpage** and **Reload page** for web pages.
- **Up next**: the videos that follow in the playlist.
- **Recent**: switch back to one of the last streams, web pages or videos.
- **Pause for…**: pause for 30 minutes, 1 or 2 hours, or until tomorrow at 07:00; the wallpaper resumes by itself, and any manual Pause, Resume or Stop cancels the timer.
- **Gestures on the icon**: middle click pauses or resumes, the mouse wheel changes the volume.

The panel only offers a fixed set of commands: it never sends file paths or addresses to Apricus, it names a recent source by an id that Apricus itself listed.

---

## What's new

The latest release is **2.3.1**. Highlights since 2.1:

- **2.3.x** — the new top-bar panel described above, with thumbnails for videos, streams and web pages; the extension update popup now appears at every start until the extension is updated; the extension installer warns when GNOME is set to ignore all user extensions.
- **2.2** — every tab reviewed for clarity: same header, empty states, a rebuilt Playlist, a Library with a clear folder card and an **Apply** bar, a complete keyboard-and-mouse shortcuts guide in Settings.
- **2.1.x** — Flatpak builds again and works like the Snap (panel, window detection, web interaction); guided two-step extension setup for Snap and Flatpak.

See [CHANGELOG.md](CHANGELOG.md) for every change. The 2.1.0 notes (playback controls, policy engine, GNOME Wayland integration) are kept in [RELEASE_NOTES_2.1.0.md](RELEASE_NOTES_2.1.0.md).

---

## Screenshots

The control center in dark style, with public-domain and CC0 videos from Wikimedia Commons as sample content.

<table>
<tr>
<td width="50%" align="center"><img src="res/apricus-2-now-playing.png" alt="Now Playing"><br><sub>Now Playing</sub></td>
<td width="50%" align="center"><img src="res/apricus-2-library.png" alt="Library"><br><sub>Library</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="res/apricus-2-playlist.png" alt="Playlist"><br><sub>Playlist</sub></td>
<td width="50%" align="center"><img src="res/apricus-2-streaming.png" alt="Streaming"><br><sub>Streaming</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="res/apricus-2-webpage.png" alt="Web Page"><br><sub>Web Page</sub></td>
<td width="50%" align="center"><img src="res/apricus-2-settings.png" alt="Settings"><br><sub>Settings</sub></td>
</tr>
</table>

---

## Installation

Packages are published on [GitHub Releases](https://github.com/fabx-dev/apricus/releases) and, for the Snap, on the Snap Store. In the commands below replace `<version>` with the version you downloaded.

### Snap

```bash
sudo snap install apricus
```

The Snap is strict-confined and receives updates from the Store. It cannot write to the host's GNOME Shell extension directory, so the extension is set up from inside the app (see [GNOME integration](#gnome-integration)). Quit Apricus before a manual `snap refresh` so the update can replace the running processes.

### Debian / Ubuntu (`.deb`)

```bash
sudo apt install ./apricus_<version>_amd64.deb
```

Or build locally into `dist/`:

```bash
make deb
```

### Fedora / compatible distributions (`.rpm`)

The dependency and startup smoke test used **Fedora 43 with RPM Fusion free enabled**. Enable the matching free repository using the [RPM Fusion configuration instructions](https://rpmfusion.org/Configuration) before installing; stock Fedora repositories alone may not provide all VLC dependencies. This is not a visual GNOME Wayland certification on Fedora or a claim of validation on other compatible distributions.

```bash
sudo dnf install ./apricus-<version>-1.x86_64.rpm
```

Or build locally into `dist/`:

```bash
make rpm
```

### Flatpak

The bundles on the Releases page require Flatpak and the **GNOME Platform 50** runtime. Configure the user Flathub remote for runtime dependencies, then install each bundle:

```bash
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.gnome.Platform//50
flatpak install --user ./apricus-<version>.flatpak
flatpak install --user ./apricus-locale.flatpak
```

Apricus is not listed on Flathub; these are local bundles. Like the Snap, the Flatpak cannot install the host extension by itself: see [GNOME integration](#gnome-integration).

Or build locally from source with `flatpak-builder` installed and the user Flathub remote configured (pulls the GNOME 50 runtime/SDK and installs the resulting app):

```bash
make flatpak
```

### From source

Prerequisites per distribution are listed in [docs/dev.md](docs/dev.md).

```bash
git clone --recurse-submodules https://github.com/fabx-dev/apricus.git
cd apricus
make sync      # create/refresh uv environment (uses system PyGObject)
make install   # install into ~/.local (no sudo required)
make run       # launch in debug mode
```

---

## GNOME integration

GNOME Wayland sessions require **XWayland**: Apricus currently uses the X11 backend for its wallpaper player. Window-state awareness, the top-bar panel and direct webpage interaction additionally require the matching GNOME Shell extension. The tested visible session was GNOME Shell/Mutter 50.1 on Wayland; GNOME 49 and 51 are declared supported but not runtime-tested.

Apricus ships a companion extension, `apricus-integration@fabx-dev` (source in `gnome-extension/`). It:

- hosts wallpaper windows in the Shell background layer, below desktop icons and app windows;
- reports aggregate fullscreen/maximized state to the server over a dedicated, versioned channel;
- provides the top-bar panel, which can only run a closed set of commands;
- carries no playback policy logic.

### Setup

- **Native `.deb`/`.rpm`**: the extension is installed under `/usr/share/gnome-shell/extensions/` with the package; there is nothing to set up. Log out and back in after the first install or an update so the Shell loads it.
- **Snap and Flatpak**: a sandbox cannot write the host's extension directory, so Apricus guides you. On GNOME Wayland it offers to set the extension up the first time you open it, and **asks again at every start until the extension is up to date**. Choose **Install extension** (or **Update extension**) and follow the two steps in **Settings → GNOME extension**: run one command in a terminal (per-user, no `sudo`), then log out and back in. The extension turns on by itself, and the page shows only the step that applies.

Snap users can also run the installer shipped inside the Snap, with no source checkout, no ZIP and no `sudo`:

```sh
bash /snap/apricus/current/usr/share/apricus/gnome-extension/install-host.sh --enable
```

Run the same command again after updating the Snap to refresh the extension. It copies the extension into `~/.local/share/gnome-shell/extensions/` and marks it as enabled. From a source checkout you can also run `./gnome-extension/build-zip.sh`, then `./gnome-extension/install-host.sh --zip ./dist/apricus-integration@fabx-dev.zip --enable`.

GNOME Shell does not recognize a new or updated extension until the next login, so **log out and back in** after installing or updating it. To confirm, run `journalctl --user -g apricus-integration` and look for an `enabled, code revision …` line, or `gnome-extensions info apricus-integration@fabx-dev` (State: ACTIVE).

Removing Apricus never touches `~/.local/share/gnome-shell/extensions/`; disable and delete that directory manually if desired.

### Package differences

- **Native DEB/RPM**: window push, the panel and same-window web interaction with the matching extension on GNOME Wayland.
- **Flatpak**: the same features as the Snap. The bridge identifies the Shell through the extension's own connection, and the Shell matches the player's window by its sandboxed application id instead of a PID. Note that the current Flatpak also requests `--talk-name=org.freedesktop.Flatpak`, which allows running commands on the host; Apricus uses it to set the static wallpaper.
- **Strict Snap on Wayland**: window push, the panel and direct interaction arrive over a server-owned bridge; direct signal subscription stays unavailable under strict confinement.

---

## Usage

1. Open Apricus, pick a video in **Library** and apply it to one monitor or all monitors (double-click or Enter applies a video).
2. Build a queue in **Playlist**, review it, then **Apply**. Shuffle is a switch next to the list.
3. Use **Now Playing** for Play/Pause, Stop, volume/mute and media details, or the [top-bar panel](#top-bar-panel) without opening the app.
4. In **Settings**, choose pause and/or mute behavior for maximized/fullscreen windows; changes apply to the current window state immediately. The shortcuts guide lists every keyboard and mouse shortcut.
5. For streams, paste a link in **Streaming** and use **Try 10s** before applying; for web walls use **Web Page** or the Inspiration gallery.

**Interact with webpage** (Web Page tab or the panel) promotes the same running page without reloading it or opening a browser. Finish with the native Shell control **Done — Return to desktop** or the temporary shortcut shown on it. Ctrl+Alt+Tab reaches that accessible control, which you then activate; it does not end interaction by itself, and Esc alone stays available to the page. It needs a running, unpaused web wallpaper: manual Stop/Pause and automatic pause are never overridden. Focusing another application intentionally ends interaction. After an unconfirmed rollback the page is hidden for safety: apply it again to recover.

The preferred exit shortcut is **Super+Ctrl+Shift+F12**, with **Super+Ctrl+Shift+F11/F10** alternatives only if an earlier choice is already reserved. Existing bindings are never changed. **Super+Shift+Esc** belongs to Mutter's input-capture cancellation and is not used by Apricus. See the [web interaction acceptance report](docs/WEB_INTERACTION_ACCEPTANCE_2.1.0.md) for the original verification scope.

---

## Compatibility and limitations

| Area | Status |
|---|---|
| GNOME Wayland (Shell 50.1) | Supported and tested; native packages, Snap and Flatpak with the matching extension |
| GNOME 49 / 51 | Declared by the extension from static API review, not runtime-tested |
| X11 sessions | Existing behavior retained |
| Strict Snap on Wayland | Server-owned bridge; direct signals unavailable |
| Flatpak | Same features as the Snap; distributed as local bundles, not on Flathub |
| Detection + decision latency ≤ 500 ms | Not rigorously attested; the pre-pause fade was removed, but no final sensor-to-visible-pause bound is certified |
| YouTube streaming | Some videos exhibit intermittent audio/video stalls; unresolved known limitation, not a guaranteed service |
| Other desktops (KDE, XFCE, …) | Not claimed; GNOME is the supported target |

Other desktop environments are not validated. Icon stacking and static-wallpaper sync are GNOME-specific. KDE Plasma manages its own background surface and is not supported. Bundled yt-dlp is deliberately pinned per package; this is not a claim of identical streaming service behavior.

---

## Troubleshooting

- **The extension does not turn on after the install**: GNOME can be set to ignore every user extension. Check with `gsettings get org.gnome.shell disable-user-extensions`; if it prints `true`, run `gsettings set org.gnome.shell disable-user-extensions false`. The installer warns about this too. Then check `gnome-extensions info apricus-integration@fabx-dev`.
- **Apricus keeps asking to update the extension**: finish both steps (run the command, then log out and back in). The prompt stops once the installed version matches the one bundled with Apricus.
- **The panel is missing features** (thumbnails, Recent, Pause for…): the extension and the Apricus server need to be from the same release. Update the Snap/Flatpak and the extension, then log out and back in.
- **Wrong GUI launches (`~/.local/bin/apricus` shadows `/usr/bin/apricus`)**: an old per-user install takes precedence on `PATH`. Check with `which -a apricus` and `apricus --help` (the description reports the version), remove or update the stale `~/.local` copy, then launch the packaged binary explicitly while testing.
- **YouTube fails or stalls**: some videos may not play reliably due to streaming service restrictions or compatibility limitations. Bundled Deno/yt-dlp and the Streaming information button do not imply the issue is fixed.
- **Missing video deps**: install `vlc`, `ffmpeg`, `python3-vlc` and the GTK4/Libadwaita typelibs listed in `docs/dev.md`.
- **Flatpak cannot see videos**: it has read-only `xdg-videos` access; keep media under Videos or grant access with Flatseal.
- **After a Snap update Apricus does not restart**: quit Apricus first (and check no `apricus-server` or `apricus-player` process is left), then `sudo snap refresh apricus`.

---

## Development and contributing

```bash
make lint                    # ruff check src/
make format                  # ruff format src/
dbus-run-session -- uv run pytest tests/ -q   # headless test suite on a private session bus
```

The tests must run on a private session bus (`dbus-run-session`, as above) and never touch your real desktop settings. Extension tests run with `gjs -m tests/gjs/panel-menu.js` and `gjs -m tests/gjs/panel-controls.js`; they also run inside pytest.

Translation catalogs (`po/*.po`):

```bash
make pot
make update-po
```

Please keep the playback-policy behavior and its reservations intact, avoid new sandbox permissions without review, keep the panel's command set closed and validated on both ends, and do not present unverified platforms as supported. Suspend/resume handling is out of scope for now.

---

## Credits and license

- Author and maintainer: [fabx-dev](https://github.com/fabx-dev)
- Upstream project: [Hidamari](https://github.com/jeffshee/hidamari) by Jeff Shee
- License: GPL-3.0-or-later (see [COPYING](COPYING))
