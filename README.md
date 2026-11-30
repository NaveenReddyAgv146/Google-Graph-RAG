# Enterprise Agentic GraphRAG

Enterprise-grade Agentic GraphRAG solution ingesting internal business knowledge from PDFs and Google Slides (with GitHub repository AST ingestion deferred as a future extension outside current MVP scope) into a connected Google Cloud Spanner property graph, enabling natural-language solution discovery with verifiable provenance, line-level code citations, and visual assets.

---

## Architecture & Monorepo Topology

```
enterprise-graphrag/
├── common/                # Shared Knowledge Plane, Graph Models, MMR & RBAC
├── ingestion-copilot/     # Cloud Run Ambient Ingestion Copilot (Pub/Sub + HITL)
├── discovery-copilot/     # Agent Runtime Conversational Discovery Copilot (GQL + Vector)
├── .agents-cli-spec.md    # Approved Phase 0 Architecture Specification
└── pyproject.toml         # Root uv workspace configuration
```

### Components

1. **`ingestion-copilot`**:
   - **Deployment Target:** Cloud Run (`asia-south1`)
   - **Template:** Google ADK Python (`adk_python`)
   - **Role:** Asynchronous document ingestion (PDF Document AI layout parsing, Google Slides text/image extraction; GitHub AST analysis deferred as a future extension), chunking, 768-dim vector embeddings, and Spanner Graph commits.
   - **Trigger:** Cloud Storage & Google Slides events via authenticated Pub/Sub.

2. **`discovery-copilot`**:
   - **Deployment Target:** Google Agent Runtime (`asia-south1`)
   - **Template:** Google ADK Python (`adk_python`)
   - **Role:** Multi-turn conversational planner coordinating graph traversal specialists, Spanner vector search, deterministic MMR reranking, RBAC filtering, and grounded citation synthesis.
   - **UI Interface:** A2UI declarative cards & A2A protocol.

3. **`common`**:
   - **Role:** Shared knowledge plane, Spanner Graph ISO GQL schema definitions (preserving all Repository and code node/edge tables for future extension), Pydantic node/edge models, dual-bucket storage resolver, and deterministic MMR reranking engine.

---

## Prerequisites

- Python 3.11–3.13
- [uv](https://docs.astral.sh/uv/) (`>=0.10.0`)
- Google Cloud CLI (`gcloud`) for live cloud calls
- [Google Agents CLI](https://github.com/google/agents-cli) (`v1.13.0+`) for deployment workflows

---

## Local development on Windows

Run the following in PowerShell from the repo root. The root [`.env.example`](.env.example)
contains local defaults for `xenon-broker-513704-s9` and the existing Google Cloud
resources. Update the relevant resource IDs in `.env` when using a different test environment.

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
uv sync --all-packages --locked
```

### Run the automated tests

```powershell
uv run --no-sync --directory common python -m pytest -q tests -m "not integration"
uv run --no-sync --directory ingestion-copilot python -m pytest -q tests/unit
uv run --no-sync --directory discovery-copilot python -m pytest -q tests/unit
uv run --no-sync --directory gateway python -m pytest -q tests
```

### Start the services

For live cloud calls, run `gcloud auth application-default login` once. Access to
Storage, Pub/Sub, Spanner, Document AI, and Vertex AI depends on your Google Cloud
account and the resources configured in `.env`.

Run each block in its own PowerShell tab at the repo root. The gateway starts first
so Discovery can read its local public verification key. Keep the services bound to
`127.0.0.1` when using test authentication.

**Tab 1 — Gateway**

```powershell
uv run --no-sync --env-file .env python -m uvicorn gateway.app.main:app --host 127.0.0.1 --port 8013
```

Open the [gateway API docs](http://127.0.0.1:8013/) in a browser. The upload and
review pages are served by Ingestion on port `8011`.

**Tab 2 — Ingestion and review**

```powershell
$env:ENABLE_LOCAL_TEST_AUTH = "true"
$env:APP_URL = "http://127.0.0.1:8011"
uv run --no-sync --directory ingestion-copilot --env-file ../.env python -m uvicorn app.fast_api_app:app --host 127.0.0.1 --port 8011 --no-proxy-headers
```

Open the [local upload portal](http://127.0.0.1:8011/) in your browser. The portal
uses `LOCAL_TEST_BROWSER_EMAIL` from the root `.env` as its local test identity.

**Tab 3 — Discovery**

```powershell
$env:ENABLE_LOCAL_TEST_AUTH = "true"
$env:APP_URL = "http://127.0.0.1:8012"
$gatewayKeys = Invoke-RestMethod "http://127.0.0.1:8013/.well-known/jwks.json"
$env:GATEWAY_PUBLIC_KEYS_JSON = $gatewayKeys.keys | ConvertTo-Json -Compress
uv run --no-sync --directory discovery-copilot --env-file ../.env python -m uvicorn app.fast_api_app:app --host 127.0.0.1 --port 8012 --no-proxy-headers
```

Open [Discovery chat](http://127.0.0.1:8012/) to start with `LOCAL_TEST_BROWSER_EMAIL`.

The gateway creates an ephemeral signing key locally. Restart Discovery after
restarting the gateway to reload the key. Gateway requests require the configured
Google Workspace domain and a valid Google OAuth access token.

### Check the running services

```powershell
curl.exe -fsS http://127.0.0.1:8013/health
curl.exe -fsS -o NUL -w 'Ingestion docs HTTP %{http_code}\n' http://127.0.0.1:8011/docs
curl.exe -fsS -o NUL -w 'Discovery docs HTTP %{http_code}\n' http://127.0.0.1:8012/docs

curl.exe -fsSL -o NUL -w 'Upload page HTTP %{http_code}\n' http://127.0.0.1:8011/
```

To test the [reviewer portal](http://127.0.0.1:8011/api/v1/reviews/ui), set
`LOCAL_TEST_BROWSER_EMAIL` to a test reviewer with `ADMIN` access on the test
document in Spanner `DocumentAccess`, then restart Ingestion. Use a synthetic PDF
with the configured test resources and a running Pub/Sub worker for the complete
upload and review flow. For command-line tests, you can continue to send the
`X-Enterprise-Test-Principal` request header explicitly.

Set `UPLOAD_REVIEWER_EMAILS` to the comma-separated list of authorized reviewers
who should receive document `ADMIN` on new uploads. The review portal's **Refresh**
button reloads live upload and card statuses. In the **Pending Review** view,
uploads with no card show their processing state alongside pending cards. Existing
documents use their existing Spanner access grants.

When uploading multiple PDFs, the upload page tracks processing and generated
card counts for each file. Use **Check status** to refresh the whole batch.
An indexed PDF can finish with zero cards if extraction finds no grounded
solution. Review and approve pending cards before they become eligible for Discovery.

---

## Manual Ingestion Test Runners

### Signed-in staging check

Serve the ingestion app behind IAP with the correct `IAP_AUDIENCE`. Route
`/upload`, `/api/v1/documents/upload`, `/api/v1/documents/status`, and
`/api/v1/reviews/*` to that backend. Set `PUBLIC_APP_ORIGIN` to the browser's
HTTPS origin if the proxy rewrites the host. Use staging Storage, Pub/Sub, and
Spanner resources.

1. Sign in as an uploader. At `/upload`, upload a small synthetic PDF with a
   distinctive statement and a known page number. Wait for **Ingestion
   complete** and copy the document ID.
2. In the staging database, give the designated reviewer `ADMIN` access on
   that document and the discovery tester `READ` access. Principals use
   `google:<verified email>` in `DocumentAccess`.
3. Ask the discovery agent about the statement as the discovery tester.
   The pending card should be absent.
4. Sign in as the reviewer and open `/api/v1/reviews/ui`. Check the stored
   quote and page, then approve the card.
5. Ask the same discovery question again. Verify that the answer cites the
   synthetic PDF and the expected page. Check that an account without document
   access cannot retrieve the card.

### PDF Ingestion Runner (Phase 3A)

The online Layout Parser uses imageless processing for PDFs above 15 pages, up to
30 pages. Larger PDFs need batch processing. Check the upload portal's status to
see when a PDF reaches that limit.

To manually ingest a single PDF from Cloud Storage through the Document AI layout parser, chunk normalizer, and transactional Spanner writer:

```powershell
$pdfUri = "gs://your-test-bucket/path/to/test.pdf"
uv run --no-sync --env-file .env python scripts/ingest_pdf_manual.py $pdfUri --dry-run
uv run --no-sync --env-file .env python scripts/ingest_pdf_manual.py $pdfUri
```

The PDF runner writes evidence chunks. To create solution cards for a document
that already has chunks, pass its document ID to the enrichment runner.

```powershell
$documentId = "your-document-id"
uv run --no-sync --env-file .env python scripts/enrich_metadata_manual.py --document-id $documentId
```

After deploying the updated worker, the reconciliation runner can requeue a
bounded batch of incomplete portal PDFs. It reuses existing chunks when available.

```powershell
uv run --no-sync --env-file .env python scripts/reconcile_ingestion.py --batch-size 10
```

### Google Slides Ingestion Runner (Phase 3B)

To manually ingest a Google Slides presentation through Google Slides API fetch, content extraction, GCS visual asset storage, and transactional Spanner writer:

```powershell
$presentation = "your-test-presentation-id"
uv run --no-sync --env-file .env python scripts/ingest_slides_manual.py $presentation --dry-run
uv run --no-sync --env-file .env python scripts/ingest_slides_manual.py $presentation
```

