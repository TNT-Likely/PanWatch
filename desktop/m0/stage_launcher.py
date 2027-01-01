"""Assemble the internal Tauri candidate outside the working tree."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess


def digest_frontend(directory: Path) -> str:
    files = sorted(
        (path for path in directory.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(directory).as_posix(),
    )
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
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--backend", type=Path)
    inputs.add_argument("--frontend-dist", type=Path, help="Record the shared frontend without staging a launcher")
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
    if options.frontend_dist:
        if not options.version or options.snapshot_sha256 or options.updater_public_key or options.frontend_manifest:
            parser.error("Record the shared frontend with a committed source and version")
        frontend = options.frontend_dist
    else:
        backend = options.backend.resolve()
        executables = [name for name in ("panwatch-m0", "panwatch-m0.exe") if (backend / name).is_file()]
        if len(executables) != 1:
            parser.error("--backend must identify one frozen platform onedir output")
        frontend = backend / "_internal" / "static"
    identity = {"source_commit": commit, "frontend_sha256": digest_frontend(frontend)}
    if options.version:
        contract = repository / "desktop/capability-contract.json"
        identity.update(version=options.version,
                        capability_contract_sha256=hashlib.sha256(contract.read_bytes()).hexdigest())
    if options.server_compatibility_version:
        identity["server_compatibility_version"] = options.server_compatibility_version

    if options.frontend_dist:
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

    platform = "windows" if executables[0].endswith(".exe") else "macos"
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
    if options.snapshot_sha256:
        identity.update(candidate=f"{platform}-qa-snapshot", snapshot_sha256=options.snapshot_sha256)
    if public_key:
        identity["updater_public_key_sha256"] = hashlib.sha256(public_key.encode("ascii")).hexdigest()
    shutil.copytree(source / "launcher", output)
    if options.version:
        config = output / "tauri.conf.json"
        launcher = json.loads(config.read_text(encoding="utf-8"))
        launcher["version"] = options.version.partition("-")[0]
        if public_key:
            launcher["plugins"] = {"updater": {
                "pubkey": public_key,
                "requireSignedVersion": True,
            }}
        config.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8")
    stage = output / "stage"
    shutil.copytree(backend, stage / "panwatch-m0", symlinks=True)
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
