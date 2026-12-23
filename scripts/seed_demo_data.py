"""One-click reproducible demo data seeding via MQTT fault-injection simulator.

Creates all 7 SQLite tables, seeds the 6 standard industrial devices, runs the
reproducible MQTT fault-injection simulator to generate realistic time-series
telemetry curves and active alerts across multiple devices, and seeds one
sample pending approval for immediate Web console demonstration.
"""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from ind_ops_mas.config import get_settings
from ind_ops_mas.contracts.agents import AgentRole
from ind_ops_mas.contracts.common import (
    ApprovalActionType,
    ApprovalStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.db.models import ApprovalRequest, TelemetryRecord, Workorder
from ind_ops_mas.db.seed import seed_default_users, seed_sample_devices
from ind_ops_mas.db.session import get_session_factory, init_db
from ind_ops_mas.mqtt.simulator import (
    FaultInjection,
    FaultScenario,
    SimulationBatchReport,
    simulate_batch_to_db,
)

DEFAULT_DEMO_SEED = 20261222
DEFAULT_DEMO_STEPS = 16


def build_default_demo_faults(steps: int = DEFAULT_DEMO_STEPS) -> list[FaultInjection]:
    """Return a rich multi-device fault schedule scaled to ``steps`` for Web UI demos."""
    return [
        FaultInjection(
            "cnc-01",
            FaultScenario.OVERHEAT,
            start_step=max(1, steps - 6),
            severity_factor=1.15,
        ),
        FaultInjection(
            "pump-01",
            FaultScenario.BEARING_VIBRATION,
            start_step=max(1, steps - 5),
            severity_factor=1.05,
        ),
        FaultInjection(
            "motor-01",
            FaultScenario.OVERCURRENT,
            start_step=max(1, steps - 4),
            severity_factor=1.0,
        ),
        FaultInjection(
            "conveyor-01",
            FaultScenario.RPM_DROP,
            start_step=max(1, steps - 3),
            severity_factor=1.0,
        ),
    ]


def seed_demo_database(
    db_url: str | None = None,
    *,
    seed: int = DEFAULT_DEMO_SEED,
    steps: int = DEFAULT_DEMO_STEPS,
    reset: bool = False,
) -> SimulationBatchReport | None:
    """Initialize SQLite schema and populate reproducible MQTT demo data."""
    resolved_url = db_url or get_settings().database_url
    parsed = make_url(resolved_url)

    if (
        reset
        and parsed.drivername.startswith("sqlite")
        and parsed.database
        and parsed.database != ":memory:"
    ):
        db_file = Path(parsed.database)
        if db_file.exists():
            db_file.unlink()

    engine = init_db(resolved_url)
    try:
        session_factory = get_session_factory(engine)
        with session_factory() as session:
            seed_sample_devices(session)
            seed_default_users(session)
            existing_tel = session.scalar(select(func.count(TelemetryRecord.id))) or 0

        if existing_tel > 0 and not reset:
            return None

        now = utc_now().replace(microsecond=0)
        base_time = now - timedelta(seconds=max(1, steps - 1) * 30)
        report = simulate_batch_to_db(
            session_factory,
            steps=steps,
            seed=seed,
            faults=build_default_demo_faults(steps),
            auto_seed_devices=True,
            base_time=base_time,
            include_status=True,
        )

        # Ensure at least one pending approval exists on the Approvals workbench (on comp-01)
        with session_factory() as session:
            existing_appr = session.scalar(select(func.count(ApprovalRequest.approval_id))) or 0
            if existing_appr == 0:
                wo_id = "wo-demo-comp-001"
                appr_id = "appr-demo-comp-001"
                session.add(
                    Workorder(
                        workorder_id=wo_id,
                        device_id="comp-01",
                        alert_id=None,
                        title="COMP-01 螺杆空压机三滤与油冷器预防性维保工单",
                        description=(
                            "依据《air_compressor_hydraulic_pressure_sop.md》第 3.1 节周期维保规程，"
                            "计划清理油冷却器散热翅片并复核油气分离器压差。"
                        ),
                        priority=WorkorderPriority.MEDIUM.value,
                        status=WorkorderStatus.PENDING_APPROVAL.value,
                        created_by_agent=AgentRole.OPERATIONS.value,
                        created_at=now,
                        updated_at=now,
                    )
                )
                session.flush()
                session.add(
                    ApprovalRequest(
                        approval_id=appr_id,
                        run_id=None,
                        action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                        target_id=wo_id,
                        caller_agent=AgentRole.OPERATIONS.value,
                        tool_name="draft_workorder",
                        payload_json=json.dumps(
                            {
                                "workorder_id": wo_id,
                                "device_id": "comp-01",
                                "alert_id": None,
                                "title": "COMP-01 螺杆空压机三滤与油冷器预防性维保工单",
                                "description": (
                                    "依据《air_compressor_hydraulic_pressure_sop.md》第 3.1 节周期维保规程，"
                                    "计划清理油冷却器散热翅片并复核油气分离器压差。"
                                ),
                                "priority": WorkorderPriority.MEDIUM.value,
                            },
                            ensure_ascii=False,
                        ),
                        summary="为 comp-01 起草预防性三滤与油冷器维保工单 wo-demo-comp-001（待人工审批）",
                        status=ApprovalStatus.PENDING.value,
                        created_at=now,
                    )
                )
                session.commit()

        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Initialize SQLite DB and inject reproducible MQTT demo telemetry & alerts."
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="SQLAlchemy database URL (defaults to Settings().database_url).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_DEMO_SEED,
        help=f"Deterministic random seed (default: {DEFAULT_DEMO_SEED}).",
    )
    parser.add_argument(
        "--steps",
        type=int,
        default=DEFAULT_DEMO_STEPS,
        help=f"Number of simulated telemetry steps per device (default: {DEFAULT_DEMO_STEPS}).",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Remove existing SQLite database file before reseeding.",
    )
    args = parser.parse_args(argv)

    target_url = args.db_url or get_settings().database_url
    report = seed_demo_database(
        db_url=target_url,
        seed=args.seed,
        steps=args.steps,
        reset=args.reset,
    )
    if report is None:
        print(f"[seed_demo_data] Database already contains telemetry ({target_url}); skipped.")
        print("[seed_demo_data] Pass --reset to rebuild fresh reproducible demo data.")
    else:
        print(
            f"[seed_demo_data] Seeded {target_url} (seed={report.seed}, steps={report.steps}): "
            f"devices={len(report.device_ids)}, telemetry={report.telemetry_inserted}, "
            f"alerts_created={report.alerts_created}, alerts_updated={report.alerts_updated}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
