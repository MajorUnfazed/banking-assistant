"""Shared runtime state management for FX stale/outage simulation controls."""

import json
import os
import uuid
from pathlib import Path

from shared.config import settings


def env_bool(name: str, default: bool) -> bool:
    """Parse a boolean environment variable with fallback default."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_state_path(state_path: Path | None = None) -> Path:
    if state_path is not None:
        return state_path
    override = os.environ.get("FX_STATE_PATH")
    return settings.resolve_path(override or settings.fx_state_path)


def get_fx_runtime_flags(state_path: Path | None = None) -> tuple[bool, bool]:
    """Read (simulate_stale, simulate_outage).

    Runtime state file values explicitly override environment defaults when present,
    so toggling stale/outage back to False via the admin API works reliably even if
    an environment variable was previously set.
    """
    stale = env_bool("FX_SIMULATE_STALE", settings.fx_simulate_stale)
    outage = env_bool("FX_SIMULATE_OUTAGE", settings.fx_simulate_outage)
    target = _get_state_path(state_path)
    if target.exists():
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                if "simulate_stale" in payload:
                    stale = bool(payload["simulate_stale"])
                if "simulate_outage" in payload:
                    outage = bool(payload["simulate_outage"])
        except (OSError, json.JSONDecodeError):
            pass
    return stale, outage


def set_fx_runtime_flags(
    *,
    simulate_stale: bool,
    simulate_outage: bool,
    state_path: Path | None = None,
) -> tuple[bool, bool]:
    """Atomically persist FX stale/outage simulation flags to disk."""
    target = _get_state_path(state_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "simulate_stale": bool(simulate_stale),
        "simulate_outage": bool(simulate_outage),
    }
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp_path.replace(target)
    return bool(simulate_stale), bool(simulate_outage)
