"""Comprehensive tests for workorder execution closure, SOP distillation, threshold RBAC & audit."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AlertSeverity,
    AlertStatus,
    ApiErrorResponse,
    DeviceItem,
    DeviceStatus,
    LoginResponse,
    SearchSopDocsOutput,
    WorkorderCompleteResponse,
    WorkorderListResponse,
    WorkorderPriority,
    WorkorderStartResponse,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.db import (
    Alert,
    AuditLog,
    Device,
    SopChunk,
    SopDocument,
    Workorder,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mqtt.live_stream import LiveTelemetryStream
from ind_ops_mas.mqtt.simulator import FaultScenario


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _login_headers(
    client: TestClient,
    username: str,
    password: str,
) -> tuple[dict[str, str], LoginResponse]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}, parsed


def _seed_workorder(
    app,
    *,
    workorder_id: str | None = None,
    device_id: str = "cnc-01",
    alert_id: str | None = None,
    title: str = "主轴过温与润滑油路检修",
    description: str = "主轴温升持续越限，需排查油路滤芯与主轴轴承润滑。",
    priority: WorkorderPriority = WorkorderPriority.HIGH,
    status: WorkorderStatus = WorkorderStatus.PENDING_APPROVAL,
) -> str:
    wo_id = workorder_id or f"wo-test-{uuid4().hex[:8]}"
    now = utc_now()
    with app.state.runtime.session_factory() as session:
        session.add(
            Workorder(
                workorder_id=wo_id,
                device_id=device_id,
                alert_id=alert_id,
                title=title,
                description=description,
                priority=priority.value,
                status=status.value,
                created_by_agent="operations",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    return wo_id


def _seed_alert(
    app,
    *,
    alert_id: str | None = None,
    device_id: str = "cnc-01",
    line_id: str = "line-a",
    severity: AlertSeverity = AlertSeverity.CRITICAL,
    category: str = "over_temperature",
    message: str = "主轴温度 88.5°C 超过阈值 75.0°C",
    status: AlertStatus = AlertStatus.OPEN,
) -> str:
    aid = alert_id or f"alert-test-{uuid4().hex[:8]}"
    with app.state.runtime.session_factory() as session:
        session.add(
            Alert(
                alert_id=aid,
                device_id=device_id,
                line_id=line_id,
                severity=severity.value,
                category=category,
                message=message,
                status=status.value,
                created_at=utc_now(),
                resolved_at=None,
            )
        )
        session.commit()
    return aid


# ---------------------------------------------------------------------------
# 1. HITL Non-Bypassability & RBAC Matrix on Workorder Closure Endpoints
# ---------------------------------------------------------------------------


def test_hitl_redline_blocks_start_and_complete_on_unapproved_or_rejected_workorders(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "wo_hitl_redline.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")

        wo_pending = _seed_workorder(app, status=WorkorderStatus.PENDING_APPROVAL)
        wo_rejected = _seed_workorder(app, status=WorkorderStatus.REJECTED)
        wo_approved = _seed_workorder(app, status=WorkorderStatus.APPROVED)

        # Viewer can read GET /api/workorders, but gets 403 on start / complete
        list_v = client.get("/api/workorders", headers=viewer_hdrs)
        assert list_v.status_code == 200
        parsed_list = WorkorderListResponse.model_validate(list_v.json())
        assert parsed_list.total >= 3
        assert parsed_list.counts["pending_approval"] >= 1
        assert parsed_list.counts["approved"] >= 1
        assert parsed_list.counts["rejected"] >= 1

        assert client.post(f"/api/workorders/{wo_approved}/start", headers=viewer_hdrs).status_code == 403
        assert (
            client.post(
                f"/api/workorders/{wo_approved}/complete",
                json={"resolution_notes": "试图以只读角色越权完工闭环"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )

        # HITL redline: pending_approval & rejected MUST return 409 on both start and complete
        for blocked_wo in (wo_pending, wo_rejected):
            r_start = client.post(f"/api/workorders/{blocked_wo}/start", headers=op_hdrs)
            assert r_start.status_code == 409
            err_start = ApiErrorResponse.model_validate(r_start.json())
            assert err_start.error_code == "INVALID_STATE_TRANSITION"

            r_comp = client.post(
                f"/api/workorders/{blocked_wo}/complete",
                json={"resolution_notes": "未经人工审批直接尝试强制完工闭环"},
                headers=op_hdrs,
            )
            assert r_comp.status_code == 409
            err_comp = ApiErrorResponse.model_validate(r_comp.json())
            assert err_comp.error_code == "INVALID_STATE_TRANSITION"

        # Non-existent workorder returns 404 on start and complete
        assert client.post("/api/workorders/wo-does-not-exist/start", headers=op_hdrs).status_code == 404
        assert (
            client.post(
                "/api/workorders/wo-does-not-exist/complete",
                json={"resolution_notes": "测试不存在工单返回 404 错误"},
                headers=op_hdrs,
            ).status_code
            == 404
        )


# ---------------------------------------------------------------------------
# 2. Full End-to-End Workorder Closure: Approve -> Start -> Complete -> Restore + Alerts + 0s SOP
# ---------------------------------------------------------------------------


def test_workorder_full_e2e_closure_restores_maintenance_resolves_alerts_and_distills_sop(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "wo_e2e_closure.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # 1. Lock cnc-01 into HITL maintenance status and ensure open + acknowledged alerts exist
        patch_maint = client.patch(
            "/api/devices/cnc-01",
            json={"status": "maintenance"},
            headers=op_hdrs,
        )
        assert patch_maint.status_code == 200
        assert patch_maint.json()["status"] == "maintenance"

        alert_open = _seed_alert(app, device_id="cnc-01", status=AlertStatus.OPEN)
        alert_ack = _seed_alert(
            app,
            device_id="cnc-01",
            category="high_vibration",
            message="主轴高频振动超限",
            status=AlertStatus.ACKNOWLEDGED,
        )
        other_dev_alert = _seed_alert(
            app,
            device_id="pump-01",
            category="high_vibration",
            message="液压泵独立告警不应被误消警",
            status=AlertStatus.OPEN,
        )

        # 2. Approve seeded pending workorder (or newly drafted approval) via HITL decision
        # Seed a clean draft workorder linked to alert_open and approve it
        wo_id = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=alert_open,
            title="CNC-01 主轴温升与油冷滤芯故障闭环测试",
            description="检测代码 ERR-SPINDLE-7788，主轴润滑油路压降异常伴随温升。",
            priority=WorkorderPriority.URGENT,
            status=WorkorderStatus.APPROVED,
        )

        # Verify GET /api/workorders returns enriched context (maintenance + active_alert_count)
        list_resp = WorkorderListResponse.model_validate(
            client.get(
                "/api/workorders",
                params={"status": "approved", "device_id": "cnc-01"},
                headers=op_hdrs,
            ).json()
        )
        wo_ctx = next(item for item in list_resp.items if item.workorder_id == wo_id)
        assert wo_ctx.device_name
        assert wo_ctx.device_status == DeviceStatus.MAINTENANCE
        assert wo_ctx.active_alert_count >= 2
        assert wo_ctx.started_by is None
        assert wo_ctx.sop_doc_id is None

        # 3. Start workorder -> transitions to in_progress, strictly binds started_by="operator"
        start_resp = client.post(f"/api/workorders/{wo_id}/start", headers=op_hdrs)
        assert start_resp.status_code == 200, start_resp.text
        started = WorkorderStartResponse.model_validate(start_resp.json())
        assert started.workorder.status == WorkorderStatus.IN_PROGRESS
        assert started.workorder.started_by == "operator"
        assert started.workorder.started_at is not None

        # Duplicate start MUST return 409 Conflict
        dup_start = client.post(f"/api/workorders/{wo_id}/start", headers=admin_hdrs)
        assert dup_start.status_code == 409
        assert ApiErrorResponse.model_validate(dup_start.json()).error_code == "INVALID_STATE_TRANSITION"

        # 4. Complete workorder with restore_device_running + resolve_related_alerts + save_as_sop
        complete_resp = client.post(
            f"/api/workorders/{wo_id}/complete",
            json={
                "resolution_notes": (
                    "已拆卸并清洗主轴油冷板式换热器，更换堵塞的 10um 润滑精滤芯，"
                    "复位主轴故障码 ERR-SPINDLE-7788 后空载试运行 20 分钟温度稳定在 58.2°C。"
                ),
                "replaced_parts": "10um 高压润滑精滤芯 x1, 氟橡胶 O 型密封圈 x2",
                "restore_device_running": True,
                "resolve_related_alerts": True,
                "save_as_sop": True,
            },
            headers=op_hdrs,
        )
        assert complete_resp.status_code == 200, complete_resp.text
        receipt = WorkorderCompleteResponse.model_validate(complete_resp.json())

        assert receipt.workorder.status == WorkorderStatus.RESOLVED
        assert receipt.workorder.completed_by == "operator"
        assert receipt.workorder.completed_at is not None
        assert "ERR-SPINDLE-7788" in receipt.workorder.resolution_notes
        assert "10um 高压润滑精滤芯" in receipt.workorder.replaced_parts
        assert receipt.device_restored is True
        assert receipt.previous_device_status == DeviceStatus.MAINTENANCE
        assert receipt.current_device_status == DeviceStatus.RUNNING
        assert receipt.resolved_alerts_count >= 2
        assert receipt.workorder.active_alert_count == 0
        assert receipt.created_sop_doc_id is not None
        assert receipt.workorder.sop_doc_id == receipt.created_sop_doc_id
        assert receipt.created_sop_title is not None
        assert "【实战沉淀】" in receipt.created_sop_title

        # Duplicate complete MUST return 409 Conflict
        dup_comp = client.post(
            f"/api/workorders/{wo_id}/complete",
            json={"resolution_notes": "重复提交完工闭环测试，应被原子拦截"},
            headers=op_hdrs,
        )
        assert dup_comp.status_code == 409
        assert ApiErrorResponse.model_validate(dup_comp.json()).error_code == "INVALID_STATE_TRANSITION"

        # Verify DB state: cnc-01 is running, cnc-01 alerts resolved, pump-01 alert untouched
        with app.state.runtime.session_factory() as session:
            cnc = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert cnc is not None and cnc.status == DeviceStatus.RUNNING.value

            a1 = session.scalar(select(Alert).where(Alert.alert_id == alert_open))
            a2 = session.scalar(select(Alert).where(Alert.alert_id == alert_ack))
            a_other = session.scalar(select(Alert).where(Alert.alert_id == other_dev_alert))
            assert a1 is not None and a1.status == AlertStatus.RESOLVED.value and a1.resolved_at is not None
            assert a2 is not None and a2.status == AlertStatus.RESOLVED.value and a2.resolved_at is not None
            assert a_other is not None and a_other.status == AlertStatus.OPEN.value

            sop_doc = session.scalar(
                select(SopDocument).where(SopDocument.doc_id == receipt.created_sop_doc_id)
            )
            assert sop_doc is not None
            assert sop_doc.scope_type == "device"
            assert sop_doc.device_id == "cnc-01"
            assert sop_doc.file_format == "md"
            assert sop_doc.uploaded_by == "operator"
            assert sop_doc.is_active is True

            chunk_cnt = session.scalar(
                select(func.count(SopChunk.chunk_id)).where(
                    SopChunk.doc_id == receipt.created_sop_doc_id
                )
            )
            assert chunk_cnt and chunk_cnt >= 1

            # Audit logs must record both start_workorder and complete_workorder
            wo_audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(AuditLog.server_name == "workorder-api")
                    .order_by(AuditLog.id.asc())
                ).all()
            )
            tools = [row.tool_name for row in wo_audits]
            assert "start_workorder" in tools
            assert "complete_workorder" in tools
            complete_audit = next(r for r in wo_audits if r.tool_name == "complete_workorder")
            assert complete_audit.caller_agent == "operator"
            comp_args = json.loads(complete_audit.arguments_json)
            assert comp_args["workorder_id"] == wo_id
            assert comp_args["device_restored"] is True
            assert comp_args["resolved_alerts_count"] >= 2
            assert comp_args["created_sop_doc_id"] == receipt.created_sop_doc_id

        # 5. 0-second hot reload verification: search hits cnc-01 and NEVER leaks to pump-01!
        search_cnc = client.post(
            "/api/knowledge/search",
            json={"query": "ERR-SPINDLE-7788 润滑精滤芯", "device_id": "cnc-01", "top_k": 5},
            headers=op_hdrs,
        )
        assert search_cnc.status_code == 200, search_cnc.text
        out_cnc = SearchSopDocsOutput.model_validate(search_cnc.json())
        assert any(c.doc_id == receipt.created_sop_doc_id for c in out_cnc.results)

        search_pump = client.post(
            "/api/knowledge/search",
            json={"query": "ERR-SPINDLE-7788 润滑精滤芯", "device_id": "pump-01", "top_k": 5},
            headers=op_hdrs,
        )
        assert search_pump.status_code == 200, search_pump.text
        out_pump = SearchSopDocsOutput.model_validate(search_pump.json())
        assert all(c.doc_id != receipt.created_sop_doc_id for c in out_pump.results)


def test_complete_workorder_directly_from_approved_clears_live_simulator_fault(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "wo_direct_complete_sim.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # Attach a deterministic LiveTelemetryStream with OVERHEAT scenario on cnc-01
        stream = LiveTelemetryStream(
            app.state.runtime.session_factory,
            fault_scenarios={"cnc-01": FaultScenario.OVERHEAT},
            seed=42,
        )
        app.state.runtime.live_stream = stream

        # Lock cnc-01 in maintenance and complete an approved workorder directly
        assert client.patch("/api/devices/cnc-01", json={"status": "maintenance"}).status_code == 200
        wo_id = _seed_workorder(app, device_id="cnc-01", status=WorkorderStatus.APPROVED)

        resp = client.post(
            f"/api/workorders/{wo_id}/complete",
            json={
                "resolution_notes": "直接完工并解除维护停机锁，验证模拟器恢复正常演进。",
                "restore_device_running": True,
                "resolve_related_alerts": True,
                "save_as_sop": False,
            },
        )
        assert resp.status_code == 200, resp.text
        data = WorkorderCompleteResponse.model_validate(resp.json())
        assert data.workorder.status == WorkorderStatus.RESOLVED
        assert data.device_restored is True
        assert data.current_device_status == DeviceStatus.RUNNING
        assert data.created_sop_doc_id is None

        # Next live tick must NOT immediately push cnc-01 back into overheat fault!
        stream.run_tick()
        with app.state.runtime.session_factory() as session:
            cnc = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert cnc is not None and cnc.status == DeviceStatus.RUNNING.value


# ---------------------------------------------------------------------------
# 3. Device Alert Threshold RBAC Tightening (Admin-Only) & Audit Trail
# ---------------------------------------------------------------------------


def test_device_threshold_admin_only_rbac_and_append_only_audit_trail(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "threshold_rbac.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")

        # 1. Viewer cannot PATCH device name or threshold -> 403
        assert (
            client.patch(
                "/api/devices/cnc-01",
                json={"name": "Viewer Rename"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.patch(
                "/api/devices/cnc-01",
                json={"temp_threshold": 90.0},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )

        # 2. Operator CAN edit non-threshold fields (name, simulator_enabled) and unchanged thresholds
        op_rename = client.patch(
            "/api/devices/cnc-01",
            json={"name": "CNC 数控加工中心 01（运维重命名）", "temp_threshold": 75.0},
            headers=op_hdrs,
        )
        assert op_rename.status_code == 200, op_rename.text
        assert DeviceItem.model_validate(op_rename.json()).name == "CNC 数控加工中心 01（运维重命名）"

        # 3. Operator CANNOT modify any of the 5 controlled threshold fields -> 403 FORBIDDEN
        for thresh_payload in (
            {"temp_threshold": 82.5},
            {"vibration_threshold": 9.0},
            {"current_threshold": 50.0},
            {"rpm_min_threshold": 1000.0},
            {"rpm_max_threshold": 4000.0},
            {"name": "混入阈值越权", "temp_threshold": 88.0},
        ):
            r_forbid = client.patch(
                "/api/devices/cnc-01",
                json=thresh_payload,
                headers=op_hdrs,
            )
            assert r_forbid.status_code == 403, f"Expected 403 for {thresh_payload}"
            err = ApiErrorResponse.model_validate(r_forbid.json())
            assert err.error_code == "FORBIDDEN"
            assert "修改设备告警阈值仅限系统管理员操作" in err.message

        # Verify cnc-01 temp_threshold was NOT mutated by blocked operator attempts
        with app.state.runtime.session_factory() as session:
            cnc_row = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert cnc_row is not None and cnc_row.temp_threshold == 75.0

        # 4. Operator CAN create device with preset defaults (no custom thresholds) -> 201
        op_create_ok = client.post(
            "/api/devices",
            json={
                "device_id": "op-default-01",
                "name": "运维默认阈值设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=op_hdrs,
        )
        assert op_create_ok.status_code == 201, op_create_ok.text

        # 5. Operator CANNOT create device with custom threshold overrides -> 403 FORBIDDEN
        for custom_override in (
            {"temp_threshold": 60.0},
            {"vibration_threshold": 4.2},
            {"current_threshold": 25.0},
            {"rpm_min_threshold": 600.0},
            {"rpm_max_threshold": 2400.0},
        ):
            r_create_forbid = client.post(
                "/api/devices",
                json={
                    "device_id": "op-custom-blocked",
                    "name": "运维自定义阈值应被拦截",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    **custom_override,
                },
                headers=op_hdrs,
            )
            assert r_create_forbid.status_code == 403
            err_c = ApiErrorResponse.model_validate(r_create_forbid.json())
            assert err_c.error_code == "FORBIDDEN"
            assert "修改设备告警阈值仅限系统管理员操作" in err_c.message

        # 6. Admin CAN update thresholds -> 200 + exact old/new recorded in append-only audit_logs
        admin_patch = client.patch(
            "/api/devices/cnc-01",
            json={"temp_threshold": 82.5, "rpm_min_threshold": 1200.0, "rpm_max_threshold": 4200.0},
            headers=admin_hdrs,
        )
        assert admin_patch.status_code == 200, admin_patch.text
        updated_dev = DeviceItem.model_validate(admin_patch.json())
        assert updated_dev.temp_threshold == 82.5
        assert updated_dev.rpm_min_threshold == 1200.0
        assert updated_dev.rpm_max_threshold == 4200.0

        # Operator cannot clear admin-set rpm_min_threshold back to null -> 403
        op_clear_rpm = client.patch(
            "/api/devices/cnc-01",
            json={"rpm_min_threshold": None},
            headers=op_hdrs,
        )
        assert op_clear_rpm.status_code == 403

        # Admin CAN create device with custom threshold overrides -> 201 + audit recorded
        admin_create = client.post(
            "/api/devices",
            json={
                "device_id": "admin-custom-01",
                "name": "管理员自定义阈值设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "temp_threshold": 68.0,
            },
            headers=admin_hdrs,
        )
        assert admin_create.status_code == 201, admin_create.text

        with app.state.runtime.session_factory() as session:
            thresh_audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(
                        AuditLog.server_name == "asset-api",
                        AuditLog.tool_name == "update_device_thresholds",
                    )
                    .order_by(AuditLog.id.asc())
                ).all()
            )
            assert len(thresh_audits) == 2

            patch_audit_payload = json.loads(thresh_audits[0].arguments_json)
            assert thresh_audits[0].caller_agent == "admin"
            assert patch_audit_payload["device_id"] == "cnc-01"
            assert patch_audit_payload["changed_by"] == "admin"
            assert patch_audit_payload["changes"]["temp_threshold"] == {"old": 75.0, "new": 82.5}
            assert patch_audit_payload["changes"]["rpm_min_threshold"] == {
                "old": None,
                "new": 1200.0,
            }
            assert patch_audit_payload["changes"]["rpm_max_threshold"] == {
                "old": None,
                "new": 4200.0,
            }

            create_audit_payload = json.loads(thresh_audits[1].arguments_json)
            assert create_audit_payload["device_id"] == "admin-custom-01"
            assert create_audit_payload["changes"]["temp_threshold"] == {"old": 75.0, "new": 68.0}


def test_operator_token_still_blocked_from_threshold_changes_when_auth_required_is_false(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "threshold_opt_auth.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        r = client.patch(
            "/api/devices/cnc-01",
            json={"temp_threshold": 99.0},
            headers=op_hdrs,
        )
        assert r.status_code == 403
        assert ApiErrorResponse.model_validate(r.json()).error_code == "FORBIDDEN"


# ---------------------------------------------------------------------------
# 4. Input Validation (NUL Bytes & Length) and Legacy SQLite Idempotent Migration
# ---------------------------------------------------------------------------


def test_workorder_complete_rejects_nul_bytes_and_short_notes(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "wo_validation.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        wo_id = _seed_workorder(app, status=WorkorderStatus.APPROVED)

        # Too short after stripping whitespace -> 422
        assert (
            client.post(
                f"/api/workorders/{wo_id}/complete",
                json={"resolution_notes": "   ok  "},
            ).status_code
            == 422
        )

        # NUL bytes in resolution_notes, replaced_parts, sop_title -> 422
        for bad_body in (
            {"resolution_notes": "正常维修说明\x00注入字节"},
            {"resolution_notes": "已完成主轴润滑系统排查与复归", "replaced_parts": "滤芯\x00A"},
            {
                "resolution_notes": "已完成主轴润滑系统排查与复归",
                "save_as_sop": True,
                "sop_title": "非法标题\x00SOP",
            },
        ):
            r = client.post(f"/api/workorders/{wo_id}/complete", json=bad_body)
            assert r.status_code == 422, f"Expected 422 for {bad_body!r}"


def test_legacy_sqlite_workorders_idempotent_migration_preserves_rows_and_audit_triggers(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "legacy_workorders.db"
    now_iso = "2026-12-20T09:00:00+00:00"

    # Build a legacy SQLite DB whose workorders table lacks all 7 closure columns
    raw_conn = sqlite3.connect(str(db_file))
    try:
        raw_conn.executescript(
            f"""
            CREATE TABLE devices (
                device_id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                line_id VARCHAR(64) NOT NULL,
                device_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                temp_threshold FLOAT NOT NULL,
                vibration_threshold FLOAT NOT NULL,
                current_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE workorders (
                workorder_id VARCHAR(64) PRIMARY KEY,
                device_id VARCHAR(64) NOT NULL,
                alert_id VARCHAR(64),
                title VARCHAR(200) NOT NULL,
                description TEXT NOT NULL,
                priority VARCHAR(16) NOT NULL,
                status VARCHAR(32) NOT NULL,
                created_by_agent VARCHAR(64) NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ck_workorders_priority CHECK (priority IN ('low', 'medium', 'high', 'urgent')),
                CONSTRAINT ck_workorders_status CHECK (status IN ('pending_approval', 'approved', 'in_progress', 'resolved', 'rejected'))
            );
            CREATE TABLE audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id VARCHAR(64) NOT NULL,
                server_name VARCHAR(64) NOT NULL,
                caller_agent VARCHAR(64) NOT NULL,
                tool_name VARCHAR(64) NOT NULL,
                arguments_json TEXT NOT NULL,
                ok BOOLEAN NOT NULL,
                error_message TEXT,
                latency_ms FLOAT NOT NULL,
                created_at DATETIME NOT NULL
            );
            INSERT INTO devices VALUES (
                'legacy-cnc-01', '历史数控中心 01', 'line-legacy', 'cnc_machine',
                'maintenance', 75.0, 6.0, 38.0, '{now_iso}', '{now_iso}'
            );
            INSERT INTO workorders VALUES (
                'wo-legacy-001', 'legacy-cnc-01', NULL, '历史已审批工单', '历史故障记录不可丢失',
                'high', 'approved', 'operations', '{now_iso}', '{now_iso}'
            );
            INSERT INTO audit_logs
                (trace_id, server_name, caller_agent, tool_name, arguments_json, ok, error_message, latency_ms, created_at)
            VALUES
                ('trace-leg-wo', 'workorder-mcp', 'operations', 'draft_workorder', '{{}}', 1, NULL, 1.2, '{now_iso}');
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    # Run init_db twice to verify idempotency and zero data loss
    db_url = _sqlite_url(db_file)
    eng1 = init_db(db_url)
    eng1.dispose()
    eng2 = init_db(db_url)
    try:
        inspector = inspect(eng2)
        wo_cols = {col["name"] for col in inspector.get_columns("workorders")}
        assert {
            "resolution_notes",
            "replaced_parts",
            "started_by",
            "started_at",
            "completed_by",
            "completed_at",
            "sop_doc_id",
        }.issubset(wo_cols)

        sf = get_session_factory(eng2)
        with sf() as session:
            wo = session.scalar(select(Workorder).where(Workorder.workorder_id == "wo-legacy-001"))
            assert wo is not None
            assert wo.title == "历史已审批工单"
            assert wo.status == WorkorderStatus.APPROVED.value
            assert wo.resolution_notes == ""
            assert wo.replaced_parts == ""
            assert wo.started_by is None
            assert wo.sop_doc_id is None

            # Append-only trigger on audit_logs MUST remain intact
            with pytest.raises(Exception, match="audit_logs is append-only"):
                session.execute(text("DELETE FROM audit_logs WHERE trace_id = 'trace-leg-wo'"))
                session.commit()
            session.rollback()
    finally:
        eng2.dispose()

    # Boot FastAPI on migrated legacy DB and complete the historical approved workorder
    app = create_app(
        db_url=db_url,
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        r_start = client.post("/api/workorders/wo-legacy-001/start")
        assert r_start.status_code == 200
        r_comp = client.post(
            "/api/workorders/wo-legacy-001/complete",
            json={
                "resolution_notes": "历史迁移工单完成检修并成功恢复设备运行。",
                "restore_device_running": True,
                "save_as_sop": True,
            },
        )
        assert r_comp.status_code == 200
        receipt = WorkorderCompleteResponse.model_validate(r_comp.json())
        assert receipt.device_restored is True
        assert receipt.current_device_status == DeviceStatus.RUNNING
        assert receipt.created_sop_doc_id is not None


def test_workorder_full_hitl_approval_to_closure_and_concurrent_double_complete_guard(
    tmp_path: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    app = create_app(
        db_url=_sqlite_url(tmp_path / "wo_concurrent_hitl.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")

        # 1. Start from real seeded pending approval (appr-demo-001 -> wo-demo-001)
        # Before approval, wo-demo-001 MUST NOT be startable or completable (409)
        assert client.post("/api/workorders/wo-demo-001/start", headers=op_hdrs).status_code == 409
        assert (
            client.post(
                "/api/workorders/wo-demo-001/complete",
                json={"resolution_notes": "未经审批直接尝试完工 wo-demo-001"},
                headers=op_hdrs,
            ).status_code
            == 409
        )

        # 2. Approve appr-demo-001 via HITL endpoint -> wo-demo-001 becomes approved
        appr_resp = client.post(
            "/api/approvals/appr-demo-001/decision",
            json={"decision": "approved", "reviewer": "operator", "comment": "同意派单检修"},
            headers=op_hdrs,
        )
        assert appr_resp.status_code == 200

        # 3. Filter GET /api/workorders by status/device_id/priority/limit
        filtered = WorkorderListResponse.model_validate(
            client.get(
                "/api/workorders",
                params={"status": "approved", "device_id": "motor-01", "limit": 10},
                headers=op_hdrs,
            ).json()
        )
        assert any(item.workorder_id == "wo-demo-001" for item in filtered.items)
        assert filtered.counts["approved"] >= 1

        # 4. Concurrent double-complete race: exactly 1 succeeds (200), 1 fails (409)
        def _attempt_complete(idx: int) -> int:
            resp = client.post(
                "/api/workorders/wo-demo-001/complete",
                json={
                    "resolution_notes": f"并发完工提交 #{idx}：已清理油路并完成主轴动平衡校验。",
                    "save_as_sop": True,
                    "sop_title": f"主轴并发复盘自定义标题-{idx}",
                },
                headers=admin_hdrs,
            )
            return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(_attempt_complete, (1, 2)))
        assert codes == [200, 409]

        # Verify custom sop_title persisted & deleting SOP sets workorder.sop_doc_id to NULL
        after = WorkorderListResponse.model_validate(
            client.get("/api/workorders", params={"status": "resolved"}, headers=admin_hdrs).json()
        )
        wo_done = next(item for item in after.items if item.workorder_id == "wo-demo-001")
        assert wo_done.completed_by == "admin"
        assert wo_done.sop_doc_id is not None
        sop_id = wo_done.sop_doc_id

        del_resp = client.delete(f"/api/knowledge/docs/{sop_id}", headers=admin_hdrs)
        assert del_resp.status_code == 200

        with app.state.runtime.session_factory() as session:
            wo_row = session.scalar(select(Workorder).where(Workorder.workorder_id == "wo-demo-001"))
            assert wo_row is not None and wo_row.sop_doc_id is None


# ---------------------------------------------------------------------------
# 5. PR #19 Review Hardening Regression Tests (P1-1, P1-2, P2-1, P2-2)
# ---------------------------------------------------------------------------


def test_p1_patch_device_explicit_null_non_nullable_thresholds_fail_closed(
    tmp_path: Path,
) -> None:
    # Auth-enabled mode: operator gets 403 FORBIDDEN, admin gets 422 VALIDATION_ERROR
    app_auth = create_app(
        db_url=_sqlite_url(tmp_path / "p1_null_thresh_auth.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app_auth) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")

        for field_name in ("temp_threshold", "vibration_threshold", "current_threshold"):
            r_op = client.patch(
                "/api/devices/cnc-01",
                json={field_name: None},
                headers=op_hdrs,
            )
            assert r_op.status_code == 403, f"Expected 403 for operator null {field_name}"
            err_op = ApiErrorResponse.model_validate(r_op.json())
            assert err_op.error_code == "FORBIDDEN"
            assert "修改设备告警阈值仅限系统管理员操作" in err_op.message

            r_admin = client.patch(
                "/api/devices/cnc-01",
                json={field_name: None},
                headers=admin_hdrs,
            )
            assert r_admin.status_code == 422, f"Expected 422 for admin null {field_name}"
            err_admin = ApiErrorResponse.model_validate(r_admin.json())
            assert err_admin.error_code == "VALIDATION_ERROR"

    # Anonymous compat mode (auth_required=False): explicit null also fails closed with 422
    app_anon = create_app(
        db_url=_sqlite_url(tmp_path / "p1_null_thresh_anon.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app_anon) as client:
        r_anon = client.patch("/api/devices/cnc-01", json={"temp_threshold": None})
        assert r_anon.status_code == 422
        assert ApiErrorResponse.model_validate(r_anon.json()).error_code == "VALIDATION_ERROR"


def test_p1_complete_workorder_does_not_restore_offline_or_idle_devices_or_clear_fault(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_offline_idle_guard.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        cleared_devices: list[str] = []

        class _StubLiveStream:
            def clear_device_fault(self, device_id: str) -> None:
                cleared_devices.append(device_id)

        app.state.runtime.live_stream = _StubLiveStream()

        # 1. Offline device MUST stay offline with device_restored=False and NO clear_device_fault
        assert client.patch("/api/devices/cnc-01", json={"status": "offline"}).status_code == 200
        wo_off = _seed_workorder(app, device_id="cnc-01", status=WorkorderStatus.APPROVED)
        r_off = client.post(
            f"/api/workorders/{wo_off}/complete",
            json={
                "resolution_notes": "离线设备现场排查完毕，但硬件仍处于断网离线状态。",
                "restore_device_running": True,
            },
        )
        assert r_off.status_code == 200, r_off.text
        rec_off = WorkorderCompleteResponse.model_validate(r_off.json())
        assert rec_off.device_restored is False
        assert rec_off.previous_device_status == DeviceStatus.OFFLINE
        assert rec_off.current_device_status == DeviceStatus.OFFLINE
        assert cleared_devices == []

        # 2. Idle device MUST stay idle with device_restored=False and NO clear_device_fault
        assert client.patch("/api/devices/robot-01", json={"status": "idle"}).status_code == 200
        wo_idle = _seed_workorder(app, device_id="robot-01", status=WorkorderStatus.APPROVED)
        r_idle = client.post(
            f"/api/workorders/{wo_idle}/complete",
            json={
                "resolution_notes": "待机机械臂例行校准完毕，继续保持待机状态。",
                "restore_device_running": True,
            },
        )
        assert r_idle.status_code == 200, r_idle.text
        rec_idle = WorkorderCompleteResponse.model_validate(r_idle.json())
        assert rec_idle.device_restored is False
        assert rec_idle.previous_device_status == DeviceStatus.IDLE
        assert rec_idle.current_device_status == DeviceStatus.IDLE
        assert cleared_devices == []

        # 3. Warning/Fault devices ARE restored to running and trigger clear_device_fault
        assert client.patch("/api/devices/pump-01", json={"status": "warning"}).status_code == 200
        wo_warn = _seed_workorder(app, device_id="pump-01", status=WorkorderStatus.APPROVED)
        r_warn = client.post(
            f"/api/workorders/{wo_warn}/complete",
            json={
                "resolution_notes": "已更换液压泵吸油滤芯，消除告警并恢复正常运行。",
                "restore_device_running": True,
            },
        )
        assert r_warn.status_code == 200, r_warn.text
        rec_warn = WorkorderCompleteResponse.model_validate(r_warn.json())
        assert rec_warn.device_restored is True
        assert rec_warn.previous_device_status == DeviceStatus.WARNING
        assert rec_warn.current_device_status == DeviceStatus.RUNNING
        assert cleared_devices == ["pump-01"]


def test_p2_resolve_related_alerts_never_closes_cross_device_dirty_linked_alert(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p2_cross_device_alert.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # Simulate dirty workorder on cnc-01 whose alert_id points to an alert on pump-01
        foreign_alert_id = _seed_alert(
            app,
            device_id="pump-01",
            category="high_vibration",
            message="pump-01 跨设备脏引用告警",
            status=AlertStatus.OPEN,
        )
        own_alert_id = _seed_alert(
            app,
            device_id="cnc-01",
            category="over_temperature",
            message="cnc-01 自身告警",
            status=AlertStatus.OPEN,
        )
        wo_dirty = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=foreign_alert_id,
            status=WorkorderStatus.APPROVED,
        )

        resp = client.post(
            f"/api/workorders/{wo_dirty}/complete",
            json={
                "resolution_notes": "已完成 cnc-01 维修闭环，验证不会误消警 pump-01 的告警。",
                "resolve_related_alerts": True,
            },
        )
        assert resp.status_code == 200, resp.text

        with app.state.runtime.session_factory() as session:
            own_row = session.scalar(select(Alert).where(Alert.alert_id == own_alert_id))
            foreign_row = session.scalar(select(Alert).where(Alert.alert_id == foreign_alert_id))
            assert own_row is not None and own_row.status == AlertStatus.RESOLVED.value
            assert foreign_row is not None and foreign_row.status == AlertStatus.OPEN.value


def test_p2_start_workorder_forbids_extra_fields_while_accepting_empty_or_empty_json(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p2_start_body_guard.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")

        wo_spoof = _seed_workorder(app, status=WorkorderStatus.APPROVED)
        wo_empty_json = _seed_workorder(app, status=WorkorderStatus.APPROVED)
        wo_no_body = _seed_workorder(app, status=WorkorderStatus.APPROVED)

        # Extra/spoofed field MUST be rejected with 422 VALIDATION_ERROR
        r_spoof = client.post(
            f"/api/workorders/{wo_spoof}/start",
            json={"started_by": "admin"},
            headers=op_hdrs,
        )
        assert r_spoof.status_code == 422
        assert ApiErrorResponse.model_validate(r_spoof.json()).error_code == "VALIDATION_ERROR"

        # Empty JSON object '{}' succeeds with 200
        r_empty_json = client.post(
            f"/api/workorders/{wo_empty_json}/start",
            json={},
            headers=op_hdrs,
        )
        assert r_empty_json.status_code == 200, r_empty_json.text
        assert WorkorderStartResponse.model_validate(r_empty_json.json()).workorder.started_by == "operator"

        # Completely empty body succeeds with 200
        r_no_body = client.post(
            f"/api/workorders/{wo_no_body}/start",
            headers=op_hdrs,
        )
        assert r_no_body.status_code == 200, r_no_body.text
        assert WorkorderStartResponse.model_validate(r_no_body.json()).workorder.started_by == "operator"


# ---------------------------------------------------------------------------
# 6. External MQTT Device Workorder Closure & Debounced Telemetry Auto-Recovery
# ---------------------------------------------------------------------------


def test_external_mqtt_vibration_fault_workorder_closure_with_and_without_alert_id(
    tmp_path: Path,
) -> None:
    """Reproduce owner screenshot scenario: external MQTT cnc_01 fault -> workorder closure -> running & 0 open alerts."""
    from datetime import datetime, timedelta, timezone

    from ind_ops_mas.contracts import AlertListResponse, DeviceListResponse
    from ind_ops_mas.mcp_servers import WorkorderMcpService
    from ind_ops_mas.mqtt import MqttTelemetryIngestor

    app = create_app(
        db_url=_sqlite_url(tmp_path / "ext_mqtt_wo_closure.db"),
        settings=Settings(
            _env_file=None,
            auth_required=True,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            mqtt_enabled=False,
        ),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")

        # Register line_01 and external MQTT device cnc_01 (matching real owner test topology)
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line_01", "name": "外部测试产线 01"},
                headers=admin_hdrs,
            ).status_code
            == 201
        )
        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "cnc_01",
                "name": "外部 CNC 主轴 01",
                "line_id": "line_01",
                "device_type": "cnc_machine",
                "protocol": "mqtt",
                "simulator_enabled": False,
                "temp_threshold": 75.0,
                "vibration_threshold": 6.5,
                "current_threshold": 38.0,
            },
            headers=admin_hdrs,
        )
        assert dev_resp.status_code == 201, dev_resp.text

        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)
        wo_svc = WorkorderMcpService(sf)
        topic = "factory/line_01/cnc_01/telemetry"
        t0 = datetime(2026, 12, 28, 9, 31, 57, tzinfo=timezone.utc)

        # 1. External MQTT vibration breach (12.51 mm/s > 6.50 mm/s) -> fault + open high_vibration alert
        breach_res = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.5,
                "vibration": 12.51,
                "current": 25.1,
                "rpm": 3100.0,
                "spindle_load": 57.4,
                "coolant_temp": 24.3,
                "timestamp": t0.isoformat(),
            },
        )
        assert breach_res.is_anomaly is True
        assert len(breach_res.alerts_created) == 1
        vib_alert_id = breach_res.alerts_created[0]

        # Also seed a second acknowledged alert on cnc_01 + an unrelated alert on pump-01
        extra_alert_id = _seed_alert(
            app,
            device_id="cnc_01",
            line_id="line_01",
            severity=AlertSeverity.WARNING,
            category="over_temperature",
            message="历史温度预警",
            status=AlertStatus.ACKNOWLEDGED,
        )
        other_dev_alert_id = _seed_alert(
            app,
            device_id="pump-01",
            line_id="line-a",
            severity=AlertSeverity.WARNING,
            category="high_vibration",
            message="其他设备独立告警",
            status=AlertStatus.OPEN,
        )

        # Single normal telemetry frame arrives (health=100, vibration=3.05) -> does not flap-resolve yet
        norm_res = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.5,
                "vibration": 3.05,
                "current": 25.1,
                "rpm": 3100.0,
                "spindle_load": 57.4,
                "coolant_temp": 24.3,
                "timestamp": (t0 + timedelta(seconds=10)).isoformat(),
            },
        )
        assert norm_res.is_anomaly is False
        assert norm_res.health_score == 100.0

        # Scenario A: Workorder drafted with alert_id=None -> approve -> start -> complete
        draft_a = wo_svc.draft_workorder(
            {
                "device_id": "cnc_01",
                "alert_id": None,
                "title": "cnc_01 振动异常检修工单（无显式 alert_id）",
                "description": "排查主轴动平衡与刀具夹持松动。",
                "priority": "high",
                "caller_agent": "operations",
            }
        )
        assert (
            client.post(
                f"/api/approvals/{draft_a.approval_id}/decision",
                json={"decision": "approved", "reviewer": "operator"},
                headers=op_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/workorders/{draft_a.target_id}/start",
                headers=op_hdrs,
            ).status_code
            == 200
        )
        comp_a = client.post(
            f"/api/workorders/{draft_a.target_id}/complete",
            json={
                "resolution_notes": "已重新紧固主轴刀柄并复测振动 3.05 mm/s，运行平稳。",
            },
            headers=op_hdrs,
        )
        assert comp_a.status_code == 200, comp_a.text
        rec_a = WorkorderCompleteResponse.model_validate(comp_a.json())
        assert rec_a.device_restored is True
        assert rec_a.previous_device_status == DeviceStatus.FAULT
        assert rec_a.current_device_status == DeviceStatus.RUNNING
        assert rec_a.resolved_alerts_count == 2
        assert rec_a.workorder.active_alert_count == 0

        # Verify GET /api/devices and GET /api/alerts no longer show fault or open alerts for cnc_01
        devs_a = DeviceListResponse.model_validate(
            client.get("/api/devices", headers=op_hdrs).json()
        ).devices
        cnc_a = next(d for d in devs_a if d.device_id == "cnc_01")
        assert cnc_a.status == DeviceStatus.RUNNING
        assert cnc_a.latest_health_score == 100.0

        open_cnc_a = AlertListResponse.model_validate(
            client.get(
                "/api/alerts",
                params={"device_id": "cnc_01", "status": "open"},
                headers=op_hdrs,
            ).json()
        ).alerts
        ack_cnc_a = AlertListResponse.model_validate(
            client.get(
                "/api/alerts",
                params={"device_id": "cnc_01", "status": "acknowledged"},
                headers=op_hdrs,
            ).json()
        ).alerts
        assert open_cnc_a == []
        assert ack_cnc_a == []

        with sf() as session:
            assert (
                session.scalar(select(Alert).where(Alert.alert_id == vib_alert_id)).status
                == AlertStatus.RESOLVED.value
            )
            assert (
                session.scalar(select(Alert).where(Alert.alert_id == extra_alert_id)).status
                == AlertStatus.RESOLVED.value
            )
            assert (
                session.scalar(select(Alert).where(Alert.alert_id == other_dev_alert_id)).status
                == AlertStatus.OPEN.value
            )
            audit_row = session.scalar(
                select(AuditLog)
                .where(
                    AuditLog.server_name == "workorder-api",
                    AuditLog.tool_name == "complete_workorder",
                )
                .order_by(AuditLog.id.desc())
            )
            assert audit_row is not None
            audit_args = json.loads(audit_row.arguments_json)
            assert set(audit_args["resolved_alert_ids"]) == {vib_alert_id, extra_alert_id}

        # Scenario B: Workorder drafted WITH explicit alert_id -> approve -> complete
        breach_b = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 57.0,
                "vibration": 11.4,
                "current": 26.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(minutes=5)).isoformat(),
            },
        )
        assert len(breach_b.alerts_created) == 1
        vib_alert_b = breach_b.alerts_created[0]

        draft_b = wo_svc.draft_workorder(
            {
                "device_id": "cnc_01",
                "alert_id": vib_alert_b,
                "title": "cnc_01 振动复发闭环工单（绑定 alert_id）",
                "description": "更换主轴联轴器弹性垫片。",
                "priority": "urgent",
                "caller_agent": "operations",
            }
        )
        assert (
            client.post(
                f"/api/approvals/{draft_b.approval_id}/decision",
                json={"decision": "approved", "reviewer": "operator"},
                headers=op_hdrs,
            ).status_code
            == 200
        )
        comp_b = client.post(
            f"/api/workorders/{draft_b.target_id}/complete",
            json={
                "resolution_notes": "已更换联轴器弹性垫片并完成振动复检，恢复正常运行。",
            },
            headers=op_hdrs,
        )
        assert comp_b.status_code == 200, comp_b.text
        rec_b = WorkorderCompleteResponse.model_validate(comp_b.json())
        assert rec_b.device_restored is True
        assert rec_b.current_device_status == DeviceStatus.RUNNING
        assert rec_b.resolved_alerts_count == 1
        assert (
            client.get(
                "/api/alerts",
                params={"device_id": "cnc_01", "status": "open"},
                headers=op_hdrs,
            ).json()["alerts"]
            == []
        )


def test_approval_request_status_change_to_resolved_restores_device_and_resolves_alerts(
    tmp_path: Path,
) -> None:
    """Approving HITL request_status_change -> resolved must also restore device & close active alerts."""
    from ind_ops_mas.contracts import ApprovalDecisionResponse
    from ind_ops_mas.mcp_servers import WorkorderMcpService

    app = create_app(
        db_url=_sqlite_url(tmp_path / "req_status_change_resolved.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        sf = app.state.runtime.session_factory
        wo_svc = WorkorderMcpService(sf)

        # Put cnc-01 into fault with an active open alert and an in_progress workorder
        assert (
            client.patch("/api/devices/cnc-01", json={"status": "fault"}, headers=op_hdrs).status_code
            == 200
        )
        alert_id = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="high_vibration",
            message="主轴振动 12.51 mm/s 超限",
            status=AlertStatus.OPEN,
        )
        wo_id = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=None,
            status=WorkorderStatus.IN_PROGRESS,
        )

        # Enqueue HITL request_status_change -> resolved and approve it
        pending = wo_svc.request_status_change(
            {
                "workorder_id": wo_id,
                "target_status": "resolved",
                "reason": "现场维修完成，申请关闭工单并恢复设备运行。",
                "caller_agent": "operations",
            }
        )
        dec_resp = client.post(
            f"/api/approvals/{pending.approval_id}/decision",
            json={
                "decision": "approved",
                "reviewer": "operator",
                "comment": "确认现场复检正常，同意完工闭环。",
            },
            headers=op_hdrs,
        )
        assert dec_resp.status_code == 200, dec_resp.text
        dec = ApprovalDecisionResponse.model_validate(dec_resp.json())
        assert dec.status == "approved"
        assert "restored from fault to running" in (dec.executed_effect or "")

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            wo = session.scalar(select(Workorder).where(Workorder.workorder_id == wo_id))
            alert = session.scalar(select(Alert).where(Alert.alert_id == alert_id))
            assert dev is not None and dev.status == DeviceStatus.RUNNING.value
            assert wo is not None and wo.status == WorkorderStatus.RESOLVED.value
            assert wo.completed_by == "operator" and wo.completed_at is not None
            assert alert is not None and alert.status == AlertStatus.RESOLVED.value
            assert alert.resolved_at is not None

        # Offline device MUST remain offline even when resolved via request_status_change
        assert (
            client.patch("/api/devices/pump-01", json={"status": "offline"}, headers=op_hdrs).status_code
            == 200
        )
        wo_off = _seed_workorder(app, device_id="pump-01", status=WorkorderStatus.IN_PROGRESS)
        pending_off = wo_svc.request_status_change(
            {
                "workorder_id": wo_off,
                "target_status": "resolved",
                "reason": "离线设备结单",
                "caller_agent": "operations",
            }
        )
        assert (
            client.post(
                f"/api/approvals/{pending_off.approval_id}/decision",
                json={"decision": "approved", "reviewer": "operator"},
                headers=op_hdrs,
            ).status_code
            == 200
        )
        with sf() as session:
            pump = session.scalar(select(Device).where(Device.device_id == "pump-01"))
            assert pump is not None and pump.status == DeviceStatus.OFFLINE.value


def test_telemetry_debounced_auto_recovery_and_anti_flap_guard(tmp_path: Path) -> None:
    """Consecutive normal telemetry auto-resolves threshold alerts & restores running; single frames never flap."""
    from datetime import datetime, timedelta, timezone

    from ind_ops_mas.mqtt import MqttTelemetryIngestor

    app = create_app(
        db_url=_sqlite_url(tmp_path / "telemetry_auto_recovery.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            mqtt_enabled=False,
        ),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "ext-rec-01",
                    "name": "外部自恢复 CNC",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "temp_threshold": 75.0,
                    "vibration_threshold": 6.5,
                    "current_threshold": 38.0,
                },
            ).status_code
            == 201
        )
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)
        topic = "factory/line-a/ext-rec-01/telemetry"
        t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)

        # 1. Trigger critical vibration breach -> fault + open high_vibration alert
        r_breach = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 12.51,
                "current": 25.0,
                "rpm": 3100.0,
                "timestamp": t0.isoformat(),
            },
        )
        assert len(r_breach.alerts_created) == 1
        vib_alert_id = r_breach.alerts_created[0]

        def _state() -> tuple[str, str]:
            with sf() as session:
                d = session.scalar(select(Device).where(Device.device_id == "ext-rec-01"))
                a = session.scalar(select(Alert).where(Alert.alert_id == vib_alert_id))
                assert d is not None and a is not None
                return d.status, a.status

        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 2. 1st normal frame -> MUST NOT prematurely clear alert or fault (anti-flap)
        r_norm1 = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 3.05,
                "current": 25.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=5)).isoformat(),
            },
        )
        assert r_norm1.alerts_resolved == []
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 3. 2nd normal frame -> still below 3-frame threshold
        r_norm2 = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.2,
                "vibration": 3.01,
                "current": 25.1,
                "rpm": 3105.0,
                "timestamp": (t0 + timedelta(seconds=10)).isoformat(),
            },
        )
        assert r_norm2.alerts_resolved == []
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 4. Partial custom-only frame omitting `vibration` MUST NOT resolve high_vibration
        r_partial = ingestor.ingest_to_db(
            topic,
            {
                "spindle_load": 55.0,
                "timestamp": (t0 + timedelta(seconds=12)).isoformat(),
            },
        )
        assert r_partial.alerts_resolved == []
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 5. Another breach resets consecutive normal streak
        ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.5,
                "vibration": 9.2,
                "current": 25.5,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=15)).isoformat(),
            },
        )
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 6. Three consecutive normal frames -> auto-resolves alert & restores running!
        for idx, offset in enumerate((20, 25, 30), start=1):
            r = ingestor.ingest_to_db(
                topic,
                {
                    "temperature": 56.5,
                    "vibration": 3.05,
                    "current": 25.1,
                    "rpm": 3100.0,
                    "timestamp": (t0 + timedelta(seconds=offset)).isoformat(),
                },
            )
            if idx < 3:
                assert r.alerts_resolved == []
                assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)
            else:
                assert r.alerts_resolved == [vib_alert_id]
                assert r.device_status_updated is True
                assert _state() == (DeviceStatus.RUNNING.value, AlertStatus.RESOLVED.value)

        with sf() as session:
            resolved_row = session.scalar(select(Alert).where(Alert.alert_id == vib_alert_id))
            assert resolved_row is not None and resolved_row.resolved_at is not None

        # 7. Fault/warning device with ZERO active alerts recovers IMMEDIATELY on 1st normal frame
        assert client.patch("/api/devices/ext-rec-01", json={"status": "fault"}).status_code == 200
        r_imm = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 55.0,
                "vibration": 2.9,
                "current": 24.5,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=40)).isoformat(),
            },
        )
        assert r_imm.device_status_updated is True
        with sf() as session:
            d_imm = session.scalar(select(Device).where(Device.device_id == "ext-rec-01"))
            assert d_imm is not None and d_imm.status == DeviceStatus.RUNNING.value


def test_maintenance_locked_device_never_auto_unlocked_by_normal_telemetry(
    tmp_path: Path,
) -> None:
    """HITL maintenance lock must never be cleared or auto-resolved by normal telemetry frames."""
    from datetime import datetime, timedelta, timezone

    from ind_ops_mas.mqtt import MqttTelemetryIngestor

    app = create_app(
        db_url=_sqlite_url(tmp_path / "maint_lock_telemetry_guard.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            mqtt_enabled=False,
        ),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "ext-maint-lock-01",
                    "name": "维护锁定测试设备",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "vibration_threshold": 6.5,
                },
            ).status_code
            == 201
        )
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)
        topic = "factory/line-a/ext-maint-lock-01/telemetry"
        t0 = datetime(2026, 12, 28, 11, 0, 0, tzinfo=timezone.utc)

        # Trigger fault alert, then lock device into HITL maintenance state
        r_breach = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 11.8,
                "current": 25.0,
                "rpm": 3100.0,
                "timestamp": t0.isoformat(),
            },
        )
        alert_id = r_breach.alerts_created[0]
        assert (
            client.patch("/api/devices/ext-maint-lock-01", json={"status": "maintenance"}).status_code
            == 200
        )

        # Send 5 consecutive normal frames -> maintenance lock & alert MUST remain intact!
        for i in range(1, 6):
            res = ingestor.ingest_to_db(
                topic,
                {
                    "temperature": 45.0,
                    "vibration": 1.2,
                    "current": 5.0,
                    "rpm": 0.0,
                    "timestamp": (t0 + timedelta(seconds=i * 5)).isoformat(),
                },
            )
            assert res.device_status_updated is False
            assert res.alerts_resolved == []

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "ext-maint-lock-01"))
            alert = session.scalar(select(Alert).where(Alert.alert_id == alert_id))
            assert dev is not None and dev.status == DeviceStatus.MAINTENANCE.value
            assert alert is not None and alert.status == AlertStatus.OPEN.value


# ---------------------------------------------------------------------------
# 7. PR #43 L2 Review Regression Tests (P1-1, P1-2, P1-3, P1-4, P2-1)
# ---------------------------------------------------------------------------


def test_p1_1_offline_workorder_closure_preserves_comm_loss_alert_on_both_paths(
    tmp_path: Path,
) -> None:
    """P1-1: closing workorders for an offline device must never close active `comm_loss` alerts."""
    from ind_ops_mas.mcp_servers import WorkorderMcpService

    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_1_offline_comm_loss.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        sf = app.state.runtime.session_factory
        wo_svc = WorkorderMcpService(sf)

        assert (
            client.patch("/api/devices/cnc-01", json={"status": "offline"}, headers=op_hdrs).status_code
            == 200
        )
        comm_alert_id = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="comm_loss",
            message="设备 cnc-01 心跳超时离线",
            status=AlertStatus.OPEN,
        )
        vib_alert_1 = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="high_vibration",
            message="主轴振动 12.1 mm/s 超限",
            status=AlertStatus.OPEN,
        )

        # Path A: complete_workorder closes high_vibration while leaving offline + comm_loss intact
        wo_a = _seed_workorder(app, device_id="cnc-01", status=WorkorderStatus.APPROVED)
        resp_a = client.post(
            f"/api/workorders/{wo_a}/complete",
            json={
                "resolution_notes": "离线期间完成机械振动排查，等待设备通电恢复上线。",
                "restore_device_running": True,
                "resolve_related_alerts": True,
            },
            headers=op_hdrs,
        )
        assert resp_a.status_code == 200, resp_a.text
        rec_a = WorkorderCompleteResponse.model_validate(resp_a.json())
        assert rec_a.device_restored is False
        assert rec_a.current_device_status == DeviceStatus.OFFLINE
        assert rec_a.resolved_alerts_count >= 1
        assert rec_a.workorder.active_alert_count == 1

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            comm = session.scalar(select(Alert).where(Alert.alert_id == comm_alert_id))
            vib1 = session.scalar(select(Alert).where(Alert.alert_id == vib_alert_1))
            assert dev is not None and dev.status == DeviceStatus.OFFLINE.value
            assert comm is not None and comm.status == AlertStatus.OPEN.value
            assert vib1 is not None and vib1.status == AlertStatus.RESOLVED.value

        # Path B: HITL request_status_change -> resolved also preserves offline + comm_loss
        vib_alert_2 = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.WARNING,
            category="high_vibration",
            message="离线前残余振动预警",
            status=AlertStatus.OPEN,
        )
        wo_b = _seed_workorder(app, device_id="cnc-01", status=WorkorderStatus.IN_PROGRESS)
        pending = wo_svc.request_status_change(
            {
                "workorder_id": wo_b,
                "target_status": "resolved",
                "reason": "离线设备振动工单结单",
                "caller_agent": "operations",
            }
        )
        dec_b = client.post(
            f"/api/approvals/{pending.approval_id}/decision",
            json={"decision": "approved", "reviewer": "operator"},
            headers=op_hdrs,
        )
        assert dec_b.status_code == 200, dec_b.text

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            comm = session.scalar(select(Alert).where(Alert.alert_id == comm_alert_id))
            vib2 = session.scalar(select(Alert).where(Alert.alert_id == vib_alert_2))
            assert dev is not None and dev.status == DeviceStatus.OFFLINE.value
            assert comm is not None and comm.status == AlertStatus.OPEN.value
            assert vib2 is not None and vib2.status == AlertStatus.RESOLVED.value


def test_p1_2_multi_active_workorders_preserve_maintenance_and_sibling_alerts_until_last_closes(
    tmp_path: Path,
) -> None:
    """P1-2: closing one of multiple active workorders keeps maintenance lock & sibling alerts open."""
    from ind_ops_mas.mcp_servers import WorkorderMcpService

    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_2_multi_wo.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        sf = app.state.runtime.session_factory
        wo_svc = WorkorderMcpService(sf)

        # Lock cnc-01 in maintenance with 2 distinct alerts and 3 active workorders
        assert (
            client.patch("/api/devices/cnc-01", json={"status": "maintenance"}, headers=op_hdrs).status_code
            == 200
        )
        alert_1 = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="over_temperature",
            message="主轴过温告警 #1",
            status=AlertStatus.OPEN,
        )
        alert_2 = _seed_alert(
            app,
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="high_vibration",
            message="主轴振动告警 #2",
            status=AlertStatus.OPEN,
        )
        wo_1 = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=alert_1,
            title="工单 1：温升油路检修",
            status=WorkorderStatus.IN_PROGRESS,
        )
        wo_2 = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=alert_2,
            title="工单 2：轴承振动更换",
            status=WorkorderStatus.APPROVED,
        )
        wo_3_unbound = _seed_workorder(
            app,
            device_id="cnc-01",
            alert_id=None,
            title="工单 3：常规紧固检查（无绑定告警）",
            status=WorkorderStatus.IN_PROGRESS,
        )

        # 1. Close wo_1 via complete_workorder -> maintenance preserved, only alert_1 closed, alert_2 stays open
        r1 = client.post(
            f"/api/workorders/{wo_1}/complete",
            json={
                "resolution_notes": "已完成油路冷却器清洗，等待轴承工单完成后统一解锁复产。",
                "restore_device_running": True,
                "resolve_related_alerts": True,
            },
            headers=op_hdrs,
        )
        assert r1.status_code == 200, r1.text
        rec1 = WorkorderCompleteResponse.model_validate(r1.json())
        assert rec1.device_restored is False
        assert rec1.current_device_status == DeviceStatus.MAINTENANCE
        assert rec1.resolved_alerts_count == 1

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            a1 = session.scalar(select(Alert).where(Alert.alert_id == alert_1))
            a2 = session.scalar(select(Alert).where(Alert.alert_id == alert_2))
            assert dev is not None and dev.status == DeviceStatus.MAINTENANCE.value
            assert a1 is not None and a1.status == AlertStatus.RESOLVED.value
            assert a2 is not None and a2.status == AlertStatus.OPEN.value

        # 2. Close wo_3_unbound via HITL request_status_change -> resolved while wo_2 still active
        #    -> maintenance still preserved and alert_2 still untouched!
        pending_3 = wo_svc.request_status_change(
            {
                "workorder_id": wo_3_unbound,
                "target_status": "resolved",
                "reason": "紧固检查完成，但工单 2 仍在等待执行",
                "caller_agent": "operations",
            }
        )
        r3 = client.post(
            f"/api/approvals/{pending_3.approval_id}/decision",
            json={"decision": "approved", "reviewer": "operator"},
            headers=op_hdrs,
        )
        assert r3.status_code == 200, r3.text

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            a2 = session.scalar(select(Alert).where(Alert.alert_id == alert_2))
            assert dev is not None and dev.status == DeviceStatus.MAINTENANCE.value
            assert a2 is not None and a2.status == AlertStatus.OPEN.value

        # 3. Close final active workorder wo_2 -> now unlocks maintenance to running & resolves alert_2!
        r2 = client.post(
            f"/api/workorders/{wo_2}/complete",
            json={
                "resolution_notes": "已更换主轴前轴承并完成动平衡复测，全工单闭环恢复运行。",
                "restore_device_running": True,
                "resolve_related_alerts": True,
            },
            headers=op_hdrs,
        )
        assert r2.status_code == 200, r2.text
        rec2 = WorkorderCompleteResponse.model_validate(r2.json())
        assert rec2.device_restored is True
        assert rec2.previous_device_status == DeviceStatus.MAINTENANCE
        assert rec2.current_device_status == DeviceStatus.RUNNING
        assert rec2.resolved_alerts_count >= 1
        assert rec2.workorder.active_alert_count == 0

        with sf() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            a2 = session.scalar(select(Alert).where(Alert.alert_id == alert_2))
            assert dev is not None and dev.status == DeviceStatus.RUNNING.value
            assert a2 is not None and a2.status == AlertStatus.RESOLVED.value


def test_p1_3_partial_telemetry_backfill_never_bypasses_three_frame_recovery_and_hides_internal_marker(
    tmp_path: Path,
) -> None:
    """P1-3: backfilled core values on partial frames never count toward 3-frame recovery and never leak."""
    from datetime import datetime, timedelta, timezone

    from ind_ops_mas.contracts import DeviceCreatedResponse, DeviceMetricListResponse

    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_3_partial_backfill.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            mqtt_enabled=False,
        ),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "http-part-01",
                "name": "部分字段防击穿测试节点",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "temp_threshold": 75.0,
                "vibration_threshold": 6.5,
                "current_threshold": 38.0,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        token = DeviceCreatedResponse.model_validate(create_resp.json()).ingest_token
        sf = app.state.runtime.session_factory
        t0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)

        def _push(body: dict[str, object]) -> dict[str, object]:
            r = client.post(
                "/api/ingest/http/http-part-01",
                json=body,
                headers={"X-Device-Token": token},
            )
            assert r.status_code == 200, r.text
            return r.json()

        # 1. Trigger CRITICAL over_temperature (92.0°C > 75.0°C)
        res_breach = _push(
            {
                "temperature": 92.0,
                "vibration": 2.1,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": t0.isoformat(),
            }
        )
        assert res_breach["is_anomaly"] is True
        temp_alert_id = res_breach["alerts_created"][0]

        def _state() -> tuple[str, str]:
            with sf() as session:
                d = session.scalar(select(Device).where(Device.device_id == "http-part-01"))
                a = session.scalar(select(Alert).where(Alert.alert_id == temp_alert_id))
                assert d is not None and a is not None
                return d.status, a.status

        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 2. Send 1st real normal temperature frame (55.0°C)
        _push(
            {
                "temperature": 55.0,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=5)).isoformat(),
            }
        )
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 3. Send 2 partial frames with ONLY vibration (omitting temperature; internally backfilled to 55.0°C)
        for sec in (10, 15):
            _push(
                {
                    "vibration": 2.05,
                    "timestamp": (t0 + timedelta(seconds=sec)).isoformat(),
                }
            )
            assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # Verify internal `_observed_core` marker NEVER leaks to GET /telemetry or GET /metrics
        tel_resp = client.get("/api/devices/http-part-01/telemetry").json()
        assert all("_observed_core" not in rec["extra"] for rec in tel_resp["records"])
        metrics_resp = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/http-part-01/metrics").json()
        )
        assert all(m.metric_key != "_observed_core" for m in metrics_resp.items)

        # 4. Send 2nd real normal temperature frame -> STILL only 2 genuine temp samples -> stays OPEN!
        _push(
            {
                "temperature": 55.2,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=20)).isoformat(),
            }
        )
        assert _state() == (DeviceStatus.FAULT.value, AlertStatus.OPEN.value)

        # 5. Send 3rd real normal temperature frame -> cumulative 3 genuine normal temp samples -> RESOLVES!
        _push(
            {
                "temperature": 55.1,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=25)).isoformat(),
            }
        )
        assert _state() == (DeviceStatus.RUNNING.value, AlertStatus.RESOLVED.value)


def test_p1_4_and_p2_1_offline_reconnect_and_warning_breach_respect_remaining_critical_alerts(
    tmp_path: Path,
) -> None:
    """P1-4 & P2-1: reconnect & warning breaches must never mask or downgrade unresolved CRITICAL alerts."""
    from datetime import datetime, timedelta, timezone

    from ind_ops_mas.mqtt import MqttTelemetryIngestor, sweep_stale_devices_to_db

    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_4_p2_1_status_recompute.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            mqtt_enabled=False,
            device_offline_timeout_sec=30,
        ),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "ext-reconn-01",
                    "name": "离线重连状态重算测试机",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "temp_threshold": 75.0,
                    "vibration_threshold": 6.5,
                    "current_threshold": 38.0,
                },
            ).status_code
            == 201
        )
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)
        topic = "factory/line-a/ext-reconn-01/telemetry"
        t0 = datetime(2026, 12, 28, 13, 0, 0, tzinfo=timezone.utc)

        # 1. Trigger CRITICAL over_temperature (92.0°C >= 1.15 * 75°C) -> fault
        r_crit = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 92.0,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": t0.isoformat(),
            },
        )
        assert len(r_crit.alerts_created) == 1
        crit_alert_id = r_crit.alerts_created[0]

        # 2. Device goes silent past timeout -> watchdog marks offline + creates comm_loss
        sweep = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=45),
        )
        assert sweep.marked_offline == ("ext-reconn-01",)
        comm_alert_id = sweep.alerts_created[0]

        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            assert d is not None and d.status == DeviceStatus.OFFLINE.value

        # 3. P1-4: Reconnect with 1st normal frame -> comm_loss resolves, but unresolved CRITICAL
        #    over_temperature MUST keep device in FAULT (NOT running)!
        r_reconn = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 2.1,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=60)).isoformat(),
            },
        )
        assert r_reconn.device_status_updated is True
        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            comm = session.scalar(select(Alert).where(Alert.alert_id == comm_alert_id))
            crit = session.scalar(select(Alert).where(Alert.alert_id == crit_alert_id))
            assert d is not None and d.status == DeviceStatus.FAULT.value
            assert comm is not None and comm.status == AlertStatus.RESOLVED.value
            assert crit is not None and crit.status == AlertStatus.OPEN.value

        # 4. P2-1: 2nd normal temperature frame + mild WARNING vibration breach (6.8 mm/s > 6.5 mm/s)
        #    while CRITICAL over_temperature is STILL open -> MUST NOT downgrade fault -> warning!
        r_warn = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 6.8,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=65)).isoformat(),
            },
        )
        assert len(r_warn.alerts_created) == 1
        warn_alert_id = r_warn.alerts_created[0]
        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            w_row = session.scalar(select(Alert).where(Alert.alert_id == warn_alert_id))
            assert w_row is not None and w_row.severity == AlertSeverity.WARNING.value
            assert d is not None and d.status == DeviceStatus.FAULT.value

        # 5. 3rd normal temperature frame (vibration now normal 2.0 mm/s, 1st normal vib frame)
        #    -> CRITICAL over_temperature resolves; only WARNING high_vibration remains -> downgrades to WARNING!
        r_down = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=70)).isoformat(),
            },
        )
        assert r_down.alerts_resolved == [crit_alert_id]
        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            crit = session.scalar(select(Alert).where(Alert.alert_id == crit_alert_id))
            w_row = session.scalar(select(Alert).where(Alert.alert_id == warn_alert_id))
            assert crit is not None and crit.status == AlertStatus.RESOLVED.value
            assert w_row is not None and w_row.status == AlertStatus.OPEN.value
            assert d is not None and d.status == DeviceStatus.WARNING.value

        # 6. Two more normal frames (2nd & 3rd normal vibration) -> high_vibration resolves -> RUNNING!
        ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=75)).isoformat(),
            },
        )
        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            assert d is not None and d.status == DeviceStatus.WARNING.value

        r_final = ingestor.ingest_to_db(
            topic,
            {
                "temperature": 56.0,
                "vibration": 2.0,
                "current": 22.0,
                "rpm": 3100.0,
                "timestamp": (t0 + timedelta(seconds=80)).isoformat(),
            },
        )
        assert r_final.alerts_resolved == [warn_alert_id]
        with sf() as session:
            d = session.scalar(select(Device).where(Device.device_id == "ext-reconn-01"))
            w_row = session.scalar(select(Alert).where(Alert.alert_id == warn_alert_id))
            assert w_row is not None and w_row.status == AlertStatus.RESOLVED.value
            assert d is not None and d.status == DeviceStatus.RUNNING.value




