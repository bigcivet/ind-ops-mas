"""MQTT embedded broker, client, telemetry simulator, ingestor, and unified live stream."""

from __future__ import annotations

from ind_ops_mas.mqtt.broker import (
    DEFAULT_MAX_PACKET_BYTES,
    EmbeddedMqttBroker,
    MqttProtocolError,
    SimpleMqttClient,
    ThreadedMqttBroker,
    mqtt_topic_matches,
    probe_tcp_port,
)
from ind_ops_mas.mqtt.ingestor import (
    DEFAULT_NOMINAL_RPM_BY_TYPE,
    DEFAULT_THRESHOLDS_BY_TYPE,
    HealthAssessment,
    MqttIngestResult,
    MqttTelemetryIngestor,
    ThresholdBreach,
    compute_health_and_anomaly,
    default_thresholds_for_device_type,
)
from ind_ops_mas.mqtt.live_stream import (
    DEFAULT_LIVE_FAULT_SCENARIOS,
    DEFAULT_LIVE_INTERVAL_SECONDS,
    DEFAULT_MAX_RECORDS_PER_DEVICE,
    IngestStats,
    LiveTelemetryStream,
    LiveTickReport,
    MqttBrokerIngestSubscriber,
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
    "DEFAULT_MAX_PACKET_BYTES",
    "DEFAULT_MAX_RECORDS_PER_DEVICE",
    "DEFAULT_NOMINAL_RPM_BY_TYPE",
    "DEFAULT_THRESHOLDS_BY_TYPE",
    "DeviceProfile",
    "EmbeddedMqttBroker",
    "FaultInjection",
    "FaultScenario",
    "HealthAssessment",
    "IndustrialMqttSimulator",
    "IngestStats",
    "LiveTelemetryStream",
    "LiveTickReport",
    "MqttBrokerIngestSubscriber",
    "MqttIngestResult",
    "MqttProtocolError",
    "MqttPublishResult",
    "MqttTelemetryIngestor",
    "SimpleMqttClient",
    "SimulatedMqttMessage",
    "SimulationBatchReport",
    "ThreadedMqttBroker",
    "ThresholdBreach",
    "compute_health_and_anomaly",
    "default_thresholds_for_device_type",
    "mqtt_topic_matches",
    "probe_tcp_port",
    "prune_telemetry_history",
    "simulate_batch_to_db",
]
