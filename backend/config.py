"""Backwards-compatible re-export shim for shared configuration."""

from shared.config import PROJECT_ROOT, Settings, settings

__all__ = ["PROJECT_ROOT", "Settings", "settings"]
