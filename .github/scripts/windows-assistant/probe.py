"""Verify Assistant SSE and restart replay through the frozen RC9 sidecar."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "desktop/m0"))
import test_desktop_scheduled_alert as runtime

SOURCE = "0de82603ba22ead3a4e2eebc1827c2e76f94bd34"
VERSION = "0.27.1-rc.9"
MODEL = "qa-fixture"
PHRASE = "合成工作区助手验收通过"


def require(value, description):
    if not value:
        raise AssertionError(description)


def parse_sse(body):
    events = []
    for frame in body.decode().replace("\r\n", "\n").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if ": " in line and not line.startswith(":"))
        if "event" in fields:
            events.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    sequences = [sequence for sequence, _, _ in events]
    require(sequences == sorted(set(sequences)), "Assistant SSE sequence was not strictly increasing")
    return events


def send_events(stream):
    for delta, finish in (({"role": "assistant", "content": PHRASE[:6]}, None),
                          ({"content": PHRASE[6:]}, None), ({}, "stop")):
        chunk = {"id": "chatcmpl-qa", "created": 1, "model": MODEL, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        stream.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
        stream.flush()
        time.sleep(0.12)
    stream.write(b"data: [DONE]\n\n")


def exercise(backend, work, report):
    model_key = secrets.token_urlsafe(24)
    profile_password = secrets.token_urlsafe(24)
    observed = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            if (self.path != "/v1/chat/completions" or length <= 0 or length > 1024 * 1024
                    or self.headers.get("Authorization") != f"Bearer {model_key}"):
                self.send_error(400)
                return
            request = json.loads(self.rfile.read(length))
            if request.get("model") != MODEL or not request.get("messages"):
                self.send_error(400)
                return
            streaming = request.get("stream") is True
            observed.append(streaming)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
            self.end_headers()
            if streaming:
                send_events(self.wfile)
            else:
                self.wfile.write(json.dumps({"id": "chatcmpl-qa", "created": 1, "model": MODEL,
                    "object": "chat.completion", "choices": [{"index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": PHRASE}}]}).encode())

    work.mkdir(parents=True)
    home = work / "home"
    home.mkdir()
    runtime.wait_for.__kwdefaults__["seconds"] = 90
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        try:
            session = secrets.token_urlsafe(32)
            env = {key: os.environ[key] for key in
                   ("PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT") if key in os.environ}
            env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                       TMP=str(home), TEMP=str(home), TMPDIR=str(home), PYTHONUTF8="1",
                       PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
                       APP_VERSION=VERSION, PANWATCH_DESKTOP_RUNTIME="1", PANWATCH_DESKTOP_SESSION=session,
                       AI_BASE_URL=f"http://127.0.0.1:{provider.server_port}/v1", AI_API_KEY=model_key, AI_MODEL=MODEL)
            if sys.platform == "darwin":
                env["DYLD_FALLBACK_LIBRARY_PATH"] = str(backend.parent / "_internal/native")
            command = [str(backend), "--data-dir", str(work / "data"), "--port", "0",
                       "--controlled-shutdown", "--offline-fixture"]
            opener = build_opener(ProxyHandler({}))

            def fetch(base, path, data=None, token=None):
                require(path.startswith("/") and not path.startswith("//"), "Unexpected local endpoint")
                headers = {"X-PanWatch-Desktop-Session": session}
                if data is not None:
                    headers["Content-Type"] = "application/json"
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                body = json.dumps(data).encode() if data is not None else None
                with opener.open(Request(base + path, data=body, headers=headers), timeout=20) as response:
                    payload = response.read(1024 * 1024 + 1)
                    require(len(payload) <= 1024 * 1024, "Synthetic response exceeds its bound")
                    return response.headers.get("Content-Type", ""), payload

            def api(base, path, data=None, token=None):
                result = json.loads(fetch(base, path, data, token)[1])
                require(result["success"] is True, "Packaged API returned an unsuccessful response")
                return result["data"]

            def ready(base):
                _, response = fetch(base, "/_desktop/health")
                require(json.loads(response)["serviceVersion"] == VERSION, "Wrong installed sidecar version")

            def online(label):
                return runtime.launch(command, work / f"{label}.private.log", env, protocol="http",
                                      controlled=True, ready=ready)

            auth = {"username": "assistant-qa", "password": profile_password}
            report["stage"] = "first-launch"
            with online("first") as (base, first):
                report["stage"] = "authenticated-assistant-stream"
                api(base, "/api/auth/setup", auth)
                token = api(base, "/api/auth/login", auth)["token"]
                conversation = api(base, "/api/assistant/conversations", {}, token)
                path = f"/api/assistant/conversations/{conversation['id']}"
                task = api(base, path + "/tasks", {"content": "请用一句话向我问好。"}, token)
                require(task["status"] == "queued", "Assistant task did not queue")
                mime, body = fetch(base, task["event_url"], token=token)
                require(mime.startswith("text/event-stream"), "Assistant response was not SSE")
                events = parse_sse(body)
                names = [event for _, event, _ in events]
                tokens = [content["text"] for _, event, content in events if event == "token"]
                report["event_names"] = names
                report["token_event_count"] = len(tokens)
                require(tokens and names[-1:] == ["done"] and "".join(tokens) == PHRASE,
                        "Ordered SSE token content or terminal done differed")
                report["concatenated_token_text_matches_fixture"] = True
                snapshot = api(base, task["snapshot_url"], token=token)
                report["terminal_status"] = snapshot["status"]
                detail = api(base, path, token=token)
                require(snapshot["status"] == "completed", "Synthetic Assistant did not complete")
                require(any(message["role"] == "assistant" and message["content"] == PHRASE
                            for message in detail["messages"]), "Persisted Assistant answer differed")
                require(True in observed, "The backend did not request a streaming model response")
                report["stream_confirmed_at_provider"] = True
            require(first.returncode == 0, "First backend did not quit normally")

            report["stage"] = "restart-replay"
            with online("restart") as (base, second):
                require(second.pid != first.pid, "Backend process did not change")
                token = api(base, "/api/auth/login", auth)["token"]
                require(api(base, path, token=token)["messages"] == detail["messages"],
                        "Persisted conversation differed after restart")
                require(api(base, task["snapshot_url"], token=token)["status"] == snapshot["status"],
                        "Terminal status differed after restart")
                mime, replay = fetch(base, task["event_url"], token=token)
                require(mime.startswith("text/event-stream") and parse_sse(replay) == events, "Persisted SSE replay differed")
            require(second.returncode == 0, "Restarted backend did not quit normally")
            report.update(message_persisted_after_restart=True, identical_sse_replay_after_restart=True,
                          clean_worker_exit_codes=[first.returncode, second.returncode])
        finally:
            provider.shutdown()
            thread.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("backend", "metadata", "work", "receipt"):
        parser.add_argument(f"--{name}", required=True, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    metadata = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
    with args.backend.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(metadata["source_commit"] == SOURCE and metadata["version"] == VERSION
            and metadata["backend_sha256"] == digest, "Frozen RC9 backend identity differs")
    report = {"result": "FAIL", "source_commit": SOURCE, "version": VERSION, "backend_sha256": digest,
              "scope": "isolated synthetic model, Assistant SSE and restart"}
    try:
        exercise(args.backend, args.work, report)
        report.update(result="PASS", stage="complete")
    except (AssertionError, OSError, RuntimeError, ValueError, KeyError) as error:
        report["exception"] = type(error).__name__
        if isinstance(error, AssertionError) and error.args:
            report["assertion"] = error.args[0]
    finally:
        args.receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["result"] != "PASS":
        raise SystemExit("Installed Assistant acceptance failed; see the bounded receipt")


if __name__ == "__main__":
    main()
