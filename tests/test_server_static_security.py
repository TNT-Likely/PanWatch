"""Security regression tests for SPA static file serving in server.py."""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import server


def _build_static_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a realistic static directory next to a sensitive sibling file."""
    static_root = tmp_path / "static"
    assets_dir = static_root / "assets"
    assets_dir.mkdir(parents=True)
    (static_root / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('panwatch');", encoding="utf-8")

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    secret_db = data_dir / "panwatch.db"
    secret_db.write_text("SECRET_JWT_KEY_DO_NOT_LEAK", encoding="utf-8")

    # Sibling directory sharing the "static" name prefix to test prefix-collision bypasses.
    sibling_dir = tmp_path / "static_secret"
    sibling_dir.mkdir()
    (sibling_dir / "leak.txt").write_text("PREFIX_COLLISION_SECRET", encoding="utf-8")

    return static_root, secret_db


async def _raw_asgi_get(app: FastAPI, path: str) -> tuple[int, bytes]:
    """Send a raw HTTP GET directly to the ASGI app without client-side path normalization."""
    status_code = 0
    body_chunks: list[bytes] = []

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, b"".join(body_chunks)


def test_resolve_static_file_allows_valid_assets_and_spa_routes(tmp_path):
    static_root, _ = _build_static_fixture(tmp_path)

    assert server.resolve_static_file(static_root, "") is None
    assert server.resolve_static_file(static_root, ".") is None
    assert server.resolve_static_file(static_root, "assets") is None
    assert server.resolve_static_file(static_root, "assets/") is None
    assert server.resolve_static_file(static_root, "portfolio/holdings") is None

    resolved_index = server.resolve_static_file(static_root, "index.html")
    assert resolved_index == (static_root / "index.html").resolve()

    resolved_js = server.resolve_static_file(static_root, "assets/app.js")
    assert resolved_js == (static_root / "assets" / "app.js").resolve()


@pytest.mark.parametrize(
    "malicious_path",
    [
        "../data/panwatch.db",
        "../../../../etc/passwd",
        "assets/../../data/panwatch.db",
        "../static_secret/leak.txt",
        "/etc/passwd",
        "//etc/passwd",
        "..\\data\\panwatch.db",
        "assets\\app.js",
        "assets/app\x00.js",
        "a" * 5000,
    ],
)
def test_resolve_static_file_rejects_traversal_and_invalid_paths(tmp_path, malicious_path):
    static_root, _ = _build_static_fixture(tmp_path)

    with pytest.raises(HTTPException) as exc_info:
        server.resolve_static_file(static_root, malicious_path)

    assert exc_info.value.status_code == 404


def test_resolve_static_file_blocks_escaping_symlinks_but_allows_internal_symlinks(tmp_path):
    static_root, secret_db = _build_static_fixture(tmp_path)

    escape_file_link = static_root / "escape.db"
    escape_file_link.symlink_to(secret_db)

    escape_dir_link = static_root / "escape_dir"
    escape_dir_link.symlink_to(secret_db.parent)

    internal_link = static_root / "alias.js"
    internal_link.symlink_to(static_root / "assets" / "app.js")

    with pytest.raises(HTTPException) as exc_info:
        server.resolve_static_file(static_root, "escape.db")
    assert exc_info.value.status_code == 404

    with pytest.raises(HTTPException) as exc_info:
        server.resolve_static_file(static_root, "escape_dir/panwatch.db")
    assert exc_info.value.status_code == 404

    assert server.resolve_static_file(static_root, "alias.js") == (static_root / "assets" / "app.js").resolve()


def test_spa_route_blocks_traversal_and_serves_valid_routes(tmp_path):
    static_root, secret_db = _build_static_fixture(tmp_path)
    escape_link = static_root / "escape.db"
    escape_link.symlink_to(secret_db)

    test_app = FastAPI()
    server.register_spa_routes(test_app, static_root)
    client = TestClient(test_app)

    # Normal static asset and SPA routes work as expected.
    resp_root = client.get("/")
    assert resp_root.status_code == 200
    assert "SPA" in resp_root.text

    resp_asset = client.get("/assets/app.js")
    assert resp_asset.status_code == 200
    assert "panwatch" in resp_asset.text

    resp_spa = client.get("/portfolio/accounts")
    assert resp_spa.status_code == 200
    assert "SPA" in resp_spa.text

    # Encoded traversal, double-slash absolute path, and escaping symlinks return 404.
    for url in (
        "/%2e%2e/data/panwatch.db",
        "/assets/%2e%2e/%2e%2e/data/panwatch.db",
        "/%2e%2e/static_secret/leak.txt",
        f"http://testserver//{str(secret_db).lstrip('/')}",
        f"/%2f{str(secret_db).lstrip('/')}",
        "/escape.db",
    ):
        resp = client.get(url)
        assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}"
        assert "SECRET_JWT_KEY_DO_NOT_LEAK" not in resp.text
        assert "PREFIX_COLLISION_SECRET" not in resp.text


def test_spa_route_blocks_raw_unnormalized_path_traversal(tmp_path):
    """Simulate curl --path-as-is where ../ segments reach ASGI unnormalized."""
    static_root, secret_db = _build_static_fixture(tmp_path)
    test_app = FastAPI()
    server.register_spa_routes(test_app, static_root)

    for raw_path in (
        "/../data/panwatch.db",
        "/../../../../etc/passwd",
        "/assets/../../data/panwatch.db",
        "/../static_secret/leak.txt",
        f"//{str(secret_db).lstrip('/')}",
    ):
        status, body = asyncio.run(_raw_asgi_get(test_app, raw_path))
        assert status == 404, f"Expected 404 for raw path {raw_path}, got {status}"
        assert b"SECRET_JWT_KEY_DO_NOT_LEAK" not in body
        assert b"PREFIX_COLLISION_SECRET" not in body


def test_spa_route_returns_404_when_index_html_missing(tmp_path):
    static_root = tmp_path / "empty_static"
    static_root.mkdir()
    test_app = FastAPI()
    server.register_spa_routes(test_app, static_root)
    client = TestClient(test_app)

    resp = client.get("/portfolio")
    assert resp.status_code == 404
