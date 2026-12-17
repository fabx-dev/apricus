# Publishing the GNOME extension on extensions.gnome.org

## Upload

1. From a clean checkout: `./gnome-extension/build-zip.sh --store`
   It adds `url`, the store description and `version-name` to a copy of the
   metadata; the extension shipped with Apricus is not modified.
2. Upload `dist/apricus-integration@fabx-dev.shell-extension.zip` at
   <https://extensions.gnome.org/upload/> and paste the note below for the reviewer.

## Once it is approved (not done yet, on purpose)

Apricus is left unchanged while the review is pending. Before pointing users to
the store, a release needs:

- `gnome_shell.bundled_extension_version`, `install-host.sh` and `extension.js` to
  read `version-name` when present. The site replaces `version` with its own
  counter, so otherwise Apricus can ask to update a store-installed extension
  that is already current.
- the setup popup, Settings and the README to offer the store link.

The reviewer may also ask to log routine events (`enabled`, `startup scan`,
`adopted ...`, which includes the window title) at debug level.

## Note for the reviewer

> This is the companion extension of Apricus (https://github.com/fabx-dev/apricus,
> GPL-3.0-or-later), a live wallpaper app. To test it, install Apricus
> (`snap install apricus`), open it and apply a video as wallpaper.
>
> On Wayland an XWayland/X11 client cannot place its windows below the native
> Wayland desktop-icons window, so the extension reparents the actors of windows
> carrying the role `apricus-wallpaper` into `Main.layoutManager._backgroundGroup`
> (the approach used by wallpaperEngineWayland, GPL-2.0-or-later).
>
> Those windows must then not appear as normal windows. For this the extension
> overrides, through `InjectionManager` (cleared in `disable()`):
>
> - `Workspace._isOverviewWindow`, `WorkspaceThumbnail._isOverviewWindow`: keep them out of the Overview
> - `Meta.Display.get_tab_list`: keep them out of Alt-Tab
> - `Shell.Global.get_window_actors`: keep them out of window animations and listings
> - `Shell.WindowTracker.get_window_app`, `Shell.App.get_windows`, `Shell.App.get_n_windows`,
>   `Shell.AppSystem.get_running`: keep them from marking Apricus as a running app in the dash
>
> Every override only filters out windows with that role and otherwise calls the
> original method. On `disable()` the actors are returned to `global.window_group`.
>
> The extension talks to Apricus over the session bus. It publishes desktop state so
> playback can pause (whether windows are fullscreen or maximized and on which monitor,
> monitor geometry, workspace index and count; no window titles or app identities), and
> the top-bar menu sends a closed set of playback commands. The only program it starts is
> Apricus itself, through its desktop entry, when the user clicks "Open Apricus". It makes
> no network requests.

Before pasting, re-check the last paragraph against the code being uploaded.
