"""Unified protocol background telemetry stream (MQTT 3.1.1 + HTTP Push) & rolling pruning.

Generates smooth, physics-inspired sensor micro-fluctuations (temperature, vibration,
current, RPM) for devices with ``simulator_enabled=True`` on a steady cadence,
dispatches each simulated device through its configured real transport protocol
(standard MQTT 3.1.1 PUBLISH or authenticated HTTP POST ``/api/ingest/http/{device_id}``),
deduplicates active alerts, and enforces a bounded per-device rolling window on
``telemetry_records``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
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
from ind_ops_mas.mqtt.broker import SimpleMqttClient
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
_HTTP_PROBE_RECHECK_SECONDS: Final[float] = 15.0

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
    mqtt_published: int = 0
    http_pushed: int = 0


@dataclass
class _DeviceLiveState:
    """Mutable continuous physical state for smooth Ornstein-Uhlenbeck evolution."""

    temperature: float
    vibration: float
    current: float
    rpm: float
    phase: float
    omega: float


class IngestStats:
    """Thread-safe counters and status metadata for the unified HTTP/MQTT data plane."""

    def __init__(
        self,
        *,
        broker_mode: str = "disabled",
        mqtt_host: str = "127.0.0.1",
        mqtt_port: int = 1883,
    ) -> None:
        self._lock = threading.Lock()
        self._broker_mode = broker_mode
        self._mqtt_host = mqtt_host
        self._mqtt_port = int(mqtt_port)
        self._mqtt_connected = False
        self._mqtt_subscriber_active = False
        self._mqtt_messages_ingested = 0
        self._http_messages_ingested = 0
        self._last_mqtt_ingest_at: datetime | None = None
        self._last_http_ingest_at: datetime | None = None

    def set_broker_info(
        self,
        *,
        broker_mode: str,
        mqtt_host: str | None = None,
        mqtt_port: int | None = None,
    ) -> None:
        with self._lock:
            self._broker_mode = broker_mode
            if mqtt_host is not None:
                self._mqtt_host = mqtt_host
            if mqtt_port is not None:
                self._mqtt_port = int(mqtt_port)

    def set_mqtt_status(self, *, connected: bool, subscriber_active: bool | None = None) -> None:
        with self._lock:
            self._mqtt_connected = bool(connected)
            if subscriber_active is not None:
                self._mqtt_subscriber_active = bool(subscriber_active)

    def record_mqtt_ingest(self, count: int = 1) -> None:
        with self._lock:
            self._mqtt_messages_ingested += count
            self._last_mqtt_ingest_at = utc_now()

    def record_http_ingest(self, count: int = 1) -> None:
        with self._lock:
            self._http_messages_ingested += count
            self._last_http_ingest_at = utc_now()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "broker_mode": self._broker_mode,
                "mqtt_host": self._mqtt_host,
                "mqtt_port": self._mqtt_port,
                "mqtt_connected": self._mqtt_connected,
                "mqtt_subscriber_active": self._mqtt_subscriber_active,
                "mqtt_messages_ingested": self._mqtt_messages_ingested,
                "http_messages_ingested": self._http_messages_ingested,
                "last_mqtt_ingest_at": self._last_mqtt_ingest_at,
                "last_http_ingest_at": self._last_http_ingest_at,
            }


class MqttBrokerIngestSubscriber:
    """Persistent pure-Python MQTT 3.1.1 subscriber feeding all incoming messages into SQLite.

    Includes an automatic background reconnect supervisor so transient broker
    restarts, OS sleep/wake keepalive timeouts, or socket resets never leave
    the platform permanently blind to external MQTT PUBLISH traffic.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        host: str = "127.0.0.1",
        port: int = 1883,
        topic_prefix: str = MQTT_TOPIC_PREFIX,
        client_id: str = "ind-ops-mas-ingestor-sub",
        username: str = "",
        password: str = "",
        keepalive: int = 30,
        max_records_per_device: int = DEFAULT_MAX_RECORDS_PER_DEVICE,
        ingest_stats: IngestStats | None = None,
        on_status_change: Callable[[bool], None] | None = None,
        auto_reconnect: bool = True,
        reconnect_initial_delay: float = 0.5,
        reconnect_max_delay: float = 15.0,
        connect_timeout: float = 3.0,
    ) -> None:
        self._session_factory = session_factory
        self._host = host
        self._port = int(port)
        self._topic_prefix = topic_prefix
        self._max_records_per_device = max(1, int(max_records_per_device))
        self._ingest_stats = ingest_stats
        self._on_status_change = on_status_change
        self._auto_reconnect = bool(auto_reconnect)
        self._reconnect_initial_delay = max(0.05, float(reconnect_initial_delay))
        self._reconnect_max_delay = max(
            self._reconnect_initial_delay, float(reconnect_max_delay)
        )
        self._connect_timeout = max(0.2, float(connect_timeout))
        self._ingestor = MqttTelemetryIngestor(session_factory, topic_prefix=topic_prefix)
        self._ingest_lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._reported_connected: bool | None = None
        self._stop_event = threading.Event()
        self._reconnect_wake = threading.Event()
        self._supervisor_thread: threading.Thread | None = None
        self._reconnect_count = 0
        self._client = SimpleMqttClient(
            client_id=client_id,
            username=username,
            password=password,
            keepalive=keepalive,
            on_message=self._handle_message,
            on_disconnect=self._handle_disconnect,
        )

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    @property
    def reconnect_count(self) -> int:
        return self._reconnect_count

    def _set_connected_state(self, connected: bool) -> None:
        if self._ingest_stats is not None:
            self._ingest_stats.set_mqtt_status(
                connected=connected,
                subscriber_active=connected,
            )
        should_notify = False
        with self._status_lock:
            if self._reported_connected is not connected:
                self._reported_connected = connected
                should_notify = True
        if should_notify and self._on_status_change is not None:
            try:
                self._on_status_change(connected)
            except Exception:
                logger.debug("Ignoring on_status_change error", exc_info=True)

    def _handle_disconnect(self, reason: str | None) -> None:
        if self._stop_event.is_set():
            return
        logger.warning(
            "MqttBrokerIngestSubscriber disconnected from %s:%d (%s); scheduling automatic reconnect.",
            self._host,
            self._port,
            reason or "connection lost",
        )
        self._set_connected_state(False)
        self._reconnect_wake.set()

    def _handle_message(self, topic: str, payload: bytes) -> None:
        try:
            with self._ingest_lock:
                res = self._ingestor.ingest_to_db(topic, payload)
                with self._session_factory() as session:
                    prune_telemetry_history(
                        session,
                        [res.device_id],
                        max_records_per_device=self._max_records_per_device,
                    )
                    session.commit()
                if self._ingest_stats is not None:
                    self._ingest_stats.record_mqtt_ingest(1)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MQTT ingest subscriber rejected message on %s: %s", topic, exc)

    def _connect_and_subscribe(self, *, timeout: float) -> bool:
        with self._conn_lock:
            if self._stop_event.is_set():
                return False
            self._client.connect(self._host, self._port, timeout=timeout)
            self._client.subscribe("#", qos=1, timeout=timeout)
            return True

    def _supervisor_loop(self) -> None:
        backoff = self._reconnect_initial_delay
        poll_interval = min(1.0, max(0.05, self._reconnect_initial_delay))

        while not self._stop_event.is_set():
            if self._client.is_connected:
                backoff = self._reconnect_initial_delay
                self._reconnect_wake.wait(timeout=poll_interval)
                self._reconnect_wake.clear()
                continue

            self._set_connected_state(False)
            try:
                if not self._connect_and_subscribe(timeout=self._connect_timeout):
                    break
                self._reconnect_count += 1
                backoff = self._reconnect_initial_delay
                self._set_connected_state(True)
                logger.info(
                    "MqttBrokerIngestSubscriber reconnected to %s:%d (reconnect #%d, subscribed to '#').",
                    self._host,
                    self._port,
                    self._reconnect_count,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "MqttBrokerIngestSubscriber reconnect to %s:%d failed (%s); retrying in %.2fs.",
                    self._host,
                    self._port,
                    exc,
                    backoff,
                )
                try:
                    with self._conn_lock:
                        self._client.disconnect(join_threads=False)
                except Exception:
                    logger.debug("Ignoring subscriber disconnect cleanup error", exc_info=True)
                if self._stop_event.wait(backoff):
                    break
                backoff = min(self._reconnect_max_delay, backoff * 2.0)

    def start(self, *, timeout: float = 3.0) -> bool:
        self._stop_event.clear()
        self._reconnect_wake.clear()
        self._connect_timeout = max(0.2, float(timeout))
        try:
            if not self._connect_and_subscribe(timeout=self._connect_timeout):
                return False
            self._set_connected_state(True)
            if self._auto_reconnect and (
                self._supervisor_thread is None or not self._supervisor_thread.is_alive()
            ):
                self._supervisor_thread = threading.Thread(
                    target=self._supervisor_loop,
                    name="ind-ops-mqtt-ingestor-supervisor",
                    daemon=True,
                )
                self._supervisor_thread.start()
            logger.info(
                "MqttBrokerIngestSubscriber connected to %s:%d (subscribed to '#').",
                self._host,
                self._port,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "MqttBrokerIngestSubscriber failed to connect to %s:%d: %s",
                self._host,
                self._port,
                exc,
            )
            self.stop()
            return False

    def stop(self) -> None:
        self._stop_event.set()
        self._reconnect_wake.set()
        sup = self._supervisor_thread
        self._supervisor_thread = None
        if sup is not None and sup.is_alive() and sup is not threading.current_thread():
            sup.join(timeout=2.0)
        with self._conn_lock:
            self._client.disconnect()
        self._set_connected_state(False)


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
    """Background live telemetry generator & unified protocol publisher (MQTT + HTTP)."""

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
        http_base_url: str | None = None,
        http_sender: Callable[[str, str, dict[str, Any]], bool] | None = None,
        asgi_app: Any | None = None,
        ingest_stats: IngestStats | None = None,
        manage_mqtt_subscriber: bool = True,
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
        self._http_base_url = http_base_url.rstrip("/") if http_base_url else None
        self._http_sender = http_sender
        self._asgi_app = asgi_app
        self._ingest_stats = ingest_stats
        self._manage_mqtt_subscriber = manage_mqtt_subscriber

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
        self._simple_pub: SimpleMqttClient | None = None
        self._simple_sub: MqttBrokerIngestSubscriber | None = None
        self._last_broker_probe_monotonic: float | None = None
        self._broker_ingested_lock = threading.Lock()
        self._http_tcp_available: bool | None = None
        self._last_http_probe_monotonic: float | None = None

    @property
    def is_running(self) -> bool:
        """Return True while the background sampling thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def mqtt_connected(self) -> bool:
        """Return True when publishing/subscribing through an MQTT broker."""
        return self._mqtt_connected

    @property
    def tick_count(self) -> int:
        """Total number of sampling ticks executed since startup."""
        return self._tick_count

    def clear_device_fault(self, device_id: str) -> None:
        """Clear any simulated fault scenario for ``device_id`` after maintenance completion."""
        with self._state_lock:
            self._fault_scenarios[device_id] = FaultScenario.NORMAL
            self._states.pop(device_id, None)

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
        if self._simple_pub is not None:
            self._simple_pub.disconnect()
            self._simple_pub = None
        if self._simple_sub is not None:
            self._simple_sub.stop()
            self._simple_sub = None
        self._set_mqtt_connected(False)

    def _try_connect_mqtt_broker(self, *, force: bool = False) -> bool:
        """Attempt to establish persistent MQTT client(s) when a broker is reachable."""
        if self._mqtt_connected:
            if self._pub_client is not None and (
                not self._manage_mqtt_subscriber or self._sub_client is not None
            ):
                return True
            if (
                self._simple_pub is not None
                and self._simple_pub.is_connected
                and (
                    not self._manage_mqtt_subscriber
                    or (self._simple_sub is not None and self._simple_sub.is_connected)
                )
            ):
                return True

        now_mono = time.monotonic()
        if (
            not force
            and self._last_broker_probe_monotonic is not None
            and (now_mono - self._last_broker_probe_monotonic) < _BROKER_REPROBE_INTERVAL_SECONDS
        ):
            return False
        self._last_broker_probe_monotonic = now_mono

        if not _probe_tcp_broker(self._mqtt_host, self._mqtt_port):
            self._set_mqtt_connected(False)
            return False

        # Prefer paho-mqtt when installed (also preserves existing unit test monkeypatches)
        paho_mod: Any = None
        try:
            import paho.mqtt.client as mqtt_client  # type: ignore[import-not-found]

            paho_mod = mqtt_client
        except ImportError:
            paho_mod = None

        if paho_mod is not None:
            self._disconnect_mqtt_clients()
            sub: Any = None
            pub: Any = None
            try:
                if self._manage_mqtt_subscriber:
                    sub = self._build_mqtt_client(paho_mod, f"{self._mqtt_client_id}-sub")
                    if self._mqtt_username:
                        sub.username_pw_set(self._mqtt_username, self._mqtt_password)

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
                                if self._ingest_stats is not None:
                                    self._ingest_stats.record_mqtt_ingest(1)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("MQTT subscriber failed to ingest %s: %s", msg.topic, exc)

                    sub.on_message = _on_message
                    sub.connect(self._mqtt_host, self._mqtt_port, keepalive=30)
                    sub.subscribe("#")
                    sub.loop_start()
                    self._sub_client = sub

                pub = self._build_mqtt_client(paho_mod, f"{self._mqtt_client_id}-pub")
                if self._mqtt_username:
                    pub.username_pw_set(self._mqtt_username, self._mqtt_password)
                pub.connect(self._mqtt_host, self._mqtt_port, keepalive=30)
                pub.loop_start()
                self._pub_client = pub

                self._set_mqtt_connected(True)
                logger.info(
                    "LiveTelemetryStream connected to MQTT broker %s:%d via paho-mqtt.",
                    self._mqtt_host,
                    self._mqtt_port,
                )
                return True
            except Exception as exc:  # noqa: BLE001
                logger.info(
                    "MQTT broker %s:%d unavailable via paho-mqtt (%s).",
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

        # Pure-Python MQTT 3.1.1 client path (zero third-party dependencies)
        self._disconnect_mqtt_clients()
        simple_sub: MqttBrokerIngestSubscriber | None = None
        simple_pub: SimpleMqttClient | None = None
        try:
            if self._manage_mqtt_subscriber:
                simple_sub = MqttBrokerIngestSubscriber(
                    self._session_factory,
                    host=self._mqtt_host,
                    port=self._mqtt_port,
                    topic_prefix=self._topic_prefix,
                    client_id=f"{self._mqtt_client_id}-sub",
                    username=self._mqtt_username,
                    password=self._mqtt_password,
                    max_records_per_device=self._max_records_per_device,
                    ingest_stats=self._ingest_stats,
                )
                if not simple_sub.start(timeout=2.5):
                    raise ConnectionError("Simple MQTT subscriber failed to connect.")
                self._simple_sub = simple_sub

            simple_pub = SimpleMqttClient(
                client_id=f"{self._mqtt_client_id}-pub",
                username=self._mqtt_username,
                password=self._mqtt_password,
            )
            simple_pub.connect(self._mqtt_host, self._mqtt_port, timeout=2.5)
            self._simple_pub = simple_pub
            self._set_mqtt_connected(True)
            logger.info(
                "LiveTelemetryStream connected to MQTT broker %s:%d via pure-Python MQTT 3.1.1.",
                self._mqtt_host,
                self._mqtt_port,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.info(
                "MQTT broker %s:%d unavailable (%s); falling back when needed.",
                self._mqtt_host,
                self._mqtt_port,
                exc,
            )
            if simple_sub is not None:
                simple_sub.stop()
            if simple_pub is not None:
                simple_pub.disconnect()
            self._disconnect_mqtt_clients()
            return False

    def _publish_mqtt_message(self, topic: str, payload_json: str) -> None:
        if self._pub_client is not None:
            info: Any = self._pub_client.publish(topic, payload_json, qos=1)
            info.wait_for_publish(timeout=1.5)
            return
        if self._simple_pub is not None and self._simple_pub.is_connected:
            self._simple_pub.publish(topic, payload_json, qos=1, timeout=1.5)
            return
        raise ConnectionError("No active MQTT publisher client.")

    def _is_http_base_reachable(self) -> bool:
        if not self._http_base_url:
            return False
        now_mono = time.monotonic()
        if (
            self._http_tcp_available is not None
            and self._last_http_probe_monotonic is not None
            and (now_mono - self._last_http_probe_monotonic) < _HTTP_PROBE_RECHECK_SECONDS
        ):
            return self._http_tcp_available
        self._last_http_probe_monotonic = now_mono
        parsed = urllib.parse.urlparse(self._http_base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._http_tcp_available = _probe_tcp_broker(host, port, timeout=0.2)
        return self._http_tcp_available

    def _send_http_telemetry(
        self,
        device_id: str,
        ingest_token: str,
        body: dict[str, Any],
    ) -> bool:
        """Push telemetry via real HTTP POST ``/api/ingest/http/{device_id}``."""
        if self._http_sender is not None:
            return bool(self._http_sender(device_id, ingest_token, body))

        if self._http_base_url and self._is_http_base_reachable():
            url = f"{self._http_base_url}/api/ingest/http/{urllib.parse.quote(device_id, safe='')}"
            encoded = json.dumps(body).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=encoded,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Device-Token": ingest_token,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    return 200 <= int(resp.status) < 300
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                logger.warning("HTTP telemetry push failed for %s (%s).", device_id, exc)
                self._http_tcp_available = False

        if self._asgi_app is not None:
            try:
                import httpx

                async def _post_asgi() -> int:
                    transport = httpx.ASGITransport(app=self._asgi_app)
                    async with httpx.AsyncClient(
                        transport=transport,
                        base_url="http://127.0.0.1",
                    ) as client:
                        resp = await client.post(
                            f"/api/ingest/http/{device_id}",
                            json=body,
                            headers={"X-Device-Token": ingest_token},
                        )
                        return resp.status_code

                status_code = asyncio.run(_post_asgi())
                return 200 <= status_code < 300
            except Exception as exc:  # noqa: BLE001
                logger.warning("In-process ASGI HTTP push failed for %s: %s", device_id, exc)
                return False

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
            temp_t = profile.temp_threshold * (1.11 + 0.045 * wave + 0.025 * slow_wave)
            vib_t = profile.vibration_threshold * (0.96 + 0.11 * wave + 0.05 * slow_wave)
            curr_t = profile.current_threshold * (0.91 + 0.05 * wave)
            rpm_t = profile.nominal_rpm * (0.985 + 0.012 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.BEARING_VIBRATION:
            temp_t = profile.temp_threshold * (0.93 + 0.04 * slow_wave + 0.02 * wave)
            vib_t = profile.vibration_threshold * (1.22 + 0.16 * wave + 0.07 * slow_wave)
            curr_t = profile.current_threshold * (0.82 + 0.05 * wave)
            rpm_t = profile.nominal_rpm * (0.99 + 0.01 * wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.OVERCURRENT:
            temp_t = profile.temp_threshold * (0.95 + 0.04 * slow_wave + 0.015 * wave)
            vib_t = profile.vibration_threshold * (0.72 + 0.09 * wave)
            curr_t = profile.current_threshold * (1.14 + 0.08 * wave + 0.04 * slow_wave)
            rpm_t = profile.nominal_rpm * (0.87 + 0.025 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if scenario == FaultScenario.RPM_DROP:
            temp_t = profile.temp_threshold * (0.84 + 0.04 * slow_wave)
            vib_t = profile.vibration_threshold * (0.93 + 0.09 * wave)
            curr_t = profile.current_threshold * (1.02 + 0.06 * wave + 0.03 * slow_wave)
            rpm_t = profile.nominal_rpm * (0.36 + 0.09 * wave + 0.04 * slow_wave)
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.RUNNING

        if status == DeviceStatus.IDLE:
            temp_t = min(profile.temp_threshold * 0.72, profile.nominal_temp + wave * 1.1)
            vib_t = min(
                profile.vibration_threshold * 0.45,
                profile.nominal_vibration + abs(wave) * 0.15,
            )
            curr_t = min(profile.current_threshold * 0.50, profile.nominal_current + wave * 0.5)
            rpm_t = 0.0
            return temp_t, vib_t, curr_t, rpm_t, DeviceStatus.IDLE

        temp_t = min(
            profile.temp_threshold * 0.84,
            profile.nominal_temp + wave * 1.8 + slow_wave * 0.9,
        )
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
    ) -> tuple[str, str, str, TelemetryPayload] | None:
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

        alpha = 0.34
        is_normal = (
            self._fault_scenarios.get(device.device_id, FaultScenario.NORMAL) == FaultScenario.NORMAL
            and eval_status != DeviceStatus.MAINTENANCE
        )
        next_temp = (
            state.temperature + alpha * (temp_t - state.temperature) + self._rng.gauss(0.0, 0.35)
        )
        next_vib = (
            state.vibration + alpha * (vib_t - state.vibration) + self._rng.gauss(0.0, 0.08)
        )
        next_curr = (
            state.current + alpha * (curr_t - state.current) + self._rng.gauss(0.0, 0.28)
        )
        if rpm_t <= 0.0 and eval_status in (DeviceStatus.IDLE, DeviceStatus.MAINTENANCE):
            next_rpm = max(0.0, state.rpm * 0.45)
            if next_rpm < 5.0:
                next_rpm = 0.0
        else:
            next_rpm = state.rpm + alpha * (rpm_t - state.rpm) + self._rng.gauss(0.0, 8.0)

        if is_normal:
            next_temp = min(next_temp, device.temp_threshold * 0.88)
            next_vib = min(next_vib, device.vibration_threshold * 0.80)
            next_curr = min(next_curr, device.current_threshold * 0.85)
            if eval_status == DeviceStatus.RUNNING:
                min_safe = (
                    max(float(device.rpm_min_threshold) * 1.15, profile.nominal_rpm * 0.78)
                    if device.rpm_min_threshold is not None
                    else profile.nominal_rpm * 0.78
                )
                next_rpm = max(next_rpm, min_safe)
                if device.rpm_max_threshold is not None:
                    next_rpm = min(next_rpm, float(device.rpm_max_threshold) * 0.92)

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
            rpm_min_threshold=device.rpm_min_threshold,
            rpm_max_threshold=device.rpm_max_threshold,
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
        topic = (
            device.mqtt_topic.strip()
            if isinstance(device.mqtt_topic, str) and device.mqtt_topic.strip()
            else build_mqtt_topic(
                device.line_id,
                device.device_id,
                MqttChannel.TELEMETRY,
                prefix=self._topic_prefix,
            )
        )
        protocol = (device.protocol or "mqtt").strip().lower()
        return protocol, device.ingest_token or "", topic, payload

    def run_tick(self, *, now: datetime | None = None) -> LiveTickReport:
        """Generate and dispatch one full cycle of live telemetry for simulator-enabled devices."""
        with self._state_lock:
            ts = now or utc_now()
            if self._last_tick_ts is not None and ts <= self._last_tick_ts:
                ts = self._last_tick_ts + timedelta(milliseconds=100)
            self._last_tick_ts = ts
            self._tick_count += 1
            tick_index = self._tick_count

            emitted_items: list[tuple[str, str, str, TelemetryPayload]] = []
            with self._session_factory() as session:
                devices = list(
                    session.scalars(
                        select(Device)
                        .where(
                            Device.simulator_enabled.is_(True),
                            Device.protocol.in_(("mqtt", "http")),
                            Device.mqtt_broker_mode != "custom",
                        )
                        .order_by(Device.device_id)
                    ).all()
                )
                for device in devices:
                    emitted = self._evolve_device_payload(session, device, ts)
                    if emitted is not None:
                        emitted_items.append(emitted)

            if not emitted_items:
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

            http_items = [item for item in emitted_items if item[0] == "http"]
            mqtt_items = [item for item in emitted_items if item[0] != "http"]

            http_transport_configured = (
                self._http_sender is not None
                or self._http_base_url is not None
                or self._asgi_app is not None
            )

            http_pushed = 0
            mqtt_published = 0
            fallback_items: list[tuple[str, TelemetryPayload]] = []

            # 1. Dispatch HTTP-protocol simulated devices via real HTTP POST /api/ingest/http/{id}
            if http_items:
                if http_transport_configured:
                    for _proto, token, topic, payload in http_items:
                        body = {
                            "temperature": payload.temperature,
                            "vibration": payload.vibration,
                            "current": payload.current,
                            "rpm": payload.rpm,
                            "timestamp": payload.ts.isoformat(),
                        }
                        if self._send_http_telemetry(payload.device_id, token, body):
                            http_pushed += 1
                        else:
                            fallback_items.append((topic, payload))
                else:
                    for _proto, _token, topic, payload in http_items:
                        fallback_items.append((topic, payload))

            # 2. Dispatch MQTT-protocol simulated devices via real MQTT 3.1.1 PUBLISH
            if mqtt_items:
                if self._try_connect_mqtt_broker():
                    try:
                        for _proto, _token, topic, payload in mqtt_items:
                            self._publish_mqtt_message(topic, payload.model_dump_json())
                            mqtt_published += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "MQTT publish failed on tick #%d (%s); disconnecting client.",
                            tick_index,
                            exc,
                        )
                        self._disconnect_mqtt_clients()
                        # Queue remaining unpublished MQTT items for graceful fallback
                        for _proto, _token, topic, payload in mqtt_items[mqtt_published:]:
                            fallback_items.append((topic, payload))
                else:
                    for _proto, _token, topic, payload in mqtt_items:
                        fallback_items.append((topic, payload))

            # 3. Fallback local direct ingestion ONLY when transport/broker unavailable
            direct_inserted = 0
            alerts_created = 0
            alerts_updated = 0
            pruned = 0

            if fallback_items:
                with self._session_factory() as session:
                    device_ids: list[str] = []
                    for topic, payload in fallback_items:
                        res = self._ingestor.ingest_message(
                            session,
                            topic,
                            payload,
                            allow_cross_protocol=True,
                        )
                        device_ids.append(payload.device_id)
                        if res.telemetry_record_id is not None:
                            direct_inserted += 1
                        alerts_created += len(res.alerts_created)
                        alerts_updated += len(res.alerts_updated)

                    pruned = prune_telemetry_history(
                        session,
                        device_ids,
                        max_records_per_device=self._max_records_per_device,
                    )
                    session.commit()

            if http_pushed > 0 and mqtt_published > 0:
                mode = "unified_protocol"
            elif http_pushed > 0:
                mode = "http_push" if not fallback_items else "unified_protocol"
            elif mqtt_published > 0 and not fallback_items:
                mode = "mqtt_broker"
            else:
                mode = "local_direct"

            return LiveTickReport(
                tick_index=tick_index,
                timestamp=ts,
                mode=mode,
                devices_processed=len(emitted_items),
                telemetry_inserted=http_pushed + mqtt_published + direct_inserted,
                alerts_created=alerts_created,
                alerts_updated=alerts_updated,
                records_pruned=pruned,
                mqtt_published=mqtt_published,
                http_pushed=http_pushed,
            )

    def _run_loop(self) -> None:
        logger.info(
            "LiveTelemetryStream started (interval=%.2fs, max_records_per_device=%d).",
            self._interval_seconds,
            self._max_records_per_device,
        )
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
    "IngestStats",
    "LiveTelemetryStream",
    "LiveTickReport",
    "MqttBrokerIngestSubscriber",
    "prune_telemetry_history",
]
