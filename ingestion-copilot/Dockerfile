# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

FROM python:3.12-slim

# Install uv
COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /bin/

WORKDIR /workspace

# Copy root workspace configuration and lockfile
COPY pyproject.toml README.md uv.lock ./
# Copy workspace members required for ingestion-copilot
COPY common ./common
COPY ingestion-copilot ./ingestion-copilot
COPY discovery-copilot/pyproject.toml ./discovery-copilot/pyproject.toml
COPY gateway/pyproject.toml ./gateway/pyproject.toml
COPY gateway/app/config.py gateway/app/token_introspector.py ./gateway/app/
ENV PYTHONPATH=/workspace

# Set working directory to ingestion-copilot package
WORKDIR /workspace/ingestion-copilot

# Synchronize workspace dependencies for ingestion-copilot package
RUN uv sync --locked --package ingestion-copilot --no-dev

ARG AGENT_VERSION=0.0.0
ENV AGENT_VERSION=${AGENT_VERSION}

EXPOSE 8080

CMD ["uv", "run", "--no-sync", "uvicorn", "app.fast_api_app:app", "--host", "0.0.0.0", "--port", "8080"]
