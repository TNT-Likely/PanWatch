"""Run and arm the real synthetic D14 price scheduler for the D07 Windows guest."""
import argparse
import json
import os
import ssl
import sys
from pathlib import Path
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener


def serve(source, work, version, request_receipt):
    runtime = work / "run"
    runtime.mkdir(mode=0o700)
    home = runtime / "fixture-home"
    home.mkdir(mode=0o700)
    path = os.environ.get("PATH", os.defpath)
    os.environ.clear()
    os.environ.update({
        "PATH": path, "HOME": str(home), "XDG_CACHE_HOME": str(home / "cache"),
        "DATA_DIR": str(runtime / "upstream-data"), "APP_VERSION": version,
        "PLAYWRIGHT_SKIP_BROWSER_INSTALL": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    sys.dont_write_bytecode = True
    os.chdir(runtime)
    sys.path[:0] = [str(source), str(source / "desktop/m0"),
                   *(str(path) for path in sorted((source / "packages").glob("*/src")))]
    from m0_http import offline_socket_guard

    sys.addaudithook(offline_socket_guard)
    import server
    from test_desktop_scheduled_alert import run_remote

    server.app.add_middleware(request_receipt, output=work / "requests.jsonl")
    run_remote(runtime, work / "server.pem", work / "tls-private/leaf.key")


def arm(port, work, media, receipt):
    credentials = json.loads((media / "d07-credentials.json").read_text())
    manifest = json.loads((media / "candidate.json").read_text())
    title = "PanWatch QA D07 " + manifest["run"][:8]
    context = ssl.create_default_context(cafile=str(work / "qa-ca.pem"))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
    origin = f"https://127.0.0.1:{port}"

    def api(path, *, body=None, token=None):
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        with opener.open(Request(origin + path, data=data, headers=headers), timeout=10) as response:
            result = json.load(response)
        if not result["success"]:
            raise RuntimeError("Synthetic fixture API did not succeed")
        return result["data"]

    login = api("/api/auth/login", body=credentials)
    token = login["token"]
    summary = api("/api/notifications/summary", token=token)
    if summary["observed_id"] != 0 or summary["unread_count"] != 0:
        raise RuntimeError("The fresh D07 inbox must start empty")
    stock = api("/api/stocks", token=token, body={"symbol": "600987", "market": "CN", "name": title})
    rule = api("/api/price-alerts", token=token, body={
        "name": title, "stock_id": stock["id"], "market_hours_mode": "always", "repeat_mode": "once",
        "condition_group": {"items": [{"type": "price", "op": ">=", "value": 40}]},
    })
    receipt.write_text(json.dumps({"title": title, "rule_id": rule["id"], "baseline": 0}) + "\n")
    (work / "run/arm-alert").touch(exist_ok=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    for name in ("work", "media", "receipt"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    arm(args.port, args.work, args.media, args.receipt)
