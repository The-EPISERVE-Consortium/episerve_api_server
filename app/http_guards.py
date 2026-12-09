"""Protocol-level guards for every HTTP request: a body size limit, a rate limit, HEAD support and security headers.

Plain ASGI middleware (not ``BaseHTTPMiddleware``) so request bodies are never buffered here and WebSocket traffic
passes untouched.
"""

import json
import re
import time

# No JSON route of this API needs more; a larger body is refused before anything parses it.
MAX_BODY_BYTES = 4 * 1024 * 1024
# The one route that takes a file: the PDF of a scenario card (PUT /scenario-cards/<QID>/pdf).
MAX_PDF_BYTES = 20 * 1024 * 1024
_PDF_ROUTE = re.compile(r"^/scenario-cards/[Qq][0-9]+/pdf$")

SECURITY_HEADERS = [
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    # only the directives NiceGUI's inline scripts and styles do not touch: no <base> or <object> injection,
    # forms post to this site only
    (b"content-security-policy", b"base-uri 'self'; object-src 'none'; form-action 'self'"),
    # the password reset link carries its token in the URL: other sites get the origin only
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
]


# The data routes that read the catalog or the object store; the UI, its assets and /health are not limited.
LIMITED_PREFIXES = ("/datasets", "/models", "/model-runs", "/benchmarks", "/lineage", "/pathogen-cards",
                    "/scenario-cards", "/publications", "/schemas", "/validate")
RATE_PER_SECOND = 10.0     # sustained requests per second and client address
RATE_BURST = 30            # requests a client may send at once
MAX_CLIENTS = 10_000       # bounds the memory when someone invents many addresses


_buckets: dict[str, tuple[float, float]] = {}   # address -> (tokens, time of the last request)


def reset_rate_limits() -> None:
    """Forget every client's count (for tests)."""
    _buckets.clear()


class _TooLarge(Exception):
    pass


async def _send_413(send, max_bytes: int) -> None:
    body = json.dumps({"detail": f"Body larger than {max_bytes} bytes"}).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class BodyLimitMiddleware:
    """Answer 413 to a request whose body exceeds ``max_bytes``: by its Content-Length, or by the bytes actually
    read when the header is missing or wrong (chunked uploads)."""

    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.max_bytes
        if scope["method"] == "PUT" and _PDF_ROUTE.match(scope["path"]):
            limit = max(limit, MAX_PDF_BYTES)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await _send_413(send, limit)
            return

        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _TooLarge
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                await _send_413(send, limit)


class RateLimitMiddleware:
    """Answer 429 with ``Retry-After`` to a client address that sends more than ``rate`` requests per second
    (with a burst of ``burst``) to the data routes. Behind the gateway the address is the last entry of
    ``X-Forwarded-For``. Buckets live in this process only: a restart resets them, and a second replica would
    count separately, so this protects a single pod from one noisy client; it is not a global limit."""

    def __init__(self, app, rate: float = RATE_PER_SECOND, burst: int = RATE_BURST, clock=time.monotonic):
        self.app = app
        self.rate = rate
        self.burst = burst
        self.clock = clock

    def _wait(self, address: str) -> int:
        """0 when the request may go on, else the seconds to wait."""
        now = self.clock()
        tokens, last = _buckets.pop(address, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - last) * self.rate)
        allowed = tokens >= 1
        _buckets[address] = (tokens - 1 if allowed else tokens, now)
        while len(_buckets) > MAX_CLIENTS:
            del _buckets[next(iter(_buckets))]
        return 0 if allowed else max(1, int((1 - tokens) / self.rate) + 1)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(LIMITED_PREFIXES):
            await self.app(scope, receive, send)
            return
        from app.login_guard import client_ip
        headers = dict(scope["headers"])
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1")
        peer = scope["client"][0] if scope.get("client") else None
        wait = self._wait(client_ip(forwarded, peer))
        if wait:
            body = json.dumps({"detail": "Too many requests; slow down"}).encode()
            await send({"type": "http.response.start", "status": 429,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                    (b"retry-after", str(wait).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


class HeadMiddleware:
    """Serve HEAD like GET without a body (the routes of this app only declare GET)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return

        async def headers_only(message):
            if message["type"] == "http.response.body":
                message = {"type": "http.response.body", "body": b"", "more_body": False}
            await send(message)

        await self.app({**scope, "method": "GET"}, receive, headers_only)


class SecurityHeadersMiddleware:
    """Add the security headers a response does not set itself."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []),
                                                  *[h for h in SECURITY_HEADERS if h[0] not in present]]}
            await send(message)

        await self.app(scope, receive, with_headers)


def install(app) -> None:
    """Add the guards to a FastAPI app. The last one added is the outermost: the body limit sees a request first."""
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(HeadMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(BodyLimitMiddleware)
