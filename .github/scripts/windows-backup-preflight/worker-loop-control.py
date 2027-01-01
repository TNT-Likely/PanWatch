"""Compare Uvicorn loop modes on Windows without the frozen business app."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from http.client import HTTPException
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time

from fastapi import FastAPI
from starlette.responses import FileResponse
import uvicorn


def serve(loop, file):
    @asynccontextmanager
    async def lifespan(_):
        print(f"CONTROL_LOOP={type(asyncio.get_running_loop()).__name__}", flush=True)
        yield

    app = FastAPI(lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/sync")
    def sync():
        return {"status": "ok"}

    @app.get("/")
    async def root():
        return FileResponse(file)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, loop=loop, timeout_graceful_shutdown=4, proxy_headers=False))

        def stop():
            if sys.stdin.readline().strip() == "stop":
                server.should_exit = True

        threading.Thread(target=stop, daemon=True).start()
        print(f"M0_LISTENER={listener.getsockname()[1]}", flush=True)
        server.run(sockets=[listener])
        return 0 if server.started else 1


def run_probe(http, directory, name, loop, first, file):
    destination = directory / f"{name}-{first}.log"
    command = [sys.executable, str(Path(__file__).resolve()), "--serve", loop, "--asset", str(file)]
    report = {"label": name, "first_non_async": first, "http": {}}
    with destination.open("wb") as output:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT) as process:
            try:
                deadline = time.monotonic() + 12
                port = None
                while time.monotonic() < deadline and process.poll() is None:
                    match = http.LISTENER.search(destination.read_bytes())
                    if match:
                        port = int(match[1])
                        try:
                            if http.request(port, "GET", "/health", timeout=0.8)[0] == 200:
                                break
                        except (OSError, HTTPException):
                            pass
                    time.sleep(0.05)
                else:
                    report["startup"] = "FAIL"
                    report["result"] = "FAIL"
                    return report

                report["startup"] = "PASS"
                routes = [("first_non_async", "/sync" if first == "sync" else "/"),
                          ("health_after_first", "/health"),
                          ("second_non_async", "/" if first == "sync" else "/sync")]
                for key, route in routes:
                    response = http.each_http(report["http"], key, 200,
                                              lambda: http.request(port, "GET", route, timeout=4))
                    if route == "/" and response and response[1] != file.read_bytes():
                        report["http"][key]["result"] = "FAIL"
            finally:
                try:
                    process.communicate(b"stop\n", timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=5)
                report["exit_code"] = process.returncode
    loop_match = re.search(rb"(?m)^CONTROL_LOOP=(\w+)\r?$", destination.read_bytes())
    report["event_loop"] = loop_match[1].decode("ascii") if loop_match else None
    report["result"] = ("PASS" if report["exit_code"] == 0 and loop_match
                        and all(item["result"] == "PASS" for item in report["http"].values()) else "FAIL")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve")
    parser.add_argument("--asset", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if args.serve:
        return serve(args.serve, args.asset)

    spec = importlib.util.spec_from_file_location("worker_http", Path(__file__).with_name("worker-http.py"))
    http = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(http)
    args.work.mkdir(parents=True)
    file = args.work / "index.html"
    file.write_text("<html><title>PanWatch loop control</title></html>", encoding="ascii")
    report = {"versions": {name: importlib.metadata.version(name) for name in
                          ("anyio", "fastapi", "h11", "starlette", "uvicorn")}, "cases": []}
    for run in range(3):
        for label, loop in (("default", "auto"), ("selector", "asyncio:SelectorEventLoop")):
            for first in ("sync", "file"):
                report["cases"].append(run_probe(http, args.work, f"{label}-{run + 1}", loop, first, file))
                args.receipt.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
