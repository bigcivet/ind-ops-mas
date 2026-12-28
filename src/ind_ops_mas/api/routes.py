"""Frozen REST API router implementing all 11 endpoints in ``contracts/api.py``."""

from __future__ import annotations

import json
import time
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Path, Query, Request
from pydantic import TypeAdapter
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from ind_ops_mas import __version__
from ind_ops_mas.api.auth import resolve_auth_context
from ind_ops_mas.api.extended_routes import device_to_item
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
    CustomMcpServer,
    Device,
    DeviceMetric,
    TelemetryRecord,
    Workorder,
)
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.mcp_servers.external_mcp import (
    invoke_external_mcp_tool,
    parse_discovered_tools_json,
)
from ind_ops_mas.mcp_servers.gateway import custom_mcp_row_to_status_item
from ind_ops_mas.security import UserRole, decrypt_secret, redact_secret, resolve_master_key
from ind_ops_mas.thing_model import parse_extra_json

router = APIRouter()

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_ADMIN_OR_OPERATOR: tuple[UserRole, ...] = (UserRole.ADMIN, UserRole.OPERATOR)

_ROUTE_ADAPTER: TypeAdapter[list[AgentStepTrace]] = TypeAdapter(list[AgentStepTrace])
_CITATIONS_ADAPTER: TypeAdapter[list[SopDocChunk]] = TypeAdapter(list[SopDocChunk])
_APPROVALS_ADAPTER: TypeAdapter[list[PendingApprovalResult]] = TypeAdapter(
    list[PendingApprovalResult]
)
_TERMINAL_WORKORDER_STATUSES: frozenset[WorkorderStatus] = frozenset(
    {WorkorderStatus.RESOLVED, WorkorderStatus.REJECTED}
)
_RESTORABLE_DEVICE_STATUSES: frozenset[DeviceStatus] = frozenset(
    {DeviceStatus.MAINTENANCE, DeviceStatus.FAULT, DeviceStatus.WARNING}
)
_ACTIVE_ALERT_STATUSES: tuple[str, ...] = (
    AlertStatus.OPEN.value,
    AlertStatus.ACKNOWLEDGED.value,
)
_ACTIVE_WORKORDER_EXEC_STATUSES: tuple[str, ...] = (
    WorkorderStatus.APPROVED.value,
    WorkorderStatus.IN_PROGRESS.value,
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


def _parse_strict_payload_json(raw: str, approval_id: str) -> dict[str, Any]:
    """Strictly parse approval payload_json as a JSON object; reject corrupted payloads."""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ApiServiceError(
            400,
            "VALIDATION_ERROR",
            f"Approval '{approval_id}' contains malformed JSON payload.",
            detail={"approval_id": approval_id},
        ) from exc
    if not isinstance(parsed, dict):
        raise ApiServiceError(
            400,
            "VALIDATION_ERROR",
            f"Approval '{approval_id}' payload must be a JSON object.",
            detail={"approval_id": approval_id},
        )
    return parsed


def _begin_sqlite_immediate_if_needed(session: Session) -> None:
    """Serialize SQLite write transactions early to prevent TOCTOU races and busy deadlocks."""
    begin_sqlite_immediate_if_needed(session)


# ---------------------------------------------------------------------------
# 1. Monitoring & Alerts (4 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/health", response_model=HealthResponse, tags=["monitoring"])
def get_health(request: Request) -> HealthResponse:
    runtime = _get_runtime(request)
    db_ok = runtime.check_db_ok()
    mcp_enabled_map = dict(runtime.mcp_manager.get_enabled_map())
    if db_ok:
        with runtime.session_factory() as session:
            for ext_row in session.scalars(
                select(CustomMcpServer).order_by(
                    CustomMcpServer.created_at.asc(),
                    CustomMcpServer.server_name.asc(),
                )
            ).all():
                mcp_enabled_map.setdefault(ext_row.server_name, bool(ext_row.enabled))
    eff_llm = runtime.llm_config_service.resolve_effective()
    healthy = db_ok and eff_llm.can_execute_llm_or_fallback
    mqtt_live = (
        bool(runtime.mqtt_subscriber.is_connected)
        if runtime.mqtt_subscriber is not None
        else bool(runtime.mqtt_connected)
    )
    return HealthResponse(
        status="ok" if healthy else "degraded",
        version=__version__,
        offline_fallback=eff_llm.is_offline_mode,
        db_ok=db_ok,
        mqtt_connected=mqtt_live,
        mcp_servers_enabled=mcp_enabled_map,
        llm_provider=eff_llm.provider,
        llm_model=eff_llm.model,
        llm_source=eff_llm.source,
        timestamp=utc_now(),
    )


@router.get("/api/devices", response_model=DeviceListResponse, tags=["monitoring"])
def list_devices(
    request: Request,
    line_id: Annotated[str | None, Query(pattern=LINE_ID_PATTERN)] = None,
    status: DeviceStatus | None = None,
) -> DeviceListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)
    _require_mcp_enabled(runtime, McpServerName.TELEMETRY)

    with runtime.session_factory() as session:
        stmt = select(Device).order_by(Device.device_id)
        if line_id is not None:
            stmt = stmt.where(Device.line_id == line_id)
        if status is not None:
            stmt = stmt.where(Device.status == status.value)
        devices = list(session.scalars(stmt).all())

        latest_scores: dict[str, float] = {}
        metrics_by_device: dict[str, list[DeviceMetric]] = {}
        if devices:
            device_ids = [dev.device_id for dev in devices]
            ranked = (
                select(
                    TelemetryRecord.device_id.label("device_id"),
                    TelemetryRecord.health_score.label("health_score"),
                    func.row_number()
                    .over(
                        partition_by=TelemetryRecord.device_id,
                        order_by=(desc(TelemetryRecord.ts), desc(TelemetryRecord.id)),
                    )
                    .label("rn"),
                )
                .where(TelemetryRecord.device_id.in_(device_ids))
                .subquery()
            )
            score_rows = session.execute(
                select(ranked.c.device_id, ranked.c.health_score).where(ranked.c.rn == 1)
            ).all()
            latest_scores = {row.device_id: float(row.health_score) for row in score_rows}

            all_metric_rows = list(
                session.scalars(
                    select(DeviceMetric).where(DeviceMetric.device_id.in_(device_ids))
                ).all()
            )
            for m_row in all_metric_rows:
                metrics_by_device.setdefault(m_row.device_id, []).append(m_row)

        items = [
            device_to_item(
                dev,
                runtime=runtime,
                latest_health_score=latest_scores.get(dev.device_id),
                metric_rows=metrics_by_device.get(dev.device_id, ()),
            )
            for dev in devices
        ]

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
    resolve_auth_context(request)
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
                extra=parse_extra_json(row.extra_json),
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
    resolve_auth_context(request)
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
    resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)

    if not payload.query.strip():
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "Query must not be blank or whitespace-only.",
            detail={"field": "query"},
        )

    eff_llm = runtime.llm_config_service.resolve_effective()
    if (
        payload.mode != RunMode.OFFLINE_RULE
        and not eff_llm.is_online_ready
        and (not eff_llm.offline_fallback or not payload.allow_offline_fallback)
    ):
        raise ApiServiceError(
            503,
            "LLM_UNAVAILABLE",
            "LLM API key is not configured and offline fallback is disabled.",
            detail={
                "settings_offline_fallback": eff_llm.offline_fallback,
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
    resolve_auth_context(request)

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
    resolve_auth_context(request)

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
    archived: bool = False,
) -> ApprovalListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    with runtime.session_factory() as session:
        stmt = select(ApprovalRequest).order_by(
            desc(ApprovalRequest.created_at), desc(ApprovalRequest.approval_id)
        )
        if status is not None:
            stmt = stmt.where(ApprovalRequest.status == status.value)
        archive_filter = (
            ApprovalRequest.archived_at.is_not(None)
            if archived
            else ApprovalRequest.archived_at.is_(None)
        )
        stmt = stmt.where(archive_filter)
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
                archived_at=row.archived_at,
            )
            for row in rows
        ]

    return ApprovalListResponse(approvals=items, total=len(items))


@router.post(
    "/api/approvals/{approval_id}/archive", response_model=ApprovalItem, tags=["approvals"]
)
def archive_approval(
    request: Request, approval_id: Annotated[str, Path(min_length=3, max_length=64)]
) -> ApprovalItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    if auth_ctx.user is None:
        raise ApiServiceError(401, "UNAUTHORIZED", "Administrator authentication is required.")
    username = auth_ctx.user.username if auth_ctx.user else "admin"
    return _set_approval_archived(runtime, approval_id, username, archived=True)


@router.post(
    "/api/approvals/{approval_id}/restore", response_model=ApprovalItem, tags=["approvals"]
)
def restore_approval(
    request: Request, approval_id: Annotated[str, Path(min_length=3, max_length=64)]
) -> ApprovalItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    if auth_ctx.user is None:
        raise ApiServiceError(401, "UNAUTHORIZED", "Administrator authentication is required.")
    username = auth_ctx.user.username if auth_ctx.user else "admin"
    return _set_approval_archived(runtime, approval_id, username, archived=False)


@router.delete("/api/approvals/{approval_id}", tags=["approvals"])
def delete_approval(
    request: Request, approval_id: Annotated[str, Path(min_length=3, max_length=64)]
) -> dict[str, str]:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    if auth_ctx.user is None:
        raise ApiServiceError(401, "UNAUTHORIZED", "Administrator authentication is required.")
    with runtime.session_factory() as session:
        row = session.scalar(select(ApprovalRequest).where(ApprovalRequest.approval_id == approval_id))
        if row is None:
            raise ApiServiceError(404, "RESOURCE_NOT_FOUND", f"Approval request '{approval_id}' not found.")
        if row.archived_at is None or row.status == ApprovalStatus.PENDING.value:
            raise ApiServiceError(
                409,
                "APPROVAL_DELETE_NOT_ALLOWED",
                "Only archived, decided approvals can be deleted; pending requests must stay linked to their workflow.",
            )
        session.add(AuditLog(
            trace_id=f"trace-appr-{uuid4().hex[:12]}", server_name="approval-api",
            caller_agent=auth_ctx.user.username, tool_name="approval_delete",
            arguments_json=json.dumps({"approval_id": approval_id, "target_id": row.target_id}, ensure_ascii=False),
            ok=True, error_message=None, latency_ms=0.0, created_at=utc_now(),
        ))
        session.delete(row)
        session.commit()
    return {"approval_id": approval_id, "status": "deleted"}


def _set_approval_archived(
    runtime: ApiRuntime, approval_id: str, username: str, *, archived: bool
) -> ApprovalItem:
    with runtime.session_factory() as session:
        row = session.scalar(select(ApprovalRequest).where(ApprovalRequest.approval_id == approval_id))
        if row is None:
            raise ApiServiceError(404, "RESOURCE_NOT_FOUND", f"Approval request '{approval_id}' not found.")
        if archived and row.status == ApprovalStatus.PENDING.value:
            raise ApiServiceError(409, "APPROVAL_PENDING_CANNOT_ARCHIVE", "Pending approvals cannot be archived.")
        if (row.archived_at is not None) == archived:
            return ApprovalItem(
                approval_id=row.approval_id, run_id=row.run_id, action_type=ApprovalActionType(row.action_type),
                target_id=row.target_id, caller_agent=row.caller_agent, tool_name=row.tool_name,
                payload=_parse_json_object(row.payload_json), summary=row.summary, status=ApprovalStatus(row.status),
                reviewer=row.reviewer, review_comment=row.review_comment, created_at=row.created_at,
                decided_at=row.decided_at, archived_at=row.archived_at,
            )
        row.archived_at = utc_now() if archived else None
        now = utc_now()
        session.add(AuditLog(
            trace_id=f"trace-appr-{uuid4().hex[:12]}", server_name="approval-api", caller_agent=username,
            tool_name="approval_archive" if archived else "approval_restore",
            arguments_json=json.dumps({"approval_id": approval_id, "archived": archived}, ensure_ascii=False),
            ok=True, error_message=None, latency_ms=0.0, created_at=now,
        ))
        session.commit()
        session.refresh(row)
        return ApprovalItem(
            approval_id=row.approval_id, run_id=row.run_id, action_type=ApprovalActionType(row.action_type),
            target_id=row.target_id, caller_agent=row.caller_agent, tool_name=row.tool_name,
            payload=_parse_json_object(row.payload_json), summary=row.summary, status=ApprovalStatus(row.status),
            reviewer=row.reviewer, review_comment=row.review_comment, created_at=row.created_at,
            decided_at=row.decided_at, archived_at=row.archived_at,
        )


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
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    effective_reviewer = (
        auth_ctx.user.username if auth_ctx.user is not None else decision_req.reviewer
    )
    t0 = time.perf_counter()
    restored_device_id: str | None = None
    audit_extra: dict[str, Any] = {}

    with runtime.session_factory() as session:
        try:
            _begin_sqlite_immediate_if_needed(session)
            now = utc_now()

            # Atomic conditional UPDATE prevents concurrent TOCTOU double-approval races.
            claim_result = session.execute(
                update(ApprovalRequest)
                .where(
                    ApprovalRequest.approval_id == approval_id,
                    ApprovalRequest.status == ApprovalStatus.PENDING.value,
                    ApprovalRequest.archived_at.is_(None),
                )
                .values(
                    status=decision_req.decision,
                    reviewer=effective_reviewer,
                    review_comment=decision_req.comment,
                    decided_at=now,
                )
            )

            if claim_result.rowcount == 0:
                existing = session.scalar(
                    select(ApprovalRequest).where(ApprovalRequest.approval_id == approval_id)
                )
                session.rollback()
                if existing is None:
                    raise ApiServiceError(
                        404,
                        "RESOURCE_NOT_FOUND",
                        f"Approval request '{approval_id}' not found.",
                        detail={"approval_id": approval_id},
                    )
                if existing.archived_at is not None:
                    raise ApiServiceError(409, "APPROVAL_ARCHIVED", "Archived approvals cannot be decided; restore it first.")
                raise ApiServiceError(
                    409,
                    "APPROVAL_ALREADY_DECIDED",
                    (
                        f"Approval {approval_id} has already been {existing.status} "
                        "and cannot be decided again."
                    ),
                    detail={"approval_id": approval_id, "current_status": existing.status},
                )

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

            action_type = ApprovalActionType(approval.action_type)
            executed_effect: str

            if action_type == ApprovalActionType.DRAFT_WORKORDER:
                wo = session.scalar(
                    select(Workorder).where(Workorder.workorder_id == approval.target_id)
                )
                if decision_req.decision == "approved":
                    if wo is not None:
                        current_status = WorkorderStatus(wo.status)
                        if current_status in _TERMINAL_WORKORDER_STATUSES:
                            raise ApiServiceError(
                                409,
                                "INVALID_STATE_TRANSITION",
                                (
                                    f"Workorder '{wo.workorder_id}' is in terminal status "
                                    f"'{current_status.value}' and cannot transition to approved."
                                ),
                                detail={
                                    "workorder_id": wo.workorder_id,
                                    "current_status": current_status.value,
                                    "target_status": WorkorderStatus.APPROVED.value,
                                },
                            )
                        wo.status = WorkorderStatus.APPROVED.value
                        wo.updated_at = now
                    else:
                        payload = _parse_strict_payload_json(approval.payload_json, approval_id)
                        raw_device_id = payload.get("device_id")
                        if not isinstance(raw_device_id, str) or not raw_device_id.strip():
                            raise ApiServiceError(
                                400,
                                "VALIDATION_ERROR",
                                "Draft workorder payload must specify a non-empty device_id.",
                                detail={"approval_id": approval_id, "field": "device_id"},
                            )
                        device_id = raw_device_id.strip()
                        dev = session.scalar(select(Device).where(Device.device_id == device_id))
                        if dev is None:
                            raise ApiServiceError(
                                404,
                                "RESOURCE_NOT_FOUND",
                                f"Target device '{device_id}' for draft workorder not found.",
                                detail={"approval_id": approval_id, "device_id": device_id},
                            )

                        raw_priority = payload.get("priority", WorkorderPriority.MEDIUM.value)
                        if not isinstance(raw_priority, str):
                            raise ApiServiceError(
                                400,
                                "VALIDATION_ERROR",
                                f"Invalid workorder priority '{raw_priority}' in approval payload.",
                                detail={"approval_id": approval_id, "priority": raw_priority},
                            )
                        try:
                            priority = WorkorderPriority(raw_priority)
                        except ValueError as exc:
                            raise ApiServiceError(
                                400,
                                "VALIDATION_ERROR",
                                f"Invalid workorder priority '{raw_priority}' in approval payload.",
                                detail={"approval_id": approval_id, "priority": raw_priority},
                            ) from exc

                        raw_alert_id = payload.get("alert_id")
                        alert_id: str | None = None
                        if raw_alert_id is not None:
                            if not isinstance(raw_alert_id, str) or not raw_alert_id.strip():
                                raise ApiServiceError(
                                    400,
                                    "VALIDATION_ERROR",
                                    "Draft workorder payload alert_id must be a non-empty string.",
                                    detail={"approval_id": approval_id, "field": "alert_id"},
                                )
                            candidate_alert_id = raw_alert_id.strip()
                            alert_row = session.scalar(
                                select(Alert).where(Alert.alert_id == candidate_alert_id)
                            )
                            if alert_row is None:
                                raise ApiServiceError(
                                    404,
                                    "RESOURCE_NOT_FOUND",
                                    f"Referenced alert '{candidate_alert_id}' not found.",
                                    detail={
                                        "approval_id": approval_id,
                                        "alert_id": candidate_alert_id,
                                    },
                                )
                            if alert_row.device_id != dev.device_id:
                                raise ApiServiceError(
                                    400,
                                    "VALIDATION_ERROR",
                                    (
                                        f"Referenced alert '{candidate_alert_id}' belongs to device "
                                        f"'{alert_row.device_id}', not target device '{dev.device_id}'."
                                    ),
                                    detail={
                                        "approval_id": approval_id,
                                        "alert_id": candidate_alert_id,
                                        "alert_device_id": alert_row.device_id,
                                        "device_id": dev.device_id,
                                    },
                                )
                            alert_id = alert_row.alert_id

                        raw_title = payload.get("title")
                        raw_description = payload.get("description")
                        if not isinstance(raw_title, str) or not raw_title.strip():
                            raise ApiServiceError(
                                400,
                                "VALIDATION_ERROR",
                                "Draft workorder payload must specify a non-empty title.",
                                detail={"approval_id": approval_id, "field": "title"},
                            )
                        if not isinstance(raw_description, str) or not raw_description.strip():
                            raise ApiServiceError(
                                400,
                                "VALIDATION_ERROR",
                                "Draft workorder payload must specify a non-empty description.",
                                detail={"approval_id": approval_id, "field": "description"},
                            )

                        session.add(
                            Workorder(
                                workorder_id=approval.target_id,
                                device_id=dev.device_id,
                                alert_id=alert_id,
                                title=raw_title.strip()[:200],
                                description=raw_description.strip(),
                                priority=priority.value,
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
                        current_status = WorkorderStatus(wo.status)
                        if current_status in _TERMINAL_WORKORDER_STATUSES:
                            raise ApiServiceError(
                                409,
                                "INVALID_STATE_TRANSITION",
                                (
                                    f"Workorder '{wo.workorder_id}' is in terminal status "
                                    f"'{current_status.value}' and cannot transition to rejected."
                                ),
                                detail={
                                    "workorder_id": wo.workorder_id,
                                    "current_status": current_status.value,
                                    "target_status": WorkorderStatus.REJECTED.value,
                                },
                            )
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
                    if wo is None:
                        raise ApiServiceError(
                            404,
                            "RESOURCE_NOT_FOUND",
                            f"Target workorder '{approval.target_id}' not found.",
                            detail={
                                "approval_id": approval_id,
                                "workorder_id": approval.target_id,
                            },
                        )
                    payload = _parse_strict_payload_json(approval.payload_json, approval_id)
                    raw_target_status = payload.get("target_status")
                    if not isinstance(raw_target_status, str):
                        raise ApiServiceError(
                            400,
                            "VALIDATION_ERROR",
                            f"Invalid target_status '{raw_target_status}' in approval payload.",
                            detail={
                                "approval_id": approval_id,
                                "target_status": raw_target_status,
                            },
                        )
                    try:
                        target_status = WorkorderStatus(raw_target_status)
                    except ValueError as exc:
                        raise ApiServiceError(
                            400,
                            "VALIDATION_ERROR",
                            f"Invalid target_status '{raw_target_status}' in approval payload.",
                            detail={
                                "approval_id": approval_id,
                                "target_status": raw_target_status,
                            },
                        ) from exc

                    current_status = WorkorderStatus(wo.status)
                    if current_status in _TERMINAL_WORKORDER_STATUSES:
                        raise ApiServiceError(
                            409,
                            "INVALID_STATE_TRANSITION",
                            (
                                f"Cannot transition workorder '{wo.workorder_id}' from terminal "
                                f"status '{current_status.value}' to '{target_status.value}'."
                            ),
                            detail={
                                "workorder_id": wo.workorder_id,
                                "current_status": current_status.value,
                                "target_status": target_status.value,
                            },
                        )
                    if target_status == WorkorderStatus.PENDING_APPROVAL:
                        raise ApiServiceError(
                            409,
                            "INVALID_STATE_TRANSITION",
                            (
                                f"Cannot transition workorder '{wo.workorder_id}' from "
                                f"'{current_status.value}' back to '{target_status.value}'."
                            ),
                            detail={
                                "workorder_id": wo.workorder_id,
                                "current_status": current_status.value,
                                "target_status": target_status.value,
                            },
                        )

                    wo.status = target_status.value
                    wo.updated_at = now
                    if target_status == WorkorderStatus.RESOLVED:
                        wo.completed_by = effective_reviewer
                        wo.completed_at = now
                        if not (wo.resolution_notes or "").strip():
                            fallback_note = (
                                (decision_req.comment or "").strip()
                                or str(payload.get("reason") or "").strip()
                            )
                            if fallback_note:
                                wo.resolution_notes = fallback_note[:4000]

                        other_active_wo_count = int(
                            session.scalar(
                                select(func.count(Workorder.workorder_id)).where(
                                    Workorder.device_id == wo.device_id,
                                    Workorder.workorder_id != wo.workorder_id,
                                    Workorder.status.in_(_ACTIVE_WORKORDER_EXEC_STATUSES),
                                )
                            )
                            or 0
                        )
                        has_other_active_workorders = other_active_wo_count > 0

                        dev = session.scalar(
                            select(Device).where(Device.device_id == wo.device_id)
                        )
                        device_restored = False
                        prev_dev_status: str | None = None
                        curr_dev_status: str | None = None
                        if dev is not None:
                            prev_status_enum = DeviceStatus(dev.status)
                            prev_dev_status = prev_status_enum.value
                            if (
                                not has_other_active_workorders
                                and prev_status_enum in _RESTORABLE_DEVICE_STATUSES
                            ):
                                dev.status = DeviceStatus.RUNNING.value
                                dev.updated_at = now
                                device_restored = True
                                restored_device_id = dev.device_id
                            curr_dev_status = dev.status

                        # Never close `comm_loss` via workorder closure (P1-1), and when sibling
                        # active workorders exist only close `wo.alert_id` (P1-2).
                        alert_stmt = select(Alert.alert_id).where(
                            Alert.device_id == wo.device_id,
                            Alert.status.in_(_ACTIVE_ALERT_STATUSES),
                            Alert.category != "comm_loss",
                        )
                        if has_other_active_workorders:
                            if wo.alert_id:
                                alert_stmt = alert_stmt.where(Alert.alert_id == wo.alert_id)
                            else:
                                alert_stmt = None
                        resolved_alert_ids = (
                            list(session.scalars(alert_stmt).all())
                            if alert_stmt is not None
                            else []
                        )
                        resolved_alerts_count = 0
                        if resolved_alert_ids:
                            alert_upd = session.execute(
                                update(Alert)
                                .where(
                                    Alert.device_id == wo.device_id,
                                    Alert.alert_id.in_(resolved_alert_ids),
                                    Alert.status.in_(_ACTIVE_ALERT_STATUSES),
                                    Alert.category != "comm_loss",
                                )
                                .values(
                                    status=AlertStatus.RESOLVED.value,
                                    resolved_at=now,
                                )
                            )
                            resolved_alerts_count = int(alert_upd.rowcount or 0)

                        audit_extra = {
                            "device_id": wo.device_id,
                            "other_active_workorders_count": other_active_wo_count,
                            "device_restored": device_restored,
                            "previous_device_status": prev_dev_status,
                            "current_device_status": curr_dev_status,
                            "resolved_alerts_count": resolved_alerts_count,
                            "resolved_alert_ids": resolved_alert_ids,
                        }
                        effect_parts = [
                            f"Workorder {approval.target_id} status transitioned to resolved."
                        ]
                        if device_restored:
                            effect_parts.append(
                                f"Device {wo.device_id} restored from {prev_dev_status} to running."
                            )
                        if resolved_alerts_count > 0:
                            effect_parts.append(
                                f"Resolved {resolved_alerts_count} active alert(s) on {wo.device_id}."
                            )
                        executed_effect = " ".join(effect_parts)
                    else:
                        executed_effect = (
                            f"Workorder {approval.target_id} status transitioned to "
                            f"{target_status.value}."
                        )
                else:
                    executed_effect = (
                        f"Status change request for workorder {approval.target_id} was rejected."
                    )

            elif action_type == ApprovalActionType.EXTERNAL_MCP_WRITE:
                ext_dispatch: dict[str, Any] | None = None
                if decision_req.decision == "approved":
                    payload = _parse_strict_payload_json(approval.payload_json, approval_id)
                    ext_server_name = str(payload.get("server_name") or "").strip()
                    ext_tool_name = str(payload.get("tool_name") or approval.tool_name).strip()
                    ext_args = payload.get("arguments")
                    if not ext_server_name or not ext_tool_name:
                        raise ApiServiceError(
                            400,
                            "VALIDATION_ERROR",
                            "External MCP write approval payload missing server_name or tool_name.",
                            detail={"approval_id": approval_id},
                        )
                    ext_row = session.scalar(
                        select(CustomMcpServer).where(
                            CustomMcpServer.server_name == ext_server_name
                        )
                    )
                    if ext_row is None:
                        raise ApiServiceError(
                            404,
                            "RESOURCE_NOT_FOUND",
                            f"External MCP server '{ext_server_name}' not found.",
                            detail={"approval_id": approval_id, "server_name": ext_server_name},
                        )
                    if not ext_row.enabled:
                        raise ApiServiceError(
                            503,
                            "MCP_SERVER_DISABLED",
                            f"External MCP server '{ext_server_name}' is currently disabled.",
                            detail={"server_name": ext_server_name, "enabled": False},
                        )
                    ext_dispatch = {
                        "server_name": ext_row.server_name,
                        "endpoint_url": ext_row.endpoint_url,
                        "auth_header_name": ext_row.auth_header_name,
                        "auth_token_encrypted": ext_row.auth_token_encrypted,
                        "tool_name": ext_tool_name,
                        "arguments": ext_args if isinstance(ext_args, dict) else {},
                    }
                    # Commit approval claim before performing outbound network call.
                    session.commit()

                    raw_token: str | None = None
                    try:
                        master_key = resolve_master_key(
                            secret_key=runtime.settings.secret_key,
                            key_file=runtime.settings.local_key_path,
                        )
                        raw_token = (
                            decrypt_secret(
                                ext_dispatch["auth_token_encrypted"],
                                master_key=master_key,
                            )
                            if ext_dispatch["auth_token_encrypted"]
                            else None
                        )
                        invoke_external_mcp_tool(
                            endpoint_url=ext_dispatch["endpoint_url"],
                            tool_name=ext_dispatch["tool_name"],
                            arguments=ext_dispatch["arguments"],
                            auth_header_name=ext_dispatch["auth_header_name"],
                            auth_token=raw_token,
                        )
                        executed_effect = (
                            f"Approved and executed external MCP write tool "
                            f"{ext_server_name}.{ext_tool_name}."
                        )
                        ext_ok = True
                        ext_err: str | None = None
                    except Exception as exc:  # noqa: BLE001
                        ext_ok = False
                        ext_err = redact_secret(str(exc) or exc.__class__.__name__, raw_token)
                        executed_effect = (
                            f"Approved external MCP write {ext_server_name}.{ext_tool_name}, "
                            f"but remote execution failed: {ext_err}"
                        )

                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    session.add(
                        AuditLog(
                            trace_id=f"trace-appr-{uuid4().hex[:12]}",
                            server_name="approval-api",
                            caller_agent=effective_reviewer,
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
                            ok=ext_ok,
                            error_message=ext_err,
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
                        reviewer=effective_reviewer,
                        review_comment=decision_req.comment,
                        decided_at=now,
                        executed_effect=executed_effect,
                    )
                executed_effect = (
                    f"External MCP write request {approval.target_id} was rejected; "
                    "remote tool was not executed."
                )

            else:  # ApprovalActionType.REQUEST_SHUTDOWN_ADVICE
                device = session.scalar(
                    select(Device).where(Device.device_id == approval.target_id)
                )
                if decision_req.decision == "approved":
                    if device is None:
                        raise ApiServiceError(
                            404,
                            "RESOURCE_NOT_FOUND",
                            f"Target device '{approval.target_id}' not found.",
                            detail={
                                "approval_id": approval_id,
                                "device_id": approval.target_id,
                            },
                        )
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

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            session.add(
                AuditLog(
                    trace_id=f"trace-appr-{uuid4().hex[:12]}",
                    server_name="approval-api",
                    caller_agent=effective_reviewer,
                    tool_name=f"approval_{decision_req.decision}",
                    arguments_json=json.dumps(
                        {
                            "approval_id": approval_id,
                            "action_type": action_type.value,
                            "target_id": approval.target_id,
                            "decision": decision_req.decision,
                            "comment": decision_req.comment,
                            "executed_effect": executed_effect,
                            **audit_extra,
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

            response_obj = ApprovalDecisionResponse(
                approval_id=approval.approval_id,
                status=decision_req.decision,
                action_type=action_type,
                target_id=approval.target_id,
                reviewer=effective_reviewer,
                review_comment=decision_req.comment,
                decided_at=now,
                executed_effect=executed_effect,
            )
        except Exception:
            session.rollback()
            raise

    if restored_device_id and runtime.live_stream is not None:
        clear_fn = getattr(runtime.live_stream, "clear_device_fault", None)
        if callable(clear_fn):
            clear_fn(restored_device_id)

    return response_obj


# ---------------------------------------------------------------------------
# 4. MCP Server Hot-Plug Status (2 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/mcp/servers", response_model=McpServerListResponse, tags=["mcp"])
def list_mcp_servers(request: Request) -> McpServerListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)
    servers = list(runtime.mcp_manager.list_servers())
    seen = {
        s.server_name.value if isinstance(s.server_name, McpServerName) else str(s.server_name)
        for s in servers
    }
    with runtime.session_factory() as session:
        ext_rows = list(
            session.scalars(
                select(CustomMcpServer).order_by(
                    CustomMcpServer.created_at.asc(),
                    CustomMcpServer.server_name.asc(),
                )
            ).all()
        )
    for row in ext_rows:
        if row.server_name not in seen:
            servers.append(custom_mcp_row_to_status_item(row))
            seen.add(row.server_name)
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
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "operator"
    t0 = time.perf_counter()

    resolved_builtin: McpServerName | None = None
    try:
        resolved_builtin = McpServerName(server_name)
    except ValueError:
        resolved_builtin = None

    now = utc_now()

    if resolved_builtin is not None:
        new_state = runtime.mcp_manager.set_enabled(resolved_builtin, toggle_req.enabled)
        tools = runtime.mcp_manager.get_tools(resolved_builtin)
        with runtime.session_factory() as session:
            session.add(
                AuditLog(
                    trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                    server_name=resolved_builtin.value,
                    caller_agent=caller_name,
                    tool_name="toggle_mcp_server",
                    arguments_json=json.dumps(
                        {"server_name": resolved_builtin.value, "enabled": new_state},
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
            server_name=resolved_builtin,
            enabled=new_state,
            tools=tools,
            updated_at=now,
        )

    # Custom external MCP server toggle (persisted in SQLite + audited)
    with runtime.session_factory() as session:
        ext_row = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
        )
        if ext_row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"MCP server '{server_name}' not found.",
                detail={
                    "server_name": server_name,
                    "valid_servers": [s.value for s in McpServerName],
                },
            )
        ext_row.enabled = bool(toggle_req.enabled)
        ext_row.updated_at = now
        tools = [t.name for t in parse_discovered_tools_json(ext_row.discovered_tools_json)]
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=ext_row.server_name,
                caller_agent=caller_name,
                tool_name="toggle_mcp_server",
                arguments_json=json.dumps(
                    {
                        "server_name": ext_row.server_name,
                        "enabled": ext_row.enabled,
                        "is_builtin": False,
                    },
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
            server_name=ext_row.server_name,
            enabled=bool(ext_row.enabled),
            tools=tools,
            updated_at=now,
        )


__all__ = ["router"]
