"""Constrain the hosted Sites bridge to the two native, independently authenticated routes."""

from starlette.responses import JSONResponse


def attach_hosted_sites(browser, private_app, stage):
    """Reuse the writer's typed dispatcher, never its generic MCP transport.

    The browser listener still dispatches its existing endpoints to the owner
    API. These two opt-in paths reach the existing per-route Base bearer checks.
    All other neutral paths stay on the private loopback listener.
    """
    if stage not in ("test", "prod") or not callable(browser) or not callable(private_app):
        raise ValueError("invalid hosted Sites listener binding")
    routes = frozenset(f"/memory-mcp-{stage}-{part}" for part in ("tools", "effects"))
    neutral = getattr(private_app, "neutral", None)
    if not neutral or not routes <= neutral[0] or not callable(neutral[1]):
        raise ValueError("hosted Sites requires both native scoped operations")
    invoke = neutral[1]

    async def dispatch(scope, receive, send):
        path = scope.get("path")
        if scope["type"] != "http" or path not in routes:
            return await browser(scope, receive, send)
        if (scope.get("method") != "POST" or scope.get("query_string")
                or scope.get("raw_path", path.encode("ascii")) != path.encode("ascii")):
            return await JSONResponse(
                {"error":"not found"}, status_code=404,
                headers={"Cache-Control":"no-store"})(scope, receive, send)
        part = "read" if path.endswith("-tools") else "effects"
        key = f"x-memory-mcp-{stage}-{part}-auth".encode("ascii")
        found = [v for k, v in scope.get("headers", ()) if k == key]
        if len(found) != 1:
            return await JSONResponse(
                {"error":"authentication required"}, status_code=401,
                headers={"Cache-Control":"no-store"})(scope, receive, send)
        # The cloud bridge uses an explicit lane key; the existing Base handler
        # expects Authorization. Never trust the incoming generic bearer.
        allowed = {b"content-type", b"accept", b"content-length"}
        headers = tuple((k,v) for k,v in scope["headers"] if k in allowed)
        return await invoke({**scope, "headers":[*headers,(b"authorization",found[0])]},receive,send)

    return dispatch
