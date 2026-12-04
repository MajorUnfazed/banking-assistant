"""Centralized validated configuration shared across backend, RAG, and MCP servers."""

import hashlib
import hmac
import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

from cryptography.fernet import Fernet
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
_GOOGLE_LLM_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
_DEFAULT_FALLBACK_MODEL = "gemma-4-31b-it"
_GOOGLE_FALLBACK_MODELS = (
    "gemini-3.1-flash-lite",
    _DEFAULT_FALLBACK_MODEL,
    "gemma-4-26b-a4b-it",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
)

_PLACEHOLDER_PREFIXES: tuple[str, ...] = (
    "replace-with",
    "changeme",
    "your-secret",
    "example-secret",
)


def _is_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _service_role() -> str:
    return os.environ.get("HORIZON_SERVICE_ROLE", "api").strip().lower() or "api"


class Settings(BaseSettings):
    """Application settings loaded from `.env` and environment variables."""

    def __init__(self, **values: Any) -> None:
        if "_env_file" not in values and os.environ.get("HORIZON_SETTINGS_NO_ENV_FILE") == "1":
            values["_env_file"] = None
        super().__init__(**values)

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_path: str = "data/banking_sandbox.db"
    chroma_path: str = "data/chroma_db"
    corpus_dir: str = "data/corpus"
    audit_log_path: str = "logs/audit.jsonl"
    mcp_audit_log_path: str = "logs/mcp_audit.jsonl"
    mcp_stderr_dir: str = "logs"
    fx_state_path: str = "data/fx_runtime_state.json"
    embedding_model: str = "all-MiniLM-L6-v2"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    rag_reranker_enabled: bool = True
    rag_reranker_min_logit: float = -3.5
    rag_reference_date: str = "today"

    jwt_secret: str = ""
    mcp_jwt_secret: str | None = None
    card_encryption_key: str = ""
    admin_api_key: str | None = None
    jwt_expire_minutes: int = Field(default=60, ge=1, le=1440)
    mcp_jwt_expire_minutes: int = Field(default=2, ge=1, le=15)

    llm_base_url: str = _GOOGLE_LLM_BASE_URL
    llm_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_reasoning_effort: str | None = "medium"
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0)

    llm_fallback_base_url: str = _GOOGLE_LLM_BASE_URL
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = _DEFAULT_FALLBACK_MODEL

    fx_live_api_enabled: bool = True
    fx_api_url: str = "https://api.frankfurter.dev/v1/latest"
    fx_api_timeout_seconds: float = Field(default=3.0, gt=0.0)
    fx_cache_ttl_seconds: int = Field(default=300, ge=0)
    fx_simulate_stale: bool = False
    fx_simulate_outage: bool = False

    mcp_call_timeout_seconds: float = Field(default=15.0, gt=0.0)

    rag_active_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    rag_dense_floor: float = Field(default=0.36, ge=0.0, le=1.0)
    rag_chunk_floor: float = Field(default=0.35, ge=0.0, le=1.0)
    rag_inactive_threshold: float = Field(default=0.44, ge=0.0, le=1.0)

    pii_policy: Literal["warn", "redact", "block"] = "redact"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def llm_fallback_models(self) -> tuple[str, ...]:
        """Resolve the Google chain while honoring explicit legacy overrides."""
        if not self.llm_fallback_model:
            return ()
        if (
            self.llm_fallback_model != _DEFAULT_FALLBACK_MODEL
            or self.llm_fallback_base_url.rstrip("/") != _GOOGLE_LLM_BASE_URL.rstrip("/")
        ):
            return (self.llm_fallback_model,)
        return _GOOGLE_FALLBACK_MODELS

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        """Reject empty, placeholder, or short (<32 char) JWT signing keys unless scoped MCP role."""
        cleaned = value.strip()
        if not cleaned and _service_role() in {"fx_mcp", "account_mcp"}:
            return ""
        if len(cleaned) < 32 or _is_placeholder(cleaned):
            raise ValueError(
                "JWT_SECRET must be at least 32 characters and not a placeholder value. "
                "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
            )
        return cleaned

    @field_validator("mcp_jwt_secret")
    @classmethod
    def validate_mcp_jwt_secret(cls, value: str | None) -> str | None:
        """Allow empty/unset MCP_JWT_SECRET (derived via HMAC), else enforce >=32 chars."""
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        if len(cleaned) < 32 or _is_placeholder(cleaned):
            raise ValueError("MCP_JWT_SECRET must be at least 32 characters and not a placeholder value.")
        return cleaned

    @field_validator("admin_api_key")
    @classmethod
    def validate_admin_api_key(cls, value: str | None) -> str | None:
        """Allow unset ADMIN_API_KEY (admin endpoints fail closed), else enforce >=16 non-placeholder chars."""
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        if len(cleaned) < 16 or _is_placeholder(cleaned):
            raise ValueError("ADMIN_API_KEY must be at least 16 characters and not a placeholder value.")
        return cleaned

    @field_validator("rag_reference_date")
    @classmethod
    def validate_rag_reference_date(cls, value: str) -> str:
        """Accept 'today' or a valid YYYY-MM-DD ISO date string for deterministic temporal evaluation."""
        cleaned = value.strip()
        if cleaned.lower() == "today":
            return "today"
        try:
            date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("RAG_REFERENCE_DATE must be 'today' or an ISO YYYY-MM-DD date.") from exc
        return cleaned

    @field_validator("card_encryption_key")
    @classmethod
    def validate_card_encryption_key(cls, value: str) -> str:
        """Reject placeholder keys and validate Fernet key syntax unless FX MCP role."""
        cleaned = value.strip()
        if not cleaned and _service_role() == "fx_mcp":
            return ""
        if not cleaned or _is_placeholder(cleaned):
            raise ValueError(
                "CARD_ENCRYPTION_KEY must be a valid Fernet key, not a placeholder. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )
        try:
            Fernet(cleaned.encode("utf-8"))
        except Exception as exc:
            raise ValueError("CARD_ENCRYPTION_KEY is not a valid URL-safe base64 Fernet key.") from exc
        return cleaned

    @model_validator(mode="after")
    def validate_distinct_jwt_secrets(self) -> "Settings":
        """Enforce role-scoped required secrets and JWT domain separation."""
        role = _service_role()
        if role == "account_mcp":
            if not self.card_encryption_key:
                raise ValueError("CARD_ENCRYPTION_KEY is required for Account MCP role.")
            if not self.mcp_jwt_secret and not self.jwt_secret:
                raise ValueError("MCP_JWT_SECRET (or JWT_SECRET) is required for Account MCP role.")
        elif role != "fx_mcp":
            if not self.jwt_secret:
                raise ValueError("JWT_SECRET must be configured for backend API service.")
            if not self.card_encryption_key:
                raise ValueError("CARD_ENCRYPTION_KEY must be configured for backend API service.")

        if self.mcp_jwt_secret and self.jwt_secret and self.mcp_jwt_secret == self.jwt_secret:
            raise ValueError("MCP_JWT_SECRET must be distinct from JWT_SECRET when explicitly configured.")
        return self

    def get_mcp_jwt_secret(self) -> str:
        """Return dedicated MCP signing secret, or domain-separated HMAC key derived from jwt_secret."""
        if self.mcp_jwt_secret:
            return self.mcp_jwt_secret
        if not self.jwt_secret:
            raise ValueError("MCP_JWT_SECRET or JWT_SECRET is required to verify/sign MCP tokens.")
        return hmac.new(
            self.jwt_secret.encode("utf-8"),
            b"horizon-account-mcp-jwt-signing-key-v1",
            hashlib.sha256,
        ).hexdigest()

    def get_fernet_key(self) -> str:
        """Return the configured Fernet encryption key."""
        return self.card_encryption_key

    def resolve_path(self, raw_path: str) -> Path:
        """Resolve a relative path against PROJECT_ROOT or return an absolute Path as-is."""
        path = Path(raw_path)
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    def get_database_path(self) -> Path:
        """Return effective SQLite database path honoring dynamic DATABASE_PATH env overrides."""
        override = os.environ.get("DATABASE_PATH")
        return self.resolve_path(override or self.database_path)

    def get_chroma_path(self) -> Path:
        """Return effective ChromaDB directory honoring dynamic CHROMA_PATH env overrides."""
        override = os.environ.get("CHROMA_PATH")
        return self.resolve_path(override or self.chroma_path)

    def get_mcp_stderr_path(self, server: Literal["fx", "account"]) -> Path:
        """Return per-server MCP stderr log path honoring dynamic MCP_STDERR_DIR env overrides."""
        override = os.environ.get("MCP_STDERR_DIR")
        base_dir = self.resolve_path(override or self.mcp_stderr_dir)
        return base_dir / f"mcp_{server}_stderr.log"

    def get_reference_date(self) -> date:
        """Return the effective current reference date for temporal RAG evaluation.

        Defaults to `'today'` so live deployments track wall-clock dates; set
        `RAG_REFERENCE_DATE=2026-12-02` for reproducible sandbox tests and evaluations.
        """
        raw = os.environ.get("RAG_REFERENCE_DATE", self.rag_reference_date).strip()
        if not raw or raw.lower() == "today":
            return date.today()
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(
                f"Invalid RAG_REFERENCE_DATE '{raw}': expected 'today' or an ISO YYYY-MM-DD date."
            ) from exc

    def get_cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a clean list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
