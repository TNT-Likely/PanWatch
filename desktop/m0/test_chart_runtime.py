import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import io
import os
from pathlib import Path
import ssl
import sys
import sysconfig
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.error import URLError
from zipfile import ZipFile

import pytest

import chart_runtime as charts
from src.platform.marketdata.collectors import screenshot_collector as collector


def archive(files):
    data = io.BytesIO()
    with ZipFile(data, "w") as package:
        for name, contents in files.items():
            package.writestr(name, contents)
    return data.getvalue()


def component(url, data):
    return charts.Archive(url, len(data), hashlib.sha256(data).hexdigest())


@pytest.fixture
def runtime(monkeypatch, request):
    target = getattr(request, "param", "test")
    ext = ".exe" if target == "win64" else ""
    wheel = archive({f"playwright/driver/node{ext}": b"node", "ignore.py": b"irrelevant"})
    shell = archive({
        f"chrome-headless-shell-{target}/chrome-headless-shell{ext}": b"browser",
        f"chrome-headless-shell-{target}/lib/dependency": b"library",
    })
    tree = hashlib.sha256()
    for name, contents in (
        (f"browser/chrome-headless-shell{ext}", b"browser"), ("browser/lib/dependency", b"library"),
        (f"node{ext}", b"node"),
    ):
        tree.update(name.encode() + b"\0" + hashlib.sha256(contents).digest())
    spec = charts.Runtime(
        target, ext, component("https://example.test/node", wheel),
        component("https://example.test/browser", shell), tree.hexdigest(),
    )
    monkeypatch.setitem(charts.RUNTIMES, charts._runtime_key(), spec)
    files = {spec.wheel.url: wheel, spec.shell.url: shell}
    calls = []

    def fetch(url, *, timeout):
        calls.append(url)
        assert timeout > 0
        return io.BytesIO(files[url])

    monkeypatch.setattr(charts, "build_opener", lambda *args: SimpleNamespace(open=fetch))
    monkeypatch.setattr(charts.time, "sleep", lambda _: None)
    monkeypatch.setattr(collector, "_browser_preparer", None)
    for key in ("PLAYWRIGHT_NODEJS_PATH", "PANWATCH_CHART_CACHE", "PANWATCH_CHART_OFFLINE"):
        monkeypatch.delenv(key, raising=False)
    # Restore the original environment after the resolver writes its binary path.
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", "unused")
    return spec, files, calls


def test_locked_playwright_matches_cached_components():
    requirements = Path(__file__).parents[1] / "packaging/macos/requirements-resolved.txt"
    assert f"playwright=={charts.PLAYWRIGHT_VERSION}" in requirements.read_text().splitlines()
    for spec in charts.RUNTIMES.values():
        assert f"playwright-{charts.PLAYWRIGHT_VERSION}-" in spec.wheel.url


def test_setup_is_lazy_and_concurrent_captures_share_one_install(runtime, tmp_path, monkeypatch):
    spec, _, calls = runtime
    cache = tmp_path / "桌面 QA" / "chart-cache"
    monkeypatch.setenv("PANWATCH_CHART_CACHE", str(cache))
    charts.configure_chart_runtime(tmp_path)
    assert calls == [] and not cache.exists()
    with ThreadPoolExecutor(max_workers=4) as workers:
        paths = list(workers.map(lambda _: collector._browser_preparer(), range(4)))
    assert len(set(paths)) == 1
    assert paths[0].is_relative_to(cache) and paths[0].read_bytes() == b"browser"
    assert Path(os.environ["PLAYWRIGHT_NODEJS_PATH"]).read_bytes() == b"node"
    assert not list(cache.rglob("ignore.py"))
    assert not list(cache.rglob("*.zip"))
    assert sorted(calls) == sorted((spec.wheel.url, spec.shell.url))

    monkeypatch.setenv("PANWATCH_CHART_OFFLINE", "1")
    launch = AsyncMock()
    session = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    playwright = Mock(return_value=SimpleNamespace(start=AsyncMock(return_value=session)))
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=playwright))
    asyncio.run(collector.ScreenshotCollector()._ensure_browser())
    assert launch.await_args.kwargs["executable_path"] == paths[0]
    assert len(calls) == 2


def test_offline_refuses_changed_dependencies_then_recovers(runtime, tmp_path):
    spec, _, calls = runtime
    with pytest.raises(RuntimeError, match="offline"):
        charts.ensure_chart_runtime(tmp_path, offline=True)
    assert not calls
    browser = charts.ensure_chart_runtime(tmp_path)
    sibling = browser.parent / "lib/dependency"
    sibling.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="offline"):
        charts.ensure_chart_runtime(tmp_path, offline=True)
    assert len(calls) == 2
    assert charts.ensure_chart_runtime(tmp_path) == browser
    assert sibling.read_bytes() == b"library"
    assert sorted(calls) == sorted([spec.wheel.url, spec.shell.url] * 2)


@pytest.mark.parametrize("runtime", ["win64"], indirect=True)
def test_windows_reuses_cache_after_chromium_writes_debug_log(runtime, tmp_path):
    _, _, calls = runtime
    browser = charts.ensure_chart_runtime(tmp_path)
    log = browser.parent / "debug.log"
    log.write_bytes(b"first launch")
    assert charts.ensure_chart_runtime(tmp_path, offline=True) == browser
    log.write_bytes(b"second launch")
    assert charts.ensure_chart_runtime(tmp_path) == browser
    assert log.read_bytes() == b"second launch"
    assert len(calls) == 2

    for extra in ("debug.log.dll", "other.log", "lib/debug.log", "../debug.log"):
        path = browser.parent / extra
        path.write_bytes(b"unexpected")
        with pytest.raises(RuntimeError, match="offline"):
            charts.ensure_chart_runtime(tmp_path, offline=True)
        path.unlink()
    (browser.parent / "lib/dependency").write_bytes(b"modified")
    with pytest.raises(RuntimeError, match="offline"):
        charts.ensure_chart_runtime(tmp_path, offline=True)
    assert len(calls) == 2


@pytest.mark.parametrize("runtime", ["win64"], indirect=True)
def test_windows_rejects_linked_debug_log(runtime, tmp_path):
    browser = charts.ensure_chart_runtime(tmp_path)
    log = browser.parent / "debug.log"
    log.mkdir()
    with pytest.raises(ValueError, match="log"):
        charts.ensure_chart_runtime(tmp_path, offline=True)
    log.rmdir()
    other = tmp_path / "other"
    other.write_bytes(b"unrelated")
    log.hardlink_to(other)
    with pytest.raises(ValueError, match="log"):
        charts.ensure_chart_runtime(tmp_path, offline=True)
    log.unlink()
    try:
        log.symlink_to(other)
    except OSError:
        pytest.skip("This account cannot create file symlinks")
    with pytest.raises(ValueError, match="links"):
        charts.ensure_chart_runtime(tmp_path, offline=True)


@pytest.mark.parametrize("runtime", ["win64"], indirect=True)
def test_windows_rejects_debug_log_in_fresh_extraction(runtime, tmp_path, monkeypatch):
    extract = charts._extract

    def inject_log(spec, staging, ready, progress):
        extract(spec, staging, ready, progress)
        (ready / "browser/debug.log").write_bytes(b"unexpected archive content")

    monkeypatch.setattr(charts, "_extract", inject_log)
    with pytest.raises(ValueError, match="digest mismatch"):
        charts.ensure_chart_runtime(tmp_path)
    assert not list(tmp_path.iterdir())


def test_other_platforms_still_verify_every_file(runtime, tmp_path):
    browser = charts.ensure_chart_runtime(tmp_path)
    (browser.parent / "debug.log").touch()
    with pytest.raises(RuntimeError, match="offline"):
        charts.ensure_chart_runtime(tmp_path, offline=True)


def test_invalid_archives_are_never_promoted_and_retry_works(runtime, tmp_path):
    spec, files, _ = runtime
    charts.configure_chart_runtime(tmp_path)
    original = files[spec.shell.url]
    files[spec.shell.url] = b"x" * len(original)
    with pytest.raises(RuntimeError, match="校验失败"):
        collector._browser_preparer()
    assert not list((tmp_path / "chart-cache").iterdir())
    files[spec.shell.url] = original
    assert collector._browser_preparer().read_bytes() == b"browser"


def test_rejects_unexpected_paths_even_in_a_verified_archive(runtime, tmp_path, monkeypatch):
    spec, files, _ = runtime
    files[spec.shell.url] = archive({"chrome-headless-shell-test/../../outside": b"invalid"})
    spec = replace(spec, shell=component(spec.shell.url, files[spec.shell.url]))
    monkeypatch.setitem(charts.RUNTIMES, charts._runtime_key(), spec)
    with pytest.raises(ValueError, match="path"):
        charts.ensure_chart_runtime(tmp_path)
    assert not list(tmp_path.iterdir())


def test_rejects_cache_links_before_downloading(runtime, tmp_path):
    _, _, calls = runtime
    outside = tmp_path / "other"
    outside.mkdir()
    link = tmp_path / "cache"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This account cannot create directory symlinks")
    with pytest.raises(ValueError, match="links"):
        charts.ensure_chart_runtime(link)
    assert not calls and not list(outside.iterdir())


def test_retry_is_bounded_and_rejects_tls_failure(runtime, tmp_path, monkeypatch):
    spec, files, _ = runtime
    opener = Mock()
    monkeypatch.setattr(charts, "build_opener", lambda *args: opener)
    opener.open.side_effect = [TimeoutError(), io.BytesIO(files[spec.shell.url])]
    charts._download(spec.shell, tmp_path / "download")
    assert opener.open.call_count == 2
    opener.open.reset_mock()
    opener.open.side_effect = URLError(ssl.SSLCertVerificationError())
    with pytest.raises(URLError):
        charts._download(spec.shell, tmp_path / "download")
    assert opener.open.call_count == 1
    with pytest.raises(ValueError, match="redirect"):
        charts._HTTPSOnly().redirect_request(None, None, 302, "", {}, "http://example.test/download")


def wait_for_component_state(components, *states):
    import time
    from threading import Event

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = components.status()
        if snapshot["state"] in states:
            return snapshot
        Event().wait(.01)
    pytest.fail(f"Last snapshot {snapshot}")


@pytest.mark.parametrize("runtime", ["win64"], indirect=True)
def test_windows_chart_runtime_without_processor_environment(runtime, tmp_path, monkeypatch):
    spec, _, calls = runtime
    monkeypatch.setattr(charts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(charts, "platform", SimpleNamespace(machine=lambda: ""))
    target = Mock(return_value="win-amd64")
    monkeypatch.setattr(sysconfig, "get_platform", target)
    monkeypatch.setitem(charts.RUNTIMES, ("win32", "amd64"), spec)

    components = charts.configure_chart_runtime(tmp_path)
    target.assert_not_called()
    assert not calls and not components.cache.exists()
    assert wait_for_component_state(components, "missing")["total"] == spec.wheel.size + spec.shell.size
    assert not calls
    components.status(install=True)
    wait_for_component_state(components, "ready")
    monkeypatch.setenv("PANWATCH_CHART_OFFLINE", "1")
    assert collector._browser_preparer().name == "chrome-headless-shell.exe"
    assert len(calls) == 2


@pytest.mark.parametrize("target", ["win32", "win-arm64"])
def test_unsupported_windows_build_only_disables_charts(target, runtime, tmp_path, monkeypatch):
    _, _, calls = runtime
    monkeypatch.setattr(charts, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(charts, "platform", SimpleNamespace(machine=lambda: "AMD64"))
    monkeypatch.setattr(sysconfig, "get_platform", lambda: target)
    components = charts.configure_chart_runtime(tmp_path)
    assert wait_for_component_state(components, "failed")["total"] == 0
    with pytest.raises(RuntimeError, match="Unsupported desktop chart platform"):
        collector._browser_preparer()
    assert not calls and not components.cache.exists()


def test_settings_only_downloads_on_request_and_reports_verified_cache(runtime, tmp_path):
    spec, _, calls = runtime
    components = charts.configure_chart_runtime(tmp_path)
    initial = wait_for_component_state(components, "missing")
    assert initial == {"state": "missing", "received": 0, "total": spec.wheel.size + spec.shell.size}
    assert not calls
    components.status(install=True)
    ready = wait_for_component_state(components, "ready")
    assert ready["received"] == ready["total"]
    assert components.status(install=True) == ready
    reopened = charts.configure_chart_runtime(tmp_path)
    wait_for_component_state(reopened, "ready")
    assert len(calls) == 2
    (reopened.prepare().parent / "lib/dependency").write_bytes(b"corrupt")
    wait_for_component_state(charts.configure_chart_runtime(tmp_path), "missing")
    assert len(calls) == 2


def test_settings_shares_progress_and_one_install_with_live_capture(runtime, tmp_path, monkeypatch):
    from threading import Event

    spec, files, calls = runtime
    components = charts.configure_chart_runtime(tmp_path)
    release = Event()
    def fetch(url, *, timeout):
        calls.append(url)
        if url == spec.shell.url:
            assert release.wait(5)
        return io.BytesIO(files[url])

    monkeypatch.setattr(charts, "build_opener", lambda *args: SimpleNamespace(open=fetch))
    components.status(install=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        capture = pool.submit(collector._browser_preparer)
        try:
            wait_for_component_state(components, "downloading")
            for _ in range(5):
                busy = components.status(install=True)
                assert busy["state"] == "downloading" and 0 <= busy["received"] <= spec.wheel.size
        finally:
            release.set()
        assert capture.result(timeout=5).read_bytes() == b"browser"
    assert components.status()["state"] == "ready"
    assert len(calls) == 2


def test_settings_failed_install_can_retry_without_exposing_errors(runtime, tmp_path, monkeypatch):
    spec, files, calls = runtime
    components = charts.configure_chart_runtime(tmp_path)
    monkeypatch.setenv("PANWATCH_CHART_OFFLINE", "1")
    components.status(install=True)
    assert set(wait_for_component_state(components, "failed")) == {"state", "received", "total"}
    assert not calls
    monkeypatch.delenv("PANWATCH_CHART_OFFLINE")
    original = files[spec.shell.url]
    files[spec.shell.url] = b"X" * len(original)
    components.status(install=True)
    wait_for_component_state(components, "failed")
    assert not list(components.cache.iterdir())
    files[spec.shell.url] = original
    components.status(install=True)
    wait_for_component_state(components, "ready")


def test_chart_endpoint_requires_local_session_and_rejects_cross_origin(runtime, tmp_path):
    from starlette.testclient import TestClient
    from workspace import CHART_PATH, SESSION_HEADER, LoopbackWorkspace

    _, _, calls = runtime
    components = charts.configure_chart_runtime(tmp_path)
    token = "a" * 32
    headers = {SESSION_HEADER: token}
    url = "http://127.0.0.1:51623"
    for session, handler in [(None, components.status), (token, None)]:
        client = TestClient(LoopbackWorkspace(None, 51623, session, chart_status=handler), base_url=url)
        assert client.post(CHART_PATH, headers=headers).status_code == 404
    app = LoopbackWorkspace(None, 51623, token, chart_status=components.status)
    client = TestClient(app, base_url=url)
    assert client.post(CHART_PATH).status_code == 403
    assert client.post(CHART_PATH, headers={**headers, "Origin": "https://example.test"}).status_code == 403
    assert client.delete(CHART_PATH, headers=headers).status_code == 405
    response = client.get(CHART_PATH, headers=headers)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    wait_for_component_state(components, "missing")
    assert not calls
    assert client.post(CHART_PATH, headers=headers).json()["state"] == "checking"
    wait_for_component_state(components, "ready")
    assert len(calls) == 2
