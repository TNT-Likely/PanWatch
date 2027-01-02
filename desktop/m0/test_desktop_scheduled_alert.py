"""Verify a production price-alert job can finish after the desktop gateway exits."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

from test_remote_runtime import make_ca, stop_gateway


REPO = Path(__file__).resolve().parents[2]
VERSION = "0.27.0"
STOCK = "600987"
RULE = "Desktop QA scheduled price alert"


def run_remote(directory: Path, cert: Path, key: Path) -> None:
    from m0_http import offline_socket_guard

    sys.addaudithook(offline_socket_guard)
    import uvicorn
    from apscheduler.events import EVENT_JOB_EXECUTED
    import server
    from src.modules.market import price_alert_engine
    from src.platform.scheduling import trading_calendar

    trading_calendar.is_trading_day = lambda *args, **kwargs: True

    def quotes(symbols, market):
        quote_date = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        return [{"symbol": STOCK, "market": market, "current_price": 42.0,
                 "source": "scheduled-desktop-qa", "quote_date": quote_date}] if STOCK in symbols else []

    price_alert_engine.md_quote_rows = quotes
    original = server.app.router.lifespan_context

    async def reschedule(scheduler):
        while not (directory / "arm-alert").exists():
            await asyncio.sleep(0.05)
        target = datetime.now(timezone.utc) + timedelta(seconds=2)
        scheduler.reschedule_job("price_alert_scan", trigger="interval", seconds=2, start_date=target)

    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            scheduler = server.price_alert_scheduler.scheduler
            scheduler.pause_job("price_alert_scan")

            def executed(event):
                if event.job_id == "price_alert_scan":
                    with (directory / "scan-times").open("a") as log:
                        log.write(f"{time.time()}\n")

            scheduler.add_listener(executed, EVENT_JOB_EXECUTED)
            timing = asyncio.create_task(reschedule(scheduler))
            try:
                yield
            finally:
                timing.cancel()
                with suppress(asyncio.CancelledError):
                    await timing

    server.app.router.lifespan_context = lifespan
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        print(f"M0_LISTENER={listener.getsockname()[1]}", flush=True)
        config = uvicorn.Config(server.app, ssl_certfile=str(cert), ssl_keyfile=str(key), access_log=False)
        runtime = uvicorn.Server(config)

        def shutdown():
            if sys.stdin.readline().strip() == "stop":
                runtime.should_exit = True

        threading.Thread(target=shutdown, daemon=True).start()
        runtime.run(sockets=[listener])


def wait_for(operation, *, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = operation()
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError("Timed out waiting for the scheduled alert evidence.")


@contextmanager
def launch(command, log: Path, env: dict, *, protocol: str, ready, controlled=False):
    with log.open("wb") as output:
        process = subprocess.Popen(command, env=env, cwd=log.parent, stdin=subprocess.PIPE,
                                   stdout=output, stderr=subprocess.STDOUT)
        announced = False
        try:
            def endpoint():
                nonlocal announced
                if process.poll() is not None:
                    raise RuntimeError(f"Process exited before readiness. See {log}")
                marker = re.search(r"^M0_LISTENER=(\d+)$", log.read_text(errors="replace"), re.MULTILINE)
                if marker:
                    announced = True
                    base = f"{protocol}://127.0.0.1:{marker[1]}"
                    try:
                        ready(base)
                    except (URLError, TimeoutError, ConnectionError):
                        return None
                    return base
                return None

            yield wait_for(endpoint), process
        finally:
            stop_gateway(process, controlled and announced)
    if process.returncode != 0:
        raise RuntimeError(f"Process did not exit cleanly: {log}")


def exercise(directory: Path, tls: Path, static: Path | None, backend: list[str]) -> dict:
    ca = make_ca(tls, "/usr/bin/openssl")
    import ssl

    network = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(ca))))
    capability = secrets.token_hex(32)
    credentials = {"username": "Desktop QA price alert", "password": secrets.token_urlsafe(24)}
    environment = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(directory),
        "DATA_DIR": str(directory / "remote-data"), "APP_VERSION": VERSION,
        "SSL_CERT_FILE": str(ca),
        "PYTHONPATH": os.pathsep.join([str(REPO), *(str(path) for path in REPO.glob("packages/*/src"))]),
    }

    def request(base, path, body=None, token=None, *, method=None):
        headers = {}
        if base.startswith("http:"):
            headers["X-PanWatch-Desktop-Session"] = capability
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode() if body is not None else None
        with network.open(Request(base + path, headers=headers, data=payload, method=method), timeout=4) as response:
            return response.read()

    def api(base, path, body=None, token=None):
        parsed = json.loads(request(base, path, body, token))
        assert parsed["success"], (path, parsed["code"])
        return parsed["data"]

    remote_args = [sys.executable, str(Path(__file__).resolve()), "--work-dir", str(directory),
                   "--serve-cert", str(tls / "server.pem"), "--serve-key", str(tls / "server.key")]
    with launch(remote_args, directory / "remote.log", environment, protocol="https", controlled=True,
                ready=lambda base: api(base, "/api/health")) as (remote, upstream):
        api(remote, "/api/auth/setup", credentials)
        gateway_data = directory / "desktop-must-not-create-data"
        gateway_env = {**environment, "PANWATCH_DESKTOP_RUNTIME": "1", "PANWATCH_DESKTOP_SESSION": capability}
        gateway_args = [*backend, "--remote-origin", remote, "--data-dir", str(gateway_data),
                        "--controlled-shutdown"]
        if static:
            gateway_args.extend(["--static-dir", str(static)])

        def gateway(log):
            return launch(gateway_args, directory / log, gateway_env, protocol="http", controlled=True,
                          ready=lambda base: request(base, "/_desktop/health"))

        with gateway("desktop-before.log") as (base, desktop):
            bundle = request(base, "/")
            token = api(base, "/api/auth/login", credentials)["token"]
            stock = api(base, "/api/stocks", {"symbol": STOCK, "name": "Synthetic D14", "market": "CN"}, token)
            rule = api(base, "/api/price-alerts", {
                "stock_id": stock["id"], "name": RULE, "market_hours_mode": "always",
                "repeat_mode": "once", "condition_group": {"items": [{"type": "price", "op": ">=", "value": 40}]},
            }, token)
            assert not api(base, "/api/price-alerts/hits/today", token=token)

        closed = time.time()
        assert desktop.poll() == 0 and upstream.poll() is None
        assert not (directory / "scan-times").exists()
        (directory / "arm-alert").touch()
        scan_file = directory / "scan-times"

        def three_scans():
            lines = scan_file.read_text().splitlines() if scan_file.exists() else []
            return [float(line) for line in lines] if len(lines) >= 3 else None

        observed_scans = wait_for(three_scans, seconds=20)
        assert min(observed_scans) > closed
        with gateway("desktop-reopened.log") as (base, reopened):
            assert request(base, "/") == bundle and reopened.pid != desktop.pid
            hits = api(base, "/api/price-alerts/hits/today", token=token)
            assert len(hits) == 1 and hits[0]["rule_id"] == rule["id"]
            records = api(base, "/api/notifications?source=market", token=token)["items"]
            matches = [record for record in records if record["event_type"] == "price_alert_hit"]
            assert len(matches) == 1
            notice = matches[0]
            native_path = "/_desktop/notifications"
            assert not json.loads(request(base, native_path))["active"]
            assert request(base, f"{native_path}/session", token=token, method="POST") == b""
            notification = json.loads(request(base, f"{native_path}?after=0"))
            assert notification["active"] and notification["observedId"] == notice["id"]
            assert notification["items"] == [{"id": notice["id"], "title": RULE}]
            assert json.loads(request(base, f"{native_path}?after={notice['id']}"))["items"] == []
            assert request(base, f"{native_path}/session", method="DELETE") == b""
            assert not json.loads(request(base, native_path))["active"]
            target = api(base, f"/api/notifications/{notice['id']}/target", token=token)
            assert target["kind"] == "price_alert_hit" and target["rule_id"] == rule["id"]
            assert api(base, "/api/notifications/read", {"ids": [notice["id"]]}, token)["updated"] == 1
            assert not any(rec["id"] == notice["id"] for rec in api(
                base, "/api/notifications?source=market&view=unread", token=token)["items"])
            assert api(base, "/api/notifications/archive", {"ids": [notice["id"]]}, token)["updated"] == 1
            assert any(rec["id"] == notice["id"] for rec in api(
                base, "/api/notifications?source=market&view=archived", token=token)["items"])
        assert not gateway_data.exists()
        return {
            "scope": "production scheduler, synthetic quote and trading day, verified loopback TLS",
            "desktop_gateway_exited_before_job": True, "scheduled_scans_observed": len(observed_scans),
            "remote_rule_id": rule["id"], "remote_hit_count": 1, "notification_id": notice["id"],
            "notification_target_and_read_archive": True, "local_business_database_absent": True,
            "authenticated_native_poll_has_same_notification": True,
            "bundled_ui_sha256": hashlib.sha256(bundle).hexdigest(), "result": "PASS",
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--static-dir", type=Path, help="Built frontend for a source runtime.")
    parser.add_argument("--serve-cert", type=Path)
    parser.add_argument("--serve-key", type=Path)
    parser.add_argument("--command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    directory = options.work_dir.resolve()
    if options.serve_cert:
        run_remote(directory, options.serve_cert, options.serve_key)
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    backend = options.command or [sys.executable, str(REPO / "desktop/m0/backend.py")]
    if not options.command and options.static_dir is None:
        parser.error("--static-dir is required when running the source backend")
    with tempfile.TemporaryDirectory(prefix="tls-", dir=directory) as tls:
        evidence = exercise(directory, Path(tls), options.static_dir.resolve() if options.static_dir else None, backend)
    (directory / "scheduled-price-alert.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
