# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Response check FastAPI does not make by itself.

FastAPI validates a response only when the handler returns plain data, and it drops
unknown keys without notice. A model instance returned by a handler is sent as it is.
Models shared with LLM output and stored data stay tolerant, so the sent body is
checked here against the response model of its route, with unknown fields forbidden.
"""

from typing import Any

from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.exception_handlers import error_body, log_invalid_response

_ADAPTERS: dict[Any, TypeAdapter[Any]] = {}


def _adapter(response_model: Any) -> TypeAdapter[Any]:
    """One adapter per response model; several routes share a model."""
    adapter = _ADAPTERS.get(response_model)
    if adapter is None:
        adapter = _ADAPTERS[response_model] = TypeAdapter(response_model)
    return adapter


def _checked_route(scope: Scope, start: Message) -> APIRoute | None:
    """Return the route whose model describes this response, or None when there is nothing to check."""
    route = scope.get("route")
    if not isinstance(route, APIRoute) or route.response_model is None or scope["method"] == "HEAD":
        return None
    if start["status"] != (route.status_code or 200):
        return None
    content_type = dict(start.get("headers", [])).get(b"content-type", b"")
    return route if content_type.startswith(b"application/json") else None


class ResponseValidationMiddleware:
    """Send a ``500`` instead of a success response that does not match its declared model."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start: Message | None = None
        route: APIRoute | None = None
        chunks: list[bytes] = []

        async def send_checked(message: Message) -> None:
            nonlocal start, route
            if message["type"] == "http.response.start":
                route = _checked_route(scope, message)
                if route is None:
                    await send(message)
                else:
                    start = message
                return
            if start is None or route is None or message["type"] != "http.response.body":
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(chunks)
            try:
                _adapter(route.response_model).validate_json(body, extra="forbid")
            except ValidationError as error:
                log_invalid_response(scope["method"], route.path, error)
                response = JSONResponse(status_code=500, content=error_body("internal_error", "Internal server error"))
                await response(scope, receive, send)
                return
            await send(start)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, send_checked)
