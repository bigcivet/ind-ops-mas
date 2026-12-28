"""MQTT payload validation, health scoring, anomaly alerting, and SQLite ingestion."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Final

from sqlalchemy import desc, func, select, update
from sqlalchemy.exc import IntegrityError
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
from ind_ops_mas.db.models import Alert, Device, DeviceMetric, TelemetryRecord
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.thing_model import (
    BUILTIN_METRIC_KEYS,
    MAX_CUSTOM_METRICS_PER_DEVICE,
    RESERVED_PAYLOAD_ENVELOPE_KEYS,
    coerce_finite_metric_number,
    default_display_name_for_metric,
    extract_extra_metrics,
    is_valid_extra_metric_key,
    parse_extra_json,
)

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
    "hydraulic_press": (68.0, 6.5, 42.0),
    "induction_motor": (85.0, 5.5, 45.0),
    "spindle_motor": (85.0, 4.5, 40.0),
    "air_compressor": (90.0, 8.0, 55.0),
    "cooling_pump": (65.0, 5.5, 25.0),
    "welding_robot": (65.0, 4.5, 28.0),
    "conveyor_drive": (68.0, 6.5, 24.0),
    "vibration_sensor": (75.0, 6.5, 45.0),
    "temperature_sensor": (75.0, 7.5, 45.0),
}

_FALLBACK_THRESHOLDS: Final[tuple[float, float, float]] = (80.0, 7.5, 45.0)
_LINE_ID_RE = re.compile(LINE_ID_PATTERN)
_DEVICE_ID_RE = re.compile(DEVICE_ID_PATTERN)


def _ensure_utc(ts: datetime) -> datetime:
    """Normalize naive datetimes as UTC and convert aware datetimes to UTC."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def default_thresholds_for_device_type(device_type: str) -> tuple[float, float, float]:
    """Return ``(temp_threshold, vibration_threshold, current_threshold)`` defaults."""
    return DEFAULT_THRESHOLDS_BY_TYPE.get(device_type, _FALLBACK_THRESHOLDS)

_SEVERITY_RANK: Final[dict[str, int]] = {
    AlertSeverity.INFO.value: 1,
    AlertSeverity.WARNING.value: 2,
    AlertSeverity.CRITICAL.value: 3,
}

DEFAULT_RECOVERY_CONSECUTIVE_NORMAL_FRAMES: Final[int] = 3
_OBSERVED_CORE_EXTRA_KEY: Final[str] = "_observed_core"
_RECOVERY_SCAN_MAX_RECORDS: Final[int] = 100

_CORE_CATEGORY_TO_METRIC: Final[dict[str, str]] = {
    "over_temperature": "temperature",
    "high_vibration": "vibration",
    "overcurrent": "current",
    "rpm_drop": "rpm",
    "overspeed": "rpm",
}


def _parse_observed_core_metrics(raw_extra_json: str | None) -> frozenset[str]:
    """Return the set of core metric keys genuinely observed on a telemetry record.

    Full telemetry frames and legacy rows omit ``_observed_core`` and therefore
    represent genuine observations of all 4 built-in core metrics. Partial frames
    persist ``_observed_core`` inside ``extra_json`` (which ``parse_extra_json``
    and auto-discovery strictly filter out) so backfilled values are never counted
    as real recovery observations.
    """
    if raw_extra_json and isinstance(raw_extra_json, str):
        try:
            parsed = json.loads(raw_extra_json)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, Mapping):
            raw_obs = parsed.get(_OBSERVED_CORE_EXTRA_KEY)
            if isinstance(raw_obs, list):
                return frozenset(
                    k for k in raw_obs if isinstance(k, str) and k in BUILTIN_METRIC_KEYS
                )
    return frozenset(BUILTIN_METRIC_KEYS)


def _compute_target_device_status(
    remaining_active_alerts: Sequence[Alert],
    *,
    frame_breach_severity: AlertSeverity | None,
    payload_is_anomaly: bool,
) -> str:
    """Compute target operational status from the max severity of live breaches and active alerts."""
    highest_rank = 0
    if frame_breach_severity is not None:
        highest_rank = max(highest_rank, _SEVERITY_RANK.get(frame_breach_severity.value, 0))
    for alert in remaining_active_alerts:
        highest_rank = max(highest_rank, _SEVERITY_RANK.get(str(alert.severity), 0))

    if highest_rank >= _SEVERITY_RANK[AlertSeverity.CRITICAL.value]:
        return DeviceStatus.FAULT.value
    if highest_rank >= _SEVERITY_RANK[AlertSeverity.WARNING.value] or payload_is_anomaly:
        return DeviceStatus.WARNING.value
    return DeviceStatus.RUNNING.value


@dataclass(frozen=True)
class BuiltinMetricRuleConfig:
    """Per-device dynamic rule override for a built-in core metric."""

    display_name: str | None = None
    unit: str | None = None
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: AlertSeverity = AlertSeverity.WARNING
    enabled: bool = True


@dataclass(frozen=True)
class CustomMetricReading:
    """Single extension thing-model metric reading and its configured alert thresholds."""

    metric_key: str
    display_name: str
    unit: str
    value: float
    min_threshold: float | None = None
    max_threshold: float | None = None
    precision: int = 1
    severity: AlertSeverity = AlertSeverity.WARNING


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
    alerts_resolved: list[str] = field(default_factory=list)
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
    custom_metrics: Sequence[CustomMetricReading] = (),
    evaluated_core_metrics: frozenset[str] | set[str] | None = None,
    builtin_rules: Mapping[str, BuiltinMetricRuleConfig] | None = None,
) -> HealthAssessment:
    """Evaluate telemetry metrics against rated device thresholds to score health.

    Pure local deterministic computation yielding a 0..100 health score and
    structured threshold breaches across both the 4 core metrics and any
    configured custom thing-model extension metrics.
    """
    status_enum = (
        device_status
        if isinstance(device_status, DeviceStatus)
        else DeviceStatus(str(device_status))
    )
    rules_map = builtin_rules or {}
    disabled_core = {
        key for key, cfg in rules_map.items() if key in BUILTIN_METRIC_KEYS and not cfg.enabled
    }
    base_core_scope = (
        frozenset(BUILTIN_METRIC_KEYS)
        if evaluated_core_metrics is None
        else frozenset(evaluated_core_metrics)
    )
    core_scope = base_core_scope - disabled_core

    breaches: list[ThresholdBreach] = []
    penalty = 0.0

    # Temperature check (when a builtin rule exists, its max_threshold is authoritative; None skips upper check)
    temp_rule = rules_map.get("temperature")
    if "temperature" in core_scope:
        eff_temp_max = (
            temp_rule.max_threshold
            if temp_rule is not None
            else (temp_threshold if temp_threshold > 0 else None)
        )
        if eff_temp_max is not None and eff_temp_max > 0:
            temp_ratio = temperature / eff_temp_max
            if temp_ratio > 1.0:
                sev = (
                    AlertSeverity.CRITICAL
                    if (temp_rule is not None and temp_rule.severity == AlertSeverity.CRITICAL)
                    or temp_ratio >= 1.15
                    else AlertSeverity.WARNING
                )
                penalty += min(45.0, 22.0 + (temp_ratio - 1.0) * 110.0)
                breaches.append(
                    ThresholdBreach(
                        category="over_temperature",
                        metric_name="temperature",
                        metric_value=round(temperature, 2),
                        threshold_value=round(eff_temp_max, 2),
                        severity=sev,
                        message=(
                            f"设备温度 {temperature:.1f}°C 超过额定阈值 {eff_temp_max:.1f}°C "
                            f"({temp_ratio * 100:.0f}%)。"
                        ),
                    )
                )
            elif temp_ratio > 0.85:
                penalty += (temp_ratio - 0.85) * 40.0
        if (
            temp_rule is not None
            and temp_rule.min_threshold is not None
            and temperature < temp_rule.min_threshold
        ):
            denom = max(abs(temp_rule.min_threshold), 1.0)
            undershoot = (temp_rule.min_threshold - temperature) / denom
            sev = (
                AlertSeverity.CRITICAL
                if temp_rule.severity == AlertSeverity.CRITICAL or undershoot >= 0.15
                else AlertSeverity.WARNING
            )
            penalty += min(45.0, 22.0 + undershoot * 100.0)
            breaches.append(
                ThresholdBreach(
                    category="over_temperature",
                    metric_name="temperature",
                    metric_value=round(temperature, 2),
                    threshold_value=round(temp_rule.min_threshold, 2),
                    severity=sev,
                    message=(
                        f"设备温度 {temperature:.1f}°C 低于额定下限 "
                        f"{temp_rule.min_threshold:.1f}°C。"
                    ),
                )
            )

    # Vibration check
    vib_rule = rules_map.get("vibration")
    if "vibration" in core_scope:
        eff_vib_max = (
            vib_rule.max_threshold
            if vib_rule is not None
            else (vibration_threshold if vibration_threshold > 0 else None)
        )
        if eff_vib_max is not None and eff_vib_max > 0:
            vib_ratio = vibration / eff_vib_max
            if vib_ratio > 1.0:
                sev = (
                    AlertSeverity.CRITICAL
                    if (vib_rule is not None and vib_rule.severity == AlertSeverity.CRITICAL)
                    or vib_ratio >= 1.30
                    else AlertSeverity.WARNING
                )
                penalty += min(45.0, 22.0 + (vib_ratio - 1.0) * 95.0)
                breaches.append(
                    ThresholdBreach(
                        category="high_vibration",
                        metric_name="vibration",
                        metric_value=round(vibration, 2),
                        threshold_value=round(eff_vib_max, 2),
                        severity=sev,
                        message=(
                            f"设备振动 {vibration:.2f} mm/s RMS 超过额定阈值 "
                            f"{eff_vib_max:.2f} mm/s RMS ({vib_ratio * 100:.0f}%)。"
                        ),
                    )
                )
            elif vib_ratio > 0.82:
                penalty += (vib_ratio - 0.82) * 35.0
        if (
            vib_rule is not None
            and vib_rule.min_threshold is not None
            and vibration < vib_rule.min_threshold
        ):
            denom = max(abs(vib_rule.min_threshold), 1.0)
            undershoot = (vib_rule.min_threshold - vibration) / denom
            sev = (
                AlertSeverity.CRITICAL
                if vib_rule.severity == AlertSeverity.CRITICAL or undershoot >= 0.15
                else AlertSeverity.WARNING
            )
            penalty += min(45.0, 22.0 + undershoot * 95.0)
            breaches.append(
                ThresholdBreach(
                    category="high_vibration",
                    metric_name="vibration",
                    metric_value=round(vibration, 2),
                    threshold_value=round(vib_rule.min_threshold, 2),
                    severity=sev,
                    message=(
                        f"设备振动 {vibration:.2f} mm/s RMS 低于额定下限 "
                        f"{vib_rule.min_threshold:.2f} mm/s RMS。"
                    ),
                )
            )

    # Current check
    curr_rule = rules_map.get("current")
    if "current" in core_scope:
        eff_curr_max = (
            curr_rule.max_threshold
            if curr_rule is not None
            else (current_threshold if current_threshold > 0 else None)
        )
        if eff_curr_max is not None and eff_curr_max > 0:
            curr_ratio = current / eff_curr_max
            if curr_ratio > 1.0:
                sev = (
                    AlertSeverity.CRITICAL
                    if (curr_rule is not None and curr_rule.severity == AlertSeverity.CRITICAL)
                    or curr_ratio >= 1.20
                    else AlertSeverity.WARNING
                )
                penalty += min(42.0, 20.0 + (curr_ratio - 1.0) * 105.0)
                breaches.append(
                    ThresholdBreach(
                        category="overcurrent",
                        metric_name="current",
                        metric_value=round(current, 2),
                        threshold_value=round(eff_curr_max, 2),
                        severity=sev,
                        message=(
                            f"运行电流 {current:.1f} A 超过额定阈值 {eff_curr_max:.1f} A "
                            f"({curr_ratio * 100:.0f}%)。"
                        ),
                    )
                )
            elif curr_ratio > 0.85:
                penalty += (curr_ratio - 0.85) * 35.0
        if (
            curr_rule is not None
            and curr_rule.min_threshold is not None
            and current < curr_rule.min_threshold
        ):
            denom = max(abs(curr_rule.min_threshold), 1.0)
            undershoot = (curr_rule.min_threshold - current) / denom
            sev = (
                AlertSeverity.CRITICAL
                if curr_rule.severity == AlertSeverity.CRITICAL or undershoot >= 0.15
                else AlertSeverity.WARNING
            )
            penalty += min(42.0, 20.0 + undershoot * 105.0)
            breaches.append(
                ThresholdBreach(
                    category="overcurrent",
                    metric_name="current",
                    metric_value=round(current, 2),
                    threshold_value=round(curr_rule.min_threshold, 2),
                    severity=sev,
                    message=(
                        f"运行电流 {current:.1f} A 低于额定下限 {curr_rule.min_threshold:.1f} A。"
                    ),
                )
            )

    # RPM drop / stall check (device-level rpm_min_threshold overrides type nominal default)
    rpm_rule = rules_map.get("rpm")
    if (
        "rpm" in core_scope
        and status_enum not in (DeviceStatus.IDLE, DeviceStatus.MAINTENANCE, DeviceStatus.OFFLINE)
    ):
        eff_rpm_min_cfg = rpm_rule.min_threshold if rpm_rule is not None else rpm_min_threshold
        eff_rpm_max_cfg = rpm_rule.max_threshold if rpm_rule is not None else rpm_max_threshold
        effective_min_rpm: float | None = None
        if eff_rpm_min_cfg is not None and eff_rpm_min_cfg > 0:
            effective_min_rpm = float(eff_rpm_min_cfg)
        elif rpm_rule is None and nominal_rpm is not None and nominal_rpm > 0:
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
                if (rpm_rule is not None and rpm_rule.severity == AlertSeverity.CRITICAL)
                or (rpm < effective_min_rpm * 0.65 or rpm_ratio < 0.35)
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

        if eff_rpm_max_cfg is not None and eff_rpm_max_cfg > 0 and rpm > eff_rpm_max_cfg:
            over_ratio = rpm / eff_rpm_max_cfg
            sev = (
                AlertSeverity.CRITICAL
                if (rpm_rule is not None and rpm_rule.severity == AlertSeverity.CRITICAL)
                or over_ratio >= 1.15
                else AlertSeverity.WARNING
            )
            penalty += min(42.0, 20.0 + (over_ratio - 1.0) * 95.0)
            breaches.append(
                ThresholdBreach(
                    category="overspeed",
                    metric_name="rpm",
                    metric_value=round(rpm, 1),
                    threshold_value=round(eff_rpm_max_cfg, 1),
                    severity=sev,
                    message=(
                        f"设备转速 {rpm:.0f} RPM 超过额定上限 {eff_rpm_max_cfg:.0f} RPM "
                        f"({over_ratio * 100:.0f}%)，存在超速风险。"
                    ),
                )
            )

    # Custom / auto-discovered thing-model extension metric threshold checks
    for cm in custom_metrics:
        prec = max(0, min(3, int(cm.precision)))
        unit_suffix = f" {cm.unit}" if cm.unit else ""
        if cm.max_threshold is not None and cm.value > cm.max_threshold:
            if cm.max_threshold > 0:
                ratio = cm.value / cm.max_threshold
                sev = (
                    AlertSeverity.CRITICAL
                    if cm.severity == AlertSeverity.CRITICAL or ratio >= 1.15
                    else AlertSeverity.WARNING
                )
                penalty += min(40.0, 20.0 + (ratio - 1.0) * 100.0)
            else:
                span = max(abs(cm.max_threshold), 1.0)
                overshoot = (cm.value - cm.max_threshold) / span
                sev = (
                    AlertSeverity.CRITICAL
                    if cm.severity == AlertSeverity.CRITICAL or overshoot >= 0.15
                    else AlertSeverity.WARNING
                )
                penalty += min(40.0, 20.0 + overshoot * 100.0)
            breaches.append(
                ThresholdBreach(
                    category=f"custom_{cm.metric_key}",
                    metric_name=cm.metric_key,
                    metric_value=round(cm.value, prec),
                    threshold_value=round(cm.max_threshold, prec),
                    severity=sev,
                    message=(
                        f"设备扩展指标「{cm.display_name}」({cm.metric_key}) 当前值 "
                        f"{cm.value:.{prec}f}{unit_suffix} 超过上限阈值 "
                        f"{cm.max_threshold:.{prec}f}{unit_suffix}。"
                    ),
                )
            )
        elif cm.min_threshold is not None and cm.value < cm.min_threshold:
            denom = max(abs(cm.min_threshold), 1.0)
            undershoot = (cm.min_threshold - cm.value) / denom
            sev = (
                AlertSeverity.CRITICAL
                if cm.severity == AlertSeverity.CRITICAL or undershoot >= 0.15
                else AlertSeverity.WARNING
            )
            penalty += min(40.0, 20.0 + undershoot * 100.0)
            breaches.append(
                ThresholdBreach(
                    category=f"custom_{cm.metric_key}",
                    metric_name=cm.metric_key,
                    metric_value=round(cm.value, prec),
                    threshold_value=round(cm.min_threshold, prec),
                    severity=sev,
                    message=(
                        f"设备扩展指标「{cm.display_name}」({cm.metric_key}) 当前值 "
                        f"{cm.value:.{prec}f}{unit_suffix} 低于下限阈值 "
                        f"{cm.min_threshold:.{prec}f}{unit_suffix}。"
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
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Invalid UTF-8 in MQTT JSON payload: {exc}") from exc
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            raise
        except ValueError as exc:
            raise ValueError(f"Invalid MQTT JSON payload: {exc}") from exc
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
            begin_sqlite_immediate_if_needed(session)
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
            shorthand_match: ParsedMqttTopic | None = None
            parts = topic.split("/")
            if len(parts) == 4 and parts[0] == self._topic_prefix:
                _, line_id, device_id, channel_raw = parts
                if _LINE_ID_RE.fullmatch(line_id) and _DEVICE_ID_RE.fullmatch(device_id):
                    try:
                        channel = MqttChannel(channel_raw)
                        shorthand_match = ParsedMqttTopic(
                            prefix=self._topic_prefix,
                            line_id=line_id,
                            device_id=device_id,
                            channel=channel,
                        )
                    except ValueError:
                        pass

            if shorthand_match is not None:
                direct_dev = session.scalar(
                    select(Device.device_id).where(Device.device_id == shorthand_match.device_id)
                )
                if direct_dev is not None:
                    return shorthand_match

            custom_dev = session.scalar(select(Device).where(Device.mqtt_topic == topic))
            if custom_dev is not None:
                return ParsedMqttTopic(
                    prefix=self._topic_prefix,
                    line_id=custom_dev.line_id,
                    device_id=custom_dev.device_id,
                    channel=MqttChannel.TELEMETRY,
                )

            if shorthand_match is not None:
                return shorthand_match

        # Re-raise canonical parse error for invalid topics
        return parse_mqtt_topic(topic, prefix=self._topic_prefix)

    @staticmethod
    def _latest_core_fallback(session: Session, device_id: str) -> dict[str, float]:
        latest = session.scalar(
            select(TelemetryRecord)
            .where(TelemetryRecord.device_id == device_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
            .limit(1)
        )
        if latest is None:
            return {"temperature": 0.0, "vibration": 0.0, "current": 0.0, "rpm": 0.0}
        return {
            "temperature": float(latest.temperature),
            "vibration": float(latest.vibration),
            "current": float(latest.current),
            "rpm": float(latest.rpm),
        }

    @classmethod
    def _normalize_telemetry_dict(
        cls,
        raw: dict[str, Any],
        *,
        session: Session | None = None,
        topic_line_id: str,
        topic_device_id: str,
    ) -> tuple[dict[str, Any], set[str] | None]:
        """Normalize external MQTT telemetry JSON and extract sanitized ``extra`` metrics."""
        data = dict(raw)
        if (
            isinstance(data.get("data"), Mapping)
            and not any(k in data and data[k] is not None for k in BUILTIN_METRIC_KEYS)
        ):
            inner = dict(data["data"])
            if "ts" not in inner and "timestamp" not in inner:
                if "ts" in data:
                    inner["ts"] = data["ts"]
                elif "timestamp" in data:
                    inner["timestamp"] = data["timestamp"]
            data = inner
        if "timestamp" in data and "ts" not in data:
            data["ts"] = data.pop("timestamp")
        else:
            data.pop("timestamp", None)
        data.pop("status_hint", None)
        raw_extra = data.pop("extra", None)

        top_level_unknown: dict[str, Any] = {}
        for key in list(data.keys()):
            if key not in RESERVED_PAYLOAD_ENVELOPE_KEYS:
                top_level_unknown[key] = data.pop(key)

        sanitized_extra = extract_extra_metrics(
            raw_extra if isinstance(raw_extra, Mapping) else None,
            top_level=top_level_unknown,
        )
        data["extra"] = sanitized_extra
        data.setdefault("device_id", topic_device_id)
        data.setdefault("line_id", topic_line_id)
        data.setdefault("health_score", 100.0)

        provided_core = {
            k for k in BUILTIN_METRIC_KEYS if k in data and data[k] is not None
        }
        evaluated_core: set[str] | None = None
        if len(provided_core) < len(BUILTIN_METRIC_KEYS) and (provided_core or sanitized_extra):
            fallback = (
                cls._latest_core_fallback(session, str(data["device_id"]))
                if session is not None
                else {"temperature": 0.0, "vibration": 0.0, "current": 0.0, "rpm": 0.0}
            )
            for core_key in BUILTIN_METRIC_KEYS:
                if core_key not in provided_core:
                    data[core_key] = fallback[core_key]
            evaluated_core = provided_core

        return data, evaluated_core

    def ingest_for_device(
        self,
        session: Session,
        device: Device,
        *,
        channel: MqttChannel,
        payload: str | bytes | Mapping[str, Any],
        allow_cross_protocol: bool = False,
    ) -> MqttIngestResult:
        """Ingest a telemetry or status frame directly for a known registered device.

        Used by custom external MQTT broker subscribers whose topics may follow
        arbitrary external naming conventions.
        """
        if channel == MqttChannel.TELEMETRY:
            decoded = _decode_raw_payload(payload)
            normalized, evaluated_core = self._normalize_telemetry_dict(
                decoded,
                session=session,
                topic_line_id=device.line_id,
                topic_device_id=device.device_id,
            )
            normalized["device_id"] = device.device_id
            normalized["line_id"] = device.line_id
            model = TelemetryPayload.model_validate(normalized)
            return self._ingest_telemetry(
                session,
                model,
                allow_cross_protocol=allow_cross_protocol,
                evaluated_core_metrics=evaluated_core,
            )

        if channel == MqttChannel.STATUS:
            if isinstance(payload, bytes):
                raw_text = payload.decode("utf-8").strip()
            elif isinstance(payload, str):
                raw_text = payload.strip()
            else:
                raw_text = ""

            if isinstance(payload, Mapping):
                status_dict = dict(payload)
            else:
                try:
                    status_dict = _decode_raw_payload(raw_text)
                except (ValueError, TypeError):
                    # Support bare string payloads like "online" / "offline" / "running"
                    status_dict = {"status": raw_text.lower()}

            raw_status = str(status_dict.get("status", "")).strip().lower()
            if raw_status == "online":
                status_dict["status"] = DeviceStatus.RUNNING.value
            status_dict["device_id"] = device.device_id
            status_dict["line_id"] = device.line_id
            if "timestamp" in status_dict and "ts" not in status_dict:
                status_dict["ts"] = status_dict.pop("timestamp")
            else:
                status_dict.pop("timestamp", None)
            model = DeviceStatusPayload.model_validate(status_dict)
            return self._ingest_status(
                session,
                model,
                allow_cross_protocol=allow_cross_protocol,
            )

        raise ValueError(f"Unsupported channel for device-bound ingest: {channel}")

    def ingest_http_telemetry(
        self,
        session: Session,
        device: Device,
        *,
        temperature: float | None = None,
        vibration: float | None = None,
        current: float | None = None,
        rpm: float | None = None,
        ts: datetime | None = None,
        extra: Mapping[str, Any] | None = None,
        evaluated_core_metrics: set[str] | None = None,
    ) -> MqttIngestResult:
        """Ingest HTTP-pushed telemetry through the exact same pipeline as MQTT telemetry."""
        raw_core: dict[str, float | None] = {
            "temperature": temperature,
            "vibration": vibration,
            "current": current,
            "rpm": rpm,
        }
        provided = {k for k, v in raw_core.items() if v is not None}
        if len(provided) < len(BUILTIN_METRIC_KEYS):
            fallback = self._latest_core_fallback(session, device.device_id)
            resolved_core = {
                k: float(v) if v is not None else fallback[k]
                for k, v in raw_core.items()
            }
            eff_core_scope: set[str] | None = (
                set(evaluated_core_metrics) if evaluated_core_metrics is not None else provided
            )
        else:
            resolved_core = {k: float(v) for k, v in raw_core.items() if v is not None}
            eff_core_scope = evaluated_core_metrics

        sanitized_extra = extract_extra_metrics(extra if isinstance(extra, Mapping) else None)
        payload = TelemetryPayload(
            device_id=device.device_id,
            line_id=device.line_id,
            ts=ts or utc_now(),
            temperature=resolved_core["temperature"],
            vibration=resolved_core["vibration"],
            current=resolved_core["current"],
            rpm=resolved_core["rpm"],
            health_score=100.0,
            is_anomaly=False,
            extra=sanitized_extra,
        )
        return self._ingest_telemetry(
            session,
            payload,
            allow_cross_protocol=True,
            evaluated_core_metrics=eff_core_scope,
        )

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
            evaluated_core: set[str] | None = None
            if isinstance(payload, TelemetryPayload):
                model = payload
            else:
                decoded = _decode_raw_payload(payload)
                normalized, evaluated_core = self._normalize_telemetry_dict(
                    decoded,
                    session=session,
                    topic_line_id=parsed_topic.line_id,
                    topic_device_id=parsed_topic.device_id,
                )
                model = TelemetryPayload.model_validate(normalized)
            self._verify_topic_payload_alignment(parsed_topic.line_id, parsed_topic.device_id, model)
            return self._ingest_telemetry(
                session,
                model,
                allow_cross_protocol=allow_cross_protocol,
                evaluated_core_metrics=evaluated_core,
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
    def _touch_device_last_seen(device: Device, ts: datetime) -> None:
        """Advance ``device.last_seen_at`` monotonically on incoming device activity."""
        normalized_ts = _ensure_utc(ts)
        current_last_seen = (
            _ensure_utc(device.last_seen_at) if device.last_seen_at is not None else None
        )
        if current_last_seen is None or normalized_ts >= current_last_seen:
            device.last_seen_at = normalized_ts

    @staticmethod
    def resolve_active_comm_loss_alerts(
        session: Session,
        *,
        device_id: str,
        resolved_at: datetime,
    ) -> int:
        """Auto-resolve active ``comm_loss`` alerts when a previously offline device recovers."""
        res = session.execute(
            update(Alert)
            .where(
                Alert.device_id == device_id,
                Alert.category == "comm_loss",
                Alert.status.in_((AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)),
            )
            .values(
                status=AlertStatus.RESOLVED.value,
                resolved_at=_ensure_utc(resolved_at),
            )
        )
        return int(res.rowcount or 0)

    @staticmethod
    def _enforce_mqtt_protocol(device: Device, *, channel: MqttChannel) -> None:
        proto = (device.protocol or "mqtt").strip().lower()
        if proto != "mqtt":
            logger.warning(
                "Rejected MQTT %s message for non-MQTT device %r (protocol=%r, cross-protocol isolation).",
                channel.value,
                device.device_id,
                proto,
            )
            raise PermissionError(
                f"Device {device.device_id!r} is configured for protocol={proto!r} "
                f"and rejects unauthenticated MQTT {channel.value} writes."
            )

    @staticmethod
    def _build_custom_readings_from_extra(
        extra: Mapping[str, float],
        metrics_by_key: Mapping[str, DeviceMetric],
    ) -> list[CustomMetricReading]:
        readings: list[CustomMetricReading] = []
        for key, num_val in extra.items():
            metric_row = metrics_by_key.get(key)
            if (
                metric_row is not None
                and metric_row.source != "builtin"
                and bool(metric_row.enabled)
                and (
                    metric_row.min_threshold is not None
                    or metric_row.max_threshold is not None
                )
            ):
                rule_sev = (
                    AlertSeverity.CRITICAL
                    if str(metric_row.severity or "").lower() == AlertSeverity.CRITICAL.value
                    else AlertSeverity.WARNING
                )
                readings.append(
                    CustomMetricReading(
                        metric_key=metric_row.metric_key,
                        display_name=metric_row.display_name,
                        unit=metric_row.unit or "",
                        value=float(num_val),
                        min_threshold=metric_row.min_threshold,
                        max_threshold=metric_row.max_threshold,
                        precision=metric_row.precision,
                        severity=rule_sev,
                    )
                )
        return readings

    def _auto_resolve_recovered_threshold_alerts(
        self,
        session: Session,
        *,
        device: Device,
        active_alerts: Sequence[Alert],
        current_breach_categories: set[str],
        active_core_keys: set[str],
        persisted_extra: Mapping[str, float],
        metrics_by_key: Mapping[str, DeviceMetric],
        builtin_rules: Mapping[str, BuiltinMetricRuleConfig],
        eff_temp: float,
        eff_vib: float,
        eff_curr: float,
        nominal_rpm: float | None,
        resolved_at: datetime,
        consecutive_frames: int = DEFAULT_RECOVERY_CONSECUTIVE_NORMAL_FRAMES,
    ) -> list[str]:
        """Auto-resolve threshold alerts after ``consecutive_frames`` genuine normal observations."""
        candidates = [
            alert
            for alert in active_alerts
            if alert.category not in current_breach_categories
            and (
                alert.category in _CORE_CATEGORY_TO_METRIC
                or alert.category.startswith("custom_")
            )
        ]
        if not candidates:
            return []

        # Pre-filter to candidates whose governing metric was genuinely observed on the current frame.
        eligible_candidates: list[tuple[Alert, str | None, str | None]] = []
        for alert in candidates:
            core_metric = _CORE_CATEGORY_TO_METRIC.get(alert.category)
            custom_key = (
                alert.category[len("custom_") :]
                if core_metric is None and alert.category.startswith("custom_")
                else None
            )
            if core_metric is not None:
                if core_metric not in active_core_keys:
                    continue
                eligible_candidates.append((alert, core_metric, None))
            elif custom_key is not None:
                if custom_key not in persisted_extra:
                    continue
                eligible_candidates.append((alert, None, custom_key))

        if not eligible_candidates:
            return []

        required = max(1, int(consecutive_frames))
        scan_limit = max(_RECOVERY_SCAN_MAX_RECORDS, required * 10)
        min_created_at = min(_ensure_utc(a.created_at) for a, _, _ in eligible_candidates)
        recent_records = list(
            session.scalars(
                select(TelemetryRecord)
                .where(
                    TelemetryRecord.device_id == device.device_id,
                    TelemetryRecord.ts >= min_created_at,
                )
                .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
                .limit(scan_limit)
            ).all()
        )
        if len(recent_records) < required:
            return []

        evaluated_window: list[
            tuple[TelemetryRecord, dict[str, float], frozenset[str], set[str]]
        ] = []
        for rec in recent_records:
            rec_extra = parse_extra_json(rec.extra_json)
            rec_observed_core = _parse_observed_core_metrics(rec.extra_json)
            rec_custom = self._build_custom_readings_from_extra(rec_extra, metrics_by_key)
            rec_assess = compute_health_and_anomaly(
                temperature=float(rec.temperature),
                vibration=float(rec.vibration),
                current=float(rec.current),
                rpm=float(rec.rpm),
                temp_threshold=eff_temp,
                vibration_threshold=eff_vib,
                current_threshold=eff_curr,
                nominal_rpm=nominal_rpm,
                rpm_min_threshold=device.rpm_min_threshold,
                rpm_max_threshold=device.rpm_max_threshold,
                device_status=DeviceStatus.RUNNING,
                custom_metrics=rec_custom,
                evaluated_core_metrics=rec_observed_core,
                builtin_rules=builtin_rules,
            )
            evaluated_window.append(
                (
                    rec,
                    rec_extra,
                    rec_observed_core,
                    {b.category for b in rec_assess.breaches},
                )
            )

        resolved_ids: list[str] = []
        norm_resolved_at = _ensure_utc(resolved_at)

        for alert, core_metric, custom_key in eligible_candidates:
            category = alert.category
            alert_created_utc = _ensure_utc(alert.created_at)
            consecutive_normal = 0
            recovered = False

            for rec, rec_extra, rec_observed_core, rec_breach_cats in evaluated_window:
                if _ensure_utc(rec.ts) < alert_created_utc:
                    break
                # Skip frames that did NOT genuinely report the governing metric (backfill guard, P1-3).
                if core_metric is not None:
                    if core_metric not in rec_observed_core:
                        continue
                elif custom_key is not None and custom_key not in rec_extra:
                    continue

                if (rec.is_anomaly and not rec_breach_cats) or (category in rec_breach_cats):
                    break

                consecutive_normal += 1
                if consecutive_normal >= required:
                    recovered = True
                    break

            if recovered:
                alert.status = AlertStatus.RESOLVED.value
                alert.resolved_at = norm_resolved_at
                resolved_ids.append(alert.alert_id)

        if resolved_ids:
            session.flush()
        return resolved_ids

    def _ingest_telemetry(
        self,
        session: Session,
        payload: TelemetryPayload,
        *,
        allow_cross_protocol: bool = False,
        evaluated_core_metrics: set[str] | None = None,
    ) -> MqttIngestResult:
        begin_sqlite_immediate_if_needed(session)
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

        # Dual-track IIoT thing-model synchronization (auto-discovery + custom metric evaluation)
        existing_metrics = list(
            session.scalars(
                select(DeviceMetric).where(DeviceMetric.device_id == device.device_id)
            ).all()
        )
        metrics_by_key: dict[str, DeviceMetric] = {
            row.metric_key: row for row in existing_metrics
        }
        non_builtin_count = sum(1 for row in existing_metrics if row.source != "builtin")

        core_values = {
            "temperature": payload.temperature,
            "vibration": payload.vibration,
            "current": payload.current,
            "rpm": payload.rpm,
        }
        active_core_keys = (
            set(BUILTIN_METRIC_KEYS)
            if evaluated_core_metrics is None
            else set(evaluated_core_metrics)
        )
        for core_key in active_core_keys:
            builtin_row = metrics_by_key.get(core_key)
            if builtin_row is not None:
                builtin_row.last_value = float(core_values[core_key])
                builtin_row.last_seen_at = payload.ts
                builtin_row.updated_at = payload.ts

        persisted_extra: dict[str, float] = {}
        custom_readings: list[CustomMetricReading] = []
        cap_warned = False

        for raw_key, raw_val in payload.extra.items():
            if not is_valid_extra_metric_key(raw_key):
                continue
            num_val = coerce_finite_metric_number(raw_val)
            if num_val is None:
                continue

            metric_row = metrics_by_key.get(raw_key)
            if metric_row is not None:
                metric_row.last_value = num_val
                metric_row.last_seen_at = payload.ts
                metric_row.updated_at = payload.ts
                persisted_extra[raw_key] = num_val
            elif non_builtin_count < MAX_CUSTOM_METRICS_PER_DEVICE:
                new_metric_row = DeviceMetric(
                    device_id=device.device_id,
                    metric_key=raw_key,
                    display_name=default_display_name_for_metric(raw_key),
                    unit="",
                    min_threshold=None,
                    max_threshold=None,
                    precision=1,
                    visible=True,
                    source="discovered",
                    sort_order=100 + non_builtin_count,
                    last_value=num_val,
                    last_seen_at=payload.ts,
                    created_at=payload.ts,
                    updated_at=payload.ts,
                )
                try:
                    with session.begin_nested():
                        session.add(new_metric_row)
                        session.flush()
                    metric_row = new_metric_row
                    metrics_by_key[raw_key] = metric_row
                    non_builtin_count += 1
                    persisted_extra[raw_key] = num_val
                except IntegrityError:
                    metric_row = session.scalar(
                        select(DeviceMetric).where(
                            DeviceMetric.device_id == device.device_id,
                            DeviceMetric.metric_key == raw_key,
                        )
                    )
                    non_builtin_count = int(
                        session.scalar(
                            select(func.count(DeviceMetric.id)).where(
                                DeviceMetric.device_id == device.device_id,
                                DeviceMetric.source != "builtin",
                            )
                        )
                        or 0
                    )
                    if metric_row is not None:
                        metric_row.last_value = num_val
                        metric_row.last_seen_at = payload.ts
                        metric_row.updated_at = payload.ts
                        metrics_by_key[raw_key] = metric_row
                        persisted_extra[raw_key] = num_val
                    else:
                        continue
            else:
                if not cap_warned:
                    logger.warning(
                        "Device %r reached max custom/discovered metrics cap (%d); ignoring excess keys.",
                        device.device_id,
                        MAX_CUSTOM_METRICS_PER_DEVICE,
                    )
                    cap_warned = True
                continue

            if (
                metric_row.source != "builtin"
                and bool(metric_row.enabled)
                and (
                    metric_row.min_threshold is not None
                    or metric_row.max_threshold is not None
                )
            ):
                rule_sev = (
                    AlertSeverity.CRITICAL
                    if str(metric_row.severity or "").lower() == AlertSeverity.CRITICAL.value
                    else AlertSeverity.WARNING
                )
                custom_readings.append(
                    CustomMetricReading(
                        metric_key=metric_row.metric_key,
                        display_name=metric_row.display_name,
                        unit=metric_row.unit or "",
                        value=num_val,
                        min_threshold=metric_row.min_threshold,
                        max_threshold=metric_row.max_threshold,
                        precision=metric_row.precision,
                        severity=rule_sev,
                    )
                )

        builtin_rules: dict[str, BuiltinMetricRuleConfig] = {}
        for core_key in BUILTIN_METRIC_KEYS:
            b_row = metrics_by_key.get(core_key)
            if b_row is not None:
                b_sev = (
                    AlertSeverity.CRITICAL
                    if str(b_row.severity or "").lower() == AlertSeverity.CRITICAL.value
                    else AlertSeverity.WARNING
                )
                builtin_rules[core_key] = BuiltinMetricRuleConfig(
                    display_name=b_row.display_name,
                    unit=b_row.unit,
                    min_threshold=b_row.min_threshold,
                    max_threshold=b_row.max_threshold,
                    severity=b_sev,
                    enabled=bool(b_row.enabled),
                )

        was_offline = device.status == DeviceStatus.OFFLINE.value
        eval_status = DeviceStatus.RUNNING if was_offline else device.status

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
            device_status=eval_status,
            custom_metrics=custom_readings,
            evaluated_core_metrics=evaluated_core_metrics,
            builtin_rules=builtin_rules,
        )

        effective_anomaly = payload.is_anomaly or assessment.is_anomaly
        effective_health = (
            min(payload.health_score, assessment.health_score)
            if effective_anomaly
            else assessment.health_score
        )
        effective_health = round(max(0.0, min(100.0, effective_health)), 2)

        stored_extra_payload: dict[str, Any] = dict(persisted_extra)
        if evaluated_core_metrics is not None:
            stored_extra_payload[_OBSERVED_CORE_EXTRA_KEY] = sorted(
                k for k in active_core_keys if k in BUILTIN_METRIC_KEYS
            )

        record = TelemetryRecord(
            device_id=device.device_id,
            ts=payload.ts,
            temperature=payload.temperature,
            vibration=payload.vibration,
            current=payload.current,
            rpm=payload.rpm,
            health_score=effective_health,
            is_anomaly=effective_anomaly,
            extra_json=json.dumps(stored_extra_payload, ensure_ascii=False, sort_keys=True),
        )
        session.add(record)
        self._touch_device_last_seen(device, payload.ts)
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
            if was_offline:
                self.resolve_active_comm_loss_alerts(
                    session,
                    device_id=device.device_id,
                    resolved_at=payload.ts,
                )

            breach_categories: set[str] = set()
            for breach in assessment.breaches:
                breach_categories.add(breach.category)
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

            active_alerts = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == device.device_id,
                        Alert.status.in_(
                            (AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)
                        ),
                    )
                ).all()
            )

            recovered_ids: list[str] = []
            if device.status not in (
                DeviceStatus.MAINTENANCE.value,
                DeviceStatus.IDLE.value,
            ):
                recovered_ids = self._auto_resolve_recovered_threshold_alerts(
                    session,
                    device=device,
                    active_alerts=active_alerts,
                    current_breach_categories=breach_categories,
                    active_core_keys=active_core_keys,
                    persisted_extra=persisted_extra,
                    metrics_by_key=metrics_by_key,
                    builtin_rules=builtin_rules,
                    eff_temp=eff_temp,
                    eff_vib=eff_vib,
                    eff_curr=eff_curr,
                    nominal_rpm=nominal_rpm,
                    resolved_at=payload.ts,
                )
                if recovered_ids:
                    result.alerts_resolved.extend(recovered_ids)

            if device.status != DeviceStatus.MAINTENANCE.value:
                resolved_set = set(recovered_ids)
                remaining_active = [a for a in active_alerts if a.alert_id not in resolved_set]
                # Unified status recomputation: never downgrade fault -> warning while any
                # unresolved CRITICAL alert remains active on this device (P2-1).
                target_status = _compute_target_device_status(
                    remaining_active,
                    frame_breach_severity=assessment.severity,
                    payload_is_anomaly=payload.is_anomaly,
                )
                if device.status != target_status:
                    device.status = target_status
                    device.updated_at = payload.ts
                    result.device_status_updated = True
                session.flush()
        elif was_offline:
            # 1. Resolve comm_loss first so status recomputation reflects only real remaining alerts.
            self.resolve_active_comm_loss_alerts(
                session,
                device_id=device.device_id,
                resolved_at=payload.ts,
            )
            active_alerts = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == device.device_id,
                        Alert.status.in_(
                            (AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)
                        ),
                    )
                ).all()
            )
            recovered_ids = []
            if not payload.is_anomaly:
                recovered_ids = self._auto_resolve_recovered_threshold_alerts(
                    session,
                    device=device,
                    active_alerts=active_alerts,
                    current_breach_categories=set(),
                    active_core_keys=active_core_keys,
                    persisted_extra=persisted_extra,
                    metrics_by_key=metrics_by_key,
                    builtin_rules=builtin_rules,
                    eff_temp=eff_temp,
                    eff_vib=eff_vib,
                    eff_curr=eff_curr,
                    nominal_rpm=nominal_rpm,
                    resolved_at=payload.ts,
                )
                if recovered_ids:
                    result.alerts_resolved.extend(recovered_ids)

            resolved_set = set(recovered_ids)
            remaining_active = [a for a in active_alerts if a.alert_id not in resolved_set]
            # Recompute reconnect status strictly from remaining active alerts & anomaly flag (P1-4).
            target_status = _compute_target_device_status(
                remaining_active,
                frame_breach_severity=None,
                payload_is_anomaly=payload.is_anomaly,
            )
            if device.status != target_status:
                device.status = target_status
                device.updated_at = payload.ts
                result.device_status_updated = True
            session.flush()
        elif (
            not payload.is_anomaly
            and device.status
            not in (
                DeviceStatus.MAINTENANCE.value,
                DeviceStatus.IDLE.value,
            )
        ):
            active_alerts = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == device.device_id,
                        Alert.status.in_(
                            (AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)
                        ),
                    )
                ).all()
            )
            recovered_ids = self._auto_resolve_recovered_threshold_alerts(
                session,
                device=device,
                active_alerts=active_alerts,
                current_breach_categories=set(),
                active_core_keys=active_core_keys,
                persisted_extra=persisted_extra,
                metrics_by_key=metrics_by_key,
                builtin_rules=builtin_rules,
                eff_temp=eff_temp,
                eff_vib=eff_vib,
                eff_curr=eff_curr,
                nominal_rpm=nominal_rpm,
                resolved_at=payload.ts,
            )
            if recovered_ids:
                result.alerts_resolved.extend(recovered_ids)

            resolved_set = set(recovered_ids)
            remaining_active = [a for a in active_alerts if a.alert_id not in resolved_set]
            if device.status in (DeviceStatus.FAULT.value, DeviceStatus.WARNING.value):
                target_status = _compute_target_device_status(
                    remaining_active,
                    frame_breach_severity=None,
                    payload_is_anomaly=False,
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

        was_offline = device.status == DeviceStatus.OFFLINE.value
        if device.status != payload.status.value:
            device.status = payload.status.value
            result.device_status_updated = True
        device.updated_at = payload.ts
        if payload.status != DeviceStatus.OFFLINE:
            self._touch_device_last_seen(device, payload.ts)
            if was_offline:
                self.resolve_active_comm_loss_alerts(
                    session,
                    device_id=device.device_id,
                    resolved_at=payload.ts,
                )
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

        if not (
            device.status == DeviceStatus.OFFLINE.value and payload.category == "comm_loss"
        ):
            self._touch_device_last_seen(device, payload.ts)
            session.flush()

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
    "DEFAULT_RECOVERY_CONSECUTIVE_NORMAL_FRAMES",
    "DEFAULT_THRESHOLDS_BY_TYPE",
    "BuiltinMetricRuleConfig",
    "CustomMetricReading",
    "HealthAssessment",
    "MqttIngestResult",
    "MqttTelemetryIngestor",
    "ThresholdBreach",
    "compute_health_and_anomaly",
    "default_thresholds_for_device_type",
]
