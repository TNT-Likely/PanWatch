#!/usr/bin/env python3
"""Stage and run a loopback-only real PanWatch HTTPS QA instance."""
from argparse import ArgumentParser
import base64
from contextlib import asynccontextmanager, closing
from http.client import HTTPSConnection
from pathlib import Path
import hashlib
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys

BASELINE = "7c6f9e3e63a53e3970c9d3d9217b7825a2dd62f8"
GUEST_ORIGIN = "https://10.0.2.100:8443"
SERVICE_VERSION = "0.27.0-m0-remote"
ACCOUNT = "PanWatch Windows M0 remote synthetic"
SYMBOL = "600987"
HISTORY_AGENT = "windows-m0-kvm-fixture"
HISTORY_TITLE = "PanWatch Windows M0 synthetic history"
HISTORY_CONTENT = "Synthetic historical note for Windows M0 HTTPS verification."


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def file_sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def public_key_pin(certificate, openssl):
    pem = subprocess.check_output([openssl, "x509", "-in", str(certificate), "-pubkey", "-noout"])
    spki = subprocess.check_output([openssl, "pkey", "-pubin", "-outform", "DER"], input=pem)
    return "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def prepare(work, openssl):
    work.mkdir(parents=True, mode=0o700, exist_ok=False)
    private = work / "tls-private"
    private.mkdir(mode=0o700)
    private_ca = private / "root.key"
    server_key = private / "leaf.key"
    roots = work / "qa-ca.pem"
    leaf = work / "server.pem"
    config = private / "tls.cnf"
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=subject\n"
        "[subject]\nCN=PanWatch Windows M0 QA\n"
        "[root]\n"
        "basicConstraints=critical,CA:TRUE,pathlen:0\n"
        "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
        "[leaf]\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=IP:10.0.2.100,IP:127.0.0.1\n"
        "authorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n",
        encoding="ascii",
    )

    def generate(*args):
        subprocess.run([openssl, *map(str, args)], cwd=private, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    generate("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "1",
             "-config", config, "-extensions", "root", "-keyout", private_ca, "-out", roots)
    generate("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", config,
             "-keyout", server_key, "-out", "leaf.csr")
    generate("x509", "-req", "-in", "leaf.csr", "-CA", roots, "-CAkey", private_ca,
             "-CAserial", private / "root.srl", "-CAcreateserial", "-days", "1", "-sha256", "-extfile", config, "-extensions",
             "leaf", "-out", leaf)
    private_ca.unlink()
    server_key.chmod(0o600)
    exported_endpoint = {
        "origin": GUEST_ORIGIN,
        "service_version": SERVICE_VERSION,
        "ca_sha256": file_sha256(roots),
    }
    save_json(work / "remote-endpoint.json", exported_endpoint)


class RequestReceipt:
    """Log only method, path, and status. No request data, queries or credentials."""
    def __init__(self, app, output):
        self.app = app
        self.output = output

    async def __call__(self, scope, receive, send):
        async def tracked_send(message):
            if scope["type"] == "http" and message["type"] == "http.response.start":
                record = [scope["method"], scope["path"], message["status"]]
                with self.output.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(record) + "\n")
                if scope["path"] in {"/api/accounts", "/api/portfolio/summary"}:
                    bearer = any(
                        name.lower() == b"authorization" and value[:7].lower() == b"bearer " and bool(value[7:].strip())
                        for name, value in scope["headers"]
                    )
                    # Persist only the presence of an Authorization scheme, never a token or request body.
                    with self.output.with_name("portfolio-requests.jsonl").open("a", encoding="utf-8") as out:
                        out.write(json.dumps([scope["method"], scope["path"], message["status"], bearer]) + "\n")
            await send(message)

        await self.app(scope, receive, tracked_send)


def serve(source, work, scheduled_fixture=None):
    require(not (source / ".env").exists(), "Use a clean export that contains no .env")
    # Additional test workflow files are fine; the production API and support modules
    # must have precisely the contents at the tested application's source commit.
    paths = (
        "server.py", "server.json", "VERSION", "requirements-runtime.txt", "src",
        "packages", "desktop/m0/m0_http.py", "desktop/m0/test_desktop_scheduled_alert.py",
    )
    subprocess.run(["git", "-C", source, "diff", "--exit-code", BASELINE, "--", *paths],
                   check=True, stdout=subprocess.DEVNULL)
    other = subprocess.check_output(
        ["git", "-C", source, "ls-files", "--others", "--exclude-standard", "--", *paths], text=True,
    ).strip()
    require(not other, "The source contains untracked production modules")
    cwd = work / "run"
    cwd.mkdir(mode=0o700, exist_ok=False)
    private_home = cwd / "fixture-home"
    private_home.mkdir(mode=0o700)
    original_path = os.environ.get("PATH", os.defpath)
    os.environ.clear()
    os.environ.update({
        "PATH": original_path, "HOME": str(private_home),
        "XDG_CACHE_HOME": str(private_home / "cache"),
        "DATA_DIR": str(cwd / "upstream-data"),
        "APP_VERSION": SERVICE_VERSION, "PLAYWRIGHT_SKIP_BROWSER_INSTALL": "1",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    sys.dont_write_bytecode = True
    os.chdir(cwd)
    sys.path[:0] = [
        str(source), str(source / "desktop/m0"),
        *(str(path) for path in sorted((source / "packages").glob("*/src"))),
    ]
    from m0_http import offline_socket_guard

    sys.addaudithook(offline_socket_guard)
    import uvicorn
    from server import app
    if scheduled_fixture is not None:
        scheduled_fixture(app, work, RequestReceipt)
        return
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AnalysisHistory

    lifecycle = app.router.lifespan_context

    @asynccontextmanager
    async def seed_history(instance):
        async with lifecycle(instance):
            with SessionLocal() as db:
                db.add(AnalysisHistory(
                    agent_name=HISTORY_AGENT, stock_symbol=SYMBOL, stock_market="CN",
                    analysis_date="2026-12-30", title=HISTORY_TITLE, content=HISTORY_CONTENT,
                    agent_kind_snapshot="workflow",
                ))
                db.commit()
            yield

    app.router.lifespan_context = seed_history
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        save_json(work / "host-endpoint.json", {"port": port})
        audited = RequestReceipt(app, work / "requests.jsonl")
        options = uvicorn.Config(
            audited, host="127.0.0.1", port=port, access_log=False, lifespan="on",
            ssl_certfile=str(work / "server.pem"),
            ssl_keyfile=str(work / "tls-private/leaf.key"),
            timeout_graceful_shutdown=5,
        )
        service = uvicorn.Server(options)
        print(f"M0_HOST_TLS_PORT={port}", flush=True)
        service.run(sockets=[listener])
        require(service.started, "real upstream did not start")


def verify(work, guest_receipt, output, control=False, remote_only=False):
    guest = json.loads(guest_receipt.read_text(encoding="utf-8-sig"))
    expected_role = "windows11-x64-kvm-remote-only" if remote_only else "windows11-x64-kvm"
    if control:
        expected_role = "macOS arm64 frozen-control only"
    require(guest.get("verification_role") == expected_role, "guest and control evidence are distinct")
    port = json.loads((work / "host-endpoint.json").read_text())["port"]
    expected_origin = f"https://127.0.0.1:{port}" if control else GUEST_ORIGIN
    exit_field = "controlled_gateway_exited" if control else "owned_gui_and_gateway_exited"
    require(guest.get("result") == "PASS" and guest.get("origin") == expected_origin
            and guest.get("source_commit") == BASELINE and guest.get("remote_local_business_data") is False
            and guest.get("ca_sha256") == file_sha256(work / "qa-ca.pem")
            and guest.get(exit_field) is True,
            "guest remote receipt has wrong scope or identity")
    context = ssl.create_default_context(cafile=str(work / "qa-ca.pem"))
    with closing(HTTPSConnection("127.0.0.1", port, context=context, timeout=8)) as request:
        request.request("GET", "/api/auth/status")
        response = request.getresponse()
        status = json.loads(response.read())["data"]
        require(response.status == 200 and status["initialized"] is True,
                "live HTTPS upstream did not retain its synthetic account after guest exit")
    requests = [
        tuple(json.loads(line)) for line in (work / "requests.jsonl").read_text().splitlines()
    ]
    require(not any(path == "/" for _, path, _ in requests),
            "upstream was asked for the frontend document")
    for method, path in [
        ("POST", "/api/auth/setup"), ("POST", "/api/positions"),
        ("GET", "/api/history"), ("POST", "/api/auth/login"), ("GET", "/api/positions"),
    ]:
        require(any(m == method and p == path and 200 <= status < 300
                    for m, p, status in requests), f"missing upstream evidence for {method} {path}")
    require(any(method == "GET" and path == "/api/accounts" and status == 401
                for method, path, status in requests), "bare guest request did not meet the authentication boundary")
    database = work / "run/upstream-data/panwatch.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        rows = connection.execute(
            """SELECT p.id, s.symbol, s.market, p.quantity, p.cost_price
            FROM positions p JOIN stocks s ON p.stock_id = s.id
            JOIN accounts a ON p.account_id = a.id WHERE a.name = ?""", (ACCOUNT,),
        ).fetchall()
        expected = guest["persisted_position"]
        require(rows == [(expected["id"], SYMBOL, "CN", 100.0, 12.25)],
                "same guest holding was not present in host SQLite after desktop exit")
        history = connection.execute(
            "SELECT id, title, content FROM analysis_history WHERE agent_name = ?", (HISTORY_AGENT,),
        ).fetchall()
        require(history == [(guest["history_id"], HISTORY_TITLE, HISTORY_CONTENT)],
                "guest history ID differs from the host's seeded record")
    save_json(output, {
        "result": "PASS", "verification_role": expected_role,
        "source_commit": BASELINE, "runtime": "real PanWatch API over TLS",
        "upstream_host": "127.0.0.1", "verified_client_origin": expected_origin,
        "host_still_running_after_gateway_exit": True, "upstream_html_requests": 0,
        "observed_guest_position": {"id": rows[0][0], "symbol": SYMBOL, "quantity": 100, "cost_price": 12.25},
        "history_id": history[0][0], "history_seeded": True, "observed_request_count": len(requests),
    })


def main():
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    stage = sub.add_parser("prepare")
    stage.add_argument("work", type=Path)
    stage.add_argument("--openssl", default="openssl")
    run = sub.add_parser("serve")
    run.add_argument("source", type=Path)
    run.add_argument("work", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("work", type=Path)
    check.add_argument("guest_receipt", type=Path)
    check.add_argument("output", type=Path)
    role = check.add_mutually_exclusive_group()
    role.add_argument("--control", action="store_true", help="Accept the separate Mac frozen-control receipt")
    role.add_argument("--remote-only", action="store_true", help="Require the targeted Windows remote/GUI receipt")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.work.resolve(), args.openssl)
    elif args.command == "serve":
        serve(args.source.resolve(strict=True), args.work.resolve(strict=True))
    else:
        verify(args.work.resolve(strict=True), args.guest_receipt, args.output, args.control, args.remote_only)


if __name__ == "__main__":
    main()
