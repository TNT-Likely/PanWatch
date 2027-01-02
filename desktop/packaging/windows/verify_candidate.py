"""Verify the installed Windows x64 candidate and record the internal artifact identity."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from desktop.m0.stage_launcher import digest_frontend
from desktop.packaging.windows.stage_weasyprint import require_x64_dll


def x64_digest(binary: Path) -> str:
    contents = binary.read_bytes()
    require_x64_dll(contents, binary.name)
    return hashlib.sha256(contents).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", type=Path, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--frontend-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--edition", choices=("lite", "full"))
    options = parser.parse_args()

    backend = options.installed / "backend"
    launcher_sha256 = x64_digest(options.installed / "PanWatch.exe")
    if options.edition == "lite" and backend.exists():
        raise ValueError("The installed Lite edition contains the Full backend")
    backend_sha256 = None if options.edition == "lite" else x64_digest(backend / "panwatch-m0.exe")

    expected = json.loads(options.frontend_manifest.read_bytes())
    expected["candidate"] = "windows-desktop"
    if options.edition:
        expected["edition"] = options.edition
    identity = json.loads((options.installed / "identity.json").read_bytes())
    frontend = options.installed / "static" if options.edition else backend / "_internal/static"
    if (
        identity != expected
        or identity["frontend_sha256"] != digest_frontend(frontend)
    ):
        raise ValueError("The installed Windows identity differs from the shared frontend manifest")
    if options.edition:
        digest = identity["frontend_sha256"]
        inventory = options.installed / "ui-manifests" / f"{digest}.sha256"
        if hashlib.sha256(inventory.read_bytes()).hexdigest() != digest:
            raise ValueError("The upgrade inventory differs from the installed frontend")

    with options.installer.open("rb") as installer:
        digest = hashlib.file_digest(installer, "sha256").hexdigest()
    candidate = {
        **identity,
        "os": "windows",
        "arch": "x86_64",
        "minimum_system": "11",
        "signed": False,
        "launcher_sha256": launcher_sha256,
        "assets": {options.installer.name: digest},
    }
    if backend_sha256:
        candidate["backend_sha256"] = backend_sha256
    options.output.write_text(json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
