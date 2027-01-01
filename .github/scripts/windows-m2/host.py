#!/usr/bin/env python3
"""Stage synthetic backups and verify exact installed Windows M2 receipts."""

import argparse
from datetime import datetime
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import sys
import zipfile
import zlib

import probe

HERE = Path(__file__).resolve().parent
GUEST_REPORT = "windows-m2-candidate.json"
PUBLIC = {GUEST_REPORT, "windows-guest-check.json", "windows-evidence.json", "ntfs-results.json"}
DATABASES = {
    "verified-active.sqlite": (True, 321),
    "verified-previous.sqlite": (False, 322),
    "checkpoint-active.sqlite": (False, 321),
    "checkpoint-previous.sqlite": (False, 322),
    "verified-linux.sqlite": (True, 323),
}
WINDOWS_EXPORT = "windows-portable.zip"
PRIVATE = set(DATABASES) | {WINDOWS_EXPORT}
PAIR_RECEIPT = HERE / "paired-rc8-identity.json"
CASES = {
    "windows-export-and-no-overwrite", "inspect-mac-export", "reject-corrupt-with-original-byte-identical",
    "restore-mac-export-retains-prior-bytes", "recover-interrupted-promotion",
    "same-device-checkpoint-retains-authorization", "restore-linux-export", "checkpoint-junction-boundary",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verify_candidate_binding(manifest):
    pair = read_json(PAIR_RECEIPT)
    probe.check(pair["result"] == "PASS" and manifest["candidate"] == "windows-desktop",
                "Expected the verified production Windows candidate.")
    fields = {
        **{key: key for key in ("source_commit", "version", "frontend_sha256", "capability_contract_sha256")},
        "build_run_id": "hosted_build_run_id",
        "installer_sha256": "windows_installer_sha256",
        "backend_sha256": "windows_producer_backend_sha256",
        "launcher_sha256": "windows_producer_launcher_sha256",
    }
    for name, key in fields.items():
        probe.check(manifest.get(name) == pair[key], f"Candidate does not match the exact RC8 pairing: {name}.")
    return pair


def archive_state(archive_path, work, quantity=321):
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
        return probe.inspect_state(database, portable=True, quantity=quantity)


def verify_return_payload(path, reference):
    """Allow only the product's two-entry ZIP containing the same synthetic seed bytes."""
    probe.check(path.stat().st_size <= 128 * 1024, "Synthetic portable ZIP exceeds its QA size budget.")
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive, zipfile.ZipFile(reference) as expected:
        members = archive.infolist()
        probe.check([member.filename for member in members] == ["panwatch.db", "manifest.json"]
                    and not archive.comment, "Portable ZIP envelope differs from the fixture.")
        offset = 0
        entries = {}
        for member in members:
            name = member.filename.encode("ascii")
            maximum = expected.getinfo("panwatch.db").file_size if name == b"panwatch.db" else 4096
            probe.check(member.header_offset == offset and member.flag_bits == 0 and not member.extra
                        and not member.comment and member.compress_type == zipfile.ZIP_DEFLATED
                        and 0 < member.file_size <= maximum, "Unexpected portable ZIP member metadata.")
            header = struct.unpack_from("<4s5H3I2H", raw, offset)
            start = offset + 30 + len(name)
            probe.check(header[0] == b"PK\x03\x04" and header[2] == 0 and header[3] == zipfile.ZIP_DEFLATED
                        and header[6:11] == (member.CRC, member.compress_size, member.file_size, len(name), 0)
                        and raw[offset + 30:start] == name, "Invalid portable ZIP local header.")
            offset = start + member.compress_size
            decoder = zlib.decompressobj(-zlib.MAX_WBITS)
            payload = decoder.decompress(raw[start:offset], member.file_size + 1)
            probe.check(decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data
                        and payload == archive.read(member), "Unexpected data in a portable ZIP payload.")
            entries[member.filename] = payload
        central_size = sum(46 + len(member.filename) for member in members)
        end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 2, 2, central_size, offset, 0)
        probe.check(archive.start_dir == offset and raw[offset + central_size:] == end,
                    "Unexpected trailing data in the portable ZIP.")

        database = entries["panwatch.db"]
        reference_database = expected.read("panwatch.db")
    # SQLite's 4-byte writer version changes across platforms. Every other byte,
    # including unused pages and the rest of the header, must match the host seed.
    probe.check(len(database) == len(reference_database) and database[:96] == reference_database[:96]
                and database[100:] == reference_database[100:]
                and 3_000_000 <= int.from_bytes(database[96:100], "big") < 4_000_000,
                "Windows SQLite does not match the redacted synthetic seed.")
    manifest = json.loads(entries["manifest.json"])
    expected_fields = {
        "format": "panwatch-portable-backup", "version": 1, "schema_version": 155,
        "created_at": manifest["created_at"],
        "files": {"panwatch.db": {"sha256": hashlib.sha256(database).hexdigest(), "bytes": len(database)}},
        "requires_setup": True, "jobs_paused": True,
    }
    timestamp = datetime.fromisoformat(manifest["created_at"])
    probe.check(timestamp.tzname() == "UTC" and timestamp.isoformat() == manifest["created_at"]
                and entries["manifest.json"] == json.dumps(expected_fields, ensure_ascii=False).encode(),
                "Portable ZIP manifest contains unexpected data.")


def stage(args):
    source = args.source.resolve()
    media = args.media.resolve()
    manifest = read_json(media / "candidate.json")
    pair = verify_candidate_binding(manifest)
    commit = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    probe.check(commit == pair["source_commit"], "Fixture source differs from the candidate build.")
    paired = HERE / "paired-macos-rc8.zip"
    probe.check(probe.digest(paired) == pair["mac_fixture_archive_sha256"],
                "Expected exact source-matched RC8 Mac frozen export.")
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
    docker_export = HERE / "paired-docker-rc8.zip"
    probe.check(probe.digest(docker_export) == pair["docker_fixture_archive_sha256"],
                "Expected the exact RC8 production Docker image export.")
    shutil.copyfile(docker_export, media / "m2" / "linux.zip")
    docker_state = archive_state(docker_export, args.fixture / "verified-docker-export",
                                 pair["docker_fixture_sample_quantity"])
    for path in ("run-data-m2.ps1", "windows-probe.ps1", "windows-ntfs-probe.ps1"):
        shutil.copyfile(HERE / path, media / path)
    fixture = {
        "paired_artifact_identity": pair,
        "paired_macos": {
            "archive_sha256": pair["mac_fixture_archive_sha256"],
            "installer_sha256": pair["macos_installer_sha256"],
            "backend_sha256": pair["macos_backend_sha256"],
        },
        "restored_example": state,
        "paired_docker": {
            "archive_sha256": pair["docker_fixture_archive_sha256"],
            "production_image_sha256": pair["docker_production_image_sha256"],
            "restored_example": docker_state,
        },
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
    pair = verify_candidate_binding(manifest)
    fixture = read_json(args.media / "m2-inputs.json")
    probe.check(fixture["paired_artifact_identity"] == pair, "Guest fixture identity differs from the RC8 pairing.")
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
    outgoing = args.private / WINDOWS_EXPORT
    linux_reimport = None
    outgoing_digest = None
    if outgoing.exists():
        try:
            outgoing_digest = probe.digest(outgoing)
            archive_state(outgoing, args.private / "verified-windows-export")
            work = args.private / "linux-from-windows"
            probe.run_probe(work, args.media / "m2/seed.db",
                            [sys.executable, str(args.source.resolve() / "desktop/m0/backend.py")], outgoing)
            linux_reimport = read_json(work / "evidence.json")
        except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
            invalid_states.append(WINDOWS_EXPORT)

    tests = read_json(args.output / "windows-evidence.json") if "windows-evidence.json" in names else None
    ntfs = read_json(args.output / "ntfs-results.json") if "ntfs-results.json" in names else None
    mcp = receipt.get("mcp", {})
    mcp_ready = (
        receipt.get("checks", {}).get("mcp_pat_lifecycle") == "PASS"
        and receipt.get("backend_sha256") == manifest["backend_sha256"]
        and receipt.get("launcher_sha256") == manifest["launcher_sha256"]
        and mcp == {"missing_pat": 401, "streamable_http": "PASS", "read_before_restart": "PASS",
                    "stable_loopback_url": True, "read_after_restart": "PASS", "revoked_pat": 401}
    )
    ready = bool(
        terminal == "PASS" and receipt["stage"] == "complete" and set(states) == set(DATABASES) and not invalid_states and linux_reimport
        and tests and tests["checks"] == dict.fromkeys(CASES, "PASS")
        and ntfs and ntfs["link_regular_closed_win32_error"] == 0 and ntfs["flush_readwrite_win32_error"] == 0
        and mcp_ready
        and receipt["fixture_sha256"] == probe.digest(args.media / "m2-inputs.json")
        and tests["linux_archive_sha256"] == fixture["paired_docker"]["archive_sha256"] == pair["docker_fixture_archive_sha256"]
        and tests.get("windows_archive_sha256") == outgoing_digest
        and tests["mac_archive_sha256"] == fixture["paired_macos"]["archive_sha256"] == pair["mac_fixture_archive_sha256"]
        and tests["installer_sha256"] == manifest["installer_sha256"]
        and tests["installed_backend_sha256"] == manifest["backend_sha256"]
        and tests["installed_launcher_sha256"] == manifest["launcher_sha256"]
    )
    handoff = {"status": "withheld", "reason": "Guest and host acceptance gates did not all pass."}
    if ready:
        try:
            verify_return_payload(outgoing, args.private / "linux-from-windows/组合 portable.zip")
        except (ValueError, OSError, KeyError, TypeError, struct.error, zlib.error, zipfile.BadZipFile):
            handoff = {"status": "withheld", "reason": "Portable ZIP did not match the strictly redacted host seed."}
        else:
            args.portable_output.mkdir()
            original = args.portable_output / WINDOWS_EXPORT
            shutil.copyfile(outgoing, original)
            probe.check(probe.digest(original) == outgoing_digest, "Staged handoff does not match the validated guest ZIP.")
            handoff = {"status": "verified", "file": WINDOWS_EXPORT, "sha256": outgoing_digest}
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
        "windows_portable_handoff": handoff,
        "paired_docker": fixture["paired_docker"],
        "paired_artifact_identity": pair,
        "m1_mcp_gate": {
            "result": "PASS" if mcp_ready else "FAIL",
            "candidate_manifest_sha256": receipt["manifest_sha256"],
            "installed_backend_sha256": receipt.get("backend_sha256"),
        },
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
    for arg in ("m0-scripts", "serial", "source", "media", "private", "output", "portable-output"):
        check_parser.add_argument(f"--{arg}", type=Path, required=True)
    args = parser.parse_args()
    try:
        {"stage": stage, "collect": collect}[args.mode](args)
    except (ValueError, OSError, TimeoutError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
