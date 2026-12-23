# MCP 工具与安全护栏契约规范（MCP Tools Spec）

> 对应代码实现：[mcp_tools.py](../../src/ind_ops_mas/contracts/mcp_tools.py)
> 适用分支：`feat/mqtt-mcp`（MCP Server 实现）、`feat/multi-agent`（MCP Client 与编排调用）

## 1. 统一响应信封 `McpToolEnvelope[T]`

所有 3 个 MCP Server 的全部工具调用必须返回统一信封结构（配置 `extra="forbid", allow_inf_nan=False`）：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `ok` | `bool` | 必填 | 工具是否成功执行 |
| `tool` | `str` | 长度 `1..64` | 工具名称 |
| `data` | `T \| null` | 可选 | 业务载荷对象（`ok=true` 时返回） |
| `error` | `str \| null` | 一致性校验 | `ok=true` 时必须为 `null`；`ok=false` 时必须为非空错误描述 |
| `latency_ms` | `float` | `>= 0.0` | 工具执行耗时（毫秒） |

## 2. 三个标准 MCP Server 与权限隔离

### 2.1 `telemetry-mcp`（只读）

| 工具名 | 入参模型 | 出参模型 | 说明 |
| --- | --- | --- | --- |
| `list_devices` | `ListDevicesInput` | `ListDevicesOutput` | 按产线/状态查询设备台账（`limit <= 50`） |
| `get_device_telemetry` | `GetDeviceTelemetryInput` | `GetDeviceTelemetryOutput` | 获取指定设备近期遥测点（支持仅筛选异常） |
| `detect_device_anomaly` | `DetectDeviceAnomalyInput` | `DetectDeviceAnomalyOutput` | 结合设备阈值分析滑动窗口异常指标与健康度 |
| `list_active_alerts` | `ListActiveAlertsInput` | `ListActiveAlertsOutput` | 查询未关闭设备告警列表 |

### 2.2 `knowledge-mcp`（只读 RAG + 三级作用域检索）

| 工具名 | 入参模型 | 出参模型 | 说明 |
| --- | --- | --- | --- |
| `search_sop_docs` | `SearchSopDocsInput` | `SearchSopDocsOutput` | 检索维护手册与 SOP 知识片段（支持内置手册与 SQLite 动态手册 0 秒热重载） |

`SearchSopDocsInput` 入参字段（完全向后兼容）：
- `query`：必填检索关键词（`1..500`）
- `top_k`：返回条数（`1..10`，默认 `3`）
- `device_type`：可选设备机型过滤/加权
- `device_id`：可选设备 ID（PR #13 新增；传入后自动补齐台账中的 `device_type`/`line_id`，并解锁该设备专属手册）
- `line_id`：可选产线 ID（PR #13 新增；用于匹配产线级手册并硬过滤其他产线手册）

**三级作用域严格防串台与优先级加权规则**：
- `device`：仅当传入匹配的 `device_id` 时参与候选（A 设备专属手册绝不会被 B 设备或无设备上下文检出），优先级权重最高；
- `line` / `device_type`：当传入对应 `line_id` / `device_type` 时硬过滤其他产线/机型手册，优先级次之；
- `global`（含内置预置手册 `data/sop_docs/*.md`）：始终作为全厂通用兜底候选。

`SopDocChunk` 单条结果**强制包含出处引用字段**并附带作用域元数据：
- `doc_name`：SOP 文档名 / 标题
- `section`：章节标题
- `score`：相关性得分（`0.0 ~ 1.0`）
- `excerpt`：命中原文摘录
- `doc_id`：文档唯一 ID（内置为 `builtin:<filename>`，自定义为 `sop-<10位hex>`）
- `scope_type`：作用域类型（`device` / `device_type` / `line` / `global`）
- `scope_label`：中文作用域标签（如 `设备专属 · cnc-01`、`产线专属 · line-a`、`全厂通用`）
- `is_builtin`：是否为内置只读手册

### 2.3 `workorder-mcp`（读写权限隔离）

#### 只读工具
- `list_workorders`：`ListWorkordersInput` -> `ListWorkordersOutput`
- `get_workorder_detail`：`GetWorkorderDetailInput` -> `WorkorderDetail`

#### 受控写工具（强制 Human-in-the-Loop 人工审批）
- `draft_workorder`：`DraftWorkorderInput` -> `PendingApprovalResult`
- `request_status_change`：`RequestStatusChangeInput` -> `PendingApprovalResult`
- `request_shutdown_advice`：`RequestShutdownAdviceInput` -> `PendingApprovalResult`

**不可绕过红线约束（`PendingApprovalResult`）**：
- 模型配置 `ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)`：实例化后**不可原地修改**字段，且自动拒绝纯空白 `approval_id`、`target_id`、`summary`。
- `status: Literal["pending_approval"]`（禁止直接返回 `approved` 或 `in_progress`）
- `requires_human_approval: Literal[True]`（禁止设置为 `False`）
- `approval_id: str`（对应写入 `approval_requests` 表的审批单号）
- `action_type`: `draft_workorder` / `request_status_change` / `request_shutdown_advice`
- **`target_id` 唯一冻结语义**：
  - `draft_workorder`：新创建的草稿工单 ID（`workorder_id`，如 `"wo-001"`，写入 `workorders` 表且 `status="pending_approval"`，`payload_json` 保存完整草稿字段）；
  - `request_status_change`：待变更状态的已有工单 ID（`workorder_id`，如 `"wo-001"`）；
  - `request_shutdown_advice`：建议停机的设备 ID（`device_id`，如 `"cnc-01"`）。

## 3. 只读 SQL 安全护栏（`validate_readonly_sql`）

任何通过只读 SQL 通道查询本地 SQLite 的工具必须先经过 `validate_readonly_sql(sql: str, max_limit: int = 50) -> str` 校验：

1. **严格参数类型**：`max_limit` 必须为 `1..50` 的严格 `int`，显式拒绝 `bool`（防止 `max_limit=True` 绕过）。
2. **词法与括号深度扫描**：单遍扫描并安全掩码单引号字符串字面量（正确处理 `''` 转义）及合法引号标识符，避免误杀合法运维查询字面量（如 `WHERE message LIKE '%limit%'`、`'%update%'`、`'%replace bearing%'`、`name = 'cnc--01'`、`name = 'a;b'`）；同时拦截任何未闭合引号/括号及带引号的 SQLite 系统元数据/PRAGMA 标识符。
3. **禁止注释与多语句**：对非字面量部分严格拦截 `--`、`/*`、`*/` 注释；允许至多一个末尾分号并剥离，语句内部任何分号抛出 `SqlGuardrailError`。
4. **白名单与扩展黑名单**：仅允许单条 `SELECT` 或 `WITH` 语句；拦截 `INSERT`、`UPDATE`、`DELETE`、`DROP`、`ALTER`、`CREATE`、`REPLACE`、`ATTACH`、`DETACH`、`PRAGMA`、`VACUUM`、`REINDEX`、`TRIGGER`、`EXEC`、`EXECUTE`、`LOAD_EXTENSION`、`RECURSIVE`、`EXPLAIN`、`ANALYZE`、`SAVEPOINT`、`BEGIN`、`COMMIT`、`ROLLBACK`、`ZEROBLOB`、`RANDOMBLOB`，拦截所有表值 PRAGMA 函数（`\bPRAGMA_[A-Z0-9_]+\b`）及 SQLite 元数据表（`\bSQLITE_(MASTER|SCHEMA|TEMP_MASTER|TEMP_SCHEMA)\b`），并在词法层与 SQLite `set_authorizer` 双层封禁全部凭据与配置敏感表/列（`users`、`user_sessions`、`llm_runtime_configs`、`custom_mcp_servers`、`devices.ingest_token`、`api_key_encrypted`、`auth_token_encrypted`、`api_key_mask`、`auth_token_mask`）。
5. **括号深度 0 层外层 `LIMIT` 校验**：仅允许括号深度 0 层的纯正整数字面量 `LIMIT n [OFFSET k]`；拒绝 `LIMIT (100)`、`LIMIT 80 OFFSET (0)`、`LIMIT 1, 100`、`LIMIT -1`、`LIMIT 0` 及表达式/多外层 `LIMIT`；无外层 `LIMIT` 时自动追加 `LIMIT {max_limit}`，超出 `max_limit` 时强制收紧为 `LIMIT {max_limit}`（保留合法整数 `OFFSET k`）。

## 4. 外部 MCP Server 代理与 HITL 安全边界（PR #15）

- `McpToolGateway` 统一管理 3 个内置标准服务（`telemetry-mcp`、`knowledge-mcp`、`workorder-mcp`）与数据库中注册的外部自定义 MCP Server（`custom_mcp_servers`）。
- 外部 MCP Server 通过 JSON-RPC 2.0（支持 Streamable HTTP / HTTP JSON-RPC / SSE 响应帧）执行 `initialize` + `tools/list` 探活与工具发现，以及 `tools/call` 代理调用；全部出站请求均受 SSRF 防护、禁止重定向、超时上限（`<= 10s`）与响应体上限（`<= 1 MB`）保护。
- 当外部 MCP Server 的 `permission_mode="hitl_write"` 时，`McpToolGateway.call_external_tool(...)` 严格拦截直连执行，强制写入 `approval_requests`（`action_type="external_mcp_write"`）并返回冻结的 `PendingApprovalResult(status="pending_approval", requires_human_approval=True)`；只有经人工在审批工作台批准后方可执行并记录完整 `audit_logs`。
