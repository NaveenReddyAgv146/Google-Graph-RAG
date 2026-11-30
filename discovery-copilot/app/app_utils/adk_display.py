"""Filter Discovery's internal event fields from ADK Web responses."""

import json
import re
from collections.abc import AsyncIterator

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

_SESSION_PATH = re.compile(r"/apps/[^/]+/users/[^/]+/sessions(?:/[^/]+)?")


def _display_event(event: dict) -> None:
    actions = event.get("actions") or {}
    state_delta = actions.get("stateDelta") or {}
    if "conversation_memory" in state_delta:
        del state_delta["conversation_memory"]
        if not state_delta:
            del actions["stateDelta"]
    content = event.get("content") or {}
    if parts := content.get("parts"):
        content["parts"] = [
            part for part in parts
            if (part.get("partMetadata") or {}).get("mimeType") != "application/json+a2ui"
        ]


class AdkDisplayMiddleware(BaseHTTPMiddleware):
    """Keep ADK Web's live and reloaded chats free of internal Discovery data."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if response.status_code != 200:
            return response

        path = request.url.path
        content_type = response.headers.get("content-type", "")
        if path == "/run_sse" and content_type.startswith("text/event-stream"):
            body = response.body_iterator

            async def display_stream() -> AsyncIterator[bytes]:
                # ADK yields one complete SSE record per body chunk.
                async for chunk in body:
                    if chunk.startswith(b"data: ") and chunk.endswith(b"\n\n"):
                        event = json.loads(chunk[6:])
                        _display_event(event)
                        chunk = b"data: " + json.dumps(event).encode() + b"\n\n"
                    yield chunk

            response.body_iterator = display_stream()
            return response

        session_route = _SESSION_PATH.fullmatch(path)
        if not content_type.startswith("application/json") or not (path == "/run" or session_route):
            return response

        payload = json.loads(b"".join([chunk async for chunk in response.body_iterator]))
        if path == "/run":
            for event in payload:
                _display_event(event)
        else:
            sessions = payload if isinstance(payload, list) else [payload]
            for session in sessions:
                (session.get("state") or {}).pop("conversation_memory", None)
                for event in session.get("events") or []:
                    _display_event(event)

        headers = dict(response.headers)
        headers.pop("content-length", None)
        return Response(json.dumps(payload), status_code=response.status_code, headers=headers)
