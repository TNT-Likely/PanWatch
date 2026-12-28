import csv
import io
import json

import pytest

from src.modules.portfolio.source_import_files import (
    MAX_SOURCE_BYTES,
    MAX_SOURCE_ROWS,
    SourceFileError,
    parse_source,
)


def test_tradingview_keeps_sections_order_and_rejects_exchange_specific_indices():
    rows = parse_source(
        "tradingview",
        "\ufeff###Hong Kong,HKEX:700,HKEX:00700\r\n"
        "###Mainland\r\nSSE:000001,SZSE:000001,SSE:600519\n"
        "###North America,NASDAQ:AAPL,NYSE:IBM,AMEX:SPY,TSX:SHOP,TVC:SPX,no-venue",
    )
    assert [row["symbol"] for row in rows[:8]] == [
        "700", "00700", "000001", "000001", "600519", "AAPL", "IBM", "SPY",
    ]
    assert [(row["market"], row["section"]) for row in rows[:8]] == [
        ("HK", "Hong Kong"), ("HK", "Hong Kong"), ("CN", "Mainland"),
        ("CN", "Mainland"), ("CN", "Mainland"), ("US", "North America"),
        ("US", "North America"), ("US", "North America"),
    ]
    assert rows[2]["reason"] == "unsupported_instrument"
    assert rows[3]["reason"] is None
    assert [row["reason"] for row in rows[-3:]] == [
        "unsupported_market", "unsupported_instrument", "invalid_symbol",
    ]
    assert [row["id"] for row in rows[:3]] == ["1:2", "1:3", "3:1"]
    assert len({row["id"] for row in rows}) == len(rows)


_FLEX_COLUMNS = (
    "ClientAccountID", "AssetClass", "CurrencyPrimary", "Symbol", "Conid", "Quantity",
    "CostBasisPrice", "Side", "ReportDate", "LevelOfDetail", "ListingExchange", "SubCategory", "Description",
)
_FLEX_ROW = ("U0000100", "STK", "USD", "AAPL", "101", "0.12345678", "121.545", "Long",
             "20261224", "Summary", "NASDAQ", "COMMON", "Apple, Inc.")


def _flex_csv(*rows, header=_FLEX_COLUMNS):
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(header)
    writer.writerows(rows)
    return "\ufeff" + buffer.getvalue()


def _changed(row, **fields):
    return tuple(fields.get(name, value) for name, value in zip(_FLEX_COLUMNS, row))


def test_ibkr_client_portal_headers_preserve_accounts_asset_currency_and_cost_precision():
    rows = parse_source("ibkr", _flex_csv(
        _FLEX_ROW,
        _changed(_FLEX_ROW, ClientAccountID="U0000101", Quantity="2.5", ListingExchange=""),
        _changed(_FLEX_ROW, Symbol="02800", Conid="202", CurrencyPrimary="HKD",
                 ListingExchange="SEHK", SubCategory="ETF", CostBasisPrice=""),
        _changed(_FLEX_ROW, Symbol="AAPL 260204C00200000", Conid="505", AssetClass="OPT"),
        _changed(_FLEX_ROW, Symbol="SPY", Conid="303", Side="Short"),
    ))
    assert rows[0]["account"] == "U0000100"
    assert "U0000100" not in rows[0]["account_name"]
    assert rows[1]["account"] == "U0000101"
    assert rows[0]["quantity"] == "0.12345678"
    assert rows[0]["cost_price"] == "121.545"
    assert rows[0]["name"] == "Apple, Inc."
    assert rows[0]["as_of"] == "2026-12-24"
    assert rows[1]["market"] is None  # Neither the ticker nor the currency selects the listing.
    assert rows[2]["symbol"] == "02800"
    assert rows[2]["currency"] == "HKD"
    assert rows[2]["asset_type"] == "etf"
    assert rows[2]["cost_price"] is None
    assert rows[3]["reason"] == "unsupported_instrument"
    assert rows[4]["reason"] == "unsupported_position_side"


def test_ibkr_allows_english_display_headers_independent_of_column_order():
    labels = dict(zip(_FLEX_COLUMNS, (
        "Account ID", "Asset Category", "Currency", "Symbol", "Conid", "Position",
        "Cost Basis Price", "Side", "Report Date", "Level Of Detail", "Listing Exchange",
        "Sub Category", "Description",
    )))
    header = [labels[column] for column in reversed(_FLEX_COLUMNS)]
    row = tuple(reversed(_changed(_FLEX_ROW, ReportDate="2026-12-24")))
    parsed, = parse_source("ibkr", _flex_csv(row, header=header))
    assert parsed["symbol"] == "AAPL"
    assert parsed["cost_price"] == "121.545"


@pytest.mark.parametrize(("rows", "error"), [
    ((_changed(_FLEX_ROW, LevelOfDetail="Lot"),), "ibkr_summary_required"),
    ((_FLEX_ROW, _changed(_FLEX_ROW, ReportDate="20261225", Conid="105")), "ibkr_mixed_dates"),
    ((_FLEX_ROW, _FLEX_ROW), "ibkr_duplicate_summary"),
    ((_changed(_FLEX_ROW, ReportDate="20260231"),), "ibkr_invalid_date"),
    ((_changed(_FLEX_ROW, Conid=""),), "ibkr_identity_required"),
    ((_FLEX_ROW[:-1],), "ibkr_invalid_row"),
])
def test_ibkr_structural_errors_block_file(rows, error):
    with pytest.raises(SourceFileError, match=error):
        parse_source("ibkr", _flex_csv(*rows))


def test_ibkr_rejects_trades_wrong_headers_and_cost_substitutes():
    with pytest.raises(SourceFileError, match="ibkr_invalid_header"):
        parse_source("ibkr", _flex_csv(header=("Symbol", "Quantity", "TradePrice")))
    with pytest.raises(SourceFileError, match="ibkr_invalid_header"):
        parse_source("ibkr", _flex_csv(header=tuple("MarkPrice" if col == "CostBasisPrice" else col for col in _FLEX_COLUMNS)))


def _snapshot_data(source: str):
    return {
        "schema_version": 1, "source": source, "source_version": "fixture.1",
        "account_key": "local-account-001", "captured_at": "2026-12-24T18:43:00+08:00",
        "positions": [
            {"symbol": "00700", "market": "HK", "asset_type": "stock", "currency": "HKD",
             "quantity": "5.125", "cost_price": "108.59", "name": "腾讯控股"},
            {"symbol": "SPY", "market": "US", "asset_type": "etf", "currency": "USD",
             "quantity": "0.12345678", "cost_price": None},
        ],
    }


@pytest.mark.parametrize("source", ["ghostfolio", "futu"])
def test_local_snapshots_preserve_currency_and_never_substitute_missing_cost(source):
    positions = parse_source(source, json.dumps(_snapshot_data(source)))
    assert [row["as_of"] for row in positions] == ["2026-12-24T10:43:00.000000+00:00"] * 2
    assert positions[0]["name"] == "腾讯控股"
    assert positions[0]["symbol"] == "00700"
    assert positions[0]["currency"] == "HKD"
    assert positions[1]["quantity"] == "0.12345678"
    assert positions[1]["asset_type"] == "etf"
    assert positions[1]["cost_price"] is None
    assert positions[0]["account"] == "local-account-001"
    assert "local-account-001" not in positions[0]["account_name"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"source": "ghostfolio"}, "snapshot_source_invalid"),
    ({"schema_version": True}, "snapshot_version_unsupported"),
    ({"captured_at": "2026-12-24T10:43:00"}, "snapshot_date_invalid"),
    ({"positions": [{"symbol": "AAPL", "quantity": 0.1}]}, "snapshot_schema_invalid"),
    ({"positions": []}, "source_empty"),
])
def test_snapshot_rejects_incompatible_files(changes, reason):
    with pytest.raises(SourceFileError, match=reason):
        parse_source("futu", json.dumps({**_snapshot_data("futu"), **changes}))


def test_snapshot_rejects_activity_export_and_duplicate_json_keys():
    with pytest.raises(SourceFileError, match="ghostfolio_snapshot_required"):
        parse_source("ghostfolio", '{"activities":[{}]}')
    with pytest.raises(SourceFileError, match="snapshot_schema_invalid"):
        parse_source("ghostfolio", '{"schema_version":1,"schema_version":2}')


def test_file_limits_are_explicit_and_not_silent_truncation():
    with pytest.raises(SourceFileError, match="source_too_many_rows"):
        parse_source("tradingview", "NASDAQ:AAPL\n" * (MAX_SOURCE_ROWS + 1))
    with pytest.raises(SourceFileError, match="source_too_large"):
        parse_source("tradingview", "美" * (MAX_SOURCE_BYTES // 3 + 1))
