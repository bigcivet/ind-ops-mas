"""Tests for SQLAlchemy 2.0 schema, UTCDateTime, triggers, FK cascades, and Settings."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import DatabaseError, IntegrityError

from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AgentRole,
    AgentRunDetailResponse,
    AgentStepTrace,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    McpServerName,
    PendingApprovalResult,
    RunMode,
    SopDocChunk,
    ToolInvocationRecord,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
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

EXPECTED_TABLES = {
    "devices",
    "telemetry_records",
    "alerts",
    "workorders",
    "approval_requests",
    "audit_logs",
    "agent_runs",
}


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def test_approval_archive_column_is_nullable_and_indexed(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "approval-archive.db"))
    columns = {column["name"]: column for column in inspect(engine).get_columns("approval_requests")}
    assert columns["archived_at"]["nullable"] is True
    indexes = inspect(engine).get_indexes("approval_requests")
    assert any("archived_at" in index["column_names"] for index in indexes)
    engine.dispose()


def test_legacy_approval_table_rebuild_adds_archived_at_idempotently(tmp_path: Path) -> None:
    from sqlalchemy import text

    db_url = _sqlite_url(tmp_path / "legacy-approval.db")
    engine = init_db(db_url)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_approval_requests_archived_at"))
        conn.execute(text("ALTER TABLE approval_requests RENAME TO approval_requests_current"))
        conn.execute(text("""
            CREATE TABLE approval_requests (
                approval_id VARCHAR(64) NOT NULL PRIMARY KEY,
                run_id VARCHAR(64), action_type VARCHAR(64) NOT NULL,
                target_id VARCHAR(64) NOT NULL, caller_agent VARCHAR(64) NOT NULL,
                tool_name VARCHAR(64) NOT NULL, payload_json TEXT NOT NULL,
                summary TEXT NOT NULL, status VARCHAR(32) NOT NULL,
                reviewer VARCHAR(64), review_comment TEXT,
                created_at DATETIME NOT NULL, decided_at DATETIME, archived_at DATETIME,
                CONSTRAINT ck_approval_requests_action_type CHECK (
                    action_type IN ('draft_workorder', 'request_status_change', 'request_shutdown_advice')
                ),
                CONSTRAINT ck_approval_requests_status CHECK (status IN ('pending', 'approved', 'rejected')),
                CONSTRAINT ck_approval_requests_decision_consistency CHECK (
                    (status = 'pending' AND reviewer IS NULL AND decided_at IS NULL) OR
                    (status IN ('approved', 'rejected') AND reviewer IS NOT NULL AND length(trim(reviewer)) > 0 AND decided_at IS NOT NULL)
                )
            )
        """))
        conn.execute(text("""
            INSERT INTO approval_requests
            (approval_id, run_id, action_type, target_id, caller_agent, tool_name, payload_json,
             summary, status, reviewer, review_comment, created_at, decided_at, archived_at)
            VALUES ('appr-legacy-001', NULL, 'draft_workorder', 'wo-legacy', 'ops', 'draft',
                    '{"keep":"<script>alert(1)</script>"}', 'legacy row', 'approved',
                    'admin', 'kept', '2025-01-01T00:00:00', '2025-01-01T00:01:00',
                    '2025-01-02T03:04:05')
        """))
        conn.execute(text("DROP TABLE approval_requests_current"))
    engine.dispose()

    for _ in range(2):
        migrated = init_db(db_url)
        cols = {column["name"] for column in inspect(migrated).get_columns("approval_requests")}
        assert "archived_at" in cols
        assert any("archived_at" in index["column_names"] for index in inspect(migrated).get_indexes("approval_requests"))
        with migrated.connect() as conn:
            row = conn.execute(text("SELECT approval_id, status, archived_at, payload_json FROM approval_requests WHERE approval_id = 'appr-legacy-001'")).one()
            assert tuple(row) == (
                "appr-legacy-001", "approved", "2025-01-02T03:04:05", '{"keep":"<script>alert(1)</script>"}'
            )
        migrated.dispose()


def test_settings_offline_mode_semantics_all_combinations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IND_OPS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("IND_OPS_OFFLINE_FALLBACK", raising=False)
    monkeypatch.delenv("IND_OPS_AGENT_MAX_STEPS", raising=False)

    # 1. Default: zero-key + offline_fallback=True -> offline mode active
    cfg_default = Settings(_env_file=None)
    assert cfg_default.mqtt_host == "127.0.0.1"
    assert cfg_default.api_host == "127.0.0.1"
    assert cfg_default.has_llm_api_key is False
    assert cfg_default.offline_fallback is True
    assert cfg_default.is_offline_mode is True
    assert cfg_default.can_execute_llm_or_fallback is True
    assert cfg_default.agent_max_steps == 6
    assert cfg_default.mcp_server_flags == {
        "telemetry-mcp": True,
        "knowledge-mcp": True,
        "workorder-mcp": True,
    }

    # 2. Zero-key + offline_fallback=False -> NOT offline mode; caller must fail fast
    cfg_no_fallback = Settings(_env_file=None, llm_api_key="   ", offline_fallback=False)
    assert cfg_no_fallback.has_llm_api_key is False
    assert cfg_no_fallback.is_offline_mode is False
    assert cfg_no_fallback.can_execute_llm_or_fallback is False

    # 3. API key present + offline_fallback=True -> online mode
    cfg_online_with_fb = Settings(_env_file=None, llm_api_key="test-key", offline_fallback=True)
    assert cfg_online_with_fb.has_llm_api_key is True
    assert cfg_online_with_fb.is_offline_mode is False
    assert cfg_online_with_fb.can_execute_llm_or_fallback is True

    # 4. API key present + offline_fallback=False -> strict online mode
    cfg_online_strict = Settings(_env_file=None, llm_api_key="test-key", offline_fallback=False)
    assert cfg_online_strict.has_llm_api_key is True
    assert cfg_online_strict.is_offline_mode is False
    assert cfg_online_strict.can_execute_llm_or_fallback is True


def test_settings_guardrails() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_max_steps=7)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=math.nan)


def test_init_db_creates_all_seven_tables_columns_and_indexes(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "ind_ops_test.db"
    engine = init_db(_sqlite_url(db_file))
    try:
        assert db_file.exists()
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert EXPECTED_TABLES.issubset(tables)

        expected_columns = {
            "devices": {
                "device_id",
                "name",
                "line_id",
                "device_type",
                "status",
                "temp_threshold",
                "vibration_threshold",
                "current_threshold",
                "created_at",
                "updated_at",
            },
            "telemetry_records": {
                "id",
                "device_id",
                "ts",
                "temperature",
                "vibration",
                "current",
                "rpm",
                "health_score",
                "is_anomaly",
            },
            "alerts": {
                "alert_id",
                "device_id",
                "line_id",
                "severity",
                "category",
                "message",
                "status",
                "created_at",
                "resolved_at",
            },
            "workorders": {
                "workorder_id",
                "device_id",
                "alert_id",
                "title",
                "description",
                "priority",
                "status",
                "created_by_agent",
                "created_at",
                "updated_at",
            },
            "approval_requests": {
                "approval_id",
                "run_id",
                "action_type",
                "target_id",
                "caller_agent",
                "tool_name",
                "payload_json",
                "summary",
                "status",
                "reviewer",
                "review_comment",
                "created_at",
                "decided_at",
            },
            "audit_logs": {
                "id",
                "trace_id",
                "server_name",
                "caller_agent",
                "tool_name",
                "arguments_json",
                "ok",
                "error_message",
                "latency_ms",
                "created_at",
            },
            "agent_runs": {
                "run_id",
                "query",
                "mode",
                "step_count",
                "max_steps",
                "offline_fallback",
                "route_json",
                "citations_json",
                "pending_approvals_json",
                "final_answer",
                "total_latency_ms",
                "created_at",
            },
        }
        for table_name, required_cols in expected_columns.items():
            actual_cols = {col["name"] for col in inspector.get_columns(table_name)}
            assert required_cols.issubset(actual_cols), f"Missing required columns for {table_name}"

        wo_indexed_cols = {
            col for idx in inspector.get_indexes("workorders") for col in idx["column_names"]
        }
        assert "alert_id" in wo_indexed_cols
        appr_indexed_cols = {
            col for idx in inspector.get_indexes("approval_requests") for col in idx["column_names"]
        }
        assert "run_id" in appr_indexed_cols
        audit_indexed_cols = {
            col for idx in inspector.get_indexes("audit_logs") for col in idx["column_names"]
        }
        assert "server_name" in audit_indexed_cols
    finally:
        engine.dispose()


def test_seed_sample_devices_is_idempotent(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "seed.db"))
    SessionLocal = get_session_factory(engine)
    try:
        with SessionLocal() as session:
            first_run = seed_sample_devices(session)
            second_run = seed_sample_devices(session)
            assert len(first_run) == len(SAMPLE_DEVICES)
            assert len(second_run) == len(SAMPLE_DEVICES)
            ids = {d.device_id for d in second_run}
            assert "cnc-01" in ids
            assert "pump-01" in ids
    finally:
        engine.dispose()


def test_utc_datetime_roundtrip_on_sqlite(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "utc.db"))
    SessionLocal = get_session_factory(engine)
    try:
        tz_plus_8 = timezone(timedelta(hours=8))
        ts_plus_8 = datetime(2026, 12, 22, 16, 30, 0, tzinfo=tz_plus_8)
        ts_naive = datetime(2026, 12, 22, 9, 0, 0)

        with SessionLocal() as session:
            seed_sample_devices(session)
            session.add_all(
                [
                    TelemetryRecord(
                        device_id="cnc-01",
                        ts=ts_plus_8,
                        temperature=65.0,
                        vibration=3.2,
                        current=25.0,
                        rpm=2800.0,
                        health_score=95.0,
                        is_anomaly=False,
                    ),
                    TelemetryRecord(
                        device_id="cnc-01",
                        ts=ts_naive,
                        temperature=66.0,
                        vibration=3.3,
                        current=25.5,
                        rpm=2810.0,
                        health_score=94.0,
                        is_anomaly=False,
                    ),
                ]
            )
            session.commit()

        with SessionLocal() as session:
            rows = list(
                session.scalars(select(TelemetryRecord).order_by(TelemetryRecord.id)).all()
            )
            assert len(rows) == 2
            assert rows[0].ts.tzinfo == timezone.utc
            assert rows[0].ts == datetime(2026, 12, 22, 8, 30, 0, tzinfo=timezone.utc)
            assert rows[1].ts.tzinfo == timezone.utc
            assert rows[1].ts == datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
    finally:
        engine.dispose()


def test_agent_run_lossless_restore_to_detail_response(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "restore.db"))
    SessionLocal = get_session_factory(engine)
    try:
        step1 = AgentStepTrace(
            step_index=1,
            agent=AgentRole.COORDINATOR,
            action="dispatch_diagnostics",
            thought_summary="Dispatch anomaly investigation to diagnostics.",
            next_agent=AgentRole.DIAGNOSTICS,
            latency_ms=11.0,
        )
        step2 = AgentStepTrace(
            step_index=2,
            agent=AgentRole.DIAGNOSTICS,
            action="analyze_and_search_sop",
            thought_summary="Found high temperature and matching CNC SOP.",
            tool_calls=[
                ToolInvocationRecord(
                    trace_id="trace-r1",
                    server_name=McpServerName.KNOWLEDGE,
                    tool_name="search_sop_docs",
                    caller_agent=AgentRole.DIAGNOSTICS,
                    arguments={"query": "主轴过温"},
                    ok=True,
                    latency_ms=15.0,
                )
            ],
            next_agent=AgentRole.OPERATIONS,
            latency_ms=25.0,
        )
        step3 = AgentStepTrace(
            step_index=3,
            agent=AgentRole.OPERATIONS,
            action="draft_workorder",
            thought_summary="Created draft workorder wo-001 pending approval.",
            next_agent=None,
            latency_ms=19.0,
        )
        citation = SopDocChunk(
            doc_name="cnc_sop.md",
            section="3.2 主轴过温",
            score=0.94,
            excerpt="检查润滑油路并计划检修。",
        )
        pending = PendingApprovalResult(
            approval_id="appr-r1",
            action_type=ApprovalActionType.DRAFT_WORKORDER,
            target_id="wo-001",
            summary="Draft high-priority workorder wo-001 for cnc-01.",
        )

        with SessionLocal() as session:
            seed_sample_devices(session)
            run = AgentRun(
                run_id="run-restore-001",
                query="诊断 cnc-01 过温并起草工单",
                mode=RunMode.MULTI_AGENT.value,
                step_count=3,
                max_steps=6,
                offline_fallback=True,
                route_json=TypeAdapter(list[AgentStepTrace])
                .dump_json([step1, step2, step3])
                .decode("utf-8"),
                citations_json=TypeAdapter(list[SopDocChunk])
                .dump_json([citation])
                .decode("utf-8"),
                pending_approvals_json=TypeAdapter(list[PendingApprovalResult])
                .dump_json([pending])
                .decode("utf-8"),
                final_answer="已完成诊断并提交草稿工单 wo-001 待审批。",
                total_latency_ms=55.0,
            )
            approval = ApprovalRequest(
                approval_id="appr-r1",
                run_id="run-restore-001",
                action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                target_id="wo-001",
                caller_agent="operations",
                tool_name="draft_workorder",
                payload_json=json.dumps({"device_id": "cnc-01", "workorder_id": "wo-001"}),
                summary=pending.summary,
                status=ApprovalStatus.PENDING.value,
            )
            session.add_all([run, approval])
            session.commit()

        with SessionLocal() as session:
            loaded = session.scalar(select(AgentRun).where(AgentRun.run_id == "run-restore-001"))
            assert loaded is not None
            assert len(loaded.approval_requests) == 1
            assert loaded.approval_requests[0].approval_id == "appr-r1"

            restored = AgentRunDetailResponse(
                run_id=loaded.run_id,
                query=loaded.query,
                mode=RunMode(loaded.mode),
                step_count=loaded.step_count,
                max_steps=loaded.max_steps,
                offline_fallback=loaded.offline_fallback,
                final_answer=loaded.final_answer,
                route=TypeAdapter(list[AgentStepTrace]).validate_json(loaded.route_json),
                citations=TypeAdapter(list[SopDocChunk]).validate_json(loaded.citations_json),
                pending_approvals=TypeAdapter(list[PendingApprovalResult]).validate_json(
                    loaded.pending_approvals_json
                ),
                total_latency_ms=loaded.total_latency_ms,
                created_at=loaded.created_at,
            )
            assert restored.step_count == 3
            assert len(restored.route) == 3
            assert restored.citations == [citation]
            assert restored.pending_approvals == [pending]
            assert restored.created_at.tzinfo == timezone.utc
    finally:
        engine.dispose()


def test_db_constraints_audit_triggers_and_fk_cascades(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "guardrails.db"))
    SessionLocal = get_session_factory(engine)
    try:
        with SessionLocal() as session:
            seed_sample_devices(session)
            session.add_all(
                [
                    TelemetryRecord(
                        device_id="cnc-01",
                        temperature=82.5,
                        vibration=7.2,
                        current=41.0,
                        rpm=3100.0,
                        health_score=62.0,
                        is_anomaly=True,
                    ),
                    Alert(
                        alert_id="alert-001",
                        device_id="cnc-01",
                        line_id="line-a",
                        severity=AlertSeverity.CRITICAL.value,
                        category="over_temperature",
                        message="CNC spindle temperature exceeded threshold 75.0 C.",
                        status=AlertStatus.OPEN.value,
                    ),
                    Workorder(
                        workorder_id="wo-001",
                        device_id="cnc-01",
                        alert_id="alert-001",
                        title="检查 CNC-01 主轴温升与润滑",
                        description="主轴温度 82.5C 超过阈值，需现场检查冷却与轴承润滑。",
                        priority=WorkorderPriority.HIGH.value,
                        status=WorkorderStatus.PENDING_APPROVAL.value,
                        created_by_agent="operations",
                    ),
                    AgentRun(
                        run_id="run-001",
                        query="诊断 cnc-01 过温并起草工单",
                        mode=RunMode.MULTI_AGENT.value,
                        step_count=3,
                        max_steps=6,
                        offline_fallback=True,
                        route_json="[]",
                        citations_json="[]",
                        pending_approvals_json="[]",
                        final_answer="已诊断并提交人工审批。",
                        total_latency_ms=88.2,
                    ),
                    ApprovalRequest(
                        approval_id="appr-001",
                        run_id="run-001",
                        action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                        target_id="wo-001",
                        caller_agent="operations",
                        tool_name="draft_workorder",
                        payload_json=json.dumps({"device_id": "cnc-01", "priority": "high"}),
                        summary="Draft high-priority workorder wo-001 for cnc-01.",
                        status=ApprovalStatus.PENDING.value,
                    ),
                    AuditLog(
                        trace_id="trace-001",
                        server_name=McpServerName.WORKORDER.value,
                        caller_agent="operations",
                        tool_name="draft_workorder",
                        arguments_json=json.dumps({"device_id": "cnc-01"}),
                        ok=True,
                        error_message=None,
                        latency_ms=12.4,
                    ),
                ]
            )
            session.commit()

        # 1. audit_logs append-only triggers block UPDATE and DELETE
        with SessionLocal() as session:
            with pytest.raises(DatabaseError, match="audit_logs is append-only"):
                session.execute(update(AuditLog).where(AuditLog.trace_id == "trace-001").values(ok=False))
                session.commit()
            session.rollback()

            with pytest.raises(DatabaseError, match="audit_logs is append-only"):
                session.execute(delete(AuditLog).where(AuditLog.trace_id == "trace-001"))
                session.commit()
            session.rollback()

        # 2. audit_logs CHECK constraints: blank server_name and negative latency_ms
        with SessionLocal() as session:
            session.add(
                AuditLog(
                    trace_id="trace-bad-srv",
                    server_name="   ",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    arguments_json="{}",
                    ok=True,
                    latency_ms=1.0,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                AuditLog(
                    trace_id="trace-bad-lat",
                    server_name=McpServerName.TELEMETRY.value,
                    caller_agent="diagnostics",
                    tool_name="list_devices",
                    arguments_json="{}",
                    ok=True,
                    latency_ms=-0.1,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 3. approval_requests CHECK constraints: invalid action_type & decision consistency
        with SessionLocal() as session:
            session.add(
                ApprovalRequest(
                    approval_id="appr-bad-action",
                    action_type="direct_shutdown",
                    target_id="cnc-01",
                    caller_agent="operations",
                    tool_name="shutdown",
                    payload_json="{}",
                    summary="Invalid action type",
                    status=ApprovalStatus.PENDING.value,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # pending with reviewer set must fail
            session.add(
                ApprovalRequest(
                    approval_id="appr-bad-pending",
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id="wo-001",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    payload_json="{}",
                    summary="Pending cannot have reviewer",
                    status=ApprovalStatus.PENDING.value,
                    reviewer="ops-lead",
                    decided_at=None,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # approved without decided_at or with blank reviewer must fail
            session.add(
                ApprovalRequest(
                    approval_id="appr-bad-approved",
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id="wo-001",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    payload_json="{}",
                    summary="Approved missing decided_at",
                    status=ApprovalStatus.APPROVED.value,
                    reviewer="ops-lead",
                    decided_at=None,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                ApprovalRequest(
                    approval_id="appr-blank-reviewer",
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id="wo-001",
                    caller_agent="operations",
                    tool_name="draft_workorder",
                    payload_json="{}",
                    summary="Approved blank reviewer",
                    status=ApprovalStatus.APPROVED.value,
                    reviewer="   ",
                    decided_at=utc_now(),
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 4. agent_runs CHECK constraints: invalid mode, negative latency, max_steps > 6
        with SessionLocal() as session:
            for bad_run in (
                AgentRun(
                    run_id="run-bad-mode",
                    query="q",
                    mode="rogue_mode",
                    step_count=1,
                    max_steps=6,
                    offline_fallback=True,
                    route_json="[]",
                    final_answer="x",
                    total_latency_ms=10.0,
                ),
                AgentRun(
                    run_id="run-bad-lat",
                    query="q",
                    mode="multi_agent",
                    step_count=1,
                    max_steps=6,
                    offline_fallback=True,
                    route_json="[]",
                    final_answer="x",
                    total_latency_ms=-5.0,
                ),
                AgentRun(
                    run_id="run-bad-steps",
                    query="q",
                    mode="multi_agent",
                    step_count=3,
                    max_steps=7,
                    offline_fallback=True,
                    route_json="[]",
                    final_answer="x",
                    total_latency_ms=10.0,
                ),
            ):
                session.add(bad_run)
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

        # 5. FK ON DELETE SET NULL (Alert -> Workorder.alert_id; AgentRun -> ApprovalRequest.run_id)
        with SessionLocal() as session:
            session.execute(delete(Alert).where(Alert.alert_id == "alert-001"))
            session.execute(delete(AgentRun).where(AgentRun.run_id == "run-001"))
            session.commit()

        with SessionLocal() as session:
            wo = session.scalar(select(Workorder).where(Workorder.workorder_id == "wo-001"))
            appr = session.scalar(
                select(ApprovalRequest).where(ApprovalRequest.approval_id == "appr-001")
            )
            assert wo is not None and wo.alert_id is None
            assert appr is not None and appr.run_id is None

        # 6. FK ON DELETE CASCADE (Device -> TelemetryRecord & Workorder)
        with SessionLocal() as session:
            session.execute(delete(Device).where(Device.device_id == "cnc-01"))
            session.commit()

        with SessionLocal() as session:
            assert (
                session.scalar(select(TelemetryRecord).where(TelemetryRecord.device_id == "cnc-01"))
                is None
            )
            assert (
                session.scalar(select(Workorder).where(Workorder.workorder_id == "wo-001")) is None
            )
    finally:
        engine.dispose()
