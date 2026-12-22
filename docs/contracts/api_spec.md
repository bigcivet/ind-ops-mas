# Web REST API 契约规范（API Spec）

> 对应代码实现：[api.py](../../src/ind_ops_mas/contracts/api.py)
> 适用分支：`feat/multi-agent` / `feat/mqtt-mcp`（FastAPI 后端实现）、`feat/web-ui`（前端看板对接）

## 1. 接口总表（已冻结）

| 分组 | 方法 | 路径 | 请求体模型 | 响应体模型 |
| --- | --- | --- | --- | --- |
| 监控与告警 | `GET` | `/api/health` | — | `HealthResponse` |
| 监控与告警 | `GET` | `/api/devices` | Query: `line_id?`, `status?` | `DeviceListResponse` |
| 监控与告警 | `GET` | `/api/devices/{device_id}/telemetry` | Query: `limit? (<=50)`, `only_anomalies?` | `DeviceTelemetryResponse` |
| 监控与告警 | `GET` | `/api/alerts` | Query: `device_id?`, `line_id?`, `severity?`, `status?` | `AlertListResponse` |
| 多智能体协同 | `POST` | `/api/agents/collaborate` | `CollaborationRequest` | `CollaborationResponse` |
| 多智能体协同 | `GET` | `/api/agents/runs` | Query: `limit? (<=50)` | `AgentRunListResponse` |
| 多智能体协同 | `GET` | `/api/agents/runs/{run_id}` | — | `AgentRunDetailResponse` |
| 人工审批闭环 | `GET` | `/api/approvals` | Query: `status?` (`pending`/`approved`/`rejected`) | `ApprovalListResponse` |
| 人工审批闭环 | `POST` | `/api/approvals/{approval_id}/decision` | `ApprovalDecisionRequest` | `ApprovalDecisionResponse` |
| MCP 热插拔 | `GET` | `/api/mcp/servers` | — | `McpServerListResponse` |
| MCP 热插拔 | `POST` | `/api/mcp/servers/{server_name}/toggle` | `McpServerToggleRequest` | `McpServerToggleResponse` |

## 2. 关键接口报文示例

> **`target_id` 唯一冻结语义**：`draft_workorder` 指向新创建的草稿工单 ID（如 `"wo-20261222-001"`）；`request_status_change` 指向已有工单 ID；`request_shutdown_advice` 指向目标设备 ID（如 `"cnc-01"`）。

### 2.1 `POST /api/agents/collaborate`

请求：
```json
{
  "query": "cnc-01 温度和振动异常升高，请诊断根因并起草维修工单",
  "device_id": "cnc-01",
  "mode": "multi_agent",
  "max_steps": 6,
  "allow_offline_fallback": true
}
```

响应（`CollaborationResponse`）：
```json
{
  "run_id": "run-20261222-001",
  "query": "cnc-01 温度和振动异常升高，请诊断根因并起草维修工单",
  "mode": "multi_agent",
  "step_count": 3,
  "max_steps": 6,
  "offline_fallback": true,
  "final_answer": "诊断显示 cnc-01 主轴温度与振动越限，疑似轴承润滑不足；已依据 SOP 起草维修工单 wo-20261222-001 并进入人工审批队列。",
  "route": [],
  "citations": [
    {
      "doc_name": "cnc_spindle_maintenance_sop.md",
      "section": "3.2 温升与振动联合异常处理",
      "score": 0.92,
      "excerpt": "当主轴温度超过 75°C 且振动大于 6.0 mm/s 时，应立即检查润滑油路并计划停机检修。"
    }
  ],
  "pending_approvals": [
    {
      "status": "pending_approval",
      "approval_id": "appr-20261222-001",
      "requires_human_approval": true,
      "action_type": "draft_workorder",
      "target_id": "wo-20261222-001",
      "summary": "为 cnc-01 创建主轴轴承润滑与振动排查草稿工单 wo-20261222-001（高优先级）",
      "created_at": "2026-12-22T08:05:00Z"
    }
  ],
  "total_latency_ms": 142.5,
  "created_at": "2026-12-22T08:05:00Z"
}
```

> `GET /api/agents/runs/{run_id}` 返回 `AgentRunDetailResponse`，强制校验 `step_count <= max_steps` 且 `len(route) == step_count`，可直接由 `agent_runs` 表的 `route_json`、`citations_json`、`pending_approvals_json` 无损还原。

### 2.2 `POST /api/approvals/{approval_id}/decision`

请求（`ApprovalDecisionRequest`，自动去除首尾空白并拒绝纯空白 `reviewer`）：
```json
{
  "decision": "approved",
  "reviewer": "ops-engineer-01",
  "comment": "确认现场温升告警属实，批准下发维修工单。"
}
```

响应（`ApprovalDecisionResponse`）：
```json
{
  "approval_id": "appr-20261222-001",
  "status": "approved",
  "action_type": "draft_workorder",
  "target_id": "wo-20261222-001",
  "reviewer": "ops-engineer-01",
  "review_comment": "确认现场温升告警属实，批准下发维修工单。",
  "decided_at": "2026-12-22T08:06:12Z",
  "executed_effect": "Workorder wo-20261222-001 status transitioned to approved."
}
```

### 2.3 `POST /api/mcp/servers/{server_name}/toggle`

`server_name` 仅允许 `telemetry-mcp`、`knowledge-mcp`、`workorder-mcp`。

请求（`McpServerToggleRequest`）：
```json
{
  "enabled": false
}
```

响应（`McpServerToggleResponse`）：
```json
{
  "server_name": "knowledge-mcp",
  "enabled": false,
  "tools": ["search_sop_docs"],
  "updated_at": "2026-12-22T08:10:00Z"
}
```

## 3. 统一错误响应模型与标准状态码（已冻结）

所有非 `2xx` 接口异常必须返回统一结构 `ApiErrorResponse`：

```json
{
  "ok": false,
  "error_code": "APPROVAL_ALREADY_DECIDED",
  "message": "Approval appr-20261222-001 has already been approved and cannot be decided again.",
  "detail": {
    "approval_id": "appr-20261222-001",
    "current_status": "approved"
  },
  "trace_id": "trace-20261222-099"
}
```

| HTTP 状态码 | 场景说明 | 典型 `error_code` |
| --- | --- | --- |
| `400 Bad Request` / `422 Unprocessable Entity` | 参数校验失败、非法正则 ID、超出 `max_steps <= 6` 护栏或纯空白必填项 | `VALIDATION_ERROR` / `GUARDRAIL_VIOLATION` |
| `404 Not Found` | 目标 `device_id`、`run_id`、`approval_id` 或 `server_name` 不存在 | `RESOURCE_NOT_FOUND` |
| `409 Conflict` | 审批单已处于 `approved` 或 `rejected` 终态，拒绝重复审批决策（防重入） | `APPROVAL_ALREADY_DECIDED` |
| `503 Service Unavailable` | 请求所依赖的 MCP Server 处于热插拔禁用状态，拒绝调用；或未配置 API Key 且禁用了离线兜底 | `MCP_SERVER_DISABLED` / `LLM_UNAVAILABLE` |
