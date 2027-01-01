"""Relay QEMU COM1 to existing evidence collection and handle two D14 checkpoints."""

import argparse
import json
from pathlib import Path
import re
import socket
import ssl
import time
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def secure_client(work, port):
    context = ssl.create_default_context(cafile=str(work / "qa-ca.pem"))
    client = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

    def request(path, method="GET", *, body=None, token=None, control=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if control:
            headers["X-PanWatch-QA-Key"] = control
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode() if body is not None else None
        route = f"https://127.0.0.1:{port}{path}"
        with client.open(Request(route, data=data, method=method, headers=headers), timeout=6) as response:
            return json.loads(response.read())

    return request


class Controller:
    """Guest credentials stay on its private ISO and the host, never on COM1."""

    def __init__(self, identity, request):
        self.identity = identity
        self.request = request
        self.run = identity["run"]
        require(re.fullmatch(r"[a-f0-9]{32}", self.run), "Invalid serial run identity")
        self.rule_id = None
        self.ready = False

    def api(self, path, method="GET", **kwargs):
        response = self.request(path, method, **kwargs)
        require(response["success"], f"Production cloud API did not succeed for {path}")
        return response["data"]

    def rule(self):
        require(self.rule_id is None, "Duplicate rule request from the guest")
        token = self.api("/api/auth/login", "POST", body=self.identity["login"])["token"]
        stocks = self.api("/api/stocks", token=token)
        matches = [item for item in stocks if (item["symbol"], item["market"]) == ("600987", "CN")]
        if not matches:
            matches = [self.api("/api/stocks", "POST", token=token, body={
                "symbol": "600987", "market": "CN", "name": "Synthetic desktop Cloud alert",
            })]
        require(len(matches) == 1, "Synthetic alert stock was not unique")
        rule = self.api("/api/price-alerts", "POST", token=token, body={
            "stock_id": matches[0]["id"], "name": f"QA Desktop Cloud alert {self.run[:8]}",
            "market_hours_mode": "always", "repeat_mode": "once", "notify_channel_ids": [],
            "condition_group": {"items": [{"type": "price", "op": ">=", "value": 40}]},
        })
        require(not self.api("/api/price-alerts/hits/today", token=token), "An alert hit before starting the cloud schedule")
        self.rule_id = int(rule["id"])
        require(self.rule_id > 0, "Invalid persisted cloud rule ID")
        return f"RULE {self.rule_id}"

    def quit(self, ids):
        require(self.rule_id is not None and not self.ready, "Unexpected native quit checkpoint ordering")
        app, worker = map(int, ids)
        require(app != worker, "Quit checkpoint used the same app and gateway process")
        body = {
            "run": self.run, "rule_id": self.rule_id, "app_pid": app, "worker_pid": worker,
            "app_exit_code": 0, "app_running": False, "worker_running": False,
        }
        auth = {"control": self.identity["control_key"]}
        result = self.request("/__qa_d14/arm", "POST", body=body, **auth)
        require(result["armed"] is True, "Cloud did not arm after native desktop exit")
        end = time.monotonic() + 35
        while time.monotonic() < end:
            result = self.request("/__qa_d14/state", **auth)
            if result["ready"]:
                state = result["state_after_scans"]
                require(len(result["scans"]) == 3 and state["rule_id"] == self.rule_id
                        and len(state["hit_ids"]) == len(state["notices"]) == 1,
                        "Unexpected cloud scheduler evidence")
                self.ready = True
                return f"SCANS {self.rule_id} {state['notices'][0]['id']}"
            time.sleep(0.25)
        raise TimeoutError("Cloud did not finish three actual scans in time")

    def handle(self, line):
        if line == f"PANWATCH_D14 RULE {self.run}":
            return self.rule()
        exited = re.fullmatch(fr"PANWATCH_D14 QUIT {self.run} ([1-9]\d{{0,9}}) ([1-9]\d{{0,9}})", line)
        if exited:
            return self.quit(exited.groups())
        if line.startswith("PANWATCH_D14 "):
            raise ValueError("Unexpected D14 serial checkpoint")
        return None


def relay(connection, transcript, controller, *, seconds=45 * 60):
    connection.settimeout(1)
    deadline = time.monotonic() + seconds
    fragments = bytearray()
    error = False
    while time.monotonic() < deadline:
        try:
            data = connection.recv(32768)
        except TimeoutError:
            continue
        if not data:
            raise EOFError("QEMU serial channel closed before terminal evidence")
        transcript.write(data)
        transcript.flush()
        fragments.extend(data)
        require(transcript.tell() <= 16 * 1024 * 1024, "Guest serial transcript exceeded its size bound")
        while (end := fragments.find(b"\n")) >= 0:
            line = bytes(fragments[:end]).rstrip(b"\r").decode("ascii", "replace")
            del fragments[:end + 1]
            if line in (f"PANWATCH_CANDIDATE1 FINAL {controller.run} PASS", f"PANWATCH_CANDIDATE1 FINAL {controller.run} FAIL"):
                return
            if not error:
                try:
                    reply = controller.handle(line)
                except (ValueError, OSError, KeyError) as exc:
                    print(f"Cloud control checkpoint failed: {type(exc).__name__}", flush=True)
                    reply = "ERROR"
                    error = True
                if reply:
                    connection.sendall(f"PANWATCH_D14_ACK {controller.run} {reply}\r\n".encode("ascii"))
        require(len(fragments) < 8192, "Invalid oversized serial frame")
    raise TimeoutError("Timed out waiting for final guest evidence")


def run(args):
    identity = read(args.work / "d14-private.json")
    end = time.monotonic() + 20
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        while True:
            try:
                connection.connect(str(args.socket))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= end:
                    raise
                time.sleep(0.1)
        print("Connected private QEMU COM1 channel.", flush=True)
        with args.transcript.open("xb") as transcript:
            relay(connection, transcript, Controller(identity, secure_client(args.work, args.port)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for option in ("work", "socket", "transcript"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--port", required=True, type=int)
    run(parser.parse_args())
