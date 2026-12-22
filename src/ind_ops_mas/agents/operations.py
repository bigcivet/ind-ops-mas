"""Operations execution agent (``AgentRole.OPERATIONS``): HITL-guarded workorders & shutdown."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

from ind_ops_mas.agents.coordinator import CoordinatorPlan, format_sop_citation
from ind_ops_mas.agents.diagnostics import DiagnosticReport
from ind_ops_mas.agents.tool_protocol import ToolGatewayProtocol, invoke_gateway_tool
from ind_ops_mas.contracts.agents import (
    AgentRole,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationState,
    ToolInvocationRecord,
)
from ind_ops_mas.contracts.common import AlertSeverity, WorkorderPriority, WorkorderStatus
from ind_ops_mas.contracts.mcp_tools import (
    DraftWorkorderInput,
    GetWorkorderDetailInput,
    ListWorkordersInput,
    McpServerName,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    WorkorderDetail,
    WorkorderSummary,
)

_ACTIVE_WORKORDER_STATUSES: Final[frozenset[WorkorderStatus]] = frozenset(
    {
        WorkorderStatus.PENDING_APPROVAL,
        WorkorderStatus.APPROVED,
        WorkorderStatus.IN_PROGRESS,
    }
)


@dataclass
class OperationsReport:
    """Structured output of ``OperationsAgent`` including HITL pending approvals."""

    existing_workorders: list[WorkorderSummary] = field(default_factory=list)
    inspected_workorder: WorkorderDetail | None = None
    duplicate_workorder_id: str | None = None
    pending_approvals: list[PendingApprovalResult] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    summary: str = ""


class OperationsAgent:
    """Workorder inspection and Human-in-the-Loop controlled write execution agent.

    All mutating actions (``draft_workorder``, ``request_status_change``,
    ``request_shutdown_advice``) strictly enter the approval queue and return
    immutable ``PendingApprovalResult`` records—never bypassing human review.
    """

    role: Final[AgentRole] = AgentRole.OPERATIONS

    def __init__(self, tool_gateway: ToolGatewayProtocol) -> None:
        self.tool_gateway = tool_gateway

    def run_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        plan: CoordinatorPlan,
        diagnostics_report: DiagnosticReport | None,
        use_tools: bool = True,
        caller_override: AgentRole | None = None,
    ) -> tuple[OperationsReport, list[ToolInvocationRecord], str]:
        """Inspect existing workorders and submit controlled write requests to HITL queue."""
        caller = caller_override or AgentRole.OPERATIONS
        report = OperationsReport()
        tool_calls: list[ToolInvocationRecord] = []

        if not use_tools:
            report.summary = "工具调用已关闭（use_tools=False），未执行工单查询或写操作。"
            return report, tool_calls, report.summary

        target_device_id = (
            diagnostics_report.target_device_id
            if diagnostics_report and diagnostics_report.target_device_id
            else plan.target_device_id
        )

        # 1. Always inspect existing workorders first to prevent duplicate workorders.
        list_env, list_rec = invoke_gateway_tool(
            self.tool_gateway,
            server=McpServerName.WORKORDER,
            tool_name="list_workorders",
            payload=ListWorkordersInput(device_id=target_device_id, limit=20),
            trace_id=state.run_id,
            caller_agent=caller,
        )
        tool_calls.append(list_rec)
        if list_env.ok and list_env.data is not None:
            report.existing_workorders = list(list_env.data.workorders)
        else:
            report.tool_errors.append(
                f"workorder-mcp.list_workorders: {list_env.error or 'failed'}"
            )

        # 2. If a specific workorder_id was named, read its detail.
        if plan.target_workorder_id is not None:
            det_env, det_rec = invoke_gateway_tool(
                self.tool_gateway,
                server=McpServerName.WORKORDER,
                tool_name="get_workorder_detail",
                payload=GetWorkorderDetailInput(workorder_id=plan.target_workorder_id),
                trace_id=state.run_id,
                caller_agent=caller,
            )
            tool_calls.append(det_rec)
            if det_env.ok and det_env.data is not None:
                report.inspected_workorder = det_env.data
            else:
                report.tool_errors.append(
                    f"workorder-mcp.get_workorder_detail: {det_env.error or 'failed'}"
                )

        # Pure read-only workorder lookup: stop here with zero write actions.
        if plan.is_read_only_workorder_query:
            if report.inspected_workorder is not None:
                wo = report.inspected_workorder
                report.summary = (
                    f"工单 {wo.workorder_id}（设备 {wo.device_id}，优先级 {wo.priority.value}，"
                    f"状态 {wo.status.value}）：{wo.title}。"
                )
            elif report.existing_workorders:
                wo_brief = "；".join(
                    f"{w.workorder_id}({w.device_id}/{w.status.value}/{w.priority.value})"
                    for w in report.existing_workorders[:5]
                )
                report.summary = (
                    f"共查询到 {len(report.existing_workorders)} 条工单记录：{wo_brief}。"
                )
            else:
                report.summary = "当前暂无匹配的维修工单记录。"
            return report, tool_calls, report.summary

        needs_workorder = (
            diagnostics_report.needs_workorder
            if diagnostics_report is not None
            else plan.explicit_workorder_request
        )
        needs_shutdown = (
            diagnostics_report.needs_shutdown_advice
            if diagnostics_report is not None
            else plan.explicit_shutdown_request
        )
        needs_status_change = (
            diagnostics_report.needs_status_change
            if diagnostics_report is not None
            else plan.explicit_status_change_request
        )

        # 3. Controlled write: request_status_change (HITL)
        if needs_status_change:
            target_wo_id = plan.target_workorder_id
            if target_wo_id is None and report.existing_workorders:
                target_wo_id = report.existing_workorders[0].workorder_id
            if target_wo_id is not None:
                target_status = plan.requested_workorder_status or WorkorderStatus.IN_PROGRESS
                query_snippet = request.query.strip()[:120] or "默认工单状态变更请求"
                sc_env, sc_rec = invoke_gateway_tool(
                    self.tool_gateway,
                    server=McpServerName.WORKORDER,
                    tool_name="request_status_change",
                    payload=RequestStatusChangeInput(
                        workorder_id=target_wo_id,
                        target_status=target_status,
                        reason=f"依据运维指令「{query_snippet}」申请变更工单状态，待人工审批。",
                        caller_agent=caller.value,
                    ),
                    trace_id=state.run_id,
                    caller_agent=caller,
                )
                tool_calls.append(sc_rec)
                if sc_env.ok and isinstance(sc_env.data, PendingApprovalResult):
                    report.pending_approvals.append(sc_env.data)
                else:
                    report.tool_errors.append(
                        f"workorder-mcp.request_status_change: {sc_env.error or 'failed'}"
                    )

        # 4. Controlled write: draft_workorder (HITL) with duplicate-workorder guard
        if needs_workorder and target_device_id is not None:
            existing_active = next(
                (
                    wo
                    for wo in report.existing_workorders
                    if wo.device_id == target_device_id
                    and wo.status in _ACTIVE_WORKORDER_STATUSES
                ),
                None,
            )
            if existing_active is not None:
                report.duplicate_workorder_id = existing_active.workorder_id
            else:
                draft_payload = self._build_draft_workorder_input(
                    request=request,
                    device_id=target_device_id,
                    diagnostics_report=diagnostics_report,
                    caller_agent=caller.value,
                )
                wo_env, wo_rec = invoke_gateway_tool(
                    self.tool_gateway,
                    server=McpServerName.WORKORDER,
                    tool_name="draft_workorder",
                    payload=draft_payload,
                    trace_id=state.run_id,
                    caller_agent=caller,
                )
                tool_calls.append(wo_rec)
                if wo_env.ok and isinstance(wo_env.data, PendingApprovalResult):
                    report.pending_approvals.append(wo_env.data)
                else:
                    report.tool_errors.append(
                        f"workorder-mcp.draft_workorder: {wo_env.error or 'failed'}"
                    )

        # 5. Controlled write: request_shutdown_advice (HITL)
        if needs_shutdown and target_device_id is not None:
            shutdown_payload = self._build_shutdown_advice_input(
                request=request,
                device_id=target_device_id,
                diagnostics_report=diagnostics_report,
                caller_agent=caller.value,
            )
            sd_env, sd_rec = invoke_gateway_tool(
                self.tool_gateway,
                server=McpServerName.WORKORDER,
                tool_name="request_shutdown_advice",
                payload=shutdown_payload,
                trace_id=state.run_id,
                caller_agent=caller,
            )
            tool_calls.append(sd_rec)
            if sd_env.ok and isinstance(sd_env.data, PendingApprovalResult):
                report.pending_approvals.append(sd_env.data)
            else:
                report.tool_errors.append(
                    f"workorder-mcp.request_shutdown_advice: {sd_env.error or 'failed'}"
                )

        # Summarize operations step
        parts: list[str] = [f"已核查现有工单 {len(report.existing_workorders)} 条。"]
        if report.duplicate_workorder_id is not None:
            parts.append(
                f"设备 {target_device_id} 已存在未闭环工单 {report.duplicate_workorder_id}，避免重复建单。"
            )
        if report.pending_approvals:
            appr_ids = "、".join(
                f"{p.approval_id}({p.action_type.value})" for p in report.pending_approvals
            )
            parts.append(
                f"已提交 {len(report.pending_approvals)} 项受控写操作至人工审批队列（pending_approval）：{appr_ids}。"
            )
        elif report.tool_errors:
            parts.append("受控写操作因工单 MCP 服务不可用未能提交，已记录错误并优雅降级。")
        else:
            parts.append("未产生新的待审批写操作。")

        report.summary = "".join(parts)
        thought = f"{report.summary}返回调度智能体（coordinator）生成最终运维结论。"
        return report, tool_calls, thought

    def execute_trace_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        plan: CoordinatorPlan,
        diagnostics_report: DiagnosticReport | None,
        use_tools: bool = True,
    ) -> tuple[OperationsReport, AgentStepTrace]:
        """Run operations step, register pending approvals in state, and emit ``AgentStepTrace``."""
        start = time.perf_counter()
        report, tool_calls, thought = self.run_step(
            request=request,
            state=state,
            plan=plan,
            diagnostics_report=diagnostics_report,
            use_tools=use_tools,
        )
        state.pending_approvals.extend(report.pending_approvals)

        action_name = (
            "inspect_workorders_readonly"
            if plan.is_read_only_workorder_query
            else "submit_hitl_operations"
        )
        latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
        trace = AgentStepTrace(
            step_index=state.step_count + 1,
            agent=AgentRole.OPERATIONS,
            action=action_name,
            thought_summary=thought[:1000],
            tool_calls=tool_calls,
            next_agent=AgentRole.COORDINATOR,
            latency_ms=latency_ms,
        )
        return report, trace

    @staticmethod
    def _build_draft_workorder_input(
        *,
        request: CollaborationRequest,
        device_id: str,
        diagnostics_report: DiagnosticReport | None,
        caller_agent: str,
    ) -> DraftWorkorderInput:
        priority = (
            diagnostics_report.recommended_priority
            if diagnostics_report is not None
            else WorkorderPriority.HIGH
        )
        severity_rank = {
            AlertSeverity.CRITICAL: 3,
            AlertSeverity.WARNING: 2,
            AlertSeverity.INFO: 1,
        }
        matched_alerts = (
            [a for a in diagnostics_report.active_alerts if a.device_id == device_id]
            if diagnostics_report and diagnostics_report.active_alerts
            else []
        )
        alert_id = (
            max(matched_alerts, key=lambda a: severity_rank.get(a.severity, 0)).alert_id
            if matched_alerts
            else None
        )
        exceeded_metrics = (
            [
                f.metric
                for f in diagnostics_report.anomaly_result.findings
                if f.exceeded
            ]
            if diagnostics_report and diagnostics_report.anomaly_result
            else []
        )
        if exceeded_metrics:
            title = f"{device_id} {'/'.join(exceeded_metrics)} 异常检修工单"
        else:
            title = f"{device_id} 工业设备异常处理维修工单"

        query_text = request.query.strip() or "工业设备异常排查与维修"
        desc_parts = [f"运维诉求：{query_text}"]
        if diagnostics_report is not None:
            if diagnostics_report.root_cause_summary:
                desc_parts.append(f"诊断结论：{diagnostics_report.root_cause_summary}")
            if diagnostics_report.anomaly_result is not None:
                desc_parts.append(f"异常摘要：{diagnostics_report.anomaly_result.summary}")
            if diagnostics_report.citations:
                cites = "、".join(
                    format_sop_citation(chunk) for chunk in diagnostics_report.citations[:3]
                )
                desc_parts.append(f"参考 SOP：{cites}")

        description = "\n".join(desc_parts)[:3900]
        return DraftWorkorderInput(
            device_id=device_id,
            title=title[:200],
            description=description,
            priority=priority,
            alert_id=alert_id,
            caller_agent=caller_agent,
        )

    @staticmethod
    def _build_shutdown_advice_input(
        *,
        request: CollaborationRequest,
        device_id: str,
        diagnostics_report: DiagnosticReport | None,
        caller_agent: str,
    ) -> RequestShutdownAdviceInput:
        severity = AlertSeverity.CRITICAL
        if diagnostics_report and diagnostics_report.anomaly_result:
            severity = (
                AlertSeverity.CRITICAL
                if diagnostics_report.anomaly_result.severity == AlertSeverity.CRITICAL
                else AlertSeverity.WARNING
            )
        query_snippet = request.query.strip()[:160] or "设备高危异常停机评估"
        reason_parts = [f"触发停机评估：{query_snippet}"]
        if diagnostics_report and diagnostics_report.root_cause_summary:
            reason_parts.append(diagnostics_report.root_cause_summary)
        if diagnostics_report and diagnostics_report.citations:
            reason_parts.append(
                f"依据 {format_sop_citation(diagnostics_report.citations[0])} 建议先人工确认后受控停机。"
            )
        reason = "；".join(reason_parts)[:900]
        return RequestShutdownAdviceInput(
            device_id=device_id,
            reason=reason,
            severity=severity,
            estimated_downtime_minutes=60 if severity == AlertSeverity.CRITICAL else 30,
            caller_agent=caller_agent,
        )


__all__ = [
    "OperationsAgent",
    "OperationsReport",
]
