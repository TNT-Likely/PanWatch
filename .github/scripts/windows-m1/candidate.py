#!/usr/bin/env python3
"""Stage and validate the RC9 native notification path in the established LTSC KVM harness."""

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
IMAGES = {"remote-account-window.png", "d07-windows-shell-toast.png"}
DIAGNOSTIC_IMAGES = {"d07-shell-center-diagnostic.png", "d07-remote-chooser-diagnostic.png"}
ROLE = "windows11-x64-rc9-native-notification"
SCOPE = "remote-native-notification"
CHECKS = {
    "windows_11_24h2_x64",
    "exact_nsis_and_resources",
    "normal_remote_chooser",
    "local_assets_and_loopback_origin_guards",
    "real_https_setup_and_account_write",
    "remote_restart_account_readback",
    "remote_no_local_business_data",
    "native_app_and_gateway_quit_after_both_starts",
    "d07_native_notification", "d07_in_app_target", "d07_read_after_restart",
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
    require(set(expected) == {"source_commit", "frontend_sha256", "version", "capability_contract_sha256"},
            "Shared manifest must contain the exact candidate source, frontend, version and capabilities")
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
    upstream.SERVICE_VERSION = args.version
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
        remote_origin=ORIGIN, scope=SCOPE,
    )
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
        (ROOT / "d07-notification.ps1", "d07-notification.ps1"),
        (args.m0_scripts / "windows-guest-check.ps1", "windows-guest-check.ps1"),
    ):
        shutil.copyfile(source, args.media / destination)
    save_json(args.media / "candidate.json", receipt)
    credentials = args.media / "d07-credentials.json"
    save_json(credentials, {"username": "qa-remote", "password": secrets.token_hex(24)})
    credentials.chmod(0o600)
    print(f"D07 Windows notification QA media staged for {run}")


def serve(args):
    manifest = read_json(args.manifest)
    source = args.source.resolve()
    resolved = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    require(resolved == manifest["source_commit"] and not (source / ".env").exists(),
            "Use a clean checkout at the exact candidate source commit")
    require(not subprocess.check_output(["git", "-C", source, "status", "--porcelain"]),
            "Production fixture checkout must be clean")
    upstream = load_asset(args.m0_scripts, "real-upstream")
    upstream.BASELINE = resolved
    upstream.SERVICE_VERSION = manifest["version"]
    upstream.serve(source, args.upstream.resolve())


def verify_capture(name, data):
    require(len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", f"Invalid PNG evidence {name}")
    width, height = struct.unpack(">II", data[16:24])
    minimum = (50, 15) if name.startswith("d07-") else (600, 400)
    require(minimum[0] <= width <= 7680 and minimum[1] <= height <= 4320,
            f"Screenshot dimensions outside expected range for {name}")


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
    for key in ("source_commit", "version", "candidate", "frontend_sha256", "capability_contract_sha256"):
        require(report["identity"][key] == manifest[key], f"Guest tested a different {key}")
    for key in ("launcher_sha256", "backend_sha256"):
        check_digest(report[key])
        if manifest[key]:
            require(report[key] == manifest[key], f"Guest {key} differs from build metadata")
    require(report["loopback"] == {"static": 200, "no_session": 403, "unrelated_origin": 403, "installed_index_match": True},
            "Desktop same-origin evidence is incomplete")
    require(report["remote_account"] == f"QA Windows Remote {manifest['run'][:8]}",
            "Unexpected remote synthetic account identifier")
    chooser = report["chooser"]
    require(chooser["exact_address_readback"] is True and chooser["keyboard_submit"] is True
            and chooser["failure"] is None, "Exact remote chooser interaction was not verified")
    notice = report["d07"]
    require(notice["title"] == f"PanWatch QA D07 {manifest['run'][:8]}" and notice["baseline"] == 0
            and type(notice["notification_id"]) is int and notice["notification_id"] > 0
            and notice["window_hidden_with_gateway"] is True and notice["window_hidden_at_shell_observation"] is True
            and notice["shell_surface"] in {"windows-banner", "windows-notification-center"}
            and notice["in_app_target"] is True and notice["read_after_restart"] is True,
            "The guest did not prove native notification and in-app readback")


def unpack_evidence(zip_bytes, manifest_path, output, run, transfer_status):
    manifest = read_json(manifest_path)
    require(run == manifest["run"] and manifest["scope"] == SCOPE, "Unexpected remote-only test manifest or run")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        required = {REPORT, GUEST} | IMAGES
        require(len(members) == len(names) and REPORT in names and names <= required | DIAGNOSTIC_IMAGES,
                "Unexpected remote-only evidence ZIP entries")
        require(sum(member.file_size for member in members) <= 12 * 1024 * 1024, "Expanded evidence exceeds size limit")
        files = {name: archive.read(name) for name in names}
    report = json.loads(files[REPORT])
    verify_receipt_identity(report, manifest_path, run)
    require(report["result"] == transfer_status, "Serial status disagrees with candidate receipt")
    if report["result"] == "PASS":
        require(names == required, "Passing remote-only report lacks Windows identity or captured window")
        verify_pass(report, manifest, json.loads(files[GUEST]))
    for name in names & (IMAGES | DIAGNOSTIC_IMAGES):
        verify_capture(name, files[name])
    output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (output / name).write_bytes(content)
    return report


def verify_upstream(upstream_dir, report):
    requests = [json.loads(line) for line in (upstream_dir / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    require(any(method == "POST" and path == "/api/auth/setup" and 200 <= status < 300
                for method, path, status in requests), "Windows guest HTTPS auth setup was absent")
    account_writes = [
        index for index, (method, path, status) in enumerate(requests)
        if method == "POST" and path == "/api/accounts" and 200 <= status < 300
    ]
    account_gets = [
        index for index, (method, path, status) in enumerate(requests)
        if method == "GET" and path == "/api/accounts" and 200 <= status < 300
    ]
    require(len(account_writes) == 1 and len(account_gets) >= 2 and account_gets[-1] > account_writes[0],
            "Expected one HTTPS account write and repeated reads including after the write")
    require(not any(path == "/" or path.startswith("/assets/") for _, path, _ in requests),
            "Guest tried to use upstream HTML or shared frontend assets")
    db = upstream_dir / "run/upstream-data/panwatch.db"
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT name, available_funds, cash_currency FROM accounts WHERE name = ?",
                                 (report["remote_account"],)).fetchall()
    require(len(row) == 1 and row[0][0] == report["remote_account"]
            and abs(float(row[0][1]) - 1234.56) < 0.00001 and row[0][2] in {"CNY", "HKD", "USD"},
            "Direct upstream PanWatch database does not contain the expected account amount")
    return {"api_setup": True, "account_write": len(account_writes), "account_reads": len(account_gets),
            "direct_db_readback": True, "upstream_html_or_assets": False}


def verify_d07(upstream_dir, report):
    arm = read_json(upstream_dir / "d07-arm.json")
    notice = report["d07"]
    require(arm["title"] == notice["title"] and arm["baseline"] == notice["baseline"] == 0 and arm["triggered"] == 1,
            "Guest and host disagree about the D07 fixture")
    db = upstream_dir / "run/upstream-data/panwatch.db"
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        rows = connection.execute("""
            SELECT e.id, json_extract(e.display_snapshot, '$.title'), h.rule_id, r.read_at
            FROM notification_events e JOIN notification_receipts r ON e.id = r.notification_id
            JOIN price_alert_hits h ON CAST(e.subject_id AS INTEGER) = h.id
            WHERE e.event_type = 'price_alert_hit'
        """).fetchall()
        channels = connection.execute("SELECT count(*) FROM notify_channels WHERE enabled=1").fetchone()[0]
    require(channels == 0 and len(rows) == 1 and rows[0][:3] == (notice["notification_id"], arm["title"], arm["rule_id"])
            and rows[0][3] is not None, "Exact synthetic notification read state was not retained upstream")
    requests = [json.loads(line) for line in (upstream_dir / "requests.jsonl").read_text().splitlines()]
    target = f"/api/notifications/{notice['notification_id']}/target"
    for method, path in [("GET", target), ("POST", "/api/notifications/read")]:
        require(any(row_method == method and row_path == path and 200 <= status < 300
                    for row_method, row_path, status in requests), "Missing in-app D07 target or mark-read request")
    return {"notification_id": rows[0][0], "rule_id": rows[0][2], "read_persisted": True,
            "matching_in_app_target_request": True, "enabled_external_channels": channels}


def collect(args):
    relay = load_asset(args.m0_scripts, "collect-guest-evidence")
    relay.PREFIX = b"PANWATCH_CANDIDATE1 "
    run, result, evidence = relay.read_transfer(args.serial, args.timeout)
    report = unpack_evidence(evidence, args.manifest, args.output, run, result)
    if report.get("d07", {}).get("read_after_restart"):
        save_json(args.output / "d07-upstream-result.json", verify_d07(args.upstream, report))
    require(report["result"] == "PASS", f"Remote notification validation stopped at {report['stage']}")
    upstream = verify_upstream(args.upstream, report)
    summary = {
        "role": ROLE,
        "scope": SCOPE,
        "status": "PASS",
        "run": run,
        "source_commit": report["identity"]["source_commit"],
        "manifest_sha256": file_sha(args.manifest),
        "upstream": upstream,
    }
    save_json(args.output / "windows11-remote-host-result.json", summary)
    print(f"Remote-only native Windows guest and direct upstream verification passed for {run}", flush=True)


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
    args = parser.parse_args()
    try:
        {"stage": stage, "serve": serve, "collect": collect}[args.command](args)
    except (ValueError, OSError, TimeoutError) as error:
        print(f"Remote-only desktop QA failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
