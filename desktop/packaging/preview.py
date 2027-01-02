"""Assemble and verify matching manual-download PanWatch Desktop installers."""

import argparse
from dataclasses import dataclass, replace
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
MIB = 1024 * 1024
LITE_MAX_BYTES = 5 * MIB
FULL_MAX_BYTES = {"macos": 130 * MIB, "windows": 100 * MIB}
STABLE_VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
DESKTOP_VERSION = re.compile(rf"{STABLE_VERSION}(?:-rc\.[1-9][0-9]*)?")


@dataclass(frozen=True)
class Installer:
    os: str
    arch: str
    minimum_system: str
    filename: str
    edition: str | None = None

    @property
    def signing(self):
        return "unsigned" if self.os == "windows" else "notarized"

    @property
    def directory_name(self):
        return self.os if self.edition is None else f"{self.os}-{self.edition}"

    @property
    def required_checks(self):
        if self.edition is None:
            return REQUIRED_CHECKS
        shared = ("installed", "remote_workspace", "edition_switch")
        if self.os == "windows":
            shared += ("webview_runtime_present", "webview_runtime_missing")
        if self.edition == "full":
            return shared + ("local_workspace", "offline_install", "chart_first_use", "chart_cached_offline")
        return shared + ("no_local_backend",)

    def asset_metadata(self, sha256, size):
        result = {
            "sha256": sha256, "os": self.os, "arch": self.arch,
            "minimum_system": self.minimum_system, "signing": self.signing,
        }
        if self.edition is not None:
            result.update(edition=self.edition, size_bytes=size)
        return result


LEGACY_INSTALLERS = (
    Installer("windows", "x86_64", "11", WINDOWS),
    Installer("macos", "arm64", "14.0", MACOS),
)
EDITION_INSTALLERS = tuple(
    replace(target, edition=edition, filename=target.filename.replace("PanWatch-", f"PanWatch-{edition.title()}-", 1))
    for target in LEGACY_INSTALLERS
    for edition in ("lite", "full")
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def release_installers(version):
    if version == VERSION:
        return LEGACY_INSTALLERS
    require(isinstance(version, str) and DESKTOP_VERSION.fullmatch(version), "Invalid desktop version")
    require(tuple(map(int, version.split("-", 1)[0].split("."))) > (0, 1, 0),
            "Edition releases must be newer than the 0.1.0 preview")
    return EDITION_INSTALLERS


def release_settings(args):
    version = getattr(args, "version", VERSION)
    targets = release_installers(version)
    channel = getattr(args, "channel", "preview")
    require(channel in ("preview", "stable"), "Unknown desktop release channel")
    if channel == "stable":
        require(version != VERSION and re.fullmatch(STABLE_VERSION, version),
                "Stable desktop releases require a final edition version")
    return version, targets, channel


def require_installer_size(target, size):
    require(size > 0, f"{target.filename} is empty")
    if target.edition:
        limit = LITE_MAX_BYTES if target.edition == "lite" else FULL_MAX_BYTES[target.os]
        require(size <= limit, f"{target.filename} exceeds the {limit // MIB} MiB installer budget")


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


def shared_identity(shared, source, version=VERSION):
    require_sha(source, 40, "source commit")
    require_sha(shared["frontend_sha256"], 64, "shared frontend")
    server_version = SERVER_VERSION
    if version != VERSION:
        server_version = shared.get("server_compatibility_version")
        require(isinstance(server_version, str) and re.fullmatch(STABLE_VERSION, server_version),
                "Invalid server compatibility version")
    expected = {
        "version": version,
        "source_commit": source,
        "frontend_sha256": shared["frontend_sha256"],
        "capability_contract_sha256": digest(CONTRACT),
        "server_compatibility_version": server_version,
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
            "The Windows installer unexpectedly contains an embedded signature")


def verify_windows_upgrade(acceptance):
    evidence = acceptance.get("windows_11_upgrade")
    require(isinstance(evidence, dict) and evidence.get("workspace_preserved") is True,
            "Windows 11 upgrade must preserve the workspace")
    for count in (evidence.get("extra_files"), evidence.get("extra_bytes", 0)):
        require(type(count) is int and count == 0, "Windows 11 upgrade left obsolete interface files")
    for field in ("versions", "migration_versions"):
        path = evidence.get(field)
        require(isinstance(path, list) and (len(path) >= 3 if field == "versions" else len(path) == 2)
                and path[-1] == acceptance["version"]
                and all(isinstance(v, str) and re.fullmatch(STABLE_VERSION, v) for v in path),
                f"Invalid Windows 11 upgrade path: {field}")
        versions = [tuple(map(int, v.split("."))) for v in path]
        require(versions == sorted(set(versions)), f"Windows 11 upgrade path must increase: {field}")


def verify_candidate(directory, target, identity, acceptance_path, *, channel="preview"):
    platform, filename = target.os, target.filename
    windows = platform == "windows"
    installer = directory / filename
    candidate = read_object(directory / f"{platform}-candidate.json")
    size = installer.stat().st_size
    require_installer_size(target, size)
    sha256 = digest(installer)
    require(all(candidate.get(key) == value for key, value in identity.items()), f"{platform} identity does not match")
    require(
        (candidate.get("candidate"), candidate.get("os"), candidate.get("arch"), candidate.get("minimum_system"))
        == (f"{platform}-desktop", platform, target.arch, target.minimum_system),
        f"{platform} candidate platform does not match",
    )
    require(candidate.get("signed") is (not windows), f"Unexpected {platform} signing status")
    require(candidate.get("assets") == {filename: sha256}, f"{filename} does not match the exact candidate installer")
    acceptance = read_object(acceptance_path)
    if target.edition is not None:
        require(candidate.get("edition") == acceptance.get("edition") == target.edition,
                f"{filename} candidate and installed acceptance must declare the expected edition")
        require(all(acceptance.get(key) == value for key, value in identity.items()),
                f"{filename} installed acceptance does not match the shared desktop identity")
    require(
        (acceptance.get("source_commit"), acceptance.get("version"), acceptance.get("os"),
         acceptance.get("arch"), acceptance.get("installer_sha256"))
        == (identity["source_commit"], identity["version"], platform, target.arch, sha256),
        f"{platform} installed acceptance is for a different installer",
    )
    checks = acceptance.get("checks")
    required = target.required_checks
    if windows and channel == "stable":
        required += ("windows_11_chained_upgrade", "previous_version_migration")
    require(isinstance(checks, dict) and all(checks.get(check) == "PASS" for check in required),
            f"{filename} installed acceptance is incomplete")
    if target.edition == "lite":
        require(checks.get("local_workspace") != "PASS",
                f"{filename} reports an unexpected local workspace")
    if windows:
        require(acceptance.get("authenticode") == "NotSigned", "Windows native verification must report NotSigned")
        require_unsigned_pe(installer)
        if channel == "stable":
            verify_windows_upgrade(acceptance)
    else:
        for receipt in ("app-notarization.json", "dmg-notarization.json"):
            notarization = read_object(directory / receipt)
            require(notarization.get("status") == "Accepted" and notarization.get("id"),
                    f"Apple did not accept {receipt}")
        require(acceptance.get("gatekeeper") == "Notarized Developer ID" and acceptance.get("stapler") == "PASS",
                "macOS installed acceptance must verify Gatekeeper and the notarization ticket")
    return installer, target.asset_metadata(sha256, size)


def checksums(file_hashes):
    return "".join(f"{file_hashes[name]}  {name}\n" for name in sorted(file_hashes) if name != CHECKSUMS)


def release_notes(source, version=VERSION, channel="preview"):
    if version != VERSION:
        qualifier = "preview " if channel == "preview" else ""
        title = f"PanWatch Desktop {version}" + (" Preview" if channel == "preview" else "")
        return f"""## {title}

Choose a macOS arm64 or Windows x64 installer. Both editions use the same installed interface and support PanWatch Cloud 0.27.x over trusted HTTPS.

- **Lite** includes the native app and its installed interface. Connect to an existing PanWatch server over HTTPS.
- **Full** includes the local service, database, scheduler and PDF export. Create a local workspace without Docker or Python, or connect to Cloud. The first local K-line screenshot downloads verified components (about 129 MiB on Mac or 142 MiB on Windows). They are cached for reuse. Ordinary startup, positions and PDF export do not require this download.

Install the other edition over the current app to switch editions. Lite keeps any existing local workspace data and prompts you to install Full to access it.

On Apple Silicon with macOS 14 or later, use the Developer ID signed and Apple-notarized DMGs. Windows 11 x64 uses unsigned {qualifier}installers. SmartScreen may display a warning, and Windows security policy may block installation. Both installers reuse WebView2 and need internet access to install it if missing.

Local schedules run while the desktop app is running. Choose a remote workspace to keep tasks running on an online server after you quit.

Download {qualifier}updates manually from this release page. SHA-256 checksums are included.

Source commit: `{source}`
"""
    return f"""## PanWatch Desktop {VERSION} Preview

This is the first desktop preview for Windows 11 x64 and macOS 14 or later on Apple Silicon. You can use a local workspace or connect to an existing PanWatch server over HTTPS.

- **Windows** uses an unsigned installer. SmartScreen may display a warning, and Windows security policy may block installation.
- **macOS** uses a Developer ID signed and Apple-notarized DMG.
- Download preview updates manually from this release page. SHA-256 checksums are included.

Source commit: `{source}`
"""


def assemble(args):
    version, targets, channel = release_settings(args)
    identity = shared_identity(read_object(args.shared_manifest), args.source_commit, version)
    candidates = getattr(args, "candidates", None)
    if version == VERSION:
        require(candidates is None, "The 0.1.0 preview uses separate platform candidate arguments")
        inputs = [(getattr(args, item.os), getattr(args, f"{item.os}_acceptance")) for item in targets]
        require(all(None not in pair for pair in inputs), "The 0.1.0 preview needs both platform candidates and receipts")
    else:
        require(candidates is not None, "Edition releases require --candidates")
        require(
            all(getattr(args, name, None) is None for name in ("windows", "macos", "windows_acceptance", "macos_acceptance")),
            "Edition releases use only --candidates for installer inputs",
        )
        directories = {path.name: path for path in candidates.iterdir()}
        require(directories.keys() == {item.directory_name for item in targets}
                and all(path.is_dir() and not path.is_symlink() for path in directories.values()),
                "Expected exactly one candidate directory for each platform and edition")
        inputs = [(directories[item.directory_name], directories[item.directory_name] / "installed-acceptance.json")
                  for item in targets]
    installers = [
        verify_candidate(directory, target, identity, receipt, channel=channel)
        for target, (directory, receipt) in zip(targets, inputs, strict=True)
    ]
    require(not args.out.exists() and not args.out.is_symlink(), "The output directory already exists")
    require(not args.notes.resolve().is_relative_to(args.out.resolve()), "Release notes must be outside the upload directory")
    with TemporaryDirectory(prefix=".desktop-release-", dir=args.out.parent) as temporary:
        payload = Path(temporary) / "payload"
        payload.mkdir()
        for installer, _ in installers:
            shutil.copyfile(installer, payload / installer.name)
        assets = {installer.name: metadata for installer, metadata in installers}
        file_hashes = {name: digest(payload / name) for name in assets}
        require(all(file_hashes[name] == details["sha256"] for name, details in assets.items()),
                "An installer changed while it was staged")
        release = {**identity, "tag": f"desktop/{version}", "channel": channel,
                   "install_mode": "manual_download", "assets": assets}
        if version != VERSION:
            require(len(set(file_hashes.values())) == len(targets), "Edition installers must have distinct bytes")
            release["schema"] = 2
        (payload / MANIFEST).write_text(json.dumps(release, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        file_hashes[MANIFEST] = digest(payload / MANIFEST)
        (payload / CHECKSUMS).write_text(checksums(file_hashes), encoding="ascii")
        with args.notes.open("x", encoding="utf-8") as notes:
            notes.write(release_notes(args.source_commit, version, channel))
        try:
            payload.rename(args.out)
        except OSError:
            args.notes.unlink()
            raise
    return release


def verify(args):
    version, targets, channel = release_settings(args)
    tag = f"desktop/{version}"
    content_types = {name: CONTENT_TYPES[name] for name in (MANIFEST, CHECKSUMS)}
    content_types.update({
        item.filename: CONTENT_TYPES[WINDOWS if item.os == "windows" else MACOS] for item in targets
    })
    snapshot = read_object(args.release_json)
    require(args.release_id > 0 and type(snapshot.get("id")) is int and snapshot["id"] == args.release_id,
            "GitHub readback must belong to the expected release ID")
    require(
        snapshot.get("tag_name") == tag and args.tag_commit == args.source_commit
        and snapshot.get("prerelease") is (channel == "preview") and snapshot.get("draft") is (not args.published),
        f"GitHub tag, source commit or {channel} state differs",
    )
    if channel == "stable":
        make_latest = snapshot.get("make_latest", False)
        require(make_latest is False or make_latest == "false", "Desktop releases must not claim GitHub latest")
        if args.published:
            before = getattr(args, "docker_latest_before", None)
            require(isinstance(before, str) and re.fullmatch(STABLE_VERSION, before)
                    and getattr(args, "docker_latest_after", None) == before,
                    "GitHub latest must remain on the same Docker release")
    files = {path.name: path for path in args.payload.iterdir()}
    require(
        files.keys() == content_types.keys()
        and all(path.is_file() and not path.is_symlink() and path.stat().st_size > 0 for path in files.values()),
        "The upload directory must contain exactly the expected installers, manifest and checksums",
    )
    for target in targets:
        require_installer_size(target, files[target.filename].stat().st_size)
    file_hashes = {name: digest(path) for name, path in files.items()}
    manifest = read_object(files[MANIFEST])
    identity = shared_identity(manifest, args.source_commit, version)
    if getattr(args, "shared_manifest", None) is not None:
        require(identity == shared_identity(read_object(args.shared_manifest), args.source_commit, version),
                "The release manifest does not match the shared desktop identity")
    if version != VERSION:
        require(manifest.get("schema") == 2, "The edition release manifest must use schema 2")
        require(len({file_hashes[item.filename] for item in targets}) == len(targets),
                "Edition installers must have distinct bytes")
    require((manifest.get("tag"), manifest.get("channel"), manifest.get("install_mode"))
            == (tag, channel, "manual_download"), "Unexpected release channel, tag or install mode")
    require(manifest["assets"].keys() == {item.filename for item in targets},
            "The manifest must contain exactly the expected installers")
    for item in targets:
        name = item.filename
        require(manifest["assets"][name] == item.asset_metadata(file_hashes[name], files[name].stat().st_size),
                f"The manifest has unexpected identity or bytes for {name}")
    require(files[CHECKSUMS].read_text(encoding="ascii") == checksums(file_hashes), "SHA-256 list does not match the upload")
    seen = set()
    for asset in snapshot["assets"]:
        name = asset["name"]
        require(name in files and name not in seen and asset.get("state") == "uploaded",
                "GitHub readback has an unexpected, duplicate or incomplete upload")
        content_type = asset["content_type"].split(";", 1)[0].strip().lower()
        require(content_type in content_types[name]
                and asset.get("size") == files[name].stat().st_size
                and asset.get("digest") == "sha256:" + file_hashes[name],
                f"GitHub readback does not match the type, size and SHA-256 for {name}")
        seen.add(name)
    require(seen == files.keys(), f"GitHub readback is missing a {channel} asset")
    return {"tag": tag, "release_id": args.release_id, "source_commit": args.source_commit,
            "prerelease": channel == "preview", "draft": not args.published, "assets_verified": len(seen)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("assemble")
    for name in ("shared-manifest", "out", "notes"):
        build.add_argument(f"--{name}", type=Path, required=True)
    for name in ("windows", "macos", "windows-acceptance", "macos-acceptance"):
        build.add_argument(f"--{name}", type=Path, help=f"Legacy 0.1.0 {name}")
    build.add_argument("--candidates", type=Path, help="Four platform-edition directories with installed acceptance")
    check = commands.add_parser("verify")
    for name in ("payload", "release-json"):
        check.add_argument(f"--{name}", type=Path, required=True)
    check.add_argument("--release-id", type=int, required=True)
    check.add_argument("--tag-commit", required=True)
    check.add_argument("--published", action="store_true")
    check.add_argument("--shared-manifest", type=Path)
    for when in ("before", "after"):
        check.add_argument(f"--docker-latest-{when}", help=f"Tag from GitHub releases/latest {when} publication")
    for command in (build, check):
        command.add_argument("--source-commit", required=True)
        command.add_argument("--version", default=VERSION)
        command.add_argument("--channel", choices=("preview", "stable"), default="preview",
                             help="Publish stable releases with prerelease=false and make_latest=false")
    args = parser.parse_args()
    try:
        result = assemble(args) if args.command == "assemble" else verify(args)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, f"Desktop release validation failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
