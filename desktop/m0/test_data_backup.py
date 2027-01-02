import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from zipfile import ZipFile

import pytest

from data_backup import (
    BackupError, create_backup, create_upgrade_checkpoint, inspect_backup, recover_interrupted_restore,
    restore_backup, restore_upgrade_checkpoint, workspace_lock,
)


@pytest.fixture(scope="module")
def populated_db(tmp_path_factory):
    source = tmp_path_factory.mktemp("panwatch-source")
    subprocess.run(
        [sys.executable, "-c", """
from src.modules.research.orchestration import models as research
from src.platform.persistence import models
from src.platform.persistence.database import init_db, SessionLocal
init_db()
with SessionLocal() as db:
    db.add_all([
        models.Account(id=42, name='Synthetic source', cash_currency='USD'),
        models.Stock(id=42, symbol='AAPL', name='Fixture', market='US'),
        models.AIService(id=1, name='Fixture AI', base_url='https://example.test/SOURCE-SECRET',
                        api_key='SOURCE-SECRET'),
        models.NotifyChannel(id=1, name='Fixture message', type='telegram',
                            config={'bot_token': 'SOURCE-SECRET'}),
        models.DataSource(id=1, name='Fixture feed', type='quote', provider='tencent',
                          config={'cookies': 'SOURCE-SECRET'}),
        models.AppSettings(key='auth_username', value='SOURCE-SECRET'),
        models.AppSettings(key='auth_password_hash', value='SOURCE-SECRET'),
        models.AppSettings(key='jwt_secret', value='SOURCE-SECRET'),
        models.AppSettings(key='http_proxy', value='SOURCE-SECRET'),
        models.AppSettings(key='ui_language', value='en-US'),
        models.AppSettings(key='ui_avatar', value='avatar.png'),
        models.AgentConfig(id=1, name='fixture', display_name='Fixture job', enabled=True,
                           schedule='0 16 * * *',
                           config={'api_key': 'SOURCE-SECRET', 'max_output_tokens': 1000,
                                   'auto_trigger': {'enabled': True, 'cooldown_hours': 10}}),
        models.AnalysisHistory(id=1, agent_name='fixture', stock_symbol='AAPL',
                               stock_market='US', analysis_date='2026-12-29',
                               content='Synthetic published report'),
        models.PaperTradingAccount(id=1, enabled=True),
        models.ChatConversation(id=1, title='Synthetic chat'),
        models.AssistantTaskRun(id=1, conversation_id=1, status='queued',
                                checkpoint={'session_token': 'SOURCE-SECRET'}),
        models.AssistantToolPermission(id=1, selector_kind='tool',
                                       selector_value='edit_account', mode='always'),
        models.PersonalAccessToken(name='Fixture PAT', prefix='aaa',
                                   token_hash='SOURCE-SECRET'),
        research.ResearchRun(id='run', trace_id='fixture', agent_name='fixture',
                             scope_hash='scope', engine='langgraph', as_of='date',
                             status='running', lease_owner='SOURCE-SECRET', lease_until=10),
    ])
    db.commit()
    db.add_all([
        models.Position(id=1, account_id=42, stock_id=42, cost_price=12.25, quantity=1.5),
        models.PriceAlertRule(id=1, stock_id=42, name='Synthetic rule',
                              condition_group={'items':[{'type':'price','op':'>','value':15}]}),
    ])
    db.commit()
"""], check=True, stdout=subprocess.DEVNULL,
        cwd=Path(__file__).resolve().parents[2], env={**os.environ, "DATA_DIR": str(source)},
    )
    return source / "panwatch.db"


@pytest.fixture
def source_workspace(tmp_path, populated_db):
    source = tmp_path / "source"
    (source / "avatars").mkdir(parents=True)
    shutil.copyfile(populated_db, source / "panwatch.db")
    (source / "avatars" / "avatar.png").write_bytes(b"synthetic avatar fixture")
    return source


def rows(data, sql):
    with closing(sqlite3.connect(data / "panwatch.db")) as db:
        return db.execute(sql).fetchall()


def test_portable_roundtrip_honors_business_data_and_never_copies_live_credentials(tmp_path, source_workspace):
    archive = tmp_path / "测试 备份.zip"
    installed = tmp_path / "local"
    installed.mkdir()
    (installed / "old-state.txt").write_text("local pre-restore state")

    # Leave a committed WAL frame live while the SQLite snapshot is taken.
    with closing(sqlite3.connect(source_workspace / "panwatch.db")) as source:
        assert source.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        source.execute("UPDATE positions SET quantity = 2.75")
        source.commit()
        snapshot = create_backup(source_workspace, archive)
        assert source.execute("SELECT enabled FROM price_alert_rules").fetchone() == (1,)
        assert source.execute("SELECT api_key FROM ai_services").fetchone() == ("SOURCE-SECRET",)

    with ZipFile(archive) as zipped:
        assert b"SOURCE-SECRET" not in zipped.read("panwatch.db")
    preview = inspect_backup(archive, scratch_dir=tmp_path)
    assert preview["files"] == snapshot["files"]
    assert preview["requires_setup"] and preview["jobs_paused"]

    result = restore_backup(installed, archive)
    assert (Path(result["recovery_directory"]) / "old-state.txt").read_text() == "local pre-restore state"
    assert rows(installed, "SELECT quantity, cost_price FROM positions") == [(2.75, 12.25)]
    assert rows(installed, "SELECT cash_currency FROM accounts WHERE id = 42") == [("USD",)]
    assert rows(installed, "SELECT content FROM analysis_history") == [("Synthetic published report",)]
    assert rows(installed, "SELECT name, enabled FROM price_alert_rules") == [("Synthetic rule", 0)]
    assert rows(installed, "SELECT name, enabled, config FROM notify_channels") == [("Fixture message", 0, "{}")]
    assert rows(installed, "SELECT enabled FROM paper_trading_account") == [(0,)]
    assert rows(installed, "SELECT key FROM app_settings ORDER BY key") == [("ui_avatar",), ("ui_language",)]
    assert rows(installed, "SELECT status, error_code, checkpoint FROM assistant_task_runs") == [
        ("failed", "portable_restore", None),
    ]
    assert rows(installed, "SELECT COUNT(*) FROM assistant_tool_permissions") == [(0,)]
    assert rows(installed, "SELECT COUNT(*) FROM personal_access_tokens") == [(0,)]
    assert rows(installed, "SELECT status, lease_owner, lease_until FROM research_runs") == [("failed", None, None)]
    config, = rows(installed, "SELECT config FROM agent_configs")
    assert json.loads(config[0]) == {"max_output_tokens": 1000, "auto_trigger": {"enabled": False, "cooldown_hours": 10}}
    assert (installed / "avatars" / "avatar.png").read_bytes() == b"synthetic avatar fixture"
    with pytest.raises(FileExistsError):
        create_backup(source_workspace, archive)


def test_corruption_and_migration_failure_keep_destination(tmp_path, source_workspace):
    archive = tmp_path / "valid.zip"
    destination = tmp_path / "active"
    shutil.copytree(source_workspace, destination)
    database = destination / "panwatch.db"
    original = hashlib.sha256(database.read_bytes()).hexdigest()
    create_backup(source_workspace, archive)
    corrupted = tmp_path / "changed.zip"
    with ZipFile(archive) as original_zip, ZipFile(corrupted, "w") as modified:
        for name in original_zip.namelist():
            payload = original_zip.read(name)
            modified.writestr(name, payload[:-1] + b"x" if name == "panwatch.db" else payload)

    with pytest.raises(BackupError, match="checksum"):
        restore_backup(destination, corrupted)

    def fail_before_replacement(staged):
        with closing(sqlite3.connect(staged / "panwatch.db")) as db:
            db.execute("DELETE FROM positions")
            db.commit()
        raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError, match="migration failed"):
        restore_backup(destination, archive, prepare=fail_before_replacement)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == original
    assert not list(tmp_path.glob("active.before-restore-*"))


def test_live_workspace_and_unexpected_members_are_rejected(tmp_path, source_workspace):
    archive = tmp_path / "valid.zip"
    with workspace_lock(source_workspace):
        with pytest.raises(BackupError, match="Close the local workspace|Close the local PanWatch workspace"):
            create_backup(source_workspace, archive)
    create_backup(source_workspace, archive)
    with ZipFile(archive, "a") as unexpected:
        unexpected.writestr("../outside", "do not write this")
    with pytest.raises(BackupError, match="Unexpected or duplicate"):
        inspect_backup(archive, scratch_dir=tmp_path)
    assert not (tmp_path / "outside").exists()


def test_interrupted_directory_promotion_restores_original(tmp_path, source_workspace):
    data = tmp_path / "local"
    shutil.copytree(source_workspace, data)
    nonce = "a" * 32
    previous = tmp_path / f"local.before-restore-{nonce}"
    staged = tmp_path / f".local.restore-{nonce}"
    shutil.copytree(source_workspace, staged)
    os.replace(data, previous)
    (tmp_path / ".local.restore.json").write_text(json.dumps({"transaction": nonce, "had_data": True}))

    with workspace_lock(data):
        recover_interrupted_restore(data)
    assert rows(data, "SELECT quantity FROM positions") == [(1.5,)]
    assert not staged.exists()
    assert not previous.exists()
    assert not (tmp_path / ".local.restore.json").exists()


def test_private_upgrade_checkpoint_keeps_full_auth_and_committed_wal(tmp_path, source_workspace):
    (source_workspace / "state").mkdir()
    (source_workspace / "state" / "strategy.json").write_text('{"signal":"synthetic"}')
    (source_workspace / "playwright").mkdir()
    (source_workspace / "playwright" / "ephemeral").write_text("do not include")
    (source_workspace / "chart-cache").mkdir()
    (source_workspace / "chart-cache" / "browser").write_bytes(b"rebuildable")
    with closing(sqlite3.connect(source_workspace / "panwatch.db")) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("UPDATE positions SET quantity = 2.5")
        db.commit()
        result = create_upgrade_checkpoint(source_workspace)
    checkpoint = Path(result["recovery_directory"])
    assert checkpoint.parent == source_workspace.parent
    assert result["schema_version"] == 155
    assert not (checkpoint / "data" / "playwright").exists()
    assert not (checkpoint / "data" / "chart-cache").exists()
    assert not (checkpoint / "data" / "panwatch.db-wal").exists()
    if os.name != "nt":
        assert all(not path.stat().st_mode & 0o077 for path in (checkpoint, *checkpoint.rglob("*")))
    assert rows(checkpoint / "data", "SELECT value FROM app_settings WHERE key = 'jwt_secret'") == [("SOURCE-SECRET",)]
    assert rows(checkpoint / "data", "SELECT quantity FROM positions") == [(2.5,)]
    assert (checkpoint / "data" / "state" / "strategy.json").read_text() == '{"signal":"synthetic"}'

    with closing(sqlite3.connect(source_workspace / "panwatch.db")) as db:
        db.execute("UPDATE positions SET quantity = 99")
        db.commit()
    recovery = restore_upgrade_checkpoint(source_workspace, checkpoint)
    assert rows(source_workspace, "SELECT quantity FROM positions") == [(2.5,)]
    assert rows(Path(recovery["recovery_directory"]), "SELECT quantity FROM positions") == [(99.0,)]
    assert rows(source_workspace, "SELECT api_key FROM ai_services") == [("SOURCE-SECRET",)]


def test_upgrade_checkpoint_rejects_links_and_tampering_without_replacing_data(tmp_path, source_workspace):
    result = create_upgrade_checkpoint(source_workspace)
    checkpoint = Path(result["recovery_directory"])
    (checkpoint / "data" / "avatars" / "avatar.png").write_bytes(b"tampered")
    with pytest.raises(BackupError, match="checksum"):
        restore_upgrade_checkpoint(source_workspace, checkpoint)
    assert rows(source_workspace, "SELECT quantity FROM positions") == [(1.5,)]

    link = tmp_path / (source_workspace.name + ".upgrade-" + "2" * 32)
    link.symlink_to(checkpoint, target_is_directory=True)
    with pytest.raises(BackupError, match="incomplete"):
        restore_upgrade_checkpoint(source_workspace, link)
    assert create_upgrade_checkpoint(tmp_path / "no-workspace")["recovery_directory"] is None

    (source_workspace / "state-link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(BackupError, match="symbolic links"):
        create_upgrade_checkpoint(source_workspace)
    assert not list(tmp_path.glob(".upgrade-checkpoint-*"))


@pytest.mark.skipif(os.name != "nt", reason="NTFS directory junctions are Windows-specific")
def test_ntfs_junctions_cannot_redirect_backup_or_recovery(tmp_path, source_workspace):
    def junction(path, target):
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(target)], check=True)

    unrelated = tmp_path / "unrelated data"
    unrelated.mkdir()
    marker = unrelated / "marker.txt"
    marker.write_text("unrelated fixture")

    linked_workspace = tmp_path / "linked workspace"
    junction(linked_workspace, source_workspace)
    with pytest.raises(BackupError, match="real directory"):
        create_upgrade_checkpoint(linked_workspace)

    nested = source_workspace / "linked directory"
    junction(nested, unrelated)
    with pytest.raises(BackupError, match="directory junctions"):
        create_upgrade_checkpoint(source_workspace)

    data = tmp_path / "installed"
    transaction = "a" * 32
    previous = tmp_path / f"installed.before-restore-{transaction}"
    junction(previous, unrelated)
    journal = tmp_path / ".installed.restore.json"
    journal.write_text(json.dumps({"transaction": transaction, "had_data": True}))
    with workspace_lock(data), pytest.raises(BackupError, match="unexpected paths"):
        recover_interrupted_restore(data)
    assert not data.exists()
    assert journal.is_file()
    assert previous.is_dir()
    assert marker.read_text() == "unrelated fixture"
