"""Loopback request boundary for the installed desktop workspace."""

from collections.abc import Awaitable, Callable
import hmac
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from desktop_notifications import DesktopInbox, NOTIFICATIONS_PATH, NOTIFICATIONS_SESSION_PATH


SESSION_HEADER = "x-panwatch-desktop-session"
HEALTH_PATH = "/_desktop/health"
CHART_PATH = "/_desktop/chart-runtime"
_TOP_LEVEL_API_PREFIXES = ("/api", "/_desktop", "/docs", "/redoc", "/openapi.json")
_UI_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'none'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"code": status, "success": False, "error_code": f"http_{status}", "message": message, "data": None},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def workspace_version(version: str) -> tuple[int, int]:
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?", version)
    if match is None:
        raise ValueError("The remote service did not report a PanWatch version.")
    return int(match[1]), int(match[2])


class LoopbackWorkspace:
    def __init__(
        self,
        app: ASGIApp,
        local_port: int,
        session: str | None = None,
        health: Callable[[], Awaitable[JSONResponse]] | None = None,
        chart_status: Callable[..., dict] | None = None,
    ) -> None:
        if not 1 <= local_port <= 65535:
            raise ValueError("Desktop workspace requires a bound loopback port.")
        if session is not None and re.fullmatch(r"[A-Za-z0-9_-]{32,128}", session) is None:
            raise ValueError("Desktop workspace requires a valid launch session.")
        self.app = app
        self.host = f"127.0.0.1:{local_port}"
        self.origin = f"http://{self.host}"
        self.session = session.encode("ascii") if session is not None else None
        self.health = health
        self.chart_status = chart_status
        self.inbox = DesktopInbox(self.origin, session) if session is not None else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        path = scope["path"]
        if headers.getlist("host") != [self.host]:
            response = error(400, "Unexpected desktop workspace host.")
        elif headers.getlist("origin") not in ([], [self.origin]) or headers.get("sec-fetch-site") not in (
            None, "none", "same-origin",
        ):
            response = error(403, "Unexpected desktop workspace origin.")
        elif self.session is not None and any(
            path == prefix or path.startswith(prefix + "/") for prefix in _TOP_LEVEL_API_PREFIXES
        ) and not self.has_session(headers):
            response = error(403, "Open PanWatch in its desktop window to use this workspace.")
        elif path == HEALTH_PATH and self.health is not None and scope["method"] == "GET":
            response = await self.health()
        elif path == CHART_PATH:
            if self.session is None or self.chart_status is None:
                response = error(404, "Chart components are only available on this computer.")
            elif scope["method"] not in {"GET", "POST"}:
                response = error(405, "Unsupported chart component operation.")
            else:
                response = JSONResponse(
                    self.chart_status(install=scope["method"] == "POST"), headers={"Cache-Control": "no-store"},
                )
        elif self.inbox is not None and path in {NOTIFICATIONS_PATH, NOTIFICATIONS_SESSION_PATH}:
            response = await self.inbox.handle(Request(scope, receive=receive))
        else:
            await self.app(scope, receive, self.protect_ui(send) if self.session is not None else send)
            return
        await response(scope, receive, send)

    def has_session(self, headers: Headers) -> bool:
        values = headers.getlist(SESSION_HEADER)
        return len(values) == 1 and hmac.compare_digest(values[0].encode("latin-1"), self.session)

    @staticmethod
    def protect_ui(send: Send) -> Send:
        async def with_ui_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if headers.get("content-type", "").partition(";")[0] == "text/html":
                    headers["Content-Security-Policy"] = _UI_POLICY
                    headers["X-Content-Type-Options"] = "nosniff"
                    headers["Cache-Control"] = "no-store"
            await send(message)

        return with_ui_headers
