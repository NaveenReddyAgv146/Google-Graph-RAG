"""Structured Grounded Answer Synthesizer using Gemini (Phase 4.3).

Synthesizes structured, evidence-grounded answers strictly constrained to an
authoritative EvidencePack. Enforces discrete GroundedClaim generation,
fact vs inference classification, metric grounding, and insufficient evidence tracking.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import nullcontext
from typing import Any, Callable

from google.genai import types

from common.config import settings
from app.synthesis.models import (
    EvidencePack,
    SynthesisResult,
)

logger = logging.getLogger("discovery_copilot.synthesis.synthesizer")

SYNTHESIS_SYSTEM_PROMPT = """You are an Enterprise Architecture Grounded Answer Synthesizer.

Your role is to produce a 100% evidence-grounded synthesis to answer the user's architectural query based EXCLUSIVELY on the provided Authoritative Evidence Pack.

STRICT CONSTRAINTS (ZERO-HALLUCINATION POLICY):
1. FACTUAL GROUNDING:
   - Every factual assertion MUST be an item in `claims` with claim_type="VERIFIED_FACT".
   - Every VERIFIED_FACT MUST include at least one EvidenceReference specifying the exact card_id, chunk_id, document_id, and exact_source_quote.
   - `exact_source_quote` MUST be an exact, literal, character-for-character quotation from the chunk's text content.
2. NUMERIC & METRIC INTEGRITY:
   - Every metric, percentage (e.g. 99.999% SLA), latency (sub-10ms), cost ($500k, 31k), or revenue figure MUST have the exact quote containing that number.
   - NEVER convert projected, proposed, or target outcomes (e.g. "Realistic Success Scenario projects $20-30M") into achieved outcomes (e.g. "Achieved $20-30M"). Always preserve the original modality.
3. CUSTOMER ISOLATION:
   - NEVER transfer technologies, metrics, or outcomes between customers (e.g. do NOT attribute Uber's Google Maps integration or radio dispatch to Canva or Dropbox).
4. ARCHITECTURAL INFERENCES:
   - Deductive reasoning must be classified as claim_type="ARCHITECTURAL_INFERENCE".
   - Inferences MUST list the exact statements of supporting verified facts under `supporting_fact_statements`.
   - Inferences MUST NOT introduce new ungrounded technologies, companies, or quantitative numbers.
5. INSUFFICIENT EVIDENCE & MISSING DETAILS:
   - If the user asks for information not present in the evidence pack (e.g. disaster recovery RTO/RPO, pricing details, or unmentioned technologies), do NOT guess.
   - Explicitly list these missing topics in `insufficient_evidence_notes` and `unsupported_aspects`.
6. PROVENANCE INTEGRITY:
   - Use ONLY card_id, chunk_id, and document_id values that exist in the provided Evidence Pack. NEVER invent IDs.
   - Keep identifiers in structured evidence fields. In the answer summary, cite the source filename and page or slide.
7. QUERY RELEVANCE:
   - Identify the requested subject, outcome, and mandatory constraints from the query. Similarity is only a retrieval signal.
   - Set disposition to "insufficient_evidence" with no claims when no relevant answer can be supported.
     If some requested parts have support, use "answer", provide those parts and identify the gap separately.
     Independent mentions of two components do not establish a relationship. Only offer separate examples when
     the user requests them, and keep them clearly separate.
   - Set disposition to "needs_clarification" with no claims if multiple materially different interpretations are plausible
     and the query does not resolve them.
   - For a source lookup with a supported match, set disposition to "source_lookup" and emit one relevant verified fact
     with its strongest supporting excerpt as the first reference. The application renders the authoritative source.
   - Use "source_lookup" only when the user asks for a document, page, or slide. When the user asks to identify
     a product, company, or other subject, including by providing a standalone description, use disposition
     "answer" and answer_style "direct". Start the verified claim with the supported name and cite evidence
     linking that subject to the description. Use "direct" for other short factual answers as well.
   - Otherwise set disposition to "answer" and omit unrelated claims. Cite excerpts that explicitly support each
     capability and relationship you assert. Do not infer access restrictions or invent source links.
8. MULTI-STEP RELATIONSHIPS:
   - For a request to trace a process, identify the requested handoffs and answer in process order.
   - Emit a separate cited claim for each documented handoff, naming the sender, receiver, and what passes between them.
   - Prefer explicit lineage excerpts over component summaries. Separate input, transport, and output wherever the
     evidence describes them separately. Never infer an undocumented connection from shared terms or adjacent steps.
   - If asked to identify gaps in a trace, provide the supported handoffs and record the missing steps in
     insufficient_evidence_notes. Do not substitute stand-alone descriptions for missing handoffs.
9. SALES DISCOVERY QUESTIONS:
   - When asked for both an approved example and questions to ask a prospect, evaluate the example against
     the source excerpts. A request for suggested questions is an advisory deliverable, not an evidence requirement.
   - If the example is supported, put the requested number of open-ended questions in suggested_questions (up to five).
     Tailor them to the user-provided situation. Do not state facts about the prospect, assume outcomes, or add
     citations, URLs, or headings to the questions. Leave suggested_questions empty unless requested.
10. SALES PRESENTATION AND CLAIM CHECKS:
   - For a talk track or a sentence the user can safely say, set answer_style to "talk_track". Write the requested
     number of concise, natural business-facing sentences as individual cited claims. Preserve proposal, pilot,
     and measured-result language from the source. Do not imply that approval of a card means project deployment.
   - When asked to compare, set answer_style to "comparison". Group claims by example and compare the requested
     behavior or capability using the same dimension for each example. Do not add general company background.
   - When asked whether evidence supports a target, treat the target as a question to verify. If unsupported, copy
     only the relevant words from the user's request into unverified_request_excerpt and provide a safer cited
     statement about what the named or closest case does support.
"""


class GroundedAnswerSynthesizer:
    """Invokes Gemini with structured output constraints to synthesize grounded answers."""

    def __init__(
        self,
        model_name: str | None = None,
        genai_client: Any | None = None,
        generator_override: Callable[[str, EvidencePack], SynthesisResult] | None = None,
    ) -> None:
        self._model_name = model_name or settings.reasoning_model
        self._genai_client = genai_client
        self._generator_override = generator_override

    def synthesize(
        self,
        query: str,
        evidence_pack: EvidencePack,
    ) -> SynthesisResult:
        """Synthesizes structured answer from authoritative evidence pack."""
        start_time = time.monotonic()

        # Handle empty evidence immediately (Fail-closed zero-hallucination contract)
        if not evidence_pack.cards or not evidence_pack.chunks_by_id:
            latency_ms = round((time.monotonic() - start_time) * 1000.0, 2)
            return SynthesisResult(
                summary=(
                    "No human-approved solutions or evidence chunks were found in the enterprise knowledge base "
                    f"matching the query: '{query}'. Access permissions and approved status are strictly enforced."
                ),
                claims=[],
                insufficient_evidence_notes=[
                    f"No verified solution cards or source chunks found matching '{query}' under current RBAC permissions."
                ],
                unsupported_aspects=[query],
                latency_ms=latency_ms,
            )

        # Support mock generator override for unit testing / benchmarks
        if self._generator_override:
            res = self._generator_override(query, evidence_pack)
            res.latency_ms = round((time.monotonic() - start_time) * 1000.0, 2)
            return res

        # Format evidence pack for model consumption
        evidence_context = self._format_evidence_context(evidence_pack)
        user_prompt = f"User Query: {query}\n\n{evidence_context}"

        try:
            client_context = nullcontext(self._genai_client) if self._genai_client is not None else self._get_client()
            with client_context as client:
                response = client.models.generate_content(
                    model=self._model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYNTHESIS_SYSTEM_PROMPT,
                        temperature=0.1,  # Low temperature for deterministic grounding
                        response_mime_type="application/json",
                        response_schema=SynthesisResult,
                    ),
                )

            latency_ms = round((time.monotonic() - start_time) * 1000.0, 2)

            if response.text:
                data = json.loads(response.text)
                result = SynthesisResult.model_validate(data)
                result.latency_ms = latency_ms
                return result
            else:
                raise ValueError("Gemini returned empty structured response text")

        except Exception as exc:
            logger.error("Synthesis failed with model '%s': %s", self._model_name, exc)
            latency_ms = round((time.monotonic() - start_time) * 1000.0, 2)
            return SynthesisResult(
                summary="I couldn't verify an answer right now.",
                disposition="insufficient_evidence",
                insufficient_evidence_notes=["Answer synthesis is temporarily unavailable."],
                latency_ms=latency_ms,
            )

    def _format_evidence_context(self, evidence_pack: EvidencePack) -> str:
        """Formats the authoritative EvidencePack into structured text for model input."""
        sections = [
            f"=== AUTHORITATIVE EVIDENCE PACK (Total Cards: {evidence_pack.total_cards}, Total Chunks: {evidence_pack.total_chunks}) ===",
            f"Pack ID: {evidence_pack.pack_id}",
            f"Intent: {evidence_pack.intent}",
            "",
        ]

        for idx, card in enumerate(evidence_pack.cards, 1):
            sections.append(f"--- CARD {idx}: {card.project_name} ---")
            sections.append(f"CardId: {card.card_id}")
            sections.append(f"Customer: {card.customer_name}")
            sections.append(f"DocumentId: {card.document_id}")
            sections.append(f"DocumentName: {card.document_name or 'N/A'}")
            sections.append(f"Technologies: {', '.join(card.technologies) if card.technologies else 'None specified'}")
            if card.business_problem:
                sections.append(f"Business Problem: {card.business_problem}")
            if card.proposed_solution:
                sections.append(f"Proposed Solution: {card.proposed_solution}")
            if card.implemented_solution:
                sections.append(f"Implemented Solution: {card.implemented_solution}")
            if card.outcome:
                sections.append(f"Outcome: {card.outcome}")
            sections.append("Verified Source Chunks:")

            for chk in card.evidence_chunks:
                anchor = f"Page {chk.page_number}" if chk.page_number else (f"Slide {chk.slide_number}" if chk.slide_number else "Section")
                sections.append(f"  * ChunkId: {chk.chunk_id} ({anchor}):")
                sections.append(f'    "{chk.text_content}"')
            sections.append("")

        return "\n".join(sections)

    def _get_client(self) -> Any:
        """Initializes or returns genai Client."""
        from google import genai
        return genai.Client(
            vertexai=True, project=settings.project_id, location=settings.reasoning_location,
        )

