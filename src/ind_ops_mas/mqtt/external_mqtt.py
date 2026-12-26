"""Per-device custom external MQTT broker subscription manager.

Connects to device-specific external MQTT 3.1.1 brokers (supporting custom host/port,
TLS, and username/password), subscribes to each device's telemetry topic and derived
``/status`` topic, feeds incoming frames into the unified SQLite ingestion & alert
pipeline, and guarantees clean concurrent ``disconnect() -> loop_stop()`` lifecycle
teardown with zero thread/socket leaks.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.contracts.mqtt import MqttChannel
from ind_ops_mas.db.models import Device
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.mqtt.broker import SimpleMqttClient
from ind_ops_mas.mqtt.ingestor import MqttTelemetryIngestor
from ind_ops_mas.mqtt.live_stream import (
    DEFAULT_MAX_RECORDS_PER_DEVICE,
    IngestStats,
    prune_telemetry_history,
)
from ind_ops_mas.security import (
    SsrfValidationError,
    decrypt_secret,
    redact_secret,
    resolve_master_key,
    validate_safe_network_target,
)

logger = logging.getLogger(__name__)

ExternalMqttState = Literal["idle", "connecting", "connected", "error"]

DEFAULT_EXTERNAL_MQTT_CONNECT_TIMEOUT: Final[float] = 5.0
DEFAULT_EXTERNAL_MQTT_SHUTDOWN_TIMEOUT: Final[float] = 3.0
_INITIAL_BACKOFF_SECONDS: Final[float] = 3.0
_MAX_BACKOFF_SECONDS: Final[float] = 30.0
_SUPERVISOR_TICK_SECONDS: Final[float] = 1.0


def derive_external_mqtt_topics(mqtt_topic: str) -> tuple[str, str]:
    """Return ``(telemetry_topic, status_topic)`` for a custom external MQTT device."""
    cleaned = mqtt_topic.strip()
    if cleaned.endswith("/telemetry"):
        status_topic = f"{cleaned[: -len('/telemetry')]}/status"
    else:
        status_topic = f"{cleaned.rstrip('/')}/status"
    return cleaned, status_topic


@dataclass(frozen=True)
class ExternalMqttDeviceStatus:
    """Thread-safe sanitized connection status snapshot for a custom external MQTT device."""

    device_id: str
    status: ExternalMqttState
    broker_host: str = ""
    broker_port: int = 1883
    use_tls: bool = False
    last_error: str | None = None
    last_connected_at: datetime | None = None
    last_message_at: datetime | None = None
    messages_received: int = 0


@dataclass(frozen=True)
class _DesiredBrokerSpec:
    device_id: str
    host: str
    port: int
    use_tls: bool
    username: str
    password_stored: str
    telemetry_topic: str
    status_topic: str

    @property
    def signature(self) -> tuple[Any, ...]:
        return (
            self.host,
            self.port,
            self.use_tls,
            self.username,
            self.password_stored,
            self.telemetry_topic,
            self.status_topic,
        )


@dataclass
class _ManagedClientEntry:
    spec: _DesiredBrokerSpec
    client: Any | None = None
    status: ExternalMqttState = "idle"
    last_error: str | None = None
    last_connected_at: datetime | None = None
    last_message_at: datetime | None = None
    messages_received: int = 0
    backoff_seconds: float = _INITIAL_BACKOFF_SECONDS
    next_retry_mono: float = 0.0
    connecting: bool = False
    generation: int = 0


def _teardown_mqtt_client(client: Any, *, timeout: float = 1.5) -> None:
    """Safely tear down an MQTT client in strict ``disconnect() -> loop_stop()`` order."""
    if client is None:
        return
    try:
        try:
            client.disconnect(join_threads=False)
        except TypeError:
            client.disconnect()
    except Exception:
        logger.debug("Ignoring external MQTT disconnect error during teardown", exc_info=True)

    loop_stop = getattr(client, "loop_stop", None)
    if callable(loop_stop):
        try:
            try:
                loop_stop(timeout=timeout)
            except TypeError:
                loop_stop()
        except Exception:
            logger.debug("Ignoring external MQTT loop_stop error during teardown", exc_info=True)


class ExternalMqttManager:
    """Manages per-device external MQTT broker subscriptions and reconnect lifecycles."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        settings: Settings,
        ingest_stats: IngestStats | None = None,
        max_records_per_device: int = DEFAULT_MAX_RECORDS_PER_DEVICE,
        connect_timeout: float = DEFAULT_EXTERNAL_MQTT_CONNECT_TIMEOUT,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._ingest_stats = ingest_stats
        self._max_records_per_device = max(1, int(max_records_per_device))
        self._connect_timeout = max(0.5, float(connect_timeout))
        self._client_factory = client_factory
        self._ingestor = MqttTelemetryIngestor(
            session_factory,
            topic_prefix=settings.mqtt_topic_prefix,
        )

        self._lock = threading.RLock()
        self._ingest_lock = threading.Lock()
        self._entries: dict[str, _ManagedClientEntry] = {}
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._supervisor_thread: threading.Thread | None = None
        self._connect_executor: ThreadPoolExecutor | None = None

    @property
    def is_running(self) -> bool:
        return self._supervisor_thread is not None and self._supervisor_thread.is_alive()

    def _master_key(self) -> bytes:
        return resolve_master_key(
            secret_key=self._settings.secret_key,
            key_file=self._settings.local_key_path,
        )

    def _decrypt_password(self, stored: str | None) -> str:
        if not stored:
            return ""
        if stored.startswith("enc:v1:"):
            return decrypt_secret(stored, master_key=self._master_key())
        return stored

    def _build_spec_from_device(self, dev: Device) -> _DesiredBrokerSpec | None:
        proto = (dev.protocol or "mqtt").strip().lower()
        mode = (dev.mqtt_broker_mode or "platform").strip().lower()
        host = (dev.mqtt_broker_host or "").strip()
        if proto != "mqtt" or mode != "custom" or not host:
            return None

        use_tls = bool(dev.mqtt_use_tls)
        port = int(dev.mqtt_broker_port) if dev.mqtt_broker_port is not None else (
            8883 if use_tls else 1883
        )
        raw_topic = (
            (dev.mqtt_topic or "").strip()
            or f"{self._settings.mqtt_topic_prefix}/{dev.line_id}/{dev.device_id}/telemetry"
        )
        telemetry_topic, status_topic = derive_external_mqtt_topics(raw_topic)
        return _DesiredBrokerSpec(
            device_id=dev.device_id,
            host=host,
            port=port,
            use_tls=use_tls,
            username=(dev.mqtt_username or "").strip(),
            password_stored=dev.mqtt_password or "",
            telemetry_topic=telemetry_topic,
            status_topic=status_topic,
        )

    def _load_all_desired_specs(self) -> dict[str, _DesiredBrokerSpec]:
        specs: dict[str, _DesiredBrokerSpec] = {}
        with self._session_factory() as session:
            devices = list(
                session.scalars(
                    select(Device).where(
                        Device.protocol == "mqtt",
                        Device.mqtt_broker_mode == "custom",
                    )
                ).all()
            )
            for dev in devices:
                spec = self._build_spec_from_device(dev)
                if spec is not None:
                    specs[dev.device_id] = spec
        return specs

    def _load_single_desired_spec(self, device_id: str) -> _DesiredBrokerSpec | None:
        with self._session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == device_id))
            if dev is None:
                return None
            return self._build_spec_from_device(dev)

    def start(self) -> None:
        """Start background supervisor and connect all configured custom external MQTT devices."""
        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._connect_executor = ThreadPoolExecutor(
                max_workers=8,
                thread_name_prefix="ext-mqtt-conn",
            )
            self._supervisor_thread = threading.Thread(
                target=self._supervisor_loop,
                name="ind-ops-external-mqtt-manager",
                daemon=True,
            )
            self._supervisor_thread.start()
        self.sync_all()

    def stop(self, timeout: float = DEFAULT_EXTERNAL_MQTT_SHUTDOWN_TIMEOUT) -> None:
        """Concurrently disconnect and stop all external MQTT clients with bounded timeout."""
        self._stop_event.set()
        self._wake_event.set()

        clients_to_stop: list[Any] = []
        with self._lock:
            for entry in self._entries.values():
                entry.generation += 1
                if entry.client is not None:
                    clients_to_stop.append(entry.client)
                    entry.client = None
                entry.connecting = False
            self._entries.clear()
            sup = self._supervisor_thread
            self._supervisor_thread = None
            executor = self._connect_executor
            self._connect_executor = None

        if clients_to_stop:
            per_client_timeout = max(0.3, min(1.5, float(timeout) * 0.7))
            teardown_pool = ThreadPoolExecutor(
                max_workers=min(16, len(clients_to_stop)),
                thread_name_prefix="ext-mqtt-stop",
            )
            try:
                futures = [
                    teardown_pool.submit(_teardown_mqtt_client, client, timeout=per_client_timeout)
                    for client in clients_to_stop
                ]
                wait(futures, timeout=max(0.5, float(timeout)))
            finally:
                teardown_pool.shutdown(wait=False, cancel_futures=True)

        if sup is not None and sup.is_alive() and sup is not threading.current_thread():
            sup.join(timeout=max(0.5, float(timeout)))

        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def sync_all(self) -> None:
        """Reconcile all custom external MQTT device subscriptions against SQLite."""
        desired = self._load_all_desired_specs()
        stale_clients: list[Any] = []
        with self._lock:
            for dev_id in list(self._entries.keys()):
                if dev_id not in desired:
                    entry = self._entries.pop(dev_id)
                    entry.generation += 1
                    if entry.client is not None:
                        stale_clients.append(entry.client)
                        entry.client = None

            for dev_id, spec in desired.items():
                existing = self._entries.get(dev_id)
                if existing is None:
                    self._entries[dev_id] = _ManagedClientEntry(spec=spec, next_retry_mono=0.0)
                elif existing.spec.signature != spec.signature:
                    existing.generation += 1
                    if existing.client is not None:
                        stale_clients.append(existing.client)
                        existing.client = None
                    existing.spec = spec
                    existing.status = "idle"
                    existing.last_error = None
                    existing.backoff_seconds = _INITIAL_BACKOFF_SECONDS
                    existing.next_retry_mono = 0.0
                    existing.connecting = False

        for client in stale_clients:
            _teardown_mqtt_client(client, timeout=1.0)
        self._wake_event.set()

    def sync_device(self, device_id: str) -> None:
        """Reconcile a single device after create/update (non-blocking connect)."""
        spec = self._load_single_desired_spec(device_id)
        if spec is None:
            self.remove_device(device_id)
            return

        stale_client: Any = None
        with self._lock:
            existing = self._entries.get(device_id)
            if existing is not None and existing.spec.signature == spec.signature:
                if existing.status == "error" and not existing.connecting:
                    existing.next_retry_mono = 0.0
                    existing.backoff_seconds = _INITIAL_BACKOFF_SECONDS
                    self._wake_event.set()
                return
            if existing is not None:
                existing.generation += 1
                stale_client = existing.client
                existing.client = None
                existing.spec = spec
                existing.status = "connecting" if self.is_running else "idle"
                existing.last_error = None
                existing.backoff_seconds = _INITIAL_BACKOFF_SECONDS
                existing.next_retry_mono = 0.0
                existing.connecting = False
            else:
                self._entries[device_id] = _ManagedClientEntry(
                    spec=spec,
                    status="connecting" if self.is_running else "idle",
                    next_retry_mono=0.0,
                )

        if stale_client is not None:
            _teardown_mqtt_client(stale_client, timeout=1.0)
        self._wake_event.set()

    def remove_device(self, device_id: str) -> None:
        """Disconnect and remove any managed external MQTT client for ``device_id``."""
        stale_client: Any = None
        with self._lock:
            entry = self._entries.pop(device_id, None)
            if entry is not None:
                entry.generation += 1
                stale_client = entry.client
                entry.client = None
                entry.connecting = False
        if stale_client is not None:
            _teardown_mqtt_client(stale_client, timeout=1.0)

    def get_device_status(self, device_id: str) -> ExternalMqttDeviceStatus | None:
        with self._lock:
            entry = self._entries.get(device_id)
            if entry is None:
                return None
            return ExternalMqttDeviceStatus(
                device_id=device_id,
                status=entry.status,
                broker_host=entry.spec.host,
                broker_port=entry.spec.port,
                use_tls=entry.spec.use_tls,
                last_error=entry.last_error,
                last_connected_at=entry.last_connected_at,
                last_message_at=entry.last_message_at,
                messages_received=entry.messages_received,
            )

    def get_all_statuses(self) -> dict[str, ExternalMqttDeviceStatus]:
        with self._lock:
            return {
                dev_id: ExternalMqttDeviceStatus(
                    device_id=dev_id,
                    status=entry.status,
                    broker_host=entry.spec.host,
                    broker_port=entry.spec.port,
                    use_tls=entry.spec.use_tls,
                    last_error=entry.last_error,
                    last_connected_at=entry.last_connected_at,
                    last_message_at=entry.last_message_at,
                    messages_received=entry.messages_received,
                )
                for dev_id, entry in self._entries.items()
            }

    def connected_count(self) -> int:
        with self._lock:
            return sum(1 for entry in self._entries.values() if entry.status == "connected")

    def _supervisor_loop(self) -> None:
        while not self._stop_event.is_set():
            self._dispatch_due_connections()
            self._wake_event.wait(timeout=_SUPERVISOR_TICK_SECONDS)
            self._wake_event.clear()

    def _dispatch_due_connections(self) -> None:
        now_mono = time.monotonic()
        to_connect: list[tuple[str, _DesiredBrokerSpec, int]] = []
        with self._lock:
            executor = self._connect_executor
            if executor is None or self._stop_event.is_set():
                return
            for dev_id, entry in self._entries.items():
                if entry.connecting:
                    continue
                if entry.status == "connected" and entry.client is not None:
                    if getattr(entry.client, "is_connected", True):
                        continue
                    entry.status = "error"
                    entry.last_error = entry.last_error or "外部 MQTT 连接已断开，等待自动重连。"
                    entry.next_retry_mono = now_mono + entry.backoff_seconds
                if now_mono >= entry.next_retry_mono:
                    entry.connecting = True
                    entry.status = "connecting"
                    to_connect.append((dev_id, entry.spec, entry.generation))

            for dev_id, spec, generation in to_connect:
                try:
                    executor.submit(self._connect_entry, dev_id, spec, generation)
                except RuntimeError:
                    entry = self._entries.get(dev_id)
                    if entry is not None:
                        entry.connecting = False

    def _handle_incoming_message(
        self,
        device_id: str,
        spec: _DesiredBrokerSpec,
        topic: str,
        payload: bytes,
    ) -> None:
        channel = MqttChannel.STATUS if topic == spec.status_topic else MqttChannel.TELEMETRY
        try:
            with self._ingest_lock, self._session_factory() as session:
                begin_sqlite_immediate_if_needed(session)
                device = session.scalar(select(Device).where(Device.device_id == device_id))
                if device is None:
                    return
                self._ingestor.ingest_for_device(
                    session,
                    device,
                    channel=channel,
                    payload=payload,
                )
                if channel == MqttChannel.TELEMETRY:
                    prune_telemetry_history(
                        session,
                        [device_id],
                        max_records_per_device=self._max_records_per_device,
                    )
                session.commit()
            with self._lock:
                entry = self._entries.get(device_id)
                if entry is not None:
                    entry.last_message_at = utc_now()
                    entry.messages_received += 1
            if self._ingest_stats is not None:
                self._ingest_stats.record_mqtt_ingest(1)
        except Exception as exc:  # noqa: BLE001
            safe_err = redact_secret(str(exc), spec.username)
            logger.warning(
                "External MQTT message ingest rejected for device %s on topic %s: %s",
                device_id,
                topic,
                safe_err,
            )

    def _connect_entry(self, device_id: str, spec: _DesiredBrokerSpec, generation: int) -> None:
        raw_password = ""
        client: Any = None
        try:
            if self._stop_event.is_set():
                return

            resolved_ips = validate_safe_network_target(
                spec.host,
                spec.port,
                allow_private_and_loopback=self._settings.allow_private_pull_targets,
                resolve_dns=True,
                require_dns_resolution=True,
            )
            connect_ip = resolved_ips[0] if resolved_ips else spec.host
            raw_password = self._decrypt_password(spec.password_stored)

            def _on_disconnect(reason: str | None) -> None:
                safe_reason = redact_secret(
                    reason or "外部 Broker 连接中断",
                    raw_password,
                    spec.username,
                )
                with self._lock:
                    cur = self._entries.get(device_id)
                    if cur is not None and cur.generation == generation:
                        cur.status = "error"
                        cur.last_error = f"连接中断：{safe_reason[:240]}"
                        cur.next_retry_mono = time.monotonic() + cur.backoff_seconds
                        cur.backoff_seconds = min(
                            _MAX_BACKOFF_SECONDS,
                            cur.backoff_seconds * 2.0,
                        )

            client_id = f"ind-ops-ext-{device_id[:20]}-{uuid4().hex[:6]}"
            if self._client_factory is not None:
                client = self._client_factory(
                    client_id=client_id,
                    username=spec.username,
                    password=raw_password,
                    on_message=lambda t, p: self._handle_incoming_message(device_id, spec, t, p),
                    on_disconnect=_on_disconnect,
                )
            else:
                client = SimpleMqttClient(
                    client_id=client_id,
                    username=spec.username,
                    password=raw_password,
                    keepalive=30,
                    on_message=lambda t, p: self._handle_incoming_message(device_id, spec, t, p),
                    on_disconnect=_on_disconnect,
                )

            client.connect(
                spec.host,
                spec.port,
                timeout=self._connect_timeout,
                use_tls=spec.use_tls,
                connect_ip=connect_ip,
            )
            client.subscribe(spec.telemetry_topic, qos=1, timeout=self._connect_timeout)
            if spec.status_topic and spec.status_topic != spec.telemetry_topic:
                client.subscribe(spec.status_topic, qos=1, timeout=self._connect_timeout)

            stale_client: Any = None
            keep_client = False
            with self._lock:
                cur = self._entries.get(device_id)
                if (
                    not self._stop_event.is_set()
                    and cur is not None
                    and cur.generation == generation
                ):
                    stale_client = cur.client
                    cur.client = client
                    cur.status = "connected"
                    cur.last_error = None
                    cur.last_connected_at = utc_now()
                    cur.backoff_seconds = _INITIAL_BACKOFF_SECONDS
                    cur.connecting = False
                    keep_client = True

            if stale_client is not None and stale_client is not client:
                _teardown_mqtt_client(stale_client, timeout=1.0)
            if not keep_client:
                _teardown_mqtt_client(client, timeout=1.0)
            else:
                logger.info(
                    "External MQTT client connected for device %s -> %s:%d (tls=%s, topics=%s, %s).",
                    device_id,
                    spec.host,
                    spec.port,
                    spec.use_tls,
                    spec.telemetry_topic,
                    spec.status_topic,
                )
        except (SsrfValidationError, Exception) as exc:  # noqa: BLE001
            if client is not None:
                _teardown_mqtt_client(client, timeout=1.0)
            safe_msg = redact_secret(str(exc) or type(exc).__name__, raw_password, spec.username)
            logger.warning(
                "External MQTT connection failed for device %s (%s:%d): %s",
                device_id,
                spec.host,
                spec.port,
                safe_msg,
            )
            with self._lock:
                cur = self._entries.get(device_id)
                if cur is not None and cur.generation == generation:
                    cur.status = "error"
                    cur.last_error = safe_msg[:300]
                    cur.connecting = False
                    cur.next_retry_mono = time.monotonic() + cur.backoff_seconds
                    cur.backoff_seconds = min(_MAX_BACKOFF_SECONDS, cur.backoff_seconds * 2.0)


__all__ = [
    "DEFAULT_EXTERNAL_MQTT_CONNECT_TIMEOUT",
    "DEFAULT_EXTERNAL_MQTT_SHUTDOWN_TIMEOUT",
    "ExternalMqttDeviceStatus",
    "ExternalMqttManager",
    "ExternalMqttState",
    "derive_external_mqtt_topics",
]
