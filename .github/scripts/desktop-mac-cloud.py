"""Disposable macOS runner only. Never install fixture trust on a developer machine."""
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
import uuid

if not (
    os.environ.get("GITHUB_ACTIONS") == "true"
    and os.environ.get("HOSTED") == "github-hosted"
    and os.environ.get("GITHUB_REPOSITORY") == "TNT-Likely/PanWatch"
    and os.environ.get("GITHUB_REF") == "refs/heads/test/desktop-020-mac-cloud"
    and os.environ.get("RUNNER_ARCH") == "ARM64"
    and sys.platform == "darwin"
):
    raise SystemExit("Run only on the isolated hosted macOS test branch")
QA = Path(os.environ["QA"])
assert QA.resolve() == Path(os.environ["RUNNER_TEMP"]).resolve() / "qa"
ROOT = Path(os.environ["GITHUB_WORKSPACE"])
SOURCE = os.environ["SOURCE_SHA"]
SIGNED = os.environ["SIGNED"] == "yes"
CLOUD = os.environ["CLOUD_SHA"]
sys.path.insert(0, str(ROOT / "source/desktop/m0"))
from test_remote_runtime import make_ca
from stage_launcher import digest_frontend
from m0_http import offline_socket_guard


def run(*command, **kw):
    return subprocess.run(command, timeout=120, check=True, capture_output=True, **kw).stdout


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait(predicate, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if predicate():
                return True
        except (ConnectionError, TimeoutError):
            pass
        time.sleep(0.2)
    return False


def serve():
    sys.addaudithook(offline_socket_guard)
    sys.path.insert(0, str(ROOT / "cloud"))
    import server
    import uvicorn
    assert Path(server.__file__).resolve() == ROOT / "cloud/server.py"

    async def observed(scope, receive, send):
        if scope["type"] != "http":
            return await server.app(scope, receive, send)
        headers = dict(scope["headers"])
        native = headers.get(b"user-agent") != b"qa-control"
        inspect = (native and b"authorization" in headers and scope["method"] == "GET"
                   and scope["path"] in {"/api/portfolio/summary", "/api/accounts", "/api/dashboard/overview"})
        body = bytearray()
        async def response(message):
            if native and message["type"] == "http.response.start":
                entry = [scope["method"], scope["path"], message["status"],
                         b"authorization" in headers, b"x-panwatch-desktop-session" in headers]
                with (QA / "requests").open("a") as log:
                    print(json.dumps(entry), file=log)
            await send(message)
            if inspect and message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if not message.get("more_body") and b"Synthetic Desktop QA" in body and b"357.25" in body:
                    with (QA / "observed-account").open("a") as log:
                        print(scope["path"], file=log)
        await server.app(scope, receive, response)

    uvicorn.run(observed, host="127.0.0.1", port=int(sys.argv[2]), access_log=False,
                ssl_keyfile=str(QA / "server.key"), ssl_certfile=str(QA / "server.pem"))


if len(sys.argv) > 1 and sys.argv[1] == "serve":
    serve()
    raise SystemExit(0)


def install(edition, directory, report):
    name = f"PanWatch-{edition.title()}-macOS-arm64.dmg"
    dmg, = QA.rglob(name)
    report["installer_sha256"] = digest(dmg)
    report["installer_bytes"] = dmg.stat().st_size
    if SIGNED:
        assert report["installer_bytes"] == int(os.environ[edition.upper() + "_SIZE"])
        assert report["installer_sha256"] == os.environ[edition.upper() + "_SHA"]
        run("xcrun", "stapler", "validate", dmg)
        run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", dmg)
    run("hdiutil", "verify", dmg)
    mount = directory / "mounted"
    mount.mkdir()
    app = directory / "PanWatch.app"
    run("hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg)
    try:
        run("ditto", mount / "PanWatch.app", app)
    finally:
        run("hdiutil", "detach", mount)
    run("codesign", "--verify", "--deep", "--strict", app)
    if SIGNED:
        run("xcrun", "stapler", "validate", app)
        run("spctl", "--assess", "--type", "execute", app)
        report.update(gatekeeper="Notarized Developer ID", stapler="PASS")
    contents = app / "Contents"
    resources = contents / "Resources"
    identity = json.loads((resources / "identity.json").read_text())
    assert identity["edition"] == edition and identity["source_commit"] == SOURCE
    assert identity["version"] == ("0.2.0" if SIGNED else "0.2.0-rc.4")
    if SIGNED:
        assert identity["frontend_sha256"] == os.environ["EXPECTED_FRONTEND"]
        report["asset_id"] = os.environ[edition.upper() + "_ID"]
        report["release_id"] = os.environ["DRAFT_RELEASE"]
    assert (resources / "backend").exists() == (edition == "full")
    assert digest_frontend(resources / "static") == identity["frontend_sha256"]
    report.update(identity)
    executable = contents / "MacOS" / plistlib.loads((contents / "Info.plist").read_bytes())["CFBundleExecutable"]
    report["launcher_sha256"] = digest(executable)
    return executable, resources / "static"


@contextlib.contextmanager
def native_app(executable, profile, result):
    env = {k: os.environ[k] for k in ["HOME", "USER", "TMPDIR", "PATH"] if k in os.environ}
    with (profile / "launcher-private.log").open("ab") as log:
        proc = subprocess.Popen([executable, "--desktop-test-profile", profile],
                                cwd=profile, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                try:
                    run(QA / "appkit", str(proc.pid), "quit")
                    result["quit"] = proc.wait(timeout=12) == 0
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=8)


def requests(offset):
    return [json.loads(line) for line in (QA / "requests").read_text().splitlines()[offset:]]


def run_edition(edition, remote, credentials, report):
    directory = QA / edition
    directory.mkdir()
    executable, static = install(edition, directory, report)
    profile = directory / "profile"
    prefs = profile / "state/workspaces.json"
    prefs.parent.mkdir(parents=True)
    active, local = str(uuid.uuid4()), port()
    state = {"version": 1, "active": active, "workspaces": [{"id": active, "port": local,
             "selection": {"mode": "remote", "origin": f"https://127.0.0.1:{remote}"}}]}
    prefs.write_text(json.dumps(state))
    report["runs"] = []
    def loopback(route, status=200, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", local, timeout=2)
        try:
            conn.request("GET", route, headers={"Origin": origin} if origin else {})
            reply = conn.getresponse()
            assert reply.status == status, (route, reply.status)
            return reply.read()
        finally:
            conn.close()
    def open_port():
        with socket.socket() as sock:
            sock.settimeout(0.5)
            return sock.connect_ex(("127.0.0.1", local)) == 0
    for index in range(2):
        result = {"phase": "launch" if not index else "reopen"}
        report["runs"].append(result)
        offset = len(requests(0))
        observed = QA / "observed-account"
        observed.unlink(missing_ok=True)
        print("launch", edition, index, flush=True)
        with native_app(executable, profile, result) as app:
            def hits(route, auth=False):
                return sum(path == route and status == 200 and (not auth or authorized)
                           for _, path, status, authorized, _ in requests(offset))
            def authorized_reads():
                return sum(method == "GET" and status == 200 and authorized and not path.startswith("/api/auth/")
                           for method, path, status, authorized, _ in requests(offset))
            def ready():
                return hits("/api/version") > 0 and (hits("/api/auth/status") or authorized_reads())
            if not wait(ready, 24):
                result["trace"] = requests(offset)[:35]
                raise AssertionError(f"Installed UI timed out ({app.poll()}, {len(requests(offset))} HTTPS requests)")
            assert app.poll() is None
            assert (profile / "workspaces" / active).is_dir()
            assert json.loads(prefs.read_text()) == state
            result.update(same_workspace_and_port=True, ui_auth_status=hits("/api/auth/status"))
            index_html = loopback("/")
            assert index_html == (static / "index.html").read_bytes()
            js = re.search(rb'src="(/assets/[^"]+\.js)"', index_html).group(1).decode()
            assert loopback(js) == (static / js[1:]).read_bytes()
            loopback("/api/version", 403)
            loopback("/", 403, origin="https://example.invalid")
            result.update(local_ui_matches_installed_bytes=True, session_required=True, wrong_origin_denied=True)
            if not index:
                time.sleep(1)
                result["input"] = run(QA / "appkit", str(app.pid), "login", input=credentials).decode().strip()
                if result["input"] == "native-input-delivered":
                    wait(observed.exists, 16)
            else:
                wait(observed.exists, 8)
            result["observed_remote_account"] = observed.read_text().splitlines() if observed.exists() else []
            result["authorized_reads"] = authorized_reads()
            result["trace"] = requests(offset)[:35]
            result.update(version_requests=hits("/api/version"), login=hits("/api/auth/login"),
                          portfolio=hits("/api/portfolio/summary", True))
        rows = requests(offset)
        assert result.get("quit") and wait(lambda: not open_port(), 8)
        assert not (profile / "data/panwatch.db").exists()
        assert rows and all(path.startswith("/api/") and not leaked for _, path, _, _, leaked in rows)
        result.update(no_upstream_ui_or_session=True, no_local_db=True, listener_closed=True)
    report["remote_workspace"] = "PASS"
    first, second = report["runs"]
    verified = (first["login"] == 1 and second["login"] == 0 and
                all(r["observed_remote_account"] and r["authorized_reads"] for r in report["runs"]))
    report["native_login_and_reopen"] = "PASS" if verified else "NOT_COVERED"


def main():
    assert __debug__
    (QA / "requests").touch()
    ca = make_ca(QA, "openssl")
    (QA / "ca.key").unlink()
    remote = port()
    context = ssl.create_default_context(cafile=str(ca))
    def api(path, payload=None, token=None):
        conn = http.client.HTTPSConnection("127.0.0.1", remote, timeout=4, context=context)
        headers = {"User-Agent": "qa-control", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            method = "PATCH" if path == "/onboarding" and payload else "POST" if payload else "GET"
            conn.request(method, "/api" + path, json.dumps(payload) if payload else None, headers)
            reply = conn.getresponse()
            data = json.loads(reply.read())
            assert reply.status == 200 and data["success"], (path, reply.status)
            return data["data"]
        finally:
            conn.close()
    env = {k: os.environ[k] for k in ["PATH", "GITHUB_ACTIONS", "GITHUB_REF", "GITHUB_REPOSITORY", "RUNNER_ARCH",
           "RUNNER_TEMP", "HOSTED", "GITHUB_WORKSPACE", "SOURCE_SHA", "CLOUD_SHA", "SIGNED", "QA"]}
    env.update(DATA_DIR=str(QA / "database"), HOME=str(QA), APP_VERSION="0.27.0",
               PLAYWRIGHT_SKIP_BROWSER_INSTALL="1", PYTHONDONTWRITEBYTECODE="1")
    result = {"host": run("sw_vers", "-productVersion").decode().strip(), "run_id": os.environ["GITHUB_RUN_ID"],
              "cloud_sha": CLOUD, "source_commit": SOURCE, "signed": SIGNED, "editions": {}}
    try:
        run("sudo", "-n", "security", "add-trusted-cert", "-d", "-r", "trustRoot", "-k",
            "/Library/Keychains/System.keychain", ca)
        run("security", "verify-cert", "-c", QA / "server.pem", "-p", "ssl", "-s", "127.0.0.1")
        result["runner_trust"] = "PASS"
        with (QA / "server-private.log").open("wb") as log:
            proc = subprocess.Popen([sys.executable, Path(__file__).resolve(), "serve", str(remote)],
                                    cwd=QA, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                assert wait(lambda: proc.poll() is not None or api("/version"), 70)
                if proc.poll() is not None:
                    for line in (QA / "server-private.log").read_text().splitlines()[-10:]:
                        if re.match(r"^(ModuleNotFoundError|ImportError|FileNotFoundError):", line):
                            print(line[:130])
                    raise RuntimeError("Isolated Cloud startup failed")
                assert api("/version")["version"] == "0.27.0"
                login = {"username": "qawatch", "password": "".join(secrets.choice("asdfhgzxcv") for _ in range(18))}
                token = api("/auth/setup", login)["token"]
                credentials = (login["username"] + " " + login["password"] + "\n").encode()
                account = api("/accounts", {"name": "Synthetic Desktop QA", "available_funds": 357.25}, token)
                assert api("/onboarding", {"deferred": True}, token)["deferred"]
                result["synthetic_account_deferred_onboarding"] = True
                failed = []
                for edition in ("lite", "full"):
                    report = result["editions"][edition] = {}
                    try:
                        run_edition(edition, remote, credentials, report)
                        assert any(a["id"] == account["id"] and a["available_funds"] == 357.25 for a in api("/accounts", token=token))
                        with sqlite3.connect(f"file:{QA}/database/panwatch.db?mode=ro", uri=True) as db:
                            assert db.execute("SELECT name,available_funds FROM accounts WHERE id=?", (account["id"],)).fetchone() == ("Synthetic Desktop QA", 357.25)
                        report["independent_cloud_api_and_sqlite"] = "PASS"
                    except Exception as exc:
                        import traceback
                        traceback.print_exc()
                        report["error"] = type(exc).__name__
                        failed.append(edition)
                assert not failed, failed
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=20)
        assert len({r["frontend_sha256"] for r in result["editions"].values()}) == 1
        assert all(r["native_login_and_reopen"] == "PASS" for r in result["editions"].values())
        result["result"] = "PASS"
    finally:
        with contextlib.suppress(subprocess.TimeoutExpired):
            result["ca_removal_returncode"] = subprocess.run(["sudo", "-n", "security", "remove-trusted-cert", "-d", ca],
                    capture_output=True, timeout=6).returncode
        (QA / "server.key").unlink(missing_ok=True)
        result.setdefault("result", "FAIL")
        text = json.dumps(result, indent=2)
        (QA / "receipts/native-cloud.json").write_text(text + "\n")
        print(json.dumps(result), flush=True)


main()
