"""Extended REST API routes: Auth/RBAC, User Management, Production Lines, Devices & Unified Ingest."""

from __future__ import annotations

import ipaddress
import json
import re
import shlex
import time
import urllib.parse
from typing import Annotated, Final, Literal, cast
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
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    MAX_HTTP_TELEMETRY_BODY_BYTES,
    AuthMeResponse,
    DeviceConnectionResponse,
    DeviceCreatedResponse,
    DeviceCreateRequest,
    DeviceDeleteResponse,
    DeviceItem,
    DeviceProtocol,
    DeviceTokenRotateResponse,
    DeviceUpdateRequest,
    HttpTelemetryIngestRequest,
    HttpTelemetryIngestResponse,
    IngestStatusResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    ProductionLineCreateRequest,
    ProductionLineDeleteResponse,
    ProductionLineItem,
    ProductionLineListResponse,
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
    UserRole,
    constant_time_equals,
    generate_ingest_token,
    hash_password,
    permissions_for_role,
    verify_password,
)
from ind_ops_mas.thing_model import BUILTIN_METRIC_KEYS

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


def _device_to_item(dev: Device, *, latest_health_score: float | None = None) -> DeviceItem:
    proto = cast(DeviceProtocol, "http" if (dev.protocol or "").lower() == "http" else "mqtt")
    return DeviceItem(
        device_id=dev.device_id,
        name=dev.name,
        line_id=dev.line_id,
        device_type=dev.device_type,
        status=DeviceStatus(dev.status),
        protocol=proto,
        mqtt_topic=dev.mqtt_topic or f"factory/{dev.line_id}/{dev.device_id}/telemetry",
        simulator_enabled=bool(dev.simulator_enabled),
        temp_threshold=dev.temp_threshold,
        vibration_threshold=dev.vibration_threshold,
        current_threshold=dev.current_threshold,
        rpm_min_threshold=dev.rpm_min_threshold,
        rpm_max_threshold=dev.rpm_max_threshold,
        latest_health_score=latest_health_score,
        updated_at=dev.updated_at,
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


def _resolve_external_base_url(request: Request, runtime: ApiRuntime) -> str:
    """Resolve external base URL using public_base_url first, then trusted proxy headers."""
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
) -> DeviceConnectionResponse:
    base_url = _resolve_external_base_url(request, runtime)

    http_url = f"{base_url}/api/ingest/http/{dev.device_id}"
    stats = runtime.ingest_stats.snapshot()
    mqtt_host = str(stats["mqtt_host"])
    mqtt_port = int(stats["mqtt_port"])
    mqtt_topic = dev.mqtt_topic or f"{runtime.settings.mqtt_topic_prefix}/{dev.line_id}/{dev.device_id}/telemetry"
    proto = cast(DeviceProtocol, "http" if (dev.protocol or "").lower() == "http" else "mqtt")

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
    mqtt_example = (
        f"mosquitto_pub -h {shlex.quote(mqtt_host)} -p {mqtt_port} "
        f"-t {shlex.quote(mqtt_topic)} -m {shlex.quote(sample_json)}"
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
    if (
        provided_thresholds
        and auth_ctx.user is not None
        and UserRole(auth_ctx.user.role) != UserRole.ADMIN
    ):
        raise ApiServiceError(
            403,
            "FORBIDDEN",
            _THRESHOLD_FORBIDDEN_MESSAGE,
            detail={
                "device_id": payload.device_id,
                "role": auth_ctx.user.role,
                "required_roles": [UserRole.ADMIN.value],
                "restricted_fields": sorted(provided_thresholds.keys()),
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
        initial_status = (
            payload.status.value
            if "status" in payload.model_fields_set
            else (
                DeviceStatus.RUNNING.value
                if payload.simulator_enabled
                else DeviceStatus.OFFLINE.value
            )
        )

        device = Device(
            device_id=payload.device_id,
            name=payload.name,
            line_id=payload.line_id,
            device_type=payload.device_type,
            status=initial_status,
            protocol=payload.protocol,
            ingest_token=token,
            mqtt_topic=mqtt_topic,
            simulator_enabled=payload.simulator_enabled,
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

        if provided_thresholds:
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
            session.add(
                AuditLog(
                    trace_id=f"trace-thresh-{uuid4().hex[:12]}",
                    server_name="asset-api",
                    caller_agent=actor,
                    tool_name="update_device_thresholds",
                    arguments_json=json.dumps(
                        {
                            "device_id": device.device_id,
                            "changed_by": actor,
                            "action": "create_device",
                            "changes": threshold_changes,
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

        item = _device_to_item(device, latest_health_score=None)
        conn = _build_device_connection(request, runtime, device)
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

        restricted_threshold_fields = sorted(
            set(threshold_changes.keys()) | set(null_non_nullable_thresholds)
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
                and "status" not in fields_set
                and device.status == DeviceStatus.OFFLINE.value
            ):
                device.status = DeviceStatus.RUNNING.value
                woke_offline_for_simulator = True
        if "mqtt_topic" in fields_set and payload.mqtt_topic is not None:
            device.mqtt_topic = payload.mqtt_topic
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

        if threshold_changes:
            existing_builtin_metrics = list(
                session.scalars(
                    select(DeviceMetric).where(
                        DeviceMetric.device_id == device.device_id,
                        DeviceMetric.metric_key.in_(BUILTIN_METRIC_KEYS),
                    )
                ).all()
            )
            for metric_row in existing_builtin_metrics:
                if metric_row.metric_key == "temperature":
                    metric_row.min_threshold = None
                    metric_row.max_threshold = float(device.temp_threshold)
                    metric_row.updated_at = now
                elif metric_row.metric_key == "vibration":
                    metric_row.min_threshold = None
                    metric_row.max_threshold = float(device.vibration_threshold)
                    metric_row.updated_at = now
                elif metric_row.metric_key == "current":
                    metric_row.min_threshold = None
                    metric_row.max_threshold = float(device.current_threshold)
                    metric_row.updated_at = now
                elif metric_row.metric_key == "rpm":
                    metric_row.min_threshold = device.rpm_min_threshold
                    metric_row.max_threshold = device.rpm_max_threshold
                    metric_row.updated_at = now

            actor = auth_ctx.user.username if auth_ctx.user is not None else "system"
            session.add(
                AuditLog(
                    trace_id=f"trace-thresh-{uuid4().hex[:12]}",
                    server_name="asset-api",
                    caller_agent=actor,
                    tool_name="update_device_thresholds",
                    arguments_json=json.dumps(
                        {
                            "device_id": device.device_id,
                            "changed_by": actor,
                            "action": "update_device",
                            "changes": threshold_changes,
                        },
                        ensure_ascii=False,
                    ),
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
        return _device_to_item(
            device,
            latest_health_score=float(latest_score) if latest_score is not None else None,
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
        return _build_device_connection(request, runtime, device)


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

    active_sim = sum(1 for d in devices if bool(d.simulator_enabled))
    mqtt_devs = sum(1 for d in devices if (d.protocol or "mqtt").lower() != "http")
    http_devs = sum(1 for d in devices if (d.protocol or "mqtt").lower() == "http")
    live_running = bool(runtime.live_stream is not None and runtime.live_stream.is_running)

    broker_mode = cast(
        Literal["embedded", "external", "disabled"],
        stats["broker_mode"]
        if stats["broker_mode"] in ("embedded", "external", "disabled")
        else "disabled",
    )

    return IngestStatusResponse(
        broker_mode=broker_mode,
        mqtt_host=str(stats["mqtt_host"]),
        mqtt_port=int(stats["mqtt_port"]),
        mqtt_connected=bool(runtime.mqtt_connected or stats["mqtt_connected"]),
        mqtt_subscriber_active=bool(stats["mqtt_subscriber_active"]),
        live_stream_running=live_running,
        mqtt_messages_ingested=int(stats["mqtt_messages_ingested"]),
        http_messages_ingested=int(stats["http_messages_ingested"]),
        active_simulated_devices=active_sim,
        mqtt_devices=mqtt_devs,
        http_devices=http_devs,
        last_mqtt_ingest_at=stats["last_mqtt_ingest_at"],
        last_http_ingest_at=stats["last_http_ingest_at"],
    )


__all__ = ["extended_router"]
