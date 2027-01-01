"""Observe exact backup guards on owned NTFS directory junction fixtures."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from diagnose import PRODUCTION, data_backup, seed

MARKER = b"owned synthetic marker\n"
NONCE = "a" * 32
MOUNT_POINT_REPARSE_TAG = 0xA0000003


def make_junction(link: Path, target: Path):
    target.mkdir()
    (target / "marker.txt").write_bytes(MARKER)
    process = subprocess.run([os.environ["COMSPEC"], "/D", "/C", "mklink", "/J", str(link), str(target)],
                             capture_output=True, check=False)
    if process.returncode != 0:
        raise RuntimeError(f"Fixture mklink /J returned {process.returncode}")
    entry = link.lstat()
    attributes = entry.st_file_attributes
    tag = entry.st_reparse_tag
    if not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or tag != MOUNT_POINT_REPARSE_TAG:
        raise RuntimeError("Owned fixture is not an NTFS directory junction")
    return {"python_is_symlink": link.is_symlink(), "python_is_dir": link.is_dir(),
            "reparse_attribute": True, "reparse_tag": f"0x{tag:08x}"}


def workspace(root):
    link, target = root / "workspace", root / "owned-workspace-target"
    entry = make_junction(link, target)
    observed = record(lambda: data_backup._workspace(link))
    return {"entry": entry, "workspace_guard": observed, "target_unchanged": intact(target)}


def checkpoint(root):
    active = root / "checkpoint-workspace"
    seed(active, 321)
    avatars = active / "avatars"
    avatars.mkdir()
    link, target = avatars / "outside", root / "owned-checkpoint-target"
    entry = make_junction(link, target)
    observed = record(lambda: data_backup.create_upgrade_checkpoint(active))
    folders = list(root.glob("checkpoint-workspace.upgrade-*"))
    copied = len(folders) == 1 and (folders[0] / "data/avatars/outside/marker.txt").is_file()
    reparse = len(folders) == 1 and is_reparse(folders[0] / "data/avatars/outside")
    return {"entry": entry, "checkpoint": observed, "followed_junction_and_copied_marker": copied,
            "copied_entry_is_reparse": reparse, "target_unchanged": intact(target)}


def recover(root, which):
    active = root / f"recover-{which}"
    if which == "stage":
        seed(active, 322)
    stage, old = data_backup._restore_paths(active, NONCE)
    link = stage if which == "stage" else old
    target = root / f"owned-recovery-{which}-target"
    entry = make_junction(link, target)
    journal = root / f".{active.name}.restore.json"
    journal.write_text(json.dumps({"transaction": NONCE, "had_data": True}), encoding="utf-8")
    observed = record(lambda: data_backup.recover_interrupted_restore(active))
    return {"entry": entry, "recovery": observed, "active_is_reparse": is_reparse(active),
            "active_sees_marker": (active / "marker.txt").is_file(), "journal_exists": journal.exists(),
            "fixture_link_still_exists": link.exists(), "target_unchanged": intact(target)}


def record(operation):
    try:
        operation()
    except data_backup.BackupError as error:
        return {"result": "REJECTED", "error": str(error)}
    except OSError as error:
        return {"result": "OS_ERROR", "errno": error.errno, "winerror": getattr(error, "winerror", None)}
    return {"result": "ACCEPTED"}


def is_reparse(path):
    return path.exists() and bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def intact(target):
    return (target / "marker.txt").read_bytes() == MARKER


def main():
    if os.name != "nt" or len(sys.argv) != 3:
        sys.exit("Run this diagnostic on synthetic Windows NTFS scratch inside the QA job.")
    root = Path(sys.argv[1]).resolve()
    root.mkdir()
    result = {
        "role": "windows-server-x64-directory-junction-diagnostic",
        "baseline_production_commit": PRODUCTION,
        "source_commit": os.environ["PANWATCH_NTFS_SOURCE_COMMIT"],
        "python": sys.version.split()[0],
        "workspace_path": workspace(root),
        "checkpoint_path": checkpoint(root),
        "interrupted_restore_stage": recover(root, "stage"),
        "interrupted_restore_previous": recover(root, "previous"),
    }
    print(json.dumps(result, indent=2))
    Path(sys.argv[2]).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    workspace_result = result["workspace_path"]
    checkpoint_result = result["checkpoint_path"]
    recoveries = (result["interrupted_restore_stage"], result["interrupted_restore_previous"])
    if (workspace_result["workspace_guard"]["result"] != "REJECTED" or not workspace_result["target_unchanged"]
            or checkpoint_result["checkpoint"]["result"] != "REJECTED"
            or checkpoint_result["followed_junction_and_copied_marker"] or not checkpoint_result["target_unchanged"]
            or any(item["recovery"]["result"] != "REJECTED" or not item["journal_exists"]
                   or not item["fixture_link_still_exists"] or not item["target_unchanged"]
                   or item["active_is_reparse"] or item["active_sees_marker"] for item in recoveries)):
        sys.exit("A directory junction was not rejected safely.")


if __name__ == "__main__":
    main()
