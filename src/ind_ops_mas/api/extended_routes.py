"""Extended REST API routes: Auth/RBAC, User Management, Production Lines, Devices & Unified Ingest."""

from __future__ import annotations

import ipaddress
import json
import re
import shlex
import time
import urllib.parse
from collections.abc import Sequence
from typing import Annotated, Any, Final, Literal, cast
from uuid import uuid4

import anyio
from fastapi import APIRouter, Path, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from ind_ops_mas.api.auth import (
    create_user_session,
    extract_device_token,
    resolve_auth_context,
)
from ind_ops_mas.api.metrics_routes import build_device_metric_rules
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    MAX_HTTP_TELEMETRY_BODY_BYTES,
    AuthMeResponse,
    DeviceConnectionResponse,
    DeviceCreatedResponse,
    DeviceCreateRequest,
    DeviceDeleteResponse,
    DeviceItem,
    DeviceMetricRuleInput,
    DeviceMetricRuleItem,
    DeviceProtocol,
    DeviceTokenRotateResponse,
    DeviceUpdateRequest,
    HttpPullNowResponse,
    HttpTelemetryIngestRequest,
    HttpTelemetryIngestResponse,
    IngestStatusResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    MqttBrokerMode,
    ProductionLineCreateRequest,
    ProductionLineDeleteResponse,
    ProductionLineItem,
    ProductionLineListResponse,
    PublicEndpointSource,
    PublicIngestEndpointsResponse,
    PublicIngestEndpointsUpdateRequest,
    UserCreateRequest,
    UserDeleteResponse,
    UserItem,
    UserListResponse,
    UserUpdateRequest,
)
from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertStatus,
    DeviceStatus,
    utc_now,
)
from ind_ops_mas.db.models import (
    Alert,
    AuditLog,
    Device,
    DeviceMetric,
    PlatformIngestConfig,
    ProductionLine,
    TelemetryRecord,
    User,
    UserSession,
)
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.mqtt.ingestor import (
    MqttTelemetryIngestor,
    default_thresholds_for_device_type,
)
from ind_ops_mas.mqtt.live_stream import prune_telemetry_history
from ind_ops_mas.security import (
    SsrfValidationError,
    UserRole,
    constant_time_equals,
    decrypt_headers_dict,
    encrypt_headers_dict,
    encrypt_secret,
    generate_ingest_token,
    hash_password,
    mask_headers_for_display,
    merge_masked_headers,
    permissions_for_role,
    resolve_master_key,
    validate_safe_http_url,
    validate_safe_network_target,
    validate_strict_network_hostname,
    verify_password,
)
from ind_ops_mas.thing_model import (
    BUILTIN_METRIC_KEYS,
    BUILTIN_METRIC_SPEC_BY_KEY,
    MAX_CUSTOM_METRICS_PER_DEVICE,
)

extended_router = APIRouter()

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_ADMIN_OR_OPERATOR: tuple[UserRole, ...] = (UserRole.ADMIN, UserRole.OPERATOR)
_THRESHOLD_FIELDS: Final[tuple[str, ...]] = (
    "temp_threshold",
    "vibration_threshold",
    "current_threshold",
    "rpm_min_threshold",
    "rpm_max_threshold",
)
_THRESHOLD_FORBIDDEN_MESSAGE: Final[str] = (
    "修改设备告警阈值仅限系统管理员操作，请联系管理员进行变更。"
)


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _user_to_item(user: User) -> UserItem:
    return UserItem(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        role=UserRole(user.role),
        is_active=bool(user.is_active),
        created_at=user.created_at,
    )


def _master_key(runtime: ApiRuntime) -> bytes:
    return resolve_master_key(
        secret_key=runtime.settings.secret_key,
        key_file=runtime.settings.local_key_path,
    )


def _normalize_device_protocol(raw: str | None) -> DeviceProtocol:
    lowered = (raw or "mqtt").strip().lower()
    if lowered == "http":
        return "http"
    if lowered == "http_pull":
        return "http_pull"
    return "mqtt"


def _normalize_mqtt_broker_mode(raw: str | None) -> MqttBrokerMode:
    return "custom" if (raw or "platform").strip().lower() == "custom" else "platform"


def _load_masked_pull_headers(dev: Device, runtime: ApiRuntime) -> dict[str, str]:
    raw_json = (dev.http_pull_headers_json or "").strip()
    if not raw_json or raw_json == "{}":
        return {}
    try:
        parsed = json.loads(raw_json)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    try:
        decrypted = decrypt_headers_dict(parsed, master_key=_master_key(runtime))
    except ValueError:
        # If local master key rotated, return safe masks without crashing device listing
        return {str(k): "••••" for k in parsed}
    return mask_headers_for_display(decrypted)


def _load_decrypted_pull_headers(dev: Device, runtime: ApiRuntime) -> dict[str, str]:
    raw_json = (dev.http_pull_headers_json or "").strip()
    if not raw_json or raw_json == "{}":
        return {}
    try:
        parsed = json.loads(raw_json)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return decrypt_headers_dict(parsed, master_key=_master_key(runtime))


def _snapshot_rule_item(rule: DeviceMetricRuleItem) -> dict[str, Any]:
    return {
        "metric_key": rule.metric_key,
        "label": rule.label,
        "unit": rule.unit,
        "min_threshold": rule.min_threshold,
        "max_threshold": rule.max_threshold,
        "severity": rule.severity,
        "enabled": rule.enabled,
        "is_builtin": rule.is_builtin,
        "precision": rule.precision,
        "visible": rule.visible,
        "source": rule.source,
    }


def _compute_metric_rules_diff(
    before: Sequence[DeviceMetricRuleItem],
    after: Sequence[DeviceMetricRuleItem],
) -> dict[str, Any]:
    before_map = {r.metric_key: _snapshot_rule_item(r) for r in before}
    after_map = {r.metric_key: _snapshot_rule_item(r) for r in after}
    added: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []

    for key, after_snap in after_map.items():
        if key not in before_map:
            added.append(after_snap)
        elif before_map[key] != after_snap:
            updated.append({"metric_key": key, "old": before_map[key], "new": after_snap})

    for key, before_snap in before_map.items():
        if key not in after_map:
            removed.append(before_snap)

    return {
        "added": added,
        "updated": updated,
        "removed": removed,
    }


def _apply_device_metric_rules(
    session: Session,
    device: Device,
    rules: Sequence[DeviceMetricRuleInput],
    *,
    now: Any,
    explicit_legacy_fields: frozenset[str] = frozenset(),
) -> list[DeviceMetric]:
    """Reconcile ``device_metrics`` rows with ``rules`` and sync built-in core columns.

    All merged min/max threshold invariants and custom-metric caps are validated
    upfront BEFORE mutating ORM rows or calling ``session.flush()`` so invalid
    combinations fail cleanly with HTTP 422 rather than SQLite IntegrityError 500.
    """
    non_builtin_count = sum(
        1 for rule in rules if rule.metric_key not in BUILTIN_METRIC_SPEC_BY_KEY
    )
    if non_builtin_count > MAX_CUSTOM_METRICS_PER_DEVICE:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            f"单台设备最多允许配置 {MAX_CUSTOM_METRICS_PER_DEVICE} 个非内置自定义指标规则。",
            detail={
                "device_id": device.device_id,
                "max_custom_metrics": MAX_CUSTOM_METRICS_PER_DEVICE,
                "custom_count": non_builtin_count,
            },
        )

    existing_rows = list(
        session.scalars(
            select(DeviceMetric).where(DeviceMetric.device_id == device.device_id)
        ).all()
    )
    existing_by_key = {row.metric_key: row for row in existing_rows}
    submitted_by_key = {rule.metric_key: rule for rule in rules}

    # Pre-flight resolution & validation of merged min/max bounds BEFORE any DB mutation/flush
    resolved_bounds: dict[str, tuple[float | None, float | None]] = {}
    for rule in rules:
        key = rule.metric_key
        if key == "temperature":
            eff_min = rule.min_threshold
            eff_max = (
                float(device.temp_threshold)
                if "temp_threshold" in explicit_legacy_fields
                else rule.max_threshold
            )
        elif key == "vibration":
            eff_min = rule.min_threshold
            eff_max = (
                float(device.vibration_threshold)
                if "vibration_threshold" in explicit_legacy_fields
                else rule.max_threshold
            )
        elif key == "current":
            eff_min = rule.min_threshold
            eff_max = (
                float(device.current_threshold)
                if "current_threshold" in explicit_legacy_fields
                else rule.max_threshold
            )
        elif key == "rpm":
            eff_min = (
                device.rpm_min_threshold
                if "rpm_min_threshold" in explicit_legacy_fields
                else rule.min_threshold
            )
            eff_max = (
                device.rpm_max_threshold
                if "rpm_max_threshold" in explicit_legacy_fields
                else rule.max_threshold
            )
        else:
            eff_min = rule.min_threshold
            eff_max = rule.max_threshold

        if eff_min is not None and eff_max is not None and eff_min >= eff_max:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"指标 '{key}' 合并后的下限阈值 ({eff_min}) 必须严格小于上限阈值 ({eff_max})。",
                detail={
                    "device_id": device.device_id,
                    "metric_key": key,
                    "min_threshold": eff_min,
                    "max_threshold": eff_max,
                },
            )
        resolved_bounds[key] = (eff_min, eff_max)

    # 1. Upsert all submitted rules & sync built-in columns on `devices`
    for idx, rule in enumerate(rules):
        key = rule.metric_key
        existing = existing_by_key.get(key)
        is_builtin = key in BUILTIN_METRIC_SPEC_BY_KEY
        synced_min, synced_max = resolved_bounds[key]

        if is_builtin:
            spec = BUILTIN_METRIC_SPEC_BY_KEY[key]
            # Keep non-null legacy `devices.<core>_threshold` in sync when a new max is provided;
            # when `rule.max_threshold is None`, leave legacy column untouched while faithfully
            # persisting `device_metrics.max_threshold = None`.
            if (
                key == "temperature"
                and "temp_threshold" not in explicit_legacy_fields
                and synced_max is not None
            ):
                device.temp_threshold = float(synced_max)
            elif (
                key == "vibration"
                and "vibration_threshold" not in explicit_legacy_fields
                and synced_max is not None
            ):
                device.vibration_threshold = float(synced_max)
            elif (
                key == "current"
                and "current_threshold" not in explicit_legacy_fields
                and synced_max is not None
            ):
                device.current_threshold = float(synced_max)
            elif key == "rpm":
                if "rpm_min_threshold" not in explicit_legacy_fields:
                    device.rpm_min_threshold = synced_min
                if "rpm_max_threshold" not in explicit_legacy_fields:
                    device.rpm_max_threshold = synced_max

            next_visible = (
                bool(rule.visible)
                if rule.visible is not None
                else bool(rule.enabled)
            )
            next_sort = (
                int(rule.sort_order)
                if rule.sort_order is not None
                else (int(existing.sort_order) if existing is not None else spec.sort_order)
            )
            if existing is None:
                row = DeviceMetric(
                    device_id=device.device_id,
                    metric_key=key,
                    display_name=rule.label,
                    unit=rule.unit,
                    min_threshold=synced_min,
                    max_threshold=synced_max,
                    severity=rule.severity,
                    enabled=bool(rule.enabled),
                    precision=int(rule.precision),
                    visible=next_visible,
                    source="builtin",
                    sort_order=next_sort,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                existing_by_key[key] = row
            else:
                existing.display_name = rule.label
                existing.unit = rule.unit
                existing.min_threshold = synced_min
                existing.max_threshold = synced_max
                existing.severity = rule.severity
                existing.enabled = bool(rule.enabled)
                existing.precision = int(rule.precision)
                existing.visible = next_visible
                existing.sort_order = next_sort
                existing.updated_at = now
        else:
            next_visible = (
                bool(rule.visible)
                if rule.visible is not None
                else (bool(existing.visible) if existing is not None else True)
            )
            next_sort = (
                int(rule.sort_order)
                if rule.sort_order is not None
                else (int(existing.sort_order) if existing is not None else 100 + idx * 10)
            )
            if existing is None:
                row = DeviceMetric(
                    device_id=device.device_id,
                    metric_key=key,
                    display_name=rule.label,
                    unit=rule.unit,
                    min_threshold=synced_min,
                    max_threshold=synced_max,
                    severity=rule.severity,
                    enabled=bool(rule.enabled),
                    precision=int(rule.precision),
                    visible=next_visible,
                    source="custom",
                    sort_order=next_sort,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                existing_by_key[key] = row
            else:
                existing.display_name = rule.label
                existing.unit = rule.unit
                existing.min_threshold = synced_min
                existing.max_threshold = synced_max
                existing.severity = rule.severity
                existing.enabled = bool(rule.enabled)
                existing.precision = int(rule.precision)
                existing.visible = next_visible
                existing.source = "custom"
                existing.sort_order = next_sort
                existing.updated_at = now

    # 2. Omitted built-in core metrics -> explicitly mark disabled & hidden (avoid false alarms)
    for core_key, spec in BUILTIN_METRIC_SPEC_BY_KEY.items():
        if core_key in submitted_by_key:
            continue
        existing = existing_by_key.get(core_key)
        dev_max: float | None
        dev_min: float | None = None
        if core_key == "temperature":
            dev_max = float(device.temp_threshold)
        elif core_key == "vibration":
            dev_max = float(device.vibration_threshold)
        elif core_key == "current":
            dev_max = float(device.current_threshold)
        else:
            dev_min = device.rpm_min_threshold
            dev_max = device.rpm_max_threshold

        if existing is None:
            row = DeviceMetric(
                device_id=device.device_id,
                metric_key=core_key,
                display_name=spec.display_name,
                unit=spec.unit,
                min_threshold=dev_min,
                max_threshold=dev_max,
                severity="warning",
                enabled=False,
                precision=spec.precision,
                visible=False,
                source="builtin",
                sort_order=spec.sort_order,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            existing_by_key[core_key] = row
        else:
            existing.enabled = False
            existing.visible = False
            existing.updated_at = now

    # 3. Omitted non-builtin rules -> delete cleanly
    for key, row in list(existing_by_key.items()):
        if key not in BUILTIN_METRIC_SPEC_BY_KEY and key not in submitted_by_key:
            session.delete(row)
            existing_by_key.pop(key, None)

    session.flush()
    return list(
        session.scalars(
            select(DeviceMetric).where(DeviceMetric.device_id == device.device_id)
        ).all()
    )


def device_to_item(
    dev: Device,
    *,
    runtime: ApiRuntime,
    latest_health_score: float | None = None,
    metric_rows: Sequence[DeviceMetric] | None = None,
) -> DeviceItem:
    proto = _normalize_device_protocol(dev.protocol)
    broker_mode = _normalize_mqtt_broker_mode(dev.mqtt_broker_mode)
    ext_status = (
        runtime.external_mqtt_manager.get_device_status(dev.device_id)
        if proto == "mqtt" and broker_mode == "custom"
        else None
    )
    pull_status = (
        runtime.http_pull_poller.get_device_status(dev.device_id)
        if proto == "http_pull"
        else None
    )
    return DeviceItem(
        device_id=dev.device_id,
        name=dev.name,
        line_id=dev.line_id,
        device_type=dev.device_type,
        status=DeviceStatus(dev.status),
        protocol=proto,
        mqtt_topic=dev.mqtt_topic or f"factory/{dev.line_id}/{dev.device_id}/telemetry",
        mqtt_broker_mode=broker_mode,
        mqtt_broker_host=dev.mqtt_broker_host,
        mqtt_broker_port=dev.mqtt_broker_port,
        mqtt_use_tls=bool(dev.mqtt_use_tls),
        mqtt_username=dev.mqtt_username,
        has_mqtt_password=bool(dev.mqtt_password and dev.mqtt_password.strip()),
        external_mqtt_status=ext_status.status if ext_status is not None else None,
        external_mqtt_error=ext_status.last_error if ext_status is not None else None,
        http_pull_url=dev.http_pull_url,
        http_pull_interval_sec=int(dev.http_pull_interval_sec or 5),
        http_pull_headers=_load_masked_pull_headers(dev, runtime),
        http_pull_last_at=pull_status.last_pull_at if pull_status is not None else None,
        http_pull_last_status_code=(
            pull_status.last_status_code if pull_status is not None else None
        ),
        http_pull_last_latency_ms=(
            pull_status.last_latency_ms if pull_status is not None else None
        ),
        http_pull_last_ok=pull_status.last_ok if pull_status is not None else None,
        http_pull_last_error=pull_status.last_error if pull_status is not None else None,
        simulator_enabled=bool(dev.simulator_enabled) and proto != "http_pull",
        temp_threshold=dev.temp_threshold,
        vibration_threshold=dev.vibration_threshold,
        current_threshold=dev.current_threshold,
        rpm_min_threshold=dev.rpm_min_threshold,
        rpm_max_threshold=dev.rpm_max_threshold,
        metric_rules=build_device_metric_rules(dev, metric_rows),
        latest_health_score=latest_health_score,
        updated_at=dev.updated_at,
    )


def _device_to_item(
    dev: Device,
    *,
    runtime: ApiRuntime,
    latest_health_score: float | None = None,
    metric_rows: Sequence[DeviceMetric] | None = None,
) -> DeviceItem:
    return device_to_item(
        dev,
        runtime=runtime,
        latest_health_score=latest_health_score,
        metric_rows=metric_rows,
    )


_HOSTNAME_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
)


def _validate_strict_host(raw_host: str) -> str | None:
    """Validate a single Host / X-Forwarded-Host header value strictly (no multi-value/path/query/fragment)."""
    if not raw_host:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_host):
        return None
    if any(bad in raw_host for bad in (",", "/", "\\", "?", "#", "@")):
        return None
    if raw_host.endswith(":"):
        return None

    try:
        parsed = urllib.parse.urlsplit(f"http://{raw_host}")
    except ValueError:
        return None

    if (
        parsed.scheme != "http"
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or parsed.netloc != raw_host
    ):
        return None

    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None

    hostname = parsed.hostname
    if not hostname:
        return None

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if isinstance(ip_obj, ipaddress.IPv6Address) and not raw_host.startswith("["):
            return None
        return raw_host

    if len(hostname) > 253:
        return None
    labels = hostname.split(".")
    if any(not _HOSTNAME_LABEL_RE.fullmatch(label) for label in labels):
        return None
    return raw_host


def _normalize_public_base_url(raw_url: str) -> str | None:
    """Validate and normalize an explicitly configured public_base_url."""
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None:
        return None
    valid_host = _validate_strict_host(parsed.netloc)
    if valid_host is None:
        return None
    path = parsed.path.rstrip("/")
    return f"{scheme}://{valid_host}{path}"


def _is_trusted_proxy(request: Request, runtime: ApiRuntime) -> bool:
    """Return True only when request.client.host matches configured trusted_proxy_hosts."""
    client = request.client
    if client is None or not client.host:
        return False
    client_host = client.host.strip().lower()
    if not client_host:
        return False

    trusted_entries = runtime.settings.trusted_proxy_host_entries
    if not trusted_entries:
        return False

    if client_host in trusted_entries:
        return True

    try:
        client_ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    if isinstance(client_ip, ipaddress.IPv6Address) and client_ip.ipv4_mapped is not None:
        client_ip = client_ip.ipv4_mapped

    for entry in trusted_entries:
        if "/" in entry:
            try:
                net = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                continue
            if client_ip.version == net.version and client_ip in net:
                return True
        else:
            try:
                trusted_ip = ipaddress.ip_address(entry)
            except ValueError:
                continue
            if isinstance(trusted_ip, ipaddress.IPv6Address) and trusted_ip.ipv4_mapped is not None:
                trusted_ip = trusted_ip.ipv4_mapped
            if client_ip == trusted_ip:
                return True
    return False


def _load_platform_ingest_config(session: Session) -> PlatformIngestConfig | None:
    return session.scalar(
        select(PlatformIngestConfig).where(PlatformIngestConfig.config_id == "default")
    )


def _resolve_public_endpoints_response(
    request: Request,
    runtime: ApiRuntime,
    row: PlatformIngestConfig | None,
) -> PublicIngestEndpointsResponse:
    stats = runtime.ingest_stats.snapshot()
    default_http = _resolve_external_base_url(request, runtime, db_config=None)
    default_mqtt_host = str(stats["mqtt_host"])
    default_mqtt_port = int(stats["mqtt_port"])

    custom_http = (
        _normalize_public_base_url(row.public_http_base_url)
        if row is not None and row.public_http_base_url
        else None
    )
    custom_mqtt_host = (
        row.public_mqtt_host.strip()
        if row is not None and row.public_mqtt_host and row.public_mqtt_host.strip()
        else None
    )
    custom_mqtt_port = (
        int(row.public_mqtt_port)
        if row is not None and row.public_mqtt_port is not None
        else None
    )
    custom_mqtt_tls = bool(row.public_mqtt_use_tls) if row is not None else False

    has_custom = any(
        (
            custom_http is not None,
            custom_mqtt_host is not None,
            custom_mqtt_port is not None,
            custom_mqtt_tls,
        )
    )
    has_env_public = _normalize_public_base_url(runtime.settings.public_base_url) is not None
    source: PublicEndpointSource = (
        "custom" if has_custom else ("env" if has_env_public else "default")
    )

    eff_mqtt_port = (
        custom_mqtt_port
        if custom_mqtt_port is not None
        else (8883 if custom_mqtt_tls and custom_mqtt_host else default_mqtt_port)
    )

    return PublicIngestEndpointsResponse(
        public_http_base_url=custom_http,
        public_mqtt_host=custom_mqtt_host,
        public_mqtt_port=custom_mqtt_port,
        public_mqtt_use_tls=custom_mqtt_tls,
        effective_http_base_url=custom_http or default_http,
        effective_mqtt_host=custom_mqtt_host or default_mqtt_host,
        effective_mqtt_port=eff_mqtt_port,
        effective_mqtt_use_tls=custom_mqtt_tls,
        source=source,
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
    )


def _resolve_external_base_url(
    request: Request,
    runtime: ApiRuntime,
    *,
    db_config: PlatformIngestConfig | None = None,
) -> str:
    """Resolve external base URL: DB public endpoint -> env public_base_url -> trusted proxy."""
    if db_config is not None and db_config.public_http_base_url:
        db_public = _normalize_public_base_url(db_config.public_http_base_url)
        if db_public is not None:
            return db_public

    configured_public = _normalize_public_base_url(runtime.settings.public_base_url)
    if configured_public is not None:
        return configured_public

    forwarded_proto = ""
    forwarded_host: str | None = None
    if _is_trusted_proxy(request, runtime):
        raw_proto = request.headers.get("x-forwarded-proto", "").strip().lower()
        if raw_proto in ("http", "https"):
            forwarded_proto = raw_proto
        raw_host = request.headers.get("x-forwarded-host", "")
        forwarded_host = _validate_strict_host(raw_host)

    base_url = str(request.base_url).rstrip("/")
    if base_url and not base_url.startswith("http://testserver"):
        parsed = urllib.parse.urlsplit(base_url)
        scheme = forwarded_proto or parsed.scheme or "http"
        netloc = forwarded_host or parsed.netloc
        return f"{scheme}://{netloc}".rstrip("/")

    if forwarded_host is not None:
        scheme = forwarded_proto or "http"
        return f"{scheme}://{forwarded_host}".rstrip("/")

    api_host = runtime.settings.api_host
    if api_host in ("0.0.0.0", "::", ""):
        api_host = "127.0.0.1"
    scheme = forwarded_proto or "http"
    return f"{scheme}://{api_host}:{runtime.settings.api_port}"


def _build_device_connection(
    request: Request,
    runtime: ApiRuntime,
    dev: Device,
    *,
    session: Session | None = None,
) -> DeviceConnectionResponse:
    if session is not None:
        db_cfg = _load_platform_ingest_config(session)
    else:
        with runtime.session_factory() as tmp_session:
            db_cfg = _load_platform_ingest_config(tmp_session)

    endpoints = _resolve_public_endpoints_response(request, runtime, db_cfg)
    base_url = endpoints.effective_http_base_url
    http_url = f"{base_url}/api/ingest/http/{dev.device_id}"

    proto = _normalize_device_protocol(dev.protocol)
    broker_mode = _normalize_mqtt_broker_mode(dev.mqtt_broker_mode)
    mqtt_topic = (
        dev.mqtt_topic
        or f"{runtime.settings.mqtt_topic_prefix}/{dev.line_id}/{dev.device_id}/telemetry"
    )
    has_mqtt_password = bool(dev.mqtt_password and dev.mqtt_password.strip())

    if proto == "mqtt" and broker_mode == "custom" and dev.mqtt_broker_host:
        mqtt_host = dev.mqtt_broker_host.strip()
        mqtt_use_tls = bool(dev.mqtt_use_tls)
        mqtt_port = (
            int(dev.mqtt_broker_port)
            if dev.mqtt_broker_port is not None
            else (8883 if mqtt_use_tls else 1883)
        )
        mqtt_username = dev.mqtt_username
    else:
        mqtt_host = endpoints.effective_mqtt_host
        mqtt_port = endpoints.effective_mqtt_port
        mqtt_use_tls = endpoints.effective_mqtt_use_tls
        mqtt_username = None

    sample_payload = {
        "temperature": 68.5,
        "vibration": 3.4,
        "current": 26.2,
        "rpm": 2800.0,
    }
    sample_json = json.dumps(sample_payload)
    curl_example = (
        f"curl -X POST {shlex.quote(http_url)} "
        f"-H {shlex.quote('Content-Type: application/json')} "
        f"-H {shlex.quote(f'X-Device-Token: {dev.ingest_token}')} "
        f"-d {shlex.quote(sample_json)}"
    )
    python_http_example = (
        "import json, urllib.request\n"
        f"url = {json.dumps(http_url)}\n"
        f"payload = json.dumps({sample_json}).encode('utf-8')\n"
        "req = urllib.request.Request(\n"
        "    url,\n"
        "    data=payload,\n"
        f"    headers={{'Content-Type': 'application/json', 'X-Device-Token': {json.dumps(dev.ingest_token)}}},\n"
        "    method='POST',\n"
        ")\n"
        "with urllib.request.urlopen(req, timeout=5) as resp:\n"
        "    print(resp.status, resp.read().decode())"
    )
    mqtt_cmd_parts = [
        "mosquitto_pub",
        f"-h {shlex.quote(mqtt_host)}",
        f"-p {mqtt_port}",
    ]
    if mqtt_use_tls:
        mqtt_cmd_parts.append("--capath /etc/ssl/certs")
    if mqtt_username:
        mqtt_cmd_parts.append(f"-u {shlex.quote(mqtt_username)}")
    if proto == "mqtt" and broker_mode == "custom" and has_mqtt_password:
        mqtt_cmd_parts.append("-P '<MQTT_PASSWORD>'")
    mqtt_cmd_parts.append(f"-t {shlex.quote(mqtt_topic)}")
    mqtt_cmd_parts.append(f"-m {shlex.quote(sample_json)}")
    mqtt_example = " ".join(mqtt_cmd_parts)

    ext_status = (
        runtime.external_mqtt_manager.get_device_status(dev.device_id)
        if proto == "mqtt" and broker_mode == "custom"
        else None
    )
    pull_status = (
        runtime.http_pull_poller.get_device_status(dev.device_id)
        if proto == "http_pull"
        else None
    )

    return DeviceConnectionResponse(
        device_id=dev.device_id,
        line_id=dev.line_id,
        protocol=proto,
        http_ingest_url=http_url,
        ingest_token=dev.ingest_token,
        mqtt_host=mqtt_host,
        mqtt_port=mqtt_port,
        mqtt_topic=mqtt_topic,
        mqtt_broker_mode=broker_mode,
        mqtt_use_tls=mqtt_use_tls,
        mqtt_username=mqtt_username,
        has_mqtt_password=has_mqtt_password,
        external_mqtt_status=ext_status.status if ext_status is not None else None,
        external_mqtt_error=ext_status.last_error if ext_status is not None else None,
        http_pull_url=dev.http_pull_url,
        http_pull_interval_sec=int(dev.http_pull_interval_sec or 5),
        http_pull_headers=_load_masked_pull_headers(dev, runtime),
        http_pull_last_at=pull_status.last_pull_at if pull_status is not None else None,
        http_pull_last_status_code=(
            pull_status.last_status_code if pull_status is not None else None
        ),
        http_pull_last_latency_ms=(
            pull_status.last_latency_ms if pull_status is not None else None
        ),
        http_pull_last_ok=pull_status.last_ok if pull_status is not None else None,
        http_pull_last_error=pull_status.last_error if pull_status is not None else None,
        public_endpoints_source=endpoints.source,
        curl_example=curl_example,
        python_http_example=python_http_example,
        mqtt_example=mqtt_example,
    )


def _count_active_admins(session: Session) -> int:
    count = session.scalar(
        select(func.count(User.user_id)).where(
            User.role == UserRole.ADMIN.value,
            User.is_active.is_(True),
        )
    )
    return int(count or 0)


# ---------------------------------------------------------------------------
# 1. Authentication & Session Endpoints
# ---------------------------------------------------------------------------


@extended_router.post("/api/auth/login", response_model=LoginResponse, tags=["auth"])
def login(request: Request, payload: LoginRequest) -> LoginResponse:
    runtime = _get_runtime(request)
    username = payload.username.strip()

    with runtime.session_factory() as session:
        user = session.scalar(select(User).where(User.username == username))
        if user is None or not verify_password(payload.password, user.password_hash):
            raise ApiServiceError(
                401,
                "UNAUTHORIZED",
                "Invalid username or password.",
            )
        if not user.is_active:
            raise ApiServiceError(
                401,
                "UNAUTHORIZED",
                "User account is disabled.",
            )

        raw_token, sess_row = create_user_session(
            session,
            user,
            ttl_hours=runtime.settings.session_ttl_hours,
        )
        session.commit()

        return LoginResponse(
            token=raw_token,
            expires_at=sess_row.expires_at,
            user=_user_to_item(user),
            permissions=permissions_for_role(user.role),
        )


@extended_router.post("/api/auth/logout", response_model=LogoutResponse, tags=["auth"])
def logout(request: Request) -> LogoutResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request)

    if auth_ctx.token_hash is not None:
        with runtime.session_factory() as session:
            session.execute(
                update(UserSession)
                .where(UserSession.token_hash == auth_ctx.token_hash)
                .values(revoked=True)
            )
            session.commit()

    return LogoutResponse(ok=True, message="Session revoked successfully.")


@extended_router.get("/api/auth/me", response_model=AuthMeResponse, tags=["auth"])
def auth_me(request: Request) -> AuthMeResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request)

    if auth_ctx.user is not None:
        return AuthMeResponse(
            auth_required=runtime.settings.auth_required,
            authenticated=True,
            user=_user_to_item(auth_ctx.user),
            permissions=permissions_for_role(auth_ctx.user.role),
        )

    return AuthMeResponse(
        auth_required=runtime.settings.auth_required,
        authenticated=False,
        user=None,
        permissions=permissions_for_role(UserRole.ADMIN),
    )


# ---------------------------------------------------------------------------
# 2. User Management (Admin only)
# ---------------------------------------------------------------------------


@extended_router.get("/api/users", response_model=UserListResponse, tags=["users"])
def list_users(request: Request) -> UserListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    with runtime.session_factory() as session:
        rows = list(session.scalars(select(User).order_by(User.created_at, User.username)).all())
        items = [_user_to_item(u) for u in rows]
    return UserListResponse(users=items, total=len(items))


@extended_router.post(
    "/api/users",
    response_model=UserItem,
    status_code=status.HTTP_201_CREATED,
    tags=["users"],
)
def create_user(request: Request, payload: UserCreateRequest) -> UserItem:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    with runtime.session_factory() as session:
        existing = session.scalar(select(User).where(User.username == payload.username))
        if existing is not None:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"Username '{payload.username}' already exists.",
                detail={"username": payload.username},
            )
        user = User(
            user_id=f"user-{uuid4().hex[:10]}",
            username=payload.username,
            display_name=payload.display_name,
            role=payload.role.value,
            password_hash=hash_password(payload.password),
            is_active=payload.is_active,
            created_at=utc_now(),
        )
        session.add(user)
        session.commit()
        return _user_to_item(user)


@extended_router.patch("/api/users/{user_id}", response_model=UserItem, tags=["users"])
def update_user(
    request: Request,
    user_id: Annotated[str, Path(min_length=3, max_length=64)],
    payload: UserUpdateRequest,
) -> UserItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    if auth_ctx.user is not None and auth_ctx.user.user_id == user_id:
        if payload.is_active is False:
            raise ApiServiceError(
                409,
                "CONFLICT",
                "Cannot disable your own currently logged-in account.",
                detail={"user_id": user_id},
            )
        if payload.role is not None and payload.role != UserRole.ADMIN:
            raise ApiServiceError(
                409,
                "CONFLICT",
                "Cannot demote your own currently logged-in admin account.",
                detail={"user_id": user_id},
            )

    with runtime.session_factory() as session:
        user = session.scalar(select(User).where(User.user_id == user_id))
        if user is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"User '{user_id}' not found.",
                detail={"user_id": user_id},
            )

        was_active_admin = user.role == UserRole.ADMIN.value and bool(user.is_active)
        next_role = payload.role.value if payload.role is not None else user.role
        next_active = payload.is_active if payload.is_active is not None else bool(user.is_active)
        will_be_active_admin = next_role == UserRole.ADMIN.value and next_active

        if was_active_admin and not will_be_active_admin and _count_active_admins(session) <= 1:
            raise ApiServiceError(
                409,
                "CONFLICT",
                "Cannot disable or demote the last active admin user.",
                detail={"user_id": user_id},
            )

        if payload.display_name is not None:
            user.display_name = payload.display_name
        if payload.role is not None:
            user.role = payload.role.value
        if payload.is_active is not None:
            user.is_active = payload.is_active
        revoke_sessions = False
        if payload.password is not None:
            user.password_hash = hash_password(payload.password)
            revoke_sessions = True
        if not next_active:
            revoke_sessions = True

        if revoke_sessions:
            session.execute(
                update(UserSession)
                .where(UserSession.user_id == user.user_id)
                .values(revoked=True)
            )

        session.commit()
        return _user_to_item(user)


@extended_router.delete("/api/users/{user_id}", response_model=UserDeleteResponse, tags=["users"])
def delete_user(
    request: Request,
    user_id: Annotated[str, Path(min_length=3, max_length=64)],
) -> UserDeleteResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    if auth_ctx.user is not None and auth_ctx.user.user_id == user_id:
        raise ApiServiceError(
            409,
            "CONFLICT",
            "Cannot delete your own currently logged-in account.",
            detail={"user_id": user_id},
        )

    with runtime.session_factory() as session:
        user = session.scalar(select(User).where(User.user_id == user_id))
        if user is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"User '{user_id}' not found.",
                detail={"user_id": user_id},
            )
        if (
            user.role == UserRole.ADMIN.value
            and bool(user.is_active)
            and _count_active_admins(session) <= 1
        ):
            raise ApiServiceError(
                409,
                "CONFLICT",
                "Cannot delete the last active admin user.",
                detail={"user_id": user_id},
            )

        session.delete(user)
        session.commit()

    return UserDeleteResponse(ok=True, deleted_user_id=user_id)


# ---------------------------------------------------------------------------
# 3. Production Line Management
# ---------------------------------------------------------------------------


@extended_router.get("/api/lines", response_model=ProductionLineListResponse, tags=["lines"])
def list_lines(request: Request) -> ProductionLineListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    with runtime.session_factory() as session:
        lines = list(
            session.scalars(select(ProductionLine).order_by(ProductionLine.line_id)).all()
        )
        devices = list(session.scalars(select(Device)).all())
        active_alerts = list(
            session.scalars(
                select(Alert).where(
                    Alert.status.in_((AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value))
                )
            ).all()
        )

        dev_by_line: dict[str, list[Device]] = {}
        for dev in devices:
            dev_by_line.setdefault(dev.line_id, []).append(dev)

        alert_count_by_line: dict[str, int] = {}
        for alert in active_alerts:
            alert_count_by_line[alert.line_id] = alert_count_by_line.get(alert.line_id, 0) + 1

        items: list[ProductionLineItem] = []
        for line in lines:
            line_devs = dev_by_line.get(line.line_id, [])
            online = sum(1 for d in line_devs if d.status != DeviceStatus.OFFLINE.value)
            faults = sum(
                1
                for d in line_devs
                if d.status in (DeviceStatus.WARNING.value, DeviceStatus.FAULT.value)
            )
            items.append(
                ProductionLineItem(
                    line_id=line.line_id,
                    name=line.name,
                    description=line.description,
                    location=line.location,
                    created_at=line.created_at,
                    device_count=len(line_devs),
                    online_count=online,
                    alert_count=alert_count_by_line.get(line.line_id, 0),
                    fault_count=faults,
                )
            )

    return ProductionLineListResponse(lines=items, total=len(items))


@extended_router.post(
    "/api/lines",
    response_model=ProductionLineItem,
    status_code=status.HTTP_201_CREATED,
    tags=["lines"],
)
def create_line(request: Request, payload: ProductionLineCreateRequest) -> ProductionLineItem:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)

    with runtime.session_factory() as session:
        existing = session.scalar(
            select(ProductionLine).where(ProductionLine.line_id == payload.line_id)
        )
        if existing is not None:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"Production line '{payload.line_id}' already exists.",
                detail={"line_id": payload.line_id},
            )
        line = ProductionLine(
            line_id=payload.line_id,
            name=payload.name,
            description=payload.description,
            location=payload.location,
            created_at=utc_now(),
        )
        session.add(line)
        session.commit()

        return ProductionLineItem(
            line_id=line.line_id,
            name=line.name,
            description=line.description,
            location=line.location,
            created_at=line.created_at,
            device_count=0,
            online_count=0,
            alert_count=0,
            fault_count=0,
        )


@extended_router.delete(
    "/api/lines/{line_id}",
    response_model=ProductionLineDeleteResponse,
    tags=["lines"],
)
def delete_line(
    request: Request,
    line_id: Annotated[str, Path(pattern=LINE_ID_PATTERN)],
) -> ProductionLineDeleteResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    with runtime.session_factory() as session:
        line = session.scalar(select(ProductionLine).where(ProductionLine.line_id == line_id))
        if line is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Production line '{line_id}' not found.",
                detail={"line_id": line_id},
            )
        dev_count = session.scalar(
            select(func.count(Device.device_id)).where(Device.line_id == line_id)
        )
        if dev_count and int(dev_count) > 0:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"Cannot delete production line '{line_id}' while {dev_count} device(s) remain.",
                detail={"line_id": line_id, "device_count": int(dev_count)},
            )

        session.delete(line)
        session.commit()

    return ProductionLineDeleteResponse(ok=True, deleted_line_id=line_id)


# ---------------------------------------------------------------------------
# 4. Custom Device CRUD & Protocol Connection Info
# ---------------------------------------------------------------------------


@extended_router.post(
    "/api/devices",
    response_model=DeviceCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["devices"],
)
def create_device(request: Request, payload: DeviceCreateRequest) -> DeviceCreatedResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    t0 = time.perf_counter()

    provided_thresholds: dict[str, float] = {
        field_name: getattr(payload, field_name)
        for field_name in _THRESHOLD_FIELDS
        if getattr(payload, field_name) is not None
    }
    has_metric_rules = payload.metric_rules is not None
    if (
        (provided_thresholds or has_metric_rules)
        and auth_ctx.user is not None
        and UserRole(auth_ctx.user.role) != UserRole.ADMIN
    ):
        restricted_fields = sorted(
            set(provided_thresholds.keys())
            | ({"metric_rules"} if has_metric_rules else set())
        )
        raise ApiServiceError(
            403,
            "FORBIDDEN",
            _THRESHOLD_FORBIDDEN_MESSAGE,
            detail={
                "device_id": payload.device_id,
                "role": auth_ctx.user.role,
                "required_roles": [UserRole.ADMIN.value],
                "restricted_fields": restricted_fields,
            },
        )

    with runtime.session_factory() as session:
        line = session.scalar(
            select(ProductionLine).where(ProductionLine.line_id == payload.line_id)
        )
        if line is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Production line '{payload.line_id}' not found.",
                detail={"line_id": payload.line_id},
            )
        existing = session.scalar(select(Device).where(Device.device_id == payload.device_id))
        if existing is not None:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"Device '{payload.device_id}' already exists.",
                detail={"device_id": payload.device_id},
            )

        default_temp, default_vib, default_curr = default_thresholds_for_device_type(
            payload.device_type
        )
        prefix = runtime.settings.mqtt_topic_prefix
        mqtt_topic = payload.mqtt_topic or f"{prefix}/{payload.line_id}/{payload.device_id}/telemetry"
        now = utc_now()
        token = generate_ingest_token()
        eff_simulator = False if payload.protocol == "http_pull" else bool(payload.simulator_enabled)
        initial_status = (
            payload.status.value
            if "status" in payload.model_fields_set
            else (
                DeviceStatus.RUNNING.value
                if eff_simulator
                else DeviceStatus.OFFLINE.value
            )
        )

        # SSRF & target validation for custom external MQTT broker and HTTP Pull
        eff_broker_mode: MqttBrokerMode = (
            payload.mqtt_broker_mode if payload.protocol == "mqtt" else "platform"
        )
        eff_broker_host = payload.mqtt_broker_host if eff_broker_mode == "custom" else None
        eff_broker_port = (
            payload.mqtt_broker_port
            if eff_broker_mode == "custom"
            else None
        )
        eff_use_tls = bool(payload.mqtt_use_tls) if eff_broker_mode == "custom" else False
        eff_mqtt_username = (
            (payload.mqtt_username or None) if eff_broker_mode == "custom" else None
        )
        eff_mqtt_password_enc: str | None = None
        if eff_broker_mode == "custom":
            if not eff_broker_host:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    "自定义外部 MQTT Broker 模式必须填写 Broker 主机地址。",
                    detail={"field": "mqtt_broker_host"},
                )
            eff_broker_port = eff_broker_port or (8883 if eff_use_tls else 1883)
            try:
                validate_safe_network_target(
                    eff_broker_host,
                    eff_broker_port,
                    allow_private_and_loopback=runtime.settings.allow_private_pull_targets,
                    resolve_dns=True,
                )
            except SsrfValidationError as exc:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    str(exc),
                    detail={"field": "mqtt_broker_host", "reason": "ssrf_guardrail"},
                ) from exc
            if payload.mqtt_password:
                eff_mqtt_password_enc = encrypt_secret(
                    payload.mqtt_password,
                    master_key=_master_key(runtime),
                )

        eff_pull_url: str | None = None
        eff_pull_headers_json = "{}"
        eff_pull_interval = int(payload.http_pull_interval_sec or 5)
        if payload.protocol == "http_pull":
            if not payload.http_pull_url:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    "HTTP Pull 主动拉取模式必须填写目标数据接口 URL。",
                    detail={"field": "http_pull_url"},
                )
            try:
                eff_pull_url = validate_safe_http_url(
                    payload.http_pull_url,
                    allow_private_and_loopback=runtime.settings.allow_private_pull_targets,
                    resolve_dns=True,
                )
            except SsrfValidationError as exc:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    str(exc),
                    detail={"field": "http_pull_url", "reason": "ssrf_guardrail"},
                ) from exc
            if payload.http_pull_headers:
                enc_headers = encrypt_headers_dict(
                    payload.http_pull_headers,
                    master_key=_master_key(runtime),
                )
                eff_pull_headers_json = json.dumps(enc_headers, ensure_ascii=False, sort_keys=True)

        device = Device(
            device_id=payload.device_id,
            name=payload.name,
            line_id=payload.line_id,
            device_type=payload.device_type,
            status=initial_status,
            protocol=payload.protocol,
            ingest_token=token,
            mqtt_topic=mqtt_topic,
            mqtt_broker_mode=eff_broker_mode,
            mqtt_broker_host=eff_broker_host,
            mqtt_broker_port=eff_broker_port,
            mqtt_use_tls=eff_use_tls,
            mqtt_username=eff_mqtt_username,
            mqtt_password=eff_mqtt_password_enc,
            http_pull_url=eff_pull_url,
            http_pull_interval_sec=eff_pull_interval,
            http_pull_headers_json=eff_pull_headers_json,
            simulator_enabled=eff_simulator,
            temp_threshold=(
                payload.temp_threshold if payload.temp_threshold is not None else default_temp
            ),
            vibration_threshold=(
                payload.vibration_threshold
                if payload.vibration_threshold is not None
                else default_vib
            ),
            current_threshold=(
                payload.current_threshold
                if payload.current_threshold is not None
                else default_curr
            ),
            rpm_min_threshold=payload.rpm_min_threshold,
            rpm_max_threshold=payload.rpm_max_threshold,
            created_at=now,
            updated_at=now,
        )
        session.add(device)
        session.flush()

        metric_rows: list[DeviceMetric] = []
        rules_diff: dict[str, Any] | None = None
        if payload.metric_rules is not None:
            before_default_rules = build_device_metric_rules(device, ())
            metric_rows = _apply_device_metric_rules(
                session,
                device,
                payload.metric_rules,
                now=now,
                explicit_legacy_fields=frozenset(provided_thresholds.keys()),
            )
            after_rules = build_device_metric_rules(device, metric_rows)
            rules_diff = _compute_metric_rules_diff(before_default_rules, after_rules)

        if provided_thresholds or payload.metric_rules is not None:
            actor = auth_ctx.user.username if auth_ctx.user is not None else "system"
            default_map: dict[str, float | None] = {
                "temp_threshold": default_temp,
                "vibration_threshold": default_vib,
                "current_threshold": default_curr,
                "rpm_min_threshold": None,
                "rpm_max_threshold": None,
            }
            threshold_changes = {
                field_name: {"old": default_map[field_name], "new": new_val}
                for field_name, new_val in provided_thresholds.items()
            }
            if payload.metric_rules is not None:
                for field_name, default_val in default_map.items():
                    current_val = getattr(device, field_name)
                    if field_name not in threshold_changes and current_val != default_val:
                        threshold_changes[field_name] = {"old": default_val, "new": current_val}
            audit_payload: dict[str, Any] = {
                "device_id": device.device_id,
                "changed_by": actor,
                "action": "create_device",
                "changes": threshold_changes,
            }
            if rules_diff is not None:
                audit_payload["metric_rules_diff"] = rules_diff
            session.add(
                AuditLog(
                    trace_id=f"trace-thresh-{uuid4().hex[:12]}",
                    server_name="asset-api",
                    caller_agent=actor,
                    tool_name="update_device_thresholds",
                    arguments_json=json.dumps(audit_payload, ensure_ascii=False),
                    ok=True,
                    error_message=None,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    created_at=now,
                )
            )

        session.commit()

        if device.protocol == "mqtt" and device.mqtt_broker_mode == "custom":
            runtime.external_mqtt_manager.sync_device(device.device_id)
        if device.protocol == "http_pull":
            runtime.http_pull_poller.sync_device(device.device_id)

        item = _device_to_item(
            device,
            runtime=runtime,
            latest_health_score=None,
            metric_rows=metric_rows,
        )
        conn = _build_device_connection(request, runtime, device, session=session)
        return DeviceCreatedResponse(device=item, ingest_token=token, connection=conn)


@extended_router.patch("/api/devices/{device_id}", response_model=DeviceItem, tags=["devices"])
def update_device(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    payload: DeviceUpdateRequest,
) -> DeviceItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    t0 = time.perf_counter()

    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )

        fields_set = payload.model_fields_set
        threshold_changes: dict[str, dict[str, float | None]] = {}
        null_non_nullable_thresholds: list[str] = []
        for field_name in ("temp_threshold", "vibration_threshold", "current_threshold"):
            if field_name not in fields_set:
                continue
            new_val = getattr(payload, field_name)
            if new_val is None:
                null_non_nullable_thresholds.append(field_name)
                continue
            old_val = getattr(device, field_name)
            if new_val != old_val:
                threshold_changes[field_name] = {"old": old_val, "new": new_val}
        for field_name in ("rpm_min_threshold", "rpm_max_threshold"):
            if field_name in fields_set:
                new_val = getattr(payload, field_name)
                old_val = getattr(device, field_name)
                if new_val != old_val:
                    threshold_changes[field_name] = {"old": old_val, "new": new_val}

        has_metric_rules_update = (
            "metric_rules" in fields_set and payload.metric_rules is not None
        )
        restricted_threshold_fields = sorted(
            set(threshold_changes.keys())
            | set(null_non_nullable_thresholds)
            | ({"metric_rules"} if has_metric_rules_update else set())
        )
        if (
            restricted_threshold_fields
            and auth_ctx.user is not None
            and UserRole(auth_ctx.user.role) != UserRole.ADMIN
        ):
            raise ApiServiceError(
                403,
                "FORBIDDEN",
                _THRESHOLD_FORBIDDEN_MESSAGE,
                detail={
                    "device_id": device_id,
                    "role": auth_ctx.user.role,
                    "required_roles": [UserRole.ADMIN.value],
                    "restricted_fields": restricted_threshold_fields,
                },
            )

        if null_non_nullable_thresholds:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"核心告警阈值不允许置空：{', '.join(null_non_nullable_thresholds)}。",
                detail={
                    "device_id": device_id,
                    "fields": null_non_nullable_thresholds,
                },
            )

        old_line_id = device.line_id
        prefix = runtime.settings.mqtt_topic_prefix
        old_default_topic = f"{prefix}/{old_line_id}/{device_id}/telemetry"

        if payload.line_id is not None and payload.line_id != old_line_id:
            target_line = session.scalar(
                select(ProductionLine).where(ProductionLine.line_id == payload.line_id)
            )
            if target_line is None:
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Production line '{payload.line_id}' not found.",
                    detail={"line_id": payload.line_id},
                )
            device.line_id = payload.line_id
            if "mqtt_topic" not in fields_set and (
                not device.mqtt_topic or device.mqtt_topic == old_default_topic
            ):
                device.mqtt_topic = f"{prefix}/{payload.line_id}/{device_id}/telemetry"

        if payload.name is not None:
            device.name = payload.name
        if payload.device_type is not None:
            device.device_type = payload.device_type
        if payload.status is not None:
            device.status = payload.status.value
        if payload.protocol is not None:
            device.protocol = payload.protocol
        was_simulator_enabled = bool(device.simulator_enabled)
        woke_offline_for_simulator = False
        if payload.simulator_enabled is not None:
            device.simulator_enabled = payload.simulator_enabled
            if (
                payload.simulator_enabled is True
                and not was_simulator_enabled
                and _normalize_device_protocol(device.protocol) != "http_pull"
                and "status" not in fields_set
                and device.status == DeviceStatus.OFFLINE.value
            ):
                device.status = DeviceStatus.RUNNING.value
                woke_offline_for_simulator = True
        if "mqtt_topic" in fields_set and payload.mqtt_topic is not None:
            device.mqtt_topic = payload.mqtt_topic

        # External MQTT broker configuration updates
        if payload.mqtt_broker_mode is not None:
            device.mqtt_broker_mode = payload.mqtt_broker_mode
        if "mqtt_broker_host" in fields_set:
            device.mqtt_broker_host = payload.mqtt_broker_host
        if "mqtt_broker_port" in fields_set:
            device.mqtt_broker_port = payload.mqtt_broker_port
        if payload.mqtt_use_tls is not None:
            device.mqtt_use_tls = bool(payload.mqtt_use_tls)
        if "mqtt_username" in fields_set:
            device.mqtt_username = payload.mqtt_username or None
        if payload.clear_mqtt_password:
            device.mqtt_password = None
        elif payload.mqtt_password:
            device.mqtt_password = encrypt_secret(
                payload.mqtt_password,
                master_key=_master_key(runtime),
            )

        # HTTP Pull configuration updates
        if "http_pull_url" in fields_set:
            device.http_pull_url = payload.http_pull_url
        if payload.http_pull_interval_sec is not None:
            device.http_pull_interval_sec = int(payload.http_pull_interval_sec)
        if "http_pull_headers" in fields_set:
            if not payload.http_pull_headers:
                device.http_pull_headers_json = "{}"
            else:
                try:
                    existing_headers = _load_decrypted_pull_headers(device, runtime)
                except ValueError as exc:
                    if any("••••" in v for v in payload.http_pull_headers.values()):
                        raise ApiServiceError(
                            409,
                            "CREDENTIAL_DECRYPT_FAILED",
                            "既有 HTTP Pull 请求头凭据解密失败（本地主密钥可能已变更或密文已损坏），"
                            "为防止掩码覆盖真实凭据，请重新输入完整敏感请求头值或先清空后重试。",
                            detail={
                                "field": "http_pull_headers",
                                "reason": "credential_decrypt_failed",
                            },
                        ) from exc
                    existing_headers = {}
                merged_headers = merge_masked_headers(
                    payload.http_pull_headers,
                    existing_headers,
                )
                enc_headers = encrypt_headers_dict(
                    merged_headers,
                    master_key=_master_key(runtime),
                )
                device.http_pull_headers_json = json.dumps(
                    enc_headers,
                    ensure_ascii=False,
                    sort_keys=True,
                )

        # Validate resulting protocol-specific fields & SSRF boundaries
        eff_proto = _normalize_device_protocol(device.protocol)
        eff_broker_mode = _normalize_mqtt_broker_mode(device.mqtt_broker_mode)
        if eff_proto == "mqtt" and eff_broker_mode == "custom":
            if not device.mqtt_broker_host or not device.mqtt_broker_host.strip():
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    "自定义外部 MQTT Broker 模式必须填写 Broker 主机地址。",
                    detail={"field": "mqtt_broker_host"},
                )
            if device.mqtt_broker_port is None:
                device.mqtt_broker_port = 8883 if device.mqtt_use_tls else 1883
            try:
                validate_safe_network_target(
                    device.mqtt_broker_host,
                    int(device.mqtt_broker_port),
                    allow_private_and_loopback=runtime.settings.allow_private_pull_targets,
                    resolve_dns=True,
                )
            except SsrfValidationError as exc:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    str(exc),
                    detail={"field": "mqtt_broker_host", "reason": "ssrf_guardrail"},
                ) from exc
        elif eff_proto == "http_pull":
            if not device.http_pull_url or not device.http_pull_url.strip():
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    "HTTP Pull 主动拉取模式必须填写目标数据接口 URL。",
                    detail={"field": "http_pull_url"},
                )
            try:
                device.http_pull_url = validate_safe_http_url(
                    device.http_pull_url,
                    allow_private_and_loopback=runtime.settings.allow_private_pull_targets,
                    resolve_dns=True,
                )
            except SsrfValidationError as exc:
                raise ApiServiceError(
                    422,
                    "VALIDATION_ERROR",
                    str(exc),
                    detail={"field": "http_pull_url", "reason": "ssrf_guardrail"},
                ) from exc
            device.simulator_enabled = False
        old_thresholds_snapshot: dict[str, float | None] = {
            "temp_threshold": float(device.temp_threshold),
            "vibration_threshold": float(device.vibration_threshold),
            "current_threshold": float(device.current_threshold),
            "rpm_min_threshold": device.rpm_min_threshold,
            "rpm_max_threshold": device.rpm_max_threshold,
        }
        before_metric_rows = list(
            session.scalars(
                select(DeviceMetric).where(DeviceMetric.device_id == device.device_id)
            ).all()
        )
        before_rules_snapshot = build_device_metric_rules(device, before_metric_rows)

        if payload.temp_threshold is not None:
            device.temp_threshold = payload.temp_threshold
        if payload.vibration_threshold is not None:
            device.vibration_threshold = payload.vibration_threshold
        if payload.current_threshold is not None:
            device.current_threshold = payload.current_threshold

        next_rpm_min = (
            payload.rpm_min_threshold
            if "rpm_min_threshold" in fields_set
            else device.rpm_min_threshold
        )
        next_rpm_max = (
            payload.rpm_max_threshold
            if "rpm_max_threshold" in fields_set
            else device.rpm_max_threshold
        )
        if next_rpm_min is not None and next_rpm_max is not None and next_rpm_min >= next_rpm_max:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "rpm_min_threshold must be strictly less than rpm_max_threshold.",
                detail={"rpm_min_threshold": next_rpm_min, "rpm_max_threshold": next_rpm_max},
            )
        device.rpm_min_threshold = next_rpm_min
        device.rpm_max_threshold = next_rpm_max
        now = utc_now()
        device.updated_at = now
        if woke_offline_for_simulator:
            MqttTelemetryIngestor.resolve_active_comm_loss_alerts(
                session,
                device_id=device.device_id,
                resolved_at=now,
            )

        rules_diff: dict[str, Any] | None = None
        final_metric_rows = before_metric_rows
        if has_metric_rules_update and payload.metric_rules is not None:
            explicit_legacy = frozenset(
                f for f in _THRESHOLD_FIELDS if f in fields_set and getattr(payload, f) is not None
            ) | frozenset(
                f for f in ("rpm_min_threshold", "rpm_max_threshold") if f in fields_set
            )
            final_metric_rows = _apply_device_metric_rules(
                session,
                device,
                payload.metric_rules,
                now=now,
                explicit_legacy_fields=explicit_legacy,
            )
            for field_name, old_val in old_thresholds_snapshot.items():
                new_val = getattr(device, field_name)
                if new_val != old_val:
                    threshold_changes[field_name] = {"old": old_val, "new": new_val}
            after_rules_snapshot = build_device_metric_rules(device, final_metric_rows)
            rules_diff = _compute_metric_rules_diff(before_rules_snapshot, after_rules_snapshot)
        elif threshold_changes:
            existing_builtin_by_key = {
                row.metric_key: row
                for row in before_metric_rows
                if row.metric_key in BUILTIN_METRIC_KEYS
            }
            core_field_to_metric: tuple[tuple[str, str], ...] = (
                ("temp_threshold", "temperature"),
                ("vibration_threshold", "vibration"),
                ("current_threshold", "current"),
            )
            # Validate new max > existing min BEFORE mutating ORM rows
            for field_name, metric_key in core_field_to_metric:
                if field_name not in threshold_changes:
                    continue
                metric_row = existing_builtin_by_key.get(metric_key)
                if metric_row is None:
                    continue
                new_max = float(getattr(device, field_name))
                if metric_row.min_threshold is not None and metric_row.min_threshold >= new_max:
                    raise ApiServiceError(
                        422,
                        "VALIDATION_ERROR",
                        (
                            f"指标 '{metric_key}' 的新上限阈值 ({new_max}) "
                            f"必须严格大于既有下限阈值 ({metric_row.min_threshold})。"
                        ),
                        detail={
                            "device_id": device.device_id,
                            "metric_key": metric_key,
                            "min_threshold": metric_row.min_threshold,
                            "max_threshold": new_max,
                        },
                    )

            # Sync ONLY the built-in metric rows whose threshold field actually changed,
            # preserving any existing `min_threshold` on core metrics intact.
            for field_name, metric_key in core_field_to_metric:
                if field_name not in threshold_changes:
                    continue
                metric_row = existing_builtin_by_key.get(metric_key)
                if metric_row is not None:
                    metric_row.max_threshold = float(getattr(device, field_name))
                    metric_row.updated_at = now
            if "rpm_min_threshold" in threshold_changes or "rpm_max_threshold" in threshold_changes:
                rpm_row = existing_builtin_by_key.get("rpm")
                if rpm_row is not None:
                    rpm_row.min_threshold = device.rpm_min_threshold
                    rpm_row.max_threshold = device.rpm_max_threshold
                    rpm_row.updated_at = now

        has_rules_diff = bool(
            rules_diff
            and (rules_diff["added"] or rules_diff["updated"] or rules_diff["removed"])
        )
        if threshold_changes or has_rules_diff:
            actor = auth_ctx.user.username if auth_ctx.user is not None else "system"
            audit_payload: dict[str, Any] = {
                "device_id": device.device_id,
                "changed_by": actor,
                "action": "update_device",
                "changes": threshold_changes,
            }
            if has_rules_diff:
                audit_payload["metric_rules_diff"] = rules_diff
            session.add(
                AuditLog(
                    trace_id=f"trace-thresh-{uuid4().hex[:12]}",
                    server_name="asset-api",
                    caller_agent=actor,
                    tool_name="update_device_thresholds",
                    arguments_json=json.dumps(audit_payload, ensure_ascii=False),
                    ok=True,
                    error_message=None,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    created_at=now,
                )
            )

        latest_score = session.scalar(
            select(TelemetryRecord.health_score)
            .where(TelemetryRecord.device_id == device_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
            .limit(1)
        )
        session.commit()

        runtime.external_mqtt_manager.sync_device(device.device_id)
        if _normalize_device_protocol(device.protocol) == "http_pull":
            runtime.http_pull_poller.sync_device(device.device_id)
        else:
            runtime.http_pull_poller.remove_device(device.device_id)

        return _device_to_item(
            device,
            runtime=runtime,
            latest_health_score=float(latest_score) if latest_score is not None else None,
            metric_rows=final_metric_rows,
        )


@extended_router.delete(
    "/api/devices/{device_id}",
    response_model=DeviceDeleteResponse,
    tags=["devices"],
)
def delete_device(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> DeviceDeleteResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    with runtime.session_factory() as session:
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )
        session.delete(device)
        session.commit()

    runtime.external_mqtt_manager.remove_device(device_id)
    runtime.http_pull_poller.remove_device(device_id)

    return DeviceDeleteResponse(ok=True, deleted_device_id=device_id)


@extended_router.post(
    "/api/devices/{device_id}/rotate-token",
    response_model=DeviceTokenRotateResponse,
    tags=["devices"],
)
def rotate_device_token(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> DeviceTokenRotateResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)

    with runtime.session_factory() as session:
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )
        new_token = generate_ingest_token()
        now = utc_now()
        device.ingest_token = new_token
        device.updated_at = now
        session.commit()

    return DeviceTokenRotateResponse(
        device_id=device_id,
        ingest_token=new_token,
        rotated_at=now,
    )


@extended_router.get(
    "/api/devices/{device_id}/connection",
    response_model=DeviceConnectionResponse,
    tags=["devices"],
)
def get_device_connection(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> DeviceConnectionResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)

    with runtime.session_factory() as session:
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )
        return _build_device_connection(request, runtime, device, session=session)


@extended_router.post(
    "/api/devices/{device_id}/pull-now",
    response_model=HttpPullNowResponse,
    tags=["devices"],
)
async def pull_device_telemetry_now(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> HttpPullNowResponse:
    """Trigger an immediate one-shot HTTP Pull for an ``http_pull`` device."""
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)

    try:
        outcome = await anyio.to_thread.run_sync(
            runtime.http_pull_poller.pull_device_once,
            device_id,
        )
    except LookupError as exc:
        raise ApiServiceError(
            404,
            "RESOURCE_NOT_FOUND",
            str(exc),
            detail={"device_id": device_id},
        ) from exc
    except ValueError as exc:
        raise ApiServiceError(
            409,
            "INVALID_PROTOCOL",
            str(exc),
            detail={"device_id": device_id, "expected_protocol": "http_pull"},
        ) from exc

    return HttpPullNowResponse(
        ok=outcome.ok,
        device_id=outcome.device_id,
        status_code=outcome.status_code,
        latency_ms=outcome.latency_ms,
        pulled_at=outcome.pulled_at,
        telemetry_record_id=outcome.telemetry_record_id,
        health_score=outcome.health_score,
        is_anomaly=outcome.is_anomaly,
        alerts_created=outcome.alerts_created,
        alerts_updated=outcome.alerts_updated,
        device_status=outcome.device_status,
        error=outcome.error,
        truncated=outcome.truncated,
    )


@extended_router.get(
    "/api/ingest/public-endpoints",
    response_model=PublicIngestEndpointsResponse,
    tags=["ingest"],
)
def get_public_ingest_endpoints(request: Request) -> PublicIngestEndpointsResponse:
    """Return platform-level configured & effective public ingestion endpoints."""
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    with runtime.session_factory() as session:
        row = _load_platform_ingest_config(session)
        return _resolve_public_endpoints_response(request, runtime, row)


@extended_router.put(
    "/api/ingest/public-endpoints",
    response_model=PublicIngestEndpointsResponse,
    tags=["ingest"],
)
def update_public_ingest_endpoints(
    request: Request,
    payload: PublicIngestEndpointsUpdateRequest,
) -> PublicIngestEndpointsResponse:
    """Update platform-level public ingestion endpoints (admin only, audited)."""
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    actor = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    norm_http: str | None = None
    if payload.public_http_base_url is not None:
        norm_http = _normalize_public_base_url(payload.public_http_base_url)
        if norm_http is None:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "public_http_base_url 必须为合法的 http:// 或 https:// 地址，且禁止携带 userinfo、查询参数、锚点或控制字符。",
                detail={"field": "public_http_base_url"},
            )

    norm_mqtt_host: str | None = None
    if payload.public_mqtt_host is not None:
        try:
            norm_mqtt_host = validate_strict_network_hostname(payload.public_mqtt_host)
        except ValueError as exc:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"public_mqtt_host 无效：{exc}",
                detail={"field": "public_mqtt_host"},
            ) from exc

    norm_mqtt_port: int | None = payload.public_mqtt_port
    norm_mqtt_tls: bool = bool(payload.public_mqtt_use_tls)

    now = utc_now()
    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        row = _load_platform_ingest_config(session)
        before_state = {
            "public_http_base_url": row.public_http_base_url if row is not None else None,
            "public_mqtt_host": row.public_mqtt_host if row is not None else None,
            "public_mqtt_port": row.public_mqtt_port if row is not None else None,
            "public_mqtt_use_tls": bool(row.public_mqtt_use_tls) if row is not None else False,
        }
        after_state = {
            "public_http_base_url": norm_http,
            "public_mqtt_host": norm_mqtt_host,
            "public_mqtt_port": norm_mqtt_port,
            "public_mqtt_use_tls": norm_mqtt_tls,
        }

        if row is None:
            row = PlatformIngestConfig(
                config_id="default",
                public_http_base_url=norm_http,
                public_mqtt_host=norm_mqtt_host,
                public_mqtt_port=norm_mqtt_port,
                public_mqtt_use_tls=norm_mqtt_tls,
                updated_by=actor,
                updated_at=now,
            )
            session.add(row)
        else:
            row.public_http_base_url = norm_http
            row.public_mqtt_host = norm_mqtt_host
            row.public_mqtt_port = norm_mqtt_port
            row.public_mqtt_use_tls = norm_mqtt_tls
            row.updated_by = actor
            row.updated_at = now

        session.add(
            AuditLog(
                trace_id=f"trace-pubep-{uuid4().hex[:12]}",
                server_name="ingest-api",
                caller_agent=actor,
                tool_name="update_public_ingest_endpoints",
                arguments_json=json.dumps(
                    {
                        "changed_by": actor,
                        "before": before_state,
                        "after": after_state,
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
        session.refresh(row)
        return _resolve_public_endpoints_response(request, runtime, row)


# ---------------------------------------------------------------------------
# 5. Unified Protocol Ingestion (HTTP Push + Status)
# ---------------------------------------------------------------------------


def _execute_http_ingest_sync(
    *,
    runtime: ApiRuntime,
    device_id: str,
    provided_token: str | None,
    payload: HttpTelemetryIngestRequest,
) -> HttpTelemetryIngestResponse:
    ingestor = MqttTelemetryIngestor(
        runtime.session_factory,
        topic_prefix=runtime.settings.mqtt_topic_prefix,
    )
    ts = payload.timestamp or utc_now()

    with runtime.session_factory() as session:
        begin_sqlite_immediate_if_needed(session)
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Device '{device_id}' not found.",
                detail={"device_id": device_id},
            )
        if not constant_time_equals(provided_token, device.ingest_token):
            raise ApiServiceError(
                401,
                "UNAUTHORIZED",
                "Invalid or missing device ingest token.",
                detail={"device_id": device_id},
            )

        res = ingestor.ingest_http_telemetry(
            session,
            device,
            temperature=payload.temperature,
            vibration=payload.vibration,
            current=payload.current,
            rpm=payload.rpm,
            ts=ts,
            extra=payload.resolved_extra_metrics(),
            evaluated_core_metrics=payload.provided_core_metrics(),
        )
        prune_telemetry_history(
            session,
            [device_id],
            max_records_per_device=runtime.settings.live_telemetry_max_records_per_device,
        )
        current_status = DeviceStatus(device.status)
        session.commit()

    runtime.ingest_stats.record_http_ingest(1)

    return HttpTelemetryIngestResponse(
        ok=True,
        device_id=device_id,
        line_id=res.line_id,
        telemetry_record_id=int(res.telemetry_record_id or 0),
        health_score=float(res.health_score if res.health_score is not None else 100.0),
        is_anomaly=res.is_anomaly,
        alerts_created=res.alerts_created,
        alerts_updated=res.alerts_updated,
        device_status=current_status,
        ts=ts,
    )


@extended_router.post(
    "/api/ingest/http/{device_id}",
    response_model=HttpTelemetryIngestResponse,
    tags=["ingest"],
)
async def ingest_http_telemetry(
    request: Request,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
) -> HttpTelemetryIngestResponse:
    """Authenticate device token and ingest telemetry via the unified ingestion pipeline."""
    content_length_raw = request.headers.get("content-length")
    if content_length_raw is not None:
        try:
            if int(content_length_raw.strip()) > MAX_HTTP_TELEMETRY_BODY_BYTES:
                raise ApiServiceError(
                    413,
                    "PAYLOAD_TOO_LARGE",
                    f"单帧遥测载荷超过 {MAX_HTTP_TELEMETRY_BODY_BYTES} 字节（64 KiB）上限，请精简上报字段。",
                    detail={"max_bytes": MAX_HTTP_TELEMETRY_BODY_BYTES},
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > MAX_HTTP_TELEMETRY_BODY_BYTES:
            raise ApiServiceError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"单帧遥测载荷超过 {MAX_HTTP_TELEMETRY_BODY_BYTES} 字节（64 KiB）上限，请精简上报字段。",
                detail={"max_bytes": MAX_HTTP_TELEMETRY_BODY_BYTES},
            )
        chunks.append(chunk)
    raw_body = b"".join(chunks)

    try:
        parsed_body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            f"Invalid JSON telemetry payload: {exc}",
            detail={"device_id": device_id},
        ) from exc

    if not isinstance(parsed_body, dict):
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "Telemetry JSON payload must be an object.",
            detail={"device_id": device_id},
        )

    try:
        payload = HttpTelemetryIngestRequest.model_validate(parsed_body)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc

    runtime = _get_runtime(request)
    provided_token = extract_device_token(request)
    return await anyio.to_thread.run_sync(
        lambda: _execute_http_ingest_sync(
            runtime=runtime,
            device_id=device_id,
            provided_token=provided_token,
            payload=payload,
        )
    )


@extended_router.get("/api/ingest/status", response_model=IngestStatusResponse, tags=["ingest"])
def get_ingest_status(request: Request) -> IngestStatusResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    stats = runtime.ingest_stats.snapshot()
    with runtime.session_factory() as session:
        devices = list(session.scalars(select(Device)).all())

    active_sim = sum(
        1
        for d in devices
        if bool(d.simulator_enabled) and _normalize_device_protocol(d.protocol) != "http_pull"
    )
    mqtt_devs = sum(1 for d in devices if _normalize_device_protocol(d.protocol) == "mqtt")
    http_devs = sum(1 for d in devices if _normalize_device_protocol(d.protocol) == "http")
    http_pull_devs = sum(
        1 for d in devices if _normalize_device_protocol(d.protocol) == "http_pull"
    )
    custom_mqtt_devs = sum(
        1
        for d in devices
        if _normalize_device_protocol(d.protocol) == "mqtt"
        and _normalize_mqtt_broker_mode(d.mqtt_broker_mode) == "custom"
    )
    ext_mqtt_connected = runtime.external_mqtt_manager.connected_count()
    live_running = bool(runtime.live_stream is not None and runtime.live_stream.is_running)

    broker_mode = cast(
        Literal["embedded", "external", "disabled"],
        stats["broker_mode"]
        if stats["broker_mode"] in ("embedded", "external", "disabled")
        else "disabled",
    )

    sub_live = (
        bool(runtime.mqtt_subscriber.is_connected)
        if runtime.mqtt_subscriber is not None
        else bool(stats["mqtt_subscriber_active"])
    )
    mqtt_live = (
        sub_live
        if runtime.mqtt_subscriber is not None
        else bool(runtime.mqtt_connected or stats["mqtt_connected"])
    )

    return IngestStatusResponse(
        broker_mode=broker_mode,
        mqtt_host=str(stats["mqtt_host"]),
        mqtt_port=int(stats["mqtt_port"]),
        mqtt_connected=mqtt_live,
        mqtt_subscriber_active=sub_live,
        live_stream_running=live_running,
        mqtt_messages_ingested=int(stats["mqtt_messages_ingested"]),
        http_messages_ingested=int(stats["http_messages_ingested"]),
        active_simulated_devices=active_sim,
        mqtt_devices=mqtt_devs,
        http_devices=http_devs,
        http_pull_devices=http_pull_devs,
        custom_mqtt_devices=custom_mqtt_devs,
        external_mqtt_connected=ext_mqtt_connected,
        last_mqtt_ingest_at=stats["last_mqtt_ingest_at"],
        last_http_ingest_at=stats["last_http_ingest_at"],
    )


__all__ = ["device_to_item", "extended_router"]
