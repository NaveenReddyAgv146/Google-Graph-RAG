import json

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from google.adk.events import Event, EventActions
from google.genai import types
from httpx import ASGITransport, AsyncClient

from app.app_utils.adk_display import AdkDisplayMiddleware


@pytest.mark.asyncio
@pytest.mark.parametrize("other_state", [{}, {"other": True}])
async def test_adk_chat_hides_internal_fields_from_live_and_reloaded_events(other_state):
    memory = {"customer": "Figma"}
    state = {"conversation_memory": memory, **other_state}
    event = Event(
        author="discovery",
        content=types.Content(
            role="model",
            parts=[
                types.Part(text="Figma [Figma - 2013 - Seed.pdf, Page 6]"),
                types.Part(
                    inline_data=types.Blob(
                        mime_type="text/plain",
                        data=b"<a2a_datapart_json>{}</a2a_datapart_json>",
                    ),
                    part_metadata={"mimeType": "application/json+a2ui"},
                ),
            ],
        ),
        actions=EventActions(state_delta=state),
    ).model_dump(mode="json", by_alias=True, exclude_none=True)
    app = FastAPI()
    app.add_middleware(AdkDisplayMiddleware)

    @app.post("/run_sse")
    async def stream():
        async def events():
            yield f"data: {json.dumps(event)}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
        )

    @app.post("/run")
    async def run():
        return [event]

    @app.get("/apps/app/users/user/sessions/session")
    async def get_session():
        return {"state": state, "events": [event]}

    @app.post("/a2a/app")
    async def a2a():
        return event

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        streamed = (await client.post("/run_sse")).text
        run_events = (await client.post("/run")).json()
        session = (await client.get("/apps/app/users/user/sessions/session")).json()
        a2a_event = (await client.post("/a2a/app")).json()
    assert session["state"] == other_state
    for displayed in (json.loads(streamed.removeprefix("data: ")), run_events[0], session["events"][0]):
        assert displayed["content"]["parts"] == [event["content"]["parts"][0]]
        assert displayed["actions"].get("stateDelta") == (other_state or None)

    assert a2a_event == event
    assert event["actions"]["stateDelta"]["conversation_memory"] == memory
