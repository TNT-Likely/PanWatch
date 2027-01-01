"""Assemble and verify the paired manual-download Desktop 0.1.0 preview."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
from tempfile import TemporaryDirectory


VERSION = "0.1.0"
TAG = f"desktop/{VERSION}"
SERVER_VERSION = "0.27.0"
WINDOWS = "PanWatch-Windows-x64-setup.exe"
MACOS = "PanWatch-macOS-arm64.dmg"
MANIFEST = "desktop-release.json"
CHECKSUMS = "SHA256SUMS.txt"
CONTENT_TYPES = {
    WINDOWS: {"application/octet-stream", "application/x-msdownload", "application/vnd.microsoft.portable-executable"},
    MACOS: {"application/octet-stream", "application/x-apple-diskimage"},
    MANIFEST: {"application/json", "application/octet-stream"},
    CHECKSUMS: {"text/plain", "application/octet-stream"},
}
CONTRACT = Path(__file__).resolve().parents[1] / "capability-contract.json"
REQUIRED_CHECKS = ("installed", "local_workspace", "remote_workspace")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), "Duplicated JSON object key")
    return value


def read_object(path):
    value = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    require(isinstance(value, dict), f"{path.name} must be a JSON object")
    return value


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require_sha(value, size, filename):
    require(isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{size}}}", value), f"Invalid SHA for {filename}")


def shared_identity(shared, source):
    require_sha(source, 40, "source commit")
    require_sha(shared["frontend_sha256"], 64, "shared frontend")
    expected = {
        "version": VERSION,
        "source_commit": source,
        "frontend_sha256": shared["frontend_sha256"],
        "capability_contract_sha256": digest(CONTRACT),
        "server_compatibility_version": SERVER_VERSION,
    }
    require(all(shared.get(key) == value for key, value in expected.items()), "Invalid shared desktop identity")
    return expected


def require_unsigned_pe(path):
    """Check the PE Certificate Table entry without loading the installer into memory."""
    with path.open("rb") as binary:
        header = binary.read(64)
        require(len(header) == 64 and header.startswith(b"MZ"), "The Windows installer is not a PE executable")
        binary.seek(struct.unpack_from("<I", header, 60)[0])
        pe = binary.read(24)
        require(len(pe) == 24 and pe.startswith(b"PE\0\0"), "The Windows installer has an invalid PE header")
        size = struct.unpack_from("<H", pe, 20)[0]
        optional = binary.read(size)
    require(len(optional) == size and size >= 2, "Truncated PE optional header")
    directory_count_offset = {0x10B: 92, 0x20B: 108}.get(struct.unpack_from("<H", optional)[0])
    require(directory_count_offset is not None, "Unsupported PE optional header")
    certificate_offset = directory_count_offset + 4 + 4 * 8
    require(size >= certificate_offset + 8 and struct.unpack_from("<I", optional, directory_count_offset)[0] >= 5,
            "The Windows installer has a missing PE certificate directory")
    require(struct.unpack_from("<II", optional, certificate_offset) == (0, 0),
            "The Windows preview installer unexpectedly contains an embedded signature")


def verify_candidate(directory, platform, identity, acceptance_path):
    windows = platform == "windows"
    filename, arch, minimum = (WINDOWS, "x86_64", "11") if windows else (MACOS, "arm64", "14.0")
    installer = directory / filename
    candidate = read_object(directory / f"{platform}-candidate.json")
    sha256 = digest(installer)
    require(installer.stat().st_size > 0, f"{filename} is empty")
    require(all(candidate.get(key) == value for key, value in identity.items()), f"{platform} identity does not match")
    require(
        (candidate.get("candidate"), candidate.get("os"), candidate.get("arch"), candidate.get("minimum_system"))
        == (f"{platform}-desktop", platform, arch, minimum),
        f"{platform} candidate platform does not match",
    )
    require(candidate.get("signed") is (not windows), f"Unexpected {platform} signing status")
    require(candidate.get("assets") == {filename: sha256}, f"{filename} does not match the exact candidate installer")
    acceptance = read_object(acceptance_path)
    require(
        (acceptance.get("source_commit"), acceptance.get("version"), acceptance.get("os"),
         acceptance.get("arch"), acceptance.get("installer_sha256"))
        == (identity["source_commit"], VERSION, platform, arch, sha256),
        f"{platform} installed acceptance is for a different installer",
    )
    require(all(acceptance["checks"].get(check) == "PASS" for check in REQUIRED_CHECKS),
            f"{platform} installed acceptance is incomplete")
    if windows:
        require(acceptance.get("authenticode") == "NotSigned", "Windows native verification must report NotSigned")
        require_unsigned_pe(installer)
        signing = "unsigned"
    else:
        for receipt in ("app-notarization.json", "dmg-notarization.json"):
            notarization = read_object(directory / receipt)
            require(notarization.get("status") == "Accepted" and notarization.get("id"),
                    f"Apple did not accept {receipt}")
        require(acceptance.get("gatekeeper") == "Notarized Developer ID" and acceptance.get("stapler") == "PASS",
                "macOS installed acceptance must verify Gatekeeper and the notarization ticket")
        signing = "notarized"
    return installer, {"sha256": sha256, "os": platform, "arch": arch, "minimum_system": minimum, "signing": signing}


def checksums(file_hashes):
    return "".join(f"{file_hashes[name]}  {name}\n" for name in sorted(file_hashes) if name != CHECKSUMS)


def release_notes(source):
    return f"""## PanWatch Desktop {VERSION} Preview

This is the first desktop preview for Windows 11 x64 and macOS 14 or later on Apple Silicon. You can use a local workspace or connect to an existing PanWatch server over HTTPS.

- **Windows** uses an unsigned installer. SmartScreen may display a warning, and Windows security policy may block installation.
- **macOS** uses a Developer ID signed and Apple-notarized DMG.
- Download preview updates manually from this release page. SHA-256 checksums are included.

Source commit: `{source}`
"""


def assemble(args):
    identity = shared_identity(read_object(args.shared_manifest), args.source_commit)
    windows, windows_metadata = verify_candidate(args.windows, "windows", identity, args.windows_acceptance)
    macos, macos_metadata = verify_candidate(args.macos, "macos", identity, args.macos_acceptance)
    require(not args.out.exists() and not args.out.is_symlink(), "The output directory already exists")
    require(not args.notes.resolve().is_relative_to(args.out.resolve()), "Release notes must be outside the upload directory")
    with TemporaryDirectory(prefix=".desktop-preview-", dir=args.out.parent) as temporary:
        payload = Path(temporary) / "payload"
        payload.mkdir()
        for installer in (windows, macos):
            shutil.copyfile(installer, payload / installer.name)
        assets = {WINDOWS: windows_metadata, MACOS: macos_metadata}
        file_hashes = {name: digest(payload / name) for name in assets}
        require(all(file_hashes[name] == details["sha256"] for name, details in assets.items()),
                "An installer changed while it was staged")
        release = {**identity, "tag": TAG, "channel": "preview", "install_mode": "manual_download", "assets": assets}
        (payload / MANIFEST).write_text(json.dumps(release, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        file_hashes[MANIFEST] = digest(payload / MANIFEST)
        (payload / CHECKSUMS).write_text(checksums(file_hashes), encoding="ascii")
        with args.notes.open("x", encoding="utf-8") as notes:
            notes.write(release_notes(args.source_commit))
        try:
            payload.rename(args.out)
        except OSError:
            args.notes.unlink()
            raise
    return release


def verify(args):
    snapshot = read_object(args.release_json)
    require(args.release_id > 0 and type(snapshot.get("id")) is int and snapshot["id"] == args.release_id,
            "GitHub readback must belong to the expected release ID")
    require(
        snapshot.get("tag_name") == TAG and args.tag_commit == args.source_commit
        and snapshot.get("prerelease") is True and snapshot.get("draft") is (not args.published),
        "GitHub tag, source commit or preview state differs",
    )
    files = {path.name: path for path in args.payload.iterdir()}
    require(
        files.keys() == CONTENT_TYPES.keys()
        and all(path.is_file() and not path.is_symlink() and path.stat().st_size > 0 for path in files.values()),
        "The upload directory must contain exactly the two installers, manifest and checksums",
    )
    file_hashes = {name: digest(path) for name, path in files.items()}
    manifest = read_object(files[MANIFEST])
    shared_identity(manifest, args.source_commit)
    require((manifest.get("tag"), manifest.get("channel"), manifest.get("install_mode"))
            == (TAG, "preview", "manual_download"), "The release manifest does not declare the expected manual preview")
    require(manifest["assets"].keys() == {WINDOWS, MACOS}, "The manifest must contain exactly both installers")
    for name, platform, arch, minimum, signing in (
        (WINDOWS, "windows", "x86_64", "11", "unsigned"),
        (MACOS, "macos", "arm64", "14.0", "notarized"),
    ):
        require(manifest["assets"][name] == {
            "sha256": file_hashes[name], "os": platform, "arch": arch, "minimum_system": minimum, "signing": signing,
        }, f"The manifest has unexpected identity or bytes for {name}")
    require(files[CHECKSUMS].read_text(encoding="ascii") == checksums(file_hashes), "SHA-256 list does not match the upload")
    seen = set()
    for asset in snapshot["assets"]:
        name = asset["name"]
        require(name in files and name not in seen and asset.get("state") == "uploaded",
                "GitHub readback has an unexpected, duplicate or incomplete upload")
        content_type = asset["content_type"].split(";", 1)[0].strip().lower()
        require(content_type in CONTENT_TYPES[name]
                and asset.get("size") == files[name].stat().st_size
                and asset.get("digest") == "sha256:" + file_hashes[name],
                f"GitHub readback does not match the type, size and SHA-256 for {name}")
        seen.add(name)
    require(seen == files.keys(), "GitHub readback is missing a preview asset")
    return {"tag": TAG, "release_id": args.release_id, "source_commit": args.source_commit,
            "prerelease": True, "draft": not args.published, "assets_verified": len(seen)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("assemble")
    for name in ("shared-manifest", "windows", "macos", "windows-acceptance", "macos-acceptance", "out", "notes"):
        build.add_argument(f"--{name}", type=Path, required=True)
    check = commands.add_parser("verify")
    for name in ("payload", "release-json"):
        check.add_argument(f"--{name}", type=Path, required=True)
    check.add_argument("--release-id", type=int, required=True)
    check.add_argument("--tag-commit", required=True)
    check.add_argument("--published", action="store_true")
    for command in (build, check):
        command.add_argument("--source-commit", required=True)
    args = parser.parse_args()
    try:
        result = assemble(args) if args.command == "assemble" else verify(args)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, f"Desktop preview validation failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
