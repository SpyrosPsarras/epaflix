#!/usr/bin/env python3
import contextlib
import importlib.util
import io
import json
import os
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

FILES = Path(__file__).resolve().parents[1] / "files"
ROUTES = {}
SEEN = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.answer()

    def answer(self):
        SEEN.append(self.path)
        code, body = ROUTES[self.path]
        data = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.send_response(code)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


SERVER = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
os.environ["CLIPROXY_URL"] = f"http://127.0.0.1:{SERVER.server_port}"
os.environ["CLIPROXY_API_KEY"] = "test-key"
SPEC = importlib.util.spec_from_file_location("heartbeat", FILES / "heartbeat.py")
heartbeat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(heartbeat)

CATALOG = (200, {"data": [{"id": "claude-haiku-5-5", "owned_by": "anthropic"}, {"id": "or-glm", "owned_by": "openrouter"}]})
LIMITED = (429, {"error": {"code": "rate_limit_error", "message": "Usage rate limited. Please try again later.",
                           "retry_after_seconds": 30, "type": "rate_limit_error"}, "type": "error"})


def at(hour, minute, second):
    fixed = datetime(2026, 12, 19, hour, minute, second, tzinfo=ZoneInfo("Europe/Oslo"))
    clock = type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: fixed)})
    return patch.object(heartbeat, "datetime", clock)


class HeartbeatTest(unittest.TestCase):
    def run_main(self, messages, catalog=CATALOG, when=(15, 6, 0)):
        ROUTES.clear()
        ROUTES.update({"/v1/models": catalog, "/v1/messages": messages})
        SEEN.clear()
        out = io.StringIO()
        with at(*when), patch.object(heartbeat.time, "sleep"), contextlib.redirect_stdout(out):
            heartbeat.main()
        return out.getvalue()

    def test_usage_limit_warns_and_succeeds(self):
        out = self.run_main(LIMITED)
        self.assertIn("warning: usage limit reached on claude-haiku-5-5: window not opened, retry_after 30s", out)
        self.assertEqual(SEEN.count("/v1/messages"), 1)

    def test_long_usage_limit_body_still_warns(self):
        long = (429, {"error": {"code": "rate_limit_error", "message": "x" * 5000, "retry_after_seconds": 7}})
        self.assertIn("retry_after 7s", self.run_main(long))

    def test_reply_succeeds(self):
        out = self.run_main((200, {"type": "message", "content": [{"type": "text", "text": "pong"}]}))
        self.assertIn('"pong"', out)

    def test_other_errors_fail(self):
        for messages in [
            (429, {"error": {"code": "overloaded_error", "type": "rate_limit_error"}}),
            (429, b"not json"),
            (401, {"error": {"code": "authentication_error"}}),
            (403, {"error": {"code": "permission_error"}}),
            (500, {"error": {"code": "api_error"}}),
            (200, {"type": "error"}),
        ]:
            with self.subTest(messages=messages), self.assertRaises(SystemExit):
                self.run_main(messages)

    def test_usage_limit_on_the_catalog_fails(self):
        with self.assertRaises(SystemExit):
            self.run_main((200, {"type": "message"}), catalog=LIMITED)

    def test_empty_catalog_fails(self):
        with self.assertRaises(SystemExit):
            self.run_main((200, {"type": "message"}), catalog=(200, {"data": [{"id": "x", "owned_by": "openrouter"}]}))

    def test_timing_guards_fail_without_probing(self):
        for when in [(14, 6, 0), (15, 7, 30)]:
            with self.subTest(when=when), self.assertRaises(SystemExit):
                self.run_main(LIMITED, when=when)
            self.assertNotIn("/v1/messages", SEEN)


if __name__ == "__main__":
    unittest.main()
