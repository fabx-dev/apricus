# Publishing the GNOME extension on extensions.gnome.org

## Upload

1. Make sure an Apricus release that reads `version-name` is already out (first release after 2.3.1).
2. From a clean checkout of that release: `./gnome-extension/build-zip.sh --store`
3. Upload `dist/apricus-integration@fabx-dev.shell-extension.zip` at <https://extensions.gnome.org/upload/>.
4. Paste the note below for the reviewer.

For every later upload, raise both `version` and `version-name` in `metadata.json`.
The site replaces `version` with its own counter; Apricus only compares `version-name`.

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
