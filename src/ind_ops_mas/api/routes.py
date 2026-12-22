"""Frozen REST API router implementing all 11 endpoints in ``contracts/api.py``."""

from __future__ import annotations

import json
import time
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Path, Query, Request
from pydantic import TypeAdapter
from sqlalchemy import desc, select

from ind_ops_mas import __version__
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.agents import (
    AgentStepTrace,
    CollaborationRequest,
    CollaborationResponse,
    RunMode,
)
from ind_ops_mas.contracts.api import (
    AgentRunDetailResponse,
    AgentRunListResponse,
    AgentRunSummary,
    AlertItem,
    AlertListResponse,
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalItem,
    ApprovalListResponse,
    DeviceItem,
    DeviceListResponse,
    DeviceTelemetryResponse,
    HealthResponse,
    McpServerListResponse,
    McpServerToggleRequest,
    McpServerToggleResponse,
)
from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    DeviceStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.contracts.mcp_tools import (
    McpServerName,
    PendingApprovalResult,
    SopDocChunk,
    TelemetryPoint,
)
from ind_ops_mas.db.models import (
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
)

router = APIRouter()

_ROUTE_ADAPTER: TypeAdapter[list[AgentStepTrace]] = TypeAdapter(list[AgentStepTrace])
_CITATIONS_ADAPTER: TypeAdapter[list[SopDocChunk]] = TypeAdapter(list[SopDocChunk])
_APPROVALS_ADAPTER: TypeAdapter[list[PendingApprovalResult]] = TypeAdapter(
    list[PendingApprovalResult]
)


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _require_mcp_enabled(runtime: ApiRuntime, server_name: McpServerName) -> None:
    if not runtime.mcp_manager.is_enabled(server_name):
        raise ApiServiceError(
            503,
            "MCP_SERVER_DISABLED",
            f"MCP server '{server_name.value}' is currently disabled via hot-plug toggle.",
            detail={"server_name": server_name.value, "enabled": False},
        )


def _parse_json_object(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return {"raw": parsed}
    except (json.JSONDecodeError, TypeError):
        return {}


# ---------------------------------------------------------------------------
# 1. Monitoring & Alerts (4 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/health", response_model=HealthResponse, tags=["monitoring"])
def get_health(request: Request) -> HealthResponse:
    runtime = _get_runtime(request)
    db_ok = runtime.check_db_ok()
    mcp_enabled_map = runtime.mcp_manager.get_enabled_map()
    healthy = db_ok and runtime.settings.can_execute_llm_or_fallback
    return HealthResponse(
        status="ok" if healthy else "degraded",
        version=__version__,
        offline_fallback=runtime.settings.is_offline_mode,
        db_ok=db_ok,
        mqtt_connected=runtime.mqtt_connected,
        mcp_servers_enabled=mcp_enabled_map,
        timestamp=utc_now(),
    )


@router.get("/api/devices", response_model=DeviceListResponse, tags=["monitoring"])
def list_devices(
    request: Request,
    line_id: Annotated[str | None, Query(pattern=LINE_ID_PATTERN)] = None,
    status: DeviceStatus | None = None,
) -> DeviceListResponse:
    runtime = _get_runtime(request)
    _require_mcp_enabled(runtime, McpServerName.TELEMETRY)

    with runtime.session_factory() as session:
        stmt = select(Device).order_by(Device.device_id)
        if line_id is not None:
            stmt = stmt.where(Device.line_id == line_id)
        if status is not None:
            stmt = stmt.where(Device.status == status.value)
        devices = list(session.scalars(stmt).all())

        items: list[DeviceItem] = []
        for dev in devices:
            latest_score = session.scalar(
                select(TelemetryRecord.health_score)
                .where(TelemetryRecord.device_id == dev.device_id)
                .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
                .limit(1)
            )
            items.append(
                DeviceItem(
                    device_id=dev.device_id,
                    name=dev.name,
                    line_id=dev.line_id,
                    device_type=dev.device_type,
                    status=DeviceStatus(dev.status),
                    temp_threshold=dev.temp_threshold,
                    vibration_threshold=dev.vibration_threshold,
                    current_threshold=dev.current_threshold,
                    latest_health_score=latest_score,
                    updated_at=dev.updated_at,
                )
            )

    return DeviceListResponse(devices=items, total=len(items))


@router.get(
    "/api/devices/{device_id}/telemetry",
    response_model=DeviceTelemetryResponse,
    tags=["monitoring"],
)
def get_device_telemetry(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    only_anomalies: bool = False,
) -> DeviceTelemetryResponse:
    runtime = _get_runtime(request)
    _require_mcp_enabled(runtime, McpServerName.TELEMETRY)

    with runtime.session_factory() as session:
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )

        stmt = select(TelemetryRecord).where(TelemetryRecord.device_id == device_id)
        if only_anomalies:
            stmt = stmt.where(TelemetryRecord.is_anomaly.is_(True))
        stmt = stmt.order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id)).limit(limit)
        rows = list(session.scalars(stmt).all())
        rows.reverse()

        points = [
            TelemetryPoint(
                id=row.id,
                device_id=row.device_id,
                ts=row.ts,
                temperature=row.temperature,
                vibration=row.vibration,
                current=row.current,
                rpm=row.rpm,
                health_score=row.health_score,
                is_anomaly=row.is_anomaly,
            )
            for row in rows
        ]

    return DeviceTelemetryResponse(device_id=device_id, records=points, count=len(points))


@router.get("/api/alerts", response_model=AlertListResponse, tags=["monitoring"])
def list_alerts(
    request: Request,
    device_id: Annotated[str | None, Query(pattern=DEVICE_ID_PATTERN)] = None,
    line_id: Annotated[str | None, Query(pattern=LINE_ID_PATTERN)] = None,
    severity: AlertSeverity | None = None,
    status: AlertStatus | None = None,
) -> AlertListResponse:
    runtime = _get_runtime(request)
    _require_mcp_enabled(runtime, McpServerName.TELEMETRY)

    with runtime.session_factory() as session:
        stmt = select(Alert).order_by(desc(Alert.created_at), desc(Alert.alert_id))
        if device_id is not None:
            stmt = stmt.where(Alert.device_id == device_id)
        if line_id is not None:
            stmt = stmt.where(Alert.line_id == line_id)
        if severity is not None:
            stmt = stmt.where(Alert.severity == severity.value)
        if status is not None:
            stmt = stmt.where(Alert.status == status.value)
        rows = list(session.scalars(stmt).all())

        items = [
            AlertItem(
                alert_id=row.alert_id,
                device_id=row.device_id,
                line_id=row.line_id,
                severity=AlertSeverity(row.severity),
                category=row.category,
                message=row.message,
                status=AlertStatus(row.status),
                created_at=row.created_at,
                resolved_at=row.resolved_at,
            )
            for row in rows
        ]

    return AlertListResponse(alerts=items, total=len(items))


# ---------------------------------------------------------------------------
# 2. Multi-Agent Collaboration (3 endpoints)
# ---------------------------------------------------------------------------


@router.post("/api/agents/collaborate", response_model=CollaborationResponse, tags=["agents"])
async def collaborate_agents(
    request: Request,
    payload: CollaborationRequest,
) -> CollaborationResponse:
    runtime = _get_runtime(request)

    if (
        payload.mode != RunMode.OFFLINE_RULE
        and not runtime.settings.has_llm_api_key
        and (not runtime.settings.offline_fallback or not payload.allow_offline_fallback)
    ):
        raise ApiServiceError(
            503,
            "LLM_UNAVAILABLE",
            "LLM API key is not configured and offline fallback is disabled.",
            detail={
                "settings_offline_fallback": runtime.settings.offline_fallback,
                "allow_offline_fallback": payload.allow_offline_fallback,
            },
        )

    return await runtime.run_collaboration(payload)


@router.get("/api/agents/runs", response_model=AgentRunListResponse, tags=["agents"])
def list_agent_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> AgentRunListResponse:
    runtime = _get_runtime(request)

    with runtime.session_factory() as session:
        rows = list(
            session.scalars(
                select(AgentRun)
                .order_by(desc(AgentRun.created_at), desc(AgentRun.run_id))
                .limit(limit)
            ).all()
        )
        summaries = [
            AgentRunSummary(
                run_id=row.run_id,
                query=row.query,
                mode=RunMode(row.mode),
                step_count=row.step_count,
                max_steps=row.max_steps,
                offline_fallback=row.offline_fallback,
                total_latency_ms=row.total_latency_ms,
                created_at=row.created_at,
            )
            for row in rows
        ]

    return AgentRunListResponse(runs=summaries, total=len(summaries))


@router.get("/api/agents/runs/{run_id}", response_model=AgentRunDetailResponse, tags=["agents"])
def get_agent_run(
    request: Request,
    run_id: Annotated[str, Path(min_length=3, max_length=64)],
) -> AgentRunDetailResponse:
    runtime = _get_runtime(request)

    with runtime.session_factory() as session:
        row = session.scalar(select(AgentRun).where(AgentRun.run_id == run_id))
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Agent run '{run_id}' not found.",
                detail={"run_id": run_id},
            )

        return AgentRunDetailResponse(
            run_id=row.run_id,
            query=row.query,
            mode=RunMode(row.mode),
            step_count=row.step_count,
            max_steps=row.max_steps,
            offline_fallback=row.offline_fallback,
            final_answer=row.final_answer,
            route=_ROUTE_ADAPTER.validate_json(row.route_json),
            citations=_CITATIONS_ADAPTER.validate_json(row.citations_json),
            pending_approvals=_APPROVALS_ADAPTER.validate_json(row.pending_approvals_json),
            total_latency_ms=row.total_latency_ms,
            created_at=row.created_at,
        )


# ---------------------------------------------------------------------------
# 3. Human-in-the-Loop Approval Workflow (2 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/approvals", response_model=ApprovalListResponse, tags=["approvals"])
def list_approvals(
    request: Request,
    status: ApprovalStatus | None = None,
) -> ApprovalListResponse:
    runtime = _get_runtime(request)

    with runtime.session_factory() as session:
        stmt = select(ApprovalRequest).order_by(
            desc(ApprovalRequest.created_at), desc(ApprovalRequest.approval_id)
        )
        if status is not None:
            stmt = stmt.where(ApprovalRequest.status == status.value)
        rows = list(session.scalars(stmt).all())

        items = [
            ApprovalItem(
                approval_id=row.approval_id,
                run_id=row.run_id,
                action_type=ApprovalActionType(row.action_type),
                target_id=row.target_id,
                caller_agent=row.caller_agent,
                tool_name=row.tool_name,
                payload=_parse_json_object(row.payload_json),
                summary=row.summary,
                status=ApprovalStatus(row.status),
                reviewer=row.reviewer,
                review_comment=row.review_comment,
                created_at=row.created_at,
                decided_at=row.decided_at,
            )
            for row in rows
        ]

    return ApprovalListResponse(approvals=items, total=len(items))


@router.post(
    "/api/approvals/{approval_id}/decision",
    response_model=ApprovalDecisionResponse,
    tags=["approvals"],
)
def decide_approval(
    request: Request,
    approval_id: Annotated[str, Path(min_length=3, max_length=64)],
    decision_req: ApprovalDecisionRequest,
) -> ApprovalDecisionResponse:
    runtime = _get_runtime(request)
    t0 = time.perf_counter()

    with runtime.session_factory() as session:
        approval = session.scalar(
            select(ApprovalRequest).where(ApprovalRequest.approval_id == approval_id)
        )
        if approval is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Approval request '{approval_id}' not found.",
                detail={"approval_id": approval_id},
            )

        if approval.status != ApprovalStatus.PENDING.value:
            raise ApiServiceError(
                409,
                "APPROVAL_ALREADY_DECIDED",
                (
                    f"Approval {approval_id} has already been {approval.status} "
                    "and cannot be decided again."
                ),
                detail={"approval_id": approval_id, "current_status": approval.status},
            )

        now = utc_now()
        action_type = ApprovalActionType(approval.action_type)
        payload = _parse_json_object(approval.payload_json)
        executed_effect: str

        if action_type == ApprovalActionType.DRAFT_WORKORDER:
            wo = session.scalar(
                select(Workorder).where(Workorder.workorder_id == approval.target_id)
            )
            if decision_req.decision == "approved":
                if wo is not None:
                    wo.status = WorkorderStatus.APPROVED.value
                    wo.updated_at = now
                elif isinstance(payload.get("device_id"), str):
                    dev = session.scalar(
                        select(Device).where(Device.device_id == payload["device_id"])
                    )
                    if dev is not None:
                        session.add(
                            Workorder(
                                workorder_id=approval.target_id,
                                device_id=dev.device_id,
                                alert_id=payload.get("alert_id"),
                                title=str(payload.get("title") or approval.summary[:200]),
                                description=str(payload.get("description") or approval.summary),
                                priority=str(
                                    payload.get("priority") or WorkorderPriority.MEDIUM.value
                                ),
                                status=WorkorderStatus.APPROVED.value,
                                created_by_agent=approval.caller_agent,
                                created_at=now,
                                updated_at=now,
                            )
                        )
                executed_effect = (
                    f"Workorder {approval.target_id} status transitioned to approved."
                )
            else:
                if wo is not None:
                    wo.status = WorkorderStatus.REJECTED.value
                    wo.updated_at = now
                executed_effect = (
                    f"Workorder {approval.target_id} status transitioned to rejected."
                )

        elif action_type == ApprovalActionType.REQUEST_STATUS_CHANGE:
            wo = session.scalar(
                select(Workorder).where(Workorder.workorder_id == approval.target_id)
            )
            if decision_req.decision == "approved":
                raw_target_status = payload.get("target_status")
                try:
                    target_status = WorkorderStatus(str(raw_target_status))
                except ValueError as exc:
                    raise ApiServiceError(
                        400,
                        "VALIDATION_ERROR",
                        f"Invalid target_status '{raw_target_status}' in approval payload.",
                        detail={"approval_id": approval_id, "target_status": raw_target_status},
                    ) from exc
                if wo is not None:
                    wo.status = target_status.value
                    wo.updated_at = now
                executed_effect = (
                    f"Workorder {approval.target_id} status transitioned to {target_status.value}."
                )
            else:
                executed_effect = (
                    f"Status change request for workorder {approval.target_id} was rejected."
                )

        else:  # ApprovalActionType.REQUEST_SHUTDOWN_ADVICE
            device = session.scalar(select(Device).where(Device.device_id == approval.target_id))
            if decision_req.decision == "approved":
                if device is not None:
                    device.status = DeviceStatus.MAINTENANCE.value
                    device.updated_at = now
                executed_effect = (
                    f"Shutdown advice approved for device {approval.target_id}; "
                    "device status transitioned to maintenance."
                )
            else:
                executed_effect = (
                    f"Shutdown advice for device {approval.target_id} was rejected; "
                    "device status unchanged."
                )

        approval.status = decision_req.decision
        approval.reviewer = decision_req.reviewer
        approval.review_comment = decision_req.comment
        approval.decided_at = now

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        session.add(
            AuditLog(
                trace_id=f"trace-appr-{uuid4().hex[:12]}",
                server_name="approval-api",
                caller_agent=decision_req.reviewer,
                tool_name=f"approval_{decision_req.decision}",
                arguments_json=json.dumps(
                    {
                        "approval_id": approval_id,
                        "action_type": action_type.value,
                        "target_id": approval.target_id,
                        "decision": decision_req.decision,
                        "comment": decision_req.comment,
                        "executed_effect": executed_effect,
                    },
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=latency_ms,
                created_at=now,
            )
        )
        session.commit()

        return ApprovalDecisionResponse(
            approval_id=approval.approval_id,
            status=decision_req.decision,
            action_type=action_type,
            target_id=approval.target_id,
            reviewer=decision_req.reviewer,
            review_comment=decision_req.comment,
            decided_at=now,
            executed_effect=executed_effect,
        )


# ---------------------------------------------------------------------------
# 4. MCP Server Hot-Plug Status (2 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/mcp/servers", response_model=McpServerListResponse, tags=["mcp"])
def list_mcp_servers(request: Request) -> McpServerListResponse:
    runtime = _get_runtime(request)
    servers = runtime.mcp_manager.list_servers()
    return McpServerListResponse(servers=servers, total=len(servers))


@router.post(
    "/api/mcp/servers/{server_name}/toggle",
    response_model=McpServerToggleResponse,
    tags=["mcp"],
)
def toggle_mcp_server(
    request: Request,
    server_name: str,
    toggle_req: McpServerToggleRequest,
) -> McpServerToggleResponse:
    runtime = _get_runtime(request)
    t0 = time.perf_counter()

    try:
        resolved_server = McpServerName(server_name)
    except ValueError as exc:
        raise ApiServiceError(
            404,
            "RESOURCE_NOT_FOUND",
            f"MCP server '{server_name}' not found.",
            detail={
                "server_name": server_name,
                "valid_servers": [s.value for s in McpServerName],
            },
        ) from exc

    new_state = runtime.mcp_manager.set_enabled(resolved_server, toggle_req.enabled)
    tools = runtime.mcp_manager.get_tools(resolved_server)
    now = utc_now()

    with runtime.session_factory() as session:
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=resolved_server.value,
                caller_agent="operator",
                tool_name="toggle_mcp_server",
                arguments_json=json.dumps(
                    {"server_name": resolved_server.value, "enabled": new_state},
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()

    return McpServerToggleResponse(
        server_name=resolved_server,
        enabled=new_state,
        tools=tools,
        updated_at=now,
    )


__all__ = ["router"]
