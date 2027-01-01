"""Exercise the exact synthetic cloud on the host before booting the disposable Windows guest."""

import argparse
import importlib.util
import json
from pathlib import Path
import re
import secrets
import socket
import threading
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wait(operation, seconds=45):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = operation()
        if value:
            return value
        time.sleep(0.15)
    raise TimeoutError("Scheduled cloud preflight timed out")


def run(args):
    scripts = args.m0_scripts.resolve()
    work = args.work.resolve()
    work.mkdir(mode=0o700, parents=True)
    upstream = load(scripts / "real-upstream.py")
    upstream.SERVICE_VERSION = "0.27.0"
    upstream.prepare(work / "cloud", "openssl")
    cloud = work / "cloud"
    nonce = secrets.token_hex(16)
    key = secrets.token_hex(24)
    credentials = {"username": "desktop-qa", "password": secrets.token_hex(24)}
    identity = {"run": nonce, "control_key": key, "login": credentials}
    upstream.save_json(cloud / "d14-private.json", identity)
    manifest = work / "manifest.json"
    actual = subprocess.check_output(["git", "-C", args.source, "rev-parse", "HEAD"], text=True).strip()
    assert actual == args.commit
    upstream.save_json(manifest, {"source_commit": actual, "version": "0.1.0", "server_version": upstream.SERVICE_VERSION})
    client = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cloud / "qa-ca.pem"))))

    def request(path, method="GET", *, body=None, token=None, control=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if control:
            headers["X-PanWatch-QA-Key"] = control
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode() if body is not None else None
        with client.open(Request(base + path, headers=headers, data=data, method=method), timeout=6) as response:
            return json.loads(response.read())

    def api(path, method="GET", **kwargs):
        response = request(path, method, **kwargs)
        assert response["success"], path
        return response["data"]

    log = work / "cloud.private.log"
    command = [
        sys.executable, str(args.candidate.resolve()), "--m0-scripts", str(scripts), "serve",
        "--source", str(args.source.resolve()), "--upstream", str(cloud), "--manifest", str(manifest),
    ]
    with log.open("wb") as stream, subprocess.Popen(
        command, stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.PIPE
    ) as process:
        def address():
            assert process.poll() is None, "Exact-source cloud exited during startup"
            match = re.search(r"^M0_LISTENER=(\d+)$", log.read_text(errors="replace"), re.MULTILINE)
            return f"https://127.0.0.1:{match.group(1)}" if match else None

        base = wait(address)
        def healthy():
            try:
                return api("/api/health")
            except (URLError, TimeoutError, ConnectionError):
                return None

        try:
            wait(healthy)
            assert api("/api/version")["version"] == "0.27.0"
            token = api("/api/auth/setup", "POST", body=credentials)["token"]
            clock = load(scripts / "d14-serial.py")
            errors = []
            relay_socket, simulated_guest = socket.socketpair()

            def serve_serial():
                with relay_socket, (work / "serial.preflight.log").open("wb") as transcript:
                    try:
                        clock.relay(relay_socket, transcript, clock.Controller(identity, request), seconds=25)
                    except Exception as error:
                        errors.append(error)

            simulated_guest.settimeout(22)
            serial_thread = threading.Thread(target=serve_serial, daemon=True)
            serial_thread.start()
            with simulated_guest, simulated_guest.makefile("rb") as reader:
                def command(line):
                    simulated_guest.sendall((line + "\r\n").encode("ascii"))

                command(f"PANWATCH_D14 RULE {nonce}")
                reply = reader.readline().decode("ascii").strip()
                rule = re.fullmatch(fr"PANWATCH_D14_ACK {nonce} RULE ([1-9]\d*)", reply)
                assert rule is not None, "Missing authenticated rule ACK over the virtual serial protocol"
                rule_id = int(rule.group(1))
                assert request("/__qa_d14/state", control=key) == {"ready": False, "scans": 0}
                running = {"run": nonce, "rule_id": rule_id, "app_pid": 11, "worker_pid": 12,
                           "app_exit_code": 0, "app_running": True, "worker_running": False}
                try:
                    request("/__qa_d14/arm", "POST", control=key, body=running)
                except HTTPError as error:
                    assert error.code == 409 and not (cloud / "arm-alert").exists()
                else:
                    raise AssertionError("Arming must reject a supplied running desktop")
                command(f"PANWATCH_D14 QUIT {nonce} 11 12")
                reply = reader.readline().decode("ascii").strip()
                scanned = re.fullmatch(fr"PANWATCH_D14_ACK {nonce} SCANS {rule_id} ([1-9]\d*)", reply)
                assert scanned is not None, "Missing completion ACK over the virtual serial protocol"
                proof = json.loads((cloud / "d14-ready-receipt.json").read_text())
                assert len(proof["scans"]) == 3 and len(proof["state_after_scans"]["hit_ids"]) == 1
                notice = int(scanned.group(1))
                alerts = api("/api/notifications?source=market", token=token)["items"]
                assert [item["id"] for item in alerts if item["event_type"] == "price_alert_hit"] == [notice]
                command(f"PANWATCH_CANDIDATE1 FINAL {nonce} PASS")
                serial_thread.join(timeout=5)
                assert not errors and not serial_thread.is_alive(), "Terminal guest frame did not end the serial relay"
        finally:
            if process.poll() is None:
                try:
                    process.communicate(b"stop\n", timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise
    assert process.returncode == 0, "Exact-source cloud did not shut down normally"
    helper = load(scripts / "d14-schedule.py")
    assert helper.database_state(cloud, nonce) == proof["state_after_scans"]
    upstream.save_json(args.output, {
        "status": "PASS", "scope": "exact-source cloud control before Windows guest boot", "source_commit": actual,
        "scheduler_scans": 3, "persisted_rule_hit_notice": proof["state_after_scans"], "cloud_exit_code": 0,
        "running_desktop_control_rejected": True, "native_windows_guest": False,
        "service_version": "0.27.0", "serial_rule_and_scans_acknowledged": True,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for option in ("source", "work", "output", "candidate", "m0-scripts"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    run(parser.parse_args())
