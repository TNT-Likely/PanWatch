"""Exercise the installed Windows RC7 gateway and a separate synthetic cloud."""

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile


REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "desktop/m0"))
import test_desktop_scheduled_alert as fixture


SOURCE = "1f5138790b782267ef62cd68be55a56ed27422aa"
VERSION = "0.27.1-rc.7"
BUILD_RUN = 53099616086
WINDOWS_ARTIFACT = 18386077400
BACKEND_DIGEST = "3004ed25cb8e80392bd111d2954c097ea019a181a1e471da51cd5b3639804de7"
SYSTEM_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def persisted_state(path, rule_id, notification_id):
    # Both gateways and the cloud have exited. Inspect SQLite without creating side files.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as database:
        rule_count = database.execute("SELECT count(*) FROM price_alert_rules WHERE id=? AND name=?",
                                      (rule_id, fixture.RULE)).fetchone()[0]
        hit_count = database.execute("SELECT count(*) FROM price_alert_hits WHERE rule_id=?",
                                     (rule_id,)).fetchone()[0]
        notices = database.execute("SELECT id FROM notification_events WHERE event_type='price_alert_hit'").fetchall()
        active_channels = database.execute("SELECT count(*) FROM notify_channels WHERE enabled=1").fetchone()[0]
    assert rule_count == hit_count == 1
    assert notices == [(notification_id,)]
    assert active_channels == 0
    return {"rules": rule_count, "hits": hit_count, "notifications": len(notices), "enabled_user_channels": active_channels}


def exercise(args, backend):
    launches = {}
    launch = fixture.launch
    make_ca = fixture.make_ca
    fixture.VERSION = VERSION
    fixture.make_ca = lambda directory, _unused: make_ca(directory, str(args.openssl))
    home = args.work / "empty-home"
    home.mkdir()

    @contextmanager
    def launch_with_windows_environment(command, log, environment, **options):
        child_env = {**environment, **{key: os.environ[key] for key in SYSTEM_ENV if key in os.environ},
                     "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
                     "TEMP": str(home), "TMP": str(home), "PYTHONUTF8": "1"}
        with launch(command, log, child_env, **options) as (url, process):
            launches[log.stem] = {"pid": process.pid}
            yield url, process
        launches[log.stem]["exit_code"] = process.returncode

    fixture.launch = launch_with_windows_environment
    with tempfile.TemporaryDirectory(prefix="tls-", dir=args.work) as tls:
        proof = fixture.exercise(args.work, Path(tls), None, [str(backend)])
    assert set(launches) == {"remote", "desktop-before", "desktop-reopened"}
    assert len({row["pid"] for row in launches.values()}) == 3
    assert all(row["exit_code"] == 0 for row in launches.values())
    proof["processes"] = launches
    proof["sqlite_after_cloud_shutdown"] = persisted_state(
        args.work / "remote-data/panwatch.db", proof["remote_rule_id"], proof["notification_id"])
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("install", "metadata", "provenance", "work", "receipt", "openssl"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    assert os.name == "nt"
    metadata = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
    provenance = json.loads(args.provenance.read_text(encoding="utf-8-sig"))
    assert metadata["source_commit"] == provenance["source_commit"] == SOURCE
    assert metadata["version"] == VERSION and metadata["arch"] == "x86_64"
    assert provenance["build_run_id"] == BUILD_RUN and provenance["artifacts"]["windows"]["id"] == WINDOWS_ARTIFACT
    backend = args.install / "backend/panwatch-m0.exe"
    assert metadata["backend_sha256"] == digest(backend) == BACKEND_DIGEST
    args.work.mkdir(parents=True)
    proof = exercise(args, backend)
    assert proof["bundled_ui_sha256"] == digest(args.install / "backend/_internal/static/index.html")
    proof.update(source_commit=SOURCE, version=VERSION, build_run_id=BUILD_RUN, windows_artifact_id=WINDOWS_ARTIFACT,
                 windows_backend_sha256=BACKEND_DIGEST, platform="Windows Server x64 installed frozen remote gateway")
    args.receipt.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
