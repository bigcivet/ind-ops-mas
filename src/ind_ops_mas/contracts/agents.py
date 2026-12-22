"""Multi-agent collaboration state machine contracts and MAX_AGENT_STEPS guardrail."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ind_ops_mas.contracts.common import DEVICE_ID_PATTERN, LINE_ID_PATTERN, utc_now
from ind_ops_mas.contracts.mcp_tools import McpServerName, PendingApprovalResult, SopDocChunk

MAX_AGENT_STEPS: Final[int] = 6


class MaxStepsExceededError(ValueError):
    """Raised when a multi-agent state machine attempts to exceed MAX_AGENT_STEPS."""


class AgentRole(str, Enum):
    """Three deterministic roles in the industrial O&M multi-agent system."""

    COORDINATOR = "coordinator"
    DIAGNOSTICS = "diagnostics"
    OPERATIONS = "operations"


class RunMode(str, Enum):
    """Execution mode for collaboration and evaluation ablations."""

    MULTI_AGENT = "multi_agent"
    SINGLE_AGENT = "single_agent"
    OFFLINE_RULE = "offline_rule"


class ToolInvocationRecord(BaseModel):
    """Audit record for a single MCP tool call within a collaboration step."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    trace_id: str = Field(min_length=3, max_length=64)
    server_name: McpServerName
    tool_name: str = Field(min_length=1, max_length=64)
    caller_agent: AgentRole
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    error_message: str | None = None
    latency_ms: float = Field(ge=0.0)
    ts: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_ok_error_consistency(self) -> ToolInvocationRecord:
        if self.ok and self.error_message is not None:
            raise ValueError("error_message must be None when ok is True.")
        if not self.ok and (self.error_message is None or not self.error_message.strip()):
            raise ValueError("error_message must be a non-empty string when ok is False.")
        return self


class AgentStepTrace(BaseModel):
    """Single step trace emitted by a role agent during orchestration."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    step_index: int = Field(ge=1, le=MAX_AGENT_STEPS)
    agent: AgentRole
    action: str = Field(min_length=1, max_length=200)
    thought_summary: str = Field(min_length=1, max_length=1000)
    tool_calls: list[ToolInvocationRecord] = Field(default_factory=list)
    next_agent: AgentRole | None = None
    latency_ms: float = Field(default=0.0, ge=0.0)


class CollaborationRequest(BaseModel):
    """Incoming request to run multi-agent collaborative O&M reasoning."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    mode: RunMode = RunMode.MULTI_AGENT
    max_steps: int = Field(
        default=MAX_AGENT_STEPS,
        ge=1,
        le=MAX_AGENT_STEPS,
        description="Maximum reasoning steps allowed; strictly capped at MAX_AGENT_STEPS (6).",
    )
    allow_offline_fallback: bool = True


class CollaborationState(BaseModel):
    """Mutable state carried through the deterministic multi-agent state machine.

    ``steps`` and ``tool_invocations`` are stored as immutable tuples so callers cannot
    silently bypass ``max_steps`` via in-place ``list.append(...)``.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)

    run_id: str = Field(min_length=3, max_length=64)
    query: str = Field(min_length=1, max_length=2000)
    mode: RunMode = RunMode.MULTI_AGENT
    current_agent: AgentRole = AgentRole.COORDINATOR
    step_count: int = Field(default=0, ge=0, le=MAX_AGENT_STEPS)
    max_steps: int = Field(default=MAX_AGENT_STEPS, ge=1, le=MAX_AGENT_STEPS)
    offline_fallback: bool = False
    steps: tuple[AgentStepTrace, ...] = Field(default=())
    tool_invocations: tuple[ToolInvocationRecord, ...] = Field(default=())
    citations: list[SopDocChunk] = Field(default_factory=list)
    pending_approvals: list[PendingApprovalResult] = Field(default_factory=list)
    finished: bool = False
    final_answer: str | None = None

    @model_validator(mode="after")
    def _enforce_step_guardrails(self) -> CollaborationState:
        if self.max_steps > MAX_AGENT_STEPS:
            raise ValueError(f"max_steps ({self.max_steps}) cannot exceed {MAX_AGENT_STEPS}.")
        if self.step_count > self.max_steps:
            raise ValueError(
                f"step_count ({self.step_count}) cannot exceed max_steps ({self.max_steps})."
            )
        if len(self.steps) > self.max_steps:
            raise ValueError(
                f"Recorded steps ({len(self.steps)}) cannot exceed max_steps ({self.max_steps})."
            )
        return self

    def record_step(self, trace: AgentStepTrace) -> None:
        """Append a step trace while enforcing agent turn, sequence, and ``max_steps <= 6``."""
        if self.finished:
            raise MaxStepsExceededError("Cannot record a step after collaboration has finished.")
        if self.step_count + 1 > self.max_steps or len(self.steps) + 1 > self.max_steps:
            raise MaxStepsExceededError(
                f"Step limit exceeded: max_steps={self.max_steps} (hard limit {MAX_AGENT_STEPS})."
            )
        if trace.agent != self.current_agent:
            raise ValueError(
                f"Expected step from current_agent={self.current_agent.value!r}, "
                f"got {trace.agent.value!r}."
            )
        expected_index = self.step_count + 1
        if trace.step_index != expected_index:
            raise ValueError(
                f"Expected step_index={expected_index}, got step_index={trace.step_index}."
            )
        self.steps = (*self.steps, trace)
        self.tool_invocations = (*self.tool_invocations, *trace.tool_calls)
        self.step_count = expected_index
        if trace.next_agent is None:
            self.finished = True
        else:
            self.current_agent = trace.next_agent


class CollaborationResponse(BaseModel):
    """Final response returned after a multi-agent collaboration run completes."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: str = Field(min_length=3, max_length=64)
    query: str
    mode: RunMode
    step_count: int = Field(ge=0, le=MAX_AGENT_STEPS)
    max_steps: int = Field(default=MAX_AGENT_STEPS, ge=1, le=MAX_AGENT_STEPS)
    offline_fallback: bool
    final_answer: str = Field(min_length=1)
    route: list[AgentStepTrace] = Field(default_factory=list)
    citations: list[SopDocChunk] = Field(default_factory=list)
    pending_approvals: list[PendingApprovalResult] = Field(default_factory=list)
    total_latency_ms: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _enforce_response_step_guardrails(self) -> CollaborationResponse:
        if self.step_count > self.max_steps:
            raise ValueError(
                f"step_count ({self.step_count}) cannot exceed max_steps ({self.max_steps})."
            )
        if len(self.route) > self.max_steps:
            raise ValueError(
                f"route length ({len(self.route)}) cannot exceed max_steps ({self.max_steps})."
            )
        return self


__all__ = [
    "MAX_AGENT_STEPS",
    "AgentRole",
    "AgentStepTrace",
    "CollaborationRequest",
    "CollaborationResponse",
    "CollaborationState",
    "MaxStepsExceededError",
    "RunMode",
    "ToolInvocationRecord",
]
