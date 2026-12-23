"""Continuous background industrial telemetry stream with MQTT-first + local fallback.

Generates smooth, physics-inspired sensor micro-fluctuations (temperature, vibration,
current, RPM) for all registered devices on a steady cadence, routes through a local
MQTT broker when available (automatically falling back to the identical in-process
SQLite ingestion pipeline when no broker is running), deduplicates active alerts, and
enforces a bounded per-device rolling window on ``telemetry_records``.
"""

from __future__ import annotations

import logging
import math
import random
import socket
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import delete, desc, select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import DeviceStatus, utc_now
from ind_ops_mas.contracts.mqtt import (
    MQTT_TOPIC_PREFIX,
    MqttChannel,
    TelemetryPayload,
    build_mqtt_topic,
)
from ind_ops_mas.db.models import Device, TelemetryRecord
from ind_ops_mas.mqtt.ingestor import (
    MqttTelemetryIngestor,
    compute_health_and_anomaly,
)
from ind_ops_mas.mqtt.simulator import (
    DeviceProfile,
    FaultScenario,
    _profile_from_db_device,
)

logger = logging.getLogger(__name__)

DEFAULT_LIVE_INTERVAL_SECONDS: Final[float] = 2.5
DEFAULT_MAX_RECORDS_PER_DEVICE: Final[int] = 240
_BROKER_PROBE_TIMEOUT_SECONDS: Final[float] = 0.25
_BROKER_REPROBE_INTERVAL_SECONDS: Final[float] = 60.0

DEFAULT_LIVE_FAULT_SCENARIOS: Final[dict[str, FaultScenario]] = {
    "cnc-01": FaultScenario.OVERHEAT,
    "pump-01": FaultScenario.BEARING_VIBRATION,
    "motor-01": FaultScenario.OVERCURRENT,
    "conveyor-01": FaultScenario.RPM_DROP,
}


@dataclass(frozen=True)
class LiveTickReport:
    """Structured summary produced by a single live telemetry sampling tick."""

    tick_index: int
    timestamp: datetime
    mode: str
    devices_processed: int
    telemetry_inserted: int
    alerts_created: int
    alerts_updated: int
    records_pruned: int


@dataclass
class _DeviceLiveState:
    """Mutable continuous physical state for smooth Ornstein-Uhlenbeck evolution."""

    temperature: float
    vibration: float
    current: float
    rpm: float
    phase: float
    omega: float


def prune_telemetry_history(
    session: Session,
    device_ids: Sequence[str] | None = None,
    *,
    max_records_per_device: int = DEFAULT_MAX_RECORDS_PER_DEVICE,
) -> int:
    """Keep at most ``max_records_per_device`` newest telemetry rows for each device.

    Caller controls transaction commit. Returns the total number of pruned rows.
    """
    if max_records_per_device < 1:
        raise ValueError("max_records_per_device must be >= 1.")

    if device_ids is None:
        target_ids = list(session.scalars(select(Device.device_id)).all())
    else:
        target_ids = list(dict.fromkeys(device_ids))

    pruned_total = 0
    for dev_id in target_ids:
        keep_ids_subq = (
            select(TelemetryRecord.id)
            .where(TelemetryRecord.device_id == dev_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
            .limit(max_records_per_device)
            .scalar_subquery()
        )
        result = session.execute(
            delete(TelemetryRecord).where(
                TelemetryRecord.device_id == dev_id,
                TelemetryRecord.id.not_in(keep_ids_subq),
            )
        )
        if result.rowcount and result.rowcount > 0:
            pruned_total += int(result.rowcount)

    return pruned_total


def _probe_tcp_broker(host: str, port: int, timeout: float = _BROKER_PROBE_TIMEOUT_SECONDS) -> bool:
    """Return True if a TCP listener is reachable at ``host:port``."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class LiveTelemetryStream:
    """Background live telemetry generator & ingestor with MQTT-first local fallback."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        interval_seconds: float = DEFAULT_LIVE_INTERVAL_SECONDS,
        max_records_per_device: int = DEFAULT_MAX_RECORDS_PER_DEVICE,
        topic_prefix: str = MQTT_TOPIC_PREFIX,
        mqtt_host: str = "127.0.0.1",
        mqtt_port: int = 1883,
        mqtt_client_id: str = "ind-ops-mas-live",
        mqtt_username: str = "",
        mqtt_password: str = "",
        fault_scenarios: Mapping[str, FaultScenario | str] | None = None,
        seed: int | None = None,
        on_mqtt_status_change: Callable[[bool], None] | None = None,
    ) -> None:
        if not math.isfinite(interval_seconds) or interval_seconds <= 0:
            raise ValueError("interval_seconds must be a finite number > 0.")
        if max_records_per_device < 1:
            raise ValueError("max_records_per_device must be >= 1.")

        self._session_factory = session_factory
        self._interval_seconds = float(interval_seconds)
        self._max_records_per_device = int(max_records_per_device)
        self._topic_prefix = topic_prefix
        self._mqtt_host = mqtt_host
        self._mqtt_port = int(mqtt_port)
        self._mqtt_client_id = mqtt_client_id
        self._mqtt_username = mqtt_username
        self._mqtt_password = mqtt_password
        self._on_mqtt_status_change = on_mqtt_status_change

        raw_faults = (
            DEFAULT_LIVE_FAULT_SCENARIOS if fault_scenarios is None else fault_scenarios
        )
        self._fault_scenarios: dict[str, FaultScenario] = {
            dev_id: (
                scen if isinstance(scen, FaultScenario) else FaultScenario(str(scen))
            )
            for dev_id, scen in raw_faults.items()
        }

        self._rng = random.Random(seed)
        self._ingestor = MqttTelemetryIngestor(session_factory, topic_prefix=topic_prefix)

        self._states: dict[str, _DeviceLiveState] = {}
        self._last_tick_ts: datetime | None = None
        self._tick_count = 0
        self._state_lock = threading.Lock()

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._mqtt_connected = False
        self._pub_client: Any = None
        self._sub_client: Any = None
        self._last_broker_probe_monotonic: float | None = None
        self._broker_ingested_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        """Return True while the background sampling thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def mqtt_connected(self) -> bool:
        """Return True when publishing/subscribing through an external MQTT broker."""
        return self._mqtt_connected

    @property
    def tick_count(self) -> int:
        """Total number of sampling ticks executed since startup."""
        return self._tick_count

    def _set_mqtt_connected(self, connected: bool) -> None:
        if self._mqtt_connected != connected:
            self._mqtt_connected = connected
            if self._on_mqtt_status_change is not None:
                try:
                    self._on_mqtt_status_change(connected)
                except Exception:
                    logger.debug("Ignoring error in on_mqtt_status_change callback", exc_info=True)

    @staticmethod
    def _close_mqtt_client(client: Any) -> None:
        if client is None:
            return
        try:
            client.loop_stop()
        except Exception:
            logger.debug("Ignoring MQTT loop_stop error during cleanup", exc_info=True)
        try:
            client.disconnect()
        except Exception:
            logger.debug("Ignoring MQTT disconnect error during cleanup", exc_info=True)

    @staticmethod
    def _build_mqtt_client(mqtt_client_mod: Any, client_id: str) -> Any:
        callback_api_version = getattr(mqtt_client_mod, "CallbackAPIVersion", None)
        if callback_api_version is not None:
            version = getattr(callback_api_version, "VERSION2", None) or getattr(
                callback_api_version, "VERSION1", None
            )
            if version is not None:
                return mqtt_client_mod.Client(
                    callback_api_version=version,
                    client_id=client_id,
                )
        return mqtt_client_mod.Client(client_id=client_id)

    def _disconnect_mqtt_clients(self) -> None:
        for attr in ("_pub_client", "_sub_client"):
            client = getattr(self, attr, None)
            setattr(self, attr, None)
            self._close_mqtt_client(client)
        self._set_mqtt_connected(False)

    def _try_connect_mqtt_broker(self, *, force: bool = False) -> bool:
        """Attempt to establish persistent pub/sub clients if a local MQTT broker is up."""
        if self._mqtt_connected and self._pub_client is not None and self._sub_client is not None:
            return True

        now_mono = time.monotonic()
        if (
            not force
            and self._last_broker_probe_monotonic is not None
            and (now_mono - self._last_broker_probe_monotonic) < _BROKER_REPROBE_INTERVAL_SECONDS
        ):
            return False
        self._last_broker_probe_monotonic = now_mono

        try:
            import paho.mqtt.client as mqtt_client  # type: ignore[import-not-found]
        except ImportError:
            self._set_mqtt_connected(False)
            return False

        if not _probe_tcp_broker(self._mqtt_host, self._mqtt_port):
            self._set_mqtt_connected(False)
            return False

        self._disconnect_mqtt_clients()
        sub: Any = None
        pub: Any = None
        try:
            sub = self._build_mqtt_client(mqtt_client, f"{self._mqtt_client_id}-sub")
            pub = self._build_mqtt_client(mqtt_client, f"{self._mqtt_client_id}-pub")
            if self._mqtt_username:
                sub.username_pw_set(self._mqtt_username, self._mqtt_password)
                pub.username_pw_set(self._mqtt_username, self._mqtt_password)

            def _on_message(_client: Any, _userdata: Any, msg: Any) -> None:
                try:
                    with self._broker_ingested_lock:
                        res = self._ingestor.ingest_to_db(msg.topic, msg.payload)
                        with self._session_factory() as session:
                            prune_telemetry_history(
                                session,
                                [res.device_id],
                                max_records_per_device=self._max_records_per_device,
                            )
                            session.commit()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("MQTT subscriber failed to ingest %s: %s", msg.topic, exc)

            sub.on_message = _on_message
            sub.connect(self._mqtt_host, self._mqtt_port, keepalive=30)
            sub.subscribe(f"{self._topic_prefix}/+/device/+/+")
            sub.loop_start()
            self._sub_client = sub

            pub.connect(self._mqtt_host, self._mqtt_port, keepalive=30)
            pub.loop_start()
            self._pub_client = pub

            self._set_mqtt_connected(True)
            logger.info(
                "LiveTelemetryStream connected to MQTT broker %s:%d (topic prefix=%s).",
                self._mqtt_host,
                self._mqtt_port,
                self._topic_prefix,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.info(
                "MQTT broker %s:%d unavailable (%s); using local direct ingestion fallback.",
                self._mqtt_host,
                self._mqtt_port,
                exc,
            )
            if self._sub_client is not sub:
                self._close_mqtt_client(sub)
            if self._pub_client is not pub:
                self._close_mqtt_client(pub)
            self._disconnect_mqtt_clients()
            return False

    def _ensure_device_state(
        self,
        session: Session,
        device: Device,
        profile: DeviceProfile,
    ) -> _DeviceLiveState:
        existing = self._states.get(device.device_id)
        if existing is not None:
            return existing

        latest = session.scalar(
            select(TelemetryRecord)
            .where(TelemetryRecord.device_id == device.device_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
            .limit(1)
        )
        phase = self._rng.uniform(0.0, 2.0 * math.pi)
        omega = self._rng.uniform(0.22, 0.36)

        if latest is not None:
            state = _DeviceLiveState(
                temperature=float(latest.temperature),
                vibration=float(latest.vibration),
                current=float(latest.current),
                rpm=float(latest.rpm),
                phase=phase,
                omega=omega,
            )
        else:
            is_stopped = device.status in (
                DeviceStatus.IDLE.value,
                DeviceStatus.MAINTENANCE.value,
            )
            state = _DeviceLiveState(
                temperature=profile.nominal_temp,
                vibration=profile.nominal_vibration,
                current=profile.nominal_current,
                rpm=0.0 if is_stopped else profile.nominal_rpm,
                phase=phase,
                omega=omega,
            )

        self._states[device.device_id] = state
        return state

    def _compute_targets(
        self,
        device: Device,
        profile: DeviceProfile,
        wave: float,
        slow_wave: float,
    ) -> tuple[float, float, float, float, DeviceStatus]:
        """Compute smooth target sensor values according to device status and fault regime."""
        status = DeviceStatus(device.status)

        # Respect operator-approved maintenance shutdown: smooth cooldown toward idle/ambient
        if status == DeviceStatus.MAINTENANCE:
            return (
                36.0 + wave * 0.6,
                0.25 + abs(wave) * 0.08,
                1.8 + abs(slow_wave) * 0.3,
                0.0,
                DeviceStatus.MAINTENANCE,
            )

        scenario = self._fault_scenarios.get(device.device_id, FaultScenario.NORMAL)

        if scenario == FaultScenario.OVERHEAT:
            # Oscillates realistically in thermal stress zone above temp_threshold
            temp_t = profile.temp_threshold * (1.11 + 0.045 * wave + 0.025 * slow_wave)
            vib_t = profile.vibration_threshold * (0.96 + 0.11 * wave + 0.05 * slow_wave)
            curr_t = profile.current_threshold * (0.91 + 0.05 * wave)
            rpm_t = profile.nominal_rpm * (0.985 + 0.012 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.BEARING_VIBRATION:
            # Elevated bearing vibration wave above vibration_threshold + mild thermal rise
            temp_t = profile.temp_threshold * (0.93 + 0.04 * slow_wave + 0.02 * wave)
            vib_t = profile.vibration_threshold * (1.22 + 0.16 * wave + 0.07 * slow_wave)
            curr_t = profile.current_threshold * (0.82 + 0.05 * wave)
            rpm_t = profile.nominal_rpm * (0.99 + 0.01 * wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.OVERCURRENT:
            # Drive motor overload current wave above current_threshold + warm winding + slight drag
            temp_t = profile.temp_threshold * (0.95 + 0.04 * slow_wave + 0.015 * wave)
            vib_t = profile.vibration_threshold * (0.72 + 0.09 * wave)
            curr_t = profile.current_threshold * (1.14 + 0.08 * wave + 0.04 * slow_wave)
            rpm_t = profile.nominal_rpm * (0.87 + 0.025 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.RPM_DROP:
            # Conveyor slip / stall oscillation below 55% nominal RPM + elevated torque current
            temp_t = profile.temp_threshold * (0.84 + 0.04 * slow_wave)
            vib_t = profile.vibration_threshold * (0.93 + 0.09 * wave)
            curr_t = profile.current_threshold * (1.02 + 0.06 * wave + 0.03 * slow_wave)
            rpm_t = profile.nominal_rpm * (0.36 + 0.09 * wave + 0.04 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        # Normal healthy devices: smooth gentle drift well inside safe rated envelope
        if status == DeviceStatus.IDLE:
            temp_t = min(profile.temp_threshold * 0.72, profile.nominal_temp + wave * 1.1)
            vib_t = min(profile.vibration_threshold * 0.45, profile.nominal_vibration + abs(wave) * 0.15)
            curr_t = min(profile.current_threshold * 0.50, profile.nominal_current + wave * 0.5)
            rpm_t = 0.0
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.IDLE

        temp_t = min(profile.temp_threshold * 0.84, profile.nominal_temp + wave * 1.8 + slow_wave * 0.9)
        vib_t = min(
            profile.vibration_threshold * 0.72,
            profile.nominal_vibration + wave * 0.30 + slow_wave * 0.15,
        )
        curr_t = min(
            profile.current_threshold * 0.80,
            profile.nominal_current + wave * 1.2 + slow_wave * 0.6,
        )
        rpm_t = profile.nominal_rpm + wave * 24.0 + slow_wave * 12.0
        return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

    def _evolve_device_payload(
        self,
        session: Session,
        device: Device,
        ts: datetime,
    ) -> tuple[str, TelemetryPayload] | None:
        if device.status == DeviceStatus.OFFLINE.value:
            return None

        profile = _profile_from_db_device(device)
        state = self._ensure_device_state(session, device, profile)

        state.phase += state.omega
        wave = math.sin(state.phase)
        slow_wave = math.cos(state.phase * 0.43 + 0.7)

        temp_t, vib_t, curr_t, rpm_t, eval_status = self._compute_targets(
            device, profile, wave, slow_wave
        )

        # Ornstein-Uhlenbeck smooth step toward physical target + small sensor noise
        alpha = 0.34
        is_normal = (
            self._fault_scenarios.get(device.device_id, FaultScenario.NORMAL) == FaultScenario.NORMAL
            and eval_status != DeviceStatus.MAINTENANCE
        )
        next_temp = state.temperature + alpha * (temp_t - state.temperature) + self._rng.gauss(0.0, 0.35)
        next_vib = state.vibration + alpha * (vib_t - state.vibration) + self._rng.gauss(0.0, 0.08)
        next_curr = state.current + alpha * (curr_t - state.current) + self._rng.gauss(0.0, 0.28)
        if rpm_t <= 0.0 and eval_status in (DeviceStatus.IDLE, DeviceStatus.MAINTENANCE):
            next_rpm = max(0.0, state.rpm * 0.45)
            if next_rpm < 5.0:
                next_rpm = 0.0
        else:
            next_rpm = state.rpm + alpha * (rpm_t - state.rpm) + self._rng.gauss(0.0, 8.0)

        # Keep healthy devices cleanly inside rated limits so noise never creates false alarms
        if is_normal:
            next_temp = min(next_temp, device.temp_threshold * 0.88)
            next_vib = min(next_vib, device.vibration_threshold * 0.80)
            next_curr = min(next_curr, device.current_threshold * 0.85)
            if eval_status == DeviceStatus.RUNNING:
                next_rpm = max(next_rpm, profile.nominal_rpm * 0.78)

        # Clamp strictly within frozen TelemetryPayload physical bounds
        next_temp = round(max(-40.0, min(250.0, next_temp)), 2)
        next_vib = round(max(0.0, min(100.0, next_vib)), 3)
        next_curr = round(max(0.0, min(500.0, next_curr)), 2)
        next_rpm = round(max(0.0, min(30000.0, next_rpm)), 1)

        state.temperature = next_temp
        state.vibration = next_vib
        state.current = next_curr
        state.rpm = next_rpm

        assessment = compute_health_and_anomaly(
            temperature=next_temp,
            vibration=next_vib,
            current=next_curr,
            rpm=next_rpm,
            temp_threshold=device.temp_threshold,
            vibration_threshold=device.vibration_threshold,
            current_threshold=device.current_threshold,
            nominal_rpm=profile.nominal_rpm,
            device_status=eval_status,
        )

        payload = TelemetryPayload(
            device_id=device.device_id,
            line_id=device.line_id,
            ts=ts,
            temperature=next_temp,
            vibration=next_vib,
            current=next_curr,
            rpm=next_rpm,
            health_score=assessment.health_score,
            is_anomaly=assessment.is_anomaly,
        )
        topic = build_mqtt_topic(
            device.line_id,
            device.device_id,
            MqttChannel.TELEMETRY,
            prefix=self._topic_prefix,
        )
        return topic, payload

    def run_tick(self, *, now: datetime | None = None) -> LiveTickReport:
        """Generate and ingest one full cycle of live telemetry for all devices."""
        with self._state_lock:
            ts = now or utc_now()
            if self._last_tick_ts is not None and ts <= self._last_tick_ts:
                ts = self._last_tick_ts + timedelta(milliseconds=100)
            self._last_tick_ts = ts
            self._tick_count += 1
            tick_index = self._tick_count

            messages: list[tuple[str, TelemetryPayload]] = []
            with self._session_factory() as session:
                devices = list(session.scalars(select(Device).order_by(Device.device_id)).all())
                for device in devices:
                    emitted = self._evolve_device_payload(session, device, ts)
                    if emitted is not None:
                        messages.append(emitted)

            if not messages:
                return LiveTickReport(
                    tick_index=tick_index,
                    timestamp=ts,
                    mode="mqtt_broker" if self._mqtt_connected else "local_direct",
                    devices_processed=0,
                    telemetry_inserted=0,
                    alerts_created=0,
                    alerts_updated=0,
                    records_pruned=0,
                )

            # MQTT-first path when broker is reachable and paho-mqtt is installed
            if self._try_connect_mqtt_broker():
                try:
                    published = 0
                    for topic, payload in messages:
                        info: Any = self._pub_client.publish(
                            topic, payload.model_dump_json(), qos=1
                        )
                        info.wait_for_publish(timeout=1.5)
                        published += 1
                    return LiveTickReport(
                        tick_index=tick_index,
                        timestamp=ts,
                        mode="mqtt_broker",
                        devices_processed=len(messages),
                        telemetry_inserted=published,
                        alerts_created=0,
                        alerts_updated=0,
                        records_pruned=0,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "MQTT publish failed on tick #%d (%s); falling back to local direct DB ingest.",
                        tick_index,
                        exc,
                    )
                    self._disconnect_mqtt_clients()

            # Zero-dependency local direct ingestion using identical MqttTelemetryIngestor pipeline
            telemetry_inserted = 0
            alerts_created = 0
            alerts_updated = 0
            pruned = 0

            with self._session_factory() as session:
                device_ids: list[str] = []
                for topic, payload in messages:
                    res = self._ingestor.ingest_message(session, topic, payload)
                    device_ids.append(payload.device_id)
                    if res.telemetry_record_id is not None:
                        telemetry_inserted += 1
                    alerts_created += len(res.alerts_created)
                    alerts_updated += len(res.alerts_updated)

                pruned = prune_telemetry_history(
                    session,
                    device_ids,
                    max_records_per_device=self._max_records_per_device,
                )
                session.commit()

            return LiveTickReport(
                tick_index=tick_index,
                timestamp=ts,
                mode="local_direct",
                devices_processed=len(messages),
                telemetry_inserted=telemetry_inserted,
                alerts_created=alerts_created,
                alerts_updated=alerts_updated,
                records_pruned=pruned,
            )

    def _run_loop(self) -> None:
        logger.info(
            "LiveTelemetryStream started (interval=%.2fs, max_records_per_device=%d).",
            self._interval_seconds,
            self._max_records_per_device,
        )
        # Probe broker once at startup (fast 250ms timeout)
        self._try_connect_mqtt_broker(force=True)

        while not self._stop_event.is_set():
            tick_start = time.monotonic()
            try:
                self.run_tick()
            except Exception:
                logger.exception("Unhandled error in LiveTelemetryStream tick.")

            elapsed = time.monotonic() - tick_start
            wait_seconds = max(0.05, self._interval_seconds - elapsed)
            if self._stop_event.wait(wait_seconds):
                break

        self._disconnect_mqtt_clients()
        logger.info("LiveTelemetryStream stopped cleanly after %d ticks.", self._tick_count)

    def start(self) -> None:
        """Start the background daemon thread if not already running."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="ind-ops-live-telemetry",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the background thread to stop and wait until it exits cleanly."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        self._disconnect_mqtt_clients()


__all__ = [
    "DEFAULT_LIVE_FAULT_SCENARIOS",
    "DEFAULT_LIVE_INTERVAL_SECONDS",
    "DEFAULT_MAX_RECORDS_PER_DEVICE",
    "LiveTelemetryStream",
    "LiveTickReport",
    "prune_telemetry_history",
]
