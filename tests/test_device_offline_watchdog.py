"""Tests for external device heartbeat staleness watchdog, offline transitions, and auto-recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect, select

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AlertListResponse,
    AlertSeverity,
    AlertStatus,
    DeviceCreatedResponse,
    DeviceListResponse,
    DeviceStatus,
    DeviceStatusPayload,
    HttpTelemetryIngestResponse,
    MqttChannel,
    ProductionLineListResponse,
    TelemetryPayload,
    build_mqtt_topic,
)
from ind_ops_mas.db import Alert, Device, init_db
from ind_ops_mas.mqtt import (
    MqttTelemetryIngestor,
    sweep_stale_devices,
    sweep_stale_devices_to_db,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "_env_file": None,
        "auth_required": False,
        "live_telemetry": False,
        "embedded_mqtt_broker": False,
        "mqtt_enabled": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _get_line_online_count(client: TestClient, line_id: str) -> int:
    lines = ProductionLineListResponse.model_validate(client.get("/api/lines").json()).lines
    line = next(item for item in lines if item.line_id == line_id)
    return line.online_count


def _get_device_status(client: TestClient, device_id: str) -> DeviceStatus:
    devices = DeviceListResponse.model_validate(client.get("/api/devices").json()).devices
    dev = next(item for item in devices if item.device_id == device_id)
    return dev.status


def test_device_offline_timeout_setting_env_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IND_OPS_DEVICE_OFFLINE_TIMEOUT_SEC", raising=False)
    default_cfg = Settings(_env_file=None)
    assert default_cfg.device_offline_timeout_sec == 30

    monkeypatch.setenv("IND_OPS_DEVICE_OFFLINE_TIMEOUT_SEC", "45")
    env_cfg = Settings(_env_file=None)
    assert env_cfg.device_offline_timeout_sec == 45

    with pytest.raises(ValidationError):
        Settings(_env_file=None, device_offline_timeout_sec=9)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, device_offline_timeout_sec=3601)

    with pytest.raises(ValueError, match="timeout_seconds must be > 0"):
        sweep_stale_devices_to_db(None, timeout_seconds=0)  # type: ignore[arg-type]


def test_external_mqtt_device_timeout_marks_offline_dedups_alert_and_recovers(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "mqtt_watchdog.db"),
        settings=_make_settings(device_offline_timeout_sec=30),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)

        base_online_a = _get_line_online_count(client, "line-a")

        # 1. Newly registered external MQTT device starts offline (awaiting first frame)
        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "ext-mqtt-01",
                "name": "外部 MQTT 温振节点 01",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "mqtt",
                "simulator_enabled": False,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = DeviceCreatedResponse.model_validate(create_resp.json())
        assert created.device.status == DeviceStatus.OFFLINE
        assert _get_line_online_count(client, "line-a") == base_online_a

        # 2. First normal MQTT telemetry brings the device online immediately
        t0 = datetime(2026, 12, 26, 8, 0, 0, tzinfo=timezone.utc)
        topic = "factory/line-a/ext-mqtt-01/telemetry"
        ingest_res = ingestor.ingest_to_db(
            topic,
            TelemetryPayload(
                device_id="ext-mqtt-01",
                line_id="line-a",
                ts=t0,
                temperature=58.0,
                vibration=2.4,
                current=22.0,
                rpm=3100.0,
                health_score=96.0,
                is_anomaly=False,
            ),
        )
        assert ingest_res.device_status_updated is True
        assert ingest_res.is_anomaly is False
        assert _get_device_status(client, "ext-mqtt-01") == DeviceStatus.RUNNING
        assert _get_line_online_count(client, "line-a") == base_online_a + 1

        # 3. Within timeout (t0 + 20s): watchdog keeps device online
        early_sweep = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=20),
        )
        assert early_sweep.marked_offline == ()
        assert _get_device_status(client, "ext-mqtt-01") == DeviceStatus.RUNNING

        # 4. Past timeout (t0 + 35s): watchdog transitions device to offline,
        #    decrements line online_count, and creates one critical comm_loss alert
        stale_sweep = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=35),
        )
        assert stale_sweep.marked_offline == ("ext-mqtt-01",)
        assert len(stale_sweep.alerts_created) == 1
        assert _get_device_status(client, "ext-mqtt-01") == DeviceStatus.OFFLINE
        assert _get_line_online_count(client, "line-a") == base_online_a

        offline_devices = DeviceListResponse.model_validate(
            client.get("/api/devices", params={"status": "offline"}).json()
        ).devices
        assert any(d.device_id == "ext-mqtt-01" for d in offline_devices)

        alerts_after = AlertListResponse.model_validate(
            client.get("/api/alerts", params={"device_id": "ext-mqtt-01"}).json()
        ).alerts
        comm_alerts = [a for a in alerts_after if a.category == "comm_loss"]
        assert len(comm_alerts) == 1
        assert comm_alerts[0].severity == AlertSeverity.CRITICAL
        assert comm_alerts[0].status == AlertStatus.OPEN

        # 5. Repeated sweep is idempotent and does NOT create duplicate comm_loss alerts
        repeat_sweep = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=90),
        )
        assert repeat_sweep.marked_offline == ()
        assert repeat_sweep.alerts_created == ()
        alerts_repeat = AlertListResponse.model_validate(
            client.get("/api/alerts", params={"device_id": "ext-mqtt-01"}).json()
        ).alerts
        assert len([a for a in alerts_repeat if a.category == "comm_loss"]) == 1

        # 6. Simulated built-in devices (simulator_enabled=True) were NOT disrupted
        assert _get_device_status(client, "cnc-01") != DeviceStatus.OFFLINE

        # 7. Device resumes sending normal MQTT telemetry -> recovers to running & resolves comm_loss
        t_recover = t0 + timedelta(seconds=120)
        recover_res = ingestor.ingest_to_db(
            topic,
            TelemetryPayload(
                device_id="ext-mqtt-01",
                line_id="line-a",
                ts=t_recover,
                temperature=60.5,
                vibration=2.6,
                current=23.0,
                rpm=3120.0,
                health_score=95.0,
                is_anomaly=False,
            ),
        )
        assert recover_res.device_status_updated is True
        assert recover_res.is_anomaly is False
        assert recover_res.health_score is not None and recover_res.health_score > 80.0
        assert _get_device_status(client, "ext-mqtt-01") == DeviceStatus.RUNNING
        assert _get_line_online_count(client, "line-a") == base_online_a + 1

        alerts_recovered = AlertListResponse.model_validate(
            client.get("/api/alerts", params={"device_id": "ext-mqtt-01"}).json()
        ).alerts
        comm_after_recover = [a for a in alerts_recovered if a.category == "comm_loss"]
        assert len(comm_after_recover) == 1
        assert comm_after_recover[0].status == AlertStatus.RESOLVED
        assert comm_after_recover[0].resolved_at is not None


def test_external_http_device_timeout_marks_offline_and_recovers_on_push(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "http_watchdog.db"),
        settings=_make_settings(device_offline_timeout_sec=30),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        sf = app.state.runtime.session_factory
        base_online_b = _get_line_online_count(client, "line-b")

        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "ext-http-01",
                "name": "外部 HTTP 边缘网关 01",
                "line_id": "line-b",
                "device_type": "hydraulic_pump",
                "protocol": "http",
                "simulator_enabled": False,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = DeviceCreatedResponse.model_validate(create_resp.json())
        token = created.ingest_token
        assert created.device.status == DeviceStatus.OFFLINE

        # 1. Push normal HTTP telemetry -> transitions offline -> running
        t0 = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
        push1 = client.post(
            "/api/ingest/http/ext-http-01",
            json={
                "temperature": 52.0,
                "vibration": 2.2,
                "current": 16.0,
                "rpm": 1750.0,
                "timestamp": t0.isoformat(),
            },
            headers={"X-Device-Token": token},
        )
        assert push1.status_code == 200, push1.text
        ing1 = HttpTelemetryIngestResponse.model_validate(push1.json())
        assert ing1.device_status == DeviceStatus.RUNNING
        assert ing1.is_anomaly is False
        assert _get_line_online_count(client, "line-b") == base_online_b + 1

        # 2. Stop pushing past timeout -> watchdog marks offline + comm_loss alert
        sweep_res = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=31),
        )
        assert sweep_res.marked_offline == ("ext-http-01",)
        assert len(sweep_res.alerts_created) == 1
        assert _get_device_status(client, "ext-http-01") == DeviceStatus.OFFLINE
        assert _get_line_online_count(client, "line-b") == base_online_b

        # 3. Resume HTTP push -> recovers to running & resolves comm_loss alert
        t1 = t0 + timedelta(seconds=60)
        push2 = client.post(
            "/api/ingest/http/ext-http-01",
            json={
                "temperature": 54.0,
                "vibration": 2.5,
                "current": 17.0,
                "rpm": 1740.0,
                "timestamp": t1.isoformat(),
            },
            headers={"X-Device-Token": token},
        )
        assert push2.status_code == 200, push2.text
        ing2 = HttpTelemetryIngestResponse.model_validate(push2.json())
        assert ing2.device_status == DeviceStatus.RUNNING
        assert ing2.is_anomaly is False
        assert _get_device_status(client, "ext-http-01") == DeviceStatus.RUNNING
        assert _get_line_online_count(client, "line-b") == base_online_b + 1

        open_comm = client.get(
            "/api/alerts",
            params={"device_id": "ext-http-01", "status": "open"},
        ).json()["alerts"]
        assert all(a["category"] != "comm_loss" for a in open_comm)


def test_alerting_external_device_transitions_to_offline_and_deduplicates_comm_loss(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "alerting_offline.db"),
        settings=_make_settings(device_offline_timeout_sec=30),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)

        create_resp = client.post(
            "/api/devices",
            json={
                "device_id": "ext-alert-01",
                "name": "过温外部主轴 01",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "mqtt",
                "simulator_enabled": False,
                "temp_threshold": 70.0,
            },
        )
        assert create_resp.status_code == 201

        # 1. Trigger critical overheat -> device enters FAULT with open over_temperature alert
        t0 = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
        res = ingestor.ingest_to_db(
            "factory/line-a/ext-alert-01/telemetry",
            TelemetryPayload(
                device_id="ext-alert-01",
                line_id="line-a",
                ts=t0,
                temperature=92.0,
                vibration=3.0,
                current=25.0,
                rpm=3100.0,
                health_score=40.0,
                is_anomaly=True,
            ),
        )
        assert res.is_anomaly is True
        assert _get_device_status(client, "ext-alert-01") == DeviceStatus.FAULT

        # 2. Device is manually powered off -> past timeout, status MUST transition fault -> offline
        sweep = sweep_stale_devices_to_db(
            sf,
            timeout_seconds=30,
            now=t0 + timedelta(seconds=40),
        )
        assert sweep.marked_offline == ("ext-alert-01",)
        assert _get_device_status(client, "ext-alert-01") == DeviceStatus.OFFLINE

        # Prior over_temperature alert remains open AND one comm_loss alert was added
        open_alerts = AlertListResponse.model_validate(
            client.get(
                "/api/alerts",
                params={"device_id": "ext-alert-01", "status": "open"},
            ).json()
        ).alerts
        categories = {a.category for a in open_alerts}
        assert "over_temperature" in categories
        assert "comm_loss" in categories

        # 3. Resuming with breaching telemetry transitions offline -> fault/warning (not stuck offline)
        res_breach = ingestor.ingest_to_db(
            "factory/line-a/ext-alert-01/telemetry",
            TelemetryPayload(
                device_id="ext-alert-01",
                line_id="line-a",
                ts=t0 + timedelta(seconds=60),
                temperature=88.0,
                vibration=3.0,
                current=25.0,
                rpm=3100.0,
                health_score=45.0,
                is_anomaly=True,
            ),
        )
        assert res_breach.device_status_updated is True
        assert _get_device_status(client, "ext-alert-01") == DeviceStatus.FAULT


def test_explicit_mqtt_status_offline_immediate_and_maintenance_lock_preserved(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "explicit_status_and_maint.db"),
        settings=_make_settings(device_offline_timeout_sec=30),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        sf = app.state.runtime.session_factory
        ingestor = MqttTelemetryIngestor(sf)

        for dev_id in ("ext-status-01", "ext-maint-01"):
            r = client.post(
                "/api/devices",
                json={
                    "device_id": dev_id,
                    "name": f"测试设备 {dev_id}",
                    "line_id": "line-a",
                    "device_type": "cnc_machine",
                    "protocol": "mqtt",
                    "simulator_enabled": False,
                    "status": "running",
                },
            )
            assert r.status_code == 201

        t0 = datetime(2026, 12, 26, 11, 0, 0, tzinfo=timezone.utc)

        # 1. Explicit MQTT /status offline takes immediate effect (zero watchdog delay)
        st_topic = build_mqtt_topic("line-a", "ext-status-01", MqttChannel.STATUS)
        st_res = ingestor.ingest_to_db(
            st_topic,
            DeviceStatusPayload(
                device_id="ext-status-01",
                line_id="line-a",
                ts=t0,
                status=DeviceStatus.OFFLINE,
                message="LWT disconnect",
            ),
        )
        assert st_res.device_status_updated is True
        assert len(st_res.alerts_created) == 1
        assert _get_device_status(client, "ext-status-01") == DeviceStatus.OFFLINE

        # 2. Maintenance-locked device is NEVER overwritten to offline by heartbeat watchdog
        assert (
            client.patch("/api/devices/ext-maint-01", json={"status": "maintenance"}).status_code
            == 200
        )
        with sf() as session:
            sweep_res = sweep_stale_devices(
                session,
                timeout_seconds=30,
                now=t0 + timedelta(hours=2),
            )
            session.commit()
        assert "ext-maint-01" not in sweep_res.marked_offline
        assert _get_device_status(client, "ext-maint-01") == DeviceStatus.MAINTENANCE
        maint_alerts = client.get("/api/alerts", params={"device_id": "ext-maint-01"}).json()[
            "alerts"
        ]
        assert maint_alerts == []


def test_lifespan_starts_and_cancels_offline_watchdog_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Speed up sweep cadence strictly inside this test to verify live lifespan background sweep
    monkeypatch.setattr("ind_ops_mas.api.app.DEFAULT_OFFLINE_SWEEP_INTERVAL_SECONDS", 0.05)

    app = create_app(
        db_url=_sqlite_url(tmp_path / "lifespan_watchdog.db"),
        settings=_make_settings(device_offline_timeout_sec=10),
        mount_frontend=False,
    )

    watchdog_task_ref: asyncio.Task[None] | None = None
    with TestClient(app) as client:
        watchdog_task_ref = app.state.runtime.offline_watchdog_task
        assert watchdog_task_ref is not None
        assert not watchdog_task_ref.done()

        # Register external device explicitly marked running with stale last_seen_at -> auto-swept
        r = client.post(
            "/api/devices",
            json={
                "device_id": "ext-bg-01",
                "name": "后台巡检验证设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "mqtt",
                "simulator_enabled": False,
                "status": "running",
            },
        )
        assert r.status_code == 201
        with app.state.runtime.session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "ext-bg-01"))
            assert dev is not None
            dev.last_seen_at = datetime.now(timezone.utc) - timedelta(seconds=60)
            session.commit()

        import time

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if _get_device_status(client, "ext-bg-01") == DeviceStatus.OFFLINE:
                break
            time.sleep(0.05)

        assert _get_device_status(client, "ext-bg-01") == DeviceStatus.OFFLINE
        with app.state.runtime.session_factory() as session:
            comm_alerts = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == "ext-bg-01",
                        Alert.category == "comm_loss",
                    )
                ).all()
            )
            assert len(comm_alerts) == 1

    # Lifespan teardown cancels and awaits watchdog task cleanly
    assert watchdog_task_ref is not None
    assert watchdog_task_ref.done()
    assert app.state.runtime.offline_watchdog_task is None


def test_sqlite_migration_adds_last_seen_at_column_idempotently(tmp_path: Path) -> None:
    db_url = _sqlite_url(tmp_path / "last_seen_migration.db")
    engine = init_db(db_url)
    try:
        cols = {c["name"] for c in inspect(engine).get_columns("devices")}
        assert "last_seen_at" in cols
    finally:
        engine.dispose()
