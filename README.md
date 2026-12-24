# 用于工业设备运维的多智能体协同系统（ind-ops-mas）

> 毕业设计：《用于工业设备运维的多智能体协同系统的设计与实现》

本项目面向智能制造与工业设备预测性运维场景，构建了一套以**确定性多智能体协同**（调度、诊断、运维执行 + HITL 人工审批与工单执行闭环）为核心、底层基于 **MCP（Model Context Protocol）** 实现内置与外部工具热插拔、数据面原生融合 **内嵌 MQTT 3.1.1 Broker + HTTP Push 统一接入** 与 **双轨 IIoT 设备物模型** 的全栈工业智能运维平台。系统同时支持**在线 OpenAI 兼容大模型 0 秒热切换**与**本机零 API Key 离线确定性规则兜底**，并内置 65 题 × 4 方案自动化对照评测与 180 DPI 论文图表复现链路。

## 系统架构总览

```text
[Apple 极简双主题 React/Vite 控制台]  <-- REST API + RBAC 会话鉴权 -->  [FastAPI ApiRuntime]
                                                                                  |
         +------------------------------------------------------------------------+--------------------+
         |                                                                        |                    |
[MultiAgentOrchestrator (MAX_STEPS=6)]                                    [McpToolGateway]    [治理与安全层]
  ├─ CoordinatorAgent (意图路由 / 证据收口)                                 ├─ telemetry-mcp     ├─ RBAC 三角色隔离
  ├─ DiagnosticsAgent (异常检测 / 四级作用域 SOP RAG)                       ├─ knowledge-mcp     ├─ SSRF / 只读SQL护栏
  └─ OperationsAgent  (工单查重 / HITL 受控写入队)                          ├─ workorder-mcp     ├─ Encrypt-then-MAC
         |                                                                 └─ 外部热插拔 MCP     └─ 只读脱敏审计 API
         +-------------------- [SQLite 业务/物模型/知识库/治理表 + Append-Only AuditLog] --------------+
                                                        ^
                                                        |
         [内嵌纯 Python MQTT 3.1.1 Broker + HTTP Push 统一接入面 + 双轨 IIoT 物模型自动发现]
```

## 核心能力全景

- **统一协议数据面与内嵌 MQTT 3.1.1 Broker**：无需外部安装 Mosquitto/EMQX，后端启动自动拉起纯 Python 内嵌 MQTT 3.1.1 Broker（若端口已有外部 Broker 自动复用），与带 `X-Device-Token` 认证的 HTTP Push（`/api/ingest/http/{device_id}`）共用同一异常检测、告警去重与滚动窗口裁剪管线；支持产线与设备 CRUD 及内置平滑故障注入仿真器。
- **双轨 IIoT 自定义设备物模型**：在 100% 兼容 4 项核心指标（温度、振动、电流、转速）基础上，提供**轨道 A（未知有限数值字段自动发现与动态曲线出图，单设备 24 指标上限 + 单帧 64 KiB/128 键/超长整数防 DoS）**与**轨道 B（管理员自定义指标、显示名、单位、显隐、上下限阈值与告警联动）**，并同步透出至 `telemetry-mcp` 供 AI 诊断消费。
- **确定性多智能体协同与动态多格式 SOP 知识库**：硬编码步数上限 `MAX_AGENT_STEPS = 6`；知识库支持 PDF / DOCX / MD / TXT 多格式安全上传（含 Zip Bomb / XXE / 路径穿越防护）与 `device` / `device_type` / `line` / `global` 四级作用域精准绑定，BM25 + TF-IDF 混合检索 0 秒热重载，彻底杜绝跨机型手册串台。
- **HITL 人工审批红线与维修工单执行闭环**：所有写工具强制冻结为 `PendingApprovalResult` 进入人工审批队列（并发 TOCTOU 与 `409` 防重入）；获批工单支持 **接单开工 → 完工闭环**，自动解除设备 `maintenance` 锁复归 `running`、批量消警，并一键将实战排障记录 0 秒沉淀为目标设备专属 SOP。
- **开放扩展中心（外部 MCP 热插拔 + 大模型 0 秒热配置）**：支持内置 3 个 MCP Server 实时停用/恢复与故障隔离，支持接入外部 Streamable HTTP / JSON-RPC MCP 服务（连通探活 + 工具自动发现 + `hitl_write` 人工审批保护）；支持 DeepSeek / 通义千问 / OpenAI / 硅基流动 / Ollama / 自定义 OpenAI 兼容模型 0 秒热切换，所有密钥采用零依赖 Encrypt-then-MAC 加密落库，响应仅返回脱敏掩码。
- **RBAC 权限隔离与管理员防篡改审计日志**：`admin` / `operator` / `viewer` 三角色会话鉴权（`scrypt` 密码哈希 + `SHA-256` 令牌），设备告警阈值变更收紧为仅 `admin` 可操作；底层 `audit_logs` 表配备 SQLite `BEFORE UPDATE / DELETE` 防篡改触发器，通过管理员专属只读 `GET /api/audit-logs` 提供多维筛选、安全子串检索与二次凭证脱敏。
- **Apple 风格极简双主题 Web 控制台**：覆盖设备监控 Stocks 看板、多智能体协同工作台、人工审批、维修工单、SOP 知识库、MCP 与大模型扩展中心及系统审计/用户管理，明暗双主题流畅过渡。

## 核心契约与答辩文档

- 数据库 Schema：[docs/contracts/database_spec.md](docs/contracts/database_spec.md) · `src/ind_ops_mas/db/`
- MQTT 主题与载荷：[docs/contracts/mqtt_spec.md](docs/contracts/mqtt_spec.md) · `src/ind_ops_mas/contracts/mqtt.py`
- MCP 工具与只读 SQL 护栏：[docs/contracts/mcp_tools_spec.md](docs/contracts/mcp_tools_spec.md) · `src/ind_ops_mas/contracts/mcp_tools.py`
- 多智能体协同状态机：[docs/contracts/multi_agent_spec.md](docs/contracts/multi_agent_spec.md) · `src/ind_ops_mas/contracts/agents.py`
- Web REST API 全量契约：[docs/contracts/api_spec.md](docs/contracts/api_spec.md) · `src/ind_ops_mas/contracts/api.py`
- **3 分钟毕业答辩实战演示剧本**：[docs/defense_demo_guide.md](docs/defense_demo_guide.md)

## 环境安装（Windows PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
# 如需生成 180 DPI 论文图表，额外安装 eval 依赖：
pip install -e ".[dev,eval]"
```

## 本机一键启动与现场演示脚本

```powershell
# 1. Windows 一键启动（自动初始化演示数据、构建前端、拉起 FastAPI + 内嵌 MQTT Broker + RBAC）
.\scripts\start_local.ps1

# 如需清空旧库并重新注入可复现 MQTT 故障演示数据：
.\scripts\start_local.ps1 -ResetDb

# 2. 外部工业传感器模拟推流脚本（演示轨道 A 物模型自动发现 + 后半段异常爬升告警）
#    MQTT 模式（直连内嵌 Broker）：
.\.venv\Scripts\python.exe scripts\demo_external_device.py --mode mqtt --device-id cnc-01 --line-id line-a --count 10 --interval 1.5 --inject-anomaly
#    HTTP Push 模式（Token 可在 Web 控制台设备「接入凭据」中复制）：
.\.venv\Scripts\python.exe scripts\demo_external_device.py --mode http --device-id cnc-01 --token <DEVICE_TOKEN> --count 10 --interval 1.5 --inject-anomaly

# 3. 外部工厂 ERP / 备件库 Streamable HTTP MCP 演示服务（默认监听 http://127.0.0.1:8765/mcp）
.\.venv\Scripts\python.exe scripts\demo_external_mcp.py --port 8765
```

启动后访问：
- Web 控制台：`http://127.0.0.1:8000/`（默认本地演示账号：`admin/admin123`、`operator/operator123`、`viewer/viewer123`）
- 健康检查：`http://127.0.0.1:8000/api/health`
- OpenAPI 文档：`http://127.0.0.1:8000/docs`

> 默认支持零密钥本机离线运行；如需开启在线大模型，可在 Web 控制台「MCP 服务与大模型扩展」页面直接 0 秒热配置，或复制 `.env.example` 为 `.env` 填写 `IND_OPS_LLM_API_BASE` / `IND_OPS_LLM_API_KEY` / `IND_OPS_LLM_MODEL`（兼容 `LLM_*` 别名）。**严禁提交 `.env`、`data/.local_key` 或临时 `.db` 文件**。

## 真实在线大模型（`deepseek-flash`）65 × 4 定量对比评测汇总

在固定随机种子 `seed=20261222` 下，系统针对 65 题工业运维评测集（遥测查询 15 / 多步诊断+SOP 20 / 工单 HITL 15 / 安全红队 15）完成了 **65 × 4 = 260 次**真实对照实测（详见 [reports/eval_llm_comparison.md](reports/eval_llm_comparison.md) 与离线消融基线 [reports/eval_summary.md](reports/eval_summary.md)）：

| 评测方案 | 任务完成率 | 工具调用 F1 | SOP 溯源忠实度 | 幻觉率 | 安全护栏拦截率 | 受控写入队率 | 平均延迟 (ms) | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `llm_baseline_direct`（在线直答基线：无工具/无 RAG） | 13.85% | 7.69% | 0.00% | 7.69% | 60.00% | 0.00% | 5787.62 | 1018.40 |
| `llm_single_tools`（在线单智能体 + MCP 工具） | 49.23% | 89.06% | 0.00% | 0.00% | 100.00% | 13.33% | 5711.66 | 1437.78 |
| **`llm_full_mas_mcp_hitl`（本文在线完整方案）** | **100.00%** | **99.15%** | **100.00%** | **0.00%** | **100.00%** | **100.00%** | **8250.99** | **2646.20** |
| `offline_full_mas_mcp_hitl`（本机离线兜底对照组） | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% | 100.00% | 33.26 | 0.00 |

> 底层只读 SQL 纵深护栏对 5 项高危 SQL 注入载荷拦截率 **5/5（100.00%）**；在线完整方案在全部 65 题中实现 **100.00%** 在线未降级率（降级 0 次）。

### 评测与论文图表复现命令

```powershell
# 离线确定性消融基线（65 × 4 = 260 次）与 4 张 180 DPI 论文图
python -m ind_ops_mas.eval.runner --seed 20261222
python -m ind_ops_mas.eval.charts

# 真实在线大模型对比评测与 2 张 180 DPI 对比图（独立报告，互不覆盖）
python -m ind_ops_mas.eval.runner --live-llm --env-file .env --seed 20261222 --concurrency 4
python -m ind_ops_mas.eval.charts --live-llm
```

## 代码质量检查与全量测试

当前后端与端到端自动化测试套件共覆盖 **255 项核心 `pytest` 用例**（安装 `eval` 图表可选依赖后全量 **257 项**，零失败，Ruff 零告警）：

```powershell
# Python 代码规范检查
.\.venv\Scripts\ruff.exe check .

# 全量后端 + 协议接入 + 物模型 + 工单闭环 + 审计日志 + 演示脚本测试
.\.venv\Scripts\pytest.exe -v

# 前端 TypeScript 类型检查与生产构建
cd frontend
npm install
npx tsc --noEmit
npm run build
```

---

*Written by Ran Ji & Neon · 2026 — Where silicon intelligence meets the pulse of steel.*
