"""Portable PanWatch data snapshots and offline, recoverable replacement."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile


class BackupError(ValueError):
    """A backup could not be safely created, inspected or installed."""


DATABASE = "panwatch.db"
MANIFEST = "manifest.json"
FORMAT = "panwatch-portable-backup"
CHECKPOINT_FORMAT = "panwatch-upgrade-checkpoint"
# v1 is the first portable format and is audited against this DB revision.
SCHEMA_VERSION = 155
FILE_LIMITS = {DATABASE: 8 << 30, "avatars/avatar.jpg": 8 << 20, "avatars/avatar.png": 8 << 20}
MANIFEST_LIMIT = 64 << 10
AVATAR_NAMES = frozenset(Path(name).name for name in FILE_LIMITS if name != DATABASE)

PORTABLE_SETTINGS = (
    "assistant_compression_model_id", "assistant_compression_temperature",
    "assistant_hard_limit_tokens", "assistant_keep_recent_messages", "assistant_max_tokens",
    "assistant_soft_limit_tokens", "assistant_summary_max_tokens",
    "markets.preferences.v1", "notify_dedupe_ttl_overrides", "notify_quiet_hours",
    "notify_retry_attempts", "notify_retry_backoff_seconds", "stock_link_platform",
    "ui_avatar", "ui_language",
)

# Keep durable business history and remove short-lived credentials, sessions,
# queued work and delivery destinations. Job schedules and rule definitions
# remain available for explicit re-enablement on the destination.
EPHEMERAL_TABLES = (
    "source_import_previews", "log_entries", "mcp_call_logs",
    "personal_access_tokens", "assistant_tool_permissions", "mobile_assistant_approvals", "mobile_assistant_turns",
    "mobile_assistant_conversations", "mobile_fact_tasks", "mobile_push_routes",
    "mobile_pairings", "mobile_devices", "mobile_installations",
)
PORTABLE_SQL = {
    "app_settings": (
        ("DELETE FROM app_settings WHERE key NOT IN (" + ",".join("?" for _ in PORTABLE_SETTINGS) + ")",
         PORTABLE_SETTINGS),
    ),
    "ai_services": (("UPDATE ai_services SET api_key = '', base_url = ''", ()),),
    "notify_channels": (("UPDATE notify_channels SET config = '{}', enabled = 0", ()),),
    "data_sources": (("UPDATE data_sources SET config = '{}'", ()),),
    "agent_configs": (("UPDATE agent_configs SET enabled = 0", ()),),
    "agent_runs": (
        ("UPDATE agent_runs SET error = '', status = CASE WHEN status = 'running' THEN 'failed' ELSE status END", ()),
    ),
    "paper_trading_account": (("UPDATE paper_trading_account SET enabled = 0", ()),),
    "price_alert_rules": (("UPDATE price_alert_rules SET enabled = 0, mobile_request_id = NULL", ()),),
    "price_alert_deliveries": (
        ("UPDATE price_alert_deliveries SET lease_token = '', lease_until = NULL, mobile_push_route_id = NULL", ()),
        ("UPDATE price_alert_deliveries SET status = 'blocked', error_code = 'portable_restore', "
         "next_attempt_at = NULL WHERE status IN ('pending', 'retry', 'sending')", ()),
    ),
    "assistant_context_exports": (
        ("UPDATE assistant_context_exports SET lease_token = '', status = 'failed', "
         "error_code = 'portable_restore', finished_at = CURRENT_TIMESTAMP "
         "WHERE status IN ('queued', 'running')", ()),
    ),
    "assistant_task_runs": (
        ("UPDATE assistant_task_runs SET checkpoint = NULL, checkpoint_id = ''", ()),
        ("UPDATE assistant_task_runs SET status = 'failed', error_code = 'portable_restore', "
         "finished_at = CURRENT_TIMESTAMP "
         "WHERE status NOT IN ('completed', 'failed', 'cancelled', 'expired', 'dead_letter')", ()),
    ),
    "assistant_tool_approvals": (
        ("UPDATE assistant_tool_approvals SET status = 'expired' WHERE status = 'pending'", ()),
    ),
    "notification_events": (
        ("UPDATE notification_events SET resolved_at = CURRENT_TIMESTAMP "
         "WHERE resolved_at IS NULL AND event_type = 'assistant_awaiting_approval'", ()),
    ),
    "notification_receipts": (
        ("DELETE FROM notification_receipts WHERE recipient_key <> 'installation:default'", ()),
    ),
    "research_notification_outbox": (
        ("DELETE FROM research_notification_outbox WHERE status NOT IN ('sent', 'delivered')", ()),
    ),
    "research_runs": (
        ("UPDATE research_runs SET status = 'failed', lease_owner = NULL, lease_until = NULL "
         "WHERE status = 'running'", ()),
    ),
}

_SECRET_CONFIG_FIELD = re.compile(
    r"(?:api.?key|access.?key|private.?key|auth|cookie|credential|headers?|password|proxy|secret|token$|webhook)",
    re.IGNORECASE,
)


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    # Windows junctions can redirect a directory without appearing as symlinks.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _workspace(path: Path) -> Path:
    path = Path(path)
    if not path.name or path.name in {".", ".."}:
        raise BackupError("Select the PanWatch data directory.")
    path = path.parent.resolve(strict=True) / path.name
    if _is_link(path) or (path.exists() and not path.is_dir()):
        raise BackupError("The PanWatch data directory must be a real directory.")
    return path


@contextmanager
def workspace_lock(data_dir: Path) -> Iterator[None]:
    """The local service and offline maintenance must use the same lock."""
    data = _workspace(data_dir)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(data.parent / f".{data.name}.lock", flags, 0o600), "r+b") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise BackupError("The workspace lock must be a regular file.")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                raise BackupError("Close the local PanWatch workspace before continuing.") from exc
            raise
        yield


def _sync(path: Path) -> None:
    flags = os.O_RDONLY
    if os.name == "nt":
        if path.is_dir():
            return
        # Windows requires a writable file handle for fsync.
        flags = os.O_RDWR
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _connect(database: Path, *, readonly: bool = False) -> sqlite3.Connection:
    uri = database.as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _tables(db: sqlite3.Connection) -> set[str]:
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('view', 'trigger')").fetchone():
        raise BackupError("Unexpected views or triggers in PanWatch data.")
    tables = db.execute("PRAGMA table_list").fetchall()
    if any(table[2] in {"virtual", "shadow"} for table in tables):
        raise BackupError("Unexpected virtual tables in PanWatch data.")
    return {table[1] for table in tables if table[2] == "table"}


def _check_database(db: sqlite3.Connection, *, portable: bool = True) -> tuple[set[str], int]:
    tables = _tables(db)
    if not {"schema_migrations", "app_settings", "positions", "accounts", "stocks"} <= tables:
        raise BackupError("This file is not a PanWatch database.")
    version, failed = db.execute(
        "SELECT MAX(version), MAX(CASE WHEN success = 1 THEN 0 ELSE 1 END) FROM schema_migrations"
    ).fetchone()
    if (type(version) is not int or not 1 <= version <= SCHEMA_VERSION
            or (portable and version != SCHEMA_VERSION) or failed):
        raise BackupError("The data schema needs a compatible PanWatch version.")
    if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise BackupError("The PanWatch database is damaged.")
    return tables, version


def _clean_agent_config(value):
    if isinstance(value, dict):
        return {key: _clean_agent_config(item) for key, item in value.items()
                if not _SECRET_CONFIG_FIELD.search(key)}
    if isinstance(value, list):
        return [_clean_agent_config(item) for item in value]
    return value


def _pause_agent_config(db: sqlite3.Connection) -> None:
    for identity, raw in db.execute("SELECT id, config FROM agent_configs").fetchall():
        config = _clean_agent_config(json.loads(raw or "{}"))
        if not isinstance(config, dict):
            config = {}
        if isinstance(config.get("auto_trigger"), dict):
            config["auto_trigger"]["enabled"] = False
        db.execute("UPDATE agent_configs SET config = ? WHERE id = ?",
                   (json.dumps(config, ensure_ascii=False), identity))


def _portable_database(path: Path) -> str:
    with closing(_connect(path)) as db:
        tables, _ = _check_database(db)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA secure_delete=ON")
        with db:
            for table in EPHEMERAL_TABLES:
                if table in tables:
                    db.execute(f'DELETE FROM "{table}"')
            for table, updates in PORTABLE_SQL.items():
                if table in tables:
                    for sql, parameters in updates:
                        db.execute(sql, parameters)
            if "agent_configs" in tables:
                _pause_agent_config(db)
        # Rebuild pages after redaction so the archived DB does not contain
        # credential values left in SQLite free space.
        db.execute("VACUUM")
        avatar = db.execute("SELECT value FROM app_settings WHERE key = 'ui_avatar'").fetchone()
    filename = avatar[0] if avatar and avatar[0] in AVATAR_NAMES else ""
    return f"avatars/{filename}" if filename else ""


def _sqlite_snapshot(database: Path, output: Path) -> None:
    if _is_link(database) or not database.is_file():
        raise BackupError("No PanWatch database exists in this workspace.")
    deadline = time.monotonic() + 60

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise BackupError("SQLite snapshot timed out.")

    with closing(_connect(database, readonly=True)) as source, closing(_connect(output)) as target:
        source.backup(target, pages=128, progress=progress)
        target.execute("PRAGMA journal_mode=DELETE")


def _write_snapshot(data: Path, stage: Path) -> list[str]:
    _sqlite_snapshot(data / DATABASE, stage / DATABASE)
    avatar = _portable_database(stage / DATABASE)
    names = [DATABASE]
    if avatar:
        original = data / avatar
        if _is_link(original.parent) or _is_link(original) or not original.is_file():
            raise BackupError("The configured avatar is unavailable.")
        if original.stat().st_size > FILE_LIMITS[avatar]:
            raise BackupError("The configured avatar exceeds the backup size limit.")
        (stage / avatar).parent.mkdir(mode=0o700)
        shutil.copyfile(original, stage / avatar)
        names.append(avatar)
    return names


def _digest(path: Path) -> dict:
    with path.open("rb") as contents:
        return {"sha256": hashlib.file_digest(contents, "sha256").hexdigest(), "bytes": path.stat().st_size}


def create_backup(data_dir: Path, destination: Path) -> dict:
    """Write a new portable archive. Refuse to replace an existing file."""
    data = _workspace(data_dir)
    destination = Path(destination)
    if destination.resolve().is_relative_to(data):
        raise BackupError("Save the backup outside the PanWatch data directory.")
    with workspace_lock(data), tempfile.TemporaryDirectory(prefix=".backup-", dir=data.parent) as scratch:
        recover_interrupted_restore(data)
        stage = Path(scratch)
        names = _write_snapshot(data, stage)
        files = {name: _digest(stage / name) for name in names}
        if any(not 0 < item["bytes"] <= FILE_LIMITS[name] for name, item in files.items()):
            raise BackupError("The backup exceeds the supported file size.")
        manifest = {
            "format": FORMAT, "version": 1, "schema_version": SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(), "files": files,
            "requires_setup": True, "jobs_paused": True,
        }
        with tempfile.NamedTemporaryFile(prefix=".panwatch-backup-", dir=destination.parent) as output:
            with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
                for name in names:
                    archive.write(stage / name, name)
                archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
            output.flush()
            os.fsync(output.fileno())
            os.link(output.name, destination)
        _sync(destination.parent)
    return manifest


def _extract_archive(archive_path: Path, target: Path) -> dict:
    try:
        with ZipFile(archive_path) as archive:
            members = archive.infolist()
            names = {member.filename for member in members}
            if (len(members) != len(names) or not {MANIFEST, DATABASE} <= names
                    or not names <= {MANIFEST, *FILE_LIMITS}):
                raise BackupError("Unexpected or duplicate files in the backup.")
            for member in members:
                limit = MANIFEST_LIMIT if member.filename == MANIFEST else FILE_LIMITS[member.filename]
                kind = stat.S_IFMT(member.external_attr >> 16)
                if not 0 < member.file_size <= limit or kind not in {0, stat.S_IFREG}:
                    raise BackupError("Unexpected archive file type or size.")
            manifest = json.loads(archive.read(MANIFEST))
            if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                    or type(manifest.get("version")) is not int or manifest["version"] != 1
                    or manifest.get("schema_version") != SCHEMA_VERSION
                    or not isinstance(manifest.get("files"), dict)
                    or set(manifest["files"]) != names - {MANIFEST}):
                raise BackupError("The backup manifest is incompatible.")
            verified = {}
            for name, expected in manifest["files"].items():
                member = archive.getinfo(name)
                if (not isinstance(expected, dict) or type(expected.get("bytes")) is not int
                        or expected["bytes"] != member.file_size):
                    raise BackupError("The backup size does not match its manifest.")
                path = target / name
                path.parent.mkdir(mode=0o700, exist_ok=True)
                with archive.open(member) as source, path.open("xb") as destination:
                    shutil.copyfileobj(source, destination, length=1 << 20)
                verified[name] = _digest(path)
                if verified[name] != expected:
                    raise BackupError("The backup checksum does not match its manifest.")
            with closing(_connect(target / DATABASE, readonly=True)) as db:
                _check_database(db)
            return {
                "format": FORMAT, "version": 1, "schema_version": SCHEMA_VERSION,
                "files": verified,
                "requires_setup": True, "jobs_paused": True,
            }
    except (BadZipFile, UnicodeError, json.JSONDecodeError, sqlite3.DatabaseError, RuntimeError) as exc:
        raise BackupError("The backup archive or database is invalid.") from exc


def inspect_backup(archive: Path, *, scratch_dir: Path | None = None) -> dict:
    """Validate the complete archive before asking the user to replace data."""
    with tempfile.TemporaryDirectory(prefix=".inspect-backup-", dir=scratch_dir) as scratch:
        return _extract_archive(archive, Path(scratch))


def _restore_paths(data: Path, transaction: str) -> tuple[Path, Path]:
    return (data.parent / f".{data.name}.restore-{transaction}",
            data.parent / f"{data.name}.before-restore-{transaction}")


def recover_interrupted_restore(data_dir: Path) -> None:
    """Complete or undo a durable promotion intent while holding the workspace lock."""
    data = _workspace(data_dir)
    journal = data.parent / f".{data.name}.restore.json"
    if not journal.exists():
        return
    if _is_link(journal) or not journal.is_file():
        raise BackupError("The local restore record is invalid.")
    try:
        intent = json.loads(journal.read_bytes())
        transaction = intent["transaction"]
        had_data = intent["had_data"]
        if not isinstance(transaction, str) or not re.fullmatch(r"[0-9a-f]{32}", transaction) or type(had_data) is not bool:
            raise BackupError("The local restore record is invalid.")
    except (TypeError, KeyError, json.JSONDecodeError) as exc:
        raise BackupError("The local restore record is invalid.") from exc
    stage, previous = _restore_paths(data, transaction)
    if any(_is_link(path) or (path.exists() and not path.is_dir()) for path in (stage, previous)):
        raise BackupError("The interrupted restore has unexpected paths.")
    if not data.exists() and had_data:
        if not previous.exists():
            raise BackupError("The interrupted restore needs its original data directory.")
        os.replace(previous, data)
    elif had_data and not stage.exists() and not previous.exists():
        raise BackupError("The interrupted restore needs its recovery directory.")
    if stage.exists():
        shutil.rmtree(stage)
    _sync(data.parent)
    journal.unlink()
    _sync(data.parent)


def _promote(data: Path, stage: Path, previous: Path, transaction: str) -> str | None:
    journal = data.parent / f".{data.name}.restore.json"
    if previous.exists() or _is_link(previous):
        raise BackupError("A recovery directory with this identity already exists.")
    for path in stage.rglob("*"):
        _sync(path)
    _sync(stage)
    had_data = data.exists()
    with tempfile.NamedTemporaryFile(prefix=".restore-intent-", dir=data.parent, delete=False) as intent:
        intent.write(json.dumps({"transaction": transaction, "had_data": had_data}).encode("utf-8"))
        intent.flush()
        os.fsync(intent.fileno())
    os.replace(intent.name, journal)
    _sync(data.parent)
    try:
        if had_data:
            os.replace(data, previous)
            _sync(data.parent)
        os.replace(stage, data)
        _sync(data.parent)
    except BaseException:
        recover_interrupted_restore(data)
        raise
    journal.unlink()
    _sync(data.parent)
    return str(previous) if had_data else None


@contextmanager
def _restore_stage(data: Path):
    journal = data.parent / f".{data.name}.restore.json"
    with workspace_lock(data):
        recover_interrupted_restore(data)
        transaction = uuid4().hex
        stage, previous = _restore_paths(data, transaction)
        stage.mkdir(mode=0o700)
        try:
            yield stage, previous, transaction
        finally:
            if stage.exists() and not journal.exists():
                shutil.rmtree(stage)


def restore_backup(data_dir: Path, archive: Path, *, prepare: Callable[[Path], None] | None = None) -> dict:
    """Restore offline, running optional migration/health checks on staged data."""
    data = _workspace(data_dir)
    with _restore_stage(data) as (stage, previous, transaction):
        summary = _extract_archive(archive, stage)
        avatar = _portable_database(stage / DATABASE)
        if avatar and not (stage / avatar).is_file():
            raise BackupError("The backup is missing its configured avatar.")
        if prepare is not None:
            prepare(stage)
        with closing(_connect(stage / DATABASE, readonly=True)) as db:
            _check_database(db)
        recovery = _promote(data, stage, previous, transaction)
    return {**summary, "recovery_directory": recovery}


_REBUILDABLE = {
    "cache", "chart-cache", "font-cache", "playwright", "stock_list_cache.json", "ca-bundle.pem", "fontconfig.xml",
    f"{DATABASE}-wal", f"{DATABASE}-shm", f"{DATABASE}-journal",
}


def _copy_checkpoint_files(source: Path, target: Path, *, snapshot: bool) -> dict:
    """Copy regular durable files into a private directory, without following links."""
    def inaccessible(error):
        raise error

    inventory = {}
    for parent, directories, names in os.walk(source, onerror=inaccessible):
        origin = Path(parent)
        if snapshot and origin == source:
            directories[:] = [name for name in directories if name not in _REBUILDABLE]
            names = [name for name in names if name not in _REBUILDABLE and not name.startswith(f"{DATABASE}.bak.")]
        for name in directories:
            path = origin / name
            if _is_link(path):
                raise BackupError("A recovery directory cannot contain symbolic links or directory junctions.")
            (target / path.relative_to(source)).mkdir(mode=0o700)
        for name in names:
            path = origin / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise BackupError("A recovery directory can only contain regular files.")
            relative = path.relative_to(source)
            output = target / relative
            if snapshot and relative.as_posix() == DATABASE:
                _sqlite_snapshot(path, output)
            else:
                shutil.copyfile(path, output)
            output.chmod(0o600)
            _sync(output)
            inventory[relative.as_posix()] = _digest(output)
        _sync(target / origin.relative_to(source))
    return inventory


def create_upgrade_checkpoint(data_dir: Path) -> dict:
    """Keep a same-volume private copy before a signed application replacement."""
    data = _workspace(data_dir)
    with workspace_lock(data):
        recover_interrupted_restore(data)
        if not data.exists():
            return {"recovery_directory": None, "schema_version": None}
        transaction = uuid4().hex
        checkpoint = data.parent / f"{data.name}.upgrade-{transaction}"
        if checkpoint.exists() or _is_link(checkpoint):
            raise BackupError("An upgrade checkpoint with this identity already exists.")
        with tempfile.TemporaryDirectory(prefix=".upgrade-checkpoint-", dir=data.parent) as temporary:
            staged = Path(temporary) / transaction
            payload = staged / "data"
            payload.mkdir(mode=0o700, parents=True)
            staged.chmod(0o700)
            files = _copy_checkpoint_files(data, payload, snapshot=True)
            schema = None
            if DATABASE in files:
                with closing(_connect(payload / DATABASE, readonly=True)) as db:
                    _, schema = _check_database(db, portable=False)
            metadata = staged / MANIFEST
            metadata.write_text(json.dumps({
                "format": CHECKPOINT_FORMAT, "version": 1, "transaction": transaction,
                "schema_version": schema, "files": files,
            }), encoding="utf-8")
            metadata.chmod(0o600)
            _sync(metadata)
            _sync(staged)
            os.rename(staged, checkpoint)
            _sync(data.parent)
    return {"recovery_directory": str(checkpoint), "schema_version": schema}


def restore_upgrade_checkpoint(data_dir: Path, checkpoint: Path) -> dict:
    """Restore a validated local upgrade checkpoint, retaining the replaced data."""
    data = _workspace(data_dir)
    checkpoint = Path(checkpoint)
    pattern = re.escape(f"{data.name}.upgrade-") + r"([0-9a-f]{32})"
    match = re.fullmatch(pattern, checkpoint.name)
    if checkpoint.parent.resolve() != data.parent or match is None:
        raise BackupError("Select a local PanWatch upgrade checkpoint.")
    checkpoint = data.parent / checkpoint.name
    for path in (checkpoint, checkpoint / "data", checkpoint / MANIFEST):
        if _is_link(path) or not path.exists():
            raise BackupError("The local PanWatch upgrade checkpoint is incomplete.")
        info = path.stat()
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise BackupError("The local upgrade checkpoint must be private to this account.")
    if not (checkpoint / "data").is_dir() or not (checkpoint / MANIFEST).is_file():
        raise BackupError("The local PanWatch upgrade checkpoint is incomplete.")
    try:
        metadata = json.loads((checkpoint / MANIFEST).read_bytes())
        if (metadata["format"] != CHECKPOINT_FORMAT or metadata["version"] != 1
                or metadata["transaction"] != match[1] or not isinstance(metadata["files"], dict)):
            raise BackupError("The local upgrade checkpoint manifest is invalid.")
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise BackupError("The local upgrade checkpoint manifest is invalid.") from exc
    with _restore_stage(data) as (stage, previous, transaction):
        inventory = _copy_checkpoint_files(checkpoint / "data", stage, snapshot=False)
        if inventory != metadata["files"]:
            raise BackupError("The local upgrade checkpoint checksum does not match its manifest.")
        schema = None
        if DATABASE in inventory:
            with closing(_connect(stage / DATABASE, readonly=True)) as db:
                _, schema = _check_database(db, portable=False)
        if schema != metadata["schema_version"]:
            raise BackupError("The local upgrade checkpoint schema does not match its manifest.")
        recovery = _promote(data, stage, previous, transaction)
    return {"recovery_directory": recovery, "schema_version": schema}
