# 多智能体协同状态机契约规范（Multi-Agent Spec）

> 对应代码实现：[agents.py](../../src/ind_ops_mas/contracts/agents.py)
> 适用分支：`feat/multi-agent`（状态机编排与角色智能体）、`feat/web-ui`（调用链可视化）

## 1. 角色划分（`AgentRole`）

| 角色枚举 | 中文名称 | 核心职责 | 允许访问的 MCP 权限 |
| --- | --- | --- | --- |
| `coordinator` | 调度智能体 | 意图识别、任务拆解、确定性路由与最终汇总 | 只读元数据/路由决策 |
| `diagnostics` | 诊断智能体 | 遥测异常分析、告警核查、SOP 知识检索与根因定位 | `telemetry-mcp`（只读）、`knowledge-mcp`（只读） |
| `operations` | 运维执行智能体 | 工单查询、工单起草、状态变更申请与停机建议 | `workorder-mcp`（只读 + 受控写审批队列） |

## 2. 确定性协同流程

```mermaid
flowchart LR
    U["用户运维请求"] --> C["coordinator (调度)"]
    C -->|遥测/异常/SOP诊断| D["diagnostics (诊断)"]
    C -->|纯工单查询/运维操作| O["operations (运维执行)"]
    D -->|需提交工单或停机建议| O
    D -->|仅诊断结论| S["coordinator (汇总收口)"]
    O -->|写操作强制进入 pending_approval| S
    S --> R["CollaborationResponse"]
```

## 3. 核心数据契约

- `CollaborationRequest`：包含 `query`、可选 `device_id` / `line_id`、`mode`（`multi_agent` / `single_agent` / `offline_rule`）、`max_steps`（默认 `6`）、`allow_offline_fallback`（默认 `True`）。
- `ToolInvocationRecord`：记录单次 MCP 工具调用的 `trace_id`、`server_name`、`tool_name`、`caller_agent`、`arguments`、`ok`、`error_message`、`latency_ms`、`ts`；强制校验 `ok=True` 时 `error_message` 必须为 `None`，`ok=False` 时 `error_message` 去空白后必须非空。
- `AgentStepTrace`：记录单步执行的 `step_index`（`1..6`）、`agent`、`action`、`thought_summary`、`tool_calls`、`next_agent`、`latency_ms`。
- `CollaborationState`：状态机运行时上下文，维护 `current_agent`、`step_count`、`max_steps`、`offline_fallback`、不可变元组 `steps` 与 `tool_invocations`、`citations`、`pending_approvals`、`finished`、`final_answer`。
- `CollaborationResponse`：最终对外响应结构，包含 `route`（完整步骤轨迹）、`citations`（SOP 出处引用）、`pending_approvals`（待人工审批列表）、`offline_fallback` 与 `total_latency_ms`。

## 4. 硬护栏约束（不可绕过）

1. **最大步数硬上限 `MAX_AGENT_STEPS = 6` 与防绕过状态机**：
   - `CollaborationRequest.max_steps`、`CollaborationState.max_steps`、`CollaborationResponse.max_steps` 均通过 Pydantic `le=6` 强约束，传入 `> 6` 立即抛出 `ValidationError`。
   - `CollaborationState.steps` 与 `tool_invocations` 采用不可变元组，禁止调用方通过 `state.steps.append(...)` 绕过 `max_steps`。
   - `state.record_step(trace)` 强制校验：未处于 `finished` 状态、`step_count + 1 <= max_steps`、`trace.agent == state.current_agent`、`trace.step_index == step_count + 1`；当 `trace.next_agent is None` 时自动将 `state.finished` 置为 `True`。
2. **零密钥离线兜底（`offline_fallback`）**：
   - 当未配置 `IND_OPS_LLM_API_KEY` 且 `IND_OPS_OFFLINE_FALLBACK=true` 时，`Settings.is_offline_mode` 为 `True`，协同器自动进入确定性离线规则模式并显式标记 `offline_fallback=True`。
   - 当未配置 `IND_OPS_LLM_API_KEY` 且 `IND_OPS_OFFLINE_FALLBACK=false` 时，`Settings.is_offline_mode` 为 `False` 且 `can_execute_llm_or_fallback` 为 `False`，系统必须快速失败而非静默回退。
3. **写操作强制审批**：
   - `pending_approvals` 中每一项均为不可变的 `PendingApprovalResult`，确保任何写操作在人工通过 `/api/approvals/{approval_id}/decision` 批准前不会直接变更设备或工单最终状态。
