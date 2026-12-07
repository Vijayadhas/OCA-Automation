"""Shared test helpers: a temporary store and a fake OpenAI-compatible AI server."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.catalog import Catalog  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.store import Store  # noqa: E402

warnings.simplefilter("ignore", ResourceWarning)

# The small sample catalog (3 models, placeholder S- parts) keeps rule tests short and stable;
# REAL is the catalog built from captured OCA pages, which the app uses.
SAMPLE_FILE = ROOT / "tests" / "fixtures" / "sample_catalog.json"
CATALOG = Catalog.load(SAMPLE_FILE)
REAL = Catalog.load(ROOT / "data" / "catalog.json")


def temp_store(style: str = "oca") -> Store:
    return Store(Path(tempfile.mkdtemp()) / "test.db", style)


def settings(**overrides: str):
    """Settings that ignore the developer's own .env file."""
    base = {"AI_BASE_URL": "", "AI_MODEL": "", "AI_API_KEY": "", "POC_DATA_DIR": tempfile.mkdtemp(), "POC_OPEN_BROWSER": "0",
            "POC_CATALOG": str(SAMPLE_FILE)}
    base.update(overrides)
    return load_settings(env_file=Path(tempfile.mkdtemp()) / "none.env", overrides=base)


class FakeAI:
    """A local OpenAI-compatible /chat/completions server that answers from a list of replies.

    Each reply is a dict (sent back as the JSON content), a str (sent as-is), an int (an HTTP error),
    or (int, str) (an HTTP error with that body)."""

    def __init__(self, replies: list):
        self.replies = list(replies)
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization"),
                                      "agent": self.headers.get("User-Agent")})
                reply = fake.replies.pop(0) if fake.replies else {}
                if isinstance(reply, tuple):
                    data = reply[1].encode()
                    self.send_response(reply[0])
                elif isinstance(reply, int):
                    data = b'{"error": "rejected"}'
                    self.send_response(reply)
                else:
                    content = reply if isinstance(reply, str) else json.dumps(reply)
                    data = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
