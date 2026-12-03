"""FastAPI application for the Intelligent Conversational Banking Assistant."""

import asyncio
import hmac
import os
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.audit import log_audit_event
from backend.db import (
    authenticate_customer,
    get_chat_history,
    get_customer_accounts,
    get_customer_cards,
    get_customer_profile,
    list_chat_sessions,
    save_chat_message,
)
from backend.guardrails import screen_input, verify_output
from backend.mcp_client import MCPClientManager
from backend.orchestrator import BankingOrchestrator, _has_real_llm_key
from backend.schemas import (
    ChatHistoryResponse,
    ChatRequest,
    ChatResponse,
    FxModeRequest,
    FxModeResponse,
    HealthResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    MeResponse,
)
from rag.ingest import get_sentence_transformer
from rag.retriever import BankingRAGRetriever, get_cross_encoder
from shared.config import settings
from shared.fx_state import get_fx_runtime_flags, set_fx_runtime_flags
from shared.security import (
    RevocationPersistenceError,
    correlation_id_var,
    create_cif_token,
    get_logger,
    mask_sensitive_text,
    revoke_token,
    verify_cif_token,
)

logger = get_logger("banking_api")

_LOGIN_RATE_LIMIT_MAX_ATTEMPTS = 10
_LOGIN_RATE_LIMIT_IP_MAX_ATTEMPTS = 25
_LOGIN_RATE_LIMIT_WINDOW_SECONDS = 60.0
_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def create_app(
    *,
    force_deterministic: bool = False,
    retriever: BankingRAGRetriever | None = None,
    mcp_client: MCPClientManager | None = None,
) -> FastAPI:
    """Create and wire the Banking Assistant FastAPI app with RAG, FastMCP clients, and auth guards."""
    mcp_mgr = mcp_client or MCPClientManager()
    rag_retriever = retriever
    account_login_failures: dict[str, deque[float]] = defaultdict(deque)
    ip_login_failures: dict[str, deque[float]] = defaultdict(deque)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal rag_retriever
        if rag_retriever is None:
            rag_retriever = BankingRAGRetriever()
        orchestrator = BankingOrchestrator(
            retriever=rag_retriever,
            mcp_client=mcp_mgr,
            force_deterministic=force_deterministic,
        )
        app.state.retriever = rag_retriever
        app.state.mcp_client = mcp_mgr
        app.state.orchestrator = orchestrator
        await mcp_mgr.start()
        warmup_task: asyncio.Task[Any] | None = None
        if not force_deterministic:
            def _warmup_models() -> None:
                get_sentence_transformer()
                get_cross_encoder()

            warmup_task = asyncio.create_task(asyncio.to_thread(_warmup_models))
        logger.info("Banking Assistant FastAPI backend started (RAG chunks=%d)", rag_retriever.chunk_count())
        try:
            yield
        finally:
            if warmup_task is not None and not warmup_task.done():
                warmup_task.cancel()
            await orchestrator.aclose()
            await mcp_mgr.close()
            logger.info("Banking Assistant FastAPI backend shut down cleanly.")

    app = FastAPI(
        title="Horizon Sandbox Bank — Intelligent Conversational Banking Assistant",
        version="2.0.0",
        description="Hybrid Temporal RAG + FastMCP 4 stdio tool servers with server-side JWT isolation.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.get_cors_origins_list(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        cid = getattr(request.state, "correlation_id", f"corr-{uuid.uuid4().hex[:12]}")
        logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, exc)
        resp_headers: dict[str, str] = {"X-Correlation-ID": cid}
        origin = request.headers.get("origin", "")
        if origin and origin in settings.get_cors_origins_list():
            resp_headers["Access-Control-Allow-Origin"] = origin
            resp_headers["Access-Control-Allow-Credentials"] = "true"
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "An internal server error occurred. Please retry or contact support.",
                "correlation_id": cid,
            },
            headers=resp_headers,
        )

    @app.middleware("http")
    async def attach_correlation_id(request: Request, call_next: Any) -> Any:
        raw_cid = (request.headers.get("x-correlation-id") or "").strip()
        cid = raw_cid if _CORRELATION_ID_RE.match(raw_cid) else f"corr-{uuid.uuid4().hex[:12]}"
        token = correlation_id_var.set(cid)
        request.state.correlation_id = cid
        try:
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = cid
            return response
        finally:
            correlation_id_var.reset(token)

    _register_health_and_admin_routes(app)
    _register_auth_routes(app, account_login_failures, ip_login_failures)
    _register_chat_routes(app)
    return app


def require_auth(authorization: str | None = Header(default=None)) -> tuple[str, str]:
    """Verify session Bearer JWT and enforce cross-process revocation."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer token.",
        )
    token = authorization.split(" ", 1)[1].strip()
    try:
        cif = verify_cif_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session token has expired. Please sign in again.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked session token.",
        ) from exc
    return cif, token


def require_admin_auth(
    auth: tuple[str, str] = Depends(require_auth),
    x_admin_key: str | None = Header(default=None),
) -> tuple[str, str]:
    """Fail-closed admin guard: require valid Bearer JWT AND configured X-Admin-Key header."""
    configured_key = (os.environ.get("ADMIN_API_KEY") or settings.admin_api_key or "").strip()
    if not configured_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin FX simulation controls are disabled until ADMIN_API_KEY is configured.",
        )
    provided = (x_admin_key or "").strip()
    if not provided or not hmac.compare_digest(provided, configured_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges (valid X-Admin-Key) required for FX simulation controls.",
        )
    return auth


def _evict_stale_buckets(store: dict[str, deque[float]], now: float) -> None:
    if len(store) <= 512:
        return
    stale_keys = [
        k for k, dq in store.items() if not dq or (now - dq[-1]) > _LOGIN_RATE_LIMIT_WINDOW_SECONDS
    ]
    for k in stale_keys:
        store.pop(k, None)


def _check_login_rate_limit(
    account_login_failures: dict[str, deque[float]],
    ip_login_failures: dict[str, deque[float]],
    client_host: str,
    account_key: str,
) -> None:
    now = time.monotonic()
    _evict_stale_buckets(account_login_failures, now)
    _evict_stale_buckets(ip_login_failures, now)

    ip_attempts = ip_login_failures[client_host]
    while ip_attempts and (now - ip_attempts[0]) > _LOGIN_RATE_LIMIT_WINDOW_SECONDS:
        ip_attempts.popleft()
    if len(ip_attempts) >= _LOGIN_RATE_LIMIT_IP_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts from this network. Please wait 60 seconds and try again.",
        )

    attempts = account_login_failures[account_key]
    while attempts and (now - attempts[0]) > _LOGIN_RATE_LIMIT_WINDOW_SECONDS:
        attempts.popleft()
    if len(attempts) >= _LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait 60 seconds and try again.",
        )


def _register_health_and_admin_routes(app: FastAPI) -> None:
    """Register public health probe and fail-closed admin FX simulation endpoints."""

    @app.get("/api/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        db_path = settings.get_database_path()
        db_ready = db_path.exists()
        rag_inst: BankingRAGRetriever | None = getattr(app.state, "retriever", None)
        chunk_count = rag_inst.chunk_count() if rag_inst is not None else 0
        stale, outage = get_fx_runtime_flags()
        return HealthResponse(
            status="ok" if (db_ready and chunk_count > 0) else "degraded",
            database_ready=db_ready,
            rag_ready=chunk_count > 0,
            rag_chunk_count=chunk_count,
            fx_simulate_stale=stale,
            fx_simulate_outage=outage,
            llm_model=settings.llm_model,
            llm_fallback_model=settings.llm_fallback_model,
            llm_configured=_has_real_llm_key(),
        )

    @app.get("/api/admin/fx-mode", response_model=FxModeResponse)
    async def get_fx_mode(auth: tuple[str, str] = Depends(require_admin_auth)) -> FxModeResponse:
        _cif, _token = auth
        stale, outage = get_fx_runtime_flags()
        return FxModeResponse(simulate_stale=stale, simulate_outage=outage)

    @app.post("/api/admin/fx-mode", response_model=FxModeResponse)
    async def set_fx_mode(
        body: FxModeRequest,
        request: Request,
        auth: tuple[str, str] = Depends(require_admin_auth),
    ) -> FxModeResponse:
        cif, _token = auth
        cid = getattr(request.state, "correlation_id", f"corr-{uuid.uuid4().hex[:12]}")
        set_fx_runtime_flags(simulate_stale=body.simulate_stale, simulate_outage=body.simulate_outage)
        log_audit_event(
            correlation_id=cid,
            cif_number=cif,
            event_type="fx_simulation_mode_updated",
            tools_called=[],
            latency_ms=0.0,
            guardrail_flags=[],
            payload={"simulate_stale": body.simulate_stale, "simulate_outage": body.simulate_outage},
        )
        return FxModeResponse(
            simulate_stale=body.simulate_stale,
            simulate_outage=body.simulate_outage,
        )


def _register_auth_routes(
    app: FastAPI,
    account_login_failures: dict[str, deque[float]],
    ip_login_failures: dict[str, deque[float]],
) -> None:
    """Register login (PBKDF2 + rate-limited), profile, and token-revoking logout routes."""

    @app.post("/api/auth/login", response_model=LoginResponse)
    async def login(body: LoginRequest, request: Request) -> LoginResponse:
        started = time.perf_counter()
        cid = getattr(request.state, "correlation_id", f"corr-{uuid.uuid4().hex[:12]}")
        client_host = request.client.host if request.client else "local"
        account_key = (body.identifier or "").strip().lower()
        _check_login_rate_limit(account_login_failures, ip_login_failures, client_host, account_key)

        customer = await asyncio.to_thread(authenticate_customer, body.identifier or "", body.password)
        if customer is None:
            now_fail = time.monotonic()
            account_login_failures[account_key].append(now_fail)
            ip_login_failures[client_host].append(now_fail)
            raw_id = (body.identifier or "").strip()
            audit_cif = raw_id.upper() if re.fullmatch(r"CIF\d{5}", raw_id, re.IGNORECASE) else "ANONYMOUS"
            masked_id = mask_sensitive_text(raw_id) if raw_id else ""
            log_audit_event(
                correlation_id=cid,
                cif_number=audit_cif,
                event_type="auth_login_failed",
                tools_called=[],
                latency_ms=(time.perf_counter() - started) * 1000.0,
                guardrail_flags=["INVALID_CREDENTIALS"],
                payload={"identifier": masked_id, "client_host": client_host},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid CIF/email or password.",
            )

        account_login_failures.pop(account_key, None)
        account_login_failures.pop(customer["cif_number"].lower(), None)
        account_login_failures.pop(customer["email"].strip().lower(), None)
        cif = customer["cif_number"]
        token = create_cif_token(cif)
        accounts = get_customer_accounts(cif)
        cards = get_customer_cards(cif)
        log_audit_event(
            correlation_id=cid,
            cif_number=cif,
            event_type="auth_login_success",
            tools_called=[],
            latency_ms=(time.perf_counter() - started) * 1000.0,
            guardrail_flags=[],
            payload={"segment": customer["segment"], "account_count": len(accounts)},
        )
        return LoginResponse(
            access_token=token,
            customer=customer,
            accounts=accounts,
            cards=cards,
        )

    @app.get("/api/auth/me", response_model=MeResponse)
    async def get_me(auth: tuple[str, str] = Depends(require_auth)) -> MeResponse:
        cif, _token = auth
        customer = get_customer_profile(cif)
        if customer is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer profile not found.")
        return MeResponse(
            customer=customer,
            accounts=get_customer_accounts(cif),
            cards=get_customer_cards(cif),
        )

    @app.post("/api/auth/logout", response_model=LogoutResponse)
    async def logout(request: Request, auth: tuple[str, str] = Depends(require_auth)) -> LogoutResponse:
        cif, token = auth
        cid = getattr(request.state, "correlation_id", f"corr-{uuid.uuid4().hex[:12]}")
        try:
            revoke_token(token)
        except RevocationPersistenceError as exc:
            logger.error("Logout revocation persistence failed for %s: %s", cif, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to persist session revocation; please retry.",
            ) from exc
        log_audit_event(
            correlation_id=cid,
            cif_number=cif,
            event_type="auth_logout",
            tools_called=[],
            latency_ms=0.0,
            guardrail_flags=[],
            payload={"status": "revoked"},
        )
        return LogoutResponse()


def _compose_guardrail_notice(input_notice: str | None, all_flags: list[str]) -> str | None:
    notices: list[str] = []
    if input_notice:
        notices.append(input_notice)
    if "INDIRECT_INJECTION_NEUTRALIZED" in all_flags:
        notices.append("Untrusted instructions embedded in retrieved content were neutralized.")
    if "CROSS_CIF_OUTPUT_REDACTED" in all_flags:
        notices.append("Cross-customer identifier redacted by output safety filter.")
    if "HALLUCINATED_CITATION_STRIPPED" in all_flags:
        notices.append("Unverified citation tag stripped by programmatic citation checker.")
    if "UNVERIFIED_NUMERIC_CLAIM" in all_flags:
        notices.append("One or more numeric figures could not be matched verbatim against retrieved sources.")
    return " ".join(notices) if notices else None


def _register_chat_routes(app: FastAPI) -> None:
    """Register CIF-scoped chat history and guarded multi-turn conversational chat routes."""

    @app.get("/api/chat/history", response_model=ChatHistoryResponse)
    async def chat_history(
        session_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        auth: tuple[str, str] = Depends(require_auth),
    ) -> ChatHistoryResponse:
        cif, _token = auth
        sessions = list_chat_sessions(cif)
        messages = get_chat_history(cif_number=cif, session_id=session_id, limit=limit)
        return ChatHistoryResponse(
            cif_number=cif,
            session_id=session_id,
            sessions=sessions,
            messages=messages,
        )

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(
        body: ChatRequest,
        request: Request,
        auth: tuple[str, str] = Depends(require_auth),
    ) -> ChatResponse:
        started = time.perf_counter()
        cif, _token = auth
        cid = getattr(request.state, "correlation_id", f"corr-{uuid.uuid4().hex[:12]}")
        session_id = (body.session_id or "").strip() or f"sess-{uuid.uuid4().hex[:10]}"

        in_guard = screen_input(body.message)
        all_flags = list(in_guard.flags)

        if not in_guard.allowed:
            elapsed = (time.perf_counter() - started) * 1000.0
            answer = in_guard.block_response or "This request was blocked by security guardrails."
            save_chat_message(cif, session_id, "user", in_guard.sanitized_message)
            save_chat_message(
                cif,
                session_id,
                "assistant",
                answer,
                metadata={
                    "citations": [],
                    "tool_events": [],
                    "guardrail_notice": in_guard.user_notice,
                    "abstained": True,
                    "correlation_id": cid,
                    "latency_ms": round(elapsed, 2),
                },
            )
            log_audit_event(
                correlation_id=cid,
                cif_number=cif,
                event_type="chat_blocked_by_guardrail",
                tools_called=[],
                latency_ms=elapsed,
                guardrail_flags=all_flags,
                payload={"session_id": session_id, "message": in_guard.sanitized_message},
            )
            return ChatResponse(
                session_id=session_id,
                answer=answer,
                citations=[],
                tool_events=[],
                guardrail_notice=in_guard.user_notice,
                abstained=True,
                citation_verified=True,
                correlation_id=cid,
                latency_ms=round(elapsed, 2),
                llm_provider="guardrail",
            )

        prior_rows = get_chat_history(cif_number=cif, session_id=session_id, limit=12)
        history_turns = [{"role": row["role"], "content": row["content"]} for row in prior_rows]
        profile = get_customer_profile(cif) or {"segment": "Retail"}
        cards = get_customer_cards(cif)
        customer_context = {
            "segment": profile["segment"],
            "card_tiers": [
                f"{c['card_tier']} {c['card_type']}"
                for c in cards
                if str(c.get("status", "ACTIVE")).upper() == "ACTIVE"
            ],
        }

        orchestrator: BankingOrchestrator = app.state.orchestrator
        orch_res = await orchestrator.handle_turn(
            cif_number=cif,
            user_message=in_guard.sanitized_message,
            history=history_turns,
            correlation_id=cid,
            customer_context=customer_context,
        )
        all_flags.extend(orch_res.guardrail_flags)

        is_policy_turn = any(ev["server"] == "rag" for ev in orch_res.tool_events)
        out_guard = verify_output(
            orch_res.answer,
            authenticated_cif=cif,
            is_product_or_policy=is_policy_turn,
        )
        all_flags.extend(out_guard.flags)
        guardrail_notice = _compose_guardrail_notice(in_guard.user_notice, all_flags)
        elapsed = (time.perf_counter() - started) * 1000.0

        save_chat_message(cif, session_id, "user", in_guard.sanitized_message)
        save_chat_message(
            cif,
            session_id,
            "assistant",
            out_guard.text,
            metadata={
                "citations": orch_res.citations,
                "tool_events": orch_res.tool_events,
                "guardrail_notice": guardrail_notice,
                "abstained": orch_res.abstained,
                "citation_verified": orch_res.citation_verified,
                "correlation_id": cid,
                "latency_ms": round(elapsed, 2),
                "llm_provider": orch_res.llm_provider,
            },
        )
        log_audit_event(
            correlation_id=cid,
            cif_number=cif,
            event_type="chat_turn_completed",
            tools_called=[ev["tool_name"] for ev in orch_res.tool_events],
            latency_ms=elapsed,
            guardrail_flags=all_flags,
            payload={
                "session_id": session_id,
                "user_message": in_guard.sanitized_message,
                "abstained": orch_res.abstained,
                "citation_count": len(orch_res.citations),
                "citation_verified": orch_res.citation_verified,
                "llm_provider": orch_res.llm_provider,
            },
        )
        return ChatResponse(
            session_id=session_id,
            answer=out_guard.text,
            citations=orch_res.citations,
            tool_events=orch_res.tool_events,
            guardrail_notice=guardrail_notice,
            abstained=orch_res.abstained,
            citation_verified=orch_res.citation_verified,
            correlation_id=cid,
            latency_ms=round(elapsed, 2),
            llm_provider=orch_res.llm_provider,
        )


app = create_app()
