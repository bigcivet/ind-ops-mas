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
  "step_count": 4,
  "max_steps": 6,
  "offline_fallback": true,
  "final_answer": "诊断显示 cnc-01 主轴温度与振动越限，疑似轴承润滑不足；已依据 SOP 起草维修工单并进入人工审批队列。",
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
      "target_id": "cnc-01",
      "summary": "为 cnc-01 创建主轴轴承润滑与振动排查工单（高优先级）",
      "created_at": "2026-12-22T08:05:00Z"
    }
  ],
  "total_latency_ms": 142.5,
  "created_at": "2026-12-22T08:05:00Z"
}
```

### 2.2 `POST /api/approvals/{approval_id}/decision`

请求（`ApprovalDecisionRequest`）：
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
  "target_id": "cnc-01",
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
