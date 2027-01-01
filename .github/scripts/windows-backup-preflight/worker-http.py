"""Compare startup and protected HTTP on the exact installed RC6 worker."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import socket
import subprocess
import sys
import time

SOURCE = "0de82603ba22ead3a4e2eebc1827c2e76f94bd34"
VERSION = "0.27.1-rc.9"
BUILD_RUN = 53111310916
SESSION_HEADER = "x-panwatch-desktop-session"
HEALTH = "/_desktop/health"
LISTENER = re.compile(rb"(?m)^M0_LISTENER=(\d{1,5})\r?$")
RUNTIME = "PANWATCH_DESKTOP_RUNTIME"
FRAME_COMPONENT = re.compile(r"^[A-Za-z_][A-Za-z_0-9]{0,63}$")
STACK_PACKAGES = {"anyio", "asyncio", "fastapi", "starlette", "uvicorn", "src", "concurrent",
                  "sqlalchemy", "httpx", "httpcore", "requests", "urllib3", "py_mini_racer", "logging"}
PSEUDO_FUNCTIONS = {"<module>": "module_body", "<lambda>": "lambda_body", "<listcomp>": "list_comprehension",
                    "<dictcomp>": "dict_comprehension", "<genexpr>": "generator_expression"}
FROZEN_MODULES = {"<frozen importlib._bootstrap>": "importlib._bootstrap",
                  "<frozen importlib._bootstrap_external>": "importlib._bootstrap_external",
                  "<frozen zipimport>": "zipimport"}
CATALOG_VERSION = 3
CATALOG_REGISTRY = "cbf8723356a5406970d637ac4b5a3ce71ad6441fd27fa93305db5313ef5285fc"
CATALOG_IDS = ("CN", "HK", "US")
AKSHARE_PARTITION_FAILURE = b"CN catalog partition m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23 failed:"
NEXT_PARTITION_FAILURE = b"CN catalog partition m:0+t:81 failed:"


class RequestTimeout(TimeoutError):
    def __init__(self, phase):
        super().__init__(phase)
        self.phase = phase


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def request(port, method, path, headers=None, value=None, timeout=7):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = dict(headers or {})
    headers["Connection"] = "close"
    data = None
    if value is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(value).encode()
    phase = "connect"
    try:
        connection.connect()
        phase = "send"
        connection.request(method, path, body=data, headers=headers)
        phase = "response_headers"
        response = connection.getresponse()
        phase = "response_body"
        body = response.read(16 * 1024 * 1024 + 1)
        if len(body) > 16 * 1024 * 1024:
            raise ValueError("bounded HTTP body")
        return response.status, body, response.getheader("Content-Type"), response.getheader("Content-Security-Policy")
    except TimeoutError as error:
        raise RequestTimeout(phase) from error
    finally:
        connection.close()


def elapsed(start):
    return round((time.perf_counter() - start) * 1000)


def normalized_frame(frame):
    function = PSEUDO_FUNCTIONS.get(frame["name"], frame["name"])
    filename = frame["filename"]
    if filename in FROZEN_MODULES:
        path = FROZEN_MODULES[filename].split(".")
    else:
        path = re.split(r"[/\\]", filename)
        if not path[-1].endswith(".py") or not path[-1][:-3]:
            return None
        path[-1] = path[-1][:-3]
        for index, part in enumerate(path[:-1]):
            if part in STACK_PACKAGES:
                path = path[index:]
                break
            if part in {"_internal", "site-packages"}:
                path = path[index + 1:]
                break
        else:
            if PureWindowsPath(filename).is_absolute() or PurePosixPath(filename).is_absolute() or ".." in path:
                path = path[-1:]
    if not FRAME_COMPONENT.fullmatch(function) or not all(FRAME_COMPONENT.fullmatch(part) for part in path):
        return None
    return {"module": ".".join(path), "function": function, "line": int(frame["line"])}


def normalized_traces(traces):
    """Retain only Python function and module identifiers from a local sample."""
    normalized = []
    if not isinstance(traces, list):
        raise ValueError("Expected thread traces")
    for trace in traces[:24]:
        frames = [value for frame in trace["frames"][:48] if (value := normalized_frame(frame)) is not None]
        normalized.append({"active": trace["active"] is True, "owns_gil": trace["owns_gil"] is True,
                           "frames": frames})
    return normalized


def sample_threads(sampler, process):
    """Sample the owned worker by PID without publishing raw traces or locals."""
    try:
        result = subprocess.run([str(sampler), "dump", "--pid", str(process.pid), "--json"],
                                capture_output=True, timeout=12, check=False)
        if result.returncode:
            return {"result": "ATTACH_FAILED", "exit_code": result.returncode}
        traces = normalized_traces(json.loads(result.stdout))
        return {"result": "SAMPLED", "threads": traces}
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
        return {"result": "UNAVAILABLE", "exception": type(error).__name__}


def sample_pending_health(sampler, process, port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as connection:
            connection.sendall(f"GET {HEALTH} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
            connection.settimeout(0.4)
            try:
                connection.recv(1, socket.MSG_PEEK)
            except TimeoutError:
                return {"health_request_pending_during_capture": True, **sample_threads(sampler, process)}
            return {"health_request_pending_during_capture": False, **sample_threads(sampler, process)}
    except OSError as error:
        return {"result": "UNAVAILABLE", "exception": type(error).__name__}


def seed_fresh_catalog(data):
    """Recreate a fixture validated by the exact checkout's stock cache reader."""
    data.mkdir()
    file = data / "stock_list_cache.json"
    expiry = time.time() + 3600
    file.write_text(json.dumps({"version": CATALOG_VERSION, "registry": CATALOG_REGISTRY,
                                "expiry": dict.fromkeys(CATALOG_IDS, expiry), "stocks": []}), encoding="utf-8")
    return {"market_ids": CATALOG_IDS, "version": CATALOG_VERSION, "registry": CATALOG_REGISTRY,
            "sha256_before": sha(file)}


def each_http(record, name, expected, operation):
    start = time.perf_counter()
    entry = {"expected": expected}
    try:
        response = operation()
        entry["status"] = response[0]
        entry["result"] = "PASS" if response[0] == expected else "FAIL"
    except (OSError, http.client.HTTPException, ValueError) as error:
        entry["result"] = "FAIL"
        entry["exception"] = type(error).__name__
        if isinstance(error, RequestTimeout):
            entry["timeout_phase"] = error.phase
        response = None
    entry["duration_ms"] = elapsed(start)
    record[name] = entry
    return response


def auth_and_pat(check, scoped, startup):
    if not startup:
        return
    payload = {"username": "desktop-worker-fixture", "password": secrets.token_urlsafe(24)}
    setup = check("auth_setup", 200, "POST", "/api/auth/setup", scoped, payload)
    if not setup or setup[0] != 200:
        return
    try:
        setup_data = json.loads(setup[1])
        jwt = setup_data.get("data", setup_data)["token"]
        authenticated = dict(scoped, Authorization=f"Bearer {jwt}")
        pat_result = check("pat_create", 200, "POST", "/api/pats", authenticated,
                           {"name": "Desktop isolated read", "scopes": ["mcp:read"], "expires_in_days": 1})
        if not pat_result or pat_result[0] != 200:
            return
        unpacked = json.loads(pat_result[1])
        pat = unpacked.get("data", unpacked)
        if pat["scopes"] != ["mcp:read"] or not isinstance(pat["id"], int) or not pat["token"].startswith("pwmcp_"):
            raise ValueError("MCP fixture schema")
    except (TypeError, KeyError, ValueError):
        check.record["auth_pat_response_shape"] = {"result": "FAIL"}
        return

    only_pat = {"Authorization": f"Bearer {pat['token']}", "Accept": "application/json, text/event-stream"}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    check("mcp_missing_pat", 401, "POST", "/mcp", {}, call)
    listed = check("mcp_pat_only_list", 200, "POST", "/mcp", only_pat, call)
    if listed and listed[0] == 200:
        try:
            tools = json.loads(listed[1])["result"]["tools"]
            check.record["mcp_pat_only_list"]["list_positions"] = any(tool["name"] == "list_positions" for tool in tools)
            if not check.record["mcp_pat_only_list"]["list_positions"]:
                check.record["mcp_pat_only_list"]["result"] = "FAIL"
        except (KeyError, ValueError, TypeError):
            check.record["mcp_pat_only_list"]["result"] = "FAIL"
    call_positions = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                      "params": {"name": "list_positions", "arguments": {"scope": "live"}}}
    positions = check("mcp_pat_only_read", 200, "POST", "/mcp", only_pat, call_positions)
    if positions and positions[0] == 200:
        try:
            result = json.loads(positions[1])["result"]
            if result["isError"] or not result["content"]:
                check.record["mcp_pat_only_read"]["result"] = "FAIL"
        except (KeyError, ValueError, TypeError):
            check.record["mcp_pat_only_read"]["result"] = "FAIL"
    check("pat_revoke", 200, "DELETE", f"/api/pats/{pat['id']}", authenticated)
    check("mcp_revoked_pat", 401, "POST", "/mcp", only_pat, call)


def probe_http(port, production, session, expected_index, record, started, protected_checks_before_root, prelude,
               cold_stress=False):
    scoped = {SESSION_HEADER: session} if production else {}

    def check(name, expected, method, path, headers=None, value=None):
        return each_http(record, name, expected, lambda: request(port, method, path, headers, value))

    check.record = record
    readiness_path = HEALTH if production else "/api/health"
    first_status = 403 if production else 200
    started_waiting = time.perf_counter()
    timeouts = 0
    ready = None
    while elapsed(started_waiting) < 95_000:
        try:
            ready = request(port, "GET", readiness_path, timeout=2)
            break
        except (OSError, http.client.HTTPException):
            timeouts += 1
            time.sleep(0.15)
    record["first_http"] = {
        "duration_ms": elapsed(started_waiting), "since_process_start_ms": elapsed(started),
        "status": ready[0] if ready else None, "timed_out_or_refused_attempts": timeouts,
        "result": "PASS" if ready and ready[0] == first_status else "FAIL",
    }
    if not ready:
        return

    good_health = None
    if production:
        record["no_session_health_before_root"] = dict(record["first_http"])
        good_health = check("scoped_launch_health", 200, "GET", HEALTH, scoped)
        if good_health and good_health[0] == 200:
            try:
                data = json.loads(good_health[1])
                record["scoped_launch_health"]["service_version"] = data.get("serviceVersion")
                if data.get("status") != "ok" or data.get("serviceVersion") != VERSION:
                    record["scoped_launch_health"]["result"] = "FAIL"
            except ValueError:
                record["scoped_launch_health"]["result"] = "FAIL"
        check("wrong_session_health", 403, "GET", HEALTH, {SESSION_HEADER: secrets.token_urlsafe(32)})

    def protected_checks():
        check("foreign_origin_root", 403, "GET", "/", {**scoped, "Origin": "https://origin.invalid"})
        check("scoped_auth_status", 200, "GET", "/api/auth/status", scoped)
        auth_and_pat(check, scoped, good_health and good_health[0] == 200)

    if prelude == "delay":
        delay_start = time.perf_counter()
        time.sleep(1.5)
        record["prelude"] = {"result": "PASS", "duration_ms": elapsed(delay_start)}
    elif prelude == "foreign-origin":
        check("prelude", 403, "GET", "/", {**scoped, "Origin": "https://origin.invalid"})
    elif prelude == "auth-setup":
        check("prelude", 200, "POST", "/api/auth/setup", scoped,
              {"username": "desktop-worker-fixture", "password": secrets.token_urlsafe(24)})
    elif prelude:
        check("prelude", 200, "GET", prelude, scoped)
    elif production and protected_checks_before_root:
        protected_checks()
    root_start = time.perf_counter()
    root = check("installed_index", 200, "GET", "/")
    record["installed_index"]["request_start_since_process_ms"] = elapsed(started) - elapsed(root_start)
    if root and root[0] == 200:
        observed = hashlib.sha256(root[1]).hexdigest()
        record["installed_index"].update(sha256=observed, matches_installed=(observed == expected_index),
                                         desktop_csp=bool(root[3]))
        if observed != expected_index or (production and not root[3]):
            record["installed_index"]["result"] = "FAIL"

    if production:
        check("no_session_health_after_root", 403, "GET", HEALTH)
        if cold_stress and root and root[0] == 200:
            protected_checks()
            repeated = [("index", 200, "/", {}), ("auth_status", 200, "/api/auth/status", scoped),
                        ("version", 200, "/api/version", scoped), ("missing_session", 403, HEALTH, {})]

            def repeat(test):
                round_number, label, expected, path, headers = test
                key = f"foreground_{round_number}_{label}"
                response = check(key, expected, "GET", path, headers)
                if label == "index" and response and hashlib.sha256(response[1]).hexdigest() != expected_index:
                    record[key]["result"] = "FAIL"

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(repeat, [(number, *case) for number in range(1, 4) for case in repeated]))
        elif not prelude and not protected_checks_before_root:
            protected_checks()


def run_case(backend, index_hash, directory, production, native_firewall, protected_first, prelude=None,
             sampler=None, seed_catalog=False, cold_stress=False):
    directory.mkdir()
    data = directory / "本機 Data"
    scratch = directory / "tmp"
    scratch.mkdir()
    log_path = directory / "worker-private.log"
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT")
                   if key in os.environ}
    environment.update(TEMP=str(scratch), TMP=str(scratch), HOME=str(directory), PYTHONUTF8="1",
                       APP_VERSION=VERSION)
    session = None
    if production:
        session = secrets.token_urlsafe(32)
        environment.update({RUNTIME: "1", "PANWATCH_DESKTOP_SESSION": session})

    command = [str(backend), "--data-dir", str(data), "--port", "0", "--controlled-shutdown"]
    if not native_firewall:
        command.append("--offline-fixture")
    record = {"production_runtime": production, "protected_session_enabled": bool(session),
              "protected_checks_before_root": protected_first, "prelude": prelude, "http": {}}
    if cold_stress:
        record["catalog_cache_before_launch"] = (data / "stock_list_cache.json").exists()
    if seed_catalog:
        record["fresh_stock_catalog"] = seed_fresh_catalog(data)
    started = time.perf_counter()
    port = None
    with log_path.open("wb") as output:
        with subprocess.Popen(command, cwd=directory, env=environment, stdin=subprocess.PIPE,
                              stdout=output, stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                while elapsed(started) < 90_000 and process.poll() is None:
                    match = LISTENER.search(log_path.read_bytes())
                    if match:
                        port = int(match[1])
                        break
                    time.sleep(0.08)
                record["listener"] = {"result": "PASS" if port else "FAIL", "duration_ms": elapsed(started)}
                if port:
                    probe_http(port, production, session, index_hash, record["http"], started, protected_first,
                               prelude, cold_stress)
                    if sampler is not None:
                        timed_out = sum(check.get("timeout_phase") == "response_headers"
                                        for check in record["http"].values())
                        record["timeout_sample"] = (sample_pending_health(sampler, process, port) if timed_out >= 2
                                                    else {"result": "NO_PERSISTENT_TIMEOUT"})
                        if seed_catalog and not timed_out:
                            record["reference_sample"] = sample_threads(sampler, process)
                    if cold_stress:
                        deadline = time.perf_counter() + 22
                        while time.perf_counter() < deadline and process.poll() is None:
                            if NEXT_PARTITION_FAILURE in log_path.read_bytes():
                                break
                            time.sleep(0.1)
                        log = log_path.read_bytes()
                        primary_failure = log.find(AKSHARE_PARTITION_FAILURE)
                        next_failure = log.find(NEXT_PARTITION_FAILURE)
                        record["akshare_partition_fallback_traversed"] = 0 <= primary_failure < next_failure
            finally:
                shutdown = time.perf_counter()
                sent = False
                forced = False
                if process.poll() is None:
                    try:
                        process.stdin.write(b"stop\n")
                        process.stdin.flush()
                        sent = True
                    except OSError:
                        pass
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        forced = True
                        process.wait(timeout=8)
                closed = None
                if port:
                    with socket.socket() as tcp:
                        tcp.settimeout(2)
                        closed = tcp.connect_ex(("127.0.0.1", port)) != 0
                record["stop"] = {"stop_command_sent_with_pipe_open": sent, "process_exit": process.returncode,
                                  "forced": forced, "socket_closed": closed, "duration_ms": elapsed(shutdown),
                                  "result": "PASS" if sent and process.returncode == 0 and not forced and closed else "FAIL"}

    if seed_catalog:
        fixture = record["fresh_stock_catalog"]
        cache = data / "stock_list_cache.json"
        fixture["sha256_after"] = sha(cache) if cache.is_file() else None
        fixture["unchanged"] = fixture["sha256_before"] == fixture["sha256_after"]
    expected = {"first_http", "installed_index"}
    if production:
        expected |= {"no_session_health_before_root", "scoped_launch_health", "wrong_session_health",
                     "no_session_health_after_root"}
        if prelude:
            expected.add("prelude")
        else:
            expected |= {"foreign_origin_root", "scoped_auth_status", "auth_setup", "pat_create",
                         "mcp_missing_pat", "mcp_pat_only_list", "mcp_pat_only_read", "pat_revoke", "mcp_revoked_pat"}
    if cold_stress:
        expected |= {"auth_setup", "mcp_pat_only_read", "mcp_revoked_pat", "foreground_3_index",
                     "foreground_3_auth_status", "foreground_3_version", "foreground_3_missing_session"}
    record["result"] = "PASS" if (record["listener"]["result"] == "PASS" and record["stop"]["result"] == "PASS"
                                  and expected <= record["http"].keys()
                                  and (not seed_catalog or record["fresh_stock_catalog"]["unchanged"])
                                  and (not cold_stress or (not record["catalog_cache_before_launch"]
                                                          and record.get("akshare_partition_fallback_traversed") is True))
                                  and all(item["result"] == "PASS" for item in record["http"].values())) else "FAIL"
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("work", "install", "receipt", "provenance", "installed-metadata", "published-metadata"):
        parser.add_argument(f"--{key}", type=Path, required=True)
    parser.add_argument("--native-firewall", action="store_true", help="Run without offline fixture under external executable firewall rules")
    parser.add_argument("--prelude-matrix", action="store_true", help="Compare individual warmup requests under the executable firewall")
    parser.add_argument("--stack-sampler", type=Path, help="Sample the exact worker after repeated header timeouts")
    parser.add_argument("--catalog-cache-matrix", action="store_true", help="Compare fresh startup with a valid synthetic catalog")
    parser.add_argument("--cold-stress", action="store_true", help="Repeat clean desktop startups and concurrent foreground requests")
    parser.add_argument("--windows-artifact-id", type=int, required=True)
    args = parser.parse_args()
    if args.prelude_matrix and not args.native_firewall:
        parser.error("--prelude-matrix requires --native-firewall")
    provenance = read_json(args.provenance)
    metadata = read_json(args.installed_metadata)
    if (provenance["source_commit"] != SOURCE or provenance["build_run_id"] != BUILD_RUN
            or provenance["artifacts"]["windows"]["id"] != args.windows_artifact_id
            or metadata != read_json(args.published_metadata) or metadata["source_commit"] != SOURCE
            or metadata["version"] != VERSION):
        sys.exit("Exact installed RC9 worker identity is missing")
    backend = (args.install / "backend/panwatch-m0.exe").resolve()
    index = args.install / "backend/_internal/static/index.html"
    if sha(backend) != metadata["backend_sha256"]:
        sys.exit("Installed worker does not match the expected SHA-256")
    args.work.mkdir(parents=True)
    index_hash = sha(index)
    result = {"role": "rc9-installed-windows-server-worker-cold-stress", "source_commit": SOURCE, "version": VERSION,
              "windows_artifact_id": args.windows_artifact_id, "installed": metadata, "installed_index_sha256": index_hash,
              "offline_fixture": not args.native_firewall, "control_input": "stdin-pipe-explicit-stop", "modes": {}}
    cache_modes = set()
    if args.cold_stress:
        if args.stack_sampler is None or not args.native_firewall:
            parser.error("--cold-stress requires --stack-sampler and --native-firewall")
        cases = [(f"cold-{label}-first-{trial}", True, False, prelude)
                 for trial in range(1, 4)
                 for label, prelude in (("root", "foreign-origin"), ("sync", "/api/auth/status"))]
    elif args.catalog_cache_matrix:
        if args.stack_sampler is None or not args.native_firewall:
            parser.error("--catalog-cache-matrix requires --stack-sampler and --native-firewall")
        cases = [("cold-root-first", True, False, "foreign-origin"),
                 ("seeded-root-first", True, False, "foreign-origin"),
                 ("cold-sync-first", True, False, "/api/auth/status"),
                 ("seeded-sync-first", True, False, "/api/auth/status")]
        cache_modes = {"seeded-root-first", "seeded-sync-first"}
    elif args.stack_sampler is not None:
        cases = [("desktop-root-first", True, False, "foreign-origin"),
                 ("desktop-sync-first", True, False, "/api/auth/status")]
    elif args.prelude_matrix:
        cases = [("desktop-delay", True, False, "delay"),
                 ("desktop-version-first", True, False, "/api/version"),
                 ("desktop-auth-status-first", True, False, "/api/auth/status"),
                 ("desktop-foreign-origin-first", True, False, "foreign-origin"),
                 ("desktop-auth-setup-first", True, False, "auth-setup")]
    else:
        cases = [("unscoped", False, False, None), ("desktop", True, False, None)]
        if args.native_firewall:
            cases.append(("desktop-protected-first", True, True, None))
    for label, production, protected_first, prelude in cases:
        result["modes"][label] = run_case(backend, index_hash, args.work.resolve() / label, production,
                                         args.native_firewall, protected_first, prelude, args.stack_sampler,
                                         label in cache_modes, args.cold_stress)
        print(f"{label} installed worker: {result['modes'][label]['result']}", flush=True)
        print(json.dumps({"mode": label, **result["modes"][label]}), flush=True)
        args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    passed = all(case["result"] == "PASS" for case in result["modes"].values())
    result["result"] = "PASS" if passed else "FAIL"
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not passed:
        sys.exit("A local RC9 worker runtime check did not meet its expected outcome")


if __name__ == "__main__":
    main()
