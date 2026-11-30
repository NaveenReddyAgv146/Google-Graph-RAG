# Repository Guidelines

## Project Structure

- `common/src/common/` houses shared Spanner models and persistence, parsers, taxonomy, retrieval, and RBAC. Its tests live in `common/tests/`.
- `ingestion-copilot/app/` handles PDF and Slides ingestion, enrichment, Pub/Sub processing, and upload and review flows. `discovery-copilot/app/` handles ADK planning, retrieval, evidence selection, and cited answers. Both keep unit tests in `tests/unit/` within their package.
- `gateway/app/` verifies user identity and signs requests to backend services. Its tests live in `gateway/tests/`.
- `scripts/` holds maintenance and verification utilities. `tests/fixtures/` holds sample inputs. Root `cloudbuild-*.yaml` files define service builds.

## Setup and Local Development

Use Python 3.11–3.13 and `uv`. From the repository root, run `uv sync --all-packages --locked` to install workspace dependencies. Create a local `.env` from `.env.example` if needed. Follow the README to start Uvicorn in separate terminals, with the gateway on port `8013` before starting Ingestion (`8011`) and Discovery (`8012`).

## Coding Style

Use four-space indentation, `snake_case` for modules and functions, and `PascalCase` for classes. Add type hints to new public interfaces. Reuse shared models and access checks from `common`. Run Ruff for the copilot you changed, for example `uv run --directory discovery-copilot ruff check app tests`.

## Testing

Use pytest with `test_*.py` files and `test_*` functions. Add regression coverage for changed behavior and mock cloud dependencies in unit tests. Run the applicable suites from the root.

```powershell
uv run --no-sync --directory common python -m pytest -q tests -m "not integration"
uv run --no-sync --directory ingestion-copilot python -m pytest -q tests/unit
uv run --no-sync --directory discovery-copilot python -m pytest -q tests/unit
uv run --no-sync --directory gateway python -m pytest -q tests
```

Run live integration tests only against an authorized Google Cloud environment. Keep credentials out of Git and bind services to `127.0.0.1` when local test authentication is enabled.

## Commits and Pull Requests

Follow the scoped commit style in recent history, such as `fix(ingestion): resume enrichment after retry`. In the PR, summarize the behavior change, link any related issue, list verification commands and results, and call out schema, IAM, or configuration changes. Include screenshots for visible upload or review UI changes.
