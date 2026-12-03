"""Single-command local bootstrap for Horizon Sandbox Banking Assistant.

Usage:
    python run_local.py                  # Full stack (FastAPI backend + optional React UI)
    python run_local.py --backend-only   # Backend API + RAG + FastMCP 4 servers only (no Node/npm required)
"""

import argparse
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parent
_ENV_PLACEHOLDER_PREFIXES: tuple[str, ...] = ("replace-with", "changeme", "your-secret", "example-secret")
_MINIMAL_ENV_TEMPLATE = "\n".join(
    [
        "DATABASE_PATH=data/banking_sandbox.db",
        "CHROMA_PATH=data/chroma_db",
        "CORPUS_DIR=data/corpus",
        "AUDIT_LOG_PATH=logs/audit.jsonl",
        "MCP_AUDIT_LOG_PATH=logs/mcp_audit.jsonl",
        "MCP_STDERR_DIR=logs",
        "FX_STATE_PATH=data/fx_runtime_state.json",
        "RAG_REFERENCE_DATE=2026-12-02",
        "JWT_SECRET=replace-with-random-hex-secret",
        "MCP_JWT_SECRET=",
        "CARD_ENCRYPTION_KEY=replace-with-fernet-key",
        "ADMIN_API_KEY=",
        "FX_LIVE_API_ENABLED=true",
        "",
    ]
)


def _is_secret_placeholder(value: str) -> bool:
    low = value.strip().lower().strip('"').strip("'")
    return any(low.startswith(pref) for pref in _ENV_PLACEHOLDER_PREFIXES)


def _generate_local_secrets(existing_jwt: str | None = None) -> dict[str, str]:
    jwt_hex = existing_jwt or secrets.token_hex(32)
    mcp_jwt_hex = secrets.token_hex(32)
    while mcp_jwt_hex == jwt_hex:
        mcp_jwt_hex = secrets.token_hex(32)
    return {
        "JWT_SECRET": jwt_hex,
        "MCP_JWT_SECRET": mcp_jwt_hex,
        "ADMIN_API_KEY": secrets.token_hex(32),
        "CARD_ENCRYPTION_KEY": Fernet.generate_key().decode("utf-8"),
    }


def wait_for_backend(
    backend_proc: subprocess.Popen[bytes],
    health_url: str = "http://127.0.0.1:8000/api/health",
    timeout_seconds: float = 90.0,
) -> bool:
    """Poll the FastAPI health endpoint until ready or subprocess exits."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if backend_proc.poll() is not None:
            return False
        try:
            with urlopen(health_url, timeout=2.0) as resp:
                if resp.status == 200:
                    return True
        except (URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def ensure_env(root_dir: Path | None = None) -> Path:
    """Create `.env` on fresh clones or replace placeholder secret values with freshly generated keys."""
    base = root_dir if root_dir is not None else ROOT
    env_file = base / ".env"
    example_file = base / ".env.example"

    if not env_file.exists():
        content = example_file.read_text(encoding="utf-8") if example_file.exists() else _MINIMAL_ENV_TEMPLATE
        gen = _generate_local_secrets()
        for key, val in gen.items():
            if re.search(rf"^{key}=.*$", content, flags=re.MULTILINE):
                content = re.sub(rf"^{key}=.*$", f"{key}={val}", content, flags=re.MULTILINE)
            else:
                content = content.rstrip() + f"\n{key}={val}\n"
        env_file.write_text(content, encoding="utf-8")
        if os.name != "nt":
            os.chmod(env_file, 0o600)
        source_label = ".env.example" if example_file.exists() else "minimal fallback template"
        print(
            f"Created .env from {source_label} with freshly generated local JWT_SECRET, "
            "MCP_JWT_SECRET, ADMIN_API_KEY, and Fernet CARD_ENCRYPTION_KEY. "
            "Add LLM_API_KEY to enable live LLM mode."
        )
        return env_file

    # Existing `.env`: repair placeholder or blank required cryptographic secrets in-place
    raw_lines = env_file.read_text(encoding="utf-8").splitlines(keepends=True)
    current_jwt: str | None = None
    for ln in raw_lines:
        if ln.startswith("JWT_SECRET="):
            candidate = ln.split("=", 1)[1].strip()
            if len(candidate) >= 32 and not _is_secret_placeholder(candidate):
                current_jwt = candidate
            break
    gen = _generate_local_secrets(existing_jwt=current_jwt)
    changed = False
    updated_lines: list[str] = []
    for ln in raw_lines:
        replaced_line = ln
        for key in ("JWT_SECRET", "MCP_JWT_SECRET", "ADMIN_API_KEY", "CARD_ENCRYPTION_KEY"):
            if ln.startswith(f"{key}="):
                val = ln.split("=", 1)[1].strip()
                needs_fill = _is_secret_placeholder(val) or (key in {"JWT_SECRET", "CARD_ENCRYPTION_KEY"} and not val)
                if needs_fill:
                    newline = "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else "")
                    replaced_line = f"{key}={gen[key]}{newline}"
                    changed = True
                break
        updated_lines.append(replaced_line)
    if changed:
        env_file.write_text("".join(updated_lines), encoding="utf-8")
        if os.name != "nt":
            os.chmod(env_file, 0o600)
        print("Replaced placeholder cryptographic secret(s) in existing .env.")
    return env_file


def ensure_data_and_rag() -> None:
    """Ensure SQLite sandbox DB is seeded/migrated and Chroma index matches current corpus hashes."""
    from backend.db import ensure_db_schema_migrated
    from shared.config import settings

    db_file = settings.get_database_path()
    if not db_file.exists():
        print("Seeding synthetic SQLite database...")
        subprocess.run([sys.executable, "-m", "data.seed_db"], cwd=ROOT, check=True)
    else:
        migrated = ensure_db_schema_migrated(db_file)
        if any(migrated.values()):
            print(f"Migrated SQLite schema & encryption in-place: {migrated}")

    # Check corpus hash drift via rag.ingest.needs_reingest()
    check_proc = subprocess.run(
        [sys.executable, "-c", "from rag.ingest import needs_reingest; raise SystemExit(1 if needs_reingest() else 0)"],
        cwd=ROOT,
        check=False,
    )
    if check_proc.returncode != 0:
        print("Ingesting banking policies & product docs into local Chroma...")
        subprocess.run([sys.executable, "-m", "rag.ingest"], cwd=ROOT, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap Horizon Sandbox Banking Assistant")
    parser.add_argument(
        "--backend-only",
        action="store_true",
        help="Start only the FastAPI backend (RAG + FastMCP 4 servers) without requiring Node.js/npm.",
    )
    args = parser.parse_args()

    ensure_env()
    ensure_data_and_rag()

    print("Starting FastAPI backend on http://127.0.0.1:8000 ...")
    backend_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=ROOT,
    )

    print("Waiting for FastAPI backend (SQLite + Chroma + FastMCP 4 servers) to become ready...")
    if not wait_for_backend(backend_proc):
        print("Backend failed to start cleanly on http://127.0.0.1:8000. Check logs above.")
        if backend_proc.poll() is None:
            backend_proc.terminate()
        sys.exit(1)

    processes: list[subprocess.Popen[bytes]] = [backend_proc]
    if args.backend_only:
        print("Backend ready at http://127.0.0.1:8000 (API docs: http://127.0.0.1:8000/docs).")
    else:
        frontend_dir = ROOT / "frontend"
        npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"
        if not (frontend_dir / "node_modules").exists():
            print("Installing frontend dependencies...")
            subprocess.run([npm_cmd, "install"], cwd=frontend_dir, check=True)
        print("Backend is ready! Starting Vite React frontend on http://127.0.0.1:5173 ...")
        frontend_proc = subprocess.Popen(
            [npm_cmd, "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173"],
            cwd=frontend_dir,
        )
        processes.append(frontend_proc)

    def _shutdown(*_args: object) -> None:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        while True:
            for proc in processes:
                code = proc.poll()
                if code is not None:
                    print(f"Subprocess exited with code {code}; shutting down remaining services.")
                    sys.exit(code)
            time.sleep(0.5)
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    main()
