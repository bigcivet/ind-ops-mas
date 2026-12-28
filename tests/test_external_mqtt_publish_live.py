"""End-to-end regression tests for external MQTT 3.1.1 PUBLISH ingestion and subscriber recovery.

Covers:
1. Real TCP MQTT 3.1.1 CONNECT (including empty username + non-empty password) + QoS 0/1 PUBLISH
   against the embedded broker for devices with underscores/hyphens (e.g. ``line_01`` /
   ``cnc_01-copy-87d6``), verifying SQLite ingestion, ``last_seen_at`` update, ``offline -> running``
   recovery, ``comm_loss`` alert resolution, ``extra`` metric discovery, and anomaly alerting.
2. Automatic ``MqttBrokerIngestSubscriber`` disconnect detection and reconnect/re-subscribe after
   broker-side eviction / OS sleep-wake keepalive timeouts (so ``/api/health`` and
   ``/api/ingest/status`` never report stale ``True`` and external publishes never drop silently).
3. Broker restart recovery and custom 4-segment ``Device.mqtt_topic`` alias resolution.
"""

from __future__ import annotations

import json
import socket
import struct
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AlertStatus,
    DeviceStatus,
    HealthResponse,
    IngestStatusResponse,
    utc_now,
)
from ind_ops_mas.db import (
    Alert,
    Device,
    DeviceMetric,
    ProductionLine,
    TelemetryRecord,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mqtt import (
    MqttBrokerIngestSubscriber,
    SimpleMqttClient,
    ThreadedMqttBroker,
)
from ind_ops_mas.mqtt.broker import (
    MqttProtocolError,
    _recv_packet_sync,
    build_packet,
    build_publish_packet,
    encode_utf8_string,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_raw_connect_with_empty_user_and_password(
    client_id: str,
    password: str,
    *,
    keepalive: int = 30,
) -> bytes:
    """Build a raw MQTT 3.1.1 CONNECT packet with username='' and non-empty password."""
    flags = 0x02 | 0x80 | 0x40  # clean_session + username_flag + password_flag
    var_header = encode_utf8_string("MQTT") + struct.pack("!BBH", 4, flags, keepalive)
    payload = (
        encode_utf8_string(client_id)
        + encode_utf8_string("")
        + encode_utf8_string(password)
    )
    return build_packet(0x10, var_header + payload)


def _seed_offline_mqtt_device(
    session_factory: Any,
    *,
    line_id: str = "line_01",
    device_id: str = "cnc_01-copy-87d6",
    mqtt_topic: str | None = None,
) -> None:
    resolved_topic = mqtt_topic or f"factory/{line_id}/{device_id}/telemetry"
    now = utc_now()
    with session_factory() as session:
        if session.get(ProductionLine, line_id) is None:
            session.add(ProductionLine(line_id=line_id, name=f"产线 {line_id}"))
        session.add(
            Device(
                device_id=device_id,
                name="MQTT_CNC",
                line_id=line_id,
                device_type="vibration_sensor",
                status=DeviceStatus.OFFLINE.value,
                protocol="mqtt",
                mqtt_topic=resolved_topic,
                mqtt_broker_mode="platform",
                simulator_enabled=False,
                temp_threshold=75.0,
                vibration_threshold=6.5,
                current_threshold=45.0,
                last_seen_at=now - timedelta(minutes=5),
            )
        )
        session.add(
            Alert(
                alert_id=f"alert-comm-loss-{device_id}",
                device_id=device_id,
                line_id=line_id,
                severity="critical",
                category="comm_loss",
                message=f"设备 {device_id} 心跳超时，已切换为 offline。",
                status=AlertStatus.OPEN.value,
                created_at=now - timedelta(minutes=4),
            )
        )
        session.commit()


def test_external_mqtt_qos0_and_qos1_publish_recovers_offline_device_and_triggers_alert(
    tmp_path: Path,
) -> None:
    mqtt_port = _free_tcp_port()
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=True,
        live_telemetry_interval_seconds=1.0,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "external_mqtt_live.db"),
        settings=cfg,
        seed_demo_data=False,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        runtime = app.state.runtime
        _seed_offline_mqtt_device(runtime.session_factory)

        health = HealthResponse.model_validate(client.get("/api/health").json())
        assert health.mqtt_connected is True

        ingest_status = IngestStatusResponse.model_validate(
            client.get("/api/ingest/status").json()
        )
        assert ingest_status.broker_mode == "embedded"
        assert ingest_status.mqtt_connected is True
        assert ingest_status.mqtt_subscriber_active is True

        topic = "factory/line_01/cnc_01-copy-87d6/telemetry"
        ts_1 = utc_now().isoformat().replace("+00:00", "Z")
        normal_payload = json.dumps(
            {
                "device_id": "cnc_01-copy-87d6",
                "line_id": "line_01",
                "ts": ts_1,
                "temperature": 57.1,
                "vibration": 3.101,
                "current": 26.75,
                "rpm": 3217.2,
                "health_score": 100.0,
                "is_anomaly": False,
                "extra": {
                    "spindle_load": 56.7,
                    "coolant_temp": 25.1,
                    "coolant_flow": 18.1,
                    "torque": 43.6,
                },
            }
        )

        # Send raw MQTT 3.1.1 CONNECT (empty username + non-empty password) + QoS 1 & QoS 0 PUBLISH
        with socket.create_connection(("127.0.0.1", mqtt_port), timeout=3.0) as raw_sock:
            raw_sock.settimeout(3.0)
            raw_sock.sendall(
                _build_raw_connect_with_empty_user_and_password(
                    "sim-cnc_01-copy-87d6",
                    "sim-device-secret",
                )
            )
            connack_first, connack_body = _recv_packet_sync(raw_sock)
            assert (connack_first >> 4) == 2
            assert connack_body == b"\x00\x00"

            # QoS 1 PUBLISH must receive PUBACK(packet_id=1)
            raw_sock.sendall(build_publish_packet(topic, normal_payload, qos=1, packet_id=1))
            puback_first, puback_body = _recv_packet_sync(raw_sock)
            assert (puback_first >> 4) == 4
            assert struct.unpack("!H", puback_body)[0] == 1

            # Wait for asynchronous subscriber ingestion into SQLite
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                with runtime.session_factory() as session:
                    dev = session.get(Device, "cnc_01-copy-87d6")
                    rec_count = len(
                        session.scalars(
                            select(TelemetryRecord).where(
                                TelemetryRecord.device_id == "cnc_01-copy-87d6"
                            )
                        ).all()
                    )
                    if dev is not None and dev.status == DeviceStatus.RUNNING.value and rec_count >= 1:
                        break
                time.sleep(0.05)

            with runtime.session_factory() as session:
                dev = session.get(Device, "cnc_01-copy-87d6")
                assert dev is not None
                assert dev.status == DeviceStatus.RUNNING.value
                assert dev.last_seen_at is not None

                comm_loss = session.get(Alert, "alert-comm-loss-cnc_01-copy-87d6")
                assert comm_loss is not None
                assert comm_loss.status == AlertStatus.RESOLVED.value

                discovered_keys = {
                    m.metric_key
                    for m in session.scalars(
                        select(DeviceMetric).where(DeviceMetric.device_id == "cnc_01-copy-87d6")
                    ).all()
                }
                assert {"spindle_load", "coolant_temp", "coolant_flow", "torque"} <= discovered_keys

            # QoS 0 PUBLISH with over-temperature + high-vibration anomaly must trigger fault & alerts
            ts_2 = (utc_now() + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            anomaly_payload = json.dumps(
                {
                    "device_id": "cnc_01-copy-87d6",
                    "line_id": "line_01",
                    "ts": ts_2,
                    "temperature": 96.5,
                    "vibration": 11.4,
                    "current": 28.0,
                    "rpm": 3200.0,
                    "health_score": 100.0,
                    "is_anomaly": False,
                }
            )
            raw_sock.sendall(build_publish_packet(topic, anomaly_payload, qos=0))
            raw_sock.sendall(b"\xe0\x00")  # DISCONNECT

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            with runtime.session_factory() as session:
                dev = session.get(Device, "cnc_01-copy-87d6")
                if dev is not None and dev.status == DeviceStatus.FAULT.value:
                    break
            time.sleep(0.05)

        with runtime.session_factory() as session:
            dev = session.get(Device, "cnc_01-copy-87d6")
            assert dev is not None
            assert dev.status == DeviceStatus.FAULT.value
            recs = list(
                session.scalars(
                    select(TelemetryRecord)
                    .where(TelemetryRecord.device_id == "cnc_01-copy-87d6")
                    .order_by(TelemetryRecord.id.asc())
                ).all()
            )
            assert len(recs) == 2
            assert recs[-1].is_anomaly is True

            open_alerts = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == "cnc_01-copy-87d6",
                        Alert.status == AlertStatus.OPEN.value,
                    )
                ).all()
            )
            categories = {a.category for a in open_alerts}
            assert "over_temperature" in categories
            assert "high_vibration" in categories


def test_mqtt_ingest_subscriber_auto_reconnects_after_forced_broker_disconnect(
    tmp_path: Path,
) -> None:
    """Reproduces the root cause: broker drops subscriber socket (e.g. after OS sleep/timeout),
    and verifies the subscriber automatically reconnects, re-subscribes to '#', and continues
    ingesting external MQTT PUBLISH frames without server restart."""
    mqtt_port = _free_tcp_port()
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=True,
        live_telemetry_interval_seconds=1.0,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "subscriber_reconnect.db"),
        settings=cfg,
        seed_demo_data=False,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        runtime = app.state.runtime
        _seed_offline_mqtt_device(runtime.session_factory)
        sub = runtime.mqtt_subscriber
        broker = runtime.embedded_broker
        assert sub is not None and broker is not None
        assert sub.is_connected is True
        initial_reconnects = sub.reconnect_count

        # Forcibly drop all broker-side client sockets (simulates sleep/wake read_timeout eviction)
        def _drop_all_broker_clients() -> None:
            for writer in list(broker._broker._clients.keys()):
                writer.close()

        assert broker._loop is not None
        broker._loop.call_soon_threadsafe(_drop_all_broker_clients)

        # Subscriber must detect the drop and automatically reconnect + re-subscribe
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if sub.reconnect_count > initial_reconnects and sub.is_connected:
                break
            time.sleep(0.05)

        assert sub.reconnect_count > initial_reconnects
        assert sub.is_connected is True

        # Health & ingest status must report live True after auto-recovery
        health = HealthResponse.model_validate(client.get("/api/health").json())
        assert health.mqtt_connected is True
        ingest_status = IngestStatusResponse.model_validate(
            client.get("/api/ingest/status").json()
        )
        assert ingest_status.mqtt_connected is True
        assert ingest_status.mqtt_subscriber_active is True

        # External MQTT publish after subscriber reconnect must ingest and bring device online
        pub = SimpleMqttClient(client_id="sim-after-reconnect")
        try:
            pub.connect("127.0.0.1", mqtt_port, timeout=3.0)
            payload = json.dumps(
                {
                    "device_id": "cnc_01-copy-87d6",
                    "line_id": "line_01",
                    "ts": utc_now().isoformat().replace("+00:00", "Z"),
                    "temperature": 58.2,
                    "vibration": 3.25,
                    "current": 26.4,
                    "rpm": 3198.0,
                    "health_score": 100.0,
                    "is_anomaly": False,
                }
            )
            pub.publish("factory/line_01/cnc_01-copy-87d6/telemetry", payload, qos=1)
        finally:
            pub.disconnect()

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            with runtime.session_factory() as session:
                dev = session.get(Device, "cnc_01-copy-87d6")
                if dev is not None and dev.status == DeviceStatus.RUNNING.value:
                    break
            time.sleep(0.05)

        with runtime.session_factory() as session:
            dev = session.get(Device, "cnc_01-copy-87d6")
            assert dev is not None
            assert dev.status == DeviceStatus.RUNNING.value
            recs = list(
                session.scalars(
                    select(TelemetryRecord).where(
                        TelemetryRecord.device_id == "cnc_01-copy-87d6"
                    )
                ).all()
            )
            assert len(recs) == 1


def test_mqtt_subscriber_reports_disconnected_during_broker_restart_and_recovers(
    tmp_path: Path,
) -> None:
    engine = init_db(_sqlite_url(tmp_path / "broker_restart.db"))
    sf = get_session_factory(engine)
    port = _free_tcp_port()
    broker1 = ThreadedMqttBroker(host="127.0.0.1", port=port)
    broker2: ThreadedMqttBroker | None = None
    status_transitions: list[bool] = []
    sub: MqttBrokerIngestSubscriber | None = None

    try:
        _seed_offline_mqtt_device(sf)
        broker1.start()

        sub = MqttBrokerIngestSubscriber(
            sf,
            host="127.0.0.1",
            port=port,
            on_status_change=status_transitions.append,
            reconnect_initial_delay=0.15,
            reconnect_max_delay=0.5,
            connect_timeout=1.0,
        )
        assert sub.start(timeout=2.0) is True
        assert sub.is_connected is True
        assert status_transitions[-1] is True

        # Stop broker -> subscriber must notice and accurately report disconnected
        broker1.stop()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and sub.is_connected:
            time.sleep(0.05)
        assert sub.is_connected is False
        assert False in status_transitions

        # Restart broker on the same port -> subscriber must reconnect automatically
        broker2 = ThreadedMqttBroker(host="127.0.0.1", port=port)
        broker2.start()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not sub.is_connected:
            time.sleep(0.05)
        assert sub.is_connected is True
        assert sub.reconnect_count >= 1
        assert status_transitions[-1] is True

        # Publish through the restarted broker and verify ingestion succeeds
        pub = SimpleMqttClient(client_id="sim-after-restart")
        try:
            pub.connect("127.0.0.1", port, timeout=2.0)
            pub.publish(
                "factory/line_01/cnc_01-copy-87d6/telemetry",
                json.dumps(
                    {
                        "temperature": 59.0,
                        "vibration": 3.1,
                        "current": 25.5,
                        "rpm": 3210.0,
                    }
                ),
                qos=1,
            )
        finally:
            pub.disconnect()

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with sf() as session:
                dev = session.get(Device, "cnc_01-copy-87d6")
                if dev is not None and dev.status == DeviceStatus.RUNNING.value:
                    break
            time.sleep(0.05)

        with sf() as session:
            dev = session.get(Device, "cnc_01-copy-87d6")
            assert dev is not None
            assert dev.status == DeviceStatus.RUNNING.value
    finally:
        if sub is not None:
            sub.stop()
        broker1.stop()
        if broker2 is not None:
            broker2.stop()
        engine.dispose()


def test_custom_four_segment_mqtt_topic_alias_resolves_to_registered_device(
    tmp_path: Path,
) -> None:
    """When a registered device (e.g. ``cnc_01``) sets a custom 4-segment topic like
    ``factory/line_01/sim-comp-01/telemetry`` whose third segment is not another registered
    device_id, the ingestor must resolve it via ``Device.mqtt_topic`` instead of failing."""
    engine = init_db(_sqlite_url(tmp_path / "custom_alias_topic.db"))
    sf = get_session_factory(engine)
    broker = ThreadedMqttBroker(host="127.0.0.1", port=0)
    sub: MqttBrokerIngestSubscriber | None = None

    try:
        _seed_offline_mqtt_device(
            sf,
            line_id="line_01",
            device_id="cnc_01",
            mqtt_topic="factory/line_01/sim-comp-01/telemetry",
        )
        broker.start()
        sub = MqttBrokerIngestSubscriber(sf, host="127.0.0.1", port=broker.bound_port)
        assert sub.start(timeout=2.0) is True

        pub = SimpleMqttClient(client_id="sim-alias-pub")
        try:
            pub.connect("127.0.0.1", broker.bound_port, timeout=2.0)
            pub.publish(
                "factory/line_01/sim-comp-01/telemetry",
                json.dumps(
                    {
                        "temperature": 60.5,
                        "vibration": 3.0,
                        "current": 25.0,
                        "rpm": 3180.0,
                    }
                ),
                qos=1,
            )
        finally:
            pub.disconnect()

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with sf() as session:
                dev = session.get(Device, "cnc_01")
                if dev is not None and dev.status == DeviceStatus.RUNNING.value:
                    break
            time.sleep(0.05)

        with sf() as session:
            dev = session.get(Device, "cnc_01")
            assert dev is not None
            assert dev.status == DeviceStatus.RUNNING.value
            recs = list(
                session.scalars(
                    select(TelemetryRecord).where(TelemetryRecord.device_id == "cnc_01")
                ).all()
            )
            assert len(recs) == 1
    finally:
        if sub is not None:
            sub.stop()
        broker.stop()
        engine.dispose()


def test_recv_packet_sync_raises_protocol_error_on_mid_packet_timeout() -> None:
    """Idle timeouts on byte 0 must raise TimeoutError, whereas mid-packet stalls must
    raise MqttProtocolError so the client disconnects cleanly instead of desyncing framing."""
    srv, cli = socket.socketpair()
    try:
        cli.settimeout(0.15)
        # Idle connection (no byte 0) -> TimeoutError
        with pytest.raises(TimeoutError):
            _recv_packet_sync(cli, packet_timeout=0.3)

        # Partial packet (first byte + remaining length=10, but only 2 payload bytes sent)
        srv.sendall(b"\x30\x0a\x00\x01")
        with pytest.raises(MqttProtocolError, match="partial MQTT packet"):
            _recv_packet_sync(cli, packet_timeout=0.3)
    finally:
        cli.close()
        srv.close()
