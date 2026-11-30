"""Verify the discovery A2UI surface and its A2A wire representation."""

from google.adk.a2a.converters.part_converter import convert_genai_part_to_a2a_part

from google.protobuf.json_format import MessageToDict

from app.synthesis.a2ui import discovery_parts
from app.synthesis.models import ValidatedSynthesisResponse


def test_discovery_parts_emit_validated_citations_as_a2a_data():
    response = ValidatedSynthesisResponse.model_validate({
        "is_valid": True,
        "summary": "Grounded result",
        "validated_claims": [{
            "statement": "The source supports this result.",
            "claim_type": "VERIFIED_FACT",
            "evidence_refs": [{
                "card_id": "card",
                "chunk_id": "chunk",
                "document_id": "doc",
                "document_name": "Architecture.pdf",
                "page_number": 3,
                "exact_source_quote": "Verified quote",
            }],
        }],
    })

    surface, components = [
        convert_genai_part_to_a2a_part(part) for part in discovery_parts(response)
    ]
    assert surface.metadata["mimeType"] == "application/json+a2ui"
    surface_data = MessageToDict(surface.data)
    component_data = MessageToDict(components.data)
    assert surface_data["createSurface"]["surfaceId"] == component_data["updateComponents"]["surfaceId"]
    assert "Architecture.pdf · Page 3" in str(components.data)
    assert "Verified quote" in str(components.data)


def test_discovery_parts_omit_surface_without_validated_evidence():
    response = ValidatedSynthesisResponse(is_valid=False, summary="No evidence")
    assert discovery_parts(response) == []
