"""Preflight the RC7 NSIS installed backup executable on Windows Server."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import zipfile

import probe
from return_payload import verify_return_payload

HERE = Path(__file__).resolve().parent
ARTIFACT_ID = 18386077400


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


PAIR = read_json(HERE / "paired-rc7-identity.json")
SOURCE = PAIR["source_commit"]
VERSION = PAIR["version"]
BUILD_RUN = int(PAIR["hosted_build_run_id"])
FIXTURES = {
    "macos": (PAIR["mac_fixture_archive_sha256"], 321),
    "docker": (PAIR["docker_fixture_archive_sha256"], PAIR["docker_fixture_sample_quantity"]),
}


def inspect_archive(path, scratch, quantity):
    probe.check(0 < path.stat().st_size <= 128 * 1024, "Unexpected portable archive size")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        probe.check([member.filename for member in members] == ["panwatch.db", "manifest.json"]
                    and not archive.comment
                    and all(not member.extra and not member.comment and member.flag_bits == 0 for member in members),
                    "Unexpected portable archive envelope")
        probe.check(0 < members[0].file_size <= 2 * 1024 * 1024 and 0 < members[1].file_size <= 4096,
                    "Unexpected portable member size")
        manifest = json.loads(archive.read("manifest.json"))
        data = archive.read("panwatch.db")
    digest = hashlib.sha256(data).hexdigest()
    probe.check(set(manifest) == {"format", "version", "schema_version", "created_at", "files", "requires_setup", "jobs_paused"}
                and manifest["format"] == "panwatch-portable-backup" and manifest["version"] == 1
                and manifest["schema_version"] == 155 and manifest["requires_setup"] is True
                and manifest["jobs_paused"] is True and manifest["files"] == {
                    "panwatch.db": {"bytes": len(data), "sha256": digest},
                }, "Unexpected portable manifest")
    database = scratch / "panwatch.db"
    scratch.mkdir()
    database.write_bytes(data)
    summary = probe.inspect_state(database, portable=True, quantity=quantity)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        probe.check(db.execute("PRAGMA quick_check").fetchone() == ("ok",), "Portable fixture SQLite is damaged")
        probe.check(not db.execute("SELECT 1 FROM app_settings WHERE key LIKE 'auth_%' OR key='jwt_secret'").fetchone(),
                    "Portable fixture contains local sign-in settings")
        probe.check(not db.execute("SELECT 1 FROM ai_services WHERE coalesce(api_key,'')!='' OR coalesce(base_url,'')!=''").fetchone(),
                    "Portable fixture contains AI service credentials")
        probe.check(not db.execute("SELECT 1 FROM notify_channels WHERE coalesce(config,'{}')!='{}' OR enabled").fetchone(),
                    "Portable fixture contains a notification configuration")
        probe.check(not db.execute("SELECT 1 FROM data_sources WHERE coalesce(config,'{}')!='{}'").fetchone(),
                    "Portable fixture contains an external data-source configuration")
        probe.check(not db.execute("SELECT 1 FROM personal_access_tokens").fetchone(), "Portable fixture contains PAT records")
    return summary


def audit(args):
    args.work.mkdir(parents=True)
    results = {}
    for kind, (digest, quantity) in FIXTURES.items():
        fixture = HERE / f"paired-{kind}-rc7.zip"
        probe.check(probe.digest(fixture) == digest, f"Unexpected {kind} fixture SHA-256")
        results[kind] = {"archive_sha256": digest, "state": inspect_archive(fixture, args.work / kind, quantity)}
    probe.save(args.receipt, {
        "role": "redacted-synthetic-rc7-fixture-audit", "source_commit": SOURCE, "version": VERSION,
        "macos_installer_sha256": PAIR["macos_installer_sha256"],
        "macos_backend_sha256": PAIR["macos_backend_sha256"],
        "production_docker_image": PAIR["docker_production_image_sha256"],
        "states": results,
    })


def verify_identity(args):
    bindings = read_json(args.provenance)
    probe.check(bindings["build_run_id"] == BUILD_RUN and bindings["source_commit"] == SOURCE
                and bindings["artifacts"]["windows"]["id"] == ARTIFACT_ID, "Unexpected paired GitHub build or Windows artifact")
    published = read_json(args.inputs / "windows/windows-candidate.json")
    shared = read_json(args.inputs / "shared/identity.json")
    expected = {name: PAIR[name] for name in ("source_commit", "version", "frontend_sha256", "capability_contract_sha256")}
    probe.check(PAIR["result"] == "PASS" and shared == expected, "Shared frontend belongs to a different RC7 build")
    probe.check(read_json(args.installed_metadata) == published == (expected | {
        "arch": "x86_64", "candidate": "windows-desktop", "minimum_system": "11", "os": "windows",
        "signed": PAIR["windows_signed_for_distribution"],
        "backend_sha256": PAIR["windows_producer_backend_sha256"],
        "launcher_sha256": PAIR["windows_producer_launcher_sha256"],
        "assets": {"PanWatch-Windows-x64-setup.exe": PAIR["windows_installer_sha256"]},
    }), "Installed NSIS bytes differ from exact paired Windows metadata")
    audit_receipt = read_json(args.fixture_audit)
    probe.check(audit_receipt["source_commit"] == SOURCE and audit_receipt["version"] == VERSION
                and {kind: item["archive_sha256"] for kind, item in audit_receipt["states"].items()}
                == {kind: digest for kind, (digest, _) in FIXTURES.items()}, "Unexpected portable fixture audit")
    return published


def run(args):
    args.work = args.work.resolve()
    args.install = args.install.resolve()
    candidate = verify_identity(args)
    probe.prepare(args.source.resolve(), args.work)
    report = {
        "role": "installed-rc7-windows-server-frozen-maintenance-preflight",
        "status": "FAIL", "source_commit": SOURCE, "version": VERSION, "build_run_id": BUILD_RUN,
        "windows_artifact_id": ARTIFACT_ID, "installed": candidate, "operations": {},
    }
    backend = args.install / "backend/panwatch-m0.exe"
    probe.check(probe.digest(backend) == candidate["backend_sha256"], "Actual installed backend differs from published bytes")
    seed = args.work / "源组合 Source" / "panwatch.db"
    prior = args.work / "Prior 322" / "panwatch.db"
    fixture = {kind: HERE / f"paired-{kind}-rc7.zip" for kind in FIXTURES}
    corrupt = args.work / "damaged archive.zip"
    probe.mutate_archive(fixture["macos"], corrupt)
    runtime = args.work / "runtime"
    runtime.mkdir()
    outgoing = args.work / "Windows 组合.zip"
    environment = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT") if k in os.environ}
    environment.update(TEMP=str(runtime), TMP=str(runtime), HOME=str(runtime), PYTHONUTF8="1")
    current = ""

    def observe(name, action):
        nonlocal current
        current = name
        try:
            report["operations"][name] = {"result": "PASS", "observed": action()}
        except (ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
            report["operations"][name] = {"result": "FAIL", "exception": type(error).__name__, "detail": str(error)}
        probe.save(args.receipt, report)

    def invoke(data, flag, path=None, code=0):
        command = [str(backend), "--data-dir", str(data), flag]
        if path is not None:
            command.append(str(path))
        process = subprocess.run(command, cwd=runtime, env=environment, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=150)
        (runtime / f"{current}-{flag[2:]}.stderr").write_text(process.stderr, encoding="utf-8")
        probe.check(process.returncode == code, f"{flag} returned {process.returncode}; expected {code}")
        lines = process.stdout.strip().splitlines()
        probe.check(bool(lines), f"{flag} emitted no maintenance receipt")
        return json.loads(lines[-1])

    def profile(name, database):
        directory = args.work / name
        directory.mkdir()
        shutil.copyfile(database, directory / "panwatch.db")
        return directory

    def previous(response, database, expected):
        path = Path(response["recovery_directory"]).resolve()
        probe.check(path.parent == args.work and path.is_dir(), "Recovery directory escaped the synthetic QA area")
        retained = path / "panwatch.db"
        probe.check(probe.digest(retained) == probe.digest(database), "Recovery did not retain the original database bytes")
        return probe.inspect_state(retained, portable=False, quantity=expected)

    def import_archive(kind, archive, quantity):
        target = profile(f"目标 {kind}", prior)
        details = invoke(target, "--inspect-backup", archive)
        probe.check(details["schema_version"] == 155 and details["requires_setup"] and details["jobs_paused"],
                    "Frozen inspection did not recognize the expected portable format")
        saved = invoke(target, "--restore-backup", archive)
        return {"incoming_sha256": probe.digest(archive), "restored": probe.inspect_state(
            target / "panwatch.db", portable=True, quantity=quantity), "retained_previous": previous(saved, prior, 322)}

    def export_and_reopen():
        invoke(seed.parent, "--export-backup", outgoing)
        before = probe.digest(outgoing)
        invoke(seed.parent, "--export-backup", outgoing, code=1)
        probe.check(probe.digest(outgoing) == before, "Repeated export changed the previously committed archive")
        audit_result = inspect_archive(outgoing, args.work / "windows-export-audit", 321)
        restored = import_archive("windows", outgoing, 321)
        return {"archive_sha256": before, "no_overwrite": True, "portable_data": audit_result, "reimport": restored}

    def reject_corruption():
        target = profile("目标 corruption", prior)
        for flag in ("--inspect-backup", "--restore-backup"):
            receipt = invoke(target, flag, corrupt, code=1)
            probe.check("checksum" in receipt["message"], f"{flag} failed outside the approved checksum test")
        probe.check(probe.digest(target / "panwatch.db") == probe.digest(prior)
                    and not list(args.work.glob(target.name + ".before-restore-*")),
                    "Rejected archive changed the previous workspace")
        return {"bad_archive_sha256": probe.digest(corrupt), "original_bytes_unchanged": True}

    def restore_checkpoint():
        target = profile("目标 checkpoint", seed)
        made = invoke(target, "--checkpoint")
        path = Path(made["recovery_directory"]).resolve()
        probe.check(path.parent == args.work and made["schema_version"] == 155, "Invalid synthetic upgrade checkpoint")
        shutil.copyfile(prior, target / "panwatch.db")
        recovered = invoke(target, "--restore-checkpoint", path)
        return {"restored": probe.inspect_state(target / "panwatch.db", portable=False, quantity=321),
                "retained_previous": previous(recovered, prior, 322)}

    def recover_interrupted():
        target = profile("目标 interrupted", prior)
        txn = "a" * 32
        previous_path = args.work / f"{target.name}.before-restore-{txn}"
        stage_path = args.work / f".{target.name}.restore-{txn}"
        journal = args.work / f".{target.name}.restore.json"
        target.rename(previous_path)
        profile(stage_path.name, seed)
        probe.save(journal, {"transaction": txn, "had_data": True})
        invoke(target, "--checkpoint")
        probe.check(not stage_path.exists() and not previous_path.exists() and not journal.exists()
                    and probe.digest(target / "panwatch.db") == probe.digest(prior),
                    "Interrupted promotion did not restore the original workspace")
        return {"original_bytes_unchanged": True, "recovery_intent_removed": True}

    def reject_junction():
        target = profile("junction-workspace", seed)
        other = args.work / "owned-junction-target"
        other.mkdir()
        marker = other / "synthetic-marker.txt"
        marker.write_bytes(b"Synthetic preflight marker\n")
        link = target / "junction"
        creation = subprocess.run([environment["COMSPEC"], "/D", "/C", "mklink", "/J", str(link), str(other)],
                                  cwd=runtime, capture_output=True, check=False)
        probe.check(creation.returncode == 0 and link.lstat().st_reparse_tag == 0xA0000003,
                    "Failed to create an owned NTFS test junction")
        refused = invoke(target, "--checkpoint", code=1)
        probe.check("directory junction" in refused["message"] and marker.read_bytes() == b"Synthetic preflight marker\n"
                    and not list(args.work.glob(target.name + ".upgrade-*")),
                    "Installed frozen backend did not reject the owned directory junction cleanly")
        return {"guard": "REJECTED", "target_unchanged": True}

    observe("windows_portable_export_no_overwrite_and_reimport", export_and_reopen)
    observe("paired_macos_export_restore", lambda: import_archive("macos", fixture["macos"], 321))
    observe("paired_production_docker_export_restore", lambda: import_archive("docker", fixture["docker"], 323))
    observe("corrupt_archive_rejected_with_original_retained", reject_corruption)
    observe("same_device_checkpoint_and_restore", restore_checkpoint)
    observe("interrupted_promotion_recovered", recover_interrupted)
    observe("owned_directory_junction_rejected", reject_junction)
    passed = all(value["result"] == "PASS" for value in report["operations"].values())
    report["return_handoff"] = {"status": "WITHHELD"}
    if passed:
        baseline = args.work / "redacted-source-reference.zip"
        source = args.source.resolve() / "desktop/m0/backend.py"
        try:
            subprocess.run(
                [sys.executable, str(source), "--data-dir", str(seed.parent), "--export-backup", str(baseline)],
                cwd=runtime, env=environment, capture_output=True, check=True, timeout=60,
            )
            verify_return_payload(outgoing, baseline)
            expected = report["operations"]["windows_portable_export_no_overwrite_and_reimport"]["observed"]["archive_sha256"]
            probe.check(probe.digest(outgoing) == expected, "The outgoing ZIP changed after validation.")
            with args.return_zip.open("xb") as destination, outgoing.open("rb") as original:
                shutil.copyfileobj(original, destination)
            probe.check(probe.digest(args.return_zip) == expected, "The staged ZIP differs from the validated Windows export.")
            report["return_handoff"] = {"status": "VERIFIED", "sha256": expected}
        except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile):
            args.return_zip.unlink(missing_ok=True)
            report["return_handoff"]["reason"] = "Exact synthetic ZIP payload verification or staging failed."
    report["status"] = "PASS" if passed else "FAIL"
    probe.save(args.receipt, report)
    for label, outcome in report["operations"].items():
        print(f"{label}: {outcome['result']}")
    probe.check(passed, "One or more installed RC7 maintenance checks failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    audit_parser = commands.add_parser("audit")
    for name in ["work", "receipt"]:
        audit_parser.add_argument(f"--{name}", required=True, type=Path)
    run_parser = commands.add_parser("run")
    for name in ["work", "receipt", "source", "install", "provenance", "inputs", "installed-metadata", "fixture-audit", "return-zip"]:
        run_parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    try:
        {"audit": audit, "run": run}[args.action](args)
    except (ValueError, OSError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
