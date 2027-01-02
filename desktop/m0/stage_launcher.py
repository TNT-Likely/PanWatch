"""Assemble the internal Tauri candidate outside the working tree."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess


def frontend_manifest(directory: Path, *, windows: bool = False) -> bytes:
    """The exact input to frontend_sha256, also used for Windows upgrade cleanup."""
    files = sorted(
        (path for path in directory.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(directory).as_posix(),
    )
    if not files or not (directory / "index.html").is_file():
        raise ValueError("A compiled frontend is required")
    checksums = bytearray()
    for path in files:
        name = path.relative_to(directory).as_posix()
        if windows and (re.search(r'[\\:~<>"|?*\x00-\x1f\x7f-\x9f]', name)
                        or any(part.endswith((".", " ")) for part in name.split("/"))):
            raise ValueError("Invalid Windows frontend resource")
        with path.open("rb") as contents:
            digest = hashlib.file_digest(contents, "sha256").hexdigest()
        checksums.extend(f"{digest}  {name}\n".encode("utf-8"))
    if windows and len(checksums) > 4 * 1024 * 1024:
        raise ValueError("Windows frontend inventory exceeds the launcher limit")
    return bytes(checksums)


def digest_frontend(directory: Path) -> str:
    return hashlib.sha256(frontend_manifest(directory)).hexdigest()


def stage_bootstrap_theme(repository: Path, bootstrap: Path) -> None:
    """Use the web app's palette in the small native workspace chooser."""
    styles = (repository / "frontend/src/index.css").read_text(encoding="utf-8")
    light = re.search(r"(?m)^\s*:root\s*\{([^{}]*)\}", styles)
    dark = re.search(r"(?m)^\s*\.dark\s*\{([^{}]*)\}", styles)
    if not light or not dark:
        raise ValueError("The PanWatch frontend must define both color schemes")
    theme = f":root {{{light[1]}}}\n@media (prefers-color-scheme: dark) {{\n  :root {{{dark[1]}}}\n}}\n"
    (bootstrap / "panwatch-theme.css").write_text(theme, encoding="utf-8")
    shutil.copyfile(repository / "frontend/public/icon-192.png", bootstrap / "panwatch-mark.png")


def filter_retired_files(launcher: Path, internal: Path) -> None:
    """Protect paths reintroduced by a future Full package, including case-only renames."""
    current = {path.relative_to(internal).as_posix().casefold() for path in internal.rglob("*")}
    manifest = launcher / "retired-0.1.0.txt"
    retired = []
    for line in manifest.read_text(encoding="ascii").splitlines():
        digest, size, name = line.split(" ", 2)
        if (not re.fullmatch(r"[0-9a-f]{64}", digest) or not size.isdecimal()
                or any(part in ("", ".", "..") for part in name.split("/"))
                or "\\" in name or ":" in name):
            raise ValueError("Invalid retired Windows resource")
        if name.casefold() not in current:
            retired.append(line + "\n")
    manifest.write_text("".join(retired), encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path)
    parser.add_argument("--frontend-dist", type=Path, help="The shared frontend build")
    parser.add_argument("--edition", choices=("lite", "full"))
    parser.add_argument("--platform", choices=("macos", "windows"))
    parser.add_argument("--frontend-manifest", type=Path, help="Require the shared frontend identity")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-commit", help="Source identity for an exported QA checkout")
    parser.add_argument("--snapshot-sha256", help="Content digest for an uncommitted QA checkout")
    parser.add_argument("--version", help="PanWatch desktop release version, including a candidate suffix")
    parser.add_argument("--server-compatibility-version", help="PanWatch server version supported by the packaged client")
    parser.add_argument("--updater-public-key", type=Path, help="File containing the Tauri updater public key")
    options = parser.parse_args()
    source = Path(__file__).resolve().parent
    repository = source.parents[1]
    output = options.output.resolve()
    if output.is_relative_to(repository):
        parser.error("--output must be outside the repository")

    commit = options.source_commit or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repository, text=True,
    ).strip()
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        parser.error("--source-commit must be a complete commit SHA")
    if options.snapshot_sha256 and re.fullmatch(r"[0-9a-f]{64}", options.snapshot_sha256) is None:
        parser.error("--snapshot-sha256 must be a SHA-256 digest")
    if options.version and re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", options.version) is None:
        parser.error("--version must be a PanWatch version")
    if options.server_compatibility_version and (
        not options.version or
        re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", options.server_compatibility_version) is None
    ):
        parser.error("--server-compatibility-version requires --version and a stable PanWatch server version")
    record_frontend = options.frontend_dist and not options.edition
    if options.edition:
        if not (options.frontend_dist and options.frontend_manifest and options.platform and options.version):
            parser.error("An edition requires a version, platform and the shared frontend and its identity")
        if bool(options.backend) != (options.edition == "full"):
            parser.error("Only the Full edition takes a frozen backend")
        if options.updater_public_key:
            parser.error("Edition previews use manual downloads")
    elif options.platform or bool(options.frontend_dist) == bool(options.backend):
        parser.error("Pass either a backend or a frontend build without an edition")

    backend = options.backend.resolve() if options.backend else None
    platform = options.platform
    if backend:
        executables = [name for name in ("panwatch-m0", "panwatch-m0.exe") if (backend / name).is_file()]
        if len(executables) != 1:
            parser.error("--backend must identify one frozen platform onedir output")
        backend_platform = "windows" if executables[0].endswith(".exe") else "macos"
        if platform and platform != backend_platform:
            parser.error("The frozen backend does not match the target platform")
        platform = backend_platform
    if record_frontend:
        if not options.version or options.snapshot_sha256 or options.updater_public_key or options.frontend_manifest:
            parser.error("Record the shared frontend with a committed source and version")
    frontend = options.frontend_dist or backend / "_internal" / "static"
    inventory = frontend_manifest(frontend, windows=platform == "windows" and bool(options.edition))
    identity = {"source_commit": commit, "frontend_sha256": hashlib.sha256(inventory).hexdigest()}
    if options.version:
        contract = repository / "desktop/capability-contract.json"
        identity.update(version=options.version,
                        capability_contract_sha256=hashlib.sha256(contract.read_bytes()).hexdigest())
    if options.server_compatibility_version:
        identity["server_compatibility_version"] = options.server_compatibility_version

    if record_frontend:
        output.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
        return
    if options.frontend_manifest:
        shared = json.loads(options.frontend_manifest.read_bytes())
        if not isinstance(shared, dict):
            parser.error("The shared frontend manifest must be a JSON object")
        if identity != shared:
            absent = object()
            changed = [
                field for field in sorted(identity.keys() | shared.keys())
                if identity.get(field, absent) != shared.get(field, absent)
            ]
            parser.error(f"The staged candidate differs from the shared manifest in: {', '.join(changed)}")

    public_key = None
    if options.updater_public_key:
        if not options.version or options.snapshot_sha256:
            parser.error("The update channel requires an exact committed release version")
        public_key = options.updater_public_key.read_text(encoding="ascii").strip()
        try:
            key_data = base64.b64decode(public_key, validate=True)
        except ValueError:
            parser.error("Invalid Tauri updater public key")
        if not key_data.startswith(b"untrusted comment:") or len(key_data) > 1024:
            parser.error("Invalid Tauri updater public key")
    identity["candidate"] = f"{platform}-desktop" if options.version else "m0-internal"
    if options.edition:
        identity["edition"] = options.edition
    if options.snapshot_sha256:
        identity.update(candidate=f"{platform}-qa-snapshot", snapshot_sha256=options.snapshot_sha256)
    if public_key:
        identity["updater_public_key_sha256"] = hashlib.sha256(public_key.encode("ascii")).hexdigest()
    shutil.copytree(source / "launcher", output)
    stage_bootstrap_theme(repository, output / "bootstrap")
    if options.version:
        config = output / "tauri.conf.json"
        launcher = json.loads(config.read_text(encoding="utf-8"))
        launcher["version"] = options.version.partition("-")[0]
        if options.edition:
            resources = {"stage/static/": "static/", "stage/identity.json": "identity.json"}
            if platform == "windows":
                resources["stage/ui-manifests/"] = "ui-manifests/"
            if backend:
                resources["stage/panwatch-m0/"] = "backend/"
            launcher["bundle"]["resources"] = resources
        if public_key:
            launcher["plugins"] = {"updater": {
                "pubkey": public_key,
                "requireSignedVersion": True,
            }}
        config.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8")
    stage = output / "stage"
    stage.mkdir()
    if backend:
        shutil.copytree(backend, stage / "panwatch-m0", symlinks=True)
    if options.edition:
        shutil.copytree(frontend, stage / "static")
        (stage / "edition").write_text(options.edition, encoding="ascii")
        if backend:
            duplicate_frontend = stage / "panwatch-m0/_internal/static"
            if duplicate_frontend.is_dir():
                shutil.rmtree(duplicate_frontend)
        if platform == "windows":
            # A silent upgrade overlays the old tree. Keep both inventories until
            # the new launcher has removed the old files, even across editions.
            manifests = stage / "ui-manifests"
            manifests.mkdir()
            (manifests / f"{identity['frontend_sha256']}.sha256").write_bytes(inventory)
            if backend:
                filter_retired_files(output, stage / "panwatch-m0/_internal")
            windows_config = output / "tauri.windows.conf.json"
            windows = json.loads(windows_config.read_bytes())
            windows["bundle"]["windows"]["nsis"]["installerHooks"] = f"{options.edition}-install.nsh"
            windows_config.write_text(json.dumps(windows, indent=2) + "\n", encoding="utf-8")
    (stage / "identity.json").write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")

    from PIL import Image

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
