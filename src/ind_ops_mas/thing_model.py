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
MAX_METRIC_RULES_PER_DEVICE: Final[int] = 32
VALID_RULE_SEVERITIES: Final[frozenset[str]] = frozenset({"warning", "critical"})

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
    "oil_pressure_bar": "主缸油压",
    "discharge_pressure_mpa": "排气压力",
    "suction_pressure_bar": "吸气压力",
    "pressure": "压力",
    "air_pressure": "气压",
    "hydraulic_pressure": "液压压力",
    "humidity": "湿度",
    "voltage": "电压",
    "power": "功率",
    "power_kw": "运行功率",
    "active_power": "有功功率",
    "flow_rate": "流量",
    "flow_rate_lpm": "冷却液流量",
    "coolant_flow": "冷却液流量",
    "coolant_flow_lpm": "冷却液流量",
    "oil_temp": "油温",
    "oil_temp_c": "润滑油温",
    "oil_temperature": "油温",
    "ambient_temp": "环境温度",
    "bearing_temp": "轴承温度",
    "bearing_temp_c": "轴承温度",
    "winding_temp_c": "绕组温度",
    "coolant_temp": "冷却液温度",
    "coolant_temp_c": "冷却液温度",
    "torque": "扭矩",
    "noise": "噪声",
    "oil_level": "油位",
    "tank_level_pct": "液位",
    "frequency": "频率",
    "load_rate": "负载率",
    "spindle_load": "主轴负载",
    "spindle_load_pct": "主轴负载率",
    "vacuum": "真空度",
}


@dataclass(frozen=True)
class MetricRuleTemplateSpec:
    """Recommended alert threshold rule entry inside a device-type template."""

    metric_key: str
    label: str
    unit: str
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: str = "warning"
    enabled: bool = True
    is_builtin: bool = False
    precision: int = 1
    sort_order: int = 100


@dataclass(frozen=True)
class DeviceTypeTemplateSpec:
    """Recommended metric rule template bundle for a typical industrial device type."""

    device_type: str
    label: str
    description: str
    rules: tuple[MetricRuleTemplateSpec, ...]


@dataclass(frozen=True)
class CommonCustomMetricSpec:
    """Quick-pick industrial extension metric preset for custom rule creation."""

    metric_key: str
    label: str
    unit: str
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: str = "warning"
    precision: int = 1


COMMON_CUSTOM_METRIC_PRESETS: Final[tuple[CommonCustomMetricSpec, ...]] = (
    CommonCustomMetricSpec(
        metric_key="oil_pressure_bar",
        label="液压油压",
        unit="bar",
        min_threshold=4.5,
        max_threshold=22.0,
        severity="critical",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="discharge_pressure_mpa",
        label="排气压力",
        unit="MPa",
        min_threshold=0.5,
        max_threshold=1.0,
        severity="critical",
        precision=2,
    ),
    CommonCustomMetricSpec(
        metric_key="flow_rate_lpm",
        label="冷却液流量",
        unit="L/min",
        min_threshold=15.0,
        max_threshold=120.0,
        severity="critical",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="tank_level_pct",
        label="油箱/水箱液位",
        unit="%",
        min_threshold=25.0,
        max_threshold=95.0,
        severity="warning",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="power_kw",
        label="运行功率",
        unit="kW",
        min_threshold=None,
        max_threshold=30.0,
        severity="warning",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="spindle_load_pct",
        label="主轴负载率",
        unit="%",
        min_threshold=None,
        max_threshold=85.0,
        severity="warning",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="coolant_temp_c",
        label="冷却液温度",
        unit="°C",
        min_threshold=None,
        max_threshold=45.0,
        severity="warning",
        precision=1,
    ),
    CommonCustomMetricSpec(
        metric_key="bearing_temp_c",
        label="轴承温度",
        unit="°C",
        min_threshold=None,
        max_threshold=80.0,
        severity="critical",
        precision=1,
    ),
)

DEVICE_TYPE_TEMPLATES: Final[dict[str, DeviceTypeTemplateSpec]] = {
    "cnc_machine": DeviceTypeTemplateSpec(
        device_type="cnc_machine",
        label="CNC 数控加工中心",
        description="覆盖主轴温升、高频振动、进给电流、主轴转速及负载率/冷却液温度",
        rules=(
            MetricRuleTemplateSpec("temperature", "主轴温度", "°C", None, 75.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "主轴振动", "mm/s", None, 6.0, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "运行电流", "A", None, 38.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "主轴转速", "RPM", 1200.0, 4500.0, "warning", True, True, 0, 40),
            MetricRuleTemplateSpec("spindle_load_pct", "主轴负载率", "%", None, 85.0, "warning", True, False, 1, 110),
            MetricRuleTemplateSpec("coolant_temp_c", "冷却液温度", "°C", None, 45.0, "warning", True, False, 1, 120),
        ),
    ),
    "air_compressor": DeviceTypeTemplateSpec(
        device_type="air_compressor",
        label="螺杆空气压缩机",
        description="重点监控排气压力、排气温度、主机振动与润滑油温",
        rules=(
            MetricRuleTemplateSpec("temperature", "排气温度", "°C", None, 90.0, "critical", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "机头振动", "mm/s", None, 8.0, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "主电机电流", "A", None, 55.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "转子转速", "RPM", 1500.0, 3600.0, "warning", True, True, 0, 40),
            MetricRuleTemplateSpec("discharge_pressure_mpa", "排气压力", "MPa", 0.5, 1.0, "critical", True, False, 2, 110),
            MetricRuleTemplateSpec("oil_temp_c", "润滑油温", "°C", None, 85.0, "warning", True, False, 1, 120),
        ),
    ),
    "hydraulic_press": DeviceTypeTemplateSpec(
        device_type="hydraulic_press",
        label="液压机",
        description="重点监控主缸油压上下限、油箱液位与液压油温",
        rules=(
            MetricRuleTemplateSpec("temperature", "液压油温", "°C", None, 68.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "机身振动", "mm/s", None, 6.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "油泵电流", "A", None, 42.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "油泵转速", "RPM", None, None, "warning", False, True, 0, 40),
            MetricRuleTemplateSpec("oil_pressure_bar", "主缸油压", "bar", 4.5, 22.0, "critical", True, False, 1, 110),
            MetricRuleTemplateSpec("tank_level_pct", "油箱液位", "%", 30.0, 95.0, "warning", True, False, 1, 120),
        ),
    ),
    "hydraulic_pump": DeviceTypeTemplateSpec(
        device_type="hydraulic_pump",
        label="高压液压泵",
        description="监控泵体温度、振动、电流、额定转速及出口油压",
        rules=(
            MetricRuleTemplateSpec("temperature", "泵体温度", "°C", None, 70.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "泵体振动", "mm/s", None, 7.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "运行电流", "A", None, 32.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "泵轴转速", "RPM", 950.0, 2200.0, "warning", True, True, 0, 40),
            MetricRuleTemplateSpec("oil_pressure_bar", "出口油压", "bar", 4.5, 20.0, "critical", True, False, 1, 110),
        ),
    ),
    "cooling_pump": DeviceTypeTemplateSpec(
        device_type="cooling_pump",
        label="冷却循环泵",
        description="监控冷却液流量防断流、水箱液位与电机温升",
        rules=(
            MetricRuleTemplateSpec("temperature", "泵体温度", "°C", None, 65.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "运行振动", "mm/s", None, 5.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "电机电流", "A", None, 25.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "水泵转速", "RPM", None, None, "warning", False, True, 0, 40),
            MetricRuleTemplateSpec("flow_rate_lpm", "冷却液流量", "L/min", 15.0, 120.0, "critical", True, False, 1, 110),
            MetricRuleTemplateSpec("tank_level_pct", "水箱液位", "%", 25.0, 95.0, "warning", True, False, 1, 120),
        ),
    ),
    "vibration_sensor": DeviceTypeTemplateSpec(
        device_type="vibration_sensor",
        label="外部振动传感器（单指标）",
        description="仅启用振动幅值告警，默认禁用温度/电流/转速避免单指标传感器误报",
        rules=(
            MetricRuleTemplateSpec("vibration", "振动速度 RMS", "mm/s", None, 6.5, "critical", True, True, 2, 10),
            MetricRuleTemplateSpec("temperature", "温度", "°C", None, 75.0, "warning", False, True, 1, 20),
            MetricRuleTemplateSpec("current", "电流", "A", None, 45.0, "warning", False, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "转速", "RPM", None, None, "warning", False, True, 0, 40),
        ),
    ),
    "spindle_motor": DeviceTypeTemplateSpec(
        device_type="spindle_motor",
        label="高速主轴电机",
        description="监控绕组温度、微幅振动、高转速区间、主轴负载与功率",
        rules=(
            MetricRuleTemplateSpec("temperature", "绕组温度", "°C", None, 85.0, "critical", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "轴承振动", "mm/s", None, 4.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "相电流", "A", None, 40.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "主轴转速", "RPM", 800.0, 12000.0, "warning", True, True, 0, 40),
            MetricRuleTemplateSpec("spindle_load_pct", "主轴负载率", "%", None, 85.0, "warning", True, False, 1, 110),
            MetricRuleTemplateSpec("power_kw", "有功功率", "kW", None, 22.0, "warning", True, False, 1, 120),
        ),
    ),
    "induction_motor": DeviceTypeTemplateSpec(
        device_type="induction_motor",
        label="变频感应电机",
        description="监控定子温度、轴承振动、负载电流、转速与功率",
        rules=(
            MetricRuleTemplateSpec("temperature", "定子温度", "°C", None, 85.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "轴承振动", "mm/s", None, 5.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "运行电流", "A", None, 45.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "电机转速", "RPM", 800.0, 2000.0, "warning", True, True, 0, 40),
            MetricRuleTemplateSpec("power_kw", "运行功率", "kW", None, 30.0, "warning", True, False, 1, 110),
        ),
    ),
    "welding_robot": DeviceTypeTemplateSpec(
        device_type="welding_robot",
        label="焊接机械臂",
        description="监控关节伺服温度、微振、焊接电流与功率",
        rules=(
            MetricRuleTemplateSpec("temperature", "伺服温度", "°C", None, 65.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "末端振动", "mm/s", None, 4.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "伺服电流", "A", None, 28.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "关节转速", "RPM", None, None, "warning", False, True, 0, 40),
            MetricRuleTemplateSpec("power_kw", "焊接功率", "kW", None, 18.0, "warning", True, False, 1, 110),
        ),
    ),
    "conveyor_drive": DeviceTypeTemplateSpec(
        device_type="conveyor_drive",
        label="输送带驱动",
        description="监控减速机温度、振动、过载电流与传动转速防打滑",
        rules=(
            MetricRuleTemplateSpec("temperature", "减速机温度", "°C", None, 68.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "传动振动", "mm/s", None, 6.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "驱动电流", "A", None, 24.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "驱动转速", "RPM", 600.0, 1800.0, "warning", True, True, 0, 40),
        ),
    ),
    "temperature_sensor": DeviceTypeTemplateSpec(
        device_type="temperature_sensor",
        label="外部温控传感节点（单指标）",
        description="仅启用温度告警，默认禁用振动/电流/转速避免误报",
        rules=(
            MetricRuleTemplateSpec("temperature", "监测温度", "°C", None, 75.0, "critical", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "振动", "mm/s", None, 7.5, "warning", False, True, 2, 20),
            MetricRuleTemplateSpec("current", "电流", "A", None, 45.0, "warning", False, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "转速", "RPM", None, None, "warning", False, True, 0, 40),
        ),
    ),
    "generic_industrial": DeviceTypeTemplateSpec(
        device_type="generic_industrial",
        label="通用工业设备（轻量模板）",
        description="适用于任意自定义工业设备类型，可自由增删改指标规则",
        rules=(
            MetricRuleTemplateSpec("temperature", "温度", "°C", None, 80.0, "warning", True, True, 1, 10),
            MetricRuleTemplateSpec("vibration", "振动", "mm/s", None, 7.5, "warning", True, True, 2, 20),
            MetricRuleTemplateSpec("current", "电流", "A", None, 45.0, "warning", True, True, 1, 30),
            MetricRuleTemplateSpec("rpm", "转速", "RPM", None, None, "warning", False, True, 0, 40),
        ),
    ),
}


def resolve_device_type_template(device_type: str | None) -> tuple[DeviceTypeTemplateSpec, bool]:
    """Return ``(template, is_fallback)`` for any device_type without hardcoding an enum."""
    cleaned = (device_type or "").strip().lower()
    if cleaned and cleaned in DEVICE_TYPE_TEMPLATES:
        return DEVICE_TYPE_TEMPLATES[cleaned], False
    return DEVICE_TYPE_TEMPLATES["generic_industrial"], True


def validate_safe_text_field(
    value: str,
    *,
    field_name: str,
    max_len: int,
    allow_empty: bool = False,
) -> str:
    """Reject NUL bytes, control chars, and HTML angle brackets to defend against XSS/injection."""
    if not isinstance(value, str):
        raise ValueError(  # noqa: TRY004 - called from Pydantic v2 validators
            f"{field_name} must be a string."
        )
    if "\x00" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field_name} must not contain control characters or NUL bytes.")
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} must not exceed {max_len} characters.")
    if "<" in cleaned or ">" in cleaned:
        raise ValueError(f"{field_name} must not contain HTML angle brackets '<' or '>'.")
    return cleaned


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
    except (ValueError, TypeError):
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
    "COMMON_CUSTOM_METRIC_PRESETS",
    "DEVICE_TYPE_TEMPLATES",
    "FORBIDDEN_METRIC_KEYS",
    "INDUSTRIAL_METRIC_DISPLAY_NAMES",
    "MAX_CUSTOM_METRICS_PER_DEVICE",
    "MAX_METRIC_RULES_PER_DEVICE",
    "METRIC_KEY_PATTERN",
    "METRIC_KEY_RE",
    "RESERVED_PAYLOAD_ENVELOPE_KEYS",
    "VALID_RULE_SEVERITIES",
    "BuiltinMetricSpec",
    "CommonCustomMetricSpec",
    "DeviceTypeTemplateSpec",
    "MetricRuleTemplateSpec",
    "coerce_finite_metric_number",
    "default_display_name_for_metric",
    "extract_extra_metrics",
    "is_valid_extra_metric_key",
    "parse_extra_json",
    "resolve_device_type_template",
    "validate_metric_key",
    "validate_safe_text_field",
]
