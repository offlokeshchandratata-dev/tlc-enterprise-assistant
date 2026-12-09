"""Centralised, typed application configuration.

All configuration is read from environment variables (optionally a local
``.env`` file). Nested groups use ``__`` as a delimiter, e.g.
``POSTGRES__HOST=db`` populates ``settings.postgres.host``.

Nothing secret has a usable default: passwords default to empty and the
validator below refuses to start in non-local environments without them.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"


class PostgresSettings(BaseModel):
    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    user: str = "genai"
    password: SecretStr = SecretStr("")
    database: str = "genai_kb"

    pool_size: int = Field(default=10, ge=1)
    max_overflow: int = Field(default=20, ge=0)
    pool_timeout_s: float = Field(default=10.0, gt=0)
    pool_recycle_s: int = Field(default=1800, gt=0)
    connect_timeout_s: float = Field(default=5.0, gt=0)
    statement_timeout_ms: int = Field(default=15_000, gt=0)
    echo_sql: bool = False
    require_pgvector: bool = True

    def async_url(self) -> URL:
        """Build the SQLAlchemy URL. ``URL.create`` escapes special characters
        in credentials, which naive f-string DSNs get wrong."""
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.user,
            password=self.password.get_secret_value() or None,
            host=self.host,
            port=self.port,
            database=self.database,
        )


class RedisSettings(BaseModel):
    host: str = "localhost"
    port: int = Field(default=6379, ge=1, le=65535)
    db: int = Field(default=0, ge=0)
    password: SecretStr | None = None
    ssl: bool = False
    max_connections: int = Field(default=50, ge=1)
    socket_timeout_s: float = Field(default=2.0, gt=0)
    connect_timeout_s: float = Field(default=2.0, gt=0)
    health_check_interval_s: int = Field(default=30, ge=0)
    default_ttl_s: int = Field(default=3600, gt=0)


_DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me-please"  # noqa: S105


class AuthSettings(BaseModel):
    jwt_secret: SecretStr = SecretStr(_DEV_JWT_SECRET)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "genai-assistant"
    jwt_audience: str = "genai-assistant-api"
    access_token_ttl_s: int = Field(default=3600, gt=0)


class EmbeddingSettings(BaseModel):
    # "hashing" is a deterministic local embedder (no API key, CI-friendly);
    # "openai" calls the embeddings API with the same output dimension.
    provider: Literal["hashing", "openai"] = "hashing"
    model: str = "text-embedding-3-small"
    batch_size: int = Field(default=64, ge=1)


class ModelPrice(BaseModel):
    """USD per 1M tokens. Set from the provider's current pricing page."""

    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)


class LLMSettings(BaseModel):
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    llama_base_url: str | None = None  # any OpenAI-compatible server: Ollama, vLLM, TGI
    llama_api_key: SecretStr | None = None

    openai_fast_model: str = "gpt-4o-mini"
    anthropic_complex_model: str = "claude-sonnet-5-5"
    anthropic_fast_model: str = "claude-haiku-4-5-20251001"
    llama_model: str = "llama3.1:8b"

    timeout_s: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    max_output_tokens: int = Field(default=800, gt=0)
    circuit_breaker_failure_threshold: int = Field(default=5, ge=1)
    circuit_breaker_reset_s: float = Field(default=30.0, gt=0)
    # The rule-based offline model is the fallback of last resort and the
    # default when no provider keys are configured.
    offline_fallback_enabled: bool = True
    prices: dict[str, ModelPrice] = Field(default_factory=dict)


class RAGSettings(BaseModel):
    chunk_size_tokens: int = Field(default=350, ge=50)
    chunk_overlap_tokens: int = Field(default=50, ge=0)
    candidate_k: int = Field(default=20, ge=1)
    top_k: int = Field(default=6, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    min_rerank_score: float = Field(default=0.05, ge=0)
    context_token_budget: int = Field(default=2500, ge=200)
    history_token_budget: int = Field(default=1200, ge=100)
    history_window_messages: int = Field(default=12, ge=2)
    summarize_after_messages: int = Field(default=16, ge=4)
    max_upload_mb: int = Field(default=20, ge=1)
    answer_cache_ttl_s: int = Field(default=600, ge=0)


class KafkaSettings(BaseModel):
    enabled: bool = False  # when off, uploads are processed in-process
    bootstrap_servers: str = "localhost:9092"
    client_id: str = "genai-assistant"
    consumer_group: str = "ingestion-workers"
    topic_document_uploaded: str = "document.uploaded"
    topic_document_processed: str = "document.processed"
    topic_document_failed: str = "document.failed"
    topic_embedding_created: str = "embedding.created"
    topic_dead_letter: str = "document.dlq"
    max_attempts: int = Field(default=3, ge=1)
    retry_backoff_s: float = Field(default=2.0, ge=0)
    # Local: PLAINTEXT. AWS MSK: SASL_SSL + SCRAM-SHA-512 (port 9096).
    security_protocol: Literal["PLAINTEXT", "SSL", "SASL_SSL"] = "PLAINTEXT"
    sasl_mechanism: Literal["SCRAM-SHA-512", "SCRAM-SHA-256", "PLAIN"] | None = None
    sasl_username: str | None = None
    sasl_password: SecretStr | None = None

    def client_kwargs(self) -> dict[str, object]:
        """Connection/auth options shared by producer, consumer and admin."""
        kwargs: dict[str, object] = {
            "bootstrap_servers": self.bootstrap_servers,
            "security_protocol": self.security_protocol,
        }
        if self.security_protocol != "PLAINTEXT":
            import ssl

            kwargs["ssl_context"] = ssl.create_default_context()
        if self.sasl_mechanism:
            kwargs["sasl_mechanism"] = self.sasl_mechanism
            kwargs["sasl_plain_username"] = self.sasl_username
            kwargs["sasl_plain_password"] = (
                self.sasl_password.get_secret_value() if self.sasl_password else None
            )
        return kwargs


class SecuritySettings(BaseModel):
    pii_redaction_enabled: bool = True
    prompt_injection_block_threshold: float = Field(default=0.7, gt=0, le=1)
    rate_limit_per_minute: int = Field(default=30, ge=1)
    tool_actions_require_approval: bool = True


class TelemetrySettings(BaseModel):
    otlp_endpoint: str | None = None  # e.g. http://otel-collector:4318
    metrics_enabled: bool = True


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "enterprise-genai-assistant"
    environment: Environment = Environment.LOCAL
    debug: bool = False

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_json: bool = True

    api_v1_prefix: str = "/api/v1"
    cors_allow_origins: list[str] = Field(default_factory=list)

    readiness_timeout_s: float = Field(default=2.0, gt=0)

    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    embeddings: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)
    kafka: KafkaSettings = Field(default_factory=KafkaSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)

    @property
    def is_production_like(self) -> bool:
        return self.environment in {Environment.STAGING, Environment.PROD}

    @property
    def docs_enabled(self) -> bool:
        return self.environment is not Environment.PROD

    @model_validator(mode="after")
    def _enforce_environment_rules(self) -> Settings:
        if self.environment in {Environment.LOCAL, Environment.TEST}:
            return self
        problems: list[str] = []
        if not self.postgres.password.get_secret_value():
            problems.append("POSTGRES__PASSWORD must be set outside local/test")
        jwt_secret = self.auth.jwt_secret.get_secret_value()
        if jwt_secret == _DEV_JWT_SECRET or len(jwt_secret) < 32:
            problems.append(
                "AUTH__JWT_SECRET must be a unique value of 32+ chars outside local/test"
            )
        if self.is_production_like and self.debug:
            problems.append("DEBUG must be false in staging/prod")
        if self.is_production_like and "*" in self.cors_allow_origins:
            problems.append("wildcard CORS origin is not allowed in staging/prod")
        if problems:
            raise ValueError("; ".join(problems))
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton (cached so env is parsed once)."""
    return Settings()
