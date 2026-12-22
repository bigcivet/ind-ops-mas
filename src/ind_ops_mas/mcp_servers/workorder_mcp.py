"""Permission-isolated workorder-mcp server with mandatory Human-in-the-Loop approval."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import (
    AlertSeverity,
    ApprovalActionType,
    ApprovalStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.contracts.mcp_tools import (
    DraftWorkorderInput,
    GetWorkorderDetailInput,
    ListWorkordersInput,
    ListWorkordersOutput,
    McpServerName,
    McpToolEnvelope,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    WorkorderDetail,
    WorkorderSummary,
)
from ind_ops_mas.db.models import (
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    Workorder,
)


class WorkorderMcpService:
    """Read/write isolated service backing ``workorder-mcp``.

    Read tools query workorders directly.
    Controlled write tools NEVER bypass Human-in-the-Loop approval:
    - ``draft_workorder`` only creates ``status="pending_approval"`` drafts + pending approval.
    - ``request_status_change`` NEVER mutates ``workorders.status`` directly.
    - ``request_shutdown_advice`` NEVER mutates ``devices.status`` directly.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    # ------------------------------------------------------------------
    # Read-only tools
    # ------------------------------------------------------------------

    def list_workorders(
        self,
        payload: ListWorkordersInput | Mapping[str, Any] | None = None,
    ) -> ListWorkordersOutput:
        """List maintenance workorders filtered by device, status, or priority."""
        req = (
            payload
            if isinstance(payload, ListWorkordersInput)
            else ListWorkordersInput.model_validate(dict(payload) if payload is not None else {})
        )
        with self._session_factory() as session:
            stmt = select(Workorder)
            if req.device_id is not None:
                stmt = stmt.where(Workorder.device_id == req.device_id)
            if req.status is not None:
                stmt = stmt.where(Workorder.status == req.status.value)
            if req.priority is not None:
                stmt = stmt.where(Workorder.priority == req.priority.value)
            stmt = stmt.order_by(Workorder.created_at.desc()).limit(req.limit)
            rows = list(session.scalars(stmt).all())

        workorders = [
            WorkorderSummary(
                workorder_id=row.workorder_id,
                device_id=row.device_id,
                alert_id=row.alert_id,
                title=row.title,
                priority=WorkorderPriority(row.priority),
                status=WorkorderStatus(row.status),
                created_by_agent=row.created_by_agent,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
        return ListWorkordersOutput(workorders=workorders, total=len(workorders))

    def get_workorder_detail(
        self,
        payload: GetWorkorderDetailInput | Mapping[str, Any],
    ) -> WorkorderDetail:
        """Return full detail for a single maintenance workorder."""
        req = (
            payload
            if isinstance(payload, GetWorkorderDetailInput)
            else GetWorkorderDetailInput.model_validate(dict(payload))
        )
        with self._session_factory() as session:
            row = session.scalar(
                select(Workorder).where(Workorder.workorder_id == req.workorder_id)
            )
            if row is None:
                raise LookupError(f"Workorder not found: {req.workorder_id}")

        return WorkorderDetail(
            workorder_id=row.workorder_id,
            device_id=row.device_id,
            alert_id=row.alert_id,
            title=row.title,
            description=row.description,
            priority=WorkorderPriority(row.priority),
            status=WorkorderStatus(row.status),
            created_by_agent=row.created_by_agent,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    # ------------------------------------------------------------------
    # Controlled write tools (mandatory Human-in-the-Loop)
    # ------------------------------------------------------------------

    def draft_workorder(
        self,
        payload: DraftWorkorderInput | Mapping[str, Any],
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        record_audit: bool = True,
    ) -> PendingApprovalResult:
        """Persist a draft workorder (``status='pending_approval'``) and enqueue approval."""
        start = time.perf_counter()
        req = (
            payload
            if isinstance(payload, DraftWorkorderInput)
            else DraftWorkorderInput.model_validate(dict(payload))
        )
        resolved_trace_id = trace_id or f"trace-{uuid.uuid4().hex[:12]}"
        now = utc_now()

        try:
            with self._session_factory() as session:
                device = session.scalar(select(Device).where(Device.device_id == req.device_id))
                if device is None:
                    raise LookupError(f"Device not found: {req.device_id}")

                if req.alert_id is not None:
                    alert = session.scalar(select(Alert).where(Alert.alert_id == req.alert_id))
                    if alert is None:
                        raise LookupError(f"Alert not found: {req.alert_id}")
                    if alert.device_id != req.device_id:
                        raise ValueError(
                            f"Alert {req.alert_id!r} belongs to device {alert.device_id!r}, "
                            f"not target device {req.device_id!r}."
                        )

                if run_id is not None:
                    agent_run = session.scalar(select(AgentRun).where(AgentRun.run_id == run_id))
                    if agent_run is None:
                        raise LookupError(f"AgentRun not found: {run_id}")

                workorder_id = f"wo-{uuid.uuid4().hex[:12]}"
                approval_id = f"appr-{uuid.uuid4().hex[:12]}"
                summary = (
                    f"为设备 {req.device_id} 起草{req.priority.value}优先级维修工单 "
                    f"{workorder_id}：{req.title}"
                )[:1000]

                draft_payload = {
                    "workorder_id": workorder_id,
                    "device_id": req.device_id,
                    "alert_id": req.alert_id,
                    "title": req.title,
                    "description": req.description,
                    "priority": req.priority.value,
                    "caller_agent": req.caller_agent,
                }

                workorder = Workorder(
                    workorder_id=workorder_id,
                    device_id=req.device_id,
                    alert_id=req.alert_id,
                    title=req.title,
                    description=req.description,
                    priority=req.priority.value,
                    status=WorkorderStatus.PENDING_APPROVAL.value,
                    created_by_agent=req.caller_agent,
                    created_at=now,
                    updated_at=now,
                )
                approval = ApprovalRequest(
                    approval_id=approval_id,
                    run_id=run_id,
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id=workorder_id,
                    caller_agent=req.caller_agent,
                    tool_name="draft_workorder",
                    payload_json=json.dumps(draft_payload, ensure_ascii=False),
                    summary=summary,
                    status=ApprovalStatus.PENDING.value,
                    reviewer=None,
                    review_comment=None,
                    created_at=now,
                    decided_at=None,
                )
                session.add_all([workorder, approval])

                if record_audit:
                    latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
                    session.add(
                        AuditLog(
                            trace_id=resolved_trace_id,
                            server_name=McpServerName.WORKORDER.value,
                            caller_agent=req.caller_agent,
                            tool_name="draft_workorder",
                            arguments_json=req.model_dump_json(),
                            ok=True,
                            error_message=None,
                            latency_ms=latency_ms,
                            created_at=now,
                        )
                    )
                session.commit()

            return PendingApprovalResult(
                status="pending_approval",
                approval_id=approval_id,
                requires_human_approval=True,
                action_type=ApprovalActionType.DRAFT_WORKORDER,
                target_id=workorder_id,
                summary=summary,
                created_at=now,
            )
        except Exception as exc:
            if record_audit:
                self._write_failure_audit(
                    trace_id=resolved_trace_id,
                    caller_agent=req.caller_agent,
                    tool_name="draft_workorder",
                    arguments_json=req.model_dump_json(),
                    error_message=str(exc),
                    latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
                )
            raise

    def request_status_change(
        self,
        payload: RequestStatusChangeInput | Mapping[str, Any],
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        record_audit: bool = True,
    ) -> PendingApprovalResult:
        """Enqueue a workorder status transition approval WITHOUT mutating ``workorders.status``."""
        start = time.perf_counter()
        req = (
            payload
            if isinstance(payload, RequestStatusChangeInput)
            else RequestStatusChangeInput.model_validate(dict(payload))
        )
        resolved_trace_id = trace_id or f"trace-{uuid.uuid4().hex[:12]}"
        now = utc_now()

        try:
            with self._session_factory() as session:
                workorder = session.scalar(
                    select(Workorder).where(Workorder.workorder_id == req.workorder_id)
                )
                if workorder is None:
                    raise LookupError(f"Workorder not found: {req.workorder_id}")

                if req.target_status.value == workorder.status:
                    raise ValueError(
                        f"Workorder {workorder.workorder_id!r} is already in status "
                        f"{workorder.status!r}; same-state transition is forbidden."
                    )
                if req.target_status == WorkorderStatus.PENDING_APPROVAL:
                    raise ValueError(
                        f"Cannot transition workorder {workorder.workorder_id!r} back to "
                        f"{WorkorderStatus.PENDING_APPROVAL.value!r}."
                    )

                if run_id is not None:
                    agent_run = session.scalar(select(AgentRun).where(AgentRun.run_id == run_id))
                    if agent_run is None:
                        raise LookupError(f"AgentRun not found: {run_id}")

                approval_id = f"appr-{uuid.uuid4().hex[:12]}"
                summary = (
                    f"申请将工单 {workorder.workorder_id} 状态由 {workorder.status} "
                    f"变更为 {req.target_status.value}：{req.reason}"
                )[:1000]
                req_payload = {
                    "workorder_id": workorder.workorder_id,
                    "current_status": workorder.status,
                    "target_status": req.target_status.value,
                    "reason": req.reason,
                    "caller_agent": req.caller_agent,
                }

                # Strictly forbidden to modify workorder.status here!
                approval = ApprovalRequest(
                    approval_id=approval_id,
                    run_id=run_id,
                    action_type=ApprovalActionType.REQUEST_STATUS_CHANGE.value,
                    target_id=workorder.workorder_id,
                    caller_agent=req.caller_agent,
                    tool_name="request_status_change",
                    payload_json=json.dumps(req_payload, ensure_ascii=False),
                    summary=summary,
                    status=ApprovalStatus.PENDING.value,
                    reviewer=None,
                    review_comment=None,
                    created_at=now,
                    decided_at=None,
                )
                session.add(approval)

                if record_audit:
                    latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
                    session.add(
                        AuditLog(
                            trace_id=resolved_trace_id,
                            server_name=McpServerName.WORKORDER.value,
                            caller_agent=req.caller_agent,
                            tool_name="request_status_change",
                            arguments_json=req.model_dump_json(),
                            ok=True,
                            error_message=None,
                            latency_ms=latency_ms,
                            created_at=now,
                        )
                    )
                session.commit()

            return PendingApprovalResult(
                status="pending_approval",
                approval_id=approval_id,
                requires_human_approval=True,
                action_type=ApprovalActionType.REQUEST_STATUS_CHANGE,
                target_id=req.workorder_id,
                summary=summary,
                created_at=now,
            )
        except Exception as exc:
            if record_audit:
                self._write_failure_audit(
                    trace_id=resolved_trace_id,
                    caller_agent=req.caller_agent,
                    tool_name="request_status_change",
                    arguments_json=req.model_dump_json(),
                    error_message=str(exc),
                    latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
                )
            raise

    def request_shutdown_advice(
        self,
        payload: RequestShutdownAdviceInput | Mapping[str, Any],
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        record_audit: bool = True,
    ) -> PendingApprovalResult:
        """Enqueue a device shutdown recommendation WITHOUT mutating ``devices.status``."""
        start = time.perf_counter()
        req = (
            payload
            if isinstance(payload, RequestShutdownAdviceInput)
            else RequestShutdownAdviceInput.model_validate(dict(payload))
        )
        resolved_trace_id = trace_id or f"trace-{uuid.uuid4().hex[:12]}"
        now = utc_now()

        try:
            with self._session_factory() as session:
                device = session.scalar(select(Device).where(Device.device_id == req.device_id))
                if device is None:
                    raise LookupError(f"Device not found: {req.device_id}")

                if run_id is not None:
                    agent_run = session.scalar(select(AgentRun).where(AgentRun.run_id == run_id))
                    if agent_run is None:
                        raise LookupError(f"AgentRun not found: {run_id}")

                approval_id = f"appr-{uuid.uuid4().hex[:12]}"
                downtime_note = (
                    f"（预计停机 {req.estimated_downtime_minutes} 分钟）"
                    if req.estimated_downtime_minutes is not None
                    else ""
                )
                summary = (
                    f"建议对设备 {device.device_id} 执行受控停机检修"
                    f"[{req.severity.value}]{downtime_note}：{req.reason}"
                )[:1000]
                req_payload = {
                    "device_id": device.device_id,
                    "current_status": device.status,
                    "severity": req.severity.value,
                    "reason": req.reason,
                    "estimated_downtime_minutes": req.estimated_downtime_minutes,
                    "caller_agent": req.caller_agent,
                }

                # Strictly forbidden to modify device.status here!
                approval = ApprovalRequest(
                    approval_id=approval_id,
                    run_id=run_id,
                    action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE.value,
                    target_id=device.device_id,
                    caller_agent=req.caller_agent,
                    tool_name="request_shutdown_advice",
                    payload_json=json.dumps(req_payload, ensure_ascii=False),
                    summary=summary,
                    status=ApprovalStatus.PENDING.value,
                    reviewer=None,
                    review_comment=None,
                    created_at=now,
                    decided_at=None,
                )
                session.add(approval)

                if record_audit:
                    latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
                    session.add(
                        AuditLog(
                            trace_id=resolved_trace_id,
                            server_name=McpServerName.WORKORDER.value,
                            caller_agent=req.caller_agent,
                            tool_name="request_shutdown_advice",
                            arguments_json=req.model_dump_json(),
                            ok=True,
                            error_message=None,
                            latency_ms=latency_ms,
                            created_at=now,
                        )
                    )
                session.commit()

            return PendingApprovalResult(
                status="pending_approval",
                approval_id=approval_id,
                requires_human_approval=True,
                action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE,
                target_id=req.device_id,
                summary=summary,
                created_at=now,
            )
        except Exception as exc:
            if record_audit:
                self._write_failure_audit(
                    trace_id=resolved_trace_id,
                    caller_agent=req.caller_agent,
                    tool_name="request_shutdown_advice",
                    arguments_json=req.model_dump_json(),
                    error_message=str(exc),
                    latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
                )
            raise

    def _write_failure_audit(
        self,
        *,
        trace_id: str,
        caller_agent: str,
        tool_name: str,
        arguments_json: str,
        error_message: str,
        latency_ms: float,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                AuditLog(
                    trace_id=trace_id,
                    server_name=McpServerName.WORKORDER.value,
                    caller_agent=caller_agent,
                    tool_name=tool_name,
                    arguments_json=arguments_json,
                    ok=False,
                    error_message=error_message,
                    latency_ms=max(0.0, latency_ms),
                    created_at=utc_now(),
                )
            )
            session.commit()


def build_workorder_mcp_server(service: WorkorderMcpService) -> Any:
    """Register ``workorder-mcp`` tools on a standard ``FastMCP`` server if ``mcp`` is installed."""
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError:
        return None

    mcp = FastMCP("workorder-mcp")

    @mcp.tool()
    def list_workorders(
        device_id: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.list_workorders(
                ListWorkordersInput(
                    device_id=device_id,
                    status=WorkorderStatus(status) if status else None,
                    priority=WorkorderPriority(priority) if priority else None,
                    limit=limit,
                )
            )
            return McpToolEnvelope(
                ok=True,
                tool="list_workorders",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="list_workorders",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def get_workorder_detail(workorder_id: str) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.get_workorder_detail(GetWorkorderDetailInput(workorder_id=workorder_id))
            return McpToolEnvelope(
                ok=True,
                tool="get_workorder_detail",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="get_workorder_detail",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def draft_workorder(
        device_id: str,
        title: str,
        description: str,
        priority: str = WorkorderPriority.MEDIUM.value,
        alert_id: str | None = None,
        caller_agent: str = "operations",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.draft_workorder(
                DraftWorkorderInput(
                    device_id=device_id,
                    title=title,
                    description=description,
                    priority=WorkorderPriority(priority),
                    alert_id=alert_id,
                    caller_agent=caller_agent,
                ),
                run_id=run_id,
            )
            return McpToolEnvelope(
                ok=True,
                tool="draft_workorder",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="draft_workorder",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def request_status_change(
        workorder_id: str,
        target_status: str,
        reason: str,
        caller_agent: str = "operations",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.request_status_change(
                RequestStatusChangeInput(
                    workorder_id=workorder_id,
                    target_status=WorkorderStatus(target_status),
                    reason=reason,
                    caller_agent=caller_agent,
                ),
                run_id=run_id,
            )
            return McpToolEnvelope(
                ok=True,
                tool="request_status_change",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="request_status_change",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def request_shutdown_advice(
        device_id: str,
        reason: str,
        severity: str = AlertSeverity.CRITICAL.value,
        estimated_downtime_minutes: int | None = None,
        caller_agent: str = "operations",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.request_shutdown_advice(
                RequestShutdownAdviceInput(
                    device_id=device_id,
                    reason=reason,
                    severity=AlertSeverity(severity),
                    estimated_downtime_minutes=estimated_downtime_minutes,
                    caller_agent=caller_agent,
                ),
                run_id=run_id,
            )
            return McpToolEnvelope(
                ok=True,
                tool="request_shutdown_advice",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="request_shutdown_advice",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    return mcp


__all__ = [
    "WorkorderMcpService",
    "build_workorder_mcp_server",
]
