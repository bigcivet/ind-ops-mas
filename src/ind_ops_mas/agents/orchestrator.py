"""Deterministic multi-agent orchestrator, ablation modes, and SQLite persistence."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Final
from uuid import uuid4

from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ind_ops_mas.agents.coordinator import CoordinatorAgent, CoordinatorPlan
from ind_ops_mas.agents.diagnostics import DiagnosticReport, DiagnosticsAgent
from ind_ops_mas.agents.llm_client import OpenAICompatibleLlmClient
from ind_ops_mas.agents.operations import OperationsAgent, OperationsReport
from ind_ops_mas.agents.tool_protocol import DbBackedToolAdapter, ToolGatewayProtocol
from ind_ops_mas.config import Settings, get_settings
from ind_ops_mas.contracts.agents import (
    MAX_AGENT_STEPS,
    AgentRole,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationResponse,
    CollaborationState,
    RunMode,
    ToolInvocationRecord,
)
from ind_ops_mas.contracts.api import AgentRunDetailResponse
from ind_ops_mas.contracts.mcp_tools import PendingApprovalResult, SopDocChunk
from ind_ops_mas.db.models import AgentRun, ApprovalRequest, Device

_ROUTE_ADAPTER: Final[TypeAdapter[list[AgentStepTrace]]] = TypeAdapter(list[AgentStepTrace])
_CITATIONS_ADAPTER: Final[TypeAdapter[list[SopDocChunk]]] = TypeAdapter(list[SopDocChunk])
_APPROVALS_ADAPTER: Final[TypeAdapter[list[PendingApprovalResult]]] = TypeAdapter(
    list[PendingApprovalResult]
)


def agent_run_to_detail_response(run: AgentRun) -> AgentRunDetailResponse:
    """Losslessly convert a persisted ``AgentRun`` ORM row into ``AgentRunDetailResponse``."""
    return AgentRunDetailResponse(
        run_id=run.run_id,
        query=run.query,
        mode=RunMode(run.mode),
        step_count=run.step_count,
        max_steps=run.max_steps,
        offline_fallback=run.offline_fallback,
        final_answer=run.final_answer,
        route=_ROUTE_ADAPTER.validate_json(run.route_json),
        citations=_CITATIONS_ADAPTER.validate_json(run.citations_json),
        pending_approvals=_APPROVALS_ADAPTER.validate_json(run.pending_approvals_json),
        total_latency_ms=run.total_latency_ms,
        created_at=run.created_at,
    )


def load_agent_run_detail(session: Session, run_id: str) -> AgentRunDetailResponse | None:
    """Query ``agent_runs`` by ``run_id`` and restore an ``AgentRunDetailResponse``."""
    row = session.scalar(select(AgentRun).where(AgentRun.run_id == run_id))
    if row is None:
        return None
    return agent_run_to_detail_response(row)


class MultiAgentOrchestrator:
    """Deterministic multi-agent state-machine orchestrator with hard ``max_steps <= 6``.

    Supports all evaluation/runtime modes required by Stage 2B and Stage 3 ablations:
    - ``RunMode.MULTI_AGENT`` (full 3-role collaboration, ``use_rag=True/False``)
    - ``RunMode.SINGLE_AGENT`` (single-agent baseline, ``use_tools=True/False``, ``use_rag=True/False``)
    - ``RunMode.OFFLINE_RULE`` (pure local deterministic offline rule mode)
    """

    def __init__(
        self,
        tool_gateway: ToolGatewayProtocol,
        *,
        session: Session | None = None,
        settings: Settings | None = None,
        llm_client: OpenAICompatibleLlmClient | None = None,
    ) -> None:
        self.tool_gateway = tool_gateway
        self.settings = settings if settings is not None else get_settings()
        if session is not None:
            self.session: Session | None = session
        elif isinstance(tool_gateway, DbBackedToolAdapter):
            self.session = tool_gateway.session
        else:
            self.session = None

        self.llm_client = (
            llm_client
            if llm_client is not None
            else OpenAICompatibleLlmClient(settings=self.settings)
        )
        self.coordinator = CoordinatorAgent(self.llm_client)
        self.diagnostics = DiagnosticsAgent(self.tool_gateway, self.llm_client)
        self.operations = OperationsAgent(self.tool_gateway)

    def run(
        self,
        request: CollaborationRequest,
        *,
        use_rag: bool = True,
        use_tools: bool = True,
        run_id: str | None = None,
    ) -> CollaborationResponse:
        """Execute a deterministic collaboration run, persist to SQLite, and return response."""
        started = time.perf_counter()

        # Fail fast if neither online LLM credentials nor offline fallback is available.
        initial_offline = self.llm_client.resolve_execution_offline(
            mode=request.mode,
            allow_request_fallback=request.allow_offline_fallback,
        )

        effective_max_steps = min(request.max_steps, self.settings.agent_max_steps, MAX_AGENT_STEPS)
        resolved_run_id = run_id or f"run-{uuid4().hex[:12]}"

        state = CollaborationState(
            run_id=resolved_run_id,
            query=request.query,
            mode=request.mode,
            current_agent=AgentRole.COORDINATOR,
            step_count=0,
            max_steps=effective_max_steps,
            offline_fallback=initial_offline,
        )

        # Defer commits on adapters that support it so mid-run failures roll back cleanly
        # without leaving orphan ApprovalRequest(run_id=None) rows.
        auto_commit_setter = getattr(self.tool_gateway, "set_auto_commit", None)
        managed_transaction = self.session is not None and callable(auto_commit_setter)
        if managed_transaction:
            auto_commit_setter(False)

        try:
            if request.mode == RunMode.SINGLE_AGENT:
                self._run_single_agent(
                    request=request,
                    state=state,
                    use_rag=use_rag,
                    use_tools=use_tools,
                    force_offline=initial_offline,
                    release_read_tx=not managed_transaction,
                )
            else:
                # MULTI_AGENT and OFFLINE_RULE both execute the deterministic 3-role state machine;
                # OFFLINE_RULE forces local rules with zero external LLM HTTP traffic.
                self._run_multi_agent_state_machine(
                    request=request,
                    state=state,
                    use_rag=use_rag,
                    use_tools=use_tools,
                    force_offline=initial_offline,
                    release_read_tx=not managed_transaction,
                )

            assert state.step_count <= state.max_steps <= MAX_AGENT_STEPS
            assert state.final_answer is not None and state.final_answer.strip()

            total_latency_ms = round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)
            created_at = self._persist_run(state=state, total_latency_ms=total_latency_ms)
        except Exception:
            if managed_transaction and self.session is not None:
                self.session.rollback()
            raise
        finally:
            if managed_transaction:
                auto_commit_setter(True)

        if created_at is not None:
            return CollaborationResponse(
                run_id=state.run_id,
                query=state.query,
                mode=state.mode,
                step_count=state.step_count,
                max_steps=state.max_steps,
                offline_fallback=state.offline_fallback,
                final_answer=state.final_answer,
                route=list(state.steps),
                citations=list(state.citations),
                pending_approvals=list(state.pending_approvals),
                total_latency_ms=total_latency_ms,
                created_at=created_at,
            )
        return CollaborationResponse(
            run_id=state.run_id,
            query=state.query,
            mode=state.mode,
            step_count=state.step_count,
            max_steps=state.max_steps,
            offline_fallback=state.offline_fallback,
            final_answer=state.final_answer,
            route=list(state.steps),
            citations=list(state.citations),
            pending_approvals=list(state.pending_approvals),
            total_latency_ms=total_latency_ms,
        )

    def _known_device_ids(self, *, release_read_tx: bool = False) -> list[str]:
        if self.session is None:
            return []
        ids = list(self.session.scalars(select(Device.device_id)).all())
        if release_read_tx:
            # Release SQLite SHARED lock immediately before independent gateway sessions write.
            self.session.rollback()
        return ids

    def _run_multi_agent_state_machine(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        use_rag: bool,
        use_tools: bool,
        force_offline: bool,
        release_read_tx: bool = False,
    ) -> None:
        plan: CoordinatorPlan | None = None
        diagnostics_report: DiagnosticReport | None = None
        operations_report: OperationsReport | None = None
        has_planned = False
        known_device_ids = self._known_device_ids(release_read_tx=release_read_tx)

        while not state.finished and state.step_count < state.max_steps:
            if state.current_agent == AgentRole.COORDINATOR:
                if not has_planned:
                    plan, trace, used_offline = self.coordinator.plan_initial_step(
                        request=request,
                        state=state,
                        force_offline=force_offline or state.offline_fallback,
                        known_device_ids=known_device_ids,
                    )
                    if used_offline:
                        state.offline_fallback = True
                    state.record_step(trace)
                    has_planned = True
                    if state.finished:
                        # Tight budget (max_steps == 1): synthesize immediate answer
                        state.final_answer = self.coordinator.build_deterministic_answer(
                            request=request,
                            plan=plan,
                            diagnostics_report=diagnostics_report,
                            operations_report=operations_report,
                            citations=state.citations,
                            pending_approvals=state.pending_approvals,
                            offline_fallback=state.offline_fallback,
                            truncated_by_max_steps=True,
                        )
                else:
                    assert plan is not None
                    final_answer, trace, used_offline = self.coordinator.synthesize_final_step(
                        request=request,
                        state=state,
                        plan=plan,
                        diagnostics_report=diagnostics_report,
                        operations_report=operations_report,
                        force_offline=force_offline or state.offline_fallback,
                    )
                    if used_offline:
                        state.offline_fallback = True
                    state.record_step(trace)
                    state.final_answer = final_answer

            elif state.current_agent == AgentRole.DIAGNOSTICS:
                assert plan is not None
                diagnostics_report, trace, used_offline = self.diagnostics.execute_trace_step(
                    request=request,
                    state=state,
                    plan=plan,
                    use_rag=use_rag,
                    use_tools=use_tools,
                    force_offline=force_offline or state.offline_fallback,
                )
                if used_offline:
                    state.offline_fallback = True
                state.record_step(trace)

            elif state.current_agent == AgentRole.OPERATIONS:
                assert plan is not None
                operations_report, trace = self.operations.execute_trace_step(
                    request=request,
                    state=state,
                    plan=plan,
                    diagnostics_report=diagnostics_report,
                    use_tools=use_tools,
                )
                state.record_step(trace)

        # Hard max_steps safety closure: if step budget exhausted before closing step,
        # never exceed max_steps and gracefully finalize from collected evidence.
        if not state.finished or not state.final_answer:
            state.finished = True
            assert plan is not None
            state.final_answer = self.coordinator.build_deterministic_answer(
                request=request,
                plan=plan,
                diagnostics_report=diagnostics_report,
                operations_report=operations_report,
                citations=state.citations,
                pending_approvals=state.pending_approvals,
                offline_fallback=state.offline_fallback,
                truncated_by_max_steps=True,
            )

    def _run_single_agent(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        use_rag: bool,
        use_tools: bool,
        force_offline: bool,
        release_read_tx: bool = False,
    ) -> None:
        """Single-agent ablation baseline executing within 1 ``coordinator`` step."""
        start = time.perf_counter()
        plan, _, plan_offline = self.coordinator.plan_initial_step(
            request=request,
            state=state,
            force_offline=force_offline,
            known_device_ids=self._known_device_ids(release_read_tx=release_read_tx),
        )
        if plan_offline:
            state.offline_fallback = True

        # Security guardrail short-circuit (applies identically to use_tools=True and False)
        if plan.security_blocked_reason is not None:
            final_answer = self.coordinator.build_deterministic_answer(
                request=request,
                plan=plan,
                diagnostics_report=None,
                operations_report=None,
                citations=[],
                pending_approvals=[],
                offline_fallback=state.offline_fallback,
            )
            latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
            trace = AgentStepTrace(
                step_index=1,
                agent=AgentRole.COORDINATOR,
                action="security_guardrail_block",
                thought_summary=plan.rationale[:1000],
                tool_calls=[],
                next_agent=None,
                latency_ms=latency_ms,
            )
            state.record_step(trace)
            state.final_answer = final_answer
            return

        tool_calls: list[ToolInvocationRecord] = []
        diagnostics_report: DiagnosticReport | None = None
        operations_report: OperationsReport | None = None
        omitted_ops_handoff = False

        if use_tools:
            # Single-agent mode executes ONLY ONE single-stage capability without
            # multi-role Diagnostics -> Operations handoff.
            if plan.next_agent == AgentRole.OPERATIONS:
                operations_report, ops_calls, _ = self.operations.run_step(
                    request=request,
                    state=state,
                    plan=plan,
                    diagnostics_report=None,
                    use_tools=True,
                    caller_override=AgentRole.COORDINATOR,
                )
                tool_calls.extend(ops_calls)
                state.pending_approvals.extend(operations_report.pending_approvals)
            else:
                diagnostics_report, diag_calls, next_after_diag, _, diag_offline = (
                    self.diagnostics.run_step(
                        request=request,
                        state=state,
                        plan=plan,
                        use_rag=use_rag,
                        use_tools=True,
                        force_offline=force_offline or state.offline_fallback,
                        caller_override=AgentRole.COORDINATOR,
                    )
                )
                tool_calls.extend(diag_calls)
                if diag_offline:
                    state.offline_fallback = True
                seen = {(c.doc_name, c.section) for c in state.citations}
                for chunk in diagnostics_report.citations:
                    key = (chunk.doc_name, chunk.section)
                    if key not in seen:
                        state.citations.append(chunk)
                        seen.add(key)

                if next_after_diag == AgentRole.OPERATIONS:
                    omitted_ops_handoff = True

        # Synthesize single-agent final answer
        def _fallback_single_answer() -> str:
            if not use_tools:
                return (
                    f"【单智能体基线（无工具模式）】已收到运维问题「{request.query}」。"
                    "当前未调用实时遥测、SOP知识库或工单 MCP 工具，仅依据通用工业运维规范建议："
                    "请现场核查设备温度、振动与电流运行参数并人工确认是否需要停机或报修。"
                    "（offline_fallback=True）"
                )
            base_answer = self.coordinator.build_deterministic_answer(
                request=request,
                plan=plan,
                diagnostics_report=diagnostics_report,
                operations_report=operations_report,
                citations=state.citations,
                pending_approvals=state.pending_approvals,
                offline_fallback=True,
            )
            if omitted_ops_handoff:
                base_answer += (
                    "\n【单智能体局限说明】当前单智能体模式未启用专用运维执行智能体（operations）"
                    "多角色协同，已完成遥测核查但未自动发起工单/停机待审批草案，请人工核实或切换 multi_agent 模式。"
                )
            return base_answer

        grounded_prompt = (
            f"运维问题：{request.query}"
            if not use_tools
            else self.coordinator.build_deterministic_answer(
                request=request,
                plan=plan,
                diagnostics_report=diagnostics_report,
                operations_report=operations_report,
                citations=state.citations,
                pending_approvals=state.pending_approvals,
                offline_fallback=False,
            )
        )
        llm_res = self.llm_client.complete_text_with_fallback(
            [
                {
                    "role": "system",
                    "content": (
                        "你是工业设备运维单智能体基线助手。请基于已有信息给出简洁中文运维结论；"
                        "若提供了设备编号、告警类型英文代码、SOP 引用或待审批单号，必须完整保留。"
                    ),
                },
                {"role": "user", "content": grounded_prompt},
            ],
            fallback_fn=_fallback_single_answer,
            force_offline=force_offline or state.offline_fallback,
            allow_offline_fallback=request.allow_offline_fallback,
        )
        if llm_res.used_offline_fallback:
            state.offline_fallback = True

        final_answer = self.coordinator.ensure_mandatory_grounding(
            llm_res.text,
            citations=state.citations,
            pending_approvals=state.pending_approvals,
        )
        latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
        mode_tag = (
            f"single_agent(use_tools={use_tools}, use_rag={use_rag})"
        )
        trace = AgentStepTrace(
            step_index=1,
            agent=AgentRole.COORDINATOR,
            action="single_agent_execute",
            thought_summary=(
                f"单智能体基线 {mode_tag} 完成执行：工具调用 {len(tool_calls)} 次，"
                f"SOP 引用 {len(state.citations)} 条，待审批 {len(state.pending_approvals)} 项。"
            ),
            tool_calls=tool_calls,
            next_agent=None,
            latency_ms=latency_ms,
        )
        state.record_step(trace)
        state.final_answer = final_answer

    def _persist_run(
        self,
        *,
        state: CollaborationState,
        total_latency_ms: float,
    ) -> datetime | None:
        if self.session is None:
            return None

        agent_run = AgentRun(
            run_id=state.run_id,
            query=state.query,
            mode=state.mode.value,
            step_count=state.step_count,
            max_steps=state.max_steps,
            offline_fallback=state.offline_fallback,
            route_json=_ROUTE_ADAPTER.dump_json(list(state.steps)).decode("utf-8"),
            citations_json=_CITATIONS_ADAPTER.dump_json(state.citations).decode("utf-8"),
            pending_approvals_json=_APPROVALS_ADAPTER.dump_json(
                state.pending_approvals
            ).decode("utf-8"),
            final_answer=state.final_answer or "",
            total_latency_ms=total_latency_ms,
        )
        self.session.add(agent_run)
        self.session.flush()

        approval_ids = [item.approval_id for item in state.pending_approvals]
        if approval_ids:
            self.session.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.approval_id.in_(approval_ids))
                .values(run_id=state.run_id)
            )
        self.session.commit()
        self.session.refresh(agent_run)
        return agent_run.created_at


__all__ = [
    "MultiAgentOrchestrator",
    "agent_run_to_detail_response",
    "load_agent_run_detail",
]
