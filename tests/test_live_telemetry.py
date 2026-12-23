"""Tests for the continuous live telemetry stream, rolling-window pruning, and lifespan isolation."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import AlertStatus, DeviceStatus, DeviceTelemetryResponse
from ind_ops_mas.db import (
    Alert,
    Device,
    TelemetryRecord,
    get_session_factory,
    init_db,
    seed_sample_devices,
)
from ind_ops_mas.mqtt import (
    DEFAULT_LIVE_FAULT_SCENARIOS,
    LiveTelemetryStream,
    prune_telemetry_history,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_db(tmp_path: Path, name: str) -> tuple[sessionmaker[Session], object]:
    db_file = tmp_path / name
    engine = init_db(_sqlite_url(db_file))
    session_factory = get_session_factory(engine)
    with session_factory() as session:
        seed_sample_devices(session)
    return session_factory, engine


def test_live_stream_smooth_evolution_alert_dedup_and_local_fallback(tmp_path: Path) -> None:
    session_factory, engine = _make_db(tmp_path, "live_evolution.db")
    try:
        mqtt_states: list[bool] = []
        stream = LiveTelemetryStream(
            session_factory,
            interval_seconds=1.0,
            max_records_per_device=50,
            mqtt_host="127.0.0.1",
            mqtt_port=18998,  # Unbound port -> forces automatic local direct fallback
            seed=2026,
            on_mqtt_status_change=mqtt_states.append,
        )

        base_ts = datetime(2026, 12, 23, 8, 0, 0, tzinfo=timezone.utc)
        reports = [
            stream.run_tick(now=base_ts + timedelta(seconds=i * 2.5))
            for i in range(8)
        ]

        assert all(r.mode == "local_direct" for r in reports)
        assert all(r.devices_processed == 6 for r in reports)
        assert all(r.telemetry_inserted == 6 for r in reports)
        assert stream.mqtt_connected is False
        assert stream.tick_count == 8

        with session_factory() as session:
            # 1. CNC-01 overheat: timestamps strictly advance and temperature evolves smoothly
            cnc_rows = list(
                session.scalars(
                    select(TelemetryRecord)
                    .where(TelemetryRecord.device_id == "cnc-01")
                    .order_by(TelemetryRecord.ts.asc(), TelemetryRecord.id.asc())
                ).all()
            )
            assert len(cnc_rows) == 8
            assert all(cnc_rows[i].ts < cnc_rows[i + 1].ts for i in range(len(cnc_rows) - 1))
            assert len({r.temperature for r in cnc_rows}) >= 4
            assert cnc_rows[-1].temperature > 75.0
            assert cnc_rows[-1].is_anomaly is True

            # 2. Healthy devices (comp-01, robot-01) stay inside rated envelope with 0 alerts
            for healthy_id in ("comp-01", "robot-01"):
                healthy_alerts = list(
                    session.scalars(select(Alert).where(Alert.device_id == healthy_id)).all()
                )
                assert healthy_alerts == []
                healthy_rows = list(
                    session.scalars(
                        select(TelemetryRecord).where(TelemetryRecord.device_id == healthy_id)
                    ).all()
                )
                assert len(healthy_rows) == 8
                assert all(not r.is_anomaly for r in healthy_rows)

            # 3. Alert deduplication: repeated ticks must NOT spam duplicate open alerts
            for dev_id in DEFAULT_LIVE_FAULT_SCENARIOS:
                open_alerts = list(
                    session.scalars(
                        select(Alert).where(
                            Alert.device_id == dev_id,
                            Alert.status == AlertStatus.OPEN.value,
                        )
                    ).all()
                )
                categories = [a.category for a in open_alerts]
                assert len(categories) == len(set(categories))
                assert len(open_alerts) >= 1
    finally:
        engine.dispose()


def test_live_stream_respects_maintenance_cooldown_and_offline_skip(tmp_path: Path) -> None:
    session_factory, engine = _make_db(tmp_path, "live_status.db")
    try:
        with session_factory() as session:
            cnc = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            comp = session.scalar(select(Device).where(Device.device_id == "comp-01"))
            assert cnc is not None and comp is not None
            cnc.status = DeviceStatus.MAINTENANCE.value
            comp.status = DeviceStatus.OFFLINE.value
            session.commit()

        stream = LiveTelemetryStream(
            session_factory,
            mqtt_port=18998,
            seed=7,
        )
        base_ts = datetime(2026, 12, 23, 9, 0, 0, tzinfo=timezone.utc)
        for i in range(6):
            report = stream.run_tick(now=base_ts + timedelta(seconds=i * 2.5))
            # comp-01 is offline -> skipped; remaining 5 devices processed
            assert report.devices_processed == 5

        with session_factory() as session:
            comp_count = session.scalar(
                select(func.count(TelemetryRecord.id)).where(TelemetryRecord.device_id == "comp-01")
            )
            assert comp_count == 0

            cnc_rows = list(
                session.scalars(
                    select(TelemetryRecord)
                    .where(TelemetryRecord.device_id == "cnc-01")
                    .order_by(TelemetryRecord.ts.asc(), TelemetryRecord.id.asc())
                ).all()
            )
            assert len(cnc_rows) == 6
            # Maintenance device cools down and stops spinning without throwing anomalies
            assert cnc_rows[-1].temperature < cnc_rows[0].temperature
            assert cnc_rows[-1].rpm == 0.0
            assert cnc_rows[-1].is_anomaly is False
            cnc_dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert cnc_dev is not None
            assert cnc_dev.status == DeviceStatus.MAINTENANCE.value
    finally:
        engine.dispose()


def test_rolling_window_pruning_caps_rows_per_device(tmp_path: Path) -> None:
    session_factory, engine = _make_db(tmp_path, "rolling_cap.db")
    try:
        max_cap = 22
        stream = LiveTelemetryStream(
            session_factory,
            max_records_per_device=max_cap,
            mqtt_port=18998,
            seed=99,
        )
        base_ts = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
        total_pruned = 0
        for i in range(30):
            report = stream.run_tick(now=base_ts + timedelta(seconds=i * 2.5))
            total_pruned += report.records_pruned

        # 30 ticks - 22 cap = 8 excess rows per device * 6 devices = 48 pruned rows
        assert total_pruned == 48

        with session_factory() as session:
            for dev_id in ("cnc-01", "pump-01", "motor-01", "comp-01", "robot-01", "conveyor-01"):
                rows = list(
                    session.scalars(
                        select(TelemetryRecord)
                        .where(TelemetryRecord.device_id == dev_id)
                        .order_by(TelemetryRecord.ts.asc(), TelemetryRecord.id.asc())
                    ).all()
                )
                assert len(rows) == max_cap
                # Must retain the newest window ending at tick #29
                assert rows[-1].ts == base_ts + timedelta(seconds=29 * 2.5)
                assert rows[0].ts == base_ts + timedelta(seconds=8 * 2.5)

            # Direct prune helper also reduces further cleanly
            extra_pruned = prune_telemetry_history(session, ["cnc-01"], max_records_per_device=10)
            session.commit()
            assert extra_pruned == 12
            remaining_cnc = session.scalar(
                select(func.count(TelemetryRecord.id)).where(TelemetryRecord.device_id == "cnc-01")
            )
            assert remaining_cnc == 10
    finally:
        engine.dispose()


def test_fastapi_lifespan_isolates_live_stream_by_default_and_runs_when_enabled(
    tmp_path: Path,
) -> None:
    # 1. Default settings keep live_telemetry=False (zero background threads in unit tests)
    default_cfg = Settings(_env_file=None)
    assert default_cfg.live_telemetry is False

    app_static = create_app(
        db_url=_sqlite_url(tmp_path / "static_default.db"),
        settings=default_cfg,
        mount_frontend=False,
    )
    with TestClient(app_static) as client:
        assert app_static.state.runtime.live_stream is None
        r1 = DeviceTelemetryResponse.model_validate(
            client.get("/api/devices/cnc-01/telemetry?limit=5").json()
        )
        time.sleep(0.35)
        r2 = DeviceTelemetryResponse.model_validate(
            client.get("/api/devices/cnc-01/telemetry?limit=5").json()
        )
        assert r1.records[-1].id == r2.records[-1].id
        assert r1.records[-1].ts == r2.records[-1].ts

    # 2. Explicitly enabling live_telemetry starts stream during lifespan and stops cleanly on exit
    live_cfg = Settings(
        _env_file=None,
        live_telemetry=True,
        live_telemetry_interval_seconds=0.25,
        live_telemetry_max_records_per_device=20,
        mqtt_port=18998,
    )
    app_live = create_app(
        db_url=_sqlite_url(tmp_path / "live_enabled.db"),
        settings=live_cfg,
        mount_frontend=False,
    )
    stream_ref: LiveTelemetryStream | None = None
    with TestClient(app_live) as client:
        stream_ref = app_live.state.runtime.live_stream
        assert isinstance(stream_ref, LiveTelemetryStream)
        assert stream_ref.is_running is True

        # Wait for at least 2 ticks to land
        deadline = time.monotonic() + 4.0
        while stream_ref.tick_count < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert stream_ref.tick_count >= 2

        sample_a = DeviceTelemetryResponse.model_validate(
            client.get("/api/devices/cnc-01/telemetry?limit=5").json()
        )
        prev_ticks = stream_ref.tick_count
        deadline = time.monotonic() + 4.0
        while stream_ref.tick_count < prev_ticks + 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        sample_b = DeviceTelemetryResponse.model_validate(
            client.get("/api/devices/cnc-01/telemetry?limit=5").json()
        )

        assert sample_b.records[-1].id > sample_a.records[-1].id
        assert sample_b.records[-1].ts > sample_a.records[-1].ts

    # Lifespan exit must stop background thread cleanly
    assert stream_ref is not None
    assert stream_ref.is_running is False
    assert app_live.state.runtime.live_stream is None
