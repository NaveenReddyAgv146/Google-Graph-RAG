"""Approval-Aware Graph Retrieval & Access Control Service (Phase 3D Step 4).

Enforces:
1. Approved-Knowledge Publication Contract:
   - ONLY SolutionCards with VerificationStatus = 'APPROVED' are eligible for Discovery retrieval.
   - PENDING, DRAFT, REJECTED, and CHANGES_REQUESTED are strictly excluded.
2. Immediate Revocation Enforcement:
   - Revoking an APPROVED card (to CHANGES_REQUESTED) immediately excludes it from
     subsequent vector search, graph traversal, and response assembly without cache lag.
3. Pre-Retrieval Multi-Tenant / Principal Access Filter:
   - Integrates with RBAC DocumentAccess filters so only cards whose parent DocumentId
     the principal has READ access to can be returned.
4. Grounded Citation & Provenance Assembly:
   - Every returned SolutionCard includes its EvidenceLinks, source chunk quotations,
     document references, and canonical sidecar URI.
5. Multi-Hop Spanner Graph Traversal:
   - Safely queries EnterpriseKnowledgeGraph (BusinessSolution -> Technology, Document)
     with mandatory WHERE s.VerificationStatus = 'APPROVED'.
"""

from dataclasses import dataclass
import logging
from typing import Any

from google.api_core.exceptions import InvalidArgument
from google.cloud import spanner
from pydantic import BaseModel, Field

from common.config import settings
from common.models.schema import VerificationStatus
import common.rbac.rbac as rbac_module

logger = logging.getLogger("common.search.discovery_service")

# Trusted status required for knowledge publication to discovery copilot
TRUSTED_STATUS = VerificationStatus.APPROVED.value


# ============================================================================
# DATA TRANSFER MODELS
# ============================================================================


class GroundedCitation(BaseModel):
    """Citation anchor linking approved solution to exact source evidence chunk."""

    evidence_id: str
    chunk_id: str
    document_id: str
    claim_type: str | None = None
    document_name: str | None = None
    page_number: int | None = None
    slide_number: int | None = None
    modality: str = "TEXT"
    source_chunk_text: str | None = None
    note: str | None = None


class ApprovedSolutionCard(BaseModel):
    """Verified, human-approved solution card returned to Discovery Copilot."""

    card_id: str
    document_id: str
    document_name: str | None = None
    project_name: str
    business_problem: str | None = None
    proposed_solution: str | None = None
    implemented_solution: str | None = None
    outcome: str | None = None
    verification_status: str = TRUSTED_STATUS
    okf_uri: str | None = None
    technologies: list[str] = Field(default_factory=list)
    citations: list[GroundedCitation] = Field(default_factory=list)


# ============================================================================
# DISCOVERY RETRIEVAL SERVICE
# ============================================================================


class DiscoveryRetrievalService:
    """Read-only service executing approval-aware graph queries and vector retrieval."""

    def __init__(self, database=None):
        self._database = database

    @staticmethod
    def _load_citations(snapshot, card_ids: list[str], authorized_doc_ids: list[str] | None) -> dict[str, list[GroundedCitation]]:
        """Load authorized evidence from the same source for both SQL and graph retrieval."""
        query = """
            SELECT el.CardId, el.EvidenceId, el.ChunkId, el.DocumentId, d.FileName,
                   COALESCE(el.PageNumber, ec.PageNumber) AS page_number,
                   COALESCE(el.SlideNumber, ec.SlideNumber) AS slide_number,
                   ec.Modality, ec.TextContent, el.Note {claim_column}
            FROM EvidenceLinks el
            JOIN Documents d ON el.DocumentId = d.DocumentId
            JOIN EvidenceChunks ec ON el.ChunkId = ec.ChunkId AND el.DocumentId = ec.DocumentId
            WHERE el.CardId IN UNNEST(@card_ids)
        """
        params = {"card_ids": card_ids}
        types = {"card_ids": spanner.param_types.Array(spanner.param_types.STRING)}
        if authorized_doc_ids is not None:
            query += " AND el.DocumentId IN UNNEST(@evidence_doc_ids)"
            params["evidence_doc_ids"] = authorized_doc_ids
            types["evidence_doc_ids"] = spanner.param_types.Array(spanner.param_types.STRING)
        query += " ORDER BY el.CardId, page_number, slide_number, el.EvidenceId"

        try:
            rows = list(snapshot.execute_sql(
                query.format(claim_column=", el.ClaimType"), params=params, param_types=types,
            ))
        except InvalidArgument as exc:
            if "claimtype" not in exc.message.casefold() or "not found" not in exc.message.casefold():
                raise
            rows = list(snapshot.execute_sql(
                query.format(claim_column=""), params=params, param_types=types,
            ))

        citations: dict[str, list[GroundedCitation]] = {card_id: [] for card_id in card_ids}
        allowed = set(authorized_doc_ids) if authorized_doc_ids is not None else None
        for row in rows:
            if allowed is not None and row[3] not in allowed:
                continue
            citations[row[0]].append(GroundedCitation(
                evidence_id=row[1], chunk_id=row[2], document_id=row[3], document_name=row[4],
                page_number=row[5], slide_number=row[6], modality=row[7] or "TEXT",
                source_chunk_text=row[8], note=row[9], claim_type=row[10] if len(row) > 10 else None,
            ))
        return citations

    @staticmethod
    def _load_technologies(snapshot, card_ids: list[str]) -> dict[str, list[str]]:
        query = """
            SELECT sst.CardId, t.Name
            FROM SolutionSupportsTech sst
            JOIN Technologies t ON sst.TechId = t.TechId
            WHERE sst.CardId IN UNNEST(@card_ids)
            ORDER BY t.Name ASC
        """
        rows = snapshot.execute_sql(
            query,
            params={"card_ids": card_ids},
            param_types={"card_ids": spanner.param_types.Array(spanner.param_types.STRING)},
        )
        by_card: dict[str, list[str]] = {card_id: [] for card_id in card_ids}
        for card_id, name in rows:
            if name:
                by_card[card_id].append(name)
        return by_card

    def search_approved_solutions(
        self,
        principal_email: str,
        keyword: str | None = None,
        tech_id: str | None = None,
        document_id: str | None = None,
        limit: int = 10,
    ) -> list[ApprovedSolutionCard]:
        """Retrieves approved business solutions matching query filters and RBAC access."""
        # 1. RBAC Access Resolution
        authorized_doc_ids = rbac_module.resolve_principal_access(
            user_email=principal_email, database=self._database
        )

        # Execute queries within a multi-use snapshot to allow subsequent citation and technology queries
        try:
            snapshot_ctx = self._database.snapshot(multi_use=True)
        except TypeError:
            snapshot_ctx = self._database.snapshot()

        with snapshot_ctx as snapshot:
            # Base query enforcing TRUSTED_STATUS ('APPROVED')
            query = """
                SELECT sc.CardId, sc.DocumentId, d.FileName, sc.ProjectName, sc.BusinessProblem,
                       sc.ProposedSolution, sc.ImplementedSolution, sc.Outcome, sc.VerificationStatus, sc.OkfUri
                FROM SolutionCards sc
                JOIN Documents d ON sc.DocumentId = d.DocumentId
                WHERE sc.VerificationStatus = @approved_status
            """
            params: dict[str, Any] = {"approved_status": TRUSTED_STATUS}
            param_types: dict[str, Any] = {"approved_status": spanner.param_types.STRING}

            # Principal access gating
            if authorized_doc_ids is not None:
                query += " AND sc.DocumentId IN UNNEST(@authorized_doc_ids)"
                params["authorized_doc_ids"] = authorized_doc_ids
                param_types["authorized_doc_ids"] = spanner.param_types.Array(spanner.param_types.STRING)

            # Optional document filter
            if document_id:
                query += " AND sc.DocumentId = @document_id"
                params["document_id"] = document_id
                param_types["document_id"] = spanner.param_types.STRING

            # Optional keyword search
            if keyword and keyword.strip():
                query += """
                    AND (
                        LOWER(sc.ProjectName) LIKE @kw
                        OR LOWER(sc.BusinessProblem) LIKE @kw
                        OR LOWER(sc.ProposedSolution) LIKE @kw
                        OR LOWER(sc.ImplementedSolution) LIKE @kw
                        OR LOWER(sc.Outcome) LIKE @kw
                    )
                """
                params["kw"] = f"%{keyword.strip().lower()}%"
                param_types["kw"] = spanner.param_types.STRING

            query += " ORDER BY sc.ProjectName ASC LIMIT @limit"
            params["limit"] = limit
            param_types["limit"] = spanner.param_types.INT64

            card_rows = list(snapshot.execute_sql(query, params=params, param_types=param_types))
            if not card_rows:
                return []

            card_ids = [r[0] for r in card_rows]

            citations_by_card = self._load_citations(snapshot, card_ids, authorized_doc_ids)

            tech_by_card = self._load_technologies(snapshot, card_ids)

            # 4. Filter by tech_id if requested
            results = []
            for r in card_rows:
                cid = r[0]
                techs = tech_by_card.get(cid, [])
                if tech_id and tech_id not in techs:
                    continue

                results.append(
                    ApprovedSolutionCard(
                        card_id=cid,
                        document_id=r[1],
                        document_name=r[2],
                        project_name=r[3] or "Untitled Solution",
                        business_problem=r[4],
                        proposed_solution=r[5],
                        implemented_solution=r[6],
                        outcome=r[7],
                        verification_status=r[8],
                        okf_uri=r[9],
                        technologies=techs,
                        citations=citations_by_card.get(cid, []),
                    )
                )

            return results

    def traverse_approved_solutions_graph(
        self,
        principal_email: str,
        tech_name: str | None = None,
        limit: int = 5,
    ) -> list[ApprovedSolutionCard]:
        """Executes multi-hop GQL traversal over EnterpriseKnowledgeGraph for APPROVED cards.

        Option A Schema Alignment:
        1. Query valid graph topology (CardId, Technology name) via GQL on EnterpriseKnowledgeGraph.
        2. Join returned CardIds back to relational SolutionCards in SQL.
        3. Enforce sc.VerificationStatus = 'APPROVED' and authorized DocumentIds in relational SQL.
        4. Revalidate authorization on final assembled candidates.
        """
        authorized_doc_ids = rbac_module.resolve_principal_access(
            user_email=principal_email, database=self._database
        )
        if authorized_doc_ids is not None and len(authorized_doc_ids) == 0:
            return []

        # Execute queries within a multi-use snapshot to allow subsequent citation and technology queries
        try:
            snapshot_ctx = self._database.snapshot(multi_use=True)
        except TypeError:
            snapshot_ctx = self._database.snapshot()

        with snapshot_ctx as snapshot:
            # Step 1: Query GQL topology returning only supported graph properties (CardId, t.Name)
            gql_query = f"""
                GRAPH {settings.graph_name}
                MATCH (s:BusinessSolution)-[sup:`SUPPORTS`]->(t:Technology)
            """
            gql_params: dict[str, Any] = {"gql_limit": max(limit * 5, 20)}
            gql_param_types: dict[str, Any] = {"gql_limit": spanner.param_types.INT64}

            if tech_name:
                gql_query += " WHERE t.Name = @tech_name"
                gql_params["tech_name"] = tech_name
                gql_param_types["tech_name"] = spanner.param_types.STRING

            gql_query += """
                RETURN s.CardId AS card_id, t.Name AS tech_name
                LIMIT @gql_limit
            """

            gql_rows = list(
                snapshot.execute_sql(
                    gql_query,
                    params=gql_params,
                    param_types=gql_param_types,
                )
            )

            # Map card_id to technologies encountered in graph
            card_to_techs: dict[str, set[str]] = {}
            for r in gql_rows:
                cid, tname = r[0], r[1]
                if cid not in card_to_techs:
                    card_to_techs[cid] = set()
                if tname:
                    card_to_techs[cid].add(tname)

            card_ids = list(card_to_techs.keys())
            if not card_ids:
                return []

            # Step 2: Join returned CardIds to relational SolutionCards enforcing APPROVED and RBAC
            rel_query = """
                SELECT sc.CardId, sc.DocumentId, d.FileName, sc.ProjectName, sc.BusinessProblem,
                       sc.ProposedSolution, sc.ImplementedSolution, sc.Outcome, sc.VerificationStatus, sc.OkfUri
                FROM SolutionCards sc
                JOIN Documents d ON sc.DocumentId = d.DocumentId
                WHERE sc.CardId IN UNNEST(@card_ids)
                  AND sc.VerificationStatus = @approved_status
            """
            rel_params: dict[str, Any] = {
                "card_ids": card_ids,
                "approved_status": TRUSTED_STATUS,
            }
            rel_param_types: dict[str, Any] = {
                "card_ids": spanner.param_types.Array(spanner.param_types.STRING),
                "approved_status": spanner.param_types.STRING,
            }

            if authorized_doc_ids is not None:
                rel_query += " AND sc.DocumentId IN UNNEST(@authorized_doc_ids)"
                rel_params["authorized_doc_ids"] = authorized_doc_ids
                rel_param_types["authorized_doc_ids"] = spanner.param_types.Array(spanner.param_types.STRING)

            rel_query += " ORDER BY sc.ProjectName ASC LIMIT @limit"
            rel_params["limit"] = limit
            rel_param_types["limit"] = spanner.param_types.INT64

            card_rows = list(
                snapshot.execute_sql(
                    rel_query,
                    params=rel_params,
                    param_types=rel_param_types,
                )
            )
            if not card_rows:
                return []

            approved_cids = [r[0] for r in card_rows]

            citations_by_card = self._load_citations(snapshot, approved_cids, authorized_doc_ids)

            for card_id, technologies in self._load_technologies(snapshot, approved_cids).items():
                card_to_techs[card_id].update(technologies)

            # Step 5: Assemble and strictly revalidate
            results = []
            for r in card_rows:
                cid = r[0]
                doc_id = r[1]
                status = r[8]

                # Final revalidation
                if status != TRUSTED_STATUS:
                    continue
                if authorized_doc_ids is not None and doc_id not in authorized_doc_ids:
                    continue

                results.append(
                    ApprovedSolutionCard(
                        card_id=cid,
                        document_id=doc_id,
                        document_name=r[2],
                        project_name=r[3] or "Untitled Solution",
                        business_problem=r[4],
                        proposed_solution=r[5],
                        implemented_solution=r[6],
                        outcome=r[7],
                        verification_status=status,
                        okf_uri=r[9],
                        technologies=sorted(list(card_to_techs.get(cid, set()))),
                        citations=citations_by_card.get(cid, []),
                    )
                )

            return results
