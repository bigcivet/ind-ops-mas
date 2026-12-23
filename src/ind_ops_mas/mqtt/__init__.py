"""MQTT industrial telemetry simulator and SQLite ingestor package."""

from __future__ import annotations

from ind_ops_mas.mqtt.ingestor import (
    DEFAULT_NOMINAL_RPM_BY_TYPE,
    HealthAssessment,
    MqttIngestResult,
    MqttTelemetryIngestor,
    ThresholdBreach,
    compute_health_and_anomaly,
)
from ind_ops_mas.mqtt.live_stream import (
    DEFAULT_LIVE_FAULT_SCENARIOS,
    DEFAULT_LIVE_INTERVAL_SECONDS,
    DEFAULT_MAX_RECORDS_PER_DEVICE,
    LiveTelemetryStream,
    LiveTickReport,
    prune_telemetry_history,
)
from ind_ops_mas.mqtt.simulator import (
    DEFAULT_DEVICE_PROFILES,
    DeviceProfile,
    FaultInjection,
    FaultScenario,
    IndustrialMqttSimulator,
    MqttPublishResult,
    SimulatedMqttMessage,
    SimulationBatchReport,
    simulate_batch_to_db,
)

__all__ = [
    "DEFAULT_DEVICE_PROFILES",
    "DEFAULT_LIVE_FAULT_SCENARIOS",
    "DEFAULT_LIVE_INTERVAL_SECONDS",
    "DEFAULT_MAX_RECORDS_PER_DEVICE",
    "DEFAULT_NOMINAL_RPM_BY_TYPE",
    "DeviceProfile",
    "FaultInjection",
    "FaultScenario",
    "HealthAssessment",
    "IndustrialMqttSimulator",
    "LiveTelemetryStream",
    "LiveTickReport",
    "MqttIngestResult",
    "MqttPublishResult",
    "MqttTelemetryIngestor",
    "SimulatedMqttMessage",
    "SimulationBatchReport",
    "ThresholdBreach",
    "compute_health_and_anomaly",
    "prune_telemetry_history",
    "simulate_batch_to_db",
]
