"""Stage the exact RC9 installer or validate the isolated Windows Server native smoke."""
import argparse
import json
from pathlib import Path
import shutil
import struct
import uuid

from candidate import check_digest, file_sha, load_asset, read_json, require, save_json, verify_receipt_identity

SOURCE = "0de82603ba22ead3a4e2eebc1827c2e76f94bd34"
BUILD = 53111310916
ASSET = 18390228127
INSTALLER = "PanWatch-Windows-x64-setup.exe"
ROLE = "windows-server-x64-rc9-native-backup"
REPORT = "windows-native-backup.json"
IMAGES = {
    "local-initialized-window.png",
    "export-native-save-picker.png",
    "restore-native-open-picker.png",
    "native-backup-terminal-window.png",
}


def stage(args):
    windows = args.inputs / "windows"
    metadata = read_json(windows / "windows-candidate.json")
    shared = read_json(args.inputs / "shared/identity.json")
    provenance = read_json(args.receipt)
    require(provenance["source_commit"] == SOURCE and provenance["build_run_id"] == BUILD
            and provenance["artifacts"]["windows"]["id"] == ASSET, "Input provenance differs from the exact RC9 producer")
    for key in ("source_commit", "version", "frontend_sha256", "capability_contract_sha256"):
        require(metadata[key] == shared[key], f"Installed Windows identity differs in {key}")
    require(metadata["source_commit"] == SOURCE and metadata["version"] == "0.27.1-rc.9"
            and metadata["candidate"] == "windows-desktop" and metadata["os"] == "windows"
            and metadata["arch"] == "x86_64", "Input package does not match the exact RC9 Windows candidate")
    installer_sha = check_digest(metadata["assets"][INSTALLER])
    require(file_sha(windows / INSTALLER) == installer_sha, "Input installer digest differs")
    args.media.mkdir(parents=True, exist_ok=False)
    launcher, backend, app = "PanWatch.exe", "panwatch-m0.exe", "com.tntlikely.panwatch.desktop"
    save_json(args.media / "candidate.json", {
        **{key: metadata[key] for key in ("source_commit", "version", "candidate", "frontend_sha256",
                                          "capability_contract_sha256", "launcher_sha256", "backend_sha256")},
        "installer_sha256": installer_sha, "run": uuid.uuid4().hex, "build_run_id": BUILD, "artifact_id": ASSET,
        "launcher_name": launcher, "backend_name": backend, "app_identifier": app,
    })
    shutil.copyfile(windows / INSTALLER, args.media / "PanWatch-candidate-setup.exe")
    shutil.copyfile(Path(__file__).with_name("run-candidate-guest.ps1"), args.media / "run-candidate-guest.ps1")


def validate(args):
    manifest = read_json(args.manifest)
    receipt = args.results / manifest["run"] / "publish"
    require(receipt.is_dir(), "Native test did not publish a bounded report directory")
    allowed = IMAGES | {REPORT}
    names = {f.name for f in receipt.iterdir()}
    require(REPORT in names and names <= allowed, "Unexpected Windows Server evidence files")
    files = {}
    for name in names:
        path = receipt / name
        require(path.is_file() and 0 < path.stat().st_size <= (4 * 1024 * 1024 if name in IMAGES else 32768),
                f"Unexpected evidence size for {name}")
        content = path.read_bytes()
        if name in IMAGES:
            require(content[:8] == b"\x89PNG\r\n\x1a\n" and content[12:16] == b"IHDR", "Evidence is not PNG")
            width, height = struct.unpack(">II", content[16:24])
            require(300 <= width <= 7680 and 250 <= height <= 4320, "Evidence PNG dimensions are out of bounds")
        files[name] = content
    report = json.loads(files[REPORT].decode("utf-8-sig"))
    verify_receipt_identity(report, args.manifest, manifest["run"], ROLE)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (args.output / name).write_bytes(content)
    require(report["result"] == "PASS", f"Installed Windows Server native smoke ended at {report['stage']}")
    load_asset(Path(__file__).parent, "backup-smoke").verify_pass(report, manifest, files)
    save_json(args.output / "host-result.json", {
        "status": "PASS", "role": ROLE, "run": manifest["run"], "source_commit": SOURCE,
        "manifest_sha256": file_sha(args.manifest),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    tasks = parser.add_subparsers(required=True)
    prepare = tasks.add_parser("stage")
    for key in ("inputs", "receipt", "media"):
        prepare.add_argument(f"--{key}", type=Path, required=True)
    prepare.set_defaults(func=stage)
    check = tasks.add_parser("validate")
    for key in ("manifest", "results", "output"):
        check.add_argument(f"--{key}", type=Path, required=True)
    check.set_defaults(func=validate)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
