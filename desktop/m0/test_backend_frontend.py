from pathlib import Path
import sys

import pytest

from desktop.m0.backend import resolve_frontend


@pytest.fixture
def installation(tmp_path):
    resources = tmp_path / "PanWatch"
    executable = resources / "backend" / "panwatch-m0.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    frontend = resources / "static"
    frontend.mkdir()
    (frontend / "index.html").touch()
    return executable, frontend


def test_installed_frontend_accepts_the_same_directory_under_an_alias(tmp_path, installation):
    executable, frontend = installation
    if sys.platform == "win32":
        alias = Path("\\\\?\\" + str(frontend))
    else:
        alias = tmp_path / "launcher-alias"
        alias.symlink_to(frontend, target_is_directory=True)
    assert resolve_frontend(alias, executable).samefile(frontend)


def test_installed_frontend_rejects_another_directory(tmp_path, installation):
    executable, _ = installation
    other = tmp_path / "other"
    other.mkdir()
    (other / "index.html").touch()
    with pytest.raises(ValueError, match="must use its installed frontend"):
        resolve_frontend(other, executable)


def test_installed_frontend_rejects_a_link_outside_bundle(tmp_path, installation):
    executable, frontend = installation
    other = tmp_path / "outside"
    frontend.rename(other)
    try:
        frontend.symlink_to(other, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Creating directory symlinks is unavailable: {error}")
    with pytest.raises(ValueError, match="must use its installed frontend"):
        resolve_frontend(frontend, executable)
