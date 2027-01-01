#!/usr/bin/env python3
"""Stage synthetic backups and verify exact installed Windows M2 receipts."""

import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import probe

HERE = Path(__file__).resolve().parent
GUEST_REPORT = "windows-m2-candidate.json"
PUBLIC = {GUEST_REPORT, "windows-guest-check.json", "windows-evidence.json", "ntfs-results.json"}
DATABASES = {
    "verified-active.sqlite": (True, 321),
    "verified-previous.sqlite": (False, 322),
    "checkpoint-active.sqlite": (False, 321),
    "checkpoint-previous.sqlite": (False, 322),
    "verified-linux.sqlite": (True, 321),
}
PRIVATE = set(DATABASES) | {"windows-portable.zip"}
MAC = {
    "source_commit": "48e0ef3bf33b8f1281c3d40a531f8d8c15fe6b82",
    "version": "0.27.1-rc.5",
    "frontend_sha256": "ce8fdec6f9e0c7048f83f56e60ce4c694087c42bde674c26408a18cf97183842",
    "capability_contract_sha256": "6298669a0bf584fa9bf0759237f0bc35ddcb855c330662beef8eafa0b57a9277",
    "mac_installer_sha256": "46ca667cecfba111224d7cea3fc8992e98e6f8f90b9f762c1b1ea6878fe3f890",
    "mac_backend_sha256": "40b204f0c254f7504f48d8d6a84e55a1a2d36c783113adc1b28851368f769221",
    "archive_sha256": "5a8b6fb2591c10f42cb5507eab4c6332fb90619f8c274e0b3118f87940c92259",
}
DOCKER_ARCHIVE_SHA = "807e7741d07e06cac8a09338610e15073c139d9a92f8bafb4c89fee155bac3d4"
CASES = {
    "windows-export-and-no-overwrite", "inspect-mac-export", "reject-corrupt-with-original-byte-identical",
    "restore-mac-export-retains-prior-bytes", "recover-interrupted-promotion",
    "same-device-checkpoint-retains-authorization", "restore-linux-export", "checkpoint-junction-boundary",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def archive_state(archive_path, work):
    with zipfile.ZipFile(archive_path) as archive:
        probe.check(sorted(archive.namelist()) == ["manifest.json", "panwatch.db"],
                    "Synthetic archive unexpectedly contains non-fixture files.")
        manifest = json.loads(archive.read("manifest.json"))
        probe.check(manifest["format"] == "panwatch-portable-backup" and manifest["requires_setup"]
                    and manifest["jobs_paused"] and manifest["schema_version"] == 155, "Invalid portable export settings.")
        database = work / "panwatch.db"
        work.mkdir()
        with archive.open("panwatch.db") as source, database.open("xb") as destination:
            shutil.copyfileobj(source, destination)
        probe.check(probe.digest(database) == manifest["files"]["panwatch.db"]["sha256"],
                    "Portable SQLite does not match its own manifest.")
        return probe.inspect_state(database, portable=True)


def stage(args):
    source = args.source.resolve()
    media = args.media.resolve()
    manifest = read_json(media / "candidate.json")
    commit = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    probe.check(commit == manifest["source_commit"], "Fixture source differs from the candidate build.")
    for key in ("source_commit", "version", "frontend_sha256", "capability_contract_sha256"):
        probe.check(manifest[key] == MAC[key], f"Paired macOS archive comes from a different {key}.")
    paired = HERE / "paired-macos-rc5.zip"
    probe.check(probe.digest(paired) == MAC["archive_sha256"], "Expected exact source-matched Mac frozen export.")
    args.fixture = args.fixture.resolve()
    probe.prepare(source, args.fixture)
    template = args.fixture / "源组合 Source" / "panwatch.db"
    prior = args.fixture / "Prior 322" / "panwatch.db"
    (media / "m2").mkdir()
    for original, name in (
        (paired, "mac.zip"), (template, "seed.db"), (prior, "prior-322.db"),
        (args.inputs / "windows/windows-candidate.json", "windows-candidate.json"),
        (args.inputs / "shared/identity.json", "shared-identity.json"),
    ):
        shutil.copyfile(original, media / "m2" / name)
    state = archive_state(paired, args.fixture / "verified-mac-export")
    probe.mutate_archive(paired, media / "m2" / "mac-corrupt.zip")
    docker_export = HERE / "paired-docker-rc5.zip"
    probe.check(probe.digest(docker_export) == DOCKER_ARCHIVE_SHA, "Expected the exact Docker Linux control export.")
    shutil.copyfile(docker_export, media / "m2" / "linux.zip")
    archive_state(docker_export, args.fixture / "verified-docker-export")
    for path in ("run-data-m2.ps1", "windows-probe.ps1", "windows-ntfs-probe.ps1"):
        shutil.copyfile(HERE / path, media / path)
    fixture = {
        "paired_macos": MAC,
        "restored_example": state,
        "docker_control_archive_sha256": DOCKER_ARCHIVE_SHA,
        "files": {entry.name: probe.digest(entry) for entry in sorted((media / "m2").iterdir())},
    }
    probe.save(media / "m2-inputs.json", fixture)
    probe.save(args.receipt, fixture)


def read_serial(args):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("serial_relay", args.m0_scripts / "collect-guest-evidence.py")
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)
    relay.PREFIX = b"PANWATCH_M2 "
    return relay.read_transfer(args.serial, 5)


def collect(args):
    run, terminal, payload = read_serial(args)
    manifest_path = args.media / "candidate.json"
    manifest = read_json(manifest_path)
    fixture = read_json(args.media / "m2-inputs.json")
    probe.check(run == manifest["run"], "Guest frame does not match the candidate invocation.")
    args.output.mkdir()
    args.private.mkdir(mode=0o700)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        probe.check(GUEST_REPORT in names and names <= PUBLIC | PRIVATE and len(names) == len(members),
                    "Invalid Windows M2 evidence files.")
        probe.check(sum(item.file_size for item in members) <= 14 * 1024 * 1024, "M2 evidence is larger than expected.")
        receipt = json.loads(archive.read(GUEST_REPORT))
        probe.check(receipt["role"] == "windows11-x64-m2-candidate" and receipt["protocol"] == "panwatch-windows-m2"
                    and receipt["run"] == run and receipt["manifest_sha256"] == probe.digest(manifest_path)
                    and receipt["result"] == terminal, "M2 guest receipt belongs to a different role or artifact.")
        for name in names:
            if name in PRIVATE:
                probe.check(receipt["private_sha256"][name] == hashlib.sha256(archive.read(name)).hexdigest(),
                            "Private synthetic evidence does not match guest SHA-256.")
            root = args.private if name in PRIVATE else args.output
            (root / name).write_bytes(archive.read(name))

    states = {}
    invalid_states = []
    for name, (portable, quantity) in DATABASES.items():
        if name in names:
            try:
                states[name] = probe.inspect_state(args.private / name, portable=portable, quantity=quantity)
            except (ValueError, OSError, sqlite3.Error):
                invalid_states.append(name)
    outgoing = args.private / "windows-portable.zip"
    linux_reimport = None
    if outgoing.exists():
        try:
            archive_state(outgoing, args.private / "verified-windows-export")
            work = args.private / "linux-from-windows"
            probe.run_probe(work, args.media / "m2/seed.db",
                            [sys.executable, str(args.source.resolve() / "desktop/m0/backend.py")], outgoing)
            linux_reimport = read_json(work / "evidence.json")
        except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
            invalid_states.append("windows-portable.zip")

    tests = read_json(args.output / "windows-evidence.json") if "windows-evidence.json" in names else None
    ntfs = read_json(args.output / "ntfs-results.json") if "ntfs-results.json" in names else None
    mcp = receipt.get("mcp", {})
    ready = bool(
        terminal == "PASS" and receipt["stage"] == "complete" and set(states) == set(DATABASES) and not invalid_states and linux_reimport
        and tests and tests["checks"] == dict.fromkeys(CASES, "PASS")
        and ntfs and ntfs["link_regular_closed_win32_error"] == 0 and ntfs["flush_readwrite_win32_error"] == 0
        and mcp == {"missing_pat": 401, "streamable_http": "PASS", "read_before_restart": "PASS",
                    "stable_loopback_url": True, "read_after_restart": "PASS", "revoked_pat": 401}
        and receipt["fixture_sha256"] == probe.digest(args.media / "m2-inputs.json")
        and tests["linux_archive_sha256"] == fixture["docker_control_archive_sha256"]
        and tests["mac_archive_sha256"] == fixture["paired_macos"]["archive_sha256"]
        and tests["installer_sha256"] == manifest["installer_sha256"]
        and tests["installed_backend_sha256"] == manifest["backend_sha256"]
        and tests["installed_launcher_sha256"] == manifest["launcher_sha256"]
    )
    probe.save(args.output / "m2-host-result.json", {
        "result": "PASS" if ready else "FAIL",
        "source_commit": manifest["source_commit"],
        "build_run_id": manifest["build_run_id"],
        "artifact_id": manifest["artifact_id"],
        "guest_result": terminal,
        "guest_stage": receipt["stage"],
        "business_data": states,
        "invalid_synthetic_states": invalid_states,
        "windows_export_to_host": linux_reimport,
        "mcp": receipt.get("mcp"),
    })
    probe.check(ready, f"Windows M2 did not pass all active gates; final guest stage was {receipt['stage']}.")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    stage_parser = modes.add_parser("stage")
    for arg in ("source", "fixture", "inputs", "media", "receipt"):
        stage_parser.add_argument(f"--{arg}", type=Path, required=True)
    check_parser = modes.add_parser("collect")
    for arg in ("m0-scripts", "serial", "source", "media", "private", "output"):
        check_parser.add_argument(f"--{arg}", type=Path, required=True)
    args = parser.parse_args()
    try:
        {"stage": stage, "collect": collect}[args.mode](args)
    except (ValueError, OSError, TimeoutError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
