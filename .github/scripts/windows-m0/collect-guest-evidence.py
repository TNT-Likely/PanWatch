#!/usr/bin/env python3
"""Receive the offline Windows M0 evidence ZIP from the QEMU COM1 serial log."""
import argparse
import base64
import binascii
import hashlib
import io
import json
import re
import struct
import sys
import time
import zipfile
from pathlib import Path

PREFIX = b"PANWATCH_KVM1 "
MAX_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 3072
RUN = re.compile(rb"[a-f0-9]{32}")
DIGEST = re.compile(rb"[a-f0-9]{64}")
EXPECTED_IDENTITY = {
    "source_commit": "7c6f9e3e63a53e3970c9d3d9217b7825a2dd62f8",
    "frontend_sha256": "10e9c8a8446b1a151d6071d2aaa853385a744912552f5b6e183515a1375e197e",
    "installer_sha256": "3794c804fea0047009dc277a6adf387cbb0e5b7a0f6938ad5460e6ed5c7f9fff",
}
WINDOWS_BUNDLE_FRONTEND = "bc0a7eed4583028caea4ed9aab15b0ae779976bd2a07351b851cadbb67c7c7aa"
ALLOWED = {
    "windows-kvm-result.json",
    "windows-guest-check.json",
    "windows-m0-result.json",
    "native-probe.json",
    "local-window.png",
}
OPTIONAL = {"windows-kvm-remote.json", "remote-window.png"}
FULL_ROLE = "windows11-x64-kvm"
REMOTE_ONLY_ROLE = "windows11-x64-kvm-remote-only"
NATIVE_CHECKS = ("v8", "tradingagents", "pdf", "chart", "tzdata")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Transfer:
    """One serial session. Frames from unrelated guest boot output are ignored."""

    def __init__(self):
        self.run = None
        self.size = 0
        self.digest = None
        self.data = bytearray()
        self.sequence = 0

    def accept(self, line):
        start = line.find(PREFIX)
        if start == -1:
            return None
        parts = line[start + len(PREFIX):].strip().split()
        if len(parts) < 2 or not RUN.fullmatch(parts[1]):
            return None
        kind, run, *fields = parts
        if kind == b"START":
            require(not fields, "bad START frame")
            self.__init__()
            self.run = run
            print(f"Windows guest connected: {run.decode()}", flush=True)
            return None
        if run != self.run:
            return None
        if kind == b"STAGE":
            require(len(fields) == 1 and re.fullmatch(rb"[a-z0-9-]+", fields[0]), "bad STAGE frame")
            print(f"Windows guest stage: {fields[0].decode()}", flush=True)
        elif kind == b"BUNDLE":
            require(len(fields) == 2 and fields[0].isdigit() and DIGEST.fullmatch(fields[1]), "bad BUNDLE frame")
            require(not self.digest, "duplicate BUNDLE frame")
            self.size = int(fields[0])
            require(0 < self.size <= MAX_BYTES, "guest evidence ZIP size is out of bounds")
            self.digest = fields[1].decode()
        elif kind == b"CHUNK":
            require(self.digest and len(fields) == 2 and fields[0].isdigit(), "unexpected CHUNK frame")
            require(int(fields[0]) == self.sequence, "guest evidence chunk was missing or repeated")
            chunk = base64.b64decode(fields[1], validate=True)
            require(len(chunk) == min(CHUNK_BYTES, self.size - len(self.data)) and len(chunk) > 0,
                    "guest evidence chunk size differs from its manifest")
            self.data.extend(chunk)
            self.sequence += 1
        elif kind == b"FINAL":
            require(len(fields) == 1 and fields[0] in (b"PASS", b"FAIL"), "bad FINAL frame")
            require(self.digest and len(self.data) == self.size, "guest evidence ZIP is incomplete")
            require(hashlib.sha256(self.data).hexdigest() == self.digest, "guest evidence ZIP checksum differs")
            return run.decode(), fields[0].decode(), bytes(self.data)
        return None


def read_transfer(log, timeout):
    deadline = time.monotonic() + timeout
    decoder = Transfer()
    while not log.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("QEMU serial log was not created")
        time.sleep(0.5)
    with log.open("rb") as stream:
        while True:
            position = stream.tell()
            line = stream.readline()
            if line.endswith(b"\n"):
                result = decoder.accept(line)
                if result:
                    return result
                continue
            stream.seek(position)
            if time.monotonic() >= deadline:
                raise TimeoutError("guest did not transfer a complete FINAL evidence frame")
            time.sleep(0.5)


def read_zip(payload):
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for member in archive.infolist():
            name = member.filename
            require(name in ALLOWED | OPTIONAL and name not in files and not member.is_dir(), "unexpected guest ZIP member")
            total += member.file_size
            require(total <= MAX_BYTES, "guest ZIP uncompressed content exceeds the limit")
            files[name] = archive.read(member)
    return files


def read_json(files, name):
    result = json.loads(files[name].decode("utf-8-sig"))
    require(isinstance(result, dict), f"{name} does not contain a JSON object")
    return result


def validate(run, terminal, files, role=FULL_ROLE):
    receipt = read_json(files, "windows-kvm-result.json")
    require(receipt.get("run") == run and receipt.get("result") == terminal,
            "terminal frame differs from the guest receipt")
    for key, value in EXPECTED_IDENTITY.items():
        require(receipt.get(key) == value, f"guest receipt {key} differs from the pinned candidate")
    require(receipt.get("verification_role", FULL_ROLE) == role, "wrong guest verification role")
    if terminal == "FAIL":
        return receipt

    remote_only = role == REMOTE_ONLY_ROLE
    required = ALLOWED - {"native-probe.json"} if remote_only else ALLOWED
    require(required <= files.keys(), "PASS is missing required guest receipts")
    guest = read_json(files, "windows-guest-check.json")
    require(guest.get("accepted") is True and guest.get("architecture") == 9
            and guest.get("product_type") == 1 and guest.get("pointer_size") == 8
            and guest.get("tpm_ready") is True and guest.get("secure_boot") is True
            and str(guest.get("build")) == "26100" and "Windows 11" in guest.get("os", ""),
            "guest is not the accepted Windows 11 AMD64 target")
    require(receipt.get("display_version") == "24H2"
            and receipt.get("edition") in {"EnterpriseS", "EnterpriseSEval"}
            and receipt.get("interactive_desktop") is True
            and receipt.get("desktop_and_sidecar_exited") is True,
            "LTSC desktop or installed application shutdown was not proved")
    smoke = read_json(files, "windows-m0-result.json")
    require(smoke.get("verification_role", FULL_ROLE) == role
            and smoke.get("installer_sha256") == EXPECTED_IDENTITY["installer_sha256"],
            "installer receipt differs from the requested role or pinned installer")
    if remote_only:
        require(smoke.get("result") == "PASS_INSTALL_AND_LAUNCH"
                and smoke.get("http_restart") == "NOT_RUN" and smoke.get("native_checks") == "NOT_RUN"
                and receipt.get("installed_native_and_api") == "NOT_RUN"
                and "native-probe.json" not in files,
                "targeted remote evidence must not claim a native or local HTTP run")
    else:
        require(smoke.get("result") == "PASS_AUTOMATION" and smoke.get("http_restart") == "PASS",
                "installed candidate automation did not pass")
    identity = smoke.get("identity", {})
    frontend = smoke.get("canonical_frontend", {})
    require(identity.get("source_commit") == EXPECTED_IDENTITY["source_commit"]
            and identity.get("frontend_sha256") == WINDOWS_BUNDLE_FRONTEND,
            "installed candidate metadata differs from the pinned Windows bundle")
    require(frontend.get("files") == 93 and frontend.get("sha256") == EXPECTED_IDENTITY["frontend_sha256"],
            "installed frontend bytes differ from the shared artifact")
    if not remote_only:
        native = read_json(files, "native-probe.json")
        position = smoke.get("position", {})
        require(position.get("stock_symbol") == "600987" and position.get("quantity") == 100
                and position.get("cost_price") == 12.25,
                "the synthetic holding was not recovered after a restart")
        require(native.get("frozen") is True and native.get("executable_sha256") == smoke.get("backend_sha256")
                and all(native.get("checks", {}).get(check, {}).get("result") == "PASS" for check in NATIVE_CHECKS),
                "installed native dependency proof is incomplete")
    gui = receipt.get("local_gui", {})
    require(gui.get("visible_webview2") is True and gui.get("visible_edit_controls", 0) >= 2
            and gui.get("visible_button_controls", 0) >= 1 and gui.get("pid") == smoke.get("gui_pid"),
            "no visible and interactive installed WebView2 proof")
    screenshot = files["local-window.png"]
    require(screenshot.startswith(b"\x89PNG\r\n\x1a\n") and screenshot[12:16] == b"IHDR",
            "guest screenshot is not a PNG")
    width, height = struct.unpack(">II", screenshot[16:24])
    require(300 <= width <= 7680 and 300 <= height <= 7680
            and hashlib.sha256(screenshot).hexdigest() == gui.get("screenshot_sha256"),
            "actual screenshot size or checksum differs from the receipt")
    if remote_only:
        require(receipt.get("remote_https") == "PASS", "targeted remote HTTPS proof is missing")
    if receipt.get("remote_https") == "PASS":
        remote = read_json(files, "windows-kvm-remote.json")
        require(remote.get("result") == "PASS" and remote.get("source_commit") == EXPECTED_IDENTITY["source_commit"]
                and remote.get("verification_role") == role
                and remote.get("origin") == "https://10.0.2.100:8443"
                and remote.get("service_version") == "0.27.0-m0-remote"
                and remote.get("untrusted_ca_http_status") == 502
                and remote.get("anonymous_accounts_http_status") == 401
                and remote.get("local_database_unchanged") is True
                and remote.get("remote_local_business_data") is False
                and remote.get("owned_gui_and_gateway_exited") is True,
                "installed remote receipt is incomplete")
        gui = remote.get("visible_remote_gui")
        if remote_only:
            require(isinstance(gui, dict), "targeted run requires a visible remote WebView2 screenshot")
        if isinstance(gui, dict):
            payload = files["remote-window.png"]
            require(gui.get("visible_webview2") is True and payload.startswith(b"\x89PNG\r\n\x1a\n")
                    and hashlib.sha256(payload).hexdigest() == gui.get("screenshot_sha256"),
                    "remote window screenshot differs from its verified receipt")
        else:
            require(gui == "NOT_OBSERVED" and "remote-window.png" not in files,
                    "inconsistent optional remote window evidence")
    else:
        require(not (files.keys() & OPTIONAL), "unexpected remote receipts for local-only PASS")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial_log", type=Path)
    parser.add_argument("output_dir", type=Path, help="New directory to store allowlisted evidence")
    parser.add_argument("--wait", type=float, default=0, help="Seconds to wait for a finalized serial transfer")
    parser.add_argument("--remote-only", action="store_true", help="Require the targeted Windows remote/GUI receipt")
    args = parser.parse_args()
    try:
        require(args.wait >= 0, "--wait must be non-negative")
        run, terminal, payload = read_transfer(args.serial_log, args.wait)
        files = read_zip(payload)
        role = REMOTE_ONLY_ROLE if args.remote_only else FULL_ROLE
        report = validate(run, terminal, files, role)
        args.output_dir.mkdir(parents=True, exist_ok=False)
        for name, contents in files.items():
            (args.output_dir / name).write_bytes(contents)
        (args.output_dir / "windows-m0-kvm-evidence.zip").write_bytes(payload)
        print(f"Windows 11 KVM probe: {terminal} ({role}, {report.get('stage')})")
        return 0 if terminal == "PASS" else 1
    except (OSError, TimeoutError, ValueError, KeyError, TypeError, binascii.Error,
            zipfile.BadZipFile, struct.error) as error:
        print(f"No usable Windows M0 delivery: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
