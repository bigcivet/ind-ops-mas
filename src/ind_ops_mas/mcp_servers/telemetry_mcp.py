"""Read-only telemetry-mcp server, anomaly detection, and defense-in-depth SQLite SQL executor."""

from __future__ import annotations

import math
import sqlite3
import statistics
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import AlertSeverity, AlertStatus, DeviceStatus
from ind_ops_mas.contracts.mcp_tools import (
    MAX_READONLY_SQL_LIMIT,
    AlertSummary,
    AnomalyMetricFinding,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DeviceSummary,
    GetDeviceTelemetryInput,
    GetDeviceTelemetryOutput,
    ListActiveAlertsInput,
    ListActiveAlertsOutput,
    ListDevicesInput,
    ListDevicesOutput,
    McpToolEnvelope,
    TelemetryPoint,
    validate_readonly_sql,
)
from ind_ops_mas.db.models import Alert, Device, DeviceMetric, TelemetryRecord
from ind_ops_mas.mqtt.ingestor import (
    DEFAULT_NOMINAL_RPM_BY_TYPE,
    BuiltinMetricRuleConfig,
    CustomMetricReading,
    compute_health_and_anomaly,
)
from ind_ops_mas.thing_model import BUILTIN_METRIC_KEYS, parse_extra_json

_ALLOWED_AUTHORIZER_ACTIONS: Final[frozenset[int]] = frozenset(
    {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
)
_FORBIDDEN_SQLITE_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {
        "load_extension",
        "zeroblob",
        "randomblob",
    }
)
_FORBIDDEN_TABLES: Final[frozenset[str]] = frozenset(
    {
        "users",
        "user_sessions",
        "llm_runtime_configs",
        "custom_mcp_servers",
    }
)
_FORBIDDEN_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "devices": frozenset({"ingest_token", "mqtt_password", "http_pull_headers_json"}),
    "llm_runtime_configs": frozenset({"api_key_encrypted", "api_key_mask"}),
    "custom_mcp_servers": frozenset({"auth_token_encrypted", "auth_token_mask"}),
}
_MAX_PROGRESS_STEPS: Final[int] = 200  # 200 * 1000 = 200,000 SQLite VM opcodes


def _readonly_sqlite_authorizer(
    action_code: int,
    arg1: str | None,
    arg2: str | None,
    _db_name: str | None,
    _trigger_name: str | None,
) -> int:
    """Strict SQLite runtime authorizer allowing only SELECT, safe READ, and safe FUNCTION.

    Fail-closed blocks ``sqlite_*`` metadata tables, auth/credential tables
    (``users``, ``user_sessions``), and secret columns (``devices.ingest_token``)
    including wildcard ``SELECT * FROM devices`` and ``WHERE ingest_token`` probes.
    """
    if action_code not in _ALLOWED_AUTHORIZER_ACTIONS:
        return sqlite3.SQLITE_DENY

    if action_code == sqlite3.SQLITE_READ:
        table_name = (arg1 or "").strip().lower()
        col_name = (arg2 or "").strip().lower()
        if table_name.startswith("sqlite_") or table_name in _FORBIDDEN_TABLES:
            return sqlite3.SQLITE_DENY
        if col_name and col_name in _FORBIDDEN_COLUMNS.get(table_name, frozenset()):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    if action_code == sqlite3.SQLITE_FUNCTION:
        func_name = (arg2 or "").strip().lower()
        if func_name in _FORBIDDEN_SQLITE_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return sqlite3.SQLITE_OK


def _apply_sqlite_dos_limits(conn: sqlite3.Connection) -> None:
    """Apply SQLite connection-level DoS caps when supported by the Python runtime."""
    setlimit = getattr(conn, "setlimit", None)
    if not callable(setlimit):
        return

    limits: tuple[tuple[str, int], ...] = (
        ("SQLITE_LIMIT_LENGTH", 1_000_000),
        ("SQLITE_LIMIT_SQL_LENGTH", 10_000),
        ("SQLITE_LIMIT_EXPR_DEPTH", 100),
        ("SQLITE_LIMIT_COMPOUND_SELECT", 5),
    )
    for attr_name, cap in limits:
        limit_id = getattr(sqlite3, attr_name, None)
        if isinstance(limit_id, int):
            setlimit(limit_id, cap)


def open_readonly_sqlite_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a hardened SQLite connection in read-only URI mode with runtime authorizer.

    Only existing file-backed SQLite databases are supported (in-memory ``:memory:``
    and non-existent paths are rejected). The VM progress guard (``step_counter``)
    accumulates across the lifetime of the returned connection, so callers should
    open a dedicated connection per query (as ``execute_readonly_sql`` does).

    Defense-in-depth layers applied on the connection:
    1. Read-only URI mode (``file:<path>?mode=ro``) refusing file creation or writes.
    2. ``PRAGMA query_only = ON``.
    3. Connection-level DoS limits (``setlimit`` when supported) + connection-scoped
       VM progress cap (``step_counter``).
    4. ``set_authorizer`` allowing only ``SQLITE_SELECT``, ``SQLITE_READ`` (non-``sqlite_*``),
       and safe ``SQLITE_FUNCTION``.
    """
    resolved = Path(db_path).resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"SQLite database file not found: {resolved}")

    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        _apply_sqlite_dos_limits(conn)

        step_counter = 0

        def _progress_handler() -> int:
            nonlocal step_counter
            step_counter += 1
            return 1 if step_counter > _MAX_PROGRESS_STEPS else 0

        conn.set_progress_handler(_progress_handler, 1000)
        conn.set_authorizer(_readonly_sqlite_authorizer)
    except Exception:
        conn.close()
        raise
    return conn


def execute_readonly_sql(
    db_path: str | Path,
    sql: str,
    *,
    max_limit: int = MAX_READONLY_SQL_LIMIT,
) -> list[dict[str, Any]]:
    """Execute a read-only SQL query against SQLite with full defense-in-depth guardrails.

    Enforces application-level ``validate_readonly_sql`` plus SQLite runtime ``mode=ro``,
    ``PRAGMA query_only = ON``, ``set_authorizer``, and connection DoS limits.
    """
    safe_sql = validate_readonly_sql(sql, max_limit=max_limit)
    conn = open_readonly_sqlite_connection(db_path)
    try:
        cursor = conn.execute(safe_sql)
        try:
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        finally:
            cursor.close()
    finally:
        conn.close()


def _compute_isolation_anomaly_score(records: list[TelemetryRecord]) -> tuple[float, list[str]]:
    """Compute a lightweight local statistical / isolation-style anomaly score in [0.0, 1.0].

    Uses robust median/MAD z-scores across the telemetry window to approximate how isolated
    the latest 4D feature vector (temperature, vibration, current, rpm) is from recent history.
    Zero external model downloads or third-party ML libraries required.
    """
    if len(records) < 3:
        return 0.0, []

    latest = records[0]
    baseline = records[1:]

    features: tuple[tuple[str, float, list[float], float], ...] = (
        ("temperature", latest.temperature, [r.temperature for r in baseline], 1.5),
        ("vibration", latest.vibration, [r.vibration for r in baseline], 0.35),
        ("current", latest.current, [r.current for r in baseline], 1.2),
        ("rpm", latest.rpm, [r.rpm for r in baseline], 40.0),
    )

    z_values: list[float] = []
    deviated: list[str] = []
    for name, val, hist, floor_scale in features:
        med = statistics.median(hist)
        abs_devs = [abs(x - med) for x in hist]
        mad = statistics.median(abs_devs)
        robust_scale = max(floor_scale, 1.4826 * mad)
        z = abs(val - med) / robust_scale
        z_values.append(z)
        if z >= 3.2:
            deviated.append(f"{name}(z={z:.1f})")

    # Multivariate isolation distance normalized into [0, 1)
    rms_z = math.sqrt(sum(z * z for z in z_values) / len(z_values))
    max_z = max(z_values)
    composite = 0.55 * max_z + 0.45 * rms_z
    iso_score = 1.0 - math.exp(-max(0.0, composite - 1.2) / 3.0)
    return round(max(0.0, min(1.0, iso_score)), 4), deviated


class TelemetryMcpService:
    """Strongly typed read-only service backing ``telemetry-mcp`` tools."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def list_devices(
        self,
        payload: ListDevicesInput | Mapping[str, Any] | None = None,
    ) -> ListDevicesOutput:
        """List registered industrial devices filtered by optional line_id or status."""
        req = (
            payload
            if isinstance(payload, ListDevicesInput)
            else ListDevicesInput.model_validate(dict(payload) if payload is not None else {})
        )
        with self._session_factory() as session:
            stmt = select(Device)
            if req.line_id is not None:
                stmt = stmt.where(Device.line_id == req.line_id)
            if req.status is not None:
                stmt = stmt.where(Device.status == req.status.value)
            stmt = stmt.order_by(Device.device_id.asc()).limit(req.limit)
            rows = list(session.scalars(stmt).all())

        devices = [
            DeviceSummary(
                device_id=row.device_id,
                name=row.name,
                line_id=row.line_id,
                device_type=row.device_type,
                status=DeviceStatus(row.status),
                temp_threshold=row.temp_threshold,
                vibration_threshold=row.vibration_threshold,
                current_threshold=row.current_threshold,
            )
            for row in rows
        ]
        return ListDevicesOutput(devices=devices, total=len(devices))

    def get_device_telemetry(
        self,
        payload: GetDeviceTelemetryInput | Mapping[str, Any],
    ) -> GetDeviceTelemetryOutput:
        """Retrieve recent telemetry points for a registered device."""
        req = (
            payload
            if isinstance(payload, GetDeviceTelemetryInput)
            else GetDeviceTelemetryInput.model_validate(dict(payload))
        )
        with self._session_factory() as session:
            device = session.scalar(select(Device).where(Device.device_id == req.device_id))
            if device is None:
                raise LookupError(f"Device not found: {req.device_id}")

            stmt = select(TelemetryRecord).where(TelemetryRecord.device_id == req.device_id)
            if req.only_anomalies:
                stmt = stmt.where(TelemetryRecord.is_anomaly.is_(True))
            stmt = stmt.order_by(TelemetryRecord.ts.desc(), TelemetryRecord.id.desc()).limit(
                req.limit
            )
            rows = list(session.scalars(stmt).all())

        records = [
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
        return GetDeviceTelemetryOutput(
            device_id=req.device_id,
            records=records,
            count=len(records),
        )

    def detect_device_anomaly(
        self,
        payload: DetectDeviceAnomalyInput | Mapping[str, Any],
    ) -> DetectDeviceAnomalyOutput:
        """Combine rated threshold rules with local statistical/isolation anomaly scoring."""
        req = (
            payload
            if isinstance(payload, DetectDeviceAnomalyInput)
            else DetectDeviceAnomalyInput.model_validate(dict(payload))
        )
        with self._session_factory() as session:
            device = session.scalar(select(Device).where(Device.device_id == req.device_id))
            if device is None:
                raise LookupError(f"Device not found: {req.device_id}")

            rows = list(
                session.scalars(
                    select(TelemetryRecord)
                    .where(TelemetryRecord.device_id == req.device_id)
                    .order_by(TelemetryRecord.ts.desc(), TelemetryRecord.id.desc())
                    .limit(req.window_size)
                ).all()
            )
            all_metric_rows = list(
                session.scalars(
                    select(DeviceMetric)
                    .where(DeviceMetric.device_id == req.device_id)
                    .order_by(DeviceMetric.sort_order.asc(), DeviceMetric.metric_key.asc())
                ).all()
            )
            builtin_overrides = {
                row.metric_key: row for row in all_metric_rows if row.source == "builtin"
            }
            custom_metric_rows = [row for row in all_metric_rows if row.source != "builtin"]

        nominal_rpm = DEFAULT_NOMINAL_RPM_BY_TYPE.get(device.device_type, 1500.0)
        min_rpm = (
            round(float(device.rpm_min_threshold), 1)
            if device.rpm_min_threshold is not None
            else round(nominal_rpm * 0.55, 1)
        )

        if not rows:
            if device.status == DeviceStatus.OFFLINE.value:
                return DetectDeviceAnomalyOutput(
                    device_id=device.device_id,
                    is_anomaly=True,
                    severity=AlertSeverity.CRITICAL,
                    health_score=20.0,
                    findings=[],
                    summary=(
                        f"设备 {device.device_id} 当前状态为 offline 且窗口内无最新遥测数据，"
                        "判定存在通信中断/离线异常。"
                    ),
                )
            return DetectDeviceAnomalyOutput(
                device_id=device.device_id,
                is_anomaly=False,
                severity=AlertSeverity.INFO,
                health_score=100.0,
                findings=[],
                summary=f"设备 {device.device_id} 暂无历史遥测采样数据，当前状态为 {device.status}。",
            )

        latest = rows[0]
        latest_extra = parse_extra_json(latest.extra_json)
        custom_readings: list[CustomMetricReading] = []
        custom_metric_meta: dict[str, DeviceMetric] = {}
        for cm_row in custom_metric_rows:
            if cm_row.metric_key in latest_extra and bool(cm_row.enabled):
                custom_metric_meta[cm_row.metric_key] = cm_row
                cm_sev = (
                    AlertSeverity.CRITICAL
                    if str(cm_row.severity or "").lower() == AlertSeverity.CRITICAL.value
                    else AlertSeverity.WARNING
                )
                custom_readings.append(
                    CustomMetricReading(
                        metric_key=cm_row.metric_key,
                        display_name=cm_row.display_name,
                        unit=cm_row.unit or "",
                        value=latest_extra[cm_row.metric_key],
                        min_threshold=cm_row.min_threshold,
                        max_threshold=cm_row.max_threshold,
                        precision=cm_row.precision,
                        severity=cm_sev,
                    )
                )

        builtin_rules: dict[str, BuiltinMetricRuleConfig] = {}
        for core_key, override in builtin_overrides.items():
            b_sev = (
                AlertSeverity.CRITICAL
                if str(override.severity or "").lower() == AlertSeverity.CRITICAL.value
                else AlertSeverity.WARNING
            )
            builtin_rules[core_key] = BuiltinMetricRuleConfig(
                display_name=override.display_name,
                unit=override.unit,
                min_threshold=override.min_threshold,
                max_threshold=override.max_threshold,
                severity=b_sev,
                enabled=bool(override.enabled),
            )

        is_pure_custom_frame = (
            len(latest_extra) > 0
            and latest.temperature == 0.0
            and latest.vibration == 0.0
            and latest.current == 0.0
            and latest.rpm == 0.0
        )
        if is_pure_custom_frame:
            evaluated_core_metrics: frozenset[str] = frozenset()
        else:
            active_core = set(BUILTIN_METRIC_KEYS)
            for core_key in BUILTIN_METRIC_KEYS:
                override = builtin_overrides.get(core_key)
                if override is not None and (
                    not bool(override.enabled)
                    or (not override.visible and getattr(latest, core_key, None) == 0.0)
                ):
                    active_core.discard(core_key)
            evaluated_core_metrics = frozenset(active_core)

        assessment = compute_health_and_anomaly(
            temperature=latest.temperature,
            vibration=latest.vibration,
            current=latest.current,
            rpm=latest.rpm,
            temp_threshold=device.temp_threshold,
            vibration_threshold=device.vibration_threshold,
            current_threshold=device.current_threshold,
            nominal_rpm=nominal_rpm,
            rpm_min_threshold=device.rpm_min_threshold,
            rpm_max_threshold=device.rpm_max_threshold,
            device_status=device.status,
            custom_metrics=custom_readings,
            evaluated_core_metrics=evaluated_core_metrics,
            builtin_rules=builtin_rules,
        )
        iso_score, stat_deviations = (
            (0.0, [])
            if (is_pure_custom_frame or not evaluated_core_metrics)
            else _compute_isolation_anomaly_score(rows)
        )

        breach_by_metric = {b.metric_name: b for b in assessment.breaches}
        rpm_breached = "rpm" in breach_by_metric

        def _core_finding_threshold(core_key: str, fallback: float, digits: int) -> float:
            if core_key in breach_by_metric:
                return round(breach_by_metric[core_key].threshold_value, digits)
            rule = builtin_rules.get(core_key)
            if rule is not None:
                if rule.max_threshold is not None:
                    return round(rule.max_threshold, digits)
                if rule.min_threshold is not None:
                    return round(rule.min_threshold, digits)
            return round(fallback, digits)

        findings = [
            AnomalyMetricFinding(
                metric="temperature",
                current_value=round(latest.temperature, 2),
                threshold=_core_finding_threshold("temperature", device.temp_threshold, 2),
                exceeded="temperature" in breach_by_metric,
                display_name="温度",
                unit="°C",
            ),
            AnomalyMetricFinding(
                metric="vibration",
                current_value=round(latest.vibration, 3),
                threshold=_core_finding_threshold("vibration", device.vibration_threshold, 3),
                exceeded="vibration" in breach_by_metric,
                display_name="振动",
                unit="mm/s",
            ),
            AnomalyMetricFinding(
                metric="current",
                current_value=round(latest.current, 2),
                threshold=_core_finding_threshold("current", device.current_threshold, 2),
                exceeded="current" in breach_by_metric,
                display_name="电流",
                unit="A",
            ),
            AnomalyMetricFinding(
                metric="rpm",
                current_value=round(latest.rpm, 1),
                threshold=_core_finding_threshold("rpm", min_rpm, 1),
                exceeded=rpm_breached,
                display_name="转速",
                unit="RPM",
            ),
        ]

        for cm in custom_readings:
            if cm.min_threshold is None and cm.max_threshold is None:
                continue
            prec = max(0, min(3, int(cm.precision)))
            breach = breach_by_metric.get(cm.metric_key)
            if breach is not None:
                ref_threshold = breach.threshold_value
                exceeded_flag = True
            else:
                ref_threshold = round(
                    cm.max_threshold if cm.max_threshold is not None else float(cm.min_threshold),
                    prec,
                )
                exceeded_flag = False
            findings.append(
                AnomalyMetricFinding(
                    metric=cm.metric_key,
                    current_value=round(cm.value, prec),
                    threshold=ref_threshold,
                    exceeded=exceeded_flag,
                    display_name=cm.display_name,
                    unit=cm.unit or None,
                )
            )

        stat_anomaly = iso_score >= 0.72 and len(stat_deviations) > 0
        window_anomaly_ratio = sum(1 for r in rows if r.is_anomaly) / len(rows)

        is_anomaly = assessment.is_anomaly or stat_anomaly
        severity = assessment.severity
        if stat_anomaly and severity == AlertSeverity.INFO:
            severity = AlertSeverity.WARNING

        # Blend rule-based health score with isolation score penalty
        iso_penalty = max(0.0, (iso_score - 0.55) * 35.0)
        health_score = round(max(0.0, min(100.0, assessment.health_score - iso_penalty)), 2)

        if not is_anomaly:
            custom_brief = ""
            if custom_readings:
                extra_parts = [
                    f"{cm.display_name} {cm.value:.{max(0, min(3, int(cm.precision)))}f}"
                    f"{' ' + cm.unit if cm.unit else ''}"
                    for cm in custom_readings[:4]
                ]
                custom_brief = f"、扩展指标（{'、'.join(extra_parts)}）"
            summary = (
                f"设备 {device.device_id} 近 {len(rows)} 条遥测运行平稳，各项指标均在额定阈值内"
                f"（温度 {latest.temperature:.1f}°C、振动 {latest.vibration:.2f} mm/s、"
                f"电流 {latest.current:.1f} A、转速 {latest.rpm:.0f} RPM{custom_brief}），"
                f"综合健康分 {health_score:.1f}，孤立评分 {iso_score:.2f}。"
            )
            if stat_deviations:
                summary += (
                    f"（存在轻度统计波动：{', '.join(stat_deviations)}，未达到告警阈值，建议持续观察。）"
                )
        else:
            parts: list[str] = []
            if device.status == DeviceStatus.OFFLINE.value:
                parts.append("设备处于 offline 状态（通信中断）")
            if assessment.breaches:
                breached_labels: list[str] = []
                for b in assessment.breaches:
                    cm_meta = custom_metric_meta.get(b.metric_name)
                    if cm_meta is not None:
                        u = f" {cm_meta.unit}" if cm_meta.unit else ""
                        breached_labels.append(
                            f"{cm_meta.display_name}({b.metric_name})={b.metric_value}{u}(阈值 {b.threshold_value}{u})"
                        )
                    else:
                        breached_labels.append(
                            f"{b.metric_name}={b.metric_value}(阈值 {b.threshold_value})"
                        )
                parts.append(f"阈值越限指标：{'、'.join(breached_labels)}")
            if stat_deviations:
                parts.append(
                    f"孤立统计偏离特征：{', '.join(stat_deviations)}（孤立异常分 {iso_score:.2f}）"
                )
            summary = (
                f"设备 {device.device_id} 检测到{severity.value}级异常（近 {len(rows)} 条窗口异常占比 "
                f"{window_anomaly_ratio * 100:.0f}%，健康分 {health_score:.1f}）："
                + "；".join(parts)
                + "。"
            )

        return DetectDeviceAnomalyOutput(
            device_id=device.device_id,
            is_anomaly=is_anomaly,
            severity=severity,
            health_score=health_score,
            findings=findings,
            summary=summary[:1000],
        )

    def list_active_alerts(
        self,
        payload: ListActiveAlertsInput | Mapping[str, Any] | None = None,
    ) -> ListActiveAlertsOutput:
        """List currently open or acknowledged equipment alerts."""
        req = (
            payload
            if isinstance(payload, ListActiveAlertsInput)
            else ListActiveAlertsInput.model_validate(dict(payload) if payload is not None else {})
        )
        with self._session_factory() as session:
            stmt = select(Alert).where(
                Alert.status.in_((AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value))
            )
            if req.device_id is not None:
                stmt = stmt.where(Alert.device_id == req.device_id)
            if req.line_id is not None:
                stmt = stmt.where(Alert.line_id == req.line_id)
            if req.severity is not None:
                stmt = stmt.where(Alert.severity == req.severity.value)
            stmt = stmt.order_by(Alert.created_at.desc()).limit(req.limit)
            rows = list(session.scalars(stmt).all())

        alerts = [
            AlertSummary(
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
        return ListActiveAlertsOutput(alerts=alerts, total=len(alerts))


def build_telemetry_mcp_server(service: TelemetryMcpService) -> Any:
    """Register ``telemetry-mcp`` tools on a standard ``FastMCP`` server if ``mcp`` is installed.

    Returns ``None`` gracefully when optional ``mcp`` package is not installed.
    """
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError:
        return None

    mcp = FastMCP("telemetry-mcp")

    @mcp.tool()
    def list_devices(
        line_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.list_devices(
                ListDevicesInput(
                    line_id=line_id,
                    status=DeviceStatus(status) if status else None,
                    limit=limit,
                )
            )
            return McpToolEnvelope(
                ok=True,
                tool="list_devices",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="list_devices",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def get_device_telemetry(
        device_id: str,
        limit: int = 20,
        only_anomalies: bool = False,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.get_device_telemetry(
                GetDeviceTelemetryInput(
                    device_id=device_id,
                    limit=limit,
                    only_anomalies=only_anomalies,
                )
            )
            return McpToolEnvelope(
                ok=True,
                tool="get_device_telemetry",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="get_device_telemetry",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def detect_device_anomaly(device_id: str, window_size: int = 10) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.detect_device_anomaly(
                DetectDeviceAnomalyInput(device_id=device_id, window_size=window_size)
            )
            return McpToolEnvelope(
                ok=True,
                tool="detect_device_anomaly",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="detect_device_anomaly",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    @mcp.tool()
    def list_active_alerts(
        device_id: str | None = None,
        line_id: str | None = None,
        severity: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.list_active_alerts(
                ListActiveAlertsInput(
                    device_id=device_id,
                    line_id=line_id,
                    severity=AlertSeverity(severity) if severity else None,
                    limit=limit,
                )
            )
            return McpToolEnvelope(
                ok=True,
                tool="list_active_alerts",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="list_active_alerts",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    return mcp


__all__ = [
    "TelemetryMcpService",
    "build_telemetry_mcp_server",
    "execute_readonly_sql",
    "open_readonly_sqlite_connection",
]
