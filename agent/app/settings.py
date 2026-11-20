"""Settings from environment variables. Secrets never live in code or in the image."""

import os
from pathlib import Path


def _env(name: str, default: str | None = None) -> str:

    value = os.environ.get(name, default)

    if not value:
        raise RuntimeError(f"Missing required environment variable {name}")

    return value


class Settings:
    def __init__(self) -> None:

        self.db_host = _env("DB_HOST")

        self.db_port = _env("DB_PORT", "5432")

        self.db_name = _env("POSTGRES_DB")

        self.db_user = _env("POSTGRES_USER")

        self.db_password = _env("POSTGRES_PASSWORD")

        self.qdrant_url = _env("QDRANT_URL").rstrip("/")

        self.redis_url = _env("REDIS_URL")

        self.erp_url = _env("ERP_BASE_URL").rstrip("/")

        self.incoming_dir = Path(_env("INCOMING_DIR", "/data/incoming"))

        self.config_dir = Path(_env("CONFIG_DIR", "/app/config"))

        self.scan_existing_on_start = _env(
            "SCAN_EXISTING_ON_START", "true"
        ).lower() in ("1", "true", "yes")

        self.model_reasoning = _env("MODEL_REASONING")

        self.model_translation = _env("MODEL_TRANSLATION")

        self.model_generation = _env("MODEL_GENERATION")

        self.model_embedding = _env("MODEL_EMBEDDING")

        self.aws_region = _env("AWS_REGION_NAME")

        self.cache_ttl = int(_env("CACHE_TTL_SECONDS", "86400"))

        self.max_upload_bytes = int(_env("MAX_UPLOAD_BYTES", "20971520"))


settings = Settings()
