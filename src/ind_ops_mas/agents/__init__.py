"""Deterministic multi-agent orchestrator and role agents (Stage 2B: feat/multi-agent)."""

from __future__ import annotations

from ind_ops_mas.agents.coordinator import (
    CoordinatorAgent,
    CoordinatorPlan,
    IntentCategory,
    format_sop_citation,
)
from ind_ops_mas.agents.diagnostics import DiagnosticReport, DiagnosticsAgent
from ind_ops_mas.agents.llm_client import (
    HttpTransport,
    LlmClientError,
    LlmCompletionResult,
    LlmRequestError,
    LlmResponseParseError,
    LlmUnavailableError,
    LlmUsageStats,
    OpenAICompatibleLlmClient,
)
from ind_ops_mas.agents.operations import OperationsAgent, OperationsReport
from ind_ops_mas.agents.orchestrator import (
    MultiAgentOrchestrator,
    agent_run_to_detail_response,
    load_agent_run_detail,
)
from ind_ops_mas.agents.tool_protocol import (
    DEFAULT_SOP_ENTRIES,
    TOOL_TO_SERVER,
    DbBackedToolAdapter,
    ToolGatewayProtocol,
    invoke_gateway_tool,
)

__all__ = [
    "DEFAULT_SOP_ENTRIES",
    "TOOL_TO_SERVER",
    "CoordinatorAgent",
    "CoordinatorPlan",
    "DbBackedToolAdapter",
    "DiagnosticReport",
    "DiagnosticsAgent",
    "HttpTransport",
    "IntentCategory",
    "LlmClientError",
    "LlmCompletionResult",
    "LlmRequestError",
    "LlmResponseParseError",
    "LlmUnavailableError",
    "LlmUsageStats",
    "MultiAgentOrchestrator",
    "OpenAICompatibleLlmClient",
    "OperationsAgent",
    "OperationsReport",
    "ToolGatewayProtocol",
    "agent_run_to_detail_response",
    "format_sop_citation",
    "invoke_gateway_tool",
    "load_agent_run_detail",
]
