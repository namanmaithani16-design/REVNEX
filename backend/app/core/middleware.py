"""Request ID + request logging middleware (pure ASGI, streaming-safe)."""

import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.exceptions import error_response
from app.core.logging import request_id_ctx

logger = logging.getLogger("revnex.request")

REQUEST_ID_HEADER = "X-Request-ID"
# Accept a caller-supplied ID only if it is short and harmless to log.
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Paths whose last segment is a secret (Salesforce Outbound Message endpoint
# URLs embed a per-connection secret): never write that segment to logs.
_SECRET_PATH = re.compile(r"^(?P<prefix>.*/webhooks/salesforce/)[^/]+")


def loggable_path(path: str) -> str:
    return _SECRET_PATH.sub(r"\g<prefix>[redacted]", path)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = (
            dict(scope["headers"]).get(REQUEST_ID_HEADER.lower().encode(), b"").decode("latin-1")
        )
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = request_id_ctx.set(request_id)
        started = time.perf_counter()
        status_code = 500

        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            # Starlette would otherwise handle this in ServerErrorMiddleware,
            # *outside* this middleware, losing the request ID header. We log
            # the full traceback server-side and return a generic body.
            logger.exception(
                "Unhandled exception",
                extra={"method": scope["method"], "path": loggable_path(scope["path"])},
            )
            if response_started:
                raise
            response = error_response(500, "internal_error", "An unexpected error occurred.")
            await response(scope, receive, send_wrapper)
        finally:
            logger.info(
                "request completed",
                extra={
                    "method": scope["method"],
                    # Path only (query strings may carry tokens), secrets redacted.
                    "path": loggable_path(scope["path"]),
                    "status_code": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            request_id_ctx.reset(token)
