#!/usr/bin/env python3
"""Offline request, client generation and Kustomize fixtures for the hubs."""

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import anyio
import httpx2
from mcp.server.mcpserver import MCPServer
from starlette.requests import ClientDisconnect
from starlette.testclient import TestClient
import yaml

HUB = Path(__file__).resolve().parents[1]
ROOT = HUB.parents[1]
sys.path[:0] = [str(HUB / "files"), str(HUB / "tools")]
import hub_clients
import hub_services
import mcp_hub
import notion_grant
from upstream import Upstream, UpstreamError, attachment_route
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

logging.disable(logging.CRITICAL)
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "fixture", "version": "0"}}}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def auth(token):
    return {**HEADERS, "Authorization": "Bearer " + token}


def fixture(path, environment, names=("searxng",)):
    path.mkdir(parents=True, exist_ok=True)
    services = {"environment": environment, "services": list(names)}
    credentials = {"clients": {"fixture": digest(environment + ".fixture-client")}, "upstreams": {
        name: {"url": "https://" + environment + ".example.test/mcp", "token": environment + "-backend-fixture"}
        for name in names}}
    for name, value in (("services.json", services), ("credentials.json", credentials)):
        (path / name).write_text(json.dumps(value))
    return services, credentials


def backend(environment):
    def server():
        mcp = MCPServer(environment)

        @mcp.tool()
        def echo(value: str) -> str:
            return environment + ":" + value

        return mcp

    return mcp_hub.build_app({"fixture": digest(environment + "-backend-fixture")},
                             modules=[("/mcp", server)], ups=[])


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def app(self, environment, transport=None):
        path = self.home / environment
        fixture(path, environment, names=("searxng" if environment == "homelab" else "drive",))
        env = {"HUB_INSTANCE": environment, "HUB_SERVICES_FILE": str(path / "services.json"),
               "HUB_CREDENTIALS_FILE": str(path / "credentials.json")}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(mcp_hub, "Upstream", side_effect=lambda *args, **kwargs:
                             Upstream(*args, transport=transport, **kwargs)):
            return mcp_hub.configured_app()

    def test_no_legacy_mode(self):
        for name in ("load_clients", "upstreams", "CLIENTS_FILE"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(mcp_hub, name))
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "HUB_INSTANCE"):
            mcp_hub.configured_app()

    def test_requests_through_both_hubs_and_direct_backend_auth(self):
        with contextlib.ExitStack() as stack:
            clients = {}
            direct = {}
            for environment in hub_services.ENVIRONMENTS:
                app = backend(environment)
                direct[environment] = stack.enter_context(TestClient(app))
                clients[environment] = stack.enter_context(TestClient(
                    self.app(environment, httpx2.ASGITransport(app=app))))
            for environment, client in clients.items():
                own = environment + ".fixture-client"
                selected_path = "/searxng" if environment == "homelab" else "/drive"
                other = "work" if environment == "homelab" else "homelab"
                self.assertEqual(client.get("/healthz").status_code, 200)
                for token in (None, "wrong", other + ".fixture-client", "legacy-fixture"):
                    headers = HEADERS if token is None else auth(token)
                    self.assertEqual(client.post(selected_path, json=INIT, headers=headers).status_code, 401)
                reply = client.post(selected_path, json=INIT, headers=auth(own))
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json()["result"]["serverInfo"]["name"], environment)
                reply = client.post(selected_path, headers=auth(own), json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "echo", "arguments": {"value": "offline"}}})
                self.assertEqual(reply.json()["result"]["content"][0]["text"], environment + ":offline")
                for path in set(hub_services.PATHS.values()) - {selected_path}:
                    for method in ("get", "post", "delete"):
                        self.assertEqual(getattr(client, method)(path, headers=auth(own)).status_code, 404)
                for token in (None, own, other + "-backend-fixture", "legacy-fixture"):
                    headers = HEADERS if token is None else auth(token)
                    self.assertEqual(direct[environment].post("/mcp", json=INIT, headers=headers).status_code, 401)
                self.assertEqual(direct[environment].post("/mcp", json=INIT,
                    headers=auth(environment + "-backend-fixture")).status_code, 200)

    def test_work_hosted_requests_leave_homelab_without_them(self):
        for hosted, url, secret in (("notion", "https://mcp.notion.com/mcp", "mcp-hub-notion-grant"),
                                    ("vanta", "https://mcp.eu.vanta.com/mcp", "mcp-hub-vanta-grant")):
            with self.subTest(hosted=hosted):
                self.check_work_hosted_requests(hosted, url, secret)

    def check_work_hosted_requests(self, hosted, url, secret):
        synthetic_oauth_access_token = "synthetic-work-oauth-access"
        synthetic_read_result = {"jsonrpc": "2.0", "id": 2, "result": {
            "content": [{"type": "text", "text": "synthetic-work-page"}]}}
        forwarded = []

        async def notion(request):
            forwarded.append(request.headers.get("authorization"))
            body = await request.json()
            if body["method"] == "initialize":
                return JSONResponse({"jsonrpc": "2.0", "id": 1, "result": {
                    "serverInfo": {"name": "synthetic-notion", "version": "0"}}})
            return JSONResponse(synthetic_read_result)

        notion_app = Starlette(routes=[Route("/mcp", notion, methods=["POST"])])
        grant_data = {"client_id": "synthetic-work-client", "refresh_token": "synthetic-work-refresh",
                      "token_endpoint": "https://notion.example.test/token",
                      "access_token": synthetic_oauth_access_token, "expires_at": "9999999999"}
        with contextlib.ExitStack() as stack:
            clients = {}
            for environment, names in (("work", ("searxng", hosted)), ("homelab", ("searxng",))):
                path = self.home / environment
                services, credentials = fixture(path, environment, names=names)
                search_app = backend(environment)
                stack.enter_context(TestClient(search_app))
                if environment == "work":
                    credentials["upstreams"][hosted] = {"url": url}
                (path / "credentials.json").write_text(json.dumps(credentials))
                with patch.object(notion_grant.SecretStore, "read", return_value=(grant_data, "1")), \
                        patch.object(notion_grant, "post_form", side_effect=AssertionError), \
                        patch.object(notion_grant, "SecretStore", wraps=notion_grant.SecretStore) as store, \
                        patch.object(mcp_hub, "Upstream", side_effect=lambda name, *args, **kwargs:
                            Upstream(name, *args, transport=httpx2.ASGITransport(
                                app=notion_app if name == hosted else search_app), **kwargs)):
                    app = mcp_hub.instance_app(environment, path / "services.json", path / "credentials.json")
                    if environment == "homelab":
                        self.assertEqual(store.call_count, 0)
                    else:
                        self.assertEqual(store.call_args.args, ("mcp-hub-work", secret))
                clients[environment] = stack.enter_context(TestClient(app))
                generated = hub_clients.pi({}, "https://" + environment + ".example.test", "FIXTURE_TOKEN", services)
                self.assertEqual(set(generated["mcpServers"]), set(names))
            work_initialize = clients["work"].post("/" + hosted, json=INIT, headers=auth("work.fixture-client"))
            work_read = clients["work"].post("/" + hosted, headers=auth("work.fixture-client"), json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "synthetic_read", "arguments": {}}})
            self.assertEqual(work_initialize.status_code, 200)
            self.assertEqual(work_initialize.json()["result"]["serverInfo"]["name"], "synthetic-notion")
            self.assertEqual(work_read.json(), synthetic_read_result)
            self.assertEqual(forwarded, ["Bearer " + synthetic_oauth_access_token] * 2)
            for token in (None, "legacy-fixture", "homelab.fixture-client"):
                headers = HEADERS if token is None else auth(token)
                self.assertEqual(clients["work"].post("/" + hosted, json=INIT, headers=headers).status_code, 401)
            for route in ("/notion", "/vanta"):
                self.assertEqual(clients["homelab"].post(route, json=INIT,
                    headers=auth("homelab.fixture-client")).status_code, 404)
            for environment, client in clients.items():
                response = client.post("/searxng", json=INIT, headers=auth(environment + ".fixture-client"))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["result"]["serverInfo"]["name"], environment)

    def test_google_homelab_registration_only(self):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        spec = importlib.util.spec_from_file_location("google_gateway", HUB / "instances/google/gateway.py")
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        upstream_token = "synthetic-google-upstream-fixture"
        raw_requests = []
        gateway_requests = []

        async def raw(request):
            raw_requests.append(dict(request.headers))
            message = await request.json()
            if message["method"] == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "synthetic-google", "version": "0"}}
            elif message["method"] == "tools/list":
                result = {"tools": [{"name": name, "inputSchema": {"type": "object"}}
                                    for name in ("search_gmail_messages", "search_drive_files")]}
            else:
                self.assertEqual(message["method"], "tools/call")
                self.assertIn(message["params"]["name"], ("search_gmail_messages", "search_drive_files"))
                self.assertEqual(message["params"]["arguments"], {"query": "synthetic"})
                result = {"content": [{"type": "text", "text": "synthetic read result"}], "isError": False}
            return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "result": result})

        raw_app = Starlette(routes=[Route("/mcp", raw, methods=["POST"])])
        google_app = gateway.app(upstream_token, transport=httpx2.ASGITransport(app=raw_app))

        async def observe_gateway(scope, receive, send):
            gateway_requests.append(dict(scope["headers"]))
            await google_app(scope, receive, send)

        with contextlib.ExitStack() as stack:
            direct = stack.enter_context(TestClient(google_app))
            search_app = backend("homelab")
            work_app = backend("work")
            stack.enter_context(TestClient(search_app))
            stack.enter_context(TestClient(work_app))
            homelab_path, work_path = self.home / "homelab", self.home / "work"
            _, credentials = fixture(homelab_path, "homelab", names=("searxng", "gmail", "drive"))
            for name in ("gmail", "drive"):
                credentials["upstreams"][name] = {
                    "url": "http://workspace-mcp.mcp-hub-homelab.svc.cluster.local:8000/mcp",
                    "token": upstream_token}
            (homelab_path / "credentials.json").write_text(json.dumps(credentials))
            fixture(work_path, "work", names=("searxng",))

            def upstream(name, *args, **kwargs):
                app = observe_gateway if name in ("gmail", "drive") else search_app
                return Upstream(name, *args, transport=httpx2.ASGITransport(app=app), **kwargs)

            with patch.object(mcp_hub, "Upstream", side_effect=upstream):
                homelab = stack.enter_context(TestClient(mcp_hub.instance_app(
                    "homelab", homelab_path / "services.json", homelab_path / "credentials.json")))
            with patch.object(mcp_hub, "Upstream", side_effect=lambda *args, **kwargs:
                              Upstream(*args, transport=httpx2.ASGITransport(app=work_app), **kwargs)):
                work = stack.enter_context(TestClient(mcp_hub.instance_app(
                    "work", work_path / "services.json", work_path / "credentials.json")))
            for route in ("/gmail", "/drive"):
                before = len(raw_requests)
                for token in (None, "wrong", "work.fixture-client", "legacy-fixture"):
                    headers = HEADERS if token is None else auth(token)
                    self.assertEqual(homelab.post(route, json=INIT, headers=headers).status_code, 401)
                self.assertEqual(len(raw_requests), before)
                self.assertEqual(work.post(route, json=INIT, headers=auth("work.fixture-client")).status_code, 404)
                reply = homelab.post(route, json=INIT, headers=auth("homelab.fixture-client"))
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json()["result"]["serverInfo"]["name"], "synthetic-google")
                reply = homelab.post(route, headers=auth("homelab.fixture-client"), json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                self.assertEqual({tool["name"] for tool in reply.json()["result"]["tools"]},
                                 {"search_gmail_messages", "search_drive_files"})
                for name in ("search_gmail_messages", "search_drive_files"):
                    reply = homelab.post(route, headers=auth("homelab.fixture-client"), json={
                        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": name, "arguments": {"query": "synthetic"}}})
                    self.assertEqual(reply.json()["result"]["content"][0]["text"], "synthetic read result")
            for token in (None, "homelab.fixture-client", "work.fixture-client", "legacy-fixture"):
                before = len(raw_requests)
                headers = HEADERS if token is None else auth(token)
                self.assertEqual(direct.post("/mcp", json=INIT, headers=headers).status_code, 401)
                self.assertEqual(len(raw_requests), before)
            self.assertTrue(raw_requests)
            self.assertTrue(gateway_requests)
            self.assertTrue(all(headers.get(b"authorization") == ("Bearer " + upstream_token).encode()
                                for headers in gateway_requests))
            self.assertTrue(all("authorization" not in headers for headers in raw_requests))
            for client, environment in ((homelab, "homelab"), (work, "work")):
                reply = client.post("/searxng", json=INIT, headers=auth(environment + ".fixture-client"))
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json()["result"]["serverInfo"]["name"], environment)

    def test_drive_attachment_auth(self):
        gateway_requests = []

        async def download(request):
            gateway_requests.append((request.url.path, dict(request.headers)))

            async def chunks():
                yield b"%PDF-"
                yield b"fixture"

            return StreamingResponse(chunks(), media_type="application/pdf", headers={
                "content-disposition": 'attachment; filename="x.pdf"'})

        gateway = Starlette(routes=[Route("/attachments/{file_id}", download)])
        transport = httpx2.ASGITransport(app=gateway)
        homelab_path, work_path = self.home / "homelab", self.home / "work"
        fixture(homelab_path, "homelab", names=("searxng", "gmail", "drive"))
        _, credentials = fixture(work_path, "work", names=("searxng", "notion"))
        credentials["upstreams"]["notion"] = {"url": "https://mcp.notion.com/mcp"}
        (work_path / "credentials.json").write_text(json.dumps(credentials))
        grant_data = {"client_id": "synthetic-work-client", "refresh_token": "synthetic-refresh",
                      "token_endpoint": "https://notion.example.test/token",
                      "access_token": "synthetic-access", "expires_at": "9999999999"}
        with patch.object(mcp_hub, "Upstream", side_effect=lambda *args, **kwargs:
                          Upstream(*args, transport=transport, **kwargs)), \
                patch.object(notion_grant.SecretStore, "read", return_value=(grant_data, "1")), \
                patch.object(notion_grant, "post_form", side_effect=AssertionError):
            homelab = mcp_hub.instance_app("homelab", homelab_path / "services.json", homelab_path / "credentials.json")
            work = mcp_hub.instance_app("work", work_path / "services.json", work_path / "credentials.json")
        path = "/drive/attachments/0f8fc6d3-2f5e-4c1a-9b7e-3d2a1c0b9e8f"
        with TestClient(homelab) as client, TestClient(work) as work_client:
            for token in (None, "work.fixture-client", "wrong"):
                headers = {} if token is None else auth(token)
                self.assertEqual(client.get(path, headers=headers).status_code, 401)
                self.assertEqual(gateway_requests, [])
            response = client.get(path, headers={**auth("homelab.fixture-client"), "Cookie": "private=fixture"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"%PDF-fixture")
            self.assertEqual(response.headers["content-type"], "application/pdf")
            self.assertEqual(response.headers["content-disposition"], 'attachment; filename="x.pdf"')
            self.assertEqual(len(gateway_requests), 1)
            forwarded_path, forwarded = gateway_requests[0]
            self.assertEqual(forwarded_path, "/attachments/0f8fc6d3-2f5e-4c1a-9b7e-3d2a1c0b9e8f")
            self.assertEqual(forwarded["authorization"], "Bearer homelab-backend-fixture")
            self.assertNotIn("cookie", forwarded)
            for invalid in ("x", "0F8FC6D3-2F5E-4C1A-9B7E-3D2A1C0B9E8F"):
                self.assertEqual(client.get("/drive/attachments/" + invalid,
                                           headers=auth("homelab.fixture-client")).status_code, 404)
            self.assertEqual(client.get(path.replace("/drive/", "/gmail/"),
                                       headers=auth("homelab.fixture-client")).status_code, 404)
            self.assertEqual(work_client.get(path, headers=auth("work.fixture-client")).status_code, 404)
            self.assertEqual(len(gateway_requests), 1)
        legacy = mcp_hub.build_app({"fixture": digest("legacy-fixture")}, modules=(), ups=[
            ("/drive", Upstream("drive", "http://legacy.example.test/mcp", transport=transport))])
        with TestClient(legacy) as client:
            self.assertEqual(client.get(path, headers=auth("legacy-fixture")).status_code, 404)
        self.assertEqual(len(gateway_requests), 1)

    def test_attachment_stream_lifecycle(self):
        spec = importlib.util.spec_from_file_location("google_gateway", HUB / "instances/google/gateway.py")
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        file_id = "0f8fc6d3-2f5e-4c1a-9b7e-3d2a1c0b9e8f"
        gateway_token = "synthetic-google-stream-token"

        for level in ("gateway", "hub"):
            for case in ("timeout-before", "error-before", "timeout-after", "empty", "mcp"):
                with self.subTest(level=level, case=case):
                    class Body(httpx2.AsyncByteStream):
                        closed = False
                        reads = 0

                        async def __aiter__(self):
                            self.reads += 1
                            if case == "mcp":
                                yield b"%PDF-fixture"
                                return
                            if case == "timeout-after":
                                yield b"%PDF-"
                            if case == "error-before":
                                raise RuntimeError("synthetic-private-detail")
                            if case != "empty":
                                raise httpx2.ReadTimeout("synthetic-private-detail")

                        async def aclose(self):
                            await anyio.lowlevel.checkpoint()
                            self.closed = True

                    body = Body()

                    async def download(request):
                        return httpx2.Response(200, headers={
                            "content-type": "application/pdf",
                            "content-length": "0" if case == "empty" else "12",
                        }, stream=body)

                    transport = httpx2.MockTransport(download)
                    if level == "gateway":
                        app = gateway.app(gateway_token, transport=transport)
                        token = gateway_token
                        path = "/mcp" if case == "mcp" else "/attachments/" + file_id
                    else:
                        root = self.home / "homelab"
                        fixture(root, "homelab", names=("drive",))
                        with patch.object(mcp_hub, "Upstream", side_effect=lambda *args, **kwargs:
                                          Upstream(*args, transport=transport, **kwargs)):
                            app = mcp_hub.instance_app("homelab", root / "services.json", root / "credentials.json")
                        token = "homelab.fixture-client"
                        path = "/drive" if case == "mcp" else "/drive/attachments/" + file_id
                    messages = []
                    reads_at_start = []

                    async def observe(scope, receive, send):
                        async def record(message):
                            messages.append(message.copy())
                            if message["type"] == "http.response.start":
                                reads_at_start.append(body.reads)
                            await send(message)

                        await app(scope, receive, record)

                    with TestClient(observe, raise_server_exceptions=case == "timeout-after") as client:
                        if case == "timeout-after":
                            with self.assertRaises(httpx2.ReadTimeout):
                                client.get(path, headers=auth(token))
                            start = next(m for m in messages if m["type"] == "http.response.start")
                            self.assertEqual(start["status"], 200)
                            self.assertIn((b"content-length", b"12"), start["headers"])
                            chunks = [m for m in messages if m["type"] == "http.response.body"]
                            self.assertEqual(b"".join(m["body"] for m in chunks), b"%PDF-")
                            self.assertTrue(all(m.get("more_body", False) for m in chunks))
                        else:
                            response = client.get(path, headers=auth(token))
                            if case.endswith("before"):
                                self.assertEqual(response.status_code, 502)
                                self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
                                self.assertEqual(response.text, "upstream unavailable")
                            else:
                                self.assertEqual(response.status_code, 200)
                                self.assertEqual(response.content, b"" if case == "empty" else b"%PDF-fixture")
                                if case == "mcp":
                                    self.assertEqual(reads_at_start, [0])
                        self.assertTrue(body.closed)

    def test_attachment_cancellation_closes_upstream(self):
        for phase in ("first-read", "streaming"):
            with self.subTest(phase=phase):
                async def exercise():
                    reading = anyio.Event()
                    cancelled = False
                    messages = []

                    class Body(httpx2.AsyncByteStream):
                        closed = False

                        async def __aiter__(self):
                            if phase == "streaming":
                                yield b"%PDF-"
                            reading.set()
                            await anyio.sleep_forever()

                        async def aclose(self):
                            await anyio.lowlevel.checkpoint()
                            self.closed = True

                    body = Body()

                    async def download(request):
                        return httpx2.Response(200, stream=body)

                    up = Upstream("drive", "http://drive.example.test/mcp",
                                  transport=httpx2.MockTransport(download))
                    app = Starlette(routes=[attachment_route("/attachments/{file_id}", up)])

                    async def receive():
                        await anyio.sleep_forever()

                    async def send(message):
                        messages.append(message.copy())

                    async def request():
                        nonlocal cancelled
                        try:
                            await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                                       "http_version": "1.1", "method": "GET", "scheme": "http",
                                       "path": "/attachments/0f8fc6d3-2f5e-4c1a-9b7e-3d2a1c0b9e8f",
                                       "query_string": b"", "headers": []}, receive, send)
                        except anyio.get_cancelled_exc_class():
                            cancelled = True
                            raise

                    try:
                        with anyio.fail_after(2):
                            async with anyio.create_task_group() as group:
                                group.start_soon(request)
                                await reading.wait()
                                group.cancel_scope.cancel()
                        self.assertTrue(cancelled)
                        self.assertTrue(body.closed)
                        if phase == "first-read":
                            self.assertEqual(messages, [])
                        else:
                            self.assertEqual(messages[0]["status"], 200)
                            chunks = messages[1:]
                            self.assertEqual(b"".join(m["body"] for m in chunks), b"%PDF-")
                            self.assertTrue(all(m.get("more_body", False) for m in chunks))
                    finally:
                        await up.aclose()

                anyio.run(exercise)

    def test_attachment_disconnect_closes_upstream(self):
        for phase in ("http.response.start", "http.response.body"):
            for error in (OSError, ClientDisconnect):
                with self.subTest(phase=phase, error=error.__name__):
                    async def exercise():
                        messages = []

                        class Body(httpx2.AsyncByteStream):
                            closed = False

                            async def __aiter__(self):
                                yield b"%PDF-"
                                yield b"fixture"

                            async def aclose(self):
                                await anyio.lowlevel.checkpoint()
                                self.closed = True

                        body = Body()

                        async def download(request):
                            return httpx2.Response(200, stream=body)

                        up = Upstream("drive", "http://drive.example.test/mcp",
                                      transport=httpx2.MockTransport(download))
                        app = Starlette(routes=[attachment_route("/attachments/{file_id}", up)])

                        async def receive():
                            await anyio.sleep_forever()

                        async def send(message):
                            messages.append(message.copy())
                            if message["type"] == phase:
                                raise error()

                        try:
                            with anyio.fail_after(2), self.assertRaises(ClientDisconnect):
                                await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                                           "http_version": "1.1", "method": "GET", "scheme": "http",
                                           "path": "/attachments/0f8fc6d3-2f5e-4c1a-9b7e-3d2a1c0b9e8f",
                                           "query_string": b"", "headers": []}, receive, send)
                            self.assertEqual(messages[-1]["type"], phase)
                            self.assertEqual(messages[0]["status"], 200)
                            self.assertTrue(body.closed)
                        finally:
                            await up.aclose()

                    anyio.run(exercise)

    def test_invalid_instance_configuration_never_uses_legacy_defaults(self):
        path = self.home / "config"
        services, credentials = fixture(path, "homelab")
        bad_services = [None, {}, {**services, "environment": "legacy"},
                        {**services, "environment": "work"}, {**services, "services": []},
                        {**services, "services": ["unknown"]}, {**services, "services": ["searxng", "searxng"]},
                        {**services, "services": ["vaultwarden"]}, {**services, "services": ["vault-secret"]}]
        for value in bad_services:
            (path / "services.json").write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                mcp_hub.instance_app("homelab", path / "services.json", path / "credentials.json")
        (path / "services.json").write_text(json.dumps(services))
        bad_credentials = [None, {}, {**credentials, "clients": {}}, {**credentials, "clients": {"x": 7}},
                           {**credentials, "upstreams": {}},
                           {**credentials, "upstreams": {**credentials["upstreams"], "drive": {}}}]
        for connection in ({}, {"url": "https://up.example.test/mcp"},
                           {"url": "https://user:password@up.example.test/mcp", "token": "fixture"},
                           {"url": "file:///tmp/mcp", "token": "fixture"},
                           {"url": "https://up.example.test:bad/mcp", "token": "fixture"},
                           {"url": "https://up.example.test:0/mcp", "token": "fixture"},
                           {"url": "https://up.example.test/mcp?token=fixture", "token": "fixture"},
                           {"url": "https://up.example.test/mcp", "token": ""},
                           {"url": "https://up.example.test/mcp", "token": "homelab.fixture-client"},
                           {"url": "https://up.example.test/mcp", "token": "work.fixture-client"},
                           {"url": "https://up.example.test/mcp", "token": "line\nfixture"},
                           {"url": "https://up.example.test/mcp", "token": "fixture\x00"}):
            bad_credentials.append({**credentials, "upstreams": {"searxng": connection}})
        for value in bad_credentials:
            (path / "credentials.json").write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                mcp_hub.instance_app("homelab", path / "services.json", path / "credentials.json")
        with self.assertRaises(FileNotFoundError):
            mcp_hub.instance_app("homelab", path / "missing", path / "credentials.json")
        for env in ({"HUB_INSTANCE": "homelab"}, {"HUB_SERVICES_FILE": str(path)},
                    {"HUB_CREDENTIALS_FILE": str(path)}, {"HUB_INSTANCE": ""}):
            with patch.dict(os.environ, env, clear=True), self.assertRaises(ValueError):
                mcp_hub.configured_app()

    def test_vanta_is_work_only(self):
        for names in (["vanta"], ["searxng", "vanta"]):
            with self.assertRaisesRegex(ValueError, "work-only"):
                hub_services.validate_services({"environment": "homelab", "services": names}, "homelab")
            self.assertEqual(hub_services.validate_services({"environment": "work", "services": names}, "work")
                             ["services"], names)

    def test_instances_reject_retired_vault_routes_even_with_reader_marker(self):
        for environment in ("homelab", "work"):
            for name in ("vaultwarden", "vault-secret", "vault-attachment"):
                for marker in ({}, {"vault_reader": "restricted-v1"}):
                    config = {"environment": environment, "services": [name], **marker}
                    with self.subTest(environment=environment, service=name, marker=bool(marker)):
                        with self.assertRaises(ValueError):
                            hub_services.validate_services(config, environment)

    def test_client_cli_uses_same_allowlist_and_removes_stale_servers(self):
        homelab_config = hub_clients.pi({}, "https://homelab.example.test", "HOMELAB_MCP_TOKEN",
                                       services={"environment": "homelab", "services": ["searxng", "gmail", "drive"]})
        work_config = hub_clients.pi({}, "https://work.example.test", "WORK_MCP_TOKEN",
                                    services={"environment": "work", "services": ["searxng"]})
        self.assertEqual(set(homelab_config["mcpServers"]), {"searxng", "gmail", "drive"})
        self.assertFalse({"gmail", "drive"} & set(work_config["mcpServers"]))
        for config, env_var in ((homelab_config, "HOMELAB_MCP_TOKEN"), (work_config, "WORK_MCP_TOKEN")):
            for entry in config["mcpServers"].values():
                self.assertEqual(entry["headers"], {"Authorization": "Bearer ${" + env_var + "}"})
        for environment in hub_services.ENVIRONMENTS:
            path = self.home / environment
            names = ("searxng", "gmail", "drive") if environment == "homelab" else ("searxng",)
            services, _ = fixture(path, environment, names=names)
            for kind, register, key in (("pi", hub_clients.pi, "mcpServers"),
                                        ("claude", hub_clients.claude, "mcpServers"),
                                        ("opencode", hub_clients.opencode, "mcp")):
                target = path / (kind + ".json")
                initial = register({}, "https://legacy.example.test", "FIXTURE_TOKEN")
                initial[key]["unrelated"] = {"url": "https://unrelated.example.test"}
                target.write_text(json.dumps(initial))
                cmd = [sys.executable, str(HUB / "tools/hub_clients.py"), kind, str(target),
                       "https://" + environment + ".example.test", "FIXTURE_TOKEN", str(path / "services.json")]
                env = {**os.environ, "MCP_HUB_INSTANCE": environment}
                subprocess.run(cmd, env=env, check=True, capture_output=True)
                generated = json.loads(target.read_text())
                self.assertEqual(set(generated[key]), set(names) | {"unrelated"})
                if kind == "pi":
                    for name in names:
                        self.assertEqual(generated[key][name]["headers"], {"Authorization": "Bearer ${FIXTURE_TOKEN}"})
                for name in services["services"]:
                    self.assertEqual(generated[key][name]["url"],
                                     "https://" + environment + ".example.test" + hub_services.PATHS[name])
                before = target.stat().st_mtime_ns
                subprocess.run(cmd, env=env, check=True, capture_output=True)
                self.assertEqual(target.stat().st_mtime_ns, before)
                failed = subprocess.run(cmd, env={**env, "MCP_HUB_INSTANCE": "invalid"}, capture_output=True)
                self.assertNotEqual(failed.returncode, 0)
                self.assertEqual(target.stat().st_mtime_ns, before)
            codex = path / "codex"
            codex.mkdir()
            (codex / "config.toml").write_text(''.join(
                '[mcp_servers.' + name + ']\nurl="https://legacy.example.test/' + name + '"\n'
                for name in ("vaultwarden", "gmail", "drive")))
            calls = []
            hub_clients.codex(str(codex), "https://hub.example.test", "FIXTURE_TOKEN",
                              run=lambda cmd, **kwargs: calls.append(cmd), services=services)
            self.assertTrue(["codex", "mcp", "remove", "vaultwarden"] in calls)
            self.assertEqual({cmd[3] for cmd in calls if cmd[2] == "add"}, set(names))
            for name in {"gmail", "drive"} - set(names):
                self.assertIn(["codex", "mcp", "remove", name], calls)
            for cmd in calls:
                if cmd[2] == "add":
                    self.assertEqual(cmd[-2:], ["--bearer-token-env-var", "FIXTURE_TOKEN"])

    def test_notion_refresh_owns_only_each_instances_grant(self):
        writes = []
        refreshes = []
        real_grant = notion_grant.Grant

        def call(store, method, body=None):
            environment = "homelab" if "/mcp-hub-homelab/" in store.url else "work"
            self.assertIn("/namespaces/mcp-hub-" + environment + "/secrets/mcp-hub-notion-grant", store.url)
            if method == "PATCH":
                writes.append(store.url)
                return {}
            data = {"token_endpoint": "https://notion.example.test/token", "client_id": environment,
                    "refresh_token": environment + "-refresh-fixture", "expires_at": "0"}
            return {"metadata": {"resourceVersion": "1"},
                    "data": {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}}

        def post(url, form):
            refreshes.append(form["client_id"])
            self.assertTrue(form["refresh_token"] == form["client_id"] + "-refresh-fixture")
            return 200, {"access_token": "fixture-access", "refresh_token": "fixture-rotated", "expires_in": 3600}

        for environment in hub_services.ENVIRONMENTS:
            path = self.home / environment
            _, credentials = fixture(path, environment, names=("notion",))
            credentials["upstreams"]["notion"] = {"url": "https://mcp.notion.com/mcp"}
            (path / "credentials.json").write_text(json.dumps(credentials))
            with patch.object(notion_grant.SecretStore, "_call", call), \
                    patch.object(notion_grant, "Grant", side_effect=lambda store: real_grant(store, post=post)):
                app = mcp_hub.instance_app(environment, path / "services.json", path / "credentials.json")
                self.assertTrue(any(route.path == "/notion" for route in app.routes))
            self.assertIn("--instance " + environment, notion_grant.SecretStore(
                "mcp-hub-" + environment, "mcp-hub-notion-grant").bootstrap)
        self.assertEqual(refreshes, ["homelab", "work"])
        self.assertEqual(len(set(writes)), 2)
        path = self.home / "work"
        valid = {"client_id": "work", "token_endpoint": "https://notion.example.test/token",
                 "refresh_token": "synthetic-work-refresh", "expires_at": "0"}
        missing = notion_grant.urllib.error.HTTPError("https://kubernetes.example.test", 404, "missing", {}, None)
        with patch.object(notion_grant.SecretStore, "_call", side_effect=missing), \
                self.assertRaises(UpstreamError):
            mcp_hub.instance_app("work", path / "services.json", path / "credentials.json")
        with patch.object(notion_grant.SecretStore, "read", return_value=({"client_id": "work"}, "1")), \
                self.assertRaises(ValueError):
            mcp_hub.instance_app("work", path / "services.json", path / "credentials.json")
        with patch.object(notion_grant.SecretStore, "read", return_value=(valid, "1")), \
                patch.object(notion_grant, "Grant", side_effect=lambda store: real_grant(
                    store, post=lambda url, form: (400, {"error": "invalid_grant"}))), \
                self.assertRaises(UpstreamError):
            mcp_hub.instance_app("work", path / "services.json", path / "credentials.json")
        credentials = json.loads((path / "credentials.json").read_text())
        for override in ({"token": "synthetic-static-token"}, {"namespace": "mcp-hub-homelab"}):
            credentials["upstreams"]["notion"] = {"url": "https://mcp.notion.com/mcp", **override}
            (path / "credentials.json").write_text(json.dumps(credentials))
            with self.assertRaises(ValueError), \
                    patch.object(notion_grant.SecretStore, "read", side_effect=AssertionError):
                mcp_hub.instance_app("work", path / "services.json", path / "credentials.json")
        _, credentials = fixture(path, "work", names=("vanta",))
        for connection in ({"url": "https://mcp.vanta.com/mcp"}, {"url": "https://mcp.eu.vanta.com/mcp", "token": "x"}):
            credentials["upstreams"]["vanta"] = connection
            (path / "credentials.json").write_text(json.dumps(credentials))
            with self.assertRaises(ValueError), \
                    patch.object(notion_grant.SecretStore, "read", side_effect=AssertionError):
                mcp_hub.instance_app("work", path / "services.json", path / "credentials.json")
        self.assertIn("--service vanta --instance work", mcp_hub.HOSTED["vanta"][2]["bootstrap"])

    def test_bootstrap_targets_only_selected_namespace_without_auth_flows(self):
        spec = importlib.util.spec_from_file_location("bootstrap_notion", HUB / "tools/bootstrap-notion.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        for environment in hub_services.ENVIRONMENTS:
            with patch.object(bootstrap.subprocess, "run") as run:
                bootstrap._kubectl("fixture-context", "get", "secret", "mcp-hub-notion-grant",
                                   namespace="mcp-hub-" + environment)
                self.assertEqual(run.call_args.args[0][3:5], ["-n", "mcp-hub-" + environment])
            with patch.object(sys, "argv", ["bootstrap-notion.py", "--instance", environment]), \
                    patch.object(bootstrap, "_json", side_effect=AssertionError) as json_call, \
                    patch.object(bootstrap, "_existing", side_effect=AssertionError) as existing, \
                    patch.object(bootstrap, "_authorize", side_effect=AssertionError) as authorize, \
                    patch.object(bootstrap, "_kubectl", side_effect=AssertionError) as kubectl, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as missing_context_exit:
                    bootstrap.main()
                self.assertEqual(missing_context_exit.exception.code, 2)
                self.assertFalse(any(mock.called for mock in (json_call, existing, authorize, kubectl)))
            synthetic_tokens = (environment + "-synthetic-access", environment + "-synthetic-refresh")
            with patch.object(sys, "argv", ["bootstrap-notion.py", "--instance", environment,
                                             "--context", "fixture-context"]), \
                    patch.object(bootstrap, "_json", side_effect=[{"token_endpoint": "https://notion.example.test/token"},
                        {"access_token": synthetic_tokens[0], "refresh_token": synthetic_tokens[1]}]), \
                    patch.object(bootstrap, "_existing", return_value=None) as existing, \
                    patch.object(bootstrap, "_register", return_value=("fixture-client", "")) as register, \
                    patch.object(bootstrap, "_authorize", return_value=("fixture-code", "fixture-verifier")), \
                    patch.object(bootstrap, "_kubectl", return_value=subprocess.CompletedProcess([], 0)) as kubectl, \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                bootstrap.main()
                existing.assert_called_once_with("fixture-context", "mcp-hub-notion-grant",
                                                 namespace="mcp-hub-" + environment)
                self.assertEqual(register.call_args.kwargs["client_name"], "mcp-hub " + environment)
                self.assertEqual(kubectl.call_args.kwargs["namespace"], "mcp-hub-" + environment)
                self.assertEqual(json.loads(kubectl.call_args.kwargs["stdin"])["metadata"]["namespace"],
                                 "mcp-hub-" + environment)
                kubectl_args = kubectl.call_args.args
                self.assertEqual(kubectl_args, ("fixture-context", "create", "-f", "-"))
                secret_data = json.loads(kubectl.call_args.kwargs["stdin"])["data"]
                secret_stdin = " ".join(base64.b64decode(value).decode() for value in secret_data.values())
                self.assertTrue(all(token in secret_stdin for token in synthetic_tokens))
                self.assertTrue(all(token not in repr(kubectl_args) for token in synthetic_tokens))
                self.assertTrue(all(token not in output.getvalue() + errors.getvalue() for token in synthetic_tokens))
            with patch.object(bootstrap.subprocess, "run") as run:
                with self.assertRaises(TypeError):
                    bootstrap._kubectl("fixture-context", "get", "secret", "mcp-hub-notion-grant")
                run.assert_not_called()
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--context", "fixture-context"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as missing_instance:
            bootstrap.main()
        self.assertEqual(missing_instance.exception.code, 2)
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--service", "vanta", "--instance", "homelab",
                                         "--context", "fixture-context"]), \
                patch.object(bootstrap, "_json", side_effect=AssertionError) as json_call, \
                patch.object(bootstrap, "_existing", side_effect=AssertionError) as existing, \
                patch.object(bootstrap, "_kubectl", side_effect=AssertionError) as kubectl, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as homelab_vanta:
            bootstrap.main()
        self.assertEqual(homelab_vanta.exception.code, 2)
        self.assertFalse(any(mock.called for mock in (json_call, existing, kubectl)))
        synthetic_tokens = ("vanta-synthetic-access", "vanta-synthetic-refresh")
        with patch.object(sys, "argv", ["bootstrap-notion.py", "--service", "vanta", "--instance", "work",
                                         "--context", "fixture-context"]), \
                patch.object(bootstrap, "_json", side_effect=[{"token_endpoint": "https://vanta.example.test/token"},
                    {"access_token": synthetic_tokens[0], "refresh_token": synthetic_tokens[1]}]) as json_call, \
                patch.object(bootstrap, "_existing", return_value=None) as existing, \
                patch.object(bootstrap, "_register", return_value=("fixture-client", "")), \
                patch.object(bootstrap, "_authorize", return_value=("fixture-code", "fixture-verifier")) as authorize, \
                patch.object(bootstrap, "_kubectl", return_value=subprocess.CompletedProcess([], 0)) as kubectl, \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            bootstrap.main()
        self.assertEqual(json_call.call_args_list[0].args[0],
                         "https://mcp.eu.vanta.com/.well-known/oauth-authorization-server")
        existing.assert_called_once_with("fixture-context", "mcp-hub-vanta-grant", namespace="mcp-hub-work")
        self.assertEqual(authorize.call_args.args[2]["scope"], "mcp-api.all:write")
        self.assertEqual(json_call.call_args.args[1]["resource"], "https://mcp.eu.vanta.com")
        secret = json.loads(kubectl.call_args.kwargs["stdin"])
        self.assertEqual((secret["metadata"]["name"], secret["metadata"]["namespace"]),
                         ("mcp-hub-vanta-grant", "mcp-hub-work"))
        data = {key: base64.b64decode(value).decode() for key, value in secret["data"].items()}
        self.assertEqual(data["resource"], "https://mcp.eu.vanta.com")
        self.assertEqual((data["access_token"], data["refresh_token"]), synthetic_tokens)
        self.assertEqual(kubectl.call_args.args, ("fixture-context", "create", "-f", "-"))
        self.assertTrue(all(token not in output.getvalue() + errors.getvalue() for token in synthetic_tokens))


class RenderTests(unittest.TestCase):
    def test_homelab_stable_secret_requires_tracked_input_revision(self):
        annotation = "mcp-hub.epaflix.com/inputs-revision"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree(HUB / "files", root / "files", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HUB / "instances", root / "instances")
            overlay = root / "fixture-homelab"
            fixture(overlay, "homelab")
            config = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                      "resources": ["../instances/homelab"],
                      "secretGenerator": [{"name": "mcp-hub-instance", "namespace": "mcp-hub-homelab",
                                           "files": ["services.json", "credentials.json"],
                                           "options": {"disableNameSuffixHash": True}}]}
            (overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))

            def render(path):
                return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(path)])))

            documents = render(overlay)
            deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            template = deployment["spec"]["template"]
            self.assertEqual(deployment["metadata"]["namespace"], "mcp-hub-homelab")
            self.assertEqual(template["metadata"]["annotations"][annotation], "r5")
            volume = next(volume for volume in template["spec"]["volumes"] if volume["name"] == "instance")
            self.assertEqual(volume["secret"]["secretName"], "mcp-hub-instance")
            secret = next(doc for doc in documents if doc["kind"] == "Secret")
            self.assertEqual(secret["metadata"]["name"], "mcp-hub-instance")
            self.assertEqual(secret["metadata"]["namespace"], "mcp-hub-homelab")
            work = render(root / "instances/work")
            work_hub = next(doc for doc in work if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            self.assertEqual(work_hub["spec"]["template"]["metadata"]["annotations"][annotation], "r6")

            credentials = json.loads((overlay / "credentials.json").read_text())
            credentials["upstreams"]["searxng"]["token"] = "synthetic-rotated-upstream"
            (overlay / "credentials.json").write_text(json.dumps(credentials))
            rotated = render(overlay)
            rotated_secret = next(doc for doc in rotated if doc["kind"] == "Secret")
            self.assertNotEqual(rotated_secret["data"], secret["data"])
            self.assertEqual(next(doc for doc in rotated if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub"), deployment)

            path = root / "instances/homelab/kustomization.yaml"
            path.write_text(path.read_text().replace('"r5"', '"synthetic-r6"'))
            revised = render(overlay)
            rolled = next(doc for doc in revised if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
            self.assertNotEqual(rolled["spec"]["template"], template)
            self.assertEqual(rolled["spec"]["template"]["metadata"]["annotations"][annotation], "synthetic-r6")
            rolled["spec"]["template"]["metadata"]["annotations"][annotation] = "r5"
            self.assertEqual(revised, rotated)
            self.assertEqual(render(root / "instances/work"), work)

            original_homelab = render(overlay)
            original_search = render(root / "instances/searxng")
            work_overlay = root / "fixture-work"
            fixture(work_overlay, "work", names=("searxng", "notion"))
            credentials = json.loads((work_overlay / "credentials.json").read_text())
            credentials["upstreams"]["notion"] = {"url": "https://mcp.notion.com/mcp"}
            (work_overlay / "credentials.json").write_text(json.dumps(credentials))
            config["resources"] = ["../instances/work"]
            config["secretGenerator"][0]["namespace"] = "mcp-hub-work"
            (work_overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))
            original_work = render(work_overlay)
            original_work_secret = next(doc for doc in original_work if doc["kind"] == "Secret")
            original_work_template = next(doc for doc in original_work if doc["kind"] == "Deployment"
                                          and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            credentials["clients"]["fixture"] = digest("work.synthetic-rotated-client")
            (work_overlay / "credentials.json").write_text(json.dumps(credentials))
            rotated_work = render(work_overlay)
            rotated_work_secret = next(doc for doc in rotated_work if doc["kind"] == "Secret")
            rotated_work_template = next(doc for doc in rotated_work if doc["kind"] == "Deployment"
                                         and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            self.assertNotEqual(rotated_work_secret["data"], original_work_secret["data"])
            self.assertEqual(rotated_work_template, original_work_template)
            path = root / "instances/work/kustomization.yaml"
            path.write_text(path.read_text().replace('"r6"', '"synthetic-r7"'))
            revised_work = render(work_overlay)
            revised_work_template = next(doc for doc in revised_work if doc["kind"] == "Deployment"
                                         and doc["metadata"]["name"] == "mcp-hub")["spec"]["template"]
            self.assertNotEqual(revised_work_template, original_work_template)
            self.assertEqual(revised_work_template["metadata"]["annotations"][annotation], "synthetic-r7")
            revised_work_template["metadata"]["annotations"][annotation] = "r6"
            self.assertEqual(revised_work, rotated_work)
            self.assertEqual(render(root / "instances/searxng"), original_search)
            self.assertEqual(render(overlay), original_homelab)

    def test_synthetic_secret_injection_and_independent_rollouts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree(HUB / "files", root / "files", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HUB / "instances", root / "instances")
            code_hashes = []
            for environment in hub_services.ENVIRONMENTS:
                overlay = root / ("fixture-" + environment)
                fixture(overlay, environment)
                config = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                          "resources": ["../instances/" + environment],
                          "secretGenerator": [{"name": "mcp-hub-instance", "namespace": "mcp-hub-" + environment,
                                               "files": ["services.json", "credentials.json"]}]}
                (overlay / "kustomization.yaml").write_text(yaml.safe_dump(config))

                def render():
                    result = subprocess.run(["kustomize", "build", str(overlay)], check=True, capture_output=True, text=True)
                    return list(yaml.safe_load_all(result.stdout))

                documents = render()
                deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
                pod = deployment["spec"]["template"]["spec"]
                self.assertEqual(deployment["metadata"]["namespace"], "mcp-hub-" + environment)
                self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
                self.assertEqual(deployment["spec"]["replicas"], 1)
                container = pod["containers"][0]
                for probe in ("readinessProbe", "livenessProbe"):
                    self.assertEqual(container[probe]["httpGet"]["path"], "/healthz")
                secret = next(doc for doc in documents if doc["kind"] == "Secret")
                volume = next(volume for volume in pod["volumes"] if volume["name"] == "instance")
                self.assertEqual(volume["secret"]["secretName"], secret["metadata"]["name"])
                self.assertFalse(volume["secret"].get("optional", False))
                app = next(doc for doc in documents if doc["kind"] == "ConfigMap" and "mcp_hub.py" in doc["data"])
                self.assertNotIn("clients.json", app["data"])
                code_hashes.append(app["metadata"]["name"])
                roles = {doc["metadata"]["name"]: doc["rules"][0]["resourceNames"]
                         for doc in documents if doc["kind"] == "Role"}
                self.assertEqual(set(roles), {"mcp-hub-notion-grant"} | (
                    {"mcp-hub-outlook-grant", "mcp-hub-vanta-grant"} if environment == "work" else set()))
                self.assertTrue(all(names == [name] for name, names in roles.items()))
                hub_bindings = {doc["metadata"]["name"] for doc in documents if doc["kind"] == "RoleBinding"
                                and doc["subjects"] == [{"kind": "ServiceAccount", "name": "mcp-hub",
                                                         "namespace": "mcp-hub-" + environment}]}
                self.assertEqual(hub_bindings, {"mcp-hub-notion-grant"} | (
                    {"mcp-hub-vanta-grant"} if environment == "work" else set()))
                credentials = json.loads((overlay / "credentials.json").read_text())
                credentials["clients"]["fixture"] = digest(environment + ".rotated-fixture")
                (overlay / "credentials.json").write_text(json.dumps(credentials))
                rolled = next(doc for doc in render() if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "mcp-hub")
                self.assertNotEqual(rolled["spec"]["template"], deployment["spec"]["template"])
            self.assertEqual(len(set(code_hashes)), 1)

    def test_argocd_automates_hubs_and_runtimes_with_distinct_self_heal_policies(self):
        result = subprocess.run(["kustomize", "build", str(ROOT / "2-k3s/11.argocd/apps")],
                                check=True, capture_output=True, text=True)
        apps = {doc["metadata"]["name"]: doc for doc in yaml.safe_load_all(result.stdout)}
        for environment in hub_services.ENVIRONMENTS:
            app = apps["mcp-hub-" + environment]
            self.assertEqual(app["spec"]["syncPolicy"]["automated"], {"selfHeal": True, "prune": True})
            self.assertEqual(app["spec"]["destination"]["namespace"], "mcp-hub-" + environment)
            runtime_sync = apps["t3code-" + environment]["spec"]["syncPolicy"]["automated"]
            self.assertTrue(runtime_sync["prune"])
            self.assertFalse(runtime_sync.get("selfHeal", False))
        self.assertNotIn("vault-reader-homelab", apps)
        self.assertNotIn("mcp-hub", apps)


if __name__ == "__main__":
    unittest.main()
