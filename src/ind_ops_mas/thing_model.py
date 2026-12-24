"""IIoT device thing-model constants, industrial dictionary, and metric sanitization helpers."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

METRIC_KEY_PATTERN: Final[str] = r"^[a-z][a-z0-9_]{1,47}$"
METRIC_KEY_RE: Final[re.Pattern[str]] = re.compile(METRIC_KEY_PATTERN)
MAX_CUSTOM_METRICS_PER_DEVICE: Final[int] = 24

BUILTIN_METRIC_KEYS: Final[tuple[str, ...]] = (
    "temperature",
    "vibration",
    "current",
    "rpm",
)

FORBIDDEN_METRIC_KEYS: Final[frozenset[str]] = frozenset(
    {
        "__proto__",
        "constructor",
        "prototype",
        "tostring",
        "valueof",
        "hasownproperty",
        "device_id",
        "line_id",
        "ts",
        "timestamp",
        "health_score",
        "is_anomaly",
        "status_hint",
        "extra",
    }
)

RESERVED_PAYLOAD_ENVELOPE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "device_id",
        "line_id",
        "ts",
        "timestamp",
        "temperature",
        "vibration",
        "current",
        "rpm",
        "health_score",
        "is_anomaly",
        "status_hint",
        "extra",
    }
)


@dataclass(frozen=True)
class BuiltinMetricSpec:
    """Default display and formatting metadata for one of the 4 core telemetry metrics."""

    metric_key: str
    display_name: str
    unit: str
    precision: int
    sort_order: int


BUILTIN_METRIC_SPECS: Final[tuple[BuiltinMetricSpec, ...]] = (
    BuiltinMetricSpec(
        metric_key="temperature",
        display_name="温度",
        unit="°C",
        precision=1,
        sort_order=10,
    ),
    BuiltinMetricSpec(
        metric_key="vibration",
        display_name="振动",
        unit="mm/s",
        precision=2,
        sort_order=20,
    ),
    BuiltinMetricSpec(
        metric_key="current",
        display_name="电流",
        unit="A",
        precision=1,
        sort_order=30,
    ),
    BuiltinMetricSpec(
        metric_key="rpm",
        display_name="转速",
        unit="RPM",
        precision=0,
        sort_order=40,
    ),
)

BUILTIN_METRIC_SPEC_BY_KEY: Final[dict[str, BuiltinMetricSpec]] = {
    spec.metric_key: spec for spec in BUILTIN_METRIC_SPECS
}

# Built-in industrial metric name dictionary for human-friendly auto-discovery display names.
INDUSTRIAL_METRIC_DISPLAY_NAMES: Final[dict[str, str]] = {
    "oil_pressure": "液压油压",
    "pressure": "压力",
    "air_pressure": "气压",
    "hydraulic_pressure": "液压压力",
    "humidity": "湿度",
    "voltage": "电压",
    "power": "功率",
    "active_power": "有功功率",
    "flow_rate": "流量",
    "oil_temp": "油温",
    "oil_temperature": "油温",
    "ambient_temp": "环境温度",
    "bearing_temp": "轴承温度",
    "coolant_temp": "冷却液温度",
    "coolant_flow": "冷却液流量",
    "torque": "扭矩",
    "noise": "噪声",
    "oil_level": "油位",
    "frequency": "频率",
    "load_rate": "负载率",
    "spindle_load": "主轴负载",
    "vacuum": "真空度",
}


def validate_metric_key(metric_key: str, *, allow_builtin: bool = True) -> str:
    """Strictly validate a device metric key against regex, NUL bytes, and prototype keys."""
    if not isinstance(metric_key, str):
        raise ValueError(  # noqa: TRY004 - called from Pydantic v2 field_validator
            "metric_key must be a string."
        )
    if "\x00" in metric_key:
        raise ValueError("metric_key must not contain NUL bytes.")
    cleaned = metric_key.strip()
    if not METRIC_KEY_RE.fullmatch(cleaned):
        raise ValueError(
            "metric_key must match ^[a-z][a-z0-9_]{1,47}$ (2..48 lowercase alphanumeric/underscore)."
        )
    if cleaned.lower() in FORBIDDEN_METRIC_KEYS:
        raise ValueError(f"metric_key '{cleaned}' is reserved or forbidden.")
    if not allow_builtin and cleaned in BUILTIN_METRIC_SPEC_BY_KEY:
        raise ValueError(f"metric_key '{cleaned}' conflicts with a built-in core metric.")
    return cleaned


def is_valid_extra_metric_key(key: Any) -> bool:
    """Return True if ``key`` is a safe, non-builtin, non-reserved custom metric identifier."""
    if not isinstance(key, str) or "\x00" in key:
        return False
    if not METRIC_KEY_RE.fullmatch(key):
        return False
    if key.lower() in FORBIDDEN_METRIC_KEYS:
        return False
    return key not in BUILTIN_METRIC_SPEC_BY_KEY


def coerce_finite_metric_number(value: Any) -> float | None:
    """Convert int/float (excluding bool and NaN/Inf/overflow) to a finite float, or return None."""
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    try:
        numeric = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return numeric


def default_display_name_for_metric(metric_key: str) -> str:
    """Return an industrial Chinese label if known, else Title Case prettification."""
    known = INDUSTRIAL_METRIC_DISPLAY_NAMES.get(metric_key)
    if known:
        return known
    pretty = " ".join(part.capitalize() for part in metric_key.split("_") if part)
    return (pretty or metric_key)[:64]


def extract_extra_metrics(
    raw_extra: Mapping[str, Any] | None = None,
    *,
    top_level: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Extract sanitized finite numeric extension metrics from top-level fields and ``extra``."""
    extracted: dict[str, float] = {}
    if isinstance(top_level, Mapping):
        for key, value in top_level.items():
            if key in RESERVED_PAYLOAD_ENVELOPE_KEYS:
                continue
            if not is_valid_extra_metric_key(key):
                continue
            num = coerce_finite_metric_number(value)
            if num is not None:
                extracted[key] = num

    if isinstance(raw_extra, Mapping):
        for key, value in raw_extra.items():
            if not is_valid_extra_metric_key(key):
                continue
            num = coerce_finite_metric_number(value)
            if num is not None:
                extracted[key] = num

    return extracted


def parse_extra_json(raw: str | None) -> dict[str, float]:
    """Safely deserialize ``telemetry_records.extra_json`` into a clean ``dict[str, float]``."""
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    result: dict[str, float] = {}
    for key, value in parsed.items():
        if not is_valid_extra_metric_key(key):
            continue
        num = coerce_finite_metric_number(value)
        if num is not None:
            result[key] = num
    return result


__all__ = [
    "BUILTIN_METRIC_KEYS",
    "BUILTIN_METRIC_SPECS",
    "BUILTIN_METRIC_SPEC_BY_KEY",
    "FORBIDDEN_METRIC_KEYS",
    "INDUSTRIAL_METRIC_DISPLAY_NAMES",
    "MAX_CUSTOM_METRICS_PER_DEVICE",
    "METRIC_KEY_PATTERN",
    "METRIC_KEY_RE",
    "RESERVED_PAYLOAD_ENVELOPE_KEYS",
    "BuiltinMetricSpec",
    "coerce_finite_metric_number",
    "default_display_name_for_metric",
    "extract_extra_metrics",
    "is_valid_extra_metric_key",
    "parse_extra_json",
    "validate_metric_key",
]
