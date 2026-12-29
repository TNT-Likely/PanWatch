#!/usr/bin/env python3
"""Export one real account's holdings for a local PanWatch import."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import ipaddress
import json
import logging
import os
import re
import sys
import tempfile
import threading
import warnings
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID


class ExportError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def ghostfolio_url(url: str) -> str:
    if any(ord(char) < 33 for char in url) or "\\" in url:
        raise ExportError("Enter a Ghostfolio base URL without spaces or control characters.")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError as exc:
        raise ExportError("Enter a valid Ghostfolio base URL and port.") from exc
    if (not host or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or parts.scheme not in {"https", "http"}):
        raise ExportError("Enter a Ghostfolio base URL without embedded credentials, a query or a fragment.")
    if parts.scheme == "http" and host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ExportError("Use HTTPS for Ghostfolio or a local loopback HTTP address.")
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443}[parts.scheme]:
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


def ghostfolio_json(base: str, endpoint: str, *, token: str = "", body=None) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(base + "/api/v1/" + endpoint, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15) as response:
            limit = 32 * 1024 * 1024
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ExportError("The Ghostfolio response is too large for a one-account export.")
        result = json.loads(raw, parse_float=Decimal)
    except HTTPError as exc:
        exc.close()
        raise ExportError(f"Ghostfolio returned HTTP {exc.code}. Check the base URL and permission to read account values.") from None
    except (URLError, ValueError, OSError):
        raise ExportError("Could not read Ghostfolio. Check the URL, connection, certificate and JSON API response.") from None
    if not isinstance(result, dict):
        raise ExportError("Ghostfolio returned an unexpected response format.")
    return result


def records(value, description: str) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ExportError(f"Unexpected {description} format.")
    return value


def account_choice(labels: list[str]) -> int:
    if not labels:
        raise ExportError("No eligible account is available to export.")
    for index, label in enumerate(labels, 1):
        print(f"{index}. {label}", file=sys.stderr)
    choice = input("Choose an account number: ").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,5}", choice) or int(choice) > len(labels):
        raise ExportError("Choose a listed account number.")
    return int(choice) - 1


def text_label(value, default="") -> str:
    if not isinstance(value, str):
        return default
    return "".join(char for char in value if char.isprintable()).strip()[:120] or default


def number(value) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if result.is_finite() and (result.is_zero() or -24 <= result.adjusted() <= 20):
        return result
    return None


def iso_time(value):
    try:
        time = datetime.fromisoformat(value)
        if time.tzinfo is not None:
            return time.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    return None


def native_cost(activities: list[dict], currency: str, expected: Decimal, captured_at: datetime) -> str | None:
    trades = []
    for activity in activities:
        kind = activity.get("type")
        if kind in {"DIVIDEND", "FEE", "INTEREST"}:
            continue
        quantity, price = number(activity.get("quantity")), number(activity.get("unitPrice"))
        time = iso_time(activity.get("date"))
        if (kind not in {"BUY", "SELL"} or activity.get("currency") != currency
                or quantity is None or quantity <= 0 or price is None or price < 0
                or time is None or time > captured_at):
            return None
        trades.append((time, kind, quantity, price))

    quantity = average = Decimal(0)
    daily_sides = {}
    for time, kind, shares, price in sorted(trades):
        day = time.date()
        if daily_sides.setdefault(day, kind) != kind:
            return None
        if kind == "BUY":
            average = (quantity * average + shares * price) / (quantity + shares)
            quantity += shares
        else:
            quantity -= shares
            if quantity < 0:
                return None
    return format(average, "f") if quantity == expected and quantity > 0 else None


def ghostfolio_positions(details: dict, export: dict, account: str, captured_at: datetime) -> list[dict]:
    account_index = details.get("accounts")
    # Ghostfolio sets hasError for null optional holding fields as well as data errors.
    # Validate the account boundary and check the quantity and cost for every row.
    if (type(details.get("hasError")) is not bool or not isinstance(account_index, dict)
            or account not in account_index or set(account_index) - {account, "UNKNOWN"}):
        raise ExportError("Ghostfolio could not verify the scope of the selected account.")
    activities = records(export.get("activities"), "Ghostfolio activities")
    history: dict[tuple[str, str], list[dict]] = {}
    seen = set()
    for activity in activities:
        key = (activity.get("dataSource"), activity.get("symbol"))
        activity_id = activity.get("id")
        if (activity.get("accountId") != account or not all(isinstance(item, str) and item for item in key)
                or not isinstance(activity_id, str) or not activity_id or activity_id in seen):
            raise ExportError("Ghostfolio returned duplicate or out-of-account activity data.")
        seen.add(activity_id)
        if "0c077abd-eca2-4cbb-818c-6cefbf2d169a" not in (activity.get("tags") or []):
            history.setdefault(key, []).append(activity)

    positions = []
    for holding in records(details.get("holdings"), "Ghostfolio holdings"):
        profile = holding.get("assetProfile")
        if not isinstance(profile, dict):
            raise ExportError("Ghostfolio returned a holding without an asset profile.")
        if profile.get("assetSubClass") == "CASH":
            continue
        symbol, currency = profile.get("symbol"), profile.get("currency")
        quantity = number(holding.get("quantity"))
        if not isinstance(symbol, str) or not symbol or quantity is None or not isinstance(currency, str):
            raise ExportError("Ghostfolio omitted position values. Verify that this account permits viewing amounts.")
        if quantity == 0:
            continue
        kind = profile.get("assetSubClass")
        asset_type = "etf" if kind == "ETF" else "stock" if kind == "STOCK" else "unsupported"
        price = None
        if asset_type != "unsupported" and quantity > 0 and holding.get("valueInBaseCurrency") is not None:
            price = native_cost(history.get((profile.get("dataSource"), symbol), []), currency, quantity, captured_at)
        market = {"HK": "HK", "SS": "CN", "SZ": "CN"}.get(symbol.upper().rpartition(".")[2])
        positions.append({"symbol": symbol, "market": market, "name": text_label(profile.get("name"), symbol),
                          "asset_type": asset_type, "currency": currency, "quantity": format(quantity, "f"),
                          **({"cost_price": price} if price is not None else {})})
    return positions


def capture_ghostfolio(args):
    base = ghostfolio_url(args.url)
    name = "Bearer token" if args.bearer else "Security Token"
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass(f"Ghostfolio {name}: ").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ExportError("Enter a valid Ghostfolio token in the hidden prompt.")
    if not args.bearer:
        token = ghostfolio_json(base, "auth/anonymous", body={"accessToken": token}).get("authToken")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
            raise ExportError("Ghostfolio did not return an authenticated session.")
    accounts = records(ghostfolio_json(base, "accounts", token=token).get("accounts"), "Ghostfolio accounts")
    selected = accounts[account_choice([text_label(row.get("name"), "Account") for row in accounts])]
    try:
        account = str(UUID(selected["id"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ExportError("Ghostfolio returned an invalid account identifier.") from None
    query = urlencode({"accounts": account})
    details = ghostfolio_json(base, "portfolio/details?" + query + "&range=max", token=token)
    export = ghostfolio_json(base, "export?" + query, token=token)
    version = export.get("meta")
    version = version.get("version") if isinstance(version, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9.+-]{0,39}", version):
        raise ExportError("Ghostfolio did not report a recognizable export version.")
    captured_at = datetime.now(timezone.utc)
    positions = ghostfolio_positions(details, export, account, captured_at)
    return snapshot("ghostfolio", version, f"{base}\n{account}", positions, captured_at)


@contextmanager
def quiet_futu():
    # Some SDK versions retry initialization indefinitely when OpenD is unavailable.
    stderr = sys.stderr

    def timeout():
        print("Timed out reading OpenD. Check the local port and OpenD login.", file=stderr, flush=True)
        os._exit(2)

    timer = threading.Timer(28, timeout)
    timer.daemon = True
    original_logging = logging.root.manager.disable
    timer.start()
    try:
        logging.disable(logging.CRITICAL)
        with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            yield
    finally:
        timer.cancel()
        logging.disable(original_logging)


def futu_rows(response, sdk, resource: str) -> list[dict]:
    result, table = response
    if result != sdk.RET_OK or not hasattr(table, "to_dict"):
        raise ExportError(f"Could not read OpenD {resource}. Check login, the SDK version and account permissions, then retry.")
    return records(table.to_dict("records"), f"OpenD {resource}")


def futu_positions(rows: list[dict], account_id: int) -> list[dict]:
    positions = []
    for row in rows:
        code = row.get("code")
        quantity = number(row.get("qty"))
        if not isinstance(code, str) or "." not in code or quantity is None or row.get("acc_id", account_id) != account_id:
            raise ExportError("OpenD returned an invalid or out-of-account holding.")
        if quantity == 0:
            continue
        prefix, symbol = code.split(".", 1)
        market = {"SH": "CN", "SZ": "CN", "HK": "HK", "US": "US"}.get(prefix)
        expected_currency = {"CN": "CNY", "HK": "HKD", "US": "USD"}.get(market)
        currency = row.get("currency") if isinstance(row.get("currency"), str) else ""
        supported = (market and row.get("position_side") == "LONG" and quantity > 0
                     and re.fullmatch(r"[A-Z0-9.-]{1,8}", symbol))
        price = number(row.get("average_cost"))
        position = {"symbol": symbol, "market": market, "currency": currency, "quantity": format(quantity, "f"),
                    "name": text_label(row.get("stock_name"), symbol)}
        if not supported:
            position["asset_type"] = "unsupported"
        elif currency == expected_currency and row.get("cost_price_valid") is True and price is not None and price >= 0:
            position["cost_price"] = format(price, "f")
        positions.append(position)
    return positions


def capture_futu(args):
    with quiet_futu():
        try:
            import futu
        except (ImportError, SystemExit):
            raise ExportError("Install a compatible Futu SDK first with python3 -m pip install futu-api.") from None
        context = futu.OpenSecTradeContext(host="127.0.0.1", port=args.port, filter_trdmarket=futu.TrdMarket.NONE,
                                           security_firm=futu.SecurityFirm.FUTUSECURITIES)
    try:
        with quiet_futu():
            accounts = futu_rows(context.get_acc_list(), futu, "accounts")
        accounts = [row for row in accounts if row.get("trd_env") == "REAL" and row.get("acc_status") == "ACTIVE"
                    and row.get("security_firm") == "FUTUSECURITIES" and row.get("acc_type") in {"CASH", "MARGIN"}]
        labels = [f"{row['acc_type']} · account ending {str(row.get('card_num', ''))[-4:]}" for row in accounts]
        account = accounts[account_choice(labels)]
        account_id = account.get("acc_id")
        if type(account_id) is not int or account_id <= 0:
            raise ExportError("OpenD returned an invalid account identifier.")
        with quiet_futu():
            rows = futu_rows(context.position_list_query(trd_env=futu.TrdEnv.REAL, acc_id=account_id, refresh_cache=True),
                             futu, "positions")
        return snapshot("futu", f"futu-api/{futu.__version__}", f"FUTUSECURITIES/{account_id}", futu_positions(rows, account_id))
    finally:
        with quiet_futu():
            context.close()


def snapshot(source: str, version: str, account: str, positions: list[dict], captured_at: datetime | None = None) -> dict:
    return {"schema_version": 1, "source": source, "source_version": version,
            "account_key": hashlib.sha256(f"PanWatch/{source}/{account}".encode()).hexdigest(),
            "captured_at": (captured_at or datetime.now(timezone.utc)).isoformat(), "positions": positions}


def write_snapshot(path: Path, payload: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temporary:
        staging = Path(temporary.name)
        try:
            json.dump(payload, temporary, ensure_ascii=False, indent=2, allow_nan=False)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            os.link(staging, path)
        finally:
            staging.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_subparsers(dest="source", required=True)
    ghostfolio = sources.add_parser("ghostfolio", help="Read one Ghostfolio account over its JSON API")
    ghostfolio.add_argument("--url", required=True, help="Ghostfolio base URL, such as http://127.0.0.1:3333")
    ghostfolio.add_argument("--bearer", action="store_true", help="Prompt for an existing Bearer token instead of a Security Token")
    futu = sources.add_parser("futu", help="Read one real Futu securities account through local OpenD")
    futu.add_argument("--port", default=11111, type=int, choices=range(1, 65536), metavar="PORT")
    for source in (ghostfolio, futu):
        source.add_argument("--output", required=True, type=Path, help="A new output file on this device")
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise ExportError("Choose a new output path to preserve the existing file.")
        payload = capture_ghostfolio(args) if args.source == "ghostfolio" else capture_futu(args)
        write_snapshot(args.output, payload)
    except ExportError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt, OSError, ValueError, TypeError):
        print("The export did not complete. Use an interactive terminal and check the local output path and service.", file=sys.stderr)
        return 2
    print(f"Saved a private snapshot with {len(payload['positions'])} position rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
