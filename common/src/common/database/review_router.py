"""FastAPI router implementing Phase 3D Human Review API endpoints.

Endpoints:
- GET  /api/v1/reviews/cards
    List reviewable SolutionCards with optional status filter.
- GET  /api/v1/reviews/cards/{card_id}
    Retrieve full SolutionCard details including EvidenceLinks, Chunk text, and Review history.
- POST /api/v1/reviews/cards/{card_id}/approve
    Approve card.
- POST /api/v1/reviews/cards/{card_id}/reject
    Reject card (requires mandatory justification comment).
- POST /api/v1/reviews/cards/{card_id}/request-changes
    Request changes (requires mandatory justification comment).
- POST /api/v1/reviews/cards/{card_id}/revoke
    Revoke previously approved card back to CHANGES_REQUESTED.

Security:
- Reviewer identity is extracted from verified authentication context via FastAPI Depends.
- Client payloads CANNOT supply reviewer_id or reviewer_email.
"""

import hashlib
import json
import logging
import os
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse
from google.cloud import spanner

from common.config import settings
from common.models.schema import ClaimCategory
from common.database.review_service import (
    AuthenticatedReviewer,
    AuthenticationContextError,
    CardNotFoundError,
    InvalidStateTransitionError,
    MissingReviewCommentError,
    ReviewAction,
    ReviewDecisionRequest,
    ReviewServiceError,
    SolutionCardReviewService,
    VALID_TRANSITIONS,
)
from common.models.review_api import (
    EvidenceDetail,
    ReviewActionRequest,
    ReviewActionResponse,
    ReviewQueue,
    ReviewUploadProgress,
    SolutionCardReviewDetail,
    SolutionCardSummary,
)
from common.models.schema import VerificationStatus
from common.rbac.rbac import get_upload_reviewers, resolve_principal_access

logger = logging.getLogger("common.review_api")

router = APIRouter(prefix="/api/v1/reviews", tags=["Human Review"])


# ============================================================================
# AUTHENTICATION & DEPENDENCY INJECTION
# ============================================================================


def get_authenticated_reviewer(
    request: Request,
    response: Response,
) -> AuthenticatedReviewer:
    """Use the identity verified by the ingestion service's authentication middleware."""
    email = getattr(request.state, "authenticated_user_email", None)
    if not isinstance(email, str) or not email:
        raise HTTPException(status_code=401, detail="Authentication required")
    response.headers["Cache-Control"] = "no-store"
    if request.method == "POST":
        origin = request.headers.get("origin")
        default_origin = str(request.base_url).rstrip("/")
        if os.getenv("K_SERVICE") and default_origin.startswith("http://"):
            default_origin = "https://" + default_origin.removeprefix("http://")
        expected_origin = (os.getenv("PUBLIC_APP_ORIGIN") or default_origin).rstrip("/")
        if request.headers.get("sec-fetch-site") == "cross-site" or (
            origin is not None and origin != expected_origin
        ):
            raise HTTPException(status_code=403, detail="Cross-origin review request rejected")
    try:
        email = email.lower()
        return AuthenticatedReviewer(
            reviewer_id="usr_" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:32],
            reviewer_email=email,
        )
    except AuthenticationContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        ) from exc


_spanner_database = None


def get_spanner_database():
    """Provides Cloud Spanner database client (lazy singleton)."""
    global _spanner_database
    if _spanner_database is None:
        client = spanner.Client(project=settings.project_id)
        instance = client.instance(settings.spanner_instance_id)
        _spanner_database = instance.database(settings.spanner_database_id)
    return _spanner_database


def get_review_service(
    database: Annotated[Any, Depends(get_spanner_database)]
) -> SolutionCardReviewService:
    return SolutionCardReviewService(database=database)


def get_reviewable_documents(
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)],
    database: Annotated[Any, Depends(get_spanner_database)],
) -> list[str]:
    return resolve_principal_access(reviewer.reviewer_email, database, required_level="ADMIN")


# ============================================================================
# REVIEW UI (WEB DASHBOARD)
# ============================================================================

_TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "templates" / "review_ui.html"


@router.get("/ui", response_class=HTMLResponse, tags=["Human Review UI"])
def get_review_dashboard_ui(
    document_ids: Annotated[list[str], Depends(get_reviewable_documents)],
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)],
) -> HTMLResponse:
    """Serves the Human Review Interface web dashboard."""
    if not document_ids and reviewer.reviewer_email not in get_upload_reviewers():
        raise HTTPException(status_code=403, detail="Document ADMIN access is required to review cards")
    if not _TEMPLATE_PATH.exists():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Review UI template file not found.",
        )
    html_content = _TEMPLATE_PATH.read_text(encoding="utf-8")
    nonce = token_urlsafe(24)
    return HTMLResponse(
        content=html_content.replace("{{ script_nonce }}", nonce),
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; "
                "style-src 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src https://fonts.gstatic.com; img-src 'self' data:; "
                "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


# ============================================================================
# READ ENDPOINTS
# ============================================================================


@router.get("/queue", response_model=ReviewQueue)
def get_review_queue(
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)],
    database: Annotated[Any, Depends(get_spanner_database)],
    status_filter: Annotated[VerificationStatus | None, Query(alias="status")] = None,
) -> ReviewQueue:
    """Read the authorized cards and upload progress from one consistent snapshot."""
    sql = """
        WITH reviewable AS (
            SELECT DocumentId FROM DocumentAccess
            WHERE PrincipalId = @principal AND AccessLevel = 'ADMIN'
        )
        SELECT 0 AS Kind, sc.CardId, sc.DocumentId, d.FileName AS DocumentName,
               sc.ProjectName, COALESCE(sc.VerificationStatus, 'DRAFT') AS CardStatus,
               sc.OkfUri, (SELECT COUNT(*) FROM EvidenceLinks el
                           WHERE el.CardId = sc.CardId AND el.DocumentId IN
                                 (SELECT DocumentId FROM reviewable)) AS EvidenceCount,
               CAST(NULL AS STRING) AS UploadStatus
        FROM reviewable a JOIN SolutionCards sc ON sc.DocumentId = a.DocumentId
        LEFT JOIN Documents d ON d.DocumentId = sc.DocumentId
        WHERE @card_status IS NULL OR COALESCE(sc.VerificationStatus, 'DRAFT') = @card_status

        UNION ALL

        SELECT 1, CAST(NULL AS STRING), d.DocumentId, d.FileName, CAST(NULL AS STRING),
               CAST(NULL AS STRING), CAST(NULL AS STRING), 0, d.Status
        FROM reviewable a JOIN Documents d ON d.DocumentId = a.DocumentId
        WHERE @include_uploads AND STARTS_WITH(d.DocumentId, 'doc_')
          AND NOT EXISTS (SELECT 1 FROM SolutionCards sc WHERE sc.DocumentId = d.DocumentId)
        ORDER BY Kind, DocumentName, DocumentId, CardId
    """
    queue = ReviewQueue()
    with database.snapshot() as snapshot:
        rows = snapshot.execute_sql(
            sql,
            params={
                "principal": f"google:{reviewer.reviewer_email}",
                "card_status": status_filter.value if status_filter else None,
                "include_uploads": status_filter in (None, VerificationStatus.PENDING),
            },
            param_types={
                "principal": spanner.param_types.STRING,
                "card_status": spanner.param_types.STRING,
                "include_uploads": spanner.param_types.BOOL,
            },
        )
        for kind, card_id, doc_id, name, project, card_status, uri, count, upload_status in rows:
            if kind == 0:
                queue.cards.append(SolutionCardSummary(
                    card_id=card_id, document_id=doc_id, document_name=name, project_name=project,
                    verification_status=VerificationStatus(card_status), okf_uri=uri, evidence_count=count,
                ))
            else:
                queue.documents.append(ReviewUploadProgress(
                    document_id=doc_id, document_name=name, status=upload_status,
                ))
    return queue


@router.get("/documents")
def list_documents_without_cards(
    document_ids: Annotated[list[str], Depends(get_reviewable_documents)],
    database: Annotated[Any, Depends(get_spanner_database)],
) -> list[dict[str, str | None]]:
    """Show live processing or completion states for accessible uploads awaiting cards."""
    if not document_ids:
        return []
    with database.snapshot() as snapshot:
        rows = snapshot.execute_sql(
            "SELECT d.DocumentId, d.FileName, d.Status FROM Documents d "
            "WHERE d.DocumentId IN UNNEST(@document_ids) AND STARTS_WITH(d.DocumentId, 'doc_') "
            "AND NOT EXISTS (SELECT 1 FROM SolutionCards sc WHERE sc.DocumentId = d.DocumentId) "
            "ORDER BY d.FileName, d.DocumentId",
            params={"document_ids": document_ids},
            param_types={"document_ids": spanner.param_types.Array(spanner.param_types.STRING)},
        )
        return [{"document_id": row[0], "document_name": row[1], "status": row[2]} for row in rows]


@router.get("/cards", response_model=list[SolutionCardSummary])
def list_solution_cards(
    document_ids: Annotated[list[str], Depends(get_reviewable_documents)],
    status_filter: Annotated[VerificationStatus | None, Query(alias="status")] = None,
    database: Annotated[Any, Depends(get_spanner_database)] = None,
) -> list[SolutionCardSummary]:
    """Lists reviewable SolutionCards with optional status filtering."""
    if not document_ids:
        return []
    sql = """
        SELECT sc.CardId, sc.DocumentId, d.FileName, sc.ProjectName, sc.VerificationStatus, sc.OkfUri,
               (SELECT COUNT(1) FROM EvidenceLinks el
                WHERE el.CardId = sc.CardId AND el.DocumentId IN UNNEST(@document_ids)) AS EvidenceCount
        FROM SolutionCards sc
        LEFT JOIN Documents d ON sc.DocumentId = d.DocumentId
        WHERE sc.DocumentId IN UNNEST(@document_ids)
    """
    params = {"document_ids": document_ids}
    param_types = {"document_ids": spanner.param_types.Array(spanner.param_types.STRING)}

    if status_filter:
        sql += " AND sc.VerificationStatus = @status"
        params["status"] = status_filter.value
        param_types["status"] = spanner.param_types.STRING

    sql += " ORDER BY sc.DocumentId, sc.CardId"

    cards = []
    with database.snapshot() as snapshot:
        results = list(snapshot.execute_sql(sql, params=params, param_types=param_types))
        for row in results:
            cards.append(
                SolutionCardSummary(
                    card_id=row[0],
                    document_id=row[1],
                    document_name=row[2],
                    project_name=row[3],
                    verification_status=VerificationStatus(row[4] or "DRAFT"),
                    okf_uri=row[5],
                    evidence_count=row[6] or 0,
                )
            )

    return cards


@router.get("/cards/{card_id}", response_model=SolutionCardReviewDetail)
def get_solution_card_detail(
    card_id: str,
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)],
    database: Annotated[Any, Depends(get_spanner_database)] = None,
) -> SolutionCardReviewDetail:
    """Retrieves full details of a SolutionCard including grounded EvidenceLinks and audit logs."""
    preview_params = {"card_id": card_id, "principal": f"google:{reviewer.reviewer_email}"}
    preview_types = {"card_id": spanner.param_types.STRING, "principal": spanner.param_types.STRING}
    with database.snapshot(multi_use=True) as snapshot:
        # 1. Fetch SolutionCard & Document
        card_sql = """
            SELECT sc.CardId, sc.DocumentId, d.FileName, sc.ProjectName, sc.BusinessProblem,
                   sc.ProposedSolution, sc.ImplementedSolution, sc.Outcome, sc.VerificationStatus, sc.OkfUri
            FROM SolutionCards sc
            LEFT JOIN Documents d ON sc.DocumentId = d.DocumentId
            WHERE sc.CardId = @card_id
              AND EXISTS (SELECT 1 FROM DocumentAccess a WHERE a.DocumentId = sc.DocumentId
                          AND a.PrincipalId = @principal AND a.AccessLevel = 'ADMIN')
        """
        card_results = list(
            snapshot.execute_sql(
                card_sql,
                params=preview_params,
                param_types=preview_types,
            )
        )
        if not card_results:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Solution card not found",
            )

        c = card_results[0]

        # 2. Fetch EvidenceLinks and joined EvidenceChunks
        ev_sql_with_claim = """
            SELECT el.EvidenceId, el.ChunkId, el.DocumentId, d.FileName,
                   COALESCE(el.PageNumber, ec.PageNumber), COALESCE(el.SlideNumber, ec.SlideNumber),
                   ec.Modality, ec.TextContent, ec.SourceGcsUri, el.Note, el.ClaimType
            FROM EvidenceLinks el
            LEFT JOIN Documents d ON el.DocumentId = d.DocumentId
            LEFT JOIN EvidenceChunks ec ON el.ChunkId = ec.ChunkId AND el.DocumentId = ec.DocumentId
            WHERE el.CardId = @card_id
              AND EXISTS (SELECT 1 FROM DocumentAccess a WHERE a.DocumentId = el.DocumentId
                          AND a.PrincipalId = @principal AND a.AccessLevel = 'ADMIN')
            ORDER BY el.ClaimType ASC, el.EvidenceId ASC
        """
        ev_sql_legacy = """
            SELECT el.EvidenceId, el.ChunkId, el.DocumentId, d.FileName,
                   COALESCE(el.PageNumber, ec.PageNumber), COALESCE(el.SlideNumber, ec.SlideNumber),
                   ec.Modality, ec.TextContent, ec.SourceGcsUri, el.Note
            FROM EvidenceLinks el
            LEFT JOIN Documents d ON el.DocumentId = d.DocumentId
            LEFT JOIN EvidenceChunks ec ON el.ChunkId = ec.ChunkId AND el.DocumentId = ec.DocumentId
            WHERE el.CardId = @card_id
              AND EXISTS (SELECT 1 FROM DocumentAccess a WHERE a.DocumentId = el.DocumentId
                          AND a.PrincipalId = @principal AND a.AccessLevel = 'ADMIN')
            ORDER BY el.EvidenceId ASC
        """
        try:
            ev_results = list(
                snapshot.execute_sql(
                    ev_sql_with_claim,
                    params=preview_params,
                    param_types=preview_types,
                )
            )
            has_claim_col = True
        except Exception:
            ev_results = list(
                snapshot.execute_sql(
                    ev_sql_legacy,
                    params=preview_params,
                    param_types=preview_types,
                )
            )
            has_claim_col = False

        evidence_list = [
            EvidenceDetail(
                evidence_id=r[0],
                chunk_id=r[1],
                document_id=r[2],
                document_name=r[3],
                page_number=r[4],
                slide_number=r[5],
                modality=r[6],
                source_chunk_text=r[7],
                source_gcs_uri=r[8],
                note=r[9],
                claim_type=next((claim for claim in ClaimCategory if claim.value == r[10]), None)
                if has_claim_col and len(r) > 10 else None,
            )
            for r in ev_results
        ]

        # 3. Fetch Review History
        rev_sql = """
            SELECT ReviewId, ReviewerId, ReviewerEmail, Action, PreviousStatus, NewStatus,
                   Comments, ReviewedAt, ReviewMetadata
            FROM SolutionCardReviews
            WHERE CardId = @card_id
            ORDER BY ReviewedAt DESC
        """
        rev_results = list(
            snapshot.execute_sql(
                rev_sql,
                params={"card_id": card_id},
                param_types={"card_id": spanner.param_types.STRING},
            )
        )
        reviews_list = []
        for r in rev_results:
            metadata_val = r[8]
            if isinstance(metadata_val, str):
                try:
                    metadata_val = json.loads(metadata_val)
                except Exception:
                    pass
            reviews_list.append(
                {
                    "review_id": r[0],
                    "reviewer_id": r[1],
                    "reviewer_email": r[2],
                    "action": r[3],
                    "previous_status": r[4],
                    "new_status": r[5],
                    "comments": r[6],
                    "reviewed_at": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),
                    "review_metadata": metadata_val,
                }
            )

        return SolutionCardReviewDetail(
            card_id=c[0],
            document_id=c[1],
            document_name=c[2],
            project_name=c[3],
            business_problem=c[4],
            proposed_solution=c[5],
            implemented_solution=c[6],
            outcome=c[7],
            verification_status=VerificationStatus(c[8] or "DRAFT"),
            okf_uri=c[9],
            evidence_links=evidence_list,
            review_history=reviews_list,
            available_actions=[action for source, action in VALID_TRANSITIONS if source == (c[8] or "DRAFT")],
        )


# ============================================================================
# REVIEW ACTION ENDPOINTS
# ============================================================================


def _execute_review_action(
    card_id: str,
    action: ReviewAction,
    request: ReviewActionRequest,
    reviewer: AuthenticatedReviewer,
    service: SolutionCardReviewService,
) -> ReviewActionResponse:
    """Helper delegating to review_service with comprehensive error mapping."""
    decision = ReviewDecisionRequest(
        action=action,
        comments=request.comments,
        field_edits=request.field_edits,
        client_metadata=request.client_metadata,
        idempotency_key=request.idempotency_key,
    )

    try:
        res = service.process_review(
            card_id=card_id, reviewer=reviewer, decision=decision, require_document_admin=True
        )
        return ReviewActionResponse(
            card_id=res.card_id,
            review_id=res.review_id,
            previous_status=res.previous_status,
            new_status=res.new_status,
            action=res.action,
            reviewer_id=res.reviewer_id,
            reviewer_email=res.reviewer_email,
            field_edits_count=res.field_edits_count,
            message=f"Action '{res.action}' applied successfully: {res.previous_status} -> {res.new_status}",
        )
    except CardNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MissingReviewCommentError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthenticationContextError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except ReviewServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/cards/{card_id}/approve", response_model=ReviewActionResponse)
def approve_solution_card(
    card_id: str,
    request: ReviewActionRequest = ReviewActionRequest(),
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)] = None,
    service: Annotated[SolutionCardReviewService, Depends(get_review_service)] = None,
) -> ReviewActionResponse:
    """Transitions SolutionCard to APPROVED status and logs audit entry."""
    return _execute_review_action(
        card_id=card_id,
        action=ReviewAction.APPROVE,
        request=request,
        reviewer=reviewer,
        service=service,
    )


@router.post("/cards/{card_id}/reject", response_model=ReviewActionResponse)
def reject_solution_card(
    card_id: str,
    request: ReviewActionRequest,
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)] = None,
    service: Annotated[SolutionCardReviewService, Depends(get_review_service)] = None,
) -> ReviewActionResponse:
    """Transitions SolutionCard to terminal REJECTED status. Requires justification comment."""
    return _execute_review_action(
        card_id=card_id,
        action=ReviewAction.REJECT,
        request=request,
        reviewer=reviewer,
        service=service,
    )


@router.post("/cards/{card_id}/request-changes", response_model=ReviewActionResponse)
def request_changes_solution_card(
    card_id: str,
    request: ReviewActionRequest,
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)] = None,
    service: Annotated[SolutionCardReviewService, Depends(get_review_service)] = None,
) -> ReviewActionResponse:
    """Transitions SolutionCard to CHANGES_REQUESTED status. Requires feedback comments."""
    return _execute_review_action(
        card_id=card_id,
        action=ReviewAction.REQUEST_CHANGES,
        request=request,
        reviewer=reviewer,
        service=service,
    )


@router.post("/cards/{card_id}/revoke", response_model=ReviewActionResponse)
def revoke_solution_card_approval(
    card_id: str,
    request: ReviewActionRequest,
    reviewer: Annotated[AuthenticatedReviewer, Depends(get_authenticated_reviewer)] = None,
    service: Annotated[SolutionCardReviewService, Depends(get_review_service)] = None,
) -> ReviewActionResponse:
    """Authorized revocation of an APPROVED card back to CHANGES_REQUESTED."""
    return _execute_review_action(
        card_id=card_id,
        action=ReviewAction.REVOKE,
        request=request,
        reviewer=reviewer,
        service=service,
    )
