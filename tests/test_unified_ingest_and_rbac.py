"""Comprehensive E2E tests for unified HTTP/MQTT ingestion, embedded broker, CRUD, RBAC & migration."""

from __future__ import annotations

import json
import math
import socket
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    ApiErrorResponse,
    AuthMeResponse,
    DeviceConnectionResponse,
    DeviceCreatedResponse,
    DeviceItem,
    DeviceListResponse,
    DeviceStatus,
    HttpTelemetryIngestResponse,
    IngestStatusResponse,
    LoginResponse,
    ProductionLineItem,
    ProductionLineListResponse,
    UserItem,
    UserListResponse,
    UserRole,
)
from ind_ops_mas.db import (
    ApprovalRequest,
    AuditLog,
    Device,
    ProductionLine,
    TelemetryRecord,
    User,
    UserSession,
    get_session_factory,
    init_db,
    seed_sample_devices,
)
from ind_ops_mas.mqtt import (
    LiveTelemetryStream,
    SimpleMqttClient,
    ThreadedMqttBroker,
    mqtt_topic_matches,
)
from ind_ops_mas.mqtt.broker import build_connect_packet, build_publish_packet
from ind_ops_mas.security import hash_session_token, verify_password


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _login_headers(client: TestClient, username: str, password: str) -> tuple[dict[str, str], LoginResponse]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}, parsed


# ---------------------------------------------------------------------------
# 1. Pure-Python MQTT 3.1.1 Broker Unit & Wire Protocol Tests
# ---------------------------------------------------------------------------


def test_mqtt_topic_wildcard_matching_rules() -> None:
    assert mqtt_topic_matches("factory/+/+/telemetry", "factory/line-c/custom-01/telemetry")
    assert mqtt_topic_matches("factory/+/device/+/+", "factory/line-a/device/cnc-01/telemetry")
    assert mqtt_topic_matches("factory/#", "factory/line-c/custom-01/telemetry")
    assert mqtt_topic_matches("factory/line-a/#", "factory/line-a")
    assert mqtt_topic_matches("#", "any/topic/here")
    assert not mqtt_topic_matches("#", "$SYS/broker/uptime")
    assert not mqtt_topic_matches("+/uptime", "$SYS/uptime")
    assert not mqtt_topic_matches("factory/+/telemetry", "factory/line-a/cnc-01/telemetry")


def test_embedded_mqtt_broker_qos0_qos1_wildcards_and_oversized_guard() -> None:
    broker = ThreadedMqttBroker(host="127.0.0.1", port=0, max_packet_bytes=2048)
    broker.start()
    try:
        port = broker.bound_port
        assert port > 0
        assert broker.is_running is True

        received: list[tuple[str, bytes]] = []
        sub = SimpleMqttClient(
            client_id="test-sub",
            on_message=lambda topic, payload: received.append((topic, payload)),
        )
        pub = SimpleMqttClient(client_id="test-pub")
        try:
            sub.connect("127.0.0.1", port)
            sub.subscribe("factory/+/+/telemetry", qos=1)
            pub.connect("127.0.0.1", port)

            pub.publish("factory/line-z/dev-01/telemetry", '{"temperature": 55.0}', qos=0)
            pub.publish("factory/line-z/dev-02/telemetry", '{"temperature": 66.0}', qos=1)
            pub.publish("other/topic", '{"ignored": true}', qos=1)

            deadline = time.monotonic() + 3.0
            while len(received) < 2 and time.monotonic() < deadline:
                time.sleep(0.03)

            assert len(received) == 2
            topics = {t for t, _ in received}
            assert topics == {
                "factory/line-z/dev-01/telemetry",
                "factory/line-z/dev-02/telemetry",
            }
            assert broker.published_count >= 3

            # Verify PINGREQ/PINGRESP & UNSUBSCRIBE/UNSUBACK work cleanly
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as raw_sock:
                raw_sock.settimeout(2.0)
                raw_sock.sendall(build_connect_packet("ping-unsub-tester"))
                assert raw_sock.recv(4) == b"\x20\x02\x00\x00"
                # PINGREQ -> PINGRESP
                raw_sock.sendall(b"\xc0\x00")
                assert raw_sock.recv(2) == b"\xd0\x00"
                # SUBSCRIBE -> SUBACK, then UNSUBSCRIBE -> UNSUBACK
                from ind_ops_mas.mqtt.broker import build_subscribe_packet, build_unsubscribe_packet

                raw_sock.sendall(build_subscribe_packet(7, [("factory/test/#", 1)]))
                suback = raw_sock.recv(5)
                assert suback[:4] == b"\x90\x03\x00\x07"
                raw_sock.sendall(build_unsubscribe_packet(8, ["factory/test/#"]))
                assert raw_sock.recv(4) == b"\xb0\x02\x00\x08"
                raw_sock.sendall(b"\xe0\x00")

            # Oversized packet (> 2048 bytes) must be rejected without crashing the broker
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as raw_sock:
                raw_sock.settimeout(2.0)
                raw_sock.sendall(build_connect_packet("oversized-tester"))
                assert raw_sock.recv(4) == b"\x20\x02\x00\x00"
                raw_sock.sendall(build_publish_packet("factory/a/b/telemetry", b"x" * 4096, qos=0))
                time.sleep(0.1)

            # Broker must remain healthy after rejecting oversized packet
            pub.publish("factory/line-z/dev-03/telemetry", '{"temperature": 42.0}', qos=1)
            deadline = time.monotonic() + 2.0
            while len(received) < 3 and time.monotonic() < deadline:
                time.sleep(0.03)
            assert len(received) == 3
        finally:
            pub.disconnect()
            sub.disconnect()
    finally:
        broker.stop()
    assert broker.is_running is False


# ---------------------------------------------------------------------------
# 2. Real TCP MQTT 3.1.1 End-to-End Ingestion + Custom Thresholds + Maintenance Lock
# ---------------------------------------------------------------------------


def test_real_tcp_mqtt_e2e_ingestion_custom_thresholds_and_maintenance_guard(
    tmp_path: Path,
) -> None:
    mqtt_port = _free_tcp_port()
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=False,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "mqtt_e2e.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        status_resp = IngestStatusResponse.model_validate(client.get("/api/ingest/status").json())
        assert status_resp.broker_mode == "embedded"
        assert status_resp.mqtt_port == mqtt_port
        assert status_resp.mqtt_connected is True
        assert status_resp.mqtt_subscriber_active is True

        # Create custom production line line-c and custom MQTT hardware device custom-01
        line_resp = client.post(
            "/api/lines",
            json={
                "line_id": "line-c",
                "name": "C 号柔性试验产线",
                "description": "外部硬件真协议联调产线",
                "location": "三号车间",
            },
        )
        assert line_resp.status_code == 201
        assert ProductionLineItem.model_validate(line_resp.json()).line_id == "line-c"

        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "custom-01",
                "name": "自定义 CNC 采集终端 01",
                "line_id": "line-c",
                "device_type": "custom_spindle",
                "protocol": "mqtt",
                "simulator_enabled": False,
                "temp_threshold": 60.0,
                "vibration_threshold": 5.0,
                "current_threshold": 30.0,
                "rpm_min_threshold": 800.0,
                "rpm_max_threshold": 2000.0,
            },
        )
        assert dev_resp.status_code == 201
        created = DeviceCreatedResponse.model_validate(dev_resp.json())
        assert created.device.mqtt_topic == "factory/line-c/custom-01/telemetry"
        assert created.device.simulator_enabled is False

        # Publish real TCP MQTT 3.1.1 frames to factory/line-c/custom-01/telemetry
        pub = SimpleMqttClient(client_id="esp32-custom-01")
        try:
            pub.connect("127.0.0.1", mqtt_port)
            # 1. Breach custom temp threshold (72.5 > 60.0) & custom rpm_max_threshold (2400 > 2000)
            pub.publish(
                "factory/line-c/custom-01/telemetry",
                json.dumps(
                    {
                        "temperature": 72.5,
                        "vibration": 2.4,
                        "current": 18.5,
                        "rpm": 2400.0,
                    }
                ),
                qos=1,
            )

            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                tel = client.get("/api/devices/custom-01/telemetry").json()
                if tel["count"] >= 1:
                    break
                time.sleep(0.05)

            tel_data = client.get("/api/devices/custom-01/telemetry").json()
            assert tel_data["count"] == 1
            assert tel_data["records"][0]["temperature"] == 72.5
            assert tel_data["records"][0]["is_anomaly"] is True

            alerts = client.get("/api/alerts", params={"device_id": "custom-01"}).json()["alerts"]
            categories = {a["category"] for a in alerts}
            assert "over_temperature" in categories
            assert "overspeed" in categories

            # Device status updated to fault/warning
            devices_after = DeviceListResponse.model_validate(client.get("/api/devices").json())
            custom_item = next(d for d in devices_after.devices if d.device_id == "custom-01")
            assert custom_item.status in (DeviceStatus.WARNING, DeviceStatus.FAULT)

            # 2. Switch device to HITL maintenance mode -> MQTT anomaly must NOT override maintenance
            patch_resp = client.patch(
                "/api/devices/custom-01",
                json={"status": "maintenance"},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["status"] == "maintenance"

            pub.publish(
                "factory/line-c/custom-01/telemetry",
                json.dumps(
                    {
                        "temperature": 95.0,
                        "vibration": 9.0,
                        "current": 40.0,
                        "rpm": 0.0,
                    }
                ),
                qos=1,
            )
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                tel = client.get("/api/devices/custom-01/telemetry").json()
                if tel["count"] >= 2:
                    break
                time.sleep(0.05)

            assert client.get("/api/devices/custom-01/telemetry").json()["count"] == 2
            devices_maint = DeviceListResponse.model_validate(client.get("/api/devices").json())
            custom_maint = next(d for d in devices_maint.devices if d.device_id == "custom-01")
            assert custom_maint.status == DeviceStatus.MAINTENANCE

            ingest_after = IngestStatusResponse.model_validate(
                client.get("/api/ingest/status").json()
            )
            assert ingest_after.mqtt_messages_ingested >= 2
        finally:
            pub.disconnect()


def test_embedded_broker_reuses_external_broker_when_port_already_occupied(tmp_path: Path) -> None:
    ext_broker = ThreadedMqttBroker(host="127.0.0.1", port=0)
    ext_broker.start()
    try:
        ext_port = ext_broker.bound_port
        cfg = Settings(
            _env_file=None,
            embedded_mqtt_broker=True,
            mqtt_host="127.0.0.1",
            mqtt_port=ext_port,
            live_telemetry=False,
        )
        app = create_app(
            db_url=_sqlite_url(tmp_path / "external_broker.db"),
            settings=cfg,
            mount_frontend=False,
        )
        with TestClient(app) as client:
            st = IngestStatusResponse.model_validate(client.get("/api/ingest/status").json())
            assert st.broker_mode == "external"
            assert st.mqtt_port == ext_port
            assert st.mqtt_connected is True
            assert app.state.runtime.embedded_broker is None
    finally:
        ext_broker.stop()


# ---------------------------------------------------------------------------
# 3. Real HTTP Push End-to-End Ingestion + Token Security + Rolling Cap
# ---------------------------------------------------------------------------


def test_real_http_push_e2e_auth_rotation_alerts_and_rolling_pruning(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        live_telemetry=False,
        live_telemetry_max_records_per_device=20,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "http_e2e.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 1. Create custom line & HTTP device
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-http", "name": "HTTP 传感器试验线"},
            ).status_code
            == 201
        )
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "http-sensor-01",
                "name": "HTTP 振动温升采集节点 01",
                "line_id": "line-http",
                "device_type": "edge_sensor",
                "protocol": "http",
                "simulator_enabled": False,
                "temp_threshold": 55.0,
                "vibration_threshold": 4.0,
                "current_threshold": 20.0,
            },
        )
        assert create_resp.status_code == 201
        created = DeviceCreatedResponse.model_validate(create_resp.json())
        token = created.ingest_token
        assert len(token) >= 20

        # 2. GET /api/devices MUST NOT leak ingest_token
        raw_devices = client.get("/api/devices").json()["devices"]
        assert all("ingest_token" not in item for item in raw_devices)

        # 3. Connection info contains curl, python, mqtt snippets & token
        conn = DeviceConnectionResponse.model_validate(
            client.get("/api/devices/http-sensor-01/connection").json()
        )
        assert conn.ingest_token == token
        assert "/api/ingest/http/http-sensor-01" in conn.http_ingest_url
        assert "X-Device-Token" in conn.curl_example
        assert "mosquitto_pub" in conn.mqtt_example

        # 4. Missing/invalid token -> 401; unknown device -> 404; non-finite -> 422
        sample_body = {"temperature": 65.0, "vibration": 5.2, "current": 14.0, "rpm": 1500.0}
        assert client.post("/api/ingest/http/http-sensor-01", json=sample_body).status_code == 401
        assert (
            client.post(
                "/api/ingest/http/http-sensor-01",
                json=sample_body,
                headers={"X-Device-Token": "wrong-token"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/ingest/http/no-such-dev",
                json=sample_body,
                headers={"X-Device-Token": token},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/ingest/http/http-sensor-01",
                json={"temperature": 999.0, "vibration": 1.0, "current": 1.0, "rpm": 100.0},
                headers={"X-Device-Token": token},
            ).status_code
            == 422
        )

        # 5. Valid X-Device-Token triggers custom thresholds (temp>55 & vib>4)
        ok_resp = client.post(
            "/api/ingest/http/http-sensor-01",
            json=sample_body,
            headers={"X-Device-Token": token},
        )
        assert ok_resp.status_code == 200
        ingested = HttpTelemetryIngestResponse.model_validate(ok_resp.json())
        assert ingested.is_anomaly is True
        assert len(ingested.alerts_created) == 2
        assert ingested.device_status in (DeviceStatus.WARNING, DeviceStatus.FAULT)

        # 6. Bearer device token also accepted + rolling pruning caps at 20 rows
        base_ts = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        for idx in range(25):
            r = client.post(
                "/api/ingest/http/http-sensor-01",
                json={
                    "temperature": 45.0 + (idx % 3),
                    "vibration": 2.0,
                    "current": 12.0,
                    "rpm": 1500.0,
                    "timestamp": (base_ts + timedelta(seconds=idx)).isoformat(),
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r.status_code == 200

        tel = client.get("/api/devices/http-sensor-01/telemetry", params={"limit": 50}).json()
        assert tel["count"] == 20

        # 7. Token rotation invalidates old token immediately
        rot = client.post("/api/devices/http-sensor-01/rotate-token")
        assert rot.status_code == 200
        new_token = rot.json()["ingest_token"]
        assert new_token != token
        assert (
            client.post(
                "/api/ingest/http/http-sensor-01",
                json=sample_body,
                headers={"X-Device-Token": token},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/ingest/http/http-sensor-01",
                json=sample_body,
                headers={"X-Device-Token": new_token},
            ).status_code
            == 200
        )

        # 8. Maintenance lock protected on HTTP push
        client.patch("/api/devices/http-sensor-01", json={"status": "maintenance"})
        maint_push = client.post(
            "/api/ingest/http/http-sensor-01",
            json={"temperature": 110.0, "vibration": 12.0, "current": 40.0, "rpm": 0.0},
            headers={"X-Device-Token": new_token},
        )
        assert maint_push.status_code == 200
        assert maint_push.json()["device_status"] == "maintenance"

        st = IngestStatusResponse.model_validate(client.get("/api/ingest/status").json())
        assert st.http_messages_ingested == 28


# ---------------------------------------------------------------------------
# 4. Unified Simulator Protocol Dispatch (MQTT + HTTP) & External Device Isolation
# ---------------------------------------------------------------------------


def test_unified_live_simulator_dispatches_mqtt_and_http_and_ignores_external_devices(
    tmp_path: Path,
) -> None:
    mqtt_port = _free_tcp_port()
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=True,
        live_telemetry_interval_seconds=0.25,
        live_telemetry_max_records_per_device=40,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "unified_sim.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # Register an external hardware device with simulator_enabled=False
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-ext", "name": "外部真机产线"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "ext-plc-01",
                    "name": "外部真实 PLC 设备",
                    "line_id": "line-ext",
                    "device_type": "plc",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                },
            ).status_code
            == 201
        )

        # Wait for BOTH MQTT and HTTP real-protocol ingest counters to advance
        deadline = time.monotonic() + 6.0
        st: IngestStatusResponse | None = None
        while time.monotonic() < deadline:
            st = IngestStatusResponse.model_validate(client.get("/api/ingest/status").json())
            if st.mqtt_messages_ingested >= 3 and st.http_messages_ingested >= 3:
                break
            time.sleep(0.08)

        assert st is not None
        assert st.broker_mode == "embedded"
        assert st.live_stream_running is True
        assert st.mqtt_messages_ingested >= 3
        assert st.http_messages_ingested >= 3
        assert st.active_simulated_devices == 6

        # External device with simulator_enabled=False must have 0 simulated rows
        ext_tel = client.get("/api/devices/ext-plc-01/telemetry").json()
        assert ext_tel["count"] == 0


def test_live_stream_run_tick_with_injectable_http_sender_and_real_broker(tmp_path: Path) -> None:
    broker = ThreadedMqttBroker(host="127.0.0.1", port=0)
    broker.start()
    engine = init_db(_sqlite_url(tmp_path / "inject_tick.db"))
    sf = get_session_factory(engine)
    try:
        with sf() as session:
            seed_sample_devices(session)
            # Mark comp-01 as external hardware (simulator_enabled=False)
            comp = session.scalar(select(Device).where(Device.device_id == "comp-01"))
            assert comp is not None
            comp.simulator_enabled = False
            session.commit()

        http_calls: list[tuple[str, str, dict[str, Any]]] = []

        def _fake_http_sender(device_id: str, token: str, body: dict[str, Any]) -> bool:
            http_calls.append((device_id, token, body))
            return True

        stream = LiveTelemetryStream(
            sf,
            mqtt_host="127.0.0.1",
            mqtt_port=broker.bound_port,
            http_sender=_fake_http_sender,
            seed=123,
        )
        try:
            report = stream.run_tick()
            assert report.mode == "unified_protocol"
            # 6 seeded minus comp-01 (simulator_enabled=False) = 5 simulated devices
            # 3 HTTP (motor-01, pump-01, robot-01) + 2 MQTT (cnc-01, conveyor-01)
            assert report.devices_processed == 5
            assert report.http_pushed == 3
            assert report.mqtt_published == 2
            assert {dev_id for dev_id, _, _ in http_calls} == {"motor-01", "pump-01", "robot-01"}
            assert all(bool(tok) for _, tok, _ in http_calls)

            # Wait briefly for embedded broker -> subscriber to persist MQTT rows
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                with sf() as session:
                    cnc_cnt = session.scalar(
                        select(func.count(TelemetryRecord.id)).where(
                            TelemetryRecord.device_id == "cnc-01"
                        )
                    )
                    if cnc_cnt and cnc_cnt >= 1:
                        break
                time.sleep(0.05)

            with sf() as session:
                assert (
                    session.scalar(
                        select(func.count(TelemetryRecord.id)).where(
                            TelemetryRecord.device_id == "cnc-01"
                        )
                    )
                    == 1
                )
                assert (
                    session.scalar(
                        select(func.count(TelemetryRecord.id)).where(
                            TelemetryRecord.device_id == "comp-01"
                        )
                    )
                    == 0
                )
        finally:
            stream.stop()
    finally:
        engine.dispose()
        broker.stop()


# ---------------------------------------------------------------------------
# 5. Complete Auth, Session Revocation, RBAC Matrix & User Management Tests
# ---------------------------------------------------------------------------


def test_full_auth_rbac_matrix_reviewer_binding_and_user_management(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        auth_required=True,
        live_telemetry=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "rbac.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 1. Whitelist works without auth; protected endpoints reject with 401
        assert client.get("/api/health").status_code == 200
        for protected in ("/api/devices", "/api/lines", "/api/auth/me", "/api/users", "/api/ingest/status"):
            r = client.get(protected)
            assert r.status_code == 401
            assert ApiErrorResponse.model_validate(r.json()).error_code == "UNAUTHORIZED"

        # 2. Invalid credentials rejected with 401
        assert (
            client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code
            == 401
        )

        # 3. Log in as all 3 roles and verify hashed storage (no plaintext password or token in DB)
        admin_hdrs, admin_login = _login_headers(client, "admin", "admin123")
        op_hdrs, op_login = _login_headers(client, "operator", "operator123")
        viewer_hdrs, viewer_login = _login_headers(client, "viewer", "viewer123")

        assert admin_login.user.role == UserRole.ADMIN
        assert op_login.user.role == UserRole.OPERATOR
        assert viewer_login.user.role == UserRole.VIEWER

        with app.state.runtime.session_factory() as session:
            db_admin = session.scalar(select(User).where(User.username == "admin"))
            assert db_admin is not None
            assert db_admin.password_hash.startswith("scrypt$")
            assert "admin123" not in db_admin.password_hash
            assert verify_password("admin123", db_admin.password_hash)

            # Raw token is NOT in user_sessions; SHA-256 hash IS
            assert (
                session.scalar(
                    select(UserSession).where(UserSession.token_hash == admin_login.token)
                )
                is None
            )
            assert (
                session.scalar(
                    select(UserSession).where(
                        UserSession.token_hash == hash_session_token(admin_login.token)
                    )
                )
                is not None
            )

        # 4. /api/auth/me returns authenticated user & permissions
        me_viewer = AuthMeResponse.model_validate(
            client.get("/api/auth/me", headers=viewer_hdrs).json()
        )
        assert me_viewer.auth_required is True
        assert me_viewer.authenticated is True
        assert me_viewer.user is not None and me_viewer.user.username == "viewer"
        assert "monitoring:read" in me_viewer.permissions
        assert "users:manage" not in me_viewer.permissions

        # 5. VIEWER RBAC: read allowed, all write/credential/admin endpoints 403
        for read_path in (
            "/api/devices",
            "/api/lines",
            "/api/alerts",
            "/api/approvals",
            "/api/mcp/servers",
            "/api/agents/runs",
            "/api/ingest/status",
        ):
            assert client.get(read_path, headers=viewer_hdrs).status_code == 200

        assert (
            client.post(
                "/api/agents/collaborate",
                json={"query": "检查 cnc-01", "device_id": "cnc-01"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/approvals/appr-demo-001/decision",
                json={"decision": "approved", "reviewer": "viewer"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": False},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-v", "name": "Viewer Line"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "dev-v",
                    "name": "V",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                },
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.get("/api/devices/cnc-01/connection", headers=viewer_hdrs).status_code == 403
        )
        assert client.get("/api/users", headers=viewer_hdrs).status_code == 403

        # 6. OPERATOR RBAC: collaborate, approve (with forced reviewer binding!), lines/devices write
        collab_r = client.post(
            "/api/agents/collaborate",
            json={"query": "cnc-01 过温诊断", "device_id": "cnc-01", "mode": "offline_rule"},
            headers=op_hdrs,
        )
        assert collab_r.status_code == 200

        # Operator attempts to spoof reviewer="super-boss" -> backend MUST bind reviewer="operator"
        appr_r = client.post(
            "/api/approvals/appr-demo-001/decision",
            json={"decision": "approved", "reviewer": "super-boss", "comment": "现场确认"},
            headers=op_hdrs,
        )
        assert appr_r.status_code == 200
        assert appr_r.json()["reviewer"] == "operator"
        with app.state.runtime.session_factory() as session:
            appr_row = session.scalar(
                select(ApprovalRequest).where(ApprovalRequest.approval_id == "appr-demo-001")
            )
            assert appr_row is not None and appr_row.reviewer == "operator"
            audit_row = session.scalar(
                select(AuditLog)
                .where(AuditLog.server_name == "approval-api")
                .order_by(AuditLog.id.desc())
            )
            assert audit_row is not None and audit_row.caller_agent == "operator"

        # Operator can create/edit line & device + inspect/rotate device credentials
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-op", "name": "运维新建产线"},
                headers=op_hdrs,
            ).status_code
            == 201
        )
        dev_op_r = client.post(
            "/api/devices",
            json={
                "device_id": "op-dev-01",
                "name": "运维新增设备 01",
                "line_id": "line-op",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=op_hdrs,
        )
        assert dev_op_r.status_code == 201
        op_dev_token = dev_op_r.json()["ingest_token"]
        # Whitelisted HTTP telemetry ingest works under auth_required=True with X-Device-Token
        ingest_r = client.post(
            "/api/ingest/http/op-dev-01",
            json={"temperature": 50.0, "vibration": 2.0, "current": 15.0, "rpm": 1700.0},
            headers={"X-Device-Token": op_dev_token},
        )
        assert ingest_r.status_code == 200
        # Switch line -> default mqtt_topic updates automatically
        patched = DeviceItem.model_validate(
            client.patch(
                "/api/devices/op-dev-01",
                json={"line_id": "line-a", "protocol": "mqtt"},
                headers=op_hdrs,
            ).json()
        )
        assert patched.line_id == "line-a"
        assert patched.mqtt_topic == "factory/line-a/op-dev-01/telemetry"
        assert (
            client.get("/api/devices/op-dev-01/connection", headers=op_hdrs).status_code == 200
        )
        assert (
            client.post("/api/devices/op-dev-01/rotate-token", headers=op_hdrs).status_code == 200
        )

        # Operator FORBIDDEN (403) on MCP toggle, device/line delete, and user management
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": False},
                headers=op_hdrs,
            ).status_code
            == 403
        )
        assert client.delete("/api/devices/op-dev-01", headers=op_hdrs).status_code == 403
        assert client.delete("/api/lines/line-op", headers=op_hdrs).status_code == 403
        assert client.get("/api/users", headers=op_hdrs).status_code == 403

        # 7. ADMIN RBAC: MCP toggle, line/device delete guard, user CRUD & last-admin 409 guard
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": False},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": True},
                headers=admin_hdrs,
            ).status_code
            == 200
        )

        # Line with devices cannot be deleted -> 409; empty line CAN be deleted -> 200
        assert client.delete("/api/lines/line-a", headers=admin_hdrs).status_code == 409
        assert client.delete("/api/lines/line-op", headers=admin_hdrs).status_code == 200
        assert client.delete("/api/devices/op-dev-01", headers=admin_hdrs).status_code == 200

        # Verify lines summary reflects live device counts
        lines_resp = ProductionLineListResponse.model_validate(
            client.get("/api/lines", headers=admin_hdrs).json()
        )
        line_map = {ln.line_id: ln for ln in lines_resp.lines}
        assert line_map["line-a"].device_count == 3
        assert line_map["line-b"].device_count == 3

        # User management & last-admin protection
        users_before = UserListResponse.model_validate(
            client.get("/api/users", headers=admin_hdrs).json()
        )
        assert users_before.total == 3

        # Cannot disable, demote, or delete the last active admin -> 409
        assert (
            client.patch(
                f"/api/users/{admin_login.user.user_id}",
                json={"is_active": False},
                headers=admin_hdrs,
            ).status_code
            == 409
        )
        assert (
            client.patch(
                f"/api/users/{admin_login.user.user_id}",
                json={"role": "operator"},
                headers=admin_hdrs,
            ).status_code
            == 409
        )
        assert (
            client.delete(
                f"/api/users/{admin_login.user.user_id}",
                headers=admin_hdrs,
            ).status_code
            == 409
        )

        # Create a new user, test login, deactivate (revokes active sessions!), then delete
        new_u_resp = client.post(
            "/api/users",
            json={
                "username": "inspector01",
                "display_name": "巡检员 01",
                "password": "secret123",
                "role": "viewer",
            },
            headers=admin_hdrs,
        )
        assert new_u_resp.status_code == 201
        new_user = UserItem.model_validate(new_u_resp.json())

        # Duplicate username -> 409; short password -> 422
        assert (
            client.post(
                "/api/users",
                json={
                    "username": "inspector01",
                    "display_name": "Dup",
                    "password": "secret123",
                    "role": "viewer",
                },
                headers=admin_hdrs,
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/users",
                json={
                    "username": "shortpw",
                    "display_name": "Short",
                    "password": "123",
                    "role": "viewer",
                },
                headers=admin_hdrs,
            ).status_code
            == 422
        )

        insp_hdrs, _ = _login_headers(client, "inspector01", "secret123")
        assert client.get("/api/devices", headers=insp_hdrs).status_code == 200

        # Deactivating user revokes their active session immediately
        assert (
            client.patch(
                f"/api/users/{new_user.user_id}",
                json={"is_active": False},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert client.get("/api/devices", headers=insp_hdrs).status_code == 401
        assert (
            client.post(
                "/api/auth/login",
                json={"username": "inspector01", "password": "secret123"},
            ).status_code
            == 401
        )
        assert client.delete(f"/api/users/{new_user.user_id}", headers=admin_hdrs).status_code == 200

        # 8. Logout revokes session token immediately
        assert client.post("/api/auth/logout", headers=viewer_hdrs).status_code == 200
        assert client.get("/api/devices", headers=viewer_hdrs).status_code == 401


def test_bearer_token_strictly_validated_even_when_auth_required_is_false(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "auth_opt.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # Anonymous headless call works when auth_required=False
        assert client.get("/api/devices").status_code == 200
        me_anon = AuthMeResponse.model_validate(client.get("/api/auth/me").json())
        assert me_anon.auth_required is False
        assert me_anon.authenticated is False
        assert me_anon.user is None

        # Invalid Bearer token MUST return 401 even when auth_required=False!
        assert (
            client.get(
                "/api/devices",
                headers={"Authorization": "Bearer totally-invalid-token"},
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/api/auth/me",
                headers={"Authorization": "Bearer totally-invalid-token"},
            ).status_code
            == 401
        )

        # Valid viewer Bearer token MUST still enforce RBAC (403 on write) even when auth_required=False!
        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")
        assert client.get("/api/devices", headers=viewer_hdrs).status_code == 200
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-blocked", "name": "Blocked"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )


# ---------------------------------------------------------------------------
# 6. Legacy SQLite Database Safe Automatic Migration Test
# ---------------------------------------------------------------------------


def test_legacy_sqlite_auto_migration_preserves_existing_data(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v1.db"
    now_iso = "2026-12-20T08:00:00+00:00"

    # Build a legacy v1 SQLite database WITHOUT the new columns or new tables
    raw_conn = sqlite3.connect(str(db_file))
    try:
        raw_conn.executescript(
            f"""
            CREATE TABLE devices (
                device_id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                line_id VARCHAR(64) NOT NULL,
                device_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                temp_threshold FLOAT NOT NULL,
                vibration_threshold FLOAT NOT NULL,
                current_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE telemetry_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id VARCHAR(64) NOT NULL,
                ts DATETIME NOT NULL,
                temperature FLOAT NOT NULL,
                vibration FLOAT NOT NULL,
                current FLOAT NOT NULL,
                rpm FLOAT NOT NULL,
                health_score FLOAT NOT NULL,
                is_anomaly BOOLEAN NOT NULL
            );
            CREATE TABLE audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id VARCHAR(64) NOT NULL,
                server_name VARCHAR(64) NOT NULL,
                caller_agent VARCHAR(64) NOT NULL,
                tool_name VARCHAR(64) NOT NULL,
                arguments_json TEXT NOT NULL,
                ok BOOLEAN NOT NULL,
                error_message TEXT,
                latency_ms FLOAT NOT NULL,
                created_at DATETIME NOT NULL
            );
            INSERT INTO devices VALUES (
                'legacy-01', '旧版历史设备 01', 'line-legacy', 'cnc_machine',
                'running', 78.0, 6.2, 39.0, '{now_iso}', '{now_iso}'
            );
            INSERT INTO telemetry_records
                (device_id, ts, temperature, vibration, current, rpm, health_score, is_anomaly)
            VALUES
                ('legacy-01', '{now_iso}', 64.5, 3.1, 25.0, 3100.0, 94.0, 0);
            INSERT INTO audit_logs
                (trace_id, server_name, caller_agent, tool_name, arguments_json, ok, error_message, latency_ms, created_at)
            VALUES
                ('trace-legacy-1', 'telemetry-mcp', 'diagnostics', 'list_devices', '{{}}', 1, NULL, 2.5, '{now_iso}');
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    # Run init_db twice to guarantee safe idempotent migration
    db_url = _sqlite_url(db_file)
    engine1 = init_db(db_url)
    engine1.dispose()
    engine2 = init_db(db_url)
    try:
        inspector = inspect(engine2)
        tables = set(inspector.get_table_names())
        assert {"production_lines", "users", "user_sessions", "devices"}.issubset(tables)

        dev_cols = {col["name"] for col in inspector.get_columns("devices")}
        assert {
            "protocol",
            "ingest_token",
            "mqtt_topic",
            "simulator_enabled",
            "rpm_min_threshold",
            "rpm_max_threshold",
        }.issubset(dev_cols)

        sf = get_session_factory(engine2)
        with sf() as session:
            legacy_dev = session.scalar(select(Device).where(Device.device_id == "legacy-01"))
            assert legacy_dev is not None
            assert legacy_dev.name == "旧版历史设备 01"
            assert legacy_dev.protocol == "mqtt"
            assert bool(legacy_dev.ingest_token and len(legacy_dev.ingest_token) >= 16)
            assert legacy_dev.mqtt_topic == "factory/line-legacy/legacy-01/telemetry"
            assert legacy_dev.simulator_enabled is True

            legacy_line = session.scalar(
                select(ProductionLine).where(ProductionLine.line_id == "line-legacy")
            )
            assert legacy_line is not None

            tel_count = session.scalar(
                select(func.count(TelemetryRecord.id)).where(
                    TelemetryRecord.device_id == "legacy-01"
                )
            )
            assert tel_count == 1
            audit_count = session.scalar(select(func.count(AuditLog.id)))
            assert audit_count == 1

            # Audit append-only trigger must be installed on migrated DB too
            with pytest.raises(Exception, match="audit_logs is append-only"):
                session.execute(text("DELETE FROM audit_logs WHERE trace_id = 'trace-legacy-1'"))
                session.commit()
            session.rollback()
    finally:
        engine2.dispose()

    # FastAPI boots seamlessly on the migrated legacy DB without losing historical data
    app = create_app(
        db_url=db_url,
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        devs = DeviceListResponse.model_validate(client.get("/api/devices").json())
        ids = {d.device_id for d in devs.devices}
        assert "legacy-01" in ids
        tel = client.get("/api/devices/legacy-01/telemetry").json()
        assert tel["count"] == 1
        assert math.isclose(tel["records"][0]["temperature"], 64.5)


# ---------------------------------------------------------------------------
# 7. Red-Team Security & Anti-DoS Regression Tests (P0 / P1 / P2)
# ---------------------------------------------------------------------------


def test_p0_readonly_sql_blocks_sensitive_tables_and_ingest_token_both_layers(
    tmp_path: Path,
) -> None:
    from ind_ops_mas.contracts import SqlGuardrailError, validate_readonly_sql
    from ind_ops_mas.mcp_servers import execute_readonly_sql, open_readonly_sqlite_connection

    db_file = tmp_path / "p0_sql_guard.db"
    app = create_app(
        db_url=_sqlite_url(db_file),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    try:
        # 1. Lexical layer (validate_readonly_sql) blocks unquoted & quoted sensitive identifiers
        lexical_attacks = (
            "SELECT username, password_hash FROM users",
            'SELECT "username", "password_hash" FROM "users"',
            "SELECT `username`, `password_hash` FROM `users`",
            "SELECT [token_hash] FROM [user_sessions]",
            "SELECT * FROM user_sessions",
            "SELECT ingest_token FROM devices",
            'SELECT "ingest_token" FROM "devices"',
            "SELECT device_id FROM devices WHERE ingest_token LIKE 'a%'",
        )
        for attack in lexical_attacks:
            with pytest.raises(SqlGuardrailError):
                validate_readonly_sql(attack)
            with pytest.raises(SqlGuardrailError):
                execute_readonly_sql(db_file, attack)

        # 2. Wildcard SELECT * FROM devices passes lexical layer but MUST fail closed at SQLite authorizer
        with pytest.raises(sqlite3.DatabaseError):
            execute_readonly_sql(db_file, "SELECT * FROM devices LIMIT 5")

        # 3. Direct runtime authorizer defense-in-depth (bypassing validate_readonly_sql)
        conn = open_readonly_sqlite_connection(db_file)
        try:
            for runtime_attack in (
                "SELECT username, password_hash FROM users",
                "SELECT token_hash FROM user_sessions",
                "SELECT * FROM devices",
                "SELECT ingest_token FROM devices",
                "SELECT device_id FROM devices WHERE ingest_token LIKE '%'",
                "SELECT name FROM sqlite_master",
            ):
                with pytest.raises(sqlite3.DatabaseError):
                    conn.execute(runtime_attack)

            # 4. Safe operational queries MUST continue to succeed 100%
            safe_rows = execute_readonly_sql(
                db_file,
                "SELECT device_id, name, status FROM devices ORDER BY device_id",
            )
            assert len(safe_rows) == 6
            assert all("ingest_token" not in r for r in safe_rows)
            cnt_rows = conn.execute("SELECT COUNT(*) AS cnt FROM devices").fetchall()
            assert cnt_rows[0]["cnt"] == 6
        finally:
            conn.close()
    finally:
        app.state.runtime.engine.dispose()


def test_p1_mqtt_status_maintenance_lock_and_cross_protocol_isolation(tmp_path: Path) -> None:
    from ind_ops_mas.contracts import (
        AlertEventPayload,
        AlertSeverity,
        DeviceStatusPayload,
        MqttChannel,
        TelemetryPayload,
        build_mqtt_topic,
    )
    from ind_ops_mas.mqtt import MqttTelemetryIngestor

    mqtt_port = _free_tcp_port()
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=False,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_mqtt_isolation.db"),
        settings=cfg,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)

        # 1. Lock MQTT device cnc-01 in HITL maintenance status
        assert client.patch("/api/devices/cnc-01", json={"status": "maintenance"}).status_code == 200

        # MQTT status=running and status=offline MUST NOT override maintenance lock
        for incoming_status in (DeviceStatus.RUNNING, DeviceStatus.OFFLINE):
            st_topic = build_mqtt_topic("line-a", "cnc-01", MqttChannel.STATUS)
            st_payload = DeviceStatusPayload(
                device_id="cnc-01",
                line_id="line-a",
                status=incoming_status,
                uptime_seconds=120,
            )
            res = ingestor.ingest_to_db(st_topic, st_payload)
            assert res.device_status_updated is False
            assert res.alerts_created == []

        with sf() as session:
            cnc = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert cnc is not None and cnc.status == DeviceStatus.MAINTENANCE.value

        # 2. HTTP-only device MUST reject unauthenticated MQTT telemetry/status/alert writes
        assert (
            client.post(
                "/api/devices",
                json={
                    "device_id": "http-only-99",
                    "name": "纯 HTTP 受控设备",
                    "line_id": "line-a",
                    "device_type": "edge_sensor",
                    "protocol": "http",
                    "simulator_enabled": False,
                },
            ).status_code
            == 201
        )

        # Direct ingestor calls raise PermissionError for HTTP-only device
        with pytest.raises(PermissionError, match="protocol='http'"):
            ingestor.ingest_to_db(
                "factory/line-a/http-only-99/telemetry",
                TelemetryPayload(
                    device_id="http-only-99",
                    line_id="line-a",
                    temperature=99.0,
                    vibration=9.0,
                    current=40.0,
                    rpm=1500.0,
                    health_score=20.0,
                    is_anomaly=True,
                ),
            )
        with pytest.raises(PermissionError, match="protocol='http'"):
            ingestor.ingest_to_db(
                build_mqtt_topic("line-a", "http-only-99", MqttChannel.STATUS),
                DeviceStatusPayload(
                    device_id="http-only-99",
                    line_id="line-a",
                    status=DeviceStatus.OFFLINE,
                ),
            )
        with pytest.raises(PermissionError, match="protocol='http'"):
            ingestor.ingest_to_db(
                build_mqtt_topic("line-a", "http-only-99", MqttChannel.ALERT),
                AlertEventPayload(
                    alert_id="alert-spoof-http-99",
                    device_id="http-only-99",
                    line_id="line-a",
                    severity=AlertSeverity.CRITICAL,
                    category="over_temperature",
                    message="Spoofed MQTT alert on HTTP device",
                ),
            )

        # Real TCP MQTT publish to HTTP-only device is dropped by subscriber (0 rows inserted)
        pub = SimpleMqttClient(client_id="rogue-mqtt-pub")
        try:
            pub.connect("127.0.0.1", mqtt_port)
            pub.publish(
                "factory/line-a/http-only-99/telemetry",
                json.dumps({"temperature": 120.0, "vibration": 10.0, "current": 45.0, "rpm": 1200.0}),
                qos=1,
            )
            time.sleep(0.25)
        finally:
            pub.disconnect()

        assert client.get("/api/devices/http-only-99/telemetry").json()["count"] == 0


def test_p1_mqtt_broker_auth_connection_cap_and_idle_half_packet_timeout() -> None:
    # 1. Broker authentication (username/password) with CONNACK 0x05 rejection
    auth_broker = ThreadedMqttBroker(
        host="127.0.0.1",
        port=0,
        username="factory-gw",
        password="strong-mqtt-password",
    )
    auth_broker.start()
    try:
        port = auth_broker.bound_port

        # Anonymous CONNECT -> CONNACK 0x05 (Not Authorized)
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.settimeout(2.0)
            s.sendall(build_connect_packet("anon-client"))
            assert s.recv(4) == b"\x20\x02\x00\x05"

        # Wrong password -> CONNACK 0x05
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.settimeout(2.0)
            s.sendall(build_connect_packet("bad-pass", username="factory-gw", password="wrong"))
            assert s.recv(4) == b"\x20\x02\x00\x05"

        # Valid credentials succeed over SimpleMqttClient
        good_client = SimpleMqttClient(
            client_id="good-gw",
            username="factory-gw",
            password="strong-mqtt-password",
        )
        try:
            good_client.connect("127.0.0.1", port)
            good_client.publish("factory/line-a/cnc-01/telemetry", '{"temperature": 60.0}', qos=1)
        finally:
            good_client.disconnect()
    finally:
        auth_broker.stop()

    # 2. Connection cap (max_connections=2) & half-packet / idle read timeout eviction
    dos_broker = ThreadedMqttBroker(
        host="127.0.0.1",
        port=0,
        max_connections=2,
        connect_timeout=0.25,
        min_read_timeout=0.25,
        idle_timeout=0.25,
    )
    dos_broker.start()
    try:
        port = dos_broker.bound_port

        # Half-packet slow-loris before CONNECT is evicted within connect_timeout
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as slow_sock:
            slow_sock.settimeout(1.5)
            slow_sock.sendall(b"\x10\x20")  # Incomplete CONNECT frame
            assert slow_sock.recv(16) == b""

        # Idle post-CONNECT client (keepalive=0) sending half-packet is evicted within idle_timeout
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as idle_sock:
            idle_sock.settimeout(1.5)
            idle_sock.sendall(build_connect_packet("idle-client", keepalive=0))
            assert idle_sock.recv(4) == b"\x20\x02\x00\x00"
            idle_sock.sendall(b"\x30\x10")  # Half PUBLISH packet
            assert idle_sock.recv(16) == b""

        # max_connections=2: 2 active sockets succeed; 3rd is politely refused/closed
        s1 = socket.create_connection(("127.0.0.1", port), timeout=2.0)
        s2 = socket.create_connection(("127.0.0.1", port), timeout=2.0)
        try:
            s1.settimeout(2.0)
            s2.settimeout(2.0)
            s1.sendall(build_connect_packet("c1", keepalive=30))
            s2.sendall(build_connect_packet("c2", keepalive=30))
            assert s1.recv(4) == b"\x20\x02\x00\x00"
            assert s2.recv(4) == b"\x20\x02\x00\x00"

            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s3:
                s3.settimeout(1.0)
                s3.sendall(build_connect_packet("c3", keepalive=30))
                try:
                    data = s3.recv(4)
                    assert data == b""
                except ConnectionError:
                    pass
        finally:
            s1.close()
            s2.close()
    finally:
        dos_broker.stop()


def test_p1_multi_admin_self_disable_self_demote_409_and_p2_topic_metachars(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_self_patch_p2_topic.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        admin_hdrs, admin_login = _login_headers(client, "admin", "admin123")

        # Create a second active admin so active admin count == 2
        admin2_resp = client.post(
            "/api/users",
            json={
                "username": "admin2",
                "display_name": "第二管理员",
                "password": "password123",
                "role": "admin",
            },
            headers=admin_hdrs,
        )
        assert admin2_resp.status_code == 201
        admin2_id = admin2_resp.json()["user_id"]

        # Even with 2 active admins, PATCH /api/users/{self} cannot self-disable or self-demote (409)
        assert (
            client.patch(
                f"/api/users/{admin_login.user.user_id}",
                json={"is_active": False},
                headers=admin_hdrs,
            ).status_code
            == 409
        )
        assert (
            client.patch(
                f"/api/users/{admin_login.user.user_id}",
                json={"role": "operator"},
                headers=admin_hdrs,
            ).status_code
            == 409
        )

        # Updating ANOTHER admin (admin2) is allowed when >1 active admins exist
        assert (
            client.patch(
                f"/api/users/{admin2_id}",
                json={"role": "operator"},
                headers=admin_hdrs,
            ).status_code
            == 200
        )

        # P2-1: mqtt_topic strictly rejects shell metacharacters & wildcards on POST & PATCH
        for bad_topic in (
            "factory/line-a/dev;rm -rf /",
            "factory/line-a/$(whoami)/telemetry",
            "factory/line-a/dev'\"|cat/telemetry",
            "factory/+/dev/telemetry",
            "factory/line-a/#",
            "factory/line a/dev/telemetry",
        ):
            r_create = client.post(
                "/api/devices",
                json={
                    "device_id": "bad-topic-dev",
                    "name": "Bad Topic",
                    "line_id": "line-a",
                    "device_type": "edge_sensor",
                    "mqtt_topic": bad_topic,
                },
                headers=admin_hdrs,
            )
            assert r_create.status_code == 422, f"Expected 422 for create topic {bad_topic!r}"

            r_patch = client.patch(
                "/api/devices/cnc-01",
                json={"mqtt_topic": bad_topic},
                headers=admin_hdrs,
            )
            assert r_patch.status_code == 422, f"Expected 422 for patch topic {bad_topic!r}"


def test_p2_migrated_legacy_db_enforces_protocol_check_constraint(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_protocol_check.db"
    now_iso = "2026-12-20T08:00:00+00:00"
    raw_conn = sqlite3.connect(str(db_file))
    try:
        raw_conn.executescript(
            f"""
            CREATE TABLE devices (
                device_id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                line_id VARCHAR(64) NOT NULL,
                device_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                temp_threshold FLOAT NOT NULL,
                vibration_threshold FLOAT NOT NULL,
                current_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            INSERT INTO devices VALUES (
                'leg-01', 'Legacy', 'line-a', 'cnc_machine',
                'running', 75.0, 6.0, 38.0, '{now_iso}', '{now_iso}'
            );
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    from sqlalchemy.exc import IntegrityError

    engine = init_db(_sqlite_url(db_file))
    try:
        with engine.begin() as conn, pytest.raises(IntegrityError):
            conn.execute(text("UPDATE devices SET protocol = 'ftp' WHERE device_id = 'leg-01'"))
    finally:
        engine.dispose()
