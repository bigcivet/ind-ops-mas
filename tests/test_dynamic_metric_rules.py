"""Comprehensive E2E & security tests for dynamic metric threshold rules & device-type templates."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AlertSeverity,
    ApiErrorResponse,
    DeviceCreatedResponse,
    DeviceItem,
    DeviceMetricListResponse,
    DeviceStatus,
    DeviceTypeTemplateListResponse,
    HttpPullNowResponse,
    HttpTelemetryIngestResponse,
    LoginResponse,
    SqlGuardrailError,
)
from ind_ops_mas.db import (
    Alert,
    AuditLog,
    Device,
    DeviceMetric,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mcp_servers import TelemetryMcpService, execute_readonly_sql
from ind_ops_mas.mqtt import SimpleMqttClient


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
# 1. Device-Type Recommended Metric Templates API (Exact Match + Free Fallback)
# ---------------------------------------------------------------------------


def test_device_type_metric_templates_endpoints_and_custom_fallback(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "templates.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # Unauthenticated rejected (401)
        assert client.get("/api/ingest/metric-templates").status_code == 401
        assert client.get("/api/device-types").status_code == 401

        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")

        # Both /api/ingest/metric-templates and /api/device-types return full catalog
        for path in ("/api/ingest/metric-templates", "/api/device-types"):
            resp = client.get(path, headers=viewer_hdrs)
            assert resp.status_code == 200, resp.text
            data = DeviceTypeTemplateListResponse.model_validate(resp.json())
            type_map = {t.device_type: t for t in data.templates}
            for expected_type in (
                "cnc_machine",
                "air_compressor",
                "hydraulic_press",
                "cooling_pump",
                "vibration_sensor",
                "spindle_motor",
                "generic_industrial",
            ):
                assert expected_type in type_map
            assert len(data.common_custom_metrics) >= 5
            assert any(p.metric_key == "oil_pressure_bar" for p in data.common_custom_metrics)

            # Vibration sensor template enables vibration and disables temperature/current/rpm
            vib_rules = {r.metric_key: r for r in type_map["vibration_sensor"].rules}
            assert vib_rules["vibration"].enabled is True
            assert vib_rules["vibration"].severity == "critical"
            assert vib_rules["temperature"].enabled is False
            assert vib_rules["current"].enabled is False
            assert vib_rules["rpm"].enabled is False

        # Exact match for hydraulic_press
        press_resp = client.get(
            "/api/ingest/metric-templates",
            params={"device_type": "hydraulic_press"},
            headers=viewer_hdrs,
        )
        assert press_resp.status_code == 200
        press_data = DeviceTypeTemplateListResponse.model_validate(press_resp.json())
        assert press_data.resolved_template is not None
        assert press_data.resolved_template.is_fallback is False
        assert press_data.resolved_template.matched_preset == "hydraulic_press"
        oil_rule = next(
            r for r in press_data.resolved_template.rules if r.metric_key == "oil_pressure_bar"
        )
        assert oil_rule.min_threshold == 4.5
        assert oil_rule.max_threshold == 22.0
        assert oil_rule.severity == "critical"
        assert oil_rule.is_builtin is False

        # Arbitrary custom unknown device_type falls back cleanly to generic_industrial
        custom_resp = client.get(
            "/api/device-types",
            params={"device_type": "custom_kiln_furnace_x9"},
            headers=viewer_hdrs,
        )
        assert custom_resp.status_code == 200
        custom_data = DeviceTypeTemplateListResponse.model_validate(custom_resp.json())
        assert custom_data.resolved_template is not None
        assert custom_data.resolved_template.device_type == "custom_kiln_furnace_x9"
        assert custom_data.resolved_template.matched_preset == "generic_industrial"
        assert custom_data.resolved_template.is_fallback is True
        assert len(custom_data.resolved_template.rules) >= 3


# ---------------------------------------------------------------------------
# 2. Device Create/Edit Dynamic metric_rules CRUD, Bidirectional Sync, RBAC & Audit
# ---------------------------------------------------------------------------


def test_dynamic_metric_rules_crud_bidirectional_sync_rbac_and_audit(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "dynamic_rules_crud.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")
        op_hdrs, _ = _login_headers(client, "operator", "operator123")
        viewer_hdrs, _ = _login_headers(client, "viewer", "viewer123")

        initial_rules = [
            {
                "metric_key": "temperature",
                "label": "液压油温",
                "unit": "°C",
                "max_threshold": 68.0,
                "severity": "warning",
                "enabled": True,
            },
            {
                "metric_key": "vibration",
                "label": "机身振动",
                "unit": "mm/s",
                "max_threshold": 6.5,
                "severity": "warning",
                "enabled": True,
            },
            {
                "metric_key": "current",
                "label": "油泵电流",
                "unit": "A",
                "max_threshold": 42.0,
                "severity": "warning",
                "enabled": True,
            },
            {
                "metric_key": "rpm",
                "label": "油泵转速",
                "unit": "RPM",
                "min_threshold": None,
                "max_threshold": None,
                "severity": "warning",
                "enabled": False,
            },
            {
                "metric_key": "oil_pressure_bar",
                "label": "主缸油压",
                "unit": "bar",
                "min_threshold": 4.5,
                "max_threshold": 22.0,
                "severity": "critical",
                "enabled": True,
            },
            {
                "metric_key": "tank_level_pct",
                "label": "油箱液位",
                "unit": "%",
                "min_threshold": 30.0,
                "max_threshold": 95.0,
                "severity": "warning",
                "enabled": True,
            },
        ]

        # Non-admin (operator / viewer) CANNOT supply metric_rules on create -> 403
        for non_admin in (op_hdrs, viewer_hdrs):
            r_forbid = client.post(
                "/api/devices",
                json={
                    "device_id": "forbid-press-01",
                    "name": "越权创建液压机",
                    "line_id": "line-a",
                    "device_type": "hydraulic_press",
                    "protocol": "http",
                    "simulator_enabled": False,
                    "metric_rules": initial_rules,
                },
                headers=non_admin,
            )
            assert r_forbid.status_code == 403
            assert ApiErrorResponse.model_validate(r_forbid.json()).error_code == "FORBIDDEN"

        # Operator CAN still create a device WITHOUT metric_rules / thresholds -> 201
        op_create = client.post(
            "/api/devices",
            json={
                "device_id": "op-plain-01",
                "name": "运维普通接入设备",
                "line_id": "line-a",
                "device_type": "hydraulic_press",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=op_hdrs,
        )
        assert op_create.status_code == 201, op_create.text

        # Admin creates hydraulic press with dynamic metric_rules
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "press-dyn-01",
                "name": "重型液压机 01",
                "line_id": "line-a",
                "device_type": "hydraulic_press",
                "protocol": "http",
                "simulator_enabled": False,
                "metric_rules": initial_rules,
            },
            headers=admin_hdrs,
        )
        assert create_resp.status_code == 201, create_resp.text
        created = DeviceCreatedResponse.model_validate(create_resp.json())
        assert created.device.temp_threshold == 68.0
        assert created.device.vibration_threshold == 6.5
        assert created.device.current_threshold == 42.0
        rules_by_key = {r.metric_key: r for r in created.device.metric_rules}
        assert rules_by_key["oil_pressure_bar"].min_threshold == 4.5
        assert rules_by_key["oil_pressure_bar"].max_threshold == 22.0
        assert rules_by_key["oil_pressure_bar"].severity == "critical"
        assert rules_by_key["rpm"].enabled is False

        # GET /api/devices also returns metric_rules cleanly
        list_resp = client.get("/api/devices", headers=admin_hdrs)
        assert list_resp.status_code == 200
        dev_in_list = next(
            d for d in list_resp.json()["devices"] if d["device_id"] == "press-dyn-01"
        )
        parsed_dev = DeviceItem.model_validate(dev_in_list)
        assert any(r.metric_key == "oil_pressure_bar" for r in parsed_dev.metric_rules)

        # Operator CANNOT PATCH metric_rules -> 403
        op_patch_rules = client.patch(
            "/api/devices/press-dyn-01",
            json={"metric_rules": initial_rules[:4]},
            headers=op_hdrs,
        )
        assert op_patch_rules.status_code == 403
        assert ApiErrorResponse.model_validate(op_patch_rules.json()).error_code == "FORBIDDEN"

        # Admin edits metric_rules: update temperature + oil_pressure_bar, add flow_rate_lpm,
        # remove tank_level_pct, disable current
        updated_rules = [
            {
                "metric_key": "temperature",
                "label": "液压油温",
                "unit": "°C",
                "max_threshold": 74.0,
                "severity": "critical",
                "enabled": True,
            },
            {
                "metric_key": "vibration",
                "label": "机身振动",
                "unit": "mm/s",
                "max_threshold": 7.0,
                "severity": "warning",
                "enabled": True,
            },
            {
                "metric_key": "current",
                "label": "油泵电流",
                "unit": "A",
                "max_threshold": 42.0,
                "severity": "warning",
                "enabled": False,
            },
            {
                "metric_key": "oil_pressure_bar",
                "label": "主缸油压",
                "unit": "bar",
                "min_threshold": 5.0,
                "max_threshold": 24.0,
                "severity": "critical",
                "enabled": True,
            },
            {
                "metric_key": "flow_rate_lpm",
                "label": "冷却流量",
                "unit": "L/min",
                "min_threshold": 12.0,
                "max_threshold": 100.0,
                "severity": "warning",
                "enabled": True,
            },
        ]
        patch_resp = client.patch(
            "/api/devices/press-dyn-01",
            json={"metric_rules": updated_rules},
            headers=admin_hdrs,
        )
        assert patch_resp.status_code == 200, patch_resp.text
        updated_dev = DeviceItem.model_validate(patch_resp.json())
        # Bidirectional sync to core Device columns
        assert updated_dev.temp_threshold == 74.0
        assert updated_dev.vibration_threshold == 7.0
        u_map = {r.metric_key: r for r in updated_dev.metric_rules}
        assert "tank_level_pct" not in u_map
        assert "flow_rate_lpm" in u_map
        assert u_map["oil_pressure_bar"].min_threshold == 5.0
        assert u_map["current"].enabled is False
        assert u_map["rpm"].enabled is False  # omitted builtin stays disabled

        # Verify GET /api/devices/press-dyn-01/metrics mirrors severity & enabled
        metrics_resp = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/press-dyn-01/metrics", headers=admin_hdrs).json()
        )
        m_map = {m.metric_key: m for m in metrics_resp.items}
        assert m_map["temperature"].severity == "critical"
        assert m_map["temperature"].max_threshold == 74.0
        assert m_map["current"].enabled is False
        assert m_map["oil_pressure_bar"].severity == "critical"
        assert m_map["flow_rate_lpm"].min_threshold == 12.0
        assert "tank_level_pct" not in m_map

        # Verify append-only AuditLog captured both create & update diffs
        with app.state.runtime.session_factory() as session:
            audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(
                        AuditLog.server_name == "asset-api",
                        AuditLog.tool_name == "update_device_thresholds",
                    )
                    .order_by(AuditLog.id.asc())
                ).all()
            )
            assert len(audits) == 2
            create_args = json.loads(audits[0].arguments_json)
            assert create_args["action"] == "create_device"
            assert create_args["device_id"] == "press-dyn-01"
            assert "metric_rules_diff" in create_args

            update_args = json.loads(audits[1].arguments_json)
            assert update_args["action"] == "update_device"
            diff = update_args["metric_rules_diff"]
            assert any(item["metric_key"] == "flow_rate_lpm" for item in diff["added"])
            assert any(item["metric_key"] == "tank_level_pct" for item in diff["removed"])
            assert any(item["metric_key"] == "oil_pressure_bar" for item in diff["updated"])

            # Append-only trigger still blocks DELETE/UPDATE on audit_logs
            with pytest.raises(Exception, match="audit_logs is append-only"):
                session.execute(text("DELETE FROM audit_logs"))
                session.commit()
            session.rollback()


# ---------------------------------------------------------------------------
# 3. Strict Pydantic 422 Validation & Red-Team Injection Guards
# ---------------------------------------------------------------------------


def test_metric_rules_strict_422_validation_and_injection_guards(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "dynamic_rules_validation.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        bad_rule_lists: list[list[dict[str, object]]] = [
            # Invalid metric_key patterns & prototype/SQL injection
            [{"metric_key": "__proto__", "label": "Proto", "max_threshold": 10.0}],
            [{"metric_key": "BadUpper", "label": "Upper", "max_threshold": 10.0}],
            [{"metric_key": "1bad_start", "label": "DigitStart", "max_threshold": 10.0}],
            [{"metric_key": "a; DROP TABLE devices", "label": "SQLi", "max_threshold": 10.0}],
            # XSS in label / unit
            [{"metric_key": "oil_pressure_bar", "label": "<script>alert(1)</script>"}],
            [{"metric_key": "oil_pressure_bar", "label": "油压", "unit": "<b>bar</b>"}],
            # min_threshold >= max_threshold
            [
                {
                    "metric_key": "oil_pressure_bar",
                    "label": "油压",
                    "min_threshold": 10.0,
                    "max_threshold": 10.0,
                }
            ],
            [
                {
                    "metric_key": "oil_pressure_bar",
                    "label": "油压",
                    "min_threshold": 20.0,
                    "max_threshold": 10.0,
                }
            ],
            # Duplicate metric_key
            [
                {"metric_key": "oil_pressure_bar", "label": "油压1", "max_threshold": 20.0},
                {"metric_key": "oil_pressure_bar", "label": "油压2", "max_threshold": 25.0},
            ],
            # Invalid severity
            [
                {
                    "metric_key": "oil_pressure_bar",
                    "label": "油压",
                    "max_threshold": 20.0,
                    "severity": "fatal",
                }
            ],
            # Boolean as threshold
            [{"metric_key": "oil_pressure_bar", "label": "油压", "max_threshold": True}],
            # Exceeding max 32 rules per device (33 rules)
            [
                {"metric_key": f"extra_m_{i:02d}", "label": f"指标{i}", "max_threshold": 100.0}
                for i in range(33)
            ],
        ]

        for idx, rules in enumerate(bad_rule_lists):
            resp = client.post(
                "/api/devices",
                json={
                    "device_id": f"bad-rules-{idx:02d}",
                    "name": f"非法规则测试 {idx}",
                    "line_id": "line-a",
                    "device_type": "generic_industrial",
                    "protocol": "http",
                    "simulator_enabled": False,
                    "metric_rules": rules,
                },
                headers=admin_hdrs,
            )
            assert resp.status_code == 422, f"Case {idx} expected 422, got {resp.status_code}: {resp.text}"

        # Raw JSON NaN / Infinity inside metric_rules -> 422
        raw_nan = (
            '{"device_id":"bad-nan-01","name":"NaN测试","line_id":"line-a",'
            '"device_type":"generic_industrial","protocol":"http","simulator_enabled":false,'
            '"metric_rules":[{"metric_key":"oil_pressure_bar","label":"油压","max_threshold":NaN}]}'
        )
        r_nan = client.post(
            "/api/devices",
            content=raw_nan.encode("utf-8"),
            headers={**admin_hdrs, "Content-Type": "application/json"},
        )
        assert r_nan.status_code == 422


# ---------------------------------------------------------------------------
# 4. Unified Alert Engine E2E: HTTP Push + Real MQTT + HTTP Pull + Disabled Core No-False-Alarm
# ---------------------------------------------------------------------------


def test_dynamic_extra_alerts_across_http_push_mqtt_http_pull_and_disabled_builtin(
    tmp_path: Path,
) -> None:
    mqtt_port = _free_tcp_port()
    pull_port = _free_tcp_port()

    # Local mock HTTP Pull target returning cooling_pump telemetry with low flow_rate_lpm
    pull_payload_box: dict[str, object] = {
        "temperature": 46.0,
        "vibration": 1.9,
        "current": 12.5,
        "rpm": 1450.0,
        "extra": {"flow_rate_lpm": 9.5, "tank_level_pct": 62.0},
    }

    class _MockPullHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(pull_payload_box).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _fmt: str, *_args: object) -> None:
            return

    http_server = HTTPServer(("127.0.0.1", pull_port), _MockPullHandler)
    http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    http_thread.start()

    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=True,
        mqtt_host="127.0.0.1",
        mqtt_port=mqtt_port,
        live_telemetry=False,
        auth_required=True,
        allow_private_pull_targets=True,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "dynamic_alerts_3ch.db"),
        settings=cfg,
        mount_frontend=False,
    )

    try:
        with TestClient(app) as client:
            admin_hdrs, _ = _login_headers(client, "admin", "admin123")

            # --- Channel 1: HTTP Push (Hydraulic Press oil_pressure_bar < 4.5 -> critical & fault) ---
            press_resp = client.post(
                "/api/devices",
                json={
                    "device_id": "hyd-push-01",
                    "name": "液压机 HTTP Push 01",
                    "line_id": "line-a",
                    "device_type": "hydraulic_press",
                    "protocol": "http",
                    "simulator_enabled": False,
                    "metric_rules": [
                        {
                            "metric_key": "temperature",
                            "label": "液压油温",
                            "unit": "°C",
                            "max_threshold": 68.0,
                            "severity": "warning",
                            "enabled": True,
                        },
                        {
                            "metric_key": "oil_pressure_bar",
                            "label": "主缸油压",
                            "unit": "bar",
                            "min_threshold": 4.5,
                            "max_threshold": 22.0,
                            "severity": "critical",
                            "enabled": True,
                        },
                    ],
                },
                headers=admin_hdrs,
            )
            assert press_resp.status_code == 201, press_resp.text
            press_token = press_resp.json()["ingest_token"]

            # Push oil_pressure_bar = 4.2 (< 4.5; small 6.7% drop MUST still be CRITICAL due to rule severity!)
            push_low = client.post(
                "/api/ingest/http/hyd-push-01",
                json={
                    "temperature": 55.0,
                    "vibration": 2.0,
                    "current": 15.0,
                    "rpm": 1400.0,
                    "extra": {"oil_pressure_bar": 4.2},
                },
                headers={"X-Device-Token": press_token},
            )
            assert push_low.status_code == 200, push_low.text
            low_res = HttpTelemetryIngestResponse.model_validate(push_low.json())
            assert low_res.is_anomaly is True
            assert low_res.device_status == DeviceStatus.FAULT
            assert len(low_res.alerts_created) == 1

            with app.state.runtime.session_factory() as session:
                alert_row = session.scalar(
                    select(Alert).where(Alert.alert_id == low_res.alerts_created[0])
                )
                assert alert_row is not None
                assert alert_row.category == "custom_oil_pressure_bar"
                assert alert_row.severity == AlertSeverity.CRITICAL.value
                assert "主缸油压" in alert_row.message
                assert "4.2" in alert_row.message
                assert "4.5" in alert_row.message

            # Push back into normal range (oil_pressure_bar = 12.0) -> recovers cleanly
            push_ok = client.post(
                "/api/ingest/http/hyd-push-01",
                json={
                    "temperature": 55.0,
                    "vibration": 2.0,
                    "current": 15.0,
                    "rpm": 1400.0,
                    "extra": {"oil_pressure_bar": 12.0},
                },
                headers={"X-Device-Token": press_token},
            )
            assert push_ok.status_code == 200
            assert push_ok.json()["is_anomaly"] is False
            assert push_ok.json()["health_score"] == 100.0

            # --- Channel 2: Real TCP MQTT (Air Compressor discharge_pressure_mpa > 1.0 -> critical & fault) ---
            comp_resp = client.post(
                "/api/devices",
                json={
                    "device_id": "comp-mqtt-01",
                    "name": "空压机 MQTT 01",
                    "line_id": "line-b",
                    "device_type": "air_compressor",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "metric_rules": [
                        {
                            "metric_key": "temperature",
                            "label": "排气温度",
                            "unit": "°C",
                            "max_threshold": 90.0,
                            "severity": "warning",
                            "enabled": True,
                        },
                        {
                            "metric_key": "discharge_pressure_mpa",
                            "label": "排气压力",
                            "unit": "MPa",
                            "min_threshold": 0.5,
                            "max_threshold": 1.0,
                            "severity": "critical",
                            "enabled": True,
                        },
                    ],
                },
                headers=admin_hdrs,
            )
            assert comp_resp.status_code == 201, comp_resp.text

            pub = SimpleMqttClient(client_id="dyn-rule-mqtt-tester")
            try:
                pub.connect("127.0.0.1", mqtt_port)
                pub.publish(
                    "factory/line-b/comp-mqtt-01/telemetry",
                    json.dumps(
                        {
                            "temperature": 72.0,
                            "vibration": 3.0,
                            "current": 30.0,
                            "rpm": 2900.0,
                            "extra": {"discharge_pressure_mpa": 1.08},
                        }
                    ),
                    qos=1,
                )
                deadline = time.monotonic() + 4.0
                mqtt_alerts = []
                while time.monotonic() < deadline:
                    mqtt_alerts = client.get(
                        "/api/alerts",
                        params={"device_id": "comp-mqtt-01"},
                        headers=admin_hdrs,
                    ).json()["alerts"]
                    if mqtt_alerts:
                        break
                    time.sleep(0.05)

                assert len(mqtt_alerts) == 1
                assert mqtt_alerts[0]["category"] == "custom_discharge_pressure_mpa"
                assert mqtt_alerts[0]["severity"] == "critical"
                assert "排气压力" in mqtt_alerts[0]["message"]
                with app.state.runtime.session_factory() as session:
                    comp_dev = session.scalar(
                        select(Device).where(Device.device_id == "comp-mqtt-01")
                    )
                    assert comp_dev is not None
                    assert comp_dev.status == DeviceStatus.FAULT.value
            finally:
                pub.disconnect()

            # --- Channel 3: HTTP Pull (Cooling Pump flow_rate_lpm < 15.0 -> critical & fault) ---
            pull_resp = client.post(
                "/api/devices",
                json={
                    "device_id": "cool-pull-01",
                    "name": "冷却泵 HTTP Pull 01",
                    "line_id": "line-a",
                    "device_type": "cooling_pump",
                    "protocol": "http_pull",
                    "http_pull_url": f"http://127.0.0.1:{pull_port}/telemetry",
                    "http_pull_interval_sec": 60,
                    "simulator_enabled": False,
                    "metric_rules": [
                        {
                            "metric_key": "temperature",
                            "label": "泵体温度",
                            "unit": "°C",
                            "max_threshold": 65.0,
                            "severity": "warning",
                            "enabled": True,
                        },
                        {
                            "metric_key": "flow_rate_lpm",
                            "label": "冷却液流量",
                            "unit": "L/min",
                            "min_threshold": 15.0,
                            "max_threshold": 120.0,
                            "severity": "critical",
                            "enabled": True,
                        },
                    ],
                },
                headers=admin_hdrs,
            )
            assert pull_resp.status_code == 201, pull_resp.text

            pull_now_resp = client.post(
                "/api/devices/cool-pull-01/pull-now",
                headers=admin_hdrs,
            )
            assert pull_now_resp.status_code == 200, pull_now_resp.text
            pull_outcome = HttpPullNowResponse.model_validate(pull_now_resp.json())
            assert pull_outcome.ok is True
            assert pull_outcome.is_anomaly is True
            assert pull_outcome.device_status == DeviceStatus.FAULT
            assert len(pull_outcome.alerts_created) + len(pull_outcome.alerts_updated) == 1
            pull_alerts = client.get(
                "/api/alerts",
                params={"device_id": "cool-pull-01"},
                headers=admin_hdrs,
            ).json()["alerts"]
            assert pull_alerts[0]["category"] == "custom_flow_rate_lpm"
            assert pull_alerts[0]["severity"] == "critical"
            assert "冷却液流量" in pull_alerts[0]["message"]

            # --- Disabled Built-In Metrics Never False-Alarm (Pure Vibration Sensor) ---
            vib_resp = client.post(
                "/api/devices",
                json={
                    "device_id": "vib-only-01",
                    "name": "单指标振动传感器 01",
                    "line_id": "line-a",
                    "device_type": "vibration_sensor",
                    "protocol": "http",
                    "simulator_enabled": False,
                    "metric_rules": [
                        {
                            "metric_key": "vibration",
                            "label": "振动速度 RMS",
                            "unit": "mm/s",
                            "max_threshold": 6.5,
                            "severity": "critical",
                            "enabled": True,
                        },
                        {
                            "metric_key": "temperature",
                            "label": "温度",
                            "unit": "°C",
                            "max_threshold": 75.0,
                            "severity": "warning",
                            "enabled": False,
                        },
                        {
                            "metric_key": "current",
                            "label": "电流",
                            "unit": "A",
                            "max_threshold": 45.0,
                            "severity": "warning",
                            "enabled": False,
                        },
                        {
                            "metric_key": "rpm",
                            "label": "转速",
                            "unit": "RPM",
                            "severity": "warning",
                            "enabled": False,
                        },
                    ],
                },
                headers=admin_hdrs,
            )
            assert vib_resp.status_code == 201, vib_resp.text
            vib_token = vib_resp.json()["ingest_token"]

            # Extreme disabled core values (temp=140, current=95, rpm=0) with normal vibration=2.1 -> ZERO alert!
            vib_safe = client.post(
                "/api/ingest/http/vib-only-01",
                json={
                    "temperature": 140.0,
                    "vibration": 2.1,
                    "current": 95.0,
                    "rpm": 0.0,
                },
                headers={"X-Device-Token": vib_token},
            )
            assert vib_safe.status_code == 200, vib_safe.text
            vib_safe_data = HttpTelemetryIngestResponse.model_validate(vib_safe.json())
            assert vib_safe_data.is_anomaly is False
            assert vib_safe_data.alerts_created == []
            assert vib_safe_data.health_score == 100.0

            mcp_svc = TelemetryMcpService(app.state.runtime.session_factory)
            det_safe = mcp_svc.detect_device_anomaly({"device_id": "vib-only-01"})
            assert det_safe.is_anomaly is False
            assert det_safe.health_score == 100.0

            # Now breach enabled vibration=7.0 (> 6.5) -> triggers critical high_vibration alert & fault!
            vib_breach = client.post(
                "/api/ingest/http/vib-only-01",
                json={
                    "temperature": 140.0,
                    "vibration": 7.0,
                    "current": 95.0,
                    "rpm": 0.0,
                },
                headers={"X-Device-Token": vib_token},
            )
            assert vib_breach.status_code == 200
            vib_breach_data = HttpTelemetryIngestResponse.model_validate(vib_breach.json())
            assert vib_breach_data.is_anomaly is True
            assert vib_breach_data.device_status == DeviceStatus.FAULT
            assert len(vib_breach_data.alerts_created) == 1

            vib_alerts = client.get(
                "/api/alerts",
                params={"device_id": "vib-only-01"},
                headers=admin_hdrs,
            ).json()["alerts"]
            assert len(vib_alerts) == 1
            assert vib_alerts[0]["category"] == "high_vibration"
            assert vib_alerts[0]["severity"] == "critical"
    finally:
        http_server.shutdown()
        http_server.server_close()


# ---------------------------------------------------------------------------
# 5. Legacy SQLite Schema Migration (Lossless & Idempotent Double init_db())
# ---------------------------------------------------------------------------


def test_legacy_device_metrics_migration_adds_severity_and_enabled_idempotently(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "legacy_device_metrics_v1.db"
    now_iso = "2026-12-21T08:00:00+00:00"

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
            CREATE TABLE device_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id VARCHAR(64) NOT NULL,
                metric_key VARCHAR(48) NOT NULL,
                display_name VARCHAR(64) NOT NULL,
                unit VARCHAR(24) NOT NULL DEFAULT '',
                min_threshold FLOAT,
                max_threshold FLOAT,
                precision INTEGER NOT NULL DEFAULT 1,
                visible BOOLEAN NOT NULL DEFAULT 1,
                source VARCHAR(16) NOT NULL DEFAULT 'custom',
                sort_order INTEGER NOT NULL DEFAULT 100,
                last_value FLOAT,
                last_seen_at DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            INSERT INTO devices VALUES (
                'legacy-press-01', '历史液压机', 'line-a', 'hydraulic_press',
                'running', 68.0, 6.5, 42.0, '{now_iso}', '{now_iso}'
            );
            INSERT INTO device_metrics
                (device_id, metric_key, display_name, unit, min_threshold, max_threshold,
                 precision, visible, source, sort_order, last_value, last_seen_at, created_at, updated_at)
            VALUES
                ('legacy-press-01', 'oil_pressure_bar', '主缸油压', 'bar', 4.5, 22.0,
                 1, 1, 'custom', 110, 12.5, '{now_iso}', '{now_iso}', '{now_iso}');
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    db_url = _sqlite_url(db_file)
    eng1 = init_db(db_url)
    eng1.dispose()
    eng2 = init_db(db_url)
    try:
        cols = {c["name"] for c in inspect(eng2).get_columns("device_metrics")}
        assert "severity" in cols
        assert "enabled" in cols

        sf = get_session_factory(eng2)
        with sf() as session:
            row = session.scalar(
                select(DeviceMetric).where(
                    DeviceMetric.device_id == "legacy-press-01",
                    DeviceMetric.metric_key == "oil_pressure_bar",
                )
            )
            assert row is not None
            assert row.display_name == "主缸油压"
            assert row.min_threshold == 4.5
            assert row.max_threshold == 22.0
            assert row.severity == "warning"
            assert row.enabled is True

        # Readonly SQL guardrail remains intact after migration
        ro_rows = execute_readonly_sql(
            db_file,
            "SELECT metric_key, severity, enabled FROM device_metrics WHERE device_id = 'legacy-press-01'",
        )
        assert len(ro_rows) == 1
        assert ro_rows[0]["severity"] == "warning"
        assert ro_rows[0]["enabled"] == 1

        with pytest.raises(SqlGuardrailError):
            execute_readonly_sql(db_file, "UPDATE device_metrics SET enabled = 0")
    finally:
        eng2.dispose()


# ---------------------------------------------------------------------------
# 6. PR #33 Review Regression Suite (P1-1, P1-2, P2-3)
# ---------------------------------------------------------------------------


def test_p1_1_builtin_clear_max_threshold_and_merged_min_max_conflict_422(
    tmp_path: Path,
) -> None:
    """Verify clearing builtin max_threshold is respected (no false alarm) and conflicts yield 422."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_1_builtin_clear_max.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # 1. cnc_machine with temperature {min_threshold: 15.0, max_threshold: None}
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "cnc-minonly-01",
                "name": "仅下限温控 CNC 01",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "metric_rules": [
                    {
                        "metric_key": "temperature",
                        "label": "主轴温度",
                        "unit": "°C",
                        "min_threshold": 15.0,
                        "max_threshold": None,
                        "severity": "critical",
                        "enabled": True,
                    },
                    {
                        "metric_key": "vibration",
                        "label": "主轴振动",
                        "unit": "mm/s",
                        "max_threshold": 6.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert create_resp.status_code == 201, create_resp.text
        created = DeviceCreatedResponse.model_validate(create_resp.json())
        tok = created.ingest_token
        temp_rule = next(r for r in created.device.metric_rules if r.metric_key == "temperature")
        assert temp_rule.min_threshold == 15.0
        assert temp_rule.max_threshold is None

        # Verify GET /metrics also faithfully reports max_threshold=None
        metrics_data = DeviceMetricListResponse.model_validate(
            client.get("/api/devices/cnc-minonly-01/metrics", headers=admin_hdrs).json()
        )
        temp_metric = next(m for m in metrics_data.items if m.metric_key == "temperature")
        assert temp_metric.min_threshold == 15.0
        assert temp_metric.max_threshold is None

        # Push 77.0°C (> legacy default 75.0°C) -> MUST NOT trigger over_temperature false alarm!
        r_hi = client.post(
            "/api/ingest/http/cnc-minonly-01",
            json={"temperature": 77.0, "vibration": 2.0, "current": 15.0, "rpm": 3000.0},
            headers={"X-Device-Token": tok},
        )
        assert r_hi.status_code == 200, r_hi.text
        hi_data = HttpTelemetryIngestResponse.model_validate(r_hi.json())
        assert hi_data.is_anomaly is False
        assert hi_data.alerts_created == []

        # Push 10.0°C (< 15.0°C min_threshold) -> triggers lower-bound over_temperature critical alert!
        r_lo = client.post(
            "/api/ingest/http/cnc-minonly-01",
            json={"temperature": 10.0, "vibration": 2.0, "current": 15.0, "rpm": 3000.0},
            headers={"X-Device-Token": tok},
        )
        assert r_lo.status_code == 200, r_lo.text
        lo_data = HttpTelemetryIngestResponse.model_validate(r_lo.json())
        assert lo_data.is_anomaly is True
        assert lo_data.device_status == DeviceStatus.FAULT
        assert len(lo_data.alerts_created) == 1
        alerts = client.get(
            "/api/alerts",
            params={"device_id": "cnc-minonly-01"},
            headers=admin_hdrs,
        ).json()["alerts"]
        assert alerts[0]["category"] == "over_temperature"
        assert alerts[0]["severity"] == "critical"
        assert "低于额定下限" in alerts[0]["message"]

        # 2. temperature {min_threshold: 80.0, max_threshold: None} where min > default 75.0 -> 201 (no 500!)
        create_hi_min = client.post(
            "/api/devices",
            json={
                "device_id": "cnc-himin-02",
                "name": "高温保温设备 02",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "metric_rules": [
                    {
                        "metric_key": "temperature",
                        "label": "保温腔温度",
                        "unit": "°C",
                        "min_threshold": 80.0,
                        "max_threshold": None,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert create_hi_min.status_code == 201, create_hi_min.text
        hi_min_tok = create_hi_min.json()["ingest_token"]
        hi_min_rule = next(
            r for r in create_hi_min.json()["device"]["metric_rules"] if r["metric_key"] == "temperature"
        )
        assert hi_min_rule["min_threshold"] == 80.0
        assert hi_min_rule["max_threshold"] is None

        # 85°C is normal (>= 80, no max), 70°C breaches lower bound (< 80)
        assert (
            client.post(
                "/api/ingest/http/cnc-himin-02",
                json={"temperature": 85.0, "vibration": 1.0, "current": 10.0, "rpm": 2000.0},
                headers={"X-Device-Token": hi_min_tok},
            ).json()["is_anomaly"]
            is False
        )
        assert (
            client.post(
                "/api/ingest/http/cnc-himin-02",
                json={"temperature": 70.0, "vibration": 1.0, "current": 10.0, "rpm": 2000.0},
                headers={"X-Device-Token": hi_min_tok},
            ).json()["is_anomaly"]
            is True
        )

        # 3. Conflicting legacy + metric_rules merged bounds -> 422 (never 500!)
        conflict_rpm_post = client.post(
            "/api/devices",
            json={
                "device_id": "conflict-rpm-01",
                "name": "冲突转速规则设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "rpm_min_threshold": 2000.0,
                "metric_rules": [
                    {
                        "metric_key": "rpm",
                        "label": "主轴转速",
                        "unit": "RPM",
                        "min_threshold": 500.0,
                        "max_threshold": 1500.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert conflict_rpm_post.status_code == 422, conflict_rpm_post.text
        assert ApiErrorResponse.model_validate(conflict_rpm_post.json()).error_code == "VALIDATION_ERROR"

        conflict_temp_post = client.post(
            "/api/devices",
            json={
                "device_id": "conflict-temp-01",
                "name": "冲突温度规则设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "temp_threshold": 60.0,
                "metric_rules": [
                    {
                        "metric_key": "temperature",
                        "label": "温度",
                        "unit": "°C",
                        "min_threshold": 70.0,
                        "max_threshold": 90.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert conflict_temp_post.status_code == 422, conflict_temp_post.text

        # Same merged conflict on PATCH /api/devices/{id} -> 422 (never 500!)
        conflict_rpm_patch = client.patch(
            "/api/devices/cnc-minonly-01",
            json={
                "rpm_min_threshold": 2000.0,
                "metric_rules": [
                    {
                        "metric_key": "rpm",
                        "label": "主轴转速",
                        "unit": "RPM",
                        "min_threshold": 500.0,
                        "max_threshold": 1500.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert conflict_rpm_patch.status_code == 422, conflict_rpm_patch.text

        # P2-3: > 24 non-builtin custom metrics in metric_rules -> 422
        too_many_custom = [
            {"metric_key": f"custom_m_{i:02d}", "label": f"扩展指标 {i}", "max_threshold": 100.0}
            for i in range(25)
        ]
        r_cap = client.post(
            "/api/devices",
            json={
                "device_id": "too-many-custom-01",
                "name": "超额扩展指标测试",
                "line_id": "line-a",
                "device_type": "generic_industrial",
                "protocol": "http",
                "simulator_enabled": False,
                "metric_rules": too_many_custom,
            },
            headers=admin_hdrs,
        )
        assert r_cap.status_code == 422, r_cap.text


def test_p1_2_builtin_min_threshold_preserved_across_metrics_patch_and_legacy_device_patch(
    tmp_path: Path,
) -> None:
    """Verify core min_threshold survives /metrics/{key} PATCH and legacy /devices/{id} PATCH."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "p1_2_preserve_min.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_hdrs, _ = _login_headers(client, "admin", "admin123")

        # Create device with temperature min=15.0, max=80.0
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "preserve-min-01",
                "name": "双限温控设备 01",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
                "metric_rules": [
                    {
                        "metric_key": "temperature",
                        "label": "主轴温度",
                        "unit": "°C",
                        "min_threshold": 15.0,
                        "max_threshold": 80.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                    {
                        "metric_key": "vibration",
                        "label": "主轴振动",
                        "unit": "mm/s",
                        "max_threshold": 6.0,
                        "severity": "warning",
                        "enabled": True,
                    },
                ],
            },
            headers=admin_hdrs,
        )
        assert create_resp.status_code == 201, create_resp.text

        # 1. PATCH /api/devices/{id}/metrics/temperature (severity / display_name / enabled)
        p_meta = client.patch(
            "/api/devices/preserve-min-01/metrics/temperature",
            json={"display_name": "主轴核心温度", "severity": "critical", "enabled": True},
            headers=admin_hdrs,
        )
        assert p_meta.status_code == 200, p_meta.text
        assert p_meta.json()["min_threshold"] == 15.0
        assert p_meta.json()["max_threshold"] == 80.0
        assert p_meta.json()["severity"] == "critical"

        # 2. Legacy PATCH /api/devices/{id} updating ONLY vibration_threshold -> temperature.min_threshold intact!
        p_vib = client.patch(
            "/api/devices/preserve-min-01",
            json={"vibration_threshold": 8.0},
            headers=admin_hdrs,
        )
        assert p_vib.status_code == 200, p_vib.text
        vib_dev = DeviceItem.model_validate(p_vib.json())
        rules_after_vib = {r.metric_key: r for r in vib_dev.metric_rules}
        assert rules_after_vib["temperature"].min_threshold == 15.0
        assert rules_after_vib["temperature"].max_threshold == 80.0
        assert rules_after_vib["vibration"].max_threshold == 8.0

        # 3. Legacy PATCH updating temp_threshold to valid 85.0 preserves min_threshold=15.0
        p_temp_ok = client.patch(
            "/api/devices/preserve-min-01",
            json={"temp_threshold": 85.0},
            headers=admin_hdrs,
        )
        assert p_temp_ok.status_code == 200, p_temp_ok.text
        rules_after_temp = {r.metric_key: r for r in DeviceItem.model_validate(p_temp_ok.json()).metric_rules}
        assert rules_after_temp["temperature"].min_threshold == 15.0
        assert rules_after_temp["temperature"].max_threshold == 85.0

        # 4. Legacy PATCH lowering temp_threshold <= existing min_threshold (15.0) -> 422 (no 500!)
        p_temp_bad = client.patch(
            "/api/devices/preserve-min-01",
            json={"temp_threshold": 15.0},
            headers=admin_hdrs,
        )
        assert p_temp_bad.status_code == 422, p_temp_bad.text
        assert ApiErrorResponse.model_validate(p_temp_bad.json()).error_code == "VALIDATION_ERROR"

        # 5. Direct PATCH /metrics/temperature updating min_threshold works & rejects min >= max (422)
        p_min_ok = client.patch(
            "/api/devices/preserve-min-01/metrics/temperature",
            json={"min_threshold": 18.5},
            headers=admin_hdrs,
        )
        assert p_min_ok.status_code == 200, p_min_ok.text
        assert p_min_ok.json()["min_threshold"] == 18.5
        assert p_min_ok.json()["max_threshold"] == 85.0

        p_min_bad = client.patch(
            "/api/devices/preserve-min-01/metrics/temperature",
            json={"min_threshold": 90.0},
            headers=admin_hdrs,
        )
        assert p_min_bad.status_code == 422, p_min_bad.text

