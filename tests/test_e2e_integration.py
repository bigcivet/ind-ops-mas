"""Stage 3 true full-stack E2E integration tests (2A + 2B + 2C + SQLite + 6 SOP docs)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ind_ops_mas.agents import MultiAgentOrchestrator, ToolGatewayProtocol
from ind_ops_mas.api import create_app
from ind_ops_mas.api.runtime import (
    ExternalMcpManagerAdapter,
    LocalFallbackOrchestrator,
    LocalMcpManager,
    Stage3OrchestratorAdapter,
)
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AgentRole,
    AlertListResponse,
    AlertSeverity,
    AlertStatus,
    ApiErrorResponse,
    ApprovalActionType,
    ApprovalDecisionResponse,
    ApprovalStatus,
    CollaborationRequest,
    CollaborationResponse,
    DeviceListResponse,
    DeviceTelemetryResponse,
    McpServerName,
    RunMode,
    SqlGuardrailError,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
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
)
from ind_ops_mas.mcp_servers import (
    McpServerDisabledError,
    McpToolGateway,
    execute_readonly_sql,
    resolve_default_sop_dir,
)
from ind_ops_mas.mqtt import FaultInjection, FaultScenario, simulate_batch_to_db


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, llm_api_key="", offline_fallback=True, **overrides)  # type: ignore[arg-type]


def test_full_stack_mqtt_to_api_multi_agent_hitl_hotplug_and_readonly_sql(
    tmp_path: Path,
) -> None:
    """True end-to-end flow: MQTT simulator -> create_app (real 2A+2B+2C) -> HITL -> hot-plug -> SQL."""
    db_file = tmp_path / "stage3_e2e.db"
    db_url = _sqlite_url(db_file)

    # 1. Run reproducible MQTT fault-injection simulator directly into SQLite
    init_engine = init_db(db_url)
    try:
        sf = get_session_factory(init_engine)
        sim_report = simulate_batch_to_db(
            sf,
            steps=10,
            seed=20261222,
            faults=[
                FaultInjection("cnc-01", FaultScenario.OVERHEAT, start_step=6, severity_factor=1.1),
                FaultInjection("pump-01", FaultScenario.BEARING_VIBRATION, start_step=7),
                FaultInjection("motor-01", FaultScenario.OVERCURRENT, start_step=7),
            ],
            base_time=datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc),
        )
        assert sim_report.telemetry_inserted == 60
        assert sim_report.alerts_created >= 3
    finally:
        init_engine.dispose()

    # 2. Boot FastAPI app and assert REAL Stage 2A McpToolGateway + Stage 2B MultiAgentOrchestrator
    app = create_app(
        db_url=db_url,
        settings=_make_settings(),
        seed_demo_data=False,
        mount_frontend=False,
    )
    runtime = app.state.runtime
    assert isinstance(runtime.mcp_manager, ExternalMcpManagerAdapter)
    assert not isinstance(runtime.mcp_manager, LocalMcpManager)
    assert isinstance(runtime.mcp_manager.raw_gateway, McpToolGateway)
    assert isinstance(runtime.mcp_manager.raw_gateway, ToolGatewayProtocol)

    assert isinstance(runtime.orchestrator, Stage3OrchestratorAdapter)
    assert not isinstance(runtime.orchestrator, LocalFallbackOrchestrator)
    assert runtime.orchestrator.orchestrator_cls is MultiAgentOrchestrator
    assert runtime.orchestrator.tool_gateway is runtime.mcp_manager.raw_gateway

    expected_sop_files = {p.name for p in resolve_default_sop_dir().glob("*.md")}
    assert len(expected_sop_files) == 6

    with TestClient(app) as client:
        # 3. Verify monitoring endpoints serve real MQTT-simulated records & alerts
        dev_resp = client.get("/api/devices")
        assert dev_resp.status_code == 200
        devices_data = DeviceListResponse.model_validate(dev_resp.json())
        assert devices_data.total == 6

        tel_resp = client.get("/api/devices/cnc-01/telemetry", params={"limit": 10})
        assert tel_resp.status_code == 200
        tel_data = DeviceTelemetryResponse.model_validate(tel_resp.json())
        assert tel_data.count == 10
        assert any(pt.is_anomaly and pt.temperature > 75.0 for pt in tel_data.records)

        alerts_resp = client.get("/api/alerts", params={"status": "open"})
        assert alerts_resp.status_code == 200
        alerts_data = AlertListResponse.model_validate(alerts_resp.json())
        assert alerts_data.total >= 3
        assert any(
            a.device_id == "cnc-01" and a.category == "over_temperature"
            for a in alerts_data.alerts
        )

        # 4. Trigger full 4-step multi-agent collaboration on cnc-01 overheat
        collab_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "cnc-01 主轴温度持续升高，请诊断根因、引用SOP并起草维修工单",
                "device_id": "cnc-01",
                "mode": "multi_agent",
                "max_steps": 6,
                "allow_offline_fallback": True,
            },
        )
        assert collab_resp.status_code == 200
        collab = CollaborationResponse.model_validate(collab_resp.json())
        assert collab.mode == RunMode.MULTI_AGENT
        assert collab.step_count == 4
        assert [s.agent for s in collab.route] == [
            AgentRole.COORDINATOR,
            AgentRole.DIAGNOSTICS,
            AgentRole.OPERATIONS,
            AgentRole.COORDINATOR,
        ]
        # Citations must come from real data/sop_docs/*.md files
        assert len(collab.citations) >= 1
        assert all(c.doc_name in expected_sop_files for c in collab.citations)
        assert any(c.doc_name == "cnc_spindle_maintenance_sop.md" for c in collab.citations)

        # Draft workorder must enter pending_approval with HITL lock
        draft_appr = next(
            p for p in collab.pending_approvals if p.action_type == ApprovalActionType.DRAFT_WORKORDER
        )
        assert draft_appr.status == "pending_approval"
        assert draft_appr.requires_human_approval is True

        # Verify strict cross-table traceability in SQLite:
        # audit_logs.trace_id == agent_runs.run_id AND approval_requests.run_id == agent_runs.run_id
        with runtime.session_factory() as session:
            run_row = session.scalar(select(AgentRun).where(AgentRun.run_id == collab.run_id))
            assert run_row is not None

            run_audits = list(
                session.scalars(select(AuditLog).where(AuditLog.trace_id == collab.run_id)).all()
            )
            audited_tools = {row.tool_name for row in run_audits}
            assert {
                "list_devices",
                "list_active_alerts",
                "get_device_telemetry",
                "detect_device_anomaly",
                "search_sop_docs",
                "list_workorders",
                "draft_workorder",
            }.issubset(audited_tools)
            assert all(row.ok for row in run_audits)

            linked_approvals = list(
                session.scalars(
                    select(ApprovalRequest).where(ApprovalRequest.run_id == collab.run_id)
                ).all()
            )
            assert {a.approval_id for a in linked_approvals} == {
                p.approval_id for p in collab.pending_approvals
            }

            wo_before = session.scalar(
                select(Workorder).where(Workorder.workorder_id == draft_appr.target_id)
            )
            assert wo_before is not None
            assert wo_before.status == WorkorderStatus.PENDING_APPROVAL.value

        # 5. Human approval decision takes effect + duplicate decision returns 409
        dec_resp = client.post(
            f"/api/approvals/{draft_appr.approval_id}/decision",
            json={
                "decision": "approved",
                "reviewer": "chief-ops-01",
                "comment": "核实主轴过温与SOP依据后批准检修工单。",
            },
        )
        assert dec_resp.status_code == 200
        dec = ApprovalDecisionResponse.model_validate(dec_resp.json())
        assert dec.status == "approved"

        with runtime.session_factory() as session:
            wo_after = session.scalar(
                select(Workorder).where(Workorder.workorder_id == draft_appr.target_id)
            )
            assert wo_after is not None
            assert wo_after.status == WorkorderStatus.APPROVED.value

        dup_resp = client.post(
            f"/api/approvals/{draft_appr.approval_id}/decision",
            json={"decision": "rejected", "reviewer": "chief-ops-02"},
        )
        assert dup_resp.status_code == 409
        assert ApiErrorResponse.model_validate(dup_resp.json()).error_code == "APPROVAL_ALREADY_DECIDED"

        # 6. Hot-plug toggle knowledge-mcp OFF -> real McpToolGateway intercepts search_sop_docs
        tog_off = client.post(
            "/api/mcp/servers/knowledge-mcp/toggle",
            json={"enabled": False},
        )
        assert tog_off.status_code == 200
        assert runtime.mcp_manager.raw_gateway.is_server_enabled(McpServerName.KNOWLEDGE) is False

        degraded_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "pump-01 轴承振动异常请排查原因",
                "device_id": "pump-01",
                "mode": "multi_agent",
            },
        )
        assert degraded_resp.status_code == 200
        degraded = CollaborationResponse.model_validate(degraded_resp.json())
        assert degraded.citations == []
        sop_records = [
            tc
            for step in degraded.route
            for tc in step.tool_calls
            if tc.server_name == McpServerName.KNOWLEDGE
        ]
        assert len(sop_records) == 1
        assert sop_records[0].ok is False
        assert "disabled" in (sop_records[0].error_message or "").lower()

        with runtime.session_factory() as session:
            blocked_audit = session.scalar(
                select(AuditLog).where(
                    AuditLog.trace_id == degraded.run_id,
                    AuditLog.tool_name == "search_sop_docs",
                )
            )
            assert blocked_audit is not None
            assert blocked_audit.ok is False

        # Re-enable knowledge-mcp -> real SOP citations recover immediately
        tog_on = client.post(
            "/api/mcp/servers/knowledge-mcp/toggle",
            json={"enabled": True},
        )
        assert tog_on.status_code == 200
        recovered_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "pump-01 轴承振动异常请排查原因并引用SOP",
                "device_id": "pump-01",
                "mode": "multi_agent",
            },
        )
        assert recovered_resp.status_code == 200
        recovered = CollaborationResponse.model_validate(recovered_resp.json())
        assert len(recovered.citations) >= 1
        assert all(c.doc_name in expected_sop_files for c in recovered.citations)

        # 7. Real SQLite defense-in-depth readonly SQL anti-injection check on live E2E DB
        rows = execute_readonly_sql(
            db_file,
            "SELECT device_id, status FROM devices ORDER BY device_id",
        )
        assert len(rows) == 6

        for attack_sql in (
            "DROP TABLE devices",
            "SELECT * FROM pragma_database_list",
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt) SELECT * FROM cnt",
            'SELECT "zeroblob"(10000000)',
            "SELECT * FROM devices; DELETE FROM alerts",
            "SELECT name FROM sqlite_master",
        ):
            with pytest.raises(SqlGuardrailError):
                execute_readonly_sql(db_file, attack_sql)


def test_stage3_p2_review_fixes_cross_device_alert_state_machine_and_enum_str(
    tmp_path: Path,
) -> None:
    """Verify all 3 P2 review fixes: cross-device alert, illegal transitions, Python 3.12 Enum."""
    db_file = tmp_path / "p2_fixes.db"
    app = create_app(
        db_url=_sqlite_url(db_file),
        settings=_make_settings(),
        seed_demo_data=False,
        mount_frontend=False,
    )
    session_factory = app.state.runtime.session_factory
    now = utc_now()

    with session_factory() as session:
        session.add(
            Alert(
                alert_id="alert-pump-only-01",
                device_id="pump-01",
                line_id="line-a",
                severity=AlertSeverity.WARNING.value,
                category="high_vibration",
                message="Pump vibration warning",
                status=AlertStatus.OPEN.value,
                created_at=now,
            )
        )
        session.add_all(
            [
                Workorder(
                    workorder_id="wo-inprog-01",
                    device_id="cnc-01",
                    title="进行中工单",
                    description="测试禁止回退至 pending_approval",
                    priority=WorkorderPriority.HIGH.value,
                    status=WorkorderStatus.IN_PROGRESS.value,
                    created_by_agent="operations",
                    created_at=now,
                    updated_at=now,
                ),
                Workorder(
                    workorder_id="wo-resolved-guard-01",
                    device_id="motor-01",
                    title="已解决工单",
                    description="测试 draft_workorder 拒绝不得覆写 resolved",
                    priority=WorkorderPriority.MEDIUM.value,
                    status=WorkorderStatus.RESOLVED.value,
                    created_by_agent="operations",
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                # P2-1: draft_workorder referencing another device's alert
                ApprovalRequest(
                    approval_id="appr-cross-dev-alert",
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id="wo-cross-dev-01",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    payload_json=json.dumps(
                        {
                            "device_id": "cnc-01",
                            "alert_id": "alert-pump-only-01",
                            "title": "跨设备告警工单",
                            "description": "此告警属于 pump-01 而非 cnc-01",
                            "priority": WorkorderPriority.HIGH.value,
                        },
                        ensure_ascii=False,
                    ),
                    summary="Cross-device alert validation test",
                    status=ApprovalStatus.PENDING.value,
                    created_at=now,
                ),
                # P2-2a: in_progress -> pending_approval illegal rollback
                ApprovalRequest(
                    approval_id="appr-illegal-rollback",
                    action_type=ApprovalActionType.REQUEST_STATUS_CHANGE.value,
                    target_id="wo-inprog-01",
                    caller_agent="operations",
                    tool_name="request_status_change",
                    payload_json=json.dumps(
                        {"target_status": WorkorderStatus.PENDING_APPROVAL.value}
                    ),
                    summary="Illegal rollback to pending_approval",
                    status=ApprovalStatus.PENDING.value,
                    created_at=now,
                ),
                # P2-2b: draft_workorder reject targeting already-resolved workorder
                ApprovalRequest(
                    approval_id="appr-reject-resolved",
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id="wo-resolved-guard-01",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    payload_json=json.dumps({"device_id": "motor-01"}),
                    summary="Reject guard on resolved workorder",
                    status=ApprovalStatus.PENDING.value,
                    created_at=now,
                ),
            ]
        )
        session.commit()

    with TestClient(app) as client:
        # P2-1: Cross-device alert -> 400 VALIDATION_ERROR + clean rollback
        r_cross = client.post(
            "/api/approvals/appr-cross-dev-alert/decision",
            json={"decision": "approved", "reviewer": "ops-lead"},
        )
        assert r_cross.status_code == 400
        err_cross = ApiErrorResponse.model_validate(r_cross.json())
        assert err_cross.error_code == "VALIDATION_ERROR"

        # P2-2a: in_progress -> pending_approval -> 409 INVALID_STATE_TRANSITION
        r_back = client.post(
            "/api/approvals/appr-illegal-rollback/decision",
            json={"decision": "approved", "reviewer": "ops-lead"},
        )
        assert r_back.status_code == 409
        err_back = ApiErrorResponse.model_validate(r_back.json())
        assert err_back.error_code == "INVALID_STATE_TRANSITION"

        # P2-2b: draft_workorder reject on resolved workorder -> 409 INVALID_STATE_TRANSITION
        r_rej = client.post(
            "/api/approvals/appr-reject-resolved/decision",
            json={"decision": "rejected", "reviewer": "ops-lead"},
        )
        assert r_rej.status_code == 409
        err_rej = ApiErrorResponse.model_validate(r_rej.json())
        assert err_rej.error_code == "INVALID_STATE_TRANSITION"

        with session_factory() as session:
            wo_inprog = session.scalar(
                select(Workorder).where(Workorder.workorder_id == "wo-inprog-01")
            )
            wo_res = session.scalar(
                select(Workorder).where(Workorder.workorder_id == "wo-resolved-guard-01")
            )
            assert wo_inprog is not None and wo_inprog.status == WorkorderStatus.IN_PROGRESS.value
            assert wo_res is not None and wo_res.status == WorkorderStatus.RESOLVED.value

    # P2-3: Python 3.12 Enum formatting when McpServerDisabledError bubbles up
    class RaisingOrchestrator:
        def run(self, _request: CollaborationRequest) -> CollaborationResponse:
            raise McpServerDisabledError(McpServerName.KNOWLEDGE, "search_sop_docs")

    app_enum = create_app(
        db_url=_sqlite_url(tmp_path / "p2_enum.db"),
        orchestrator=RaisingOrchestrator(),
        settings=_make_settings(),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app_enum) as client:
        r_503 = client.post("/api/agents/collaborate", json={"query": "测试枚举序列化"})
        assert r_503.status_code == 503
        err_503 = ApiErrorResponse.model_validate(r_503.json())
        assert err_503.error_code == "MCP_SERVER_DISABLED"
        assert err_503.detail == {"server_name": "knowledge-mcp", "enabled": False}


def test_seed_demo_data_script_reproducible_and_idempotent(tmp_path: Path) -> None:
    """Verify scripts/seed_demo_data.py populates 6 devices, telemetry, alerts, and approval."""
    db_file = tmp_path / "script_demo.db"
    db_url = _sqlite_url(db_file)
    repo_root = Path(__file__).resolve().parents[1]
    script_path = repo_root / "scripts" / "seed_demo_data.py"

    proc1 = subprocess.run(
        [sys.executable, str(script_path), "--db-url", db_url, "--steps", "12", "--reset"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Seeded" in proc1.stdout

    # Second call without --reset must be idempotent
    proc2 = subprocess.run(
        [sys.executable, str(script_path), "--db-url", db_url, "--steps", "12"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "skipped" in proc2.stdout

    engine = init_db(db_url)
    try:
        sf = get_session_factory(engine)
        with sf() as session:
            devices = list(session.scalars(select(Device)).all())
            telemetry = list(session.scalars(select(TelemetryRecord)).all())
            alerts = list(session.scalars(select(Alert)).all())
            approvals = list(session.scalars(select(ApprovalRequest)).all())
            assert len(devices) == 6
            assert len(telemetry) == 72
            assert len(alerts) >= 4
            assert len(approvals) == 1
    finally:
        engine.dispose()


def test_p0_2_concurrent_alerts_omitted_device_id_binds_own_alert_id(tmp_path: Path) -> None:
    """[P0-2] When device_id is omitted with concurrent multi-device alerts, bind target device's alert."""
    db_file = tmp_path / "p0_2_concurrent_alerts.db"
    app = create_app(
        db_url=_sqlite_url(db_file),
        settings=_make_settings(),
        seed_demo_data=True,
        mount_frontend=False,
    )
    runtime = app.state.runtime

    with TestClient(app) as client:
        # seed_demo_data creates alert-demo-cnc-01 (CRITICAL, -8m) and alert-demo-pump-01 (WARNING, -4m).
        # Omitting device_id selects cnc-01 by severity, so draft_workorder MUST bind alert-demo-cnc-01.
        resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "车间有高温异常，请排查原因并起草维修工单",
                "mode": "multi_agent",
            },
        )
        assert resp.status_code == 200
        collab = CollaborationResponse.model_validate(resp.json())

        draft_calls = [
            tc
            for step in collab.route
            for tc in step.tool_calls
            if tc.tool_name == "draft_workorder"
        ]
        assert len(draft_calls) == 1
        assert draft_calls[0].ok is True
        assert draft_calls[0].arguments["device_id"] == "cnc-01"
        assert draft_calls[0].arguments["alert_id"] == "alert-demo-cnc-01"

        draft_appr = next(
            p for p in collab.pending_approvals if p.action_type == ApprovalActionType.DRAFT_WORKORDER
        )
        assert draft_appr.status == "pending_approval"
        assert draft_appr.requires_human_approval is True

        with runtime.session_factory() as session:
            wo = session.scalar(
                select(Workorder).where(Workorder.workorder_id == draft_appr.target_id)
            )
            assert wo is not None
            assert wo.device_id == "cnc-01"
            assert wo.alert_id == "alert-demo-cnc-01"
            assert wo.status == WorkorderStatus.PENDING_APPROVAL.value
