"""Assemble the internal Tauri candidate outside the working tree."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from PIL import Image


def digest_frontend(directory: Path) -> str:
    files = sorted(path for path in directory.rglob("*") if path.is_file())
    if not files or not (directory / "index.html").is_file():
        raise ValueError("A compiled frontend is required")
    checksums = hashlib.sha256()
    for path in files:
        with path.open("rb") as contents:
            digest = hashlib.file_digest(contents, "sha256").hexdigest()
        checksums.update(f"{digest}  {path.relative_to(directory).as_posix()}\n".encode("utf-8"))
    return checksums.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    source = Path(__file__).resolve().parent
    repository = source.parents[1]
    backend = options.backend.resolve()
    if not any((backend / name).is_file() for name in ("panwatch-m0", "panwatch-m0.exe")):
        parser.error("--backend must point to the frozen onedir output")
    output = options.output.resolve()
    if output.is_relative_to(repository):
        parser.error("--output must be outside the repository")

    identity = {
        "candidate": "m0-internal",
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repository, text=True).strip(),
        "frontend_sha256": digest_frontend(backend / "_internal" / "static"),
    }
    shutil.copytree(source / "launcher", output)
    stage = output / "stage"
    shutil.copytree(backend, stage / "panwatch-m0", symlinks=True)
    (stage / "identity.json").write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")

    icons = output / "icons"
    icons.mkdir()
    with Image.open(repository / "frontend/public/icon-512.png") as image:
        icon = image.convert("RGBA")
        icon.save(icons / "icon.png")
        icon.save(icons / "icon.icns")
        icon.save(icons / "icon.ico")
    print(json.dumps(identity))


if __name__ == "__main__":
    main()
