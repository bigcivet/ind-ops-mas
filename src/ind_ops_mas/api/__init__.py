"""FastAPI REST endpoints for monitoring, multi-agent runs, approvals, and MCP status."""

from __future__ import annotations

from typing import Any

from ind_ops_mas.api.app import create_app, get_default_app
from ind_ops_mas.api.runtime import (
    ApiRuntime,
    ApiServiceError,
    ExternalMcpManagerAdapter,
    LocalFallbackOrchestrator,
    LocalMcpManager,
    McpManagerProtocol,
)


def __getattr__(name: str) -> Any:
    if name == "app":
        return get_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ApiRuntime",
    "ApiServiceError",
    "ExternalMcpManagerAdapter",
    "LocalFallbackOrchestrator",
    "LocalMcpManager",
    "McpManagerProtocol",
    "create_app",
    "get_default_app",
]
