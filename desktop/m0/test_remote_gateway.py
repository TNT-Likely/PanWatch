"""Exercise the desktop gateway with no PanWatch server or network access."""

import asyncio
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from remote_gateway import create_remote_app
from workspace import SESSION_HEADER


PORT = 55614
LOCAL = f"http://127.0.0.1:{PORT}"
REMOTE = "https://panwatch.example:8443"
SESSION = "synthetic-launch-capability-for-the-desktop-test"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<main>Packaged UI</main>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("/* packaged script */", encoding="utf-8")
    return tmp_path


def _app(static_dir, handler):
    return create_remote_app(static_dir, REMOTE, local_port=PORT, transport=httpx.MockTransport(handler))


def test_health_and_spa_use_installed_assets_without_contacting_upstream(static_dir: Path):
    def unreachable(_request):
        pytest.fail("Local assets and readiness must not contact the upstream service")

    with TestClient(_app(static_dir, unreachable), base_url=LOCAL) as client:
        assert client.get("/_desktop/health").json() == {"status": "ok"}
        assert client.get("/login").text == "<main>Packaged UI</main>"
        assert client.get("/assets/app.js").text == "/* packaged script */"
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/mcp").status_code == 404
        assert client.get("/.well-known/oauth-protected-resource").status_code == 404


@pytest.mark.parametrize(("app_version", "compatible_version", "remote_version"), [
    ("0.27.0-m0", None, "0.27.1"),
    ("0.1.0", "0.27.0", "0.27.0"),
])
def test_installed_workspace_requires_the_launch_session_and_checks_remote_version(
    static_dir, app_version, compatible_version, remote_version,
):
    requests = []

    def handler(request):
        requests.append(request)
        assert SESSION_HEADER not in request.headers
        return httpx.Response(200, json={"data": {"version": remote_version}})

    app = create_remote_app(
        static_dir, REMOTE, local_port=PORT, session=SESSION, transport=httpx.MockTransport(handler),
        app_version=app_version, server_compatibility_version=compatible_version,
    )
    with TestClient(app, base_url=LOCAL) as client:
        assert client.get("/_desktop/health").status_code == 403
        assert client.get("/api/auth/status", headers={SESSION_HEADER: "foreign"}).status_code == 403
        assert requests == []
        page = client.get("/login")
        assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/_desktop/health", headers={SESSION_HEADER: SESSION}).json() == {
            "status": "ok", "serviceVersion": remote_version,
        }
        assert client.get("/api/auth/status", headers={SESSION_HEADER: SESSION}).status_code == 200

    assert [request.url.path for request in requests] == ["/api/version", "/api/auth/status"]


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={"data": {"version": "0.26.9"}}),
    httpx.Response(200, json={"data": {"version": "0.28.0"}}),
    httpx.Response(200, json={"data": {"version": "0.1.0", "server_compatibility_version": "0.27.0"}}),
    httpx.Response(200, text="<html>unrelated service</html>"),
    httpx.Response(301, headers={"Location": "https://different.invalid/"}),
])
def test_readiness_rejects_unmatched_servers_without_forwarding_credentials(static_dir, response):
    def handler(request):
        assert request.url.path == "/api/version"
        assert "Authorization" not in request.headers
        return response

    app = create_remote_app(
        static_dir, REMOTE, local_port=PORT, session=SESSION, transport=httpx.MockTransport(handler),
        app_version="0.1.0", server_compatibility_version="0.27.0",
    )
    with TestClient(app, base_url=LOCAL) as client:
        readiness = client.get("/_desktop/health", headers={SESSION_HEADER: SESSION})

    assert readiness.status_code == 502
    assert readiness.json()["status"] == "error"
    assert readiness.json()["message"]


@pytest.mark.parametrize("path", ["/api/%2e%2e/redirect", "/api/%252e%252e/redirect", "/api/%2fredirect"])
def test_api_canonicalization_rejects_ambiguous_paths(static_dir: Path, path: str):
    def unreachable(_request):
        pytest.fail("Ambiguous API paths must not contact the upstream service")

    with TestClient(_app(static_dir, unreachable), base_url=LOCAL) as client:
        assert client.get(path).status_code == 400


@pytest.mark.parametrize("headers, status", [
    ({"Host": "rebinding.example"}, 400),
    ({"Origin": "https://foreign.example"}, 403),
    ({"Sec-Fetch-Site": "same-site"}, 403),
    ({"Sec-Fetch-Mode": "navigate"}, 403),
])
def test_untrusted_loopback_requests_never_reach_upstream(static_dir: Path, headers, status):
    def unreachable(_request):
        pytest.fail("Untrusted requests must not contact the upstream service")

    with TestClient(_app(static_dir, unreachable), base_url=LOCAL) as client:
        assert client.put("/api/check", headers=headers).status_code == status


def test_api_preserves_json_status_and_streamed_upload(static_dir: Path):
    received = []

    def upstream(request):
        received.append(request)
        return httpx.Response(422, json={"code": 422, "error_code": "invalid_fixture"}, headers={
            "Set-Cookie": "remote_session=secret", "Access-Control-Allow-Origin": "*",
            "Connection": "Retry-After", "Retry-After": "60",
        })

    with TestClient(_app(static_dir, upstream), base_url=LOCAL) as client:
        response = client.post("/api/import?market=HK&source=csv%2Bfixture", files={"file": ("hk.csv", b"ticker\n00700\n")}, headers={
            "Authorization": "Bearer remote-fixture", "Cookie": "local_session=secret",
            "Origin": LOCAL, "X-Forwarded-Host": "foreign.example", "Connection": "Accept-Language",
            "Accept-Language": "en-US",
        })
        assert response.status_code == 422
        assert response.json()["error_code"] == "invalid_fixture"
        assert "set-cookie" not in response.headers
        assert "access-control-allow-origin" not in response.headers
        assert "retry-after" not in response.headers
        assert client.get("/api/health").status_code == 422

    request = received[0]
    assert str(request.url) == f"{REMOTE}/api/import?market=HK&source=csv%2Bfixture"
    assert request.headers["host"] == "panwatch.example:8443"
    assert request.headers["authorization"] == "Bearer remote-fixture"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b"ticker\n00700\n" in request.content
    for forbidden in ("cookie", "origin", "x-forwarded-host", "connection", "accept-language"):
        assert forbidden not in request.headers
    assert "cookie" not in received[1].headers


def test_pdf_download_keeps_binary_content_and_filename(static_dir: Path):
    report = b"%PDF-1.7\n\x00\x80\xff"
    filename = "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.pdf"

    def upstream(_request):
        return httpx.Response(200, content=report, headers={
            "Content-Type": "application/pdf", "Content-Disposition": filename,
        })

    with TestClient(_app(static_dir, upstream), base_url=LOCAL) as client:
        response = client.get("/api/download")
        assert response.status_code == 200
        assert response.content == report
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-disposition"] == filename


@pytest.mark.parametrize("disconnect", [False, True])
def test_sse_streams_a_chunk_then_finishes_or_closes_on_disconnect(static_dir: Path, disconnect: bool):
    async def assert_stream():
        first_event = b"id: 6\nevent: progress\ndata: {\"count\":1}\n\n"
        second_event = b"id: 7\nevent: done\ndata: {}\n\n"
        delivered = asyncio.Event()
        closed = asyncio.Event()
        hang = asyncio.Event()

        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield first_event
                await asyncio.wait_for(delivered.wait(), timeout=1)
                if disconnect:
                    await hang.wait()
                yield second_event

            async def aclose(self):
                closed.set()

        def upstream(request):
            assert request.headers["accept"] == "text/event-stream"
            assert request.headers["last-event-id"] == "5"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Events())

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "method": "GET", "path": "/api/stream", "query_string": b"", "scheme": "http",
            "headers": [(b"host", f"127.0.0.1:{PORT}".encode()), (b"accept", b"text/event-stream"),
                        (b"last-event-id", b"5")],
        }
        app = _app(static_dir, upstream)
        sent = []

        async def receive():
            if disconnect:
                await delivered.wait()
            else:
                await hang.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message.get("body") == first_event:
                delivered.set()

        async with app.router.lifespan_context(app):
            await asyncio.wait_for(app(scope, receive, send), timeout=2)
        assert sent[0]["status"] == 200
        expected = [first_event] if disconnect else [first_event, second_event, b""]
        assert [message.get("body") for message in sent[1:]] == expected
        assert closed.is_set()

    asyncio.run(assert_stream())


def test_redirect_and_html_are_blocked_without_loading_remote_documents(static_dir: Path):
    requests = []

    def upstream(request):
        requests.append(request.url)
        if request.url.path == "/api/redirect":
            return httpx.Response(307, headers={"Location": "https://foreign.example/"})
        return httpx.Response(200, text="<script>alert('upstream')</script>", headers={"Content-Type": "text/html"})

    with TestClient(_app(static_dir, upstream), base_url=LOCAL) as client:
        for path in ("/api/redirect", "/api/html"):
            response = client.get(path)
            assert response.status_code == 502
            assert "location" not in response.headers
            assert "<script>" not in response.text
            assert response.json()["code"] == 502
            assert response.json()["success"] is False
    assert requests == [httpx.URL(f"{REMOTE}/api/redirect"), httpx.URL(f"{REMOTE}/api/html")]


@pytest.mark.parametrize("headers", [
    {"Content-Type": "application/xhtml+xml"},
    {"Content-Type": "image/svg+xml"},
    {"Content-Type": "application/json", "Connection": "Content-Type"},
    [("Content-Type", "application/json"), ("Content-Type", "text/html")],
])
def test_active_or_ambiguous_content_is_refused(static_dir: Path, headers):
    with TestClient(_app(static_dir, lambda _: httpx.Response(200, content=b"test", headers=headers)), base_url=LOCAL) as client:
        assert client.get("/api/fixture").status_code == 502


@pytest.mark.parametrize("exception,status", [(httpx.ConnectError, 502), (httpx.ReadTimeout, 504)])
def test_upstream_failures_report_clear_status_without_leaking_details(static_dir: Path, exception, status):
    def upstream(_request):
        raise exception("private-upstream-detail")

    with TestClient(_app(static_dir, upstream), base_url=LOCAL) as client:
        response = client.get("/api/health")
        assert response.status_code == status
        assert response.json()["code"] == status
        assert "private-upstream-detail" not in response.text


@pytest.mark.parametrize("url", [
    "http://panwatch.example", "https://user:pass@panwatch.example", "https://panwatch.example/panwatch",
    "https://panwatch.example/?q=1", "https://panwatch.example/#section", "https://panwatch.example:0",
])
def test_remote_target_is_an_https_root_origin(static_dir: Path, url: str):
    with pytest.raises(ValueError, match="HTTPS origin"):
        create_remote_app(static_dir, url, local_port=PORT)
