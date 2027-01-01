"""Inject one bounded upstream delay during a disposable QA migration."""

import asyncio
import json
from pathlib import Path
from time import monotonic


DELAY_SECONDS = 12


class VersionTimeout:
    def __init__(self, app, directory, run):
        self.app = app
        self.path = f"/_qa/version-reopen/{run}"
        self.output = Path(directory) / "version-retry.json"
        self.armed = False
        self.first_started = None
        self.evidence = {"delay_ms": DELAY_SECONDS * 1000, "requests": []}

    def save(self):
        temporary = self.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.evidence, indent=2) + "\n")
        temporary.replace(self.output)

    def milliseconds(self):
        return round((monotonic() - self.first_started) * 1000)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        route = (scope["method"], scope["path"])
        if route == ("POST", self.path):
            self.armed = True
            self.save()
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        if not self.armed or route != ("GET", "/api/version") or len(self.evidence["requests"]) >= 2:
            return await self.app(scope, receive, send)

        first = self.first_started is None
        if first:
            self.first_started = monotonic()
        observation = {"started_ms": self.milliseconds(), "delayed": first}
        self.evidence["requests"].append(observation)
        self.save()
        if first:
            await asyncio.sleep(DELAY_SECONDS)

        async def record(message):
            await send(message)
            if message["type"] == "http.response.start":
                observation["status"] = message["status"]
                self.save()
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                observation["response_sent_ms"] = self.milliseconds()
                self.save()

        await self.app(scope, receive, record)
