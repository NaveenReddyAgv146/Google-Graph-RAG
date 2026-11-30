"""Build A2UI discovery cards from citation-validated evidence."""

import json
from uuid import uuid4

from google.adk.a2a.converters.part_converter import (
    A2A_DATA_PART_END_TAG,
    A2A_DATA_PART_START_TAG,
    A2A_DATA_PART_TEXT_MIME_TYPE,
)
from google.genai import types

from app.synthesis.models import ValidatedSynthesisResponse
from app.synthesis.source_labels import source_filename

CATALOG_ID = (
    "https://www.gstatic.com/vertexaisearch/a2ui/v0_9/"
    "gemini_enterprise_composite_catalog.json"
)


def discovery_parts(response: ValidatedSynthesisResponse) -> list[types.Part]:
    """Encode A2UI messages using ADK's structured A2A part bridge."""
    return [
        types.Part(
            inline_data=types.Blob(
                mime_type=A2A_DATA_PART_TEXT_MIME_TYPE,
                data=A2A_DATA_PART_START_TAG + json.dumps(message).encode() + A2A_DATA_PART_END_TAG,
            ),
            part_metadata={"mimeType": "application/json+a2ui"},
        )
        for message in discovery_surface(response)
    ]


def discovery_surface(response: ValidatedSynthesisResponse) -> list[dict]:
    """Return a Gemini Enterprise surface with expandable citation details."""
    components: list[dict] = []
    cards = []
    for claim in response.validated_claims:
        if not claim.evidence_refs:
            continue
        card = f"result-{len(cards)}"
        cards.append(card)
        citations = []
        for ref in claim.evidence_refs:
            if ref.page_number:
                anchor = f" · Page {ref.page_number}"
            elif ref.slide_number:
                anchor = f" · Slide {ref.slide_number}"
            else:
                anchor = ""
            citations.append(
                f"{source_filename(ref.document_name)}{anchor}\n{ref.exact_source_quote}"
            )
        components.extend([
            {"id": f"{card}-claim", "component": "Text", "text": claim.statement},
            {"id": f"{card}-label", "component": "Text", "text": "View citations"},
            {"id": f"{card}-sources", "component": "Text", "text": "\n\n".join(citations)},
            {"id": f"{card}-details", "component": "Modal",
             "trigger": f"{card}-label", "content": f"{card}-sources"},
            {"id": f"{card}-body", "component": "Column",
             "children": [f"{card}-claim", f"{card}-details"]},
            {"id": card, "component": "Card", "child": f"{card}-body"},
        ])
    if not cards:
        return []

    surface_id = f"discovery-{uuid4().hex}"
    return [
        {"version": "v0.9", "createSurface": {
            "surfaceId": surface_id, "catalogId": CATALOG_ID,
        }},
        {"version": "v0.9", "updateComponents": {
            "surfaceId": surface_id,
            "components": [{"id": "root", "component": "Column", "children": cards}, *components],
        }},
    ]
