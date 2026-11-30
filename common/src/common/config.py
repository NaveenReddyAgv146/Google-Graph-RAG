"""Common configuration and environment settings for Enterprise GraphRAG."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Project-wide configuration settings."""

    # Google Cloud Core Settings
    # Note: Agent Runtime injects GOOGLE_CLOUD_PROJECT as numeric project number (e.g. 291679685305).
    # Services such as Cloud Spanner require the alphanumeric Project ID for IAM evaluation.
    project_id: str = (
        os.getenv("PROJECT_ID")
        or (
            "xenon-broker-513704-s9"
            if os.getenv("GOOGLE_CLOUD_PROJECT", "").isdigit()
            else os.getenv("GOOGLE_CLOUD_PROJECT", "xenon-broker-513704-s9")
        )
    )
    region: str = os.getenv("GOOGLE_CLOUD_REGION", "asia-south1")

    # Cloud Spanner Graph
    spanner_instance_id: str = os.getenv("SPANNER_INSTANCE_ID", "sales-discovery-trial")
    spanner_database_id: str = os.getenv("SPANNER_DATABASE_ID", "sales-knowledge-db")
    graph_name: str = os.getenv("SPANNER_GRAPH_NAME", "EnterpriseKnowledgeGraph")

    # Cloud Storage Buckets
    gcs_legacy_bucket: str = os.getenv("GCS_LEGACY_BUCKET", "sales-discovery-mvp")
    gcs_mumbai_bucket: str = os.getenv(
        "GCS_MUMBAI_BUCKET", "sales-discovery-mvp-mumbai"
    )

    # Vertex AI Foundation Models
    reasoning_model: str = os.getenv("REASONING_MODEL", "gemini-3.5-flash")
    reasoning_location: str = os.getenv("GOOGLE_CLOUD_LOCATION", "global")
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "text-embedding-005")
    embedding_dimensions: int = int(os.getenv("EMBEDDING_DIMENSIONS", "768"))

    # Ingestion Copilot Pub/Sub Trigger
    ingestion_pubsub_topic: str = os.getenv(
        "INGESTION_PUBSUB_TOPIC",
        "projects/xenon-broker-513704-s9/topics/ingestion-events",
    )
    ingestion_pubsub_sub: str = os.getenv(
        "INGESTION_PUBSUB_SUB",
        "projects/xenon-broker-513704-s9/subscriptions/ingestion-worker-sub",
    )

    # Document AI Layout Parser (us region)
    documentai_location: str = os.getenv("DOCUMENTAI_LOCATION", "us")
    documentai_processor_id: str = os.getenv(
        "DOCUMENTAI_PROCESSOR_ID", "d79bb791cfba8a30"
    )
    documentai_endpoint: str = os.getenv(
        "DOCUMENTAI_ENDPOINT", "us-documentai.googleapis.com"
    )

    @property
    def documentai_processor_name(self) -> str:
        """Fully qualified Document AI processor resource path."""
        return f"projects/{self.project_id}/locations/{self.documentai_location}/processors/{self.documentai_processor_id}"


settings = Settings()
