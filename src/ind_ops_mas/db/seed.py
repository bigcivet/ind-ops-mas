"""Idempotent sample production lines, devices, and RBAC user seed data."""

from __future__ import annotations

from typing import Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ind_ops_mas.config import Settings, get_settings
from ind_ops_mas.contracts.common import DeviceStatus
from ind_ops_mas.db.models import Device, ProductionLine, User
from ind_ops_mas.security import UserRole, generate_ingest_token, hash_password

SAMPLE_LINES: Final[tuple[dict[str, str], ...]] = (
    {
        "line_id": "line-a",
        "name": "A 号精密加工产线",
        "description": "承担精密 CNC 数控加工、高压液压冷却与主传动动力监控。",
        "location": "一号车间东区",
    },
    {
        "line_id": "line-b",
        "name": "B 号总装动力产线",
        "description": "承担压缩空气动力供给、六轴焊接机械臂与精加工输送联动。",
        "location": "二号车间西区",
    },
)

SAMPLE_DEVICES: Final[tuple[dict[str, object], ...]] = (
    {
        "device_id": "cnc-01",
        "name": "CNC 数控加工中心 01",
        "line_id": "line-a",
        "device_type": "cnc_machine",
        "status": DeviceStatus.RUNNING.value,
        "protocol": "mqtt",
        "simulator_enabled": True,
        "temp_threshold": 75.0,
        "vibration_threshold": 6.0,
        "current_threshold": 38.0,
    },
    {
        "device_id": "pump-01",
        "name": "高压冷却液压泵 01",
        "line_id": "line-a",
        "device_type": "hydraulic_pump",
        "status": DeviceStatus.RUNNING.value,
        "protocol": "http",
        "simulator_enabled": True,
        "temp_threshold": 70.0,
        "vibration_threshold": 7.5,
        "current_threshold": 32.0,
    },
    {
        "device_id": "motor-01",
        "name": "主传动变频电机 01",
        "line_id": "line-a",
        "device_type": "induction_motor",
        "status": DeviceStatus.RUNNING.value,
        "protocol": "http",
        "simulator_enabled": True,
        "temp_threshold": 85.0,
        "vibration_threshold": 5.5,
        "current_threshold": 45.0,
    },
    {
        "device_id": "comp-01",
        "name": "螺杆空气压缩机 01",
        "line_id": "line-b",
        "device_type": "air_compressor",
        "status": DeviceStatus.RUNNING.value,
        "protocol": "mqtt",
        "simulator_enabled": True,
        "temp_threshold": 90.0,
        "vibration_threshold": 8.0,
        "current_threshold": 55.0,
    },
    {
        "device_id": "robot-01",
        "name": "六轴焊接机械臂 01",
        "line_id": "line-b",
        "device_type": "welding_robot",
        "status": DeviceStatus.IDLE.value,
        "protocol": "http",
        "simulator_enabled": True,
        "temp_threshold": 65.0,
        "vibration_threshold": 4.5,
        "current_threshold": 28.0,
    },
    {
        "device_id": "conveyor-01",
        "name": "精加工输送带驱动 01",
        "line_id": "line-b",
        "device_type": "conveyor_drive",
        "status": DeviceStatus.RUNNING.value,
        "protocol": "mqtt",
        "simulator_enabled": True,
        "temp_threshold": 68.0,
        "vibration_threshold": 6.5,
        "current_threshold": 24.0,
    },
)


def seed_production_lines(session: Session) -> list[ProductionLine]:
    """Idempotently populate default production lines and backfill unknown device line_ids."""
    existing_ids = set(session.scalars(select(ProductionLine.line_id)).all())
    for item in SAMPLE_LINES:
        if item["line_id"] not in existing_ids:
            session.add(ProductionLine(**item))
            existing_ids.add(item["line_id"])

    # Backfill any line_ids already present in devices table
    device_line_ids = set(session.scalars(select(Device.line_id).distinct()).all())
    for line_id in sorted(device_line_ids):
        if line_id and line_id not in existing_ids:
            session.add(
                ProductionLine(
                    line_id=line_id,
                    name=f"产线 {line_id}",
                    description="根据设备台账自动补齐的产线记录",
                    location="",
                )
            )
            existing_ids.add(line_id)

    session.commit()
    return list(session.scalars(select(ProductionLine).order_by(ProductionLine.line_id)).all())


def seed_sample_devices(session: Session) -> list[Device]:
    """Idempotently populate default production lines and sample industrial devices.

    Safe to call multiple times: existing ``device_id`` records are preserved
    without raising integrity errors.
    """
    seed_production_lines(session)

    existing_devices = {
        dev.device_id: dev for dev in session.scalars(select(Device)).all()
    }
    for item in SAMPLE_DEVICES:
        dev_id = str(item["device_id"])
        line_id = str(item["line_id"])
        default_topic = f"factory/{line_id}/{dev_id}/telemetry"
        if dev_id not in existing_devices:
            session.add(
                Device(
                    **item,
                    ingest_token=generate_ingest_token(),
                    mqtt_topic=default_topic,
                )
            )
        else:
            dev = existing_devices[dev_id]
            if not dev.ingest_token or not dev.ingest_token.strip():
                dev.ingest_token = generate_ingest_token()
            if not dev.mqtt_topic or not dev.mqtt_topic.strip():
                dev.mqtt_topic = default_topic

    session.commit()
    return list(session.scalars(select(Device).order_by(Device.device_id)).all())


def seed_default_users(
    session: Session,
    *,
    settings: Settings | None = None,
) -> list[User]:
    """Seed the 3 local demo RBAC accounts ONLY when the ``users`` table is empty."""
    existing_count = session.scalar(select(func.count(User.user_id))) or 0
    if existing_count > 0:
        return list(session.scalars(select(User).order_by(User.username)).all())

    cfg = settings or get_settings()
    defaults = (
        ("user-admin", "admin", "系统管理员", UserRole.ADMIN.value, cfg.seed_admin_password),
        ("user-operator", "operator", "运维工程师", UserRole.OPERATOR.value, cfg.seed_operator_password),
        ("user-viewer", "viewer", "只读巡检员", UserRole.VIEWER.value, cfg.seed_viewer_password),
    )
    for user_id, username, display_name, role, password in defaults:
        session.add(
            User(
                user_id=user_id,
                username=username,
                display_name=display_name,
                role=role,
                password_hash=hash_password(password),
                is_active=True,
            )
        )
    session.commit()
    return list(session.scalars(select(User).order_by(User.username)).all())


__all__ = [
    "SAMPLE_DEVICES",
    "SAMPLE_LINES",
    "seed_default_users",
    "seed_production_lines",
    "seed_sample_devices",
]
