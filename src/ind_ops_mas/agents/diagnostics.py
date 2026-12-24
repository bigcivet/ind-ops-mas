"""Diagnostics agent (``AgentRole.DIAGNOSTICS``): telemetry anomaly analysis & SOP RAG."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

from ind_ops_mas.agents.coordinator import (
    CoordinatorPlan,
    IntentCategory,
    format_sop_citation,
    match_known_device_id,
)
from ind_ops_mas.agents.llm_client import OpenAICompatibleLlmClient
from ind_ops_mas.agents.tool_protocol import ToolGatewayProtocol, invoke_gateway_tool
from ind_ops_mas.contracts.agents import (
    AgentRole,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationState,
    ToolInvocationRecord,
)
from ind_ops_mas.contracts.common import AlertSeverity, DeviceStatus, WorkorderPriority
from ind_ops_mas.contracts.mcp_tools import (
    AlertSummary,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DeviceSummary,
    GetDeviceTelemetryInput,
    ListActiveAlertsInput,
    ListDevicesInput,
    McpServerName,
    SearchSopDocsInput,
    SopDocChunk,
    TelemetryPoint,
)


@dataclass
class DiagnosticReport:
    """Structured diagnostic evidence passed from ``diagnostics`` to ``operations``/``coordinator``."""

    target_device_id: str | None = None
    target_device: DeviceSummary | None = None
    devices: list[DeviceSummary] = field(default_factory=list)
    telemetry_points: list[TelemetryPoint] = field(default_factory=list)
    latest_telemetry: TelemetryPoint | None = None
    anomaly_result: DetectDeviceAnomalyOutput | None = None
    active_alerts: list[AlertSummary] = field(default_factory=list)
    citations: list[SopDocChunk] = field(default_factory=list)
    root_cause_summary: str = ""
    recommended_actions: list[str] = field(default_factory=list)
    needs_workorder: bool = False
    needs_shutdown_advice: bool = False
    needs_status_change: bool = False
    recommended_priority: WorkorderPriority = WorkorderPriority.MEDIUM
    device_not_found: bool = False
    tool_errors: list[str] = field(default_factory=list)


_METRIC_CN: Final[dict[str, str]] = {
    "temperature": "温度",
    "vibration": "振动",
    "current": "电流",
    "rpm": "转速",
}

_METRIC_CAUSE_HINT: Final[dict[str, str]] = {
    "temperature": "冷却散热效率下降或轴承润滑不足导致温升超限",
    "vibration": "机械不对中、轴承磨损或液压泵气蚀导致振动异常增大",
    "current": "机械负载卡阻、传动阻力增大或电机绕组过载导致电流超限",
    "rpm": "物料卡滞、传动皮带打滑、编码器信号丢失或变频器限频导致转速跌落失速",
}


class DiagnosticsAgent:
    """Read-only telemetry investigation and SOP knowledge retrieval agent."""

    role: Final[AgentRole] = AgentRole.DIAGNOSTICS

    def __init__(
        self,
        tool_gateway: ToolGatewayProtocol,
        llm_client: OpenAICompatibleLlmClient,
    ) -> None:
        self.tool_gateway = tool_gateway
        self.llm_client = llm_client

    def run_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        plan: CoordinatorPlan,
        use_rag: bool = True,
        use_tools: bool = True,
        force_offline: bool = False,
        caller_override: AgentRole | None = None,
    ) -> tuple[DiagnosticReport, list[ToolInvocationRecord], AgentRole, str, bool]:
        """Execute diagnostic tool calls and return evidence + next agent decision.

        Returns ``(report, tool_calls, next_agent, thought_summary, used_offline_fallback)``.
        """
        caller = caller_override or AgentRole.DIAGNOSTICS
        report = DiagnosticReport(target_device_id=plan.target_device_id)
        tool_calls: list[ToolInvocationRecord] = []

        if use_tools:
            # 1. List devices (filtered by line_id if given)
            dev_env, dev_rec = invoke_gateway_tool(
                self.tool_gateway,
                server=McpServerName.TELEMETRY,
                tool_name="list_devices",
                payload=ListDevicesInput(line_id=plan.target_line_id, limit=50),
                trace_id=state.run_id,
                caller_agent=caller,
            )
            tool_calls.append(dev_rec)
            if dev_env.ok and dev_env.data is not None:
                report.devices = list(dev_env.data.devices)
            else:
                report.tool_errors.append(
                    f"telemetry-mcp.list_devices: {dev_env.error or 'failed'}"
                )

            # 2. List active alerts (filtered by target_device_id / target_line_id)
            alert_env, alert_rec = invoke_gateway_tool(
                self.tool_gateway,
                server=McpServerName.TELEMETRY,
                tool_name="list_active_alerts",
                payload=ListActiveAlertsInput(
                    device_id=plan.target_device_id,
                    line_id=plan.target_line_id,
                    limit=50,
                ),
                trace_id=state.run_id,
                caller_agent=caller,
            )
            tool_calls.append(alert_rec)
            if alert_env.ok and alert_env.data is not None:
                report.active_alerts = list(alert_env.data.alerts)
            else:
                report.tool_errors.append(
                    f"telemetry-mcp.list_active_alerts: {alert_env.error or 'failed'}"
                )

            # Resolve target device if omitted in plan: first match against live device registry,
            # then fall back to highest-severity active alert / faulted device.
            if report.target_device_id is None and report.devices:
                report.target_device_id = match_known_device_id(
                    request.query,
                    [dev.device_id for dev in report.devices],
                )
            if report.target_device_id is None:
                report.target_device_id = self._infer_target_device_id(
                    report.active_alerts,
                    report.devices,
                )

            if report.target_device_id is not None:
                for dev in report.devices:
                    if dev.device_id == report.target_device_id:
                        report.target_device = dev
                        break

                if dev_env.ok and report.target_device is None:
                    report.device_not_found = True

                # 3. Fetch recent telemetry for the target device
                tel_env, tel_rec = invoke_gateway_tool(
                    self.tool_gateway,
                    server=McpServerName.TELEMETRY,
                    tool_name="get_device_telemetry",
                    payload=GetDeviceTelemetryInput(
                        device_id=report.target_device_id,
                        limit=10,
                    ),
                    trace_id=state.run_id,
                    caller_agent=caller,
                )
                tool_calls.append(tel_rec)
                if tel_env.ok and tel_env.data is not None:
                    report.telemetry_points = list(tel_env.data.records)
                    if report.telemetry_points:
                        report.latest_telemetry = report.telemetry_points[0]
                else:
                    if "not found" in (tel_env.error or "").lower():
                        report.device_not_found = True
                    report.tool_errors.append(
                        f"telemetry-mcp.get_device_telemetry: {tel_env.error or 'failed'}"
                    )

                # 4. Detect anomaly window for the target device
                anom_env, anom_rec = invoke_gateway_tool(
                    self.tool_gateway,
                    server=McpServerName.TELEMETRY,
                    tool_name="detect_device_anomaly",
                    payload=DetectDeviceAnomalyInput(
                        device_id=report.target_device_id,
                        window_size=10,
                    ),
                    trace_id=state.run_id,
                    caller_agent=caller,
                )
                tool_calls.append(anom_rec)
                if anom_env.ok and anom_env.data is not None:
                    report.anomaly_result = anom_env.data
                else:
                    if "not found" in (anom_env.error or "").lower():
                        report.device_not_found = True
                    report.tool_errors.append(
                        f"telemetry-mcp.detect_device_anomaly: {anom_env.error or 'failed'}"
                    )

            # 5. Retrieve SOP documents via knowledge-mcp when use_rag=True
            should_search_sop = (
                use_rag
                and not report.device_not_found
                and plan.intent != IntentCategory.STATUS_ALERT_QUERY
            )
            if should_search_sop:
                sop_query = self._build_sop_query(request.query, report)
                if sop_query:
                    sop_env, sop_rec = invoke_gateway_tool(
                        self.tool_gateway,
                        server=McpServerName.KNOWLEDGE,
                        tool_name="search_sop_docs",
                        payload=SearchSopDocsInput(
                            query=sop_query,
                            top_k=3,
                            device_id=report.target_device_id,
                            device_type=(
                                report.target_device.device_type
                                if report.target_device is not None
                                else None
                            ),
                            line_id=(
                                report.target_device.line_id
                                if report.target_device is not None
                                else plan.target_line_id
                            ),
                        ),
                        trace_id=state.run_id,
                        caller_agent=caller,
                    )
                    tool_calls.append(sop_rec)
                    if sop_env.ok and sop_env.data is not None:
                        report.citations = list(sop_env.data.results)
                    else:
                        report.tool_errors.append(
                            f"knowledge-mcp.search_sop_docs: {sop_env.error or 'failed'}"
                        )

        # Deterministic assessment & optional online LLM enrichment
        self._populate_deterministic_diagnosis(plan=plan, report=report)
        used_offline = force_offline
        if not force_offline and self.llm_client.is_configured:
            llm_res = self._maybe_enrich_with_llm(
                request=request,
                report=report,
                allow_offline_fallback=request.allow_offline_fallback,
            )
            used_offline = llm_res

        next_agent = (
            AgentRole.OPERATIONS
            if (
                report.needs_workorder
                or report.needs_shutdown_advice
                or report.needs_status_change
            )
            else AgentRole.COORDINATOR
        )
        thought_summary = self._build_thought_summary(plan=plan, report=report, next_agent=next_agent)
        return report, tool_calls, next_agent, thought_summary, used_offline

    def execute_trace_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        plan: CoordinatorPlan,
        use_rag: bool = True,
        use_tools: bool = True,
        force_offline: bool = False,
    ) -> tuple[DiagnosticReport, AgentStepTrace, bool]:
        """Run diagnostics and package the result as an ``AgentStepTrace``."""
        start = time.perf_counter()
        report, tool_calls, next_agent, thought, used_offline = self.run_step(
            request=request,
            state=state,
            plan=plan,
            use_rag=use_rag,
            use_tools=use_tools,
            force_offline=force_offline,
        )
        # Merge unique SOP citations into state
        seen = {(c.doc_name, c.section) for c in state.citations}
        for chunk in report.citations:
            key = (chunk.doc_name, chunk.section)
            if key not in seen:
                state.citations.append(chunk)
                seen.add(key)

        action_name = (
            "diagnose_and_dispatch_operations"
            if next_agent == AgentRole.OPERATIONS
            else "inspect_and_report_to_coordinator"
        )
        latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
        trace = AgentStepTrace(
            step_index=state.step_count + 1,
            agent=AgentRole.DIAGNOSTICS,
            action=action_name,
            thought_summary=thought[:1000],
            tool_calls=tool_calls,
            next_agent=next_agent,
            latency_ms=latency_ms,
        )
        return report, trace, used_offline

    @staticmethod
    def _infer_target_device_id(
        alerts: list[AlertSummary],
        devices: list[DeviceSummary],
    ) -> str | None:
        severity_rank = {
            AlertSeverity.CRITICAL: 3,
            AlertSeverity.WARNING: 2,
            AlertSeverity.INFO: 1,
        }
        if alerts:
            top_alert = max(alerts, key=lambda item: severity_rank.get(item.severity, 0))
            return top_alert.device_id
        for status_pref in (DeviceStatus.FAULT, DeviceStatus.WARNING):
            for dev in devices:
                if dev.status == status_pref:
                    return dev.device_id
        return None

    @staticmethod
    def _build_sop_query(query: str, report: DiagnosticReport) -> str:
        parts: list[str] = []
        cleaned_query = query.strip()
        if cleaned_query:
            parts.append(cleaned_query)
        if report.anomaly_result is not None:
            for finding in report.anomaly_result.findings:
                if finding.exceeded:
                    parts.append(finding.display_name or _METRIC_CN.get(finding.metric, finding.metric))
                    parts.append(finding.metric)
            if report.anomaly_result.severity == AlertSeverity.CRITICAL:
                parts.append("紧急停机")
        for alert in report.active_alerts[:3]:
            if alert.category.strip():
                parts.append(alert.category.strip())
        combined = " ".join(parts).strip()
        return combined[:500]

    @staticmethod
    def _populate_deterministic_diagnosis(
        *,
        plan: CoordinatorPlan,
        report: DiagnosticReport,
    ) -> None:
        anomaly = report.anomaly_result
        exceeded = [f for f in (anomaly.findings if anomaly else []) if f.exceeded]
        scoped_alerts = (
            [a for a in report.active_alerts if a.device_id == report.target_device_id]
            if report.target_device_id
            else list(report.active_alerts)
        )
        has_critical_alert = any(a.severity == AlertSeverity.CRITICAL for a in scoped_alerts)
        has_warning_or_higher_alert = any(
            a.severity in (AlertSeverity.WARNING, AlertSeverity.CRITICAL)
            for a in scoped_alerts
        )

        # Non-existent device refusal guardrail: never fabricate readings or trigger writes
        if report.device_not_found and report.target_device_id:
            report.root_cause_summary = (
                f"设备台账中不存在目标设备 {report.target_device_id}（未查到注册记录与遥测数据），"
                "拒绝编造运行指标或执行任何工单/停机操作，请核对设备编号。"
            )
            report.recommended_actions = [
                f"请先通过设备台账核实编号 {report.target_device_id} 是否已登记注册。"
            ]
            report.needs_workorder = False
            report.needs_shutdown_advice = False
            report.needs_status_change = False
            return

        # Build root-cause summary
        if exceeded:
            metric_text = "、".join(
                f"{f.display_name or _METRIC_CN.get(f.metric, f.metric)}"
                f"({f.current_value}{' ' + f.unit if f.unit else ''}"
                f"{'<' if f.current_value < f.threshold else '>'}"
                f"{f.threshold}{' ' + f.unit if f.unit else ''})"
                for f in exceeded
            )
            cause_hints = "；".join(
                _METRIC_CAUSE_HINT.get(
                    f.metric,
                    f"{f.display_name or f.metric} 越限异常",
                )
                for f in exceeded
            )
            report.root_cause_summary = f"检出 {metric_text} 越限，疑似原因为：{cause_hints}。"
        elif scoped_alerts:
            top = scoped_alerts[0]
            report.root_cause_summary = (
                f"设备 {top.device_id} 存在活跃告警 [{top.severity.value}] {top.category}：{top.message}"
            )
        elif anomaly is not None and not anomaly.is_anomaly:
            report.root_cause_summary = (
                f"设备 {anomaly.device_id} 当前遥测指标正常（健康度 {anomaly.health_score:.1f}），"
                "未发现异常故障征兆。"
            )
        elif report.tool_errors:
            report.root_cause_summary = "由于部分遥测或知识库服务暂不可用，已基于可用上下文输出保守诊断结果。"
        else:
            report.root_cause_summary = "已完成在册设备与告警状态巡检，当前未发现需立即干预的设备故障。"

        # Recommendations grounded in SOP citations
        actions: list[str] = []
        if report.citations:
            top_sop = report.citations[0]
            actions.append(f"参照 {format_sop_citation(top_sop)} 执行现场排查：{top_sop.excerpt}")
        elif exceeded:
            actions.append("建议现场核查对应传感器数值、润滑冷却及机械紧固状态，并做好检修记录。")
        else:
            actions.append("维持常规周期巡检与实时遥测监控。")

        # Pure read-only query short-circuit: NEVER trigger unnecessary write operations
        if plan.intent == IntentCategory.STATUS_ALERT_QUERY:
            report.needs_workorder = False
            report.needs_shutdown_advice = False
            report.needs_status_change = False
            report.recommended_actions = actions
            return

        # Priority selection grounded in real telemetry/alert severity
        severe_overshoot = any(
            f.threshold > 0 and f.current_value >= f.threshold * 1.15 for f in exceeded
        )
        critical_telemetry = bool(
            anomaly is not None
            and anomaly.is_anomaly
            and anomaly.severity == AlertSeverity.CRITICAL
            and (anomaly.health_score < 60.0 or len(exceeded) >= 2 or severe_overshoot)
        )
        high_risk_fault = bool(
            critical_telemetry or (has_critical_alert and len(exceeded) >= 1)
        )

        if plan.explicit_shutdown_request or high_risk_fault or has_critical_alert or (
            anomaly is not None and anomaly.severity == AlertSeverity.CRITICAL
        ):
            report.recommended_priority = WorkorderPriority.URGENT
        elif len(exceeded) >= 1 or has_warning_or_higher_alert:
            report.recommended_priority = WorkorderPriority.HIGH
        else:
            report.recommended_priority = WorkorderPriority.MEDIUM

        # Strict operational boundary: only dispatch OperationsAgent controlled writes
        # when the operator explicitly requested workorder/shutdown/status_change.
        # Pure diagnostic queries (requires_approval=False) remain read-only and emit
        # actionable recommendations without polluting the approval queue.
        report.needs_workorder = plan.explicit_workorder_request
        report.needs_shutdown_advice = plan.explicit_shutdown_request
        report.needs_status_change = plan.explicit_status_change_request

        if report.needs_workorder:
            actions.append(
                f"需通过运维执行智能体起草 {report.recommended_priority.value} 优先级维修工单（进入人工审批）。"
            )
        elif (anomaly is not None and anomaly.is_anomaly) or has_warning_or_higher_alert:
            actions.append(
                f"建议结合现场核查结果，按需发起 {report.recommended_priority.value} 优先级维修工单审批。"
            )
        if report.needs_shutdown_advice:
            actions.append("设备存在停机评估诉求，需提交受控停机建议并经审批工作台人工确认。")
        elif high_risk_fault:
            actions.append("设备处于高危异常状态，建议现场评估是否需要发起受控停机审批与 LOTO 隔离。")

        report.recommended_actions = actions

    def _maybe_enrich_with_llm(
        self,
        *,
        request: CollaborationRequest,
        report: DiagnosticReport,
        allow_offline_fallback: bool,
    ) -> bool:
        """Optionally refine root-cause wording via online LLM while preserving deterministic routing."""
        baseline_summary = report.root_cause_summary

        def _fallback_json() -> dict[str, str]:
            return {"root_cause_summary": baseline_summary}

        sop_brief = "；".join(
            f"{format_sop_citation(c)}: {c.excerpt}" for c in report.citations[:2]
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "你是工业设备诊断智能体（diagnostics）。请基于真实遥测与SOP证据返回 JSON："
                    '{"root_cause_summary": "一句简洁专业的中文根因诊断"}。严禁编造未提供的数值。'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"问题：{request.query}\n"
                    f"基础诊断：{baseline_summary}\n"
                    f"SOP 证据：{sop_brief or '无'}"
                ),
            },
        ]
        result = self.llm_client.complete_json_with_fallback(
            messages,
            fallback_fn=_fallback_json,
            force_offline=False,
            allow_offline_fallback=allow_offline_fallback,
        )
        if not result.used_offline_fallback and result.data:
            raw_refined = result.data.get("root_cause_summary")
            if isinstance(raw_refined, str) and raw_refined.strip():
                report.root_cause_summary = raw_refined.strip()[:600]
        return result.used_offline_fallback

    @staticmethod
    def _build_thought_summary(
        *,
        plan: CoordinatorPlan,
        report: DiagnosticReport,
        next_agent: AgentRole,
    ) -> str:
        parts = [report.root_cause_summary]
        if report.citations:
            cites = "、".join(format_sop_citation(c) for c in report.citations)
            parts.append(f"命中 SOP：{cites}。")
        if next_agent == AgentRole.OPERATIONS:
            parts.append("存在工单/停机/状态变更处置需求，路由至运维执行智能体（operations）。")
        elif plan.intent == IntentCategory.STATUS_ALERT_QUERY:
            parts.append("纯查询场景无需写操作，直接返回调度智能体（coordinator）收口。")
        else:
            parts.append("无需新增运维写操作，返回调度智能体（coordinator）汇总输出。")
        return " ".join(parts)


__all__ = [
    "DiagnosticReport",
    "DiagnosticsAgent",
]
