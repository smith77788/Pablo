"""Offline HTTP mock and actual MCP SDK protocol tests (no production network)."""

import json
import unittest

import httpx
from pydantic import AnyUrl
from mcp.shared.memory import create_connected_server_and_client_session

from infragram_mcp.client import AdapterError, InfragramClient, PRODUCTION_API_URL
from infragram_mcp.server import create_server

KEY = "bm_" + "A" * 43
SENSITIVE = "synthetic-sensitive-data"

def response(status, payload):
    return httpx.Response(status, json=payload)


def identity(scopes=None, admin=False):
    return {"owner_id": 123, "admin": admin, "scopes": ["read"] if scopes is None else scopes, "key_id": 456}


def overview(accounts=4, operations=7):
    return {"jsonrpc": "2.0", "id": 1, "result": {
        "isError": False,
        "content": [{"type": "text", "text": SENSITIVE}],
        "structuredContent": {"accounts": accounts, "operations": operations, "crm_contacts": 91,
                              "phone": SENSITIVE, "owner_id": 123}
    }}


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def client(self, handler, key=KEY):
        return InfragramClient(api_key=key, transport=httpx.MockTransport(handler))

    async def test_public_status_never_sends_key(self):
        async def handler(req):
            self.assertEqual(str(req.url), PRODUCTION_API_URL + "/api/v1/health")
            self.assertEqual(req.method, "GET")
            self.assertNotIn("Authorization", req.headers)
            return response(200, {"status": "ok", "service": "Infragram REST API v1", "extra": SENSITIVE})
        out = await self.client(handler).api_status()
        self.assertEqual(out.model_dump(), {"status": "ok", "service": "Infragram REST API v1"})

    async def test_readiness_false_and_true_are_status_only(self):
        for status, ready in [(503, False), (200, True)]:
            async def handler(req):
                self.assertEqual(req.url.path, "/health/ready")
                self.assertNotIn("Authorization", req.headers)
                return response(status, {"ok": ready, "db": {"secret": SENSITIVE}, "poller": {"id": 456}})
            out = await self.client(handler).service_readiness()
            self.assertEqual(out.model_dump(), {"ready": ready})

    async def test_readiness_inconsistent_or_missing_rejected(self):
        for status, body in [(503, {"ok": True}), (200, {"ok": False}), (200, {"ok": 1}), (200, {})]:
            async def handler(req):
                return response(status, body)
            with self.assertRaises(AdapterError):
                await self.client(handler).service_readiness()

    async def test_read_key_checked_before_overview_and_projection(self):
        paths = []
        async def handler(req):
            paths.append(req.url.path)
            self.assertEqual(req.headers["Authorization"], "Bearer " + KEY)
            if req.url.path == "/api/v1/me":
                self.assertEqual(req.method, "GET")
                return response(200, identity())
            self.assertEqual(req.url.path, "/mcp")
            self.assertEqual(req.method, "POST")
            self.assertEqual(req.headers["MCP-Protocol-Version"], "2025-06-18")
            self.assertEqual(json.loads(req.content), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "infragram_overview", "arguments": {}}})
            return response(200, overview())
        out = await self.client(handler).owned_resource_counts()
        self.assertEqual(paths, ["/api/v1/me", "/mcp"])
        self.assertEqual(out.model_dump(), {"accounts": 4, "operations": 7})

    async def test_unconfigured_legacy_and_admin_like_keys_fail_before_http(self):
        async def reject(req):
            self.fail("unapproved key sent")
        for key in (None, "", "example-secret", "bm_short"):
            c = self.client(reject, key)
            with self.assertRaises(AdapterError):
                await c.owned_resource_counts()

    async def test_admin_write_scope_denied_and_no_overview_call(self):
        for body in (identity(["read", "write"]), identity(admin=True), identity([]),
                     {"owner_id": 123, "scopes": ["read"], "key_id": 456},
                     identity(["write"])):
            async def handler(req):
                self.assertEqual(req.url.path, "/api/v1/me")
                return response(200, body)
            with self.assertRaisesRegex(AdapterError, "only scope is read"):
                await self.client(handler).owned_resource_counts()

    async def test_redirect_not_followed_credential_not_relayed(self):
        calls = []
        async def handler(req):
            calls.append(str(req.url))
            return httpx.Response(307, headers={"location": "https://example.invalid/secret"})
        with self.assertRaises(AdapterError) as err:
            await self.client(handler).owned_resource_counts()
        self.assertEqual(calls, [PRODUCTION_API_URL + "/api/v1/me"])
        self.assertNotIn(KEY, str(err.exception))
        self.assertNotIn("example.invalid", str(err.exception))

    async def test_missing_wrong_host_path_credentials_query_rejected(self):
        for url in ("http://infragram.up.railway.app", "https://evil.example",
                    PRODUCTION_API_URL + "/api/v1", PRODUCTION_API_URL + "?x=1",
                    "https://user@infragram.up.railway.app"):
            with self.assertRaises(AdapterError):
                InfragramClient(url, KEY)

    async def test_upstream_denial_timeout_oversize_html_duplicate_and_error_safe(self):
        cases = [
            response(401, {"error": KEY}), response(403, {"error": KEY}), response(429, {"error": KEY}),
            response(500, {"error": KEY}), response(200, {"huge": "x" * 9000}),
            httpx.Response(200, text=SENSITIVE),
            httpx.Response(200, content=b'{"status":"ok","status":"bad"}',
                           headers={"content-type": "application/json"}),
            RuntimeError(KEY)
        ]
        for case in cases:
            async def handler(req):
                if isinstance(case, Exception):
                    raise case
                return case
            with self.assertRaises(AdapterError) as err:
                await self.client(handler).api_status()
            self.assertNotIn(KEY, str(err.exception))
            self.assertNotIn(SENSITIVE, str(err.exception))

    async def test_bad_mcp_results_do_not_become_zero_counts(self):
        for bad in (overview(accounts=True), overview(operations=-1),
                    {"jsonrpc": "2.0", "id": 1, "error": {"message": KEY}},
                    {"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": []}},
                    {"jsonrpc": "2.0", "id": 1, "result": {"isError": False, "content": []}},
                    dict(overview(), id=True)):
            async def handler(req):
                return response(200, identity() if req.url.path == "/api/v1/me" else bad)
            with self.assertRaises(AdapterError) as err:
                await self.client(handler).owned_resource_counts()
            self.assertNotIn(KEY, str(err.exception))

    async def test_actual_sdk_tools_list_call_and_safe_schema(self):
        requests = []
        async def handler(req):
            requests.append(req.url.path)
            if req.url.path == "/api/v1/health":
                return response(200, {"status": "ok", "service": "Infragram REST API v1"})
            if req.url.path == "/health/ready":
                return response(503, {"ok": False, "db": {"secret": SENSITIVE}})
            if req.url.path == "/api/v1/me":
                return response(200, identity())
            self.assertEqual(req.url.path, "/mcp")
            return response(200, overview())
        server = create_server(self.client(handler), enable_owner_counts=True)
        async with create_connected_server_and_client_session(server) as sdk:
            listed = (await sdk.list_tools()).tools
            self.assertEqual({t.name for t in listed}, {"get_infrastructure_status",
                "get_service_readiness", "get_owned_resource_counts"})
            for t in listed:
                self.assertTrue(t.annotations.readOnlyHint)
                self.assertFalse(t.annotations.destructiveHint)
                self.assertFalse(t.inputSchema.get("properties"))
                self.assertIs(t.inputSchema.get("additionalProperties"), False)
            for name, expected in [
                ("get_infrastructure_status", {"status": "ok", "service": "Infragram REST API v1"}),
                ("get_service_readiness", {"ready": False}),
                ("get_owned_resource_counts", {"accounts": 4, "operations": 7})
            ]:
                result = await sdk.call_tool(name, {})
                self.assertFalse(result.isError)
                self.assertEqual(result.structuredContent, expected)
                dumped = result.model_dump_json()
                self.assertNotIn(SENSITIVE, dumped)
                self.assertNotIn(KEY, dumped)
                self.assertNotIn("crm_contacts", dumped)
            self.assertEqual(requests, ["/api/v1/health", "/health/ready", "/api/v1/me", "/mcp"])

    async def test_static_public_resource_no_upstream_or_private_data(self):
        calls = []
        async def handler(req):
            calls.append(req.url.path)
            return response(200, identity())
        async with create_connected_server_and_client_session(create_server(self.client(handler))) as sdk:
            listed = (await sdk.list_resources()).resources
            self.assertEqual([str(item.uri) for item in listed], ["infragram://public/health-contract"])
            result = await sdk.read_resource(AnyUrl("infragram://public/health-contract"))
            self.assertIn("liveness", result.model_dump_json())
            self.assertNotIn(KEY, result.model_dump_json())
            self.assertEqual(calls, [])

    async def test_default_sdk_scope_has_only_public_tools(self):
        calls = []
        async def handler(req):
            calls.append(req.url.path)
            return response(200, identity())
        async with create_connected_server_and_client_session(create_server(self.client(handler))) as sdk:
            names = {tool.name for tool in (await sdk.list_tools()).tools}
            self.assertEqual(names, {"get_infrastructure_status", "get_service_readiness"})
            result = await sdk.call_tool("get_owned_resource_counts", {})
            self.assertTrue(result.isError)
            self.assertEqual(calls, [])

    async def test_actual_sdk_unknown_arguments_fail_without_upstream(self):
        calls = []
        async def handler(req):
            calls.append(req.url.path)
            return response(200, {"status": "ok", "service": "Infragram REST API v1"})
        async with create_connected_server_and_client_session(create_server(self.client(handler))) as sdk:
            result = await sdk.call_tool("get_infrastructure_status", {"owner_id": 123, "secret": KEY})
            self.assertTrue(result.isError)
            self.assertNotIn(KEY, result.model_dump_json())
            self.assertEqual(calls, [])

    async def test_actual_sdk_denial_no_provider_error_contents(self):
        async def handler(req):
            return response(401, {"error": KEY})
        async with create_connected_server_and_client_session(create_server(self.client(handler), enable_owner_counts=True)) as sdk:
            result = await sdk.call_tool("get_owned_resource_counts", {})
            self.assertTrue(result.isError)
            self.assertNotIn(KEY, result.model_dump_json())

if __name__ == "__main__":
    unittest.main()
