#!/usr/bin/env python3
"""Stage and validate the RC9 remote desktop path in the established LTSC KVM harness."""

import argparse
import hashlib
import importlib.util
import io
import json
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import sys
import uuid
import zipfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ORIGIN = "https://10.0.2.100:8443"
REPORT = "windows11-remote-candidate.json"
GUEST = "windows-guest-check.json"
IMAGES = {"remote-account-window.png", "remote-notification-window.png"}
ROLE = "windows11-x64-preview-d14"
SCOPE = "native-windows-cloud-job-after-exit"
CHECKS = {
    "windows_11_24h2_x64",
    "exact_nsis_and_resources",
    "normal_remote_chooser",
    "local_assets_and_loopback_origin_guards",
    "real_https_setup_and_account_write",
    "remote_restart_account_readback",
    "remote_no_local_business_data",
    "native_app_and_gateway_quit_after_both_starts",
    "authenticated_cloud_rule_before_exit",
    "three_cloud_scans_and_one_notice_after_native_quit",
    "native_inbox_reads_same_notice_after_reopen",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def load_asset(scripts, name):
    path = scripts / f"{name}.py"
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_digest(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "Expected a lowercase SHA-256")
    return value


def stage(args):
    expected = read_json(args.shared_manifest)
    require(set(expected) == {"source_commit", "frontend_sha256", "version", "capability_contract_sha256",
                              "server_compatibility_version"},
            "Expected the Desktop preview's exact shared identity, including server compatibility")
    require(expected["server_compatibility_version"] == "0.27.0",
            "The Desktop preview must declare server compatibility 0.27.0")
    require(re.fullmatch("[a-f0-9]{40}", expected["source_commit"]), "Expected a full committed source SHA")
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", expected["version"]), "Invalid candidate version")
    require(expected["source_commit"] == args.source_commit, "Shared manifest is for a different source commit")
    require(expected["version"] == args.version, "Shared manifest is for a different candidate version")
    for field in ("frontend_sha256", "capability_contract_sha256"):
        check_digest(expected[field])
    metadata = read_json(args.candidate_metadata) if args.candidate_metadata else None
    installer_sha = args.installer_sha256
    backend_sha = args.backend_sha256
    launcher_sha = args.launcher_sha256
    if metadata:
        require(all(metadata.get(key) == expected[key] for key in expected), "Windows candidate and shared manifests differ")
        require(metadata.get("candidate") == args.candidate and metadata.get("os") == "windows"
                and metadata.get("arch") == "x86_64", "Windows metadata has an unexpected platform or role")
        asset_sha = metadata["assets"].get(args.installer.name)
        require(not installer_sha or installer_sha == asset_sha, "CLI and candidate metadata NSIS hashes differ")
        require(not backend_sha or backend_sha == metadata.get("backend_sha256"), "CLI and metadata backend hashes differ")
        require(not launcher_sha or launcher_sha == metadata.get("launcher_sha256"), "CLI and metadata launcher hashes differ")
        installer_sha = asset_sha
        backend_sha = metadata.get("backend_sha256")
        launcher_sha = metadata.get("launcher_sha256")
    require(file_sha(args.installer) == check_digest(installer_sha), "Downloaded NSIS installer SHA-256 differs")
    require(re.fullmatch("[1-9][0-9]*", args.artifact_id) and re.fullmatch("[1-9][0-9]*", args.build_run_id),
            "GitHub artifact and build run IDs must be decimal")
    for name in (args.launcher_name, args.backend_name):
        require(re.fullmatch(r"[A-Za-z0-9._ -]+\.exe", name), "Expected a file basename ending .exe")
    require(re.fullmatch(r"[A-Za-z0-9.-]+", args.app_identifier), "Invalid Tauri application identifier")
    for digest in (backend_sha, launcher_sha):
        if digest:
            check_digest(digest)
    require(args.candidate == "windows-desktop", "M1 expects the production Windows candidate role")

    args.media.mkdir(mode=0o700, parents=True, exist_ok=False)
    upstream = load_asset(args.m0_scripts, "real-upstream")
    upstream.SERVICE_VERSION = expected["server_compatibility_version"]
    upstream.prepare(args.upstream, args.openssl)
    run = uuid.uuid4().hex
    receipt = dict(
        expected,
        run=run, candidate=args.candidate, artifact_id=args.artifact_id, build_run_id=args.build_run_id,
        shared_manifest_sha256=file_sha(args.shared_manifest), installer_sha256=installer_sha,
        candidate_metadata_sha256=file_sha(args.candidate_metadata) if args.candidate_metadata else None,
        backend_sha256=backend_sha, launcher_sha256=launcher_sha,
        backend_name=args.backend_name, launcher_name=args.launcher_name,
        app_identifier=args.app_identifier, remote_ca_sha256=file_sha(args.upstream / "qa-ca.pem"),
        remote_origin=ORIGIN, scope=SCOPE, server_version=expected["server_compatibility_version"],
    )
    control = {"run": run, "control_key": secrets.token_hex(24),
               "login": {"username": "desktop-qa", "password": secrets.token_hex(24)}}
    for destination in (args.upstream, args.media):
        path = destination / "d14-private.json"
        save_json(path, control)
        path.chmod(0o600)
    answer = (args.m0_scripts / "Autounattend.xml").read_text(encoding="utf-8")
    old = "'run-kvm-guest.ps1') -RemoteOnly;"
    require(answer.count(old) == 1 and answer.count("__EPHEMERAL_QA_PASSWORD__") == 2,
            "Pinned KVM first-logon template changed")
    answer = answer.replace(old, "'start-candidate-guest.ps1');")
    answer = answer.replace("powershell.exe -NoProfile -WindowStyle", "powershell.exe -NoProfile -Sta -WindowStyle")
    locate_media = "foreach ($volume in [IO.DriveInfo]::GetDrives())"
    require(answer.count(locate_media) == 1, "Pinned KVM media discovery changed")
    first_logon = (
        "$port = [IO.Ports.SerialPort]::new('COM1', 115200); "
        "try { $port.WriteTimeout = 2000; $port.Open(); $port.WriteLine('PANWATCH_BOOT1 first-logon') } "
        "catch {} finally { $port.Dispose() }; "
    )
    answer = answer.replace(locate_media, first_logon + locate_media)
    answer = answer.replace("__EPHEMERAL_QA_PASSWORD__", f"Qa!{secrets.token_hex(18)}a9")
    answer_path = args.media / "Autounattend.xml"
    answer_path.write_text(answer, encoding="utf-8")
    answer_path.chmod(0o600)
    for source, destination in (
        (args.installer, "PanWatch-candidate-setup.exe"),
        (args.upstream / "qa-ca.pem", "qa-ca.pem"),
        (ROOT / "start-candidate-guest.ps1", "start-candidate-guest.ps1"),
        (ROOT / "run-candidate-guest.ps1", "run-candidate-guest.ps1"),
        (args.m0_scripts / "windows-guest-check.ps1", "windows-guest-check.ps1"),
    ):
        shutil.copyfile(source, args.media / destination)
    save_json(args.media / "candidate.json", receipt)
    print(f"Remote-only native desktop QA media staged for {run}")


def serve(args):
    manifest = read_json(args.manifest)
    source = args.source.resolve()
    resolved = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    require(resolved == manifest["source_commit"], "Use a clean checkout at the exact candidate source commit")
    upstream = load_asset(args.m0_scripts, "real-upstream")
    upstream.BASELINE = resolved
    upstream.SERVICE_VERSION = manifest["server_version"]
    upstream.serve(source, args.upstream.resolve(), load_asset(args.m0_scripts, "d14-schedule").run)


def verify_capture(name, data):
    require(len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", f"Invalid PNG evidence {name}")
    width, height = struct.unpack(">II", data[16:24])
    require(600 <= width <= 7680 and 400 <= height <= 4320, f"Screenshot dimensions outside expected range for {name}")


def verify_receipt_identity(report, manifest_path, run):
    require(report["protocol"] == "panwatch-windows-candidate1" and report["role"] == ROLE and report["scope"] == SCOPE,
            "Evidence is for a different acceptance stage or platform")
    require(report["run"] == run and report["manifest_sha256"] == file_sha(manifest_path),
            "Guest receipt is for a different candidate manifest")


def verify_pass(report, manifest, guest):
    require(guest["accepted"] and guest["secure_boot"] and guest["architecture"] == 9, "Guest preconditions did not pass")
    require(report["result"] == "PASS" and report["stage"] == "complete" and report["checks"] == dict.fromkeys(CHECKS, "PASS"),
            "The guest did not pass each required remote-only scenario")
    expected_installation = {
        "mode": "current-user-nsis-default",
        "registry": r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch",
        "location": r"LocalAppData\PanWatch",
        "clean_before_install": True,
        "exact_registered_path": True,
        "no_resource_redirects": True,
    }
    require(report["installation"] == expected_installation, "Default clean current-user NSIS registration evidence is missing")
    for key in ("source_commit", "version", "candidate", "frontend_sha256", "capability_contract_sha256",
                "server_compatibility_version"):
        require(report["identity"][key] == manifest[key], f"Guest tested a different {key}")
    for key in ("launcher_sha256", "backend_sha256"):
        check_digest(report[key])
        if manifest[key]:
            require(report[key] == manifest[key], f"Guest {key} differs from build metadata")
    require(report["loopback"] == {"static": 200, "no_session": 403, "unrelated_origin": 403, "installed_index_match": True},
            "Desktop same-origin evidence is incomplete")
    require(report["remote_account"] == f"QA Windows Remote {manifest['run'][:8]}", "Unexpected remote synthetic account identifier")

    quit_attempts = report["quit_attempts"]
    stages = ("remote-native-menu-quit-first", "remote-native-menu-quit-after-restart")
    require(len(quit_attempts) == len(stages), "Expected two preserved native menu quit results")
    require(len({attempt["app_pid"] for attempt in quit_attempts}) == 2
            and len({attempt["worker_pid"] for attempt in quit_attempts}) == 2,
            "Reopen did not use different application and gateway processes")
    for stage, attempt in zip(stages, quit_attempts, strict=True):
        require(attempt["stage"] == stage and attempt["action"] == "native_panwatch_menu"
                and attempt["command_queued"] is True and 0 < attempt["menu_command_id"] < 0xF000
                and attempt["app_running"] is False and attempt["worker_running"] is False
                and attempt["app_exit_code"] == 0, "The normal native menu did not exit both owned processes")


def unpack_evidence(zip_bytes, manifest_path, output, run, transfer_status):
    manifest = read_json(manifest_path)
    require(run == manifest["run"] and manifest["scope"] == SCOPE, "Unexpected remote-only test manifest or run")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        required = {REPORT, GUEST} | IMAGES
        require(len(members) == len(names) and REPORT in names and names <= required,
                "Unexpected remote-only evidence ZIP entries")
        require(sum(member.file_size for member in members) <= 12 * 1024 * 1024, "Expanded evidence exceeds size limit")
        files = {name: archive.read(name) for name in names}
    report = json.loads(files[REPORT])
    verify_receipt_identity(report, manifest_path, run)
    require(report["result"] == transfer_status, "Serial status disagrees with candidate receipt")
    if report["result"] == "PASS":
        require(names == required, "Passing remote-only report lacks Windows identity or captured window")
        verify_pass(report, manifest, json.loads(files[GUEST]))
    for name in names & IMAGES:
        verify_capture(name, files[name])
    output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (output / name).write_bytes(content)
    return report


def verify_upstream(upstream_dir, run, *, after_restart):
    requests = [json.loads(line) for line in (upstream_dir / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    require(any(method == "POST" and path == "/api/auth/setup" and 200 <= status < 300
                for method, path, status in requests), "Windows guest HTTPS auth setup was absent")
    require(not any(path == "/" or path.startswith("/assets/") for _, path, _ in requests),
            "Guest tried to use upstream HTML or shared frontend assets")
    portfolio_log = [
        json.loads(line)
        for line in (upstream_dir / "portfolio-requests.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    writes = [
        (index, status, bearer) for index, (method, path, status, bearer) in enumerate(portfolio_log)
        if method == "POST" and path == "/api/accounts" and 200 <= status < 300
    ]
    require(len(writes) == 1 and writes[0][2] is True, "Expected a single authenticated HTTPS account POST")
    reads_after_write = sum(
        method == "GET" and path == "/api/portfolio/summary" and 200 <= status < 300 and bearer is True
        for method, path, status, bearer in portfolio_log[writes[0][0] + 1:]
    )
    if after_restart:
        require(reads_after_write >= 1, "The production backend did not receive an authenticated portfolio summary after the write")
    account_name = f"QA Windows Remote {run[:8]}"
    db = upstream_dir / "run/upstream-data/panwatch.db"
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT available_funds, cash_currency FROM accounts WHERE name = ?",
                                 (account_name,)).fetchall()
    require(len(row) == 1 and abs(float(row[0][0]) - 1234.56) < 0.00001 and row[0][1] in {"CNY", "HKD", "USD"},
            "Direct upstream PanWatch database does not contain the expected synthetic account")
    return {
        "api_setup": True,
        "authenticated_account_post_status": writes[0][1],
        "authenticated_portfolio_summary_reads_after_write": reads_after_write,
        "direct_sqlite_readback": True,
        "account_name": account_name,
        "available_funds": float(row[0][0]),
        "currency": row[0][1],
        "upstream_html_or_assets": False,
    }


def collect_initial_write(args):
    manifest = read_json(args.manifest)
    require(manifest["scope"] == SCOPE, "Expected a remote-only manifest")
    summary = {
        "scope": "initial authenticated HTTPS account write",
        "status": "NOT_VERIFIED",
        "run": manifest["run"],
        "source_commit": manifest["source_commit"],
        "manifest_sha256": file_sha(args.manifest),
    }
    try:
        summary["upstream"] = verify_upstream(args.upstream, manifest["run"], after_restart=False)
    except (OSError, ValueError, sqlite3.Error) as error:
        summary["failure_type"] = type(error).__name__
    else:
        summary["status"] = "PASS"
    save_json(args.output, summary)
    print(f"Independent upstream write evidence: {summary['status']}", flush=True)


def collect(args):
    relay = load_asset(args.m0_scripts, "collect-guest-evidence")
    relay.PREFIX = b"PANWATCH_CANDIDATE1 "
    run, result, evidence = relay.read_transfer(args.serial, args.timeout)
    report = unpack_evidence(evidence, args.manifest, args.output, run, result)
    passed = report["result"] == "PASS"
    upstream = None
    if passed:
        upstream = verify_upstream(args.upstream, run, after_restart=True)
    summary = {
        "role": ROLE,
        "scope": SCOPE,
        "status": report["result"],
        "guest_stage": report["stage"],
        "run": run,
        "source_commit": report["identity"]["source_commit"],
        "manifest_sha256": file_sha(args.manifest),
        "upstream": upstream,
    }
    save_json(args.output / "windows11-remote-host-result.json", summary)
    require(passed and upstream is not None, f"Remote-only guest validation stopped at {report['stage']}")
    print(f"Remote-only native Windows guest and direct upstream verification passed for {run}", flush=True)


def collect_schedule(args):
    manifest = read_json(args.manifest)
    guest = read_json(args.guest)
    verify_receipt_identity(guest, args.manifest, manifest["run"])
    require(guest["result"] == "PASS" and guest["checks"] == dict.fromkeys(CHECKS, "PASS"),
            "Guest did not complete the native remote scheduling scenario")
    cloud_exit = int(args.cloud_exit.read_text().strip())
    schedule = load_asset(args.m0_scripts, "d14-schedule")
    result = schedule.verify_after_shutdown(args.upstream, manifest["run"], cloud_exit, guest)
    save_json(args.output, {
        "status": "PASS", "scope": SCOPE, "source_commit": manifest["source_commit"],
        "run": manifest["run"], "manifest_sha256": file_sha(args.manifest), **result,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m0-scripts", required=True, type=Path, help="Directory of the established Windows M0 KVM scripts")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("stage")
    plan.add_argument("--shared-manifest", required=True, type=Path)
    plan.add_argument("--installer", required=True, type=Path)
    plan.add_argument("--candidate-metadata", type=Path)
    plan.add_argument("--installer-sha256", help="Required when Windows candidate metadata is omitted")
    plan.add_argument("--backend-sha256", help="Optional reference hash when candidate metadata is omitted")
    plan.add_argument("--launcher-sha256", help="Optional reference hash when candidate metadata is omitted")
    plan.add_argument("--build-run-id", required=True)
    plan.add_argument("--artifact-id", required=True)
    plan.add_argument("--source-commit", required=True)
    plan.add_argument("--version", required=True)
    plan.add_argument("--launcher-name", default="PanWatch.exe")
    plan.add_argument("--backend-name", default="panwatch-m0.exe")
    plan.add_argument("--candidate", default="windows-desktop")
    plan.add_argument("--app-identifier", default="com.tntlikely.panwatch.desktop")
    plan.add_argument("--media", required=True, type=Path)
    plan.add_argument("--upstream", required=True, type=Path)
    plan.add_argument("--openssl", default="openssl")
    run = commands.add_parser("serve")
    run.add_argument("--source", required=True, type=Path)
    run.add_argument("--manifest", required=True, type=Path)
    run.add_argument("--upstream", required=True, type=Path)
    check = commands.add_parser("collect")
    check.add_argument("--serial", required=True, type=Path)
    check.add_argument("--manifest", required=True, type=Path)
    check.add_argument("--upstream", required=True, type=Path)
    check.add_argument("--output", required=True, type=Path)
    check.add_argument("--timeout", default=2300, type=int)
    write = commands.add_parser("initial-write")
    write.add_argument("--manifest", required=True, type=Path)
    write.add_argument("--upstream", required=True, type=Path)
    write.add_argument("--output", required=True, type=Path)
    schedule = commands.add_parser("schedule-result")
    for name in ("manifest", "guest", "upstream", "cloud-exit", "output"):
        schedule.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    try:
        {"stage": stage, "serve": serve, "collect": collect, "initial-write": collect_initial_write, "schedule-result": collect_schedule}[args.command](args)
    except (ValueError, OSError, TimeoutError) as error:
        print(f"Remote-only desktop QA failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
