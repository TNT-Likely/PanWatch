"""Fetch the two pinned executables needed by Desktop Full's chart collector."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
import hashlib
import logging
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import ssl
import stat
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener
from zipfile import ZipFile

import certifi

LOGGER = logging.getLogger(__name__)
_INSTALL_LOCK = Lock()


@dataclass(frozen=True)
class Archive:
    url: str
    size: int
    sha256: str


Progress = Callable[[Archive, int], None]


class MissingComponents(RuntimeError):
    """An offline inspection found no usable installation."""


@dataclass(frozen=True)
class Runtime:
    platform: str
    extension: str
    wheel: Archive
    shell: Archive
    tree_sha256: str

    @property
    def node(self) -> str:
        return "node" + self.extension

    @property
    def browser(self) -> str:
        return "browser/chrome-headless-shell" + self.extension


# The Python bindings and JS driver package are frozen with the service. Only the
# matching Node binary is read from the official wheel, never Python or JS code.
PLAYWRIGHT_VERSION = "1.57.0"
RUNTIMES = {
    ("darwin", "arm64"): Runtime(
        "mac-arm64", "",
        Archive(
            "https://files.pythonhosted.org/packages/8b/04/ef95b67e1ff59c080b2effd1a9a96984d6953f667c91dfe9d77c838fc956/"
            "playwright-1.57.0-py3-none-macosx_11_0_arm64.whl",
            40_775_575, "a4a9d65027bce48eeba842408bcc1421502dfd7e41e28d207e94260fa93ca67e",
        ),
        Archive(
            "https://cdn.playwright.dev/builds/chromium/1200/chromium-headless-shell-mac-arm64.zip",
            94_059_720, "e1620402b69716fa17e38e394c34121ac64c054251803cb13dde58458136e03c",
        ),
        "4e59b6bebb45af9fdda86fc2b31fa3f4e2cbfc862b2ff503bb5ec4706ae8b412",
    ),
    ("win32", "amd64"): Runtime(
        "win64", ".exe",
        Archive(
            "https://files.pythonhosted.org/packages/58/d4/dcdfd2a33096aeda6ca0d15584800443dd2be64becca8f315634044b135b/"
            "playwright-1.57.0-py3-none-win_amd64.whl",
            36_553_864, "6caefb08ed2c6f29d33b8088d05d09376946e49a73be19271c8cd5384b82b14c",
        ),
        Archive(
            "https://cdn.playwright.dev/builds/chromium/1200/chromium-headless-shell-win64.zip",
            112_400_590, "3b08b20d099466704d036d27d0d86507fa5a9a616ecafbc704632f5bb3898379",
        ),
        "f1bf36265ea5465fea0ed1aea03e85d39ccb2a828c4a8e636292fa80d8082ee7",
    ),
}


def _runtime_key() -> tuple[str, str]:
    if sys.platform == "win32":
        # platform.machine() can be empty in an isolated Windows environment.
        # Match the packaged interpreter's build target, even under emulation.
        import sysconfig

        return sys.platform, sysconfig.get_platform().removeprefix("win-")
    return sys.platform, platform.machine().lower()


class _HTTPSOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Insecure chart component redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(archive: Archive, path: Path, progress: Progress | None = None) -> None:
    if urlsplit(archive.url).scheme != "https":
        raise ValueError("Chart downloads require HTTPS")
    # PyInstaller does not supply an OpenSSL default trust directory on every
    # target. Keep system / configured CA roots and add the frozen CA bundle.
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    opener = build_opener(_HTTPSOnly, HTTPSHandler(context=context))
    for attempt in range(2):
        try:
            deadline = time.monotonic() + 150
            digest = hashlib.sha256()
            if progress:
                progress(archive, 0)
            with opener.open(archive.url, timeout=25) as response, path.open("wb") as output:
                while block := response.read1(256 * 1024):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Chart component download timed out")
                    if output.tell() + len(block) > archive.size:
                        raise ValueError("Chart component exceeds the expected size")
                    output.write(block)
                    digest.update(block)
                    if progress:
                        progress(archive, output.tell())
                if output.tell() != archive.size:
                    raise ConnectionError("Incomplete chart download")
            if digest.hexdigest() != archive.sha256:
                raise ValueError("Chart component digest mismatch")
            return
        except (URLError, TimeoutError, ConnectionError) as error:
            if attempt or isinstance(getattr(error, "reason", None), ssl.SSLError):
                raise
            if isinstance(error, HTTPError) and error.code not in (408, 429, 500, 502, 503, 504):
                raise
            time.sleep(1)


def _extract(runtime: Runtime, staging: Path, target: Path, progress: Progress | None) -> None:
    # The browser and driver are distributed by independent hosts. Overlap
    # their first-use requests, and let both finish before cleaning up on error.
    with ThreadPoolExecutor(max_workers=2) as workers:
        shell_download = workers.submit(_download, runtime.shell, staging / "shell.zip", progress)
        _download(runtime.wheel, staging / "wheel.zip", progress)
        shell_download.result()
    with ZipFile(staging / "wheel.zip") as wheel, wheel.open(f"playwright/driver/{runtime.node}") as node:
        with (target / runtime.node).open("xb") as output:
            shutil.copyfileobj(node, output)
    with ZipFile(staging / "shell.zip") as shell:
        for member in shell.infolist():
            name = member.filename
            if not name.startswith(f"chrome-headless-shell-{runtime.platform}/") or any(
                char in name for char in ("\\", ":")
            ) or ".." in PurePosixPath(name).parts or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError("Invalid chart component path")
            if member.is_dir():
                continue
            path = target.joinpath("browser", *PurePosixPath(name).parts[1:])
            path.parent.mkdir(parents=True, exist_ok=True)
            with shell.open(member) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)
    for executable in (runtime.node, runtime.browser):
        (target / executable).chmod(0o700)


def _checked_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Chart cache cannot contain links")
    return info


def _tree_sha256(root: Path, *, allow_windows_log: bool = False) -> str:
    """Bind all component paths and contents, including native libraries."""
    pending = [root]
    files = []
    while pending:
        item = pending.pop()
        info = _checked_stat(item)
        name = item.relative_to(root).as_posix()
        # On some Windows hosts Chromium writes this file beside the running
        # headless shell. It must never mask links, other files or archive entries.
        if allow_windows_log and name == "browser/debug.log":
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Invalid browser debug log")
            continue
        if stat.S_ISDIR(info.st_mode):
            pending.extend(item.iterdir())
        elif stat.S_ISREG(info.st_mode):
            files.append(name)
        else:
            raise ValueError("Invalid chart component entry")
    digest = hashlib.sha256()
    for name in sorted(files):
        with (root / name).open("rb") as stream:
            digest.update(name.encode() + b"\0" + hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _verified(root: Path, runtime: Runtime, *, installed: bool = False) -> bool:
    allow_log = installed and runtime.platform == "win64"
    return (
        root.exists() and _tree_sha256(root, allow_windows_log=allow_log) == runtime.tree_sha256
        and all(os.access(root / name, os.X_OK) for name in (runtime.node, runtime.browser))
    )


def ensure_chart_runtime(cache: Path, *, offline: bool = False, progress: Progress | None = None) -> Path:
    """Verify before every launch. A cold cache is populated only when requested."""
    runtime = RUNTIMES.get(_runtime_key())
    if runtime is None:
        raise RuntimeError("Unsupported desktop chart platform")
    target = cache / f"pw-{PLAYWRIGHT_VERSION}-{runtime.platform}"
    # Each production workspace already has a process lock. Concurrent screenshot
    # tasks share this lock and never observe the temporary download directory.
    with _INSTALL_LOCK:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        _checked_stat(cache)
        if not _verified(target, runtime, installed=True):
            if offline:
                raise MissingComponents("Verified chart components are unavailable offline")
            LOGGER.info("首次使用 K 线截图或缓存已损坏，正在安装截图组件")
            with TemporaryDirectory(prefix=".chart-", dir=cache) as temporary:
                staging = Path(temporary)
                ready = staging / "ready"
                ready.mkdir()
                _extract(runtime, staging, ready, progress)
                if not _verified(ready, runtime):
                    raise ValueError("Extracted chart component digest mismatch")
                if target.exists():
                    target.rename(staging / "damaged")
                ready.rename(target)
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(target / runtime.node)
        return target / runtime.browser


class ChartComponents:
    """One workspace job shared by Settings and first-use captures."""

    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self._lock = Lock()
        self._received: dict[Archive, int] = {}
        self._state = "unchecked"
        self._job: Future[Path | None] | None = None

    @cached_property
    def total(self) -> int:
        # An unavailable optional component must not block workspace startup.
        runtime = RUNTIMES.get(_runtime_key())
        return runtime.wheel.size + runtime.shell.size if runtime else 0

    def _progress(self, archive: Archive, received: int) -> None:
        with self._lock:
            self._received[archive] = received
            self._state = "verifying" if sum(self._received.values()) == self.total else "downloading"

    def _run(self, job: Future[Path | None], install: bool) -> None:
        try:
            path = ensure_chart_runtime(
                self.cache, offline=not install or os.environ.get("PANWATCH_CHART_OFFLINE") == "1",
                progress=self._progress,
            )
        except MissingComponents as error:
            with self._lock:
                if install:
                    self._state = "failed"
                    job.set_exception(error)
                else:
                    self._state = "missing"
                    job.set_result(None)
        except Exception as error:
            with self._lock:
                self._state = "failed"
                job.set_exception(error)
        else:
            with self._lock:
                self._state = "ready"
                job.set_result(path)

    def _start(self, *, install: bool) -> Future[Path | None]:
        # Called with the state lock held. Neither downloads nor verification
        # read the cache on the ASGI event loop.
        if self._job is None or self._job.done():
            self._state = "checking"
            self._received.clear()
            self._job = Future()
            Thread(target=self._run, args=(self._job, install), daemon=True).start()
        return self._job

    def status(self, *, install: bool = False) -> dict:
        with self._lock:
            if self._state == "unchecked" or (install and self._state in {"missing", "failed"}):
                self._start(install=install)
            return {"state": self._state, "received": sum(self._received.values()), "total": self.total}

    def prepare(self) -> Path:
        # Verify again before browser launch. A capture that joined an
        # in-flight, read-only inspection may still need to install.
        try:
            while True:
                with self._lock:
                    job = self._start(install=True)
                path = job.result()
                if path is not None:
                    return path
        except (OSError, ValueError) as error:
            raise RuntimeError("K 线截图组件下载或校验失败，请检查网络和可用磁盘空间后重试。") from error


def configure_chart_runtime(data_dir: Path) -> ChartComponents:
    """Register the local service's lazy resolver without touching disk or network."""
    from src.platform.marketdata.collectors.screenshot_collector import set_browser_preparer

    cache = Path(os.environ.get("PANWATCH_CHART_CACHE", data_dir / "chart-cache"))
    if not cache.is_absolute():
        raise ValueError("Chart cache path must be absolute")

    components = ChartComponents(cache)
    set_browser_preparer(components.prepare)
    return components


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="Only verify the existing installation.")
    options = parser.parse_args()
    print(ensure_chart_runtime(options.cache_dir.absolute(), offline=options.offline))
