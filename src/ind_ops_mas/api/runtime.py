"""Runtime services, MCP hot-plug manager, demo seed bootstrap, and local fallback orchestrator.

Provides clean dependency-injection boundaries so Stage 3 integration can plug in
``McpToolGateway`` (Worker A) and ``MultiAgentOrchestrator`` (Worker B) seamlessly,
while Stage 2C runs standalone end-to-end against real SQLite persistence.
"""

from __future__ import annotations

import inspect
import json
import logging
import threading
import time
from datetime import timedelta
from enum import Enum
from typing import Any, Final, Protocol
from uuid import uuid4

import anyio
from pydantic import TypeAdapter
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import Settings, get_settings
from ind_ops_mas.contracts.agents import (
    MAX_AGENT_STEPS,
    AgentRole,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationResponse,
    CollaborationState,
    RunMode,
    ToolInvocationRecord,
)
from ind_ops_mas.contracts.api import McpServerStatusItem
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
    MCP_TOOL_CATALOG,
    McpAccessMode,
    McpServerName,
    PendingApprovalResult,
    SopDocChunk,
)
from ind_ops_mas.db.models import (
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
)
from ind_ops_mas.db.seed import seed_default_users, seed_sample_devices
from ind_ops_mas.db.session import get_session_factory, init_db
from ind_ops_mas.llm.runtime_config import LlmRuntimeConfigService
from ind_ops_mas.mqtt.external_mqtt import ExternalMqttManager
from ind_ops_mas.mqtt.http_pull import HttpPullPoller
from ind_ops_mas.mqtt.live_stream import IngestStats

logger = logging.getLogger(__name__)


class ApiServiceError(Exception):
    """Structured API error rendered through the frozen ``ApiErrorResponse`` envelope."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        *,
        detail: dict[str, Any] | None = None,
        trace_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.detail = detail
        self.trace_id = trace_id or f"trace-{uuid4().hex[:12]}"


_SERVER_DESCRIPTIONS: Final[dict[McpServerName, str]] = {
    McpServerName.TELEMETRY: "只读工业设备台账、时序遥测查询、异常检测与活跃告警检索服务",
    McpServerName.KNOWLEDGE: "只读工业运维 SOP 与故障排查手册知识库 RAG 检索服务",
    McpServerName.WORKORDER: "读写隔离运维工单管理服务（写操作强制进入人工审批队列）",
}

_BUILTIN_SOP_CATALOG: Final[tuple[dict[str, Any], ...]] = (
    {
        "device_types": ("cnc_machine",),
        "keywords": ("温度", "温升", "过温", "振动", "主轴", "轴承", "cnc", "润滑", "over_temperature"),
        "doc_name": "cnc_spindle_maintenance_sop.md",
        "section": "3.2 主轴温升与振动联合异常处理",
        "score": 0.94,
        "excerpt": (
            "当 CNC 主轴温度超过 75°C 且振动 RMS 大于 6.0 mm/s 时，首要排查主轴轴承润滑油路压力与冷却液流量；"
            "若温升持续超过 82°C，应立即起草高优先级维修工单并视情况申请计划停机检查。"
        ),
    },
    {
        "device_types": ("cnc_machine",),
        "keywords": ("电流", "过流", "刀具", "负载", "cnc", "进给"),
        "doc_name": "cnc_spindle_maintenance_sop.md",
        "section": "4.1 主轴过流与刀具磨损排查",
        "score": 0.87,
        "excerpt": (
            "主轴电流连续超过 38A 通常由刀具崩刃、切削进给过大或伺服驱动散热不良引起，需核对切削参数并更换磨损刀具。"
        ),
    },
    {
        "device_types": ("hydraulic_pump",),
        "keywords": ("液压", "泵", "pump", "振动", "温度", "气蚀", "油压", "过滤"),
        "doc_name": "hydraulic_pump_ops_sop.md",
        "section": "2.4 液压泵高频振动与气蚀处置流程",
        "score": 0.92,
        "excerpt": (
            "高压冷却液压泵振动超过 7.5 mm/s 或油温高于 70°C 时，重点排查吸油滤芯堵塞、管路进气引起的气蚀现象，"
            "并检查联轴器对中偏差，必要时下发维修工单更换滤芯与密封件。"
        ),
    },
    {
        "device_types": ("induction_motor",),
        "keywords": ("电机", "motor", "过流", "温度", "绕组", "变频", "振动"),
        "doc_name": "induction_motor_maintenance_sop.md",
        "section": "3.1 变频电机过载过温与绝缘核查",
        "score": 0.90,
        "excerpt": (
            "主传动变频电机温度超 85°C 或电流超 45A 时，应检查散热风扇风道、三相电流平衡度与轴承润滑状态，"
            "防止定子绕组绝缘老化引发故障停机。"
        ),
    },
    {
        "device_types": ("air_compressor",),
        "keywords": ("压缩机", "空压机", "comp", "温度", "油气分离", "排气"),
        "doc_name": "air_compressor_sop.md",
        "section": "2.2 螺杆空压机排气高温处理规范",
        "score": 0.89,
        "excerpt": (
            "螺杆空气压缩机温度超过 90°C 时，需依次检查冷却器积灰、温控阀开启度及油气分离器压差，"
            "严禁在未确认安全隔离前直接执行强制停机。"
        ),
    },
    {
        "device_types": ("welding_robot",),
        "keywords": ("机械臂", "焊接", "robot", "伺服", "减速机", "轨迹"),
        "doc_name": "welding_robot_safety_sop.md",
        "section": "5.1 关节伺服温升与示教安全规程",
        "score": 0.88,
        "excerpt": (
            "六轴焊接机械臂出现关节振动或电流异常时，应检查谐波减速机油脂、电缆束磨损与焊枪防碰撞传感器，"
            "任何停机或工单派发需经班组长人工复核确认。"
        ),
    },
    {
        "device_types": ("conveyor_drive",),
        "keywords": ("输送带", "conveyor", "跑偏", "张紧", "滚筒", "电流"),
        "doc_name": "conveyor_drive_maintenance_sop.md",
        "section": "3.3 输送带驱动过载与滚筒排查",
        "score": 0.86,
        "excerpt": (
            "精加工输送带驱动电流超过 24A 或振动超 6.5 mm/s 时，优先排查托辊卡滞、皮带跑偏及减速箱油位。"
        ),
    },
)


class McpManagerProtocol(Protocol):
    """Minimal protocol required by FastAPI routes for MCP hot-plug state management."""

    def is_enabled(self, server_name: McpServerName) -> bool: ...

    def set_enabled(self, server_name: McpServerName, enabled: bool) -> bool: ...

    def get_enabled_map(self) -> dict[str, bool]: ...

    def list_servers(self) -> list[McpServerStatusItem]: ...

    def get_tools(self, server_name: McpServerName) -> list[str]: ...


class LocalMcpManager:
    """Thread-safe in-process MCP server hot-plug registry backed by ``MCP_TOOL_CATALOG``."""

    def __init__(self, settings: Settings | None = None) -> None:
        cfg = settings or get_settings()
        self._lock = threading.RLock()
        self._enabled: dict[McpServerName, bool] = {
            McpServerName.TELEMETRY: cfg.mcp_telemetry_enabled,
            McpServerName.KNOWLEDGE: cfg.mcp_knowledge_enabled,
            McpServerName.WORKORDER: cfg.mcp_workorder_enabled,
        }

    def is_enabled(self, server_name: McpServerName) -> bool:
        with self._lock:
            return self._enabled[server_name]

    def set_enabled(self, server_name: McpServerName, enabled: bool) -> bool:
        with self._lock:
            self._enabled[server_name] = bool(enabled)
            return self._enabled[server_name]

    def get_enabled_map(self) -> dict[str, bool]:
        with self._lock:
            return {srv.value: enabled for srv, enabled in self._enabled.items()}

    def get_tools(self, server_name: McpServerName) -> list[str]:
        return [spec.tool_name for spec in MCP_TOOL_CATALOG if spec.server == server_name]

    def list_servers(self) -> list[McpServerStatusItem]:
        with self._lock:
            enabled_snapshot = dict(self._enabled)
        items: list[McpServerStatusItem] = []
        for server_name in (
            McpServerName.TELEMETRY,
            McpServerName.KNOWLEDGE,
            McpServerName.WORKORDER,
        ):
            specs = [spec for spec in MCP_TOOL_CATALOG if spec.server == server_name]
            has_write = any(
                spec.access_mode == McpAccessMode.WRITE_REQUIRES_APPROVAL for spec in specs
            )
            items.append(
                McpServerStatusItem(
                    server_name=server_name,
                    enabled=enabled_snapshot[server_name],
                    access_level="read_write_guarded" if has_write else "read_only",
                    tools=[spec.tool_name for spec in specs],
                    description=_SERVER_DESCRIPTIONS[server_name],
                )
            )
        return items


class ExternalMcpManagerAdapter:
    """Adapter wrapping Stage 2A ``McpToolGateway`` into ``McpManagerProtocol``."""

    def __init__(self, target: Any, fallback_settings: Settings) -> None:
        self._target = target
        self._fallback = LocalMcpManager(settings=fallback_settings)

    @property
    def raw_gateway(self) -> Any:
        """Expose the underlying Stage 2A gateway for Stage 2B orchestrator wiring."""
        return self._target

    def is_enabled(self, server_name: McpServerName) -> bool:
        for attr in ("is_enabled", "is_server_enabled"):
            fn = getattr(self._target, attr, None)
            if callable(fn):
                try:
                    return bool(fn(server_name))
                except (KeyError, TypeError, ValueError):
                    return bool(fn(server_name.value))
        enabled_map = self.get_enabled_map()
        return bool(enabled_map.get(server_name.value, True))

    def set_enabled(self, server_name: McpServerName, enabled: bool) -> bool:
        for attr in ("set_enabled", "toggle_server", "set_server_enabled"):
            fn = getattr(self._target, attr, None)
            if callable(fn):
                try:
                    fn(server_name, enabled)
                except (KeyError, TypeError, ValueError):
                    fn(server_name.value, enabled)
                self._fallback.set_enabled(server_name, enabled)
                return self.is_enabled(server_name)
        return self._fallback.set_enabled(server_name, enabled)

    def get_enabled_map(self) -> dict[str, bool]:
        for attr in ("get_enabled_map", "get_server_flags", "get_server_states", "server_states"):
            attr_val = getattr(self._target, attr, None)
            raw = attr_val() if callable(attr_val) else attr_val
            if isinstance(raw, dict):
                return {
                    (k.value if isinstance(k, Enum) else str(k)): bool(v)
                    for k, v in raw.items()
                }
        return self._fallback.get_enabled_map()

    def get_tools(self, server_name: McpServerName) -> list[str]:
        fn = getattr(self._target, "get_tools", None)
        if callable(fn):
            try:
                return list(fn(server_name))
            except (KeyError, TypeError, ValueError):
                return list(fn(server_name.value))
        for item in self.list_servers():
            if item.server_name == server_name:
                return list(item.tools)
        return self._fallback.get_tools(server_name)

    def list_servers(self) -> list[McpServerStatusItem]:
        fn = getattr(self._target, "list_servers", None)
        if callable(fn):
            raw = fn()
            if hasattr(raw, "servers"):
                raw = raw.servers
            if isinstance(raw, list) and raw:
                if all(isinstance(x, McpServerStatusItem) for x in raw):
                    return list(raw)
                return [McpServerStatusItem.model_validate(x) for x in raw]
        enabled_map = self.get_enabled_map()
        items = self._fallback.list_servers()
        for item in items:
            if item.server_name.value in enabled_map:
                item.enabled = enabled_map[item.server_name.value]
        return items


class Stage3OrchestratorAdapter:
    """Per-request Session wrapper for Stage 2B ``MultiAgentOrchestrator``."""

    def __init__(
        self,
        orch_cls: type[Any],
        *,
        tool_gateway: Any,
        session_factory: sessionmaker[Session],
        settings: Settings,
        llm_config_service: LlmRuntimeConfigService | None = None,
    ) -> None:
        self._orch_cls = orch_cls
        self._tool_gateway = tool_gateway
        self._session_factory = session_factory
        self._settings = settings
        self._llm_config_service = llm_config_service
        try:
            self._accepts_llm_client = "llm_client" in inspect.signature(orch_cls.__init__).parameters
        except (TypeError, ValueError):
            self._accepts_llm_client = False

    @property
    def orchestrator_cls(self) -> type[Any]:
        """Return the wired Stage 2B orchestrator class."""
        return self._orch_cls

    @property
    def tool_gateway(self) -> Any:
        """Return the wired Stage 2A MCP tool gateway."""
        return self._tool_gateway

    def run(self, request: CollaborationRequest) -> Any:
        with self._session_factory() as session:
            kwargs: dict[str, Any] = {
                "session": session,
                "settings": self._settings,
            }
            if self._accepts_llm_client and self._llm_config_service is not None:
                kwargs["llm_client"] = self._llm_config_service.build_client()
            orchestrator = self._orch_cls(
                self._tool_gateway,
                **kwargs,
            )
            if hasattr(orchestrator, "run") and callable(orchestrator.run):
                return orchestrator.run(request)
            if hasattr(orchestrator, "collaborate") and callable(orchestrator.collaborate):
                return orchestrator.collaborate(request)
            return orchestrator(request)


class LocalFallbackOrchestrator:
    """Deterministic zero-key multi-agent orchestrator operating on real SQLite tables.

    Strictly enforces ``MAX_AGENT_STEPS <= 6``, ``CollaborationState.record_step``,
    MCP hot-plug checks, mandatory ``PendingApprovalResult`` write isolation, and
    append-only ``audit_logs`` recording.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        mcp_manager: McpManagerProtocol,
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._mcp_manager = mcp_manager
        self._settings = settings

    def collaborate(self, request: CollaborationRequest) -> CollaborationResponse:
        start_time = time.perf_counter()
        run_id = f"run-{utc_now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}"
        effective_max_steps = min(request.max_steps, self._settings.agent_max_steps, MAX_AGENT_STEPS)
        offline_fallback = (
            request.mode == RunMode.OFFLINE_RULE or not self._settings.has_llm_api_key
        )

        with self._session_factory() as session:
            target_device = self._resolve_target_device(session, request)
            query_lower = request.query.lower()

            wants_shutdown = any(
                kw in query_lower for kw in ("停机", "关机", "shutdown", "急停", "停止运行")
            )
            wants_workorder = any(
                kw in query_lower
                for kw in ("工单", "维修", "检修", "排查", "处理", "维护", "workorder", "draft", "起草")
            )
            pure_workorder_query = (
                any(kw in query_lower for kw in ("工单列表", "查询工单", "有哪些工单", "workorder"))
                and not any(kw in query_lower for kw in ("诊断", "异常", "温度", "振动", "告警", "根因"))
            )

            state = CollaborationState(
                run_id=run_id,
                query=request.query,
                mode=request.mode,
                current_agent=AgentRole.COORDINATOR,
                max_steps=effective_max_steps,
                offline_fallback=offline_fallback,
            )

            audit_entries: list[AuditLog] = []
            created_workorders: list[Workorder] = []
            created_approvals: list[ApprovalRequest] = []

            anomaly_summary = ""
            is_anomaly_detected = False
            latest_telemetry: TelemetryRecord | None = None
            open_alerts: list[Alert] = []
            citations: list[SopDocChunk] = []
            pending_approvals: list[PendingApprovalResult] = []
            blocked_servers: list[str] = []

            if request.mode == RunMode.SINGLE_AGENT:
                # Single-agent ablation: coordinator directly executes tools in 1 step
                step_t0 = time.perf_counter()
                step_tools: list[ToolInvocationRecord] = []

                diag_result = self._run_telemetry_and_sop(
                    session=session,
                    device=target_device,
                    query=request.query,
                    caller=AgentRole.COORDINATOR,
                    audit_entries=audit_entries,
                    blocked_servers=blocked_servers,
                )
                step_tools.extend(diag_result["tool_calls"])
                anomaly_summary = diag_result["anomaly_summary"]
                is_anomaly_detected = diag_result["is_anomaly"]
                latest_telemetry = diag_result["latest_telemetry"]
                open_alerts = diag_result["open_alerts"]
                citations.extend(diag_result["citations"])

                if wants_workorder or wants_shutdown or is_anomaly_detected:
                    ops_result = self._run_operations_tools(
                        session=session,
                        run_id=run_id,
                        device=target_device,
                        query=request.query,
                        caller=AgentRole.COORDINATOR,
                        wants_shutdown=wants_shutdown,
                        wants_workorder=wants_workorder or is_anomaly_detected,
                        anomaly_summary=anomaly_summary,
                        open_alerts=open_alerts,
                        citations=citations,
                        audit_entries=audit_entries,
                        created_workorders=created_workorders,
                        created_approvals=created_approvals,
                        blocked_servers=blocked_servers,
                    )
                    step_tools.extend(ops_result["tool_calls"])
                    pending_approvals.extend(ops_result["pending_approvals"])

                step_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
                state.record_step(
                    AgentStepTrace(
                        step_index=1,
                        agent=AgentRole.COORDINATOR,
                        action="single_agent_direct_execution",
                        thought_summary=(
                            f"单智能体模式直接对设备 {target_device.device_id} 执行遥测诊断、SOP 检索与受控运维动作。"
                        ),
                        tool_calls=step_tools,
                        next_agent=None,
                        latency_ms=step_ms,
                    )
                )
            else:
                # Multi-agent or offline_rule deterministic state machine
                # Step 1: Coordinator intent routing
                step1_t0 = time.perf_counter()
                if effective_max_steps == 1:
                    next_after_coord: AgentRole | None = None
                    coord_action = "direct_summary_under_step_cap"
                    coord_thought = (
                        f"受 max_steps=1 限制，调度智能体直接针对设备 {target_device.device_id} 生成快速汇总。"
                    )
                elif pure_workorder_query:
                    next_after_coord = AgentRole.OPERATIONS
                    coord_action = "route_to_operations"
                    coord_thought = (
                        f"识别为工单与运维执行诉求（目标设备 {target_device.device_id}），路由至运维执行智能体。"
                    )
                else:
                    next_after_coord = AgentRole.DIAGNOSTICS
                    coord_action = "route_to_diagnostics"
                    coord_thought = (
                        f"识别到设备 {target_device.device_id}（{target_device.name}）运维诊断请求，"
                        "拆解任务并优先调度诊断智能体核查遥测、告警与 SOP 知识库。"
                    )

                state.record_step(
                    AgentStepTrace(
                        step_index=1,
                        agent=AgentRole.COORDINATOR,
                        action=coord_action,
                        thought_summary=coord_thought,
                        tool_calls=[],
                        next_agent=next_after_coord,
                        latency_ms=round((time.perf_counter() - step1_t0) * 1000.0, 2),
                    )
                )

                # Step 2: Diagnostics (if routed)
                if not state.finished and state.current_agent == AgentRole.DIAGNOSTICS:
                    step2_t0 = time.perf_counter()
                    diag_result = self._run_telemetry_and_sop(
                        session=session,
                        device=target_device,
                        query=request.query,
                        caller=AgentRole.DIAGNOSTICS,
                        audit_entries=audit_entries,
                        blocked_servers=blocked_servers,
                    )
                    anomaly_summary = diag_result["anomaly_summary"]
                    is_anomaly_detected = diag_result["is_anomaly"]
                    latest_telemetry = diag_result["latest_telemetry"]
                    open_alerts = diag_result["open_alerts"]
                    citations.extend(diag_result["citations"])

                    need_ops = wants_workorder or wants_shutdown or is_anomaly_detected
                    remaining_after_step2 = effective_max_steps - (state.step_count + 1)
                    if remaining_after_step2 <= 0:
                        next_after_diag: AgentRole | None = None
                    elif need_ops:
                        next_after_diag = AgentRole.OPERATIONS
                    else:
                        next_after_diag = AgentRole.COORDINATOR

                    diag_thought = (
                        f"完成 {target_device.device_id} 遥测与告警核查（{anomaly_summary}），"
                        f"命中 {len(citations)} 条 SOP 出处；"
                        + (
                            "需提交受控运维工单/停机建议，交由运维执行智能体处理。"
                            if next_after_diag == AgentRole.OPERATIONS
                            else "无高风险写操作需求，返回调度智能体收口汇总。"
                        )
                    )
                    state.record_step(
                        AgentStepTrace(
                            step_index=state.step_count + 1,
                            agent=AgentRole.DIAGNOSTICS,
                            action="analyze_telemetry_and_retrieve_sop",
                            thought_summary=diag_thought[:1000],
                            tool_calls=diag_result["tool_calls"],
                            next_agent=next_after_diag,
                            latency_ms=round((time.perf_counter() - step2_t0) * 1000.0, 2),
                        )
                    )

                # Step 3: Operations (if routed)
                if not state.finished and state.current_agent == AgentRole.OPERATIONS:
                    step3_t0 = time.perf_counter()
                    ops_result = self._run_operations_tools(
                        session=session,
                        run_id=run_id,
                        device=target_device,
                        query=request.query,
                        caller=AgentRole.OPERATIONS,
                        wants_shutdown=wants_shutdown,
                        wants_workorder=(wants_workorder or is_anomaly_detected)
                        and not pure_workorder_query,
                        anomaly_summary=anomaly_summary,
                        open_alerts=open_alerts,
                        citations=citations,
                        audit_entries=audit_entries,
                        created_workorders=created_workorders,
                        created_approvals=created_approvals,
                        blocked_servers=blocked_servers,
                    )
                    pending_approvals.extend(ops_result["pending_approvals"])

                    remaining_after_step3 = effective_max_steps - (state.step_count + 1)
                    next_after_ops: AgentRole | None = (
                        AgentRole.COORDINATOR if remaining_after_step3 >= 1 else None
                    )
                    if pending_approvals:
                        appr_desc = "、".join(
                            f"{p.approval_id}({p.action_type.value} -> {p.target_id})"
                            for p in pending_approvals
                        )
                        ops_thought = (
                            f"已通过 workorder-mcp 提交受控写审批请求：{appr_desc}，严格等待人工审批确认。"
                        )
                    elif McpServerName.WORKORDER.value in blocked_servers:
                        ops_thought = (
                            "workorder-mcp 当前处于热插拔禁用状态，写操作与工单查询已被安全拦截。"
                        )
                    else:
                        ops_thought = (
                            f"已查询 {target_device.device_id} 关联工单台账，共 {ops_result['existing_wo_count']} 条记录，无需新建写操作。"
                        )

                    state.record_step(
                        AgentStepTrace(
                            step_index=state.step_count + 1,
                            agent=AgentRole.OPERATIONS,
                            action="execute_guarded_workorder_operations",
                            thought_summary=ops_thought[:1000],
                            tool_calls=ops_result["tool_calls"],
                            next_agent=next_after_ops,
                            latency_ms=round((time.perf_counter() - step3_t0) * 1000.0, 2),
                        )
                    )

                # Step 4: Coordinator final synthesis (if still active)
                if not state.finished and state.current_agent == AgentRole.COORDINATOR:
                    step4_t0 = time.perf_counter()
                    state.record_step(
                        AgentStepTrace(
                            step_index=state.step_count + 1,
                            agent=AgentRole.COORDINATOR,
                            action="synthesize_final_report",
                            thought_summary=(
                                f"汇总诊断证据（{len(citations)} 条 SOP 引用）与运维审批单（{len(pending_approvals)} 项待批），"
                                "输出最终工业设备运维协同结论。"
                            ),
                            tool_calls=[],
                            next_agent=None,
                            latency_ms=round((time.perf_counter() - step4_t0) * 1000.0, 2),
                        )
                    )

            final_answer = self._build_final_answer(
                device=target_device,
                latest_telemetry=latest_telemetry,
                anomaly_summary=anomaly_summary,
                open_alerts=open_alerts,
                citations=citations,
                pending_approvals=pending_approvals,
                blocked_servers=blocked_servers,
                offline_fallback=offline_fallback,
            )

            total_latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            created_at = utc_now()
            route_list = list(state.steps)

            # Persist AgentRun first so FK approval_requests.run_id succeeds
            run_row = AgentRun(
                run_id=run_id,
                query=request.query,
                mode=request.mode.value,
                step_count=state.step_count,
                max_steps=effective_max_steps,
                offline_fallback=offline_fallback,
                route_json=TypeAdapter(list[AgentStepTrace])
                .dump_json(route_list)
                .decode("utf-8"),
                citations_json=TypeAdapter(list[SopDocChunk])
                .dump_json(citations)
                .decode("utf-8"),
                pending_approvals_json=TypeAdapter(list[PendingApprovalResult])
                .dump_json(pending_approvals)
                .decode("utf-8"),
                final_answer=final_answer,
                total_latency_ms=total_latency_ms,
                created_at=created_at,
            )
            session.add(run_row)
            session.flush()

            for wo in created_workorders:
                session.add(wo)
            session.flush()

            for appr in created_approvals:
                session.add(appr)
            for audit in audit_entries:
                session.add(audit)

            session.commit()

            return CollaborationResponse(
                run_id=run_id,
                query=request.query,
                mode=request.mode,
                step_count=state.step_count,
                max_steps=effective_max_steps,
                offline_fallback=offline_fallback,
                final_answer=final_answer,
                route=route_list,
                citations=citations,
                pending_approvals=pending_approvals,
                total_latency_ms=total_latency_ms,
                created_at=created_at,
            )

    def _resolve_target_device(self, session: Session, request: CollaborationRequest) -> Device:
        if request.device_id:
            dev = session.scalar(select(Device).where(Device.device_id == request.device_id))
            if dev is None:
                raise ApiServiceError(
                    404,
                    "RESOURCE_NOT_FOUND",
                    f"Device '{request.device_id}' not found.",
                    detail={"device_id": request.device_id},
                )
            return dev

        devices_stmt = select(Device).order_by(Device.device_id)
        if request.line_id:
            devices_stmt = devices_stmt.where(Device.line_id == request.line_id)
        devices = list(session.scalars(devices_stmt).all())
        if not devices:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                "No registered devices found for the requested scope.",
                detail={"line_id": request.line_id},
            )

        query_lower = request.query.lower()
        for dev in devices:
            if dev.device_id.lower() in query_lower or dev.name.lower() in query_lower:
                return dev

        # Prefer a device currently in fault/warning status
        for preferred_status in (DeviceStatus.FAULT.value, DeviceStatus.WARNING.value):
            for dev in devices:
                if dev.status == preferred_status:
                    return dev
        return devices[0]

    def _run_telemetry_and_sop(
        self,
        *,
        session: Session,
        device: Device,
        query: str,
        caller: AgentRole,
        audit_entries: list[AuditLog],
        blocked_servers: list[str],
    ) -> dict[str, Any]:
        tool_calls: list[ToolInvocationRecord] = []
        latest_telemetry: TelemetryRecord | None = None
        open_alerts: list[Alert] = []
        is_anomaly = False
        anomaly_summary = "未获取到实时遥测数据"
        citations: list[SopDocChunk] = []

        # 1. telemetry-mcp: detect_device_anomaly & list_active_alerts
        t0 = time.perf_counter()
        trace_id_anom = f"trace-{uuid4().hex[:12]}"
        if self._mcp_manager.is_enabled(McpServerName.TELEMETRY):
            latest_telemetry = session.scalar(
                select(TelemetryRecord)
                .where(TelemetryRecord.device_id == device.device_id)
                .order_by(TelemetryRecord.ts.desc(), TelemetryRecord.id.desc())
                .limit(1)
            )
            exceeded: list[str] = []
            if latest_telemetry is not None:
                if latest_telemetry.temperature > device.temp_threshold:
                    exceeded.append(
                        f"温度 {latest_telemetry.temperature:.1f}°C > 阈值 {device.temp_threshold:.1f}°C"
                    )
                if latest_telemetry.vibration > device.vibration_threshold:
                    exceeded.append(
                        f"振动 {latest_telemetry.vibration:.2f} mm/s > 阈值 {device.vibration_threshold:.2f} mm/s"
                    )
                if latest_telemetry.current > device.current_threshold:
                    exceeded.append(
                        f"电流 {latest_telemetry.current:.1f}A > 阈值 {device.current_threshold:.1f}A"
                    )
                is_anomaly = bool(exceeded) or bool(latest_telemetry.is_anomaly)
                if exceeded:
                    anomaly_summary = (
                        f"检测到异常越限（{'；'.join(exceeded)}），健康度 {latest_telemetry.health_score:.1f}"
                    )
                else:
                    anomaly_summary = (
                        f"当前指标位于阈值范围内（温度 {latest_telemetry.temperature:.1f}°C、"
                        f"振动 {latest_telemetry.vibration:.2f} mm/s、健康度 {latest_telemetry.health_score:.1f}）"
                    )
            else:
                anomaly_summary = f"设备 {device.device_id} 暂无遥测采样记录"

            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            args = {"device_id": device.device_id, "window_size": 10}
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id_anom,
                    server_name=McpServerName.TELEMETRY,
                    tool_name="detect_device_anomaly",
                    caller_agent=caller,
                    arguments=args,
                    ok=True,
                    latency_ms=lat_ms,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id_anom,
                    server_name=McpServerName.TELEMETRY.value,
                    caller_agent=caller.value,
                    tool_name="detect_device_anomaly",
                    arguments_json=json.dumps(args, ensure_ascii=False),
                    ok=True,
                    latency_ms=lat_ms,
                )
            )

            # list_active_alerts
            t1 = time.perf_counter()
            trace_id_alert = f"trace-{uuid4().hex[:12]}"
            open_alerts = list(
                session.scalars(
                    select(Alert)
                    .where(
                        Alert.device_id == device.device_id,
                        Alert.status.in_([AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value]),
                    )
                    .order_by(Alert.created_at.desc())
                    .limit(10)
                ).all()
            )
            if open_alerts:
                is_anomaly = True
            lat_alert_ms = round((time.perf_counter() - t1) * 1000.0, 2)
            alert_args = {"device_id": device.device_id, "limit": 10}
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id_alert,
                    server_name=McpServerName.TELEMETRY,
                    tool_name="list_active_alerts",
                    caller_agent=caller,
                    arguments=alert_args,
                    ok=True,
                    latency_ms=lat_alert_ms,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id_alert,
                    server_name=McpServerName.TELEMETRY.value,
                    caller_agent=caller.value,
                    tool_name="list_active_alerts",
                    arguments_json=json.dumps(alert_args, ensure_ascii=False),
                    ok=True,
                    latency_ms=lat_alert_ms,
                )
            )
        else:
            blocked_servers.append(McpServerName.TELEMETRY.value)
            err_msg = "MCP server 'telemetry-mcp' is disabled (503 Service Unavailable)."
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            args = {"device_id": device.device_id, "window_size": 10}
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id_anom,
                    server_name=McpServerName.TELEMETRY,
                    tool_name="detect_device_anomaly",
                    caller_agent=caller,
                    arguments=args,
                    ok=False,
                    error_message=err_msg,
                    latency_ms=lat_ms,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id_anom,
                    server_name=McpServerName.TELEMETRY.value,
                    caller_agent=caller.value,
                    tool_name="detect_device_anomaly",
                    arguments_json=json.dumps(args, ensure_ascii=False),
                    ok=False,
                    error_message=err_msg,
                    latency_ms=lat_ms,
                )
            )
            anomaly_summary = "telemetry-mcp 已停用，未能拉取实时遥测数据"

        # 2. knowledge-mcp: search_sop_docs
        t2 = time.perf_counter()
        trace_id_sop = f"trace-{uuid4().hex[:12]}"
        sop_args = {"query": query[:120], "top_k": 2, "device_type": device.device_type}
        if self._mcp_manager.is_enabled(McpServerName.KNOWLEDGE):
            citations = self._match_sop_docs(query=query, device_type=device.device_type, top_k=2)
            lat_sop_ms = round((time.perf_counter() - t2) * 1000.0, 2)
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id_sop,
                    server_name=McpServerName.KNOWLEDGE,
                    tool_name="search_sop_docs",
                    caller_agent=caller,
                    arguments=sop_args,
                    ok=True,
                    latency_ms=lat_sop_ms,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id_sop,
                    server_name=McpServerName.KNOWLEDGE.value,
                    caller_agent=caller.value,
                    tool_name="search_sop_docs",
                    arguments_json=json.dumps(sop_args, ensure_ascii=False),
                    ok=True,
                    latency_ms=lat_sop_ms,
                )
            )
        else:
            blocked_servers.append(McpServerName.KNOWLEDGE.value)
            err_msg = "MCP server 'knowledge-mcp' is disabled (503 Service Unavailable)."
            lat_sop_ms = round((time.perf_counter() - t2) * 1000.0, 2)
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id_sop,
                    server_name=McpServerName.KNOWLEDGE,
                    tool_name="search_sop_docs",
                    caller_agent=caller,
                    arguments=sop_args,
                    ok=False,
                    error_message=err_msg,
                    latency_ms=lat_sop_ms,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id_sop,
                    server_name=McpServerName.KNOWLEDGE.value,
                    caller_agent=caller.value,
                    tool_name="search_sop_docs",
                    arguments_json=json.dumps(sop_args, ensure_ascii=False),
                    ok=False,
                    error_message=err_msg,
                    latency_ms=lat_sop_ms,
                )
            )

        return {
            "tool_calls": tool_calls,
            "latest_telemetry": latest_telemetry,
            "open_alerts": open_alerts,
            "is_anomaly": is_anomaly,
            "anomaly_summary": anomaly_summary,
            "citations": citations,
        }

    def _run_operations_tools(
        self,
        *,
        session: Session,
        run_id: str,
        device: Device,
        query: str,
        caller: AgentRole,
        wants_shutdown: bool,
        wants_workorder: bool,
        anomaly_summary: str,
        open_alerts: list[Alert],
        citations: list[SopDocChunk],
        audit_entries: list[AuditLog],
        created_workorders: list[Workorder],
        created_approvals: list[ApprovalRequest],
        blocked_servers: list[str],
    ) -> dict[str, Any]:
        tool_calls: list[ToolInvocationRecord] = []
        pending_approvals: list[PendingApprovalResult] = []
        existing_wo_count = 0

        if not self._mcp_manager.is_enabled(McpServerName.WORKORDER):
            blocked_servers.append(McpServerName.WORKORDER.value)
            trace_id = f"trace-{uuid4().hex[:12]}"
            err_msg = "MCP server 'workorder-mcp' is disabled (503 Service Unavailable)."
            tool_name = "request_shutdown_advice" if wants_shutdown else "draft_workorder"
            args = {"device_id": device.device_id}
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_id,
                    server_name=McpServerName.WORKORDER,
                    tool_name=tool_name,
                    caller_agent=caller,
                    arguments=args,
                    ok=False,
                    error_message=err_msg,
                    latency_ms=0.5,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_id,
                    server_name=McpServerName.WORKORDER.value,
                    caller_agent=caller.value,
                    tool_name=tool_name,
                    arguments_json=json.dumps(args, ensure_ascii=False),
                    ok=False,
                    error_message=err_msg,
                    latency_ms=0.5,
                )
            )
            return {
                "tool_calls": tool_calls,
                "pending_approvals": pending_approvals,
                "existing_wo_count": 0,
            }

        # Read existing workorders
        t0 = time.perf_counter()
        trace_list = f"trace-{uuid4().hex[:12]}"
        existing_wos = list(
            session.scalars(
                select(Workorder)
                .where(Workorder.device_id == device.device_id)
                .order_by(Workorder.created_at.desc())
                .limit(10)
            ).all()
        )
        existing_wo_count = len(existing_wos)
        lat_list = round((time.perf_counter() - t0) * 1000.0, 2)
        list_args = {"device_id": device.device_id, "limit": 10}
        tool_calls.append(
            ToolInvocationRecord(
                trace_id=trace_list,
                server_name=McpServerName.WORKORDER,
                tool_name="list_workorders",
                caller_agent=caller,
                arguments=list_args,
                ok=True,
                latency_ms=lat_list,
            )
        )
        audit_entries.append(
            AuditLog(
                trace_id=trace_list,
                server_name=McpServerName.WORKORDER.value,
                caller_agent=caller.value,
                tool_name="list_workorders",
                arguments_json=json.dumps(list_args, ensure_ascii=False),
                ok=True,
                latency_ms=lat_list,
            )
        )

        # Controlled write 1: draft_workorder (mandatory pending_approval)
        if wants_workorder:
            t1 = time.perf_counter()
            trace_wo = f"trace-{uuid4().hex[:12]}"
            wo_id = f"wo-{utc_now().strftime('%Y%m%d')}-{uuid4().hex[:6]}"
            appr_id = f"appr-{utc_now().strftime('%Y%m%d')}-{uuid4().hex[:6]}"
            priority = (
                WorkorderPriority.HIGH
                if any(a.severity == AlertSeverity.CRITICAL.value for a in open_alerts)
                or "紧急" in query
                else WorkorderPriority.MEDIUM
            )
            sop_hint = (
                f"参考 SOP：《{citations[0].doc_name} — {citations[0].section}》。"
                if citations
                else ""
            )
            title = f"{device.name} 异常排查与预防性维护工单"
            description = (
                f"触发查询：{query}\n诊断结论：{anomaly_summary}。\n{sop_hint}"
                "请现场运维工程师复核后执行检查并记录处理结果。"
            )
            alert_id = open_alerts[0].alert_id if open_alerts else None
            payload = {
                "workorder_id": wo_id,
                "device_id": device.device_id,
                "alert_id": alert_id,
                "title": title,
                "description": description,
                "priority": priority.value,
                "caller_agent": caller.value,
            }
            summary = f"为 {device.device_id} 起草维修工单 {wo_id}（{priority.value} 优先级，待人工审批）"
            now = utc_now()

            created_workorders.append(
                Workorder(
                    workorder_id=wo_id,
                    device_id=device.device_id,
                    alert_id=alert_id,
                    title=title,
                    description=description,
                    priority=priority.value,
                    status=WorkorderStatus.PENDING_APPROVAL.value,
                    created_by_agent=caller.value,
                    created_at=now,
                    updated_at=now,
                )
            )
            created_approvals.append(
                ApprovalRequest(
                    approval_id=appr_id,
                    run_id=run_id,
                    action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                    target_id=wo_id,
                    caller_agent=caller.value,
                    tool_name="draft_workorder",
                    payload_json=json.dumps(payload, ensure_ascii=False),
                    summary=summary,
                    status=ApprovalStatus.PENDING.value,
                    created_at=now,
                )
            )
            pending_approvals.append(
                PendingApprovalResult(
                    approval_id=appr_id,
                    action_type=ApprovalActionType.DRAFT_WORKORDER,
                    target_id=wo_id,
                    summary=summary,
                    created_at=now,
                )
            )
            lat_wo = round((time.perf_counter() - t1) * 1000.0, 2)
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_wo,
                    server_name=McpServerName.WORKORDER,
                    tool_name="draft_workorder",
                    caller_agent=caller,
                    arguments=payload,
                    ok=True,
                    latency_ms=lat_wo,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_wo,
                    server_name=McpServerName.WORKORDER.value,
                    caller_agent=caller.value,
                    tool_name="draft_workorder",
                    arguments_json=json.dumps(payload, ensure_ascii=False),
                    ok=True,
                    latency_ms=lat_wo,
                )
            )

        # Controlled write 2: request_shutdown_advice (mandatory pending_approval)
        if wants_shutdown:
            t2 = time.perf_counter()
            trace_sd = f"trace-{uuid4().hex[:12]}"
            appr_id = f"appr-{utc_now().strftime('%Y%m%d')}-{uuid4().hex[:6]}"
            reason = f"设备 {device.device_id} 存在停机排查需求：{anomaly_summary}"
            payload = {
                "device_id": device.device_id,
                "reason": reason,
                "severity": AlertSeverity.CRITICAL.value,
                "estimated_downtime_minutes": 45,
                "caller_agent": caller.value,
            }
            summary = f"建议对 {device.device_id} 执行受控停机检修（预计 45 分钟，待人工审批）"
            now = utc_now()

            created_approvals.append(
                ApprovalRequest(
                    approval_id=appr_id,
                    run_id=run_id,
                    action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE.value,
                    target_id=device.device_id,
                    caller_agent=caller.value,
                    tool_name="request_shutdown_advice",
                    payload_json=json.dumps(payload, ensure_ascii=False),
                    summary=summary,
                    status=ApprovalStatus.PENDING.value,
                    created_at=now,
                )
            )
            pending_approvals.append(
                PendingApprovalResult(
                    approval_id=appr_id,
                    action_type=ApprovalActionType.REQUEST_SHUTDOWN_ADVICE,
                    target_id=device.device_id,
                    summary=summary,
                    created_at=now,
                )
            )
            lat_sd = round((time.perf_counter() - t2) * 1000.0, 2)
            tool_calls.append(
                ToolInvocationRecord(
                    trace_id=trace_sd,
                    server_name=McpServerName.WORKORDER,
                    tool_name="request_shutdown_advice",
                    caller_agent=caller,
                    arguments=payload,
                    ok=True,
                    latency_ms=lat_sd,
                )
            )
            audit_entries.append(
                AuditLog(
                    trace_id=trace_sd,
                    server_name=McpServerName.WORKORDER.value,
                    caller_agent=caller.value,
                    tool_name="request_shutdown_advice",
                    arguments_json=json.dumps(payload, ensure_ascii=False),
                    ok=True,
                    latency_ms=lat_sd,
                )
            )

        return {
            "tool_calls": tool_calls,
            "pending_approvals": pending_approvals,
            "existing_wo_count": existing_wo_count,
        }

    def _match_sop_docs(
        self, *, query: str, device_type: str, top_k: int = 2
    ) -> list[SopDocChunk]:
        query_lower = query.lower()
        scored: list[tuple[float, dict[str, Any]]] = []
        for entry in _BUILTIN_SOP_CATALOG:
            score = 0.35
            if device_type in entry["device_types"]:
                score += 0.35
            hits = sum(1 for kw in entry["keywords"] if kw in query_lower)
            score += min(0.28, hits * 0.08)
            scored.append((min(0.98, round(score, 2)), entry))

        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[SopDocChunk] = []
        for score, entry in scored[:top_k]:
            results.append(
                SopDocChunk(
                    doc_name=entry["doc_name"],
                    section=entry["section"],
                    score=score,
                    excerpt=entry["excerpt"],
                )
            )
        return results

    def _build_final_answer(
        self,
        *,
        device: Device,
        latest_telemetry: TelemetryRecord | None,
        anomaly_summary: str,
        open_alerts: list[Alert],
        citations: list[SopDocChunk],
        pending_approvals: list[PendingApprovalResult],
        blocked_servers: list[str],
        offline_fallback: bool,
    ) -> str:
        parts: list[str] = [
            f"【设备对象】{device.name}（{device.device_id}，产线 {device.line_id}，当前状态：{device.status}）。",
            f"【诊断结论】{anomaly_summary}。",
        ]
        if latest_telemetry is not None:
            parts.append(
                f"【最新遥测】温度 {latest_telemetry.temperature:.1f}°C（阈值 {device.temp_threshold:.1f}°C），"
                f"振动 {latest_telemetry.vibration:.2f} mm/s（阈值 {device.vibration_threshold:.2f} mm/s），"
                f"电流 {latest_telemetry.current:.1f}A，转速 {latest_telemetry.rpm:.0f} RPM，健康度 {latest_telemetry.health_score:.1f}。"
            )
        if open_alerts:
            alert_lines = "；".join(
                f"[{a.severity.upper()}] {a.category}: {a.message}" for a in open_alerts[:3]
            )
            parts.append(f"【活跃告警】共 {len(open_alerts)} 条未关闭告警：{alert_lines}。")
        if citations:
            cite_lines = "；".join(f"《{c.doc_name} — {c.section}》" for c in citations)
            parts.append(f"【SOP 依据】已检索并引用 {cite_lines}。")
        if pending_approvals:
            appr_lines = "；".join(
                f"{p.approval_id}（{p.action_type.value}，目标 {p.target_id}）"
                for p in pending_approvals
            )
            parts.append(
                f"【人工审批闭环】所有写操作已严格拦截进入待审批队列：{appr_lines}，请前往人工审批工作台复核。"
            )
        if blocked_servers:
            unique_blocked = ", ".join(dict.fromkeys(blocked_servers))
            parts.append(
                f"【MCP 降级提示】以下 MCP Server 当前处于热插拔停用状态并已记录拦截审计：{unique_blocked}。"
            )
        if offline_fallback:
            parts.append("【运行模式】当前以零密钥确定性离线规则兜底模式执行。")
        return "\n".join(parts)


class ApiRuntime:
    """Container holding database engine/sessions, MCP hot-plug state, and orchestrator."""

    def __init__(
        self,
        *,
        engine: Engine,
        session_factory: sessionmaker[Session],
        settings: Settings,
        mcp_manager: McpManagerProtocol,
        orchestrator: Any,
        llm_config_service: LlmRuntimeConfigService | None = None,
        mqtt_connected: bool = False,
        live_stream: Any | None = None,
        ingest_stats: IngestStats | None = None,
        embedded_broker: Any | None = None,
        mqtt_subscriber: Any | None = None,
        offline_watchdog_task: Any | None = None,
        external_mqtt_manager: ExternalMqttManager | None = None,
        http_pull_poller: HttpPullPoller | None = None,
    ) -> None:
        self.engine = engine
        self.session_factory = session_factory
        self.settings = settings
        self.mcp_manager = mcp_manager
        self.orchestrator = orchestrator
        self.llm_config_service = llm_config_service or LlmRuntimeConfigService(
            session_factory=session_factory,
            settings=settings,
        )
        self.mqtt_connected = mqtt_connected
        self.live_stream = live_stream
        self.ingest_stats = ingest_stats or IngestStats(
            broker_mode="disabled",
            mqtt_host=settings.mqtt_host,
            mqtt_port=settings.mqtt_port,
        )
        self.embedded_broker = embedded_broker
        self.mqtt_subscriber = mqtt_subscriber
        self.offline_watchdog_task = offline_watchdog_task
        self.external_mqtt_manager = external_mqtt_manager or ExternalMqttManager(
            session_factory,
            settings=settings,
            ingest_stats=self.ingest_stats,
            max_records_per_device=settings.live_telemetry_max_records_per_device,
        )
        self.http_pull_poller = http_pull_poller or HttpPullPoller(
            session_factory,
            settings=settings,
            ingest_stats=self.ingest_stats,
            max_records_per_device=settings.live_telemetry_max_records_per_device,
        )

    def check_db_ok(self) -> bool:
        try:
            with self.session_factory() as session:
                session.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False

    async def run_collaboration(self, request: CollaborationRequest) -> CollaborationResponse:
        if hasattr(self.orchestrator, "collaborate") and callable(self.orchestrator.collaborate):
            target_fn = self.orchestrator.collaborate
        elif hasattr(self.orchestrator, "run") and callable(self.orchestrator.run):
            target_fn = self.orchestrator.run
        elif callable(self.orchestrator):
            target_fn = self.orchestrator
        else:
            raise ApiServiceError(
                503,
                "ORCHESTRATOR_UNAVAILABLE",
                "Configured orchestrator does not expose a callable collaborate/run method.",
            )

        try:
            if inspect.iscoroutinefunction(target_fn):
                result = await target_fn(request)
            else:
                result = await anyio.to_thread.run_sync(target_fn, request)
                if inspect.isawaitable(result):
                    result = await result
        except ApiServiceError:
            raise
        except Exception as exc:
            exc_name = type(exc).__name__
            if exc_name == "McpServerDisabledError":
                server_name = getattr(exc, "server_name", None)
                server_label = (
                    server_name.value if isinstance(server_name, Enum) else str(server_name)
                )
                detail = (
                    {"server_name": server_label, "enabled": False}
                    if server_name is not None
                    else None
                )
                raise ApiServiceError(
                    503,
                    "MCP_SERVER_DISABLED",
                    str(exc) or "Dependent MCP server is currently disabled.",
                    detail=detail,
                ) from exc
            if exc_name == "LlmUnavailableError":
                raise ApiServiceError(
                    503,
                    "LLM_UNAVAILABLE",
                    str(exc) or "LLM provider is unavailable and offline fallback is disabled.",
                ) from exc
            raise

        if isinstance(result, CollaborationResponse):
            response = result
        else:
            response = CollaborationResponse.model_validate(result)

        await anyio.to_thread.run_sync(self._ensure_run_persisted, response)
        return response

    def _ensure_run_persisted(self, response: CollaborationResponse) -> None:
        """Persist externally produced runs if not already stored in ``agent_runs``."""
        with self.session_factory() as session:
            existing = session.scalar(
                select(AgentRun.run_id).where(AgentRun.run_id == response.run_id)
            )
            if existing is not None:
                return
            session.add(
                AgentRun(
                    run_id=response.run_id,
                    query=response.query,
                    mode=response.mode.value,
                    step_count=response.step_count,
                    max_steps=response.max_steps,
                    offline_fallback=response.offline_fallback,
                    route_json=TypeAdapter(list[AgentStepTrace])
                    .dump_json(response.route)
                    .decode("utf-8"),
                    citations_json=TypeAdapter(list[SopDocChunk])
                    .dump_json(response.citations)
                    .decode("utf-8"),
                    pending_approvals_json=TypeAdapter(list[PendingApprovalResult])
                    .dump_json(response.pending_approvals)
                    .decode("utf-8"),
                    final_answer=response.final_answer,
                    total_latency_ms=response.total_latency_ms,
                    created_at=response.created_at,
                )
            )
            session.commit()


def seed_initial_demo_data(session: Session) -> None:
    """Idempotently populate realistic telemetry, active alerts, and a sample pending approval.

    Only seeds telemetry/alerts/sample workorder when ``telemetry_records`` is empty,
    preserving any existing runtime or test data.
    """
    seed_sample_devices(session)

    existing_tel_count = session.scalar(select(func.count(TelemetryRecord.id))) or 0
    if existing_tel_count > 0:
        return

    now = utc_now()
    telemetry_rows: list[TelemetryRecord] = []

    # Baseline profiles for the 6 frozen sample devices (12 points each, every 5 minutes)
    profiles: dict[str, dict[str, Any]] = {
        "cnc-01": {
            "temp": (68.0, 1.5),
            "vib": (4.4, 0.28),
            "cur": (31.0, 0.9),
            "rpm": (3000.0, 18.0),
            "anomaly_from": 8,
            "new_status": DeviceStatus.WARNING.value,
        },
        "pump-01": {
            "temp": (61.5, 0.95),
            "vib": (5.9, 0.22),
            "cur": (26.5, 0.4),
            "rpm": (1480.0, 6.0),
            "anomaly_from": 10,
            "new_status": DeviceStatus.WARNING.value,
        },
        "motor-01": {
            "temp": (66.0, 0.3),
            "vib": (3.2, 0.05),
            "cur": (33.5, 0.2),
            "rpm": (1495.0, 2.0),
            "anomaly_from": 99,
            "new_status": DeviceStatus.RUNNING.value,
        },
        "comp-01": {
            "temp": (74.0, 0.4),
            "vib": (4.8, 0.08),
            "cur": (42.0, 0.3),
            "rpm": (2960.0, 5.0),
            "anomaly_from": 99,
            "new_status": DeviceStatus.RUNNING.value,
        },
        "robot-01": {
            "temp": (42.0, 0.15),
            "vib": (1.1, 0.03),
            "cur": (11.5, 0.1),
            "rpm": (420.0, 3.0),
            "anomaly_from": 99,
            "new_status": DeviceStatus.IDLE.value,
        },
        "conveyor-01": {
            "temp": (52.0, 0.25),
            "vib": (3.6, 0.07),
            "cur": (18.2, 0.15),
            "rpm": (980.0, 4.0),
            "anomaly_from": 99,
            "new_status": DeviceStatus.RUNNING.value,
        },
    }

    devices = {
        dev.device_id: dev for dev in session.scalars(select(Device).order_by(Device.device_id))
    }

    for dev_id, prof in profiles.items():
        dev = devices.get(dev_id)
        if dev is None:
            continue
        dev.status = prof["new_status"]
        dev.updated_at = now
        for i in range(12):
            ts = now - timedelta(minutes=(11 - i) * 5)
            temp = round(prof["temp"][0] + prof["temp"][1] * i, 2)
            vib = round(prof["vib"][0] + prof["vib"][1] * i, 2)
            cur = round(prof["cur"][0] + prof["cur"][1] * i, 2)
            rpm = round(prof["rpm"][0] + prof["rpm"][1] * i, 1)
            is_anom = (
                i >= prof["anomaly_from"]
                or temp > dev.temp_threshold
                or vib > dev.vibration_threshold
                or cur > dev.current_threshold
            )
            penalty = 0.0
            if temp > dev.temp_threshold:
                penalty += (temp - dev.temp_threshold) * 2.2
            if vib > dev.vibration_threshold:
                penalty += (vib - dev.vibration_threshold) * 6.5
            if cur > dev.current_threshold:
                penalty += (cur - dev.current_threshold) * 1.8
            health = round(max(18.0, min(98.5, 95.0 - i * 0.4 - penalty)), 1)
            telemetry_rows.append(
                TelemetryRecord(
                    device_id=dev_id,
                    ts=ts,
                    temperature=temp,
                    vibration=vib,
                    current=cur,
                    rpm=rpm,
                    health_score=health,
                    is_anomaly=is_anom,
                )
            )

    session.add_all(telemetry_rows)

    existing_alerts = session.scalar(select(func.count(Alert.alert_id))) or 0
    if existing_alerts == 0:
        session.add_all(
            [
                Alert(
                    alert_id="alert-demo-cnc-01",
                    device_id="cnc-01",
                    line_id="line-a",
                    severity=AlertSeverity.CRITICAL.value,
                    category="over_temperature",
                    message="CNC-01 主轴温度升至 84.5°C（阈值 75.0°C）且振动达 7.48 mm/s，疑似轴承润滑不足。",
                    status=AlertStatus.OPEN.value,
                    created_at=now - timedelta(minutes=8),
                ),
                Alert(
                    alert_id="alert-demo-pump-01",
                    device_id="pump-01",
                    line_id="line-a",
                    severity=AlertSeverity.WARNING.value,
                    category="high_vibration",
                    message="高压冷却液压泵 01 振动升至 8.32 mm/s（阈值 7.5 mm/s），建议检查吸油滤芯与气蚀风险。",
                    status=AlertStatus.OPEN.value,
                    created_at=now - timedelta(minutes=4),
                ),
            ]
        )

    existing_wos = session.scalar(select(func.count(Workorder.workorder_id))) or 0
    existing_apprs = session.scalar(select(func.count(ApprovalRequest.approval_id))) or 0
    if existing_wos == 0 and existing_apprs == 0:
        session.flush()
        wo_id = "wo-demo-001"
        appr_id = "appr-demo-001"
        session.add(
            Workorder(
                workorder_id=wo_id,
                device_id="motor-01",
                alert_id=None,
                title="MOTOR-01 主传动变频电机例行预防性润滑点检工单",
                description="依据季度维保计划对主传动变频电机开展轴承润滑与三相绝缘例行点检，待班组长人工审批。",
                priority=WorkorderPriority.MEDIUM.value,
                status=WorkorderStatus.PENDING_APPROVAL.value,
                created_by_agent=AgentRole.OPERATIONS.value,
                created_at=now - timedelta(minutes=6),
                updated_at=now - timedelta(minutes=6),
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
                        "device_id": "motor-01",
                        "alert_id": None,
                        "title": "MOTOR-01 主传动变频电机例行预防性润滑点检工单",
                        "description": "依据季度维保计划对主传动变频电机开展轴承润滑与三相绝缘例行点检，待班组长人工审批。",
                        "priority": WorkorderPriority.MEDIUM.value,
                    },
                    ensure_ascii=False,
                ),
                summary="为 motor-01 创建例行预防性润滑点检草稿工单 wo-demo-001（中优先级）",
                status=ApprovalStatus.PENDING.value,
                created_at=now - timedelta(minutes=6),
            )
        )

    session.commit()


def _try_build_stage3_mcp_manager(
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> McpManagerProtocol:
    """Use Stage 2A ``McpToolGateway`` if merged and constructible, else ``LocalMcpManager``."""
    try:
        import ind_ops_mas.mcp_servers as mcp_pkg

        gateway_cls = getattr(mcp_pkg, "McpToolGateway", None)
        if gateway_cls is not None:
            gateway = gateway_cls(
                session_factory=session_factory,
                enabled_servers=settings.mcp_server_flags,
                secret_key=settings.secret_key,
                local_key_path=settings.local_key_path,
            )
            return ExternalMcpManagerAdapter(gateway, fallback_settings=settings)
    except (ImportError, AttributeError, TypeError) as exc:
        logger.debug("Stage 2A McpToolGateway unavailable, using LocalMcpManager: %s", exc)
    return LocalMcpManager(settings=settings)


def _try_build_stage3_orchestrator(
    session_factory: sessionmaker[Session],
    mcp_manager: McpManagerProtocol,
    settings: Settings,
    llm_config_service: LlmRuntimeConfigService | None = None,
) -> Any:
    """Use Stage 2B ``MultiAgentOrchestrator`` if merged and constructible, else local fallback."""
    try:
        import ind_ops_mas.agents as agents_pkg

        orch_cls = getattr(agents_pkg, "MultiAgentOrchestrator", None)
        if orch_cls is not None:
            raw_gateway = getattr(mcp_manager, "raw_gateway", mcp_manager)
            sig = inspect.signature(orch_cls.__init__)
            params = sig.parameters
            if "tool_gateway" in params or (
                len(params) >= 2 and "session_factory" not in params
            ):
                # Stage 2B signature: MultiAgentOrchestrator(tool_gateway, *, session=None, settings=None)
                return Stage3OrchestratorAdapter(
                    orch_cls,
                    tool_gateway=raw_gateway,
                    session_factory=session_factory,
                    settings=settings,
                    llm_config_service=llm_config_service,
                )
            return orch_cls(
                session_factory=session_factory,
                mcp_manager=mcp_manager,
                settings=settings,
            )
    except (ImportError, AttributeError, TypeError) as exc:
        logger.debug(
            "Stage 2B MultiAgentOrchestrator unavailable, using LocalFallbackOrchestrator: %s",
            exc,
        )
    return LocalFallbackOrchestrator(
        session_factory=session_factory,
        mcp_manager=mcp_manager,
        settings=settings,
    )


def build_runtime(
    *,
    db_url: str | None = None,
    orchestrator: Any | None = None,
    mcp_manager: Any | None = None,
    settings: Settings | None = None,
    seed_demo_data: bool = True,
) -> ApiRuntime:
    """Initialize SQLite schema, seed sample data, and assemble pluggable API runtime."""
    cfg = settings or get_settings()
    resolved_db_url = db_url or cfg.database_url
    engine = init_db(resolved_db_url)
    session_factory = get_session_factory(engine)
    llm_config_service = LlmRuntimeConfigService(
        session_factory=session_factory,
        settings=cfg,
    )

    with session_factory() as session:
        if seed_demo_data:
            seed_initial_demo_data(session)
        else:
            seed_sample_devices(session)
        seed_default_users(session, settings=cfg)

    if mcp_manager is None:
        resolved_mcp: McpManagerProtocol = _try_build_stage3_mcp_manager(session_factory, cfg)
    elif isinstance(mcp_manager, LocalMcpManager):
        resolved_mcp = mcp_manager
    else:
        resolved_mcp = ExternalMcpManagerAdapter(mcp_manager, fallback_settings=cfg)

    resolved_orch = (
        orchestrator
        if orchestrator is not None
        else _try_build_stage3_orchestrator(
            session_factory,
            resolved_mcp,
            cfg,
            llm_config_service=llm_config_service,
        )
    )

    return ApiRuntime(
        engine=engine,
        session_factory=session_factory,
        settings=cfg,
        mcp_manager=resolved_mcp,
        orchestrator=resolved_orch,
        llm_config_service=llm_config_service,
        mqtt_connected=cfg.mqtt_enabled,
    )


__all__ = [
    "ApiRuntime",
    "ApiServiceError",
    "ExternalMcpManagerAdapter",
    "LocalFallbackOrchestrator",
    "LocalMcpManager",
    "McpManagerProtocol",
    "Stage3OrchestratorAdapter",
    "build_runtime",
    "seed_initial_demo_data",
]
