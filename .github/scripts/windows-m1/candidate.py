#!/usr/bin/env python3
"""Stage and validate one Windows M1 candidate in the established LTSC KVM harness."""

import argparse
import hashlib
import importlib.util
import io
import json
import re
import secrets
import shutil
import sqlite3
import ssl
import struct
import subprocess
import sys
import uuid
import zipfile
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ORIGIN = "https://10.0.2.100:8443"
REPORT = "windows-m1-candidate.json"
REMOTE_RELEASE_COMMIT = "59f9545bbcb197b38c5395a7df24e28673e3598c"
REMOTE_RELEASE_VERSION = "0.27.0"
CORE = "windows-m1-core.json"
LOCAL_CSV = "windows-m1-local-csv.json"
GUEST = "windows-guest-check.json"
IMAGES = {"local-account-window.png", "remote-account-window.png"}
OPTIONAL_IMAGES = {"local-csv-window.png"}
CHECKS = {
    "windows_11_24h2_x64",
    "exact_nsis_and_resources",
    "installer_authenticode_not_signed",
    "normal_chooser_and_same_origin",
    "local_no_key_stock_list",
    "local_account_write",
    "local_csv_preview_apply",
    "local_csv_restart_readback",
    "close_hides_and_second_launch_reopens",
    "local_explicit_quit_and_sidecar_exit",
    "local_restart_account_readback",
    "real_https_setup_and_account_write",
    "remote_restart_account_readback",
    "remote_no_local_business_data",
}


EXTENDED = {"remembered_local_port_conflict_recovery", "same_profile_workspace_session_isolation"}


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
            "Shared manifest must contain the exact candidate source, frontend, version and capabilities")
    require(re.fullmatch("[a-f0-9]{40}", expected["source_commit"]), "Expected a full committed source SHA")
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", expected["version"]), "Invalid candidate version")
    require(expected["source_commit"] == args.source_commit, "Shared manifest is for a different source commit")
    require(expected["version"] == args.version == "0.1.0", "Expected the first public desktop preview 0.1.0")
    require(expected["server_compatibility_version"] == REMOTE_RELEASE_VERSION,
            "Expected compatibility with the released PanWatch 0.27.0 backend")
    for field in ("frontend_sha256", "capability_contract_sha256"):
        check_digest(expected[field])
    metadata = read_json(args.candidate_metadata) if args.candidate_metadata else None
    installer_sha = args.installer_sha256
    backend_sha = args.backend_sha256
    launcher_sha = args.launcher_sha256
    if metadata:
        require(all(metadata.get(key) == expected[key] for key in expected), "Windows candidate and shared manifests differ")
        require(metadata.get("signed") is False, "This preview expects a Windows candidate declared unsigned")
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
    upstream.SERVICE_VERSION = REMOTE_RELEASE_VERSION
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
        remote_origin=ORIGIN, extended=args.extended,
    )
    answer = (args.m0_scripts / "Autounattend.xml").read_text(encoding="utf-8")
    old = "'run-kvm-guest.ps1') -RemoteOnly; break"
    require(answer.count(old) == 1 and answer.count("run-kvm-guest.ps1") == 1
            and answer.count("__EPHEMERAL_QA_PASSWORD__") == 2,
            "Pinned KVM first-logon template changed")
    answer = answer.replace(old, "'start-candidate-guest.ps1'); break")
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
    print(f"M1 QA payload staged for {run}")


def serve(args):
    manifest = read_json(args.manifest)
    source = args.source.resolve()
    resolved = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    require(resolved == REMOTE_RELEASE_COMMIT, "Use a clean checkout at the exact PanWatch 0.27.0 release")
    require(manifest["server_compatibility_version"] == REMOTE_RELEASE_VERSION,
            "Unexpected remote service version for the desktop preview")
    upstream = load_asset(args.m0_scripts, "real-upstream")
    upstream.BASELINE = resolved
    upstream.SERVICE_VERSION = REMOTE_RELEASE_VERSION
    upstream.SUPPORT_SCRIPTS = ROOT.parents[2] / "desktop/m0"
    upstream.serve(source, args.upstream.resolve())


def verify_capture(name, data):
    require(len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", f"Invalid PNG evidence {name}")
    width, height = struct.unpack(">II", data[16:24])
    require(600 <= width <= 7680 and 400 <= height <= 4320, f"Screenshot dimensions outside expected range for {name}")


def verify_receipt_identity(report, manifest_path, run, role):
    require(report["protocol"] == "panwatch-windows-candidate1" and report["role"] == role,
            "Evidence is for a different acceptance stage or platform")
    require(report["run"] == run and report["manifest_sha256"] == file_sha(manifest_path),
            "Guest receipt is for a different candidate manifest")


def verify_csv_fields(report, manifest):
    expected = {
        "method": "windows-system-sqlite-readonly",
        "symbol": "600987", "market": "CN", "name": "Windows QA Position",
        "account": f"QA Windows Local {manifest['run'][:8]}", "quantity": 100, "cost_price": 12.25,
        "absent_before_confirm": True, "committed_after_confirm": True, "retained_after_normal_restart": True,
    }
    actual = dict(report.get("local_csv", {}))
    ui_keys = {"window_observed", "apply_toast_observed", "import_dialog_observed", "position_button_observed"}
    for phase in ("post_confirm_ui", "post_restart_ui"):
        visible = actual.pop(phase, {})
        require(set(visible) == ui_keys and all(type(value) is bool for value in visible.values()),
                f"Missing bounded CSV UI observations for {phase}")
    require(actual == expected, "Local CSV receipt did not prove each exact persisted field across restart")


def verify_csv_checkpoint(content, manifest_path, manifest, run):
    report = json.loads(content)
    verify_receipt_identity(report, manifest_path, run, "windows11-x64-m1-local-csv")
    require(report["result"] == "PASS", "Local CSV checkpoint must pass")
    for key in ("source_commit", "version", "candidate", "frontend_sha256", "capability_contract_sha256",
                "server_compatibility_version"):
        require(report["identity"][key] == manifest[key], f"Local CSV checkpoint is for a different {key}")
    for key in ("launcher_sha256", "backend_sha256"):
        check_digest(report[key])
        require(not manifest[key] or report[key] == manifest[key], f"Local CSV checkpoint has incorrect {key}")
    verify_csv_fields(report, manifest)


def verify_pass(report, manifest, guest, names, stage, checks):
    require({CORE, GUEST} | IMAGES <= names, "Passing guest receipt lacks required captures")
    require(guest["accepted"] and guest["secure_boot"] and guest["architecture"] == 9, "Guest preconditions did not pass")
    require(report["result"] == "PASS" and report["stage"] == stage and report["checks"] == dict.fromkeys(checks, "PASS"),
            "The guest did not pass each required M1 scenario")
    expected_installation = {
        "mode": "current-user-nsis-default",
        "registry": r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch",
        "location": r"LocalAppData\PanWatch",
        "clean_before_install": True,
        "exact_registered_path": True,
        "no_resource_redirects": True,
    }
    require(report["installation"] == expected_installation, "Default clean current-user NSIS registration evidence is missing")
    require(report["installer_sha256"] == manifest["installer_sha256"] and report["authenticode"] == "NotSigned",
            "Guest did not verify the exact intentionally unsigned Windows installer")
    require(type(report.get("frontend_files")) is int and report["frontend_files"] > 0,
            "Guest did not report installed frontend files")
    for key in ("source_commit", "version", "candidate", "frontend_sha256", "capability_contract_sha256",
                "server_compatibility_version"):
        require(report["identity"][key] == manifest[key], f"Guest tested a different {key}")
    for key in ("launcher_sha256", "backend_sha256"):
        check_digest(report[key])
        if manifest[key]:
            require(report[key] == manifest[key], f"Guest {key} differs from build metadata")
    require(report["loopback"] == {"static": 200, "no_session": 403, "unrelated_origin": 403, "installed_index_match": True},
            "Desktop same-origin evidence is incomplete")
    attempts = report.get("quit_attempts", [])
    expected_quit_stages = {
        "local-hide-reopen-quit", "local-restart-readback",
        "remote-https-chooser-and-no-key", "remote-restart-readback",
    }
    require(expected_quit_stages <= {attempt["stage"] for attempt in attempts}
            and all(attempt["action"] == "native_panwatch_menu" and attempt["command_queued"] is True
                    and attempt["app_running"] is False and attempt["worker_running"] is False
                    and attempt["app_exit_code"] == 0 for attempt in attempts),
            "Native desktop and sidecar shutdown was not verified for each workspace and restart")
    verify_csv_fields(report, manifest)
    require(report["remote_account"] == f"QA Windows Remote {manifest['run'][:8]}", "Unexpected remote synthetic account identifier")


def unpack_evidence(zip_bytes, manifest_path, output, run, transfer_status, *, core_only=False):
    manifest = read_json(manifest_path)
    require(run == manifest["run"], "Guest serial session belongs to a different QA invocation")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        require(len(members) == len(names), "Duplicate candidate evidence ZIP entries")
        core_names = {CORE, GUEST} | IMAGES
        if core_only:
            require(names == core_names, "Unexpected core checkpoint files")
            require(transfer_status == "PASS", "Core checkpoint serial status must pass")
        else:
            require(REPORT in names and names <= {REPORT, LOCAL_CSV} | core_names | OPTIONAL_IMAGES,
                    "Unexpected candidate evidence files")
        require(sum(member.file_size for member in members) <= 12 * 1024 * 1024, "Expanded evidence exceeds size limit")
        files = {name: archive.read(name) for name in names}
    report = None
    if not core_only:
        report = json.loads(files[REPORT])
        verify_receipt_identity(report, manifest_path, run, "windows11-x64-m1-candidate")
        require(report["result"] == transfer_status, "Serial status disagrees with candidate receipt")
    core = None
    if CORE in names:
        require(GUEST in names, "Core receipt lacks Windows guest preconditions")
        core = json.loads(files[CORE])
        guest = json.loads(files[GUEST])
        verify_receipt_identity(core, manifest_path, run, "windows11-x64-m1-core")
        verify_pass(core, manifest, guest, names, "core-complete", CHECKS)
    if report and report["result"] == "PASS":
        require(core is not None, "Passing full guest receipt lacks the earlier M1 core checkpoint")
        require(LOCAL_CSV in names, "Passing full guest receipt lacks the local CSV checkpoint")
        checks = CHECKS | EXTENDED if manifest["extended"] else CHECKS
        verify_pass(report, manifest, guest, names, "complete", checks)
    if LOCAL_CSV in names:
        verify_csv_checkpoint(files[LOCAL_CSV], manifest_path, manifest, run)
    for name in names & (IMAGES | OPTIONAL_IMAGES):
        verify_capture(name, files[name])
    output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (output / name).write_bytes(content)
    return report, core


def verify_upstream(upstream_dir, report):
    requests = [json.loads(line) for line in (upstream_dir / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    require(any(method == "POST" and path == "/api/auth/setup" and 200 <= status < 300
                for method, path, status in requests), "Windows guest HTTPS auth setup was absent")
    account_writes = [
        index for index, (method, path, status) in enumerate(requests)
        if method == "POST" and path == "/api/accounts" and 200 <= status < 300
    ]
    account_read_routes = {"/api/accounts", "/api/portfolio/summary"}
    account_gets = [
        (index, path) for index, (method, path, status) in enumerate(requests)
        if method == "GET" and path in account_read_routes and 200 <= status < 300
    ]
    require(len(account_writes) == 1 and len(account_gets) >= 2 and account_gets[-1][0] > account_writes[0],
            "Expected one HTTPS account write and repeated reads including after the write")
    require(not any(path == "/" or path.startswith("/assets/") for _, path, _ in requests),
            "Guest tried to use upstream HTML or shared frontend assets")
    require(any(method == "GET" and path == "/api/version" and status == 200
                for method, path, status in requests), "Guest did not probe the upstream version")
    port = read_json(upstream_dir / "host-endpoint.json")["port"]
    context = ssl.create_default_context(cafile=str(upstream_dir / "qa-ca.pem"))
    with closing(HTTPSConnection("127.0.0.1", port, context=context, timeout=8)) as connection:
        connection.request("GET", "/api/version")
        response = connection.getresponse()
        payload = json.loads(response.read(16385))
        version = payload.get("data", payload)["version"]
        require(response.status == 200 and version == REMOTE_RELEASE_VERSION,
                "Trusted HTTPS service did not report the exact remote version")
    db = upstream_dir / "run/upstream-data/panwatch.db"
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT name, available_funds, cash_currency FROM accounts WHERE name = ?",
                                 (report["remote_account"],)).fetchall()
    require(len(row) == 1 and row[0][0] == report["remote_account"]
            and abs(float(row[0][1]) - 1234.56) < 0.00001 and row[0][2] in {"CNY", "HKD", "USD"},
            "Direct upstream PanWatch database does not contain the expected account amount")
    return {"api_setup": True, "account_write": len(account_writes), "account_reads": len(account_gets),
            "account_read_routes": sorted({path for _, path in account_gets}),
            "direct_db_readback": True, "upstream_html_or_assets": False, "service_version": version,
            "server_source_commit": REMOTE_RELEASE_COMMIT}


def collect(args):
    relay = load_asset(args.m0_scripts, "collect-guest-evidence")
    if args.local_csv_only:
        relay.PREFIX = b"PANWATCH_CANDIDATE1_LOCAL_CSV "
        run, result, evidence = relay.read_transfer(args.serial, args.timeout)
        manifest = read_json(args.manifest)
        require(run == manifest["run"] and result == "PASS", "Local CSV checkpoint invocation or status differs")
        with zipfile.ZipFile(io.BytesIO(evidence)) as archive:
            members = archive.infolist()
            require(len(members) == 1 and members[0].filename == LOCAL_CSV and 0 < members[0].file_size <= 8192,
                    "Local CSV checkpoint must contain only its bounded JSON receipt")
            content = archive.read(LOCAL_CSV)
        verify_csv_checkpoint(content, args.manifest, manifest, run)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / LOCAL_CSV).write_bytes(content)
        print(f"Exact synthetic local CSV data and restart checkpoint verified for {run}", flush=True)
        return
    relay.PREFIX = b"PANWATCH_CANDIDATE1_CORE " if args.core_only else b"PANWATCH_CANDIDATE1 "
    run, result, evidence = relay.read_transfer(args.serial, args.timeout)
    report, core = unpack_evidence(evidence, args.manifest, args.output, run, result, core_only=args.core_only)
    if core:
        upstream = verify_upstream(args.upstream, core)
        common = {
            "run": run, "source_commit": core["identity"]["source_commit"],
            "manifest_sha256": file_sha(args.manifest), "status": "PASS", "upstream": upstream,
        }
        save_json(args.output / "m1-core-host-result.json", {"role": core["role"], **common})
        print(f"M1 core guest checkpoint and direct upstream verification passed for {run}", flush=True)
    if args.core_only:
        return
    require(report["result"] == "PASS", f"Guest validation stopped at {report['stage']}")
    save_json(args.output / "m1-host-result.json", {"role": report["role"], **common})
    save_json(args.output / "windows-preview-smoke.json", {
        "source_commit": report["identity"]["source_commit"],
        "version": report["identity"]["version"],
        "installer_sha256": report["installer_sha256"],
        "os": "windows",
        "arch": "x86_64",
        "checks": {"installed": "PASS", "local_workspace": "PASS", "remote_workspace": "PASS"},
        "authenticode": report["authenticode"],
    })
    print(f"All enabled M1 candidate checks passed for {run}")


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
    plan.add_argument("--extended", action="store_true", help="Also require port conflict and native workspace-switch session isolation")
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
    checkpoints = check.add_mutually_exclusive_group()
    checkpoints.add_argument("--core-only", action="store_true", help="Collect the early core checkpoint without marking full acceptance")
    checkpoints.add_argument("--local-csv-only", action="store_true", help="Collect only the local CSV and restart checkpoint")
    args = parser.parse_args()
    try:
        {"stage": stage, "serve": serve, "collect": collect}[args.command](args)
    except (ValueError, OSError, TimeoutError) as error:
        print(f"M1 candidate QA failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
