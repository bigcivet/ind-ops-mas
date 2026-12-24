# 数据库 Schema 契约规范（Database Spec）

> 对应代码实现：[models.py](../../src/ind_ops_mas/db/models.py)、[session.py](../../src/ind_ops_mas/db/session.py)、[seed.py](../../src/ind_ops_mas/db/seed.py)
> 适用范围：阶段 2 全部分支（`feat/mqtt-mcp`、`feat/multi-agent`、`feat/web-ui`）共享同一套 SQLAlchemy 2.0 表结构与本地 SQLite 数据库。

## 1. 设计原则

- **零外部重型依赖**：基于 SQLAlchemy 2.0 声明式模型，默认对接本地 SQLite（`sqlite:///./data/runtime/ind_ops_mas.db`），连接建立时自动执行 `PRAGMA foreign_keys=ON`。
- **统一 UTC 时间类型（`UTCDateTime`）**：所有时间字段均使用自定义 `UTCDateTime(TypeDecorator)`，确保 SQLite 读写往返始终返回 timezone-aware UTC `datetime`。
- **强约束护栏下沉至数据库层**：状态/类型枚举、审批决策一致性、`total_latency_ms >= 0`、`latency_ms >= 0` 以及多智能体步数上限（`max_steps <= 6`、`step_count <= max_steps`）均配置 `CHECK` 约束；`audit_logs` 配置 SQLite `BEFORE UPDATE` / `BEFORE DELETE` 防篡改只追加触发器。
- **幂等建表与种子写入**：`init_db(db_url)` 自动创建父目录、全部 7 张表及 `audit_logs` 触发器；`seed_sample_devices(session)` 重复调用安全，默认写入 2 条产线（`line-a`、`line-b`）共 6 台典型工业设备。

## 2. 表关系总览（ER）

```mermaid
erDiagram
    devices ||--o{ telemetry_records : "publishes"
    devices ||--o{ alerts : "triggers"
    devices ||--o{ workorders : "targets"
    alerts ||--o{ workorders : "links_optional"
    agent_runs ||--o{ approval_requests : "links_optional"
```

独立横切审计表：`audit_logs`（MCP/审批全链路只追加审计日志）。

## 3. 核心表定义（共 7 张表）

### 3.1 `devices`（设备台账）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `device_id` | `VARCHAR(64)` | PK | 设备唯一标识，如 `cnc-01` |
| `name` | `VARCHAR(128)` | NOT NULL | 设备中文/工程名称 |
| `line_id` | `VARCHAR(64)` | NOT NULL, INDEX | 所属产线，如 `line-a` |
| `device_type` | `VARCHAR(64)` | NOT NULL | 设备类型，如 `cnc_machine`、`hydraulic_pump` |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK | `running` / `idle` / `warning` / `fault` / `maintenance` / `offline` |
| `temp_threshold` | `FLOAT` | NOT NULL, DEFAULT 80.0 | 温度告警阈值（°C） |
| `vibration_threshold` | `FLOAT` | NOT NULL, DEFAULT 7.5 | 振动告警阈值（mm/s RMS） |
| `current_threshold` | `FLOAT` | NOT NULL, DEFAULT 45.0 | 电流告警阈值（A） |
| `created_at` | `UTCDateTime` | NOT NULL | 创建时间（UTC） |
| `updated_at` | `UTCDateTime` | NOT NULL | 最近更新时间（UTC） |

### 3.2 `telemetry_records`（遥测时序记录）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | PK, AUTOINCREMENT | 自增主键 |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), NOT NULL, INDEX | 设备 ID |
| `ts` | `UTCDateTime` | NOT NULL, INDEX | 采样时间戳（UTC），联合索引 `ix_telemetry_device_ts(device_id, ts)` |
| `temperature` | `FLOAT` | NOT NULL | 温度（°C） |
| `vibration` | `FLOAT` | NOT NULL | 振动（mm/s RMS） |
| `current` | `FLOAT` | NOT NULL | 电流（A） |
| `rpm` | `FLOAT` | NOT NULL | 转速（RPM） |
| `health_score` | `FLOAT` | NOT NULL, CHECK `[0, 100]` | 设备健康度评分 |
| `is_anomaly` | `BOOLEAN` | NOT NULL, INDEX | 是否为异常采样点 |

### 3.3 `alerts`（设备告警）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `alert_id` | `VARCHAR(64)` | PK | 告警唯一 ID |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), NOT NULL, INDEX | 设备 ID |
| `line_id` | `VARCHAR(64)` | NOT NULL, INDEX | 产线 ID |
| `severity` | `VARCHAR(16)` | NOT NULL, CHECK, INDEX | `info` / `warning` / `critical` |
| `category` | `VARCHAR(64)` | NOT NULL | 告警类别，如 `over_temperature`、`high_vibration` |
| `message` | `TEXT` | NOT NULL | 告警详情描述 |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `open` / `acknowledged` / `resolved` |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 触发时间（UTC） |
| `resolved_at` | `UTCDateTime` | NULLABLE | 关闭/恢复时间（UTC） |

### 3.4 `workorders`（运维工单）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `workorder_id` | `VARCHAR(64)` | PK | 工单唯一 ID |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), NOT NULL, INDEX | 关联设备 ID |
| `alert_id` | `VARCHAR(64)` | FK -> `alerts.alert_id` (SET NULL), NULLABLE, INDEX | 关联告警 ID（可选） |
| `title` | `VARCHAR(200)` | NOT NULL | 工单标题 |
| `description` | `TEXT` | NOT NULL | 故障排查/维修内容说明 |
| `priority` | `VARCHAR(16)` | NOT NULL, CHECK | `low` / `medium` / `high` / `urgent` |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `pending_approval` / `approved` / `in_progress` / `resolved` / `rejected` |
| `created_by_agent` | `VARCHAR(64)` | NOT NULL | 发起智能体角色（如 `operations`） |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 创建时间（UTC） |
| `updated_at` | `UTCDateTime` | NOT NULL | 最近更新时间（UTC） |

### 3.5 `approval_requests`（Human-in-the-Loop 人工审批队列）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `approval_id` | `VARCHAR(64)` | PK | 审批请求唯一 ID |
| `run_id` | `VARCHAR(64)` | FK -> `agent_runs.run_id` (SET NULL), NULLABLE, INDEX | 关联的多智能体协同运行 ID（可选） |
| `action_type` | `VARCHAR(64)` | NOT NULL, CHECK | `draft_workorder` / `request_status_change` / `request_shutdown_advice` |
| `target_id` | `VARCHAR(64)` | NOT NULL, INDEX | 目标对象 ID（见下方冻结语义） |
| `caller_agent` | `VARCHAR(64)` | NOT NULL | 调用方智能体角色 |
| `tool_name` | `VARCHAR(64)` | NOT NULL | 触发审批的 MCP 写工具名 |
| `payload_json` | `TEXT` | NOT NULL | 原始结构化参数 JSON |
| `summary` | `TEXT` | NOT NULL | 面向运维人员的可读审批摘要 |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `pending` / `approved` / `rejected` |
| `reviewer` | `VARCHAR(64)` | NULLABLE, CHECK 一致性 | 审批人姓名/工号 |
| `review_comment` | `TEXT` | NULLABLE | 审批意见 |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 提交时间（UTC） |
| `decided_at` | `UTCDateTime` | NULLABLE, CHECK 一致性 | 审批完成时间（UTC） |

- **审批状态与审批人/决策时间一致性 CHECK**：
  - `status = 'pending'` 时必须满足 `reviewer IS NULL AND decided_at IS NULL`；
  - `status IN ('approved', 'rejected')` 时必须满足 `reviewer IS NOT NULL AND length(trim(reviewer)) > 0 AND decided_at IS NOT NULL`。
- **`target_id` 唯一冻结语义**（全局统一）：
  - `action_type == "draft_workorder"`：`target_id` 为新创建的草稿工单 ID（`workorder_id`，如 `"wo-001"`，同步写入 `workorders` 表且 `status="pending_approval"`；完整草稿字段保存在 `payload_json` 中）；
  - `action_type == "request_status_change"`：`target_id` 为待变更状态的已有工单 ID（`workorder_id`，如 `"wo-001"`）；
  - `action_type == "request_shutdown_advice"`：`target_id` 为建议停机的设备 ID（`device_id`，如 `"cnc-01"`）。

### 3.6 `audit_logs`（全链路只追加审计日志）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | PK, AUTOINCREMENT | 自增主键 |
| `trace_id` | `VARCHAR(64)` | NOT NULL, INDEX | 关联单次协同运行或审批的追踪 ID |
| `server_name` | `VARCHAR(64)` | NOT NULL, INDEX, CHECK 非空白 | 来源 MCP Server 名（如 `telemetry-mcp`）或 `approval-api` |
| `caller_agent` | `VARCHAR(64)` | NOT NULL | 调用者（智能体角色或人工审批人） |
| `tool_name` | `VARCHAR(64)` | NOT NULL, INDEX | 被调用的 MCP 工具或审批动作名 |
| `arguments_json` | `TEXT` | NOT NULL | 入参 JSON 序列化文本 |
| `ok` | `BOOLEAN` | NOT NULL | 是否执行成功 |
| `error_message` | `TEXT` | NULLABLE | 失败错误信息 |
| `latency_ms` | `FLOAT` | NOT NULL, CHECK `>= 0.0` | 执行耗时（毫秒） |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 记录时间（UTC） |

- **只追加防篡改触发器**：`init_db` 在 SQLite 中自动创建 `trg_audit_logs_no_update`（`BEFORE UPDATE`）与 `trg_audit_logs_no_delete`（`BEFORE DELETE`），任何原地修改或删除审计日志的操作都会触发 `RAISE(ABORT, 'audit_logs is append-only')`。

### 3.7 `agent_runs`（多智能体协同运行轨迹）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `run_id` | `VARCHAR(64)` | PK | 单次协同运行唯一 ID |
| `query` | `TEXT` | NOT NULL | 用户运维查询/指令 |
| `mode` | `VARCHAR(32)` | NOT NULL, CHECK | `multi_agent` / `single_agent` / `offline_rule` |
| `step_count` | `INTEGER` | NOT NULL, CHECK `0 <= step_count <= max_steps` | 实际执行步数 |
| `max_steps` | `INTEGER` | NOT NULL, CHECK `1 <= max_steps <= 6` | 本次运行步数上限（硬上限 6） |
| `offline_fallback` | `BOOLEAN` | NOT NULL | 是否触发离线规则兜底 |
| `route_json` | `TEXT` | NOT NULL | `list[AgentStepTrace]` JSON 轨迹 |
| `citations_json` | `TEXT` | NOT NULL, DEFAULT `'[]'` | `list[SopDocChunk]` JSON 出处引用 |
| `pending_approvals_json` | `TEXT` | NOT NULL, DEFAULT `'[]'` | `list[PendingApprovalResult]` JSON 待审批列表 |
| `final_answer` | `TEXT` | NOT NULL | 最终汇总运维结论 |
| `total_latency_ms` | `FLOAT` | NOT NULL, CHECK `>= 0.0` | 全链路总耗时（毫秒） |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 运行创建时间（UTC） |

## 4. 初始化与种子数据约定

```python
from ind_ops_mas.db import get_session_factory, init_db, seed_sample_devices

engine = init_db("sqlite:///./data/runtime/ind_ops_mas.db")
SessionLocal = get_session_factory(engine)
with SessionLocal() as session:
    devices = seed_sample_devices(session)
```

默认种子设备台账包含 `cnc-01`、`pump-01`、`motor-01`（产线 `line-a`）与 `comp-01`、`robot-01`、`conveyor-01`（产线 `line-b`）。


---

## 5. 扩展表与向后兼容平滑迁移（PR #11）

### 5.1 `devices` 表新增扩展列（自动迁移补齐）

`init_db()` 在建表后自动检查 SQLite `PRAGMA table_info(devices)`，幂等执行 `ALTER TABLE devices ADD COLUMN ...` 并安全回填缺失的 `ingest_token`、`mqtt_topic` 与 `production_lines` 记录，不损坏已有历史数据：

| 字段 | 类型 | 约束 / 默认值 | 说明 |
| --- | --- | --- | --- |
| `protocol` | `VARCHAR(16)` | NOT NULL, DEFAULT `'mqtt'`, CHECK `('mqtt', 'http')` | 遥测接入协议 |
| `ingest_token` | `VARCHAR(128)` | NOT NULL, 运行时随机生成 | HTTP Push 恒定时间校验凭据（不在列表接口泄露） |
| `mqtt_topic` | `VARCHAR(256)` | NOT NULL, 默认 `factory/{line_id}/{device_id}/telemetry` | 设备 MQTT 遥测主题 |
| `simulator_enabled` | `BOOLEAN` | NOT NULL, DEFAULT `1` | 是否由内置模拟器生成数据（真实外部硬件设为 `0`） |
| `rpm_min_threshold` | `FLOAT` | NULLABLE | 设备级转速下限阈值（为空时回退至设备类型默认下限） |
| `rpm_max_threshold` | `FLOAT` | NULLABLE | 设备级转速上限阈值（超速告警） |

### 5.2 `production_lines`（产线台账）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `line_id` | `VARCHAR(64)` | PK | 产线唯一 ID（如 `line-a`、`line-b`） |
| `name` | `VARCHAR(128)` | NOT NULL | 产线名称 |
| `description` | `TEXT` | NOT NULL, DEFAULT `''` | 产线职责描述 |
| `location` | `VARCHAR(128)` | NOT NULL, DEFAULT `''` | 车间位置 |
| `created_at` | `UTCDateTime` | NOT NULL | 创建时间（UTC） |

### 5.3 `users` 与 `user_sessions`（轻量账号与会话表）

- `users`：`user_id` (PK)、`username` (UNIQUE, INDEX)、`display_name`、`role` (CHECK `admin`/`operator`/`viewer`)、`password_hash` (`hashlib.scrypt` 随机盐，绝不存明文)、`is_active`、`created_at`。
- `user_sessions`：`token_hash` (PK, 仅存会话 Token 的 SHA-256 哈希)、`user_id` (FK -> `users.user_id` CASCADE, INDEX)、`created_at`、`expires_at` (INDEX)、`revoked`。
- 仅当 `users` 表为空时幂等写入本地演示账号（`admin`/`operator`/`viewer`，支持环境变量覆盖初始密码）。

---

## 6. 动态 SOP 维修手册知识库扩展表（PR #13）

> `init_db()` 幂等创建 `sop_documents` 与 `sop_chunks` 两张表，对既有 SQLite 数据库实现零数据丢失自动迁移；内置预置手册仍保留在 `data/sop_docs/*.md` 只读加载。

### 6.1 `sop_documents`（动态维修手册元数据与全文表）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `doc_id` | `VARCHAR(64)` | PK | 文档唯一标识（`sop-<10位hex>`） |
| `title` | `VARCHAR(200)` | NOT NULL | 手册标题（2..200 字符） |
| `filename` | `VARCHAR(255)` | NOT NULL | 安全清洗后的原始文件名（绝不含路径穿越字符） |
| `file_format` | `VARCHAR(16)` | NOT NULL, CHECK | `pdf` / `docx` / `md` / `txt` |
| `scope_type` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `device` / `device_type` / `line` / `global` |
| `device_id` | `VARCHAR(64)` | NULLABLE, INDEX | `scope_type='device'` 时必填且校验存在于 `devices` |
| `device_type` | `VARCHAR(64)` | NULLABLE, INDEX | `scope_type='device_type'` 时必填 |
| `line_id` | `VARCHAR(64)` | NULLABLE, INDEX | `scope_type='line'` 时必填且校验存在于 `production_lines` |
| `description` | `TEXT` | NOT NULL, DEFAULT `''` | 手册备注说明 |
| `content_text` | `TEXT` | NOT NULL | 解析归一化后的全文（供在线预览与重切片） |
| `chunk_count` | `INTEGER` | NOT NULL, CHECK `>= 0` | 切片总数 |
| `char_count` | `INTEGER` | NOT NULL, CHECK `>= 0` | 正文字符数 |
| `is_active` | `BOOLEAN` | NOT NULL, DEFAULT `1`, INDEX | 是否参与 RAG 检索（停用后 0 秒退出索引） |
| `uploaded_by` | `VARCHAR(64)` | NOT NULL, DEFAULT `'system'` | 上传/创建用户名 |
| `created_at` | `UTCDateTime` | NOT NULL, INDEX | 创建时间（UTC） |
| `updated_at` | `UTCDateTime` | NOT NULL | 最近更新时间（UTC） |

### 6.2 `sop_chunks`（手册结构化切片表）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `chunk_id` | `VARCHAR(96)` | PK | 切片 ID（如 `<doc_id>#c01`） |
| `doc_id` | `VARCHAR(64)` | FK -> `sop_documents.doc_id` (CASCADE), NOT NULL, INDEX | 所属文档 ID（删除文档自动级联清理） |
| `chunk_index` | `INTEGER` | NOT NULL, CHECK `>= 0` | 顺序索引，联合索引 `ix_sop_chunks_doc_idx(doc_id, chunk_index)` |
| `section_title` | `VARCHAR(200)` | NOT NULL | 所属章节/页码标题 |
| `content` | `TEXT` | NOT NULL | 切片正文内容 |
| `keywords` | `TEXT` | NOT NULL, DEFAULT `''` | 逗号分隔的故障码与中英文关键词 |
| `char_count` | `INTEGER` | NOT NULL, CHECK `>= 0` | 切片字符长度 |

---

## 7. 开放扩展中心加密配置表（PR #15）

> `init_db()` 幂等创建 `custom_mcp_servers` 与 `llm_runtime_configs` 两张表，并无损升级既有 SQLite 库中 `approval_requests` 的 `action_type` CHECK 约束以支持 `external_mcp_write`。两张敏感配置表及其凭证列均已被 `validate_readonly_sql` 与 SQLite `set_authorizer` 双层封禁，严禁通过只读 SQL 通道拖库。

### 7.1 `custom_mcp_servers`（自定义外部 MCP Server 注册表）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `server_name` | `VARCHAR(64)` | PK | 服务唯一标识（正则 `^[a-z0-9][a-z0-9_-]{1,63}$`，禁止与内置 3 个服务重名） |
| `display_name` | `VARCHAR(120)` | NOT NULL | 展示名称（2..120 字符） |
| `description` | `TEXT` | NOT NULL, DEFAULT `''` | 服务职责描述 |
| `transport` | `VARCHAR(32)` | NOT NULL, CHECK | `streamable_http` / `http_jsonrpc` / `sse` |
| `endpoint_url` | `VARCHAR(2048)` | NOT NULL | 经 SSRF 校验的外部 MCP 端点 URL |
| `permission_mode` | `VARCHAR(32)` | NOT NULL, CHECK | `read_only` / `hitl_write`（标注 `hitl_write` 强制走人工审批） |
| `auth_header_name` | `VARCHAR(64)` | NOT NULL, DEFAULT `'Authorization'` | 鉴权请求头名称 |
| `auth_token_encrypted` | `TEXT` | NULLABLE | 本地 Encrypt-then-MAC 加密存储的鉴权 Token（绝不存明文） |
| `auth_token_mask` | `VARCHAR(64)` | NOT NULL, DEFAULT `''` | 展示掩码（如 `••••9a1c`） |
| `enabled` | `BOOLEAN` | NOT NULL, DEFAULT `1`, INDEX | 热插拔启停状态 |
| `discovered_tools_json` | `TEXT` | NOT NULL, DEFAULT `'[]'` | 最近一次 `tools/list` 发现的工具列表 JSON 缓存 |
| `last_health_status` | `VARCHAR(32)` | NOT NULL, CHECK | `unknown` / `online` / `error` |
| `last_health_message` | `TEXT` | NOT NULL, DEFAULT `''` | 最近一次探活诊断消息 |
| `last_checked_at` | `UTCDateTime` | NULLABLE | 最近一次探活时间（UTC） |
| `created_by` | `VARCHAR(64)` | NOT NULL | 注册人用户名 |
| `created_at` / `updated_at` | `UTCDateTime` | NOT NULL | 创建与更新时间（UTC） |

### 7.2 `llm_runtime_configs`（大模型运行时热配置表）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `config_id` | `VARCHAR(32)` | PK | 固定单行标识 `"default"` |
| `provider` | `VARCHAR(32)` | NOT NULL, CHECK | `deepseek` / `qwen` / `openai` / `siliconflow` / `ollama` / `custom` |
| `base_url` | `VARCHAR(2048)` | NOT NULL | 经 SSRF 校验的 OpenAI 兼容 Base URL |
| `model` | `VARCHAR(128)` | NOT NULL | 模型标识 |
| `api_key_encrypted` | `TEXT` | NULLABLE | 本地 Encrypt-then-MAC 加密存储的 API Key（密钥源自 `IND_OPS_SECRET_KEY` 或自动生成的 `data/.local_key`，绝不入库） |
| `api_key_mask` | `VARCHAR(64)` | NOT NULL, DEFAULT `''` | 脱敏展示掩码（如 `sk-••••7f9a`） |
| `timeout_seconds` | `FLOAT` | NOT NULL, CHECK `[5.0, 120.0]` | 推理请求超时时间（秒） |
| `enabled` | `BOOLEAN` | NOT NULL, DEFAULT `1` | 启用状态（`False` 强制切换离线确定性规则模式） |
| `updated_by` / `updated_at` | `VARCHAR(64)` / `UTCDateTime` | NOT NULL | 最近更新人及时间（UTC） |

---

## 8. 维修工单执行闭环扩展列与无损迁移（PR #19）

> `init_db()` 在建表后自动检查 SQLite `PRAGMA table_info(workorders)`，幂等执行 `ALTER TABLE workorders ADD COLUMN ...` 并补齐 `ix_workorders_sop_doc_id` 索引，保持原有 `ck_workorders_status`（`pending_approval` / `approved` / `in_progress` / `resolved` / `rejected`）与只追加 `audit_logs` 触发器完好，对既有 SQLite 数据库实现零数据丢失平滑升级。

### 8.1 `workorders` 新增闭环字段

| 字段 | 类型 | 约束 / 默认值 | 说明 |
| --- | --- | --- | --- |
| `resolution_notes` | `TEXT` | NOT NULL, DEFAULT `''` | 完工实际处置说明 |
| `replaced_parts` | `VARCHAR(500)` | NOT NULL, DEFAULT `''` | 更换备件与物料记录 |
| `started_by` | `VARCHAR(64)` | NULLABLE | 接单开工操作人用户名（认证状态下强绑定当前用户） |
| `started_at` | `UTCDateTime` | NULLABLE | 接单开工时间（UTC） |
| `completed_by` | `VARCHAR(64)` | NULLABLE | 完工闭环操作人用户名（认证状态下强绑定当前用户） |
| `completed_at` | `UTCDateTime` | NULLABLE | 完工闭环时间（UTC） |
| `sop_doc_id` | `VARCHAR(64)` | FK -> `sop_documents.doc_id` (SET NULL), NULLABLE, INDEX | 若完工时勾选「沉淀为设备专属 SOP」，关联生成的 `sop_documents.doc_id` |

---

## 9. 自定义设备物模型扩展表与遥测扩展列（PR #21）

> `init_db()` 幂等创建 `device_metrics` 表并检查 SQLite `PRAGMA table_info(telemetry_records)` 自动执行 `ALTER TABLE telemetry_records ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'`，对既有历史数据库零数据丢失平滑迁移，且继续保留 `audit_logs` 防篡改触发器与既有 4 核心指标（`temperature`/`vibration`/`current`/`rpm`）100% 向后兼容。

### 9.1 `telemetry_records` 新增扩展列

| 字段 | 类型 | 约束 / 默认值 | 说明 |
| --- | --- | --- | --- |
| `extra_json` | `TEXT` | NOT NULL, DEFAULT `'{}'` | JSON 字典存储该帧采集的扩展数值指标（仅保留经校验的有限数值键，如 `{"oil_pressure": 18.6, "humidity": 52.0}`） |

### 9.2 `device_metrics`（设备物模型指标定义表）

| 字段 | 类型 | 约束 / 默认值 | 说明 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | PK, AUTOINCREMENT | 自增主键 |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), NOT NULL, INDEX | 关联设备 ID，复合唯一约束 `(device_id, metric_key)` 与排序索引 `ix_device_metrics_device_sort(device_id, sort_order)` |
| `metric_key` | `VARCHAR(48)` | NOT NULL, 唯一(同设备) | 指标唯一键，正则 `^[a-z][a-z0-9_]{1,47}$`，严禁原型键与保留字 |
| `display_name` | `VARCHAR(64)` | NOT NULL, CHECK 非空白 | 中文/展示名称（自动发现时优先匹配内置工业词典，如 `oil_pressure` → `液压油压`） |
| `unit` | `VARCHAR(24)` | NOT NULL, DEFAULT `''` | 计量单位（如 `MPa`、`%`、`V`、`kW`） |
| `min_threshold` | `FLOAT` | NULLABLE | 可选告警下限阈值（与 `max_threshold` 共存时满足 `min_threshold < max_threshold`） |
| `max_threshold` | `FLOAT` | NULLABLE | 可选告警上限阈值 |
| `precision` | `INTEGER` | NOT NULL, DEFAULT `1`, CHECK `[0, 3]` | 小数显示精度位数 |
| `visible` | `BOOLEAN` | NOT NULL, DEFAULT `1` | 前端曲线/监控卡片显隐开关（支持隐藏内置核心指标） |
| `source` | `VARCHAR(16)` | NOT NULL, CHECK `('builtin', 'custom', 'discovered')` | 指标来源：内置核心覆盖 / 管理员自定义 / 遥测推送自动发现 |
| `sort_order` | `INTEGER` | NOT NULL, DEFAULT `100` | 展示排序权重（内置核心默认 `10/20/30/40`） |
| `last_value` | `FLOAT` | NULLABLE | 最近一次采集数值快照 |
| `last_seen_at` | `UTCDateTime` | NULLABLE | 最近一次收到该指标数据的时间（UTC） |
| `created_at` / `updated_at` | `UTCDateTime` | NOT NULL | 创建与更新时间（UTC） |

> **内置 4 指标按需延迟物化与双向同步约定**：
> - `temperature`、`vibration`、`current`、`rpm` 四个内置核心指标采用**按需延迟物化**策略：在管理员首次通过 `PATCH /api/devices/{device_id}/metrics/{metric_key}` 修改显隐、展示名或阈值前，默认不向 `device_metrics` 插入冗余行，其生效阈值以 `devices` 表为准；完整物模型查询请以 `GET /api/devices/{device_id}/metrics`（或联合 `devices` 表）为准。
> - `temperature`、`vibration`、`current` 仅支持上限阈值（对应 `devices.temp_threshold`/`vibration_threshold`/`current_threshold`），不允许设置下限 `min_threshold`；`rpm` 支持 `min_threshold`（`rpm_min_threshold`）与 `max_threshold`（`rpm_max_threshold`）。
> - `PATCH /api/devices/{device_id}` 与 `PATCH /api/devices/{device_id}/metrics/{builtin}` 在同一 SQLite `BEGIN IMMEDIATE` 写事务内双向原子同步 `devices` 表与已物化的 `device_metrics` 内置行，杜绝双源漂移。
