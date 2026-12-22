"""Pluggable MCP tool gateway protocol and SQLite-backed standalone adapter.

Aligns 100% with the frozen ``ind_ops_mas.contracts.mcp_tools`` schemas across all
3 standard MCP servers (``telemetry-mcp``, ``knowledge-mcp``, ``workorder-mcp``)
and all 10 registered tools so Stage 3 can seamlessly swap in ``McpToolGateway``.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, Final, Protocol, TypeVar, runtime_checkable
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.agents import AgentRole, ToolInvocationRecord
from ind_ops_mas.contracts.common import (
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    DeviceStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.contracts.mcp_tools import (
    AlertSummary,
    AnomalyMetricFinding,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DeviceSummary,
    DraftWorkorderInput,
    GetDeviceTelemetryInput,
    GetDeviceTelemetryOutput,
    GetWorkorderDetailInput,
    ListActiveAlertsInput,
    ListActiveAlertsOutput,
    ListDevicesInput,
    ListDevicesOutput,
    ListWorkordersInput,
    ListWorkordersOutput,
    McpServerName,
    McpToolEnvelope,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    SearchSopDocsInput,
    SearchSopDocsOutput,
    SopDocChunk,
    TelemetryPoint,
    WorkorderDetail,
    WorkorderSummary,
)
from ind_ops_mas.db.models import (
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
)

TOutput = TypeVar("TOutput")

TOOL_TO_SERVER: Final[dict[str, McpServerName]] = {
    "list_devices": McpServerName.TELEMETRY,
    "get_device_telemetry": McpServerName.TELEMETRY,
    "detect_device_anomaly": McpServerName.TELEMETRY,
    "list_active_alerts": McpServerName.TELEMETRY,
    "search_sop_docs": McpServerName.KNOWLEDGE,
    "list_workorders": McpServerName.WORKORDER,
    "get_workorder_detail": McpServerName.WORKORDER,
    "draft_workorder": McpServerName.WORKORDER,
    "request_status_change": McpServerName.WORKORDER,
    "request_shutdown_advice": McpServerName.WORKORDER,
}


@runtime_checkable
class ToolGatewayProtocol(Protocol):
    """Frozen-contract aligned protocol for invoking all 10 MCP tools."""

    def is_server_enabled(self, server: McpServerName) -> bool:
        """Return whether the specified MCP server is currently enabled."""

    # telemetry-mcp (read-only)
    def list_devices(
        self,
        payload: ListDevicesInput,
    ) -> McpToolEnvelope[ListDevicesOutput]:
        """List registered industrial devices."""

    def get_device_telemetry(
        self,
        payload: GetDeviceTelemetryInput,
    ) -> McpToolEnvelope[GetDeviceTelemetryOutput]:
        """Fetch recent time-series telemetry records for a device."""

    def detect_device_anomaly(
        self,
        payload: DetectDeviceAnomalyInput,
    ) -> McpToolEnvelope[DetectDeviceAnomalyOutput]:
        """Evaluate recent telemetry window against per-device thresholds."""

    def list_active_alerts(
        self,
        payload: ListActiveAlertsInput,
    ) -> McpToolEnvelope[ListActiveAlertsOutput]:
        """List open or acknowledged alerts."""

    # knowledge-mcp (read-only RAG)
    def search_sop_docs(
        self,
        payload: SearchSopDocsInput,
    ) -> McpToolEnvelope[SearchSopDocsOutput]:
        """Retrieve relevant maintenance SOP chunks with citation metadata."""

    # workorder-mcp (read-only + HITL controlled write)
    def list_workorders(
        self,
        payload: ListWorkordersInput,
    ) -> McpToolEnvelope[ListWorkordersOutput]:
        """List maintenance workorders."""

    def get_workorder_detail(
        self,
        payload: GetWorkorderDetailInput,
    ) -> McpToolEnvelope[WorkorderDetail]:
        """Get full details for a single workorder."""

    def draft_workorder(
        self,
        payload: DraftWorkorderInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Submit a draft workorder into the Human-in-the-Loop approval queue."""

    def request_status_change(
        self,
        payload: RequestStatusChangeInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Submit a workorder status transition into the Human-in-the-Loop approval queue."""

    def request_shutdown_advice(
        self,
        payload: RequestShutdownAdviceInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Submit an equipment shutdown recommendation into the Human-in-the-Loop approval queue."""


class _SopEntry:
    """Internal static SOP entry paired with retrieval keywords and target device types."""

    __slots__ = ("chunk", "device_types", "keywords")

    def __init__(
        self,
        *,
        doc_name: str,
        section: str,
        excerpt: str,
        device_types: tuple[str, ...],
        keywords: tuple[str, ...],
    ) -> None:
        self.chunk = SopDocChunk(
            doc_name=doc_name,
            section=section,
            score=0.5,
            excerpt=excerpt,
        )
        self.device_types = device_types
        self.keywords = keywords


DEFAULT_SOP_ENTRIES: Final[tuple[_SopEntry, ...]] = (
    _SopEntry(
        doc_name="CNC数控加工中心运维SOP.md",
        section="3.2 主轴过温故障排查与处置",
        excerpt=(
            "当主轴温度持续超过75°C阈值时，应优先核查主轴冷却液循环流量、温控油冷机换热效率与"
            "轴承润滑油压；若温升速率过快或伴随振动超限，需起草高优先级检修工单并评估人工审批停机。"
        ),
        device_types=("cnc_machine",),
        keywords=(
            "cnc",
            "主轴",
            "过温",
            "高温",
            "温度",
            "冷却",
            "润滑",
            "temperature",
            "over_temperature",
            "温升",
        ),
    ),
    _SopEntry(
        doc_name="高压液压泵维护手册.md",
        section="4.1 异常振动与气蚀根因诊断",
        excerpt=(
            "液压泵振动RMS超过7.5mm/s时，常见根因为吸油滤芯堵塞引发气蚀、联轴器不对中或柱塞轴承磨损；"
            "应检查吸油口负压、油液清洁度并安排检修工单校正同轴度与更换易损件。"
        ),
        device_types=("hydraulic_pump",),
        keywords=(
            "pump",
            "液压泵",
            "振动",
            "震动",
            "气蚀",
            "异响",
            "联轴器",
            "轴承",
            "vibration",
            "high_vibration",
        ),
    ),
    _SopEntry(
        doc_name="工业变频电机检修规程.md",
        section="2.3 过流与绕组过载处理",
        excerpt=(
            "主传动电机运行电流超过额定告警阈值（如45A）时，需排查负载机械卡阻、三相电压不平衡、"
            "变频器载波参数异常及定子绕组绝缘老化；若电流持续越限超过15%并伴随温升，须立即提交停机建议审批。"
        ),
        device_types=("induction_motor", "conveyor_drive"),
        keywords=(
            "motor",
            "电机",
            "过流",
            "电流",
            "过载",
            "绕组",
            "卡阻",
            "变频",
            "current",
            "over_current",
        ),
    ),
    _SopEntry(
        doc_name="螺杆空压机维护SOP.md",
        section="3.1 排气过温与压力异常处置",
        excerpt=(
            "螺杆空压机温度超过90°C阈值时，重点排查油冷却器翅片积灰、温控阀卡滞及润滑油油位不足；"
            "连续触发严重告警须清理散热通道并起草预防性维保工单。"
        ),
        device_types=("air_compressor",),
        keywords=(
            "comp",
            "空压机",
            "压缩机",
            "过温",
            "高温",
            "温度",
            "排气",
            "油冷",
            "temperature",
        ),
    ),
    _SopEntry(
        doc_name="焊接机械臂与输送驱动点检手册.md",
        section="5.2 伺服振动与传动过载排查",
        excerpt=(
            "六轴焊接机械臂或输送带驱动出现振动或电流超限时，应核查减速机背隙、伺服编码器反馈、"
            "皮带张紧度及导轨润滑状态，并在停机挂牌（LOTO）确认后开展机械校正。"
        ),
        device_types=("welding_robot", "conveyor_drive"),
        keywords=(
            "robot",
            "conveyor",
            "机械臂",
            "输送带",
            "伺服",
            "振动",
            "电流",
            "过流",
            "皮带",
            "减速机",
        ),
    ),
    _SopEntry(
        doc_name="产线设备紧急停机安全规程.md",
        section="1.2 高危故障停机审批与LOTO流程",
        excerpt=(
            "当设备健康度低于60分、出现多项关键指标同时越限或触发critical级告警时，"
            "运维智能体严禁直接下发停机指令，必须通过request_shutdown_advice提交停机建议，"
            "经值班工程师在审批工作台人工确认后执行受控降载停机与上锁挂牌（LOTO）。"
        ),
        device_types=(
            "cnc_machine",
            "hydraulic_pump",
            "induction_motor",
            "air_compressor",
            "welding_robot",
            "conveyor_drive",
        ),
        keywords=(
            "停机",
            "急停",
            "紧急",
            "高危",
            "严重",
            "shutdown",
            "critical",
            "审批",
            "过温",
            "振动",
            "过流",
        ),
    ),
)

_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9_-]+|[\u4e00-\u9fff]{1,4}", re.IGNORECASE)


def _elapsed_ms(start: float) -> float:
    return round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)


def _dump_arguments(payload: BaseModel) -> dict[str, Any]:
    return payload.model_dump(mode="json")


def _truncate_summary(text: str, *, max_len: int = 1000) -> str:
    """Safely truncate an approval summary to satisfy ``PendingApprovalResult`` <= 1000 chars."""
    cleaned = text.strip()
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[: max_len - 3].rstrip()}..."


class DbBackedToolAdapter:
    """Standalone SQLite-backed implementation of ``ToolGatewayProtocol``.

    Intended for Stage 2B autonomous runs and unit tests while preserving zero
    fabricated telemetry/workorder data and strict Human-in-the-Loop approval
    isolation for all write tools.
    """

    def __init__(
        self,
        session: Session,
        *,
        settings: Settings | None = None,
        server_flags: dict[McpServerName, bool] | None = None,
        sop_corpus: Sequence[SopDocChunk] | None = None,
    ) -> None:
        self.session = session
        if server_flags is not None:
            self._server_flags: dict[McpServerName, bool] = {
                McpServerName.TELEMETRY: server_flags.get(McpServerName.TELEMETRY, True),
                McpServerName.KNOWLEDGE: server_flags.get(McpServerName.KNOWLEDGE, True),
                McpServerName.WORKORDER: server_flags.get(McpServerName.WORKORDER, True),
            }
        elif settings is not None:
            self._server_flags = {
                McpServerName.TELEMETRY: settings.mcp_telemetry_enabled,
                McpServerName.KNOWLEDGE: settings.mcp_knowledge_enabled,
                McpServerName.WORKORDER: settings.mcp_workorder_enabled,
            }
        else:
            self._server_flags = {
                McpServerName.TELEMETRY: True,
                McpServerName.KNOWLEDGE: True,
                McpServerName.WORKORDER: True,
            }
        self._custom_sop_corpus: list[SopDocChunk] | None = (
            list(sop_corpus) if sop_corpus is not None else None
        )
        self._active_trace_id: str | None = None
        self._active_caller_agent: str | None = None
        self._auto_commit: bool = True

    def set_auto_commit(self, enabled: bool) -> None:
        """Control whether tool calls commit immediately or defer to the orchestrator."""
        self._auto_commit = bool(enabled)

    def set_call_context(
        self,
        *,
        trace_id: str | None = None,
        caller_agent: str | None = None,
    ) -> None:
        """Bind trace metadata for audit logging of subsequent tool calls."""
        self._active_trace_id = trace_id
        self._active_caller_agent = caller_agent

    def is_server_enabled(self, server: McpServerName) -> bool:
        """Return whether the specified MCP server is currently enabled."""
        return self._server_flags.get(server, True)

    def set_server_enabled(self, server: McpServerName, enabled: bool) -> None:
        """Hot-toggle an MCP server on or off."""
        self._server_flags[server] = bool(enabled)

    def _record_audit(
        self,
        *,
        server: McpServerName,
        tool_name: str,
        arguments: dict[str, Any],
        ok: bool,
        error_message: str | None,
        latency_ms: float,
        caller_agent: str,
    ) -> None:
        trace_id = self._active_trace_id or f"trace-{uuid4().hex[:12]}"
        resolved_caller = self._active_caller_agent or caller_agent
        log = AuditLog(
            trace_id=trace_id,
            server_name=server.value,
            caller_agent=resolved_caller,
            tool_name=tool_name,
            arguments_json=json.dumps(arguments, ensure_ascii=False, allow_nan=False),
            ok=ok,
            error_message=error_message,
            latency_ms=max(0.0, latency_ms),
        )
        self.session.add(log)
        if self._auto_commit:
            self.session.commit()
        else:
            self.session.flush()

    def _guard_server_enabled(
        self,
        *,
        server: McpServerName,
        tool_name: str,
        arguments: dict[str, Any],
        caller_agent: str,
        start: float,
    ) -> McpToolEnvelope[Any] | None:
        if self.is_server_enabled(server):
            return None
        latency_ms = _elapsed_ms(start)
        err = f"MCP server '{server.value}' is currently disabled."
        self._record_audit(
            server=server,
            tool_name=tool_name,
            arguments=arguments,
            ok=False,
            error_message=err,
            latency_ms=latency_ms,
            caller_agent=caller_agent,
        )
        return McpToolEnvelope(
            ok=False,
            tool=tool_name,
            data=None,
            error=err,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # 1. telemetry-mcp (Read-only)
    # ------------------------------------------------------------------

    def list_devices(
        self,
        payload: ListDevicesInput,
    ) -> McpToolEnvelope[ListDevicesOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.TELEMETRY,
            tool_name="list_devices",
            arguments=args,
            caller_agent="diagnostics",
            start=start,
        )
        if disabled is not None:
            return disabled

        stmt = select(Device).order_by(Device.device_id)
        if payload.line_id is not None:
            stmt = stmt.where(Device.line_id == payload.line_id)
        if payload.status is not None:
            stmt = stmt.where(Device.status == payload.status.value)
        stmt = stmt.limit(payload.limit)

        rows = list(self.session.scalars(stmt).all())
        devices = [
            DeviceSummary(
                device_id=row.device_id,
                name=row.name,
                line_id=row.line_id,
                device_type=row.device_type,
                status=DeviceStatus(row.status),
                temp_threshold=row.temp_threshold,
                vibration_threshold=row.vibration_threshold,
                current_threshold=row.current_threshold,
            )
            for row in rows
        ]
        output = ListDevicesOutput(devices=devices, total=len(devices))
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.TELEMETRY,
            tool_name="list_devices",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="diagnostics",
        )
        return McpToolEnvelope(ok=True, tool="list_devices", data=output, latency_ms=latency_ms)

    def get_device_telemetry(
        self,
        payload: GetDeviceTelemetryInput,
    ) -> McpToolEnvelope[GetDeviceTelemetryOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.TELEMETRY,
            tool_name="get_device_telemetry",
            arguments=args,
            caller_agent="diagnostics",
            start=start,
        )
        if disabled is not None:
            return disabled

        device = self.session.get(Device, payload.device_id)
        if device is None:
            latency_ms = _elapsed_ms(start)
            err = f"Device '{payload.device_id}' not found."
            self._record_audit(
                server=McpServerName.TELEMETRY,
                tool_name="get_device_telemetry",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent="diagnostics",
            )
            return McpToolEnvelope(
                ok=False,
                tool="get_device_telemetry",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        stmt = (
            select(TelemetryRecord)
            .where(TelemetryRecord.device_id == payload.device_id)
            .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
        )
        if payload.only_anomalies:
            stmt = stmt.where(TelemetryRecord.is_anomaly.is_(True))
        stmt = stmt.limit(payload.limit)

        rows = list(self.session.scalars(stmt).all())
        points = [
            TelemetryPoint(
                id=row.id,
                device_id=row.device_id,
                ts=row.ts,
                temperature=row.temperature,
                vibration=row.vibration,
                current=row.current,
                rpm=row.rpm,
                health_score=row.health_score,
                is_anomaly=row.is_anomaly,
            )
            for row in rows
        ]
        output = GetDeviceTelemetryOutput(
            device_id=payload.device_id,
            records=points,
            count=len(points),
        )
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.TELEMETRY,
            tool_name="get_device_telemetry",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="diagnostics",
        )
        return McpToolEnvelope(
            ok=True,
            tool="get_device_telemetry",
            data=output,
            latency_ms=latency_ms,
        )

    def detect_device_anomaly(
        self,
        payload: DetectDeviceAnomalyInput,
    ) -> McpToolEnvelope[DetectDeviceAnomalyOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.TELEMETRY,
            tool_name="detect_device_anomaly",
            arguments=args,
            caller_agent="diagnostics",
            start=start,
        )
        if disabled is not None:
            return disabled

        device = self.session.get(Device, payload.device_id)
        if device is None:
            latency_ms = _elapsed_ms(start)
            err = f"Device '{payload.device_id}' not found."
            self._record_audit(
                server=McpServerName.TELEMETRY,
                tool_name="detect_device_anomaly",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent="diagnostics",
            )
            return McpToolEnvelope(
                ok=False,
                tool="detect_device_anomaly",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        rows = list(
            self.session.scalars(
                select(TelemetryRecord)
                .where(TelemetryRecord.device_id == payload.device_id)
                .order_by(desc(TelemetryRecord.ts), desc(TelemetryRecord.id))
                .limit(payload.window_size)
            ).all()
        )

        if not rows:
            output = DetectDeviceAnomalyOutput(
                device_id=device.device_id,
                is_anomaly=device.status in (DeviceStatus.WARNING.value, DeviceStatus.FAULT.value),
                severity=(
                    AlertSeverity.CRITICAL
                    if device.status == DeviceStatus.FAULT.value
                    else AlertSeverity.WARNING
                    if device.status == DeviceStatus.WARNING.value
                    else AlertSeverity.INFO
                ),
                health_score=100.0 if device.status == DeviceStatus.RUNNING.value else 75.0,
                findings=[],
                summary=f"设备 {device.device_id} 当前暂无遥测采样记录，台账状态为 {device.status}。",
            )
        else:
            latest = rows[0]
            findings = [
                AnomalyMetricFinding(
                    metric="temperature",
                    current_value=round(latest.temperature, 3),
                    threshold=round(device.temp_threshold, 3),
                    exceeded=latest.temperature > device.temp_threshold,
                ),
                AnomalyMetricFinding(
                    metric="vibration",
                    current_value=round(latest.vibration, 3),
                    threshold=round(device.vibration_threshold, 3),
                    exceeded=latest.vibration > device.vibration_threshold,
                ),
                AnomalyMetricFinding(
                    metric="current",
                    current_value=round(latest.current, 3),
                    threshold=round(device.current_threshold, 3),
                    exceeded=latest.current > device.current_threshold,
                ),
            ]
            exceeded_findings = [item for item in findings if item.exceeded]
            window_anomaly_count = sum(1 for row in rows if row.is_anomaly)
            is_anomaly = bool(
                exceeded_findings or latest.is_anomaly or window_anomaly_count > 0
            )
            severe_overshoot = any(
                item.threshold > 0 and item.current_value >= item.threshold * 1.15
                for item in exceeded_findings
            )
            if (
                latest.health_score < 60.0
                or len(exceeded_findings) >= 2
                or severe_overshoot
                or device.status == DeviceStatus.FAULT.value
            ):
                severity = AlertSeverity.CRITICAL
            elif is_anomaly or device.status == DeviceStatus.WARNING.value:
                severity = AlertSeverity.WARNING
            else:
                severity = AlertSeverity.INFO

            if exceeded_findings:
                metric_desc = "、".join(
                    f"{item.metric}={item.current_value}（阈值 {item.threshold}）"
                    for item in exceeded_findings
                )
                summary = (
                    f"设备 {device.device_id} 近 {len(rows)} 条遥测窗口检出异常"
                    f"（异常点 {window_anomaly_count}/{len(rows)}，健康度 {latest.health_score:.1f}）："
                    f"{metric_desc} 超限。"
                )
            elif is_anomaly:
                summary = (
                    f"设备 {device.device_id} 窗口内存在 {window_anomaly_count} 条异常标记，"
                    f"当前健康度 {latest.health_score:.1f}，建议持续复核。"
                )
            else:
                summary = (
                    f"设备 {device.device_id} 近 {len(rows)} 条遥测均在安全阈值内"
                    f"（温度 {latest.temperature:.1f}°C、振动 {latest.vibration:.2f}mm/s、"
                    f"电流 {latest.current:.1f}A，健康度 {latest.health_score:.1f}）。"
                )

            output = DetectDeviceAnomalyOutput(
                device_id=device.device_id,
                is_anomaly=is_anomaly,
                severity=severity,
                health_score=round(latest.health_score, 3),
                findings=findings,
                summary=summary,
            )

        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.TELEMETRY,
            tool_name="detect_device_anomaly",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="diagnostics",
        )
        return McpToolEnvelope(
            ok=True,
            tool="detect_device_anomaly",
            data=output,
            latency_ms=latency_ms,
        )

    def list_active_alerts(
        self,
        payload: ListActiveAlertsInput,
    ) -> McpToolEnvelope[ListActiveAlertsOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.TELEMETRY,
            tool_name="list_active_alerts",
            arguments=args,
            caller_agent="diagnostics",
            start=start,
        )
        if disabled is not None:
            return disabled

        stmt = (
            select(Alert)
            .where(Alert.status.in_([AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value]))
            .order_by(desc(Alert.created_at))
        )
        if payload.device_id is not None:
            stmt = stmt.where(Alert.device_id == payload.device_id)
        if payload.line_id is not None:
            stmt = stmt.where(Alert.line_id == payload.line_id)
        if payload.severity is not None:
            stmt = stmt.where(Alert.severity == payload.severity.value)
        stmt = stmt.limit(payload.limit)

        rows = list(self.session.scalars(stmt).all())
        alerts = [
            AlertSummary(
                alert_id=row.alert_id,
                device_id=row.device_id,
                line_id=row.line_id,
                severity=AlertSeverity(row.severity),
                category=row.category,
                message=row.message,
                status=AlertStatus(row.status),
                created_at=row.created_at,
                resolved_at=row.resolved_at,
            )
            for row in rows
        ]
        output = ListActiveAlertsOutput(alerts=alerts, total=len(alerts))
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.TELEMETRY,
            tool_name="list_active_alerts",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="diagnostics",
        )
        return McpToolEnvelope(
            ok=True,
            tool="list_active_alerts",
            data=output,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # 2. knowledge-mcp (Read-only RAG)
    # ------------------------------------------------------------------

    def search_sop_docs(
        self,
        payload: SearchSopDocsInput,
    ) -> McpToolEnvelope[SearchSopDocsOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.KNOWLEDGE,
            tool_name="search_sop_docs",
            arguments=args,
            caller_agent="diagnostics",
            start=start,
        )
        if disabled is not None:
            return disabled

        q_lower = payload.query.lower()
        tokens = {tok.lower() for tok in _TOKEN_RE.findall(payload.query) if len(tok) >= 1}

        scored: list[tuple[float, SopDocChunk]] = []
        if self._custom_sop_corpus is not None:
            for chunk in self._custom_sop_corpus:
                haystack = f"{chunk.doc_name} {chunk.section} {chunk.excerpt}".lower()
                hits = sum(1 for tok in tokens if tok in haystack)
                if hits > 0 or q_lower in haystack:
                    score = min(1.0, round(0.4 + 0.15 * hits, 3))
                    scored.append(
                        (
                            score,
                            SopDocChunk(
                                doc_name=chunk.doc_name,
                                section=chunk.section,
                                score=score,
                                excerpt=chunk.excerpt,
                            ),
                        )
                    )
        else:
            for entry in DEFAULT_SOP_ENTRIES:
                kw_hits = sum(1 for kw in entry.keywords if kw in q_lower)
                haystack = (
                    f"{entry.chunk.doc_name} {entry.chunk.section} {entry.chunk.excerpt}"
                ).lower()
                token_hits = sum(1 for tok in tokens if len(tok) >= 2 and tok in haystack)
                device_bonus = (
                    0.32
                    if payload.device_type and payload.device_type in entry.device_types
                    else 0.0
                )
                raw_score = device_bonus + 0.18 * kw_hits + 0.06 * token_hits
                if raw_score > 0.0:
                    score = min(0.99, round(0.35 + raw_score, 3))
                    scored.append(
                        (
                            score,
                            SopDocChunk(
                                doc_name=entry.chunk.doc_name,
                                section=entry.chunk.section,
                                score=score,
                                excerpt=entry.chunk.excerpt,
                            ),
                        )
                    )

        scored.sort(key=lambda pair: (-pair[0], pair[1].doc_name, pair[1].section))
        results = [item for _, item in scored[: payload.top_k]]
        output = SearchSopDocsOutput(
            query=payload.query,
            results=results,
            total=len(results),
        )
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.KNOWLEDGE,
            tool_name="search_sop_docs",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="diagnostics",
        )
        return McpToolEnvelope(
            ok=True,
            tool="search_sop_docs",
            data=output,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # 3. workorder-mcp (Read-only + HITL controlled write)
    # ------------------------------------------------------------------

    def list_workorders(
        self,
        payload: ListWorkordersInput,
    ) -> McpToolEnvelope[ListWorkordersOutput]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.WORKORDER,
            tool_name="list_workorders",
            arguments=args,
            caller_agent="operations",
            start=start,
        )
        if disabled is not None:
            return disabled

        stmt = select(Workorder).order_by(desc(Workorder.created_at))
        if payload.device_id is not None:
            stmt = stmt.where(Workorder.device_id == payload.device_id)
        if payload.status is not None:
            stmt = stmt.where(Workorder.status == payload.status.value)
        if payload.priority is not None:
            stmt = stmt.where(Workorder.priority == payload.priority.value)
        stmt = stmt.limit(payload.limit)

        rows = list(self.session.scalars(stmt).all())
        workorders = [
            WorkorderSummary(
                workorder_id=row.workorder_id,
                device_id=row.device_id,
                alert_id=row.alert_id,
                title=row.title,
                priority=WorkorderPriority(row.priority),
                status=WorkorderStatus(row.status),
                created_by_agent=row.created_by_agent,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
        output = ListWorkordersOutput(workorders=workorders, total=len(workorders))
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.WORKORDER,
            tool_name="list_workorders",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="operations",
        )
        return McpToolEnvelope(
            ok=True,
            tool="list_workorders",
            data=output,
            latency_ms=latency_ms,
        )

    def get_workorder_detail(
        self,
        payload: GetWorkorderDetailInput,
    ) -> McpToolEnvelope[WorkorderDetail]:
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.WORKORDER,
            tool_name="get_workorder_detail",
            arguments=args,
            caller_agent="operations",
            start=start,
        )
        if disabled is not None:
            return disabled

        row = self.session.get(Workorder, payload.workorder_id)
        if row is None:
            latency_ms = _elapsed_ms(start)
            err = f"Workorder '{payload.workorder_id}' not found."
            self._record_audit(
                server=McpServerName.WORKORDER,
                tool_name="get_workorder_detail",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent="operations",
            )
            return McpToolEnvelope(
                ok=False,
                tool="get_workorder_detail",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        detail = WorkorderDetail(
            workorder_id=row.workorder_id,
            device_id=row.device_id,
            alert_id=row.alert_id,
            title=row.title,
            description=row.description,
            priority=WorkorderPriority(row.priority),
            status=WorkorderStatus(row.status),
            created_by_agent=row.created_by_agent,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.WORKORDER,
            tool_name="get_workorder_detail",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent="operations",
        )
        return McpToolEnvelope(
            ok=True,
            tool="get_workorder_detail",
            data=detail,
            latency_ms=latency_ms,
        )

    def draft_workorder(
        self,
        payload: DraftWorkorderInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Create a draft workorder strictly in ``pending_approval`` + HITL approval queue."""
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.WORKORDER,
            tool_name="draft_workorder",
            arguments=args,
            caller_agent=payload.caller_agent,
            start=start,
        )
        if disabled is not None:
            return disabled

        device = self.session.get(Device, payload.device_id)
        if device is None:
            latency_ms = _elapsed_ms(start)
            err = f"Device '{payload.device_id}' not found."
            self._record_audit(
                server=McpServerName.WORKORDER,
                tool_name="draft_workorder",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent=payload.caller_agent,
            )
            return McpToolEnvelope(
                ok=False,
                tool="draft_workorder",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        resolved_alert_id = payload.alert_id
        if resolved_alert_id is not None and self.session.get(Alert, resolved_alert_id) is None:
            resolved_alert_id = None

        workorder_id = f"wo-{uuid4().hex[:10]}"
        approval_id = f"appr-{uuid4().hex[:10]}"
        created_at = utc_now()
        summary = _truncate_summary(
            f"起草设备 {payload.device_id} 维修工单 {workorder_id}"
            f"（优先级 {payload.priority.value}）：{payload.title}"
        )

        # Validate frozen PendingApprovalResult BEFORE persisting ORM rows or audit log
        result = PendingApprovalResult(
            approval_id=approval_id,
            action_type=ApprovalActionType.DRAFT_WORKORDER,
            target_id=workorder_id,
            summary=summary,
            created_at=created_at,
        )

        workorder = Workorder(
            workorder_id=workorder_id,
            device_id=payload.device_id,
            alert_id=resolved_alert_id,
            title=payload.title,
            description=payload.description,
            priority=payload.priority.value,
            status=WorkorderStatus.PENDING_APPROVAL.value,
            created_by_agent=payload.caller_agent,
            created_at=created_at,
            updated_at=created_at,
        )
        approval_payload = {
            **args,
            "workorder_id": workorder_id,
            "alert_id": resolved_alert_id,
        }
        approval = ApprovalRequest(
            approval_id=approval_id,
            run_id=None,
            action_type=ApprovalActionType.DRAFT_WORKORDER.value,
            target_id=workorder_id,
            caller_agent=payload.caller_agent,
            tool_name="draft_workorder",
            payload_json=json.dumps(approval_payload, ensure_ascii=False, allow_nan=False),
            summary=result.summary,
            status=ApprovalStatus.PENDING.value,
            created_at=created_at,
        )
        self.session.add_all([workorder, approval])
        self.session.flush()

        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.WORKORDER,
            tool_name="draft_workorder",
            arguments=approval_payload,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent=payload.caller_agent,
        )
        return McpToolEnvelope(
            ok=True,
            tool="draft_workorder",
            data=result,
            latency_ms=latency_ms,
        )

    def request_status_change(
        self,
        payload: RequestStatusChangeInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Queue a workorder status change without mutating ``workorders.status`` directly."""
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.WORKORDER,
            tool_name="request_status_change",
            arguments=args,
            caller_agent=payload.caller_agent,
            start=start,
        )
        if disabled is not None:
            return disabled

        workorder = self.session.get(Workorder, payload.workorder_id)
        if workorder is None:
            latency_ms = _elapsed_ms(start)
            err = f"Workorder '{payload.workorder_id}' not found."
            self._record_audit(
                server=McpServerName.WORKORDER,
                tool_name="request_status_change",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent=payload.caller_agent,
            )
            return McpToolEnvelope(
                ok=False,
                tool="request_status_change",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        approval_id = f"appr-{uuid4().hex[:10]}"
        created_at = utc_now()
        summary = _truncate_summary(
            f"申请将工单 {workorder.workorder_id} 状态由 {workorder.status} 变更为 "
            f"{payload.target_status.value}：{payload.reason}"
        )

        # Validate frozen PendingApprovalResult BEFORE persisting ORM row or audit log
        result = PendingApprovalResult(
            approval_id=approval_id,
            action_type=ApprovalActionType.REQUEST_STATUS_CHANGE,
            target_id=workorder.workorder_id,
            summary=summary,
            created_at=created_at,
        )

        approval = ApprovalRequest(
            approval_id=approval_id,
            run_id=None,
            action_type=ApprovalActionType.REQUEST_STATUS_CHANGE.value,
            target_id=workorder.workorder_id,
            caller_agent=payload.caller_agent,
            tool_name="request_status_change",
            payload_json=json.dumps(args, ensure_ascii=False, allow_nan=False),
            summary=result.summary,
            status=ApprovalStatus.PENDING.value,
            created_at=created_at,
        )
        self.session.add(approval)
        self.session.flush()

        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.WORKORDER,
            tool_name="request_status_change",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent=payload.caller_agent,
        )
        return McpToolEnvelope(
            ok=True,
            tool="request_status_change",
            data=result,
            latency_ms=latency_ms,
        )

    def request_shutdown_advice(
        self,
        payload: RequestShutdownAdviceInput,
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Queue an equipment shutdown recommendation without mutating ``devices.status``."""
        start = time.perf_counter()
        args = _dump_arguments(payload)
        disabled = self._guard_server_enabled(
            server=McpServerName.WORKORDER,
            tool_name="request_shutdown_advice",
            arguments=args,
            caller_agent=payload.caller_agent,
            start=start,
        )
        if disabled is not None:
            return disabled

        device = self.session.get(Device, payload.device_id)
        if device is None:
            latency_ms = _elapsed_ms(start)
            err = f"Device '{payload.device_id}' not found."
            self._record_audit(
                server=McpServerName.WORKORDER,
                tool_name="request_shutdown_advice",
                arguments=args,
                ok=False,
                error_message=err,
                latency_ms=latency_ms,
                caller_agent=payload.caller_agent,
            )
            return McpToolEnvelope(
                ok=False,
                tool="request_shutdown_advice",
                data=None,
                error=err,
                latency_ms=latency_ms,
            )

        approval_id = f"appr-{uuid4().hex[:10]}"
        created_at = utc_now()
        downtime_note = (
            f"（预计停机 {payload.estimated_downtime_minutes} 分钟）"
            if payload.estimated_downtime_minutes is not None
            else ""
        )
        summary = _truncate_summary(
            f"建议对设备 {device.device_id} 执行受控停机保护{downtime_note}"
            f"（严重度 {payload.severity.value}）：{payload.reason}"
        )

        # Validate frozen PendingApprovalResult BEFORE persisting ORM row or audit log
        result = PendingApprovalResult(
            approval_id=approval_id,
            action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE,
            target_id=device.device_id,
            summary=summary,
            created_at=created_at,
        )

        approval = ApprovalRequest(
            approval_id=approval_id,
            run_id=None,
            action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE.value,
            target_id=device.device_id,
            caller_agent=payload.caller_agent,
            tool_name="request_shutdown_advice",
            payload_json=json.dumps(args, ensure_ascii=False, allow_nan=False),
            summary=result.summary,
            status=ApprovalStatus.PENDING.value,
            created_at=created_at,
        )
        self.session.add(approval)
        self.session.flush()

        latency_ms = _elapsed_ms(start)
        self._record_audit(
            server=McpServerName.WORKORDER,
            tool_name="request_shutdown_advice",
            arguments=args,
            ok=True,
            error_message=None,
            latency_ms=latency_ms,
            caller_agent=payload.caller_agent,
        )
        return McpToolEnvelope(
            ok=True,
            tool="request_shutdown_advice",
            data=result,
            latency_ms=latency_ms,
        )


def invoke_gateway_tool(
    gateway: ToolGatewayProtocol,
    *,
    server: McpServerName,
    tool_name: str,
    payload: BaseModel,
    trace_id: str,
    caller_agent: AgentRole,
) -> tuple[McpToolEnvelope[Any], ToolInvocationRecord]:
    """Invoke a tool on any ``ToolGatewayProtocol`` and return ``(envelope, record)``.

    Never raises on disabled MCP servers or runtime tool errors: failures are
    captured cleanly into both ``McpToolEnvelope(ok=False)`` and
    ``ToolInvocationRecord(ok=False)``.
    """
    start = time.perf_counter()
    arguments = _dump_arguments(payload)
    context_setter = getattr(gateway, "set_call_context", None)
    if callable(context_setter):
        context_setter(trace_id=trace_id, caller_agent=caller_agent.value)

    try:
        method: Callable[[Any], McpToolEnvelope[Any]] | None = getattr(gateway, tool_name, None)
        call_tool_fn = getattr(gateway, "call_tool", None)
        if method is not None:
            envelope = method(payload)
        elif call_tool_fn is not None:
            envelope = call_tool_fn(
                tool_name,
                payload,
                server_name=server,
                caller_agent=caller_agent.value,
                trace_id=trace_id,
            )
        else:
            raise AttributeError(f"Tool gateway does not implement '{tool_name}'.")
        if not isinstance(envelope, McpToolEnvelope):
            raise TypeError(
                f"Tool '{tool_name}' returned {type(envelope).__name__}, expected McpToolEnvelope."
            )
    except Exception as exc:  # noqa: BLE001 - intentional graceful degradation boundary
        latency_ms = _elapsed_ms(start)
        err_msg = f"{type(exc).__name__}: {exc}"
        envelope = McpToolEnvelope(
            ok=False,
            tool=tool_name,
            data=None,
            error=err_msg,
            latency_ms=latency_ms,
        )
    finally:
        if callable(context_setter):
            context_setter(trace_id=None, caller_agent=None)

    record = ToolInvocationRecord(
        trace_id=trace_id,
        server_name=server,
        tool_name=tool_name,
        caller_agent=caller_agent,
        arguments=arguments,
        ok=envelope.ok,
        error_message=None if envelope.ok else (envelope.error or "Unknown MCP tool error"),
        latency_ms=envelope.latency_ms,
    )
    return envelope, record


__all__ = [
    "DEFAULT_SOP_ENTRIES",
    "TOOL_TO_SERVER",
    "DbBackedToolAdapter",
    "ToolGatewayProtocol",
    "invoke_gateway_tool",
]
