import asyncio
from unittest import TestCase

from starlette.responses import JSONResponse

from .sites_browser_lane import attach_hosted_sites


class HostedSitesLaneTest(TestCase):
    def setUp(self):
        async def private(*args):
            raise AssertionError("whole private listener must never be called")
        async def browser(scope, receive, send):
            await JSONResponse({}, status_code=299)(scope, receive, send)
        async def native(scope, receive, send):
            ports = {
                "/memory-mcp-prod-tools": (b"x-memory-mcp-prod-read-auth", b"Bearer test-read"),
                "/memory-mcp-prod-effects": (b"x-memory-mcp-prod-effects-auth", b"Bearer test-write"),
            }
            _, value = ports[scope["path"]]
            valid = [v for k, v in scope["headers"] if k == b"authorization"] == [value]
            await JSONResponse({}, status_code=200 if valid else 401)(scope, receive, send)
        self.routes = frozenset(("/memory-mcp-prod-tools", "/memory-mcp-prod-effects", "/memory-api-prod"))
        private.neutral = (self.routes, native)
        self.private, self.browser = private, browser
        self.app = attach_hosted_sites(browser, private, "prod")

    def status(self, path, method="POST", headers=(), **kw):
        sent = []
        async def receive():
            return {"type":"http.request", "body":b"{}", "more_body":False}
        async def send(msg):
            if msg["type"] == "http.response.start":
                sent.append(msg["status"])
        scope = dict(type="http", path=path, method=method, headers=headers, **kw)
        asyncio.run(self.app(scope, receive, send))
        return sent[0]

    def test_only_exact_post_and_not_generic_transport(self):
        for path in ("/mcp", "/memory-api-prod", "/memory-mcp-test-tools", "/visual"):
            self.assertEqual(self.status(path), 299)
        path = "/memory-mcp-prod-tools"
        self.assertEqual(self.status(path, method="GET"), 404)
        self.assertEqual(self.status(path, query_string=b"a=1"), 404)
        self.assertEqual(self.status(path, raw_path=b"/memory-mcp-prod-%74ools"), 404)

    def test_scope_credentials_stay_separate(self):
        read = (b"x-memory-mcp-prod-read-auth", b"Bearer test-read")
        write = (b"x-memory-mcp-prod-effects-auth", b"Bearer test-write")
        for part, accepted, rejected in (("tools", read, write), ("effects", write, read)):
            path = "/memory-mcp-prod-" + part
            self.assertEqual(self.status(path), 401)
            self.assertEqual(self.status(path, headers=[accepted]), 200)
            self.assertEqual(self.status(path, headers=[rejected]), 401)
            self.assertEqual(self.status(path, headers=[accepted, accepted]), 401)

    def test_fail_closed_when_either_native_route_is_missing(self):
        for stage in ("test", "weird"):
            with self.assertRaises(ValueError):
                attach_hosted_sites(self.browser, self.private, stage)
        self.private.neutral = (frozenset(("/memory-mcp-prod-tools",)), self.private.neutral[1])
        with self.assertRaises(ValueError):
            attach_hosted_sites(self.browser, self.private, "prod")
