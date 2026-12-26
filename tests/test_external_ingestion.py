"""Comprehensive regression tests for custom external MQTT brokers, public endpoints, and HTTP Pull."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    DeviceConnectionResponse,
    DeviceCreatedResponse,
    DeviceItem,
    HttpPullNowResponse,
    LoginResponse,
    PublicIngestEndpointsResponse,
    SqlGuardrailError,
    validate_readonly_sql,
)
from ind_ops_mas.db import (
    Alert,
    AuditLog,
    Device,
    DeviceMetric,
    TelemetryRecord,
    Workorder,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mcp_servers.telemetry_mcp import (
    execute_readonly_sql,
    open_readonly_sqlite_connection,
)
from ind_ops_mas.mqtt import (
    ExternalMqttManager,
    HttpPullPoller,
    SimpleMqttClient,
    ThreadedMqttBroker,
    safe_http_pull_get,
)
from ind_ops_mas.security import (
    SsrfValidationError,
    is_sensitive_header_name,
    mask_header_value,
    sanitize_headers_for_log,
    validate_safe_http_url,
    validate_safe_network_target,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _login_headers(
    client: TestClient,
    username: str,
    password: str,
) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}


# ---------------------------------------------------------------------------
# 1. Legacy SQLite Schema Lossless Migration Regression Test (PR #25 Pattern)
# ---------------------------------------------------------------------------


def test_legacy_devices_table_migration_lossless_and_idempotent(tmp_path: Path) -> None:
    db_url = _sqlite_url(tmp_path / "legacy-devices.db")
    engine = init_db(db_url)

    # Simulate an older production SQLite DB: old devices CHECK (protocol IN ('mqtt', 'http')),
    # missing external MQTT & HTTP Pull columns, WITH child rows in all 4 FK tables.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        try:
            conn.execute(text("DROP TABLE IF EXISTS devices"))
            conn.execute(
                text(
                    """
                    CREATE TABLE devices (
                        device_id VARCHAR(64) NOT NULL PRIMARY KEY,
                        name VARCHAR(128) NOT NULL,
                        line_id VARCHAR(64) NOT NULL,
                        device_type VARCHAR(64) NOT NULL,
                        status VARCHAR(32) NOT NULL,
                        protocol VARCHAR(16) NOT NULL DEFAULT 'mqtt',
                        ingest_token VARCHAR(128) NOT NULL DEFAULT '',
                        mqtt_topic VARCHAR(256) NOT NULL DEFAULT '',
                        simulator_enabled BOOLEAN NOT NULL DEFAULT 1,
                        temp_threshold FLOAT NOT NULL,
                        vibration_threshold FLOAT NOT NULL,
                        current_threshold FLOAT NOT NULL,
                        rpm_min_threshold FLOAT,
                        rpm_max_threshold FLOAT,
                        created_at DATETIME NOT NULL,
                        updated_at DATETIME NOT NULL,
                        CONSTRAINT ck_devices_status CHECK (
                            status IN ('running', 'idle', 'warning', 'fault', 'maintenance', 'offline')
                        ),
                        CONSTRAINT ck_devices_protocol CHECK (protocol IN ('mqtt', 'http'))
                    )
                    """
                )
            )
            conn.execute(text("CREATE INDEX ix_devices_line_id ON devices (line_id)"))
            conn.execute(
                text(
                    """
                    INSERT INTO devices (
                        device_id, name, line_id, device_type, status, protocol,
                        ingest_token, mqtt_topic, simulator_enabled,
                        temp_threshold, vibration_threshold, current_threshold,
                        rpm_min_threshold, rpm_max_threshold, created_at, updated_at
                    ) VALUES (
                        'legacy-cnc-01', '老库主轴 CNC', 'line-legacy', 'cnc_machine', 'running', 'http',
                        'legacy-token-abc', 'factory/line-legacy/legacy-cnc-01/telemetry', 0,
                        78.5, 6.2, 41.0, 500.0, 3500.0, '2025-02-01T00:00:00', '2025-02-01T00:00:00'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO telemetry_records (
                        device_id, ts, temperature, vibration, current, rpm, health_score, is_anomaly, extra_json
                    ) VALUES (
                        'legacy-cnc-01', '2025-02-01T00:05:00', 64.2, 3.1, 22.4, 2400.0, 96.0, 0, '{}'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO alerts (
                        alert_id, device_id, line_id, severity, category, message, status, created_at
                    ) VALUES (
                        'alert-legacy-01', 'legacy-cnc-01', 'line-legacy', 'warning', 'over_temperature',
                        'legacy alert kept', 'open', '2025-02-01T00:06:00'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO workorders (
                        workorder_id, device_id, alert_id, title, description, priority, status,
                        created_by_agent, created_at, updated_at
                    ) VALUES (
                        'wo-legacy-01', 'legacy-cnc-01', 'alert-legacy-01', 'Legacy WO', 'Keep me',
                        'medium', 'approved', 'operations', '2025-02-01T00:07:00', '2025-02-01T00:07:00'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO device_metrics (
                        device_id, metric_key, display_name, unit, precision, visible, source, sort_order,
                        created_at, updated_at
                    ) VALUES (
                        'legacy-cnc-01', 'oil_pressure', '油压', 'MPa', 2, 1, 'custom', 100,
                        '2025-02-01T00:08:00', '2025-02-01T00:08:00'
                    )
                    """
                )
            )
            conn.execute(text("DROP TABLE IF EXISTS platform_ingest_configs"))
        finally:
            conn.execute(text("PRAGMA foreign_keys=ON"))
    engine.dispose()

    # Run init_db twice to verify lossless upgrade AND idempotency
    for _ in range(2):
        migrated = init_db(db_url)
        try:
            insp = inspect(migrated)
            assert "platform_ingest_configs" in set(insp.get_table_names())
            dev_cols = {c["name"] for c in insp.get_columns("devices")}
            for expected_col in (
                "mqtt_broker_mode",
                "mqtt_broker_host",
                "mqtt_broker_port",
                "mqtt_use_tls",
                "mqtt_username",
                "mqtt_password",
                "http_pull_url",
                "http_pull_interval_sec",
                "http_pull_headers_json",
            ):
                assert expected_col in dev_cols
            dev_indexes = insp.get_indexes("devices")
            assert any("line_id" in idx["column_names"] for idx in dev_indexes)

            SessionLocal = get_session_factory(migrated)
            with SessionLocal() as session:
                dev = session.scalar(select(Device).where(Device.device_id == "legacy-cnc-01"))
                assert dev is not None
                assert dev.name == "老库主轴 CNC"
                assert dev.protocol == "http"
                assert dev.ingest_token == "legacy-token-abc"
                assert dev.mqtt_broker_mode == "platform"
                assert dev.mqtt_use_tls is False
                assert dev.http_pull_interval_sec == 5
                assert dev.http_pull_headers_json == "{}"
                assert dev.rpm_min_threshold == 500.0
                assert dev.rpm_max_threshold == 3500.0

                # All child rows must remain 100% intact (no FK cascade deletion!)
                assert (
                    session.scalar(
                        select(TelemetryRecord).where(TelemetryRecord.device_id == "legacy-cnc-01")
                    )
                    is not None
                )
                assert (
                    session.scalar(select(Alert).where(Alert.alert_id == "alert-legacy-01"))
                    is not None
                )
                assert (
                    session.scalar(
                        select(Workorder).where(Workorder.workorder_id == "wo-legacy-01")
                    )
                    is not None
                )
                assert (
                    session.scalar(
                        select(DeviceMetric).where(
                            DeviceMetric.device_id == "legacy-cnc-01",
                            DeviceMetric.metric_key == "oil_pressure",
                        )
                    )
                    is not None
                )
        finally:
            migrated.dispose()

    # Upgraded CHECK constraint must accept http_pull and reject invalid protocols / intervals
    migrated = init_db(db_url)
    try:
        SessionLocal = get_session_factory(migrated)
        with SessionLocal() as session:
            session.add(
                Device(
                    device_id="pull-dev-01",
                    name="HTTP Pull 设备",
                    line_id="line-legacy",
                    device_type="vibration_sensor",
                    protocol="http_pull",
                    http_pull_url="https://example.com/telemetry",
                    http_pull_interval_sec=10,
                    simulator_enabled=False,
                )
            )
            session.commit()

            session.add(
                Device(
                    device_id="bad-proto-dev",
                    name="Bad",
                    line_id="line-legacy",
                    device_type="vibration_sensor",
                    protocol="ftp",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                Device(
                    device_id="bad-interval-dev",
                    name="Bad Interval",
                    line_id="line-legacy",
                    device_type="vibration_sensor",
                    protocol="http_pull",
                    http_pull_interval_sec=1,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        migrated.dispose()


# ---------------------------------------------------------------------------
# 2. Platform Public Ingest Endpoints: RBAC, Validation, Audit & /connection
# ---------------------------------------------------------------------------


def test_public_ingest_endpoints_crud_rbac_validation_audit_and_connection(
    tmp_path: Path,
) -> None:
    cfg = Settings(
        _env_file=None,
        auth_required=True,
        live_telemetry=False,
        embedded_mqtt_broker=False,
        allow_private_pull_targets=False,
        local_key_path=str(tmp_path / ".local_key"),
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "public-endpoints.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_h = _login_headers(client, "admin", "admin123")
        op_h = _login_headers(client, "operator", "operator123")
        viewer_h = _login_headers(client, "viewer", "viewer123")

        # 1. Read allowed for all authenticated roles + Cache-Control: no-store
        for headers in (viewer_h, op_h, admin_h):
            r = client.get("/api/ingest/public-endpoints", headers=headers)
            assert r.status_code == 200
            assert "no-store" in r.headers.get("cache-control", "").lower()
            body = PublicIngestEndpointsResponse.model_validate(r.json())
            assert body.source == "default"
            assert body.public_http_base_url is None

        # 2. Non-admin write returns 403
        for headers in (viewer_h, op_h):
            r_forbid = client.put(
                "/api/ingest/public-endpoints",
                headers=headers,
                json={"public_http_base_url": "https://mas.example.com", "public_mqtt_use_tls": False},
            )
            assert r_forbid.status_code == 403

        # 3. Strict validation rejects illegal URLs, hosts, ports (422)
        invalid_payloads = [
            {"public_http_base_url": "ftp://mas.example.com", "public_mqtt_use_tls": False},
            {"public_http_base_url": "https://user:pass@mas.example.com", "public_mqtt_use_tls": False},
            {"public_http_base_url": "https://mas.example.com?x=1", "public_mqtt_use_tls": False},
            {"public_http_base_url": "https://mas.example.com#frag", "public_mqtt_use_tls": False},
            {"public_http_base_url": "https://mas.example.com\r\nX: 1", "public_mqtt_use_tls": False},
            {"public_mqtt_host": "mqtt://broker.example.com", "public_mqtt_use_tls": False},
            {"public_mqtt_host": "broker.example.com/path", "public_mqtt_use_tls": False},
            {"public_mqtt_host": "broker with space", "public_mqtt_use_tls": False},
            {"public_mqtt_host": "broker.example.com:1883", "public_mqtt_use_tls": False},
            {"public_mqtt_port": 0, "public_mqtt_use_tls": False},
            {"public_mqtt_port": 70000, "public_mqtt_use_tls": False},
            {"public_mqtt_port": True, "public_mqtt_use_tls": False},
        ]
        for bad in invalid_payloads:
            r_bad = client.put("/api/ingest/public-endpoints", headers=admin_h, json=bad)
            assert r_bad.status_code == 422, f"Expected 422 for {bad}, got {r_bad.status_code}"

        # 4. Admin updates public endpoints -> persisted + audited + reflected in /connection & POST /devices
        r_put = client.put(
            "/api/ingest/public-endpoints",
            headers=admin_h,
            json={
                "public_http_base_url": "https://mas.aisort.example/",
                "public_mqtt_host": "mqtt.aisort.example",
                "public_mqtt_port": 8883,
                "public_mqtt_use_tls": True,
            },
        )
        assert r_put.status_code == 200, r_put.text
        assert "no-store" in r_put.headers.get("cache-control", "").lower()
        updated = PublicIngestEndpointsResponse.model_validate(r_put.json())
        assert updated.source == "custom"
        assert updated.public_http_base_url == "https://mas.aisort.example"
        assert updated.effective_http_base_url == "https://mas.aisort.example"
        assert updated.effective_mqtt_host == "mqtt.aisort.example"
        assert updated.effective_mqtt_port == 8883
        assert updated.effective_mqtt_use_tls is True

        # Check /connection on platform-broker device reflects custom public endpoints
        r_conn = client.get("/api/devices/cnc-01/connection", headers=admin_h)
        assert r_conn.status_code == 200
        assert "no-store" in r_conn.headers.get("cache-control", "").lower()
        conn = DeviceConnectionResponse.model_validate(r_conn.json())
        assert conn.http_ingest_url == "https://mas.aisort.example/api/ingest/http/cnc-01"
        assert conn.mqtt_host == "mqtt.aisort.example"
        assert conn.mqtt_port == 8883
        assert conn.mqtt_use_tls is True
        assert "https://mas.aisort.example/api/ingest/http/cnc-01" in conn.curl_example
        assert "mqtt.aisort.example" in conn.mqtt_example

        # Check POST /api/devices reflects custom public endpoints immediately
        r_create = client.post(
            "/api/devices",
            headers=admin_h,
            json={
                "device_id": "pub-test-01",
                "name": "公网地址验证设备",
                "line_id": "line-a",
                "device_type": "vibration_sensor",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert r_create.status_code == 201
        created = DeviceCreatedResponse.model_validate(r_create.json())
        assert created.connection.http_ingest_url == "https://mas.aisort.example/api/ingest/http/pub-test-01"
        assert created.connection.mqtt_host == "mqtt.aisort.example"
        assert created.connection.mqtt_port == 8883

        # Verify audit log recorded before/after
        with app.state.runtime.session_factory() as session:
            audit_row = session.scalar(
                select(AuditLog)
                .where(AuditLog.tool_name == "update_public_ingest_endpoints")
                .order_by(AuditLog.id.desc())
            )
            assert audit_row is not None
            args = json.loads(audit_row.arguments_json)
            assert args["before"]["public_http_base_url"] is None
            assert args["after"]["public_http_base_url"] == "https://mas.aisort.example"
            assert args["after"]["public_mqtt_host"] == "mqtt.aisort.example"
            assert args["after"]["public_mqtt_port"] == 8883

        # Clear public endpoints -> falls back to default
        r_clear = client.put(
            "/api/ingest/public-endpoints",
            headers=admin_h,
            json={
                "public_http_base_url": None,
                "public_mqtt_host": None,
                "public_mqtt_port": None,
                "public_mqtt_use_tls": False,
            },
        )
        assert r_clear.status_code == 200
        cleared = PublicIngestEndpointsResponse.model_validate(r_clear.json())
        assert cleared.source == "default"
        assert cleared.public_http_base_url is None


# ---------------------------------------------------------------------------
# 3. Custom External MQTT Broker: SSRF, Password Lifecycle, E2E Ingest & Cleanup
# ---------------------------------------------------------------------------


def test_external_mqtt_broker_ssrf_and_topic_validation(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        auth_required=False,
        live_telemetry=False,
        embedded_mqtt_broker=False,
        allow_private_pull_targets=False,
        local_key_path=str(tmp_path / ".local_key"),
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "ext-mqtt-ssrf.db"),
        settings=cfg,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        for bad_host in (
            "169.254.169.254",
            "metadata.google.internal",
            "127.0.0.1",
            "10.0.0.12",
            "192.168.1.50",
            "bad host/path",
        ):
            r = client.post(
                "/api/devices",
                json={
                    "device_id": "ext-bad-host",
                    "name": "Bad Broker",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "mqtt_broker_mode": "custom",
                    "mqtt_broker_host": bad_host,
                    "mqtt_broker_port": 1883,
                },
            )
            assert r.status_code == 422, f"Expected 422 for host={bad_host}, got {r.status_code}"

        # Wildcard topic rejected
        r_wild = client.post(
            "/api/devices",
            json={
                "device_id": "ext-wild-topic",
                "name": "Wildcard Topic",
                "line_id": "line-a",
                "device_type": "vibration_sensor",
                "protocol": "mqtt",
                "simulator_enabled": False,
                "mqtt_topic": "factory/+/telemetry",
            },
        )
        assert r_wild.status_code == 422


def test_external_mqtt_broker_e2e_password_masking_alerts_and_cleanup(tmp_path: Path) -> None:
    ext_secret = "ext-super-secret-pass-98765"
    ext_broker = ThreadedMqttBroker(
        host="127.0.0.1",
        port=0,
        username="factory_user",
        password=ext_secret,
    )
    ext_broker.start()
    try:
        ext_port = ext_broker.bound_port
        cfg = Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            allow_private_pull_targets=True,
            local_key_path=str(tmp_path / ".local_key"),
        )
        app = create_app(
            db_url=_sqlite_url(tmp_path / "ext-mqtt-e2e.db"),
            settings=cfg,
            mount_frontend=False,
        )

        with TestClient(app) as client:
            # Configure platform public MQTT endpoint to verify custom broker overrides it in /connection
            client.put(
                "/api/ingest/public-endpoints",
                json={
                    "public_http_base_url": "https://platform.example.com",
                    "public_mqtt_host": "platform-mqtt.example.com",
                    "public_mqtt_port": 1883,
                    "public_mqtt_use_tls": False,
                },
            )

            r_create = client.post(
                "/api/devices",
                json={
                    "device_id": "ext-mqtt-01",
                    "name": "外部 Broker 压铸机 01",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "mqtt_broker_mode": "custom",
                    "mqtt_broker_host": "127.0.0.1",
                    "mqtt_broker_port": ext_port,
                    "mqtt_use_tls": False,
                    "mqtt_username": "factory_user",
                    "mqtt_password": ext_secret,
                    "mqtt_topic": "extplant/cell1/ext-mqtt-01/telemetry",
                    "temp_threshold": 65.0,
                },
            )
            assert r_create.status_code == 201, r_create.text
            assert ext_secret not in r_create.text
            assert "no-store" in r_create.headers.get("cache-control", "").lower()

            created = DeviceCreatedResponse.model_validate(r_create.json())
            assert created.device.mqtt_broker_mode == "custom"
            assert created.device.has_mqtt_password is True
            assert created.connection.mqtt_host == "127.0.0.1"
            assert created.connection.mqtt_port == ext_port
            assert created.connection.has_mqtt_password is True
            assert ext_secret not in created.connection.mqtt_example

            # Verify password is encrypted at rest in SQLite
            with app.state.runtime.session_factory() as session:
                db_dev = session.scalar(select(Device).where(Device.device_id == "ext-mqtt-01"))
                assert db_dev is not None
                assert db_dev.mqtt_password is not None
                assert db_dev.mqtt_password.startswith("enc:v1:")
                assert ext_secret not in db_dev.mqtt_password

            # Wait for ExternalMqttManager to establish connection to ext_broker
            deadline = time.monotonic() + 5.0
            connected = False
            while time.monotonic() < deadline:
                st = app.state.runtime.external_mqtt_manager.get_device_status("ext-mqtt-01")
                if st is not None and st.status == "connected":
                    connected = True
                    break
                time.sleep(0.05)
            assert connected, "ExternalMqttManager failed to connect to custom external broker"
            assert ext_broker.client_count >= 1

            # Publish real telemetry exceeding temp_threshold (79.5 > 65.0) to external broker
            pub = SimpleMqttClient(
                client_id="ext-hardware-pub",
                username="factory_user",
                password=ext_secret,
            )
            try:
                pub.connect("127.0.0.1", ext_port)
                pub.publish(
                    "extplant/cell1/ext-mqtt-01/telemetry",
                    json.dumps(
                        {
                            "temperature": 79.5,
                            "vibration": 2.4,
                            "current": 20.0,
                            "rpm": 2600.0,
                        }
                    ),
                    qos=1,
                )

                deadline = time.monotonic() + 4.0
                ingested = False
                while time.monotonic() < deadline:
                    tel = client.get("/api/devices/ext-mqtt-01/telemetry").json()
                    if tel["count"] >= 1:
                        ingested = True
                        break
                    time.sleep(0.05)
                assert ingested, "Telemetry published to external broker was not ingested"

                alerts_resp = client.get("/api/alerts", params={"device_id": "ext-mqtt-01"}).json()
                assert any(a["category"] == "over_temperature" for a in alerts_resp["alerts"])

                # Publish /status frame to derived status topic
                pub.publish(
                    "extplant/cell1/ext-mqtt-01/status",
                    json.dumps({"status": "offline", "message": "外部边缘网关离线"}),
                    qos=1,
                )
                deadline = time.monotonic() + 4.0
                went_offline = False
                while time.monotonic() < deadline:
                    devs = client.get("/api/devices").json()["devices"]
                    row = next(d for d in devs if d["device_id"] == "ext-mqtt-01")
                    assert ext_secret not in json.dumps(row)
                    if row["status"] == "offline":
                        went_offline = True
                        break
                    time.sleep(0.05)
                assert went_offline, "External MQTT /status frame did not update device status"
            finally:
                pub.disconnect()

            # PATCH leaving password empty must preserve existing password
            r_patch_keep = client.patch(
                "/api/devices/ext-mqtt-01",
                json={"name": "外部 Broker 压铸机 01-更新", "mqtt_password": ""},
            )
            assert r_patch_keep.status_code == 200
            assert DeviceItem.model_validate(r_patch_keep.json()).has_mqtt_password is True

            # PATCH with clear_mqtt_password=True clears stored password
            r_patch_clear = client.patch(
                "/api/devices/ext-mqtt-01",
                json={"clear_mqtt_password": True},
            )
            assert r_patch_clear.status_code == 200
            assert DeviceItem.model_validate(r_patch_clear.json()).has_mqtt_password is False

            # Delete device -> external MQTT client is disconnected cleanly
            r_del = client.delete("/api/devices/ext-mqtt-01")
            assert r_del.status_code == 200
            assert app.state.runtime.external_mqtt_manager.get_device_status("ext-mqtt-01") is None

            deadline = time.monotonic() + 3.0
            while ext_broker.client_count > 0 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ext_broker.client_count == 0
    finally:
        ext_broker.stop()


def test_external_mqtt_manager_teardown_order_disconnect_before_loop_stop(tmp_path: Path) -> None:
    call_log: list[str] = []

    class _SpyMqttClient:
        def __init__(self, **_kwargs: Any) -> None:
            self.is_connected = False

        def connect(self, *_args: Any, **_kwargs: Any) -> None:
            self.is_connected = True

        def subscribe(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def disconnect(self, **_kwargs: Any) -> None:
            self.is_connected = False
            call_log.append("disconnect")

        def loop_stop(self, **_kwargs: Any) -> None:
            call_log.append("loop_stop")

    engine = init_db(_sqlite_url(tmp_path / "spy-mqtt.db"))
    session_factory = get_session_factory(engine)
    try:
        with session_factory() as session:
            session.add(
                Device(
                    device_id="spy-dev-01",
                    name="Spy Dev",
                    line_id="line-a",
                    device_type="cnc_machine",
                    protocol="mqtt",
                    mqtt_broker_mode="custom",
                    mqtt_broker_host="127.0.0.1",
                    mqtt_broker_port=1883,
                    mqtt_topic="spy/line-a/spy-dev-01/telemetry",
                    simulator_enabled=False,
                )
            )
            session.commit()

        cfg = Settings(
            _env_file=None,
            allow_private_pull_targets=True,
            local_key_path=str(tmp_path / ".local_key"),
        )
        mgr = ExternalMqttManager(
            session_factory,
            settings=cfg,
            client_factory=lambda **kw: _SpyMqttClient(**kw),
        )
        mgr.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = mgr.get_device_status("spy-dev-01")
            if st is not None and st.status == "connected":
                break
            time.sleep(0.02)
        mgr.stop(timeout=2.0)
        assert call_log == ["disconnect", "loop_stop"]
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 4. HTTP Pull: E2E Ingest, Alerts, SSRF, No-Redirect, >64KiB Truncation & Headers
# ---------------------------------------------------------------------------


def test_sensitive_header_classification_and_sanitization() -> None:
    for sensitive in (
        "Authorization",
        "X-API-Key",
        "Cookie",
        "X-Auth-Token",
        "X-Device-Token",
        "X-Secret-Key",
    ):
        assert is_sensitive_header_name(sensitive) is True
    for safe in ("Accept", "X-Tenant-Id", "X-Request-Id", "User-Agent"):
        assert is_sensitive_header_name(safe) is False

    sanitized = sanitize_headers_for_log(
        {"Authorization": "Bearer topsecret1234", "X-Tenant": "plant-1"}
    )
    assert sanitized["Authorization"] == "[REDACTED]"
    assert sanitized["X-Tenant"] == "plant-1"
    assert mask_header_value("Bearer topsecret1234") == "••••1234"


def test_http_pull_ssrf_blocking_and_dns_rebinding_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = Settings(
        _env_file=None,
        auth_required=False,
        live_telemetry=False,
        embedded_mqtt_broker=False,
        allow_private_pull_targets=False,
        local_key_path=str(tmp_path / ".local_key"),
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "http-pull-ssrf.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        for bad_url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://127.0.0.1:8000/api/health",
            "http://[::1]:8000/api/health",
            "http://10.0.0.1/metrics",
            "http://172.16.0.1/metrics",
            "http://192.168.1.1/metrics",
            "http://[fc00::1]/metrics",
            "http://[fe80::1]/metrics",
            "file:///etc/passwd",
            "ftp://example.com/data.json",
            "https://user:pass@example.com/telemetry",
        ):
            r = client.post(
                "/api/devices",
                json={
                    "device_id": "pull-ssrf-test",
                    "name": "SSRF Target",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "http_pull",
                    "simulator_enabled": False,
                    "http_pull_url": bad_url,
                    "http_pull_interval_sec": 5,
                },
            )
            assert r.status_code == 422, f"Expected 422 for {bad_url}, got {r.status_code}"

        # Reject CR/LF in custom pull headers BEFORE .strip()
        for bad_headers in (
            {"Authorization": "Bearer token\r\nX-Injected: 1"},
            {"X-Test": "value\n"},
            {"X-Bad\r\nHeader": "ok"},
        ):
            r_hdr = client.post(
                "/api/devices",
                json={
                    "device_id": "pull-bad-hdr",
                    "name": "Bad Header",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "http_pull",
                    "simulator_enabled": False,
                    "http_pull_url": "https://example.com/telemetry",
                    "http_pull_headers": bad_headers,
                },
            )
            assert r_hdr.status_code == 422, f"Expected 422 for headers={bad_headers}"

    # DNS Rebinding guard: hostname resolving to cloud metadata or loopback at pull time is blocked
    def _fake_getaddrinfo_metadata(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo_metadata)
    with pytest.raises(SsrfValidationError):
        safe_http_pull_get(
            "http://rebind.example.com/telemetry",
            allow_private_and_loopback=False,
        )

    def _fake_getaddrinfo_loopback(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo_loopback)
    with pytest.raises(SsrfValidationError):
        safe_http_pull_get(
            "http://rebind-local.example.com/telemetry",
            allow_private_and_loopback=False,
        )


def test_http_pull_e2e_ingest_alerts_headers_no_redirect_truncation_and_lifecycle(
    tmp_path: Path,
) -> None:
    received_headers: list[dict[str, str]] = []
    redirect_target_hits = 0

    class _MockDeviceHandler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            nonlocal redirect_target_hits
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            received_headers.append(hdrs)

            if self.path == "/telemetry-flat":
                payload = json.dumps(
                    {
                        "temperature": 88.4,
                        "vibration": 3.2,
                        "current": 22.0,
                        "rpm": 1500.0,
                        "oil_pressure": 5.3,
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if self.path == "/telemetry-wrapped":
                payload = json.dumps(
                    {
                        "code": 0,
                        "data": {
                            "temperature": 61.5,
                            "vibration": 2.1,
                            "current": 19.0,
                            "rpm": 2800.0,
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if self.path == "/redirect-trap":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/secret-target")
                self.end_headers()
                return

            if self.path == "/secret-target":
                redirect_target_hits += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"temperature": 50.0}')
                return

            if self.path == "/oversized":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                # Stream 90 KiB (> 65,536 bytes ceiling)
                chunk = b"A" * 4096
                try:
                    self.wfile.write(b'{"temperature": 50.0, "pad": "')
                    for _ in range(23):
                        self.wfile.write(chunk)
                    self.wfile.write(b'"}')
                except OSError:
                    pass
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDeviceHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    secret_token = "Bearer pull-secret-token-7788"
    try:
        cfg = Settings(
            _env_file=None,
            auth_required=True,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            allow_private_pull_targets=True,
            local_key_path=str(tmp_path / ".local_key"),
        )
        app = create_app(
            db_url=_sqlite_url(tmp_path / "http-pull-e2e.db"),
            settings=cfg,
            mount_frontend=False,
        )

        with TestClient(app) as client:
            admin_h = _login_headers(client, "admin", "admin123")
            viewer_h = _login_headers(client, "viewer", "viewer123")

            r_create = client.post(
                "/api/devices",
                headers=admin_h,
                json={
                    "device_id": "pull-sensor-01",
                    "name": "外网主动拉取网关 01",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "http_pull",
                    "simulator_enabled": True,  # must be coerced to False for http_pull
                    "http_pull_url": f"http://127.0.0.1:{port}/telemetry-flat",
                    "http_pull_interval_sec": 60,
                    "http_pull_headers": {
                        "Authorization": secret_token,
                        "X-Tenant-Id": "plant-alpha",
                    },
                    "temp_threshold": 75.0,
                },
            )
            assert r_create.status_code == 201, r_create.text
            assert secret_token not in r_create.text
            assert "no-store" in r_create.headers.get("cache-control", "").lower()
            created = DeviceCreatedResponse.model_validate(r_create.json())
            assert created.device.protocol == "http_pull"
            assert created.device.simulator_enabled is False
            assert created.device.http_pull_headers["Authorization"] == "••••7788"
            assert created.device.http_pull_headers["X-Tenant-Id"] == "plant-alpha"

            # Viewer cannot trigger pull-now (403)
            r_viewer = client.post("/api/devices/pull-sensor-01/pull-now", headers=viewer_h)
            assert r_viewer.status_code == 403

            # Admin triggers pull-now -> ingests flat payload, triggers alert, auto-discovers oil_pressure
            received_headers.clear()
            r_pull = client.post("/api/devices/pull-sensor-01/pull-now", headers=admin_h)
            assert r_pull.status_code == 200, r_pull.text
            assert "no-store" in r_pull.headers.get("cache-control", "").lower()
            pull_res = HttpPullNowResponse.model_validate(r_pull.json())
            assert pull_res.ok is True
            assert pull_res.status_code == 200
            assert pull_res.is_anomaly is True
            assert (len(pull_res.alerts_created) + len(pull_res.alerts_updated)) >= 1
            assert pull_res.telemetry_record_id is not None and pull_res.telemetry_record_id > 0
            assert any(
                h.get("authorization") == secret_token and h.get("x-tenant-id") == "plant-alpha"
                for h in received_headers
            )
            alerts_pull = client.get(
                "/api/alerts",
                params={"device_id": "pull-sensor-01"},
                headers=admin_h,
            ).json()
            assert any(a["category"] == "over_temperature" for a in alerts_pull["alerts"])
            metrics_pull = client.get(
                "/api/devices/pull-sensor-01/metrics",
                headers=admin_h,
            ).json()
            assert any(m["metric_key"] == "oil_pressure" for m in metrics_pull["items"])

            # PATCH with unchanged masked Authorization + changed X-Tenant-Id preserves real secret
            r_patch = client.patch(
                "/api/devices/pull-sensor-01",
                headers=admin_h,
                json={
                    "http_pull_url": f"http://127.0.0.1:{port}/telemetry-wrapped",
                    "http_pull_headers": {
                        "Authorization": "••••7788",
                        "X-Tenant-Id": "plant-beta",
                    },
                },
            )
            assert r_patch.status_code == 200
            assert secret_token not in r_patch.text

            received_headers.clear()
            r_pull2 = client.post("/api/devices/pull-sensor-01/pull-now", headers=admin_h)
            assert r_pull2.status_code == 200
            pull_res2 = HttpPullNowResponse.model_validate(r_pull2.json())
            assert pull_res2.ok is True
            assert pull_res2.is_anomaly is False
            assert any(
                h.get("authorization") == secret_token and h.get("x-tenant-id") == "plant-beta"
                for h in received_headers
            )

            # Redirect must be blocked (follow_redirects=False), zero hits to redirect target
            client.patch(
                "/api/devices/pull-sensor-01",
                headers=admin_h,
                json={"http_pull_url": f"http://127.0.0.1:{port}/redirect-trap"},
            )
            r_redir = client.post("/api/devices/pull-sensor-01/pull-now", headers=admin_h)
            assert r_redir.status_code == 200
            redir_res = HttpPullNowResponse.model_validate(r_redir.json())
            assert redir_res.ok is False
            assert "重定向" in (redir_res.error or "")
            assert secret_token not in (redir_res.error or "")
            assert redirect_target_hits == 0

            # > 64 KiB streaming response must truncate safely without OOM
            client.patch(
                "/api/devices/pull-sensor-01",
                headers=admin_h,
                json={"http_pull_url": f"http://127.0.0.1:{port}/oversized"},
            )
            r_big = client.post("/api/devices/pull-sensor-01/pull-now", headers=admin_h)
            assert r_big.status_code == 200
            big_res = HttpPullNowResponse.model_validate(r_big.json())
            assert big_res.ok is False
            assert big_res.truncated is True
            assert "65536" in (big_res.error or "")

            # Delete device clears poller status cleanly
            assert client.delete("/api/devices/pull-sensor-01", headers=admin_h).status_code == 200
            assert app.state.runtime.http_pull_poller.get_device_status("pull-sensor-01") is None

        # After TestClient exit (lifespan shutdown), background managers must be stopped
        assert app.state.runtime.http_pull_poller.is_running is False
        assert app.state.runtime.external_mqtt_manager.is_running is False
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 5. Security Review Regression Suite (P1-1..P1-4 & P2-2)
# ---------------------------------------------------------------------------


def test_p1_1_ssrf_blocks_cgnat_ipv4_mapped_sixtofour_and_teredo(tmp_path: Path) -> None:
    # Teredo address 2001:0:4136:e378:8000:63bf:5601:5601 embeds client IPv4 169.254.169.254
    teredo_metadata = "2001:0:4136:e378:8000:63bf:5601:5601"
    # Teredo address 2001:0:4136:e378:8000:63bf:9bbf:fffe embeds client IPv4 100.64.0.1
    teredo_cgnat = "2001:0:4136:e378:8000:63bf:9bbf:fffe"

    # Default policy (allow_private_and_loopback=False): block CGNAT, mapped, 6to4, Teredo
    blocked_default_hosts = (
        "100.64.0.1",
        "100.127.255.254",
        "100.100.100.200",
        "::ffff:100.64.0.1",
        "2002:a9fe:a9fe::1",
        "2002:6440:0001::1",
        teredo_metadata,
        teredo_cgnat,
    )
    for host in blocked_default_hosts:
        url_host = f"[{host}]" if ":" in host else host
        with pytest.raises(SsrfValidationError):
            validate_safe_http_url(
                f"http://{url_host}/metrics",
                allow_private_and_loopback=False,
                resolve_dns=False,
            )
        with pytest.raises(SsrfValidationError):
            validate_safe_network_target(
                host,
                1883,
                allow_private_and_loopback=False,
                resolve_dns=False,
            )

    # Even with allow_private_and_loopback=True, cloud metadata & embedded metadata stay ALWAYS blocked
    for always_blocked in ("100.100.100.200", "2002:a9fe:a9fe::1", teredo_metadata):
        url_host = f"[{always_blocked}]" if ":" in always_blocked else always_blocked
        with pytest.raises(SsrfValidationError):
            validate_safe_http_url(
                f"http://{url_host}/latest/meta-data/",
                allow_private_and_loopback=True,
                resolve_dns=False,
            )
        with pytest.raises(SsrfValidationError):
            validate_safe_network_target(
                always_blocked,
                1883,
                allow_private_and_loopback=True,
                resolve_dns=False,
            )

    # API-level 422 enforcement for both HTTP Pull and External MQTT
    cfg = Settings(
        _env_file=None,
        auth_required=False,
        live_telemetry=False,
        embedded_mqtt_broker=False,
        allow_private_pull_targets=False,
        local_key_path=str(tmp_path / ".local_key"),
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1-1-ssrf.db"),
        settings=cfg,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        for host in ("100.64.0.1", "100.127.255.254", "::ffff:100.64.0.1", "2002:a9fe:a9fe::1"):
            url_host = f"[{host}]" if ":" in host else host
            r_pull = client.post(
                "/api/devices",
                json={
                    "device_id": "p1-1-pull",
                    "name": "CGNAT Pull",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "http_pull",
                    "simulator_enabled": False,
                    "http_pull_url": f"http://{url_host}/telemetry",
                },
            )
            assert r_pull.status_code == 422, f"HTTP Pull must reject {host}"

            r_mqtt = client.post(
                "/api/devices",
                json={
                    "device_id": "p1-1-mqtt",
                    "name": "CGNAT MQTT",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "mqtt_broker_mode": "custom",
                    "mqtt_broker_host": host,
                    "mqtt_broker_port": 1883,
                },
            )
            assert r_mqtt.status_code == 422, f"External MQTT must reject {host}"


def test_p1_2_ipv6_loopback_and_dual_stack_localhost_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _dual_stack_localhost(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 8080, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8080)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _dual_stack_localhost)

    # allow_private_and_loopback=False -> block [::1] and dual-stack localhost
    with pytest.raises(SsrfValidationError):
        validate_safe_http_url("http://[::1]:8080/metrics", allow_private_and_loopback=False)
    with pytest.raises(SsrfValidationError):
        validate_safe_http_url("http://localhost:8080/metrics", allow_private_and_loopback=False)
    with pytest.raises(SsrfValidationError):
        validate_safe_network_target("localhost", 1883, allow_private_and_loopback=False)

    # allow_private_and_loopback=True -> allow [::1] and dual-stack localhost (even on Python 3.12)
    assert (
        validate_safe_http_url("http://[::1]:8080/metrics", allow_private_and_loopback=True)
        == "http://[::1]:8080/metrics"
    )
    assert (
        validate_safe_http_url("http://localhost:8080/metrics", allow_private_and_loopback=True)
        == "http://localhost:8080/metrics"
    )
    ips = validate_safe_network_target("localhost", 1883, allow_private_and_loopback=True)
    assert "::1" in ips and "127.0.0.1" in ips

    # Unspecified, link-local, cloud metadata, and other reserved IPv6 stay ALWAYS blocked
    for always_blocked_v6 in ("::", "fe80::1", "fd00:ec2::254", "100::1"):
        with pytest.raises(SsrfValidationError):
            validate_safe_http_url(
                f"http://[{always_blocked_v6}]/x",
                allow_private_and_loopback=True,
                resolve_dns=False,
            )


def test_p1_3_telemetry_mcp_blocks_mqtt_password_and_http_pull_headers_both_layers(
    tmp_path: Path,
) -> None:
    # Layer 1: lexical SQL guardrail in contracts/mcp_tools.py
    blocked_lexical_queries = (
        "SELECT mqtt_password FROM devices LIMIT 5",
        "SELECT http_pull_headers_json FROM devices LIMIT 5",
        'SELECT "mqtt_password" FROM devices LIMIT 5',
        "SELECT `http_pull_headers_json` FROM devices LIMIT 5",
        "SELECT [mqtt_password] FROM devices LIMIT 5",
        "SELECT device_id FROM devices WHERE mqtt_password IS NOT NULL LIMIT 5",
    )
    for sql in blocked_lexical_queries:
        with pytest.raises(SqlGuardrailError):
            validate_readonly_sql(sql)

    # Layer 2: SQLite runtime authorizer in telemetry_mcp.py (including SELECT * and raw SQLite check)
    db_file = tmp_path / "p1-3-sql.db"
    engine = init_db(_sqlite_url(db_file))
    session_factory = get_session_factory(engine)
    try:
        with session_factory() as session:
            session.add(
                Device(
                    device_id="secret-dev-01",
                    name="Secret Dev",
                    line_id="line-a",
                    device_type="cnc_machine",
                    protocol="http_pull",
                    mqtt_password="enc:v1:never-leak-me",
                    http_pull_url="https://example.com/data",
                    http_pull_headers_json='{"Authorization":"enc:v1:never-leak-hdr"}',
                    simulator_enabled=False,
                )
            )
            session.commit()

        # Full execute_readonly_sql blocks SELECT * (via SQLite authorizer) and explicit columns (lexical)
        with pytest.raises(sqlite3.DatabaseError, match="prohibited"):
            execute_readonly_sql(db_file, "SELECT * FROM devices LIMIT 5")
        with pytest.raises(SqlGuardrailError):
            execute_readonly_sql(db_file, "SELECT device_id, mqtt_password FROM devices LIMIT 5")
        with pytest.raises(SqlGuardrailError):
            execute_readonly_sql(
                db_file, "SELECT device_id, http_pull_headers_json FROM devices LIMIT 5"
            )

        # Direct SQLite authorizer layer test (even bypassing lexical validation)
        conn = open_readonly_sqlite_connection(db_file)
        try:
            for raw_sql in (
                "SELECT * FROM devices LIMIT 5",
                "SELECT mqtt_password FROM devices LIMIT 5",
                "SELECT http_pull_headers_json FROM devices LIMIT 5",
                'SELECT "mqtt_password" FROM devices LIMIT 5',
                "SELECT [http_pull_headers_json] FROM devices LIMIT 5",
                "SELECT device_id FROM devices WHERE mqtt_password IS NOT NULL LIMIT 5",
                "SELECT device_id FROM devices WHERE http_pull_headers_json != '{}' LIMIT 5",
            ):
                with pytest.raises(sqlite3.DatabaseError, match="prohibited|not authorized"):
                    conn.execute(raw_sql)
        finally:
            conn.close()

        # Safe non-secret columns remain readable
        safe_rows = execute_readonly_sql(
            db_file,
            "SELECT device_id, protocol, mqtt_broker_mode FROM devices WHERE device_id = 'secret-dev-01' LIMIT 5",
        )
        assert len(safe_rows) == 1
        assert safe_rows[0]["device_id"] == "secret-dev-01"
        assert safe_rows[0]["protocol"] == "http_pull"
    finally:
        engine.dispose()


def test_p1_4_uniform_header_encryption_literal_prefix_and_fail_closed_patch(
    tmp_path: Path,
) -> None:
    received: list[dict[str, str]] = []

    class _EchoHeaderHandler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            received.append({k.lower(): v for k, v in self.headers.items()})
            body = json.dumps(
                {"temperature": 55.0, "vibration": 2.0, "current": 15.0, "rpm": 2800.0}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoHeaderHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    db_file = tmp_path / "p1-4-headers.db"
    real_auth = "Bearer ultra-secret-4242"
    literal_tag = "enc:v1:literal"
    try:
        cfg_key1 = Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            allow_private_pull_targets=True,
            secret_key="master-key-version-one",
        )
        app1 = create_app(db_url=_sqlite_url(db_file), settings=cfg_key1, mount_frontend=False)
        with TestClient(app1) as client:
            r_create = client.post(
                "/api/devices",
                json={
                    "device_id": "hdr-enc-01",
                    "name": "全加密请求头设备",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "http_pull",
                    "simulator_enabled": False,
                    "http_pull_url": f"http://127.0.0.1:{port}/data",
                    "http_pull_interval_sec": 60,
                    "http_pull_headers": {
                        "Authorization": real_auth,
                        "X-Tag": literal_tag,
                    },
                },
            )
            assert r_create.status_code == 201, r_create.text
            created = DeviceCreatedResponse.model_validate(r_create.json())
            assert created.device.http_pull_headers["Authorization"] == "••••4242"
            assert created.device.http_pull_headers["X-Tag"] == literal_tag

            # Verify BOTH headers are encrypted in DB (no plaintext literal collision)
            with app1.state.runtime.session_factory() as session:
                db_row = session.scalar(select(Device).where(Device.device_id == "hdr-enc-01"))
                assert db_row is not None
                stored_raw = db_row.http_pull_headers_json
                stored_dict = json.loads(stored_raw)
                assert stored_dict["Authorization"].startswith("enc:v1:")
                assert stored_dict["X-Tag"].startswith("enc:v1:")
                assert stored_dict["X-Tag"] != literal_tag

            # Pull sends exact literal X-Tag and real Authorization
            received.clear()
            r_pull = client.post("/api/devices/hdr-enc-01/pull-now")
            assert r_pull.status_code == 200
            assert r_pull.json()["ok"] is True
            assert any(
                h.get("x-tag") == literal_tag and h.get("authorization") == real_auth
                for h in received
            )

            # PATCH keeping literal X-Tag & masked Authorization preserves real secret
            r_patch_ok = client.patch(
                "/api/devices/hdr-enc-01",
                json={
                    "http_pull_headers": {
                        "Authorization": "••••4242",
                        "X-Tag": literal_tag,
                    }
                },
            )
            assert r_patch_ok.status_code == 200
            received.clear()
            r_pull2 = client.post("/api/devices/hdr-enc-01/pull-now")
            assert r_pull2.json()["ok"] is True
            assert any(
                h.get("x-tag") == literal_tag and h.get("authorization") == real_auth
                for h in received
            )

            with app1.state.runtime.session_factory() as session:
                db_row_before = session.scalar(
                    select(Device).where(Device.device_id == "hdr-enc-01")
                )
                assert db_row_before is not None
                ciphertext_before = db_row_before.http_pull_headers_json

        # Restart app with DIFFERENT master key -> PATCH with masked placeholder MUST fail closed (409)
        cfg_key2 = Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            embedded_mqtt_broker=False,
            allow_private_pull_targets=True,
            secret_key="master-key-version-two",
        )
        app2 = create_app(db_url=_sqlite_url(db_file), settings=cfg_key2, mount_frontend=False)
        with TestClient(app2) as client2:
            r_fail = client2.patch(
                "/api/devices/hdr-enc-01",
                json={
                    "http_pull_headers": {
                        "Authorization": "••••",
                        "X-Tag": "new-tag",
                    }
                },
            )
            assert r_fail.status_code == 409, r_fail.text
            assert r_fail.json()["error_code"] == "CREDENTIAL_DECRYPT_FAILED"

            # Stored ciphertext in DB must remain 100% untouched
            with app2.state.runtime.session_factory() as session:
                db_row_after = session.scalar(
                    select(Device).where(Device.device_id == "hdr-enc-01")
                )
                assert db_row_after is not None
                assert db_row_after.http_pull_headers_json == ciphertext_before
    finally:
        server.shutdown()
        server.server_close()


def test_p2_2_http_pull_slow_drip_deadline_and_concurrent_delete_cleanup(
    tmp_path: Path,
) -> None:
    class _SlowDripHandler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(b'{"temperature": 50.0, "pad": "')
                self.wfile.flush()
                # Trickle 1 byte every 0.12s (> total 0.4s budget)
                for _ in range(12):
                    time.sleep(0.12)
                    self.wfile.write(b"a")
                    self.wfile.flush()
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowDripHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            safe_http_pull_get(
                f"http://127.0.0.1:{port}/drip",
                allow_private_and_loopback=True,
                connect_timeout=1.0,
                read_timeout=0.4,
            )
        elapsed = time.monotonic() - t0
        assert elapsed < 1.2, f"Slow-drip read did not respect wall-clock deadline ({elapsed:.2f}s)"
    finally:
        server.shutdown()
        server.server_close()

    # Concurrent deletion mid-pull must raise LookupError and leave zero orphan poller status
    engine = init_db(_sqlite_url(tmp_path / "p2-2-delete.db"))
    session_factory = get_session_factory(engine)
    try:
        class _DeleteMidPullHandler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *_args: Any) -> None:
                return None

            def do_GET(self) -> None:
                # Delete the device right before returning valid telemetry
                with session_factory() as s:
                    dev = s.scalar(select(Device).where(Device.device_id == "ephemeral-pull"))
                    if dev is not None:
                        s.delete(dev)
                        s.commit()
                body = b'{"temperature": 55.0, "vibration": 2.0, "current": 15.0, "rpm": 2800.0}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        del_server = ThreadingHTTPServer(("127.0.0.1", 0), _DeleteMidPullHandler)
        del_port = del_server.server_address[1]
        del_thread = threading.Thread(target=del_server.serve_forever, daemon=True)
        del_thread.start()
        try:
            with session_factory() as session:
                session.add(
                    Device(
                        device_id="ephemeral-pull",
                        name="Ephemeral Pull",
                        line_id="line-a",
                        device_type="cnc_machine",
                        protocol="http_pull",
                        http_pull_url=f"http://127.0.0.1:{del_port}/data",
                        http_pull_interval_sec=60,
                        simulator_enabled=False,
                    )
                )
                session.commit()

            cfg = Settings(_env_file=None, allow_private_pull_targets=True)
            poller = HttpPullPoller(session_factory, settings=cfg)
            with pytest.raises(LookupError):
                poller.pull_device_once("ephemeral-pull")
            assert poller.get_device_status("ephemeral-pull") is None
        finally:
            del_server.shutdown()
            del_server.server_close()
    finally:
        engine.dispose()
