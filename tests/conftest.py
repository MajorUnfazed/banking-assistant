"""Isolated pytest fixtures ensuring clean-clone execution and zero live workspace mutations."""

import os
import secrets
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

# Inject ephemeral cryptographic secrets BEFORE importing shared.config so `pytest` passes
# on clean clones that do not have a `.env` file yet.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("RAG_REFERENCE_DATE", "2026-12-02")
if not (_PROJECT_ROOT / ".env").exists():
    os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))
    os.environ.setdefault("MCP_JWT_SECRET", secrets.token_hex(32))
    os.environ.setdefault("CARD_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
os.environ.setdefault("ADMIN_API_KEY", secrets.token_hex(32))

from data.seed_db import seed  # noqa: E402
from mcp_servers.fx_server import clear_fx_cache  # noqa: E402
from rag.ingest import ingest_corpus  # noqa: E402
from shared.config import settings  # noqa: E402
from shared.security import clear_revoked_tokens_cache  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def isolated_sandbox_env(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Redirect SQLite DB, ChromaDB, audit logs, MCP stderr, and FX state to session-scoped temp storage."""
    tmp_dir: Path = tmp_path_factory.mktemp("banking_test_sandbox")
    test_db = tmp_dir / "test_banking_sandbox.db"
    test_chroma = tmp_dir / "test_chroma_db"
    test_audit = tmp_dir / "test_audit.jsonl"
    test_mcp_audit = tmp_dir / "test_mcp_audit.jsonl"
    test_mcp_stderr = tmp_dir / "mcp_stderr"
    test_fx_state = tmp_dir / "test_fx_runtime_state.json"

    orig_db = settings.database_path
    orig_chroma = settings.chroma_path
    orig_audit = settings.audit_log_path
    orig_mcp_audit = settings.mcp_audit_log_path
    orig_mcp_stderr = settings.mcp_stderr_dir
    orig_fx_state = settings.fx_state_path
    orig_fx_live = settings.fx_live_api_enabled
    orig_admin_key = settings.admin_api_key

    test_admin_key = os.environ.get("ADMIN_API_KEY") or secrets.token_hex(32)

    settings.database_path = str(test_db)
    settings.chroma_path = str(test_chroma)
    settings.audit_log_path = str(test_audit)
    settings.mcp_audit_log_path = str(test_mcp_audit)
    settings.mcp_stderr_dir = str(test_mcp_stderr)
    settings.fx_state_path = str(test_fx_state)
    settings.fx_live_api_enabled = False
    settings.admin_api_key = test_admin_key

    os.environ["DATABASE_PATH"] = str(test_db)
    os.environ["CHROMA_PATH"] = str(test_chroma)
    os.environ["AUDIT_LOG_PATH"] = str(test_audit)
    os.environ["MCP_AUDIT_LOG_PATH"] = str(test_mcp_audit)
    os.environ["MCP_STDERR_DIR"] = str(test_mcp_stderr)
    os.environ["FX_STATE_PATH"] = str(test_fx_state)
    os.environ["FX_LIVE_API_ENABLED"] = "false"
    os.environ["ADMIN_API_KEY"] = test_admin_key

    seed(db_path=test_db)
    ingest_corpus(reset=True, chroma_path=test_chroma)

    yield

    settings.database_path = orig_db
    settings.chroma_path = orig_chroma
    settings.audit_log_path = orig_audit
    settings.mcp_audit_log_path = orig_mcp_audit
    settings.mcp_stderr_dir = orig_mcp_stderr
    settings.fx_state_path = orig_fx_state
    settings.fx_live_api_enabled = orig_fx_live
    settings.admin_api_key = orig_admin_key
    for key in (
        "DATABASE_PATH",
        "CHROMA_PATH",
        "AUDIT_LOG_PATH",
        "MCP_AUDIT_LOG_PATH",
        "MCP_STDERR_DIR",
        "FX_STATE_PATH",
        "FX_LIVE_API_ENABLED",
    ):
        os.environ.pop(key, None)


@pytest.fixture(autouse=True)
def reset_fx_runtime_state_and_revocations() -> None:
    """Keep FX simulation flags, FX caches, and in-memory token revocations isolated between tests."""
    state_path = settings.resolve_path(settings.fx_state_path)
    if state_path.exists():
        state_path.unlink()
    os.environ.pop("FX_SIMULATE_STALE", None)
    os.environ.pop("FX_SIMULATE_OUTAGE", None)
    os.environ["FX_LIVE_API_ENABLED"] = "false"
    clear_fx_cache()
    clear_revoked_tokens_cache()
    yield
    if state_path.exists():
        state_path.unlink()
    os.environ.pop("FX_SIMULATE_STALE", None)
    os.environ.pop("FX_SIMULATE_OUTAGE", None)
    os.environ["FX_LIVE_API_ENABLED"] = "false"
    clear_fx_cache()
    clear_revoked_tokens_cache()
