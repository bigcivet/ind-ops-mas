"""End-to-end tests for all 11 frozen FastAPI Web endpoints, HITL approvals, and MCP hot-plug."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    API_ROUTES,
    AgentRole,
    AgentRunDetailResponse,
    AgentRunListResponse,
    AgentStepTrace,
    AlertListResponse,
    ApiErrorResponse,
    ApprovalActionType,
    ApprovalDecisionResponse,
    ApprovalListResponse,
    ApprovalStatus,
    CollaborationRequest,
    CollaborationResponse,
    DeviceListResponse,
    DeviceStatus,
    DeviceTelemetryResponse,
    HealthResponse,
    McpServerListResponse,
    McpServerName,
    McpServerToggleResponse,
    RunMode,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.db.models import ApprovalRequest, AuditLog, Device, Workorder


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_all_11_frozen_routes_registered(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "routes.db"),
        settings=_make_settings(),
        mount_frontend=False,
    )
    openapi_paths = app.openapi()["paths"]
    registered: set[tuple[str, str]] = {
        (method.upper(), path)
        for path, ops in openapi_paths.items()
        for method in ops
        if method.upper() in {"GET", "POST", "PUT", "DELETE", "PATCH"}
    }

    assert set(API_ROUTES.values()).issubset(registered)
    app.state.runtime.engine.dispose()


def test_health_endpoint_ok_and_degraded(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "health_ok.db"),
        settings=_make_settings(llm_api_key="", offline_fallback=True),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        health = HealthResponse.model_validate(resp.json())
        assert health.status == "ok"
        assert health.db_ok is True
        assert health.offline_fallback is True
        assert health.mcp_servers_enabled == {
            "telemetry-mcp": True,
            "knowledge-mcp": True,
            "workorder-mcp": True,
        }

    app_degraded = create_app(
        db_url=_sqlite_url(tmp_path / "health_degraded.db"),
        settings=_make_settings(llm_api_key="", offline_fallback=False),
        mount_frontend=False,
    )
    with TestClient(app_degraded) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        health = HealthResponse.model_validate(resp.json())
        assert health.status == "degraded"
        assert health.offline_fallback is False


def test_devices_telemetry_and_alerts_endpoints_with_error_envelopes(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "monitoring.db"),
        settings=_make_settings(),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # 1. GET /api/devices
        dev_resp = client.get("/api/devices")
        assert dev_resp.status_code == 200
        devices_data = DeviceListResponse.model_validate(dev_resp.json())
        assert devices_data.total == 6
        assert all(d.latest_health_score is not None for d in devices_data.devices)

        # Filter by line_id
        line_a_resp = client.get("/api/devices", params={"line_id": "line-a"})
        assert line_a_resp.status_code == 200
        line_a = DeviceListResponse.model_validate(line_a_resp.json())
        assert line_a.total == 3
        assert {d.line_id for d in line_a.devices} == {"line-a"}

        # Invalid line_id regex -> 422 ApiErrorResponse
        bad_line = client.get("/api/devices", params={"line_id": "BAD LINE!"})
        assert bad_line.status_code == 422
        err = ApiErrorResponse.model_validate(bad_line.json())
        assert err.ok is False
        assert err.error_code == "VALIDATION_ERROR"

        # 2. GET /api/devices/{device_id}/telemetry
        tel_resp = client.get("/api/devices/cnc-01/telemetry", params={"limit": 10})
        assert tel_resp.status_code == 200
        tel_data = DeviceTelemetryResponse.model_validate(tel_resp.json())
        assert tel_data.device_id == "cnc-01"
        assert tel_data.count == 10
        assert len(tel_data.records) == 10
        # Chronological ordering
        timestamps = [r.ts for r in tel_data.records]
        assert timestamps == sorted(timestamps)

        anom_resp = client.get(
            "/api/devices/cnc-01/telemetry",
            params={"only_anomalies": True, "limit": 20},
        )
        assert anom_resp.status_code == 200
        anom_data = DeviceTelemetryResponse.model_validate(anom_resp.json())
        assert anom_data.count >= 1
        assert all(r.is_anomaly for r in anom_data.records)

        # Missing device -> 404 ApiErrorResponse
        not_found = client.get("/api/devices/cnc-99/telemetry")
        assert not_found.status_code == 404
        err_404 = ApiErrorResponse.model_validate(not_found.json())
        assert err_404.error_code == "RESOURCE_NOT_FOUND"

        # Limit > 50 -> 422 ApiErrorResponse
        bad_limit = client.get("/api/devices/cnc-01/telemetry", params={"limit": 100})
        assert bad_limit.status_code == 422
        err_limit = ApiErrorResponse.model_validate(bad_limit.json())
        assert err_limit.error_code == "VALIDATION_ERROR"

        # 3. GET /api/alerts
        alerts_resp = client.get("/api/alerts")
        assert alerts_resp.status_code == 200
        alerts_data = AlertListResponse.model_validate(alerts_resp.json())
        assert alerts_data.total >= 2

        crit_resp = client.get(
            "/api/alerts",
            params={"device_id": "cnc-01", "severity": "critical", "status": "open"},
        )
        assert crit_resp.status_code == 200
        crit_data = AlertListResponse.model_validate(crit_resp.json())
        assert crit_data.total == 1
        assert crit_data.alerts[0].device_id == "cnc-01"


def test_collaborate_modes_guardrails_and_run_replay(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "collab.db"),
        settings=_make_settings(llm_api_key="", offline_fallback=True),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # 1. Multi-agent collaboration with workorder drafting
        resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "cnc-01 温度和振动异常升高，请诊断根因并起草维修工单",
                "device_id": "cnc-01",
                "mode": "multi_agent",
                "max_steps": 6,
                "allow_offline_fallback": True,
            },
        )
        assert resp.status_code == 200
        collab = CollaborationResponse.model_validate(resp.json())
        assert collab.mode == RunMode.MULTI_AGENT
        assert 2 <= collab.step_count <= 6
        assert len(collab.route) == collab.step_count
        assert collab.offline_fallback is True
        assert len(collab.citations) >= 1
        assert collab.citations[0].doc_name.endswith(".md")
        assert len(collab.pending_approvals) == 1
        pending = collab.pending_approvals[0]
        assert pending.status == "pending_approval"
        assert pending.requires_human_approval is True
        assert pending.action_type == ApprovalActionType.DRAFT_WORKORDER

        # 2. Single-agent mode ablation
        single_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "检查 pump-01 振动情况",
                "device_id": "pump-01",
                "mode": "single_agent",
                "max_steps": 3,
            },
        )
        assert single_resp.status_code == 200
        single = CollaborationResponse.model_validate(single_resp.json())
        assert single.mode == RunMode.SINGLE_AGENT
        assert single.step_count == 1

        # 3. GET /api/agents/runs & GET /api/agents/runs/{run_id}
        runs_resp = client.get("/api/agents/runs", params={"limit": 10})
        assert runs_resp.status_code == 200
        runs_data = AgentRunListResponse.model_validate(runs_resp.json())
        assert runs_data.total == 2
        assert {r.run_id for r in runs_data.runs} == {collab.run_id, single.run_id}

        detail_resp = client.get(f"/api/agents/runs/{collab.run_id}")
        assert detail_resp.status_code == 200
        detail = AgentRunDetailResponse.model_validate(detail_resp.json())
        assert detail.run_id == collab.run_id
        assert detail.step_count == collab.step_count
        assert len(detail.route) == detail.step_count
        assert detail.citations == collab.citations
        assert detail.pending_approvals == collab.pending_approvals

        # 404 on unknown run_id
        missing_run = client.get("/api/agents/runs/run-does-not-exist")
        assert missing_run.status_code == 404
        assert ApiErrorResponse.model_validate(missing_run.json()).error_code == "RESOURCE_NOT_FOUND"

        # 4. Guardrail violation: max_steps > 6 -> 422 GUARDRAIL_VIOLATION
        bad_steps = client.post(
            "/api/agents/collaborate",
            json={"query": "超过护栏步数", "max_steps": 7},
        )
        assert bad_steps.status_code == 422
        err_guard = ApiErrorResponse.model_validate(bad_steps.json())
        assert err_guard.error_code == "GUARDRAIL_VIOLATION"

        # 5. Disabling offline fallback when no LLM API key -> 503 LLM_UNAVAILABLE
        no_fb = client.post(
            "/api/agents/collaborate",
            json={
                "query": "在线模式测试",
                "mode": "multi_agent",
                "allow_offline_fallback": False,
            },
        )
        assert no_fb.status_code == 503
        err_llm = ApiErrorResponse.model_validate(no_fb.json())
        assert err_llm.error_code == "LLM_UNAVAILABLE"


def test_approval_lifecycle_409_conflict_effects_and_audit_logs(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "approvals.db"),
        settings=_make_settings(),
        mount_frontend=False,
    )
    session_factory = app.state.runtime.session_factory

    with TestClient(app) as client:
        # Trigger two draft workorder approvals and one shutdown advice approval
        r1 = client.post(
            "/api/agents/collaborate",
            json={
                "query": "cnc-01 过温请起草维修工单",
                "device_id": "cnc-01",
                "mode": "multi_agent",
            },
        )
        assert r1.status_code == 200
        appr1 = r1.json()["pending_approvals"][0]

        r2 = client.post(
            "/api/agents/collaborate",
            json={
                "query": "pump-01 振动异常请起草维修工单",
                "device_id": "pump-01",
                "mode": "multi_agent",
            },
        )
        assert r2.status_code == 200
        appr2 = r2.json()["pending_approvals"][0]

        r3 = client.post(
            "/api/agents/collaborate",
            json={
                "query": "cnc-01 持续超温请提交停机建议审批",
                "device_id": "cnc-01",
                "mode": "multi_agent",
            },
        )
        assert r3.status_code == 200
        shutdown_appr = next(
            p
            for p in r3.json()["pending_approvals"]
            if p["action_type"] == ApprovalActionType.REQUEST_SHUTDOWN_ADVICE.value
        )

        # List pending approvals
        list_resp = client.get("/api/approvals", params={"status": "pending"})
        assert list_resp.status_code == 200
        listed = ApprovalListResponse.model_validate(list_resp.json())
        listed_ids = {a.approval_id for a in listed.approvals}
        assert {appr1["approval_id"], appr2["approval_id"], shutdown_appr["approval_id"]}.issubset(
            listed_ids
        )

        # 1. APPROVE draft_workorder -> workorder becomes approved + audit log persisted
        dec1 = client.post(
            f"/api/approvals/{appr1['approval_id']}/decision",
            json={
                "decision": "approved",
                "reviewer": "  ops-engineer-01  ",
                "comment": "确认现场温升属实，批准下发。",
            },
        )
        assert dec1.status_code == 200
        dec1_obj = ApprovalDecisionResponse.model_validate(dec1.json())
        assert dec1_obj.status == "approved"
        assert dec1_obj.reviewer == "ops-engineer-01"
        assert "approved" in (dec1_obj.executed_effect or "")

        with session_factory() as session:
            wo1 = session.scalar(
                select(Workorder).where(Workorder.workorder_id == appr1["target_id"])
            )
            assert wo1 is not None
            assert wo1.status == WorkorderStatus.APPROVED.value

            audits = list(
                session.scalars(
                    select(AuditLog).where(
                        AuditLog.server_name == "approval-api",
                        AuditLog.tool_name == "approval_approved",
                    )
                ).all()
            )
            assert any(appr1["approval_id"] in a.arguments_json for a in audits)

        # 2. RE-ENTRY GUARD: duplicate decision on already-approved item MUST return 409 Conflict
        dup1 = client.post(
            f"/api/approvals/{appr1['approval_id']}/decision",
            json={"decision": "rejected", "reviewer": "ops-engineer-02", "comment": "重复尝试"},
        )
        assert dup1.status_code == 409
        dup1_err = ApiErrorResponse.model_validate(dup1.json())
        assert dup1_err.ok is False
        assert dup1_err.error_code == "APPROVAL_ALREADY_DECIDED"
        assert dup1_err.detail == {
            "approval_id": appr1["approval_id"],
            "current_status": "approved",
        }

        # 3. REJECT draft_workorder -> workorder becomes rejected + 409 on retry
        dec2 = client.post(
            f"/api/approvals/{appr2['approval_id']}/decision",
            json={"decision": "rejected", "reviewer": "ops-lead-02", "comment": "现场已自行恢复"},
        )
        assert dec2.status_code == 200
        assert dec2.json()["status"] == "rejected"

        with session_factory() as session:
            wo2 = session.scalar(
                select(Workorder).where(Workorder.workorder_id == appr2["target_id"])
            )
            assert wo2 is not None
            assert wo2.status == WorkorderStatus.REJECTED.value

        dup2 = client.post(
            f"/api/approvals/{appr2['approval_id']}/decision",
            json={"decision": "approved", "reviewer": "ops-lead-02"},
        )
        assert dup2.status_code == 409
        assert ApiErrorResponse.model_validate(dup2.json()).error_code == "APPROVAL_ALREADY_DECIDED"

        # 4. APPROVE request_status_change on wo1 -> transitions to in_progress
        with session_factory() as session:
            session.add(
                ApprovalRequest(
                    approval_id="appr-status-chg-001",
                    run_id=None,
                    action_type=ApprovalActionType.REQUEST_STATUS_CHANGE.value,
                    target_id=appr1["target_id"],
                    caller_agent="operations",
                    tool_name="request_status_change",
                    payload_json=json.dumps(
                        {
                            "workorder_id": appr1["target_id"],
                            "target_status": WorkorderStatus.IN_PROGRESS.value,
                            "reason": "班组已进场执行",
                        },
                        ensure_ascii=False,
                    ),
                    summary="将工单状态变更为 in_progress",
                    status=ApprovalStatus.PENDING.value,
                    created_at=utc_now(),
                )
            )
            session.commit()

        dec_chg = client.post(
            "/api/approvals/appr-status-chg-001/decision",
            json={"decision": "approved", "reviewer": "ops-supervisor"},
        )
        assert dec_chg.status_code == 200
        with session_factory() as session:
            wo1_after = session.scalar(
                select(Workorder).where(Workorder.workorder_id == appr1["target_id"])
            )
            assert wo1_after is not None
            assert wo1_after.status == WorkorderStatus.IN_PROGRESS.value

        # 5. APPROVE request_shutdown_advice -> transitions device to maintenance
        dec_sd = client.post(
            f"/api/approvals/{shutdown_appr['approval_id']}/decision",
            json={"decision": "approved", "reviewer": "safety-officer"},
        )
        assert dec_sd.status_code == 200
        with session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert dev is not None
            assert dev.status == DeviceStatus.MAINTENANCE.value

        # 6. Missing approval_id -> 404, blank reviewer -> 422
        missing_appr = client.post(
            "/api/approvals/appr-nonexistent/decision",
            json={"decision": "approved", "reviewer": "ops-1"},
        )
        assert missing_appr.status_code == 404
        assert (
            ApiErrorResponse.model_validate(missing_appr.json()).error_code == "RESOURCE_NOT_FOUND"
        )

        blank_rev = client.post(
            "/api/approvals/appr-demo-001/decision",
            json={"decision": "approved", "reviewer": "   "},
        )
        assert blank_rev.status_code == 422
        assert ApiErrorResponse.model_validate(blank_rev.json()).error_code == "VALIDATION_ERROR"


def test_mcp_hotplug_toggle_503_guardrail_and_collab_interception(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "mcp.db"),
        settings=_make_settings(),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # 1. GET /api/mcp/servers
        list_resp = client.get("/api/mcp/servers")
        assert list_resp.status_code == 200
        servers = McpServerListResponse.model_validate(list_resp.json())
        assert servers.total == 3
        assert {s.server_name for s in servers.servers} == {
            McpServerName.TELEMETRY,
            McpServerName.KNOWLEDGE,
            McpServerName.WORKORDER,
        }
        assert all(s.enabled for s in servers.servers)

        # 2. Unknown server_name -> 404 ApiErrorResponse
        unknown_toggle = client.post(
            "/api/mcp/servers/unknown-mcp/toggle",
            json={"enabled": False},
        )
        assert unknown_toggle.status_code == 404
        assert (
            ApiErrorResponse.model_validate(unknown_toggle.json()).error_code
            == "RESOURCE_NOT_FOUND"
        )

        # 3. Disable telemetry-mcp -> monitoring endpoints return 503 MCP_SERVER_DISABLED
        tog_off = client.post(
            "/api/mcp/servers/telemetry-mcp/toggle",
            json={"enabled": False},
        )
        assert tog_off.status_code == 200
        tog_data = McpServerToggleResponse.model_validate(tog_off.json())
        assert tog_data.server_name == McpServerName.TELEMETRY
        assert tog_data.enabled is False

        health = HealthResponse.model_validate(client.get("/api/health").json())
        assert health.mcp_servers_enabled["telemetry-mcp"] is False

        for url in ("/api/devices", "/api/devices/cnc-01/telemetry", "/api/alerts"):
            blocked = client.get(url)
            assert blocked.status_code == 503
            err = ApiErrorResponse.model_validate(blocked.json())
            assert err.ok is False
            assert err.error_code == "MCP_SERVER_DISABLED"

        # Re-enable telemetry-mcp -> endpoints recover immediately
        tog_on = client.post(
            "/api/mcp/servers/telemetry-mcp/toggle",
            json={"enabled": True},
        )
        assert tog_on.status_code == 200
        assert client.get("/api/devices").status_code == 200

        # 4. Disable knowledge-mcp -> collaborate captures tool interception cleanly
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": False},
            ).status_code
            == 200
        )
        collab_resp = client.post(
            "/api/agents/collaborate",
            json={"query": "cnc-01 温度偏高原因是什么", "device_id": "cnc-01"},
        )
        assert collab_resp.status_code == 200
        collab = CollaborationResponse.model_validate(collab_resp.json())
        assert collab.citations == []
        sop_calls = [
            tc
            for step in collab.route
            for tc in step.tool_calls
            if tc.server_name == McpServerName.KNOWLEDGE
        ]
        assert len(sop_calls) == 1
        assert sop_calls[0].ok is False
        assert "disabled" in (sop_calls[0].error_message or "").lower()


def test_pluggable_stage3_orchestrator_and_mcp_manager_injection(tmp_path: Path) -> None:
    class FakeStage3McpGateway:
        def __init__(self) -> None:
            self._states = {
                "telemetry-mcp": True,
                "knowledge-mcp": True,
                "workorder-mcp": False,
            }

        def is_server_enabled(self, server_name: str) -> bool:
            return self._states[server_name]

        def toggle_server(self, server_name: str, enabled: bool) -> None:
            self._states[server_name] = enabled

        def get_server_states(self) -> dict[str, bool]:
            return dict(self._states)

    class FakeStage3Orchestrator:
        def run(self, request: CollaborationRequest) -> CollaborationResponse:
            return CollaborationResponse(
                run_id="run-stage3-custom-001",
                query=request.query,
                mode=request.mode,
                step_count=1,
                max_steps=request.max_steps,
                offline_fallback=True,
                final_answer="由外部注入的 Stage 3 Orchestrator 返回的协同结果。",
                route=[
                    AgentStepTrace(
                        step_index=1,
                        agent=AgentRole.COORDINATOR,
                        action="external_run",
                        thought_summary="Executed via injected Stage 3 orchestrator.",
                        next_agent=None,
                        latency_ms=4.2,
                    )
                ],
                citations=[],
                pending_approvals=[],
                total_latency_ms=4.2,
            )

    app = create_app(
        db_url=_sqlite_url(tmp_path / "stage3_di.db"),
        orchestrator=FakeStage3Orchestrator(),
        mcp_manager=FakeStage3McpGateway(),
        settings=_make_settings(),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        servers = McpServerListResponse.model_validate(client.get("/api/mcp/servers").json())
        by_name = {s.server_name.value: s.enabled for s in servers.servers}
        assert by_name["workorder-mcp"] is False

        resp = client.post("/api/agents/collaborate", json={"query": "测试 Stage 3 注入"})
        assert resp.status_code == 200
        assert resp.json()["run_id"] == "run-stage3-custom-001"

        # Auto-persisted so replay works out of the box
        replay = client.get("/api/agents/runs/run-stage3-custom-001")
        assert replay.status_code == 200
        detail = AgentRunDetailResponse.model_validate(replay.json())
        assert detail.final_answer == "由外部注入的 Stage 3 Orchestrator 返回的协同结果。"

        # Seed demo data disabled -> no demo workorder seeded, only 6 devices
        assert DeviceListResponse.model_validate(client.get("/api/devices").json()).total == 6
        assert ApprovalListResponse.model_validate(client.get("/api/approvals").json()).total == 0


def test_draft_workorder_approval_creates_missing_workorder_from_payload(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "fallback_wo.db"),
        settings=_make_settings(),
        seed_demo_data=False,
        mount_frontend=False,
    )
    session_factory = app.state.runtime.session_factory
    with session_factory() as session:
        session.add(
            ApprovalRequest(
                approval_id="appr-only-payload-001",
                run_id=None,
                action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                target_id="wo-from-payload-001",
                caller_agent="operations",
                tool_name="draft_workorder",
                payload_json=json.dumps(
                    {
                        "device_id": "motor-01",
                        "title": "电机轴承预防性检修",
                        "description": "检查电机温升与绕组绝缘",
                        "priority": WorkorderPriority.HIGH.value,
                    },
                    ensure_ascii=False,
                ),
                summary="为 motor-01 创建草稿工单",
                status=ApprovalStatus.PENDING.value,
                created_at=utc_now(),
            )
        )
        session.commit()

    with TestClient(app) as client:
        resp = client.post(
            "/api/approvals/appr-only-payload-001/decision",
            json={"decision": "approved", "reviewer": "ops-admin"},
        )
        assert resp.status_code == 200
        with session_factory() as session:
            wo = session.scalar(
                select(Workorder).where(Workorder.workorder_id == "wo-from-payload-001")
            )
            assert wo is not None
            assert wo.device_id == "motor-01"
            assert wo.status == WorkorderStatus.APPROVED.value


def test_unknown_api_route_and_cors_headers(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "cors.db"),
        settings=_make_settings(),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        missing = client.get("/api/nonexistent-endpoint")
        assert missing.status_code == 404
        err = ApiErrorResponse.model_validate(missing.json())
        assert err.ok is False
        assert err.error_code == "RESOURCE_NOT_FOUND"

        cors = client.options(
            "/api/health",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert cors.status_code == 200
        assert cors.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

