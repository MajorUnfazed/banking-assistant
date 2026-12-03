"""Single-command local bootstrap for Horizon Sandbox Banking Assistant.

Usage:
    python run_local.py                  # Full stack (FastAPI backend + optional React UI)
    python run_local.py --backend-only   # Backend API + RAG + FastMCP 4 servers only (no Node/npm required)
"""

import argparse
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
    """Create `.env` from `.env.example` on fresh clones, auto-generating valid local cryptographic keys."""
    base = root_dir if root_dir is not None else ROOT
    env_file = base / ".env"
    example_file = base / ".env.example"
    if not env_file.exists() and example_file.exists():
        content = example_file.read_text(encoding="utf-8")
        jwt_hex = secrets.token_hex(32)
        mcp_jwt_hex = secrets.token_hex(32)
        admin_hex = secrets.token_hex(32)
        fernet_key = Fernet.generate_key().decode("utf-8")
        content = re.sub(r"^JWT_SECRET=.*$", f"JWT_SECRET={jwt_hex}", content, flags=re.MULTILINE)
        content = re.sub(r"^MCP_JWT_SECRET=.*$", f"MCP_JWT_SECRET={mcp_jwt_hex}", content, flags=re.MULTILINE)
        content = re.sub(r"^ADMIN_API_KEY=.*$", f"ADMIN_API_KEY={admin_hex}", content, flags=re.MULTILINE)
        content = re.sub(r"^CARD_ENCRYPTION_KEY=.*$", f"CARD_ENCRYPTION_KEY={fernet_key}", content, flags=re.MULTILINE)
        env_file.write_text(content, encoding="utf-8")
        print(
            "Created .env from .env.example with freshly generated local JWT_SECRET, "
            "MCP_JWT_SECRET, ADMIN_API_KEY, and Fernet CARD_ENCRYPTION_KEY. "
            "Add LLM_API_KEY to enable live LLM mode."
        )
    return env_file


def ensure_data_and_rag() -> None:
    """Ensure SQLite sandbox DB exists and Chroma index matches current corpus file hashes."""
    from shared.config import settings

    db_file = settings.get_database_path()
    if not db_file.exists():
        print("Seeding synthetic SQLite database...")
        subprocess.run([sys.executable, "-m", "data.seed_db"], cwd=ROOT, check=True)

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
