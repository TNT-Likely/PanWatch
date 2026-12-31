"""Exercise authenticated local HTTP and persisted positions across a process restart."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


USERNAME = "PanWatch M0"
ACCOUNT_NAME = "M0 合成测试账户"
SYMBOL = "600987"
STOCK_NAME = "M0 合成测试标的"
API = build_opener(ProxyHandler({}))
SYSTEM_ENV = (
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG",
    "LC_ALL", "PLAYWRIGHT_BROWSERS_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "FONTCONFIG_FILE",
    "FONTCONFIG_PATH", "GTK_PATH", "GDK_PIXBUF_MODULE_FILE",
)


def require(condition: bool, description: str) -> None:
    if not condition:
        raise RuntimeError(description)


def offline_socket_guard(event: str, arguments: tuple) -> None:
    """Keep fixture subprocess networking on loopback, even during background startup work."""
    if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        host = arguments[0]
    elif event in {"socket.connect", "socket.sendto"}:
        address = arguments[1]
        if not isinstance(address, tuple):
            return
        host = address[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host not in {None, "localhost", "127.0.0.1", "::1"}:
        raise OSError("External networking is disabled for this HTTP fixture")


def serve_source(repo: Path, frontend: Path | None, offline: bool) -> int:
    sys.path.insert(0, str(repo))
    if offline:
        sys.addaudithook(offline_socket_guard)
    import uvicorn
    from server import app, register_spa_routes

    if frontend is not None:
        require((frontend / "index.html").is_file(), "Expected a built frontend index.html")
        register_spa_routes(app, frontend)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=int(os.environ["PANWATCH_M0_PORT"]), access_log=False,
    ))
    def shutdown() -> None:
        if sys.stdin.readline().strip() == "stop":
            server.should_exit = True
    threading.Thread(target=shutdown, daemon=True).start()
    server.run()
    return 0 if server.started else 1


def request_http(base: str, path: str, body: dict | None = None, token: str | None = None):
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    timeout = 2 if path == "/api/health" else 20
    try:
        with API.open(Request(f"{base}{path}", data=payload, headers=headers), timeout=timeout) as response:
            return response.read()
    except TimeoutError as error:
        raise TimeoutError(f"{path} did not respond within {timeout}s") from error


def request_json(base: str, path: str, body: dict | None = None, token: str | None = None):
    response = json.loads(request_http(base, path, body=body, token=token))
    if isinstance(response, dict) and "success" in response:
        require(response["success"] is True, f"{path} returned a failed API result")
        return response["data"]
    return response


def allocate_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def running_server(command, environment, work, name, base):
    logfile = work / f"server-{name}.log"
    with logfile.open("wb") as output:
        process = subprocess.Popen(
            command, cwd=work, env=environment, stdin=subprocess.PIPE, stdout=output,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        )
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    request_json(base, "/api/health")
                except (URLError, TimeoutError):
                    time.sleep(0.25)
                    continue
                yield process.pid
                return
            raise RuntimeError(f"Local backend did not start; see {logfile}")
        finally:
            if process.poll() is None:
                try:
                    process.communicate("stop\n", timeout=10)
                except (subprocess.TimeoutExpired, BrokenPipeError):
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def check_frontend(base: str) -> bool:
    html = request_http(base, "/").decode("utf-8")
    assets = re.findall(r'<script[^>]+src=["\'](/assets/[^"\']+\.js)["\']', html)
    require(bool(assets), "Root page is missing the packaged UI's JavaScript entry asset")
    require(len(request_http(base, assets[0])) > 256, "Could not read the packaged UI asset")
    return True


def fixture_environment(work: Path, version: str, port: int) -> dict:
    home = work / "home"
    temps = work / "tmp"
    for path in (home, temps, work / "本地数据 M0"):
        path.mkdir()
    env = {key: os.environ[key] for key in SYSTEM_ENV if key in os.environ}
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
        "HOME": str(home), "USERPROFILE": str(home), "XDG_CACHE_HOME": str(home / "cache"),
        "APPDATA": str(home / "roaming"), "LOCALAPPDATA": str(home / "local"),
        "TMP": str(temps), "TEMP": str(temps), "TMPDIR": str(temps),
        "DATA_DIR": str(work / "本地数据 M0"), "APP_VERSION": version,
        "PANWATCH_M0_PORT": str(port), "PLAYWRIGHT_SKIP_BROWSER_INSTALL": "1",
    })
    return env


def frozen_identity(command: list[str], native_report: Path | None) -> dict:
    executable = Path(command[0])
    require(executable.is_absolute() and executable.is_file(), "Packaged command must name an absolute executable path")
    with executable.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    identity = {"executable_sha256": digest, "frozen_identity_match": False}
    if native_report is not None:
        native = json.loads(native_report.read_text(encoding="utf-8"))
        require(native["frozen"] is True, "Dependency report was generated by an unfrozen Python process")
        require(native["executable_sha256"] == digest, "HTTP executable does not match the frozen dependency probe")
        identity["frozen_identity_match"] = True
    return identity


def exercise(command, environment, work, base, expect_frontend):
    credentials = {"username": USERNAME, "password": secrets.token_urlsafe(20)}
    with running_server(command, environment, work, "first", base) as first_pid:
        first_version = request_json(base, "/api/version")["version"]
        require(first_version == environment["APP_VERSION"], f"Unexpected runtime version: {first_version}")
        frontend = check_frontend(base) if expect_frontend else None
        require(request_json(base, "/api/auth/status")["initialized"] is False, "Profile was not initially empty")
        token = request_json(base, "/api/auth/setup", credentials)["token"]
        try:
            request_json(base, "/api/accounts")
        except HTTPError as error:
            require(error.code == 401, f"Unexpected anonymous API status: {error.code}")
            error.close()
        else:
            raise RuntimeError("Anonymous profile API unexpectedly allowed access after setup")
        account = request_json(base, "/api/accounts", {
            "name": ACCOUNT_NAME, "available_funds": 0, "cash_currency": "CNY",
        }, token=token)
        stock = request_json(base, "/api/stocks", {
            "symbol": SYMBOL, "market": "CN", "name": STOCK_NAME, "asset_type": "stock",
        }, token=token)
        fixture = {"account_id": account["id"], "stock_id": stock["id"], "quantity": 100, "cost_price": 12.25}
        position = request_json(base, "/api/positions", fixture, token=token)
        require(all(position[key] == value for key, value in fixture.items()), "Position creation returned wrong data")

    with running_server(command, environment, work, "second", base) as second_pid:
        require(second_pid != first_pid, "Fixture did not start a separate backend process")
        require(request_json(base, "/api/auth/status")["initialized"] is True, "Profile was lost after restart")
        token = request_json(base, "/api/auth/login", credentials)["token"]
        positions = request_json(base, f"/api/positions?account_id={account['id']}", token=token)
        require(len(positions) == 1, f"Expected one retained position, found {len(positions)}")
        stored = positions[0]
        require(all(stored[key] == value for key, value in fixture.items()), "Position data changed across restart")
        require(stored["id"] == position["id"] and stored["stock_symbol"] == SYMBOL, "Position identity changed")
    return {"profile_initialized": True, "frontend_asset": frontend, "restarted": True,
            "version": first_version, "position": stored, "processes": [first_pid, second_pid]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--source-repo", type=Path)
    parser.add_argument("--frontend-dir", type=Path)
    parser.add_argument("--require-frontend", action="store_true")
    parser.add_argument("--native-report", type=Path, help="Bind the HTTP executable to a frozen dependency probe")
    parser.add_argument("--version", default="0.27.0-m0")
    parser.add_argument("--serve-source", action="store_true")
    parser.add_argument("--offline", action="store_true", help="Disable public market requests in the source fixture")
    parser.add_argument("--command", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    if options.serve_source:
        return serve_source(options.source_repo, options.frontend_dir, options.offline)
    if options.work_dir is None or bool(options.source_repo) == bool(options.command):
        parser.error("provide a new --work-dir and either --source-repo or --command")
    if options.native_report is not None and not options.command:
        parser.error("--native-report requires --command")
    work = options.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    port = allocate_port()
    environment = fixture_environment(work, options.version, port)
    if options.command:
        command = [arg.replace("{port}", str(port)).replace("{data_dir}", environment["DATA_DIR"]) for arg in options.command]
    else:
        command = [sys.executable, str(Path(__file__).resolve()), "--serve-source", "--source-repo", str(options.source_repo.resolve())]
        if options.offline:
            command.append("--offline")
        if options.frontend_dir:
            command.extend(("--frontend-dir", str(options.frontend_dir.resolve())))
    try:
        result = {"result": "PASS", "observed": exercise(
            command, environment, work, f"http://127.0.0.1:{port}", options.require_frontend or bool(options.frontend_dir),
        )}
        if options.command:
            result["identity"] = frozen_identity(command, options.native_report)
    except Exception as error:
        result = {"result": "FAIL", "error": str(error)}
    result["mode"] = "source" if options.source_repo else "packaged-command"
    (work / "http-probe.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{result['result']}: local profile and position restart ({work / 'http-probe.json'})", flush=True)
    return 0 if result["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
