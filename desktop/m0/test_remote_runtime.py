"""Exercise the desktop M0 gateway against an isolated, verified HTTPS fixture."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote, urlsplit


VERSION = "0.27.0-m0-remote-fixture"
POSITION = {"account_id": 7, "stock_id": 11, "quantity": 100, "cost_price": 12.25}
CONTENT_DISPOSITION = "attachment; filename*=UTF-8''" + quote("远端合成研报.pdf", safe="")
FIRST = b'id: 42\nevent: started\ndata: {"task":1}\n\n'
FINAL = b'id: 43\nevent: done\ndata: {"task":1}\n\n'
STATIC_INDEX = b'<!doctype html><html><body>PanWatch local package UI</body></html>\n'


def require(ok: bool, description: str) -> None:
    if not ok:
        raise RuntimeError(description)


def create_pdf() -> bytes:
    drawing = b"0 0 20 20 re f\n"
    parts = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Contents 4 0 R >>",
        f"<< /Length {len(drawing)} >>\nstream\n".encode() + drawing + b"endstream",
    ]
    output = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets = []
    for index, body in enumerate(parts, 1):
        offsets.append(len(output))
        output += str(index).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    table = len(output)
    output += b"xref\n0 5\n0000000000 65535 f \n"
    output += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets)
    return output + f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n".encode()


PDF = create_pdf()


def execute_workbench(openssl: str, args: list[str], cwd: Path) -> None:
    result = subprocess.run([openssl, *args], cwd=cwd, capture_output=True, timeout=30)
    require(result.returncode == 0, f"Fixture certificate command {args[0]} failed: {result.stderr.decode(errors='replace')}")


def make_ca(directory: Path, openssl: str) -> Path:
    root = directory / "ca.pem"
    root_config = """[req]
prompt=no
distinguished_name=name
x509_extensions=ca
[name]
CN=PanWatch isolated M0 fixture CA
[ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
"""
    leaf_config = """[req]
prompt=no
distinguished_name=name
[name]
CN=127.0.0.1
[leaf]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:127.0.0.1
"""
    (directory / "root.cnf").write_text(root_config, encoding="ascii")
    (directory / "leaf.cnf").write_text(leaf_config, encoding="ascii")
    execute_workbench(openssl, ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "1",
                                "-config", "root.cnf", "-keyout", "ca.key", "-out", root.name], directory)
    execute_workbench(openssl, ["req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", "leaf.cnf",
                                "-keyout", "server.key", "-out", "server.csr"], directory)
    execute_workbench(openssl, ["x509", "-req", "-in", "server.csr", "-CA", root.name, "-CAkey", "ca.key",
                                "-CAcreateserial", "-days", "1", "-sha256", "-extfile", "leaf.cnf",
                                "-extensions", "leaf", "-out", "server.pem"], directory)
    return root


class FixtureState:
    def __init__(self) -> None:
        self.password = secrets.token_urlsafe(20)
        self.token = secrets.token_urlsafe(24)
        self.release_stream = threading.Event()
        self.release_background = threading.Event()
        self.background_done = threading.Event()
        self.lock = threading.Lock()
        self.observed = Counter()
        self.positions: list[dict] = []
        self.background_runs = 0


class FixtureHTTP(ThreadingHTTPServer):
    def __init__(self, state: FixtureState, protocol: ssl.SSLContext) -> None:
        super().__init__(("127.0.0.1", 0), FixtureHandler)
        self.state = state
        self.socket = protocol.wrap_socket(self.socket, server_side=True)


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        pass

    def do_GET(self) -> None:
        self.route()

    def do_POST(self) -> None:
        self.route()

    def send_bytes(self, status: int, body: bytes, media_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def send_data(self, status: int, data, **headers: str) -> None:
        body = json.dumps({"code": 0 if status < 400 else status, "data": data}, ensure_ascii=False).encode()
        self.send_bytes(status, body, "application/json", **headers)

    def read_data(self):
        if self.headers.get("Transfer-Encoding") != "chunked":
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        contents = bytearray()
        while length := int(self.rfile.readline().split(b";", 1)[0], 16):
            contents.extend(self.rfile.read(length))
            require(self.rfile.read(2) == b"\r\n", "Invalid fixture chunk terminator")
        require(self.rfile.readline() == b"\r\n", "Unexpected fixture trailer")
        return json.loads(contents)

    def complete_task(self) -> None:
        state = self.server.state
        if state.release_background.wait(40):
            with state.lock:
                state.background_runs += 1
                state.background_done.set()

    def route(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        path = parsed.path
        with state.lock:
            state.observed[f"{self.command} {path}"] += 1
        if path == "/":
            self.send_bytes(200, b"<html>Incorrect remote UI</html>", "text/html")
        elif path == "/api/version":
            self.send_data(200, {"version": VERSION})
        elif self.command == "POST" and path == "/api/auth/login":
            expected = {"username": "远端合成用户", "password": state.password}
            if self.read_data() != expected:
                self.send_data(401, {"error": "invalid credentials"}, WWW_Authenticate="Bearer")
            else:
                self.send_data(200, {"token": state.token, "expires_at": "2099-01-01T00:00:00Z"})
        elif self.headers.get("Authorization") != f"Bearer {state.token}":
            self.send_data(401, {"error": "auth required"}, WWW_Authenticate="Bearer")
        elif path == "/api/positions" and self.command == "POST":
            require(self.read_data() == POSITION, "Gateway did not send the exact fixture position")
            entry = {"id": 91, **POSITION}
            with state.lock:
                state.positions.append(entry)
            self.send_data(201, entry)
        elif path == "/api/positions":
            with state.lock:
                entries = state.positions.copy()
            self.send_data(200, entries)
        elif path == "/api/assistant/tasks/1/events":
            if self.headers.get("Last-Event-ID") != "41" or parsed.query != "limit=fixture%20one":
                self.send_data(422, {"error": "cursor or query missing"})
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(FIRST) + len(FINAL)))
                self.end_headers()
                try:
                    self.wfile.write(FIRST)
                    self.wfile.flush()
                    if state.release_stream.wait(8):
                        self.wfile.write(FINAL)
                    self.wfile.flush()
                except OSError:
                    return
        elif path == "/api/agents/tradingagents/analysis/pdf":
            self.send_bytes(200, PDF, "application/pdf", Content_Disposition=CONTENT_DISPOSITION)
        elif self.command == "POST" and path == "/api/assistant/conversations/1/tasks":
            require(self.read_data() == {"content": "合成远端任务"}, "Gateway did not send the exact fixture task")
            threading.Thread(target=self.complete_task, daemon=True).start()
            self.send_data(202, {"task_id": 2, "status": "running"})
        elif path == "/api/assistant/tasks/2":
            with state.lock:
                self.send_data(200, {"id": 2, "status": "completed" if state.background_done.is_set() else "running",
                                     "run_count": state.background_runs})
        else:
            self.send_data(404, {"error": "route not found"})


@contextmanager
def remote_fixture(directory: Path, openssl: str):
    state = FixtureState()
    with tempfile.TemporaryDirectory(prefix="tls-", dir=directory) as temporary:
        certificates = Path(temporary)
        root = make_ca(certificates, openssl)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(certificates / "server.pem", certificates / "server.key")
        with FixtureHTTP(state, server_context) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield state, server.server_port, root
            finally:
                state.release_stream.set()
                state.release_background.set()
                server.shutdown()
                thread.join()


@contextmanager
def connection(port: int, ca: Path | None = None, require_tls: bool = False):
    if ca is not None or require_tls:
        context = ssl.create_default_context(cafile=str(ca)) if ca else ssl.create_default_context()
        client = http.client.HTTPSConnection("127.0.0.1", port, timeout=4, context=context)
    else:
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        yield client
    finally:
        client.close()


def issue(client, method: str, path: str, data=None, token: str | None = None, **headers: str):
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = None
    if data is not None:
        payload = json.dumps(data, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    client.request(method, path, body=payload, headers=headers)
    return client.getresponse()


def request(client, status: int, method: str, path: str, data=None, token: str | None = None):
    with issue(client, method, path, data=data, token=token) as response:
        require(response.status == status, f"{method} {path} returned {response.status} instead of {status}")
        return response.read(), response


def control_data(client, status: int, method: str, path: str, data=None, token: str | None = None):
    content, _response = request(client, status, method, path, data=data, token=token)
    return json.loads(content)["data"]


def stop_gateway(process: subprocess.Popen, announced: bool) -> None:
    if process.poll() is not None:
        return
    try:
        if announced:
            process.communicate(b"stop\n", timeout=12)
        else:
            process.terminate()
            process.wait(timeout=5)
    except (subprocess.TimeoutExpired, BrokenPipeError):
        process.kill()
        process.wait(timeout=5)


@contextmanager
def running_gateway(command: list[str], directory: Path, origin: str, ca: Path | None, serve_static: Path | None):
    # Start with a small environment. Neither user proxy settings nor real PanWatch credentials are consulted.
    preserved = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
    environment = {key: os.environ[key] for key in preserved if key in os.environ}
    home = directory / "empty-home"
    home.mkdir()
    environment.update({"HOME": str(home), "USERPROFILE": str(home), "TEMP": str(home), "TMP": str(home),
                        "TMPDIR": str(home), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHONUNBUFFERED": "1"})
    if ca is not None:
        environment["SSL_CERT_FILE"] = str(ca)
    args = [*command, "--data-dir", str(directory / "本机资料"), "--remote-origin", origin,
            "--port", "0", "--controlled-shutdown"]
    if serve_static is not None:
        args.extend(["--static-dir", str(serve_static)])
    log = directory / "gateway.log"
    with log.open("wb") as stream:
        process = subprocess.Popen(args, cwd=directory, env=environment, stdin=subprocess.PIPE,
                                   stdout=stream, stderr=subprocess.STDOUT)
        port = None
        try:
            deadline = time.monotonic() + 18
            while time.monotonic() < deadline and process.poll() is None:
                match = re.search(r"^M0_LISTENER=(\d+)$", log.read_text(errors="replace"), re.MULTILINE)
                if match:
                    port = int(match.group(1))
                    try:
                        with connection(port) as client:
                            with issue(client, "GET", "/_desktop/health") as response:
                                ready = response.status == 200
                        if ready:
                            break
                    except (OSError, http.client.HTTPException):
                        pass
                time.sleep(0.05)
            else:
                raise RuntimeError(f"Desktop gateway did not become ready; see {log}")
            yield port
        finally:
            stop_gateway(process, port is not None)
    require(process.returncode == 0, f"Desktop gateway did not shut down cleanly: {process.returncode}")


def exercise_through(port: int, state: FixtureState, expected_index: Path) -> dict:
    with connection(port) as client:
        frontend, _ = request(client, 200, "GET", "/")
        require(frontend == expected_index.read_bytes(), "UI did not come from the local installation")
        asset_path = re.search(rb'<script[^>]+src=["\'](/assets/[^"\']+\.js)["\']', frontend)
        if asset_path:
            asset_route = asset_path[1].decode()
            expected_asset = expected_index.parent / asset_route.lstrip("/")
            asset_data, _ = request(client, 200, "GET", asset_route)
            require(asset_data == expected_asset.read_bytes(), "JS asset did not come from the local installation")
        with issue(client, "GET", "/api/version", Origin="https://unrelated.invalid", **{"Sec-Fetch-Site": "cross-site"}) as wrong_origin:
            require(wrong_origin.status == 403, "Gateway accepted a browser request from an unrelated origin")
            wrong_origin.read()
        require(control_data(client, 200, "GET", "/api/version") == {"version": VERSION}, "Remote version response changed")
        _, auth_failure = request(client, 401, "POST", "/api/auth/login",
                                  {"username": "远端合成用户", "password": "intentionally invalid"})
        require(auth_failure.getheader("WWW-Authenticate") == "Bearer", "401 auth header was not preserved")
        credentials = {"username": "远端合成用户", "password": state.password}
        token = control_data(client, 200, "POST", "/api/auth/login", credentials)["token"]
        require(token == state.token, "Remote login response changed")
        require(control_data(client, 401, "GET", "/api/positions") == {"error": "auth required"},
                "Gateway forwarded a previous client's token")
        position = control_data(client, 201, "POST", "/api/positions", POSITION, token)
        require(position == {"id": 91, **POSITION}, "Position write did not return the expected record")
        require(control_data(client, 200, "GET", "/api/positions", token=token) == [position], "Position was not retained remotely")
        with issue(client, "GET", "/api/assistant/tasks/1/events?limit=fixture%20one", token=token,
                   Accept="text/event-stream", **{"Last-Event-ID": "41"}) as response:
            require(response.status == 200 and response.getheader("Content-Type", "").startswith("text/event-stream"),
                    "SSE type, cursor, or query changed")
            require(not state.release_stream.is_set(), "Fixture stream unexpectedly released before first chunk")
            first = response.read(len(FIRST))
            require(first == FIRST, "First SSE frame was not streamed before upstream finished")
            state.release_stream.set()
            require(response.read() == FINAL, "Terminal SSE frame was not delivered unchanged")
        file, file_info = request(client, 200, "GET", "/api/agents/tradingagents/analysis/pdf", token=token)
        require(file == PDF and file_info.getheader("Content-Type") == "application/pdf", "Remote PDF changed")
        require(file_info.getheader("Content-Disposition") == CONTENT_DISPOSITION, "UTF-8 PDF filename changed")
        task = control_data(client, 202, "POST", "/api/assistant/conversations/1/tasks", {"content": "合成远端任务"}, token)
        require(task == {"task_id": 2, "status": "running"}, "Remote task did not start")
        state_after = control_data(client, 200, "GET", "/api/assistant/tasks/2", token=token)
        require(state_after == {"id": 2, "status": "running", "run_count": 0}, "Task was not still pending before app exit")
    return {"local_frontend_sha256": hashlib.sha256(frontend).hexdigest(), "local_js_asset_checked": bool(asset_path),
            "unrelated_browser_origin_rejected": True, "position_id": position["id"],
            "first_sse_id": 42, "terminal_sse_id": 43, "streamed_before_upstream_finished": True,
            "pdf_sha256": hashlib.sha256(file).hexdigest(), "remote_task_id": 2}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--openssl", default="openssl")
    parser.add_argument("--static-dir", type=Path, help="Serve these assets when invoking a source backend")
    parser.add_argument("--expected-frontend", type=Path, help="Compare against this packaged index.html")
    parser.add_argument("--fixture-only", action="store_true")
    parser.add_argument("--command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    if bool(options.command) == options.fixture_only:
        parser.error("choose either --fixture-only, or --command for a backend")
    directory = options.work_dir.resolve()
    directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    static = options.static_dir.resolve() if options.static_dir else None
    expected_index = options.expected_frontend.resolve() if options.expected_frontend else None
    if not options.fixture_only and expected_index is None:
        if static is None:
            static = directory / "fixture-static"
            static.mkdir()
            (static / "index.html").write_bytes(STATIC_INDEX)
        expected_index = static / "index.html"
    evidence = {"scope": "isolated TLS fixture only" if options.fixture_only else "local gateway against isolated TLS fixture"}
    try:
        with remote_fixture(directory, options.openssl) as (state, remote_port, ca):
            try:
                with connection(remote_port, require_tls=True) as direct:
                    control_data(direct, 200, "GET", "/api/version")
            except ssl.SSLCertVerificationError:
                evidence["untrusted_fixture_rejected"] = True
            else:
                raise RuntimeError("Standard TLS verification accepted the isolated CA without explicit trust")
            with connection(remote_port, ca) as trusted:
                require(control_data(trusted, 200, "GET", "/api/version") == {"version": VERSION},
                        "Fixture was not accessible with verified HTTPS")
            evidence["fixture_version"] = VERSION
            if not options.fixture_only:
                with running_gateway(options.command, directory, f"https://127.0.0.1:{remote_port}", ca, static) as gateway:
                    evidence.update(exercise_through(gateway, state, expected_index))
                require(not state.background_done.is_set(), "Remote fixture ran before the desktop exited")
                require(not (directory / "本机资料" / "panwatch.db").exists(), "Remote mode created a local business database")
                state.release_background.set()
                require(state.background_done.wait(3), "Remote task did not finish after desktop exit")
                with connection(remote_port, ca) as trusted:
                    status = control_data(trusted, 200, "GET", "/api/assistant/tasks/2", token=state.token)
                    require(status == {"id": 2, "status": "completed", "run_count": 1}, "Task was absent or duplicated")
                with state.lock:
                    require(state.observed["GET /"] == 0, "Remote HTML was requested in desktop mode")
                    require(state.observed["POST /api/positions"] == 1, "Remote mutation was retried")
                    require(state.observed["POST /api/assistant/conversations/1/tasks"] == 1, "Remote task was duplicated")
                evidence["remote_completion_after_gateway_exit"] = status
                evidence["local_business_database_absent"] = True
                untrusted = directory / "untrusted-gateway"
                untrusted.mkdir()
                with state.lock:
                    version_requests = state.observed["GET /api/version"]
                with running_gateway(options.command, untrusted, f"https://127.0.0.1:{remote_port}", None, static) as gateway:
                    with connection(gateway) as client:
                        request(client, 502, "GET", "/api/version")
                with state.lock:
                    require(state.observed["GET /api/version"] == version_requests,
                            "Gateway contacted the remote HTTP route without verifying the fixture's certificate")
                evidence["gateway_rejected_untrusted_upstream"] = True
        evidence["result"] = "PASS"
    except Exception as error:
        evidence.update({"result": "FAIL", "error": str(error)})
    (directory / "remote-probe.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{evidence['result']}: isolated remote check ({directory / 'remote-probe.json'})")
    return 0 if evidence["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
