"""Isolated PanWatch portable backup control and synthetic state comparison."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

DB = "panwatch.db"
SENTINEL = "qa-offline-fixture-marker"
ROWS = [
    ("CN", "600987", "stock", "CNY", 321.0, 17.25),
    ("CN", "510300", "etf", "CNY", 12.0, 3.45),
    ("HK", "00700", "stock", "HKD", 8.0, 395.5),
    ("HK", "02800", "etf", "HKD", 10.0, 19.75),
    ("US", "AAPL", "stock", "USD", 1.75, 215.5),
    ("US", "SPY", "etf", "USD", 0.125, 520.25),
]
QUERY = """
    SELECT s.market, s.symbol, s.asset_type, a.cash_currency, p.quantity, p.cost_price
    FROM positions p JOIN accounts a ON p.account_id=a.id JOIN stocks s ON p.stock_id=s.id
    ORDER BY s.market,s.symbol
"""
SYSTEM = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
          "DYLD_FALLBACK_LIBRARY_PATH")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(file):
    with file.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


def save(file, value):
    file.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def seed_database(where):
    # DATA_DIR is established by the parent before importing any product module.
    from src.modules.research.orchestration import models as research_models
    from src.platform.persistence import models
    from src.platform.persistence.database import SessionLocal, init_db
    check(bool(research_models), "research metadata unavailable")
    init_db()
    with SessionLocal() as db:
        for index, (market, symbol, asset, currency, quantity, cost) in enumerate(ROWS, 700):
            account = models.Account(name=f"QA {currency} {index}", cash_currency=currency)
            stock = models.Stock(symbol=symbol, name=f"Synthetic {symbol}", market=market, asset_type=asset)
            db.add(models.Position(account=account, stock=stock, cost_price=cost, quantity=quantity))
        db.add(models.Stock(symbol="MSFT", name="Synthetic watch only", market="US"))
        db.add_all([
            models.AppSettings(key="ui_language", value="en-US"),
            models.AppSettings(key="auth_username", value=SENTINEL),
            models.AppSettings(key="jwt_secret", value=SENTINEL),
            models.NotifyChannel(name="QA channel", type="telegram", config={"bot_token": SENTINEL}, enabled=True),
            models.AnalysisHistory(agent_name="qa", stock_symbol="600987", stock_market="CN",
                                   analysis_date="2026-12-30", content="Synthetic report marker"),
            models.PaperTradingAccount(enabled=True),
        ])
        db.commit()
    check((where / DB).is_file(), "Fixture setup did not write to its isolated directory.")


def inspect_state(path, *, portable, quantity=321.0):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        expected = sorted((market, symbol, asset, currency, quantity if symbol == "600987" else size, cost)
                          for market, symbol, asset, currency, size, cost in ROWS)
        actual = db.execute(QUERY).fetchall()
        check(actual == expected, "Holdings, market, asset class, currency or cost differ from fixture.")
        check(db.execute("SELECT COUNT(*) FROM stocks WHERE symbol='MSFT'").fetchone() == (1,),
              "Watch-only stock was not retained.")
        check(db.execute("SELECT content FROM analysis_history WHERE agent_name='qa'").fetchone()
              == ("Synthetic report marker",), "Historical report was not retained.")
        check(db.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (155,), "Schema differs.")
        local_auth = db.execute("SELECT value FROM app_settings WHERE key='jwt_secret'").fetchone()
        check(local_auth == (None if portable else (SENTINEL,)), "Incorrect local auth portability.")
        channel = db.execute("SELECT enabled, config FROM notify_channels WHERE name='QA channel'").fetchone()
        check(channel is not None and channel[0] == int(not portable), "Incorrect channel state.")
        check(db.execute("SELECT enabled FROM paper_trading_account").fetchone() == (int(not portable),),
              "Incorrect paper schedule state.")
        if portable:
            check(channel[1] == "{}", "Portable archive retained a channel secret.")
            check(SENTINEL.encode() not in path.read_bytes(), "Portable SQLite contains the fixture auth marker.")
    return {"row_count": len(actual), "markets": sorted({row[0] for row in actual}),
            "account_currencies": sorted({row[3] for row in actual}), "watch_only_preserved": True,
            "fractional_us_etf": 0.125, "sample_quantity": quantity, "schema_version": 155,
            "portable_auth_excluded": portable, "historical_report_preserved": True}


def prepare(repo, work):
    work.mkdir(parents=True)
    source = work / "源组合 Source"
    source.mkdir()
    runtime = [repo, *repo.glob("packages/*/src")]
    env = {key: value for key, value in os.environ.items() if key in SYSTEM}
    env.update(DATA_DIR=str(source), HOME=str(work), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(map(str, runtime)))
    subprocess.run([sys.executable, str(Path(__file__).resolve()), "_seed", str(source)], cwd=work, env=env,
                   check=True, stdout=subprocess.DEVNULL)
    previous = work / "Prior 322"
    previous.mkdir()
    shutil.copyfile(source / DB, previous / DB)
    with closing(sqlite3.connect(previous / DB)) as database:
        database.execute("UPDATE positions SET quantity=322 WHERE stock_id IN "
                         "(SELECT id FROM stocks WHERE symbol='600987')")
        database.commit()
    save(work / "fixture.json", {
        "seed": inspect_state(source / DB, portable=False),
        "prior": inspect_state(previous / DB, portable=False, quantity=322),
        "seed_sha256": digest(source / DB), "prior_sha256": digest(previous / DB),
    })


def mutate_archive(origin, destination):
    # Rebuild CRC for the modified file while preserving its original manifest hash.
    with ZipFile(origin) as before, ZipFile(destination, "w") as after:
        for item in before.infolist():
            content = before.read(item)
            if item.filename == DB:
                content = content[:-1] + bytes([content[-1] ^ 1])
            after.writestr(item, content)


def run_probe(work, fixture, command, incoming):
    work.mkdir()
    fixture = fixture.resolve()
    check(fixture.is_file(), "Supply the generated synthetic seed database.")
    source = work / "源组合 Source"
    local = work / "本地 Target"
    for directory in (source, local):
        directory.mkdir()
        shutil.copyfile(fixture, directory / DB)
    with closing(sqlite3.connect(local / DB)) as db:
        db.execute("UPDATE positions SET quantity=322 WHERE stock_id IN (SELECT id FROM stocks WHERE symbol='600987')")
        db.commit()
    original = digest(local / DB)
    env = {key: value for key, value in os.environ.items() if key in SYSTEM}
    env.update(HOME=str(work), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

    def maintenance(path, flag, argument=None, *, exit_code=0):
        arguments = [*command, "--data-dir", str(path), flag]
        if argument is not None:
            arguments.append(str(argument))
        process = subprocess.run(arguments, cwd=work, env=env, text=True, encoding="utf-8",
                                 capture_output=True, timeout=60)
        check(process.returncode == exit_code,
              f"{flag} returned {process.returncode}, expected {exit_code}.")
        return json.loads(process.stdout.strip().splitlines()[-1])

    outgoing = work / "组合 portable.zip"
    maintenance(source, "--export-backup", outgoing)
    original_archive = digest(outgoing)
    maintenance(source, "--export-backup", outgoing, exit_code=1)
    check(digest(outgoing) == original_archive, "Export overwrote an existing file.")
    incoming = incoming or outgoing
    inspection = maintenance(local, "--inspect-backup", incoming)
    check(inspection["requires_setup"] and inspection["jobs_paused"], "Portable settings are incorrect.")
    damaged = work / "损坏 corrupted.zip"
    mutate_archive(incoming, damaged)
    for flag in ("--inspect-backup", "--restore-backup"):
        rejected = maintenance(local, flag, damaged, exit_code=1)
        check("checksum" in rejected["message"], "Expected meaningful manifest checksum refusal.")
    check(digest(local / DB) == original and not list(work.glob(local.name + ".before-restore-*")),
          "Bad restore changed the workspace.")
    applied = maintenance(local, "--restore-backup", incoming)
    active = inspect_state(local / DB, portable=True)
    previous = inspect_state(Path(applied["recovery_directory"]) / DB, portable=False, quantity=322.0)
    check(inspect_state(source / DB, portable=False)["sample_quantity"] == 321.0,
          "Export changed the source database.")
    nonce = "b" * 32
    journal = work / f".{local.name}.restore.json"
    previous_in_progress = work / f"{local.name}.before-restore-{nonce}"
    staged = work / f".{local.name}.restore-{nonce}"
    shutil.copytree(source, staged)
    local.rename(previous_in_progress)
    save(journal, {"transaction": nonce, "had_data": True})
    maintenance(local, "--checkpoint")
    check(not (journal.exists() or staged.exists() or previous_in_progress.exists()),
          "Interrupted restore journal was not cleaned up.")
    inspect_state(local / DB, portable=True)
    result = {"result": "PASS", "runtime": sys.platform, "export_sha256": original_archive,
              "incoming_sha256": digest(incoming), "source_unchanged": True,
              "reject_corrupt_preserving_database_bytes": True, "refuse_overwrite": True,
              "interrupted_promotion_rolled_back": True, "restored": active, "retained_previous": previous}
    save(work / "evidence.json", result)
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="mode", required=True)
    new = commands.add_parser("prepare")
    new.add_argument("--repo", type=Path, required=True)
    new.add_argument("--work", type=Path, required=True)
    run = commands.add_parser("probe")
    run.add_argument("--work", type=Path, required=True)
    run.add_argument("--fixture", type=Path, required=True)
    run.add_argument("--incoming", type=Path)
    run.add_argument("--exec", dest="command", required=True, nargs=argparse.REMAINDER)
    corrupt = commands.add_parser("corrupt")
    corrupt.add_argument("archive", type=Path)
    corrupt.add_argument("output", type=Path)
    state = commands.add_parser("state")
    state.add_argument("database", type=Path)
    state.add_argument("--original", action="store_true")
    state.add_argument("--quantity", type=float, default=321)
    commands.add_parser("_seed").add_argument("data", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.repo.resolve(), args.work.resolve())
    elif args.mode == "probe":
        run_probe(args.work.resolve(), args.fixture, args.command, args.incoming.resolve() if args.incoming else None)
    elif args.mode == "corrupt":
        check(not args.output.exists(), "Corrupted fixture output must be a new file.")
        mutate_archive(args.archive, args.output)
        print(digest(args.output))
    elif args.mode == "state":
        print(json.dumps(inspect_state(args.database, portable=not args.original, quantity=args.quantity)))
    else:
        seed_database(args.data)


if __name__ == "__main__":
    main()
