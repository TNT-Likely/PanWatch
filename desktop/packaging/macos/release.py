"""Sign or verify a Mac candidate without publishing a GitHub release."""

import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from desktop.m0.stage_launcher import digest_frontend


DMG = "PanWatch-macOS-arm64.dmg"
UPDATE = "PanWatch-macOS-arm64.app.tar.gz"
SIGNATURE = f"{UPDATE}.sig"
CONTRACT = Path(__file__).resolve().parents[2] / "capability-contract.json"
CHECKS = set(json.loads(CONTRACT.read_bytes())["checks"])
MAGIC = {bytes.fromhex(value) for value in ("cffaedfe", "feedfacf", "cafebabe", "cafebabf", "bebafeca")}
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-rc\.[1-9]\d*)?")


def run(*args: str | Path, capture: bool = False) -> str:
    process = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None)
    return process.stdout if capture else ""


def read_json(path: Path) -> dict:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def write_json(path: Path, result: dict) -> None:
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verify_identity(app: Path, version: str, source_commit: str, *, signed: bool, edition: str | None = None) -> dict:
    if VERSION.fullmatch(version) is None or re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("Pass a full source SHA and a stable or rc PanWatch version")
    resources = app / "Contents/Resources"
    identity = read_json(resources / "identity.json")
    frontend = resources / ("static" if edition else "backend/_internal/static")
    if edition and (
        identity.get("edition") != edition
        or (resources / "backend").exists() != (edition == "full")
        or (edition == "full" and not (resources / "backend/panwatch-m0").is_file())
    ):
        raise ValueError("The app resources do not match the requested macOS edition")
    minimum = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if not (
        identity.get("source_commit") == source_commit and identity.get("version") == version
        and identity.get("frontend_sha256") == digest_frontend(frontend)
        and identity.get("capability_contract_sha256") == digest(CONTRACT)
        and minimum.get("CFBundleIdentifier") == "com.tntlikely.panwatch.desktop"
        and minimum.get("LSMinimumSystemVersion") == "14.0"
        and minimum.get("CFBundleShortVersionString") == version.split("-", 1)[0]
        and (not signed or (identity.get("candidate") == "macos-desktop"
                            and re.fullmatch(r"[0-9a-f]{64}", identity.get("updater_public_key_sha256", ""))))
    ):
        raise ValueError("Bundle identity did not match the macOS release inputs")
    executable = app / "Contents/MacOS" / minimum["CFBundleExecutable"]
    if run("/usr/bin/lipo", "-archs", executable, capture=True).strip() != "arm64":
        raise ValueError("The Mac candidate must be Apple Silicon arm64")
    return identity


def mach_files(app: Path) -> list[Path]:
    binaries = []
    for path in app.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as contents:
            if contents.read(4) in MAGIC:
                binaries.append(path)
    return sorted(binaries)


def verify_minimum(app: Path) -> dict:
    declared: Counter = Counter()
    for binary in mach_files(app):
        text = run("/usr/bin/vtool", "-show-build", binary, capture=True)
        minimums = re.findall(r"(?m)^\s*minos\s+(\d+(?:\.\d+){0,2})\s*$", text)
        if not minimums:
            minimums = re.findall(r"\bcmd LC_VERSION_MIN_MACOSX?\n\s*cmdsize \d+\n\s*version ([\d.]+)", text)
        if not minimums:
            raise ValueError(f"Missing macOS minimum in {binary.relative_to(app)}")
        for value in minimums:
            version = (tuple(map(int, value.split("."))) + (0, 0, 0))[:3]
            if version > (14, 0, 0):
                raise ValueError(f"{binary.relative_to(app)} requires macOS {value}")
            declared[value] += 1
    if not declared:
        raise ValueError("The application has no Mach-O files")
    return dict(declared)


def sign_nested(app: Path, identity: str, scratch: Path) -> None:
    if not identity.startswith("Developer ID Application:"):
        raise ValueError("Install a Developer ID Application identity for this candidate")
    jit = "com.apple.security.cs.allow-jit"
    entitlements = {
        "panwatch-m0": {jit: True, "com.apple.security.cs.allow-dyld-environment-variables": True},
        "chrome-headless-shell": {jit: True},
        "node": {jit: True},
    }
    for name, fields in entitlements.items():
        (scratch / f"{name}.plist").write_bytes(plistlib.dumps(fields))
    for binary in mach_files(app / "Contents/Resources"):
        arguments = ["--entitlements", scratch / f"{binary.name}.plist"] if binary.name in entitlements else []
        run("/usr/bin/codesign", "--force", "--options", "runtime", "--timestamp", "--sign", identity, *arguments, binary)
    run("/usr/bin/codesign", "--force", "--options", "runtime", "--timestamp", "--sign", identity, app)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)


def notarize(path: Path, profile: str, result: Path) -> None:
    receipt = json.loads(run(
        "/usr/bin/xcrun", "notarytool", "submit", path, "--keychain-profile", profile,
        "--wait", "--output-format", "json", capture=True,
    ))
    write_json(result, receipt)
    if receipt.get("status") != "Accepted":
        raise ValueError(f"Apple notarization did not accept {path.name}; see {result.name}")


def verify_update_archive(archive: Path) -> None:
    with tarfile.open(archive, "r:gz") as bundle:
        present = False
        for member in bundle:
            name = Path(member.name)
            if not name.parts or name.is_absolute() or name.parts[0] != "PanWatch.app" or ".." in name.parts:
                raise ValueError("The updater archive must contain only the PanWatch application")
            if name == Path("PanWatch.app/Contents/Info.plist") and member.isfile():
                present = True
        if not present:
            raise ValueError("The updater archive does not contain a macOS app")


def package(
    app: Path, output: Path, version: str, source: str, profile: str | None, *, manual_download: bool = False,
    edition: str | None = None,
) -> None:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("Package on an Apple Silicon Mac")
    if manual_download and not profile:
        raise ValueError("Manual macOS downloads require Developer ID notarization")
    if edition and profile and not manual_download:
        raise ValueError("Signed Lite and Full builds require manual download")
    updater_enabled = bool(profile) and not manual_download
    identity = verify_identity(app, version, source, signed=updater_enabled, edition=edition)
    if manual_download and (
        identity.get("candidate") != "macos-desktop" or "updater_public_key_sha256" in identity
    ):
        raise ValueError("Use the exact macOS desktop candidate without updater configuration for a manual download")
    minimums = verify_minimum(app)
    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix=".package-", dir=output) as temporary:
        scratch = Path(temporary)
        signed_app = scratch / app.name
        run("/usr/bin/ditto", app, signed_app)
        if profile:
            signing_identity = os.environ.get("APPLE_SIGNING_IDENTITY", "")
            if updater_enabled and not (
                os.environ.get("TAURI_SIGNING_PRIVATE_KEY") or os.environ.get("TAURI_SIGNING_PRIVATE_KEY_PATH")
            ):
                raise ValueError("Provide the separate Tauri update signing key")
            sign_nested(signed_app, signing_identity, scratch)
            archive = scratch / "notarize.zip"
            run("/usr/bin/ditto", "-c", "-k", "--keepParent", signed_app, archive)
            notarize(archive, profile, output / "app-notarization.json")
            run("/usr/bin/xcrun", "stapler", "staple", signed_app)
            run("/usr/bin/xcrun", "stapler", "validate", signed_app)
            run("/usr/sbin/spctl", "--assess", "--type", "execute", signed_app)
        else:
            run("/usr/bin/codesign", "--force", "--deep", "--sign", "-", signed_app)
            run("/usr/bin/codesign", "--verify", "--deep", "--strict", signed_app)

        image = scratch / "image"
        image.mkdir()
        run("/usr/bin/ditto", signed_app, image / app.name)
        (image / "Applications").symlink_to("/Applications", target_is_directory=True)
        installer = output / (f"PanWatch-{edition.title()}-macOS-arm64.dmg" if edition else DMG)
        if edition == "full":
            # Finish the filesystem image before running LZMA. This avoids a
            # long-lived source mount while compressing the bundled runtime.
            intermediate = scratch / "PanWatch-intermediate.dmg"
            run("/usr/bin/hdiutil", "create", "-volname", "PanWatch", "-srcfolder", image,
                "-format", "UDZO", intermediate)
            run("/usr/bin/hdiutil", "convert", intermediate, "-format", "ULMO", "-o", installer)
        else:
            run("/usr/bin/hdiutil", "create", "-volname", "PanWatch", "-srcfolder", image,
                "-format", "ULMO" if edition else "UDZO", installer)
        if profile:
            run("/usr/bin/codesign", "--force", "--timestamp", "--sign", signing_identity, installer)
            notarize(installer, profile, output / "dmg-notarization.json")
            run("/usr/bin/xcrun", "stapler", "staple", installer)
            run("/usr/bin/xcrun", "stapler", "validate", installer)
        if updater_enabled:
            run("/usr/bin/tar", "--disable-copyfile", "-czf", output / UPDATE, "-C", scratch, app.name)
            verify_update_archive(output / UPDATE)
            run("npx", "--yes", "@tauri-apps/cli@2.13.1", "signer", "sign", "--app-version", version, output / UPDATE)
    run("/usr/bin/hdiutil", "verify", installer)
    if manual_download:
        run("/usr/sbin/spctl", "--assess", "--type", "open", "--context", "context:primary-signature", installer)
    artifacts = [installer.name, UPDATE, SIGNATURE] if updater_enabled else [installer.name]
    write_json(output / "macos-candidate.json", {
        **identity, "arch": "arm64", "os": "macos", "minimum_system": "14.0", "signed": bool(profile),
        "declared_minimums": minimums, "assets": {name: digest(output / name) for name in artifacts},
    })


def verify_release(directory: Path, evidence: Path, public_key: Path, version: str, source: str) -> None:
    if VERSION.fullmatch(version) is None or re.fullmatch(r"[0-9a-f]{40}", source) is None:
        raise ValueError("The release needs a stable or rc version and full source SHA")
    candidate = read_json(directory / "macos-candidate.json")
    assets = candidate["assets"]
    if (candidate.get("version"), candidate.get("source_commit"), candidate.get("os"), candidate.get("arch"),
        candidate.get("minimum_system"), candidate.get("signed")) != (version, source, "macos", "arm64", "14.0", True):
        raise ValueError("The signed macOS candidate does not match the release identity")
    if set(assets) != {DMG, UPDATE, SIGNATURE} or any(digest(directory / name) != checksum for name, checksum in assets.items()):
        raise ValueError("A macOS release artifact is missing or changed")
    if candidate.get("capability_contract_sha256") != digest(CONTRACT):
        raise ValueError("The candidate uses a different macOS acceptance contract")
    for receipt in ("app-notarization.json", "dmg-notarization.json"):
        if read_json(directory / receipt).get("status") != "Accepted":
            raise ValueError("Both the app and the disk image must be notarized")
    acceptance = read_json(evidence)
    if acceptance.get("source_commit") != source or acceptance.get("assets") != assets:
        raise ValueError("Acceptance evidence must cover these exact final artifacts")
    systems = acceptance.get("systems", {})
    if "14.0" not in systems or len(systems) < 2:
        raise ValueError("Verify the minimum macOS 14.0 and a second supported macOS")
    for os_version, cases in systems.items():
        if set(cases) != CHECKS or any(result != "PASS" for result in cases.values()):
            raise ValueError(f"Required acceptance remains incomplete on macOS {os_version}")
    run("/usr/bin/xcrun", "stapler", "validate", directory / DMG)
    key = public_key.read_bytes().strip()
    if hashlib.sha256(key).hexdigest() != candidate.get("updater_public_key_sha256"):
        raise ValueError("The release key differs from the updater key built into PanWatch")
    with TemporaryDirectory(prefix=".verify-update-", dir=directory) as temporary:
        raw_key = Path(temporary) / "update.pub"
        raw_signature = Path(temporary) / "update.sig"
        raw_key.write_bytes(base64.b64decode(key, validate=True))
        raw_signature.write_bytes(base64.b64decode((directory / SIGNATURE).read_bytes().strip(), validate=True))
        run("minisign", "-Vm", directory / UPDATE, "-p", raw_key, "-x", raw_signature)
        comment = next((line for line in raw_signature.read_text(encoding="utf-8").splitlines()
                        if line.startswith("trusted comment: ")), "")
        if f"version:{version}" not in comment.removeprefix("trusted comment: ").split("\t"):
            raise ValueError("The update signature covers a different version")
    verify_update_archive(directory / UPDATE)

    if "-rc." not in version:
        write_json(directory / "macos-update.json", {
            "version": version, "pub_date": datetime.now(timezone.utc).isoformat(),
            "platforms": {"darwin-aarch64": {
                "signature": (directory / SIGNATURE).read_text(encoding="utf-8").strip(),
                "url": f"https://github.com/TNT-Likely/PanWatch/releases/download/{version}/{UPDATE}",
            }},
        })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("package")
    build.add_argument("--app", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--notary-profile")
    build.add_argument(
        "--manual-download", "--manual-preview", action="store_true",
        help="Sign and notarize the app and DMG without generating updater artifacts",
    )
    build.add_argument("--edition", choices=("lite", "full"))
    verify = commands.add_parser("verify-release")
    verify.add_argument("--output", type=Path, required=True)
    verify.add_argument("--evidence", type=Path, required=True)
    verify.add_argument("--public-key", type=Path, required=True)
    for command in (build, verify):
        command.add_argument("--version", required=True)
        command.add_argument("--source-commit", required=True)
    args = parser.parse_args()
    try:
        if args.command == "package":
            package(
                args.app.resolve(), args.output.resolve(), args.version, args.source_commit, args.notary_profile,
                manual_download=args.manual_download, edition=args.edition,
            )
        else:
            verify_release(args.output.resolve(), args.evidence.resolve(), args.public_key.resolve(), args.version, args.source_commit)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"macOS candidate: {error}\n")


if __name__ == "__main__":
    main()
