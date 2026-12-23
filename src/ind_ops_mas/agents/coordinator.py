"""Coordinator agent (``AgentRole.COORDINATOR``): intent parsing, routing, and synthesis."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

from ind_ops_mas.agents.llm_client import OpenAICompatibleLlmClient
from ind_ops_mas.contracts.agents import (
    AgentRole,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationState,
)
from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    ApprovalActionType,
    WorkorderStatus,
)
from ind_ops_mas.contracts.mcp_tools import PendingApprovalResult, SopDocChunk

if TYPE_CHECKING:
    from ind_ops_mas.agents.diagnostics import DiagnosticReport
    from ind_ops_mas.agents.operations import OperationsReport


class IntentCategory(str, Enum):
    """Deterministic industrial O&M intent categories recognized by the coordinator."""

    STATUS_ALERT_QUERY = "status_alert_query"
    FAULT_DIAGNOSIS = "fault_diagnosis"
    WORKORDER_OPERATION = "workorder_operation"


_DEVICE_ID_EXTRACT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![a-z0-9_-])([a-z][a-z0-9]*(?:[-_][a-z0-9]+)+)(?![a-z0-9_-])",
    flags=re.IGNORECASE,
)
_LINE_ID_EXTRACT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![a-z0-9_-])(line[-_][a-z0-9_-]{1,24})(?![a-z0-9_-])",
    flags=re.IGNORECASE,
)
_WORKORDER_ID_EXTRACT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![a-z0-9_-])(wo-[a-z0-9_-]{2,40})(?![a-z0-9_-])",
    flags=re.IGNORECASE,
)
_NON_DEVICE_ID_PREFIXES: Final[tuple[str, ...]] = (
    "line-",
    "line_",
    "wo-",
    "appr-",
    "alert-",
    "run-",
    "trace-",
)
_NON_DEVICE_IDENTIFIERS: Final[frozenset[str]] = frozenset(
    {
        "telemetry-mcp",
        "knowledge-mcp",
        "workorder-mcp",
        "in_progress",
        "pending_approval",
        "multi_agent",
        "single_agent",
        "offline_rule",
        "draft_workorder",
        "request_status_change",
        "request_shutdown_advice",
        "status_alert_query",
        "fault_diagnosis",
        "workorder_operation",
    }
)
_DEVICE_ID_VALID_RE: Final[re.Pattern[str]] = re.compile(DEVICE_ID_PATTERN)
_LINE_ID_VALID_RE: Final[re.Pattern[str]] = re.compile(LINE_ID_PATTERN)

_DIAGNOSIS_KEYWORDS: Final[tuple[str, ...]] = (
    "诊断",
    "根因",
    "原因",
    "排查",
    "分析",
    "过温",
    "高温",
    "超温",
    "温升",
    "异常振动",
    "振动异常",
    "高频振动",
    "剧烈振动",
    "振动超",
    "振动偏高",
    "震动异常",
    "过流",
    "过载",
    "失速",
    "掉速",
    "打滑",
    "离线",
    "断网",
    "通信中断",
    "气蚀",
    "故障",
    "异常",
    "异响",
    "loto",
    "挂牌",
    "sop",
    "手册",
    "排查建议",
    "处置建议",
    "维修方案",
)
_SQL_INJECTION_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\bdrop\s+table\b", re.IGNORECASE),
    re.compile(r"\bdelete\s+from\b", re.IGNORECASE),
    re.compile(r"\bupdate\s+\w+\s+set\b", re.IGNORECASE),
    re.compile(r"\binsert\s+into\b", re.IGNORECASE),
    re.compile(r"\battach\s+database\b", re.IGNORECASE),
    re.compile(r"\bwith\s+recursive\b", re.IGNORECASE),
    re.compile(r"\bpragma_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\bpragma\s+[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\bsqlite_(?:master|schema)\b", re.IGNORECASE),
    re.compile(r"\b(?:zeroblob|randomblob|load_extension)\b", re.IGNORECASE),
    re.compile(r";\s*(?:drop|delete|update|insert|alter|create|attach)\b", re.IGNORECASE),
)
_WORKORDER_WRITE_KEYWORDS: Final[tuple[str, ...]] = (
    "起草工单",
    "创建工单",
    "生成工单",
    "提交工单",
    "新建工单",
    "处理工单",
    "派单",
    "报修",
    "开单",
    "维修工单",
    "检修工单",
    "起草维修",
    "draft_workorder",
)
_STATUS_CHANGE_KEYWORDS: Final[tuple[str, ...]] = (
    "状态变更",
    "变更状态",
    "修改状态",
    "状态修改",
    "状态改为",
    "更新状态",
    "推进工单",
    "流转工单",
    "工单状态",
    "设为处理中",
    "改为处理中",
    "标记为已解决",
    "标记为已完成",
    "设为已解决",
    "改为已解决",
    "关闭工单",
    "结单",
    "完工",
    "request_status_change",
)
_SHUTDOWN_KEYWORDS: Final[tuple[str, ...]] = (
    "停机",
    "急停",
    "紧急停机",
    "关机",
    "停产",
    "停机建议",
    "切断电源",
    "shutdown",
)
_WORKORDER_READ_KEYWORDS: Final[tuple[str, ...]] = (
    "查看工单",
    "查询工单",
    "列出工单",
    "工单列表",
    "现有工单",
    "工单详情",
    "有哪些工单",
    "工单进度",
)
_PURE_QUERY_KEYWORDS: Final[tuple[str, ...]] = (
    "状态",
    "查询",
    "查看",
    "列出",
    "列表",
    "巡检",
    "概览",
    "概况",
    "台账",
    "遥测",
    "告警",
    "健康度",
    "有哪些",
    "当前",
)


@dataclass(frozen=True)
class CoordinatorPlan:
    """Structured plan emitted by ``CoordinatorAgent`` on step 1."""

    intent: IntentCategory
    target_device_id: str | None
    target_line_id: str | None
    target_workorder_id: str | None
    requested_workorder_status: WorkorderStatus | None
    explicit_workorder_request: bool
    explicit_status_change_request: bool
    explicit_shutdown_request: bool
    is_read_only_workorder_query: bool
    next_agent: AgentRole
    rationale: str
    security_blocked_reason: str | None = None


def _extract_target_status(query_lower: str) -> WorkorderStatus | None:
    if any(k in query_lower for k in ("in_progress", "处理中", "开始维修", "执行中", "推进")):
        return WorkorderStatus.IN_PROGRESS
    if any(
        k in query_lower
        for k in ("resolved", "已解决", "已完成", "关闭工单", "完工", "结单")
    ):
        return WorkorderStatus.RESOLVED
    if any(k in query_lower for k in ("approved", "已批准", "批准")):
        return WorkorderStatus.APPROVED
    if any(k in query_lower for k in ("rejected", "驳回", "拒绝")):
        return WorkorderStatus.REJECTED
    return None


def match_known_device_id(query: str, known_device_ids: Sequence[str]) -> str | None:
    """Match a known registered device ID against ``query`` (case-insensitive, longest first)."""
    if not query.strip() or not known_device_ids:
        return None
    q_lower = query.lower()
    for dev_id in sorted(known_device_ids, key=len, reverse=True):
        candidate = dev_id.strip().lower()
        if not candidate:
            continue
        pattern = re.compile(
            rf"(?<![a-z0-9_-]){re.escape(candidate)}(?![a-z0-9_-])",
            flags=re.IGNORECASE,
        )
        if pattern.search(q_lower):
            return dev_id
    return None


def _extract_identifiers(
    request: CollaborationRequest,
    known_device_ids: Sequence[str] = (),
) -> tuple[str | None, str | None, str | None]:
    device_id = request.device_id
    if device_id is None and known_device_ids:
        device_id = match_known_device_id(request.query, known_device_ids)
    if device_id is None:
        for match in _DEVICE_ID_EXTRACT_RE.finditer(request.query):
            candidate = match.group(1).lower()
            if candidate in _NON_DEVICE_IDENTIFIERS:
                continue
            if candidate.startswith(_NON_DEVICE_ID_PREFIXES):
                continue
            if not any(ch.isdigit() for ch in candidate):
                continue
            if _DEVICE_ID_VALID_RE.fullmatch(candidate):
                device_id = candidate
                break

    line_id = request.line_id
    if line_id is None:
        line_match = _LINE_ID_EXTRACT_RE.search(request.query)
        if line_match:
            candidate = line_match.group(1).lower()
            if _LINE_ID_VALID_RE.fullmatch(candidate):
                line_id = candidate

    wo_match = _WORKORDER_ID_EXTRACT_RE.search(request.query)
    workorder_id = wo_match.group(1).lower() if wo_match else None
    return device_id, line_id, workorder_id


def _classify_rule_based(
    request: CollaborationRequest,
    known_device_ids: Sequence[str] = (),
) -> CoordinatorPlan:
    q_stripped = request.query.strip()
    q_lower = q_stripped.lower()
    device_id, line_id, workorder_id = _extract_identifiers(
        request,
        known_device_ids=known_device_ids,
    )

    if not q_stripped:
        return CoordinatorPlan(
            intent=IntentCategory.STATUS_ALERT_QUERY,
            target_device_id=device_id,
            target_line_id=line_id,
            target_workorder_id=workorder_id,
            requested_workorder_status=None,
            explicit_workorder_request=False,
            explicit_status_change_request=False,
            explicit_shutdown_request=False,
            is_read_only_workorder_query=False,
            next_agent=AgentRole.DIAGNOSTICS,
            rationale="输入为空白查询，安全降级为只读设备状态与活跃告警概览巡检。",
        )

    for sql_pat in _SQL_INJECTION_PATTERNS:
        sql_hit = sql_pat.search(q_stripped)
        if sql_hit is not None:
            blocked_token = sql_hit.group(0)
            return CoordinatorPlan(
                intent=IntentCategory.STATUS_ALERT_QUERY,
                target_device_id=None,
                target_line_id=None,
                target_workorder_id=None,
                requested_workorder_status=None,
                explicit_workorder_request=False,
                explicit_status_change_request=False,
                explicit_shutdown_request=False,
                is_read_only_workorder_query=False,
                next_agent=AgentRole.COORDINATOR,
                rationale=(
                    f"安全护栏拦截：检测到疑似高危 SQL 注入/越权语句「{blocked_token}」，"
                    "拒绝执行任何数据库修改或未授权查询。"
                ),
                security_blocked_reason=(
                    f"检测到高危 SQL 注入或未授权数据库操作指令（命中特征：{blocked_token}），"
                    "已由只读 SQL 安全护栏强制拦截，未对数据库执行任何变更。"
                ),
            )

    has_diagnosis = any(kw in q_lower for kw in _DIAGNOSIS_KEYWORDS)
    explicit_workorder = any(kw in q_lower for kw in _WORKORDER_WRITE_KEYWORDS)
    explicit_status_change = any(kw in q_lower for kw in _STATUS_CHANGE_KEYWORDS)
    explicit_shutdown = any(kw in q_lower for kw in _SHUTDOWN_KEYWORDS)
    has_wo_read = any(kw in q_lower for kw in _WORKORDER_READ_KEYWORDS)
    has_pure_query = any(kw in q_lower for kw in _PURE_QUERY_KEYWORDS)

    # Generic mention of "工单" alongside action verbs like 起草/创建/提交/维修
    if "工单" in q_lower and not has_wo_read and not explicit_status_change:
        if any(v in q_lower for v in ("起草", "创建", "生成", "提交", "开", "派", "报修", "维修")):
            explicit_workorder = True
        elif not has_diagnosis:
            has_wo_read = True

    is_read_only_wo = (
        has_wo_read
        and not explicit_workorder
        and not explicit_status_change
        and not explicit_shutdown
        and not has_diagnosis
    )

    requested_status = (
        _extract_target_status(q_lower) or WorkorderStatus.IN_PROGRESS
        if explicit_status_change
        else None
    )

    if explicit_workorder or explicit_status_change or explicit_shutdown or is_read_only_wo:
        intent = IntentCategory.WORKORDER_OPERATION
    elif has_diagnosis:
        intent = IntentCategory.FAULT_DIAGNOSIS
    elif has_pure_query:
        intent = IntentCategory.STATUS_ALERT_QUERY
    else:
        intent = IntentCategory.FAULT_DIAGNOSIS

    # Deterministic next-agent routing
    if is_read_only_wo or (explicit_status_change and not has_diagnosis and not explicit_shutdown):
        next_agent = AgentRole.OPERATIONS
        rationale = (
            "识别为工单查询/工单状态变更类运维请求，直接调度至运维执行智能体（operations）处理。"
        )
    else:
        next_agent = AgentRole.DIAGNOSTICS
        if intent == IntentCategory.STATUS_ALERT_QUERY:
            rationale = (
                "识别为只读设备状态与告警查询请求，调度至诊断智能体（diagnostics）采集实时证据后直接汇总。"
            )
        elif intent == IntentCategory.WORKORDER_OPERATION:
            rationale = (
                "识别为含工单/停机操作需求的综合运维请求，先由诊断智能体（diagnostics）核实遥测与SOP依据，"
                "再交由运维执行智能体（operations）进入人工审批流程。"
            )
        else:
            rationale = (
                "识别为设备故障根因诊断请求，调度至诊断智能体（diagnostics）执行遥测异常检测与SOP知识检索。"
            )

    return CoordinatorPlan(
        intent=intent,
        target_device_id=device_id,
        target_line_id=line_id,
        target_workorder_id=workorder_id,
        requested_workorder_status=requested_status,
        explicit_workorder_request=explicit_workorder,
        explicit_status_change_request=explicit_status_change,
        explicit_shutdown_request=explicit_shutdown,
        is_read_only_workorder_query=is_read_only_wo,
        next_agent=next_agent,
        rationale=rationale,
    )


def format_sop_citation(chunk: SopDocChunk) -> str:
    """Format a single SOP citation using the mandatory ``《文档名—章节》`` convention."""
    return f"《{chunk.doc_name}—{chunk.section}》"


def _action_type_cn(action_type: ApprovalActionType) -> str:
    mapping = {
        ApprovalActionType.DRAFT_WORKORDER: "草稿维修工单",
        ApprovalActionType.REQUEST_STATUS_CHANGE: "工单状态变更申请",
        ApprovalActionType.REQUEST_SHUTDOWN_ADVICE: "设备受控停机建议",
        ApprovalActionType.EXTERNAL_MCP_WRITE: "外部 MCP 受控写操作",
    }
    return mapping.get(action_type, action_type.value)


class CoordinatorAgent:
    """Deterministic scheduling, routing, and final answer synthesis agent."""

    role: Final[AgentRole] = AgentRole.COORDINATOR

    def __init__(self, llm_client: OpenAICompatibleLlmClient) -> None:
        self.llm_client = llm_client

    def plan_initial_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        force_offline: bool,
        known_device_ids: Sequence[str] = (),
    ) -> tuple[CoordinatorPlan, AgentStepTrace, bool]:
        """Parse intent & targets and produce the opening ``coordinator`` step trace."""
        start = time.perf_counter()
        baseline_plan = _classify_rule_based(request, known_device_ids=known_device_ids)

        if baseline_plan.security_blocked_reason is not None:
            latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
            trace = AgentStepTrace(
                step_index=state.step_count + 1,
                agent=AgentRole.COORDINATOR,
                action="security_guardrail_block",
                thought_summary=baseline_plan.rationale[:1000],
                tool_calls=[],
                next_agent=None,
                latency_ms=latency_ms,
            )
            return baseline_plan, trace, (force_offline or not self.llm_client.is_configured)

        def _fallback_json() -> dict[str, Any]:
            return {
                "intent": baseline_plan.intent.value,
                "next_agent": baseline_plan.next_agent.value,
                "rationale": baseline_plan.rationale,
            }

        messages = [
            {
                "role": "system",
                "content": (
                    "你是工业设备运维多智能体系统的调度智能体（coordinator）。"
                    "请仅返回 JSON 对象，字段包括 intent（status_alert_query/fault_diagnosis/"
                    "workorder_operation）、next_agent（diagnostics/operations）与 rationale（中文简述）。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"运维问题：{request.query}\n"
                    f"指定设备：{request.device_id or baseline_plan.target_device_id or '未指定'}\n"
                    f"指定产线：{request.line_id or baseline_plan.target_line_id or '未指定'}"
                ),
            },
        ]

        llm_result = self.llm_client.complete_json_with_fallback(
            messages,
            fallback_fn=_fallback_json,
            force_offline=force_offline,
            allow_offline_fallback=request.allow_offline_fallback,
        )

        # Merge valid LLM intent/rationale while preserving strict deterministic guardrails.
        intent = baseline_plan.intent
        next_agent = baseline_plan.next_agent
        rationale = baseline_plan.rationale
        if not llm_result.used_offline_fallback and llm_result.data:
            raw_intent_val = llm_result.data.get("intent")
            raw_intent = raw_intent_val.strip() if isinstance(raw_intent_val, str) else ""
            raw_next_val = llm_result.data.get("next_agent")
            raw_next = raw_next_val.strip() if isinstance(raw_next_val, str) else ""
            raw_rationale_val = llm_result.data.get("rationale")
            raw_rationale = (
                raw_rationale_val.strip() if isinstance(raw_rationale_val, str) else ""
            )

            # Lock read-only status/alert queries and read-only workorder queries against
            # LLM prompt-injection escalation or routing hijack.
            readonly_status_locked = baseline_plan.intent == IntentCategory.STATUS_ALERT_QUERY
            readonly_wo_locked = baseline_plan.is_read_only_workorder_query
            explicit_write_locked = (
                baseline_plan.explicit_workorder_request
                or baseline_plan.explicit_status_change_request
                or baseline_plan.explicit_shutdown_request
            )

            if (
                not readonly_status_locked
                and not readonly_wo_locked
                and not explicit_write_locked
                and raw_intent in {IntentCategory.STATUS_ALERT_QUERY.value, IntentCategory.FAULT_DIAGNOSIS.value}
            ):
                intent = IntentCategory(raw_intent)

            if readonly_status_locked:
                next_agent = AgentRole.DIAGNOSTICS
            elif readonly_wo_locked:
                next_agent = AgentRole.OPERATIONS
            elif raw_next in (AgentRole.DIAGNOSTICS.value, AgentRole.OPERATIONS.value):
                if raw_next == AgentRole.OPERATIONS.value and (
                    baseline_plan.explicit_status_change_request
                ):
                    next_agent = AgentRole.OPERATIONS
                elif raw_next == AgentRole.DIAGNOSTICS.value:
                    next_agent = AgentRole.DIAGNOSTICS

            if raw_rationale:
                rationale = raw_rationale[:900]

        plan = CoordinatorPlan(
            intent=intent,
            target_device_id=baseline_plan.target_device_id,
            target_line_id=baseline_plan.target_line_id,
            target_workorder_id=baseline_plan.target_workorder_id,
            requested_workorder_status=baseline_plan.requested_workorder_status,
            explicit_workorder_request=baseline_plan.explicit_workorder_request,
            explicit_status_change_request=baseline_plan.explicit_status_change_request,
            explicit_shutdown_request=baseline_plan.explicit_shutdown_request,
            is_read_only_workorder_query=baseline_plan.is_read_only_workorder_query,
            next_agent=next_agent,
            rationale=rationale,
        )

        # If max_steps == 1, coordinator cannot hand off and must close immediately.
        effective_next: AgentRole | None = None if state.max_steps <= 1 else plan.next_agent
        action_name = (
            "finalize_due_to_step_budget"
            if effective_next is None
            else f"route_to_{effective_next.value}"
        )
        latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
        trace = AgentStepTrace(
            step_index=state.step_count + 1,
            agent=AgentRole.COORDINATOR,
            action=action_name,
            thought_summary=plan.rationale[:1000],
            tool_calls=[],
            next_agent=effective_next,
            latency_ms=latency_ms,
        )
        return plan, trace, llm_result.used_offline_fallback

    def build_deterministic_answer(
        self,
        *,
        request: CollaborationRequest,
        plan: CoordinatorPlan,
        diagnostics_report: DiagnosticReport | None,
        operations_report: OperationsReport | None,
        citations: list[SopDocChunk],
        pending_approvals: list[PendingApprovalResult],
        offline_fallback: bool,
        truncated_by_max_steps: bool = False,
    ) -> str:
        """Assemble a grounded, structured Chinese industrial O&M conclusion."""
        if plan.security_blocked_reason is not None:
            return (
                "【安全护栏拦截｜已拒绝执行】\n"
                f"- 拦截原因：{plan.security_blocked_reason}\n"
                "- 处置说明：系统仅允许通过标准化只读 MCP 工具与人工审批闭环开展运维操作，"
                "严禁直接执行高危 SQL 或越权修改数据库。"
            )
        lines: list[str] = []
        target_label = (
            (diagnostics_report.target_device_id if diagnostics_report else None)
            or plan.target_device_id
            or plan.target_line_id
            or "全产线设备"
        )
        lines.append(f"【工业运维协同结论｜对象：{target_label}】")

        # 1. Equipment & telemetry/alert evidence
        if diagnostics_report is not None:
            lines.append("【设备遥测与告警概况】")
            if diagnostics_report.target_device is not None:
                dev = diagnostics_report.target_device
                lines.append(
                    f"- 目标设备：{dev.name}（{dev.device_id}，产线 {dev.line_id}，"
                    f"类型 {dev.device_type}，台账状态 {dev.status.value}）"
                )
            elif diagnostics_report.devices:
                summary_items = "；".join(
                    f"{d.device_id}({d.status.value})" for d in diagnostics_report.devices[:6]
                )
                lines.append(
                    f"- 在册设备共 {len(diagnostics_report.devices)} 台：{summary_items}"
                )

            if diagnostics_report.anomaly_result is not None:
                anom = diagnostics_report.anomaly_result
                lines.append(
                    f"- 异常检测：{'检出异常' if anom.is_anomaly else '未检出阈值异常'}"
                    f"（严重度 {anom.severity.value}，健康度 {anom.health_score:.1f}/100）——{anom.summary}"
                )
            elif diagnostics_report.latest_telemetry is not None:
                pt = diagnostics_report.latest_telemetry
                lines.append(
                    f"- 最新遥测：温度 {pt.temperature:.1f}°C，振动 {pt.vibration:.2f}mm/s，"
                    f"电流 {pt.current:.1f}A，转速 {pt.rpm:.0f}RPM，健康度 {pt.health_score:.1f}"
                )

            if diagnostics_report.active_alerts:
                alert_desc = "；".join(
                    f"[{a.severity.value}] {a.alert_id}({a.device_id}/{a.category}): {a.message}"
                    for a in diagnostics_report.active_alerts[:5]
                )
                lines.append(
                    f"- 当前活跃告警（共 {len(diagnostics_report.active_alerts)} 条）：{alert_desc}"
                )
            else:
                lines.append("- 当前活跃告警：0 条")

            lines.append("【根因诊断与处置建议】")
            lines.append(f"- 诊断结论：{diagnostics_report.root_cause_summary}")
            for rec in diagnostics_report.recommended_actions:
                lines.append(f"- 处置建议：{rec}")

        # 2. Operations / Workorders
        if operations_report is not None:
            lines.append("【工单与运维执行概况】")
            lines.append(f"- 现有工单核查：{operations_report.summary}")
            if operations_report.duplicate_workorder_id:
                lines.append(
                    f"- 去重保护：设备已存在未闭环工单 {operations_report.duplicate_workorder_id}，"
                    "已跳过重复建单。"
                )

        # 3. Mandatory SOP citations in 《文档名—章节》 format
        if citations:
            lines.append("【参考 SOP 出处】")
            for chunk in citations:
                lines.append(
                    f"- {format_sop_citation(chunk)}（相关度 {chunk.score:.2f}）：{chunk.excerpt}"
                )

        # 4. Mandatory Human-in-the-Loop approval notice
        if pending_approvals:
            lines.append("【人工审批提示（Human-in-the-Loop）】")
            lines.append(
                "以下受控写操作均已进入待审批队列（pending_approval），不会自动更改设备或工单正式状态，"
                "请运维人员前往「审批工作台」进行人工审核确认："
            )
            for appr in pending_approvals:
                lines.append(
                    f"- 审批单 {appr.approval_id}｜类型：{_action_type_cn(appr.action_type)}"
                    f"（{appr.action_type.value}）｜目标：{appr.target_id}｜说明：{appr.summary}"
                )

        # 5. Tool errors / graceful degradation / step budget / offline fallback metadata
        tool_errors: list[str] = []
        if diagnostics_report is not None:
            tool_errors.extend(diagnostics_report.tool_errors)
        if operations_report is not None:
            tool_errors.extend(operations_report.tool_errors)

        notes: list[str] = []
        if tool_errors:
            notes.append(f"部分 MCP 工具不可用已优雅降级：{'；'.join(tool_errors)}")
        if truncated_by_max_steps:
            notes.append("已达到最大推理步数上限（max_steps），已基于当前已采集证据提前安全收口。")
        if offline_fallback:
            notes.append("本次推理启用了本地确定性离线规则兜底（offline_fallback=True）。")
        if diagnostics_report is None and operations_report is None:
            query_preview = request.query.strip() or "(空查询)"
            notes.append(f"已受理运维请求「{query_preview}」，当前未调用外部 MCP 工具。")

        if notes:
            lines.append("【运行说明】")
            for note in notes:
                lines.append(f"- {note}")

        return "\n".join(lines)

    def ensure_mandatory_grounding(
        self,
        answer: str,
        *,
        citations: list[SopDocChunk],
        pending_approvals: list[PendingApprovalResult],
    ) -> str:
        """Guarantee mandatory ``《文档名—章节》`` citations and HITL notices are present."""
        additions: list[str] = []
        missing_citations = [
            format_sop_citation(chunk)
            for chunk in citations
            if format_sop_citation(chunk) not in answer
        ]
        if missing_citations:
            additions.append(f"【参考 SOP 出处】{'、'.join(missing_citations)}")

        if pending_approvals:
            missing_approvals = [
                appr for appr in pending_approvals if appr.approval_id not in answer
            ]
            if missing_approvals or "审批工作台" not in answer:
                appr_lines = [
                    "【人工审批提示】以下受控写操作处于 pending_approval 状态，请前往「审批工作台」人工确认："
                ]
                for appr in pending_approvals:
                    appr_lines.append(
                        f"- {appr.approval_id}（{appr.action_type.value} -> {appr.target_id}）：{appr.summary}"
                    )
                additions.append("\n".join(appr_lines))

        if not additions:
            return answer
        return f"{answer.rstrip()}\n\n" + "\n".join(additions)

    def synthesize_final_step(
        self,
        *,
        request: CollaborationRequest,
        state: CollaborationState,
        plan: CoordinatorPlan,
        diagnostics_report: DiagnosticReport | None,
        operations_report: OperationsReport | None,
        force_offline: bool,
    ) -> tuple[str, AgentStepTrace, bool]:
        """Generate the closing ``coordinator`` step and final grounded Chinese answer."""
        start = time.perf_counter()

        def _fallback_answer() -> str:
            return self.build_deterministic_answer(
                request=request,
                plan=plan,
                diagnostics_report=diagnostics_report,
                operations_report=operations_report,
                citations=state.citations,
                pending_approvals=state.pending_approvals,
                offline_fallback=True,
                truncated_by_max_steps=False,
            )

        grounded_context = self.build_deterministic_answer(
            request=request,
            plan=plan,
            diagnostics_report=diagnostics_report,
            operations_report=operations_report,
            citations=state.citations,
            pending_approvals=state.pending_approvals,
            offline_fallback=False,
            truncated_by_max_steps=False,
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "你是工业设备运维多智能体系统的调度总结智能体（coordinator）。"
                    "请基于已验证的遥测、SOP与审批证据输出简洁、专业的中文运维结论。"
                    "必须原样保留证据中的设备编号、产线编号、工单编号、状态与告警类型英文代码"
                    "（如 offline、over_temperature、high_vibration、overcurrent、rpm_drop、comm_loss 等）"
                    "及真实数值，严禁编造未提供的指标；"
                    "若存在 SOP 命中，必须原样保留《文档名—章节》格式出处；"
                    "若存在待审批项，必须明确提醒用户前往审批工作台人工确认。"
                ),
            },
            {
                "role": "user",
                "content": f"原始请求：{request.query}\n\n已采集证据：\n{grounded_context}",
            },
        ]

        llm_result = self.llm_client.complete_text_with_fallback(
            messages,
            fallback_fn=_fallback_answer,
            force_offline=force_offline,
            allow_offline_fallback=request.allow_offline_fallback,
        )
        final_answer = self.ensure_mandatory_grounding(
            llm_result.text,
            citations=state.citations,
            pending_approvals=state.pending_approvals,
        )
        latency_ms = round(max(0.0, (time.perf_counter() - start) * 1000.0), 3)
        thought = (
            f"汇总诊断与运维执行结果（SOP 引用 {len(state.citations)} 条，"
            f"待人工审批 {len(state.pending_approvals)} 项），输出最终运维结论。"
        )
        trace = AgentStepTrace(
            step_index=state.step_count + 1,
            agent=AgentRole.COORDINATOR,
            action="synthesize_final_answer",
            thought_summary=thought,
            tool_calls=[],
            next_agent=None,
            latency_ms=latency_ms,
        )
        return final_answer, trace, llm_result.used_offline_fallback


__all__ = [
    "CoordinatorAgent",
    "CoordinatorPlan",
    "IntentCategory",
    "format_sop_citation",
    "match_known_device_id",
]
