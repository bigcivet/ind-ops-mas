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
    ApiErrorResponse,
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

    for bad_kwargs in (
        {"temperature": 350.0},
        {"vibration": -0.5},
        {"device_id": "INVALID DEVICE!"},
        {"temperature": math.nan},
        {"vibration": math.inf},
    ):
        payload_data = {
            "device_id": "cnc-01",
            "line_id": "line-a",
            "temperature": 60.0,
            "vibration": 1.0,
            "current": 20.0,
            "rpm": 1500.0,
            "health_score": 80.0,
            **bad_kwargs,
        }
        with pytest.raises(ValidationError):
            TelemetryPayload(**payload_data)


# ---------------------------------------------------------------------------
# 2. MCP Server Tool Contracts & Mandatory PendingApprovalResult Guardrail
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
    with pytest.raises(ValidationError):
        McpToolEnvelope[None](ok=False, tool="list_devices", error="   ", latency_ms=1.0)


def test_three_mcp_server_contracts_and_catalog() -> None:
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
    # DeviceSummary must reject NaN/Inf floats
    with pytest.raises(ValidationError):
        DeviceSummary(
            device_id="cnc-01",
            name="CNC 01",
            line_id="line-a",
            device_type="cnc_machine",
            status=DeviceStatus.RUNNING,
            temp_threshold=math.nan,
            vibration_threshold=6.0,
            current_threshold=38.0,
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

    servers = {spec.server for spec in MCP_TOOL_CATALOG}
    assert servers == {McpServerName.TELEMETRY, McpServerName.KNOWLEDGE, McpServerName.WORKORDER}
    write_tools = {
        spec.tool_name
        for spec in MCP_TOOL_CATALOG
        if spec.access_mode == McpAccessMode.WRITE_REQUIRES_APPROVAL
    }
    assert write_tools == {"draft_workorder", "request_status_change", "request_shutdown_advice"}


def test_pending_approval_result_frozen_and_whitespace_protected() -> None:
    valid_draft = PendingApprovalResult(
        approval_id="  appr-001  ",
        action_type=ApprovalActionType.DRAFT_WORKORDER,
        target_id="  wo-001  ",
        summary="  Draft workorder wo-001 for cnc-01.  ",
    )
    assert valid_draft.status == "pending_approval"
    assert valid_draft.requires_human_approval is True
    assert valid_draft.approval_id == "appr-001"
    assert valid_draft.target_id == "wo-001"
    assert valid_draft.summary == "Draft workorder wo-001 for cnc-01."

    # Frozen: post-instantiation mutation must fail
    with pytest.raises(ValidationError):
        valid_draft.requires_human_approval = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        valid_draft.status = "approved"  # type: ignore[misc]

    # Direct bypass on construction must fail
    with pytest.raises(ValidationError):
        PendingApprovalResult(
            status="approved",  # type: ignore[arg-type]
            approval_id="appr-002",
            action_type=ApprovalActionType.DRAFT_WORKORDER,
            target_id="wo-002",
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

    # Pure whitespace strings must fail after stripping
    for field_override in (
        {"approval_id": "     "},
        {"target_id": "   "},
        {"summary": "   \t\n  "},
    ):
        base = {
            "approval_id": "appr-004",
            "action_type": ApprovalActionType.REQUEST_STATUS_CHANGE,
            "target_id": "wo-001",
            "summary": "Valid summary",
            **field_override,
        }
        with pytest.raises(ValidationError):
            PendingApprovalResult(**base)


# ---------------------------------------------------------------------------
# 3. Read-only SQL Security Guardrail (P0-1 + P1-3 Red-Team Suite)
# ---------------------------------------------------------------------------


def test_validate_readonly_sql_allows_safe_queries_and_benign_literals() -> None:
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
    cte_sql = "WITH latest AS (SELECT * FROM telemetry_records LIMIT 20) SELECT * FROM latest"
    assert validate_readonly_sql(cte_sql) == f"{cte_sql} LIMIT 50"

    # Benign maintenance literals must NOT be false-positived
    benign_queries = [
        "SELECT * FROM alerts WHERE message LIKE '%limit%'",
        "SELECT * FROM alerts WHERE message LIKE '%update%'",
        "SELECT * FROM workorders WHERE description LIKE '%replace bearing%'",
        "SELECT * FROM devices WHERE name = 'cnc--01'",
        "SELECT * FROM devices WHERE name = 'a;b'",
        "SELECT * FROM devices WHERE name = 'a''b; DROP TABLE devices'",
        'SELECT "device_id", "updated_at" FROM devices WHERE status = \'running\'',
    ]
    for query in benign_queries:
        assert validate_readonly_sql(query) == f"{query} LIMIT 50"


@pytest.mark.parametrize("bad_max_limit", [True, False, 0, -1, 51, 10.0])
def test_validate_readonly_sql_rejects_invalid_max_limit(bad_max_limit: object) -> None:
    with pytest.raises(SqlGuardrailError):
        validate_readonly_sql("SELECT * FROM devices", max_limit=bad_max_limit)  # type: ignore[arg-type]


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
        "DETACH DATABASE evil",
        "PRAGMA table_info(devices)",
        "VACUUM",
        "EXPLAIN SELECT * FROM devices",
        "ANALYZE",
        "SAVEPOINT sp1",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SELECT zeroblob(100000000)",
        "SELECT randomblob(100000000)",
        'SELECT "zeroblob"(1048576)',
        "SELECT `zeroblob`(1048576)",
        "SELECT [zeroblob](1048576)",
        'SELECT "ZEROBLOB"(1048576)',
        'SELECT "randomblob"(1048576)',
        "SELECT `randomblob`(1048576)",
        "SELECT [randomblob](1048576)",
        'SELECT "load_extension"(\'evil.so\')',
        "SELECT `load_extension`('evil.so')",
        "SELECT [load_extension]('evil.so')",
        'SELECT "Load_Extension"(\'evil.so\')',
        "SELECT * FROM devices\x00 LIMIT 1",
        "SELECT * FROM devices WHERE name = 'a\x00b'",
        "SELECT * FROM pragma_database_list",
        "SELECT * FROM pragma_table_info('devices')",
        'SELECT * FROM "pragma_table_info"(\'devices\')',
        "SELECT * FROM sqlite_master",
        "SELECT * FROM sqlite_schema",
        "SELECT * FROM sqlite_temp_master",
        "SELECT * FROM sqlite_temp_schema",
        'SELECT * FROM "sqlite_master"',
        "SELECT * FROM [sqlite_schema]",
        "SELECT * FROM `sqlite_master`",
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) SELECT x FROM cnt",
        "SELECT * FROM devices; DROP TABLE devices;",
        "SELECT * FROM devices; SELECT * FROM alerts",
        "SELECT * FROM devices WHERE name = 'ok'; DROP TABLE devices;",
        "WITH cte AS (SELECT 1) DELETE FROM devices",
        "SELECT * FROM devices -- inline comment",
        "SELECT /* block */ * FROM devices",
        "SELECT * FROM devices LIMIT (100)",
        "SELECT * FROM devices LIMIT 80 OFFSET (0)",
        "SELECT * FROM devices LIMIT 1, 100",
        "SELECT * FROM devices LIMIT 0",
        "SELECT * FROM devices LIMIT -1",
        "SELECT * FROM devices LIMIT ALL",
        "SELECT * FROM devices LIMIT 10 + 100",
        "SELECT * FROM devices OFFSET 5",
        "SELECT * FROM devices WHERE name = 'unterminated",
        "SELECT * FROM (SELECT * FROM devices",
    ],
)
def test_validate_readonly_sql_blocks_red_team_attacks(dangerous_sql: str) -> None:
    with pytest.raises(SqlGuardrailError):
        validate_readonly_sql(dangerous_sql)


# ---------------------------------------------------------------------------
# 4. Multi-Agent Collaboration State Machine & Guardrails (P1-2)
# ---------------------------------------------------------------------------


def test_tool_invocation_record_ok_error_consistency() -> None:
    ok_rec = ToolInvocationRecord(
        trace_id="trace-ok",
        server_name=McpServerName.TELEMETRY,
        tool_name="list_devices",
        caller_agent=AgentRole.DIAGNOSTICS,
        ok=True,
        error_message=None,
        latency_ms=4.2,
    )
    assert ok_rec.ok is True

    fail_rec = ToolInvocationRecord(
        trace_id="trace-err",
        server_name=McpServerName.TELEMETRY,
        tool_name="list_devices",
        caller_agent=AgentRole.DIAGNOSTICS,
        ok=False,
        error_message="MCP server disabled",
        latency_ms=1.0,
    )
    assert fail_rec.ok is False

    with pytest.raises(ValidationError):
        ToolInvocationRecord(
            trace_id="trace-bad-1",
            server_name=McpServerName.TELEMETRY,
            tool_name="list_devices",
            caller_agent=AgentRole.DIAGNOSTICS,
            ok=True,
            error_message="should be None",
            latency_ms=1.0,
        )
    with pytest.raises(ValidationError):
        ToolInvocationRecord(
            trace_id="trace-bad-2",
            server_name=McpServerName.TELEMETRY,
            tool_name="list_devices",
            caller_agent=AgentRole.DIAGNOSTICS,
            ok=False,
            error_message=None,
            latency_ms=1.0,
        )
    with pytest.raises(ValidationError):
        ToolInvocationRecord(
            trace_id="trace-bad-3",
            server_name=McpServerName.TELEMETRY,
            tool_name="list_devices",
            caller_agent=AgentRole.DIAGNOSTICS,
            ok=False,
            error_message="   ",
            latency_ms=1.0,
        )


def test_multi_agent_state_machine_guardrails() -> None:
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

    # steps tuple is immutable — cannot silently append past max_steps
    assert isinstance(state.steps, tuple)
    with pytest.raises(AttributeError):
        state.steps.append(None)  # type: ignore[attr-defined]

    # Wrong agent turn must be rejected
    wrong_turn = AgentStepTrace(
        step_index=1,
        agent=AgentRole.OPERATIONS,
        action="skip_coordinator",
        thought_summary="Wrong turn.",
        next_agent=AgentRole.COORDINATOR,
        latency_ms=1.0,
    )
    with pytest.raises(ValueError, match="current_agent"):
        state.record_step(wrong_turn)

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
    assert state.finished is False

    # Exceeding max_steps=2 raises MaxStepsExceededError
    step3 = AgentStepTrace(
        step_index=3,
        agent=AgentRole.COORDINATOR,
        action="exceed_limit",
        thought_summary="Should be blocked by max_steps=2.",
        latency_ms=1.0,
    )
    with pytest.raises(MaxStepsExceededError):
        state.record_step(step3)

    # Auto-finish when next_agent is None and block subsequent steps
    closing_state = CollaborationState(run_id="run-finish", query="quick check", max_steps=6)
    closing_state.record_step(
        AgentStepTrace(
            step_index=1,
            agent=AgentRole.COORDINATOR,
            action="direct_answer",
            thought_summary="Direct answer completed.",
            next_agent=None,
            latency_ms=2.0,
        )
    )
    assert closing_state.finished is True
    with pytest.raises(MaxStepsExceededError):
        closing_state.record_step(
            AgentStepTrace(
                step_index=2,
                agent=AgentRole.COORDINATOR,
                action="after_finish",
                thought_summary="Should fail because finished.",
                next_agent=None,
                latency_ms=1.0,
            )
        )


# ---------------------------------------------------------------------------
# 5. Web API Route Registry, Error Contract & Cross-Field Validation
# ---------------------------------------------------------------------------


def test_api_routes_error_model_and_schemas_roundtrip() -> None:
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

    # ApiErrorResponse round-trip & constraints
    err_resp = ApiErrorResponse(
        error_code="APPROVAL_ALREADY_DECIDED",
        message="Approval already finalized.",
        detail={"approval_id": "appr-001", "current_status": "approved"},
        trace_id="trace-err-001",
    )
    assert ApiErrorResponse.model_validate_json(err_resp.model_dump_json()) == err_resp
    with pytest.raises(ValidationError):
        ApiErrorResponse(ok=True, error_code="BAD", message="Invalid")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ApiErrorResponse(error_code="   ", message="Blank code")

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

    # DeviceItem rejects Inf/NaN floats
    with pytest.raises(ValidationError):
        DeviceItem(
            device_id="cnc-01",
            name="CNC 01",
            line_id="line-a",
            device_type="cnc_machine",
            status=DeviceStatus.RUNNING,
            temp_threshold=math.inf,
            vibration_threshold=6.0,
            current_threshold=38.0,
            updated_at=now,
        )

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
        target_id="wo-001",
        summary="Draft CNC maintenance workorder wo-001.",
    )
    step_1 = AgentStepTrace(
        step_index=1,
        agent=AgentRole.COORDINATOR,
        action="route",
        thought_summary="Route to operations.",
        next_agent=AgentRole.OPERATIONS,
        latency_ms=10.0,
    )
    step_2 = AgentStepTrace(
        step_index=2,
        agent=AgentRole.OPERATIONS,
        action="draft_workorder",
        thought_summary="Submitted draft workorder for human approval.",
        next_agent=None,
        latency_ms=35.0,
    )
    collab_resp = CollaborationResponse(
        run_id="run-001",
        query="检查 cnc-01 并起草工单",
        mode=RunMode.MULTI_AGENT,
        step_count=2,
        max_steps=6,
        offline_fallback=True,
        final_answer="已完成诊断并提交审批。",
        route=[step_1, step_2],
        citations=[],
        pending_approvals=[pending],
        total_latency_ms=45.0,
    )
    parsed_collab = CollaborationResponse.model_validate_json(collab_resp.model_dump_json())
    assert parsed_collab.pending_approvals[0].requires_human_approval is True
    assert parsed_collab.pending_approvals[0].target_id == "wo-001"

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

    # AgentRunSummary cross-field guardrail: step_count > max_steps must fail
    with pytest.raises(ValidationError):
        AgentRunSummary(
            run_id="run-bad",
            query="invalid",
            mode=RunMode.MULTI_AGENT,
            step_count=4,
            max_steps=3,
            offline_fallback=True,
            total_latency_ms=10.0,
            created_at=now,
        )

    run_detail = AgentRunDetailResponse(
        run_id="run-001",
        query="检查 cnc-01 并起草工单",
        mode=RunMode.MULTI_AGENT,
        step_count=2,
        max_steps=6,
        offline_fallback=True,
        final_answer="已完成诊断并提交审批。",
        route=[step_1, step_2],
        citations=[],
        pending_approvals=[pending],
        total_latency_ms=45.0,
        created_at=now,
    )
    assert AgentRunDetailResponse.model_validate_json(run_detail.model_dump_json()).run_id == "run-001"

    # AgentRunDetailResponse cross-field guardrails: step_count > max_steps and len(route) != step_count
    with pytest.raises(ValidationError):
        AgentRunDetailResponse(
            run_id="run-bad-route",
            query="mismatched route",
            mode=RunMode.MULTI_AGENT,
            step_count=2,
            max_steps=6,
            offline_fallback=True,
            final_answer="mismatch",
            route=[step_1],
            citations=[],
            pending_approvals=[],
            total_latency_ms=10.0,
            created_at=now,
        )

    approvals_resp = ApprovalListResponse(
        approvals=[
            ApprovalItem(
                approval_id="appr-001",
                run_id="run-001",
                action_type=ApprovalActionType.DRAFT_WORKORDER,
                target_id="wo-001",
                caller_agent="operations",
                tool_name="draft_workorder",
                payload={"device_id": "cnc-01", "title": "主轴检修"},
                summary="Draft workorder wo-001",
                status=ApprovalStatus.PENDING,
                created_at=now,
            )
        ],
        total=1,
    )
    assert ApprovalListResponse.model_validate_json(approvals_resp.model_dump_json()).total == 1

    # ApprovalDecisionRequest/Response strip whitespace and reject blank reviewer
    decision_req = ApprovalDecisionRequest(
        decision="approved",
        reviewer="  ops-lead  ",
        comment="  Confirmed on site.  ",
    )
    assert decision_req.reviewer == "ops-lead"
    assert decision_req.comment == "Confirmed on site."
    with pytest.raises(ValidationError):
        ApprovalDecisionRequest(decision="approved", reviewer="   ")
    with pytest.raises(ValidationError):
        ApprovalDecisionRequest(decision="pending", reviewer="ops-lead")  # type: ignore[arg-type]

    decision_resp = ApprovalDecisionResponse(
        approval_id="  appr-001  ",
        status="approved",
        action_type=ApprovalActionType.DRAFT_WORKORDER,
        target_id="  wo-001  ",
        reviewer="  ops-lead  ",
        review_comment="  Confirmed on site.  ",
        executed_effect="Workorder wo-001 approved.",
    )
    assert decision_resp.reviewer == "ops-lead"
    assert decision_resp.target_id == "wo-001"
    with pytest.raises(ValidationError):
        ApprovalDecisionResponse(
            approval_id="appr-001",
            status="approved",
            action_type=ApprovalActionType.DRAFT_WORKORDER,
            target_id="wo-001",
            reviewer="   ",
        )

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
