"""Structured, PII-masked JSONL audit logger for API and orchestration events."""

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shared.config import settings
from shared.security import (
    MaskingFilter,
    _is_safe_exempt_field_value,
    mask_cif_for_audit,
    mask_cifs_in_audit_text,
    mask_payload,
    mask_sensitive_text,
)

_audit_lock = threading.Lock()


def _get_file_audit_logger(target_path: Path) -> logging.Logger:
    logger_name = f"banking_audit.{target_path.resolve()}"
    audit_logger = logging.getLogger(logger_name)
    if not audit_logger.handlers:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(target_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler.addFilter(MaskingFilter())
        audit_logger.addHandler(handler)
        audit_logger.setLevel(logging.INFO)
        audit_logger.propagate = False
    return audit_logger


def log_audit_event(
    *,
    correlation_id: str,
    cif_number: str | None,
    event_type: str,
    tools_called: list[str],
    latency_ms: float,
    guardrail_flags: list[str],
    payload: dict[str, Any],
    audit_path: Path | None = None,
) -> dict[str, Any]:
    """Append one masked structured JSONL record to the audit trail."""
    override = os.environ.get("AUDIT_LOG_PATH")
    target_path = (
        audit_path
        if audit_path is not None
        else settings.resolve_path(override or settings.audit_log_path)
    )
    masked_payload = mask_payload(payload)
    safe_corr_id = (
        correlation_id
        if _is_safe_exempt_field_value("correlation_id", correlation_id)
        else mask_sensitive_text(correlation_id)
    )
    record: dict[str, Any] = {
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "correlation_id": safe_corr_id,
        "cif_number": mask_cif_for_audit(cif_number),
        "event_type": event_type,
        "tools_called": list(tools_called),
        "latency_ms": round(float(latency_ms), 2),
        "guardrail_flags": list(guardrail_flags),
        "payload": masked_payload,
    }
    serialized = mask_cifs_in_audit_text(mask_sensitive_text(json.dumps(record, ensure_ascii=False)))
    with _audit_lock:
        audit_logger = _get_file_audit_logger(target_path)
        audit_logger.info(serialized)
        for handler in audit_logger.handlers:
            handler.flush()
    return record
