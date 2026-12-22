"""Comprehensive Stage 2A tests for MQTT simulator/ingestor, SOP RAG, 3 MCP servers, and SQL guardrails."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts import (
    MCP_TOOL_CATALOG,
    AlertEventPayload,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    DeviceStatus,
    DeviceStatusPayload,
    DraftWorkorderInput,
    McpServerName,
    MqttChannel,
    PendingApprovalResult,
    RunMode,
    SqlGuardrailError,
    TelemetryPayload,
    WorkorderPriority,
    WorkorderStatus,
    build_mqtt_topic,
    parse_mqtt_topic,
)
from ind_ops_mas.db import (
    SAMPLE_DEVICES,
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
    get_session_factory,
    init_db,
    seed_sample_devices,
)
from ind_ops_mas.mcp_servers import (
    KnowledgeMcpService,
    McpServerDisabledError,
    McpToolGateway,
    McpToolNotFoundError,
    TelemetryMcpService,
    WorkorderMcpService,
    build_knowledge_mcp_server,
    build_telemetry_mcp_server,
    build_workorder_mcp_server,
    execute_readonly_sql,
    open_readonly_sqlite_connection,
    resolve_default_sop_dir,
)
from ind_ops_mas.mqtt import (
    FaultInjection,
    FaultScenario,
    IndustrialMqttSimulator,
    MqttTelemetryIngestor,
    simulate_batch_to_db,
)


def _make_db(tmp_path: Path, name: str = "stage2a.db") -> tuple[Path, sessionmaker[Session], object]:
    db_file = tmp_path / name
    engine = init_db(f"sqlite:///{db_file.as_posix()}")
    session_factory = get_session_factory(engine)
    with session_factory() as session:
        seed_sample_devices(session)
    return db_file, session_factory, engine


# ---------------------------------------------------------------------------
# 1. MQTT Simulator, Fault Injection & Ingestor
# ---------------------------------------------------------------------------


def test_mqtt_simulator_reproducible_seed_and_topics() -> None:
    base_ts = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)
    faults = {
        "cnc-01": FaultScenario.OVERHEAT,
        "motor-01": FaultScenario.OVERCURRENT,
    }
    sim1 = IndustrialMqttSimulator(seed=2026, base_time=base_ts)
    sim2 = IndustrialMqttSimulator(seed=2026, base_time=base_ts)

    msgs1 = sim1.generate_batch(steps=4, faults=faults)
    msgs2 = sim2.generate_batch(steps=4, faults=faults)

    assert len(msgs1) == len(msgs2)
    assert len(msgs1) > 0
    for m1, m2 in zip(msgs1, msgs2, strict=True):
        assert m1.topic == m2.topic
        assert m1.payload_json == m2.payload_json
        parsed = parse_mqtt_topic(m1.topic)
        assert parsed.channel == m1.channel
        assert parsed.device_id == m1.payload.device_id
        assert parsed.line_id == m1.payload.line_id


def test_simulate_batch_to_db_covers_all_five_fault_scenarios_and_dedups_alerts(
    tmp_path: Path,
) -> None:
    _, session_factory, engine = _make_db(tmp_path, "mqtt_faults.db")
    try:
        base_ts = datetime(2026, 12, 22, 11, 0, 0, tzinfo=timezone.utc)
        faults = [
            FaultInjection("cnc-01", FaultScenario.OVERHEAT, start_step=1),
            FaultInjection("pump-01", FaultScenario.BEARING_VIBRATION, start_step=1),
            FaultInjection("motor-01", FaultScenario.OVERCURRENT, start_step=1),
            FaultInjection("conveyor-01", FaultScenario.RPM_DROP, start_step=1),
            FaultInjection("comp-01", FaultScenario.COMM_LOSS, start_step=2),
        ]
        report = simulate_batch_to_db(
            session_factory,
            steps=5,
            seed=77,
            faults=faults,
            base_time=base_ts,
        )

        assert report.seed == 77
        assert report.steps == 5
        assert len(report.device_ids) == len(SAMPLE_DEVICES)
        # 6 devices * 5 steps minus 3 comm_loss steps on comp-01 = 27 telemetry rows
        assert report.telemetry_inserted == 27
        assert report.alerts_created >= 5
        assert report.alerts_updated >= 5

        with session_factory() as session:
            # Verify each injected fault produced the expected active alert category
            alerts = list(session.scalars(select(Alert)).all())
            by_device_cat = {(a.device_id, a.category): a for a in alerts}
            assert ("cnc-01", "over_temperature") in by_device_cat
            assert ("pump-01", "high_vibration") in by_device_cat
            assert ("motor-01", "overcurrent") in by_device_cat
            assert ("conveyor-01", "rpm_drop") in by_device_cat
            assert ("comp-01", "comm_loss") in by_device_cat
            assert by_device_cat[("comp-01", "comm_loss")].severity == AlertSeverity.CRITICAL.value

            # Alert deduplication: only 1 open alert per (device_id, category)
            open_cnc_temp = list(
                session.scalars(
                    select(Alert).where(
                        Alert.device_id == "cnc-01",
                        Alert.category == "over_temperature",
                        Alert.status == AlertStatus.OPEN.value,
                    )
                ).all()
            )
            assert len(open_cnc_temp) == 1

            # comp-01 status must be offline after comm_loss
            comp = session.scalar(select(Device).where(Device.device_id == "comp-01"))
            assert comp is not None
            assert comp.status == DeviceStatus.OFFLINE.value

            # robot-01 had no fault injected -> zero alerts, all normal readings
            robot_alerts = list(
                session.scalars(select(Alert).where(Alert.device_id == "robot-01")).all()
            )
            assert robot_alerts == []
            robot_telemetry = list(
                session.scalars(
                    select(TelemetryRecord).where(TelemetryRecord.device_id == "robot-01")
                ).all()
            )
            assert len(robot_telemetry) == 5
            assert all(not r.is_anomaly for r in robot_telemetry)
    finally:
        engine.dispose()


def test_mqtt_ingestor_validation_and_broker_graceful_degradation(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "mqtt_errors.db")
    try:
        ingestor = MqttTelemetryIngestor(session_factory)

        # 1. Topic / payload device_id mismatch must be rejected
        bad_topic = build_mqtt_topic("line-a", "pump-01", MqttChannel.TELEMETRY)
        payload = TelemetryPayload(
            device_id="cnc-01",
            line_id="line-a",
            temperature=60.0,
            vibration=2.5,
            current=22.0,
            rpm=3200.0,
            health_score=95.0,
            is_anomaly=False,
        )
        with pytest.raises(ValueError, match="does not match"):
            ingestor.ingest_to_db(bad_topic, payload)

        # 2. Unregistered device must raise LookupError
        ghost_topic = build_mqtt_topic("line-a", "ghost-99", MqttChannel.STATUS)
        ghost_payload = DeviceStatusPayload(
            device_id="ghost-99",
            line_id="line-a",
            status=DeviceStatus.RUNNING,
        )
        with pytest.raises(LookupError, match="not registered"):
            ingestor.ingest_to_db(ghost_topic, ghost_payload)

        # 3. Direct alert ingestion + deduplication on existing alert_id
        alert_topic = build_mqtt_topic("line-a", "cnc-01", MqttChannel.ALERT)
        alert_v1 = AlertEventPayload(
            alert_id="alert-manual-001",
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.WARNING,
            category="over_temperature",
            message="主轴温度初次越限 76.5C",
        )
        alert_v2 = AlertEventPayload(
            alert_id="alert-manual-001",
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="over_temperature",
            message="主轴温度持续上升至 91.0C",
        )
        r1 = ingestor.ingest_to_db(alert_topic, alert_v1)
        r2 = ingestor.ingest_to_db(alert_topic, alert_v2)
        assert r1.alerts_created == ["alert-manual-001"]
        assert r2.alerts_updated == ["alert-manual-001"]
        with session_factory() as session:
            row = session.scalar(select(Alert).where(Alert.alert_id == "alert-manual-001"))
            assert row is not None
            assert row.severity == AlertSeverity.CRITICAL.value
            assert "91.0C" in row.message

        # 4. Broker publish / subscribe degrade gracefully without external Mosquitto
        sim = IndustrialMqttSimulator(seed=1)
        msgs = sim.generate_batch(steps=1, device_ids=["cnc-01"])
        pub_res = sim.publish_to_broker(msgs, host="127.0.0.1", port=18999, timeout_seconds=0.5)
        assert pub_res.connected is False
        assert pub_res.degraded is True
        assert pub_res.error is not None

        sub_res = ingestor.subscribe_broker_once(
            host="127.0.0.1",
            port=18999,
            duration_seconds=0.1,
        )
        assert sub_res["connected"] is False
        assert sub_res["degraded"] is True
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 2. Knowledge MCP Server & Hybrid Chinese SOP RAG
# ---------------------------------------------------------------------------


def test_sop_docs_directory_and_hybrid_rag_retrieval_accuracy() -> None:
    sop_dir = resolve_default_sop_dir()
    md_files = sorted(sop_dir.glob("*.md"))
    assert len(md_files) >= 6

    knowledge = KnowledgeMcpService(sop_dir=sop_dir)
    assert knowledge.chunk_count >= 18

    cases = [
        ("CNC 主轴温度超过 75°C 且振动升高，如何处理润滑油路？", "cnc_machine", "cnc_spindle_maintenance_sop.md"),
        ("轴承点蚀剥落振动有效值超过阈值 E-201 对中检查", "induction_motor", "rotating_machinery_bearing_vibration_sop.md"),
        ("变频器恒速过流 OC-02 电机绕组绝缘电阻排查", "induction_motor", "motor_vfd_overcurrent_sop.md"),
        ("输送带失速 rpm_drop 转速跌落 皮带打滑 编码器", "conveyor_drive", "rpm_drop_transmission_fault_sop.md"),
        ("螺杆空压机排气高温 油气分离器压差 液压泵气蚀", "air_compressor", "air_compressor_hydraulic_pressure_sop.md"),
        ("设备离线 comm_loss 紧急停机 LOTO 挂牌上锁六步法", None, "equipment_shutdown_loto_safety_sop.md"),
    ]
    for query, dtype, expected_doc in cases:
        out = knowledge.search_sop_docs({"query": query, "top_k": 3, "device_type": dtype})
        assert out.total >= 1
        top = out.results[0]
        assert top.doc_name == expected_doc, (
            f"Expected {expected_doc} for query {query!r}, got {top.doc_name} ({top.section})"
        )
        assert 0.0 < top.score <= 1.0
        assert len(top.section.strip()) > 0
        assert len(top.excerpt.strip()) > 0
        # Scores must be sorted descending
        scores = [r.score for r in out.results]
        assert scores == sorted(scores, reverse=True)

    # Query with zero lexical overlap returns empty list
    empty = knowledge.search_sop_docs({"query": "zzzzqwxvbnm", "top_k": 3})
    assert empty.total == 0
    assert empty.results == []


# ---------------------------------------------------------------------------
# 3. Telemetry MCP Server (All 4 Tools + Statistical/Isolation Anomaly)
# ---------------------------------------------------------------------------


def test_telemetry_mcp_tools_and_isolation_anomaly_detection(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "telemetry_mcp.db")
    try:
        simulate_batch_to_db(
            session_factory,
            steps=6,
            seed=101,
            faults={"cnc-01": FaultScenario.OVERHEAT},
        )
        svc = TelemetryMcpService(session_factory)

        # 1. list_devices
        all_devs = svc.list_devices()
        assert all_devs.total == 6
        line_a = svc.list_devices({"line_id": "line-a"})
        assert line_a.total == 3
        assert {d.device_id for d in line_a.devices} == {"cnc-01", "pump-01", "motor-01"}

        # 2. get_device_telemetry
        cnc_all = svc.get_device_telemetry({"device_id": "cnc-01", "limit": 10})
        assert cnc_all.count == 6
        cnc_anom = svc.get_device_telemetry(
            {"device_id": "cnc-01", "limit": 10, "only_anomalies": True}
        )
        assert cnc_anom.count == 6
        assert all(p.is_anomaly for p in cnc_anom.records)

        with pytest.raises(LookupError):
            svc.get_device_telemetry({"device_id": "nonexistent-01"})

        # 3. detect_device_anomaly (threshold breach vs normal)
        cnc_det = svc.detect_device_anomaly({"device_id": "cnc-01", "window_size": 6})
        assert cnc_det.is_anomaly is True
        assert cnc_det.severity in (AlertSeverity.WARNING, AlertSeverity.CRITICAL)
        assert cnc_det.health_score < 80.0
        temp_finding = next(f for f in cnc_det.findings if f.metric == "temperature")
        assert temp_finding.exceeded is True

        pump_det = svc.detect_device_anomaly({"device_id": "pump-01", "window_size": 6})
        assert pump_det.is_anomaly is False
        assert pump_det.severity == AlertSeverity.INFO
        assert pump_det.health_score >= 80.0

        # 4. Statistical / isolation-style outlier detection even below hard threshold
        with session_factory() as session:
            base = datetime(2026, 12, 22, 15, 0, 0, tzinfo=timezone.utc)
            # Clear motor-01 records and insert 8 tight baseline points + 1 sharp sub-threshold jump
            for idx in range(8):
                session.add(
                    TelemetryRecord(
                        device_id="motor-01",
                        ts=base + timedelta(seconds=idx * 10),
                        temperature=55.0 + (idx % 2) * 0.2,
                        vibration=2.1 + (idx % 2) * 0.05,
                        current=25.0 + (idx % 2) * 0.2,
                        rpm=1480.0,
                        health_score=98.0,
                        is_anomaly=False,
                    )
                )
            # Sharp statistical jump still below hard thresholds (85C, 5.5mm/s, 45A)
            session.add(
                TelemetryRecord(
                    device_id="motor-01",
                    ts=base + timedelta(seconds=90),
                    temperature=82.0,
                    vibration=5.3,
                    current=43.5,
                    rpm=1180.0,
                    health_score=85.0,
                    is_anomaly=False,
                )
            )
            session.commit()

        motor_det = svc.detect_device_anomaly({"device_id": "motor-01", "window_size": 9})
        assert motor_det.is_anomaly is True
        assert motor_det.severity == AlertSeverity.WARNING
        assert "孤立" in motor_det.summary

        # 5. list_active_alerts (excludes resolved alerts)
        active = svc.list_active_alerts({"device_id": "cnc-01"})
        assert active.total >= 1
        with session_factory() as session:
            session.add(
                Alert(
                    alert_id="alert-resolved-001",
                    device_id="cnc-01",
                    line_id="line-a",
                    severity=AlertSeverity.WARNING.value,
                    category="historical_check",
                    message="已关闭的历史告警",
                    status=AlertStatus.RESOLVED.value,
                )
            )
            session.commit()
        active_after = svc.list_active_alerts({"device_id": "cnc-01"})
        assert all(a.alert_id != "alert-resolved-001" for a in active_after.alerts)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 4. Defense-in-Depth Readonly SQL Guardrail (App + SQLite Runtime)
# ---------------------------------------------------------------------------


def test_readonly_sql_defense_in_depth_app_and_sqlite_runtime(tmp_path: Path) -> None:
    db_file, _session_factory, engine = _make_db(tmp_path, "readonly_sql.db")
    try:
        # Valid SELECT and WITH queries succeed and clamp LIMIT
        rows = execute_readonly_sql(
            db_file,
            "SELECT device_id, line_id FROM devices ORDER BY device_id",
            max_limit=3,
        )
        assert len(rows) == 3
        assert rows[0]["device_id"] == "cnc-01"

        cte_rows = execute_readonly_sql(
            db_file,
            "WITH d AS (SELECT device_id, status FROM devices WHERE line_id = 'line-a') "
            "SELECT device_id FROM d LIMIT 100",
            max_limit=2,
        )
        assert len(cte_rows) == 2

        # Application-layer guardrail blocks dangerous SQL before touching SQLite
        for bad_sql in (
            "INSERT INTO devices (device_id, name, line_id, device_type, status) VALUES ('x','x','line-a','t','running')",
            "UPDATE devices SET status = 'offline'",
            "DELETE FROM devices",
            "PRAGMA table_info(devices)",
            "SELECT * FROM sqlite_master",
            "SELECT * FROM sqlite_schema",
            "ATTACH DATABASE ':memory:' AS mem",
            "SELECT 1; DROP TABLE devices",
        ):
            with pytest.raises(SqlGuardrailError):
                execute_readonly_sql(db_file, bad_sql)

        # Runtime SQLite defense-in-depth: bypass validate_readonly_sql and verify
        # mode=ro + PRAGMA query_only=ON + set_authorizer STILL block every attack!
        conn = open_readonly_sqlite_connection(db_file)
        try:
            # Verify setlimit applied when supported by Python sqlite3
            if hasattr(conn, "getlimit") and hasattr(sqlite3, "SQLITE_LIMIT_LENGTH"):
                assert conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) <= 1_000_000

            # Safe SELECT works on the hardened connection
            safe_rows = conn.execute("SELECT COUNT(*) AS cnt FROM devices").fetchall()
            assert safe_rows[0]["cnt"] == 6

            # Every mutating / metadata / PRAGMA / ATTACH / DDL / DoS-func statement fails at runtime!
            runtime_attacks = (
                (
                    "INSERT INTO devices (device_id, name, line_id, device_type, status, "
                    "temp_threshold, vibration_threshold, current_threshold, created_at, updated_at) "
                    "VALUES ('evil-1','evil','line-a','cnc','running',75,6,38,'2026-01-01','2026-01-01')"
                ),
                "UPDATE devices SET status = 'offline' WHERE device_id = 'cnc-01'",
                "DELETE FROM devices WHERE device_id = 'cnc-01'",
                "PRAGMA query_only = OFF",
                "PRAGMA table_info(devices)",
                "ATTACH DATABASE ':memory:' AS hacked",
                "CREATE TABLE evil_tbl (id INT)",
                "DROP TABLE devices",
                "ALTER TABLE devices ADD COLUMN hack TEXT",
                "SELECT name FROM sqlite_master",
                "SELECT name FROM sqlite_schema",
                "SELECT zeroblob(1024)",
                "SELECT randomblob(64)",
            )
            for attack in runtime_attacks:
                with pytest.raises(sqlite3.DatabaseError):
                    conn.execute(attack)
        finally:
            conn.close()

        # Non-existent file must raise FileNotFoundError and NOT create an empty file
        missing_db = tmp_path / "does_not_exist.db"
        with pytest.raises(FileNotFoundError):
            execute_readonly_sql(missing_db, "SELECT 1")
        assert not missing_db.exists()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 5. Workorder MCP Server — Strict Human-in-the-Loop Write Isolation
# ---------------------------------------------------------------------------


def test_workorder_mcp_hitl_isolation_and_audit_logging(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "workorder_hitl.db")
    try:
        # Insert an AgentRun to verify run_id linkage
        with session_factory() as session:
            session.add(
                AgentRun(
                    run_id="run-hitl-001",
                    query="诊断 cnc-01 过温并起草工单",
                    mode=RunMode.MULTI_AGENT.value,
                    step_count=2,
                    max_steps=6,
                    offline_fallback=True,
                    route_json="[]",
                    citations_json="[]",
                    pending_approvals_json="[]",
                    final_answer="待审批",
                    total_latency_ms=25.0,
                )
            )
            session.commit()

        svc = WorkorderMcpService(session_factory)

        # 1. draft_workorder -> workorders.status MUST be pending_approval; approval_requests pending
        draft_res = svc.draft_workorder(
            {
                "device_id": "cnc-01",
                "title": "检查 CNC-01 主轴温升与油冷机",
                "description": "主轴温度 86°C 超出阈值 75°C，需停机检查油冷机循环与润滑油路。",
                "priority": WorkorderPriority.HIGH,
                "caller_agent": "operations",
            },
            run_id="run-hitl-001",
            trace_id="trace-direct-wo-1",
        )
        assert isinstance(draft_res, PendingApprovalResult)
        assert draft_res.status == "pending_approval"
        assert draft_res.requires_human_approval is True
        assert draft_res.action_type == ApprovalActionType.DRAFT_WORKORDER

        # PendingApprovalResult is frozen and cannot be mutated post-instantiation
        with pytest.raises(ValidationError):
            draft_res.status = "approved"  # type: ignore[misc]

        wo_id = draft_res.target_id

        # Read back via list_workorders & get_workorder_detail
        listed = svc.list_workorders({"device_id": "cnc-01", "priority": "high"})
        assert listed.total == 1
        assert listed.workorders[0].workorder_id == wo_id
        assert listed.workorders[0].status == WorkorderStatus.PENDING_APPROVAL

        detail = svc.get_workorder_detail({"workorder_id": wo_id})
        assert detail.workorder_id == wo_id
        assert "油冷机" in detail.description
        assert detail.status == WorkorderStatus.PENDING_APPROVAL

        # 2. request_status_change -> MUST NOT modify workorders.status!
        status_res = svc.request_status_change(
            {
                "workorder_id": wo_id,
                "target_status": WorkorderStatus.IN_PROGRESS,
                "reason": "现场备件已齐套，申请开始执行检修。",
                "caller_agent": "operations",
            },
            run_id="run-hitl-001",
            trace_id="trace-direct-wo-2",
        )
        assert status_res.status == "pending_approval"
        assert status_res.requires_human_approval is True
        assert status_res.action_type == ApprovalActionType.REQUEST_STATUS_CHANGE
        assert status_res.target_id == wo_id

        with session_factory() as session:
            wo_row = session.scalar(select(Workorder).where(Workorder.workorder_id == wo_id))
            assert wo_row is not None
            assert wo_row.status == WorkorderStatus.PENDING_APPROVAL.value

        # 3. request_shutdown_advice -> MUST NOT modify devices.status!
        shutdown_res = svc.request_shutdown_advice(
            {
                "device_id": "cnc-01",
                "reason": "主轴温度持续突破 88°C 红线，建议受控停机并执行 LOTO。",
                "severity": AlertSeverity.CRITICAL,
                "estimated_downtime_minutes": 45,
                "caller_agent": "operations",
            },
            run_id="run-hitl-001",
            trace_id="trace-direct-wo-3",
        )
        assert shutdown_res.status == "pending_approval"
        assert shutdown_res.requires_human_approval is True
        assert shutdown_res.action_type == ApprovalActionType.REQUEST_SHUTDOWN_ADVICE
        assert shutdown_res.target_id == "cnc-01"

        with session_factory() as session:
            dev_row = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert dev_row is not None
            assert dev_row.status == DeviceStatus.RUNNING.value

            # All 3 approvals are pending, linked to run_id, with NULL reviewer/decided_at
            approvals = list(
                session.scalars(
                    select(ApprovalRequest).where(ApprovalRequest.run_id == "run-hitl-001")
                ).all()
            )
            assert len(approvals) == 3
            assert all(a.status == ApprovalStatus.PENDING.value for a in approvals)
            assert all(a.reviewer is None and a.decided_at is None for a in approvals)

            # All 3 controlled writes wrote real audit_logs rows
            audits = list(
                session.scalars(
                    select(AuditLog).where(
                        AuditLog.trace_id.in_(
                            ("trace-direct-wo-1", "trace-direct-wo-2", "trace-direct-wo-3")
                        )
                    )
                ).all()
            )
            assert len(audits) == 3
            assert all(a.ok is True and a.server_name == McpServerName.WORKORDER.value for a in audits)

        # 4. Missing target errors
        with pytest.raises(LookupError):
            svc.get_workorder_detail({"workorder_id": "wo-missing-999"})
        with pytest.raises(LookupError):
            svc.request_status_change(
                {
                    "workorder_id": "wo-missing-999",
                    "target_status": WorkorderStatus.APPROVED,
                    "reason": "无效工单",
                }
            )
        with pytest.raises(LookupError):
            svc.request_shutdown_advice(
                {
                    "device_id": "ghost-01",
                    "reason": "不存在的设备停机测试",
                }
            )
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 6. Unified McpToolGateway: All 10 Tools, Audit Trail & Hot-Plug Disabling
# ---------------------------------------------------------------------------


def test_mcp_gateway_all_ten_tools_audit_and_hotplug_toggle(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "gateway.db")
    try:
        simulate_batch_to_db(
            session_factory,
            steps=4,
            seed=9,
            faults={"cnc-01": FaultScenario.OVERHEAT},
        )
        gw = McpToolGateway(session_factory)

        # Catalog & server listing check
        assert len(gw.get_tool_catalog()) == 10
        assert gw.get_tool_catalog() == MCP_TOOL_CATALOG
        server_list = gw.list_servers()
        assert server_list.total == 3
        assert gw.get_server_flags() == {
            "telemetry-mcp": True,
            "knowledge-mcp": True,
            "workorder-mcp": True,
        }

        # Invoke all 10 standard MCP tools through the unified gateway
        env_devices = gw.call_tool("list_devices", {}, caller_agent="diagnostics", trace_id="tr-01")
        assert env_devices.ok is True and env_devices.data.total == 6 and env_devices.latency_ms >= 0.0

        env_tel = gw.call_tool(
            "get_device_telemetry",
            {"device_id": "cnc-01", "limit": 5},
            caller_agent="diagnostics",
            trace_id="tr-02",
        )
        assert env_tel.ok is True and env_tel.data.count == 4

        env_anom = gw.call_tool(
            "detect_device_anomaly",
            {"device_id": "cnc-01", "window_size": 4},
            caller_agent="diagnostics",
            trace_id="tr-03",
        )
        assert env_anom.ok is True and env_anom.data.is_anomaly is True

        env_alerts = gw.call_tool(
            "list_active_alerts",
            {"device_id": "cnc-01"},
            caller_agent="diagnostics",
            trace_id="tr-04",
        )
        assert env_alerts.ok is True and env_alerts.data.total >= 1

        env_sop = gw.call_tool(
            "search_sop_docs",
            {"query": "CNC 主轴过温与振动", "top_k": 2, "device_type": "cnc_machine"},
            caller_agent="diagnostics",
            trace_id="tr-05",
        )
        assert env_sop.ok is True and env_sop.data.total >= 1
        assert env_sop.data.results[0].doc_name == "cnc_spindle_maintenance_sop.md"

        env_draft = gw.call_tool(
            "draft_workorder",
            {
                "device_id": "cnc-01",
                "title": "CNC-01 主轴高温检修工单",
                "description": "根据 SOP-CNC-001 检查油冷机并核查轴承润滑状态。",
                "priority": "high",
            },
            caller_agent="operations",
            trace_id="tr-06",
        )
        assert env_draft.ok is True
        assert isinstance(env_draft.data, PendingApprovalResult)
        wo_id = env_draft.data.target_id

        env_list_wo = gw.call_tool(
            "list_workorders",
            {"device_id": "cnc-01"},
            caller_agent="operations",
            trace_id="tr-07",
        )
        assert env_list_wo.ok is True and env_list_wo.data.total == 1

        env_detail_wo = gw.call_tool(
            "get_workorder_detail",
            {"workorder_id": wo_id},
            caller_agent="operations",
            trace_id="tr-08",
        )
        assert env_detail_wo.ok is True and env_detail_wo.data.workorder_id == wo_id

        env_status_chg = gw.call_tool(
            "request_status_change",
            {
                "workorder_id": wo_id,
                "target_status": "approved",
                "reason": "申请审批通过后执行现场维修。",
            },
            caller_agent="operations",
            trace_id="tr-09",
        )
        assert env_status_chg.ok is True
        assert env_status_chg.data.status == "pending_approval"

        env_shutdown = gw.call_tool(
            "request_shutdown_advice",
            {
                "device_id": "cnc-01",
                "reason": "持续高温触发停机建议。",
                "severity": "critical",
            },
            caller_agent="operations",
            trace_id="tr-10",
        )
        assert env_shutdown.ok is True
        assert env_shutdown.data.action_type == ApprovalActionType.REQUEST_SHUTDOWN_ADVICE

        # Error envelope on invalid/not-found arguments (still logs audit entry)
        env_err = gw.call_tool(
            "get_workorder_detail",
            {"workorder_id": "wo-nonexistent"},
            caller_agent="operations",
            trace_id="tr-err",
        )
        assert env_err.ok is False
        assert env_err.data is None
        assert env_err.error is not None

        # Unknown tool or mismatched server raises McpToolNotFoundError
        with pytest.raises(McpToolNotFoundError):
            gw.call_tool("drop_all_tables", {})
        with pytest.raises(McpToolNotFoundError):
            gw.call_tool("search_sop_docs", {"query": "test"}, server_name=McpServerName.TELEMETRY)

        # Hot-plug disable knowledge-mcp -> raises McpServerDisabledError (maps to HTTP 503)
        toggle_off = gw.toggle_server("knowledge-mcp", enabled=False)
        assert toggle_off.enabled is False
        assert gw.is_server_enabled("knowledge-mcp") is False

        with pytest.raises(McpServerDisabledError) as exc_info:
            gw.call_tool(
                "search_sop_docs",
                {"query": "主轴过温"},
                caller_agent="diagnostics",
                trace_id="tr-disabled",
            )
        assert exc_info.value.server_name == McpServerName.KNOWLEDGE
        assert exc_info.value.tool_name == "search_sop_docs"

        # Other servers remain completely operational while knowledge-mcp is disabled
        still_ok = gw.call_tool("list_devices", {}, caller_agent="diagnostics", trace_id="tr-ok2")
        assert still_ok.ok is True

        # Re-enable knowledge-mcp via hot-plug toggle -> works again immediately
        toggle_on = gw.toggle_server(McpServerName.KNOWLEDGE)
        assert toggle_on.enabled is True
        restored = gw.call_tool(
            "search_sop_docs",
            {"query": "LOTO 挂牌上锁"},
            caller_agent="diagnostics",
            trace_id="tr-restored",
        )
        assert restored.ok is True and restored.data.total >= 1

        # Verify audit_logs recorded every single invocation (10 happy + 1 err + 1 disabled + 1 ok2 + 1 restored = 14)
        with session_factory() as session:
            total_audits = session.scalar(select(func.count(AuditLog.id)))
            assert total_audits == 14

            disabled_audit = session.scalar(
                select(AuditLog).where(AuditLog.trace_id == "tr-disabled")
            )
            assert disabled_audit is not None
            assert disabled_audit.ok is False
            assert disabled_audit.server_name == McpServerName.KNOWLEDGE.value
            assert disabled_audit.tool_name == "search_sop_docs"
            assert "disabled" in (disabled_audit.error_message or "").lower()
            assert json.loads(disabled_audit.arguments_json)["query"] == "主轴过温"

            # Verify gateway did NOT write duplicate audit entries for draft_workorder
            draft_audits = list(
                session.scalars(select(AuditLog).where(AuditLog.trace_id == "tr-06")).all()
            )
            assert len(draft_audits) == 1
            assert draft_audits[0].caller_agent == "operations"

        # Optional FastMCP builders never crash even if optional `mcp` package is absent
        fastmcp_map = gw.build_fastmcp_servers()
        assert set(fastmcp_map.keys()) == {"telemetry-mcp", "knowledge-mcp", "workorder-mcp"}
        assert build_telemetry_mcp_server(gw.telemetry) is fastmcp_map["telemetry-mcp"] or (
            fastmcp_map["telemetry-mcp"] is not None
        )
        assert build_knowledge_mcp_server(gw.knowledge) is fastmcp_map["knowledge-mcp"] or (
            fastmcp_map["knowledge-mcp"] is not None
        )
        assert build_workorder_mcp_server(gw.workorder) is fastmcp_map["workorder-mcp"] or (
            fastmcp_map["workorder-mcp"] is not None
        )
    finally:
        engine.dispose()


def test_detect_anomaly_for_rpm_drop_and_offline_comm_loss(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "rpm_comm.db")
    try:
        simulate_batch_to_db(
            session_factory,
            steps=4,
            seed=303,
            faults={
                "conveyor-01": FaultScenario.RPM_DROP,
                "comp-01": FaultScenario.COMM_LOSS,
            },
        )
        svc = TelemetryMcpService(session_factory)

        # Conveyor experienced rpm_drop -> anomaly flagged with rpm exceeded=True
        conv_det = svc.detect_device_anomaly({"device_id": "conveyor-01", "window_size": 4})
        assert conv_det.is_anomaly is True
        rpm_finding = next(f for f in conv_det.findings if f.metric == "rpm")
        assert rpm_finding.exceeded is True
        assert conv_det.health_score < 80.0

        # Compressor experienced comm_loss -> status offline with zero telemetry -> CRITICAL anomaly
        comp_det = svc.detect_device_anomaly({"device_id": "comp-01", "window_size": 4})
        assert comp_det.is_anomaly is True
        assert comp_det.severity == AlertSeverity.CRITICAL
        assert "offline" in comp_det.summary.lower()
    finally:
        engine.dispose()


def test_readonly_sql_benign_literals_succeed_end_to_end(tmp_path: Path) -> None:
    db_file, _session_factory, engine = _make_db(tmp_path, "readonly_benign.db")
    try:
        rows = execute_readonly_sql(
            db_file,
            "SELECT device_id, name FROM devices "
            "WHERE device_id != 'cnc--01' AND name NOT LIKE '%limit%' "
            "ORDER BY device_id LIMIT 10 OFFSET 1",
        )
        assert len(rows) == 5
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 7. Reviewer P1/P2 Hardening & Stage 3 Integration Regression Tests
# ---------------------------------------------------------------------------


def test_cross_device_alert_id_rejected_by_ingestor_and_draft_workorder(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "cross_device_alert.db")
    try:
        ingestor = MqttTelemetryIngestor(session_factory)
        cnc_topic = build_mqtt_topic("line-a", "cnc-01", MqttChannel.ALERT)
        pump_topic = build_mqtt_topic("line-a", "pump-01", MqttChannel.ALERT)

        cnc_alert = AlertEventPayload(
            alert_id="alert-owned-by-cnc",
            device_id="cnc-01",
            line_id="line-a",
            severity=AlertSeverity.WARNING,
            category="over_temperature",
            message="CNC-01 主轴温升预警",
        )
        ingestor.ingest_to_db(cnc_topic, cnc_alert)

        # P1-1: Another device attempting to overwrite the same alert_id must fail
        spoofed_pump_alert = AlertEventPayload(
            alert_id="alert-owned-by-cnc",
            device_id="pump-01",
            line_id="line-a",
            severity=AlertSeverity.CRITICAL,
            category="over_temperature",
            message="尝试跨设备覆盖 cnc-01 告警",
        )
        with pytest.raises(ValueError, match="belongs to device"):
            ingestor.ingest_to_db(pump_topic, spoofed_pump_alert)

        with session_factory() as session:
            persisted = session.scalar(select(Alert).where(Alert.alert_id == "alert-owned-by-cnc"))
            assert persisted is not None
            assert persisted.device_id == "cnc-01"
            assert persisted.severity == AlertSeverity.WARNING.value
            assert "CNC-01" in persisted.message

        # P1-2: draft_workorder with alert_id belonging to another device fails cleanly without DB writes
        gw = McpToolGateway(session_factory)
        env = gw.call_tool(
            "draft_workorder",
            {
                "device_id": "pump-01",
                "alert_id": "alert-owned-by-cnc",
                "title": "误关联他机告警的草稿工单",
                "description": "此工单尝试关联属于 cnc-01 的告警，必须被拒绝。",
                "priority": "high",
            },
            caller_agent="operations",
            trace_id="tr-cross-alert",
        )
        assert env.ok is False
        assert env.data is None
        assert env.error is not None and "belongs to device" in env.error

        with session_factory() as session:
            assert session.scalar(select(func.count(Workorder.workorder_id))) == 0
            assert session.scalar(select(func.count(ApprovalRequest.approval_id))) == 0
    finally:
        engine.dispose()


def test_detect_device_anomaly_mild_deviation_summary_consistent(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "mild_dev.db")
    try:
        base = datetime(2026, 12, 22, 16, 0, 0, tzinfo=timezone.utc)
        with session_factory() as session:
            for idx in range(6):
                session.add(
                    TelemetryRecord(
                        device_id="motor-01",
                        ts=base + timedelta(seconds=idx * 10),
                        temperature=60.0,
                        vibration=2.5,
                        current=28.0,
                        rpm=1480.0,
                        health_score=98.0,
                        is_anomaly=False,
                    )
                )
            # Single-metric mild jump (z ~ 4.0 -> stat_deviations non-empty),
            # while composite iso_score stays < 0.72 and all values remain well below thresholds.
            session.add(
                TelemetryRecord(
                    device_id="motor-01",
                    ts=base + timedelta(seconds=70),
                    temperature=66.0,
                    vibration=2.5,
                    current=28.0,
                    rpm=1480.0,
                    health_score=95.0,
                    is_anomaly=False,
                )
            )
            session.commit()

        svc = TelemetryMcpService(session_factory)
        det = svc.detect_device_anomaly({"device_id": "motor-01", "window_size": 7})
        assert det.is_anomaly is False
        assert det.severity == AlertSeverity.INFO
        assert "运行平稳" in det.summary
        assert "检测到info级异常" not in det.summary
        assert "级异常" not in det.summary
    finally:
        engine.dispose()


def test_request_status_change_blocks_self_transition_and_pending_rollback(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "status_guard.db")
    try:
        svc = WorkorderMcpService(session_factory)
        draft = svc.draft_workorder(
            {
                "device_id": "cnc-01",
                "title": "测试工单状态迁移护栏",
                "description": "验证同态迁移与非法回退 pending_approval 被严格拦截。",
            }
        )
        wo_id = draft.target_id

        # 1. Same-state transition pending_approval -> pending_approval must fail
        with pytest.raises(ValueError, match="same-state transition"):
            svc.request_status_change(
                {
                    "workorder_id": wo_id,
                    "target_status": WorkorderStatus.PENDING_APPROVAL,
                    "reason": "重复提交 pending_approval 状态",
                }
            )

        # Simulate human approval moving workorder to approved
        with session_factory() as session:
            row = session.scalar(select(Workorder).where(Workorder.workorder_id == wo_id))
            assert row is not None
            row.status = WorkorderStatus.APPROVED.value
            session.commit()

        # 2. Same-state transition approved -> approved must fail
        with pytest.raises(ValueError, match="same-state transition"):
            svc.request_status_change(
                {
                    "workorder_id": wo_id,
                    "target_status": WorkorderStatus.APPROVED,
                    "reason": "重复迁移至 approved",
                }
            )

        # 3. Illegal rollback approved -> pending_approval must fail
        with pytest.raises(ValueError, match="back to 'pending_approval'"):
            svc.request_status_change(
                {
                    "workorder_id": wo_id,
                    "target_status": WorkorderStatus.PENDING_APPROVAL,
                    "reason": "尝试回退到 pending_approval",
                }
            )

        # 4. Valid transition approved -> in_progress succeeds without mutating DB status
        ok_res = svc.request_status_change(
            {
                "workorder_id": wo_id,
                "target_status": WorkorderStatus.IN_PROGRESS,
                "reason": "维修班组已到场，申请进入执行中状态。",
            }
        )
        assert ok_res.status == "pending_approval"
        with session_factory() as session:
            row = session.scalar(select(Workorder).where(Workorder.workorder_id == wo_id))
            assert row is not None
            assert row.status == WorkorderStatus.APPROVED.value
    finally:
        engine.dispose()


def test_mcp_gateway_caller_agent_consistency_and_set_call_context(tmp_path: Path) -> None:
    _, session_factory, engine = _make_db(tmp_path, "gateway_ctx.db")
    try:
        gw = McpToolGateway(session_factory)

        # 1. Explicit caller_agent overrides BaseModel.caller_agent so audit_logs & approval_requests match
        model_input = DraftWorkorderInput(
            device_id="cnc-01",
            title="校验 Pydantic 入参 caller_agent 覆盖",
            description="显式 caller_agent 应覆盖 BaseModel 中的 caller_agent 字段。",
            priority=WorkorderPriority.MEDIUM,
            caller_agent="spoofed-agent",
        )
        env1 = gw.call_tool(
            "draft_workorder",
            model_input,
            caller_agent="coordinator",
            trace_id="tr-override-model",
        )
        assert env1.ok is True
        appr1_id = env1.data.approval_id
        wo1_id = env1.data.target_id

        with session_factory() as session:
            appr1 = session.scalar(
                select(ApprovalRequest).where(ApprovalRequest.approval_id == appr1_id)
            )
            wo1 = session.scalar(select(Workorder).where(Workorder.workorder_id == wo1_id))
            audit1 = session.scalar(select(AuditLog).where(AuditLog.trace_id == "tr-override-model"))
            assert appr1 is not None and wo1 is not None and audit1 is not None
            assert appr1.caller_agent == "coordinator"
            assert wo1.created_by_agent == "coordinator"
            assert audit1.caller_agent == "coordinator"

        # 2. set_call_context propagates default trace_id & caller_agent across read and write calls
        gw.set_call_context(trace_id="tr-stage3-shared", caller_agent="operations")
        env_read = gw.call_tool("list_devices", {})
        env_write = gw.call_tool(
            "request_shutdown_advice",
            {
                "device_id": "cnc-01",
                "reason": "联调上下文传播校验：建议受控停机。",
                "caller_agent": "other-agent",
            },
        )
        assert env_read.ok is True
        assert env_write.ok is True
        appr2_id = env_write.data.approval_id

        with session_factory() as session:
            ctx_audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(AuditLog.trace_id == "tr-stage3-shared")
                    .order_by(AuditLog.id.asc())
                ).all()
            )
            assert len(ctx_audits) == 2
            assert all(a.caller_agent == "operations" for a in ctx_audits)
            appr2 = session.scalar(
                select(ApprovalRequest).where(ApprovalRequest.approval_id == appr2_id)
            )
            assert appr2 is not None
            assert appr2.caller_agent == "operations"

        # 3. clear_call_context resets defaults cleanly
        gw.clear_call_context()
        env_after = gw.call_tool("list_devices", {})
        assert env_after.ok is True
        with session_factory() as session:
            latest_audit = session.scalar(select(AuditLog).order_by(AuditLog.id.desc()))
            assert latest_audit is not None
            assert latest_audit.trace_id != "tr-stage3-shared"
            assert latest_audit.caller_agent == "system"
    finally:
        engine.dispose()


def test_knowledge_mcp_skips_outside_symlink_if_supported(tmp_path: Path) -> None:
    sop_dir = tmp_path / "sop_docs"
    sop_dir.mkdir()
    outside_file = tmp_path / "secret_outside.md"
    outside_file.write_text("# Secret\n\n## 1.0 Leak\nConfidential outside text.", encoding="utf-8")
    valid_file = sop_dir / "valid_sop.md"
    valid_file.write_text("# Valid SOP\n\n## 1.0 Normal\n主轴温度排查步骤。", encoding="utf-8")

    link_path = sop_dir / "escaped.md"
    try:
        link_path.symlink_to(outside_file)
    except OSError:
        # Windows without developer mode / symlink privilege: verify valid doc still loads
        svc = KnowledgeMcpService(sop_dir=sop_dir)
        assert svc.chunk_count == 1
        return

    svc = KnowledgeMcpService(sop_dir=sop_dir)
    res = svc.search_sop_docs({"query": "Confidential outside text", "top_k": 3})
    assert res.total == 0
    ok_res = svc.search_sop_docs({"query": "主轴温度", "top_k": 3})
    assert ok_res.total == 1
    assert ok_res.results[0].doc_name == "valid_sop.md"
