"""Read the workspace's authenticated inbox for the native notification host."""

import re

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


NOTIFICATIONS_PATH = "/_desktop/notifications"
NOTIFICATIONS_SESSION_PATH = f"{NOTIFICATIONS_PATH}/session"


class DesktopInbox:
    def __init__(self, origin: str, session: str) -> None:
        self.origin = origin
        self.session = session
        self.authorization: str | None = None

    async def handle(self, request: Request) -> Response:
        if request.url.path == NOTIFICATIONS_SESSION_PATH:
            if request.method == "DELETE":
                self.authorization = None
                return Response(status_code=204)
            if request.method == "POST":
                value = request.headers.get("authorization", "")
                if re.fullmatch(r"Bearer [A-Za-z0-9._-]{1,4096}", value) is None:
                    return Response(status_code=400)
                self.authorization = value
                return Response(status_code=204)
            return Response(status_code=405)
        if request.method != "GET":
            return Response(status_code=405)

        auth = self.authorization
        inactive = {"active": False, "observedId": 0, "items": []}
        if auth is None:
            return self._result(inactive)
        cursor = request.query_params.get("after")
        if cursor is not None and re.fullmatch(r"[0-9]{1,19}", cursor) is None:
            return Response(status_code=400)
        try:
            with anyio.fail_after(4):
                async with httpx.AsyncClient(
                    base_url=self.origin, trust_env=False, follow_redirects=False,
                    headers={"X-PanWatch-Desktop-Session": self.session, "Authorization": auth},
                ) as client:
                    result = await self._load(client, None if cursor is None else int(cursor))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                if self.authorization == auth:
                    self.authorization = None
                return self._result(inactive)
            return Response(status_code=503)
        except (TimeoutError, httpx.HTTPError, TypeError, ValueError, KeyError):
            return Response(status_code=503)

        return self._result(result if self.authorization == auth else inactive)

    @staticmethod
    def _result(payload: dict) -> JSONResponse:
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @staticmethod
    async def _get(client: httpx.AsyncClient, path: str, params: dict | None = None) -> dict:
        response = await client.get(path, params=params)
        response.raise_for_status()
        envelope = response.json()
        data = envelope["data"]
        if not isinstance(data, dict):
            raise ValueError("Unexpected inbox response.")
        return data

    async def _load(self, client: httpx.AsyncClient, after: int | None) -> dict:
        summary = await self._get(client, "/api/notifications/summary")
        observed = int(summary["observed_id"])
        items: list[dict] = []
        next_page = None
        if after is not None and observed > after and summary["unread_count"]:
            # The inbox pages by time rather than ID. Traverse enough pages to
            # cover active workspaces without blocking the host indefinitely.
            for _ in range(5):
                query = {"view": "unread", "limit": 100}
                if next_page:
                    query["cursor"] = next_page
                page = await self._get(client, "/api/notifications", query)
                for item in page["items"]:
                    entry_id = int(item["id"])
                    title = item.get("title")
                    if after < entry_id <= observed and isinstance(title, str) and item.get("toast_eligible"):
                        items.append({"id": entry_id, "title": title[:180]})
                next_page = page["next_cursor"]
                if not next_page or len(items) >= 20:
                    break
        return {"active": True, "observedId": observed, "items": sorted(items, key=lambda entry: entry["id"])[-20:]}
