"""A synthetic HTTPS listener for verifying the exact Windows test transport."""

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import ssl


class TransportProbe(BaseHTTPRequestHandler):
    def do_POST(self):
        received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        valid = (
            self.path == "/transport-probe" and self.headers.get("Authorization") == "Bearer qa-transport-only"
            and received == {"plain": "synthetic", "escaped": 'QA "quote" and \\ backslash'}
        )
        body = json.dumps({"verified": valid}).encode()
        self.send_response(200 if valid else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--openssl", required=True)
    args = parser.parse_args()
    scripts = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("d14_upstream", scripts / "real-upstream.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.prepare(args.work, args.openssl)
    module.prepare(args.work / "wrong-ca", args.openssl)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(args.work / "server.pem", args.work / "tls-private/leaf.key")
    with HTTPServer(("127.0.0.1", 0), TransportProbe) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        module.save_json(args.work / "ready.json", {
            "port": server.server_port,
            "qa_ca_sha256": module.file_sha256(args.work / "qa-ca.pem"),
            "pin": module.public_key_pin(args.work / "server.pem", args.openssl),
        })
        server.serve_forever()
