"""Trigger one synthetic D07 condition through the production price alert engine."""
import argparse
import asyncio
import json
import os
import ssl
import sys
from datetime import datetime
from pathlib import Path
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


def trigger_production_rule(source, work, rule_id):
    runtime = work / "run"
    home = runtime / "fixture-home"
    database = runtime / "upstream-data/panwatch.db"
    if not database.is_file() or not home.is_dir():
        raise RuntimeError("D07 requires the isolated real HTTPS upstream")
    os.chdir(runtime)
    path = os.environ.get("PATH", os.defpath)
    os.environ.clear()
    os.environ.update({
        "PATH": path, "HOME": str(home), "XDG_CACHE_HOME": str(home / "cache"),
        "DATA_DIR": str(database.parent), "PLAYWRIGHT_SKIP_BROWSER_INSTALL": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(source), str(source / "desktop/m0"),
                   *(str(package) for package in sorted((source / "packages").glob("*/src")))]
    from m0_http import offline_socket_guard

    sys.addaudithook(offline_socket_guard)
    from src.modules.market import price_alert_engine
    from src.platform.scheduling import trading_calendar

    def quotes(symbols, market):
        if market != "CN" or "600987" not in symbols:
            return []
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        return [{"symbol": "600987", "market": "CN", "current_price": 42.0,
                 "source": "windows-d07-qa", "quote_date": day}]

    trading_calendar.is_trading_day = lambda *args, **kwargs: True
    price_alert_engine.md_quote_rows = quotes
    outcome = asyncio.run(price_alert_engine.ENGINE.scan_once(only_rule_id=rule_id))
    if outcome.get("triggered") != 1:
        raise RuntimeError("The synthetic D07 condition did not trigger exactly once")


def arm(port, work, media, receipt, source):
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
    trigger_production_rule(source, work, rule["id"])
    receipt.write_text(json.dumps({"title": title, "rule_id": rule["id"], "baseline": 0, "triggered": 1}) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    for name in ("work", "media", "receipt", "source"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    arm(args.port, args.work.resolve(), args.media.resolve(), args.receipt.resolve(), args.source.resolve())
