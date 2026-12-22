"""Idempotent sample industrial equipment registry seed data."""

from __future__ import annotations

from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from ind_ops_mas.contracts.common import DeviceStatus
from ind_ops_mas.db.models import Device

SAMPLE_DEVICES: Final[tuple[dict[str, object], ...]] = (
    {
        "device_id": "cnc-01",
        "name": "CNC 数控加工中心 01",
        "line_id": "line-a",
        "device_type": "cnc_machine",
        "status": DeviceStatus.RUNNING.value,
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
        "temp_threshold": 68.0,
        "vibration_threshold": 6.5,
        "current_threshold": 24.0,
    },
)


def seed_sample_devices(session: Session) -> list[Device]:
    """Idempotently populate the minimal industrial device registry.

    Safe to call multiple times: existing ``device_id`` records are preserved
    without raising integrity errors.
    """
    existing_ids = set(session.scalars(select(Device.device_id)).all())
    for item in SAMPLE_DEVICES:
        if item["device_id"] not in existing_ids:
            session.add(Device(**item))
    session.commit()
    return list(session.scalars(select(Device).order_by(Device.device_id)).all())


__all__ = ["SAMPLE_DEVICES", "seed_sample_devices"]
