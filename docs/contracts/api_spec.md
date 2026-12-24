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


---

## 4. 扩展接口规范（PR #11：统一协议接入、自定义产线/设备与 RBAC 鉴权）

> 严格向后兼容第 1~3 节已冻结的 11 个核心接口。所有新增与扩展接口继续统一使用 `ApiErrorResponse` 错误信封，新增状态码 `401 UNAUTHORIZED` 与 `403 FORBIDDEN`。

### 4.1 认证、会话与 RBAC 权限矩阵

- 环境变量 `IND_OPS_AUTH_REQUIRED`（默认 `false` 兼容既有自动化测试；`scripts/start_local.ps1` 默认设为 `true`）。
- **强制安全规则**：无论 `auth_required` 取何值，只要请求携带 `Authorization: Bearer <token>`，后端一律校验会话有效性并执行对应角色 RBAC（无效/过期/已吊销 Token 返回 `401 UNAUTHORIZED`）。
- 当 `auth_required=true` 时，除白名单接口（`GET /api/health`、`POST /api/auth/login`、`POST /api/ingest/http/{device_id}` 及静态前端资源）外，其余 `/api/*` 均需登录。
- 当存在认证用户时，`POST /api/approvals/{approval_id}/decision` 强制将 `reviewer` 绑定为当前登录用户的 `username`，禁止伪造审批人。

| 角色 | 权限范围 |
| --- | --- |
| `viewer` | 只读查询监控设备、遥测、产线、告警、运行轨迹、审批队列、MCP 列表、协议接入状态；禁止写操作、触发诊断、审批、查看设备 Token 及用户管理（`403`） |
| `operator` | 含 `viewer` 全部权限 + 发起 AI 协同诊断、审批决策、创建/编辑产线与设备、查看/轮换设备接入 Token；禁止 MCP 开关、删除产线/设备、用户管理（`403`） |
| `admin` | 全部权限（含 MCP 热插拔、删除产线/设备、用户 CRUD） |

### 4.2 扩展接口总表

| 分组 | 方法 | 路径 | 角色要求 | 请求体 / 响应体模型 |
| --- | --- | --- | --- | --- |
| 认证会话 | `POST` | `/api/auth/login` | 白名单 | `LoginRequest` → `LoginResponse` |
| 认证会话 | `POST` | `/api/auth/logout` | 已登录 / 匿名兼容 | — → `LogoutResponse` |
| 认证会话 | `GET` | `/api/auth/me` | 已登录 / 匿名兼容 | — → `AuthMeResponse` |
| 用户管理 | `GET` | `/api/users` | `admin` | — → `UserListResponse` |
| 用户管理 | `POST` | `/api/users` | `admin` | `UserCreateRequest` → `UserItem` (`201`) |
| 用户管理 | `PATCH` | `/api/users/{user_id}` | `admin` | `UserUpdateRequest` → `UserItem`（禁止禁用/降级最后一个活跃管理员 `409`） |
| 用户管理 | `DELETE` | `/api/users/{user_id}` | `admin` | — → `UserDeleteResponse`（禁止删自己或最后一个活跃管理员 `409`） |
| 产线管理 | `GET` | `/api/lines` | 全角色 | — → `ProductionLineListResponse` |
| 产线管理 | `POST` | `/api/lines` | `admin` / `operator` | `ProductionLineCreateRequest` → `ProductionLineItem` (`201`) |
| 产线管理 | `DELETE` | `/api/lines/{line_id}` | `admin` | — → `ProductionLineDeleteResponse`（仍有设备返回 `409`） |
| 设备管理 | `POST` | `/api/devices` | `admin` / `operator` | `DeviceCreateRequest` → `DeviceCreatedResponse` (`201`) |
| 设备管理 | `PATCH` | `/api/devices/{device_id}` | `admin` / `operator` | `DeviceUpdateRequest` → `DeviceItem` |
| 设备管理 | `DELETE` | `/api/devices/{device_id}` | `admin` | — → `DeviceDeleteResponse` |
| 设备凭据 | `POST` | `/api/devices/{device_id}/rotate-token` | `admin` / `operator` | — → `DeviceTokenRotateResponse` |
| 设备凭据 | `GET` | `/api/devices/{device_id}/connection` | `admin` / `operator` | — → `DeviceConnectionResponse` |
| 统一接入 | `POST` | `/api/ingest/http/{device_id}` | `X-Device-Token` / `Bearer` | `HttpTelemetryIngestRequest` → `HttpTelemetryIngestResponse` |
| 统一接入 | `GET` | `/api/ingest/status` | 全角色 | — → `IngestStatusResponse` |

> 安全提示：`GET /api/devices` 返回项 `DeviceItem` 扩展包含 `protocol`、`mqtt_topic`、`simulator_enabled`、`rpm_min_threshold`、`rpm_max_threshold`，**绝不返回 `ingest_token`**。

---

## 5. 动态 SOP 维修手册知识库接口规范（PR #13）

> 支持 PDF / DOCX / MD / TXT 多格式解析与安全防护（扩展名白名单、10 MB 上传上限、DOCX 25 MB Zip Bomb / XXE 拦截、PDF 200 页上限与扫描件检测、文件名路径穿越清洗），变更后 0 秒热重载 `knowledge-mcp` 索引并写入 `audit_logs`。

### 5.1 知识库接口总表与 RBAC 权限矩阵

| 分组 | 方法 | 路径 | 角色要求 | 请求体 / 查询参数 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 知识库列表 | `GET` | `/api/knowledge/docs` | 全角色 | Query: `scope_type?`, `device_id?`, `line_id?`, `device_type?`, `q?`, `include_builtin=true` → `KnowledgeDocListResponse` |
| 知识库详情 | `GET` | `/api/knowledge/docs/{doc_id}` | 全角色 | 支持 `builtin:<filename>` 与 `sop-...` → `KnowledgeDocDetailResponse`（含全文与 `chunks`） |
| 文件上传 | `POST` | `/api/knowledge/docs/upload` | `admin` / `operator` | `multipart/form-data`: `file`, `title?`, `scope_type`, `device_id?`, `device_type?`, `line_id?`, `description?` → `KnowledgeDocSummary` (`201`) |
| 在线撰写 | `POST` | `/api/knowledge/docs/text` | `admin` / `operator` | `KnowledgeTextCreateRequest` → `KnowledgeDocSummary` (`201`) |
| 元数据编辑 | `PATCH` | `/api/knowledge/docs/{doc_id}` | `admin` / `operator` | `KnowledgeDocUpdateRequest` → `KnowledgeDocSummary`（内置文档返 `409 Conflict`） |
| 文档删除 | `DELETE` | `/api/knowledge/docs/{doc_id}` | `admin` | — → `KnowledgeDocDeleteResponse`（内置文档返 `409 Conflict`，自定义文档级联清理 `sop_chunks`） |
| 实时检索测试 | `POST` | `/api/knowledge/search` | 全角色 | `KnowledgeSearchRequest` → `SearchSopDocsOutput`（受 `knowledge-mcp` 热插拔开关约束，关闭返 `503`） |

### 5.2 安全与错误处理约定

- 上传非白名单扩展名（非 `.pdf`/`.docx`/`.md`/`.txt`）、加密/损坏/纯图片无文本 PDF、高压缩比 Zip Bomb / 含 DTD 声明的 DOCX：返回 `422 VALIDATION_ERROR`（中文明确提示）；
- 单文件体积超过 10 MB：返回 `413 PAYLOAD_TOO_LARGE`；
- 绑定不存在的 `device_id` 或 `line_id`：返回 `404 RESOURCE_NOT_FOUND`；
- 尝试修改或删除内置手册（`builtin:*`）：返回 `409 CONFLICT`；
- `viewer` 调用上传/撰写/编辑/删除，或 `operator` 调用删除：返回 `403 FORBIDDEN`。

---

## 6. 开放扩展中心：外部 MCP Server 与大模型热配置接口规范（PR #15）

> 严格向后兼容既有 3 个内置 MCP Server（`telemetry-mcp`、`knowledge-mcp`、`workorder-mcp`）与全部 11 个核心接口。敏感凭证（LLM `api_key`、自定义 MCP `auth_token`）均采用本地零依赖加密落库（Encrypt-then-MAC），**HTTP 响应与 `audit_logs` 绝不回传或记录明文凭证**；外部 URL 强制经过 SSRF 防护与无重定向/超时/1 MB 响应上限校验。

### 6.1 自定义外部 MCP Server 接口总表

| 分组 | 方法 | 路径 | 角色要求 | 请求体 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 服务列表 | `GET` | `/api/mcp/servers` | 全角色 | — → `McpServerListResponse`（统一列出 3 个内置服务 + 全部自定义外部 MCP，脱敏仅返回 `auth_token_mask`） |
| 热插拔开关 | `POST` | `/api/mcp/servers/{server_name}/toggle` | `admin` | `McpServerToggleRequest` → `McpServerToggleResponse`（内置服务内存切换，自定义服务持久化落库并写审计） |
| 注册外部 MCP | `POST` | `/api/mcp/servers` | `admin` | `CustomMcpServerCreateRequest` → `McpServerStatusItem` (`201`，重名/内置冲突返 `409`，SSRF 返 `422`) |
| 编辑外部 MCP | `PATCH` | `/api/mcp/servers/{server_name}` | `admin` | `CustomMcpServerUpdateRequest` → `McpServerStatusItem`（内置服务返 `409`，`auth_token` 留空且 `clear_auth_token=false` 保留原加密凭证） |
| 删除外部 MCP | `DELETE` | `/api/mcp/servers/{server_name}` | `admin` | — → `CustomMcpServerDeleteResponse`（内置服务返 `409`） |
| 连通探活与工具发现 | `POST` | `/api/mcp/servers/{server_name}/test` | `admin` | — → `McpServerTestResponse`（发起 `initialize` + `tools/list` JSON-RPC 探测并缓存发现的工具，失败返回友好中文诊断且绝不抛 `500`） |

### 6.2 自定义在线大模型 0 秒热配置接口总表

| 分组 | 方法 | 路径 | 角色要求 | 请求体 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 查询配置与预设 | `GET` | `/api/llm/config` | `admin` | — → `LlmConfigResponse`（含生效来源 `custom`/`env`/`offline`、脱敏 `api_key_mask` 与 DeepSeek/通义千问/OpenAI/硅基流动/Ollama/自定义预设） |
| 保存并 0 秒热生效 | `PUT` | `/api/llm/config` | `admin` | `LlmConfigUpdateRequest` → `LlmConfigResponse`（`api_key` 留空且 `clear_api_key=false` 保留原加密密钥；SSRF 返 `422`） |
| 重置回退 `.env` | `POST` | `/api/llm/config/reset` | `admin` | — → `LlmConfigResponse`（清除数据库自定义覆盖，平滑回退 `.env` 或离线兜底） |
| 一键连通探活 | `POST` | `/api/llm/config/test` | `admin` | 可选 `LlmConfigTestRequest` → `LlmConfigTestResponse`（支持测试未保存表单或已保存配置，超时 `<= 10s`，失败返回中文诊断不抛 `500`） |

> `GET /api/health` 同步扩展可选字段 `llm_provider`、`llm_model`、`llm_source`，并实时反映热配置后的 `offline_fallback` 状态，绝不泄露任何密钥。

### 6.3 安全红线与错误处理约定

- **SSRF 防护（422）**：仅允许 `http://` / `https://`，拒绝 `file://`、`gopher://`、`ftp://`、内嵌凭证 `user:pass@host`、控制字符、云元数据地址（`169.254.169.254`、`169.254.0.0/16`、`100.100.100.200`、`fd00:ec2::254`、`metadata.google.internal`）及 `0.0.0.0`；禁止自动跟随 HTTP 重定向，强制超时 `<= 10s` 与响应体 `<= 1 MB`。允许本机环回（`127.0.0.1`/`localhost`/`::1`）与工业局域网私网以便对接本地 Ollama 或私有 MCP 服务。
- **RBAC 硬隔离**：`viewer` 与 `operator` 调用 `/api/llm/config*` 或 `/api/mcp/servers` 写/测/删接口一律返回 `403 FORBIDDEN`；未登录（开启鉴权时）或无效 Token 一律返回 `401 UNAUTHORIZED`。
- **HITL 写保护**：标记为 `permission_mode="hitl_write"` 的外部 MCP 服务通过 `McpToolGateway.call_external_tool` 调用时，严禁直接触达远端，必须写入 `approval_requests`（`action_type="external_mcp_write"`）并返回冻结的 `PendingApprovalResult`，仅经人工在 `/api/approvals/{approval_id}/decision` 批准后执行。

---

## 7. 维修工单全生命周期执行闭环与设备阈值管理员风控（PR #19）

> 严格守住 **HITL 不可绕过红线**：未通过人工审批（`pending_approval`）或已驳回（`rejected`）的工单严禁直接开工或完工（一律返回 `409 INVALID_STATE_TRANSITION`）；设备告警阈值变更收紧为仅 `admin` 可改，且变更前后旧/新值强制写入只追加 `audit_logs`。

### 7.1 维修工单执行闭环接口总表

| 分组 | 方法 | 路径 | 角色要求 | 请求体 / 查询参数 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 工单台账 | `GET` | `/api/workorders` | 全角色 | Query: `status?`, `device_id?`, `priority?`, `limit? (1..200, 默认 50)` → `WorkorderListResponse`（含各状态聚合计数 `counts` 与设备实时状态 `device_status`、未消警数 `active_alert_count`） |
| 接单开工 | `POST` | `/api/workorders/{workorder_id}/start` | `admin` / `operator` | 可选空请求体 `WorkorderStartRequest`（`extra="forbid"`，冗余字段返 `422`） → `WorkorderStartResponse`（仅允许 `approved` → `in_progress`，原子更新防并发竞态，强绑定 `started_by = auth_ctx.user.username`，写 `audit_logs`） |
| 完工闭环 | `POST` | `/api/workorders/{workorder_id}/complete` | `admin` / `operator` | `WorkorderCompleteRequest` → `WorkorderCompleteResponse`（仅允许 `approved` / `in_progress` → `resolved`，支持解除 `maintenance`/`fault`/`warning` 复归 `running`、自动消警、一键沉淀设备专属 SOP 并 0 秒热重载 `knowledge-mcp`，写 `audit_logs`） |

### 7.2 完工闭环校验与联动约定

- `WorkorderCompleteRequest`：`resolution_notes` 必填（去首尾空白后长度 `5..4000`），`replaced_parts` 选填（`0..500`），`sop_title` 选填（留空自动生成 `【实战沉淀】{device_name} — {wo.title}`），所有文本字段严格拒绝 `\x00`（NUL 字节）并返回 `422 VALIDATION_ERROR`；
- 仅 `approved` 或 `in_progress` 状态工单可调用 `/complete`，重复提交或未审批/已驳回工单一律返回 `409 INVALID_STATE_TRANSITION`；
- `restore_device_running=true` 且设备当前处于 `{maintenance, fault, warning}` 时，恢复 `devices.status='running'` 并清除后台 `LiveTelemetryStream` 对应设备的故障注入态；对 `offline` / `idle` 保持原状态且 `device_restored=false`；
- `resolve_related_alerts=true` 时，仅将该设备自身（`Alert.device_id == wo.device_id`）所有活跃告警（`open` / `acknowledged`）批量置为 `resolved` 并记录 `resolved_at`；
- `save_as_sop=true` 时，自动生成结构化 Markdown 维修复盘文档，切分写入 `sop_documents`（`scope_type="device"`, `device_id=wo.device_id`）与 `sop_chunks`，回填 `workorders.sop_doc_id` 并 0 秒热重载 `knowledge-mcp` 索引。

### 7.3 设备告警阈值管理员风控与审计规则

- 受控阈值字段共 5 项：`temp_threshold`、`vibration_threshold`、`current_threshold`、`rpm_min_threshold`、`rpm_max_threshold`；
- `PATCH /api/devices/{device_id}`：当请求显式传入且试图修改上述任一阈值（或对前 3 项核心非空阈值显式传 `null`）时，非 `admin` 一律返回 `403 FORBIDDEN`（中文提示 `"修改设备告警阈值仅限系统管理员操作，请联系管理员进行变更。"`）；`admin` 或匿名兼容模式对前 3 项非空阈值显式传 `null` 时严格返回 `422 VALIDATION_ERROR`；`operator` 修改设备名称、产线、协议、模拟器开关等非阈值字段保持允许；
- `POST /api/devices`：`operator` 可使用系统预置机型默认阈值创建设备，若传入任意非 `None` 自定义阈值覆盖则返回 `403 FORBIDDEN`；`admin` 允许自定义阈值；
- 凡发生阈值设定或修改，均原子写入只追加 `audit_logs`（`server_name="asset-api"`, `tool_name="update_device_thresholds"`，记录 `{device_id, changed_by, action, changes: {field: {old, new}}}`）。

---

## 8. IIoT 自定义设备物模型双轨接口规范（PR #21）

> 在 100% 保持既有 4 个核心指标（`temperature`、`vibration`、`current`、`rpm`）向后兼容的基础上，支持 **轨道 A（HTTP/MQTT 遥测推送未知有限数值字段自动发现）** 与 **轨道 B（管理员人工自定义/编辑/显隐/阈值配置）**，并打通统一异常检测、告警去重（`custom_{metric_key}`）及 `telemetry-mcp` AI 诊断可见性。

### 8.1 物模型指标管理接口总表与 RBAC 权限矩阵

| 分组 | 方法 | 路径 | 角色要求 | 请求体 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 物模型清单 | `GET` | `/api/devices/{device_id}/metrics` | 全角色 | — → `DeviceMetricListResponse`（动态合并 4 个内置核心指标 + 自定义/自动发现指标，含 `total`、`builtin_count`、`custom_count`、`discovered_count`、`last_value`、`last_seen_at`；内置 4 指标按需延迟物化，读取请以此接口为准） |
| 新增自定义指标 | `POST` | `/api/devices/{device_id}/metrics` | `admin` | `DeviceMetricCreateRequest` → `DeviceMetricItem` (`201`，内置重名/已存在/并发冲突/超 24 上限返 `409`，非法键/原型键/NUL/`min>=max` 返 `422`，写 `audit_logs`) |
| 编辑指标配置 | `PATCH` | `/api/devices/{device_id}/metrics/{metric_key}` | `admin` | `DeviceMetricUpdateRequest` → `DeviceMetricItem`（内置核心指标 `temperature`/`vibration`/`current` 仅支持上限阈值，传非空 `min_threshold` 返 `422`；内置阈值与 `PATCH /api/devices/{device_id}` 双向原子同步；`discovered` 指标完善配置后升级为 `custom`；变更前后写入 `audit_logs`） |
| 删除扩展指标 | `DELETE` | `/api/devices/{device_id}/metrics/{metric_key}` | `admin` | — → `DeviceMetricDeleteResponse`（禁止删除内置 4 核心指标返 `409 Conflict`；写 `audit_logs`） |

### 8.2 统一入库与遥测返回扩展约定

- **`POST /api/ingest/http/{device_id}`** 与 **MQTT 订阅入库** 共用同一管线：
  - HTTP 单帧请求体上限 **`64 KiB`（65536 字节）**，超限返回 `413 PAYLOAD_TOO_LARGE`；单帧扩展键总数上限 **`128` 键**，超限返回 `422 VALIDATION_ERROR`；
  - 支持在 `extra` 对象或顶层未知键中携带任意合规有限数值指标（`int`/`float`，拒绝超大整数如 `10**310` 溢出、`4300+` 位超长 JSON 整数如 `10**4500` 触发 CPython `int_max_str_digits` `ValueError` 与 `NaN`/`Inf`，HTTP 端统一干净返回 `422 VALIDATION_ERROR` 零 `500`，MQTT 端同样安全拦截并返回受控校验错误；MQTT 核心字段同样严格拒绝 Python `bool`，自动过滤原型键 `__proto__`/`constructor`/`prototype` 与非法键名）；支持完整 4 核心字段、4 核心 + 扩展字段或纯自定义字段（空荷载或越界核心值仍返 `422`）；
  - 未知合法键在 `BEGIN IMMEDIATE` 写锁保护与 `24` 指标上限内原子自动发现为 `source="discovered"`，超过上限静默忽略防 DoS 刷表且零 `500`；
  - 扩展指标配置 `min_threshold` / `max_threshold` 后，入库越限时自动扣减设备健康分、标记 `is_anomaly=true`，并在 `alerts` 表按 `(device_id, f"custom_{metric_key}")` 原地去重生成/更新含中文指标名、数值、单位与阈值的告警。
- **`GET /api/devices/{device_id}/telemetry`** 与 **`telemetry-mcp.get_device_telemetry`**：每条 `TelemetryPoint` 完整返回已解析的 `extra: dict[str, float]`；
- **`telemetry-mcp.detect_device_anomaly`**：同步评估并透出扩展指标越限发现（`findings`）与中文摘要，且对纯自定义扩展指标设备（核心占位全 0）不产生假阳性 `rpm_drop` 误报，同时完整保留真实停机/失速设备的 `critical rpm_drop` 检测。

---

## 9. 仅管理员只读审计日志接口规范（PR #23）

> 面向底层只追加 `audit_logs` 表（具备 SQLite `BEFORE UPDATE / DELETE` 触发器防篡改保护）提供严格的只读、分页、多维筛选查询能力，并执行强制 RBAC 隔离与凭证二次脱敏兜底。

### 9.1 接口定义与权限矩阵

| 分组 | 方法 | 路径 | 角色要求 | 查询参数 → 响应体模型 |
| --- | --- | --- | --- | --- |
| 审计日志查询 | `GET` | `/api/audit-logs` | **`admin` 专属** | Query: `limit? (1..200, 默认 50)`, `offset? (0..100000, 默认 0)`, `server_name? (<=64)`, `tool_name? (<=128)`, `caller_agent? (<=64)`, `status? (<=32: success/error/blocked)`, `keyword? (<=128)` → `AuditLogListResponse` |

- **RBAC 红线**：与 `GET /api/users` 权限规范完全一致——开启鉴权时未登录返回 `401 UNAUTHORIZED`，`operator` 与 `viewer` 调用返回 `403 FORBIDDEN`，仅 `admin`（或未开启鉴权的匿名兼容模式）允许访问。
- **排序、分页与参数校验**：按 `created_at DESC, id DESC` 倒序返回，支持 `limit`（1..200）与 `offset`（0..100000）边界校验；`status` 严格采用 fail-closed 枚举校验（仅允许 `success` / `error` / `blocked`，忽略大小写与首尾空白，传入非法枚举值返 `422 VALIDATION_ERROR`）；所有字符串筛选参数（`server_name` / `tool_name` / `caller_agent` / `status` / `keyword`）均严格拒绝 `\x00` NUL 字节并返 `422 VALIDATION_ERROR`。

### 9.2 响应模型与统计口径

- `AuditLogItem`（严格只读，与 `AuditLog` ORM 真实列 1:1 映射衍生）：
  - `id`、`trace_id`、`caller_agent`、`server_name`、`tool_name`、`args_summary`（脱敏后的 `arguments_json`）、`status`（`success` / `error` / `blocked`，由 `ok` 与 `error_message` 拦截特征确定性派生）、`result_summary`、`error_message`、`latency_ms`、`created_at`。
- `AuditLogListResponse`：
  - `items`: 当前页脱敏后的 `AuditLogItem` 列表；
  - `total`: 符合当前全部过滤条件（含 `status`）的总条数；
  - `limit` / `offset`: 回显分页参数；
  - `available_servers`: 全表去重升序 `server_name` 列表（供前端筛选下拉使用）；
  - `available_agents`: 全表去重升序 `caller_agent` 列表（供前端筛选下拉使用）；
  - `status_counts`: `{"success": int, "error": int, "blocked": int}`，统计口径为**当前非 `status` 过滤条件（`server_name` / `tool_name` / `caller_agent` / `keyword`）命中的各状态记录数**（无过滤条件时等价于全表状态分布，便于前端状态筛选 Tab 展示实时角标）。

### 9.3 安全防护约定

- **零 SQL 注入子串检索**：`keyword` 对 `tool_name`、`arguments_json`（`args_summary`）、`error_message`、`caller_agent`、`server_name`、`trace_id` 做大小写不敏感子串过滤，严格使用 SQLAlchemy 参数化 `LIKE ... ESCAPE '\'` 并对 `%`、`_`、`\` 通配符转义。
- **凭证二次脱敏兜底**：返回每条 `AuditLogItem` 前，对 `args_summary`、`result_summary`、`error_message` 强制经过 JSON 敏感键（支持含转义引号 `\"` 的字符串值）及 `redact_secret(...)` 全形态脱敏规则（覆盖 `Bearer <token>`、`Basic <base64>`、大小写 `sk-...`/`SK-...`、`indops_...`、URL 嵌入式凭证 `https://user:pass@host`、以及 `api_key`/`auth_token`/`ingest_token`/`password`/`token`/`X-Device-Token` 等键值/请求头形态），确保历史或未来任意审计日志绝不回显明文密钥或设备 Token。
