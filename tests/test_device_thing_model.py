"""Comprehensive E2E & red-team tests for IIoT custom device thing-model metrics (PR #21)."""

from __future__ import annotations

import json
import math
import socket
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, inspect, select, text

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AlertSeverity,
    ApiErrorResponse,
    CollaborationResponse,
    DeviceCreatedResponse,
    DeviceMetricDeleteResponse,
    DeviceMetricItem,
    DeviceMetricListResponse,
    HttpTelemetryIngestResponse,
    LoginResponse,
    SqlGuardrailError,
    TelemetryPayload,
)
from ind_ops_mas.db import (
    Alert,
    AuditLog,
    Device,
    DeviceMetric,
    TelemetryRecord,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mcp_servers import TelemetryMcpService, execute_readonly_sql
from ind_ops_mas.mqtt import MqttTelemetryIngestor, SimpleMqttClient
from ind_ops_mas.thing_model import MAX_CUSTOM_METRICS_PER_DEVICE


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _login_headers(
    client: TestClient,
    username: str,
    password: str,
) -> tuple[dict[str, str], LoginResponse]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}, parsed


# ---------------------------------------------------------------------------
# 1. Dual-Channel Auto-Discovery E2E (HTTP Push + Real TCP MQTT 3.1.1)
# ---------------------------------------------------------------------------


def test_dual_channel_http_and_mqtt_auto_discovery_and_telemetry_extra_roundtrip(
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
        db_url=_sqlite_url(tmp_path / "thing_model_discovery.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # Create one HTTP device and one MQTT device
        http_dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "tm-http-01",
                "name": "液压试验台 HTTP 节点",
                "line_id": "line-a",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert http_dev_resp.status_code == 201, http_dev_resp.text
        http_created = DeviceCreatedResponse.model_validate(http_dev_resp.json())
        http_token = http_created.ingest_token

        mqtt_dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "tm-mqtt-01",
                "name": "空压机 MQTT 节点",
                "line_id": "line-b",
                "device_type": "air_compressor",
                "protocol": "mqtt",
                "simulator_enabled": False,
            },
        )
        assert mqtt_dev_resp.status_code == 201, mqtt_dev_resp.text

        # Baseline GET /metrics returns 4 built-in core metrics seamlessly
        base_metrics = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/tm-http-01/metrics").json()
        )
        assert base_metrics.total == 4
        assert base_metrics.builtin_count == 4
        assert base_metrics.custom_count == 0
        assert base_metrics.discovered_count == 0
        assert [m.metric_key for m in base_metrics.items] == [
            "temperature",
            "vibration",
            "current",
            "rpm",
        ]
        assert all(m.is_builtin and m.visible for m in base_metrics.items)

        # Track A (HTTP): push extra dict + top-level unknown numeric field + ignored bool/forbidden keys
        push_resp = client.post(
            "/api/ingest/http/tm-http-01",
            json={
                "temperature": 58.2,
                "vibration": 2.1,
                "current": 16.4,
                "rpm": 1750.0,
                "voltage": 381.5,
                "extra": {
                    "oil_pressure": 18.6,
                    "humidity": 52.0,
                    "pump_flag": True,
                    "__proto__": 99.9,
                    "constructor": 88.8,
                    "../bad": 77.7,
                    "note": "normal",
                },
            },
            headers={"X-Device-Token": http_token},
        )
        assert push_resp.status_code == 200, push_resp.text
        ingested = HttpTelemetryIngestResponse.model_validate(push_resp.json())
        assert ingested.is_anomaly is False

        # Verify GET /api/devices/tm-http-01/metrics auto-discovered valid numeric fields only
        http_metrics = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/tm-http-01/metrics").json()
        )
        assert http_metrics.total == 7
        assert http_metrics.builtin_count == 4
        assert http_metrics.discovered_count == 3
        by_key = {m.metric_key: m for m in http_metrics.items}
        assert by_key["oil_pressure"].source == "discovered"
        assert by_key["oil_pressure"].display_name == "液压油压"
        assert by_key["oil_pressure"].last_value == 18.6
        assert by_key["oil_pressure"].last_seen_at is not None
        assert by_key["oil_pressure"].visible is True
        assert by_key["humidity"].display_name == "湿度"
        assert by_key["humidity"].last_value == 52.0
        assert by_key["voltage"].display_name == "电压"
        assert by_key["voltage"].last_value == 381.5
        assert by_key["temperature"].last_value == 58.2
        assert "pump_flag" not in by_key
        assert "__proto__" not in by_key
        assert "constructor" not in by_key
        assert "../bad" not in by_key

        # Verify pure custom-metric HTTP push (without core 4 fields) also works cleanly
        custom_only_resp = client.post(
            "/api/ingest/http/tm-http-01",
            json={"oil_pressure": 16.4, "custom_sensor_x": 4.25},
            headers={"X-Device-Token": http_token},
        )
        assert custom_only_resp.status_code == 200, custom_only_resp.text
        assert custom_only_resp.json()["is_anomaly"] is False

        # Verify GET /api/devices/tm-http-01/telemetry exposes full parsed `extra` dicts
        tel_resp = client.get("/api/devices/tm-http-01/telemetry").json()
        assert tel_resp["count"] == 2
        assert tel_resp["records"][0]["extra"] == {
            "humidity": 52.0,
            "oil_pressure": 18.6,
            "voltage": 381.5,
        }
        assert tel_resp["records"][1]["extra"] == {
            "custom_sensor_x": 4.25,
            "oil_pressure": 16.4,
        }

        # Prettified Title Case fallback for non-dictionary keys
        http_metrics_after = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/tm-http-01/metrics").json()
        )
        custom_x = next(m for m in http_metrics_after.items if m.metric_key == "custom_sensor_x")
        assert custom_x.display_name == "Custom Sensor X"
        assert custom_x.source == "discovered"

        # Track A (Real TCP MQTT 3.1.1): publish JSON with extra + top-level unknown numeric key
        pub = SimpleMqttClient(client_id="mqtt-thing-model-tester")
        try:
            pub.connect("127.0.0.1", mqtt_port)
            pub.publish(
                "factory/line-b/tm-mqtt-01/telemetry",
                json.dumps(
                    {
                        "temperature": 66.0,
                        "vibration": 3.1,
                        "current": 28.0,
                        "rpm": 2950.0,
                        "flow_rate": 120.5,
                        "extra": {
                            "oil_pressure": 11.8,
                            "humidity": 46.5,
                            "ignored_bool": False,
                            "prototype": 12.0,
                        },
                    }
                ),
                qos=1,
            )
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                tel_m = client.get("/api/devices/tm-mqtt-01/telemetry").json()
                if tel_m["count"] >= 1:
                    break
                time.sleep(0.05)

            tel_m = client.get("/api/devices/tm-mqtt-01/telemetry").json()
            assert tel_m["count"] == 1
            assert tel_m["records"][0]["extra"] == {
                "flow_rate": 120.5,
                "humidity": 46.5,
                "oil_pressure": 11.8,
            }

            mqtt_metrics = DeviceMetricListResponse.model_validate(
                client.get("/api/devices/tm-mqtt-01/metrics").json()
            )
            m_by_key = {m.metric_key: m for m in mqtt_metrics.items}
            assert m_by_key["oil_pressure"].source == "discovered"
            assert m_by_key["oil_pressure"].last_value == 11.8
            assert m_by_key["humidity"].display_name == "湿度"
            assert m_by_key["flow_rate"].display_name == "流量"
            assert "ignored_bool" not in m_by_key
            assert "prototype" not in m_by_key
        finally:
            pub.disconnect()


# ---------------------------------------------------------------------------
# 2. Custom Threshold Alerting, Recovery, Builtin Sync & AI/MCP Diagnostics E2E
# ---------------------------------------------------------------------------


def test_custom_metric_threshold_alerts_recovery_builtin_sync_and_ai_mcp_detection(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_alerts_ai.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # Create clean HTTP device for threshold alert testing
        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "hyd-press-01",
                "name": "精密液压压机 01",
                "line_id": "line-a",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=admin_hdrs,
        )
        assert dev_resp.status_code == 201, dev_resp.text
        dev_token = dev_resp.json()["ingest_token"]

        # 1. Push initial frame to auto-discover `oil_pressure`
        r0 = client.post(
            "/api/ingest/http/hyd-press-01",
            json={
                "temperature": 55.0,
                "vibration": 2.0,
                "current": 15.0,
                "rpm": 1750.0,
                "extra": {"oil_pressure": 12.0},
            },
            headers={"X-Device-Token": dev_token},
        )
        assert r0.status_code == 200
        assert r0.json()["is_anomaly"] is False

        # 2. Admin configures `oil_pressure` unit & thresholds (min=5.0, max=15.0) -> promoted to custom
        patch_oil = client.patch(
            "/api/devices/hyd-press-01/metrics/oil_pressure",
            json={
                "display_name": "主油路液压油压",
                "unit": "MPa",
                "min_threshold": 5.0,
                "max_threshold": 15.0,
                "precision": 1,
            },
            headers=admin_hdrs,
        )
        assert patch_oil.status_code == 200, patch_oil.text
        oil_item = DeviceMetricItem.model_validate(patch_oil.json())
        assert oil_item.source == "custom"
        assert oil_item.display_name == "主油路液压油压"
        assert oil_item.unit == "MPa"
        assert oil_item.min_threshold == 5.0
        assert oil_item.max_threshold == 15.0

        # 3. Admin also creates a brand-new custom metric `coolant_flow` via POST (201)
        create_flow = client.post(
            "/api/devices/hyd-press-01/metrics",
            json={
                "metric_key": "coolant_flow",
                "display_name": "冷却液流量",
                "unit": "L/min",
                "min_threshold": 8.0,
                "max_threshold": 30.0,
                "precision": 1,
                "visible": True,
                "sort_order": 110,
            },
            headers=admin_hdrs,
        )
        assert create_flow.status_code == 201, create_flow.text
        assert DeviceMetricItem.model_validate(create_flow.json()).source == "custom"

        # 4. Push oil_pressure=18.6 (> 15.0) -> triggers `custom_oil_pressure` alert & health drop
        r_breach = client.post(
            "/api/ingest/http/hyd-press-01",
            json={
                "temperature": 56.0,
                "vibration": 2.1,
                "current": 15.5,
                "rpm": 1750.0,
                "extra": {"oil_pressure": 18.6, "coolant_flow": 14.2},
            },
            headers={"X-Device-Token": dev_token},
        )
        assert r_breach.status_code == 200, r_breach.text
        breach_data = HttpTelemetryIngestResponse.model_validate(r_breach.json())
        assert breach_data.is_anomaly is True
        assert breach_data.health_score < 80.0
        assert len(breach_data.alerts_created) == 1
        alert_id = breach_data.alerts_created[0]

        # Pushing another over-limit reading deduplicates in-place on (device_id, custom_oil_pressure)
        r_breach2 = client.post(
            "/api/ingest/http/hyd-press-01",
            json={
                "temperature": 56.0,
                "vibration": 2.1,
                "current": 15.5,
                "rpm": 1750.0,
                "extra": {"oil_pressure": 19.2, "coolant_flow": 14.2},
            },
            headers={"X-Device-Token": dev_token},
        )
        assert r_breach2.status_code == 200
        breach_data2 = HttpTelemetryIngestResponse.model_validate(r_breach2.json())
        assert breach_data2.alerts_created == []
        assert breach_data2.alerts_updated == [alert_id]

        with app.state.runtime.session_factory() as session:
            alert_row = session.scalar(select(Alert).where(Alert.alert_id == alert_id))
            assert alert_row is not None
            assert alert_row.category == "custom_oil_pressure"
            assert alert_row.severity == AlertSeverity.CRITICAL.value
            assert "主油路液压油压" in alert_row.message
            assert "19.2" in alert_row.message
            assert "MPa" in alert_row.message
            assert "15.0" in alert_row.message

        # 5. Verify telemetry-mcp get_device_telemetry & detect_device_anomaly see the custom breach!
        mcp_svc = TelemetryMcpService(app.state.runtime.session_factory)
        mcp_tel = mcp_svc.get_device_telemetry({"device_id": "hyd-press-01", "limit": 5})
        assert mcp_tel.records[0].extra["oil_pressure"] == 19.2
        assert mcp_tel.records[0].extra["coolant_flow"] == 14.2

        mcp_det = mcp_svc.detect_device_anomaly({"device_id": "hyd-press-01", "window_size": 5})
        assert mcp_det.is_anomaly is True
        assert mcp_det.severity == AlertSeverity.CRITICAL
        oil_finding = next(f for f in mcp_det.findings if f.metric == "oil_pressure")
        assert oil_finding.exceeded is True
        assert oil_finding.current_value == 19.2
        assert oil_finding.threshold == 15.0
        assert oil_finding.display_name == "主油路液压油压"
        assert oil_finding.unit == "MPa"
        assert "主油路液压油压" in mcp_det.summary

        # Multi-agent offline collaboration sees the custom metric breach in diagnosis!
        collab_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "诊断 hyd-press-01 液压油压异常原因",
                "device_id": "hyd-press-01",
                "mode": "offline_rule",
            },
            headers=admin_hdrs,
        )
        assert collab_resp.status_code == 200, collab_resp.text
        collab = CollaborationResponse.model_validate(collab_resp.json())
        assert "主油路液压油压" in collab.final_answer or "oil_pressure" in collab.final_answer

        # 6. Push lower-bound breach (oil_pressure=3.2 < 5.0)
        r_low = client.post(
            "/api/ingest/http/hyd-press-01",
            json={
                "temperature": 55.0,
                "vibration": 2.0,
                "current": 15.0,
                "rpm": 1750.0,
                "extra": {"oil_pressure": 3.2, "coolant_flow": 14.0},
            },
            headers={"X-Device-Token": dev_token},
        )
        assert r_low.status_code == 200
        assert r_low.json()["is_anomaly"] is True
        mcp_low = mcp_svc.detect_device_anomaly({"device_id": "hyd-press-01", "window_size": 5})
        assert mcp_low.is_anomaly is True
        oil_low_f = next(f for f in mcp_low.findings if f.metric == "oil_pressure")
        assert oil_low_f.exceeded is True
        assert oil_low_f.threshold == 5.0

        # 7. Push normal reading (oil_pressure=12.0) -> recovers to normal!
        r_norm = client.post(
            "/api/ingest/http/hyd-press-01",
            json={
                "temperature": 55.0,
                "vibration": 2.0,
                "current": 15.0,
                "rpm": 1750.0,
                "extra": {"oil_pressure": 12.0, "coolant_flow": 14.0},
            },
            headers={"X-Device-Token": dev_token},
        )
        assert r_norm.status_code == 200
        assert r_norm.json()["is_anomaly"] is False
        assert r_norm.json()["health_score"] == 100.0

        mcp_ok = mcp_svc.detect_device_anomaly({"device_id": "hyd-press-01", "window_size": 5})
        assert mcp_ok.is_anomaly is False
        assert mcp_ok.severity == AlertSeverity.INFO
        oil_ok_f = next(f for f in mcp_ok.findings if f.metric == "oil_pressure")
        assert oil_ok_f.exceeded is False
        assert oil_ok_f.current_value == 12.0

        # 8. Builtin metric visibility & threshold single-source-of-truth sync with `devices` table
        patch_rpm = client.patch(
            "/api/devices/hyd-press-01/metrics/rpm",
            json={
                "visible": False,
                "min_threshold": 900.0,
                "max_threshold": 2400.0,
            },
            headers=admin_hdrs,
        )
        assert patch_rpm.status_code == 200, patch_rpm.text
        rpm_item = DeviceMetricItem.model_validate(patch_rpm.json())
        assert rpm_item.is_builtin is True
        assert rpm_item.visible is False
        assert rpm_item.min_threshold == 900.0
        assert rpm_item.max_threshold == 2400.0

        patch_temp = client.patch(
            "/api/devices/hyd-press-01/metrics/temperature",
            json={"max_threshold": 82.5, "display_name": "主油箱温度"},
            headers=admin_hdrs,
        )
        assert patch_temp.status_code == 200, patch_temp.text

        with app.state.runtime.session_factory() as session:
            dev_row = session.scalar(select(Device).where(Device.device_id == "hyd-press-01"))
            assert dev_row is not None
            assert dev_row.temp_threshold == 82.5
            assert dev_row.rpm_min_threshold == 900.0
            assert dev_row.rpm_max_threshold == 2400.0

        # Clearing a custom threshold explicitly to null via PATCH works
        clear_thresh = client.patch(
            "/api/devices/hyd-press-01/metrics/coolant_flow",
            json={"min_threshold": None, "max_threshold": None},
            headers=admin_hdrs,
        )
        assert clear_thresh.status_code == 200
        assert clear_thresh.json()["min_threshold"] is None
        assert clear_thresh.json()["max_threshold"] is None

        # Deleting a custom metric succeeds (200)
        del_flow = client.delete(
            "/api/devices/hyd-press-01/metrics/coolant_flow",
            headers=admin_hdrs,
        )
        assert del_flow.status_code == 200
        deleted = DeviceMetricDeleteResponse.model_validate(del_flow.json())
        assert deleted.deleted_metric_key == "coolant_flow"


# ---------------------------------------------------------------------------
# 3. Security Red-Team Suite: Key Injection, DoS Cap, RBAC Matrix, Audit & SQL Guardrail
# ---------------------------------------------------------------------------


def test_red_team_invalid_keys_nan_inf_range_and_dos_auto_discovery_cap(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_redteam.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # 1. Reject prototype keys, traversal keys, NUL bytes, bad regex, bools, and min >= max
        bad_create_payloads = [
            {"metric_key": "__proto__", "display_name": "Proto"},
            {"metric_key": "constructor", "display_name": "Ctor"},
            {"metric_key": "prototype", "display_name": "Prototype"},
            {"metric_key": "../bad", "display_name": "Traversal"},
            {"metric_key": "BadUpper", "display_name": "Uppercase"},
            {"metric_key": "a", "display_name": "Too Short"},
            {"metric_key": "oil\x00pressure", "display_name": "NUL Key"},
            {"metric_key": "valid_key", "display_name": "Bad\x00Name"},
            {"metric_key": "valid_key", "display_name": "Valid", "unit": "MPa\x00"},
            {"metric_key": "valid_key", "display_name": "Valid", "min_threshold": 20.0, "max_threshold": 10.0},
            {"metric_key": "valid_key", "display_name": "Valid", "min_threshold": 15.0, "max_threshold": 15.0},
            {"metric_key": "valid_key", "display_name": "Valid", "max_threshold": True},
            {"metric_key": "valid_key", "display_name": "Valid", "precision": True},
            {"metric_key": "valid_key", "display_name": "Valid", "precision": 4},
        ]
        for bad_body in bad_create_payloads:
            r = client.post("/api/devices/cnc-01/metrics", json=bad_body, headers=admin_hdrs)
            assert r.status_code == 422, f"Expected 422 for {bad_body!r}, got {r.status_code}: {r.text}"

        # Raw JSON NaN / Inf MUST be rejected (422)
        for raw_json in (
            '{"metric_key": "nan_metric", "display_name": "NaN", "max_threshold": NaN}',
            '{"metric_key": "inf_metric", "display_name": "Inf", "max_threshold": Infinity}',
            '{"metric_key": "ninf_metric", "display_name": "NegInf", "min_threshold": -Infinity}',
        ):
            r = client.post(
                "/api/devices/cnc-01/metrics",
                content=raw_json.encode("utf-8"),
                headers={**admin_hdrs, "Content-Type": "application/json"},
            )
            assert r.status_code == 422, f"Expected 422 for raw JSON {raw_json}"

        # PATCH with prototype keys in URL returns 422
        for bad_key in ("__proto__", "constructor", "prototype"):
            r = client.patch(
                f"/api/devices/cnc-01/metrics/{bad_key}",
                json={"display_name": "Injected"},
                headers=admin_hdrs,
            )
            assert r.status_code == 422

        # Builtin core metric allows clearing max_threshold to None via PATCH /metrics
        # while rejecting out-of-range or inverted min >= max with 422
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/temperature",
                json={"min_threshold": 90.0, "max_threshold": 75.0},
                headers=admin_hdrs,
            ).status_code
            == 422
        )
        clear_temp_max = client.patch(
            "/api/devices/cnc-01/metrics/temperature",
            json={"max_threshold": None},
            headers=admin_hdrs,
        )
        assert clear_temp_max.status_code == 200
        assert clear_temp_max.json()["max_threshold"] is None
        # Restore cnc-01 temperature max_threshold for subsequent tests
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/temperature",
                json={"max_threshold": 75.0},
                headers=admin_hdrs,
            ).status_code
            == 200
        )

        # 2. Auto-discovery DoS cap: pushing 35 unknown numeric keys creates <= 24 rows, no 500!
        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "dos-cap-01",
                "name": "防刷表压测节点",
                "line_id": "line-a",
                "device_type": "edge_sensor",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=admin_hdrs,
        )
        assert dev_resp.status_code == 201
        tok = dev_resp.json()["ingest_token"]

        flood_extra = {f"sensor_ch_{idx:02d}": float(idx) + 0.5 for idx in range(35)}
        flood_resp = client.post(
            "/api/ingest/http/dos-cap-01",
            json={
                "temperature": 45.0,
                "vibration": 1.2,
                "current": 10.0,
                "rpm": 1200.0,
                "extra": flood_extra,
            },
            headers={"X-Device-Token": tok},
        )
        assert flood_resp.status_code == 200, flood_resp.text

        with app.state.runtime.session_factory() as session:
            non_builtin_cnt = session.scalar(
                select(func.count(DeviceMetric.id)).where(
                    DeviceMetric.device_id == "dos-cap-01",
                    DeviceMetric.source != "builtin",
                )
            )
            assert non_builtin_cnt == MAX_CUSTOM_METRICS_PER_DEVICE == 24

        # Pushing yet another unknown key after hitting cap must not error or grow table
        over_resp = client.post(
            "/api/ingest/http/dos-cap-01",
            json={"extra": {"overflow_metric_99": 123.4, "sensor_ch_00": 9.9}},
            headers={"X-Device-Token": tok},
        )
        assert over_resp.status_code == 200

        metrics_after = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/dos-cap-01/metrics", headers=admin_hdrs).json()
        )
        assert metrics_after.discovered_count == MAX_CUSTOM_METRICS_PER_DEVICE
        assert metrics_after.total == 4 + MAX_CUSTOM_METRICS_PER_DEVICE
        assert all(m.metric_key != "overflow_metric_99" for m in metrics_after.items)

        # Manual POST at cap returns 409 CONFLICT
        cap_post = client.post(
            "/api/devices/dos-cap-01/metrics",
            json={"metric_key": "manual_over_cap", "display_name": "超限指标"},
            headers=admin_hdrs,
        )
        assert cap_post.status_code == 409
        assert ApiErrorResponse.model_validate(cap_post.json()).error_code == "CONFLICT"

        # Empty HTTP ingest payload still rejected with 422
        empty_ingest = client.post(
            "/api/ingest/http/dos-cap-01",
            json={},
            headers={"X-Device-Token": tok},
        )
        assert empty_ingest.status_code == 422

        # Raw JSON NaN / Infinity inside HTTP ingest `extra` MUST be rejected with 422
        for bad_ingest_raw in (
            '{"temperature": 50.0, "vibration": 1.0, "current": 10.0, "rpm": 1200.0, "extra": {"oil_pressure": NaN}}',
            '{"temperature": 50.0, "vibration": 1.0, "current": 10.0, "rpm": 1200.0, "extra": {"oil_pressure": Infinity}}',
        ):
            r_nan = client.post(
                "/api/ingest/http/dos-cap-01",
                content=bad_ingest_raw.encode("utf-8"),
                headers={"X-Device-Token": tok, "Content-Type": "application/json"},
            )
            assert r_nan.status_code == 422

        # Deleting a device cascades and cleans up all its device_metrics rows
        del_dev = client.delete("/api/devices/dos-cap-01", headers=admin_hdrs)
        assert del_dev.status_code == 200
        with app.state.runtime.session_factory() as session:
            remaining = session.scalar(
                select(func.count(DeviceMetric.id)).where(
                    DeviceMetric.device_id == "dos-cap-01"
                )
            )
            assert remaining == 0

        # Non-existent device or metric returns 404
        assert client.get("/api/devices/ghost-dev-99/metrics", headers=admin_hdrs).status_code == 404
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/no_such_metric",
                json={"display_name": "不存在"},
                headers=admin_hdrs,
            ).status_code
            == 404
        )
        assert (
            client.delete(
                "/api/devices/cnc-01/metrics/no_such_metric",
                headers=admin_hdrs,
            ).status_code
            == 404
        )


def test_rbac_matrix_builtin_delete_409_and_append_only_audit_logs(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_rbac.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")

        # Unauthenticated GET -> 401
        assert client.get("/api/devices/cnc-01/metrics").status_code == 401

        # All 3 roles can read GET /api/devices/cnc-01/metrics
        for hdrs in (viewer_hdrs, op_hdrs, admin_hdrs):
            assert client.get("/api/devices/cnc-01/metrics", headers=hdrs).status_code == 200

        # Admin creates a custom metric for RBAC PATCH/DELETE testing
        created = client.post(
            "/api/devices/cnc-01/metrics",
            json={
                "metric_key": "oil_pressure",
                "display_name": "液压油压",
                "unit": "MPa",
                "max_threshold": 15.0,
            },
            headers=admin_hdrs,
        )
        assert created.status_code == 201

        # Duplicate POST returns 409 CONFLICT
        assert (
            client.post(
                "/api/devices/cnc-01/metrics",
                json={"metric_key": "oil_pressure", "display_name": "重复"},
                headers=admin_hdrs,
            ).status_code
            == 409
        )

        # POST with builtin metric key returns 409 CONFLICT
        for builtin_key in ("temperature", "vibration", "current", "rpm"):
            r_dup = client.post(
                "/api/devices/cnc-01/metrics",
                json={"metric_key": builtin_key, "display_name": "冲突"},
                headers=admin_hdrs,
            )
            assert r_dup.status_code == 409

        # Both viewer and operator receive 403 FORBIDDEN on POST / PATCH / DELETE
        for non_admin_hdrs in (viewer_hdrs, op_hdrs):
            r_post = client.post(
                "/api/devices/cnc-01/metrics",
                json={"metric_key": "unauth_metric", "display_name": "越权新增"},
                headers=non_admin_hdrs,
            )
            assert r_post.status_code == 403
            assert ApiErrorResponse.model_validate(r_post.json()).error_code == "FORBIDDEN"

            r_patch = client.patch(
                "/api/devices/cnc-01/metrics/oil_pressure",
                json={"max_threshold": 99.0},
                headers=non_admin_hdrs,
            )
            assert r_patch.status_code == 403

            r_patch_builtin = client.patch(
                "/api/devices/cnc-01/metrics/temperature",
                json={"visible": False},
                headers=non_admin_hdrs,
            )
            assert r_patch_builtin.status_code == 403

            r_del = client.delete(
                "/api/devices/cnc-01/metrics/oil_pressure",
                headers=non_admin_hdrs,
            )
            assert r_del.status_code == 403

        # Admin attempting to delete any of the 4 builtin metrics receives 409 CONFLICT
        for builtin_key in ("temperature", "vibration", "current", "rpm"):
            r_del_b = client.delete(
                f"/api/devices/cnc-01/metrics/{builtin_key}",
                headers=admin_hdrs,
            )
            assert r_del_b.status_code == 409
            assert ApiErrorResponse.model_validate(r_del_b.json()).error_code == "CONFLICT"

        # Admin updates & deletes custom metric -> all 3 mutations written to append-only audit_logs
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/oil_pressure",
                json={"max_threshold": 18.0, "unit": "bar"},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.delete(
                "/api/devices/cnc-01/metrics/oil_pressure",
                headers=admin_hdrs,
            ).status_code
            == 200
        )

        with app.state.runtime.session_factory() as session:
            audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(AuditLog.server_name == "thing-model-api")
                    .order_by(AuditLog.id.asc())
                ).all()
            )
            assert [a.tool_name for a in audits] == [
                "create_device_metric",
                "update_device_metric",
                "delete_device_metric",
            ]
            assert all(a.caller_agent == "admin" and a.ok is True for a in audits)

            upd_args = json.loads(audits[1].arguments_json)
            assert upd_args["before"]["max_threshold"] == 15.0
            assert upd_args["before"]["unit"] == "MPa"
            assert upd_args["after"]["max_threshold"] == 18.0
            assert upd_args["after"]["unit"] == "bar"

            del_args = json.loads(audits[2].arguments_json)
            assert del_args["deleted"]["metric_key"] == "oil_pressure"


# ---------------------------------------------------------------------------
# 4. Legacy SQLite Lossless Idempotent Migration & Readonly SQL Guardrail Check
# ---------------------------------------------------------------------------


def test_legacy_sqlite_migration_double_init_db_and_readonly_sql_guardrail(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_thing_model.db"
    now_iso = "2026-12-20T08:00:00+00:00"

    # Build a legacy DB without `device_metrics` table and without `telemetry_records.extra_json`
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
                'legacy-pump-01', '历史液压泵 01', 'line-legacy', 'hydraulic_pump',
                'running', 70.0, 7.5, 32.0, '{now_iso}', '{now_iso}'
            );
            INSERT INTO telemetry_records
                (device_id, ts, temperature, vibration, current, rpm, health_score, is_anomaly)
            VALUES
                ('legacy-pump-01', '{now_iso}', 54.5, 2.3, 18.0, 1750.0, 98.0, 0);
            INSERT INTO audit_logs
                (trace_id, server_name, caller_agent, tool_name, arguments_json, ok, error_message, latency_ms, created_at)
            VALUES
                ('trace-leg-tm', 'telemetry-mcp', 'diagnostics', 'list_devices', '{{}}', 1, NULL, 1.5, '{now_iso}');
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    # Double init_db() must be strictly idempotent and lossless
    db_url = _sqlite_url(db_file)
    eng1 = init_db(db_url)
    eng1.dispose()
    eng2 = init_db(db_url)
    try:
        inspector = inspect(eng2)
        tables = set(inspector.get_table_names())
        assert "device_metrics" in tables
        tel_cols = {col["name"] for col in inspector.get_columns("telemetry_records")}
        assert "extra_json" in tel_cols

        sf = get_session_factory(eng2)
        with sf() as session:
            rec = session.scalar(
                select(TelemetryRecord).where(TelemetryRecord.device_id == "legacy-pump-01")
            )
            assert rec is not None
            assert math.isclose(rec.temperature, 54.5)
            assert rec.extra_json == "{}"

            # Append-only trigger on audit_logs MUST remain active
            with pytest.raises(Exception, match="audit_logs is append-only"):
                session.execute(text("DELETE FROM audit_logs WHERE trace_id = 'trace-leg-tm'"))
                session.commit()
            session.rollback()

            # Insert a device_metrics row and verify readonly SQL can query it safely
            session.add(
                DeviceMetric(
                    device_id="legacy-pump-01",
                    metric_key="oil_pressure",
                    display_name="液压油压",
                    unit="MPa",
                    max_threshold=15.0,
                    source="custom",
                )
            )
            session.commit()

        # Readonly SQL allows safe SELECT on device_metrics, and still blocks secrets/mutations!
        metric_rows = execute_readonly_sql(
            db_file,
            "SELECT device_id, metric_key, display_name, max_threshold FROM device_metrics",
        )
        assert len(metric_rows) == 1
        assert metric_rows[0]["metric_key"] == "oil_pressure"

        for blocked_sql in (
            "SELECT * FROM users",
            "SELECT * FROM user_sessions",
            "SELECT ingest_token FROM devices",
            "DELETE FROM device_metrics",
            "UPDATE device_metrics SET max_threshold = 999",
            "PRAGMA table_info(device_metrics)",
        ):
            with pytest.raises(SqlGuardrailError):
                execute_readonly_sql(db_file, blocked_sql)
    finally:
        eng2.dispose()

    # Boot FastAPI on migrated legacy DB and verify GET /metrics & GET /telemetry work seamlessly
    app = create_app(
        db_url=db_url,
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        m_resp = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/legacy-pump-01/metrics").json()
        )
        assert m_resp.builtin_count == 4
        assert m_resp.custom_count == 1
        assert m_resp.total == 5

        t_resp = client.get("/api/devices/legacy-pump-01/telemetry").json()
        assert t_resp["count"] == 1
        assert t_resp["records"][0]["extra"] == {}


def test_operator_bearer_blocked_on_metrics_write_even_when_auth_required_false(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_opt_auth.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        r = client.post(
            "/api/devices/cnc-01/metrics",
            json={"metric_key": "oil_pressure", "display_name": "液压油压"},
            headers=op_hdrs,
        )
        assert r.status_code == 403
        assert ApiErrorResponse.model_validate(r.json()).error_code == "FORBIDDEN"


# ---------------------------------------------------------------------------
# 5. PR #21 Red-Team Review Regression Suite (P0-1~3, P1-1~3, P2-1)
# ---------------------------------------------------------------------------


def test_p0_1_concurrent_discovery_cap_and_metrics_crud_zero_500(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_concurrency.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "race-dev-01",
                "name": "并发竞态压测节点",
                "line_id": "line-a",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=admin_hdrs,
        )
        assert dev_resp.status_code == 201
        tok = dev_resp.json()["ingest_token"]

        # 1. Concurrent same-key HTTP auto-discovery: 8 threads -> all 200, 0 x 500, exactly 1 row
        def _push_same_key(idx: int) -> int:
            r = client.post(
                "/api/ingest/http/race-dev-01",
                json={
                    "temperature": 55.0,
                    "vibration": 2.0,
                    "current": 15.0,
                    "rpm": 1750.0,
                    "extra": {"concurrent_oil_p": 10.0 + idx * 0.1},
                },
                headers={"X-Device-Token": tok},
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            same_statuses = list(pool.map(_push_same_key, range(8)))
        assert all(code == 200 for code in same_statuses), same_statuses

        # 2. Boundary 23/24 + 6 threads pushing distinct new keys -> DB count strictly <= 24 (== 24)
        seed_22 = {f"cap_seed_{i:02d}": float(i) for i in range(22)}
        r_seed = client.post(
            "/api/ingest/http/race-dev-01",
            json={"extra": seed_22},
            headers={"X-Device-Token": tok},
        )
        assert r_seed.status_code == 200

        with app.state.runtime.session_factory() as session:
            cnt_before = session.scalar(
                select(func.count(DeviceMetric.id)).where(
                    DeviceMetric.device_id == "race-dev-01",
                    DeviceMetric.source != "builtin",
                )
            )
            assert cnt_before == 23

        def _push_distinct_key(idx: int) -> int:
            r = client.post(
                "/api/ingest/http/race-dev-01",
                json={"extra": {f"race_extra_{idx}": float(idx) + 1.0}},
                headers={"X-Device-Token": tok},
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            distinct_statuses = list(pool.map(_push_distinct_key, range(6)))
        assert all(code == 200 for code in distinct_statuses), distinct_statuses

        with app.state.runtime.session_factory() as session:
            cnt_after = session.scalar(
                select(func.count(DeviceMetric.id)).where(
                    DeviceMetric.device_id == "race-dev-01",
                    DeviceMetric.source != "builtin",
                )
            )
            assert cnt_after == MAX_CUSTOM_METRICS_PER_DEVICE == 24

        # 3. Concurrent POST /metrics with same key on cnc-01 -> exactly 1x 201 + rest 409, zero 500
        def _post_same_metric(_idx: int) -> int:
            r = client.post(
                "/api/devices/cnc-01/metrics",
                json={"metric_key": "race_custom_m", "display_name": "并发指标"},
                headers=admin_hdrs,
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            post_statuses = list(pool.map(_post_same_metric, range(6)))
        assert post_statuses.count(201) == 1, post_statuses
        assert post_statuses.count(409) == 5, post_statuses

        # 4. Concurrent first-time PATCH on builtin metric -> all 200, zero 500, single DB row
        def _patch_builtin_first(idx: int) -> int:
            r = client.patch(
                "/api/devices/cnc-01/metrics/temperature",
                json={"display_name": f"主轴温度-{idx}", "max_threshold": 78.0 + idx * 0.1},
                headers=admin_hdrs,
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            patch_statuses = list(pool.map(_patch_builtin_first, range(6)))
        assert all(code == 200 for code in patch_statuses), patch_statuses

        with app.state.runtime.session_factory() as session:
            temp_rows = list(
                session.scalars(
                    select(DeviceMetric).where(
                        DeviceMetric.device_id == "cnc-01",
                        DeviceMetric.metric_key == "temperature",
                    )
                ).all()
            )
            assert len(temp_rows) == 1


def test_p0_2_huge_json_integer_overflow_guard_http_and_mqtt(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_overflow.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "ovf-dev-01",
                "name": "超大整数红队测试设备",
                "line_id": "line-a",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert dev_resp.status_code == 201
        tok = dev_resp.json()["ingest_token"]

        huge_int_str = "1" + ("0" * 310)
        # HTTP top-level, extra, and core field huge integer MUST all return 422 (zero 500)
        for raw_json in (
            f'{{"oil_pressure": {huge_int_str}}}',
            f'{{"temperature": 55.0, "vibration": 2.0, "current": 12.0, "rpm": 1750.0, "extra": {{"oil_pressure": {huge_int_str}}}}}',
            f'{{"temperature": {huge_int_str}, "vibration": 2.0, "current": 12.0, "rpm": 1750.0}}',
        ):
            r = client.post(
                "/api/ingest/http/ovf-dev-01",
                content=raw_json.encode("utf-8"),
                headers={"X-Device-Token": tok, "Content-Type": "application/json"},
            )
            assert r.status_code == 422, f"Expected 422, got {r.status_code}: {r.text}"

        # MQTT path safely ignores overflowed extra field while persisting valid fields cleanly
        ingestor = MqttTelemetryIngestor(app.state.runtime.session_factory)
        mqtt_raw = (
            '{"temperature": 60.0, "vibration": 2.1, "current": 18.0, "rpm": 3000.0, '
            f'"huge_top": {huge_int_str}, '
            f'"extra": {{"oil_pressure": 14.5, "huge_nested": {huge_int_str}}}}}'
        )
        res = ingestor.ingest_to_db("factory/line-a/cnc-01/telemetry", mqtt_raw)
        assert res.telemetry_record_id is not None

        tel = client.get("/api/devices/cnc-01/telemetry", params={"limit": 5}).json()
        latest_extra = tel["records"][-1]["extra"]
        assert latest_extra == {"oil_pressure": 14.5}

        metrics = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/cnc-01/metrics").json()
        )
        keys = {m.metric_key for m in metrics.items}
        assert "oil_pressure" in keys
        assert "huge_top" not in keys
        assert "huge_nested" not in keys


def test_p0_3_and_p1_3_bidirectional_threshold_sync_and_core_min_rejection(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_sync.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # Core 3 metrics (temperature/vibration/current) support valid min_threshold
        # and reject min_threshold >= max_threshold with 422
        for core_key, bad_min in (("temperature", 80.0), ("vibration", 10.0), ("current", 50.0)):
            r_min = client.patch(
                f"/api/devices/cnc-01/metrics/{core_key}",
                json={"min_threshold": bad_min},
                headers=admin_hdrs,
            )
            assert r_min.status_code == 422, f"Expected 422 for {core_key} inverted min_threshold"
            assert ApiErrorResponse.model_validate(r_min.json()).error_code == "VALIDATION_ERROR"

        # Materialize all 4 builtin rows via PATCH /metrics/{builtin}
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/temperature",
                json={"max_threshold": 77.0, "display_name": "主轴温度"},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/vibration",
                json={"max_threshold": 6.5},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/current",
                json={"max_threshold": 39.0},
                headers=admin_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.patch(
                "/api/devices/cnc-01/metrics/rpm",
                json={"min_threshold": 1100.0, "max_threshold": 3600.0},
                headers=admin_hdrs,
            ).status_code
            == 200
        )

        # P0-3: Now update all 5 thresholds via PATCH /api/devices/cnc-01
        dev_patch = client.patch(
            "/api/devices/cnc-01",
            json={
                "temp_threshold": 65.0,
                "vibration_threshold": 5.2,
                "current_threshold": 31.5,
                "rpm_min_threshold": 900.0,
                "rpm_max_threshold": 4100.0,
            },
            headers=admin_hdrs,
        )
        assert dev_patch.status_code == 200, dev_patch.text

        # Verify 3-way consistency: devices table, physical device_metrics rows, and GET /metrics
        with app.state.runtime.session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert dev is not None
            assert dev.temp_threshold == 65.0
            assert dev.vibration_threshold == 5.2
            assert dev.current_threshold == 31.5
            assert dev.rpm_min_threshold == 900.0
            assert dev.rpm_max_threshold == 4100.0

            rows = {
                row.metric_key: row
                for row in session.scalars(
                    select(DeviceMetric).where(DeviceMetric.device_id == "cnc-01")
                ).all()
            }
            assert rows["temperature"].max_threshold == 65.0
            assert rows["temperature"].min_threshold is None
            assert rows["vibration"].max_threshold == 5.2
            assert rows["vibration"].min_threshold is None
            assert rows["current"].max_threshold == 31.5
            assert rows["current"].min_threshold is None
            assert rows["rpm"].min_threshold == 900.0
            assert rows["rpm"].max_threshold == 4100.0

        metrics_list = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/cnc-01/metrics", headers=admin_hdrs).json()
        )
        m_map = {m.metric_key: m for m in metrics_list.items}
        assert m_map["temperature"].max_threshold == 65.0
        assert m_map["temperature"].min_threshold is None
        assert m_map["vibration"].max_threshold == 5.2
        assert m_map["current"].max_threshold == 31.5
        assert m_map["rpm"].min_threshold == 900.0
        assert m_map["rpm"].max_threshold == 4100.0

        # Subsequent PATCH /metrics/temperature with {"visible": false} succeeds (zero 422 deadlock)
        hide_temp = client.patch(
            "/api/devices/cnc-01/metrics/temperature",
            json={"visible": False},
            headers=admin_hdrs,
        )
        assert hide_temp.status_code == 200, hide_temp.text
        assert hide_temp.json()["visible"] is False


def test_p1_1_mqtt_telemetry_payload_rejects_python_bool(tmp_path: Path) -> None:
    for field_name in ("temperature", "vibration", "current", "rpm", "health_score"):
        base = {
            "device_id": "cnc-01",
            "line_id": "line-a",
            "temperature": 60.0,
            "vibration": 2.0,
            "current": 20.0,
            "rpm": 2800.0,
            "health_score": 95.0,
            field_name: True,
        }
        with pytest.raises(ValidationError):
            TelemetryPayload(**base)

    engine = init_db(_sqlite_url(tmp_path / "mqtt_bool.db"))
    try:
        sf = get_session_factory(engine)
        ingestor = MqttTelemetryIngestor(sf)
        with pytest.raises(ValidationError):
            ingestor.ingest_to_db(
                "factory/line-a/cnc-01/telemetry",
                json.dumps(
                    {
                        "temperature": True,
                        "vibration": 2.0,
                        "current": 20.0,
                        "rpm": 2800.0,
                    }
                ),
            )
    finally:
        engine.dispose()


def test_p1_2_pure_custom_sensor_no_false_positive_rpm_drop_while_real_stall_detected(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_pure_sensor.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 1. Pure custom sensor device (never reports core 4 metrics)
        pure_resp = client.post(
            "/api/devices",
            json={
                "device_id": "pure-sensor-01",
                "name": "纯扩展油压传感器 01",
                "line_id": "line-a",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert pure_resp.status_code == 201
        pure_tok = pure_resp.json()["ingest_token"]

        assert (
            client.post(
                "/api/devices/pure-sensor-01/metrics",
                json={
                    "metric_key": "oil_pressure",
                    "display_name": "液压油压",
                    "unit": "MPa",
                    "min_threshold": 2.0,
                    "max_threshold": 6.0,
                },
            ).status_code
            == 201
        )

        # Push normal custom-only frame {"oil_pressure": 4.0}
        r_ok = client.post(
            "/api/ingest/http/pure-sensor-01",
            json={"oil_pressure": 4.0},
            headers={"X-Device-Token": pure_tok},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["is_anomaly"] is False

        mcp_svc = TelemetryMcpService(app.state.runtime.session_factory)
        det_ok = mcp_svc.detect_device_anomaly({"device_id": "pure-sensor-01"})
        assert det_ok.is_anomaly is False
        assert det_ok.severity == AlertSeverity.INFO
        assert det_ok.health_score == 100.0
        rpm_f = next(f for f in det_ok.findings if f.metric == "rpm")
        assert rpm_f.exceeded is False

        # Push breached custom-only frame {"oil_pressure": 7.5} -> detected accurately
        r_hi = client.post(
            "/api/ingest/http/pure-sensor-01",
            json={"oil_pressure": 7.5},
            headers={"X-Device-Token": pure_tok},
        )
        assert r_hi.status_code == 200
        assert r_hi.json()["is_anomaly"] is True

        det_hi = mcp_svc.detect_device_anomaly({"device_id": "pure-sensor-01"})
        assert det_hi.is_anomaly is True
        oil_f = next(f for f in det_hi.findings if f.metric == "oil_pressure")
        assert oil_f.exceeded is True

        # 2. Real device with genuine stall (temperature=52.0, vibration=1.2, current=5.0, rpm=0.0)
        # MUST still trigger critical rpm_drop!
        stall_resp = client.post(
            "/api/devices",
            json={
                "device_id": "real-motor-01",
                "name": "真实主驱电机 01",
                "line_id": "line-a",
                "device_type": "induction_motor",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert stall_resp.status_code == 201
        stall_tok = stall_resp.json()["ingest_token"]

        r_stall = client.post(
            "/api/ingest/http/real-motor-01",
            json={"temperature": 52.0, "vibration": 1.2, "current": 5.0, "rpm": 0.0},
            headers={"X-Device-Token": stall_tok},
        )
        assert r_stall.status_code == 200
        assert r_stall.json()["is_anomaly"] is True

        det_stall = mcp_svc.detect_device_anomaly({"device_id": "real-motor-01"})
        assert det_stall.is_anomaly is True
        assert det_stall.severity == AlertSeverity.CRITICAL
        stall_rpm_f = next(f for f in det_stall.findings if f.metric == "rpm")
        assert stall_rpm_f.exceeded is True


def test_p2_1_http_ingest_body_size_413_and_key_count_422(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "thing_model_limits.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "limit-dev-01",
                "name": "载荷上限测试节点",
                "line_id": "line-a",
                "device_type": "edge_sensor",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert dev_resp.status_code == 201
        tok = dev_resp.json()["ingest_token"]

        # > 64 KiB body -> 413 PAYLOAD_TOO_LARGE
        oversized_payload = json.dumps(
            {
                "temperature": 50.0,
                "vibration": 1.0,
                "current": 10.0,
                "rpm": 1200.0,
                "extra": {"padding_text": "A" * 70_000},
            }
        ).encode("utf-8")
        assert len(oversized_payload) > 65_536
        r_big = client.post(
            "/api/ingest/http/limit-dev-01",
            content=oversized_payload,
            headers={"X-Device-Token": tok, "Content-Type": "application/json"},
        )
        assert r_big.status_code == 413, r_big.text
        assert ApiErrorResponse.model_validate(r_big.json()).error_code == "PAYLOAD_TOO_LARGE"

        # > 128 extension keys (well under 64 KiB) -> 422 VALIDATION_ERROR
        too_many_keys = {f"k_{i:03d}": float(i) for i in range(130)}
        r_keys = client.post(
            "/api/ingest/http/limit-dev-01",
            json={
                "temperature": 50.0,
                "vibration": 1.0,
                "current": 10.0,
                "rpm": 1200.0,
                "extra": too_many_keys,
            },
            headers={"X-Device-Token": tok},
        )
        assert r_keys.status_code == 422, r_keys.text
        assert ApiErrorResponse.model_validate(r_keys.json()).error_code == "VALIDATION_ERROR"
