"""Coordinate an isolated guest with the exact-source paused PanWatch scheduler."""

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
from time import time


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def history(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def database_state(work, run):
    path = work / "run/upstream-data/panwatch.db"
    name = f"QA Desktop Cloud alert {run[:8]}"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT rule.id, rule.repeat_mode, rule.market_hours_mode, rule.notify_channel_ids,
                      rule.condition_group, stock.symbol, stock.market
               FROM price_alert_rules AS rule JOIN stocks AS stock ON stock.id = rule.stock_id
               WHERE rule.name = ?""", (name,),
        ).fetchall()
        require(len(rows) == 1, "Expected one uniquely named cloud rule in SQLite")
        rule, repeat, hours, channels, group, symbol, market = rows[0]
        require((repeat, hours, json.loads(channels), market, symbol) == ("once", "always", [], "CN", "600987"),
                "Unexpected rule policy or configured outgoing channels")
        condition = json.loads(group)["items"]
        require(len(condition) == 1 and condition[0]["type"] == "price" and condition[0]["op"] == ">="
                and condition[0]["value"] == 40, "Wrong synthetic price threshold")
        hits = db.execute("SELECT id FROM price_alert_hits WHERE rule_id = ?", (rule,)).fetchall()
        notices = db.execute(
            "SELECT id, subject_id FROM notification_events WHERE event_type = 'price_alert_hit'"
        ).fetchall()
        channels = db.execute("SELECT COUNT(*) FROM notify_channels WHERE enabled = 1").fetchone()[0]
    require(channels == 0, "An external notification channel was enabled")
    return {
        "rule_id": rule, "rule_name": name, "hit_ids": [hit[0] for hit in hits],
        "notices": [{"id": notice, "subject_id": subject} for notice, subject in notices], "enabled_channels": channels,
    }


class ScheduleControl:
    """QA-only TLS handshake. The guest proves its owned processes exited before sending arm."""

    def __init__(self, app, work):
        self.app = app
        self.work = work
        self.identity = read(work / "d14-private.json")

    async def __call__(self, scope, receive, send):
        from starlette.requests import Request
        from starlette.responses import JSONResponse

        path = scope.get("path")
        if scope["type"] == "http" and path in {"/__qa_d14/arm", "/__qa_d14/state"}:
            request = Request(scope, receive=receive)
            supplied = request.headers.get("x-panwatch-qa-key", "")
            if not secrets.compare_digest(supplied, self.identity["control_key"]):
                return await JSONResponse({"error": "forbidden"}, status_code=403)(scope, receive, send)
            try:
                if path.endswith("/arm") and request.method == "POST":
                    proof = self.arm(await request.json())
                elif path.endswith("/state") and request.method == "GET":
                    proof = self.state()
                else:
                    return await JSONResponse({"error": "method"}, status_code=405)(scope, receive, send)
            except (OSError, ValueError, sqlite3.Error) as error:
                return await JSONResponse({"error": str(error)}, status_code=409)(scope, receive, send)
            return await JSONResponse(proof, headers={"cache-control": "no-store"})(scope, receive, send)

        async def observe(message):
            if scope["type"] == "http" and path in {"/api/price-alerts", "/api/notifications",
                                                   "/api/price-alerts/hits/today"} and message["type"] == "http.response.start":
                row = {
                    "path": path, "method": scope["method"], "status": message["status"], "time": time(),
                    "authenticated": any(name.lower() == b"authorization" and value[:7].lower() == b"bearer "
                                         and bool(value[7:].strip()) for name, value in scope["headers"]),
                }
                with (self.work / "d14-requests.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
            await send(message)

        await self.app(scope, receive, observe)

    def arm(self, guest):
        root = self.work
        require(guest.get("run") == self.identity["run"] and guest.get("app_running") is False
                and guest.get("worker_running") is False and guest.get("app_exit_code") == 0,
                "The native desktop and its owned gateway must exit before arming")
        require(not (root / "arm-alert").exists() and not (root / "scan-times").exists(),
                "Scheduler ran or was armed before the guest completed normal quit")
        state = database_state(root, guest["run"])
        require(state["rule_id"] == guest.get("rule_id") and not state["hit_ids"] and not state["notices"],
                "Expected the authenticated guest rule and no hits or notifications before arming")
        requests = history(root / "d14-requests.jsonl")
        writes = [item for item in requests if item["path"] == "/api/price-alerts" and item["method"] == "POST"
                  and item["authenticated"] and 200 <= item["status"] < 300]
        require(len(writes) == 1, "The production API did not record one authenticated rule POST")
        receipt = {"guest": guest, "authenticated_rule_post_status": writes[0]["status"],
                   "armed_at": time(), "state_before_arming": state}
        write(root / "d14-arm-receipt.json", receipt)
        (root / "arm-alert").touch(exist_ok=False)
        return {"armed": True}

    def state(self):
        root = self.work
        marker = root / "scan-times"
        scans = [float(line) for line in marker.read_text().splitlines()] if marker.is_file() else []
        if len(scans) < 3:
            return {"ready": False, "scans": len(scans)}
        state = database_state(root, self.identity["run"])
        armed = read(root / "d14-arm-receipt.json")
        require(len(scans) == 3 and min(scans) > armed["armed_at"], "Expected exactly three completed scans after arming")
        require(len(state["hit_ids"]) == len(state["notices"]) == 1, "Expected one cloud hit and one notice")
        require(state["notices"][0]["subject_id"] == str(state["hit_ids"][0]), "The notice refers to a different hit")
        outcome = {"ready": True, "scans": scans, "state_after_scans": state}
        write(root / "d14-ready-receipt.json", outcome)
        return outcome


def run(app, work, audit_class):
    from apscheduler.events import EVENT_JOB_EXECUTED
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from test_desktop_scheduled_alert import run_remote

    start = AsyncIOScheduler.start

    def start_with_budget(scheduler, *args, **kwargs):
        if scheduler.get_job("price_alert_scan") is not None:
            completed = 0

            def executed(event):
                nonlocal completed
                if event.job_id == "price_alert_scan":
                    completed += 1
                    if completed == 3:
                        scheduler.pause_job("price_alert_scan")

            scheduler.add_listener(executed, EVENT_JOB_EXECUTED)
        return start(scheduler, *args, **kwargs)

    AsyncIOScheduler.start = start_with_budget
    app.add_middleware(audit_class, output=work / "requests.jsonl")
    app.add_middleware(ScheduleControl, work=work)
    run_remote(work, work / "server.pem", work / "tls-private/leaf.key")


def verify_after_shutdown(work, run, cloud_exit, guest):
    armed = read(work / "d14-arm-receipt.json")
    ready = read(work / "d14-ready-receipt.json")
    state = database_state(work, run)
    scans = [float(line) for line in (work / "scan-times").read_text().splitlines()]
    require(cloud_exit == 0 and scans == ready["scans"] and len(scans) == 3 and min(scans) > armed["armed_at"],
            "Expected a clean cloud stop after three scans, all following normal desktop exit")
    require(state == ready["state_after_scans"], "Persisted rule, hit or notification changed during desktop reopen")
    first_quit = guest["quit_attempts"][0]
    require(all(armed["guest"][key] == first_quit[key]
                for key in ("app_pid", "worker_pid", "app_running", "worker_running", "app_exit_code")),
            "The scheduler was armed against a different guest process challenge")
    require(guest["d14"]["rule_id"] == state["rule_id"]
            and guest["d14"]["notification_id"] == state["notices"][0]["id"]
            and guest["d14"]["native_inbox_read"] is True,
            "The reopened native inbox did not show the same cloud notice")
    notice_reads = [item for item in history(work / "d14-requests.jsonl")
                    if item["path"] == "/api/notifications" and item["method"] == "GET" and item["time"] > scans[-1]
                    and item["authenticated"] and 200 <= item["status"] < 300]
    require(len(notice_reads) > 0, "The reopened client sent no authenticated notification request")
    return {
        "desktop_exited_before_arming": True, "authenticated_rule_post_status": armed["authenticated_rule_post_status"],
        "cloud_exit_code": cloud_exit, "armed_at": armed["armed_at"], "scheduled_scan_times": scans,
        "persisted": state, "native_inbox_read": True, "authenticated_notification_reads": len(notice_reads),
    }
