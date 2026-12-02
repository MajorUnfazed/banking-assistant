"""Pydantic API request and response contracts for the Banking Assistant FastAPI service."""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class LoginRequest(BaseModel):
    identifier: str | None = Field(default=None, max_length=254, description="CIF number (e.g. CIF10001) or email address")
    cif_number: str | None = Field(default=None, max_length=64, description="Alias for identifier when logging in by CIF")
    email: str | None = Field(default=None, max_length=254, description="Alias for identifier when logging in by email")
    password: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def ensure_identifier(self) -> "LoginRequest":
        resolved = (self.identifier or self.cif_number or self.email or "").strip()
        if not resolved:
            raise ValueError("One of identifier, cif_number, or email is required.")
        self.identifier = resolved
        return self


class CustomerProfile(BaseModel):
    cif_number: str
    full_name: str
    email: str
    masked_mobile: str
    segment: str


class AccountSummary(BaseModel):
    account_id: str
    masked_account_number: str
    account_type: str
    currency: str
    balance: str
    status: str


class CardSummary(BaseModel):
    card_id: str
    card_type: str
    card_tier: str = "CLASSIC"
    card_last4: str
    masked_card_number: str
    credit_limit: str | None = None
    status: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    customer: CustomerProfile
    accounts: list[AccountSummary]
    cards: list[CardSummary]


class MeResponse(BaseModel):
    customer: CustomerProfile
    accounts: list[AccountSummary]
    cards: list[CardSummary]


class LogoutResponse(BaseModel):
    status: Literal["logged_out"] = "logged_out"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=128)


class CitationItem(BaseModel):
    chunk_id: str | None = None
    document_id: str
    source: str
    version: str
    effective_date: str
    validity_status: str
    section: str
    page: int | None = None
    product_name: str
    product_category: str
    segment: str
    score: float
    rerank_score: float | None = None
    citation: str
    snippet: str


class ToolEventItem(BaseModel):
    tool_name: str
    server: Literal["rag", "fx", "account"]
    status: Literal["ok", "stale", "denied", "error"]
    latency_ms: float
    summary: str


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    citations: list[CitationItem]
    tool_events: list[ToolEventItem]
    guardrail_notice: str | None = None
    abstained: bool = False
    citation_verified: bool = True
    correlation_id: str
    latency_ms: float
    llm_provider: str


class ChatMessageRecord(BaseModel):
    id: int
    session_id: str
    role: Literal["user", "assistant"]
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ChatSessionSummary(BaseModel):
    session_id: str
    message_count: int
    started_at: str
    last_activity_at: str


class ChatHistoryResponse(BaseModel):
    cif_number: str
    session_id: str | None = None
    sessions: list[ChatSessionSummary]
    messages: list[ChatMessageRecord]


class FxModeRequest(BaseModel):
    simulate_stale: bool = False
    simulate_outage: bool = False


class FxModeResponse(BaseModel):
    simulate_stale: bool
    simulate_outage: bool
    source: str = "ECB / Frankfurter Live FX + Horizon Sandbox Fallback"


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database_ready: bool
    rag_ready: bool
    rag_chunk_count: int
    fx_simulate_stale: bool
    fx_simulate_outage: bool
    llm_model: str
    llm_fallback_model: str
    llm_configured: bool
