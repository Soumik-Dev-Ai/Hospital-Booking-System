"""Unified settings shim — re-exports core.config.settings."""
from core.config import Settings, get_settings, settings

__all__ = ["Settings", "get_settings", "settings"]
