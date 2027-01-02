import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest


STAGE = Path(__file__).with_name("stage_launcher.py")
SOURCE = "b" * 40


def stage(*args, check=True):
    return subprocess.run(
        [
            sys.executable, str(STAGE), "--source-commit", SOURCE, "--version", "0.2.0-rc.1",
            "--server-compatibility-version", "0.27.0", *map(str, args),
        ],
        check=check,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def shared_frontend(tmp_path):
    frontend = tmp_path / "dist"
    frontend.mkdir()
    (frontend / "index.html").write_text("<!doctype html><title>Shared UI</title>", encoding="utf-8")
    identity = tmp_path / "identity.json"
    stage("--frontend-dist", frontend, "--output", identity)
    return frontend, identity


@pytest.mark.parametrize("platform,edition", [("macos", "lite"), ("windows", "lite"), ("macos", "full"), ("windows", "full")])
def test_stage_keeps_one_frontend_and_edition_specific_resources(tmp_path, shared_frontend, platform, edition):
    frontend, identity = shared_frontend
    output = tmp_path / "launcher"
    args = ["--platform", platform, "--edition", edition, "--frontend-dist", frontend, "--frontend-manifest", identity]
    if edition == "full":
        backend = tmp_path / "frozen"
        duplicate = backend / "_internal/static"
        duplicate.mkdir(parents=True)
        (duplicate / "index.html").write_bytes((frontend / "index.html").read_bytes())
        executable = "panwatch-m0.exe" if platform == "windows" else "panwatch-m0"
        (backend / executable).touch()
        args += ["--backend", backend]
    stage(*args, "--output", output)

    staged = output / "stage"
    assert (staged / "static/index.html").read_bytes() == (frontend / "index.html").read_bytes()
    assert not (staged / "panwatch-m0/_internal/static").exists()
    assert (staged / "panwatch-m0").is_dir() == (edition == "full")
    assert (staged / "edition").read_text() == edition
    styles = (output / "bootstrap/panwatch-theme.css").read_text(encoding="utf-8")
    assert styles.count("--primary:") == 2
    assert "@media (prefers-color-scheme: dark)" in styles
    assert (output / "bootstrap/panwatch-mark.png").is_file()
    assert json.loads((staged / "identity.json").read_bytes()) == {
        **json.loads(identity.read_bytes()), "candidate": f"{platform}-desktop", "edition": edition,
    }
    resources = json.loads((output / "tauri.conf.json").read_bytes())["bundle"]["resources"]
    inventories = staged / "ui-manifests"
    if platform == "windows":
        config = json.loads((output / "tauri.windows.conf.json").read_bytes())
        windows = config["bundle"]["windows"]
        assert windows["webviewInstallMode"]["type"] == "downloadBootstrapper"
        assert windows["nsis"]["installerHooks"] == f"{edition}-install.nsh"
        hook = (output / windows["nsis"]["installerHooks"]).read_text(encoding="utf-8")
        assert "--prune-legacy-files" in hook.split("!macro NSIS_HOOK_POSTINSTALL")[1]
        assert resources["stage/ui-manifests/"] == "ui-manifests/"
        digest = json.loads(identity.read_bytes())["frontend_sha256"]
        assert list(inventories.iterdir()) == [inventories / f"{digest}.sha256"]
        contents = (inventories / f"{digest}.sha256").read_bytes()
        checksum = hashlib.sha256((frontend / "index.html").read_bytes()).hexdigest()
        assert contents == f"{checksum}  index.html\n".encode()
        assert hashlib.sha256(contents).hexdigest() == digest
    else:
        assert "stage/ui-manifests/" not in resources
        assert not inventories.exists()


def test_pre_inventory_frontends_match_the_published_release_identities():
    snapshots = {}
    for version, expected in {
        "0.2.0": "45aaa05f774e6b44283ba39250ee1c310f735a6354481c9fd7377293cc412308",
        "0.2.1": "4c24b9607a9ae7b7a9c4898055d95b167395815f1c056539aba64958784ead81",
    }.items():
        inventory = (STAGE.parent / "launcher" / f"frontend-{version}.sha256").read_bytes()
        assert hashlib.sha256(inventory).hexdigest() == expected
        snapshots[version] = {line.split("  ", 1)[1] for line in inventory.decode().splitlines()}
    obsolete = snapshots["0.2.0"] - snapshots["0.2.1"]
    assert len(obsolete) == 73
    assert sum(path.endswith(".js") for path in obsolete) == 72
    assert sum(path.endswith(".css") for path in obsolete) == 1


def test_windows_rejects_names_the_cleanup_cannot_safely_match(tmp_path, shared_frontend):
    frontend, _ = shared_frontend
    (frontend / "ALIAS~1.js").write_bytes(b"unsafe alias")
    identity = tmp_path / "changed.json"
    stage("--frontend-dist", frontend, "--output", identity)
    result = stage(
        "--platform", "windows", "--edition", "lite", "--frontend-dist", frontend,
        "--frontend-manifest", identity, "--output", tmp_path / "launcher", check=False,
    )
    assert result.returncode and "Invalid Windows frontend resource" in result.stderr


def test_stage_rejects_lite_with_backend(tmp_path, shared_frontend):
    frontend, identity = shared_frontend
    output = tmp_path / "launcher"
    result = stage(
        "--platform", "windows", "--edition", "lite", "--frontend-dist", frontend,
        "--frontend-manifest", identity, "--backend", tmp_path / "frozen", "--output", output, check=False,
    )
    assert result.returncode and "Only the Full edition takes a frozen backend" in result.stderr
    assert not output.exists()


def test_full_cleanup_protects_reintroduced_files_even_with_different_case(tmp_path, shared_frontend):
    frontend, identity = shared_frontend
    backend = tmp_path / "frozen"
    current = backend / "_internal/Native/EDIT.DLL"
    current.parent.mkdir(parents=True)
    current.touch()
    (backend / "panwatch-m0.exe").touch()
    output = tmp_path / "launcher"
    stage(
        "--platform", "windows", "--edition", "full", "--frontend-dist", frontend,
        "--frontend-manifest", identity, "--backend", backend, "--output", output,
    )
    manifest = "retired-0.1.0.txt"
    original = (STAGE.parent / "launcher" / manifest).read_text().splitlines()
    paths = {line.split(" ", 2)[2].casefold() for line in original}
    assert len(original) == len(paths) == 522
    assert sum(int(line.split(" ", 2)[1]) for line in original) == 406_983_290
    assert "native/edit.dll" in paths
    staged = (output / manifest).read_text().splitlines()
    assert staged == [line for line in original if not line.endswith(" native/edit.dll")]
    assert (output / "stage/panwatch-m0/_internal/Native/EDIT.DLL").is_file()


@pytest.mark.parametrize("name", ["../settings", "/outside", r"..\outside", "C:/outside", "file:stream"])
def test_cleanup_rejects_unsafe_manifest_paths(tmp_path, name):
    from desktop.m0.stage_launcher import filter_retired_files

    (tmp_path / "retired-0.1.0.txt").write_text(f"{'0' * 64} 0 {name}\n")
    with pytest.raises(ValueError, match="Invalid retired"):
        filter_retired_files(tmp_path, tmp_path / "internal")
