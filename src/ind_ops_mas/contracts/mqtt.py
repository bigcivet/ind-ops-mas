"""MQTT topic conventions, topic helpers, and Pydantic v2 payload contracts."""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertSeverity,
    DeviceStatus,
    utc_now,
)

MQTT_TOPIC_PREFIX: Final[str] = "factory"

_LINE_ID_RE = re.compile(LINE_ID_PATTERN)
_DEVICE_ID_RE = re.compile(DEVICE_ID_PATTERN)


class MqttChannel(str, Enum):
    """Supported MQTT sub-channels per industrial device."""

    TELEMETRY = "telemetry"
    STATUS = "status"
    ALERT = "alert"


class ParsedMqttTopic(BaseModel):
    """Structured components extracted from a valid device MQTT topic."""

    model_config = ConfigDict(extra="forbid")

    prefix: str = Field(default=MQTT_TOPIC_PREFIX, min_length=1, max_length=32)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    channel: MqttChannel


def build_mqtt_topic(
    line_id: str,
    device_id: str,
    channel: MqttChannel | str,
    *,
    prefix: str = MQTT_TOPIC_PREFIX,
) -> str:
    """Build a canonical MQTT topic: ``factory/{line_id}/device/{device_id}/{channel}``."""
    if not prefix or "/" in prefix or "+" in prefix or "#" in prefix:
        raise ValueError(f"Invalid MQTT topic prefix: {prefix!r}")
    if not _LINE_ID_RE.fullmatch(line_id):
        raise ValueError(f"Invalid line_id {line_id!r}; expected pattern {LINE_ID_PATTERN}")
    if not _DEVICE_ID_RE.fullmatch(device_id):
        raise ValueError(f"Invalid device_id {device_id!r}; expected pattern {DEVICE_ID_PATTERN}")

    try:
        resolved_channel = MqttChannel(channel)
    except ValueError as exc:
        valid = ", ".join(c.value for c in MqttChannel)
        raise ValueError(f"Invalid MQTT channel {channel!r}; expected one of: {valid}") from exc

    return f"{prefix}/{line_id}/device/{device_id}/{resolved_channel.value}"


def parse_mqtt_topic(topic: str, *, prefix: str = MQTT_TOPIC_PREFIX) -> ParsedMqttTopic:
    """Parse and strictly validate a device MQTT topic string."""
    if not isinstance(topic, str) or not topic:
        raise ValueError("MQTT topic must be a non-empty string.")
    if "+" in topic or "#" in topic:
        raise ValueError(f"MQTT topic must not contain wildcards: {topic!r}")

    parts = topic.split("/")
    if len(parts) != 5 or parts[0] != prefix or parts[2] != "device":
        raise ValueError(
            f"Invalid MQTT topic {topic!r}; expected '{prefix}/<line_id>/device/<device_id>/<channel>'"
        )

    _, line_id, _, device_id, channel_raw = parts
    try:
        channel = MqttChannel(channel_raw)
    except ValueError as exc:
        raise ValueError(f"Unsupported MQTT channel {channel_raw!r} in topic {topic!r}") from exc

    return ParsedMqttTopic(
        prefix=prefix,
        line_id=line_id,
        device_id=device_id,
        channel=channel,
    )


class TelemetryPayload(BaseModel):
    """Payload contract for ``factory/{line_id}/device/{device_id}/telemetry``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    ts: datetime = Field(default_factory=utc_now)
    temperature: float = Field(ge=-40.0, le=250.0, description="Equipment temperature in Celsius.")
    vibration: float = Field(ge=0.0, le=100.0, description="Vibration amplitude in mm/s RMS.")
    current: float = Field(ge=0.0, le=500.0, description="Operating current in Amperes.")
    rpm: float = Field(ge=0.0, le=30000.0, description="Rotational speed in RPM.")
    health_score: float = Field(ge=0.0, le=100.0, description="Normalized health score (0-100).")
    is_anomaly: bool = False
    extra: dict[str, float] = Field(
        default_factory=dict,
        description="Sanitized finite numeric extension metrics for thing-model telemetry.",
    )

    @field_validator("temperature", "vibration", "current", "rpm", "health_score", mode="before")
    @classmethod
    def _reject_bool_core_metrics(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Core telemetry metric must be a numeric value, not boolean."
            )
        return value

    @field_validator("extra", mode="before")
    @classmethod
    def _coerce_none_extra(cls, value: object) -> object:
        if value is None:
            return {}
        return value


class DeviceStatusPayload(BaseModel):
    """Payload contract for ``factory/{line_id}/device/{device_id}/status``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    ts: datetime = Field(default_factory=utc_now)
    status: DeviceStatus
    uptime_seconds: int = Field(default=0, ge=0)
    message: str | None = Field(default=None, max_length=500)


class AlertEventPayload(BaseModel):
    """Payload contract for ``factory/{line_id}/device/{device_id}/alert``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    alert_id: str = Field(min_length=3, max_length=64)
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    ts: datetime = Field(default_factory=utc_now)
    severity: AlertSeverity
    category: str = Field(min_length=2, max_length=64)
    message: str = Field(min_length=1, max_length=1000)
    metric_name: str | None = Field(default=None, max_length=64)
    metric_value: float | None = None
    threshold_value: float | None = None


__all__ = [
    "MQTT_TOPIC_PREFIX",
    "AlertEventPayload",
    "DeviceStatusPayload",
    "MqttChannel",
    "ParsedMqttTopic",
    "TelemetryPayload",
    "build_mqtt_topic",
    "parse_mqtt_topic",
]
