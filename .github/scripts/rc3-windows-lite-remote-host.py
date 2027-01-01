"""Disposable loopback HTTPS fixture for the installed Lite launcher."""
import argparse
import json
from pathlib import Path
import secrets
import ssl
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop/m0"))
from test_remote_runtime import FixtureHandler, FixtureHTTP, FixtureState, make_ca

ACCOUNT = {"name": "Synthetic Windows Lite account", "amount": 42}


class Handler(FixtureHandler):
    def route(self):
        state = self.server.state
        with state.lock:
            event = None
            if self.path == "/api/version" and self.command == "GET":
                event = "version"
                self.send_data(200, {"version": "0.27.0-hosted-qa"})
            elif self.path == "/api/auth/status" and self.command == "GET":
                event = "auth_status_initialized" if state.auth_initialized else "auth_status_uninitialized"
                self.send_data(200, {"initialized": state.auth_initialized})
            elif self.path == "/api/auth/setup" and self.command == "POST":
                payload = self.read_data()
                if state.auth_initialized or payload != state.credentials or self.headers.get("X-PanWatch-Desktop-Session"):
                    event = "auth_setup_rejected"
                    self.send_data(400, {"error": "fixture setup did not match"})
                else:
                    state.auth_initialized = True
                    event = "auth_setup_exact_200"
                    self.send_data(200, {"token": state.token, "expires_at": "2099-01-01T00:00:00Z"})
            elif self.path == "/api/onboarding" and self.command == "GET":
                if not state.auth_initialized or self.headers.get("Authorization") != f"Bearer {state.token}":
                    event = "auth_followup_rejected"
                    self.send_data(401, {"error": "fixture requires the returned session"})
                else:
                    event = "auth_followup_bearer_200"
                    self.send_data(200, {"active_track": "main", "tracks": [], "deferred": True,
                                         "started": True, "tour_step": None, "steps": [], "completed": False,
                                         "models": [], "channels": [], "completed_count": 0, "required_count": 0})
            elif self.path == "/api/accounts" and self.command == "POST":
                if self.read_data() != ACCOUNT:
                    self.send_data(422, {"error": "bad synthetic record"})
                else:
                    state.positions[:] = [ACCOUNT]
                    event = "account_write"
                    self.send_data(201, ACCOUNT)
            elif self.path == "/api/accounts" and self.command == "GET":
                event = "account_read"
                self.send_data(200, state.positions)
            elif self.path == "/" or self.path.startswith("/assets/"):
                event = "unexpected_ui_request"
                self.send_data(404, {"error": "UI is shipped with the app"})
            else:
                self.send_data(404, {"error": "fixture route unavailable"})
            if event:
                with state.events.open("a", encoding="ascii") as events:
                    events.write(event + "\n")

    def log_error(self, *_args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("openssl")
    args = parser.parse_args()
    make_ca(args.work, args.openssl)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(args.work / "server.pem", args.work / "server.key")
    state = FixtureState()
    state.auth_initialized = False
    state.credentials = {"username": "desktopqa" + secrets.token_hex(5), "password": "Qa9" + secrets.token_hex(16)}
    (args.work / "auth-ui.json").write_text(json.dumps(state.credentials), encoding="ascii")
    state.events = args.work / "events.txt"
    state.events.touch()

    class HostFixture(FixtureHTTP):
        def __init__(self):
            super().__init__(state, tls)
            self.RequestHandlerClass = Handler

        def handle_error(self, *_args):
            pass

    with HostFixture() as service:
        (args.work / "port.txt").write_text(str(service.server_port), encoding="ascii")
        service.serve_forever()


if __name__ == "__main__":
    main()
