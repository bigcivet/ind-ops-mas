"""MQTT payload validation, health scoring, anomaly alerting, and SQLite ingestion."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertSeverity,
    AlertStatus,
    DeviceStatus,
    utc_now,
)
from ind_ops_mas.contracts.mqtt import (
    MQTT_TOPIC_PREFIX,
    AlertEventPayload,
    DeviceStatusPayload,
    MqttChannel,
    ParsedMqttTopic,
    TelemetryPayload,
    parse_mqtt_topic,
)
from ind_ops_mas.db.models import Alert, Device, TelemetryRecord

logger = logging.getLogger(__name__)

DEFAULT_NOMINAL_RPM_BY_TYPE: Final[dict[str, float]] = {
    "cnc_machine": 3200.0,
    "hydraulic_pump": 1750.0,
    "induction_motor": 1480.0,
    "air_compressor": 2950.0,
    "welding_robot": 900.0,
    "conveyor_drive": 1200.0,
}

DEFAULT_THRESHOLDS_BY_TYPE: Final[dict[str, tuple[float, float, float]]] = {
    "cnc_machine": (75.0, 6.0, 38.0),
    "hydraulic_pump": (70.0, 7.5, 32.0),
    "induction_motor": (85.0, 5.5, 45.0),
    "air_compressor": (90.0, 8.0, 55.0),
    "welding_robot": (65.0, 4.5, 28.0),
    "conveyor_drive": (68.0, 6.5, 24.0),
}

_FALLBACK_THRESHOLDS: Final[tuple[float, float, float]] = (80.0, 7.5, 45.0)
_LINE_ID_RE = re.compile(LINE_ID_PATTERN)
_DEVICE_ID_RE = re.compile(DEVICE_ID_PATTERN)


def default_thresholds_for_device_type(device_type: str) -> tuple[float, float, float]:
    """Return ``(temp_threshold, vibration_threshold, current_threshold)`` defaults."""
    return DEFAULT_THRESHOLDS_BY_TYPE.get(device_type, _FALLBACK_THRESHOLDS)

_SEVERITY_RANK: Final[dict[str, int]] = {
    AlertSeverity.INFO.value: 1,
    AlertSeverity.WARNING.value: 2,
    AlertSeverity.CRITICAL.value: 3,
}


@dataclass(frozen=True)
class ThresholdBreach:
    """Single threshold breach discovered during telemetry evaluation."""

    category: str
    metric_name: str
    metric_value: float
    threshold_value: float
    severity: AlertSeverity
    message: str


@dataclass(frozen=True)
class HealthAssessment:
    """Computed equipment health score and threshold breach summary."""

    health_score: float
    is_anomaly: bool
    severity: AlertSeverity
    breaches: tuple[ThresholdBreach, ...] = ()


@dataclass
class MqttIngestResult:
    """Outcome summary returned after ingesting a single MQTT or HTTP telemetry message."""

    channel: MqttChannel
    device_id: str
    line_id: str
    telemetry_record_id: int | None = None
    alerts_created: list[str] = field(default_factory=list)
    alerts_updated: list[str] = field(default_factory=list)
    device_status_updated: bool = False
    health_score: float | None = None
    is_anomaly: bool = False


def compute_health_and_anomaly(
    *,
    temperature: float,
    vibration: float,
    current: float,
    rpm: float,
    temp_threshold: float,
    vibration_threshold: float,
    current_threshold: float,
    nominal_rpm: float | None = None,
    rpm_min_threshold: float | None = None,
    rpm_max_threshold: float | None = None,
    device_status: DeviceStatus | str = DeviceStatus.RUNNING,
) -> HealthAssessment:
    """Evaluate telemetry metrics against rated device thresholds to score health.

    Pure local deterministic computation yielding a 0..100 health score and
    structured threshold breaches.
    """
    status_enum = (
        device_status
        if isinstance(device_status, DeviceStatus)
        else DeviceStatus(str(device_status))
    )

    breaches: list[ThresholdBreach] = []
    penalty = 0.0

    # Temperature check
    if temp_threshold > 0:
        temp_ratio = temperature / temp_threshold
        if temp_ratio > 1.0:
            sev = AlertSeverity.CRITICAL if temp_ratio >= 1.15 else AlertSeverity.WARNING
            penalty += min(45.0, 22.0 + (temp_ratio - 1.0) * 110.0)
            breaches.append(
                ThresholdBreach(
                    category="over_temperature",
                    metric_name="temperature",
                    metric_value=round(temperature, 2),
                    threshold_value=round(temp_threshold, 2),
                    severity=sev,
                    message=(
                        f"设备温度 {temperature:.1f}°C 超过额定阈值 {temp_threshold:.1f}°C "
                        f"({temp_ratio * 100:.0f}%)。"
                    ),
                )
            )
        elif temp_ratio > 0.85:
            penalty += (temp_ratio - 0.85) * 40.0

    # Vibration check
    if vibration_threshold > 0:
        vib_ratio = vibration / vibration_threshold
        if vib_ratio > 1.0:
            sev = AlertSeverity.CRITICAL if vib_ratio >= 1.30 else AlertSeverity.WARNING
            penalty += min(45.0, 22.0 + (vib_ratio - 1.0) * 95.0)
            breaches.append(
                ThresholdBreach(
                    category="high_vibration",
                    metric_name="vibration",
                    metric_value=round(vibration, 2),
                    threshold_value=round(vibration_threshold, 2),
                    severity=sev,
                    message=(
                        f"设备振动 {vibration:.2f} mm/s RMS 超过额定阈值 "
                        f"{vibration_threshold:.2f} mm/s RMS ({vib_ratio * 100:.0f}%)。"
                    ),
                )
            )
        elif vib_ratio > 0.82:
            penalty += (vib_ratio - 0.82) * 35.0

    # Current check
    if current_threshold > 0:
        curr_ratio = current / current_threshold
        if curr_ratio > 1.0:
            sev = AlertSeverity.CRITICAL if curr_ratio >= 1.20 else AlertSeverity.WARNING
            penalty += min(42.0, 20.0 + (curr_ratio - 1.0) * 105.0)
            breaches.append(
                ThresholdBreach(
                    category="overcurrent",
                    metric_name="current",
                    metric_value=round(current, 2),
                    threshold_value=round(current_threshold, 2),
                    severity=sev,
                    message=(
                        f"运行电流 {current:.1f} A 超过额定阈值 {current_threshold:.1f} A "
                        f"({curr_ratio * 100:.0f}%)。"
                    ),
                )
            )
        elif curr_ratio > 0.85:
            penalty += (curr_ratio - 0.85) * 35.0

    # RPM drop / stall check (device-level rpm_min_threshold overrides type nominal default)
    if status_enum not in (DeviceStatus.IDLE, DeviceStatus.MAINTENANCE, DeviceStatus.OFFLINE):
        effective_min_rpm: float | None = None
        if rpm_min_threshold is not None and rpm_min_threshold > 0:
            effective_min_rpm = float(rpm_min_threshold)
        elif nominal_rpm is not None and nominal_rpm > 0:
            effective_min_rpm = nominal_rpm * 0.55

        if effective_min_rpm is not None and rpm < effective_min_rpm:
            denom = (
                nominal_rpm
                if (nominal_rpm is not None and nominal_rpm > 0)
                else effective_min_rpm / 0.55
            )
            rpm_ratio = rpm / max(denom, 1.0)
            sev = (
                AlertSeverity.CRITICAL
                if (rpm < effective_min_rpm * 0.65 or rpm_ratio < 0.35)
                else AlertSeverity.WARNING
            )
            penalty += min(42.0, 20.0 + max(0.0, 0.55 - rpm_ratio) * 65.0)
            breaches.append(
                ThresholdBreach(
                    category="rpm_drop",
                    metric_name="rpm",
                    metric_value=round(rpm, 1),
                    threshold_value=round(effective_min_rpm, 1),
                    severity=sev,
                    message=(
                        f"设备转速跌落至 {rpm:.0f} RPM（下限 {effective_min_rpm:.0f} RPM），"
                        "疑似失速或传动打滑。"
                    ),
                )
            )

        if rpm_max_threshold is not None and rpm_max_threshold > 0 and rpm > rpm_max_threshold:
            over_ratio = rpm / rpm_max_threshold
            sev = AlertSeverity.CRITICAL if over_ratio >= 1.15 else AlertSeverity.WARNING
            penalty += min(42.0, 20.0 + (over_ratio - 1.0) * 95.0)
            breaches.append(
                ThresholdBreach(
                    category="overspeed",
                    metric_name="rpm",
                    metric_value=round(rpm, 1),
                    threshold_value=round(rpm_max_threshold, 1),
                    severity=sev,
                    message=(
                        f"设备转速 {rpm:.0f} RPM 超过额定上限 {rpm_max_threshold:.0f} RPM "
                        f"({over_ratio * 100:.0f}%)，存在超速风险。"
                    ),
                )
            )

    if status_enum == DeviceStatus.OFFLINE:
        penalty = max(penalty, 60.0)

    health_score = round(max(0.0, min(100.0, 100.0 - penalty)), 2)
    is_anomaly = len(breaches) > 0 or status_enum == DeviceStatus.OFFLINE

    highest_severity = AlertSeverity.INFO
    for breach in breaches:
        if _SEVERITY_RANK[breach.severity.value] > _SEVERITY_RANK[highest_severity.value]:
            highest_severity = breach.severity
    if status_enum == DeviceStatus.OFFLINE:
        highest_severity = AlertSeverity.CRITICAL

    return HealthAssessment(
        health_score=health_score,
        is_anomaly=is_anomaly,
        severity=highest_severity,
        breaches=tuple(breaches),
    )


def _decode_raw_payload(raw: str | bytes | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise TypeError("MQTT JSON payload must be a JSON object.")
        return parsed
    if isinstance(raw, Mapping):
        return dict(raw)
    raise TypeError(f"Unsupported MQTT payload type: {type(raw).__name__}")


class MqttTelemetryIngestor:
    """Validates MQTT device messages, writes telemetry, and manages alert deduplication."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        *,
        topic_prefix: str = MQTT_TOPIC_PREFIX,
    ) -> None:
        self._session_factory = session_factory
        self._topic_prefix = topic_prefix

    @property
    def topic_prefix(self) -> str:
        """Configured MQTT topic root prefix."""
        return self._topic_prefix

    def ingest_to_db(
        self,
        topic: str,
        payload: str
        | bytes
        | Mapping[str, Any]
        | TelemetryPayload
        | DeviceStatusPayload
        | AlertEventPayload,
        *,
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        """Open a managed session from ``session_factory`` and ingest a single MQTT message."""
        if self._session_factory is None:
            raise RuntimeError(
                "MqttTelemetryIngestor was initialized without session_factory; "
                "call ingest_message(session, ...) instead."
            )
        with self._session_factory() as session:
            result = self.ingest_message(
                session,
                topic,
                payload,
                allow_cross_protocol=allow_cross_protocol,
            )
            session.commit()
            return result

    def _resolve_topic(self, session: Session, topic: str) -> ParsedMqttTopic:
        """Resolve canonical 5-segment, shorthand 4-segment, or custom device mqtt_topic."""
        try:
            return parse_mqtt_topic(topic, prefix=self._topic_prefix)
        except ValueError:
            pass

        if isinstance(topic, str) and topic and "+" not in topic and "#" not in topic:
            parts = topic.split("/")
            if len(parts) == 4 and parts[0] == self._topic_prefix:
                _, line_id, device_id, channel_raw = parts
                if _LINE_ID_RE.fullmatch(line_id) and _DEVICE_ID_RE.fullmatch(device_id):
                    try:
                        channel = MqttChannel(channel_raw)
                        return ParsedMqttTopic(
                            prefix=self._topic_prefix,
                            line_id=line_id,
                            device_id=device_id,
                            channel=channel,
                        )
                    except ValueError:
                        pass

            custom_dev = session.scalar(select(Device).where(Device.mqtt_topic == topic))
            if custom_dev is not None:
                return ParsedMqttTopic(
                    prefix=self._topic_prefix,
                    line_id=custom_dev.line_id,
                    device_id=custom_dev.device_id,
                    channel=MqttChannel.TELEMETRY,
                )

        # Re-raise canonical parse error for invalid topics
        return parse_mqtt_topic(topic, prefix=self._topic_prefix)

    @staticmethod
    def _normalize_telemetry_dict(
        raw: dict[str, Any],
        *,
        topic_line_id: str,
        topic_device_id: str,
    ) -> dict[str, Any]:
        """Allow external devices to omit device_id/line_id/health_score/ts in JSON."""
        data = dict(raw)
        if "timestamp" in data and "ts" not in data:
            data["ts"] = data.pop("timestamp")
        else:
            data.pop("timestamp", None)
        data.pop("status_hint", None)
        data.pop("extra", None)
        data.setdefault("device_id", topic_device_id)
        data.setdefault("line_id", topic_line_id)
        data.setdefault("health_score", 100.0)
        return data

    def ingest_http_telemetry(
        self,
        session: Session,
        device: Device,
        *,
        temperature: float,
        vibration: float,
        current: float,
        rpm: float,
        ts: datetime | None = None,
    ) -> MqttIngestResult:
        """Ingest HTTP-pushed telemetry through the exact same pipeline as MQTT telemetry."""
        payload = TelemetryPayload(
            device_id=device.device_id,
            line_id=device.line_id,
            ts=ts or utc_now(),
            temperature=temperature,
            vibration=vibration,
            current=current,
            rpm=rpm,
            health_score=100.0,
            is_anomaly=False,
        )
        return self._ingest_telemetry(session, payload, allow_cross_protocol=True)

    def ingest_message(
        self,
        session: Session,
        topic: str,
        payload: str
        | bytes
        | Mapping[str, Any]
        | TelemetryPayload
        | DeviceStatusPayload
        | AlertEventPayload,
        *,
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        """Validate topic and payload against contracts and persist into ``session``.

        Supports canonical 5-segment (``factory/{line}/device/{dev}/{channel}``),
        shorthand 4-segment (``factory/{line}/{dev}/{channel}``), and custom
        registered ``devices.mqtt_topic`` bindings.
        """
        parsed_topic = self._resolve_topic(session, topic)

        if parsed_topic.channel == MqttChannel.TELEMETRY:
            if isinstance(payload, TelemetryPayload):
                model = payload
            else:
                decoded = _decode_raw_payload(payload)
                normalized = self._normalize_telemetry_dict(
                    decoded,
                    topic_line_id=parsed_topic.line_id,
                    topic_device_id=parsed_topic.device_id,
                )
                model = TelemetryPayload.model_validate(normalized)
            self._verify_topic_payload_alignment(parsed_topic.line_id, parsed_topic.device_id, model)
            return self._ingest_telemetry(
                session,
                model,
                allow_cross_protocol=allow_cross_protocol,
            )

        if parsed_topic.channel == MqttChannel.STATUS:
            model = (
                payload
                if isinstance(payload, DeviceStatusPayload)
                else DeviceStatusPayload.model_validate(_decode_raw_payload(payload))
            )
            self._verify_topic_payload_alignment(parsed_topic.line_id, parsed_topic.device_id, model)
            return self._ingest_status(
                session,
                model,
                allow_cross_protocol=allow_cross_protocol,
            )

        model = (
            payload
            if isinstance(payload, AlertEventPayload)
            else AlertEventPayload.model_validate(_decode_raw_payload(payload))
        )
        self._verify_topic_payload_alignment(parsed_topic.line_id, parsed_topic.device_id, model)
        return self._ingest_alert(
            session,
            model,
            allow_cross_protocol=allow_cross_protocol,
        )

    @staticmethod
    def _verify_topic_payload_alignment(
        topic_line_id: str,
        topic_device_id: str,
        payload: TelemetryPayload | DeviceStatusPayload | AlertEventPayload,
    ) -> None:
        if payload.device_id != topic_device_id:
            raise ValueError(
                f"MQTT payload device_id {payload.device_id!r} does not match "
                f"topic device_id {topic_device_id!r}."
            )
        if payload.line_id != topic_line_id:
            raise ValueError(
                f"MQTT payload line_id {payload.line_id!r} does not match "
                f"topic line_id {topic_line_id!r}."
            )

    @staticmethod
    def _get_registered_device(session: Session, device_id: str) -> Device:
        device = session.scalar(select(Device).where(Device.device_id == device_id))
        if device is None:
            raise LookupError(f"Device {device_id!r} is not registered in devices table.")
        return device

    @staticmethod
    def _upsert_active_alert(
        session: Session,
        *,
        device: Device,
        category: str,
        severity: AlertSeverity,
        message: str,
        created_at: datetime,
        preferred_alert_id: str | None = None,
    ) -> tuple[str, bool]:
        """Create a new alert or deduplicate/update an existing active alert.

        Returns ``(alert_id, created)`` where ``created=True`` if a new row was inserted.
        """
        existing: Alert | None = None
        if preferred_alert_id:
            existing = session.scalar(select(Alert).where(Alert.alert_id == preferred_alert_id))
            if existing is not None and existing.device_id != device.device_id:
                raise ValueError(
                    f"Alert {preferred_alert_id!r} belongs to device {existing.device_id!r}; "
                    f"refusing cross-device overwrite from {device.device_id!r}."
                )

        if existing is None:
            existing = session.scalar(
                select(Alert)
                .where(
                    Alert.device_id == device.device_id,
                    Alert.category == category,
                    Alert.status.in_((AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)),
                )
                .order_by(Alert.created_at.desc())
            )

        if existing is not None:
            if _SEVERITY_RANK[severity.value] > _SEVERITY_RANK[existing.severity]:
                existing.severity = severity.value
            existing.message = message
            if existing.status == AlertStatus.RESOLVED.value:
                existing.status = AlertStatus.OPEN.value
                existing.resolved_at = None
            session.flush()
            return existing.alert_id, False

        alert_id = preferred_alert_id or f"alert-{uuid.uuid4().hex[:12]}"
        alert = Alert(
            alert_id=alert_id,
            device_id=device.device_id,
            line_id=device.line_id,
            severity=severity.value,
            category=category,
            message=message,
            status=AlertStatus.OPEN.value,
            created_at=created_at,
            resolved_at=None,
        )
        session.add(alert)
        session.flush()
        return alert.alert_id, True

    @staticmethod
    def _enforce_mqtt_protocol(device: Device, *, channel: MqttChannel) -> None:
        if (device.protocol or "mqtt").strip().lower() == "http":
            logger.warning(
                "Rejected MQTT %s message for HTTP-only device %r (cross-protocol isolation).",
                channel.value,
                device.device_id,
            )
            raise PermissionError(
                f"Device {device.device_id!r} is configured for HTTP ingestion "
                f"(protocol='http') and rejects unauthenticated MQTT {channel.value} writes."
            )

    def _ingest_telemetry(
        self,
        session: Session,
        payload: TelemetryPayload,
        *,
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        device = self._get_registered_device(session, payload.device_id)
        if not allow_cross_protocol:
            self._enforce_mqtt_protocol(device, channel=MqttChannel.TELEMETRY)
        nominal_rpm = DEFAULT_NOMINAL_RPM_BY_TYPE.get(device.device_type)
        default_temp, default_vib, default_curr = default_thresholds_for_device_type(
            device.device_type
        )
        eff_temp = (
            float(device.temp_threshold) if device.temp_threshold is not None else default_temp
        )
        eff_vib = (
            float(device.vibration_threshold)
            if device.vibration_threshold is not None
            else default_vib
        )
        eff_curr = (
            float(device.current_threshold)
            if device.current_threshold is not None
            else default_curr
        )

        assessment = compute_health_and_anomaly(
            temperature=payload.temperature,
            vibration=payload.vibration,
            current=payload.current,
            rpm=payload.rpm,
            temp_threshold=eff_temp,
            vibration_threshold=eff_vib,
            current_threshold=eff_curr,
            nominal_rpm=nominal_rpm,
            rpm_min_threshold=device.rpm_min_threshold,
            rpm_max_threshold=device.rpm_max_threshold,
            device_status=device.status,
        )

        effective_anomaly = payload.is_anomaly or assessment.is_anomaly
        effective_health = (
            min(payload.health_score, assessment.health_score)
            if effective_anomaly
            else assessment.health_score
        )
        effective_health = round(max(0.0, min(100.0, effective_health)), 2)

        record = TelemetryRecord(
            device_id=device.device_id,
            ts=payload.ts,
            temperature=payload.temperature,
            vibration=payload.vibration,
            current=payload.current,
            rpm=payload.rpm,
            health_score=effective_health,
            is_anomaly=effective_anomaly,
        )
        session.add(record)
        session.flush()

        result = MqttIngestResult(
            channel=MqttChannel.TELEMETRY,
            device_id=device.device_id,
            line_id=device.line_id,
            telemetry_record_id=record.id,
            health_score=effective_health,
            is_anomaly=effective_anomaly,
        )

        if assessment.breaches:
            for breach in assessment.breaches:
                alert_id, created = self._upsert_active_alert(
                    session,
                    device=device,
                    category=breach.category,
                    severity=breach.severity,
                    message=breach.message,
                    created_at=payload.ts,
                )
                if created:
                    result.alerts_created.append(alert_id)
                else:
                    result.alerts_updated.append(alert_id)

            if device.status not in (DeviceStatus.MAINTENANCE.value, DeviceStatus.OFFLINE.value):
                target_status = (
                    DeviceStatus.FAULT.value
                    if assessment.severity == AlertSeverity.CRITICAL
                    else DeviceStatus.WARNING.value
                )
                if device.status != target_status:
                    device.status = target_status
                    device.updated_at = payload.ts
                    result.device_status_updated = True
                    session.flush()

        return result

    def _ingest_status(
        self,
        session: Session,
        payload: DeviceStatusPayload,
        *,
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        device = self._get_registered_device(session, payload.device_id)
        if not allow_cross_protocol:
            self._enforce_mqtt_protocol(device, channel=MqttChannel.STATUS)
        result = MqttIngestResult(
            channel=MqttChannel.STATUS,
            device_id=device.device_id,
            line_id=device.line_id,
        )

        # HITL maintenance lock: MQTT status updates cannot override operator-approved maintenance
        if (
            device.status == DeviceStatus.MAINTENANCE.value
            and payload.status != DeviceStatus.MAINTENANCE
        ):
            logger.info(
                "Ignoring MQTT status transition %r -> %r for device %r locked in maintenance.",
                device.status,
                payload.status.value,
                device.device_id,
            )
            device.updated_at = payload.ts
            session.flush()
            return result

        if device.status != payload.status.value:
            device.status = payload.status.value
            result.device_status_updated = True
        device.updated_at = payload.ts
        session.flush()

        if payload.status == DeviceStatus.OFFLINE:
            msg = payload.message or f"设备 {device.device_id} 心跳超时，MQTT 状态上报为 offline。"
            alert_id, created = self._upsert_active_alert(
                session,
                device=device,
                category="comm_loss",
                severity=AlertSeverity.CRITICAL,
                message=msg,
                created_at=payload.ts,
            )
            if created:
                result.alerts_created.append(alert_id)
            else:
                result.alerts_updated.append(alert_id)

        return result

    def _ingest_alert(
        self,
        session: Session,
        payload: AlertEventPayload,
        *,
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        device = self._get_registered_device(session, payload.device_id)
        if payload.alert_id:
            existing = session.scalar(select(Alert).where(Alert.alert_id == payload.alert_id))
            if existing is not None and existing.device_id != device.device_id:
                raise ValueError(
                    f"Alert {payload.alert_id!r} belongs to device {existing.device_id!r}; "
                    f"refusing cross-device overwrite from {device.device_id!r}."
                )
        if not allow_cross_protocol:
            self._enforce_mqtt_protocol(device, channel=MqttChannel.ALERT)
        result = MqttIngestResult(
            channel=MqttChannel.ALERT,
            device_id=device.device_id,
            line_id=device.line_id,
        )

        alert_id, created = self._upsert_active_alert(
            session,
            device=device,
            category=payload.category,
            severity=payload.severity,
            message=payload.message,
            created_at=payload.ts,
            preferred_alert_id=payload.alert_id,
        )
        if created:
            result.alerts_created.append(alert_id)
        else:
            result.alerts_updated.append(alert_id)

        if device.status not in (DeviceStatus.MAINTENANCE.value, DeviceStatus.OFFLINE.value):
            if payload.severity == AlertSeverity.CRITICAL and device.status != DeviceStatus.FAULT.value:
                device.status = DeviceStatus.FAULT.value
                device.updated_at = payload.ts
                result.device_status_updated = True
                session.flush()
            elif (
                payload.severity == AlertSeverity.WARNING
                and device.status == DeviceStatus.RUNNING.value
            ):
                device.status = DeviceStatus.WARNING.value
                device.updated_at = payload.ts
                result.device_status_updated = True
                session.flush()

        return result

    def subscribe_broker_once(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 1883,
        client_id: str = "ind-ops-mas-ingestor",
        username: str = "",
        password: str = "",
        duration_seconds: float = 1.0,
    ) -> dict[str, Any]:
        """Connect to an external MQTT broker briefly if ``paho-mqtt`` is available.

        Gracefully degrades without raising if ``paho-mqtt`` is missing or the broker
        is unreachable on localhost.
        """
        try:
            import paho.mqtt.client as mqtt_client  # type: ignore[import-not-found]
        except ImportError:
            return {
                "connected": False,
                "degraded": True,
                "ingested_count": 0,
                "error": "paho-mqtt is not installed; use in-process direct ingestion mode.",
                "ts": utc_now().isoformat(),
            }

        ingested = 0
        errors: list[str] = []

        def _on_message(_client: Any, _userdata: Any, msg: Any) -> None:
            nonlocal ingested
            try:
                self.ingest_to_db(msg.topic, msg.payload)
                ingested += 1
            except Exception as exc:  # noqa: BLE001  # pragma: no cover - external broker path
                errors.append(str(exc))

        try:
            client = mqtt_client.Client(client_id=client_id)
            if username:
                client.username_pw_set(username, password)
            client.on_message = _on_message
            client.connect(host, port, keepalive=15)
            client.subscribe(f"{self._topic_prefix}/+/device/+/+")
            client.loop_start()
            import time

            time.sleep(max(0.1, duration_seconds))
            client.loop_stop()
            client.disconnect()
            return {
                "connected": True,
                "degraded": False,
                "ingested_count": ingested,
                "error": "; ".join(errors) if errors else None,
                "ts": utc_now().isoformat(),
            }
        except Exception as exc:  # noqa: BLE001 - graceful degradation when broker unavailable
            return {
                "connected": False,
                "degraded": True,
                "ingested_count": ingested,
                "error": f"Unable to connect to MQTT broker {host}:{port}: {exc}",
                "ts": utc_now().isoformat(),
            }


__all__ = [
    "DEFAULT_NOMINAL_RPM_BY_TYPE",
    "DEFAULT_THRESHOLDS_BY_TYPE",
    "HealthAssessment",
    "MqttIngestResult",
    "MqttTelemetryIngestor",
    "ThresholdBreach",
    "compute_health_and_anomaly",
    "default_thresholds_for_device_type",
]
