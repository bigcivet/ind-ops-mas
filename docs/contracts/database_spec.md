# 数据库 Schema 契约规范（Database Spec）

> 对应代码实现：[models.py](../../src/ind_ops_mas/db/models.py)、[session.py](../../src/ind_ops_mas/db/session.py)、[seed.py](../../src/ind_ops_mas/db/seed.py)
> 适用范围：阶段 2 全部分支（`feat/mqtt-mcp`、`feat/multi-agent`、`feat/web-ui`）共享同一套 SQLAlchemy 2.0 表结构与本地 SQLite 数据库。

## 1. 设计原则

- **零外部重型依赖**：基于 SQLAlchemy 2.0 声明式模型，默认对接本地 SQLite（`sqlite:///./data/runtime/ind_ops_mas.db`），连接建立时自动执行 `PRAGMA foreign_keys=ON`。
- **强约束护栏下沉至数据库层**：状态枚举（`devices.status`、`alerts.severity/status`、`workorders.status/priority`、`approval_requests.status`）以及多智能体步数上限（`agent_runs.max_steps <= 6`、`step_count <= max_steps`）均配置 `CHECK` 约束。
- **幂等建表与种子写入**：`init_db(db_url)` 自动创建父目录与全部 7 张表；`seed_sample_devices(session)` 重复调用安全，默认写入 2 条产线（`line-a`、`line-b`）共 6 台典型工业设备。

## 2. 表关系总览（ER）

```mermaid
erDiagram
    devices ||--o{ telemetry_records : "publishes"
    devices ||--o{ alerts : "triggers"
    devices ||--o{ workorders : "targets"
    alerts ||--o{ workorders : "links_optional"
```

独立横切治理表：`approval_requests`（人工审批队列）、`audit_logs`（MCP/审批全链路审计日志）、`agent_runs`（多智能体协同运行轨迹）。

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
| `created_at` | `DATETIME(TZ)` | NOT NULL | 创建时间（UTC） |
| `updated_at` | `DATETIME(TZ)` | NOT NULL | 最近更新时间（UTC） |

### 3.2 `telemetry_records`（遥测时序记录）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | PK, AUTOINCREMENT | 自增主键 |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), INDEX | 设备 ID |
| `ts` | `DATETIME(TZ)` | NOT NULL, INDEX | 采样时间戳（UTC），联合索引 `(device_id, ts)` |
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
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), INDEX | 设备 ID |
| `line_id` | `VARCHAR(64)` | NOT NULL, INDEX | 产线 ID |
| `severity` | `VARCHAR(16)` | NOT NULL, CHECK, INDEX | `info` / `warning` / `critical` |
| `category` | `VARCHAR(64)` | NOT NULL | 告警类别，如 `over_temperature`、`high_vibration` |
| `message` | `TEXT` | NOT NULL | 告警详情描述 |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `open` / `acknowledged` / `resolved` |
| `created_at` | `DATETIME(TZ)` | NOT NULL, INDEX | 触发时间（UTC） |
| `resolved_at` | `DATETIME(TZ)` | NULLABLE | 关闭/恢复时间（UTC） |

### 3.4 `workorders`（运维工单）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `workorder_id` | `VARCHAR(64)` | PK | 工单唯一 ID |
| `device_id` | `VARCHAR(64)` | FK -> `devices.device_id` (CASCADE), INDEX | 关联设备 ID |
| `alert_id` | `VARCHAR(64)` | FK -> `alerts.alert_id` (SET NULL), NULLABLE | 关联告警 ID（可选） |
| `title` | `VARCHAR(200)` | NOT NULL | 工单标题 |
| `description` | `TEXT` | NOT NULL | 故障排查/维修内容说明 |
| `priority` | `VARCHAR(16)` | NOT NULL, CHECK | `low` / `medium` / `high` / `urgent` |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `pending_approval` / `approved` / `in_progress` / `resolved` / `rejected` |
| `created_by_agent` | `VARCHAR(64)` | NOT NULL | 发起智能体角色（如 `operations`） |
| `created_at` | `DATETIME(TZ)` | NOT NULL, INDEX | 创建时间（UTC） |
| `updated_at` | `DATETIME(TZ)` | NOT NULL | 最近更新时间（UTC） |

### 3.5 `approval_requests`（Human-in-the-Loop 人工审批队列）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `approval_id` | `VARCHAR(64)` | PK | 审批请求唯一 ID |
| `action_type` | `VARCHAR(64)` | NOT NULL | 动作类型：`draft_workorder` / `request_status_change` / `request_shutdown_advice` |
| `target_id` | `VARCHAR(64)` | NOT NULL, INDEX | 目标对象 ID（`device_id` 或 `workorder_id`） |
| `caller_agent` | `VARCHAR(64)` | NOT NULL | 调用方智能体角色 |
| `tool_name` | `VARCHAR(64)` | NOT NULL | 触发审批的 MCP 写工具名 |
| `payload_json` | `TEXT` | NOT NULL | 原始结构化参数 JSON |
| `summary` | `TEXT` | NOT NULL | 面向运维人员的可读审批摘要 |
| `status` | `VARCHAR(32)` | NOT NULL, CHECK, INDEX | `pending` / `approved` / `rejected` |
| `reviewer` | `VARCHAR(64)` | NULLABLE | 审批人姓名/工号 |
| `review_comment` | `TEXT` | NULLABLE | 审批意见 |
| `created_at` | `DATETIME(TZ)` | NOT NULL, INDEX | 提交时间（UTC） |
| `decided_at` | `DATETIME(TZ)` | NULLABLE | 审批完成时间（UTC） |

### 3.6 `audit_logs`（全链路工具与审批审计日志）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | PK, AUTOINCREMENT | 自增主键 |
| `trace_id` | `VARCHAR(64)` | NOT NULL, INDEX | 关联单次协同运行或审批的追踪 ID |
| `caller_agent` | `VARCHAR(64)` | NOT NULL | 调用者（智能体角色或人工审批人） |
| `tool_name` | `VARCHAR(64)` | NOT NULL, INDEX | 被调用的 MCP 工具或审批动作名 |
| `arguments_json` | `TEXT` | NOT NULL | 入参 JSON 序列化文本 |
| `ok` | `BOOLEAN` | NOT NULL | 是否执行成功 |
| `error_message` | `TEXT` | NULLABLE | 失败错误信息 |
| `latency_ms` | `FLOAT` | NOT NULL | 执行耗时（毫秒） |
| `created_at` | `DATETIME(TZ)` | NOT NULL, INDEX | 记录时间（UTC） |

### 3.7 `agent_runs`（多智能体协同运行轨迹）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `run_id` | `VARCHAR(64)` | PK | 单次协同运行唯一 ID |
| `query` | `TEXT` | NOT NULL | 用户运维查询/指令 |
| `mode` | `VARCHAR(32)` | NOT NULL | `multi_agent` / `single_agent` / `offline_rule` |
| `step_count` | `INTEGER` | NOT NULL, CHECK `0 <= step_count <= max_steps` | 实际执行步数 |
| `max_steps` | `INTEGER` | NOT NULL, CHECK `1 <= max_steps <= 6` | 本次运行步数上限（硬上限 6） |
| `offline_fallback` | `BOOLEAN` | NOT NULL | 是否触发离线规则兜底 |
| `route_json` | `TEXT` | NOT NULL | `list[AgentStepTrace]` JSON 轨迹 |
| `final_answer` | `TEXT` | NOT NULL | 最终汇总运维结论 |
| `total_latency_ms` | `FLOAT` | NOT NULL | 全链路总耗时（毫秒） |
| `created_at` | `DATETIME(TZ)` | NOT NULL, INDEX | 运行创建时间（UTC） |

## 4. 初始化与种子数据约定

```python
from ind_ops_mas.db import get_session_factory, init_db, seed_sample_devices

engine = init_db("sqlite:///./data/runtime/ind_ops_mas.db")
SessionLocal = get_session_factory(engine)
with SessionLocal() as session:
    devices = seed_sample_devices(session)
```

默认种子设备台账包含 `cnc-01`、`pump-01`、`motor-01`（产线 `line-a`）与 `comp-01`、`robot-01`、`conveyor-01`（产线 `line-b`）。
