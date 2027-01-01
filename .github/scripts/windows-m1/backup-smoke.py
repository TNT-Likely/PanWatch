"""Validate bounded native backup evidence from the exact installed Windows candidate."""
import argparse
import io
import json
from pathlib import Path
from zipfile import ZipFile

from candidate import (
    check_digest,
    file_sha,
    load_asset,
    read_json,
    require,
    save_json,
    verify_capture,
    verify_receipt_identity,
)

ROLE = "windows11-x64-rc9-native-backup"
REPORT = "windows-native-backup.json"
GUEST = "windows-guest-check.json"
CAPTURE = "local-account-window.png"
EXPECTED_CHECKS = {
    "windows_11_24h2_x64",
    "exact_nsis_and_resources",
    "local_onboarding",
    "synthetic_account_write",
    "native_export",
    "post_export_marker",
    "native_restore",
    "normal_reopen_after_restore",
    "native_quit_and_sidecar_exit",
}
LOOPBACK = {
    "static": 200,
    "no_session": 403,
    "unrelated_origin": 403,
    "installed_index_match": True,
}


def verify_pass(report, manifest, files):
    require(report["stage"] == "complete", "Passing evidence must reach the final guest stage")
    server = report["role"] == "windows-server-x64-rc9-native-backup"
    expected = EXPECTED_CHECKS
    if server:
        expected = expected - {"windows_11_24h2_x64", "synthetic_account_write", "post_export_marker"} | {
            "windows_server_x64", "initialized_workspace", "export_keeps_local_auth"
        }
        require(report["host"]["installation_type"].startswith("Server") and report["host"]["session"] > 0,
                "Evidence is missing the interactive Server environment")
        require({"export-native-save-picker.png", "restore-native-open-picker.png"} <= set(files),
                "Both native pickers must have an app-scoped capture")
    else:
        require(GUEST in files, "Passing evidence lacks Windows 11 guest prerequisites")
        guest = json.loads(files[GUEST])
        require(guest["accepted"] and guest["secure_boot"] and guest["architecture"] == 9, "Guest prerequisites failed")
    require(report["checks"] == dict.fromkeys(expected, "PASS"), "Native backup checks are incomplete")
    if not server:
        require(CAPTURE in files, "Passing evidence lacks a capture of the safe local workspace")
    require(manifest["candidate"] == "windows-desktop" and manifest["version"] == "0.27.1-rc.9",
            "Smoke used a different candidate")
    for key in ("source_commit", "version", "candidate", "frontend_sha256", "capability_contract_sha256"):
        require(report["identity"][key] == manifest[key], f"Installed {key} differs from paired build")
    for key in ("launcher_sha256", "backend_sha256"):
        check_digest(report[key])
        require(not manifest[key] or report[key] == manifest[key], f"Installed {key} differs from paired build")
    require(report["installation"] == {
        "mode": "current-user-nsis-default",
        "registry": r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch",
        "location": r"LocalAppData\PanWatch",
        "clean_before_install": True,
        "exact_registered_path": True,
        "no_resource_redirects": True,
    }, "Clean current-user installer registration is missing")
    require(report["loopback"] == report["loopback_after_restore"] == LOOPBACK,
            "Same-origin installed frontend verification is missing")
    auth = report["post_save_auth"]
    require(auth["method"] == "focused_enter_on_setup_form" and auth["add_account_ready"] is True,
            "Password setup did not lead to an authenticated Portfolio")
    require(auth["guide_action"] in (None, "explore_without_key", "do_this_later")
            and type(auth["portfolio_navigation"]) is bool and type(auth["observed_password_created"]) is bool,
            "Unexpected getting-started observations")
    require(auth["last_observation"]["add_account"] is True
            and auth["last_observation"]["setup_form"] is False and auth["last_observation"]["sign_in"] is False,
            "Authenticated Portfolio controls did not replace the setup form")
    backup = report["native_backup"]
    for window in ("chooser_menu", "workspace_menu"):
        require(backup[window]["root_items"] >= 3 and backup[window]["panwatch_items"] >= 8,
                f"Native menu was invalid in {window}")
    if server:
        for operation, lookup in (("export", "export-native-save-picker"), ("restore", "restore-native-open-picker")):
            require(backup[f"{operation}_menu"]["selection_method"] in (
                "visible_native_item_invoke", "visible_native_item_enter", "verified_native_command_fallback"),
                f"Native menu action for {operation} is missing")
            dialog = backup["dialogs"][lookup]
            require((dialog["expected_win32_title"] or dialog["expected_uia_title"])
                    and dialog["expected_dialog_foreground"] and dialog["expected_button"]
                    and dialog["filename_edit"] and dialog["diagnostic_capture"],
                    f"Missing concrete app-owned picker evidence for {operation}")
    exports = backup["export_menu_command_id"]
    restores = backup["restore_menu_command_id"]
    require(0 < exports < 0xF000 and 0 < restores < 0xF000 and exports != restores,
            "Export and restore must invoke distinct native menu commands")
    for signal in (
        "export_picker_observed", "export_picker_submitted", "export_success_visible",
        "restore_picker_observed", "restore_picker_submitted", "restore_confirmation_observed",
        "restore_success_visible", "reopen_requires_new_auth",
    ):
        require(backup[signal] is True, f"Missing native backup evidence for {signal}")
    if server:
        require(backup["prior_auth_present_in_recovery"] is True
                and backup["active_auth_excluded_after_restore"] is True,
                "Restore did not preserve prior auth separately and remove it from the active portable workspace")
    else:
        require(all(backup[signal] is True for signal in (
            "marker_retained_in_recovery", "original_account_retained", "marker_absent_after_restore")),
            "Restore did not retain the expected account and roll back the post-export marker")
    archive = backup["archive"]
    require(set(archive) == {"sha256", "bytes", "database_sha256", "schema", "requires_setup", "jobs_paused"},
            "Portable export evidence must contain only bounded metadata")
    check_digest(archive["sha256"])
    check_digest(archive["database_sha256"])
    require(0 < archive["bytes"] <= 1048576 and archive["schema"] == 155
            and archive["requires_setup"] is True and archive["jobs_paused"] is True,
            "Exported portable metadata or redaction flags are invalid")
    quits = report["quit_attempts"]
    require([attempt["stage"] for attempt in quits] == ["verify-recovery-and-quit", "final-native-quit"],
            "Both normal native exits are required")
    for attempt in quits:
        require(attempt["action"] == "native_panwatch_menu"
                and 0 < attempt["menu_command_id"] < 0xF000
                and attempt["command_queued"] is True
                and attempt["app_running"] is False and attempt["worker_running"] is False
                and attempt["app_exit_code"] == 0, "Native quit and worker shutdown evidence is incomplete")


def collect(args):
    relay = load_asset(args.m0_scripts, "collect-guest-evidence")
    relay.PREFIX = b"PANWATCH_CANDIDATE1 "
    run, status, contents = relay.read_transfer(args.serial, 5)
    manifest = read_json(args.manifest)
    require(run == manifest["run"], "Serial evidence is for a different guest")
    with ZipFile(io.BytesIO(contents)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        require(REPORT in names and names <= {REPORT, GUEST, CAPTURE} and len(entries) == len(names),
                "Guest attempted to publish unexpected evidence files")
        require(all(0 < entry.file_size <= (4 * 1024 * 1024 if entry.filename == CAPTURE else 16384)
                    for entry in entries), "Guest evidence exceeds safe file limits")
        files = {name: archive.read(name) for name in names}
    report = json.loads(files[REPORT])
    verify_receipt_identity(report, args.manifest, run, ROLE)
    require(status == report["result"], "Serial and guest statuses differ")
    if CAPTURE in files:
        verify_capture(CAPTURE, files[CAPTURE])
    args.output.mkdir(parents=True, exist_ok=True)
    for name, contents in files.items():
        (args.output / name).write_bytes(contents)
    require(status == "PASS", f"Native backup smoke ended at {report['stage']}")
    verify_pass(report, manifest, files)
    save_json(args.output / "host-result.json", {
        "status": "PASS", "role": ROLE, "run": run, "source_commit": manifest["source_commit"],
        "manifest_sha256": file_sha(args.manifest),
    })
    print(f"Host verified all native backup and restore gates for candidate run {run}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m0-scripts", type=Path, required=True)
    parser.add_argument("--serial", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    collect(parser.parse_args())


if __name__ == "__main__":
    main()
