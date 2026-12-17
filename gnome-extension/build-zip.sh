#!/bin/bash
# Build a distributable ZIP of the Apricus GNOME Shell extension.
#
# Usage: ./build-zip.sh [--store] [OUTPUT]
# Default output: dist/apricus-integration@fabx-dev.zip
#
# --store builds the archive for extensions.gnome.org instead, which wants
# metadata.json at the root of the zip (no top-level directory). Default
# output: dist/apricus-integration@fabx-dev.shell-extension.zip
#
# The archive contains the top-level directory apricus-integration@fabx-dev/
# with the files GNOME Shell needs (metadata.json, extension.js, statusBridge.js),
# so users install it by unzipping straight into their extensions dir:
#
#   unzip -o apricus-integration@fabx-dev.zip -d ~/.local/share/gnome-shell/extensions/
#
# Snap/Flatpak users should prefer gnome-extension/install-host.sh, which
# wraps this flow (download/copy + enable + version check).
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")/apricus-integration@fabx-dev" && pwd)"
STORE=0
if [ "${1:-}" = "--store" ]; then
    STORE=1
    shift
fi
NAME="apricus-integration@fabx-dev.zip"
[ "$STORE" -eq 0 ] || NAME="apricus-integration@fabx-dev.shell-extension.zip"
OUT="${1:-$(cd "$(dirname "$0")/.." && pwd)/dist/$NAME}"
mkdir -p "$(dirname "$OUT")"
OUT="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"

command -v zip >/dev/null 2>&1 || { echo "zip not found (install 'zip')" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 not found" >&2; exit 1; }

# Sanity: the metadata must parse and declare supported Shell versions.
python3 -c "import json,sys; m=json.load(open('$SRC_DIR/metadata.json')); assert m.get('uuid')=='apricus-integration@fabx-dev', 'bad uuid'; assert m.get('shell-version'), 'no shell-version'; print('metadata ok:', m['shell-version'])"

mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"
if [ "$STORE" -eq 1 ]; then
    # Store-only metadata is applied to a staging copy: the extension shipped
    # with Apricus stays untouched.
    STAGE="$(mktemp -d)"
    trap 'rm -rf "$STAGE"' EXIT
    cp -R "$SRC_DIR/." "$STAGE/"
    python3 - "$STAGE/metadata.json" <<'PY'
import json, sys

path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    meta = json.load(f)
# extensions.gnome.org replaces "version" with its own counter.
meta["version-name"] = str(meta["version"])
meta["url"] = "https://github.com/fabx-dev/apricus"
meta["description"] = (
    "Companion for Apricus, a live wallpaper app for video, streams and web pages. "
    "It does nothing on its own: install Apricus first (https://github.com/fabx-dev/apricus). "
    "Keeps the wallpaper behind desktop icons and application windows, "
    "and adds playback controls to the top bar."
)
with open(path, "w", encoding="utf-8") as f:
    json.dump(meta, f, indent=2)
    f.write("\n")
PY
    (cd "$STAGE" && zip -q -r -X "$OUT" . -x "*.sh")
else
    (
        cd "$(dirname "$SRC_DIR")"
        zip -q -r -X "$OUT" "apricus-integration@fabx-dev" -x "apricus-integration@fabx-dev/*.sh"
    )
fi
echo "Built: $OUT"
unzip -l "$OUT"
