# Changelog

## Unreleased

- GNOME extension v13, prepared for extensions.gnome.org: it carries its version in `version-name` (the site rewrites `version`), logs routine events at debug level, and `gnome-extension/build-zip.sh --store` builds the archive to upload.

## 2.3.1 — 2026-12-14

The GNOME extension is now version 12: update it with the two steps in Settings → GNOME extension (Snap/Flatpak), then log out and back in. Playback is unchanged.

- GNOME panel: the icon in the top bar gets a small status dot (green playing, yellow paused, red error) next to the usual symbol.
- GNOME panel: the card shows the thumbnail of a stream and of a web page (made once from the snapshot the web player already keeps). Streams show it once it is in the Streaming tab's cache.
- GNOME panel: an update that arrives after the panel is closed no longer logs an error.
- Extension update: the popup that asks you to update the GNOME extension now appears at every start until it is updated (it used to appear once per version and stayed silent with an old or incomplete installation record). It does not nag between updating and logging back in.
- The extension installer now warns, and records it, when GNOME is set to ignore all user extensions (the cause of an extension that "does not activate").
- Translations: the new popup in it, de, fr, es and ja (de, fr, es and ja not reviewed by native speakers).

## 2.3.0 — 2026-12-13

A new GNOME panel. The extension is now version 11: update it with the two steps in Settings → GNOME extension (Snap/Flatpak), then log out and back in. Playback is unchanged.

- GNOME panel: a now-playing card with the thumbnail of the current video or stream, its title and a chip with the source (Video, Streaming, Web page, or "Playlist · 2 of 5"). Round Stop, Pause/Resume and Next buttons, and the list of the next videos for playlists. The panel icon changes colour with the state (paused, error).
- GNOME panel gestures: middle click on the icon pauses or resumes, and the mouse wheel over the icon changes the volume (only when the media has audio).
- GNOME panel, new commands: **Recent** switches back to one of the last streams, web pages or videos; **Pause for…** pauses for 30 minutes, 1 or 2 hours, or until tomorrow at 07:00 and resumes by itself (any manual Pause, Resume or Stop cancels it); **Previous** and **Shuffle** for playlists; **Reload page** for web pages. The panel only names a recent entry by an id the server listed, never a path or an address.
- The panel keeps a fixed width: it no longer grows and shrinks when the status text changes, and the round buttons are the same size.
- Settings: the page now has the same width as the other tabs.
- Playlist: the status text is no longer replaced by an English message after a refresh.
- Library: the menu of Add to playlist is left-aligned.
- Translations: the new panel texts in it, de, fr, es and ja (de, fr, es and ja not reviewed by native speakers).

## 2.2.0 — 2026-12-13

A review of every tab for clarity. Playback is unchanged. The GNOME extension is now version 9: update it with the two steps in Settings → GNOME extension (Snap/Flatpak).

- GNOME panel: dragging the volume slider is smooth. The knob no longer jumps back while you drag, the menu no longer flips to "Updating playback…", and the last position is always applied.

- All tabs share the same header banner and layout.
- Library: the folder card (rescan, open, choose) is at the top, a fixed bar holds Add to playlist and Apply selected, double-click or Enter applies a video, and an empty state explains what to do. Play/Pause (already in Now Playing) and Quit are gone from this tab.
- Playlist: rebuilt as a list of rows (thumbnail, title, folder and length) with a visible Remove button, a menu to move or show in folder, drag and drop and Alt+Up/Down. Apply stays explicit: a bar shows the video count and total length, flags unapplied changes and enables Apply only when needed. The video playing now is marked. Shuffle is a switch that shows the saved setting (it always started off before).
- Now Playing: Up next now lists the videos after the current one instead of the first three; volume and mute are hidden for playlists and web pages.
- Streaming and Web Page: clearer layout, recent sources in their own group with Clear, one primary action per card.
- Settings: header banner and a complete keyboard and mouse shortcuts guide.
- Settings (Snap and Flatpak): after an Apricus update the GNOME extension stays old on the host and Settings used to say nothing. The update command now stays visible while the extension is active, and says "Update available" when the installed version is older than the bundled one.
- Translations: the five languages are in sync (it, de, fr, es, ja) and strings that were hard-coded in English (row menus, toasts) are now translated. The de, fr, es and ja texts have not been reviewed by native speakers.
## 2.1.4 — 2026-12-13

- Flatpak: the package builds again (CI now uses Flathub's flatpak-builder) and works like the Snap: GNOME panel, window-state detection (pause on maximized or fullscreen windows) and web-page interaction. Needs GNOME extension version 8.
- GNOME panel: the volume slider and the Audio switch only appear when the playing media has an audio track.
- GNOME extension updated to version 8. Snap and Flatpak users update it with the two steps in Settings → GNOME extension (run the command, log out and back in).

## 2.1.3 — 2026-12-13

- Settings: the GNOME extension section is now a guided two-step flow for Snap/Flatpak (open a terminal and run one command, then log out and back in). The installation files are prepared automatically, only the step that applies is shown, and the page refreshes by itself. The status line no longer carries shell commands.
- The extension installer enables the extension for the next login, so it no longer stays off after a first install.

## 2.1.2 — 2026-12-13

- Snap: the GNOME panel controls (status, pause/resume/stop, volume, mute, next, interact) now work with the strict Snap. The server answers them over the already approved GnomeBridge name, to the Shell only (same caller checks as the window and interaction channels), with a closed command set. No new Snap permissions. This needs the updated extension (integration revision 12, extension version 6): install it again and log out/in.
- A first-run dialog offers to install or update the GNOME extension on Snap/Flatpak, and the README documents a one-line copy of the extension for the Snap.

## 2.1.1 — 2026-12-12

- Fix YouTube streams that could not be resolved: update yt-dlp to 2026.12.6 and the yt-dlp-ejs challenge solver to 0.9.0 in the Snap, DEB, RPM and Flatpak packages (they were previously pinned to different versions).
- The minimum Python version is now 3.11 (required by the new yt-dlp). DEB/RPM require `python3 >= 3.11`.
- Streaming starts from a verified local cache: HLS-only YouTube sessions are remuxed to MPEG-TS, failed cache preparation falls back to progressive formats or direct playback, and a player/server deadlock while starting a stream is fixed.

## 2.1.0 — 2026-11-04

- Web Page: same-window interaction with Shell-owned Done and a temporary exit shortcut displayed on that control (prefer Super+Ctrl+Shift+F12, with conflict-checked F11/F10 alternatives); no browser or WebView replacement. Bounded visible strict-Snap acceptance passed on x14, followed by x15 status-message acceptance. Native and additional-platform coverage is separate.
- Flatpak 2.1.0 displays webpage wallpapers but does not support direct interaction: exact D-Bus name permissions alone do not reconcile rev8 host-PID binding with the sandbox PID namespace. No broad permissions or identity bypass were added.
- Preserve exact nullable GTK titles on interaction exit and clear obsolete healthy status reasons; runtime, playback and rev8 architecture remain unchanged.
- GNOME integration revision 8 avoids Mutter's reserved Super+Shift+Esc (cancel-input-capture) without changing system/user keybindings.
- GNOME integration revision 7: authenticated asynchronous interaction channel, generation-scoped rollback, minimized-window notifications and narrowly scoped focus protection. No new Snap permissions.

- M1: Now Playing panel with dynamic Play/Pause and separate Stop; persisted manual actions with precedence over automation.
- M2: Server-owned Playback Policy Engine with pause/mute preferences, playlist-aware behavior and immediate application to current state.
- M3: GNOME Shell extension revision 6 with `DesktopStateChanged` push channel, sender/sequence validation, reconnect reconciliation and safe freeze on loss.
- GUI pause/mute rows editable on capable GNOME Wayland with extension-requirement messaging; strict Snap uses the server-owned bridge for M3 push.
- Player D-Bus `data_source` type corrected to `a{ss}`; window-policy setters recompute current state without reloading player config.
- Now Playing Play/Pause button and action follow the effective playback state, not just the manual latch (auto-paused video offers Play, and Play resumes instead of silently adding a manual hold).
- Pause invokes VLC immediately, without the former pre-pause fade delay; resume retains fade-in. Immediate GUI pause and correct YouTube resume were accepted on the tested VM with x9/x8 respectively, not certified across all streams or hardware.
- Snap stream playback uses native VLC HTTP/TLS with a narrowly scoped TCP Fast Open compatibility fallback. Restart/reseek recovery remains available for non-pausable inputs; native pausable inputs retain their media across pause/resume.
- Streaming page: discreet information button with a shared tooltip/popover notice, keyboard navigation and native light/dark styling.
- Known limitation: some YouTube videos may stall or lose reliable audio/video playback. This remains unresolved; no universal streaming reliability or confirmed upstream root cause is claimed.
- Strict Snap: player readiness uses a pipe-based flag instead of `multiprocessing.Event`, because the sandbox denies `/dev/shm` (without this, setting any video failed with `PermissionError` and no player ever spawned).
- M3 on strict Snap via bridge-carried window push (extension rev6 → Snap-owned bridge → policy engine); direct signal subscription remains unavailable under strict confinement by design.
- Localizations updated for the four capability subtitles across all supported catalogs.
- See `RELEASE_NOTES_2.1.0.md` for upgrade notes and known limitations.

## 2.0.7 — 2026-10-19

- Sidebar status footer, DING stacking guard, and dock icon alignment fixes.
