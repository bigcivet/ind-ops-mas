"""Heartbeat staleness watchdog that automatically transitions silent devices to offline."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.contracts.common import AlertSeverity, DeviceStatus, utc_now
from ind_ops_mas.db.models import Device, TelemetryRecord
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.mqtt.ingestor import MqttTelemetryIngestor

logger = logging.getLogger(__name__)

DEFAULT_DEVICE_OFFLINE_TIMEOUT_SECONDS: Final[int] = 30
DEFAULT_OFFLINE_SWEEP_INTERVAL_SECONDS: Final[float] = 5.0


@dataclass(frozen=True)
class OfflineSweepResult:
    """Structured outcome returned by a single heartbeat staleness sweep."""

    checked_devices: int
    marked_offline: tuple[str, ...]
    alerts_created: tuple[str, ...]
    alerts_updated: tuple[str, ...]
    swept_at: datetime


def _ensure_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _find_stale_device_entries(
    session: Session,
    *,
    timeout_seconds: int,
    sweep_now: datetime,
    include_simulated: bool,
) -> tuple[int, list[tuple[Device, datetime]]]:
    """Identify non-offline, non-maintenance devices whose heartbeat exceeded ``timeout_seconds``."""
    stmt = select(Device).where(
        Device.status.notin_(
            (DeviceStatus.OFFLINE.value, DeviceStatus.MAINTENANCE.value)
        )
    )
    if not include_simulated:
        stmt = stmt.where(Device.simulator_enabled.is_(False))
    candidates = list(session.scalars(stmt.order_by(Device.device_id)).all())
    if not candidates:
        return 0, []

    candidate_ids = [dev.device_id for dev in candidates]
    latest_ts_rows = session.execute(
        select(
            TelemetryRecord.device_id,
            func.max(TelemetryRecord.ts).label("max_ts"),
        )
        .where(TelemetryRecord.device_id.in_(candidate_ids))
        .group_by(TelemetryRecord.device_id)
    ).all()
    latest_tel_by_id: dict[str, datetime] = {
        row.device_id: _ensure_utc(row.max_ts)
        for row in latest_ts_rows
        if row.max_ts is not None
    }

    cutoff = sweep_now - timedelta(seconds=timeout_seconds)
    stale: list[tuple[Device, datetime]] = []

    for dev in candidates:
        last_seen = _ensure_utc(dev.last_seen_at) if dev.last_seen_at is not None else None
        latest_tel = latest_tel_by_id.get(dev.device_id)

        if last_seen is not None and latest_tel is not None:
            effective_last_seen = max(last_seen, latest_tel)
        elif last_seen is not None:
            effective_last_seen = last_seen
        elif latest_tel is not None:
            effective_last_seen = latest_tel
        else:
            # Never received telemetry/heartbeat yet but marked online: fall back to updated/created ts
            effective_last_seen = _ensure_utc(dev.updated_at or dev.created_at)

        if effective_last_seen <= cutoff:
            stale.append((dev, effective_last_seen))

    return len(candidates), stale


def sweep_stale_devices(
    session: Session,
    *,
    timeout_seconds: int = DEFAULT_DEVICE_OFFLINE_TIMEOUT_SECONDS,
    now: datetime | None = None,
    include_simulated: bool = False,
) -> OfflineSweepResult:
    """Transition silent devices past ``timeout_seconds`` to ``offline`` and emit deduplicated alerts.

    Caller controls transaction commit. Devices already in ``offline`` or operator-locked
    ``maintenance`` state are skipped. By default (``include_simulated=False``), only
    external devices (``simulator_enabled=False``) are swept so static historical tests
    and built-in demo fixtures with ``live_telemetry=False`` are never disrupted.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be > 0.")

    sweep_now = _ensure_utc(now or utc_now())
    checked_count, stale_entries = _find_stale_device_entries(
        session,
        timeout_seconds=timeout_seconds,
        sweep_now=sweep_now,
        include_simulated=include_simulated,
    )
    if not stale_entries:
        return OfflineSweepResult(
            checked_devices=checked_count,
            marked_offline=(),
            alerts_created=(),
            alerts_updated=(),
            swept_at=sweep_now,
        )

    marked_offline: list[str] = []
    alerts_created: list[str] = []
    alerts_updated: list[str] = []

    for dev, effective_last_seen in stale_entries:
        prev_status = dev.status
        dev.status = DeviceStatus.OFFLINE.value
        dev.updated_at = sweep_now
        marked_offline.append(dev.device_id)

        elapsed_sec = max(
            int(timeout_seconds),
            int((sweep_now - effective_last_seen).total_seconds()),
        )
        msg = (
            f"设备 {dev.device_id} 已超过 {timeout_seconds} 秒未收到遥测心跳"
            f"（已失联 {elapsed_sec} 秒），状态已由 {prev_status} 自动切换为 offline。"
        )
        alert_id, created = MqttTelemetryIngestor._upsert_active_alert(
            session,
            device=dev,
            category="comm_loss",
            severity=AlertSeverity.CRITICAL,
            message=msg,
            created_at=sweep_now,
        )
        if created:
            alerts_created.append(alert_id)
        else:
            alerts_updated.append(alert_id)

        logger.info(
            "Device heartbeat watchdog marked %r offline (%s -> offline, silent %ds >= %ds).",
            dev.device_id,
            prev_status,
            elapsed_sec,
            timeout_seconds,
        )

    session.flush()
    return OfflineSweepResult(
        checked_devices=checked_count,
        marked_offline=tuple(marked_offline),
        alerts_created=tuple(alerts_created),
        alerts_updated=tuple(alerts_updated),
        swept_at=sweep_now,
    )


def sweep_stale_devices_to_db(
    session_factory: sessionmaker[Session],
    *,
    timeout_seconds: int = DEFAULT_DEVICE_OFFLINE_TIMEOUT_SECONDS,
    now: datetime | None = None,
    include_simulated: bool = False,
) -> OfflineSweepResult:
    """Run a two-phase lock-minimizing stale-device sweep against ``session_factory``.

    Phase 1 checks staleness in a read-only session so idle sweeps acquire zero SQLite
    write locks. Only when at least one device appears stale does Phase 2 acquire a
    serialized ``BEGIN IMMEDIATE`` write transaction, re-verify freshness, and commit.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be > 0.")

    sweep_now = _ensure_utc(now or utc_now())
    with session_factory() as read_session:
        checked_count, stale_entries = _find_stale_device_entries(
            read_session,
            timeout_seconds=timeout_seconds,
            sweep_now=sweep_now,
            include_simulated=include_simulated,
        )
        if not stale_entries:
            return OfflineSweepResult(
                checked_devices=checked_count,
                marked_offline=(),
                alerts_created=(),
                alerts_updated=(),
                swept_at=sweep_now,
            )

    with session_factory() as write_session:
        begin_sqlite_immediate_if_needed(write_session)
        result = sweep_stale_devices(
            write_session,
            timeout_seconds=timeout_seconds,
            now=sweep_now,
            include_simulated=include_simulated,
        )
        write_session.commit()
        return result


__all__ = [
    "DEFAULT_DEVICE_OFFLINE_TIMEOUT_SECONDS",
    "DEFAULT_OFFLINE_SWEEP_INTERVAL_SECONDS",
    "OfflineSweepResult",
    "sweep_stale_devices",
    "sweep_stale_devices_to_db",
]
