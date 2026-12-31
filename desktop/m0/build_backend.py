"""Freeze the M0 service and stage external resources with their original bytes."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


EXTERNAL_RESOURCES = ("browsers", "fonts", "native")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    assets = options.assets.resolve()
    work = options.work.resolve()
    output = options.output.resolve()
    spec = Path(__file__).with_name("backend.spec").resolve()
    if not (assets / "static" / "index.html").is_file():
        parser.error("--assets requires the shared compiled frontend in static/")
    for resource in EXTERNAL_RESOURCES:
        if not (assets / resource).is_dir():
            parser.error(f"--assets is missing {resource}/")
    if (output / "panwatch-m0").exists():
        parser.error("--output already contains a candidate")

    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
         "--workpath", str(work), "--distpath", str(output), str(spec)],
        env={**os.environ, "PANWATCH_M0_ASSETS": str(assets)},
        check=True,
    )
    # PyInstaller rewrites Mach-O RPATHs even for native libraries listed as data.
    # Keep the renderer's libraries isolated from Pillow's similarly named dylibs.
    resources = output / "panwatch-m0" / "_internal"
    for resource in EXTERNAL_RESOURCES:
        shutil.copytree(assets / resource, resources / resource, symlinks=True)


if __name__ == "__main__":
    main()
