"""Parse external source files before any database or provider access."""

import csv
import io
import json
import re
from datetime import date, datetime, timezone
from itertools import islice


MAX_SOURCE_BYTES = 5 * 1024 * 1024
MAX_SOURCE_ROWS = 1000

_TV_MARKETS = {
    "SSE": "CN", "SZSE": "CN", "HKEX": "HK",
    "NASDAQ": "US", "NYSE": "US", "AMEX": "US", "NYSEARCA": "US",
}
_TV_INDICES = {("SSE", "000001"), ("SSE", "000300"), ("SZSE", "399001"), ("SZSE", "399006")}
_IBKR_MARKETS = {
    **_TV_MARKETS, "SEHK": "HK", "SEHKNTL": "CN", "SEHKSZSE": "CN",
    "SHSE": "CN", "SSEETF": "CN", "SZSEETF": "CN", "ARCA": "US", "ISLAND": "US",
}
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}")


class SourceFileError(ValueError):
    """The error message is a stable code for the import preview."""


def _display(value: str, limit: int = 120) -> str:
    return "".join(char for char in value[:limit] if char.isprintable()).strip()


def _tradingview(text: str):
    section = ""
    for line, chunk in enumerate(text.splitlines(), start=1):
        for column, entry in enumerate(chunk.split(","), start=1):
            entry = entry.strip()
            if not entry:
                continue
            if entry.startswith("###"):
                section = _display(entry[3:])
                continue
            venue, separator, symbol = entry.upper().partition(":")
            market = _TV_MARKETS.get(venue)
            reason = None
            if not separator or not _SYMBOL.fullmatch(symbol):
                reason = "invalid_symbol"
            elif (venue, symbol) in _TV_INDICES or venue in {"TVC", "INDEX", "CRYPTO", "FOREX"}:
                reason = "unsupported_instrument"
            elif market is None:
                reason = "unsupported_market"
            yield {
                "id": f"{line}:{column}", "source_line": line,
                "symbol": _display(symbol if separator else entry, 32),
                "market": market, "section": section, "reason": reason,
            }


_IBKR_COLUMNS = {
    "account": {"clientaccountid", "accountid", "accountnumber"},
    "as_of": {"reportdate"},
    "asset_class": {"assetclass", "assetcategory"},
    "symbol": {"symbol"},
    "currency": {"currencyprimary", "currency"},
    "quantity": {"quantity", "position"},
    "cost_price": {"costbasisprice"},
    "side": {"side"},
    "detail": {"levelofdetail"},
    "conid": {"conid"},
    "security_id": {"securityid"},
    "isin": {"isin"},
    "venue": {"listingexchange"},
    "sub_category": {"subcategory"},
    "name": {"description"},
    "model": {"model"},
}
_IBKR_REQUIRED = {"account", "as_of", "asset_class", "symbol", "currency", "quantity", "cost_price", "side", "detail"}


def _ibkr_header(columns: list[str]) -> dict[str, int]:
    normalized = [re.sub(r"[ _-]", "", column.strip().lower()) for column in columns]
    header = {}
    for field, candidates in _IBKR_COLUMNS.items():
        indexes = [index for index, name in enumerate(normalized) if name in candidates]
        if len(indexes) > 1:
            raise SourceFileError("ibkr_invalid_header")
        if indexes:
            header[field] = indexes[0]
    if not _IBKR_REQUIRED.issubset(header) or not {"conid", "security_id", "isin"}.intersection(header):
        raise SourceFileError("ibkr_invalid_header")
    return header


def _ibkr(text: str):
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    columns = next(reader, [])
    header = _ibkr_header(columns)
    statement_date = None
    identifiers = set()
    for values in reader:
        if not values or not any(value.strip() for value in values):
            continue
        if len(values) != len(columns):
            raise SourceFileError("ibkr_invalid_row")
        row = {field: values[index].strip() for field, index in header.items()}
        if row["detail"].upper() != "SUMMARY" or row.get("model", "").upper() not in {"", "N/A", "--"}:
            raise SourceFileError("ibkr_summary_required")
        raw_date = row["as_of"]
        if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_date):
            raise SourceFileError("ibkr_invalid_date")
        try:
            as_of = date.fromisoformat(raw_date).isoformat()
        except ValueError as exc:
            raise SourceFileError("ibkr_invalid_date") from exc
        if statement_date is not None and as_of != statement_date:
            raise SourceFileError("ibkr_mixed_dates")
        statement_date = as_of
        account = row["account"].upper()
        identity = row.get("conid") or row.get("security_id") or row.get("isin")
        if not re.fullmatch(r"[A-Z0-9]{3,32}", account) or not identity:
            raise SourceFileError("ibkr_identity_required")
        if (account, identity) in identifiers:
            raise SourceFileError("ibkr_duplicate_summary")
        identifiers.add((account, identity))
        yield _ibkr_position(row, account, as_of, reader.line_num)


def _ibkr_position(row: dict[str, str], account: str, as_of: str, line: int) -> dict:
    venue = row.get("venue", "").upper()
    symbol = row["symbol"].upper()
    asset_class = row["asset_class"].upper()
    sub_category = row.get("sub_category", "").upper()
    market = _IBKR_MARKETS.get(venue)
    reason = None
    if (asset_class not in {"STK", "STOCK", "STOCKS", "ETF"}
            or sub_category in {"ETN", "FUND", "WARRANT", "RIGHT"}
            or (venue, symbol) in _TV_INDICES):
        reason = "unsupported_instrument"
    elif row["side"].upper() != "LONG":
        reason = "unsupported_position_side"
    elif venue not in {"", "SMART", "N/A", "--"} and market is None:
        reason = "unsupported_market"
    elif not _SYMBOL.fullmatch(symbol):
        reason = "invalid_symbol"
    return {
        "id": str(line), "source_line": line, "account": account,
        "account_name": f"IBKR ••••{account[-4:]}", "as_of": as_of,
        "market": market, "symbol": _display(symbol, 32), "name": _display(row.get("name", "")),
        "asset_type": "etf" if "ETF" in {asset_class, sub_category} else None,
        "currency": row["currency"].upper(), "quantity": row["quantity"],
        "cost_price": row["cost_price"] or None, "reason": reason,
    }


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise SourceFileError("snapshot_schema_invalid")
    return obj


def _snapshot(source: str, text: str):
    try:
        document = json.loads(text, object_pairs_hook=_json_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise SourceFileError("snapshot_schema_invalid") from exc
    if isinstance(document, dict) and source == "ghostfolio" and "activities" in document:
        raise SourceFileError("ghostfolio_snapshot_required")
    if not isinstance(document, dict) or document.get("source") != source:
        raise SourceFileError("snapshot_source_invalid")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise SourceFileError("snapshot_version_unsupported")
    account = document.get("account_key")
    if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", account):
        raise SourceFileError("snapshot_account_invalid")
    source_version = document.get("source_version")
    positions = document.get("positions")
    if not isinstance(source_version, str) or not source_version.strip() or not isinstance(positions, list):
        raise SourceFileError("snapshot_schema_invalid")
    captured_at = document.get("captured_at")
    try:
        timestamp = datetime.fromisoformat(captured_at) if isinstance(captured_at, str) else None
        if timestamp is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp requires timezone")
        as_of = timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError) as exc:
        raise SourceFileError("snapshot_date_invalid") from exc
    for index, row in enumerate(positions, start=1):
        yield _snapshot_position(source, row, account, as_of, index)


def _snapshot_position(source: str, row: object, account: str, as_of: str, index: int) -> dict:
    if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
        raise SourceFileError("snapshot_schema_invalid")
    fields = ("market", "currency", "quantity", "cost_price", "name", "asset_type")
    if any(row.get(field) is not None and not isinstance(row[field], str) for field in fields):
        raise SourceFileError("snapshot_schema_invalid")
    symbol = row["symbol"].strip().upper()
    market = (row.get("market") or "").strip().upper() or None
    asset_type = (row.get("asset_type") or "").strip().lower() or None
    reason = None
    if asset_type not in {None, "stock", "etf"}:
        reason = "unsupported_instrument"
    elif market not in {None, "CN", "HK", "US"}:
        reason = "unsupported_market"
    elif not _SYMBOL.fullmatch(symbol):
        reason = "invalid_symbol"
    return {
        "id": str(index), "source_line": index, "account": account,
        "account_name": {"futu": "Futu", "ghostfolio": "Ghostfolio"}[source], "as_of": as_of,
        "symbol": _display(symbol, 32), "market": market, "name": _display(row.get("name") or ""),
        "currency": (row.get("currency") or "").strip().upper(),
        "quantity": row.get("quantity"), "cost_price": row.get("cost_price"),
        "asset_type": asset_type if reason is None else None, "reason": reason,
    }


def parse_source(source: str, text: str) -> list[dict]:
    """Return source rows without discarding duplicates or invalid instruments."""
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise SourceFileError("source_invalid_encoding") from exc
    if size > MAX_SOURCE_BYTES:
        raise SourceFileError("source_too_large")
    if "\x00" in text:
        raise SourceFileError("source_invalid_encoding")
    text = text.removeprefix("\ufeff")
    if source == "tradingview":
        rows = _tradingview(text)
    elif source == "ibkr":
        rows = _ibkr(text)
    elif source in {"ghostfolio", "futu"}:
        rows = _snapshot(source, text)
    else:
        raise SourceFileError("source_unsupported")
    try:
        result = list(islice(rows, MAX_SOURCE_ROWS + 1))
    except csv.Error as exc:
        raise SourceFileError("ibkr_invalid_csv") from exc
    if len(result) > MAX_SOURCE_ROWS:
        raise SourceFileError("source_too_many_rows")
    if not result:
        raise SourceFileError("source_empty")
    return result
