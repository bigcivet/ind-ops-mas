"""Tests for frozen MQTT, MCP tool, readonly SQL, Multi-Agent, and Web API contracts."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from ind_ops_mas.contracts import (
    API_ROUTES,
    MAX_AGENT_STEPS,
    MCP_TOOL_CATALOG,
    AgentRole,
    AgentRunDetailResponse,
    AgentRunListResponse,
    AgentRunSummary,
    AgentStepTrace,
    AlertEventPayload,
    AlertItem,
    AlertListResponse,
    AlertSeverity,
    AlertStatus,
    AlertSummary,
    AnomalyMetricFinding,
    ApprovalActionType,
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalItem,
    ApprovalListResponse,
    ApprovalStatus,
    CollaborationRequest,
    CollaborationResponse,
    CollaborationState,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DeviceItem,
    DeviceListResponse,
    DeviceStatus,
    DeviceStatusPayload,
    DeviceSummary,
    DeviceTelemetryResponse,
    DraftWorkorderInput,
    GetDeviceTelemetryInput,
    GetDeviceTelemetryOutput,
    GetWorkorderDetailInput,
    HealthResponse,
    ListActiveAlertsInput,
    ListActiveAlertsOutput,
    ListDevicesInput,
    ListDevicesOutput,
    ListWorkordersInput,
    ListWorkordersOutput,
    MaxStepsExceededError,
    McpAccessMode,
    McpServerListResponse,
    McpServerName,
    McpServerStatusItem,
    McpServerToggleRequest,
    McpServerToggleResponse,
    McpToolEnvelope,
    MqttChannel,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    RunMode,
    SearchSopDocsInput,
    SearchSopDocsOutput,
    SopDocChunk,
    SqlGuardrailError,
    TelemetryPayload,
    TelemetryPoint,
    ToolInvocationRecord,
    WorkorderDetail,
    WorkorderPriority,
    WorkorderStatus,
    WorkorderSummary,
    build_mqtt_topic,
    parse_mqtt_topic,
    utc_now,
    validate_readonly_sql,
)

# ---------------------------------------------------------------------------
# 1. MQTT Topics & Payloads
# ---------------------------------------------------------------------------


def test_mqtt_topic_build_and_parse_roundtrip() -> None:
    for channel in (MqttChannel.TELEMETRY, MqttChannel.STATUS, MqttChannel.ALERT):
        topic = build_mqtt_topic("line-a", "cnc-01", channel)
        assert topic == f"factory/line-a/device/cnc-01/{channel.value}"
        parsed = parse_mqtt_topic(topic)
        assert parsed.line_id == "line-a"
        assert parsed.device_id == "cnc-01"
        assert parsed.channel == channel


@pytest.mark.parametrize(
    "bad_topic",
    [
        "",
        "factory/line-a/device/cnc-01/unknown",
        "factory/+/device/cnc-01/telemetry",
        "factory/line-a/device/#/telemetry",
        "wrong/line-a/device/cnc-01/telemetry",
        "factory/LINE_UPPER/device/cnc-01/telemetry",
        "factory/line-a/device/cnc-01/telemetry/extra",
    ],
)
def test_mqtt_topic_parse_rejects_invalid(bad_topic: str) -> None:
    with pytest.raises(ValueError):
        parse_mqtt_topic(bad_topic)


def test_mqtt_payload_validation_and_bounds() -> None:
    telemetry = TelemetryPayload(
        device_id="cnc-01",
        line_id="line-a",
        temperature=72.3,
        vibration=4.1,
        current=28.5,
        rpm=3000.0,
        health_score=89.0,
        is_anomaly=False,
    )
    assert TelemetryPayload.model_validate_json(telemetry.model_dump_json()) == telemetry

    status_payload = DeviceStatusPayload(
        device_id="cnc-01",
        line_id="line-a",
        status=DeviceStatus.WARNING,
        uptime_seconds=3600,
        message="Temperature trending upward.",
    )
    assert status_payload.status == DeviceStatus.WARNING

    alert_payload = AlertEventPayload(
        alert_id="alert-100",
        device_id="cnc-01",
        line_id="line-a",
        severity=AlertSeverity.CRITICAL,
        category="over_temperature",
        message="Temperature exceeded 75 C",
        metric_name="temperature",
        metric_value=86.2,
        threshold_value=75.0,
    )
    assert alert_payload.severity == AlertSeverity.CRITICAL

    # Out-of-bounds physical values & invalid device IDs must be rejected
    with pytest.raises(ValidationError):
        TelemetryPayload(
            device_id="cnc-01",
            line_id="line-a",
            temperature=350.0,
            vibration=4.0,
            current=20.0,
            rpm=1500.0,
            health_score=80.0,
        )
    with pytest.raises(ValidationError):
        TelemetryPayload(
            device_id="cnc-01",
            line_id="line-a",
            temperature=60.0,
            vibration=-0.5,
            current=20.0,
            rpm=1500.0,
            health_score=80.0,
        )
    with pytest.raises(ValidationError):
        TelemetryPayload(
            device_id="INVALID DEVICE!",
            line_id="line-a",
            temperature=60.0,
            vibration=1.0,
            current=20.0,
            rpm=1500.0,
            health_score=80.0,
        )
    with pytest.raises(ValidationError):
        TelemetryPayload(
            device_id="cnc-01",
            line_id="line-a",
            temperature=math.nan,
            vibration=1.0,
            current=20.0,
            rpm=1500.0,
            health_score=80.0,
        )


# ---------------------------------------------------------------------------
# 2. MCP Server Tool Contracts & Mandatory pending_approval Guardrail
# ---------------------------------------------------------------------------


def test_mcp_tool_envelope_consistency() -> None:
    ok_env = McpToolEnvelope[ListDevicesOutput](
        ok=True,
        tool="list_devices",
        data=ListDevicesOutput(devices=[], total=0),
        latency_ms=3.2,
    )
    assert ok_env.ok is True
    assert ok_env.error is None

    err_env = McpToolEnvelope[None](
        ok=False,
        tool="list_devices",
        data=None,
        error="Database unavailable",
        latency_ms=1.1,
    )
    assert err_env.ok is False

    with pytest.raises(ValidationError):
        McpToolEnvelope[None](ok=True, tool="list_devices", error="unexpected", latency_ms=1.0)
    with pytest.raises(ValidationError):
        McpToolEnvelope[None](ok=False, tool="list_devices", error=None, latency_ms=1.0)


def test_three_mcp_server_contracts_and_catalog() -> None:
    # telemetry-mcp
    _ = ListDevicesInput(line_id="line-a", status=DeviceStatus.RUNNING, limit=10)
    _ = ListDevicesOutput(
        devices=[
            DeviceSummary(
                device_id="cnc-01",
                name="CNC 01",
                line_id="line-a",
                device_type="cnc_machine",
                status=DeviceStatus.RUNNING,
                temp_threshold=75.0,
                vibration_threshold=6.0,
                current_threshold=38.0,
            )
        ],
        total=1,
    )
    _ = GetDeviceTelemetryInput(device_id="cnc-01", limit=20, only_anomalies=True)
    _ = GetDeviceTelemetryOutput(
        device_id="cnc-01",
        records=[
            TelemetryPoint(
                id=1,
                device_id="cnc-01",
                ts=utc_now(),
                temperature=81.2,
                vibration=6.8,
                current=40.1,
                rpm=3100.0,
                health_score=58.0,
                is_anomaly=True,
            )
        ],
        count=1,
    )
    _ = DetectDeviceAnomalyInput(device_id="cnc-01", window_size=10)
    _ = DetectDeviceAnomalyOutput(
        device_id="cnc-01",
        is_anomaly=True,
        severity=AlertSeverity.CRITICAL,
        health_score=58.0,
        findings=[
            AnomalyMetricFinding(
                metric="temperature",
                current_value=81.2,
                threshold=75.0,
                exceeded=True,
            )
        ],
        summary="Spindle temperature exceeded 75.0 C.",
    )
    _ = ListActiveAlertsInput(device_id="cnc-01", severity=AlertSeverity.CRITICAL)
    _ = ListActiveAlertsOutput(
        alerts=[
            AlertSummary(
                alert_id="alert-001",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL,
                category="over_temperature",
                message="Over temp",
                status=AlertStatus.OPEN,
                created_at=utc_now(),
            )
        ],
        total=1,
    )

    # knowledge-mcp (citation fields required)
    _ = SearchSopDocsInput(query="主轴过温处理流程", top_k=3, device_type="cnc_machine")
    chunk = SopDocChunk(
        doc_name="cnc_sop.md",
        section="3.2 过温处理",
        score=0.91,
        excerpt="检查冷却液流量并计划停机检修。",
    )
    sop_out = SearchSopDocsOutput(query="主轴过温处理流程", results=[chunk], total=1)
    assert sop_out.results[0].doc_name == "cnc_sop.md"
    assert sop_out.results[0].section == "3.2 过温处理"

    # workorder-mcp read-only
    _ = ListWorkordersInput(device_id="cnc-01", status=WorkorderStatus.PENDING_APPROVAL)
    now = utc_now()
    wo_summary = WorkorderSummary(
        workorder_id="wo-001",
        device_id="cnc-01",
        alert_id="alert-001",
        title="主轴检修",
        priority=WorkorderPriority.HIGH,
        status=WorkorderStatus.PENDING_APPROVAL,
        created_by_agent="operations",
        created_at=now,
        updated_at=now,
    )
    _ = ListWorkordersOutput(workorders=[wo_summary], total=1)
    _ = GetWorkorderDetailInput(workorder_id="wo-001")
    _ = WorkorderDetail(**wo_summary.model_dump(), description="详细维修方案")

    # workorder-mcp controlled write inputs
    _ = DraftWorkorderInput(
        device_id="cnc-01",
        title="主轴轴承润滑检查",
        description="依据 SOP 3.2 节进行主轴润滑与温升检查。",
        priority=WorkorderPriority.HIGH,
    )
    _ = RequestStatusChangeInput(
        workorder_id="wo-001",
        target_status=WorkorderStatus.IN_PROGRESS,
        reason="运维团队已到达现场。",
    )
    _ = RequestShutdownAdviceInput(
        device_id="cnc-01",
        reason="主轴持续超温且振动超限，建议立即停机保护。",
        severity=AlertSeverity.CRITICAL,
        estimated_downtime_minutes=45,
    )

    # Catalog check: 3 servers, 7 read-only tools, 3 controlled write tools
    servers = {spec.server for spec in MCP_TOOL_CATALOG}
    assert servers == {McpServerName.TELEMETRY, McpServerName.KNOWLEDGE, McpServerName.WORKORDER}
    write_tools = {
        spec.tool_name
        for spec in MCP_TOOL_CATALOG
        if spec.access_mode == McpAccessMode.WRITE_REQUIRES_APPROVAL
    }
    assert write_tools == {"draft_workorder", "request_status_change", "request_shutdown_advice"}


def test_pending_approval_result_cannot_bypass_human_approval() -> None:
    valid = PendingApprovalResult(
        approval_id="appr-001",
        action_type=ApprovalActionType.DRAFT_WORKORDER,
        target_id="cnc-01",
        summary="Draft workorder for cnc-01.",
    )
    assert valid.status == "pending_approval"
    assert valid.requires_human_approval is True

    with pytest.raises(ValidationError):
        PendingApprovalResult(
            status="approved",  # type: ignore[arg-type]
            approval_id="appr-002",
            action_type=ApprovalActionType.DRAFT_WORKORDER,
            target_id="cnc-01",
            summary="Attempt to bypass approval.",
        )

    with pytest.raises(ValidationError):
        PendingApprovalResult(
            approval_id="appr-003",
            requires_human_approval=False,  # type: ignore[arg-type]
            action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE,
            target_id="cnc-01",
            summary="Attempt to disable human approval.",
        )


# ---------------------------------------------------------------------------
# 3. Read-only SQL Security Guardrail
# ---------------------------------------------------------------------------


def test_validate_readonly_sql_allows_safe_queries_and_enforces_limit() -> None:
    assert (
        validate_readonly_sql("SELECT device_id, created_at, updated_at FROM devices;")
        == "SELECT device_id, created_at, updated_at FROM devices LIMIT 50"
    )
    assert (
        validate_readonly_sql("SELECT * FROM devices LIMIT 10")
        == "SELECT * FROM devices LIMIT 10"
    )
    assert (
        validate_readonly_sql("SELECT * FROM devices LIMIT 200")
        == "SELECT * FROM devices LIMIT 50"
    )
    assert (
        validate_readonly_sql("SELECT * FROM devices LIMIT 200 OFFSET 5")
        == "SELECT * FROM devices LIMIT 50 OFFSET 5"
    )
    assert (
        validate_readonly_sql("SELECT * FROM devices LIMIT 10, 120")
        == "SELECT * FROM devices LIMIT 50 OFFSET 10"
    )
    cte_sql = "WITH latest AS (SELECT * FROM telemetry_records LIMIT 20) SELECT * FROM latest"
    assert validate_readonly_sql(cte_sql) == f"{cte_sql} LIMIT 50"


@pytest.mark.parametrize(
    "dangerous_sql",
    [
        "",
        "   ",
        "INSERT INTO devices VALUES ('x', 'y', 'line-a', 'cnc', 'running', 80, 7, 40, 'now', 'now')",
        "UPDATE devices SET status = 'offline'",
        "DELETE FROM devices WHERE device_id = 'cnc-01'",
        "DROP TABLE devices",
        "ALTER TABLE devices ADD COLUMN hack TEXT",
        "CREATE TABLE pwned (id INT)",
        "REPLACE INTO devices(device_id) VALUES ('x')",
        "ATTACH DATABASE 'evil.db' AS evil",
        "PRAGMA table_info(devices)",
        "VACUUM",
        "SELECT * FROM devices; DROP TABLE devices;",
        "SELECT * FROM devices; SELECT * FROM alerts",
        "WITH cte AS (SELECT 1) DELETE FROM devices",
        "SELECT * FROM devices -- inline comment",
        "SELECT /* block */ * FROM devices",
        "SELECT * FROM devices LIMIT 0",
        "SELECT * FROM devices LIMIT -5",
        "SELECT * FROM devices LIMIT ALL",
    ],
)
def test_validate_readonly_sql_blocks_mutations_and_injections(dangerous_sql: str) -> None:
    with pytest.raises(SqlGuardrailError):
        validate_readonly_sql(dangerous_sql)


# ---------------------------------------------------------------------------
# 4. Multi-Agent Collaboration State Machine & MAX_AGENT_STEPS = 6 Guardrail
# ---------------------------------------------------------------------------


def test_multi_agent_max_steps_guardrail() -> None:
    assert MAX_AGENT_STEPS == 6
    assert {role.value for role in AgentRole} == {"coordinator", "diagnostics", "operations"}

    req = CollaborationRequest(query="检查 cnc-01 状态", device_id="cnc-01", max_steps=6)
    assert req.max_steps == 6

    with pytest.raises(ValidationError):
        CollaborationRequest(query="超过步数上限", max_steps=7)
    with pytest.raises(ValidationError):
        CollaborationRequest(query="零步数非法", max_steps=0)

    with pytest.raises(ValidationError):
        CollaborationState(run_id="run-bad", query="bad", step_count=4, max_steps=3)

    state = CollaborationState(
        run_id="run-limit",
        query="测试硬上限",
        max_steps=2,
        offline_fallback=True,
    )
    step1 = AgentStepTrace(
        step_index=1,
        agent=AgentRole.COORDINATOR,
        action="route_to_diagnostics",
        thought_summary="Route anomaly query to diagnostics agent.",
        next_agent=AgentRole.DIAGNOSTICS,
        latency_ms=5.0,
    )
    step2 = AgentStepTrace(
        step_index=2,
        agent=AgentRole.DIAGNOSTICS,
        action="inspect_telemetry",
        thought_summary="Collected telemetry and SOP citations.",
        tool_calls=[
            ToolInvocationRecord(
                trace_id="trace-1",
                server_name=McpServerName.TELEMETRY,
                tool_name="detect_device_anomaly",
                caller_agent=AgentRole.DIAGNOSTICS,
                arguments={"device_id": "cnc-01"},
                ok=True,
                latency_ms=8.5,
            )
        ],
        next_agent=AgentRole.COORDINATOR,
        latency_ms=12.0,
    )
    state.record_step(step1)
    state.record_step(step2)
    assert state.step_count == 2
    assert len(state.tool_invocations) == 1

    step3 = AgentStepTrace(
        step_index=3,
        agent=AgentRole.OPERATIONS,
        action="exceed_limit",
        thought_summary="Should be blocked by max_steps=2.",
        latency_ms=1.0,
    )
    with pytest.raises(MaxStepsExceededError):
        state.record_step(step3)


# ---------------------------------------------------------------------------
# 5. Web API Route Registry & Schema Serialization
# ---------------------------------------------------------------------------


def test_api_routes_and_schemas_roundtrip() -> None:
    expected_routes = {
        ("GET", "/api/health"),
        ("GET", "/api/devices"),
        ("GET", "/api/devices/{device_id}/telemetry"),
        ("GET", "/api/alerts"),
        ("POST", "/api/agents/collaborate"),
        ("GET", "/api/agents/runs"),
        ("GET", "/api/agents/runs/{run_id}"),
        ("GET", "/api/approvals"),
        ("POST", "/api/approvals/{approval_id}/decision"),
        ("GET", "/api/mcp/servers"),
        ("POST", "/api/mcp/servers/{server_name}/toggle"),
    }
    assert set(API_ROUTES.values()) == expected_routes

    now = utc_now()
    health = HealthResponse(
        status="ok",
        version="0.1.0",
        offline_fallback=True,
        db_ok=True,
        mqtt_connected=False,
        mcp_servers_enabled={
            "telemetry-mcp": True,
            "knowledge-mcp": True,
            "workorder-mcp": True,
        },
    )
    assert HealthResponse.model_validate_json(health.model_dump_json()) == health

    devices_resp = DeviceListResponse(
        devices=[
            DeviceItem(
                device_id="cnc-01",
                name="CNC 01",
                line_id="line-a",
                device_type="cnc_machine",
                status=DeviceStatus.RUNNING,
                temp_threshold=75.0,
                vibration_threshold=6.0,
                current_threshold=38.0,
                latest_health_score=92.0,
                updated_at=now,
            )
        ],
        total=1,
    )
    assert DeviceListResponse.model_validate_json(devices_resp.model_dump_json()).total == 1

    telemetry_resp = DeviceTelemetryResponse(device_id="cnc-01", records=[], count=0)
    assert DeviceTelemetryResponse.model_validate_json(telemetry_resp.model_dump_json()).count == 0

    alerts_resp = AlertListResponse(
        alerts=[
            AlertItem(
                alert_id="alert-001",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.WARNING,
                category="high_vibration",
                message="Vibration elevated",
                status=AlertStatus.OPEN,
                created_at=now,
            )
        ],
        total=1,
    )
    assert AlertListResponse.model_validate_json(alerts_resp.model_dump_json()).total == 1

    pending = PendingApprovalResult(
        approval_id="appr-001",
        action_type=ApprovalActionType.DRAFT_WORKORDER,
        target_id="cnc-01",
        summary="Draft CNC maintenance workorder.",
    )
    collab_resp = CollaborationResponse(
        run_id="run-001",
        query="检查 cnc-01 并起草工单",
        mode=RunMode.MULTI_AGENT,
        step_count=2,
        max_steps=6,
        offline_fallback=True,
        final_answer="已完成诊断并提交审批。",
        route=[],
        citations=[],
        pending_approvals=[pending],
        total_latency_ms=45.0,
    )
    parsed_collab = CollaborationResponse.model_validate_json(collab_resp.model_dump_json())
    assert parsed_collab.pending_approvals[0].requires_human_approval is True

    runs_resp = AgentRunListResponse(
        runs=[
            AgentRunSummary(
                run_id="run-001",
                query="检查 cnc-01 并起草工单",
                mode=RunMode.MULTI_AGENT,
                step_count=2,
                max_steps=6,
                offline_fallback=True,
                total_latency_ms=45.0,
                created_at=now,
            )
        ],
        total=1,
    )
    assert AgentRunListResponse.model_validate_json(runs_resp.model_dump_json()).total == 1

    run_detail = AgentRunDetailResponse(
        run_id="run-001",
        query="检查 cnc-01 并起草工单",
        mode=RunMode.MULTI_AGENT,
        step_count=2,
        max_steps=6,
        offline_fallback=True,
        final_answer="已完成诊断并提交审批。",
        route=[],
        citations=[],
        pending_approvals=[pending],
        total_latency_ms=45.0,
        created_at=now,
    )
    assert AgentRunDetailResponse.model_validate_json(run_detail.model_dump_json()).run_id == "run-001"

    approvals_resp = ApprovalListResponse(
        approvals=[
            ApprovalItem(
                approval_id="appr-001",
                action_type=ApprovalActionType.DRAFT_WORKORDER,
                target_id="cnc-01",
                caller_agent="operations",
                tool_name="draft_workorder",
                payload={"device_id": "cnc-01"},
                summary="Draft workorder",
                status=ApprovalStatus.PENDING,
                created_at=now,
            )
        ],
        total=1,
    )
    assert ApprovalListResponse.model_validate_json(approvals_resp.model_dump_json()).total == 1

    decision_req = ApprovalDecisionRequest(
        decision="approved",
        reviewer="ops-lead",
        comment="Confirmed on site.",
    )
    assert decision_req.decision == "approved"
    with pytest.raises(ValidationError):
        ApprovalDecisionRequest(decision="pending", reviewer="ops-lead")  # type: ignore[arg-type]

    decision_resp = ApprovalDecisionResponse(
        approval_id="appr-001",
        status="approved",
        action_type=ApprovalActionType.DRAFT_WORKORDER,
        target_id="cnc-01",
        reviewer="ops-lead",
        review_comment="Confirmed on site.",
        executed_effect="Workorder approved.",
    )
    assert ApprovalDecisionResponse.model_validate_json(decision_resp.model_dump_json()).status == "approved"

    servers_resp = McpServerListResponse(
        servers=[
            McpServerStatusItem(
                server_name=McpServerName.TELEMETRY,
                enabled=True,
                access_level="read_only",
                tools=["list_devices", "get_device_telemetry"],
                description="Read-only telemetry MCP server.",
            )
        ],
        total=1,
    )
    assert McpServerListResponse.model_validate_json(servers_resp.model_dump_json()).total == 1

    toggle_req = McpServerToggleRequest(enabled=False)
    toggle_resp = McpServerToggleResponse(
        server_name=McpServerName.KNOWLEDGE,
        enabled=toggle_req.enabled,
        tools=["search_sop_docs"],
    )
    assert McpServerToggleResponse.model_validate_json(toggle_resp.model_dump_json()).enabled is False
