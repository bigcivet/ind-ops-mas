"""IIoT Device Thing-Model Metrics REST API (dual-track: auto-discovered + admin custom)."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal, cast
from uuid import uuid4

from fastapi import APIRouter, Path, Query, Request, status
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ind_ops_mas.api.auth import resolve_auth_context
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    CommonMetricPresetItem,
    DeviceMetricCreateRequest,
    DeviceMetricDeleteResponse,
    DeviceMetricItem,
    DeviceMetricListResponse,
    DeviceMetricRuleItem,
    DeviceMetricUpdateRequest,
    DeviceTypeMetricTemplateItem,
    DeviceTypeTemplateListResponse,
    MetricSource,
    RuleSeverity,
)
from ind_ops_mas.contracts.common import DEVICE_ID_PATTERN, utc_now
from ind_ops_mas.db.models import AuditLog, Device, DeviceMetric, TelemetryRecord
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.security import UserRole
from ind_ops_mas.thing_model import (
    BUILTIN_METRIC_SPEC_BY_KEY,
    BUILTIN_METRIC_SPECS,
    COMMON_CUSTOM_METRIC_PRESETS,
    DEVICE_TYPE_TEMPLATES,
    MAX_CUSTOM_METRICS_PER_DEVICE,
    DeviceTypeTemplateSpec,
    resolve_device_type_template,
    validate_metric_key,
)

metrics_router = APIRouter(tags=["metrics"])

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_BUILTIN_MAX_LIMITS: Final[dict[str, float]] = {
    "temperature": 250.0,
    "vibration": 100.0,
    "current": 500.0,
    "rpm": 30000.0,
}
_DISCOVERED_UPGRADE_FIELDS: Final[frozenset[str]] = frozenset(
    {"display_name", "unit", "min_threshold", "max_threshold", "precision", "severity", "enabled"}
)


def _normalize_rule_severity(raw: str | None) -> RuleSeverity:
    return "critical" if (raw or "").strip().lower() == "critical" else "warning"


def _template_spec_to_item(
    spec: DeviceTypeTemplateSpec,
    *,
    requested_device_type: str | None = None,
    is_fallback: bool = False,
) -> DeviceTypeMetricTemplateItem:
    return DeviceTypeMetricTemplateItem(
        device_type=(requested_device_type or spec.device_type).strip() or spec.device_type,
        label=spec.label,
        description=spec.description,
        matched_preset=spec.device_type,
        is_fallback=is_fallback,
        rules=[
            DeviceMetricRuleItem(
                metric_key=rule.metric_key,
                label=rule.label,
                unit=rule.unit,
                min_threshold=rule.min_threshold,
                max_threshold=rule.max_threshold,
                severity=_normalize_rule_severity(rule.severity),
                enabled=bool(rule.enabled),
                is_builtin=bool(rule.is_builtin),
                precision=int(rule.precision),
                visible=bool(rule.enabled),
                source="builtin" if rule.is_builtin else "custom",
                sort_order=int(rule.sort_order),
            )
            for rule in spec.rules
        ],
    )


def build_device_metric_rules(
    device: Device,
    metric_rows: Sequence[DeviceMetric] | None = None,
) -> list[DeviceMetricRuleItem]:
    """Serialize merged built-in and extension dynamic threshold rules for a device."""
    rows = list(metric_rows) if metric_rows is not None else []
    overrides_by_key = {
        row.metric_key: row for row in rows if row.metric_key in BUILTIN_METRIC_SPEC_BY_KEY
    }
    extension_rows = [
        row for row in rows if row.metric_key not in BUILTIN_METRIC_SPEC_BY_KEY
    ]

    rules: list[DeviceMetricRuleItem] = []
    for spec in BUILTIN_METRIC_SPECS:
        override = overrides_by_key.get(spec.metric_key)
        dev_min, dev_max = _builtin_thresholds_from_device(device, spec.metric_key)
        effective_min = (
            dev_min
            if spec.metric_key == "rpm"
            else (override.min_threshold if override is not None else None)
        )
        rules.append(
            DeviceMetricRuleItem(
                metric_key=spec.metric_key,
                label=override.display_name if override is not None else spec.display_name,
                unit=override.unit if override is not None else spec.unit,
                min_threshold=effective_min,
                max_threshold=dev_max,
                severity=_normalize_rule_severity(
                    override.severity if override is not None else "warning"
                ),
                enabled=bool(override.enabled) if override is not None else True,
                is_builtin=True,
                precision=int(override.precision) if override is not None else spec.precision,
                visible=bool(override.visible) if override is not None else True,
                source="builtin",
                sort_order=int(override.sort_order) if override is not None else spec.sort_order,
            )
        )

    for row in extension_rows:
        src = cast(
            MetricSource,
            row.source if row.source in ("builtin", "custom", "discovered") else "custom",
        )
        rules.append(
            DeviceMetricRuleItem(
                metric_key=row.metric_key,
                label=row.display_name,
                unit=row.unit or "",
                min_threshold=row.min_threshold,
                max_threshold=row.max_threshold,
                severity=_normalize_rule_severity(row.severity),
                enabled=bool(row.enabled),
                is_builtin=False,
                precision=int(row.precision),
                visible=bool(row.visible),
                source=src,
                sort_order=int(row.sort_order),
            )
        )

    rules.sort(key=lambda item: (item.sort_order, item.metric_key))
    return rules


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _require_device(session: Session, device_id: str) -> Device:
    device = session.scalar(select(Device).where(Device.device_id == device_id))
    if device is None:
        raise ApiServiceError(
            404,
            "RESOURCE_NOT_FOUND",
            f"Device '{device_id}' not found.",
            detail={"device_id": device_id},
        )
    return device


def _validate_path_metric_key(metric_key: str) -> str:
    try:
        return validate_metric_key(metric_key, allow_builtin=True)
    except (TypeError, ValueError) as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            str(exc),
            detail={"metric_key": metric_key},
        ) from exc


def _builtin_thresholds_from_device(device: Device, metric_key: str) -> tuple[float | None, float | None]:
    if metric_key == "temperature":
        return None, float(device.temp_threshold)
    if metric_key == "vibration":
        return None, float(device.vibration_threshold)
    if metric_key == "current":
        return None, float(device.current_threshold)
    if metric_key == "rpm":
        return device.rpm_min_threshold, device.rpm_max_threshold
    return None, None


def _builtin_last_reading(
    latest_record: TelemetryRecord | None,
    metric_key: str,
) -> tuple[float | None, datetime | None]:
    if latest_record is None:
        return None, None
    val = getattr(latest_record, metric_key, None)
    return (float(val) if val is not None else None), latest_record.ts


def _build_builtin_item(
    device: Device,
    metric_key: str,
    *,
    override: DeviceMetric | None,
    latest_record: TelemetryRecord | None,
) -> DeviceMetricItem:
    spec = BUILTIN_METRIC_SPEC_BY_KEY[metric_key]
    dev_min, dev_max = _builtin_thresholds_from_device(device, metric_key)
    last_val, last_ts = _builtin_last_reading(latest_record, metric_key)
    if last_val is None and override is not None:
        last_val = override.last_value
        last_ts = override.last_seen_at

    # Device threshold columns remain the single source of truth for core 4 upper/rpm thresholds.
    effective_min = (
        dev_min
        if metric_key == "rpm"
        else (override.min_threshold if override is not None else None)
    )
    effective_max = dev_max

    return DeviceMetricItem(
        metric_key=spec.metric_key,
        display_name=override.display_name if override is not None else spec.display_name,
        unit=override.unit if override is not None else spec.unit,
        min_threshold=effective_min,
        max_threshold=effective_max,
        severity=_normalize_rule_severity(
            override.severity if override is not None else "warning"
        ),
        enabled=bool(override.enabled) if override is not None else True,
        precision=override.precision if override is not None else spec.precision,
        visible=bool(override.visible) if override is not None else True,
        source="builtin",
        sort_order=override.sort_order if override is not None else spec.sort_order,
        is_builtin=True,
        last_value=last_val,
        last_seen_at=last_ts,
    )


def _row_to_metric_item(row: DeviceMetric) -> DeviceMetricItem:
    src = cast(
        MetricSource,
        row.source if row.source in ("builtin", "custom", "discovered") else "custom",
    )
    return DeviceMetricItem(
        metric_key=row.metric_key,
        display_name=row.display_name,
        unit=row.unit or "",
        min_threshold=row.min_threshold,
        max_threshold=row.max_threshold,
        severity=_normalize_rule_severity(row.severity),
        enabled=bool(row.enabled),
        precision=int(row.precision),
        visible=bool(row.visible),
        source=src,
        sort_order=int(row.sort_order),
        is_builtin=(src == "builtin"),
        last_value=row.last_value,
        last_seen_at=row.last_seen_at,
    )


def _snapshot_item(item: DeviceMetricItem) -> dict[str, Any]:
    return {
        "metric_key": item.metric_key,
        "display_name": item.display_name,
        "unit": item.unit,
        "min_threshold": item.min_threshold,
        "max_threshold": item.max_threshold,
        "severity": item.severity,
        "enabled": item.enabled,
        "precision": item.precision,
        "visible": item.visible,
        "source": item.source,
        "sort_order": item.sort_order,
    }


def _append_metric_audit(
    session: Session,
    *,
    actor: str,
    tool_name: Literal["create_device_metric", "update_device_metric", "delete_device_metric"],
    arguments: dict[str, Any],
    t0: float,
    created_at: datetime,
) -> None:
    session.add(
        AuditLog(
            trace_id=f"trace-metric-{uuid4().hex[:12]}",
            server_name="thing-model-api",
            caller_agent=actor,
            tool_name=tool_name,
            arguments_json=json.dumps(arguments, ensure_ascii=False),
            ok=True,
            error_message=None,
            latency_ms=round(max(0.0, (time.perf_counter() - t0) * 1000.0), 2),
            created_at=created_at,
        )
    )


def _build_metric_templates_response(
    device_type: str | None = None,
) -> DeviceTypeTemplateListResponse:
    templates = [_template_spec_to_item(spec) for spec in DEVICE_TYPE_TEMPLATES.values()]
    common_presets = [
        CommonMetricPresetItem(
            metric_key=p.metric_key,
            label=p.label,
            unit=p.unit,
            min_threshold=p.min_threshold,
            max_threshold=p.max_threshold,
            severity=_normalize_rule_severity(p.severity),
            precision=int(p.precision),
        )
        for p in COMMON_CUSTOM_METRIC_PRESETS
    ]
    resolved_spec, is_fallback = resolve_device_type_template(device_type)
    resolved_item = _template_spec_to_item(
        resolved_spec,
        requested_device_type=device_type if device_type and device_type.strip() else None,
        is_fallback=bool(device_type and device_type.strip() and is_fallback),
    )
    return DeviceTypeTemplateListResponse(
        templates=templates,
        common_custom_metrics=common_presets,
        resolved_template=resolved_item,
    )


@metrics_router.get(
    "/api/ingest/metric-templates",
    response_model=DeviceTypeTemplateListResponse,
)
def get_ingest_metric_templates(
    request: Request,
    device_type: Annotated[str | None, Query(max_length=64)] = None,
) -> DeviceTypeTemplateListResponse:
    """Return recommended metric threshold templates per device type and common extension presets."""
    resolve_auth_context(request)
    return _build_metric_templates_response(device_type)


@metrics_router.get(
    "/api/device-types",
    response_model=DeviceTypeTemplateListResponse,
)
def list_device_type_templates(
    request: Request,
    device_type: Annotated[str | None, Query(max_length=64)] = None,
) -> DeviceTypeTemplateListResponse:
    """Alias for ``GET /api/ingest/metric-templates`` listing device types & recommended templates."""
    resolve_auth_context(request)
    return _build_metric_templates_response(device_type)


@metrics_router.get(
    "/api/devices/{device_id}/metrics",
    response_model=DeviceMetricListResponse,
)
def list_device_metrics(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> DeviceMetricListResponse:
    """Return merged built-in, custom, and auto-discovered thing-model metrics for a device."""
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    with runtime.session_factory() as session:
        device = _require_device(session, device_id)
        rows = list(
            session.scalars(
                select(DeviceMetric).where(DeviceMetric.device_id == device_id)
            ).all()
        )
        latest_record = session.scalar(
            select(TelemetryRecord)
            .where(TelemetryRecord.device_id == device_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
            .limit(1)
        )

    overrides_by_key = {
        row.metric_key: row for row in rows if row.metric_key in BUILTIN_METRIC_SPEC_BY_KEY
    }
    extension_rows = [
        row for row in rows if row.metric_key not in BUILTIN_METRIC_SPEC_BY_KEY
    ]

    items: list[DeviceMetricItem] = [
        _build_builtin_item(
            device,
            spec.metric_key,
            override=overrides_by_key.get(spec.metric_key),
            latest_record=latest_record,
        )
        for spec in BUILTIN_METRIC_SPECS
    ]
    items.extend(_row_to_metric_item(row) for row in extension_rows)
    items.sort(key=lambda item: (item.sort_order, item.metric_key))

    builtin_count = sum(1 for item in items if item.is_builtin)
    custom_count = sum(1 for item in items if item.source == "custom")
    discovered_count = sum(1 for item in items if item.source == "discovered")

    return DeviceMetricListResponse(
        device_id=device_id,
        total=len(items),
        builtin_count=builtin_count,
        custom_count=custom_count,
        discovered_count=discovered_count,
        items=items,
    )


@metrics_router.post(
    "/api/devices/{device_id}/metrics",
    response_model=DeviceMetricItem,
    status_code=status.HTTP_201_CREATED,
)
def create_device_metric(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    payload: DeviceMetricCreateRequest,
) -> DeviceMetricItem:
    """Create a custom thing-model metric definition for a device (admin only)."""
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    t0 = time.perf_counter()

    if payload.metric_key in BUILTIN_METRIC_SPEC_BY_KEY:
        raise ApiServiceError(
            409,
            "CONFLICT",
            f"指标键 '{payload.metric_key}' 为内置核心指标，不可重复创建，请使用 PATCH 修改配置。",
            detail={"device_id": device_id, "metric_key": payload.metric_key},
        )

    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        _require_device(session, device_id)

        existing = session.scalar(
            select(DeviceMetric).where(
                DeviceMetric.device_id == device_id,
                DeviceMetric.metric_key == payload.metric_key,
            )
        )
        if existing is not None:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"设备 '{device_id}' 已存在指标 '{payload.metric_key}'。",
                detail={"device_id": device_id, "metric_key": payload.metric_key},
            )

        non_builtin_count = int(
            session.scalar(
                select(func.count(DeviceMetric.id)).where(
                    DeviceMetric.device_id == device_id,
                    DeviceMetric.source != "builtin",
                )
            )
            or 0
        )
        if non_builtin_count >= MAX_CUSTOM_METRICS_PER_DEVICE:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"单台设备最多允许配置 {MAX_CUSTOM_METRICS_PER_DEVICE} 个扩展物模型指标。",
                detail={
                    "device_id": device_id,
                    "max_custom_metrics": MAX_CUSTOM_METRICS_PER_DEVICE,
                    "current_count": non_builtin_count,
                },
            )

        now = utc_now()
        row = DeviceMetric(
            device_id=device_id,
            metric_key=payload.metric_key,
            display_name=payload.display_name,
            unit=payload.unit,
            min_threshold=payload.min_threshold,
            max_threshold=payload.max_threshold,
            severity=payload.severity,
            enabled=payload.enabled,
            precision=payload.precision,
            visible=payload.visible,
            source="custom",
            sort_order=payload.sort_order,
            last_value=None,
            last_seen_at=None,
            created_at=now,
            updated_at=now,
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"设备 '{device_id}' 已存在指标 '{payload.metric_key}'。",
                detail={"device_id": device_id, "metric_key": payload.metric_key},
            ) from exc

        item = _row_to_metric_item(row)
        actor = auth_ctx.user.username if auth_ctx.user is not None else "system"
        _append_metric_audit(
            session,
            actor=actor,
            tool_name="create_device_metric",
            arguments={
                "device_id": device_id,
                "metric_key": payload.metric_key,
                "changed_by": actor,
                "after": _snapshot_item(item),
            },
            t0=t0,
            created_at=now,
        )
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"设备 '{device_id}' 已存在指标 '{payload.metric_key}'。",
                detail={"device_id": device_id, "metric_key": payload.metric_key},
            ) from exc
        return item


@metrics_router.patch(
    "/api/devices/{device_id}/metrics/{metric_key}",
    response_model=DeviceMetricItem,
)
def update_device_metric(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    metric_key: Annotated[str, Path(min_length=1, max_length=128)],
    payload: DeviceMetricUpdateRequest,
) -> DeviceMetricItem:
    """Update display metadata, visibility, or alert thresholds for a device metric (admin only)."""
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    t0 = time.perf_counter()

    clean_key = _validate_path_metric_key(metric_key)
    fields_set = payload.model_fields_set

    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        device = _require_device(session, device_id)
        now = utc_now()
        actor = auth_ctx.user.username if auth_ctx.user is not None else "system"

        if clean_key in BUILTIN_METRIC_SPEC_BY_KEY:
            spec = BUILTIN_METRIC_SPEC_BY_KEY[clean_key]
            latest_record = session.scalar(
                select(TelemetryRecord)
                .where(TelemetryRecord.device_id == device_id)
                .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
                .limit(1)
            )
            override = session.scalar(
                select(DeviceMetric).where(
                    DeviceMetric.device_id == device_id,
                    DeviceMetric.metric_key == clean_key,
                )
            )
            before_item = _build_builtin_item(
                device,
                clean_key,
                override=override,
                latest_record=latest_record,
            )

            next_min = (
                payload.min_threshold
                if "min_threshold" in fields_set
                else before_item.min_threshold
            )
            next_max = (
                payload.max_threshold
                if "max_threshold" in fields_set
                else before_item.max_threshold
            )

            # Core threshold constraints & synchronization with Device table (single source of truth)
            if clean_key in ("temperature", "vibration", "current"):
                if "min_threshold" in fields_set and payload.min_threshold is not None:
                    raise ApiServiceError(
                        422,
                        "VALIDATION_ERROR",
                        f"内置核心指标 '{clean_key}' 仅支持上限阈值，不支持设置下限阈值 min_threshold。",
                        detail={
                            "device_id": device_id,
                            "metric_key": clean_key,
                            "field": "min_threshold",
                        },
                    )
                next_min = None
                if "max_threshold" in fields_set:
                    if next_max is None:
                        raise ApiServiceError(
                            422,
                            "VALIDATION_ERROR",
                            f"内置核心指标 '{clean_key}' 的上限阈值不允许置空。",
                            detail={"device_id": device_id, "metric_key": clean_key},
                        )
                    upper_limit = _BUILTIN_MAX_LIMITS[clean_key]
                    if next_max <= 0.0 or next_max > upper_limit:
                        raise ApiServiceError(
                            422,
                            "VALIDATION_ERROR",
                            f"内置指标 '{clean_key}' 上限阈值必须在 (0, {upper_limit}] 范围内。",
                            detail={"metric_key": clean_key, "max_threshold": next_max},
                        )
            else:  # rpm
                if next_min is not None and (next_min < 0.0 or next_min > 30000.0):
                    raise ApiServiceError(
                        422,
                        "VALIDATION_ERROR",
                        "转速下限阈值必须在 [0, 30000] 范围内。",
                        detail={"metric_key": "rpm", "min_threshold": next_min},
                    )
                if next_max is not None and (next_max <= 0.0 or next_max > 30000.0):
                    raise ApiServiceError(
                        422,
                        "VALIDATION_ERROR",
                        "转速上限阈值必须在 (0, 30000] 范围内。",
                        detail={"metric_key": "rpm", "max_threshold": next_max},
                    )
                if next_min is not None and next_max is not None and next_min >= next_max:
                    raise ApiServiceError(
                        422,
                        "VALIDATION_ERROR",
                        "min_threshold must be strictly less than max_threshold.",
                        detail={"min_threshold": next_min, "max_threshold": next_max},
                    )

            # Sync device columns for single source of truth
            device_threshold_changed = False
            if clean_key == "temperature" and "max_threshold" in fields_set and next_max is not None:
                device.temp_threshold = next_max
                device_threshold_changed = True
            elif clean_key == "vibration" and "max_threshold" in fields_set and next_max is not None:
                device.vibration_threshold = next_max
                device_threshold_changed = True
            elif clean_key == "current" and "max_threshold" in fields_set and next_max is not None:
                device.current_threshold = next_max
                device_threshold_changed = True
            elif clean_key == "rpm":
                if "min_threshold" in fields_set:
                    device.rpm_min_threshold = next_min
                    device_threshold_changed = True
                if "max_threshold" in fields_set:
                    device.rpm_max_threshold = next_max
                    device_threshold_changed = True

            if device_threshold_changed:
                device.updated_at = now

            if override is None:
                candidate_override = DeviceMetric(
                    device_id=device_id,
                    metric_key=clean_key,
                    display_name=(
                        payload.display_name
                        if payload.display_name is not None
                        else spec.display_name
                    ),
                    unit=payload.unit if payload.unit is not None else spec.unit,
                    min_threshold=next_min,
                    max_threshold=next_max,
                    severity=payload.severity if payload.severity is not None else "warning",
                    enabled=payload.enabled if payload.enabled is not None else True,
                    precision=payload.precision if payload.precision is not None else spec.precision,
                    visible=payload.visible if payload.visible is not None else True,
                    source="builtin",
                    sort_order=(
                        payload.sort_order if payload.sort_order is not None else spec.sort_order
                    ),
                    last_value=before_item.last_value,
                    last_seen_at=before_item.last_seen_at,
                    created_at=now,
                    updated_at=now,
                )
                try:
                    with session.begin_nested():
                        session.add(candidate_override)
                        session.flush()
                    override = candidate_override
                except IntegrityError:
                    override = session.scalar(
                        select(DeviceMetric).where(
                            DeviceMetric.device_id == device_id,
                            DeviceMetric.metric_key == clean_key,
                        )
                    )
                    if override is None:
                        raise
                    if payload.display_name is not None:
                        override.display_name = payload.display_name
                    if payload.unit is not None:
                        override.unit = payload.unit
                    override.min_threshold = next_min
                    override.max_threshold = next_max
                    if payload.severity is not None:
                        override.severity = payload.severity
                    if payload.enabled is not None:
                        override.enabled = payload.enabled
                    if payload.precision is not None:
                        override.precision = payload.precision
                    if payload.visible is not None:
                        override.visible = payload.visible
                    if payload.sort_order is not None:
                        override.sort_order = payload.sort_order
                    override.updated_at = now
            else:
                if payload.display_name is not None:
                    override.display_name = payload.display_name
                if payload.unit is not None:
                    override.unit = payload.unit
                override.min_threshold = next_min
                override.max_threshold = next_max
                if payload.severity is not None:
                    override.severity = payload.severity
                if payload.enabled is not None:
                    override.enabled = payload.enabled
                if payload.precision is not None:
                    override.precision = payload.precision
                if payload.visible is not None:
                    override.visible = payload.visible
                if payload.sort_order is not None:
                    override.sort_order = payload.sort_order
                override.updated_at = now

            session.flush()
            after_item = _build_builtin_item(
                device,
                clean_key,
                override=override,
                latest_record=latest_record,
            )
            _append_metric_audit(
                session,
                actor=actor,
                tool_name="update_device_metric",
                arguments={
                    "device_id": device_id,
                    "metric_key": clean_key,
                    "changed_by": actor,
                    "before": _snapshot_item(before_item),
                    "after": _snapshot_item(after_item),
                },
                t0=t0,
                created_at=now,
            )
            session.commit()
            return after_item

        # Custom / auto-discovered extension metric
        row = session.scalar(
            select(DeviceMetric).where(
                DeviceMetric.device_id == device_id,
                DeviceMetric.metric_key == clean_key,
            )
        )
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Metric '{clean_key}' not found for device '{device_id}'.",
                detail={"device_id": device_id, "metric_key": clean_key},
            )

        before_item = _row_to_metric_item(row)
        next_min = payload.min_threshold if "min_threshold" in fields_set else row.min_threshold
        next_max = payload.max_threshold if "max_threshold" in fields_set else row.max_threshold
        if next_min is not None and next_max is not None and next_min >= next_max:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "min_threshold must be strictly less than max_threshold.",
                detail={"min_threshold": next_min, "max_threshold": next_max},
            )

        if payload.display_name is not None:
            row.display_name = payload.display_name
        if payload.unit is not None:
            row.unit = payload.unit
        if "min_threshold" in fields_set:
            row.min_threshold = next_min
        if "max_threshold" in fields_set:
            row.max_threshold = next_max
        if payload.severity is not None:
            row.severity = payload.severity
        if payload.enabled is not None:
            row.enabled = payload.enabled
        if payload.precision is not None:
            row.precision = payload.precision
        if payload.visible is not None:
            row.visible = payload.visible
        if payload.sort_order is not None:
            row.sort_order = payload.sort_order

        # Promote auto-discovered metrics to custom once an admin actively configures them
        if row.source == "discovered" and (fields_set & _DISCOVERED_UPGRADE_FIELDS):
            row.source = "custom"
        row.updated_at = now
        session.flush()

        after_item = _row_to_metric_item(row)
        _append_metric_audit(
            session,
            actor=actor,
            tool_name="update_device_metric",
            arguments={
                "device_id": device_id,
                "metric_key": clean_key,
                "changed_by": actor,
                "before": _snapshot_item(before_item),
                "after": _snapshot_item(after_item),
            },
            t0=t0,
            created_at=now,
        )
        session.commit()
        return after_item


@metrics_router.delete(
    "/api/devices/{device_id}/metrics/{metric_key}",
    response_model=DeviceMetricDeleteResponse,
)
def delete_device_metric(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    metric_key: Annotated[str, Path(min_length=1, max_length=128)],
) -> DeviceMetricDeleteResponse:
    """Delete a custom or auto-discovered thing-model metric (admin only; built-in metrics 409)."""
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    t0 = time.perf_counter()

    clean_key = _validate_path_metric_key(metric_key)

    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        _require_device(session, device_id)

        if clean_key in BUILTIN_METRIC_SPEC_BY_KEY:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"内置核心指标 '{clean_key}' 不可删除，可通过 PATCH 设置 visible=false 隐藏展示。",
                detail={"device_id": device_id, "metric_key": clean_key},
            )

        row = session.scalar(
            select(DeviceMetric).where(
                DeviceMetric.device_id == device_id,
                DeviceMetric.metric_key == clean_key,
            )
        )
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Metric '{clean_key}' not found for device '{device_id}'.",
                detail={"device_id": device_id, "metric_key": clean_key},
            )

        deleted_snapshot = _snapshot_item(_row_to_metric_item(row))
        now = utc_now()
        actor = auth_ctx.user.username if auth_ctx.user is not None else "system"
        session.delete(row)
        _append_metric_audit(
            session,
            actor=actor,
            tool_name="delete_device_metric",
            arguments={
                "device_id": device_id,
                "metric_key": clean_key,
                "changed_by": actor,
                "deleted": deleted_snapshot,
            },
            t0=t0,
            created_at=now,
        )
        session.commit()

    return DeviceMetricDeleteResponse(
        ok=True,
        device_id=device_id,
        deleted_metric_key=clean_key,
    )


__all__ = ["build_device_metric_rules", "metrics_router"]
