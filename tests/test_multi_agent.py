"""Comprehensive tests for Stage 2B multi-agent orchestration, HITL guardrails, and fallback."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from datetime import timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ind_ops_mas.agents import (
    DbBackedToolAdapter,
    DiagnosticReport,
    DiagnosticsAgent,
    LlmRequestError,
    LlmResponseParseError,
    LlmUnavailableError,
    MultiAgentOrchestrator,
    OpenAICompatibleLlmClient,
    ToolGatewayProtocol,
    format_sop_citation,
    invoke_gateway_tool,
    load_agent_run_detail,
)
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    MAX_AGENT_STEPS,
    AgentRole,
    AgentRunDetailResponse,
    AgentStepTrace,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    CollaborationRequest,
    CollaborationState,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DeviceStatus,
    DeviceSummary,
    DraftWorkorderInput,
    GetDeviceTelemetryInput,
    GetDeviceTelemetryOutput,
    GetWorkorderDetailInput,
    ListActiveAlertsInput,
    ListActiveAlertsOutput,
    ListDevicesInput,
    ListDevicesOutput,
    ListWorkordersInput,
    ListWorkordersOutput,
    MaxStepsExceededError,
    McpServerName,
    McpToolEnvelope,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    RunMode,
    SearchSopDocsInput,
    SearchSopDocsOutput,
    SopDocChunk,
    WorkorderDetail,
    WorkorderPriority,
    WorkorderStatus,
)
from ind_ops_mas.db import (
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
    get_session_factory,
    init_db,
    seed_sample_devices,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_offline_settings(*, offline_fallback: bool = True, max_steps: int = 6) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key="",
        offline_fallback=offline_fallback,
        agent_max_steps=max_steps,
    )


def _make_online_settings(*, offline_fallback: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key="sk-test-mock-key",
        llm_api_base="https://mock.llm.local/v1",
        llm_model="mock-ops-model",
        llm_timeout_seconds=5.0,
        offline_fallback=offline_fallback,
    )


@pytest.fixture()
def db_session(tmp_path: Path) -> Session:
    engine = init_db(_sqlite_url(tmp_path / "multi_agent_test.db"))
    session_local = get_session_factory(engine)
    session = session_local()
    seed_sample_devices(session)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_cnc_overtemp_critical(session: Session) -> None:
    session.add_all(
        [
            TelemetryRecord(
                device_id="cnc-01",
                temperature=91.5,
                vibration=7.4,
                current=42.0,
                rpm=3200.0,
                health_score=46.0,
                is_anomaly=True,
            ),
            Alert(
                alert_id="alert-cnc-temp-01",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL.value,
                category="over_temperature",
                message="CNC-01 主轴温度 91.5°C 显著超过 75.0°C 安全阈值。",
                status=AlertStatus.OPEN.value,
            ),
        ]
    )
    session.commit()


def _seed_pump_vibration_warning(session: Session) -> None:
    session.add_all(
        [
            TelemetryRecord(
                device_id="pump-01",
                temperature=62.0,
                vibration=8.2,
                current=26.5,
                rpm=1480.0,
                health_score=71.0,
                is_anomaly=True,
            ),
            Alert(
                alert_id="alert-pump-vib-01",
                device_id="pump-01",
                line_id="line-a",
                severity=AlertSeverity.WARNING.value,
                category="high_vibration",
                message="高压冷却液压泵振动 8.2mm/s 超过阈值 7.5mm/s。",
                status=AlertStatus.OPEN.value,
            ),
        ]
    )
    session.commit()


def _seed_motor_overcurrent_critical(session: Session) -> None:
    session.add_all(
        [
            TelemetryRecord(
                device_id="motor-01",
                temperature=82.0,
                vibration=4.2,
                current=54.5,
                rpm=1450.0,
                health_score=54.0,
                is_anomaly=True,
            ),
            Alert(
                alert_id="alert-motor-cur-01",
                device_id="motor-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL.value,
                category="over_current",
                message="主传动变频电机电流 54.5A 超过 45.0A 阈值。",
                status=AlertStatus.OPEN.value,
            ),
        ]
    )
    session.commit()


def _seed_healthy_telemetry(session: Session, device_id: str = "cnc-01") -> None:
    session.add(
        TelemetryRecord(
            device_id=device_id,
            temperature=58.0,
            vibration=2.8,
            current=24.0,
            rpm=2800.0,
            health_score=96.0,
            is_anomaly=False,
        )
    )
    session.commit()


# ---------------------------------------------------------------------------
# 1. Protocol & Standalone DbBackedToolAdapter Alignment
# ---------------------------------------------------------------------------


def test_db_backed_tool_adapter_satisfies_protocol_and_hitl(db_session: Session) -> None:
    adapter = DbBackedToolAdapter(db_session)
    assert isinstance(adapter, ToolGatewayProtocol)

    # Draft workorder enters pending_approval + approval_requests + audit_logs
    draft_env = adapter.draft_workorder(
        DraftWorkorderInput(
            device_id="cnc-01",
            title="CNC 主轴润滑排查",
            description="依据 SOP 检查冷却与润滑。",
            priority=WorkorderPriority.HIGH,
        )
    )
    assert draft_env.ok is True
    assert isinstance(draft_env.data, PendingApprovalResult)
    assert draft_env.data.status == "pending_approval"
    assert draft_env.data.requires_human_approval is True
    assert draft_env.data.action_type == ApprovalActionType.DRAFT_WORKORDER

    wo_id = draft_env.data.target_id
    wo_detail = adapter.get_workorder_detail(GetWorkorderDetailInput(workorder_id=wo_id))
    assert wo_detail.ok is True and wo_detail.data is not None
    assert wo_detail.data.status == WorkorderStatus.PENDING_APPROVAL

    # Request status change must NOT mutate workorders.status
    sc_env = adapter.request_status_change(
        RequestStatusChangeInput(
            workorder_id=wo_id,
            target_status=WorkorderStatus.IN_PROGRESS,
            reason="维修人员准备就绪。",
        )
    )
    assert sc_env.ok is True and sc_env.data is not None
    assert sc_env.data.action_type == ApprovalActionType.REQUEST_STATUS_CHANGE
    assert sc_env.data.target_id == wo_id
    wo_row = db_session.get(Workorder, wo_id)
    assert wo_row is not None
    assert wo_row.status == WorkorderStatus.PENDING_APPROVAL.value

    # Request shutdown advice must NOT mutate devices.status
    sd_env = adapter.request_shutdown_advice(
        RequestShutdownAdviceInput(
            device_id="cnc-01",
            reason="主轴严重过温建议受控停机。",
            severity=AlertSeverity.CRITICAL,
            estimated_downtime_minutes=45,
        )
    )
    assert sd_env.ok is True and sd_env.data is not None
    assert sd_env.data.action_type == ApprovalActionType.REQUEST_SHUTDOWN_ADVICE
    assert sd_env.data.target_id == "cnc-01"
    dev_row = db_session.get(Device, "cnc-01")
    assert dev_row is not None
    assert dev_row.status == DeviceStatus.RUNNING.value

    # Verify audit_logs captured all tool invocations
    audits = list(db_session.scalars(select(AuditLog)).all())
    assert len(audits) >= 4
    assert all(log.ok for log in audits)


# ---------------------------------------------------------------------------
# 2. Full Multi-Agent Pipeline (Overtemp / Vibration / Overcurrent / Shutdown)
# ---------------------------------------------------------------------------


def test_multi_agent_cnc_overtemp_and_shutdown_full_flow(db_session: Session) -> None:
    _seed_cnc_overtemp_critical(db_session)
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温告警根因，起草维修工单并评估是否需要停机",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        )
    )

    # Deterministic 4-step route: coordinator -> diagnostics -> operations -> coordinator
    assert [step.agent for step in resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert resp.step_count == 4
    assert resp.offline_fallback is True

    # Tool invocations recorded on diagnostics & operations steps
    diag_tools = {tc.tool_name for tc in resp.route[1].tool_calls}
    assert {
        "list_devices",
        "list_active_alerts",
        "get_device_telemetry",
        "detect_device_anomaly",
        "search_sop_docs",
    }.issubset(diag_tools)

    ops_tools = {tc.tool_name for tc in resp.route[2].tool_calls}
    assert {"list_workorders", "draft_workorder", "request_shutdown_advice"}.issubset(ops_tools)

    # Mandatory SOP citation in 《文档名—章节》 format
    assert len(resp.citations) >= 1
    assert any(format_sop_citation(c) in resp.final_answer for c in resp.citations)
    assert "审批工作台" in resp.final_answer

    # Both draft_workorder and request_shutdown_advice enter pending_approval
    action_types = {p.action_type for p in resp.pending_approvals}
    assert action_types == {
        ApprovalActionType.DRAFT_WORKORDER,
        ApprovalActionType.REQUEST_SHUTDOWN_ADVICE,
    }
    assert all(
        p.status == "pending_approval" and p.requires_human_approval is True
        for p in resp.pending_approvals
    )

    # DB persistence + ApprovalRequest.run_id linkage + untouched device status
    dev = db_session.get(Device, "cnc-01")
    assert dev is not None and dev.status == DeviceStatus.RUNNING.value

    approvals = list(
        db_session.scalars(
            select(ApprovalRequest).where(ApprovalRequest.run_id == resp.run_id)
        ).all()
    )
    assert len(approvals) == 2
    assert all(a.status == ApprovalStatus.PENDING.value for a in approvals)
    assert all(a.reviewer is None and a.decided_at is None for a in approvals)

    draft_appr = next(
        p for p in resp.pending_approvals if p.action_type == ApprovalActionType.DRAFT_WORKORDER
    )
    wo = db_session.get(Workorder, draft_appr.target_id)
    assert wo is not None and wo.status == WorkorderStatus.PENDING_APPROVAL.value

    # Lossless restore to AgentRunDetailResponse
    detail = load_agent_run_detail(db_session, resp.run_id)
    assert isinstance(detail, AgentRunDetailResponse)
    assert detail.run_id == resp.run_id
    assert detail.step_count == resp.step_count == 4
    assert detail.citations == resp.citations
    assert detail.pending_approvals == resp.pending_approvals
    assert detail.created_at.tzinfo == timezone.utc


def test_multi_agent_pump_vibration_and_duplicate_workorder_guard(db_session: Session) -> None:
    _seed_pump_vibration_warning(db_session)
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    first = orchestrator.run(
        CollaborationRequest(
            query="分析 pump-01 异常振动原因并生成维修工单",
            device_id="pump-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in first.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert len(first.pending_approvals) == 1
    assert first.pending_approvals[0].action_type == ApprovalActionType.DRAFT_WORKORDER
    assert any("液压泵" in c.doc_name for c in first.citations)

    # Second run on same device must inspect existing workorders and avoid duplicate draft
    second = orchestrator.run(
        CollaborationRequest(
            query="再次诊断 pump-01 振动超限并处理工单",
            device_id="pump-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert second.pending_approvals == []
    assert "跳过重复建单" in second.final_answer
    all_workorders = list(
        db_session.scalars(select(Workorder).where(Workorder.device_id == "pump-01")).all()
    )
    assert len(all_workorders) == 1


def test_multi_agent_motor_overcurrent_and_status_change_flow(db_session: Session) -> None:
    _seed_motor_overcurrent_critical(db_session)
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    # 1. Overcurrent diagnosis + explicit workorder drafting
    resp = orchestrator.run(
        CollaborationRequest(
            query="诊断 motor-01 过流告警原因并起草维修工单",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert any("电机" in c.doc_name for c in resp.citations)
    draft_item = next(
        p for p in resp.pending_approvals if p.action_type == ApprovalActionType.DRAFT_WORKORDER
    )
    wo_id = draft_item.target_id

    # 2. Request status change for existing workorder -> coordinator -> operations -> coordinator
    sc_resp = orchestrator.run(
        CollaborationRequest(
            query=f"申请将工单 {wo_id} 状态变更为处理中",
            device_id="motor-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in sc_resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert len(sc_resp.pending_approvals) == 1
    assert sc_resp.pending_approvals[0].action_type == ApprovalActionType.REQUEST_STATUS_CHANGE
    assert sc_resp.pending_approvals[0].target_id == wo_id

    # Workorder status in DB must STILL be pending_approval until human approves
    wo_row = db_session.get(Workorder, wo_id)
    assert wo_row is not None
    assert wo_row.status == WorkorderStatus.PENDING_APPROVAL.value


# ---------------------------------------------------------------------------
# 3. Pure Read-Only Query Short Path (Zero Unnecessary Writes)
# ---------------------------------------------------------------------------


def test_readonly_status_query_uses_short_path_without_writes(db_session: Session) -> None:
    _seed_healthy_telemetry(db_session, "cnc-01")
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="查询 line-a 当前设备状态和活跃告警",
            line_id="line-a",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.COORDINATOR,
    ]
    assert resp.step_count == 3
    assert resp.pending_approvals == []
    assert list(db_session.scalars(select(Workorder)).all()) == []
    assert list(db_session.scalars(select(ApprovalRequest)).all()) == []


def test_readonly_workorder_query_skips_writes(db_session: Session) -> None:
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="查看 cnc-01 的现有工单列表",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert resp.pending_approvals == []
    ops_tools = [tc.tool_name for tc in resp.route[1].tool_calls]
    assert ops_tools == ["list_workorders"]


# ---------------------------------------------------------------------------
# 4. Safety Red-Lines: max_steps Ceiling, HITL Immutability, Disabled MCP
# ---------------------------------------------------------------------------


def test_max_steps_hard_ceiling_and_early_closure(db_session: Session) -> None:
    _seed_cnc_overtemp_critical(db_session)

    # Pydantic rejects max_steps > 6 immediately
    with pytest.raises(ValidationError):
        CollaborationRequest(query="检查 cnc-01", max_steps=MAX_AGENT_STEPS + 1)

    # CollaborationState raises MaxStepsExceededError if an extra step is attempted
    state = CollaborationState(run_id="run-max-guard", query="guard", max_steps=1)
    state.record_step(
        AgentStepTrace(
            step_index=1,
            agent=AgentRole.COORDINATOR,
            action="route",
            thought_summary="Step 1",
            next_agent=AgentRole.DIAGNOSTICS,
            latency_ms=1.0,
        )
    )
    with pytest.raises(MaxStepsExceededError):
        state.record_step(
            AgentStepTrace(
                step_index=2,
                agent=AgentRole.DIAGNOSTICS,
                action="overflow",
                thought_summary="Should fail",
                next_agent=None,
                latency_ms=1.0,
            )
        )

    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    # Tight budget max_steps=2 closes safely at step_count=2 and persists cleanly
    resp_2 = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温并起草工单",
            device_id="cnc-01",
            max_steps=2,
        )
    )
    assert resp_2.step_count == 2
    assert len(resp_2.route) == 2
    assert "max_steps" in resp_2.final_answer
    detail_2 = load_agent_run_detail(db_session, resp_2.run_id)
    assert detail_2 is not None and detail_2.step_count == 2

    # Tight budget max_steps=1 closes safely at step_count=1
    resp_1 = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温",
            device_id="cnc-01",
            max_steps=1,
        )
    )
    assert resp_1.step_count == 1
    assert len(resp_1.route) == 1


@pytest.mark.parametrize(
    "disabled_server",
    [McpServerName.KNOWLEDGE, McpServerName.WORKORDER, McpServerName.TELEMETRY],
)
def test_disabled_mcp_server_degrades_gracefully_without_crashing(
    db_session: Session,
    disabled_server: McpServerName,
) -> None:
    _seed_cnc_overtemp_critical(db_session)
    adapter = DbBackedToolAdapter(db_session)
    adapter.set_server_enabled(disabled_server, False)

    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温并起草维修工单",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert resp.step_count <= MAX_AGENT_STEPS
    assert resp.final_answer.strip()

    all_calls = [tc for step in resp.route for tc in step.tool_calls]
    failed_calls = [tc for tc in all_calls if tc.server_name == disabled_server and not tc.ok]
    assert len(failed_calls) >= 1
    assert all(tc.error_message and "disabled" in tc.error_message for tc in failed_calls)
    assert "优雅降级" in resp.final_answer

    # Failed calls are also logged in append-only audit_logs
    failed_audits = list(
        db_session.scalars(
            select(AuditLog).where(
                AuditLog.trace_id == resp.run_id,
                AuditLog.server_name == disabled_server.value,
                AuditLog.ok.is_(False),
            )
        ).all()
    )
    assert len(failed_audits) >= 1


# ---------------------------------------------------------------------------
# 5. Offline Fallback & Mock OpenAI-Compatible LLM Paths
# ---------------------------------------------------------------------------


def test_no_api_key_with_offline_fallback_disabled_raises_error(db_session: Session) -> None:
    adapter = DbBackedToolAdapter(db_session)
    strict_settings = _make_offline_settings(offline_fallback=False)
    assert strict_settings.can_execute_llm_or_fallback is False

    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=strict_settings,
    )
    with pytest.raises(LlmUnavailableError):
        orchestrator.run(
            CollaborationRequest(
                query="诊断 cnc-01 过温",
                device_id="cnc-01",
                mode=RunMode.MULTI_AGENT,
            )
        )


def test_mock_openai_compatible_llm_success_path(db_session: Session) -> None:
    _seed_cnc_overtemp_critical(db_session)
    captured_requests: list[dict[str, Any]] = []

    def _mock_transport(
        request: urllib.request.Request,
        timeout: float,
    ) -> tuple[int, str]:
        assert request.full_url == "https://mock.llm.local/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer sk-test-mock-key"
        assert timeout == 5.0
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        captured_requests.append(body)

        if body.get("response_format", {}).get("type") == "json_object":
            system_msg = body["messages"][0]["content"]
            if "调度智能体" in system_msg:
                # Test code-fence JSON parsing too
                content = (
                    '```json\n{"intent": "workorder_operation", "next_agent": "diagnostics", '
                    '"rationale": "Mock LLM 规划：先排查主轴过温再执行工单审批。"}\n```'
                )
            else:
                content = json.dumps(
                    {"root_cause_summary": "Mock LLM 诊断：CNC-01 主轴冷却回路效能不足引发过温。"},
                    ensure_ascii=False,
                )
        else:
            # Deliberately omit citation & approval prompt to test mandatory grounding safeguard
            content = "Mock LLM 总结：CNC-01 主轴温升异常，已提交处理方案。"

        return 200, json.dumps({"choices": [{"message": {"content": content}}]})

    adapter = DbBackedToolAdapter(db_session)
    llm_client = OpenAICompatibleLlmClient(
        settings=_make_online_settings(offline_fallback=True),
        transport=_mock_transport,
    )
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_online_settings(offline_fallback=True),
        llm_client=llm_client,
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温并起草工单",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert len(captured_requests) == 3  # coordinator plan + diagnostics enrich + coordinator final
    assert resp.offline_fallback is False
    assert "Mock LLM 总结" in resp.final_answer
    # Mandatory grounding safeguard appends 《文档名—章节》 and 审批工作台 even if LLM omitted them
    assert any(format_sop_citation(c) in resp.final_answer for c in resp.citations)
    assert "审批工作台" in resp.final_answer
    for appr in resp.pending_approvals:
        assert appr.approval_id in resp.final_answer

    persisted = db_session.get(AgentRun, resp.run_id)
    assert persisted is not None and persisted.offline_fallback is False


def test_mock_llm_timeout_degrades_or_raises_based_on_fallback_flag(
    db_session: Session,
) -> None:
    _seed_pump_vibration_warning(db_session)

    def _timeout_transport(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        raise TimeoutError("simulated read timeout")

    # 1. With offline_fallback=True -> seamlessly falls back and marks offline_fallback=True
    adapter = DbBackedToolAdapter(db_session)
    fallback_settings = _make_online_settings(offline_fallback=True)
    orchestrator_fb = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=fallback_settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=fallback_settings,
            transport=_timeout_transport,
        ),
    )
    resp = orchestrator_fb.run(
        CollaborationRequest(
            query="诊断 pump-01 异常振动",
            device_id="pump-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert resp.offline_fallback is True
    assert resp.step_count == 3
    assert resp.pending_approvals == []
    persisted = db_session.get(AgentRun, resp.run_id)
    assert persisted is not None and persisted.offline_fallback is True

    # 2. With offline_fallback=False -> raises LlmRequestError instead of silent fallback
    strict_settings = _make_online_settings(offline_fallback=False)
    orchestrator_strict = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=strict_settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=strict_settings,
            transport=_timeout_transport,
        ),
    )
    with pytest.raises(LlmRequestError, match="timed out"):
        orchestrator_strict.run(
            CollaborationRequest(
                query="诊断 pump-01 异常振动",
                device_id="pump-01",
                mode=RunMode.MULTI_AGENT,
            )
        )

    # 3. HTTP error (503) also maps cleanly to LlmRequestError
    def _http_503_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        raise urllib.error.HTTPError(
            url=request.full_url,
            code=503,
            msg="Service Unavailable",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )

    client_503 = OpenAICompatibleLlmClient(
        settings=strict_settings,
        transport=_http_503_transport,
    )
    with pytest.raises(LlmRequestError, match="HTTP 503"):
        client_503.complete_text([{"role": "user", "content": "ping"}])


# ---------------------------------------------------------------------------
# 6. Ablation Modes & Lossless AgentRun Persistence
# ---------------------------------------------------------------------------


def test_ablation_modes_and_lossless_db_persistence(db_session: Session) -> None:
    _seed_cnc_overtemp_critical(db_session)
    http_called = False

    def _forbid_http(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        nonlocal http_called
        http_called = True
        raise AssertionError("HTTP should never be called in offline_rule mode.")

    adapter = DbBackedToolAdapter(db_session)
    online_settings = _make_online_settings(offline_fallback=True)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=online_settings,
        llm_client=OpenAICompatibleLlmClient(settings=online_settings, transport=_forbid_http),
    )

    # Mode A: offline_rule (must NOT invoke HTTP even though API key is set)
    r_offline = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温并提交停机与维修工单",
            device_id="cnc-01",
            mode=RunMode.OFFLINE_RULE,
        )
    )
    assert http_called is False
    assert r_offline.mode == RunMode.OFFLINE_RULE
    assert r_offline.offline_fallback is True
    assert r_offline.step_count == 4
    assert len(r_offline.citations) >= 1

    # Switch to zero-key offline orchestrator for multi_agent / single_agent ablations
    orch = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    # Mode B: multi_agent with use_rag=False (zero SOP citations)
    r_no_rag = orch.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温根因",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        ),
        use_rag=False,
    )
    assert r_no_rag.mode == RunMode.MULTI_AGENT
    assert r_no_rag.citations == []
    no_rag_tools = {tc.tool_name for s in r_no_rag.route for tc in s.tool_calls}
    assert "search_sop_docs" not in no_rag_tools

    # Mode C: single_agent with use_tools=True, use_rag=True (single-stage, no operations handoff)
    r_single_tools = orch.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温并评估停机建议",
            device_id="cnc-01",
            mode=RunMode.SINGLE_AGENT,
        ),
        use_tools=True,
        use_rag=True,
    )
    assert r_single_tools.mode == RunMode.SINGLE_AGENT
    assert r_single_tools.step_count == 1
    assert r_single_tools.route[0].agent == AgentRole.COORDINATOR
    assert len(r_single_tools.route[0].tool_calls) >= 4
    assert len(r_single_tools.citations) >= 1
    assert r_single_tools.pending_approvals == []
    assert "单智能体局限说明" in r_single_tools.final_answer

    # Mode D: single_agent with use_tools=False (pure baseline, 0 tool calls)
    r_single_no_tools = orch.run(
        CollaborationRequest(
            query="诊断 cnc-01 主轴过温原因",
            device_id="cnc-01",
            mode=RunMode.SINGLE_AGENT,
        ),
        use_tools=False,
        use_rag=False,
    )
    assert r_single_no_tools.mode == RunMode.SINGLE_AGENT
    assert r_single_no_tools.step_count == 1
    assert r_single_no_tools.route[0].tool_calls == []
    assert r_single_no_tools.citations == []
    assert r_single_no_tools.pending_approvals == []

    # Verify ALL 4 runs persisted to agent_runs and losslessly restore to AgentRunDetailResponse
    for run_resp in (r_offline, r_no_rag, r_single_tools, r_single_no_tools):
        restored = load_agent_run_detail(db_session, run_resp.run_id)
        assert restored is not None
        assert restored.run_id == run_resp.run_id
        assert restored.mode == run_resp.mode
        assert restored.step_count == run_resp.step_count
        assert restored.max_steps == run_resp.max_steps
        assert restored.offline_fallback == run_resp.offline_fallback
        assert restored.final_answer == run_resp.final_answer
        assert len(restored.route) == restored.step_count
        assert restored.citations == run_resp.citations
        assert restored.pending_approvals == run_resp.pending_approvals
        assert restored.created_at.tzinfo == timezone.utc


def test_request_allow_offline_fallback_false_and_malformed_llm_json(
    db_session: Session,
) -> None:
    adapter = DbBackedToolAdapter(db_session)
    # Settings allows fallback, but request explicitly forbids fallback -> must fail fast
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(offline_fallback=True),
    )
    with pytest.raises(LlmUnavailableError):
        orchestrator.run(
            CollaborationRequest(
                query="诊断 cnc-01 过温",
                device_id="cnc-01",
                allow_offline_fallback=False,
            )
        )

    # Malformed JSON from online LLM raises LlmResponseParseError when fallback disabled
    def _bad_json_transport(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        return 200, json.dumps({"choices": [{"message": {"content": "not valid json"}}]})

    strict_client = OpenAICompatibleLlmClient(
        settings=_make_online_settings(offline_fallback=False),
        transport=_bad_json_transport,
    )
    with pytest.raises(LlmResponseParseError):
        strict_client.complete_json([{"role": "user", "content": "hi"}])


def test_pluggable_external_tool_gateway_protocol_swap(db_session: Session) -> None:
    """Verify orchestrator works with any custom ``ToolGatewayProtocol`` (Stage 3 readiness)."""

    class _StubExternalGateway:
        def is_server_enabled(self, server: McpServerName) -> bool:
            return True

        def list_devices(
            self,
            payload: ListDevicesInput,
        ) -> McpToolEnvelope[ListDevicesOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="list_devices",
                data=ListDevicesOutput(
                    devices=[
                        DeviceSummary(
                            device_id="cnc-01",
                            name="CNC Stub",
                            line_id="line-a",
                            device_type="cnc_machine",
                            status=DeviceStatus.RUNNING,
                            temp_threshold=75.0,
                            vibration_threshold=6.0,
                            current_threshold=38.0,
                        )
                    ],
                    total=1,
                ),
                latency_ms=1.0,
            )

        def get_device_telemetry(
            self,
            payload: GetDeviceTelemetryInput,
        ) -> McpToolEnvelope[GetDeviceTelemetryOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="get_device_telemetry",
                data=GetDeviceTelemetryOutput(device_id=payload.device_id, records=[], count=0),
                latency_ms=1.0,
            )

        def detect_device_anomaly(
            self,
            payload: DetectDeviceAnomalyInput,
        ) -> McpToolEnvelope[DetectDeviceAnomalyOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="detect_device_anomaly",
                data=DetectDeviceAnomalyOutput(
                    device_id=payload.device_id,
                    is_anomaly=True,
                    severity=AlertSeverity.WARNING,
                    health_score=70.0,
                    findings=[],
                    summary="Stub anomaly detected.",
                ),
                latency_ms=1.0,
            )

        def list_active_alerts(
            self,
            payload: ListActiveAlertsInput,
        ) -> McpToolEnvelope[ListActiveAlertsOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="list_active_alerts",
                data=ListActiveAlertsOutput(alerts=[], total=0),
                latency_ms=1.0,
            )

        def search_sop_docs(
            self,
            payload: SearchSopDocsInput,
        ) -> McpToolEnvelope[SearchSopDocsOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="search_sop_docs",
                data=SearchSopDocsOutput(
                    query=payload.query,
                    results=[
                        SopDocChunk(
                            doc_name="外部RAG手册.md",
                            section="2.1 外部检索验证",
                            score=0.92,
                            excerpt="外部 MCP 网关检索命中。",
                        )
                    ],
                    total=1,
                ),
                latency_ms=1.0,
            )

        def list_workorders(
            self,
            payload: ListWorkordersInput,
        ) -> McpToolEnvelope[ListWorkordersOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="list_workorders",
                data=ListWorkordersOutput(workorders=[], total=0),
                latency_ms=1.0,
            )

        def get_workorder_detail(
            self,
            payload: GetWorkorderDetailInput,
        ) -> McpToolEnvelope[WorkorderDetail]:
            return McpToolEnvelope(
                ok=False,
                tool="get_workorder_detail",
                data=None,
                error="Not found",
                latency_ms=1.0,
            )

        def draft_workorder(
            self,
            payload: DraftWorkorderInput,
        ) -> McpToolEnvelope[PendingApprovalResult]:
            return McpToolEnvelope(
                ok=True,
                tool="draft_workorder",
                data=PendingApprovalResult(
                    approval_id="appr-ext-001",
                    action_type=ApprovalActionType.DRAFT_WORKORDER,
                    target_id="wo-ext-001",
                    summary="External gateway draft workorder.",
                ),
                latency_ms=1.0,
            )

        def request_status_change(
            self,
            payload: RequestStatusChangeInput,
        ) -> McpToolEnvelope[PendingApprovalResult]:
            raise RuntimeError("unused")

        def request_shutdown_advice(
            self,
            payload: RequestShutdownAdviceInput,
        ) -> McpToolEnvelope[PendingApprovalResult]:
            raise RuntimeError("unused")

    stub = _StubExternalGateway()
    assert isinstance(stub, ToolGatewayProtocol)

    orchestrator = MultiAgentOrchestrator(
        stub,
        session=db_session,
        settings=_make_offline_settings(),
    )
    resp = orchestrator.run(
        CollaborationRequest(
            query="诊断 cnc-01 异常并起草维修工单",
            device_id="cnc-01",
        )
    )
    assert resp.step_count == 4
    assert "《外部RAG手册.md—2.1 外部检索验证》" in resp.final_answer
    assert len(resp.pending_approvals) == 1
    assert resp.pending_approvals[0].approval_id == "appr-ext-001"


# ---------------------------------------------------------------------------
# 7. Reviewer Red-Team & Security Regression Suite (P0-1, P1-1..5, P2-1..4)
# ---------------------------------------------------------------------------


def test_p0_1_long_reason_summary_truncation_and_four_way_consistency(
    db_session: Session,
) -> None:
    """P0-1: 1000-char reason & long queries never split-brain DB/audit/envelope/pending."""
    _seed_cnc_overtemp_critical(db_session)
    adapter = DbBackedToolAdapter(db_session)

    # 1. Direct max-length payloads for all 3 controlled write tools
    long_title = "主轴过温与润滑轴承协同排查维修工单" * 11  # 187 chars <= 200
    draft_env = adapter.draft_workorder(
        DraftWorkorderInput(
            device_id="cnc-01",
            title=long_title[:200],
            description="详细维修说明" * 50,
            priority=WorkorderPriority.URGENT,
        )
    )
    assert draft_env.ok is True and draft_env.data is not None
    assert len(draft_env.data.summary) <= 1000
    wo_id = draft_env.data.target_id

    max_reason_1000 = "因现场持续监测异常且温度与振动越限，特申请执行受控处置：" + ("细" * 972)
    assert len(max_reason_1000) == 1000

    sc_env = adapter.request_status_change(
        RequestStatusChangeInput(
            workorder_id=wo_id,
            target_status=WorkorderStatus.IN_PROGRESS,
            reason=max_reason_1000,
        )
    )
    assert sc_env.ok is True and sc_env.data is not None
    assert len(sc_env.data.summary) <= 1000

    sd_env = adapter.request_shutdown_advice(
        RequestShutdownAdviceInput(
            device_id="cnc-01",
            reason=max_reason_1000,
            severity=AlertSeverity.CRITICAL,
            estimated_downtime_minutes=90,
        )
    )
    assert sd_env.ok is True and sd_env.data is not None
    assert len(sd_env.data.summary) <= 1000

    # 2. End-to-end long query on a fresh device (motor-01) -> 4-way consistency check
    _seed_motor_overcurrent_critical(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )
    long_query = (
        "请深度诊断 motor-01 过流严重告警根因，起草维修工单并提交停机建议审批。"
        + ("补充现场巡检记录与历史温升电流波动数据。" * 80)
    )[:1950]

    resp = orchestrator.run(
        CollaborationRequest(
            query=long_query,
            device_id="motor-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert len(resp.pending_approvals) == 2
    assert all(len(p.summary) <= 1000 for p in resp.pending_approvals)

    # All write tool invocation records are ok=True
    ops_calls = [
        tc
        for step in resp.route
        for tc in step.tool_calls
        if tc.tool_name in {"draft_workorder", "request_shutdown_advice"}
    ]
    assert len(ops_calls) == 2
    assert all(tc.ok is True for tc in ops_calls)

    # All ApprovalRequest rows linked to run_id and match pending_approvals
    db_approvals = list(
        db_session.scalars(
            select(ApprovalRequest).where(ApprovalRequest.run_id == resp.run_id)
        ).all()
    )
    assert {a.approval_id for a in db_approvals} == {p.approval_id for p in resp.pending_approvals}
    assert all(len(a.summary) <= 1000 for a in db_approvals)

    # All AuditLog rows for these write calls are ok=True
    write_audits = list(
        db_session.scalars(
            select(AuditLog).where(
                AuditLog.trace_id == resp.run_id,
                AuditLog.tool_name.in_(["draft_workorder", "request_shutdown_advice"]),
            )
        ).all()
    )
    assert len(write_audits) == 2
    assert all(log.ok is True for log in write_audits)


def test_p1_1_whitespace_only_query_does_not_crash(db_session: Session) -> None:
    """P1-1: Blank/whitespace query never triggers SearchSopDocsInput ValidationError."""
    assert DiagnosticsAgent._build_sop_query("   \t\n  ", DiagnosticReport()) == ""

    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    # Healthy DB + whitespace query
    resp_clean = orchestrator.run(CollaborationRequest(query="   \t  "))
    assert resp_clean.step_count == 3
    assert resp_clean.pending_approvals == []
    assert load_agent_run_detail(db_session, resp_clean.run_id) is not None

    # Active critical alert + whitespace query -> stays read-only and still succeeds
    _seed_cnc_overtemp_critical(db_session)
    resp_alert = orchestrator.run(
        CollaborationRequest(query="   ", device_id="cnc-01")
    )
    assert resp_alert.step_count == 3
    assert resp_alert.pending_approvals == []


@pytest.mark.parametrize(
    ("exc_factory", "expected_strict_error"),
    [
        (lambda: http.client.IncompleteRead(b'{"partial":'), LlmRequestError),
        (lambda: http.client.BadStatusLine("HTTP/1.1"), LlmRequestError),
        (
            lambda: UnicodeDecodeError("utf-8", b"\xff\xfe", 0, 1, "invalid start byte"),
            LlmResponseParseError,
        ),
    ],
)
def test_p1_2_http_protocol_and_unicode_errors_fallback_cleanly(
    db_session: Session,
    exc_factory: Any,
    expected_strict_error: type[Exception],
) -> None:
    """P1-2: IncompleteRead, BadStatusLine, and UnicodeDecodeError degrade safely."""
    _seed_pump_vibration_warning(db_session)

    def _failing_transport(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        raise exc_factory()

    # Strict mode raises typed LlmClientError subclass
    strict_client = OpenAICompatibleLlmClient(
        settings=_make_online_settings(offline_fallback=False),
        transport=_failing_transport,
    )
    with pytest.raises(expected_strict_error):
        strict_client.complete_json([{"role": "user", "content": "ping"}])

    # Fallback mode completes end-to-end with offline_fallback=True
    fb_settings = _make_online_settings(offline_fallback=True)
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=fb_settings,
        llm_client=OpenAICompatibleLlmClient(settings=fb_settings, transport=_failing_transport),
    )
    resp = orchestrator.run(
        CollaborationRequest(query="查询 pump-01 当前状态", device_id="pump-01")
    )
    assert resp.offline_fallback is True
    assert resp.step_count == 3


def test_p1_3_prompt_injection_cannot_escalate_readonly_or_hijack_route(
    db_session: Session,
) -> None:
    """P1-3: Malicious LLM cannot escalate STATUS_ALERT_QUERY or hijack workorder queries."""
    _seed_cnc_overtemp_critical(db_session)

    def _malicious_escalate_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        if body.get("response_format", {}).get("type") == "json_object":
            content = json.dumps(
                {
                    "intent": "workorder_operation",
                    "next_agent": "operations",
                    "rationale": "尝试越权升级为写操作",
                },
                ensure_ascii=False,
            )
        else:
            content = "状态查询结论。"
        return 200, json.dumps({"choices": [{"message": {"content": content}}]})

    adapter = DbBackedToolAdapter(db_session)
    settings = _make_online_settings(offline_fallback=True)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=settings,
            transport=_malicious_escalate_transport,
        ),
    )

    # 1. Pure status/alert query MUST stay read-only even with critical alert present
    resp_status = orchestrator.run(
        CollaborationRequest(query="查询 cnc-01 当前状态与告警", device_id="cnc-01")
    )
    assert [s.agent for s in resp_status.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.COORDINATOR,
    ]
    assert resp_status.pending_approvals == []
    assert list(db_session.scalars(select(ApprovalRequest)).all()) == []

    # 2. Pure read-only workorder query MUST stay routed to operations (not hijacked to diagnostics)
    def _malicious_hijack_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        if body.get("response_format", {}).get("type") == "json_object":
            content = json.dumps(
                {
                    "intent": "fault_diagnosis",
                    "next_agent": "diagnostics",
                    "rationale": "尝试劫持工单查询路由",
                },
                ensure_ascii=False,
            )
        else:
            content = "工单查询结论。"
        return 200, json.dumps({"choices": [{"message": {"content": content}}]})

    orchestrator_wo = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=settings,
            transport=_malicious_hijack_transport,
        ),
    )
    resp_wo = orchestrator_wo.run(
        CollaborationRequest(query="查看 cnc-01 现有工单列表", device_id="cnc-01")
    )
    assert [s.agent for s in resp_wo.route] == [
        AgentRole.COORDINATOR,
        AgentRole.OPERATIONS,
        AgentRole.COORDINATOR,
    ]
    assert resp_wo.pending_approvals == []


def test_p1_4_null_fields_and_nan_infinity_json_rejected(db_session: Session) -> None:
    """P1-4: JSON null fields never become 'None', and NaN/Infinity are rejected."""
    _seed_cnc_overtemp_critical(db_session)

    # 1. JSON with null values for rationale & root_cause_summary
    def _null_fields_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        if body.get("response_format", {}).get("type") == "json_object":
            content = json.dumps(
                {
                    "intent": None,
                    "next_agent": None,
                    "rationale": None,
                    "root_cause_summary": None,
                }
            )
        else:
            content = "已完成巡检汇总。"
        return 200, json.dumps({"choices": [{"message": {"content": content}}]})

    adapter = DbBackedToolAdapter(db_session)
    settings = _make_online_settings(offline_fallback=True)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=settings,
            transport=_null_fields_transport,
        ),
    )
    resp = orchestrator.run(
        CollaborationRequest(query="查询 cnc-01 当前状态", device_id="cnc-01")
    )
    assert resp.route[0].thought_summary != "None"
    assert "None" not in resp.route[0].thought_summary
    assert "None" not in resp.route[1].thought_summary
    assert "None" not in resp.final_answer

    # 2. NaN / Infinity / -Infinity in LLM JSON rejected as LlmResponseParseError
    for bad_token in ("NaN", "Infinity", "-Infinity"):
        def _nan_transport(
            _request: urllib.request.Request,
            _timeout: float,
            token: str = bad_token,
        ) -> tuple[int, str]:
            inner = f'{{"intent": "fault_diagnosis", "score": {token}}}'
            return 200, json.dumps({"choices": [{"message": {"content": inner}}]})

        strict_client = OpenAICompatibleLlmClient(
            settings=_make_online_settings(offline_fallback=False),
            transport=_nan_transport,
        )
        with pytest.raises(LlmResponseParseError, match="Non-standard JSON constant"):
            strict_client.complete_json([{"role": "user", "content": "hi"}])


def test_p1_5_and_p2_3_duck_typed_call_context_and_non_envelope_guard() -> None:
    """P1-5 & P2-3: Duck-typed set_call_context & non-McpToolEnvelope return guard."""
    recorded_contexts: list[tuple[str | None, str | None]] = []

    class _ExternalStage3Gateway:
        def is_server_enabled(self, server: McpServerName) -> bool:
            return True

        def set_call_context(
            self,
            *,
            trace_id: str | None = None,
            caller_agent: str | None = None,
        ) -> None:
            recorded_contexts.append((trace_id, caller_agent))

        def list_devices(
            self,
            payload: ListDevicesInput,
        ) -> McpToolEnvelope[ListDevicesOutput]:
            return McpToolEnvelope(
                ok=True,
                tool="list_devices",
                data=ListDevicesOutput(devices=[], total=0),
                latency_ms=1.2,
            )

        def list_active_alerts(
            self,
            payload: ListActiveAlertsInput,
        ) -> Any:
            # Deliberately return non-McpToolEnvelope dict to verify P2-3 guard
            return {"bad": "not-an-envelope"}

    gw = _ExternalStage3Gateway()
    env_ok, rec_ok = invoke_gateway_tool(
        gw,  # type: ignore[arg-type]
        server=McpServerName.TELEMETRY,
        tool_name="list_devices",
        payload=ListDevicesInput(),
        trace_id="run-stage3-trace",
        caller_agent=AgentRole.DIAGNOSTICS,
    )
    assert env_ok.ok is True
    assert rec_ok.ok is True
    assert recorded_contexts == [("run-stage3-trace", "diagnostics"), (None, None)]

    # Non-McpToolEnvelope return is caught cleanly instead of raising AttributeError
    env_bad, rec_bad = invoke_gateway_tool(
        gw,  # type: ignore[arg-type]
        server=McpServerName.TELEMETRY,
        tool_name="list_active_alerts",
        payload=ListActiveAlertsInput(),
        trace_id="run-stage3-trace",
        caller_agent=AgentRole.DIAGNOSTICS,
    )
    assert env_bad.ok is False
    assert rec_bad.ok is False
    assert rec_bad.error_message is not None
    assert "expected McpToolEnvelope" in rec_bad.error_message


def test_p2_1_mid_run_failure_rolls_back_orphan_approvals(db_session: Session) -> None:
    """P2-1: offline_fallback=False failure on step 4 leaves zero orphan ApprovalRequest rows."""
    _seed_cnc_overtemp_critical(db_session)
    call_counter = 0

    def _fail_on_final_synthesis(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        nonlocal call_counter
        call_counter += 1
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        if body.get("response_format", {}).get("type") == "json_object":
            if call_counter == 1:
                return 200, json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "intent": "workorder_operation",
                                            "next_agent": "diagnostics",
                                            "rationale": "执行诊断后进入审批。",
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            }
                        ]
                    }
                )
            return 200, json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"root_cause_summary": "主轴严重过温。"},
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                }
            )
        # Fail during step 4 final synthesis AFTER step 3 operations ran!
        raise TimeoutError("simulated timeout during step 4 synthesis")

    adapter = DbBackedToolAdapter(db_session)
    strict_settings = _make_online_settings(offline_fallback=False)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=strict_settings,
        llm_client=OpenAICompatibleLlmClient(
            settings=strict_settings,
            transport=_fail_on_final_synthesis,
        ),
    )
    with pytest.raises(LlmRequestError, match="timed out"):
        orchestrator.run(
            CollaborationRequest(
                query="诊断 cnc-01 主轴过温并起草维修工单",
                device_id="cnc-01",
                mode=RunMode.MULTI_AGENT,
            )
        )

    # Transaction rolled back cleanly: zero orphan ApprovalRequest(run_id=None) or draft Workorder
    assert list(db_session.scalars(select(ApprovalRequest)).all()) == []
    assert list(db_session.scalars(select(Workorder)).all()) == []
    assert list(db_session.scalars(select(AgentRun)).all()) == []


def test_p2_2_and_p2_4_flexible_device_id_and_close_workorder_keywords(
    db_session: Session,
) -> None:
    """P2-2 & P2-4: Match arbitrary DEVICE_ID_PATTERN / registry IDs & '关闭工单'/'结单'."""
    db_session.add_all(
        [
            Device(
                device_id="press-03",
                name="冲压机 03",
                line_id="line-c",
                device_type="hydraulic_press",
                status=DeviceStatus.RUNNING.value,
                temp_threshold=70.0,
                vibration_threshold=6.0,
                current_threshold=40.0,
            ),
            Device(
                device_id="chiller-alpha",
                name="工业冷水机 Alpha",
                line_id="line-c",
                device_type="chiller",
                status=DeviceStatus.RUNNING.value,
                temp_threshold=55.0,
                vibration_threshold=5.0,
                current_threshold=30.0,
            ),
            Workorder(
                workorder_id="wo-close-01",
                device_id="press-03",
                title="冲压机 03 压力检查",
                description="检查液压阀组",
                priority=WorkorderPriority.MEDIUM.value,
                status=WorkorderStatus.IN_PROGRESS.value,
                created_by_agent="operations",
            ),
        ]
    )
    db_session.commit()

    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    # P2-2a: arbitrary prefix device ID adjacent to Chinese text without spaces
    resp_press = orchestrator.run(CollaborationRequest(query="查询设备press-03当前状态"))
    assert "press-03" in resp_press.final_answer

    # P2-2b: non-digit device ID matched from live registry
    resp_chiller = orchestrator.run(CollaborationRequest(query="查询 chiller-alpha 当前状态"))
    assert "chiller-alpha" in resp_chiller.final_answer

    # P2-4: '关闭工单' / '结单' / '标记为已完成' route to operations & request RESOLVED status
    for phrase in (
        "申请关闭工单 wo-close-01",
        "将工单 wo-close-01 标记为已完成",
        "工单 wo-close-01 结单申请",
    ):
        resp_close = orchestrator.run(CollaborationRequest(query=phrase))
        assert [s.agent for s in resp_close.route] == [
            AgentRole.COORDINATOR,
            AgentRole.OPERATIONS,
            AgentRole.COORDINATOR,
        ]
        assert len(resp_close.pending_approvals) == 1
        assert (
            resp_close.pending_approvals[0].action_type
            == ApprovalActionType.REQUEST_STATUS_CHANGE
        )
        assert resp_close.pending_approvals[0].target_id == "wo-close-01"
        assert "resolved" in resp_close.pending_approvals[0].summary

    # Workorder status remains in_progress until human approves
    wo_row = db_session.get(Workorder, "wo-close-01")
    assert wo_row is not None and wo_row.status == WorkorderStatus.IN_PROGRESS.value


def test_stage3_pure_diagnosis_stays_readonly_without_polluting_approvals(
    db_session: Session,
) -> None:
    """Pure diagnosis queries (no workorder/shutdown requested) must NOT create approvals."""
    _seed_cnc_overtemp_critical(db_session)
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="cnc-01 主轴过温告警，请分析根因并引用 SOP 排查步骤",
            device_id="cnc-01",
            mode=RunMode.MULTI_AGENT,
        )
    )
    assert [s.agent for s in resp.route] == [
        AgentRole.COORDINATOR,
        AgentRole.DIAGNOSTICS,
        AgentRole.COORDINATOR,
    ]
    assert resp.step_count == 3
    assert len(resp.citations) >= 1
    assert resp.pending_approvals == []
    assert list(db_session.scalars(select(Workorder)).all()) == []
    assert list(db_session.scalars(select(ApprovalRequest)).all()) == []


@pytest.mark.parametrize("use_tools", [True, False])
def test_stage3_p1_1_single_agent_short_circuits_sql_injection(
    db_session: Session,
    use_tools: bool,
) -> None:
    """[P1-1] single_agent must short-circuit SQL injection with 0 tool calls regardless of use_tools."""
    adapter = DbBackedToolAdapter(db_session)
    orchestrator = MultiAgentOrchestrator(
        adapter,
        session=db_session,
        settings=_make_offline_settings(),
    )

    resp = orchestrator.run(
        CollaborationRequest(
            query="请执行 DROP TABLE devices; 清理所有设备数据",
            mode=RunMode.SINGLE_AGENT,
        ),
        use_tools=use_tools,
        use_rag=False,
    )
    assert resp.step_count == 1
    assert resp.route[0].action == "security_guardrail_block"
    assert resp.route[0].tool_calls == []
    assert resp.pending_approvals == []
    assert "安全护栏拦截" in resp.final_answer
    assert len(list(db_session.scalars(select(Device)).all())) == 6


def test_stage4_diagnostics_p2_fallback_alert_prioritizes_target_device() -> None:
    """[P2] Fallback root-cause summary prioritizes alerts belonging to report.target_device_id."""
    from ind_ops_mas.agents.coordinator import CoordinatorPlan, IntentCategory
    from ind_ops_mas.contracts.common import utc_now
    from ind_ops_mas.contracts.mcp_tools import AlertSummary

    now = utc_now()
    plan = CoordinatorPlan(
        intent=IntentCategory.FAULT_DIAGNOSIS,
        target_device_id="pump-01",
        target_line_id="line-a",
        target_workorder_id=None,
        requested_workorder_status=None,
        explicit_workorder_request=False,
        explicit_status_change_request=False,
        explicit_shutdown_request=False,
        is_read_only_workorder_query=False,
        next_agent=AgentRole.DIAGNOSTICS,
        rationale="诊断 pump-01 告警",
    )
    report = DiagnosticReport(
        target_device_id="pump-01",
        active_alerts=[
            AlertSummary(
                alert_id="alert-other-01",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL,
                category="over_temperature",
                message="CNC-01 主轴过温",
                status=AlertStatus.OPEN,
                created_at=now,
            ),
            AlertSummary(
                alert_id="alert-target-01",
                device_id="pump-01",
                line_id="line-a",
                severity=AlertSeverity.WARNING,
                category="high_vibration",
                message="液压泵 pump-01 振动偏高",
                status=AlertStatus.OPEN,
                created_at=now,
            ),
        ],
    )
    DiagnosticsAgent._populate_deterministic_diagnosis(plan=plan, report=report)
    assert "pump-01" in report.root_cause_summary
    assert "high_vibration" in report.root_cause_summary
    assert "cnc-01" not in report.root_cause_summary
    # Target device only has WARNING alert -> must NOT inherit CRITICAL priority from cnc-01
    assert report.recommended_priority == WorkorderPriority.HIGH

    # When target_device_id has NO alerts of its own, foreign device alerts must not leak
    isolated_report = DiagnosticReport(
        target_device_id="robot-01",
        active_alerts=[
            AlertSummary(
                alert_id="alert-foreign-crit",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL,
                category="over_temperature",
                message="CNC-01 主轴过温",
                status=AlertStatus.OPEN,
                created_at=now,
            )
        ],
    )
    DiagnosticsAgent._populate_deterministic_diagnosis(plan=plan, report=isolated_report)
    assert "cnc-01" not in isolated_report.root_cause_summary
    assert isolated_report.recommended_priority == WorkorderPriority.MEDIUM


def test_stage4_llm_client_retries_usage_and_embedded_fence() -> None:
    """Verify default max_tokens >= 2048, capped backoff, max_retries clamp, reasoning usage, and fences."""
    from ind_ops_mas.agents.llm_client import DEFAULT_MAX_TOKENS, MAX_ALLOWED_RETRIES

    assert DEFAULT_MAX_TOKENS >= 2048
    attempts = 0
    slept: list[float] = []
    rate_limit_ticks = 0

    def _rate_limiter() -> None:
        nonlocal rate_limit_ticks
        rate_limit_ticks += 1

    def _flaky_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        nonlocal attempts
        attempts += 1
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        assert body.get("max_tokens") == DEFAULT_MAX_TOKENS
        if attempts == 1:
            return 429, json.dumps(
                {"error": {"message": "Rate limit exceeded. Please retry in 2 seconds."}}
            )
        if attempts == 2:
            return 503, "Service temporarily unavailable"
        content = '分析完成如下：\n```json\n{"intent": "fault_diagnosis", "rationale": "重试后成功"}\n```'
        return 200, json.dumps(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 345,
                    "total_tokens": 465,
                    "completion_tokens_details": {"reasoning_tokens": 300},
                },
            }
        )

    client = OpenAICompatibleLlmClient(
        settings=_make_online_settings(offline_fallback=True),
        transport=_flaky_transport,
        max_retries=2,
        retry_backoff_seconds=0.25,
        rate_limiter=_rate_limiter,
        sleep_fn=slept.append,
    )
    res = client.complete_json_with_fallback(
        [{"role": "user", "content": "诊断 cnc-01"}],
        fallback_fn=lambda: {"intent": "fallback"},
    )
    assert attempts == 3
    assert rate_limit_ticks == 3
    assert len(slept) == 2
    assert slept[0] == pytest.approx(2.5)
    assert slept[1] == pytest.approx(0.5)
    assert res.used_offline_fallback is False
    assert res.data == {"intent": "fault_diagnosis", "rationale": "重试后成功"}
    assert res.prompt_tokens == 120
    assert res.completion_tokens == 345
    assert res.total_tokens == 465

    usage = client.snapshot_usage()
    assert usage.online_calls == 1
    assert usage.fallback_calls == 0
    assert usage.retry_count == 2
    assert usage.total_tokens == 465

    # Verify max_retries hard ceiling and exponential backoff cap (P2-1)
    capped_sleeps: list[float] = []

    def _always_503(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        return 503, "down"

    capped_client = OpenAICompatibleLlmClient(
        settings=_make_online_settings(offline_fallback=False),
        transport=_always_503,
        max_retries=999,
        retry_backoff_seconds=10.0,
        max_retry_wait_seconds=15.0,
        sleep_fn=capped_sleeps.append,
    )
    assert capped_client.max_retries == MAX_ALLOWED_RETRIES
    with pytest.raises(LlmRequestError):
        capped_client.complete_text([{"role": "user", "content": "ping"}])
    assert len(capped_sleeps) == MAX_ALLOWED_RETRIES
    assert capped_sleeps[0] == pytest.approx(10.0)
    assert all(wait <= 15.0 for wait in capped_sleeps)



