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
    if platform == "windows":
        config = json.loads((output / "tauri.windows.conf.json").read_bytes())
        windows = config["bundle"]["windows"]
        assert windows["webviewInstallMode"]["type"] == "downloadBootstrapper"
        assert windows["nsis"]["installerHooks"] == f"{edition}-install.nsh"
        assert (output / windows["nsis"]["installerHooks"]).is_file()


def test_stage_rejects_lite_with_backend(tmp_path, shared_frontend):
    frontend, identity = shared_frontend
    output = tmp_path / "launcher"
    result = stage(
        "--platform", "windows", "--edition", "lite", "--frontend-dist", frontend,
        "--frontend-manifest", identity, "--backend", tmp_path / "frozen", "--output", output, check=False,
    )
    assert result.returncode and "Only the Full edition takes a frozen backend" in result.stderr
    assert not output.exists()
