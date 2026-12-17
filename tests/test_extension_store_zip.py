"""The archive for extensions.gnome.org is built without touching the shipped extension."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "gnome-extension"
METADATA = ROOT / "apricus-integration@fabx-dev" / "metadata.json"


@pytest.mark.skipif(shutil.which("zip") is None, reason="zip not available")
def test_store_zip(tmp_path):
    before = METADATA.read_bytes()
    out = tmp_path / "store.zip"
    subprocess.run(
        ["bash", str(ROOT / "build-zip.sh"), "--store", str(out)], check=True, capture_output=True
    )
    with zipfile.ZipFile(out) as archive:
        names = set(archive.namelist())
        meta = json.loads(archive.read("metadata.json"))
    assert {"metadata.json", "extension.js"} <= names
    assert not any(n.startswith("apricus-integration@") or n.endswith(".sh") for n in names)
    assert meta["version-name"] == str(json.loads(before)["version"])
    assert meta["url"] == "https://github.com/fabx-dev/apricus"
    assert "install Apricus first" in meta["description"]
    assert METADATA.read_bytes() == before
