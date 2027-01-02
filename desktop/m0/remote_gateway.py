"""Serve the installed UI and a fixed PanWatch API origin for the M0 candidate."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
import json
from pathlib import Path
import re
import ssl
from urllib.parse import quote, urlsplit

import anyio
import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from workspace import HEALTH_PATH, LoopbackWorkspace, error as _error, workspace_version


_API_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
_REQUEST_HEADERS = {"accept", "accept-language", "authorization", "content-type", "last-event-id", "range"}
_RESPONSE_HEADERS = {
    "accept-ranges", "content-disposition", "content-encoding", "content-length", "content-range",
    "content-type", "retry-after", "www-authenticate", "x-accel-buffering",
}
_RESPONSE_TYPES = {
    "application/json", "application/octet-stream", "application/pdf", "application/zip",
    "image/gif", "image/jpeg", "image/png", "image/webp",
    "text/csv", "text/event-stream", "text/markdown", "text/plain",
}


def _connection_fields(values: Iterable[str]) -> set[str]:
    return {field.strip().lower() for value in values for field in value.split(",")}


def _https_origin(value: str) -> httpx.URL:
    try:
        if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in "\\?#" for char in value):
            raise ValueError
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path not in {"", "/"} or parsed.port == 0 or parsed.netloc.endswith(":")
        ):
            raise ValueError
        origin = httpx.URL(value)
        if not origin.host or "%" in origin.host:
            raise ValueError
        return origin
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError("Remote PanWatch must be an HTTPS origin without a path or credentials.") from exc


def _api_target(origin: httpx.URL, request: Request) -> httpx.URL:
    path = request.scope["path"]
    raw_path = request.scope.get("raw_path") or quote(path).encode("ascii")
    if (
        (raw_path != b"/api" and not raw_path.startswith(b"/api/"))
        or re.search(rb"[?#]|%2f|%5c|%25", raw_path, re.IGNORECASE)
        or "\\" in path or "\0" in path
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        raise ValueError("Unexpected desktop API path.")
    query = request.scope["query_string"]
    return origin.copy_with(raw_path=raw_path + (b"?" + query if query else b""))


async def _response_body(upstream: httpx.Response) -> AsyncIterator[bytes]:
    if upstream.is_stream_consumed:
        yield upstream.content
    else:
        async for chunk in upstream.aiter_raw():
            yield chunk


class _ProxyResponse(StreamingResponse):
    def __init__(self, upstream: httpx.Response, headers: dict[str, str]) -> None:
        super().__init__(_response_body(upstream), status_code=upstream.status_code, headers=headers)
        self.upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with anyio.create_task_group() as group:
                async def disconnect() -> None:
                    await self.listen_for_disconnect(receive)
                    group.cancel_scope.cancel()

                group.start_soon(disconnect)
                try:
                    await self.stream_response(send)
                except OSError:
                    # The loopback client can close while a response chunk is being sent.
                    pass
                finally:
                    group.cancel_scope.cancel()
        finally:
            with anyio.CancelScope(shield=True):
                await self.upstream.aclose()


async def _probe_version(client: httpx.AsyncClient, origin: httpx.URL, server_compatibility_version: str) -> str:
    try:
        with anyio.fail_after(8):
            async with client.stream(
                "GET", origin.copy_with(path="/api/version"),
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("The address did not return a PanWatch version. Check the service address.")
                contents = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    contents.extend(chunk)
                    if len(contents) > 16384:
                        raise ValueError("The remote PanWatch version response is too large.")
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ValueError("The remote PanWatch service did not respond in time.") from exc
    except httpx.HTTPError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            raise ValueError("The remote PanWatch certificate could not be verified.") from exc
        raise ValueError("Could not reach the remote PanWatch service. Check the address and connection.") from exc

    try:
        data = json.loads(contents)
        payload = data.get("data", data)
        version = payload["version"]
        compatibility = workspace_version(version)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("The address did not return a PanWatch version. Check the service address.") from exc
    expected_compatibility = workspace_version(server_compatibility_version)
    if compatibility != expected_compatibility:
        expected = ".".join(map(str, expected_compatibility))
        raise ValueError(f"This desktop version requires PanWatch {expected}.x on the server.")
    return version


def create_remote_app(
    static_dir: Path,
    upstream: str,
    *,
    local_port: int,
    transport: httpx.AsyncBaseTransport | None = None,
    session: str | None = None,
    app_version: str = "0.27.0-m0",
    server_compatibility_version: str | None = None,
) -> Starlette:
    """Serve local assets and stream API traffic to the configured HTTPS origin."""
    origin = _https_origin(upstream)
    if not 1 <= local_port <= 65535:
        raise ValueError("Desktop gateway requires a bound loopback port.")
    static_dir = static_dir.resolve()
    index = static_dir / "index.html"
    if not index.is_file() or not index.resolve().is_relative_to(static_dir):
        raise ValueError("Installed PanWatch UI is missing index.html.")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            verify=ssl.create_default_context(),
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
            timeout=httpx.Timeout(60.0, connect=10.0),
        ) as client:
            app.state.upstream_client = client
            yield

    async def health(_request: Request) -> Response:
        headers = {"Cache-Control": "no-store"}
        if session is None:
            return JSONResponse({"status": "ok"}, headers=headers)
        try:
            version = await _probe_version(
                _request.app.state.upstream_client,
                origin,
                app_version if server_compatibility_version is None else server_compatibility_version,
            )
        except ValueError as exc:
            return JSONResponse({"status": "error", "message": str(exc)}, status_code=502, headers=headers)
        return JSONResponse({"status": "ok", "serviceVersion": version}, headers=headers)

    async def proxy_api(request: Request) -> Response:
        if request.headers.get("sec-fetch-mode") == "navigate":
            return _error(403, "Open the installed PanWatch UI to use the desktop gateway.")
        try:
            target = _api_target(origin, request)
        except (ValueError, httpx.InvalidURL):
            return _error(400, "Unexpected desktop API path.")
        allowed = _REQUEST_HEADERS - _connection_fields(request.headers.getlist("connection"))
        headers = {name: value for name, value in request.headers.items() if name in allowed}
        headers["Accept-Encoding"] = "identity"
        outbound = httpx.Request(
            request.method,
            target,
            headers=headers,
            content=request.stream() if request.method in {"POST", "PUT", "PATCH", "DELETE"} else None,
        )
        if "text/event-stream" in headers.get("accept", ""):
            outbound.extensions["timeout"] = httpx.Timeout(None, connect=10.0, pool=10.0, write=60.0).as_dict()
        try:
            result = await request.app.state.upstream_client.send(outbound, stream=True)
        except httpx.TimeoutException:
            return _error(504, "The remote PanWatch API timed out.")
        except httpx.HTTPError:
            return _error(502, "Could not reach the remote PanWatch API.")

        if 300 <= result.status_code < 400:
            await result.aclose()
            return _error(502, "The remote PanWatch API returned a redirect.")
        connection_fields = _connection_fields(result.headers.get_list("connection"))
        if (
            len(result.headers.get_list("content-type")) > 1
            or any(name in result.headers for name in connection_fields & {"content-type", "content-encoding"})
        ):
            await result.aclose()
            return _error(502, "The remote PanWatch API returned inconsistent content headers.")
        allowed = _RESPONSE_HEADERS - connection_fields
        response_headers = {name: value for name, value in result.headers.items() if name in allowed}
        media_type = response_headers.get("content-type", "").partition(";")[0].strip().lower()
        empty = request.method == "HEAD" or result.status_code in {204, 205}
        if not (media_type in _RESPONSE_TYPES or media_type.endswith("+json") or (empty and not media_type)):
            await result.aclose()
            return _error(502, "The remote PanWatch API returned an unsupported content type.")

        response_headers.update({
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        })
        if empty:
            await result.aclose()
            return Response(status_code=result.status_code, headers=response_headers)
        return _ProxyResponse(result, response_headers)

    async def ui(request: Request) -> Response:
        path = request.path_params["path"]
        parts = path.split("/")
        if (
            parts[0] in {"_desktop", ".well-known", "mcp"} or path.startswith("/")
            or "\\" in path or "\0" in path or any(part in {".", ".."} for part in parts)
        ):
            return _error(404, "Installed PanWatch resource not found.")
        asset = (static_dir / path).resolve()
        if not asset.is_relative_to(static_dir):
            return _error(404, "Installed PanWatch resource not found.")
        if asset.is_file() and asset != index:
            return FileResponse(asset)
        if parts[0] == "assets" or (asset != index and asset.suffix):
            return _error(404, "Installed PanWatch resource not found.")
        return FileResponse(index, headers={"Cache-Control": "no-store"})

    return Starlette(
        routes=[
            Route(HEALTH_PATH, health),
            Route("/api", proxy_api, methods=_API_METHODS),
            Route("/api/{path:path}", proxy_api, methods=_API_METHODS),
            Route("/{path:path}", ui),
        ],
        middleware=[Middleware(LoopbackWorkspace, local_port=local_port, session=session)],
        lifespan=lifespan,
    )
