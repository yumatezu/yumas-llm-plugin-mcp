"""Authenticate one assistant and forward its MCP requests to the research container.

Each assistant has its own container running this program. The assistant's own
credential stops here, so research jobs cannot read it. The research container
only sees the internal token and the assistant's name.
"""
import hmac
import logging
import os

import anyio
import httpx
import uvicorn
from starlette.requests import Request
from starlette.responses import PlainTextResponse, StreamingResponse

import claude_access

LOGGER = logging.getLogger("uvicorn.error")
PORT = 18765
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
              "trailer", "transfer-encoding", "upgrade", "host"}


def mcp_headers(request):
    """Protocol headers only. Never pass credentials or edge headers on."""
    return {k: v for k, v in request.headers.items()
            if k in ("accept", "content-type", "content-length", "last-event-id")
            or k.startswith("mcp-")}


class Gateway:
    def __init__(self, env, verify=None, transport=None):
        self.name = env["GATEWAY_CLIENT"]
        self.origin = env.get("RESEARCH_ORIGIN", "http://research:18765")
        self.internal = env["MCP_LOCAL_TOKEN"]
        self.token = env.get("GATEWAY_TOKEN", "").encode()
        if self.name not in ("chatgpt", "hermes", "claude") or len(self.internal) < 32:
            raise RuntimeError("Invalid gateway configuration")
        if self.token and len(self.token) < 32:
            raise RuntimeError("Use at least 32 characters per MCP token")
        self.access = claude_access.settings(env) if self.name == "claude" else None
        self.verify = verify or (claude_access.AccessVerifier(*self.access) if self.access else None)
        # No connection reuse: research restarts would leave stale sockets, and
        # replaying a request that may have started a job is not safe.
        self.http = httpx.AsyncClient(
            trust_env=False, transport=transport,
            timeout=httpx.Timeout(60, connect=5, read=None),
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.shutdown":
                    await self.http.aclose()
                await send({"type": message["type"] + ".complete"})
                if message["type"] == "lifespan.shutdown":
                    return
        if scope["type"] != "http":
            return
        request = Request(scope, receive)
        if self.access and scope["server"][1] == claude_access.PORT:
            response = await self.from_cloudflare(request)
        elif self.name == "hermes" and scope["path"].startswith("/archive/"):
            # The Unraid receiver shares this port. Research checks its token.
            headers = {k: v for k, v in request.headers.items()
                       if k not in HOP_BY_HOP and not k.startswith("x-research-")}
            response = await self.forward(request, headers)
        elif scope["path"] != "/mcp":
            response = PlainTextResponse("Not found", status_code=404)
        elif self.authorized(request):
            response = await self.forward_mcp(request)
        else:
            response = PlainTextResponse("Unauthorized", status_code=401)
        await response(scope, receive, send)

    def authorized(self, request):
        found = [(k, v) for k, v in request.headers.raw if k in (b"authorization", b"x-research-token")]
        if len(found) != 1:
            return False
        key, value = found[0]
        if self.name == "chatgpt":
            return key == b"x-research-token" and hmac.compare_digest(value, self.internal.encode())
        scheme, _, credential = value.partition(b" ")
        return bool(key == b"authorization" and self.token and scheme.lower() == b"bearer"
                    and hmac.compare_digest(credential, self.token))

    async def from_cloudflare(self, request):
        """Only a verified Access assertion counts. Static tokens do not work here."""
        if request.url.path != "/mcp":
            return PlainTextResponse("Not found", status_code=404)
        found = request.headers.getlist("cf-access-jwt-assertion")
        try:
            if len(found) == 1 and await anyio.to_thread.run_sync(self.verify, found[0]):
                return await self.forward_mcp(request)
        except claude_access.KeysUnavailable:
            LOGGER.warning("Cloudflare Access signing keys unavailable")
            return PlainTextResponse("Identity check unavailable", status_code=503)
        return PlainTextResponse("Forbidden", status_code=403)

    async def forward_mcp(self, request):
        return await self.forward(request, {**mcp_headers(request),
                                            "X-Research-Token": self.internal,
                                            "X-Research-Client": self.name})

    async def forward(self, request, headers):
        url = self.origin + request.url.path + ("?" + request.url.query if request.url.query else "")
        body = None if request.method in ("GET", "HEAD") else request.stream()
        try:
            upstream = await self.http.send(
                self.http.build_request(request.method, url, headers=headers, content=body), stream=True)
        except httpx.TransportError as error:
            LOGGER.warning("Research container unreachable: %s", type(error).__name__)
            return PlainTextResponse("Research server is starting or unavailable", status_code=502)

        async def chunks():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                with anyio.CancelScope(shield=True):
                    await upstream.aclose()

        response = StreamingResponse(chunks(), status_code=upstream.status_code)
        response.raw_headers = [(k.lower(), v) for k, v in upstream.headers.raw
                                if k.lower().decode("latin-1") not in HOP_BY_HOP]
        return response


def serve():
    app = Gateway(os.environ)
    # ChatGPT is reached only by the tunnel client in the same container.
    host = "127.0.0.1" if app.name == "chatgpt" else "0.0.0.0"
    config = uvicorn.Config(app, host=host, port=PORT)
    sockets = [config.bind_socket()]
    if app.access:
        sockets.append(uvicorn.Config(app, host="127.0.0.1", port=claude_access.PORT).bind_socket())
    uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    serve()
