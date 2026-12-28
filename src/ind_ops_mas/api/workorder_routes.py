"""Maintenance workorder lifecycle execution closure REST API routes (start / complete / SOP)."""

from __future__ import annotations

import json
import time
from typing import Annotated, Any, Final
from uuid import uuid4

from fastapi import APIRouter, Body, Path, Query, Request
from sqlalchemy import desc, func, select, text, update
from sqlalchemy.orm import Session

from ind_ops_mas.api.auth import resolve_auth_context
from ind_ops_mas.api.knowledge_routes import _reload_runtime_knowledge_index
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    WorkorderCompleteRequest,
    WorkorderCompleteResponse,
    WorkorderContextItem,
    WorkorderListResponse,
    WorkorderStartRequest,
    WorkorderStartResponse,
)
from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    AlertStatus,
    DeviceStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.db.models import (
    Alert,
    AuditLog,
    Device,
    SopChunk,
    SopDocument,
    Workorder,
)
from ind_ops_mas.knowledge.parser import sanitize_filename, split_into_chunks
from ind_ops_mas.security import UserRole

workorder_router = APIRouter(tags=["workorders"])

_ADMIN_OR_OPERATOR: tuple[UserRole, ...] = (UserRole.ADMIN, UserRole.OPERATOR)
_ACTIVE_ALERT_STATUSES: tuple[str, ...] = (
    AlertStatus.OPEN.value,
    AlertStatus.ACKNOWLEDGED.value,
)
_COMPLETABLE_WORKORDER_STATUSES: tuple[str, ...] = (
    WorkorderStatus.APPROVED.value,
    WorkorderStatus.IN_PROGRESS.value,
)
_RESTORABLE_DEVICE_STATUSES: Final[frozenset[DeviceStatus]] = frozenset(
    {
        DeviceStatus.MAINTENANCE,
        DeviceStatus.FAULT,
        DeviceStatus.WARNING,
    }
)


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _begin_sqlite_immediate_if_needed(session: Session) -> None:
    """Serialize SQLite write transactions early to prevent TOCTOU double-start/complete races."""
    bind = session.get_bind()
    if bind.dialect.name != "sqlite":
        return
    conn = session.connection()
    dbapi_conn = getattr(conn.connection, "dbapi_connection", conn.connection)
    if not getattr(dbapi_conn, "in_transaction", False):
        session.execute(text("BEGIN IMMEDIATE"))


def _workorder_to_context_item(
    wo: Workorder,
    *,
    device: Device | None,
    active_alert_count: int,
) -> WorkorderContextItem:
    device_name = device.name if device is not None else wo.device_id
    line_id = device.line_id if device is not None else None
    device_status = (
        DeviceStatus(device.status) if device is not None else DeviceStatus.OFFLINE
    )
    return WorkorderContextItem(
        workorder_id=wo.workorder_id,
        device_id=wo.device_id,
        device_name=device_name,
        line_id=line_id,
        device_status=device_status,
        active_alert_count=max(0, int(active_alert_count)),
        alert_id=wo.alert_id,
        title=wo.title,
        description=wo.description,
        priority=WorkorderPriority(wo.priority),
        status=WorkorderStatus(wo.status),
        created_by_agent=wo.created_by_agent,
        resolution_notes=wo.resolution_notes or "",
        replaced_parts=wo.replaced_parts or "",
        started_by=wo.started_by,
        started_at=wo.started_at,
        completed_by=wo.completed_by,
        completed_at=wo.completed_at,
        sop_doc_id=wo.sop_doc_id,
        created_at=wo.created_at,
        updated_at=wo.updated_at,
    )


def _count_active_alerts_for_device(session: Session, device_id: str) -> int:
    cnt = session.scalar(
        select(func.count(Alert.alert_id)).where(
            Alert.device_id == device_id,
            Alert.status.in_(_ACTIVE_ALERT_STATUSES),
        )
    )
    return int(cnt or 0)


def _build_distilled_sop_markdown(
    *,
    sop_title: str,
    wo: Workorder,
    device: Device,
    resolution_notes: str,
    replaced_parts: str,
    completed_by: str,
    completed_at_iso: str,
) -> str:
    parts_section = replaced_parts.strip() if replaced_parts.strip() else "本次维修未更换备件。"
    return (
        f"# {sop_title}\n\n"
        "## 基本信息\n"
        f"- 关联工单：`{wo.workorder_id}`\n"
        f"- 目标设备：{device.name}（`{device.device_id}`，机型 `{device.device_type}`，产线 `{device.line_id}`）\n"
        f"- 优先级：`{wo.priority}`\n"
        f"- 完工工程师：`{completed_by}`\n"
        f"- 完工时间：{completed_at_iso}\n\n"
        "## 故障现象与工单描述\n"
        f"{wo.description}\n\n"
        "## 实际处置方案\n"
        f"{resolution_notes}\n\n"
        "## 更换备件记录\n"
        f"{parts_section}\n"
    )


def _persist_distilled_sop(
    session: Session,
    *,
    wo: Workorder,
    device: Device,
    sop_title: str,
    resolution_notes: str,
    replaced_parts: str,
    completed_by: str,
    now: Any,
) -> SopDocument:
    content_text = _build_distilled_sop_markdown(
        sop_title=sop_title,
        wo=wo,
        device=device,
        resolution_notes=resolution_notes,
        replaced_parts=replaced_parts,
        completed_by=completed_by,
        completed_at_iso=now.isoformat(),
    )
    parsed_chunks = split_into_chunks(content_text, sop_title)
    if not parsed_chunks:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "无法将维修闭环内容切分为有效 SOP 知识片段，请补充更详细的处置说明。",
            detail={"workorder_id": wo.workorder_id},
        )

    doc_id = f"sop-{uuid4().hex[:10]}"
    safe_filename = sanitize_filename(f"{wo.workorder_id}_{sop_title}.md")
    description = f"由维修工单 {wo.workorder_id} 完工闭环自动沉淀的设备专属维修复盘 SOP"

    doc = SopDocument(
        doc_id=doc_id,
        title=sop_title[:200],
        filename=safe_filename[:255],
        file_format="md",
        scope_type="device",
        device_id=device.device_id,
        device_type=None,
        line_id=None,
        description=description[:1000],
        content_text=content_text,
        chunk_count=len(parsed_chunks),
        char_count=len(content_text),
        is_active=True,
        uploaded_by=completed_by,
        created_at=now,
        updated_at=now,
    )
    session.add(doc)
    session.flush()

    chunk_rows = [
        SopChunk(
            chunk_id=f"{doc_id}#c{ch.chunk_index + 1:02d}",
            doc_id=doc_id,
            chunk_index=ch.chunk_index,
            section_title=ch.section_title[:200],
            content=ch.content,
            keywords=",".join(ch.keywords),
            char_count=ch.char_count,
        )
        for ch in parsed_chunks
    ]
    session.add_all(chunk_rows)
    return doc


# ---------------------------------------------------------------------------
# 1. List Maintenance Workorders with Device & Alert Context
# ---------------------------------------------------------------------------


@workorder_router.get("/api/workorders", response_model=WorkorderListResponse)
def list_workorders(
    request: Request,
    status: WorkorderStatus | None = None,
    device_id: Annotated[str | None, Query(pattern=DEVICE_ID_PATTERN)] = None,
    priority: WorkorderPriority | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> WorkorderListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    with runtime.session_factory() as session:
        counts: dict[str, int] = {st.value: 0 for st in WorkorderStatus}
        count_stmt = select(Workorder.status, func.count(Workorder.workorder_id))
        if device_id is not None:
            count_stmt = count_stmt.where(Workorder.device_id == device_id)
        if priority is not None:
            count_stmt = count_stmt.where(Workorder.priority == priority.value)
        count_stmt = count_stmt.group_by(Workorder.status)
        for st_val, cnt_val in session.execute(count_stmt).all():
            counts[str(st_val)] = int(cnt_val or 0)

        stmt = select(Workorder)
        if status is not None:
            stmt = stmt.where(Workorder.status == status.value)
        if device_id is not None:
            stmt = stmt.where(Workorder.device_id == device_id)
        if priority is not None:
            stmt = stmt.where(Workorder.priority == priority.value)
        stmt = stmt.order_by(desc(Workorder.created_at), desc(Workorder.workorder_id)).limit(limit)
        rows = list(session.scalars(stmt).all())

        device_ids = list({row.device_id for row in rows})
        devices_by_id: dict[str, Device] = {}
        alert_counts_by_dev: dict[str, int] = {}
        if device_ids:
            for dev in session.scalars(select(Device).where(Device.device_id.in_(device_ids))).all():
                devices_by_id[dev.device_id] = dev
            alert_rows = session.execute(
                select(Alert.device_id, func.count(Alert.alert_id))
                .where(
                    Alert.device_id.in_(device_ids),
                    Alert.status.in_(_ACTIVE_ALERT_STATUSES),
                )
                .group_by(Alert.device_id)
            ).all()
            alert_counts_by_dev = {str(dev_id): int(cnt or 0) for dev_id, cnt in alert_rows}

        items = [
            _workorder_to_context_item(
                row,
                device=devices_by_id.get(row.device_id),
                active_alert_count=alert_counts_by_dev.get(row.device_id, 0),
            )
            for row in rows
        ]

    return WorkorderListResponse(total=len(items), counts=counts, items=items)


# ---------------------------------------------------------------------------
# 2. Start Approved Workorder (HITL Redline Enforced)
# ---------------------------------------------------------------------------


@workorder_router.post(
    "/api/workorders/{workorder_id}/start",
    response_model=WorkorderStartResponse,
)
def start_workorder(
    request: Request,
    workorder_id: Annotated[str, Path(min_length=3, max_length=64)],
    _payload: Annotated[WorkorderStartRequest | None, Body()] = None,
) -> WorkorderStartResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    started_by = auth_ctx.user.username if auth_ctx.user is not None else "operator"
    t0 = time.perf_counter()

    with runtime.session_factory() as session:
        try:
            _begin_sqlite_immediate_if_needed(session)
            now = utc_now()

            # Atomic conditional UPDATE guarantees only 'approved' workorders can start.
            claim_result = session.execute(
                update(Workorder)
                .where(
                    Workorder.workorder_id == workorder_id,
                    Workorder.status == WorkorderStatus.APPROVED.value,
                )
                .values(
                    status=WorkorderStatus.IN_PROGRESS.value,
                    started_by=started_by,
                    started_at=now,
                    updated_at=now,
                )
            )

            if claim_result.rowcount == 0:
                existing = session.scalar(
                    select(Workorder).where(Workorder.workorder_id == workorder_id)
                )
                session.rollback()
                if existing is None:
                    raise ApiServiceError(
                        404,
                        "RESOURCE_NOT_FOUND",
                        f"Workorder '{workorder_id}' not found.",
                        detail={"workorder_id": workorder_id},
                    )
                if existing.status == WorkorderStatus.PENDING_APPROVAL.value:
                    msg = (
                        f"Workorder '{workorder_id}' is pending HITL approval and cannot be "
                        "started before human approval."
                    )
                else:
                    msg = (
                        f"Workorder '{workorder_id}' is in status '{existing.status}' and cannot "
                        "be started (only 'approved' workorders can transition to 'in_progress')."
                    )
                raise ApiServiceError(
                    409,
                    "INVALID_STATE_TRANSITION",
                    msg,
                    detail={
                        "workorder_id": workorder_id,
                        "current_status": existing.status,
                        "allowed_from": [WorkorderStatus.APPROVED.value],
                        "target_status": WorkorderStatus.IN_PROGRESS.value,
                    },
                )

            wo = session.scalar(select(Workorder).where(Workorder.workorder_id == workorder_id))
            if wo is None:
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Workorder '{workorder_id}' not found.",
                    detail={"workorder_id": workorder_id},
                )
            device = session.scalar(select(Device).where(Device.device_id == wo.device_id))
            active_alert_count = _count_active_alerts_for_device(session, wo.device_id)

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            session.add(
                AuditLog(
                    trace_id=f"trace-wo-{uuid4().hex[:12]}",
                    server_name="workorder-api",
                    caller_agent=started_by,
                    tool_name="start_workorder",
                    arguments_json=json.dumps(
                        {
                            "workorder_id": wo.workorder_id,
                            "device_id": wo.device_id,
                            "started_by": started_by,
                            "previous_status": WorkorderStatus.APPROVED.value,
                            "new_status": WorkorderStatus.IN_PROGRESS.value,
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

            return WorkorderStartResponse(
                workorder=_workorder_to_context_item(
                    wo,
                    device=device,
                    active_alert_count=active_alert_count,
                )
            )
        except Exception:
            session.rollback()
            raise


# ---------------------------------------------------------------------------
# 3. Complete Workorder (Restore Device + Resolve Alerts + Distill Device SOP)
# ---------------------------------------------------------------------------


@workorder_router.post(
    "/api/workorders/{workorder_id}/complete",
    response_model=WorkorderCompleteResponse,
)
def complete_workorder(
    request: Request,
    workorder_id: Annotated[str, Path(min_length=3, max_length=64)],
    payload: WorkorderCompleteRequest,
) -> WorkorderCompleteResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    completed_by = auth_ctx.user.username if auth_ctx.user is not None else "operator"
    t0 = time.perf_counter()

    created_sop_doc_id: str | None = None
    created_sop_title: str | None = None
    target_device_id: str = ""

    with runtime.session_factory() as session:
        try:
            _begin_sqlite_immediate_if_needed(session)
            now = utc_now()

            existing_before = session.scalar(
                select(Workorder).where(Workorder.workorder_id == workorder_id)
            )
            if existing_before is None:
                session.rollback()
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Workorder '{workorder_id}' not found.",
                    detail={"workorder_id": workorder_id},
                )
            previous_wo_status = existing_before.status

            # Atomic conditional UPDATE prevents double-completion races & enforces HITL redline.
            claim_result = session.execute(
                update(Workorder)
                .where(
                    Workorder.workorder_id == workorder_id,
                    Workorder.status.in_(_COMPLETABLE_WORKORDER_STATUSES),
                )
                .values(
                    status=WorkorderStatus.RESOLVED.value,
                    resolution_notes=payload.resolution_notes,
                    replaced_parts=payload.replaced_parts,
                    completed_by=completed_by,
                    completed_at=now,
                    updated_at=now,
                )
            )

            if claim_result.rowcount == 0:
                session.rollback()
                if previous_wo_status == WorkorderStatus.PENDING_APPROVAL.value:
                    msg = (
                        f"Workorder '{workorder_id}' is pending HITL approval and cannot be "
                        "completed before human approval."
                    )
                else:
                    msg = (
                        f"Workorder '{workorder_id}' is in status '{previous_wo_status}' and "
                        "cannot be completed (allowed statuses: 'approved', 'in_progress')."
                    )
                raise ApiServiceError(
                    409,
                    "INVALID_STATE_TRANSITION",
                    msg,
                    detail={
                        "workorder_id": workorder_id,
                        "current_status": previous_wo_status,
                        "allowed_from": list(_COMPLETABLE_WORKORDER_STATUSES),
                        "target_status": WorkorderStatus.RESOLVED.value,
                    },
                )

            session.expire(existing_before)
            wo = session.scalar(select(Workorder).where(Workorder.workorder_id == workorder_id))
            if wo is None:
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Workorder '{workorder_id}' not found.",
                    detail={"workorder_id": workorder_id},
                )

            device = session.scalar(select(Device).where(Device.device_id == wo.device_id))
            if device is None:
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Target device '{wo.device_id}' for workorder '{workorder_id}' not found.",
                    detail={"workorder_id": workorder_id, "device_id": wo.device_id},
                )
            target_device_id = device.device_id

            # Check if other active (approved / in_progress) workorders still exist on this device.
            # While another workorder remains open, never prematurely unlock maintenance/restore
            # device status or batch-close alerts belonging to sibling workorders (P1-2).
            other_active_wo_count = int(
                session.scalar(
                    select(func.count(Workorder.workorder_id)).where(
                        Workorder.device_id == wo.device_id,
                        Workorder.workorder_id != wo.workorder_id,
                        Workorder.status.in_(_COMPLETABLE_WORKORDER_STATUSES),
                    )
                )
                or 0
            )
            has_other_active_workorders = other_active_wo_count > 0

            # 1. Optional device recovery strictly from maintenance/fault/warning -> running
            previous_device_status = DeviceStatus(device.status)
            device_restored = False
            if (
                payload.restore_device_running
                and not has_other_active_workorders
                and previous_device_status in _RESTORABLE_DEVICE_STATUSES
            ):
                device.status = DeviceStatus.RUNNING.value
                device.updated_at = now
                device_restored = True
            current_device_status = DeviceStatus(device.status)

            # 2. Optional resolution of active alerts strictly belonging to this device.
            # Never close `comm_loss` alerts during workorder closure (owned by online heartbeat
            # recovery, P1-1), and when sibling active workorders exist only close `wo.alert_id` (P1-2).
            resolved_alert_ids: list[str] = []
            resolved_alerts_count = 0
            if payload.resolve_related_alerts:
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
                if alert_stmt is not None:
                    resolved_alert_ids = list(session.scalars(alert_stmt).all())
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

            # 3. Optional one-click distillation into device-scoped SOP knowledge base
            if payload.save_as_sop:
                sop_title = (
                    payload.sop_title or f"【实战沉淀】{device.name} — {wo.title}"
                ).strip()[:200]
                sop_doc = _persist_distilled_sop(
                    session,
                    wo=wo,
                    device=device,
                    sop_title=sop_title,
                    resolution_notes=payload.resolution_notes,
                    replaced_parts=payload.replaced_parts,
                    completed_by=completed_by,
                    now=now,
                )
                wo.sop_doc_id = sop_doc.doc_id
                created_sop_doc_id = sop_doc.doc_id
                created_sop_title = sop_doc.title

            # 4. Append-only audit log recording full closure receipt
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            session.add(
                AuditLog(
                    trace_id=f"trace-wo-{uuid4().hex[:12]}",
                    server_name="workorder-api",
                    caller_agent=completed_by,
                    tool_name="complete_workorder",
                    arguments_json=json.dumps(
                        {
                            "workorder_id": wo.workorder_id,
                            "device_id": wo.device_id,
                            "completed_by": completed_by,
                            "previous_status": previous_wo_status,
                            "new_status": WorkorderStatus.RESOLVED.value,
                            "restore_device_running": payload.restore_device_running,
                            "other_active_workorders_count": other_active_wo_count,
                            "device_restored": device_restored,
                            "previous_device_status": previous_device_status.value,
                            "current_device_status": current_device_status.value,
                            "resolve_related_alerts": payload.resolve_related_alerts,
                            "resolved_alerts_count": resolved_alerts_count,
                            "resolved_alert_ids": resolved_alert_ids,
                            "save_as_sop": payload.save_as_sop,
                            "created_sop_doc_id": created_sop_doc_id,
                            "replaced_parts": payload.replaced_parts,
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

            active_alert_count = _count_active_alerts_for_device(session, wo.device_id)
            wo_item = _workorder_to_context_item(
                wo,
                device=device,
                active_alert_count=active_alert_count,
            )
        except Exception:
            session.rollback()
            raise

    # Post-commit side effects: clear simulator fault regime & 0s hot-reload knowledge index
    if device_restored and runtime.live_stream is not None and target_device_id:
        clear_fn = getattr(runtime.live_stream, "clear_device_fault", None)
        if callable(clear_fn):
            clear_fn(target_device_id)

    if created_sop_doc_id is not None:
        _reload_runtime_knowledge_index(runtime)

    return WorkorderCompleteResponse(
        workorder=wo_item,
        device_restored=device_restored,
        previous_device_status=previous_device_status,
        current_device_status=current_device_status,
        resolved_alerts_count=resolved_alerts_count,
        created_sop_doc_id=created_sop_doc_id,
        created_sop_title=created_sop_title,
    )


__all__ = ["workorder_router"]
