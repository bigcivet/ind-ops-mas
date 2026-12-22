# MCP 工具与安全护栏契约规范（MCP Tools Spec）

> 对应代码实现：[mcp_tools.py](../../src/ind_ops_mas/contracts/mcp_tools.py)
> 适用分支：`feat/mqtt-mcp`（MCP Server 实现）、`feat/multi-agent`（MCP Client 与编排调用）

## 1. 统一响应信封 `McpToolEnvelope[T]`

所有 3 个 MCP Server 的全部工具调用必须返回统一信封结构：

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

### 2.2 `knowledge-mcp`（只读 RAG）

| 工具名 | 入参模型 | 出参模型 | 说明 |
| --- | --- | --- | --- |
| `search_sop_docs` | `SearchSopDocsInput` | `SearchSopDocsOutput` | 检索维护手册与 SOP 知识片段 |

`SopDocChunk` 单条结果**强制包含出处引用字段**：
- `doc_name`：SOP 文档名
- `section`：章节标题
- `score`：相关性得分（`0.0 ~ 1.0`）
- `excerpt`：命中原文摘录

### 2.3 `workorder-mcp`（读写权限隔离）

#### 只读工具
- `list_workorders`：`ListWorkordersInput` -> `ListWorkordersOutput`
- `get_workorder_detail`：`GetWorkorderDetailInput` -> `WorkorderDetail`

#### 受控写工具（强制 Human-in-the-Loop 人工审批）
- `draft_workorder`：`DraftWorkorderInput` -> `PendingApprovalResult`
- `request_status_change`：`RequestStatusChangeInput` -> `PendingApprovalResult`
- `request_shutdown_advice`：`RequestShutdownAdviceInput` -> `PendingApprovalResult`

**不可绕过红线约束（`PendingApprovalResult`）**：
- `status: Literal["pending_approval"]`（禁止直接返回 `approved` 或 `in_progress`）
- `requires_human_approval: Literal[True]`（禁止设置为 `False`）
- `approval_id: str`（对应写入 `approval_requests` 表的审批单号）
- `action_type`: `draft_workorder` / `request_status_change` / `request_shutdown_advice`
- `target_id: str`、`summary: str`、`created_at: datetime`

## 3. 只读 SQL 安全护栏（`validate_readonly_sql`）

任何通过只读 SQL 通道查询本地 SQLite 的工具必须先经过 `validate_readonly_sql(sql: str, max_limit: int = 50) -> str` 校验：

1. **语句白名单**：仅允许单条 `SELECT` 或 `WITH` 开头语句，拒绝空字符串与注释（`--`、`/*`、`*/`）。
2. **多语句拦截**：允许至多一个末尾分号并自动剥离，语句内部出现任何分号即抛出 `SqlGuardrailError`。
3. **写操作与危险指令黑名单**：通过词边界正则拦截 `INSERT`、`UPDATE`、`DELETE`、`DROP`、`ALTER`、`CREATE`、`REPLACE`、`ATTACH`、`DETACH`、`PRAGMA`、`VACUUM`、`REINDEX`、`TRIGGER`、`EXEC`、`EXECUTE`、`LOAD_EXTENSION`（不会误杀 `created_at` / `updated_at` 等正常列名）。
4. **行数硬上限**：缺失外层 `LIMIT` 时自动追加 `LIMIT 50`；外层 `LIMIT > 50` 时强制改写为 `LIMIT 50`；非法/非正数 `LIMIT` 直接报错拦截。
