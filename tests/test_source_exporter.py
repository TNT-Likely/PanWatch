import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.modules.portfolio.source_import_files import parse_source


@pytest.fixture
def exporter():
    path = Path(__file__).resolve().parents[1] / "scripts" / "export-portfolio-source.py"
    spec = importlib.util.spec_from_file_location("panwatch_source_exporter", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ghostfolio_export_reconciles_account_scope_and_native_cost(exporter, monkeypatch):
    account = "11111111-1111-4111-8111-111111111111"
    details = {
        "accounts": {account: {}, "UNKNOWN": {}},
        "hasError": True,
        "holdings": [
            {"assetProfile": {"assetSubClass": "STOCK", "currency": "USD", "dataSource": "YAHOO",
                              "name": "Apple", "symbol": "AAPL"},
             "quantity": "2", "valueInBaseCurrency": 500},
            {"assetProfile": {"assetSubClass": "ETF", "currency": "HKD", "dataSource": "YAHOO",
                              "name": "Tracker Fund", "symbol": "2800.HK"},
             "quantity": "10", "valueInBaseCurrency": 200},
        ],
    }
    activities = [
        {"id": str(index), "accountId": account, "currency": "USD", "dataSource": "YAHOO",
         "symbol": "AAPL", "type": kind, "date": f"2024-01-0{index}T00:00:00Z",
         "quantity": qty, "unitPrice": price}
        for index, (kind, qty, price) in enumerate(
            [("BUY", "1.25", "100"), ("BUY", "1.25", "140"), ("SELL", "0.5", "160")], 1
        )
    ]
    responses = {
        "auth/anonymous": {"authToken": "synthetic-session-token"},
        "accounts": {"accounts": [{"id": account, "name": "Synthetic account"}]},
        f"portfolio/details?accounts={account}&range=max": details,
        f"export?accounts={account}": {"meta": {"version": "3.0.0"}, "activities": activities},
    }

    def fetch(base, endpoint, *, token="", body=None):
        assert base == "http://127.0.0.1:3333"
        if endpoint == "auth/anonymous":
            assert body == {"accessToken": "synthetic-input-token"}
        else:
            assert token == "synthetic-session-token"
        return responses[endpoint]

    monkeypatch.setattr(exporter, "ghostfolio_json", fetch)
    monkeypatch.setattr(exporter.getpass, "getpass", lambda prompt: "synthetic-input-token")
    monkeypatch.setattr("builtins.input", lambda prompt: "1")
    snapshot = exporter.capture_ghostfolio(SimpleNamespace(url="http://127.0.0.1:3333", bearer=False))
    encoded = json.dumps(snapshot)
    rows = parse_source("ghostfolio", encoded)
    assert account not in encoded
    assert "synthetic-input-token" not in encoded and "synthetic-session-token" not in encoded
    assert rows[0]["quantity"] == "2" and float(rows[0]["cost_price"]) == 120
    assert rows[1]["currency"] == "HKD" and rows[1]["cost_price"] is None

    activities[0]["currency"] = "EUR"
    assert "cost_price" not in exporter.capture_ghostfolio(
        SimpleNamespace(url="http://127.0.0.1:3333", bearer=False)
    )["positions"][0]
    activities[0]["accountId"] = "unrelated-account"
    with pytest.raises(exporter.ExportError, match="out-of-account"):
        exporter.capture_ghostfolio(SimpleNamespace(url="http://127.0.0.1:3333", bearer=False))


def test_ghostfolio_rejects_remote_http_and_embedded_tokens(exporter):
    for url in ("http://ghostfolio.example.com", "https://user:password@example.com", "https://example.com?token=x"):
        with pytest.raises(exporter.ExportError):
            exporter.ghostfolio_url(url)
    assert exporter.ghostfolio_url("https://example.com:443/ghostfolio/") == "https://example.com/ghostfolio"


def test_futu_export_reads_only_the_selected_real_account(exporter, monkeypatch):
    calls = []
    account_id = 1234567890123456789

    def reply(rows):
        return 0, SimpleNamespace(to_dict=lambda orientation: rows)

    class Context:
        def __init__(self, **options):
            calls.append(options)

        def get_acc_list(self):
            return reply([
                {"acc_id": 3, "trd_env": "SIMULATE"},
                {"acc_id": account_id, "trd_env": "REAL", "acc_status": "ACTIVE",
                 "security_firm": "FUTUSECURITIES", "acc_type": "CASH", "card_num": "99999999"},
            ])

        def position_list_query(self, **options):
            calls.append(options)
            return reply([
                {"acc_id": account_id, "code": "HK.00700", "currency": "HKD", "position_side": "LONG",
                 "qty": 2, "stock_name": "Tencent", "cost_price_valid": True,
                 "average_cost": 250.5, "diluted_cost": 230},
                {"acc_id": account_id, "code": "US.AAPL", "currency": "HKD", "position_side": "LONG",
                 "qty": 1.25, "cost_price_valid": True, "average_cost": 120},
            ])

        def close(self):
            calls.append("closed")

    sdk = SimpleNamespace(
        RET_OK=0, OpenSecTradeContext=Context, TrdMarket=SimpleNamespace(NONE="NONE"),
        TrdEnv=SimpleNamespace(REAL="REAL"), SecurityFirm=SimpleNamespace(FUTUSECURITIES="FUTUSECURITIES"),
        __version__="10.14.0",
    )
    monkeypatch.setitem(sys.modules, "futu", sdk)
    monkeypatch.setattr(exporter, "account_choice", lambda labels: 0 if len(labels) == 1 else pytest.fail(str(labels)))
    snapshot = exporter.capture_futu(SimpleNamespace(port=11111))
    assert calls == [
        {"host": "127.0.0.1", "port": 11111, "filter_trdmarket": "NONE", "security_firm": "FUTUSECURITIES"},
        {"trd_env": "REAL", "acc_id": account_id, "refresh_cache": True},
        "closed",
    ]
    encoded = json.dumps(snapshot)
    assert str(account_id) not in encoded and "99999999" not in encoded
    rows = parse_source("futu", encoded)
    assert rows[0]["cost_price"] == "250.5"
    assert rows[1]["cost_price"] is None


def test_snapshot_output_is_private_and_preserves_existing_file(exporter, tmp_path):
    output = tmp_path / "positions.json"
    snapshot = exporter.snapshot("futu", "sdk-test", "synthetic-account", [])
    exporter.write_snapshot(output, snapshot)
    assert json.loads(output.read_text()) == snapshot
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        exporter.write_snapshot(output, {"replace": True})
    assert json.loads(output.read_text()) == snapshot
    assert list(tmp_path.iterdir()) == [output]
