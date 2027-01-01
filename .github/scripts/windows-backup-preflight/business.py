"""Exercise offline portfolio imports, paper settlement and PDF on an installed worker."""

import argparse
from contextlib import closing, contextmanager
from decimal import Decimal
import hashlib
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
from urllib.parse import unquote

from pypdf import PdfReader


HERE = Path(__file__).resolve().parent
CSV = ("symbol,market,name,quantity,cost_price,account,trading_style\n"
       "600987,CN,Synthetic,100,12.25,CSV QA,long\n")
FILES = {
    "tradingview": "###QA,NASDAQ:ADBE,HKEX:6881,SSE:600887",
    "ibkr": ("ClientAccountID,AssetClass,CurrencyPrimary,Symbol,Conid,Quantity,CostBasisPrice,Side,"
             "ReportDate,LevelOfDetail,ListingExchange\n"
             "U90234,STK,USD,AAPL,101,0.12345678,121.545,Long,20261224,Summary,NASDAQ\n"
             "U90235,STK,HKD,700,202,2.5,350.25,Long,20261224,Summary,SEHK\n"),
}
for source in ("ghostfolio", "futu"):
    FILES[source] = json.dumps({
        "schema_version": 1, "source": source, "source_version": "fixture.1",
        "captured_at": "2026-12-24T12:00:00Z", "account_key": f"qa-{source}",
        "positions": [{"symbol": "SPY", "market": "US", "asset_type": "etf", "currency": "USD",
                       "quantity": "0.12345678", "cost_price": "501.23"}],
    })
COUNTS = {"tradingview": (3, 0), "ibkr": (0, 2), "ghostfolio": (0, 1), "futu": (0, 1)}
HOLDINGS = sorted([("CN", "600987", "100", "12.25"), ("HK", "00700", "2.5", "350.25"),
                   ("US", "AAPL", "0.12345678", "121.545"),
                   ("US", "SPY", "0.12345678", "501.23"), ("US", "SPY", "0.12345678", "501.23")])
PDF_PATH = "/api/agents/tradingagents/analysis/pdf?stock_symbol=601238&analysis_date=2026-06-20&market=CN"
ANALYST_TEXT = "技术面分析正文"
DEBATE_TEXT = "多头观点正文"
CATALOG = (("US", "ADBE", "stock"), ("HK", "06881", "stock"), ("CN", "600887", "stock"),
           ("US", "AAPL", "stock"), ("HK", "00700", "stock"), ("US", "SPY", "etf"))


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def decimal(value):
    return format(Decimal(str(value)).normalize(), "f")


def portfolio(client):
    positions = client.api("GET", "/api/positions")
    stocks = {row["id"]: row for row in client.api("GET", "/api/stocks")}
    rows = sorted((stocks[record["stock_id"]]["market"], record["stock_symbol"],
                   decimal(record["quantity"]), decimal(record["cost_price"])) for record in positions)
    return rows, {(value["market"], value["symbol"]) for value in stocks.values()}


def seed_catalog(http, data):
    http.seed_fresh_catalog(data)
    file = data / "stock_list_cache.json"
    catalogue = json.loads(file.read_text(encoding="utf-8"))
    catalogue["stocks"] = [{"market": market, "symbol": symbol, "name": f"Synthetic {symbol}", "asset_type": kind}
                           for market, symbol, kind in CATALOG]
    file.write_text(json.dumps(catalogue), encoding="utf-8")


def imports(client, root):
    csv_path = root / "合成 持仓.csv"
    csv_path.write_text(CSV, encoding="utf-8")
    for source, contents in FILES.items():
        (root / f"导入 {source}.txt").write_text(contents, encoding="utf-8")
    before, watch_before = portfolio(client)
    preview = client.api("POST", "/api/positions/import/parse-csv", {"csv_text": csv_path.read_text(encoding="utf-8")})
    require(preview["dry_run"] and preview["summary"]["to_create"] == 1 and preview["summary"]["error_count"] == 0,
            "CSV preview did not propose exactly one holding")
    require(portfolio(client) == (before, watch_before), "CSV preview wrote portfolio state")
    applied = client.api("POST", "/api/positions/import/apply", {"positions": preview["items"]})
    require(applied["created"] == 1 and applied["updated"] == 0, "CSV apply did not create exactly one holding")
    counts = {}
    for source, expected in COUNTS.items():
        before = portfolio(client)
        preview = client.api("POST", "/api/source-imports/preview", {
            "source": source, "text": (root / f"导入 {source}.txt").read_text(encoding="utf-8"),
        })
        require(portfolio(client) == before, f"{source} preview wrote portfolio state")
        body = {"preview_id": preview["preview_id"]}
        applied = client.api("POST", "/api/source-imports/apply", body)
        require((applied["watch_added"], applied["created"]) == expected, f"{source} apply counts differ")
        snapshot = portfolio(client)
        require(client.api("POST", "/api/source-imports/apply", body) == applied and portfolio(client) == snapshot,
                f"{source} retry duplicated data")
        counts[source] = {"watch_added": expected[0], "positions_created": expected[1]}
    observed, watch = portfolio(client)
    require(observed == HOLDINGS, "Imported market, quantity or cost differs")
    require({("CN", "600887"), ("HK", "06881"), ("US", "ADBE")} <= watch, "TradingView watchlist rows missing")
    return {"formats": {"csv": {"positions_created": 1}, **counts}, "unapplied_previews_keep_portfolio": True,
            "same_preview_apply_is_idempotent": True, "holdings": observed}


def paper_account(client):
    client.api("GET", "/api/paper-trading/account")
    account = client.api("POST", "/api/paper-trading/account/settings", {"initial_capital": 10000})
    client.api("POST", "/api/paper-trading/account/toggle", {"enabled": False})
    return {"initial_capital": account["initial_capital"], "scheduled_open_disabled_for_fixture": True}


def seed_database(data):
    """Add a clearly synthetic historical report, position, trade and due settlement."""
    content = json.dumps({
        "suggestion": {"action_label": "持有", "confidence": 5.0},
        "final_decision": "经理决策正文",
        "analyst_reports": {"market": ANALYST_TEXT, "fundamentals": "基本面正文"},
        "debate_history": {"history": DEBATE_TEXT, "judge_decision": "研究主管裁决"},
        "risk_debate": {"history": "激进 保守", "judge_decision": "风控裁决"},
    }, ensure_ascii=False)
    with closing(sqlite3.connect(data / "panwatch.db")) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO app_settings(key,value) VALUES('ui_language','zh-CN') "
                   "ON CONFLICT(key) DO UPDATE SET value='zh-CN'")
        db.execute("INSERT INTO analysis_history(agent_name,stock_symbol,stock_market,analysis_date,title,content,raw_data) "
                   "VALUES('tradingagents','601238','CN','2026-06-20',?,?,?)",
                   ("【深度】广汽集团(601238):持有", "精简摘要", content))
        db.execute("INSERT INTO paper_trading_positions(stock_symbol,stock_market,stock_name,quantity,entry_price,"
                   "unrealized_pnl,status,opened_at) VALUES('PWOPEN','CN','合成持仓',100,10,0,'open','2026-10-09')")
        trade_id = db.execute("INSERT INTO paper_trading_trades(stock_symbol,stock_market,stock_name,quantity,"
                              "entry_price,exit_price,pnl,pnl_pct,exit_reason,opened_at,closed_at) "
                              "VALUES('PWCLOSE','US','合成历史',10,25,28,30,12,'manual','2026-10-08','2026-10-09')").lastrowid
        db.execute("INSERT INTO paper_trading_settlements(trade_id,stock_market,amount,remaining_amount,traded_at,"
                   "settlement_date,status) VALUES(?,'US',280,280,'2026-10-09','2026-10-13','pending')", (trade_id,))
    return trade_id


def paper_settlement(client, trade_id):
    settled = client.api("POST", "/api/paper-trading/scan")
    repeated = client.api("POST", "/api/paper-trading/scan")
    require(settled["status"] == "disabled" and settled["settled"] == 1 and repeated["settled"] == 0,
            "Paper settlement did not persist exactly once")
    positions = client.api("GET", "/api/paper-trading/positions")
    matches = [record for record in positions if record["stock_symbol"] == "PWOPEN"]
    require(len(matches) == 1 and matches[0]["quantity"] == 100, "Paper position readback differs")
    trades = client.api("GET", "/api/paper-trading/trades")["items"]
    matches = [record for record in trades if record["id"] == trade_id]
    require(len(matches) == 1 and matches[0]["pnl"] == 30 and matches[0]["settlement_status"] == "settled",
            "Paper trade or settlement readback differs")
    account = client.api("GET", "/api/paper-trading/account")
    require(account["initial_capital"] == 10000, "Paper account settings did not survive restart")
    return {"position_quantity": 100, "trade_pnl": 30, "settled_once": True,
            "account_settings_after_restart": account["initial_capital"], "live_quotes": "NOT_RUN"}


def pdf_report(client, root):
    connection = HTTPConnection("127.0.0.1", client.port, timeout=60)
    try:
        connection.request("GET", PDF_PATH, headers={**client.headers(), "Connection": "close"})
        response = connection.getresponse()
        expected_name = "深度分析-601238-2026-06-20.pdf"
        require(response.status == 200 and response.getheader("Content-Type") == "application/pdf",
                "Authenticated PDF API did not return a PDF")
        require(expected_name in unquote(response.getheader("Content-Disposition", "")), "PDF filename differs")
        content = response.read(8 * 1024 * 1024 + 1)
    finally:
        connection.close()
    require(content.startswith(b"%PDF") and len(content) <= 8 * 1024 * 1024, "Invalid PDF output")
    (root / expected_name).write_bytes(content)
    document = PdfReader(io.BytesIO(content))
    text = "".join(char for page in document.pages for char in (page.extract_text() or "") if not char.isspace())
    require(all(match in text for match in (ANALYST_TEXT, DEBATE_TEXT)), "PDF omitted selectable detailed CJK text")
    return {"pdf_sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content), "pages": len(document.pages),
            "selectable_chinese_analyst_and_debate": True, "unicode_filename_matches": True}


class Client:
    def __init__(self, http, port, session):
        self.http, self.port, self.session = http, port, session
        self.token = None

    def headers(self):
        result = {self.http.SESSION_HEADER: self.session}
        if self.token:
            result["Authorization"] = f"Bearer {self.token}"
        return result

    def api(self, method, path, data=None):
        status, body, _, _ = self.http.request(self.port, method, path, self.headers(), data, timeout=20)
        require(status == 200, f"{method} {path} returned HTTP {status}")
        document = json.loads(body)
        require(document["success"] is True, f"{method} {path} failed")
        return document["data"]


@contextmanager
def worker(http, backend, data, root, label, receipt, offline):
    session = secrets.token_urlsafe(32)
    environment = {key: os.environ[key] for key in
                   ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TMP", "TEMP")
                   if key in os.environ}
    environment.update(PANWATCH_DESKTOP_RUNTIME="1", PANWATCH_DESKTOP_SESSION=session,
                       APP_VERSION=http.VERSION, PYTHONUTF8="1", HOME=str(root))
    command = [str(backend), "--data-dir", str(data), "--port", "0", "--controlled-shutdown"]
    if offline:
        command.append("--offline-fixture")
        environment["DYLD_FALLBACK_LIBRARY_PATH"] = str(backend.parent / "_internal/native")
    log = root / f"{label}.private.log"
    with log.open("wb") as output:
        process = subprocess.Popen(command, cwd=root, env=environment, stdin=subprocess.PIPE, stdout=output,
                                   stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and process.poll() is None:
                match = http.LISTENER.search(log.read_bytes())
                if match:
                    port = int(match[1])
                    try:
                        health, body, _, _ = http.request(port, "GET", http.HEALTH,
                                                          {http.SESSION_HEADER: session}, timeout=2)
                    except OSError:
                        time.sleep(0.1)
                        continue
                    require(health == 200 and json.loads(body)["serviceVersion"] == http.VERSION,
                            "Wrong installed desktop worker")
                    yield Client(http, port, session)
                    return
                time.sleep(0.1)
            raise AssertionError("Installed worker did not become ready")
        finally:
            forced = False
            try:
                process.communicate(b"stop\n", timeout=15)
            except subprocess.TimeoutExpired:
                forced = True
                process.kill()
                process.communicate(timeout=5)
            receipt.setdefault("exit_codes", {})[label] = process.returncode
            require(process.returncode == 0 and not forced, f"{label} worker did not stop cleanly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("work", "receipt"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--install", type=Path)
    parser.add_argument("--installed-metadata", type=Path)
    parser.add_argument("--published-metadata", type=Path)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--local-control-worker", type=Path)
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("worker_http", HERE / "worker-http.py")
    http = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(http)
    offline = args.local_control_worker is not None
    if offline:
        backend = args.local_control_worker.resolve()
        installed = None
    else:
        backend = (args.install / "backend/panwatch-m0.exe").resolve()
        installed = http.read_json(args.installed_metadata)
        provenance = http.read_json(args.provenance)
        require(installed == http.read_json(args.published_metadata)
                and installed["source_commit"] == http.SOURCE and installed["version"] == http.VERSION
                and installed["backend_sha256"] == http.sha(backend)
                and provenance["build_run_id"] == http.BUILD_RUN
                and provenance["artifacts"]["windows"]["id"] == 18390228127, "Unexpected RC9 installer provenance")
    root = args.work.resolve()
    root.mkdir(parents=True)
    data = root / "业务 数据"
    seed_catalog(http, data)
    receipt = {"role": "installed-rc9-business", "test_control_only": offline, "candidate": installed, "cases": {}}

    def record(name, fn):
        try:
            receipt["cases"][name] = {"result": "PASS", **fn()}
        except (AssertionError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            result = {"result": "FAIL", "exception": type(error).__name__}
            if isinstance(error, AssertionError):
                result["assertion"] = str(error)
            receipt["cases"][name] = result
        args.receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    step = "first_authenticated_start"
    credentials = {"username": "business-qa", "password": secrets.token_urlsafe(24)}
    try:
        with worker(http, backend, data, root, step, receipt, offline) as first:
            first.token = first.api("POST", "/api/auth/setup", credentials)["token"]
            record("D03_imports", lambda: imports(first, root))
            record("D05_account_settings", lambda: paper_account(first))
        step = "fixture_seed"
        trade_id = seed_database(data)
        step = "reopened_authenticated_start"
        with worker(http, backend, data, root, step, receipt, offline) as reopened:
            reopened.token = reopened.api("POST", "/api/auth/login", credentials)["token"]

            def verify_portfolio():
                holdings, watch = portfolio(reopened)
                require(holdings == HOLDINGS, "Holdings did not survive restart")
                require({("CN", "600887"), ("HK", "06881"), ("US", "ADBE")} <= watch,
                        "TradingView watchlist did not survive restart")
                return {"holdings_after_restart": holdings, "markets": ["CN", "HK", "US"],
                        "fractional_precision": 8, "live_quotes": "NOT_RUN"}

            record("D02_portfolio_restart", verify_portfolio)
            record("D05_paper_settlement", lambda: paper_settlement(reopened, trade_id))
            record("D08_pdf", lambda: pdf_report(reopened, root))
        with closing(sqlite3.connect(data / "panwatch.db")) as db:
            row = db.execute("SELECT status, settled_at FROM paper_trading_settlements WHERE trade_id=?", (trade_id,)).fetchone()
            require(row and row[0] == "settled" and row[1], "Paper settlement was not written to disk")
            receipt["paper_settlement_persisted"] = True
    except (AssertionError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        receipt["failed_stage"] = step
        receipt["exception"] = type(error).__name__
        if isinstance(error, AssertionError):
            receipt["assertion"] = str(error)
    receipt["result"] = ("PASS" if "failed_stage" not in receipt and len(receipt["cases"]) == 5
                         and all(case["result"] == "PASS" for case in receipt["cases"].values()) else "FAIL")
    args.receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if receipt["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
