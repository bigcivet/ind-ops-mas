"""Deterministic MQTT industrial telemetry simulator with reproducible fault injection."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import AlertSeverity, DeviceStatus, utc_now
from ind_ops_mas.contracts.mqtt import (
    MQTT_TOPIC_PREFIX,
    AlertEventPayload,
    DeviceStatusPayload,
    MqttChannel,
    TelemetryPayload,
    build_mqtt_topic,
)
from ind_ops_mas.db.models import Device
from ind_ops_mas.db.seed import seed_sample_devices
from ind_ops_mas.mqtt.ingestor import (
    DEFAULT_NOMINAL_RPM_BY_TYPE,
    MqttTelemetryIngestor,
    compute_health_and_anomaly,
)


class FaultScenario(str, Enum):
    """Supported reproducible industrial fault injection scenarios."""

    NORMAL = "normal"
    OVERHEAT = "overheat"
    BEARING_VIBRATION = "bearing_vibration"
    OVERCURRENT = "overcurrent"
    RPM_DROP = "rpm_drop"
    COMM_LOSS = "comm_loss"


@dataclass(frozen=True)
class DeviceProfile:
    """Physical operating envelope and threshold baseline for a simulated device."""

    device_id: str
    name: str
    line_id: str
    device_type: str
    initial_status: DeviceStatus
    nominal_temp: float
    nominal_vibration: float
    nominal_current: float
    nominal_rpm: float
    temp_threshold: float
    vibration_threshold: float
    current_threshold: float
    temp_std: float = 1.2
    vibration_std: float = 0.25
    current_std: float = 1.0
    rpm_std: float = 25.0


DEFAULT_DEVICE_PROFILES: Final[dict[str, DeviceProfile]] = {
    "cnc-01": DeviceProfile(
        device_id="cnc-01",
        name="CNC 数控加工中心 01",
        line_id="line-a",
        device_type="cnc_machine",
        initial_status=DeviceStatus.RUNNING,
        nominal_temp=58.0,
        nominal_vibration=3.2,
        nominal_current=26.5,
        nominal_rpm=3200.0,
        temp_threshold=75.0,
        vibration_threshold=6.0,
        current_threshold=38.0,
    ),
    "pump-01": DeviceProfile(
        device_id="pump-01",
        name="高压冷却液压泵 01",
        line_id="line-a",
        device_type="hydraulic_pump",
        initial_status=DeviceStatus.RUNNING,
        nominal_temp=52.0,
        nominal_vibration=4.1,
        nominal_current=22.0,
        nominal_rpm=1750.0,
        temp_threshold=70.0,
        vibration_threshold=7.5,
        current_threshold=32.0,
    ),
    "motor-01": DeviceProfile(
        device_id="motor-01",
        name="主传动变频电机 01",
        line_id="line-a",
        device_type="induction_motor",
        initial_status=DeviceStatus.RUNNING,
        nominal_temp=64.0,
        nominal_vibration=3.0,
        nominal_current=31.0,
        nominal_rpm=1480.0,
        temp_threshold=85.0,
        vibration_threshold=5.5,
        current_threshold=45.0,
    ),
    "comp-01": DeviceProfile(
        device_id="comp-01",
        name="螺杆空气压缩机 01",
        line_id="line-b",
        device_type="air_compressor",
        initial_status=DeviceStatus.RUNNING,
        nominal_temp=72.0,
        nominal_vibration=4.6,
        nominal_current=39.0,
        nominal_rpm=2950.0,
        temp_threshold=90.0,
        vibration_threshold=8.0,
        current_threshold=55.0,
    ),
    "robot-01": DeviceProfile(
        device_id="robot-01",
        name="六轴焊接机械臂 01",
        line_id="line-b",
        device_type="welding_robot",
        initial_status=DeviceStatus.IDLE,
        nominal_temp=42.0,
        nominal_vibration=1.4,
        nominal_current=11.0,
        nominal_rpm=900.0,
        temp_threshold=65.0,
        vibration_threshold=4.5,
        current_threshold=28.0,
    ),
    "conveyor-01": DeviceProfile(
        device_id="conveyor-01",
        name="精加工输送带驱动 01",
        line_id="line-b",
        device_type="conveyor_drive",
        initial_status=DeviceStatus.RUNNING,
        nominal_temp=49.0,
        nominal_vibration=3.4,
        nominal_current=16.0,
        nominal_rpm=1200.0,
        temp_threshold=68.0,
        vibration_threshold=6.5,
        current_threshold=24.0,
    ),
}


@dataclass(frozen=True)
class FaultInjection:
    """Fault injection schedule for a specific device."""

    device_id: str
    scenario: FaultScenario
    start_step: int = 0
    end_step: int | None = None
    severity_factor: float = 1.0

    def is_active_at(self, step: int) -> bool:
        """Return True if this fault injection is active on ``step``."""
        if step < self.start_step:
            return False
        if self.end_step is not None and step > self.end_step:
            return False
        return self.scenario != FaultScenario.NORMAL


@dataclass(frozen=True)
class SimulatedMqttMessage:
    """Canonical MQTT topic + validated Pydantic payload emitted by the simulator."""

    topic: str
    channel: MqttChannel
    payload: TelemetryPayload | DeviceStatusPayload | AlertEventPayload
    payload_json: str


@dataclass(frozen=True)
class MqttPublishResult:
    """Result of publishing simulated messages to an external MQTT broker."""

    connected: bool
    published_count: int
    degraded: bool
    error: str | None = None


@dataclass(frozen=True)
class SimulationBatchReport:
    """Summary returned by zero-dependency ``simulate_batch_to_db``."""

    seed: int
    steps: int
    device_ids: tuple[str, ...]
    messages_generated: int
    telemetry_inserted: int
    status_updated: int
    alerts_created: int
    alerts_updated: int


def _profile_from_db_device(device: Device) -> DeviceProfile:
    base = DEFAULT_DEVICE_PROFILES.get(device.device_id)
    if base is not None:
        return DeviceProfile(
            device_id=device.device_id,
            name=device.name,
            line_id=device.line_id,
            device_type=device.device_type,
            initial_status=DeviceStatus(device.status),
            nominal_temp=min(base.nominal_temp, device.temp_threshold * 0.78),
            nominal_vibration=min(base.nominal_vibration, device.vibration_threshold * 0.60),
            nominal_current=min(base.nominal_current, device.current_threshold * 0.72),
            nominal_rpm=base.nominal_rpm,
            temp_threshold=device.temp_threshold,
            vibration_threshold=device.vibration_threshold,
            current_threshold=device.current_threshold,
        )

    nominal_rpm = DEFAULT_NOMINAL_RPM_BY_TYPE.get(device.device_type, 1500.0)
    return DeviceProfile(
        device_id=device.device_id,
        name=device.name,
        line_id=device.line_id,
        device_type=device.device_type,
        initial_status=DeviceStatus(device.status),
        nominal_temp=round(device.temp_threshold * 0.72, 2),
        nominal_vibration=round(device.vibration_threshold * 0.55, 2),
        nominal_current=round(device.current_threshold * 0.68, 2),
        nominal_rpm=nominal_rpm,
        temp_threshold=device.temp_threshold,
        vibration_threshold=device.vibration_threshold,
        current_threshold=device.current_threshold,
    )


def _normalize_faults(
    faults: Sequence[FaultInjection] | Mapping[str, FaultScenario | str] | None,
) -> list[FaultInjection]:
    if faults is None:
        return []
    if isinstance(faults, Mapping):
        normalized: list[FaultInjection] = []
        for device_id, scenario_raw in faults.items():
            scenario = (
                scenario_raw
                if isinstance(scenario_raw, FaultScenario)
                else FaultScenario(str(scenario_raw))
            )
            normalized.append(FaultInjection(device_id=device_id, scenario=scenario))
        return normalized
    return list(faults)


class IndustrialMqttSimulator:
    """Physics-inspired MQTT telemetry simulator for industrial workshop equipment."""

    def __init__(
        self,
        *,
        seed: int = 42,
        topic_prefix: str = MQTT_TOPIC_PREFIX,
        profiles: Mapping[str, DeviceProfile] | None = None,
        base_time: datetime | None = None,
        step_interval_seconds: int = 10,
    ) -> None:
        self._seed = seed
        self._rng = random.Random(seed)
        self._topic_prefix = topic_prefix
        self._profiles: dict[str, DeviceProfile] = (
            dict(profiles) if profiles is not None else dict(DEFAULT_DEVICE_PROFILES)
        )
        self._base_time = base_time or utc_now().replace(microsecond=0)
        self._step_interval_seconds = max(1, step_interval_seconds)

    @property
    def seed(self) -> int:
        """Random seed governing deterministic simulation runs."""
        return self._seed

    @property
    def profiles(self) -> Mapping[str, DeviceProfile]:
        """Registered device profiles known to this simulator."""
        return self._profiles

    def generate_batch(
        self,
        steps: int = 10,
        *,
        device_ids: Sequence[str] | None = None,
        faults: Sequence[FaultInjection] | Mapping[str, FaultScenario | str] | None = None,
        include_status: bool = True,
    ) -> list[SimulatedMqttMessage]:
        """Generate a reproducible batch of MQTT telemetry, status, and alert messages."""
        if steps < 1:
            raise ValueError("steps must be >= 1.")

        selected_ids = (
            list(device_ids) if device_ids is not None else sorted(self._profiles.keys())
        )
        for dev_id in selected_ids:
            if dev_id not in self._profiles:
                raise LookupError(f"Unknown device_id {dev_id!r} in simulator profiles.")

        normalized_faults = _normalize_faults(faults)
        faults_by_device: dict[str, list[FaultInjection]] = {}
        for inj in normalized_faults:
            faults_by_device.setdefault(inj.device_id, []).append(inj)

        messages: list[SimulatedMqttMessage] = []
        uptime_base = 3600

        for step in range(steps):
            ts = self._base_time + timedelta(seconds=step * self._step_interval_seconds)
            for dev_id in selected_ids:
                profile = self._profiles[dev_id]
                active_faults = [
                    f for f in faults_by_device.get(dev_id, ()) if f.is_active_at(step)
                ]
                scenarios = [f.scenario for f in active_faults]
                severity_factor = max((f.severity_factor for f in active_faults), default=1.0)

                if FaultScenario.COMM_LOSS in scenarios:
                    messages.extend(self._emit_comm_loss(profile, ts, step))
                    continue

                messages.extend(
                    self._emit_step_messages(
                        profile=profile,
                        ts=ts,
                        step=step,
                        uptime_seconds=uptime_base + step * self._step_interval_seconds,
                        scenarios=scenarios,
                        severity_factor=severity_factor,
                        include_status=include_status,
                    )
                )

        return messages

    def _emit_comm_loss(
        self,
        profile: DeviceProfile,
        ts: datetime,
        step: int,
    ) -> list[SimulatedMqttMessage]:
        status_payload = DeviceStatusPayload(
            device_id=profile.device_id,
            line_id=profile.line_id,
            ts=ts,
            status=DeviceStatus.OFFLINE,
            uptime_seconds=0,
            message=f"设备 {profile.device_id} MQTT 心跳丢失，通信离线（step={step}）。",
        )
        status_topic = build_mqtt_topic(
            profile.line_id,
            profile.device_id,
            MqttChannel.STATUS,
            prefix=self._topic_prefix,
        )

        alert_payload = AlertEventPayload(
            alert_id=f"alert-{profile.device_id}-comm-loss-{self._seed}",
            device_id=profile.device_id,
            line_id=profile.line_id,
            ts=ts,
            severity=AlertSeverity.CRITICAL,
            category="comm_loss",
            message=(
                f"设备 {profile.name} ({profile.device_id}) 连续心跳超时，"
                "MQTT 边缘通信中断，请检查网关与现场运行状态。"
            ),
            metric_name="heartbeat_timeout",
            metric_value=float(step + 1),
            threshold_value=3.0,
        )
        alert_topic = build_mqtt_topic(
            profile.line_id,
            profile.device_id,
            MqttChannel.ALERT,
            prefix=self._topic_prefix,
        )

        return [
            SimulatedMqttMessage(
                topic=status_topic,
                channel=MqttChannel.STATUS,
                payload=status_payload,
                payload_json=status_payload.model_dump_json(),
            ),
            SimulatedMqttMessage(
                topic=alert_topic,
                channel=MqttChannel.ALERT,
                payload=alert_payload,
                payload_json=alert_payload.model_dump_json(),
            ),
        ]

    def _emit_step_messages(
        self,
        *,
        profile: DeviceProfile,
        ts: datetime,
        step: int,
        uptime_seconds: int,
        scenarios: Sequence[FaultScenario],
        severity_factor: float,
        include_status: bool,
    ) -> list[SimulatedMqttMessage]:
        wave = math.sin(step * 0.65)
        is_idle = profile.initial_status == DeviceStatus.IDLE and not scenarios

        temp = profile.nominal_temp + wave * 1.4 + self._rng.gauss(0.0, profile.temp_std)
        vib = profile.nominal_vibration + abs(wave) * 0.25 + self._rng.gauss(0.0, profile.vibration_std)
        curr = profile.nominal_current + wave * 0.8 + self._rng.gauss(0.0, profile.current_std)
        rpm = (
            0.0
            if is_idle
            else profile.nominal_rpm + wave * 20.0 + self._rng.gauss(0.0, profile.rpm_std)
        )

        ramp = min(1.0, 0.75 + 0.08 * step) * max(0.8, severity_factor)

        if FaultScenario.OVERHEAT in scenarios:
            temp = profile.temp_threshold * (1.14 + 0.10 * ramp) + self._rng.gauss(0.0, 0.8)
            vib = max(vib, profile.vibration_threshold * 0.88 + self._rng.gauss(0.0, 0.2))
            curr = max(curr, profile.current_threshold * 0.90 + self._rng.gauss(0.0, 0.5))

        if FaultScenario.BEARING_VIBRATION in scenarios:
            vib = profile.vibration_threshold * (1.35 + 0.28 * ramp) + abs(
                self._rng.gauss(0.0, 0.35)
            )
            temp = max(temp, profile.temp_threshold * 0.92 + self._rng.gauss(0.0, 0.7))

        if FaultScenario.OVERCURRENT in scenarios:
            curr = profile.current_threshold * (1.22 + 0.16 * ramp) + abs(
                self._rng.gauss(0.0, 0.6)
            )
            temp = max(temp, profile.temp_threshold * 0.94 + self._rng.gauss(0.0, 0.6))
            if rpm > 0:
                rpm = rpm * 0.86

        if FaultScenario.RPM_DROP in scenarios:
            rpm = profile.nominal_rpm * max(0.15, 0.34 - 0.08 * ramp) + self._rng.gauss(0.0, 15.0)
            curr = max(curr, profile.current_threshold * 0.96 + self._rng.gauss(0.0, 0.6))
            vib = max(vib, profile.vibration_threshold * 0.92 + self._rng.gauss(0.0, 0.25))

        # Clamp strictly within frozen TelemetryPayload physical bounds
        temp = round(max(-40.0, min(250.0, temp)), 2)
        vib = round(max(0.0, min(100.0, vib)), 3)
        curr = round(max(0.0, min(500.0, curr)), 2)
        rpm = round(max(0.0, min(30000.0, rpm)), 1)

        effective_status = DeviceStatus.IDLE if is_idle else DeviceStatus.RUNNING
        assessment = compute_health_and_anomaly(
            temperature=temp,
            vibration=vib,
            current=curr,
            rpm=rpm,
            temp_threshold=profile.temp_threshold,
            vibration_threshold=profile.vibration_threshold,
            current_threshold=profile.current_threshold,
            nominal_rpm=profile.nominal_rpm,
            device_status=effective_status,
        )

        telemetry_payload = TelemetryPayload(
            device_id=profile.device_id,
            line_id=profile.line_id,
            ts=ts,
            temperature=temp,
            vibration=vib,
            current=curr,
            rpm=rpm,
            health_score=assessment.health_score,
            is_anomaly=assessment.is_anomaly,
        )
        telemetry_topic = build_mqtt_topic(
            profile.line_id,
            profile.device_id,
            MqttChannel.TELEMETRY,
            prefix=self._topic_prefix,
        )

        emitted: list[SimulatedMqttMessage] = [
            SimulatedMqttMessage(
                topic=telemetry_topic,
                channel=MqttChannel.TELEMETRY,
                payload=telemetry_payload,
                payload_json=telemetry_payload.model_dump_json(),
            )
        ]

        if include_status and (step == 0 or assessment.is_anomaly):
            if assessment.is_anomaly:
                status_val = (
                    DeviceStatus.FAULT
                    if assessment.severity == AlertSeverity.CRITICAL
                    else DeviceStatus.WARNING
                )
                status_msg = "; ".join(b.message for b in assessment.breaches) or "检测到运行异常。"
            else:
                status_val = effective_status
                status_msg = f"设备 {profile.device_id} 运行状态正常。"

            status_payload = DeviceStatusPayload(
                device_id=profile.device_id,
                line_id=profile.line_id,
                ts=ts,
                status=status_val,
                uptime_seconds=uptime_seconds,
                message=status_msg[:500],
            )
            status_topic = build_mqtt_topic(
                profile.line_id,
                profile.device_id,
                MqttChannel.STATUS,
                prefix=self._topic_prefix,
            )
            emitted.append(
                SimulatedMqttMessage(
                    topic=status_topic,
                    channel=MqttChannel.STATUS,
                    payload=status_payload,
                    payload_json=status_payload.model_dump_json(),
                )
            )

        for breach in assessment.breaches:
            alert_payload = AlertEventPayload(
                alert_id=f"alert-{profile.device_id}-{breach.category}-{self._seed}",
                device_id=profile.device_id,
                line_id=profile.line_id,
                ts=ts,
                severity=breach.severity,
                category=breach.category,
                message=breach.message,
                metric_name=breach.metric_name,
                metric_value=breach.metric_value,
                threshold_value=breach.threshold_value,
            )
            alert_topic = build_mqtt_topic(
                profile.line_id,
                profile.device_id,
                MqttChannel.ALERT,
                prefix=self._topic_prefix,
            )
            emitted.append(
                SimulatedMqttMessage(
                    topic=alert_topic,
                    channel=MqttChannel.ALERT,
                    payload=alert_payload,
                    payload_json=alert_payload.model_dump_json(),
                )
            )

        return emitted

    def publish_to_broker(
        self,
        messages: Sequence[SimulatedMqttMessage],
        *,
        host: str = "127.0.0.1",
        port: int = 1883,
        client_id: str = "ind-ops-mas-simulator",
        username: str = "",
        password: str = "",
        timeout_seconds: float = 3.0,
    ) -> MqttPublishResult:
        """Publish generated MQTT messages to a local broker with graceful fallback."""
        try:
            import paho.mqtt.client as mqtt_client  # type: ignore[import-not-found]
        except ImportError:
            return MqttPublishResult(
                connected=False,
                published_count=0,
                degraded=True,
                error="paho-mqtt is not installed; falling back to in-process direct DB mode.",
            )

        published = 0
        try:
            client = mqtt_client.Client(client_id=client_id)
            if username:
                client.username_pw_set(username, password)
            client.connect(host, port, keepalive=max(5, int(timeout_seconds)))
            client.loop_start()
            try:
                for msg in messages:
                    info: Any = client.publish(msg.topic, msg.payload_json, qos=1)
                    info.wait_for_publish(timeout=timeout_seconds)
                    published += 1
            finally:
                client.loop_stop()
                client.disconnect()
            return MqttPublishResult(
                connected=True,
                published_count=published,
                degraded=False,
                error=None,
            )
        except Exception as exc:  # noqa: BLE001 - graceful degradation when broker unavailable
            return MqttPublishResult(
                connected=False,
                published_count=published,
                degraded=True,
                error=f"MQTT broker {host}:{port} unavailable: {exc}",
            )


def simulate_batch_to_db(
    session_factory: sessionmaker[Session],
    *,
    steps: int = 10,
    seed: int = 42,
    device_ids: Sequence[str] | None = None,
    faults: Sequence[FaultInjection] | Mapping[str, FaultScenario | str] | None = None,
    auto_seed_devices: bool = True,
    topic_prefix: str = MQTT_TOPIC_PREFIX,
    base_time: datetime | None = None,
    include_status: bool = True,
) -> SimulationBatchReport:
    """Run zero-dependency in-process MQTT simulation and write directly into SQLite.

    Guarantees 100% deterministic offline operation without requiring Mosquitto/EMQX
    or ``paho-mqtt``.
    """
    ingestor = MqttTelemetryIngestor(session_factory, topic_prefix=topic_prefix)

    with session_factory() as session:
        if auto_seed_devices:
            seed_sample_devices(session)

        db_devices = list(session.scalars(select(Device).order_by(Device.device_id)).all())
        profiles = {d.device_id: _profile_from_db_device(d) for d in db_devices}

        target_ids = (
            tuple(device_ids) if device_ids is not None else tuple(sorted(profiles.keys()))
        )
        simulator = IndustrialMqttSimulator(
            seed=seed,
            topic_prefix=topic_prefix,
            profiles=profiles,
            base_time=base_time,
        )
        messages = simulator.generate_batch(
            steps=steps,
            device_ids=target_ids,
            faults=faults,
            include_status=include_status,
        )

        telemetry_inserted = 0
        status_updated = 0
        alerts_created = 0
        alerts_updated = 0

        for msg in messages:
            res = ingestor.ingest_message(
                session,
                msg.topic,
                msg.payload_json,
                allow_cross_protocol=True,
            )
            if res.telemetry_record_id is not None:
                telemetry_inserted += 1
            if res.device_status_updated:
                status_updated += 1
            alerts_created += len(res.alerts_created)
            alerts_updated += len(res.alerts_updated)

        session.commit()

    return SimulationBatchReport(
        seed=seed,
        steps=steps,
        device_ids=target_ids,
        messages_generated=len(messages),
        telemetry_inserted=telemetry_inserted,
        status_updated=status_updated,
        alerts_created=alerts_created,
        alerts_updated=alerts_updated,
    )


__all__ = [
    "DEFAULT_DEVICE_PROFILES",
    "DeviceProfile",
    "FaultInjection",
    "FaultScenario",
    "IndustrialMqttSimulator",
    "MqttPublishResult",
    "SimulatedMqttMessage",
    "SimulationBatchReport",
    "simulate_batch_to_db",
]
