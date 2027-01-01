#!/usr/bin/env python3
"""Stage and collect Windows 11 desktop edition acceptance outside the project tree."""

import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import uuid
import zipfile


ROOT = Path(__file__).resolve().parent
HARNESS = "8bcf3031ede7311b4938ae4ef2dd71fef1d178fc"
LEGACY_SHA = "ac00d49f84e60a4eb26b00010b1519f2e9977cf2325e44da1c054e12806f3632"
IDENTITY = ("source_commit", "frontend_sha256", "capability_contract_sha256", "version", "server_compatibility_version")
SCENARIOS = {
    "full-offline": {"installed", "local_workspace", "offline_install", "remote_workspace", "native_dependencies", "webview_runtime_present", "slim_payload"},
    "lite-existing": {"installed", "no_local_backend", "remote_workspace", "webview_runtime_present"},
    "lite-missing": {"installed", "webview_runtime_missing", "webview_native_launch"},
    "full-missing": {"installed", "webview_runtime_missing", "webview_native_launch", "slim_payload"},
    "migration": {"edition_switch", "legacy_upgrade", "slim_payload"},
}
SCENARIO_EDITIONS = {
    "full-offline": ("full",), "lite-existing": ("lite",), "lite-missing": ("lite",), "full-missing": ("full",), "migration": ("full", "lite"),
}
REPORT = "windows-dual-guest.json"
GUEST = "windows-guest-check.json"
CAPTURES = {"local-account-window.png", "remote-account-window.png", "lite-saved-local-window.png"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, content):
    path.write_text(json.dumps(content, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def paths(harness):
    revision = subprocess.check_output(["git", "-C", harness, "rev-parse", "HEAD"], text=True).strip()
    require(revision == HARNESS, "Use the pinned successful Windows 11 harness checkout")
    m0 = harness / ".github/scripts/windows-m0"
    require(subprocess.run(["git", "-C", harness, "diff", "--quiet", "HEAD", "--",
                            ".github/scripts/windows-m0", ".github/scripts/windows-m1"]).returncode == 0,
            "The pinned Windows QA helpers have local modifications")
    return m0, harness / ".github/scripts/windows-m1"


def prepare_guest(harness, media, upstream, manifest):
    m0, m1 = paths(harness)
    answer = (m0 / "Autounattend.xml").read_text()
    old = "'run-kvm-guest.ps1') -RemoteOnly; break"
    locate = "foreach ($volume in [IO.DriveInfo]::GetDrives())"
    require(answer.count(old) == answer.count(locate) == 1
            and answer.count("__EPHEMERAL_QA_PASSWORD__") == 2, "Pinned first-logon template changed")
    first_logon = (
        "$port = [IO.Ports.SerialPort]::new('COM1', 115200); "
        "try { $port.WriteTimeout = 2000; $port.Open(); $port.WriteLine('PANWATCH_BOOT1 first-logon') } "
        "catch {} finally { $port.Dispose() }; "
    )
    answer = answer.replace(old, "'start-candidate-guest.ps1'); break")
    answer = answer.replace("powershell.exe -NoProfile -WindowStyle", "powershell.exe -NoProfile -Sta -WindowStyle")
    answer = answer.replace(locate, first_logon + locate)
    answer = answer.replace("__EPHEMERAL_QA_PASSWORD__", f"Qa!{secrets.token_hex(18)}a9")
    (media / "Autounattend.xml").write_text(answer, encoding="utf-8")
    baseline = (m1 / "run-candidate-guest.ps1").read_text(encoding="utf-8-sig")
    helpers = (
        baseline[baseline.index("function Require("):baseline.index("function Write-Frame(")]
        + baseline[baseline.index("function Wait-For("):baseline.index("function Wait-Control(")]
        + baseline[baseline.index("function Activate("):baseline.index("function Get-Workspace(")]
        + baseline[baseline.index("function Get-ResponseCode("):baseline.index("function Open-Portfolio(")]
        + baseline[baseline.index("function Assert-Watchlist("):baseline.index("function Choose-Remote(")]
        + baseline[baseline.index("function Open-Chooser("):baseline.index("function Check-PortConflict(")]
    )
    csharp = baseline[baseline.index("    Add-Type -AssemblyName UIAutomationClient"):]
    csharp = csharp[:csharp.index("    Remove-Item Env:")]
    # The verified PID, visibility, command name, enabled state and command ID
    # determine the menu target. Focus can move to the shell between lookups.
    require(csharp.count("window == GetForegroundWindow() &&") == 1, "Window check changed")
    csharp = csharp.replace("window == GetForegroundWindow() &&", "").replace(
        "IsOwnedForegroundWindow", "IsVisibleOwnedWindow"
    )
    original = helpers[helpers.index("function Open-Chooser("):]
    owned = original[:original.index("    $target = Wait-For")] + (
        "    $target = Find-MenuTarget $App 'Workspace'\n" + original[original.index("    $attempt = "):]
    )
    helpers = helpers.replace(original, owned)
    guest = (ROOT / "guest.ps1.in").read_text()
    for marker, snippet in (("# __PINNED_UI_HELPERS__", helpers), ("    # __PINNED_UI_TYPES__", csharp)):
        require(guest.count(marker) == 1, "Guest helper placeholder changed")
        guest = guest.replace(marker, snippet.rstrip())
    (media / "run-candidate-guest.ps1").write_text(guest, encoding="utf-8-sig")
    for origin, destination in (
        (m1 / "start-candidate-guest.ps1", "start-candidate-guest.ps1"),
        (m0 / "windows-guest-check.ps1", "windows-guest-check.ps1"),
        (upstream / "qa-ca.pem", "qa-ca.pem"),
    ):
        shutil.copyfile(origin, media / destination)
    if (ROOT / "guest-watchdog.ps1").is_file():
        shutil.copyfile(ROOT / "guest-watchdog.ps1", media / "guest-watchdog.ps1")
    if manifest["scenario"].endswith("-missing"):
        # The older client is an explicit, separate bootstrap-only fixture.
        fixture = media / "windows-guest-check.ps1"
        code = fixture.read_text().replace("Windows 11", "Windows 10")
        fixture.write_text(code)
    write_json(media / "candidate.json", manifest)


def stage(args):
    m0, _ = paths(args.harness)
    shared = read_json(args.shared_manifest)
    require(set(shared) == set(IDENTITY) and shared["version"] != "0.1.0", "Expected an exact shared edition identity")
    require(shared["server_compatibility_version"] == "0.27.0", "Use the compatible published Cloud fixture")
    require(re.fullmatch(r"[a-f0-9]{40}", shared["source_commit"]), "Expected a full desktop source SHA")
    for key in ("frontend_sha256", "capability_contract_sha256"):
        require(re.fullmatch(r"[a-f0-9]{64}", shared[key]), f"Invalid {key}")
    os.umask(0o077)
    args.media.mkdir(mode=0o700, parents=True, exist_ok=False)
    metadata = {}
    for edition in SCENARIO_EDITIONS[args.scenario]:
        directory = args.candidates / f"windows-{edition}"
        candidate = read_json(directory / "windows-candidate.json")
        filename = f"PanWatch-{edition.title()}-Windows-x64-setup.exe"
        installer = directory / filename
        sha = file_sha(installer)
        require(all(candidate.get(key) == value for key, value in shared.items())
                and candidate.get("edition") == edition and candidate.get("os") == "windows"
                and candidate.get("arch") == "x86_64" and candidate.get("signed") is False
                and candidate.get("assets") == {filename: sha}, f"{edition} installer does not match candidate metadata")
        require(re.fullmatch(r"[a-f0-9]{64}", candidate.get("launcher_sha256", "")), "Invalid launcher identity")
        if edition == "full":
            require(re.fullmatch(r"[a-f0-9]{64}", candidate.get("backend_sha256", "")), "Invalid Full backend identity")
        shutil.copyfile(installer, args.media / filename)
        require(file_sha(args.media / filename) == sha, f"{edition} staged installer changed during copy")
        metadata[edition] = {"filename": filename, "sha256": sha, "launcher_sha256": candidate["launcher_sha256"],
                             "backend_sha256": candidate.get("backend_sha256")}
    if args.scenario == "migration" or (args.scenario == "lite-existing" and args.legacy_installer is not None):
        require(args.legacy_installer is not None and file_sha(args.legacy_installer) == LEGACY_SHA,
                "Migration needs the exact published 0.1.0 unsigned installer")
        shutil.copyfile(args.legacy_installer, args.media / "PanWatch-legacy-setup.exe")
        metadata["legacy"] = {"filename": "PanWatch-legacy-setup.exe", "sha256": LEGACY_SHA}
    webview2_sha256 = None
    if args.webview2_installer is not None:
        require(args.scenario == "lite-existing" and re.fullmatch(r"[a-f0-9]{64}", args.webview2_sha256 or "")
                and file_sha(args.webview2_installer) == args.webview2_sha256,
                "Supply a SHA-verified Microsoft offline prerequisite only for the Lite-existing scenario")
        shutil.copyfile(args.webview2_installer, args.media / "WebView2-offline.exe")
        webview2_sha256 = args.webview2_sha256
    upstream = load_module(m0 / "real-upstream.py")
    upstream.SERVICE_VERSION = shared["server_compatibility_version"]
    upstream.prepare(args.upstream, args.openssl)
    manifest = {**shared, "scenario": args.scenario, "run": uuid.uuid4().hex, "installers": metadata,
                "remote_origin": "https://10.0.2.100:8443", "remote_ca_sha256": file_sha(args.upstream / "qa-ca.pem"),
                "launcher_name": "PanWatch.exe", "backend_name": "panwatch-m0.exe",
                "app_identifier": "com.tntlikely.panwatch.desktop", "webview2_sha256": webview2_sha256,
                "verify_version_retry_on_reopen": False}
    prepare_guest(args.harness, args.media, args.upstream, manifest)
    print(f"Staged {args.scenario} from exact installer metadata")


def serve(args):
    m0, m1 = paths(args.harness)
    module = load_module(m1 / "candidate.py")
    args.m0_scripts = m0
    manifest = read_json(args.manifest)
    if manifest.get("verify_version_retry_on_reopen"):
        require(manifest["scenario"] == "migration", "Use the version challenge only during migration")
        fixture = load_module(ROOT / "version-timeout-fixture.py")
        load_asset = module.load_asset

        def load_with_challenge(path, name):
            upstream = load_asset(path, name)
            if name == "real-upstream":
                request_receipt = upstream.RequestReceipt
                upstream.RequestReceipt = lambda app, output: fixture.VersionTimeout(
                    request_receipt(app, output), output.parent, manifest["run"]
                )
            return upstream

        module.load_asset = load_with_challenge
    module.serve(args)


def collect(args):
    m0, m1 = paths(args.harness)
    relay = load_module(m0 / "collect-guest-evidence.py")
    relay.PREFIX = b"PANWATCH_EDITION1 "
    run, result, payload = relay.read_transfer(args.serial, 15)
    manifest = read_json(args.manifest)
    require(run == manifest["run"], "Guest transfer belongs to a different invocation")
    scenario = manifest["scenario"]
    require(args.network == ("webview-bootstrap" if scenario.endswith("-missing") else "restricted"),
            "Guest networking does not match the scenario")
    selected = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as zip_file:
        total_size = 0
        for member in zip_file.infolist():
            name = member.filename
            require(name in {REPORT, GUEST} | CAPTURES and name not in selected, "Unexpected receipt archive member")
            total_size += member.file_size
            require(total_size <= 8 * 1024 * 1024, "Guest receipt extraction exceeds the recovery bound")
            selected[name] = zip_file.read(member)
    require(REPORT in selected, "Guest receipt is missing")
    report = json.loads(selected[REPORT].decode("utf-8-sig"))
    require(report["run"] == run and report["manifest_sha256"] == file_sha(args.manifest)
            and report["scenario"] == scenario and report["result"] == result,
            "Guest receipt differs from the exact run manifest")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in selected.items():
        # Only console-independent synthetic UI captures and bounded structured JSON are staged.
        (args.output / name).write_bytes(data)
    retry_path = args.upstream / "version-retry.json"
    retry = read_json(retry_path) if retry_path.is_file() else None
    if retry is not None:
        write_json(args.output / "version-retry.json", retry)
    if result != "PASS" and (args.upstream / "requests.jsonl").is_file():
        requests = [json.loads(line) for line in (args.upstream / "requests.jsonl").read_text().splitlines()]
        routes = {
            "version_probes": ("GET", "/api/version"),
            "auth_setup": ("POST", "/api/auth/setup"),
            "account_writes": ("POST", "/api/accounts"),
            "portfolio_reads": ("GET", "/api/portfolio/summary"),
        }
        write_json(args.output / "host-request-counts.json", {
            key: sum((method, path) == route and 200 <= status < 300 for method, path, status in requests)
            for key, route in routes.items()
        })
    require(result == "PASS", f"Windows {scenario} stopped at {report.get('stage')}")
    if manifest.get("verify_version_retry_on_reopen"):
        require(retry is not None and len(retry["requests"]) == 2 and report.get("version_retry_armed") is True,
                "The exact migration did not reach both requests in the one-shot timeout challenge")
        delayed, recovered = retry["requests"]
        require(delayed["delayed"] is True and recovered["delayed"] is False
                and 7000 <= recovered["started_ms"] < retry["delay_ms"]
                and recovered.get("status") == 200
                and recovered.get("response_sent_ms", retry["delay_ms"]) < retry["delay_ms"],
                "The reopened workspace did not retry before the delayed version response")
    guest = json.loads(selected[GUEST].decode("utf-8-sig"))
    bootstrap = scenario.endswith("-missing")
    build, expected = ("19044", "Windows 10") if bootstrap else ("26100", "Windows 11")
    require(guest["accepted"] is True and guest["architecture"] == 9 and guest["product_type"] == 1
            and guest["pointer_size"] == 8 and guest["tpm_ready"] is True and guest["secure_boot"] is True
            and str(guest["build"]) == build and expected in guest["os"], "Windows KVM evidence incomplete")
    require(all(report["checks"].get(key) == "PASS" for key in SCENARIOS[scenario]),
            "Guest did not prove every required scenario check")
    expected_installers = {edition: item["sha256"] for edition, item in manifest["installers"].items()}
    if scenario == "lite-existing" and "legacy" not in report["installers"]:
        expected_installers.pop("legacy", None)
    require(report["installers"] == expected_installers,
            "Guest installed different bytes")
    if bootstrap:
        require(not report["webview_before"]["registered"] and not report["webview_before"]["runtime_binary"]
                and report["webview_after"]["registered"] and report["webview_after"]["runtime_binary"]
                and report["webview_launch"]["owned_process"], "Runtime prerequisite proof incomplete")
        upstream = None
    else:
        require(report["normal_quits"] == {"full-offline": 4, "lite-existing": 2, "migration": 4}[scenario],
                "Not all normal native quits completed")
        upstream = load_module(m1 / "candidate.py").verify_upstream(args.upstream, report)
    write_json(args.output / "verified-scenario.json", {
        **{key: manifest[key] for key in IDENTITY},
        "scenario": scenario, "installers": report["installers"], "checks": report["checks"],
        "native_guest": {"platform": "windows", "arch": "x86_64", "build": build, "os": expected, "result": "PASS"},
        "authenticode": "NotSigned", "guest_report_sha256": file_sha(args.output / REPORT),
        "host_verified_cloud": upstream,
    })


def combine(args):
    cases = {scenario: read_json(args.receipts / scenario / "verified-scenario.json") for scenario in SCENARIOS}
    trusted = read_json(args.shared_manifest)
    for scenario, case in cases.items():
        require(all(case[key] == trusted[key] for key in IDENTITY) and case["scenario"] == scenario
                and all(case["checks"].get(check) == "PASS" for check in SCENARIOS[scenario])
                and case.get("authenticode") == "NotSigned", f"{scenario} is not verified for this build")
    migration = cases["migration"]
    require(migration["installers"].get("legacy") == LEGACY_SHA, "Migration must start from the exact published 0.1.0 installer")
    receipts = {}
    for edition in ("lite", "full"):
        rows = (cases["lite-existing"], cases["lite-missing"]) if edition == "lite" else (cases["full-offline"], cases["full-missing"])
        directory = args.candidates / f"windows-{edition}"
        sha = file_sha(directory / f"PanWatch-{edition.title()}-Windows-x64-setup.exe")
        require(all(case["installers"][edition] == sha for case in (*rows, migration)),
                f"{edition} candidate changed after acceptance")
        checks = {key: value for case in rows for key, value in case["checks"].items()}
        checks.update(edition_switch="PASS", legacy_upgrade="PASS")
        receipts[directory / "installed-acceptance.json"] = {
            **trusted, "edition": edition, "os": "windows", "arch": "x86_64", "installer_sha256": sha,
            "checks": checks, "authenticode": "NotSigned",
            "native_evidence": [
                {"scenario": case["scenario"], "guest": case["native_guest"],
                 "guest_sha256": case["guest_report_sha256"]} for case in (*rows, migration)
            ],
            "bootstrap_scope": "WebView2 missing on a separate Windows 10 LTSC 2021 x64 guest. Product journeys on Windows 11 24H2.",
        }
    for path, receipt in receipts.items():
        require(not path.exists() or read_json(path) == receipt, "A different installer receipt already exists")
    for path, receipt in receipts.items():
        if not path.exists():
            with path.open("x", encoding="utf-8") as result:
                result.write(json.dumps(receipt, indent=2, sort_keys=True) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stage_parser = commands.add_parser("stage")
    for name in ("harness", "shared-manifest", "candidates", "media", "upstream"):
        stage_parser.add_argument(f"--{name}", type=Path, required=True)
    stage_parser.add_argument("--legacy-installer", type=Path)
    stage_parser.add_argument("--webview2-installer", type=Path)
    stage_parser.add_argument("--webview2-sha256")
    stage_parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    stage_parser.add_argument("--openssl", default="openssl")
    serve_parser = commands.add_parser("serve")
    for name in ("harness", "source", "manifest", "upstream"):
        serve_parser.add_argument(f"--{name}", type=Path, required=True)
    collect_parser = commands.add_parser("collect")
    for name in ("harness", "serial", "manifest", "upstream", "output"):
        collect_parser.add_argument(f"--{name}", type=Path, required=True)
    collect_parser.add_argument("--network", choices=("restricted", "webview-bootstrap"), required=True)
    combine_parser = commands.add_parser("combine")
    for name in ("receipts", "candidates", "shared-manifest"):
        combine_parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    try:
        {"stage": stage, "serve": serve, "collect": collect, "combine": combine}[args.command](args)
    except (ValueError, OSError, TimeoutError, KeyError, TypeError) as error:
        parser.exit(1, f"Windows edition QA: {error}\n")


if __name__ == "__main__":
    main()
