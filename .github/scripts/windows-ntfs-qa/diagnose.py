"""Reproduce the source backup filesystem calls with synthetic NTFS files."""

import hashlib
import json
import os
import platform
from pathlib import Path
import sqlite3
import sys
import tempfile
from contextlib import closing
from zipfile import ZIP_DEFLATED, ZipFile

PRODUCTION = "48e0ef3bf33b8f1281c3d40a531f8d8c15fe6b82"
source_module_root = os.environ.get("PANWATCH_NTFS_SOURCE_PATH", str(Path(__file__).resolve().parents[3] / "desktop/m0"))
sys.path.insert(0, source_module_root)
import data_backup


def seed(directory, marker):
    directory.mkdir()
    with closing(sqlite3.connect(directory / data_backup.DATABASE)) as db:
        db.executescript(f"""
            CREATE TABLE schema_migrations (version INTEGER, success INTEGER);
            INSERT INTO schema_migrations VALUES ({data_backup.SCHEMA_VERSION}, 1);
            CREATE TABLE app_settings (key TEXT, value TEXT);
            CREATE TABLE positions (id INTEGER, quantity REAL);
            CREATE TABLE accounts (id INTEGER);
            CREATE TABLE stocks (id INTEGER);
            INSERT INTO positions VALUES (1, {marker});
        """)
        db.commit()


def make_fixture_archive(database, destination):
    payload = database.read_bytes()
    metadata = {
        "format": data_backup.FORMAT,
        "version": 1,
        "schema_version": data_backup.SCHEMA_VERSION,
        "files": {
            data_backup.DATABASE: {"sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)},
        },
        "requires_setup": True,
        "jobs_paused": True,
    }
    with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        archive.writestr(data_backup.DATABASE, payload)
        archive.writestr(data_backup.MANIFEST, json.dumps(metadata))


def measure(root):
    result = {}

    def observe(name, action):
        try:
            action()
        except OSError as error:
            result[name] = {"status": "OS_ERROR", "exception": type(error).__name__,
                            "errno": error.errno, "winerror": getattr(error, "winerror", None)}
        except data_backup.BackupError as error:
            result[name] = {"status": "BACKUP_ERROR", "exception": type(error).__name__, "message": str(error)}
        else:
            result[name] = {"status": "PASS"}

    def link_while_named_file_is_open():
        with tempfile.NamedTemporaryFile(dir=root) as stream:
            stream.write(b"synthetic fixture")
            stream.flush()
            os.link(stream.name, root / "open-delete-on-close-linked.bin")

    def finish_closed_file_link():
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            stream.write(b"synthetic fixture")
            original = Path(stream.name)
        os.link(original, root / "closed-linked.bin")

    def fsync(regular, mode):
        descriptor = os.open(regular, mode)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    regular = root / "regular.bin"
    regular.write_bytes(b"synthetic fixture")
    observe("cpython_link_open_named_temporary_file", link_while_named_file_is_open)
    observe("cpython_link_closed_regular_file", finish_closed_file_link)
    observe("cpython_fsync_read_only", lambda: fsync(regular, os.O_RDONLY))
    observe("cpython_fsync_read_write", lambda: fsync(regular, os.O_RDWR))
    observe("source_sync_regular_file", lambda: data_backup._sync(regular))

    source, target = root / "source workspace", root / "target workspace"
    seed(source, 321)
    seed(target, 322)
    database = target / data_backup.DATABASE
    original = hashlib.sha256(database.read_bytes()).hexdigest()
    fixture_archive = root / "independent fixture.zip"
    make_fixture_archive(source / data_backup.DATABASE, fixture_archive)
    observe("source_create_backup", lambda: data_backup.create_backup(source, root / "source export.zip"))
    observe("source_inspect_independent_archive", lambda: data_backup.inspect_backup(fixture_archive))
    observe("source_restore_independent_archive", lambda: data_backup.restore_backup(target, fixture_archive))
    result["restore_target_unchanged"] = database.is_file() and hashlib.sha256(database.read_bytes()).hexdigest() == original
    observe("source_create_upgrade_checkpoint", lambda: data_backup.create_upgrade_checkpoint(source))
    return result


if __name__ == "__main__":
    if len(sys.argv) != 3 or platform.system() != "Windows" or platform.machine() != "AMD64":
        sys.exit("Run the diagnostic under Windows x64 CPython with work and output paths.")
    if platform.python_implementation() != "CPython" or platform.python_version() != "3.11.16":
        sys.exit("This diagnostic expects the same CPython version as the Windows candidate.")
    work = Path(sys.argv[1]).resolve()
    work.mkdir()
    results = {
        "role": "windows-server-x64-ntfs-diagnostic",
        "production_commit": os.environ.get("PANWATCH_NTFS_SOURCE_COMMIT", PRODUCTION),
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "sqlite_version": sqlite3.sqlite_version,
        "windows_build": sys.getwindowsversion().build,
        "source_module_sha256": hashlib.sha256(Path(data_backup.__file__).read_bytes()).hexdigest(),
        "source_module_lf_sha256": hashlib.sha256(Path(data_backup.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "checks": measure(work),
    }
    print(json.dumps(results, indent=2))
    Path(sys.argv[2]).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
