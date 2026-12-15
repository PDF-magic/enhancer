"""Test the real shell setup entry point against a deterministic local API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parents[2]


def test_setup_preserves_nonempty_custom_endpoint():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self, payload, status=200):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(self.path)
            if self.path == "/api/tags":
                self.respond({"models": [{"name": "fixture:latest", "size": 100}]})
            else:
                self.respond({"error": "unexpected endpoint"}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            if self.path == "/api/show":
                self.respond({"capabilities": ["completion", "vision"]})
            else:
                self.respond({"error": "unexpected mutation"}, 400)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run(["bash", str(ROOT / "setup/ollama.sh"),
                                     "--endpoint", f"http://127.0.0.1:{server.server_port}/api/chat"],
                                    capture_output=True, text=True, timeout=20, check=True)
            assert "fixture:latest" in result.stdout
            assert calls[0] == "/api/tags"
            assert [call[0] for call in calls if isinstance(call, tuple)] == ["/api/show"]
        finally:
            server.shutdown()
            worker.join(timeout=5)
