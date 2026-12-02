"""Isolated pytest fixtures ensuring tests NEVER mutate live workspace DB, logs, or FX state."""

import os
from pathlib import Path

import pytest

from data.seed_db import seed
from rag.ingest import ingest_corpus, needs_reingest
from rag.retriever import BankingRAGRetriever
from shared.config import settings
from shared.security import clear_revoked_tokens_cache


@pytest.fixture(scope="session", autouse=True)
def isolated_sandbox_env(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Redirect SQLite DB, audit logs, MCP logs, and FX state to session-scoped temp storage."""
    tmp_dir: Path = tmp_path_factory.mktemp("banking_test_sandbox")
    test_db = tmp_dir / "test_banking_sandbox.db"
    test_audit = tmp_dir / "test_audit.jsonl"
    test_mcp_audit = tmp_dir / "test_mcp_audit.jsonl"
    test_fx_state = tmp_dir / "test_fx_runtime_state.json"

    orig_db = settings.database_path
    orig_audit = settings.audit_log_path
    orig_mcp_audit = settings.mcp_audit_log_path
    orig_fx_state = settings.fx_state_path
    orig_fx_live = settings.fx_live_api_enabled

    # Point settings and child-process env vars to isolated temp files; disable external FX HTTP by default
    settings.database_path = str(test_db)
    settings.audit_log_path = str(test_audit)
    settings.mcp_audit_log_path = str(test_mcp_audit)
    settings.fx_state_path = str(test_fx_state)
    settings.fx_live_api_enabled = False

    os.environ["DATABASE_PATH"] = str(test_db)
    os.environ["AUDIT_LOG_PATH"] = str(test_audit)
    os.environ["MCP_AUDIT_LOG_PATH"] = str(test_mcp_audit)
    os.environ["FX_STATE_PATH"] = str(test_fx_state)
    os.environ["FX_LIVE_API_ENABLED"] = "false"

    seed(db_path=test_db)
    retriever = BankingRAGRetriever()
    if retriever.chunk_count() == 0 or needs_reingest():
        ingest_corpus(reset=True)

    yield

    settings.database_path = orig_db
    settings.audit_log_path = orig_audit
    settings.mcp_audit_log_path = orig_mcp_audit
    settings.fx_state_path = orig_fx_state
    settings.fx_live_api_enabled = orig_fx_live
    for key in ("DATABASE_PATH", "AUDIT_LOG_PATH", "MCP_AUDIT_LOG_PATH", "FX_STATE_PATH", "FX_LIVE_API_ENABLED"):
        os.environ.pop(key, None)


@pytest.fixture(autouse=True)
def reset_fx_runtime_state_and_revocations() -> None:
    """Keep FX simulation flags and in-memory token revocations isolated between tests."""
    state_path = settings.resolve_path(settings.fx_state_path)
    if state_path.exists():
        state_path.unlink()
    os.environ.pop("FX_SIMULATE_STALE", None)
    os.environ.pop("FX_SIMULATE_OUTAGE", None)
    os.environ["FX_LIVE_API_ENABLED"] = "false"
    clear_revoked_tokens_cache()
    yield
    if state_path.exists():
        state_path.unlink()
    os.environ.pop("FX_SIMULATE_STALE", None)
    os.environ.pop("FX_SIMULATE_OUTAGE", None)
    os.environ["FX_LIVE_API_ENABLED"] = "false"
    clear_revoked_tokens_cache()
